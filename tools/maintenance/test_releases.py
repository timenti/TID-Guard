"""Offline release checks. No device, contacts or real accounts are used."""
from pathlib import Path
import copy,io,json,sys,unittest,zipfile
from unittest.mock import patch
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey,Ed25519PublicKey
from cryptography.hazmat.primitives import serialization
from tempfile import TemporaryDirectory
import release_client as client
import release_shared as r
from update_preference import Preference
from release_public import PUBLIC
from release_signature import SIGNATURE
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.build_update import release,helper,panel_tag
TAG=panel_tag()
CURRENT='v0.9.8'
def entry(tag="v0.9.9"):
    return dict(tag_name=tag,draft=False,prerelease=False,html_url=client.WEB+'tag/'+tag,assets=[
        dict(name=name,state='uploaded',browser_download_url=client.WEB+'download/'+tag+'/'+name)
        for name in (client.ASSET,client.ASSET+'.sig')])
class Releases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw=release(TAG)
    def test_build(self):
        self.assertEqual(self.raw,release(TAG))
        with zipfile.ZipFile(io.BytesIO(self.raw)) as z:
            self.assertEqual({k[8:] for k in z.namelist() if k.startswith('program/')},r.KEYS|{'panel/wifi_panel.py','panel/wifi_link.py','guard/web/assets/tid-shell.js'})
            self.assertEqual(json.loads(z.read('manifest.json'))['build'],TAG)
        self.assertEqual(helper(),helper())

    def test_screen_in_the_same_archive(self):
        with zipfile.ZipFile(io.BytesIO(self.raw)) as z:
            meta=json.loads(z.read('manifest.json'))
            self.assertEqual(len(meta['after']),36)
            changed={k for k in meta['after'] if meta['before'][k]!=meta['after'][k]}
            self.assertIn('panel/preferences.py',changed)
            if TAG=='v0.9.10-beta.1':
                self.assertEqual(changed,{'panel/preferences.py','panel/home_loop.py','panel/wifi_panel.py','panel/wifi_link.py','portable/base-deps.json','guard/web/assets/tid-shell.js'})
            if TAG=='v0.9.9':
                self.assertEqual(changed,{'panel/wifi_check.py','portable/base-deps.json','panel/home_loop.py',
                              'panel/preferences.py','panel/clockface.py','panel/home25.py','panel/wifi_status.py','portable/registration.py'})
            self.assertEqual(z.read('program/panel/screen.py'),
                             (Path(__file__).parents[2]/'guard/panel/screen.py').read_bytes())
            older={**meta['before'],'panel/screen.py':'1ec532833e275e03fe6bfa8e54e952277ddf0cd2522e47d78aa6fc2b2f8912dd'}
            with self.assertRaises(ValueError):
                r.check_baseline(TAG,older,meta['before'])
            for k in r.KEYS:
                with self.assertRaises(ValueError):
                    r.check_baseline(TAG,{**older,k:'1'*64},meta['before'])
            with self.assertRaises(ValueError):
                r.check_baseline('v0.9.6',older,meta['before'])
            with self.assertRaises(ValueError):
                r.check_baseline(TAG,{},{})

    @unittest.skipUnless(sys.platform=='linux','Linux service API')
    def test_local_signed_update(self):
        import release_manager as m
        import os
        if os.geteuid()!=0:self.skipTest('root-owned staging fixture')
        key=Ed25519PrivateKey.generate()
        pub=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
        with TemporaryDirectory() as d,patch.object(m.tx,'STORE',Path(d)),patch.object(m,'PUBLIC',pub),patch.object(m,'beta_enabled',return_value=r.is_beta(TAG)):
            self.assertIsNone(m.local_release(CURRENT))
            inbox=Path(d)/'incoming'
            inbox.mkdir(mode=0o700)
            raw=inbox/client.ASSET
            sig=inbox/(client.ASSET+'.sig')
            raw.write_bytes(self.raw)
            sig.write_bytes(key.sign(r.KEY+self.raw))
            raw.chmod(0o600)
            sig.chmod(0o600)
            self.assertEqual(m.local_release(CURRENT),(TAG,self.raw,sig.read_bytes()))
            self.assertIsNone(m.local_release(TAG))
            self.assertIsNone(m.local_release('v9999.9999.9999'))
            with patch.object(m,'report') as report,patch.object(m,'installed',return_value=CURRENT),patch.object(m.tx,'usr_open'),patch.object(m.client,'latest',side_effect=AssertionError):
                m.run('check','',None)
                report.assert_called_with('available',TAG)
                with self.assertRaisesRegex(ValueError,'selection changed'):m.run('install','v9.0.0',None)
            raw.write_bytes(self.raw+b'!')
            with self.assertRaises(InvalidSignature):m.local_release(CURRENT)
            raw.chmod(0o644)
            with self.assertRaisesRegex(ValueError,'private package file'):m.local_release(CURRENT)
            raw.unlink()
            raw.symlink_to(sig)
            with self.assertRaisesRegex(ValueError,'private package file'):m.local_release(CURRENT)

    @unittest.skipUnless(sys.platform=='linux','Linux service API')
    def test_frame_matches_running_process(self):
        import release_manager as m
        with TemporaryDirectory() as d,patch.object(m.tx,'ctl',return_value='204'):
            marker=Path(d)/'frame'
            with patch.object(m,'Path',return_value=marker):
                for value in (None,CURRENT+' 204',TAG+' 203'):
                    if value:marker.write_text(value)
                    with self.assertRaisesRegex(ValueError,'panel not ready'):m.panel_started(TAG)
                marker.write_text(TAG+' 204')
                m.panel_started(TAG)

    def test_update_panel_layout_version(self):
        from tools import bundle
        import tomllib
        data=bundle.components(bundle.sources(),bundle.parameters(
            'storage.example.org','192.168.56.1','192.168.56.2'))[0]
        meta=tomllib.loads(data['guard/panel/app.toml'].decode())
        self.assertEqual(meta['application']['version'],TAG[1:])
    def test_catalogue(self):
        self.assertEqual(client.latest(CURRENT,None,lambda *_:r.encode(entry())),'v0.9.9')
        for current in ('v0.9.9','v0.10.0','v1.0.0'):
            self.assertIsNone(client.latest(current,None,lambda *_:r.encode(entry())))
        for change in (dict(prerelease=True),dict(draft=True),dict(html_url=client.WEB+'latest'),dict(assets=[])):
            with self.assertRaises(ValueError):client.latest(CURRENT,None,lambda *_:r.encode(dict(entry(),**change)))
    def test_publisher_signature(self):
        # A development build can run the offline suite before signing.
        # Release packaging must always verify the publisher's signature.
        from release_signature import SIGNED_TAG
        if TAG!=SIGNED_TAG:self.skipTest('pending publisher signature for '+TAG)
        Ed25519PublicKey.from_public_bytes(PUBLIC).verify(SIGNATURE,r.KEY+self.raw)
    def test_signature(self):
        for value in (self.raw[:-1],b'',self.raw+b'test'):
            with self.assertRaises(InvalidSignature):
                client.download(CURRENT,TAG,None,lambda url,*_:SIGNATURE if url.endswith('.sig') else value,beta=r.is_beta(TAG))
        with self.assertRaises(InvalidSignature):
            r.verified(self.raw,SIGNATURE,b'\x31'*32,TAG,{},None)
        # A disposable key signs only this inert fixture. The real client
        # must reject it with the installed trust root.
        sample=b'non-installable test fixture'
        key=Ed25519PrivateKey.generate()
        sig=key.sign(r.KEY+sample)
        fetch=lambda url,*_:sig if url.endswith('.sig') else sample
        with self.assertRaises(InvalidSignature):client.download(CURRENT,TAG,None,fetch,beta=r.is_beta(TAG))
        pub=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
        with patch.object(client,'PUBLIC',pub):
            self.assertEqual(client.download(CURRENT,TAG,None,fetch,beta=r.is_beta(TAG)),(sample,sig))
    def test_rejects_old_versions_and_foreign_redirects(self):
        for tag in (CURRENT,'v0.8.4','v0.8.3','v0.9.2-rc','v0.09.1','latest'):
            with self.assertRaises(ValueError):client.download(CURRENT,tag,None,lambda *_:self.fail())
        for url in ('http://github.com/x','https://example.invalid','https://github.com.other.test/'):
            with self.assertRaises(ValueError):client.allowed(url)
    def test_site(self):
        with TemporaryDirectory() as d:
            folder=Path(d).resolve()
            other=folder/'prefs.json';other.write_bytes(b'local')
            pref=Preference(folder)
            self.assertFalse(pref.read())
            pref.set_enabled(True)
            self.assertTrue(Preference(folder).read())
            self.assertEqual(other.read_bytes(),b'local')
            pref.file.write_bytes(b'unexpected')
            self.assertFalse(pref.read())
    def test_local_scope(self):
        with self.assertRaises(ValueError):
            r.compile_common({},dict.fromkeys(r.KEYS|{'settings/devices'}),TAG)
        for k in r.KEYS:self.assertFalse(k.endswith(('.db','.pem','.key','.env','.dpapi')))
    def test_baseline(self):
        baseline=json.loads((Path(__file__).parent/'release_base.json').read_bytes())
        r.check_baseline(TAG,baseline,baseline)
        changed={**baseline,'panel/home_loop.py':'0'*64}
        with self.assertRaises(ValueError):r.check_baseline(TAG,changed,baseline)
        with patch.object(r,'LEGACY',r.digest(r.encode(changed))):
            r.check_baseline('v0.9.2',changed,baseline)
            with self.assertRaises(ValueError):r.check_baseline('v0.9.3',changed,baseline)
    @unittest.skipUnless(sys.platform=='linux','Linux service API')
    def test_restart_after_guard(self):
        import transaction as t
        # Missing route, then a pending route, then healthy after 57 seconds.
        with patch.object(t,'usr_open'),patch.object(t.time,'sleep') as sleep,patch.object(t,'health',side_effect=[FileNotFoundError()]*7+[RuntimeError('route unsettled')]*12+[None]):
            t.await_restart(t.time.monotonic()+300)
            self.assertEqual(sleep.call_count,19)
        with patch.object(t,'usr_open'),patch.object(t.time,'sleep') as sleep,patch.object(t,'health',side_effect=RuntimeError('offline')):
            with self.assertRaisesRegex(RuntimeError,'offline'):t.await_restart(t.time.monotonic()+105)
            sleep.assert_not_called()
        with patch.object(t,'usr_open',side_effect=[None,RuntimeError('USR closed')]),patch.object(t.time,'sleep') as sleep,patch.object(t,'health',side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(RuntimeError,'USR closed'):t.await_restart(t.time.monotonic()+300)
            sleep.assert_not_called()
    def test_status(self):
        if sys.platform!='linux':self.skipTest('Linux service API')
        import release_manager as m
        with patch.object(m.tx,'usr_open'),patch.object(m.time,'sleep'),patch.object(m,'runner',side_effect=[None,RuntimeError(),None,None,None]) as check:
            self.assertTrue(m.stable('example',float('inf')))
            self.assertEqual(check.call_count,5)

    def _registration(self):
        import types
        with zipfile.ZipFile(io.BytesIO(self.raw)) as z:
            code=z.read('program/portable/registration.py')
            panel=z.read('program/panel/wifi_status.py')
            self.assertIn(code[code.index(b'def _first_registration'):].strip(),panel)
        mod=types.ModuleType('registration')
        exec(compile(code,'registration.py','exec'),mod.__dict__)
        return mod

    def test_hotspot_registration_current_invocation_only(self):
        mod=self._registration()
        props=dict(Id=mod.UNITS[0],ActiveState='active',InvocationID='a'*32)
        event=dict(_SYSTEMD_INVOCATION_ID='a'*32,MESSAGE='Registered tunnel connection',
                   __MONOTONIC_TIMESTAMP='553399977')
        with patch.object(mod,'properties',return_value=props),patch.object(mod.time,'monotonic_ns',return_value=888000000000),patch.object(mod,'_first_registration',return_value=event) as read:
            self.assertTrue(mod.registered_since(539722113))
            command=read.call_args.args[0]
            self.assertIn('-r',command)
            self.assertNotIn('-n',command)
            self.assertIn('_SYSTEMD_INVOCATION_ID='+props['InvocationID'],command)
            for changed in ({'__MONOTONIC_TIMESTAMP':'539722113'},{'__MONOTONIC_TIMESTAMP':'900000000'},
                            {'_SYSTEMD_INVOCATION_ID':'b'*32},{'MESSAGE':'not registered'}):
                read.return_value=dict(event,**changed)
                self.assertFalse(mod.registered_since(539722113))
            props['ActiveState']='inactive'
            read.return_value=event
            self.assertFalse(mod.registered_since(539722113))

    @unittest.skipUnless(sys.platform=='linux','Linux journal pipe')
    def test_bounded_journal(self):
        mod=self._registration()
        def query(script):
            return mod._first_registration([sys.executable,'-IB','-c',script])
        self.assertEqual(query("print('1');print('2')"),1)
        self.assertEqual(query("print('4'*17000)"),{})
        self.assertEqual(query("print('1',end='')"),{})
        self.assertEqual(query("import time;time.sleep(5)"),{})

    @unittest.skipUnless(sys.platform=='linux','Linux service API')
    def test_route_reader_in_transaction(self):
        import types
        code=(Path(__file__).parent/'transaction.py').read_bytes().replace(b'PRODUCT_PLAN=None',b'PRODUCT_PLAN=True')
        tx=types.ModuleType('time_tx')
        exec(compile(code,'transaction.py','exec'),tx.__dict__)
        with zipfile.ZipFile(io.BytesIO(self.raw)) as z:
            manifest=json.loads(z.read('manifest.json'))
        base={k:[v,3,420,0,0,1] for k,v in manifest['before'].items()}
        plan=dict(targets=manifest['after'],base=dict(files=base))
        change=tx.Change(None,plan,None,Path('.'),{})
        self.assertIn('tid-panel',change.services)
        if TAG=='v0.9.10-beta.1':
            self.assertEqual(change.services,['tid-panel','tid-portable','timenti-session-guard'])
            self.assertEqual(set(change.diff),{'panel/preferences.py','panel/home_loop.py','panel/wifi_panel.py','panel/wifi_link.py','portable/base-deps.json','guard/web/assets/tid-shell.js'})
        if TAG=='v0.9.9':
            self.assertEqual(change.services,['tid-panel','tid-portable'])
            self.assertEqual(len(change.diff),8)
        self.assertFalse(change.media)

class Channels(unittest.TestCase):
    def ui(self,folder):
        import types
        ui=types.ModuleType('offline_updater')
        with patch.dict(sys.modules,{'tid_ui':unittest.mock.Mock(),'lcd_engine':unittest.mock.Mock()}):
            exec(compile(Path(__file__).with_name('tid_update_ui.py').read_bytes(),'ui.py','exec'),ui.__dict__)
        ui.STATE=Path(folder).resolve()
        ui.RESULT=ui.STATE/'result'
        ui.start=unittest.mock.Mock()
        return ui

    def test_scrolled_last_action_has_no_empty_group(self):
        with TemporaryDirectory() as folder:
            ui=self.ui(folder)
            page=ui.t.ListPage.return_value
            page.cell.return_value=60
            ui.screen('v0.9.9',prior='v0.9.8',result='current',pos=2)
            self.assertIsNone(ui.t.ListPage.call_args.kwargs['split'])
            self.assertEqual(page.item.call_args.args[1],'undo')
            self.assertEqual(page.item.call_args.kwargs['value'],'0.9.8')

    def test_numeric_precedence(self):
        ordered=['v0.9.9','v0.10.0-beta.1','v0.10.0-beta.2','v0.10.0-beta.10','v0.10.0','v0.10.1-beta.1']
        self.assertEqual(sorted(reversed(ordered),key=client.version),ordered)
        for tag in ['v0.9.9-beta','v1.0.0-beta.0','v01.0.0','v0.9.9-beta.01','v1.0.0-beta.-1','1.2.3','v1.0.0-beta.1+build']:
            with self.assertRaises(ValueError):client.version(tag)

    def test_latest_by_channel_and_untrusted_entries(self):
        def pre(tag,**kw):return dict(entry(tag),prerelease=True,**kw)
        bad=pre('v9.0.3-beta.1')
        bad['assets'][1]['browser_download_url']='https://example.test/other'
        page=[pre('v0.10.0-beta.10'),pre('v0.10.0-beta.2'),pre('v9.0.0-beta.4',draft=True),
              pre('v9.0.0-beta.5',assets=[]),entry('v9.0.0-beta.8'),pre('v9.1.0'),bad]
        fetch=unittest.mock.Mock(side_effect=[r.encode(entry()),r.encode([entry()]*20),r.encode(page)])
        self.assertEqual(client.latest('v0.9.9',None,fetch,beta=True),'v0.10.0-beta.10')
        self.assertIn('page=2',fetch.call_args.args[0])
        fetch=unittest.mock.Mock(return_value=r.encode(entry()))
        self.assertIsNone(client.latest('v0.9.9',None,fetch))
        self.assertEqual(fetch.call_count,1)
        for beta in (True,False):
            fetch=unittest.mock.Mock(side_effect=[r.encode(entry('v0.10.0')),r.encode(page)])
            self.assertEqual(client.latest('v0.10.0-beta.10',None,fetch,beta=beta),'v0.10.0')
        with self.assertRaises(ValueError):client.download('v0.9.9','v0.10.0-beta.3',None,lambda *_:self.fail())

    def test_independent_preferences_and_stale_status(self):
        with TemporaryDirectory() as folder:
            ui=self.ui(folder)
            pref=ui.BetaPreference(ui.STATE)
            auto=Preference(ui.STATE)
            for x in (True,False):
                auto.set_enabled(x)
                for y in (True,False):
                    pref.set_enabled(y)
                    self.assertEqual((auto.read(),pref.read()),(x,y))
            ui.RESULT.write_bytes(r.encode(dict(state='available',tag='v0.10.0-beta.3',stamp=int(ui.time.time()),beta=True)))
            self.assertEqual(ui.read_result(),{})
            pref.set_enabled(True)
            self.assertEqual(ui.read_result()['tag'],'v0.10.0-beta.3')
            pref.file.write_bytes(b'bad')
            self.assertFalse(pref.read())
            self.assertFalse(ui.read_result())

    def test_manual_install_always_requires_fresh_swipe(self):
        for tag,action in [('v0.10.0','review'),('v0.10.0-beta.2','review'),('v0.9.9','restore')]:
            for answer in (None,False,True,'changed','channel'):
                with self.subTest(tag=tag,answer=answer),TemporaryDirectory() as folder:
                    ui=self.ui(folder)
                    preview=r.is_beta(tag)
                    ui.BetaPreference(ui.STATE).set_enabled(preview)
                    current='v0.10.0-beta.2' if action=='restore' else 'v0.9.9'
                    item=dict(tag=tag,stamp=int(ui.time.time()),beta=preview,state='returnable' if action=='restore' else 'available')
                    ui.RESULT.write_bytes(r.encode(item))
                    def swipe(title,subtitle):
                        self.assertIn(tag[1:].replace('-beta.',' Beta '),subtitle)
                        if answer=='changed':ui.RESULT.unlink()
                        if answer=='channel':ui.BetaPreference(ui.STATE).set_enabled(not preview)
                        return answer
                    ui.run(unittest.mock.Mock(side_effect=[action,'back']),current,'manager',swipe if answer is not None else None)
                    if answer is True:ui.start.assert_called_once_with('manager','restore' if action=='restore' else 'install',tag)
                    else:ui.start.assert_not_called()

    def test_local_previous_confirmation(self):
        for result in (False,True,'stale'):
            with TemporaryDirectory() as folder:
                ui=self.ui(folder)
                path=ui.STATE/'updates.previous'
                entry=dict(installed='v0.9.9',before='v0.9.8',folder='change-release-v0.9.9-12345678-'+'0'*12,digest='0'*64)
                path.write_bytes(r.encode(entry))
                self.assertEqual(ui.commands('current',False,'v0.9.8')[-1],'undo')
                self.assertNotIn('undo',ui.commands('checking',True,'v0.9.8'))
                def ask(title,subtitle):
                    self.assertIn('0.9.8',subtitle)
                    if result=='stale':path.unlink()
                    return result
                ui.run(unittest.mock.Mock(side_effect=['undo','back']),'v0.9.9','manager',ask)
                if result is True:ui.start.assert_called_once_with('manager','undo','v0.9.8')
                else:ui.start.assert_not_called()
                path.write_bytes(r.encode(dict(entry,before='v0.9.9-beta.1')))
                self.assertIsNone(ui.previous_entry(ui.STATE,'v0.9.9',False))
                self.assertIsNotNone(ui.previous_entry(ui.STATE,'v0.9.9',True))
                for bad in (dict(before='v0.10.0'),dict(installed='v0.9.8'),dict(folder='../other')):
                    path.write_bytes(r.encode(dict(entry,**bad)))
                    self.assertIsNone(ui.previous_entry(ui.STATE,'v0.9.9',True))

    def test_legacy_panel_uses_swipe_and_fails_closed(self):
        import types
        with TemporaryDirectory() as folder:
            ui=self.ui(folder)
            self.assertIsNone(ui.old_panel_swipe(None,'v0.9.8'))
            touch_ui=types.ModuleType('touch_ui')
            touch_ui.confirm=unittest.mock.Mock(return_value=False)
            def update_settings(nav,display,touch):
                def show():return nav,display,touch
                return show
            show=update_settings(1,2,3)
            show.__qualname__='update_settings.<locals>.show'
            with patch.dict(sys.modules,{'touch_ui':touch_ui}):
                self.assertIsNone(ui.old_panel_swipe(show,'v0.9.9'))
                self.assertFalse(ui.old_panel_swipe(show,'v0.9.8')('a','b'))
                touch_ui.confirm.assert_called_once_with(1,2,3,ui.ui,'a','b',True)

    @unittest.skipUnless(sys.platform=='linux','Linux service API')
    def test_auto_does_not_repeat_returned_version(self):
        import release_manager as m
        with TemporaryDirectory() as d,patch.object(m,'STATE',Path(d)),patch.object(m,'report') as report, \
            patch.object(m,'installed',return_value='v0.9.8'),patch.object(m,'inactive',return_value=True), \
            patch.object(m.tx,'usr_open'),patch.object(m.client,'latest',return_value='v0.9.9'),patch.object(m.client,'download') as get:
            self.assertFalse(m.held('v0.9.8','v0.9.9'))
            m.tx.atomic(Path(d)/'updates.paused-through',b'v0.9.9')
            m.run('auto','',None)
            report.assert_called_with('available','v0.9.9')
            get.assert_not_called()
            self.assertFalse(m.held('v0.9.8','v0.9.10'))
            with patch.object(m,'local_release',return_value=None):
                get.side_effect=ValueError('manual retry reached download')
                with self.assertRaisesRegex(ValueError,'manual retry'):m.run('install','v0.9.9',None)

    def test_beta_enrolment_and_notes(self):
        with TemporaryDirectory() as folder:
            ui=self.ui(folder)
            for value in (False,True):
                ui.run(unittest.mock.Mock(side_effect=['beta','back']),'v0.9.9','manager',lambda *_:value)
                self.assertEqual(ui.beta_enabled(ui.STATE),value)
            ui.start.assert_called_once_with('manager','check')
            tag='v0.10.0-beta.2'
            self.assertEqual(ui.title(tag),'0.10.0 Beta')
            self.assertEqual(ui.link(ui.record(tag)),client.WEB+'tag/'+tag)
            with self.assertRaises(ValueError):ui.link(dict(ui.record(tag),prerelease=False))
            ui.run(unittest.mock.Mock(side_effect=['beta','back']),tag,'manager',lambda *_:self.fail())
            self.assertFalse(ui.beta_enabled(ui.STATE))

    def test_signed_multi_base_and_explicit_return(self):
        from tools.prepare_update_bases import prepare
        from tools import bundle
        from tools.build_update import path
        key=Ed25519PrivateKey.generate()
        pub=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
        files=bundle.components(bundle.sources(),bundle.parameters('storage.example.org','192.168.56.1','192.168.56.2'))[0]
        with zipfile.ZipFile(io.BytesIO(release(TAG))) as z:
            source={name:z.read(name) for name in z.namelist()}
        manifest=json.loads(source['manifest.json'])
        # This fixture intentionally exercises historical schema 1 / 2.
        for k in set(manifest['before'])-r.KEYS:
            source.pop('program/'+k)
            source.pop('return/'+k,None)
            for name in ('before','after'):manifest[name].pop(k)
        manifest.pop('introduced',None)
        manifest.pop('engine',None)
        source.pop('support/updater.pyz',None)
        def fixture(tag,base=None,others=()):
            entries=dict(source)
            name='program/panel/preferences.py'
            entries[name]=entries[name].replace(("RELEASE='"+TAG+"'").encode(),("RELEASE='"+tag+"'").encode())
            after=dict(manifest['after'])
            after['panel/preferences.py']=r.digest(entries[name])
            meta=dict(manifest,build=tag,before=base or manifest['before'],after=after,schema=1)
            meta.pop('compatible',None)
            if others:meta.update(schema=2,compatible={t:r.digest(r.encode(b)) for t,b in others})
            entries['manifest.json']=r.encode(meta)
            raw=r.packed(entries)
            return (raw,key.sign(r.KEY+raw)),after
        stable='v0.9.9'
        first='v0.10.0-beta.1'
        third='v0.10.0-beta.3'
        final='v0.10.0'
        target,base=fixture(stable)
        beta1,h1=fixture(first,base)
        beta3,h3=fixture(third,base,[(first,h1)])
        public,_=fixture(final,base,[(first,h1),(third,h3)])
        with TemporaryDirectory() as folder:
            paths=[]
            for tag,(raw,sig) in ((stable,target),(first,beta1),(third,beta3)):
                f=Path(folder)/(tag+'.zip')
                paths.append(f)
                f.write_bytes(raw)
                f.with_suffix('.zip.sig').write_bytes(sig)
            before,info=prepare(final,paths[0],paths[1:],pub)
            self.assertEqual((before,info['sources']),(base,{first:r.digest(r.encode(h1)),third:r.digest(r.encode(h3))}))
            paths[1].write_bytes(b'corrupt')
            with self.assertRaises(InvalidSignature):prepare(final,paths[0],paths[1:],pub)
        installed={k:files[path(k)] for k in r.KEYS}
        for k in json.loads(installed['portable/base-deps.json']):
            installed['panel/'+k]=files['guard/panel/'+k]
        with zipfile.ZipFile(io.BytesIO(target[0])) as z:
            for k in r.KEYS:
                if k not in r.ORIGINS and k!=r.TRANSFER:installed[k]=z.read('program/'+k)
        installed[r.TRANSFER]=source['program/'+r.TRANSFER].replace(r.LOCAL,b'USB_ADDRESS = "192.168.56.1"\nUSB_SUBNET = ipaddress.ip_network("192.168.56.0/24")')
        originals=dict(installed)
        def inv():return dict(schema=1,links=[],files={k:[r.digest(b),len(b),420,0,0,1] for k,b in installed.items()})
        def install(blob,tag):
            installed.update(r.verified(*blob,pub,tag,inv(),installed.__getitem__))
            for k in [r.TRANSFER,*r.ORIGINS]:self.assertEqual(originals[k],installed[k])
        install(beta1,first)
        with self.assertRaises(ValueError):install(target,stable)
        install(beta3,third)
        current=dict(installed)
        with self.assertRaises(ValueError):r.verified_return(target,beta1,pub,stable,first,inv(),installed.__getitem__)
        wrong,_=fixture('v0.9.8')
        with self.assertRaises(ValueError):r.verified_return(wrong,beta3,pub,'v0.9.8',third,inv(),installed.__getitem__)
        installed.update(r.verified_return(target,beta3,pub,stable,third,inv(),installed.__getitem__))
        self.assertEqual(installed,originals)
        installed.update(current)
        installed['panel/clockface.py']+=b'\n'
        with self.assertRaises(ValueError):install(public,final)
        installed.update(current)
        install(public,final)
        self.assertIn(("RELEASE='"+final+"'").encode(),installed['panel/preferences.py'])

class ClockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import types
        from tools import bundle
        # Run the actual panel from the assembled component. Never load a
        # hardware driver or run the time service during these tests.
        data=bundle.components(bundle.sources(),bundle.parameters(
            'storage.example.org','192.168.56.1','192.168.56.2'))[0]
        from PIL import Image
        cls.p=types.ModuleType('clock_test')
        with patch.dict(sys.modules,{'panel':unittest.mock.Mock(),'tid_ui':unittest.mock.Mock(),
                    'lcd_engine':unittest.mock.Mock(canvas=lambda:Image.new('RGB',(320,172))),
                    'touch_ui':unittest.mock.Mock()}):
            exec(compile(data['guard/panel/preferences.py'],'preferences.py','exec'),cls.p.__dict__)
    def test_clock_alerts_only_after_grace_and_clear_after_sync(self):
        p=self.p
        w=p.ClockWatch()
        with patch.object(p,'_health',w),patch.object(p,'_time_allowed',return_value=True),patch.object(p,'_chrony',return_value=None) as request:
            b=p.NoticeBook({})
            w.poll(0,None)
            w.poll(14,None)
            b.refresh(('unknown','off','wait'))
            self.assertIsNone(b.slot())
            w.poll(15,None)
            b.refresh(('unknown','off','wait'))
            self.assertEqual(b.slot(),'network')
            w.poll(16,'wlan')
            b.refresh(('direct','off','ok'))
            self.assertIsNone(b.slot())
            w.poll(28,'wlan')
            b.refresh(('direct','off','ok'))
            self.assertEqual(b.slot(),'time')
            request.return_value=(p.time.time(),.01)
            w.poll(63,'wlan')
            b.refresh(('direct','off','ok'))
            self.assertIsNone(b.slot())

    def test_disabled_auto_schedule_only_checks_metadata(self):
        import types
        ui=types.ModuleType('offline_updater')
        with patch.dict(sys.modules,{'tid_ui':unittest.mock.Mock(),'lcd_engine':unittest.mock.Mock()}):
            exec(compile(Path(__file__).with_name('tid_update_ui.py').read_bytes(),'ui.py','exec'),ui.__dict__)
        with TemporaryDirectory() as td,patch.object(Path,'is_file',return_value=True),patch.object(ui,'start') as start,patch.object(ui,'read_result',return_value={}):
            ui.AUTO=Preference(Path(td).resolve())
            ui.IDLE=Path(td)/'idle'
            ui.IDLE.write_bytes(b'idle')
            for n in range(60):ui.idle(n,True,CURRENT,None)
            start.assert_not_called()
            self.assertFalse(ui.IDLE.exists())
            for n in range(60,121):ui.idle(n,True,CURRENT,None)
            start.assert_called_once_with(None,'notice')
            self.assertFalse(ui.IDLE.exists())
            ui.idle(122,False,CURRENT,None)
            ui.idle(722,True,CURRENT,None)
            start.assert_called_once_with(None,'notice')
            with patch.object(Path,'is_file',return_value=False):
                for n in range(4000,4065):ui.idle(n,True,CURRENT,None)
            start.assert_called_once_with(None,'notice')
            self.assertFalse(ui.IDLE.exists())

    def test_release_dot_only_clears_on_its_own_page(self):
        import types
        from unittest.mock import Mock
        p=self.p
        ui=types.ModuleType('offline_updater')
        with patch.dict(sys.modules,{'tid_ui':Mock(),'lcd_engine':Mock()}):
            exec(compile(Path(__file__).with_name('tid_update_ui.py').read_bytes(),'ui.py','exec'),ui.__dict__)
        with TemporaryDirectory() as td,patch.dict(sys.modules,{'lcd_engine':Mock(),'wifi_link':Mock(),'lcd_route':Mock()}),patch.object(p,'updates_module',return_value=ui),patch.object(p,'PATH',Path(td)/'prefs'),patch.object(p,'level',return_value=64):
            ui.STATE=Path(td).resolve()
            ui.RESULT=ui.STATE/'result'
            ui.screen=Mock(return_value=(None,[('back',()),('review',())]))
            import wifi_link
            wifi_link.Wifi.return_value.home.return_value=('Lab',3)
            cfg=dict(p.DEFAULT)
            b=p.NoticeBook(cfg,ui)
            tag='v999.0.0'
            ui.RESULT.write_text(json.dumps(dict(state='available',tag=tag,stamp=int(p.time.time()))))
            b.refresh(('lost','auto','fault'))
            with patch.object(p,'choose_row',return_value='back'):
                p.settings(None,None,None,None,cfg,{},b)
            self.assertEqual(b.mark('updates'),'new')
            with patch.object(p,'choose_row',side_effect=['updates','back','back']):
                p.settings(None,None,None,None,cfg,{},b)
            self.assertIsNone(b.mark('updates'))
            self.assertEqual(b.slot(),'network')
            self.assertEqual(p.load()['seen'],{'updates':tag})
            b.refresh(('direct','off','ok'))
            self.assertIsNone(b.slot())

    def test_panel_intro_loop(self):
        from PIL import ImageChops
        view=self.p.UpdateView(None)
        first=view.splash(0)
        self.assertEqual(first.size,(320,172))
        self.assertEqual(first,view.splash(view.period))
        self.assertNotEqual(first,view.splash(.5))
        self.assertIsNone(first.crop((0,0,320,42)).getbbox())
        self.assertIsNone(first.crop((0,130,320,172)).getbbox())
        frames=set()
        mark=(92,0,228,172)
        prev=None
        for i in range(round(60*view.period)):
            current=view.splash(i/60)
            self.assertEqual(current.crop(mark),first.crop(mark))
            self.assertTrue(current.crop((0,0,92,172)).getbbox())
            self.assertTrue(current.crop((228,0,320,172)).getbbox())
            frames.add(r.digest(current.tobytes()))
            if prev is not None:
                self.assertIsNotNone(ImageChops.difference(prev,current).getbbox())
            prev=current
        self.assertEqual(len(frames),240)

    def test_update_overlay_with_original_loader(self):
        from types import SimpleNamespace
        import time
        state={}
        # 0.9.2 exposes LABELS and read_result, but no version regexp.
        loader=SimpleNamespace(LABELS={'applying':'','verifying':''},read_result=lambda:state)
        view=self.p.UpdateView(loader)
        state.update(state='installed',tag=CURRENT)
        self.assertIsNone(view.observe(1))
        state.update(state='applying',tag=TAG)
        self.assertEqual(view.observe(2),('applying',TAG))
        state.update(state='verifying',tag='invalid')
        self.assertEqual(view.observe(2.3),('verifying',''))
        state.update(state='installed',tag=TAG)
        self.assertEqual(view.observe(2.6),('installed',TAG))
        self.assertFalse(view.active)
        self.assertIsNone(view.observe(5.1))
        state.update(state='applying',stamp=int(time.time())+600)
        self.assertIsNone(view.observe(6))
        state.update(state='applying',stamp=int(time.time()))
        self.assertEqual(view.observe(7),('applying',TAG))
        state.update(state='failed')
        self.assertEqual(view.observe(7.3),('failed',TAG))
        self.assertNotIn('failed',view.milestones)
        self.assertNotIn('returning',view.milestones)
        self.assertEqual(view.milestones['installed'],max(view.milestones.values()))

    def test_rejoining_progress_and_brief_status_gap(self):
        from types import SimpleNamespace
        state=dict(state='applying',tag=TAG)
        view=self.p.UpdateView(SimpleNamespace(LABELS={'applying':'apply'},read_result=lambda:dict(state)))
        self.assertEqual(view.observe(1),('applying',TAG))
        state.clear()
        self.assertEqual(view.observe(1.3),('applying',TAG))
        self.assertIsNone(view.observe(1.8))
        self.assertFalse(view.active)
        state.update(state='installed',tag=TAG)
        self.assertIsNone(view.observe(3))
    def test_tracking(self):
        p=self.p
        line='C0000201,192.0.2.1,2,100.500,0.02,0,0,0,0,0,0.2,0.01,8,Normal'
        self.assertTrue(p._valid_clock(p._clock_sample(line),101,30))
        self.assertFalse(p._valid_clock(p._clock_sample(line),132,30))
        self.assertFalse(p._valid_clock(p._clock_sample(line),90,30))
        self.assertFalse(p._valid_clock(p._clock_sample(line.replace('0.02','-7200')),101,30))
        self.assertFalse(p._valid_clock(p._clock_sample(line.replace('0.01','2.3')),101,30))
        for bad in (line.replace('Normal','Not synchronised'),line.replace('C0000201','7F7F0101'),line.replace(',2,',',16,')):
            self.assertIsNone(p._clock_sample(bad))
        for bad in ('',line.replace('0.02','nan'),line.replace('0.2,0.01','inf,0.01'),line+',x',line+'\\n'+line):
            with self.assertRaises(ValueError):p._clock_sample(bad)
    def test_sync(self):
        p=self.p
        def probe(after,allowed=True):
            from unittest.mock import Mock
            stop=Mock()
            stop.is_set.return_value=False
            stop.wait.side_effect=[False,False,True]
            with patch.object(p,'_time_allowed',return_value=allowed),patch.object(p,'time') as clock,patch.object(p,'_chrony',side_effect=[None,*after]) as calls:
                clock.monotonic.return_value=5
                clock.time.return_value=105
                result=p._measure_clock((100,.02),stop,Mock())
                self.assertEqual(calls.call_count,3 if allowed else 0)
                return result
        self.assertEqual(probe([(100,.02),(104,.05)]),'updated')
        self.assertEqual(probe([(100,.02),(100,.02)]),'ok')
        self.assertEqual(probe([None,(104,5400.)]),'adjusting')
        self.assertEqual(probe([OSError(),(50,.01)]),'timeout')
        self.assertEqual(probe([],False),'blocked')
    def test_isolation_and_failure(self):
        import threading,subprocess
        p=self.p
        with patch.object(p,'_time_allowed',return_value=False),patch.object(p.os,'access',return_value=True),patch.object(subprocess,'run') as call:
            with self.assertRaises(PermissionError):p._chrony(True)
            call.assert_not_called()
        with patch.object(p,'_time_allowed',return_value=True),patch.object(p.os,'access',return_value=True),patch.object(subprocess,'run') as call:
            call.return_value.stdout=b'501 Not authorised'
            with self.assertRaises(ValueError):p._chrony(True)
            self.assertEqual(call.call_args.args[0],['/usr/bin/chronyc','burst','4/4'])
            self.assertLessEqual(call.call_args.kwargs['timeout'],2)
        with patch.object(p,'_time_allowed',side_effect=[True,False]),patch.object(p,'_route_key',return_value='net'),patch.object(p,'_chrony') as read:
            stop=unittest.mock.Mock()
            stop.is_set.return_value=stop.wait.return_value=False
            self.assertEqual(p._measure_clock(None,stop,None),'blocked')
            self.assertEqual(read.call_args_list,[unittest.mock.call('onoffline'),unittest.mock.call('refresh'),unittest.mock.call(True)])
        with patch.object(p,'_time_allowed',return_value=True),patch.object(p,'_chrony') as read:
            stop=threading.Event()
            stop.set()
            self.assertEqual(p._measure_clock(None,stop,None),'cancelled')
            read.assert_not_called()
    def test_sync_menu(self):
        import threading
        p=self.p
        frames=[]
        def pick(*args,**kw):
            self.assertEqual(args[4:6],('Дата и время',[('zone',)]))
            for _ in range(150):
                changed=kw['updates'](None,0)
                if changed:
                    self.assertEqual(changed,([('zone',),('sync',)],0))
                    frames.append(kw['repaint']()[1])
                    return 'back' if len(frames)==2 else 'sync'
                threading.Event().wait(.01)
            self.fail('missing live menu transition')
        with patch.object(p,'choose_row',side_effect=pick),patch.object(p,'_route_key',return_value='net'),patch.object(p,'_time_allowed',return_value=True),patch.object(p,'_chrony',return_value=None),patch.object(p,'_measure_clock',return_value='updated') as sync:
            p.time_settings(None,None,None,None,{})
            sync.assert_called_once()
            self.assertEqual(frames,['unknown','updated'])
        with patch.object(p,'updates_module',return_value=None):
            self.assertEqual([r[0] for r in p.settings_rows(p.DEFAULT,'','',64)].count('time'),1)


    def test_manual_sync_offline_and_late_clock_jump(self):
        p=self.p
        stop=unittest.mock.Mock()
        stop.is_set.return_value=stop.wait.return_value=False
        with patch.object(p,'_time_allowed',return_value=True),patch.object(p,'_route_key',return_value=None) as route,patch.object(p,'_chrony') as read,patch.object(p,'time') as clock:
            clock.monotonic.return_value=1
            self.assertEqual(p._measure_clock(None,stop,None),'offline')
            read.assert_not_called()
            route.return_value='wifi'
            clock.time.return_value=5000
            read.side_effect=[None,None,None,None,(4999.8,.05)]
            self.assertEqual(p._measure_clock(None,stop,None),'updated')
            self.assertEqual(read.call_count,5)

    def test_hotspot_after_cold_boot(self):
        p=self.p
        w=p.ClockWatch()
        route=('wlan0','gw')
        server_time=1798608000.
        samples=[None,None,(server_time,.061)]
        def chrony(mode=False):
            if not mode:return samples.pop(0)
        call=unittest.mock.call
        with patch.object(p,'_time_allowed',return_value=True),patch.object(p,'time') as clock,patch.object(p,'_chrony',side_effect=chrony) as read:
            clock.time.return_value=server_time-3820.71
            for tick in range(541):w.poll(tick,None)
            read.assert_not_called()
            w.poll(541,route)
            self.assertEqual(read.call_args_list,[call(),call('onoffline'),call('refresh'),call(True)])
            w.poll(542,route)
            w.poll(547,None)
            w.poll(548,route)
            self.assertEqual(read.call_count,4)
            w.poll(549,route)
            self.assertEqual(read.call_count,8)
            clock.time.return_value=server_time+.05
            w.poll(561,route)
            w.poll(562,route)
            w.poll(3600,route)
            self.assertEqual(read.call_count,9)
            self.assertEqual(samples,[])

    def test_route_and_no_burst_storm(self):
        p=self.p
        def row(dev,dst='00000000',flags='0003'):
            return f'{dev} {dst} AABBCCDD {flags} 0 0 0 00000000'
        text='Iface\n'+row('usb0')+'\n'+row('wlan0','ABFFFFFF')+'\n'+row('eth0',flags='0000')
        with patch.object(Path,'read_text',return_value=text) as read:
            self.assertIsNone(p._route_key())
            read.return_value+='\n'+row('wlan0')
            self.assertEqual(p._route_key(),('wlan0','AABBCCDD'))
        w=p.ClockWatch()
        with patch.object(p,'_time_allowed',return_value=False) as allowed,patch.object(p,'_chrony',return_value=None) as request:
            w.poll(0,'link')
            request.assert_not_called()
            allowed.return_value=True
            with p._CLOCK_LOCK:w.poll(1,'link')
            request.assert_not_called()
            for now in range(2,10000):w.poll(now,'link')
            self.assertEqual(request.call_args_list.count(unittest.mock.call(True)),len(w.RETRY)+1)

    def test_chronyc_arguments_and_partial_failure(self):
        p=self.p
        with patch.object(p,'_time_allowed',return_value=True) as allowed,patch.object(p.os,'access',return_value=True),patch.object(p.subprocess,'run') as run:
            run.return_value.stdout=b'200 OK\n'
            p._request_samples(None)
            self.assertEqual([x.args[0][1:] for x in run.call_args_list],[['onoffline'],['refresh'],['burst','4/4']])
            run.reset_mock()
            run.side_effect=[OSError(),OSError(),unittest.mock.Mock(stdout=b'200 OK')]
            p._request_samples(None)
            self.assertEqual(run.call_count,3)
            run.reset_mock()
            allowed.side_effect=[True,False]
            run.side_effect=None
            with self.assertRaises(PermissionError):p._request_samples(None)
            self.assertEqual(run.call_count,1)
            with self.assertRaises(ValueError):p._chrony('arbitrary')

    def test_display_zone_choice_and_persistence(self):
        import types
        from datetime import datetime,timezone
        p=self.p
        face=types.SimpleNamespace(ZONE=timezone.utc,clock=unittest.mock.Mock())
        with TemporaryDirectory() as td,patch.object(p,'PATH',Path(td)/'prefs.json'),patch.dict(sys.modules,{'clockface':face}),patch.object(p,'_chrony') as request:
            cfg=dict(p.DEFAULT,level=67,delay=4)
            expected=dict(cfg,zone='UTC+05:45')
            with patch.object(p,'choose_row',side_effect=['offset','UTC+05:45']):
                self.assertEqual(p.zone_menu(None,None,None,None,{},cfg),'saved')
            self.assertEqual(p.load(),expected)
            self.assertEqual(datetime.fromtimestamp(23*3600,face.ZONE).strftime('%d %H:%M'),'02 04:45')
            p.apply_zone(cfg)
            face.clock.cache_clear.assert_called_once()
            with patch.object(p,'choose_row',side_effect=['offset','back','back']):
                self.assertIsNone(p.zone_menu(None,None,None,None,{},cfg))
            self.assertEqual(p.load(),expected)
            with patch.object(p,'choose_row',return_value='UTC+00:00'),patch.object(p.os,'replace',side_effect=OSError()):
                self.assertEqual(p.zone_menu(None,None,None,None,{},cfg),'zone_error')
            self.assertEqual(p.load(),expected)
            request.assert_not_called()
            p.PATH.write_text('{"zone":"../../localtime","delay":3}')
            self.assertEqual(p.load(),dict(p.DEFAULT,delay=3))

    def test_zone_range_and_seasonal_time(self):
        from datetime import datetime,timedelta
        p=self.p
        for n in range(-720,841,15):
            self.assertEqual(p.zone_info(p.offset_name(n)).utcoffset(None),timedelta(minutes=n))
        for name in ('UTC+14:15','UTC-13:00','UTC-00:00','UTC+00:05','../localtime','/UTC','Asia/../UTC','Etc/UTC','Europe/'):
            self.assertIsNone(p.zone_info(name))
        self.assertEqual(datetime(2026,1,1,tzinfo=p.display_zone({})).utcoffset(),timedelta(hours=3))
        if 'Europe/Berlin' in p._cities():
            zone=p.zone_info('Europe/Berlin')
            self.assertEqual([datetime(2026,m,1,tzinfo=zone).utcoffset() for m in (1,7)],[timedelta(hours=1),timedelta(hours=2)])

    def test_live_status_recovers_without_touch(self):
        import threading
        p=self.p
        clock=unittest.mock.Mock()
        clock.monotonic.return_value=0.
        clock.time.return_value=102.
        def pick(*args,**kw):
            for _ in range(200):
                kw['updates'](None,0)
                state=kw['repaint']()[1]
                if state=='unknown':clock.monotonic.return_value=4.
                if state=='ok':return 'back'
                threading.Event().wait(.005)
            self.fail('Late correction invisible')
        with patch.object(p,'choose_row',side_effect=pick),patch.object(p,'_route_key',return_value='net'),patch.object(p,'_time_allowed',return_value=True),patch.object(p,'time',clock),patch.object(p,'_chrony',side_effect=[None,(101.,.12)]) as read:
            p.time_settings(None,None,None,None,{},dict(p.DEFAULT))
            self.assertEqual(read.call_args_list,[unittest.mock.call(),unittest.mock.call()])

    def test_display_probe_tracks_actual_owner(self):
        import types
        f=Path(__file__).parents[2]/'guard/panel/wifi_check.py'
        w=types.ModuleType('check_test')
        w.__file__=str(f)
        exec(compile(f.read_bytes(),str(f),'exec'),w.__dict__)
        with patch.object(Path,'read_text') as cg,patch.object(w.subprocess,'run') as proc:
            proc.return_value.stdout=b'["ok","ok"]'
            for unit in ('tid-panel','kvmcomm','other','kvmcomm.service/bad'):
                cg.return_value='0::/system.slice/'+unit+'.service\n'
                self.assertEqual(w.run_check(0),('ok','ok'))
                owner=unit if unit=='kvmcomm' else 'tid-panel'
                args=proc.call_args.args[0]
                for dep in ('PartOf','After','Requisite'):self.assertIn(dep+'='+owner+'.service',args)
                for prop in ('IPAddressDeny=any','IPAddressAllow=localhost','NoNewPrivileges=yes','DynamicUser=yes','CapabilityBoundingSet='):
                    self.assertIn(prop,args)
                w.run_check(0,True)
                self.assertIn('Requisite=tid-panel.service',proc.call_args.args[0])
            for bad in (b'',b'{}',b'{"ok":1,"no":1}',b'["ok","bad"]'):
                proc.return_value.stdout=bad
                with self.assertRaises(ValueError):w.run_check(0)

class LcdStart(unittest.TestCase):
    """Only the timing and ownership protocol. No real process signals."""
    def setUp(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from guard.panel import screen
        self.s = screen
        stack = ExitStack()
        self.addCleanup(stack.close)
        def fake(name, **kwargs):
            return stack.enter_context(patch.object(screen, name, **kwargs))
        fake('owner',new=Path(stack.enter_context(TemporaryDirectory()))/'owner')
        self.os=fake('os')
        self.clock=fake('time')
        self.now=0
        def sleep(seconds):self.now+=seconds
        self.clock.monotonic.side_effect=lambda:self.now
        self.clock.sleep.side_effect=sleep
        import subprocess
        sub=fake('subprocess')
        sub.run.return_value.stdout='12'
        sub.run.return_value.returncode=0
        sub.SubprocessError=subprocess.SubprocessError
        fake('signal',new=SimpleNamespace(SIGSTOP=1,SIGCONT=2,SIGTERM=3))
        self.paused=False
        def signal(pid,action):self.paused=action==1
        self.os.kill.side_effect=signal
        def at_exec(*args):self.paused_at_exec=self.paused
        self.os.execv.side_effect=at_exec
        fake('RUN',new=screen.owner.parent)
        fake('ISOLATION',new=screen.RUN/'isolation')
        fake('RESULT',new=screen.RUN/'release-status.json')
        fake('POWER',new=screen.RUN/'bl_power')
        fake('FRAME',new=screen.RUN/'fbname')
        self.identity=fake('identity',side_effect=lambda pid:('start','T' if self.paused else 'R'))
        self.free=fake('free',return_value=True)

    def _boot(self):
        self.os.environ={'INVOCATION_ID':'unit'}
        self.s.ISOLATION.write_bytes(b'local-open-v1\n')
        self.s.POWER.write_text('0')
        return self.s.RUN/self.s.COVER

    def test_boot_light_until_first_frame(self):
        marker=self._boot()
        self.assertTrue(self.s.cover_start())
        self.assertEqual(self.s.POWER.read_text(),'4')
        self.s.POWER.write_text('0')
        self.s.display_wait(.18)
        self.assertEqual(self.s.POWER.read_text(),'4')
        self.s.reveal()
        self.assertEqual(self.s.POWER.read_text(),'0')
        self.assertFalse(marker.exists())
        self.s.POWER.write_text('4')
        self.s.reveal('timer')
        self.assertEqual(self.s.POWER.read_text(),'4')

    def test_boot_light_safety(self):
        marker=self._boot()
        self.s.subprocess.run.return_value.returncode=1
        self.assertFalse(self.s.cover_start())
        self.assertFalse(marker.exists())
        self.assertEqual(self.s.POWER.read_text(),'0')
        self.s.subprocess.run.return_value.returncode=0
        self.s.POWER.write_text('4')
        self.assertFalse(self.s.cover_start())
        self.assertEqual(self.s.POWER.read_text(),'4')
        self.s.POWER.write_text('0')
        self.s.FRAME.touch()
        self.assertFalse(self.s.cover_start())
        self.s.FRAME.unlink()
        self.now=60
        self.assertFalse(self.s.cover_start())
        self.now=0
        self.s.ISOLATION.write_bytes(b'closed')
        self.assertFalse(self.s.cover_start())
        self.assertEqual(self.s.POWER.read_text(),'0')
        self.assertFalse(marker.exists())

    def test_boot_release_paths(self):
        for reason in ('timer','stop','isolation','exec'):
            marker=self._boot()
            if reason=='exec':
                with patch.object(self.s,'take_display',side_effect=RuntimeError):
                    with self.assertRaises(RuntimeError):self.s.enter()
            else:
                self.assertTrue(self.s.cover_start())
                if reason=='timer':self.s.reveal('timer')
                elif reason=='stop':self.s.release()
                else:
                    self.s.ISOLATION.write_bytes(b'closed')
                    self.s.display_wait(.13)
            self.assertEqual(self.s.POWER.read_text(),'0')
            self.assertFalse(marker.exists())

    def _early(self):
        self._boot().write_bytes(b'0')
        (self.s.RUN/'tid-usr').mkdir()
        (self.s.RUN/'tid-usr/permit').touch()
        self.s.FRAME.write_text('fb_jd9853')

    def test_require_complete_desk(self):
        self._early()
        self.os.listdir.return_value=['0','1','2','3']
        self.os.readlink.side_effect=lambda name:('/dev/fb0' if name[-1]=='3' else '/dev/input/event'+name[-1])
        def probe(line):
            with patch('builtins.open',side_effect=[io.BytesIO(b'line /dev/fb0\n'),io.BytesIO(line)]):
                return self.s._desk_ready(12)
        self.assertTrue(probe(b' gpio-98 ( |LinuxKeyMonitor3 ) in  hi\n'))
        self.assertFalse(probe(b' gpio-98 ( |LinuxKeyMonitor3 ) in  lo\n'))
        self.os.listdir.return_value=['0','2','3']
        self.assertFalse(probe(b' gpio-98 ( |LinuxKeyMonitor3 ) in  hi\n'))

    def test_early_enter(self):
        from unittest.mock import Mock
        self._early()
        app=Mock()
        app.main.return_value=0
        with patch.object(sys,'argv',[]),patch.object(self.s,'_desk_ready',return_value=True):
            with self.assertRaises(SystemExit) as result:self.s.take_display(app)
        self.assertEqual(result.exception.code,0)
        self.assertLess(self.now,.4)
        self.assertTrue(self.paused and self.s.owner.exists())
        self.os.execv.assert_not_called()
        app.main.assert_called_once_with()

    def test_early_failure_releases(self):
        from unittest.mock import Mock
        self._early()
        app=Mock()
        app.main.side_effect=RuntimeError('app failure')
        with patch.object(sys,'argv',[]),patch.object(self.s,'_desk_ready',return_value=True):
            with self.assertRaisesRegex(RuntimeError,'app failure'):self.s.take_display(app)
        self.assertFalse(self.paused or self.s.owner.exists())

    def test_uncertain_desk_waits(self):
        self._early()
        with patch.object(self.s,'_desk_ready',return_value=False):
            self.s.ready_display(True)
        self.assertGreaterEqual(self.now,3)

    def test_prepared_without_permission_uses_normal_path(self):
        self._early()
        (self.s.RUN/'tid-usr/permit').unlink()
        self.s.take_display(object())
        self.assertGreaterEqual(self.now,3)
        self.os.execv.assert_called_once()

    def test_keep_backlight_until_driver(self):
        self._boot()
        def tick(delay):
            self.assertEqual(self.s.POWER.read_text(),'0')
            self.now+=delay
            if self.now>=17:self.s.FB_CORE.touch()
        self.clock.sleep.side_effect=tick
        with patch.object(self.s,'FB_CORE',self.s.RUN/'core'):
            self.assertTrue(self.s.cover_start(wait_panel=True))
        self.assertGreaterEqual(self.now,17)
        self.assertLess(self.now,17.05)
        self.assertEqual(self.s.POWER.read_text(),'4')
        self.s.reveal('timer')
        self.assertEqual(self.s.POWER.read_text(),'0')

    def test_no_driver_no_dark(self):
        self._boot()
        with patch.object(self.s,'FB_CORE',self.s.RUN/'core'):
            self.assertFalse(self.s.cover_start(wait_panel=True))
        self.assertEqual(self.s.POWER.read_text(),'0')
        self.assertFalse((self.s.RUN/self.s.COVER).exists())

    @unittest.skipUnless(sys.platform=='linux','Directory sync on Linux')
    def test_once_consumed_before_any_module(self):
        import os
        if os.geteuid()!=0:self.skipTest('root-owned test directory')
        marker=self.s.RUN/'test'
        with patch.object(self.s,'DRIVER_TEST',marker),patch.object(self.s,'os',os):
            self.assertFalse(self.s._take_test())
            marker.write_bytes(b'desk-once-098\n')
            marker.chmod(0o600)
            self.assertTrue(self.s._take_test())
            self.assertFalse(self.s._take_test())
            self.assertFalse(marker.exists())
            marker.write_bytes(b'invalid')
            self.assertFalse(self.s._take_test())
            marker.write_bytes(b'desk-once-098\n')
            with patch.object(os,'fsync',side_effect=OSError):
                self.assertFalse(self.s._take_test())
            self.assertFalse(marker.exists())

    def test_no_driver_if_disallowed(self):
        marker=self._boot()
        marker.write_bytes(b'0')
        self.s._early_draw(('demo',))
        self.s.subprocess.run.assert_not_called()
        (self.s.RUN/'tid-usr').mkdir()
        (self.s.RUN/'tid-usr/permit').touch()
        self.now=24
        self.s._early_draw(('demo',))
        self.s.subprocess.run.assert_not_called()

    def test_drop_driver_sequence_if_usr_changes(self):
        self._early()
        self.s.FRAME.unlink()
        def interrupt(*args,**kwargs):self.s.ISOLATION.write_bytes(b'closed')
        self.s.subprocess.run.side_effect=interrupt
        with patch.object(self.s,'INPUT_START',self.s.RUN/'absent'):
            self.s._early_draw(('first','second'))
        self.s.subprocess.run.assert_called_once_with(['/usr/sbin/insmod','first'],check=True,timeout=4)

    def _handoff(self):
        target=self.s.owner.parent
        self.identity.side_effect=lambda pid:('1234','T' if self.paused else 'R')
        self.s.owner.write_text('12 1234')
        self.os.environ={'SERVICE_RESULT':'success'}
        self.paused=True
        p=patch.object(self.s,'_updating',return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.s.release()
        self.assertFalse(self.s.owner.exists())
        self.os.kill.assert_not_called()
        ticket,=target.glob('tid-panel-return-*')
        return ticket.name.split('-')[-1]

    def test_handoff_requires_live_task_and_open_display(self):
        import json
        self.clock.time.return_value=500
        permit=self.s.RUN/'tid-usr/permit'
        permit.parent.mkdir()
        permit.touch()
        self.s.ISOLATION.write_bytes(b'local-open-v1\n')
        for state,stamp,expected in [('applying',499,True),('returning',500,True),
                                     ('checking',500,False),('installed',500,False),
                                     ('applying',199,False),('applying',600,False)]:
            self.s.RESULT.write_text(json.dumps(dict(state=state,stamp=stamp)))
            self.assertEqual(self.s._updating(),expected)
        self.s.RESULT.write_text('broken')
        self.assertFalse(self.s._updating())
        self.s.RESULT.write_text(json.dumps(dict(state='applying',stamp=500)))
        self.s.subprocess.run.return_value.returncode=3
        self.assertFalse(self.s._updating())
        self.s.subprocess.run.return_value.returncode=0
        self.s.ISOLATION.write_bytes(b'closed')
        self.assertFalse(self.s._updating())
        self.s.ISOLATION.write_bytes(b'local-open-v1\n')
        permit.unlink()
        self.assertFalse(self.s._updating())

    def test_recovery_timer_inactive(self):
        self.os.environ={'SERVICE_RESULT':'success'}
        self.paused=True
        self.s.subprocess.run.return_value.returncode=3
        with patch.object(self.s,'_updating',return_value=True):
            self.assertFalse(self.s._reserve(12,'start'))
        self.assertEqual(self.s.subprocess.run.call_count,2)
        self.assertFalse(list(self.s.RUN.glob('tid-panel-return-*')))

    def test_handoff_expired_or_exec_failed(self):
        ticket=self._handoff()
        self.now=9
        self.assertFalse(self.s._adopt())
        self.s.expire(ticket)
        self.os.kill.assert_called_once_with(12,2)
        self.os.kill.reset_mock()
        ticket=self._handoff()
        self.os.execv.side_effect=OSError('exec failed')
        with self.assertRaises(OSError):self.s._adopt()
        self.s.expire(ticket)
        self.os.kill.assert_called_once_with(12,2)
        self.assertFalse(self.s.owner.exists())

    def test_update_handoff_keeps_same_screen(self):
        ticket=self._handoff()
        self.s.enter()
        self.os.execv.assert_called_once()
        self.assertEqual(self.now,0)
        # Mock exec returns. The test sees the failure cleanup only. There
        # must be no release before exec, nor when the old timer later fires.
        self.assertTrue(self.paused_at_exec)
        self.os.kill.reset_mock()
        self.s.expire(ticket)
        self.os.kill.assert_not_called()

    def test_update_resume_lost(self):
        ticket=self._handoff()
        self.s.expire('0'*20)
        self.os.kill.assert_not_called()
        self.s.expire(ticket)
        self.s.expire(ticket)
        self.os.kill.assert_called_once_with(12,2)

    def test_update_busy_screen(self):
        ticket=self._handoff()
        self.free.return_value=False
        self.assertFalse(self.s._adopt())
        self.os.execv.assert_not_called()
        self.s.expire(ticket)
        self.os.kill.assert_called_once_with(12,2)

    def test_update_display_replaced(self):
        ticket=self._handoff()
        self.identity.side_effect=lambda pid:('other','T')
        self.assertFalse(self.s._adopt())
        self.s.expire(ticket)
        self.os.kill.assert_not_called()
        self.os.execv.assert_not_called()

    def test_recovery_timer_unavailable(self):
        self.s.owner.write_text('12 start')
        self.os.environ={'SERVICE_RESULT':'success'}
        self.paused=True
        with patch.object(self.s,'_updating',return_value=True):
            self.s.subprocess.run.side_effect=OSError('no timer')
            self.s.release()
        self.assertEqual([x.args for x in self.os.kill.call_args_list],[(12,3),(12,2)])
        self.assertFalse(self.s.owner.exists())

    def test_only_host_shutdown_covers_stock(self):
        for state in ('running','degraded','starting','stopping'):
            with self.subTest(state=state):
                self._boot()
                self.s.owner.write_text('12 start')
                self.s.subprocess.run.return_value.stdout=state+'\n'
                self.os.kill.reset_mock()
                self.paused=True
                self.s.release()
                self.assertEqual(self.s.POWER.read_text(),'4' if state=='stopping' else '0')
                self.assertFalse(self.s.owner.exists())
                self.assertEqual([x.args for x in self.os.kill.call_args_list],
                                 [(12,2)] if state=='stopping' else [(12,3),(12,2)])
                self.assertFalse(self.paused)

    def test_shutdown_unknown_state_and_isolation_keep_light(self):
        import subprocess
        self._boot()
        self.s.ISOLATION.write_bytes(b'closed')
        self.assertFalse(self.s.shutdown_cover())
        self.s.subprocess.run.assert_not_called()
        self._boot()
        self.s.subprocess.run.side_effect=subprocess.TimeoutExpired('state',.6)
        self.assertFalse(self.s.shutdown_cover())
        self.assertEqual(self.s.POWER.read_text(),'0')

    def test_native_exit_and_failure(self):
        for result in ('success','exit-code'):
            self.os.kill.reset_mock()
            self.s.owner.write_text('12 start')
            self.os.environ={'SERVICE_RESULT':result}
            self.paused=True
            with patch.object(self.s,'_updating',return_value=result!='success'):
                self.s.release()
            self.assertEqual([x.args for x in self.os.kill.call_args_list],[(12,3),(12,2)])

    def test_update_respects_isolation(self):
        ticket=self._handoff()
        with patch.object(self.s,'_updating',return_value=False):
            self.assertFalse(self.s._adopt())
        self.os.execv.assert_not_called()
        self.s.expire(ticket)
        self.os.kill.assert_called_once_with(12,2)

    def test_transient_helper_after_pause(self):
        self.free.side_effect=[True,True,False,False,True]
        self.s.enter()
        self.os.execv.assert_called_once()
        self.assertLess(self.now,4)
        self.assertFalse(self.paused)

    def test_busy_before_pause(self):
        self.free.return_value=False
        with self.assertRaisesRegex(RuntimeError,'busy'):self.s.enter()
        self.os.kill.assert_not_called()
        self.os.execv.assert_not_called()
        self.assertLessEqual(self.now,54)

    def test_busy_after_pause(self):
        self.free.side_effect=lambda pid:not self.paused
        with self.assertRaisesRegex(RuntimeError,'busy'):self.s.enter()
        self.os.execv.assert_not_called()
        self.assertEqual([x.args for x in self.os.kill.call_args_list],[(12,1),(12,2)])
        self.assertFalse(self.s.owner.exists())

    def test_pid_replaced(self):
        self.identity.side_effect=[('start','R')]*4+[('other','R')]*2
        with self.assertRaises(ProcessLookupError):self.s.enter()
        self.os.execv.assert_not_called()
        self.assertEqual([c.args for c in self.os.kill.call_args_list],[(12,1)])
        self.assertFalse(self.s.owner.exists())

    def test_disappearing_process(self):
        self.identity.side_effect=[FileNotFoundError(),('start','R'),('start','R')]
        self.assertEqual(self.s.ready_display(),(12,'start'))
        self.os.kill.assert_not_called()

class FirstInstall(unittest.TestCase):
    def test_capacity_before_provisioning(self):
        from types import SimpleNamespace
        with patch.object(sys,'path',[str(Path(__file__).resolve().parents[1]),*sys.path]):
            import suite
        with TemporaryDirectory() as d:
            base=Path(d)
            with patch.multiple(suite,APP=base/'opt/tid',CONF=base/'etc/tid',FILES=base/'data/tid'),\
                    patch.object(suite.shutil,'disk_usage') as usage:
                for size in (384,2048,2057,4096):
                    usage.return_value=SimpleNamespace(free=size*1024**2)
                    if size==4096:
                        suite.check_capacity({'program':b'x'},{'setup':b'z'})
                    else:
                        with self.assertRaises(SystemExit):
                            suite.check_capacity({'program':b'x'},{'setup':b'z'})
            self.assertEqual(list(base.iterdir()),[])

class IdlePanel(unittest.TestCase):
    def test_immediate_cancel_and_heartbeat(self):
        import ast
        from unittest.mock import Mock,call
        # Exercise only UpdateIdle from the actual home loop. The other
        # classes require the hardware framebuffer and the wheel driver.
        path=Path(__file__).resolve().parents[2]/'guard/portable/ui/home_loop.py'
        node,=[n for n in ast.parse(path.read_bytes()).body if isinstance(n,ast.ClassDef) and n.name=='UpdateIdle']
        ns={}
        exec(compile(ast.Module([node],type_ignores=[]),str(path),'exec'),ns)
        ui=Mock()
        reporter=ns['UpdateIdle'](ui,CURRENT,'manager')
        for t,clear in [(0,True),(1,True),(3,True),(3.01,False),(3.02,True),(13.02,True),(12,True)]:
            reporter.report(t,clear)
        self.assertEqual(ui.idle.call_args_list,[call(t,clear,CURRENT,'manager') for t,clear in [
            (0,False),(0,True),(3,True),(3.01,False),(3.02,True),(13.02,False),(13.02,True),(12,False),(12,True)]])
        ui.idle.side_effect=OSError()
        reporter.report(12.1,False)
        ui.idle.side_effect=None
        reporter.report(12.2,True)
        self.assertEqual(ui.idle.call_args_list[-2:],[call(12.2,False,CURRENT,'manager'),call(12.2,True,CURRENT,'manager')])

@unittest.skipUnless(sys.platform=='linux','Linux service API')
class Manager(unittest.TestCase):
    def test_verification_deadline(self):
        import release_manager as m
        from unittest.mock import Mock
        clock=Mock()
        clock.monotonic.side_effect=[0,0,1,1,9,9,10,10,18,18,21]
        with patch.object(m,'time',clock),patch.object(m.tx,'usr_open'),patch.object(m,'runner') as check:
            self.assertFalse(m.stable('example',20))
            self.assertEqual(check.call_args.args[-1],2)

    def test_notice_is_metadata_only_and_yields_to_an_interactive_check(self):
        import release_manager as m
        from contextlib import ExitStack
        with TemporaryDirectory() as d,ExitStack() as st:
            def fake(obj,field,*args,**kw):return st.enter_context(patch.object(obj,field,*args,**kw))
            root=Path(d).resolve()
            fake(m,'STATE',root)
            fake(m,'RESULT',root/'status')
            fake(m.tx,'STORE',root)
            permit=fake(m.tx,'usr_open')
            fake(m,'installed',return_value=CURRENT)
            latest=fake(m.client,'latest',return_value=TAG)
            fake(m,'beta_enabled',return_value=r.is_beta(TAG))
            download=fake(m.client,'download')
            runner=fake(m,'runner')
            m.notice()
            self.assertEqual(json.loads(m.RESULT.read_bytes())['tag'],TAG)
            self.assertEqual(permit.call_count,2)
            def changed(*args,**kwargs):
                m.report('checking')
                return TAG
            latest.side_effect=changed
            m.notice()
            self.assertEqual(json.loads(m.RESULT.read_bytes())['state'],'checking')
            latest.side_effect=OSError()
            with self.assertRaises(OSError):m.notice()
            self.assertEqual(json.loads(m.RESULT.read_bytes())['state'],'checking')
            permit.side_effect=PermissionError()
            with self.assertRaises(PermissionError):m.notice()
            download.assert_not_called()
            runner.assert_not_called()

    def test_activity_during_auto(self):
        import release_manager as m
        from contextlib import ExitStack
        with TemporaryDirectory() as d,ExitStack() as stack:
            work=Path(d)/'stage-test'
            work.mkdir()
            item=work/'candidate.zip'
            tool=Path(d)/'change-test'/'update.zip'
            tool.parent.mkdir()
            for f in (item,tool):f.write_bytes(b'fixture')
            def fake(obj,field,**kw):return stack.enter_context(patch.object(obj,field,**kw))
            fake(m.tx,'usr_open')
            fake(m,'inactive',side_effect=[True,True,True,False])
            fake(m,'installed',return_value=CURRENT)
            fake(m.client,'latest',return_value=TAG)
            fake(m,'beta_enabled',return_value=r.is_beta(TAG))
            fake(m.client,'download',return_value=(b'file',b'sig'))
            fake(m,'stage',return_value=(item,tool))
            report=fake(m,'report')
            run=fake(m,'runner')
            m.run('auto','',None)
            self.assertEqual([c.args[1] for c in run.call_args_list],['preview','prepare'])
            self.assertFalse(work.exists())
            self.assertEqual(tool.read_bytes(),b'fixture')
            report.assert_called_with('deferred',TAG)

if __name__=='__main__':unittest.main()
