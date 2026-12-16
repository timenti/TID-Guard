"""Opt-in Windows integration test. Use TID_TEST_PLUTON=1 with unittest.
Creates two disposable TPM keys, a loopback listener and a fresh device DB.
Never reads an installed drive profile or opens a real mount.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import threading
import unittest


CLIENT = r"""
    public static int Main(string[] args){
        if(args.Length==2&&args[0]=="--activate-pluton")return Helper(args[1]);
        var profile=new Profile{id=args[0],endpoint=args[1],mode="confirm"};
        var name="TID-"+profile.id;
        var cfg=new CngKeyCreationParameters{Provider=Platform,ExportPolicy=CngExportPolicies.None,
            KeyUsage=CngKeyUsages.Signing};
        cfg.Parameters.Add(new CngProperty("Length",BitConverter.GetBytes(2048),CngPropertyOptions.None));
        if(CngKey.Exists(name,Platform)||CngKey.Exists("TID-AK2-"+profile.id,Platform))return 2;
        using(var sub=CngKey.Create(CngAlgorithm.Rsa,name,cfg))try{
            var mount=RandomId();
            var reply=PairProof(profile,mount,Console.ReadLine()).GetAwaiter().GetResult();
            Console.WriteLine(reply.code);
            if(Console.ReadLine()!="next")return 3;
            Request(profile,"close",mount).GetAwaiter().GetResult();
            var status=Request(profile,"status",RandomId()).GetAwaiter().GetResult();
            return status.ek_verified&&!status.tpm_verified?0:4;
        }catch(Exception e){
            Console.Error.WriteLine(e.GetType().Name+" 0x"+e.HResult.ToString("X8"));
            return 5;
        }finally{
            try{
                if(CngKey.Exists("TID-AK2-"+profile.id,Platform))
                    using(var ak=Authority(profile.id,false))ak.Delete();
            }finally{sub.Delete();}
        }
    }
}
"""


@unittest.skipUnless(os.name=='nt' and os.environ.get('TID_TEST_PLUTON')=='1',
                     'requires opt-in and a physical Windows Pluton TPM')
class HardwareTest(unittest.TestCase):
    def test_pluton_activation(self):
        import test_devices
        fixture=test_devices.DeviceTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        ticket=fixture.create('windows','confirm')
        code=(test_devices.ROOT/'windows/TIDDrive.cs').read_text(encoding='utf-8-sig')
        code=code[:code.index('    // Called by the AWS')]
        code=code.replace('AllowAutoRedirect=false','UseProxy=false,AllowAutoRedirect=false')
        self.assertIn('UseProxy=false',code)
        source=fixture.root/'probe.cs'
        source.write_text(code+CLIENT,encoding='utf-8-sig')
        compiler=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        subprocess.run([compiler,'/nologo','/target:exe','/platform:x64','/out:probe.exe',
                        '/reference:System.Security.dll','/reference:System.Web.Extensions.dll',
                        '/reference:System.Net.Http.dll',source.name],cwd=fixture.root,check=True)
        actions=[]

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(8)

            def do_POST(self):
                size=int(self.headers.get('Content-Length',0))
                if self.path!='/tid/device' or not 0<size<=8192:
                    return self.send_error(400)
                try:
                    data=json.loads(self.rfile.read(size))
                    if data.get('id')!=ticket['id']:
                        return self.send_error(403)
                    result=fixture.db.windows(data,'127.0.0.1')
                    actions.append(data['action'])
                except (ValueError,test_devices.ExchangeError):
                    return self.send_error(403)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

        with HTTPServer(('127.0.0.1',0),Endpoint) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                url='http://127.0.0.1:%s'%server.server_port
                with subprocess.Popen([fixture.root/'probe.exe',ticket['id'],url],cwd=fixture.root,
                                      stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as probe:
                    try:
                        probe.stdin.write(ticket['ticket']+'\n')
                        probe.stdin.flush()
                        digits=probe.stdout.readline().strip()
                        self.assertTrue(len(digits)==6 and digits==fixture.db.panel(dict(action='show'))['code'])
                        fixture.decide()
                        report=probe.communicate('next\n',timeout=90)[0]
                        if probe.returncode:
                            with fixture.db.db() as db:
                                self.assertFalse(db.execute('SELECT 1 FROM ek_verified').fetchone())
                            self.fail('TPM activation failed after '+str(actions)+' '+report.strip())
                        self.assertEqual(actions,['pair','ek_begin','ek_finish','close','status'])
                    finally:
                        if probe.poll() is None:
                            probe.communicate(timeout=20)
            finally:
                server.shutdown()
                thread.join()
