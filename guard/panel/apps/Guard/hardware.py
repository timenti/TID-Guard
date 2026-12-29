"""Small, strict NanoKVM Pro framebuffer/touch adapter.

Only the selected local touchscreen is opened. No recording, uinput, injection,
remote listener or access to the host PC's HID endpoints is implemented.
"""
from __future__ import annotations

import array
import ctypes
import fcntl
import mmap
import os
from pathlib import Path
import select
import stat
import struct
import time

from approval import ApprovalError


def sensor_path(root=Path('/sys/class/input')):
    found = []
    for event in root.glob('event[0-9]*'):
        try:
            if event.name[5:].isdigit() and (event/'device/name').read_text().strip() == TOUCH_NAME:
                found.append('/dev/input/' + event.name)
        except OSError:
            continue
    if len(found) != 1:
        raise ApprovalError('touch_missing_or_ambiguous')
    return found[0]
TOUCH_NAME = 'hyn_ts'
FRAMEBUFFER_PATH = '/dev/fb0'
FONT_PATH = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
WIDTH, HEIGHT = 320, 172
EVENT = struct.Struct('@llHHi')
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_MT_REPORT, SYN_DROPPED = 0, 2, 3
BTN_TOUCH, BTN_TOOL_FINGER = 330, 325
ABS_MT_SLOT, ABS_MT_X, ABS_MT_Y, ABS_MT_ID = 47, 53, 54, 57


def _ioc(direction, number, length):
    return (direction << 30) | (length << 16) | (ord('E') << 8) | number


def _read_ioctl(fd, number, length):
    result = bytearray(length)
    fcntl.ioctl(fd, _ioc(2, number, length), result, True)
    return bytes(result)


def _abs_info(fd, code):
    return struct.unpack('6i', _read_ioctl(fd, 0x40 + code, 24))


def physical_to_logical(x, y):
    # Inverse of the official Pro PWR-BTN rotation=270 framebuffer mapping.
    if not 0 <= x <= 172 or not 0 <= y <= 320:
        raise ApprovalError('invalid_touch_coordinate')
    return max(0, 319 - y), min(171, x)


