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
from tools.build_update import release,helper
TAG='v0.9.2'
CURRENT='v0.9.0'
def entry():
    return dict(tag_name=TAG,draft=False,prerelease=False,html_url=client.WEB+'tag/'+TAG,assets=[
        dict(name=name,state='uploaded',browser_download_url=client.WEB+'download/'+TAG+'/'+name)
        for name in (client.ASSET,client.ASSET+'.sig')])
class Releases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw=release(TAG)
    def test_build(self):
        self.assertEqual(self.raw,release(TAG))
        Ed25519PublicKey.from_public_bytes(PUBLIC).verify(SIGNATURE,r.KEY+self.raw)
        with zipfile.ZipFile(io.BytesIO(self.raw)) as z:
            self.assertEqual({k[8:] for k in z.namelist() if k.startswith('program/')},r.KEYS)
            self.assertEqual(json.loads(z.read('manifest.json'))['build'],TAG)
        self.assertEqual(helper(),helper())
    def test_catalogue(self):
        self.assertEqual(client.latest(CURRENT,None,lambda *_:r.encode(entry())),TAG)
        for current in (TAG,'v0.10.0','v1.0.0'):
            self.assertIsNone(client.latest(current,None,lambda *_:r.encode(entry())))
        for change in (dict(prerelease=True),dict(draft=True),dict(html_url=client.WEB+'latest'),dict(assets=[])):
            with self.assertRaises(ValueError):client.latest(CURRENT,None,lambda *_:r.encode(dict(entry(),**change)))
    def test_signature(self):
        for value in (self.raw[:-1],b'',self.raw+b'test'):
            with self.assertRaises(InvalidSignature):
                client.download(CURRENT,TAG,None,lambda url,*_:SIGNATURE if url.endswith('.sig') else value)
        with self.assertRaises(InvalidSignature):
            r.verified(self.raw,SIGNATURE,b'\x31'*32,TAG,{},None)
        self.assertEqual(client.download(CURRENT,TAG,None,lambda url,*_:SIGNATURE if url.endswith('.sig') else self.raw)[0],self.raw)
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
            r.check_baseline(TAG,changed,baseline)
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
if __name__=='__main__':unittest.main()
