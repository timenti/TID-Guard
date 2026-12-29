"""Rebuild, compare and exercise the private R26 candidate. No device I/O."""
import argparse
import ast
import copy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from release26 import BASE,PROGRAMS,SOURCE,UPDATE,DISPLAY,PARTS,check,tx,require,unpack,file_hash
from scan26 import scan

def rehearse(artifact, root, work):
    with ExitStack() as st:
        archive=st.enter_context(zipfile.ZipFile(artifact))
        plan=tx.inspect(archive)
        data=plan['base']
        require(data==json.loads((root/'board.json').read_bytes()),'board')
        require(set(plan['targets'])==set(PARTS),'delta')
        for helper in ('inventory.py','transaction.py'):
            require(archive.read(helper)==(HERE/helper).read_bytes(),'updater mismatch')
        files={k:root/'matched'/k for k in data['files']}
        present=set(json.loads((root/'sources.json').read_bytes())['locations'])
        def inventory():
            new=copy.deepcopy(data)
            for k in present:
                p=files[k]
                new['files'][k][:2]=[file_hash(p),p.stat().st_size]
            return new
        def system(cmd,*services,**kwargs):
            require(cmd in ('is-active','restart'),'unexpected operation')
            for name in services:
                if not name.endswith('.timer'):
                    require(data['units'][name+'.service']=='active',name)
            return ' '.join(['active']*len(services))
        st.enter_context(patch.object(tx.inv,'collect',inventory))
        st.enter_context(patch.object(tx,'ctl',system))
        for name in ('arm','opened','verify_path'):
            st.enter_context(patch.object(tx,name))
        health=st.enter_context(patch.object(tx,'health'))
        st.enter_context(patch.object(tx,'route',return_value='same'))
        for step in ('timeout','confirm'):
            change=tx.Change(archive,plan,artifact,work/step,files)
            change.prepare()
            change.apply()
            change.status()
            if step=='confirm':
                change.confirm()
                change.rollback()
                require(change.has('accepted') and not change.has('restoring'),'confirmation')
                change.verify(True)
                break
            health.side_effect=RuntimeError('test outage')
            try:change.rollback()
            except RuntimeError as err:require(str(err)=='test outage','reason')
            else:raise ValueError('outage not detected')
            require(change.has('restored') and not change.has('reverted'),'outage state')
            require(inventory()==data,'R25 mismatch')
            health.side_effect=None
            with patch.object(change,'write',side_effect=AssertionError('repeat write')):
                change.rollback()
                change.status()
            require(change.has('reverted'),'reversion')
        for k in set(data['files'])-present:
            require(k.startswith('guard/test_') and k not in PARTS,'missing runtime source')
        # Profile verification independent of the template substitution code.
        before=change.copy('guard/guard_monitors.py').read_bytes()
        constants={n.targets[0].id:n.value.value for n in ast.parse(files['guard/guard_monitors.py'].read_bytes()).body
                   if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and isinstance(n.value,ast.Constant)}
        for key,prefix in [('MONITOR_PEER','pwd.getpwnam'),('LEGACY_USB_CIDR','ipaddress.IPv4Network')]:
            require((prefix+'("'+constants[key]+'")').encode() in before,key)
        name='mcp/nanokvm_transfer.py'
        original=change.copy(name).read_bytes()
        updated=files[name].read_bytes()
        require(original.split(b'def issue(')[0]==updated.split(b'def issue(')[0] and
                original.split(b'def assemble(')[1]==updated.split(b'def assemble(')[1], 'transfer profile drift')
        return len(present)

