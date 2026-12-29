#!/usr/bin/env python3
"""Narrow root broker for the physical NanoKVM SD slot.

Only STATUS and OPEN are accepted. OPEN passes one pinned directory descriptor;
there are no client-supplied paths, commands, mount arguments or file contents.
The ordinary /sdcard mount remains compatible with the stock automount unit.
No formatting, recursive ownership change or eMMC selection is implemented.
"""
import array
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

SOCKET = Path('/run/timenti-exchange-sd/broker.sock')
TARGET = Path('/sdcard')
SLOT = Path('/sys/class/block/mmcblk1')
DEVICE = Path('/dev/mmcblk1')
SD_FLAG = Path('/boot/usb.disk1.sd')
SUPPORTED = frozenset(('exfat','vfat','ext4','ntfs'))
MOUNT_FLAGS = frozenset(('nodev','nosuid','noexec'))
LIFECYCLE_LOCK = Path('/run/lock/timenti-sd-lifecycle.lock')
RAW_LUN = Path('/sys/kernel/config/usb_gadget/g0/functions/mass_storage.disk1/lun.0/file')
RAW_DEVICE = Path('/dev/mmcblk1p1')
BLKRRPART = 0x125f
POLL_GRACE = 3.0  # Three monitor ticks, measured from the first missed probe.


def off(state,code,reason):
    return {'protocol':1,'volume_id':'sd','state':state,'available':False,'writable':False,
            'reason_code':code,'reason':reason}


def unescape(value):
    return re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),value)


def mounts():
    values=[]
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left,right=line.split(' - ',1);a,b=left.split(),right.split()
        values.append({'id':int(a[0]),'dev':a[2],'root':unescape(a[3]),'path':unescape(a[4]),
                       'options':set(a[5].split(',')),'fs':b[0],'source':unescape(b[1]),
                       'super':set(b[2].split(','))})
    return values


def mount_id(fd):
    for line in Path('/proc/self/fdinfo/'+str(fd)).read_text().splitlines():
        if line.startswith('mnt_id:'):return int(line.partition(':')[2])
    raise OSError('mount_id_missing')


def mode_allows(info,uid,gid,mask):
    bits=(info.st_mode>>6)&7 if info.st_uid==uid else (info.st_mode>>3)&7 if info.st_gid==gid else info.st_mode&7
    return bits&mask==mask


def execute(args):
    try:
        return subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,timeout=8).returncode==0
    except (OSError,subprocess.TimeoutExpired):return False


class LifecycleBusy(Exception):
    pass


class ProbeFailure(Exception):
    """A closed, user-readable outcome of the read-only filesystem probe."""
    def __init__(self,state,code,reason):
        super().__init__(code)
        self.state,self.code,self.reason=state,code,reason