class TouchParser:
    """Type-B frames only; malformed/lost/multiple contacts are a hard refusal."""

    def __init__(self, slots, *, initial_touch=False, initial_ids=None,
                 initial_positions=None, initial_slot=0):
        if (type(slots) is not int or not 1 <= slots <= 16 or
                type(initial_slot) is not int or not 0 <= initial_slot < slots):
            raise ApprovalError('invalid_touch_slot')
        self.slots = slots
        self.slot = initial_slot
        self.contacts = [{'id': -1, 'x': None, 'y': None} for _ in range(slots)]
        ids = [-1] * slots if initial_ids is None else initial_ids
        if len(ids) != slots or any(type(value) is not int or value < -1 for value in ids):
            raise ApprovalError('uncertain_touch_state')
        for index, value in enumerate(ids):
            self.contacts[index]['id'] = value
        if initial_positions is not None:
            if len(initial_positions) != slots:
                raise ApprovalError('uncertain_touch_state')
            for contact, position in zip(self.contacts, initial_positions):
                if (len(position) != 2 or any(type(value) is not int for value in position)
                        or not 0 <= position[0] <= 172 or not 0 <= position[1] <= 320):
                    raise ApprovalError('invalid_touch_coordinate')
                contact['x'], contact['y'] = position
        active = [(index, contact['id']) for index, contact in enumerate(self.contacts) if contact['id'] >= 0]
        if type(initial_touch) is not bool or len(active) > 1 or bool(active) != initial_touch:
            raise ApprovalError('uncertain_touch_state')
        self.touching = initial_touch
        self.previous_touch = initial_touch
        self.previous_contact = active[0] if active else None
        self.contact_interrupted = False
        self.last_point = None
        self.last_at = -1.0
        self.frame_size = 0

    def feed(self, ev_type, code, value, at):
        self.frame_size += 1
        if self.frame_size > 128 or at < self.last_at:
            raise ApprovalError('uncertain_input')
        self.last_at = at
        if ev_type == EV_SYN:
            if code in {SYN_DROPPED, SYN_MT_REPORT}:
                raise ApprovalError('lost_or_unsupported_input')
            if code != SYN_REPORT:
                return None
            self.frame_size = 0
            active = [(index, contact) for index, contact in enumerate(self.contacts) if contact['id'] >= 0]
            if len(active) > 1 or bool(active) != self.touching:
                raise ApprovalError('uncertain_touch_state')
            point = self.last_point
            current_contact = (active[0][0], active[0][1]['id']) if active else None
            if self.previous_touch and self.touching and (
                    current_contact != self.previous_contact or self.contact_interrupted):
                # Never combine a deliberate hold across replacement contacts.
                raise ApprovalError('uncertain_touch_state')
            if active:
                contact = active[0][1]
                if contact['x'] is None or contact['y'] is None:
                    # A contact already held at app start is never a new press.
                    # Its first release can safely clear it without approval.
                    if not self.previous_touch:
                        raise ApprovalError('missing_coordinates')
                    return None
                point = physical_to_logical(contact['x'], contact['y'])
                self.last_point = point
            kind = ('down' if self.touching and not self.previous_touch else
                    'up' if self.previous_touch and not self.touching else
                    'move' if self.touching else None)
            self.previous_touch = self.touching
            self.previous_contact = current_contact
            self.contact_interrupted = False
            if kind is not None and point is not None:
                return kind, point[0], point[1], at
            return None
        if ev_type == EV_KEY and code == BTN_TOUCH:
            if value not in (0, 1):
                raise ApprovalError('uncertain_touch_state')
            if self.touching and not value:
                self.contact_interrupted = True
            self.touching = bool(value)
        elif ev_type == EV_ABS:
            if code == ABS_MT_SLOT:
                if not 0 <= value < self.slots:
                    raise ApprovalError('invalid_touch_slot')
                self.slot = value
            elif code == ABS_MT_ID:
                if value < -1:
                    raise ApprovalError('invalid_contact')
                if self.contacts[self.slot]['id'] >= 0 and value != self.contacts[self.slot]['id']:
                    self.contact_interrupted = True
                self.contacts[self.slot]['id'] = value
                if value >= 0:
                    if sum(item['id'] >= 0 for item in self.contacts) > 1:
                        raise ApprovalError('multitouch')
                # Type-B reports changes, not a complete coordinate pair for
                # every new contact. Keep each slot's last kernel axis values,
                # including across release, a new ID, or a duplicate ID event.
            elif code in (ABS_MT_X, ABS_MT_Y):
                key, upper = ('x', 172) if code == ABS_MT_X else ('y', 320)
                if not 0 <= value <= upper:
                    raise ApprovalError('invalid_touch_coordinate')
                self.contacts[self.slot][key] = value
        return None


