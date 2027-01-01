"""Offline release exercises. All signing keys and settings in these tests are ephemeral."""
import io,json,sys,unittest,zipfile
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.build_update import path,release,panel_tag,helper,r
from tools import bundle

class Components(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key=Ed25519PrivateKey.generate()
        cls.pub=cls.key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
        cls.tag=panel_tag()
        cls.raw=release(cls.tag)
        with zipfile.ZipFile(io.BytesIO(cls.raw)) as z:
            cls.rows={x:z.read(x) for x in z.namelist()}
        cls.m=json.loads(cls.rows['manifest.json'])
        cls.files=bundle.components(bundle.sources(),bundle.parameters('storage.example.org','192.168.56.1','192.168.56.2'))[0]

    def signed(self,raw):
        return raw,self.key.sign(r.KEY+raw)

    def test_components_and_legacy_undo(self):
        wifi='panel/wifi_panel.py'
        self.assertIn(wifi,self.m['introduced'])
        self.assertEqual(self.m['schema'],3)
        self.assertEqual(self.m['before'][wifi],r.DEFAULTS[wifi])
        self.assertNotEqual(self.m['before'][wifi],self.m['after'][wifi])
        self.assertEqual(self.rows['program/'+wifi],self.files[path(wifi)])
        self.assertIn('program_scope.py',zipfile.ZipFile(io.BytesIO(helper())).namelist())
        # Exercise 0.9.9 layout and two authenticated archives, including return
        # of a file that never appeared in the legacy ZIP.
        old={k:self.rows['program/'+k] for k in r.KEYS}
        old['panel/preferences.py']=old['panel/preferences.py'].replace(self.tag.encode(),b'v0.9.9')
        returns={k:self.rows['return/'+k] for k in self.m['introduced']}
        deps=json.loads(old['portable/base-deps.json'])
        deps['wifi_link.py']=r.digest(returns['panel/wifi_link.py'])
        old['portable/base-deps.json']=json.dumps(deps,sort_keys=True,indent=2).encode()+b'\n'
        versions={k:r.digest(v) for k,v in old.items()}
        target={'program/'+k:v for k,v in old.items()}
        target['manifest.json']=r.encode(dict(schema=1,product='TID-Guard',build='v0.9.9',before=versions,after=versions))
        installed={**old,**returns}
        for k in r.ORIGINS:installed[k]=self.files[path(k)]
        installed[r.TRANSFER]=installed[r.TRANSFER].replace(r.LOCAL,b'USB_ADDRESS = "192.168.56.1"\nUSB_SUBNET = ipaddress.ip_network("192.168.56.0/24")')
        for n in json.loads(installed['portable/base-deps.json']):installed.setdefault('panel/'+n,self.files['guard/panel/'+n])
        def inv():
            return dict(schema=1,links=[],files={k:[r.digest(b),len(b),420,0,0,1] for k,b in installed.items()})
        before=dict(installed)
        rows=self.rows.copy()
        meta=dict(self.m,before={**versions,**{k:r.digest(v) for k,v in returns.items()}})
        rows['manifest.json']=r.encode(meta)
        beta=self.signed(r.packed(rows))
        stable=self.signed(r.packed(target))
        def upgrade():return r.verified(*beta,self.pub,self.tag,inv(),installed.__getitem__)
        installed[wifi]+=b'\n'
        with self.assertRaises(ValueError):upgrade()
        installed.update(before)
        installed.update(upgrade())
        self.assertEqual(installed[wifi],rows['program/'+wifi])
        def undo():return r.verified_return(stable,beta,self.pub,'v0.9.9',self.tag,inv(),installed.__getitem__)
        installed[wifi]+=b'\n'
        with self.assertRaises(ValueError):undo()
        installed[wifi]=rows['program/'+wifi]
        installed.update(undo())
        self.assertEqual(installed,before)

    def test_unknown_paths_or_missing_rollback_blocked(self):
        def check(rows):return r.signed_manifest(*self.signed(r.packed(rows)),self.pub)
        for k in ('panel/../wifi_panel.py','portable/user.json','guard/session.db','usr/usr_agent.py','host/TID-Host.img','/etc/wpa_supplicant.conf'):
            bad={**self.m,'before':{**self.m['before'],k:'0'*64},'after':{**self.m['after'],k:'0'*64}}
            with self.assertRaises(ValueError):
                check({**self.rows,'program/'+k:b'not a program','manifest.json':r.encode(bad)})
        for k in ('return/panel/wifi_panel.py','program/panel/wifi_panel.py'):
            rows=self.rows.copy()
            del rows[k]
            with self.assertRaises(ValueError):check(rows)
        with self.assertRaises(ValueError):check({**self.rows,'return/panel/wifi_panel.py':b'broken'})
        with self.assertRaises(InvalidSignature):r.signed_manifest(self.raw+b'x',self.signed(self.raw)[1],self.pub)
        self.assertFalse(any(k.startswith('settings/') for k in r.DEFAULTS))
        self.assertEqual({k.split('/')[0] for k in r.DEFAULTS},{'panel','portable','guard','mcp','storage'})

    def test_expanded_scope_for_five_services(self):
        programs=dict(self.rows)
        added=set()
        for area in ('panel','portable','guard','mcp','storage'):
            k=next(k for k in r.DEFAULTS if k.startswith(area+'/') and k.endswith('.py') and k not in self.m['after'])
            data=self.files[path(k)]
            self.assertEqual(r.digest(data),r.DEFAULTS[k])
            programs['return/'+k]=data
            programs['program/'+k]=data+b'\n'
            added.add(k)
        programs['manifest.json']=r.encode(dict(self.m,
            introduced=sorted(added.union(self.m['introduced'])),
            before={**self.m['before'],**{k:r.DEFAULTS[k] for k in added}},
            after={**self.m['after'],**{k:r.digest(programs['program/'+k]) for k in added}}))
        result=r.signed_manifest(*self.signed(r.packed(programs)),self.pub,self.tag)
        self.assertEqual(added,set(result['after'])-set(self.m['after']))

    def test_updater_is_verified_and_only_staged_on_change(self):
        new=helper()
        with zipfile.ZipFile(io.BytesIO(new)) as z:
            files={k:z.read(k) for k in z.namelist()}
        old=r.packed({**files,'transaction.py':files['transaction.py']+b'\n'})
        def inventory(v):
            return {'files':{r.ENGINE:[r.digest(v),len(v),0o600,0,0,1]}}
        self.assertEqual(r.include_engine({},self.raw,new,inventory(new)),{})
        self.assertEqual(r.include_engine({},self.raw,old,inventory(old)),{r.ENGINE:new})
        with self.assertRaises(ValueError):r.include_engine({},self.raw,old,inventory(new))
        invalid=r.packed({**files,'release_public.py':b'PUBLIC=None\n'})
        with self.assertRaises(ValueError):r.include_engine({},self.raw,invalid,inventory(invalid))
        wrong={**self.rows,'support/updater.pyz':invalid}
        with self.assertRaises(ValueError):r.signed_manifest(*self.signed(r.packed(wrong)),self.pub)
        wrong['manifest.json']=r.encode(dict(self.m,engine=r.digest(invalid)))
        with self.assertRaises(ValueError):r.include_engine({},r.packed(wrong),old,inventory(old))

    @unittest.skipUnless(sys.platform=='linux','Linux updater integration')
    def test_manager_prepares_and_reopens_backup(self):
        import release_manager as m,os
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        if os.geteuid()!=0:self.skipTest('root owned temporary area')
        # Generate the predecessor on a test domain. No real device data is read.
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            data={k:self.files[path(k)] for k in self.m['before']}
            for name in self.m['introduced']:data[name]=self.rows['return/'+name]
            deps=json.loads(data['portable/base-deps.json'])
            deps['wifi_link.py']=r.digest(data['panel/wifi_link.py'])
            data['portable/base-deps.json']=json.dumps(deps,sort_keys=True,indent=2).encode()+b'\n'
            data['panel/preferences.py']=data['panel/preferences.py'].replace(self.tag.encode(),b'v0.9.9')
            data[r.TRANSFER]=self.rows['program/'+r.TRANSFER].replace(r.LOCAL,b'USB_ADDRESS = "192.168.56.1"\nUSB_SUBNET = ipaddress.ip_network("192.168.56.0/24")')
            base={k:r.digest(r.normalize(k,v)[0]) for k,v in data.items()}
            rows={**self.rows,'manifest.json':r.encode(dict(self.m,before=base))}
            raw,sig=self.signed(r.packed(rows))
            for n in json.loads(data['portable/base-deps.json']):data.setdefault('panel/'+n,self.files['guard/panel/'+n])
            with zipfile.ZipFile(io.BytesIO(helper())) as z:
                orig={k:z.read(k) for k in z.namelist()}
            data[r.ENGINE]=r.packed({**orig,'release_client.py':orig['release_client.py']+b'\n'})
            paths={k:root/'device'/k for k in data}
            for k,f in paths.items():
                f.parent.mkdir(parents=True,exist_ok=True)
                f.write_bytes(data[k])
                f.chmod(0o600)
            def collect():
                return dict(schema=1,links=[],files={k:[r.digest(f.read_bytes()),f.stat().st_size,0o600,0,0,1] for k,f in paths.items()})
            def read(k):return paths[k].read_bytes()
            with patch.object(m,'PUBLIC',self.pub),patch.object(m.tx,'STORE',root),patch.object(m.inventory,'directory_paths',return_value=list(paths.items())),patch.object(m.inventory,'collect',collect):
                # Only a locally provisioned, signed transition from the pinned
                # predecessor may include a new verifier. No network involved.
                if self.tag==m.HANDOFF_TAG:
                    inbox=root/'incoming'
                    inbox.mkdir(mode=0o700)
                    bridge=inbox/'TID-Release.pyz'
                    bridge.write_bytes(rows['support/updater.pyz'])
                    bridge.chmod(0o600)
                    def handoff():
                        return m.stage(raw,sig,self.tag,bridge,handoff=True)
                    with patch.object(m,'installed',return_value='v0.9.9') as installed,patch.object(m,'beta_enabled',return_value=True) as enabled:
                        with self.assertRaisesRegex(ValueError,'unrecognised'):handoff()
                        with patch.object(m,'LEGACY_ENGINE',r.digest(data[r.ENGINE])):
                            enabled.return_value=False
                            with self.assertRaisesRegex(ValueError,'policy'):handoff()
                            enabled.return_value=True
                            installed.return_value='v0.9.8'
                            with self.assertRaisesRegex(ValueError,'policy'):handoff()
                            installed.return_value='v0.9.9'
                            bridge.chmod(0o644)
                            with self.assertRaisesRegex(ValueError,'permissions'):handoff()
                            bridge.chmod(0o600)
                            bridge.write_bytes(b'wrong')
                            with self.assertRaisesRegex(ValueError,'mismatch'):handoff()
                            bridge.write_bytes(rows['support/updater.pyz'])
                            staged,_=handoff()
                            with zipfile.ZipFile(staged) as z:
                                self.assertEqual(z.read('payload/'+r.ENGINE),bridge.read_bytes())
                            self.assertEqual(data,{k:read(k) for k in data})
                item,tool=m.stage(raw,sig,self.tag,paths[r.ENGINE])
                self.assertEqual(data,{k:read(k) for k in data})
                tool.parent.mkdir(mode=0o700)
                tool.write_bytes(item.read_bytes())
                tool.chmod(0o600)
                with zipfile.ZipFile(tool) as z:
                    plan=json.loads(z.read('plan.json'))
                    self.assertIn(r.ENGINE,plan['targets'])
                    for k,h in plan['targets'].items():
                        if r.digest(read(k))==h:continue
                        save=tool.parent/'before'/k
                        save.parent.mkdir(parents=True,exist_ok=True)
                        save.write_bytes(read(k))
                        save.chmod(0o600)
                        paths[k].write_bytes(z.read('payload/'+k))
                m.tx.atomic(tool.parent/'accepted',b'1')
                ticket=json.loads(m.remember(tool,'v0.9.9',self.tag,raw,sig))
                restored=m.local_target(ticket,self.tag,'v0.9.9',collect(),read)
                self.assertNotIn(r.ENGINE,restored)
                self.assertEqual(restored,{k:data[k] for k in self.m['before']})
                (tool.parent/'before/panel/wifi_panel.py').write_bytes(b'changed')
                with self.assertRaises((ValueError,RuntimeError)):m.local_target(ticket,self.tag,'v0.9.9',collect(),read)

    def test_build_rejects_silently_excluded_changes(self):
        from tools.build_update import check_coverage
        root,windows=bundle.components(bundle.sources(),bundle.parameters('storage.example.test','192.168.56.1','192.168.56.2'))
        check_coverage(root,windows,self.tag)
        for k in ('guard/lib/portable.py','usr/switch.zip','new/program.py','guard/panel/app.toml'):
            with self.assertRaises(ValueError):check_coverage({**root,k:root.get(k,b'')+b'change'},windows,self.tag)
        with self.assertRaises(ValueError):check_coverage(root,{**windows,'TIDHost.cs':b'change'},self.tag)

    def test_regenerate_first_wifi_extension_from_public_program(self):
        from tools.prepare_update_bases import extensions
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            wifi='panel/wifi_panel.py'
            for name in self.m['introduced']:
                prev=Path(tmp)/path(name)
                prev.parent.mkdir(parents=True,exist_ok=True)
                prev.write_bytes(self.rows['return/'+name])
            prev=Path(tmp)/path(wifi)
            edits=extensions(r.KEYS,Path(tmp))
            self.assertEqual(edits,json.loads(Path(__file__).with_name('release_extensions.json').read_bytes()))
            prev.write_bytes(b'unknown origin')
            with self.assertRaises(ValueError):extensions(r.KEYS,Path(tmp))