@contextmanager
def lifecycle(*,exclusive=False,timeout=0):
    """One fixed root-owned flock serializes SD mounts with raw USB binding.

    This is not a device-control API. Only the root broker and its fixed CLI
    export operation open this file; web clients still receive directory FDs.
    """
    fd=os.open(LIFECYCLE_LOCK,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1 or info.st_mode&0o077:
            raise OSError('unsafe_sd_lifecycle_lock')
        deadline=time.monotonic()+max(0,timeout)
        while True:
            try:
                fcntl.flock(fd,(fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic()>=deadline:raise LifecycleBusy()
                time.sleep(.025)
        yield
    finally:
        # Closing this independently opened description releases its flock.
        os.close(fd)


def export_requested():
    return SD_FLAG.exists() or Path('/boot/usb.disk1').exists()


def write_raw_lun():
    """Write only the verified physical SD partition to one fixed gadget LUN."""
    fd=os.open(RAW_LUN,os.O_WRONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0:
            raise OSError('unsafe_sd_lun')
        raw=(str(RAW_DEVICE)+'\n').encode('ascii')
        if os.write(fd,raw)!=len(raw):raise OSError('short_sd_lun_write')
    finally:os.close(fd)
    return RAW_LUN.read_text().strip()==str(RAW_DEVICE)


class Broker:
    def __init__(self,uid,gid):
        self.uid,self.gid=uid,gid
        self.lock=threading.Lock()
        self.binding=None
        self.retry=None
        self.mount_witness=None
        self.descriptor=off('absent','card_absent','Карта не вставлена')
        self.probe_cache=None
        self.last_mount_attempt=0
        self.partition_scan=None
        self.stop=threading.Event()

    def forget(self,value):
        self.binding=None
        self.retry=None
        self.descriptor=value
        return value,None

    def failed_poll(self,value):
        # Return neither a usable descriptor nor an FD. Keep only the identity
        # needed to compare against a fresh successful probe, never cached metadata.
        self.probe_cache=None
        if self.binding is None:
            return self.forget(value)
        now=time.monotonic()
        if self.retry is None:
            self.retry=(now+POLL_GRACE,self.descriptor['generation'])
        if now>=self.retry[0]:
            return self.forget(value)
        self.descriptor=value
        return value,None

    def discover(self):
        if not SLOT.exists() or not DEVICE.exists():return None
        # Card type and physical controller are both pinned. mmc0 is eMMC and
        # mmc2 is SDIO on this verified model; neither can ever be a candidate.
        resolved=str(SLOT.resolve())
        if '/104e0000.sdhc/mmc_host/mmc1/' not in resolved:return False
        if (SLOT/'device/type').read_text().strip()!='SD':return False
        cid=(SLOT/'device/cid').read_text().strip().lower()
        if not re.fullmatch('[a-f0-9]{32}',cid):return False
        device=DEVICE
        selected_sysfs=SLOT
        partitions=sorted(p for p in SLOT.glob('mmcblk1p*') if (p/'partition').exists())
        if partitions:
            first=SLOT/'mmcblk1p1'
            if first not in partitions:return False
            device=Path('/dev/mmcblk1p1')
            selected_sysfs=first
        info=device.lstat();base=DEVICE.lstat();sys_info=SLOT.stat()
        if not stat.S_ISBLK(info.st_mode) or not stat.S_ISBLK(base.st_mode):return False
        # The canonical device nodes must describe this exact physical slot,
        # not a symlink or a mislabeled block node pointing at eMMC.
        for node,source in ((base,SLOT),(info,selected_sysfs)):
            number=(source/'dev').read_text().strip()
            if not re.fullmatch(r'[0-9]{1,10}:[0-9]{1,10}',number):return False
            major,minor=map(int,number.split(':'))
            if (os.major(node.st_rdev),os.minor(node.st_rdev))!=(major,minor):return False
        instance=(cid,info.st_rdev,sys_info.st_ino,sys_info.st_ctime_ns)
        return {'device':device,'dev':info.st_rdev,'base_dev':base.st_rdev,'cid':cid,'instance':instance}

    def usb_busy(self,card):
        if export_requested():return True
        for path in Path('/sys/kernel/config/usb_gadget').glob('*/functions/mass_storage*/lun.*/file'):
            try:
                value=path.read_text().strip()
                if not value:continue
                if re.fullmatch('/dev/mmcblk1(?:p[0-9]+)?',value):return True
                item=Path(value).stat()
                if stat.S_ISBLK(item.st_mode) and item.st_rdev in {card['dev'],card['base_dev']}:return True
                if stat.S_ISREG(item.st_mode) and item.st_dev==card['dev']:return True
            except FileNotFoundError:continue
            except OSError:return True
        return False

    def probe(self,card):
        if self.probe_cache and self.probe_cache[0]==card['instance']:return self.probe_cache[1]
        try:
            result=subprocess.run(['/sbin/blkid','-p','-o','export',str(card['device'])],stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=2)
        except (OSError,subprocess.TimeoutExpired):
            raise ProbeFailure('error','filesystem_probe_failed','Не удалось прочитать формат SD-карты. Проверка повторится автоматически') from None
        if result.returncode==2:
            raise ProbeFailure('blocked','filesystem_not_found','Файловая система на карте не обнаружена. Данные не изменялись')
        if result.returncode or len(result.stdout)>4096:
            raise ProbeFailure('error','filesystem_probe_failed','Не удалось проверить файловую систему SD-карты')
        try:
            record=dict(line.split('=',1) for line in result.stdout.decode('utf-8','strict').splitlines() if '=' in line)
        except UnicodeError:
            raise ProbeFailure('error','filesystem_probe_failed','Не удалось проверить файловую систему SD-карты') from None
        fs,uuid=record.get('TYPE'),record.get('UUID','')
        if not fs:
            if record.get('PTTYPE'):
                raise ProbeFailure('blocked','partition_table_only','На карте найдена таблица разделов, но доступный раздел с файловой системой не обнаружен')
            raise ProbeFailure('blocked','filesystem_not_found','Файловая система на карте не обнаружена. Данные не изменялись')
        if fs not in SUPPORTED:
            reason='Формат '+fs+' пока не поддерживается' if re.fullmatch('[A-Za-z0-9_+.-]{1,32}',fs) else 'Формат файловой системы пока не поддерживается'
            raise ProbeFailure('unsupported','filesystem_unsupported',reason)
        if fs=='vfat' and not uuid:
            descriptor={'filesystem':fs,'media_id':self.fat_identity(card)}
            self.probe_cache=(card['instance'],descriptor)
            return descriptor
        if not re.fullmatch('[A-Za-z0-9-]{4,80}',uuid):
            raise ProbeFailure('blocked','filesystem_identity_missing','Не удалось определить идентификатор файловой системы карты. Данные не изменялись')
        descriptor={'filesystem':fs,'media_id':hashlib.sha256((card['cid']+'\0'+uuid).encode()).hexdigest()}
        self.probe_cache=(card['instance'],descriptor)
        return descriptor

    def fat_identity(self,card):
        """Stable identity for legitimate FAT volumes with no volume serial.

        libblkid has already recognized vfat. Read only the pinned boot sector
        and geometry; FSInfo/free-space counters are deliberately excluded.
        SDStore also requires its random on-card workspace proof for recovery,
        so an identical reformat cannot revive an old ordinary-file rename.
        """
        def invalid():
            raise ProbeFailure('blocked','filesystem_identity_missing','Не удалось проверить структуру FAT на SD-карте. Данные не изменялись')
        fd=os.open(card['device'],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            info=os.fstat(fd)
            if not stat.S_ISBLK(info.st_mode) or info.st_rdev!=card['dev']:invalid()
            boot=os.pread(fd,512,0)
            selected=SLOT if card['device']==DEVICE else SLOT/'mmcblk1p1'
            start=0 if card['device']==DEVICE else int((selected/'start').read_text().strip())
            size=int((selected/'size').read_text().strip())
            if len(boot)!=512 or boot[-2:]!=b'\x55\xaa' or start<0 or not 0<size<2**54:invalid()
            sector=struct.unpack_from('<H',boot,11)[0];cluster=boot[13]
            reserved=struct.unpack_from('<H',boot,14)[0];fats=boot[16]
            total=struct.unpack_from('<H',boot,19)[0] or struct.unpack_from('<I',boot,32)[0]
            fat_size=struct.unpack_from('<H',boot,22)[0] or struct.unpack_from('<I',boot,36)[0]
            if (sector not in {512,1024,2048,4096} or cluster not in {1,2,4,8,16,32,64,128}
                or reserved<1 or fats not in {1,2} or not fat_size or total<=reserved+fats*fat_size
                or total*sector>size*512):invalid()
            current=self.discover()
            if not current or current['instance']!=card['instance'] or self.usb_busy(card):
                raise ProbeFailure('unmounted','mount_changed','Подключение карты изменилось')
            # Linux changes the FAT boot-sector mount-state byte when mounting
            # and unmounting. It is not a volume identity field (FAT32:65,
            # FAT12/16:37); excluding it keeps identity stable after a reboot.
            stable=bytearray(boot)
            stable[65 if struct.unpack_from('<H',boot,22)[0]==0 else 37]=0
            identity=(card['cid']+'\0vfat-boot-v1\0'+str(start)+':'+str(size)+'\0').encode()+stable
            return hashlib.sha256(identity).hexdigest()
        finally:os.close(fd)

    def reread_partitions(self,card):
        """Reread only the verified, unused SD table; never write disk bytes.

        Called only by inspect(True) under the exclusive lifecycle lock. The
        kernel may miss partition enumeration during a rapid card insertion.
        Retry is bounded by attachment and a ten-second cooldown.
        """
        if card['device']!=DEVICE:return False
        now=time.monotonic()
        if self.partition_scan and self.partition_scan[0]==card['instance'] and now-self.partition_scan[1]<10:return False
        self.partition_scan=(card['instance'],now)
        if self.usb_busy(card):return False
        current=self.discover()
        if not current or current['instance']!=card['instance'] or current['device']!=DEVICE:return False
        if any(m['path']==str(TARGET) or m['dev']==str(os.major(card['base_dev']))+':'+str(os.minor(card['base_dev']))
               or re.fullmatch('/dev/mmcblk1(?:p[0-9]+)?',m['source']) for m in mounts()):return False
        fd=os.open(DEVICE,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            info=os.fstat(fd)
            if not stat.S_ISBLK(info.st_mode) or info.st_rdev!=card['base_dev']:return False
            current=self.discover()
            if not current or current['instance']!=card['instance'] or self.usb_busy(card):return False
            fcntl.ioctl(fd,BLKRRPART)
        except OSError:return False
        finally:os.close(fd)
        self.probe_cache=None
        return True

    def mount_options(self,fs):
        options=['nodev','nosuid','noexec','noatime']
        if fs in {'exfat','vfat'}:
            options.extend(['uid='+str(self.uid),'gid='+str(self.gid),'fmask=0117','dmask=0007'])
        if fs=='ntfs':options.append('ro')
        return ','.join(options)

    def inspect(self,allow_mount=False):
        card=self.discover()
        if card is None:
            self.probe_cache=None
            if allow_mount:
                # A physically removed device cannot be used again through an old
                # mount. Detach only its exact stock path, never another disk.
                stale=[m for m in mounts() if m['path']==str(TARGET)
                       and re.fullmatch('/dev/mmcblk1(?:p1)?',m['source'])
                       and m['fs'] in SUPPORTED]
                if len(stale)==1:
                    if not execute(['/bin/umount','--',str(TARGET)]):
                        execute(['/bin/umount','-l','--',str(TARGET)])
            return self.forget(off('absent','card_absent','Карта не вставлена'))
        if card is False:return self.forget(off('blocked','unexpected_device','Устройство не распознано как карта в SD-слоте'))
        if self.usb_busy(card):return self.forget(off('busy','usb_passthrough','SD-карта занята режимом USB-диска'))
        devtext=str(os.major(card['dev']))+':'+str(os.minor(card['dev']))
        mounted=mounts()
        selected=[m for m in mounted if m['dev']==devtext]
        basetext=str(os.major(card['base_dev']))+':'+str(os.minor(card['base_dev']))
        if card['base_dev']!=card['dev'] and any(m['dev']==basetext for m in mounted):
            return self.forget(off('busy','whole_card_mounted','SD-карта уже подключена целиком'))
        if any(m['path'] in {'/','/boot'} for m in selected):return self.forget(off('blocked','system_volume','Системный накопитель недоступен как SD-карта'))
        targets=[m for m in mounted if m['path']==str(TARGET)]
        if len(targets)>1 or (targets and (targets[0]['dev']!=devtext or targets[0]['root']!='/')):
            return self.forget(off('blocked','mount_conflict','Точка SD-карты занята другим накопителем'))
        if any(m['path']!=str(TARGET) for m in selected):return self.forget(off('busy','mounted_elsewhere','SD-карта уже используется другим подключением'))
        try:metadata=self.probe(card)
        except ProbeFailure as error:
            if (error.code=='filesystem_probe_failed' and self.binding is not None
                    and self.binding[0]==card['instance']):
                return self.failed_poll(off(error.state,error.code,error.reason))
            if error.code=='partition_table_only' and allow_mount and self.reread_partitions(card):
                return self.forget(off('unmounted','partition_scan','Подключение раздела SD-карты…'))
            return self.forget(off(error.state,error.code,error.reason))
        if not metadata:return self.forget(off('unsupported','filesystem_unsupported','Неизвестный формат карты. Автоматическое форматирование отключено'))
        fs=metadata['filesystem']
        if not targets:
            self.binding=None
            if not allow_mount or time.monotonic()-self.last_mount_attempt<10:
                return self.forget(off('unmounted','mount_pending','Подключение SD-карты…'))
            info=TARGET.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022 or any(TARGET.iterdir()):
                return self.forget(off('blocked','unsafe_mountpoint','Каталог подключения SD-карты занят'))
            self.last_mount_attempt=time.monotonic()
            if self.usb_busy(card):return self.forget(off('busy','usb_passthrough','SD-карта используется по USB'))
            if not execute(['/bin/mount','-t',fs,'-o',self.mount_options(fs),'--',str(card['device']),str(TARGET)]):
                return self.forget(off('error','mount_failed','Не удалось подключить карту; её данные не изменялись'))
            refreshed=[m for m in mounts() if m['path']==str(TARGET) and m['dev']==devtext and m['fs']==fs]
            current=self.discover()
            if len(refreshed)!=1 or not current or current['instance']!=card['instance']:
                return self.forget(off('unmounted','mount_changed','Подключение карты изменилось'))
            self.mount_witness=(card['instance'],refreshed[0]['id'])
            return self.inspect(False)
        mounted=targets[0]
        # Device numbers can be reused between monitor ticks. A mount first seen
        # after service startup, or paired with a new card instance, must be
        # remounted by this broker before it can become a trusted FD source.
        # Never force-detach a present card: an existing stock user may hold it.
        if self.mount_witness!=(card['instance'],mounted['id']):
            self.binding=None
            if not allow_mount:
                return self.forget(off('unmounted','mount_verifying','Проверка подключения карты…'))
            if not execute(['/bin/umount','--',str(TARGET)]):
                return self.forget(off('busy','existing_mount_busy','SD-карта используется другим процессом'))
            self.mount_witness=None
            self.last_mount_attempt=0
            return self.inspect(True)
        if mounted['fs']!=fs:return self.forget(off('blocked','filesystem_mismatch','Формат подключённой карты изменился'))
        ro='ro' in mounted['options'] or 'ro' in mounted['super']
        flags=mounted['options']|mounted['super']
        info=TARGET.stat()
        # The stock udev unit can win the initial mount race. Adjust only mount
        # flags and FAT ownership, never files, partition tables or stock code.
        needs_options=not MOUNT_FLAGS.issubset(flags) or (fs in {'exfat','vfat'} and not ro and info.st_uid!=self.uid)
        if needs_options:
            if not allow_mount:return self.forget(off('unmounted','mount_preparing','Подготовка доступа к карте…'))
            options='remount,'+self.mount_options(fs)+(',ro' if ro else '')
            if not execute(['/bin/mount','-o',options,'--',str(TARGET)]):return self.forget(off('error','mount_permissions','Не удалось настроить доступ к карте'))
            return self.inspect(False)
        if not mode_allows(info,self.uid,self.gid,5):return self.forget(off('blocked','filesystem_permissions','Права карты не разрешают чтение'))
        fd=os.open(TARGET,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            info=os.fstat(fd)
            if info.st_dev!=card['dev'] or mount_id(fd)!=mounted['id'] or self.usb_busy(card):
                return self.forget(off('unmounted','mount_changed','Подключение карты изменилось'))
            # Recheck the device instance after opening, before giving any FD.
            current=self.discover()
            if not current or current['instance']!=card['instance']:
                return self.forget(off('absent','card_removed','Карта извлечена'))
            binding=(card['instance'],metadata['media_id'],mounted['id'])
            if self.binding!=binding or (self.retry is not None and time.monotonic()>=self.retry[0]):
                generation=secrets.token_hex(16)
            elif self.retry is not None:
                generation=self.retry[1]
            else:generation=self.descriptor['generation']
            writable=not ro and mode_allows(info,self.uid,self.gid,3)
            self.descriptor={'protocol':1,'volume_id':'sd','state':'ready' if writable else 'read_only',
                             'available':True,'writable':writable,'reason_code':'' if writable else 'read_only',
                             'reason':'' if writable else 'Карта доступна только для чтения',**metadata,
                             'generation':generation,'mount_id':mounted['id'],
                             'dev_major':os.major(info.st_dev),'dev_minor':os.minor(info.st_dev)}
            self.binding=binding
            self.retry=None
            result=fd;fd=None
            return dict(self.descriptor),result
        finally:
            if fd is not None:os.close(fd)

    def export_sd(self):
        """Root CLI invoked instead of the vendor's single raw-SD echo.

        The stock HID/eMMC setup proceeds independently. Refuse export if the
        card is busy; a present card is never force/lazy unmounted. Directory
        FDs already leased to the web keep a normal umount busy until I/O ends.
        """
        try:
            with lifecycle(exclusive=True,timeout=2):
                if not export_requested():return False
                card=self.discover()
                if not card or card['device']!=RAW_DEVICE:return False
                devtext=str(os.major(card['dev']))+':'+str(os.minor(card['dev']))
                mounted=mounts()
                targets=[m for m in mounted if m['path']==str(TARGET)]
                selected=[m for m in mounted if m['dev']==devtext]
                basetext=str(os.major(card['base_dev']))+':'+str(os.minor(card['base_dev']))
                if any(m['dev']==basetext for m in mounted):return False
                if len(targets)>1 or len(selected)>1:return False
                if targets and (targets[0]['dev']!=devtext or targets[0]['root']!='/'):return False
                if any(m['path']!=str(TARGET) or m['root']!='/' for m in selected):return False
                # Never replace eMMC or an unrelated existing LUN binding.
                backing=RAW_LUN.read_text().strip()
                if backing and backing!=str(RAW_DEVICE):return False
                if backing and selected:return False
                if selected and not execute(['/bin/umount','--',str(TARGET)]):return False
                # A successful command is not enough: reread the actual mounts
                # and the physical instance before promising raw block access.
                if any(m['dev'] in {devtext,basetext} or m['path']==str(TARGET) for m in mounts()):return False
                current=self.discover()
                if not current or current['instance']!=card['instance'] or not export_requested():return False
                if backing:return True
                return write_raw_lun()
        except (LifecycleBusy,OSError,ValueError,subprocess.SubprocessError):
            return False

    def status(self,allow_mount=False):
        if not self.lock.acquire(timeout=0 if allow_mount else 2.0):return off('busy','mount_preparing','Подключение SD-карты…'),None
        try:
            with lifecycle(exclusive=allow_mount):
                return self.inspect(allow_mount)
        except LifecycleBusy:
            return off('busy','mode_switch','Переключение режима SD-карты…'),None
        except OSError:
            return self.failed_poll(off('error','card_check_failed','SD-карта временно недоступна'))
        except (ValueError,subprocess.SubprocessError):
            return self.forget(off('error','card_check_failed','SD-карта временно недоступна'))
        finally:self.lock.release()

    def monitor(self):
        while not self.stop.is_set():
            descriptor,fd=self.status(True)
            if fd is not None:os.close(fd)
            self.stop.wait(1)

    def serve(self):
        parent=SOCKET.parent
        info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o002:raise RuntimeError('unsafe_socket_directory')
        if os.path.lexists(SOCKET):
            previous=SOCKET.lstat()
            if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid!=0:raise RuntimeError('unsafe_existing_socket')
            SOCKET.unlink()
        with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as server:
            server.bind(str(SOCKET));os.chown(SOCKET,0,self.gid);os.chmod(SOCKET,0o660)
            server.listen(16);server.settimeout(.5)
            worker=threading.Thread(target=self.monitor,daemon=True);worker.start()
            try:
                while not self.stop.is_set():
                    try:peer,unused=server.accept()
                    except socket.timeout:continue
                    with peer:
                        peer.settimeout(.5)
                        fd=None
                        try:
                            credentials=peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12)
                            if struct.unpack('3i',credentials)[1] not in {0,self.uid}:continue
                            command=peer.recv(16)
                            if command not in {b'STATUS',b'OPEN'}:continue
                            descriptor,fd=self.status(False)
                            raw=json.dumps(descriptor,ensure_ascii=True,separators=(',',':')).encode()
                            ancillary=[]
                            if command==b'OPEN' and descriptor['available']:
                                ancillary=[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',[fd]))]
                            peer.sendmsg([raw],ancillary)
                        except (OSError,ValueError):pass
                        finally:
                            if fd is not None:os.close(fd)
            finally:self.stop.set();worker.join(9)


def main():
    if os.geteuid()!=0:raise SystemExit('root_required')
    if sys.argv[1:] not in ([],['--export']):raise SystemExit('unsupported_sd_command')
    user=pwd.getpwnam('timenti-exchange')
    broker=Broker(user.pw_uid,user.pw_gid)
    # The service's primary group is timenti-share, not necessarily passwd's.
    import grp
    broker.gid=grp.getgrnam('timenti-share').gr_gid
    if sys.argv[1:]==['--export']:
        if not broker.export_sd():
            print('SD raw USB export skipped: card busy or unavailable',file=sys.stderr)
            raise SystemExit(1)
        return
    for number in (signal.SIGTERM,signal.SIGINT):signal.signal(number,lambda unused_number,unused_frame:broker.stop.set())
    broker.serve()

if __name__=='__main__':main()