class TouchDevice:
    def __init__(self, path=None, *, probe_only=False):
        self.fd = None
        self.parser = None
        self.metadata = {}
        fd = os.open(sensor_path() if path is None else path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) != 13:
                raise ApprovalError('unexpected_input_device')
            name = _read_ioctl(fd, 0x06, 256).split(b'\0', 1)[0].decode('ascii')
            if name != TOUCH_NAME:
                raise ApprovalError('unexpected_input_device')
            identity = struct.unpack('4H', _read_ioctl(fd, 0x02, 8))
            if identity[0] != 0x18:
                raise ApprovalError('unexpected_input_device')
            x, y, slots = (_abs_info(fd, code) for code in (ABS_MT_X, ABS_MT_Y, ABS_MT_SLOT))
            if x[1:3] != (0, 172) or y[1:3] != (0, 320) or slots[1] != 0 or not 0 <= slots[2] <= 15:
                raise ApprovalError('unexpected_input_geometry')
            self.slots = slots[2] + 1
            self.fd = fd
            self.metadata = {'name': name, 'bus_vendor_product_version': list(identity),
                             'x_range': list(x[1:3]), 'y_range': list(y[1:3]), 'slots': self.slots}
            if probe_only:
                # Metadata-only preflight never reads the event stream.
                self._state()
            else:
                # Per-client timestamps, not any physical input injection.
                fcntl.ioctl(fd, _ioc(1, 0xA0, 4), struct.pack('i', time.CLOCK_MONOTONIC))
                self.rearm()
        except BaseException:
            os.close(fd)
            self.fd = None
            raise

    def _slot_values(self, code):
        values = array.array('i', [code] + [-1] * self.slots)
        fcntl.ioctl(self.fd, _ioc(2, 0x0A, len(values) * values.itemsize), values, True)
        return list(values[1:])

    def _contact_state(self):
        bits = _read_ioctl(self.fd, 0x18, 96)
        pressed = bool(bits[BTN_TOUCH // 8] & (1 << (BTN_TOUCH % 8)))
        return pressed, self._slot_values(ABS_MT_ID), _abs_info(self.fd, ABS_MT_SLOT)[0]

    def _state(self):
        # A rearm discards old events, so seed the complete Type-B slot state.
        # Compare contact identities before/after the axis reads: never seed
        # one contact with coordinates observed while another took its slot.
        for _ in range(3):
            before = self._contact_state()
            positions = list(zip(self._slot_values(ABS_MT_X), self._slot_values(ABS_MT_Y)))
            after = self._contact_state()
            if before != after:
                continue
            pressed, ids, slot = after
            # The parser performs the same geometry/state validation without
            # consuming any event or treating a held finger as a new press.
            TouchParser(self.slots, initial_touch=pressed, initial_ids=ids,
                        initial_positions=positions, initial_slot=slot)
            return pressed, ids, positions, slot
        raise ApprovalError('uncertain_touch_state')

    def rearm(self):
        # Discard pending events before a new display/decision stage, then query
        # current kernel state. A finger used to launch the app is not a press.
        for _ in range(32):
            try:
                data = os.read(self.fd, EVENT.size * 32)
            except BlockingIOError:
                break
            if not data or len(data) % EVENT.size:
                raise ApprovalError('uncertain_input')
        else:
            raise ApprovalError('input_flood')
        touching, ids, positions, slot = self._state()
        self.parser = TouchParser(self.slots, initial_touch=touching, initial_ids=ids,
                                  initial_positions=positions, initial_slot=slot)

    def events(self, timeout=0.03):
        if not select.select([self.fd], [], [], timeout)[0]:
            return []
        try:
            data = os.read(self.fd, EVENT.size * 64)
        except BlockingIOError:
            return []
        if not data or len(data) % EVENT.size:
            raise ApprovalError('uncertain_input')
        result = []
        for offset in range(0, len(data), EVENT.size):
            sec, usec, ev_type, code, value = EVENT.unpack_from(data, offset)
            if not 0 <= usec < 1_000_000:
                raise ApprovalError('uncertain_input')
            event = self.parser.feed(ev_type, code, value, sec + usec / 1_000_000)
            if event is not None:
                result.append(event)
        return result

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class FixInfo(ctypes.Structure):
    _fields_ = [('id', ctypes.c_char * 16), ('smem_start', ctypes.c_ulong),
                ('smem_len', ctypes.c_uint32), ('type', ctypes.c_uint32),
                ('type_aux', ctypes.c_uint32), ('visual', ctypes.c_uint32),
                ('xpanstep', ctypes.c_uint16), ('ypanstep', ctypes.c_uint16),
                ('ywrapstep', ctypes.c_uint16), ('line_length', ctypes.c_uint32),
                ('mmio_start', ctypes.c_ulong), ('mmio_len', ctypes.c_uint32),
                ('accel', ctypes.c_uint32), ('capabilities', ctypes.c_uint16),
                ('reserved', ctypes.c_uint16 * 2)]


def framebuffer_metadata(fd):
    var = bytearray(160)
    fcntl.ioctl(fd, 0x4600, var, True)
    fields = struct.unpack('40I', var)
    fixed = bytearray(ctypes.sizeof(FixInfo))
    fcntl.ioctl(fd, 0x4602, fixed, True)
    fix = FixInfo.from_buffer_copy(fixed)
    width, height, virtual_width, virtual_height, xoff, yoff, bpp = fields[:7]
    if ((width, height) != (172, 320) or xoff or yoff or
            virtual_width < width or virtual_height < height or fields[7]):
        raise ApprovalError('unexpected_framebuffer')
    rgb = (fields[8:11], fields[11:14], fields[14:17])
    # This target's fb_jd9853 reports nonstd=1 despite the vendor-documented
    # RGB565 layout. Permit only the complete observed packed-buffer profile;
    # do not treat arbitrary nonstandard formats as RGB565 or BGRX.
    jd9853_rgb565 = (
        fields[20] == 1 and fix.id == b'fb_jd9853' and
        (width, height, virtual_width, virtual_height) == (172, 320, 172, 320) and
        bpp == 16 and rgb == ((11, 5, 0), (5, 6, 0), (0, 5, 0)) and
        fields[17:20] == (0, 0, 0) and fields[33:36] == (0, 0, 0) and
        fix.type == 0 and fix.visual == 2 and
        fix.line_length == 344 and fix.smem_len == 110080 and
        (fix.xpanstep, fix.ypanstep, fix.ywrapstep) == (0, 0, 0))
    if fields[20] and not jd9853_rgb565:
        raise ApprovalError('unexpected_framebuffer')
    valid = (bpp == 16 and rgb == ((11, 5, 0), (5, 6, 0), (0, 5, 0)) or
             bpp == 32 and rgb == ((16, 8, 0), (8, 8, 0), (0, 8, 0)))
    if (not valid or fix.type != 0 or fix.visual != 2 or
            fix.line_length < width * (bpp // 8) or
            fix.line_length * height > fix.smem_len or fix.smem_len > 16 * 1024 * 1024):
        raise ApprovalError('unexpected_framebuffer_format')
    return {'width': width, 'height': height, 'bpp': bpp,
            'line_length': fix.line_length, 'map_bytes': fix.line_length * height,
            'red_green_blue': [list(item) for item in rgb],
            'driver_id': fix.id.decode('ascii', 'replace'), 'nonstd': fields[20],
            'format_profile': 'jd9853-rgb565-nonstd1' if jd9853_rgb565 else 'standard'}


def encode_physical(image, bpp):
    """Logical (x,y) -> physical (y,319-x), exactly the official Pro rotation."""
    if image.size != (WIDTH, HEIGHT) or bpp not in (16, 32):
        raise ApprovalError('invalid_image')
    return _physical_rows(image,bpp)


def _physical_rows(image,bpp):
    from PIL import Image
    if image.mode!='RGB':image=image.convert('RGB')
    rotated = image.transpose(Image.Transpose.ROTATE_90)
    if bpp == 32:
        return rotated.tobytes('raw', 'BGRX')
    from convert import pack565
    return pack565(rotated)


class Framebuffer:
    def __init__(self, path=FRAMEBUFFER_PATH):
        self.fd = None
        self.memory = None
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) != 29:
                raise ApprovalError('unexpected_framebuffer_device')
            self.metadata = framebuffer_metadata(fd)
            self.memory = mmap.mmap(fd, self.metadata['map_bytes'], flags=mmap.MAP_SHARED,
                                    prot=mmap.PROT_READ | mmap.PROT_WRITE)
            self.fd = fd
        except BaseException:
            os.close(fd)
            raise

    def show(self, image):
        self._write_rows(encode_physical(image,self.metadata['bpp']),0)

    def show_icon(self,image,previous=None):
        # A logical column becomes a physical scanline. A blinking key or
        # a moving pupil only needs a small subset of the larger icon.
        bpp=self.metadata['bpp']
        if image.size!=(WIDTH,HEIGHT) or bpp not in (16,32):
            raise ApprovalError('invalid_image')
        start,end=0,156
        if previous is not None and previous.mode==image.mode=='RGB':
            from PIL import ImageChops
            box=ImageChops.difference(previous,image).getbbox()
            if not box:return
            start,end=box[0],box[2]
        self._write_rows(_physical_rows(image.crop((start,0,end,HEIGHT)),bpp),WIDTH-end)

    def _write_rows(self,data,offset):
        stride=self.metadata['line_length']
        row_size=HEIGHT*(self.metadata['bpp']//8)
        start=offset*stride
        if stride==row_size:
            self.memory[start:start+len(data)]=data
        else:
            for i in range(0,len(data),row_size):
                self.memory[start:start+row_size]=data[i:i+row_size]
                start+=stride

    def close(self):
        if self.memory is not None:
            self.memory.close()
            self.memory = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class Renderer:
    def __init__(self):
        from PIL import Image, ImageDraw, ImageFont
        self.Image, self.ImageDraw = Image, ImageDraw
        # A missing font is a failure, never an unreadable approval screen.
        self.font = ImageFont.truetype(FONT_PATH, 14)
        self.small = ImageFont.truetype(FONT_PATH, 12)
        self.code = ImageFont.truetype(FONT_PATH, 31)
        self.heading = ImageFont.truetype(FONT_PATH, 17)

    def identity_pages(self, request):
        # The complete verified identity is displayed; no ellipsis hides a
        # suffix. Long addresses/subjects need extra pages before confirmation.
        sections = [('KVM e-mail', request.email), ('KVM ID', request.subject)]
        pages = []
        for label, value in sections:
            lines, current = [], ''
            for character in value:
                if self.font.getlength(current + character) > 300:
                    lines.append(current)
                    current = character
                else:
                    current += character
            if current:
                lines.append(current)
            # Keep all text above the countdown and fixed decision controls.
            for offset in range(0, len(lines), 3):
                pages.append((label, lines[offset:offset + 3]))
        return pages

    def _base(self, heading):
        image = self.Image.new('RGB', (WIDTH, HEIGHT), '#111827')
        draw = self.ImageDraw.Draw(image)
        draw.text((8, 4), heading, font=self.heading, fill='#f9fafb')
        draw.rounded_rectangle((264, 2, 317, 27), radius=5, fill='#374151')
        draw.text((268, 7), 'Выход', font=self.small, fill='#f9fafb')
        return image, draw

    def _button(self, draw, rectangle, label, fill):
        draw.rounded_rectangle(rectangle, radius=6, fill=fill)
        width = self.font.getlength(label)
        draw.text(((rectangle[0] + rectangle[2] - width) / 2, rectangle[1] + 10),
                  label, font=self.font, fill='#ffffff')

    def waiting(self):
        image, draw = self._base('Guard')
        for index, line in enumerate(('Запросов нет.', 'Откройте настройку KVM', 'в браузере.')):
            draw.text((12, 55 + index * 23), line, font=self.font, fill='#d1d5db')
        return image

    def request(self, model, pages, remaining, now=None):
        from approval import REJECT, NEXT
        purpose = {'owner_enroll':'Первый владелец','password_reset':'Сброс пароля',
                   'owner_recover':'Сброс 2FA','guest_recover':'2FA гостя'}[model.request.purpose]
        image, draw = self._base(purpose)
        if model.stage == 'identity':
            label, lines = pages[model.page]
            draw.text((10, 34), f'{label}   {model.page + 1}/{len(pages)}',
                      font=self.small, fill='#93c5fd')
            for index, line in enumerate(lines):
                draw.text((10, 53 + index * 17), line, font=self.font, fill='#f9fafb')
            self._button(draw, NEXT, 'Далее', '#1d4ed8')
        else:
            state, progress = model.hold_feedback(time.monotonic() if now is None else now)
            draw.text((10, 34), 'Сверьте код с браузером:', font=self.font, fill='#d1d5db')
            code = model.request.match_code[:3] + ' ' + model.request.match_code[3:]
            draw.text(((WIDTH - self.code.getlength(code)) / 2, 55), code,
                      font=self.code, fill='#f9fafb')
            hint = {'holding': 'Удерживайте палец на «Да»…',
                    'release': 'Теперь отпустите палец.',
                    'too_long': 'Отпустите, затем начните заново.',
                    'short': 'Нужно удерживать 1 с и отпустить.'}.get(
                        state, 'Держите «Да» 1 с, затем отпустите.')
            draw.text((10, 99), hint, font=self.small,
                      fill='#fbbf24' if state in {'short', 'too_long'} else '#93c5fd')
            label = 'Отпустите' if state == 'release' else 'Удерживайте' if state == 'holding' else 'Да, совпадает'
            self._button(draw, NEXT, label, '#059669' if state == 'release' else '#047857')
            if state in {'holding', 'release'}:
                draw.rectangle((176, 162, 308, 165), fill='#064e3b')
                if progress:
                    draw.rectangle((176, 162, 176 + int(132 * progress / 100), 165), fill='#a7f3d0')
        draw.text((10, 115), f'Осталось: {max(0, remaining)} с', font=self.small, fill='#9ca3af')
        self._button(draw, REJECT, 'Отклонить', '#9f1239')
        return image

    def notice(self,title,lines):
        from PIL import ImageFont
        from activity import notice
        def face(size,bold=False):return ImageFont.truetype(FONT_PATH.replace('.ttf','-Bold.ttf') if bold else FONT_PATH,size)
        return notice(face,title,lines)