def main(out,base,quick):
    report={'source':file_hash(out/SOURCE),'update':file_hash(out/UPDATE),'base':PROGRAMS}
    require(json.loads((out/'manifest.json').read_bytes())['artifact']==report['update'],'wrong update')
    check(out/SOURCE)
    checks={}
    with tempfile.TemporaryDirectory() as td:
        tmp=Path(td).resolve()
        baseline=tmp/'baseline'
        data=unpack(base,baseline)
        tree=baseline/'matched'
        with zipfile.ZipFile(out/SOURCE) as src:
            src.extractall(tmp)
        repo=tmp/'TID-Guard'
        helpers=repo/'tools/maintenance'
        for f in HERE.glob('*'):
            if f.suffix in ('.py','.ps1'):
                require(f.read_bytes()==(helpers/f.name).read_bytes(),f.name)
        env=os.environ.copy()
        env.pop('TID_SHOTS',None)
        env.pop('TID_TEST_SHIPPED',None)
        for k in ('TID_SB','LCD_FONTS','TID_TEST_LIBS'):
            if env.get(k):env[k]=str(Path(env[k]).resolve())
        def run(*cmd,timeout=140):
            p=subprocess.run(cmd,cwd=repo,capture_output=True,env=env,timeout=timeout)
            if p.returncode:
                log=(p.stderr+p.stdout).decode('utf8','replace')
                for line in log.splitlines():
                    if line.startswith(('FAIL:','ERROR:')):print(line[:150])
                print('\n'.join(x[:160] for x in log.splitlines()[-15:]))
                raise RuntimeError('failed '+str(cmd[-1]))
            return (p.stdout+p.stderr).decode('utf8','replace')
        def tests(label,*group):
            log=run(sys.executable,'-IB',*group)
            total=int(re.search(r'Ran (\d+) tests?',log)[1])
            skips=len(re.findall(r'\.\.\. skipped ',log))
            require(re.search(r'^OK(?: \(skipped=\d+\))?\s*$',log,re.M) and total>skips,label)
            checks[label]=dict(passed=total-skips,skipped=skips)
            if label in ('limited-profile','dispatcher-model'):
                require(skips==0 and total>=(16 if label=='limited-profile' else 66),label+' coverage')
            trace=[x.strip() for x in log.splitlines() if x.startswith('test_') and ' ... ' in x]
            (out/(label+'.txt')).write_text('\n'.join(trace)+'\n',encoding='utf8')
            print(label,checks[label],flush=True)

        regenerated=tmp/'rebuilt'
        run(sys.executable,'-IB',helpers/'release26.py','--base',base,'--out',regenerated)
        for name in (UPDATE,DISPLAY,'manifest.json'):
            require((out/name).read_bytes()==(regenerated/name).read_bytes(),'rebuild '+name)
        report['reproducible']=True
        report['mirrored']=rehearse(out/UPDATE,baseline,tmp)
        report['inventory_count']=len(data['files'])
        report['rollback']='files + retry + confirmation on simulated services'
        print('Rebuild and rollback passed',flush=True)
        for k,src in PARTS.items():
            if k=='mcp/nanokvm_transfer.py':
                def issue(data):
                    return data.split(b'def issue(')[1].split(b'def assemble(')[0]
                require(issue((tree/k).read_bytes())==issue((repo/src).read_bytes()),k)
            elif k!='guard/guard_monitors.py':
                require((tree/k).read_bytes()==(repo/src).read_bytes(),k)
        require((tree/'panel/guard_history.py').read_bytes()==(tree/'guard/guard_history.py').read_bytes(),'history drift')
        if not quick:report['files']=scan(repo,tree,data['files'],out)
        print('Source scan',report.get('files'),flush=True)
        offline=helpers/'offline26.py'
        tests('updater',helpers/'test_update.py')
        if not quick:
            tests('previous-installer',offline,'--previous-installer',base.parent.parent/'portable-r25')
        tests('development',offline,'discover','-s','tests')
        if sys.platform=='win32':
            tests('limited-profile',helpers/'profile_models26.py')
        tests('panel',offline,'test_home_exit','test_journal','test_engine','test_r25','test_kit','test_scope',
              'test_profile_link','test_catalogue','test_ping','test_channels','test_protocols')
        tests('baseline-ui',offline,'test_panel','test_lcd','test_r24','test_r24b','test_r24c','test_r24e','test_r24f')
        if not quick:
            sdk=base.parent.parent/'panel-usr-1/ready/r24/offline'
            empty=tmp/'win'
            empty.mkdir()
            env.pop('PSModulePath',None)
            env.pop('PSMODULEPATH',None)
            log=run('powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned',
                    '-File',helpers/'windows26.ps1',empty,sdk)
            require('OK 64 checks' in log and 'Drive wake policy passed' in log,'Windows')
            require(log.count('Controller pipe test ')==4,'Host controller tests')
            report['host_worker_checks']=4
            report['storage_bridge_checks']=log.count('Bridge OK ')
            require(report['storage_bridge_checks']>=20,'bridge tests')
            (out/'windows.txt').write_text(log.replace('\r','').strip()+'\n',encoding='utf8')
            report['agent_checks']=64
            print('Windows checks passed',flush=True)

        # Test exact R25 runtime modules with the R26 payload instead of
        # silently exercising similarly named implementations from development.
        for src,target in [('mcp','server'),('guard','guard'),('storage','storage')]:
            for f in (tree/src).glob('*.py'):
                if not f.name.startswith('test_'):
                    shutil.copyfile(f,repo/target/('mcp_extra.py' if f.name=='mcp-extra.py' else f.name))
        shutil.copyfile(tree/'host/tid-host-media.py',repo/'server/tid_host_media.py')
        with zipfile.ZipFile(tree/'usr/switch.zip') as usr:
            for name in ('usr_io.py','usr_agent.py','isolation.py'):
                (repo/'guard/panel'/name).write_bytes(usr.read(name))
        tests('usr',offline,'test_usr_backend')
        with zipfile.ZipFile(out/DISPLAY) as updated,zipfile.ZipFile(tree/'usr/switch.zip') as previous:
            for name in ('__main__.py','isolation.py'):
                require(updated.read(name)==previous.read(name),'USR logic drift')
            for name in ('usr_io.py','usr_agent.py'):
                (repo/'guard/panel'/name).write_bytes(updated.read(name))
        tests('usr-display',offline,'test_usr_backend')
        report['display_candidate']=file_hash(out/DISPLAY)
        tests('candidate',offline,'test_monitor_region','test_monitor_view','test_nanokvm_observer','test_keyboard_state',
              'test_video_window','test_windows_shortcuts','test_host_media','test_host_media_update','test_hid_recovery',
              'test_web_clipboard','test_devices','test_storage_recovery','test_review_guard',
              'test_transfer_catalogue','test_pc_unlock_v5')
        if sys.platform=='win32':
            tests('dispatcher-model',helpers/'mcp_models26.py')
        if not quick:
            for area in ('exchange','web'):
                shutil.copytree(tree/'guard'/area,repo/'guard'/area,dirs_exist_ok=True)
            js={}
            env['TID_TEST_SHIPPED']='R26'
            for script in ('mcp-desktop.mjs','hotkeys.mjs','clipboard.mjs','monitor-menu.cjs','guest-retry.cjs','explorer.cjs'):
                log=run('node','tests/'+script)
                js[script]=log.strip()[:360]
                print(script,'passed',flush=True)
            report['browser']=js
    report['suites']=checks
    report['quick']=quick
    (out/('quick.json' if quick else 'qa.json')).write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
    print('QA completed',flush=True)

if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--base',type=Path,default=BASE)
    args.add_argument('--out',type=Path,required=True)
    args.add_argument('--quick',action='store_true')
    arg=args.parse_args()
    main(arg.out.resolve(),arg.base.resolve(),arg.quick)
