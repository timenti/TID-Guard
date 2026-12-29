from test_r25 import ut,p,sub,vg,secrets,temp,URL,os,base64,json,NODE,Path
import uuid
def enc(s):return base64.b64encode(s.encode()).decode()
HOST='93.184.216.34'
END='@'+HOST+':443'
SNI='sample.example.com'
USER=str(uuid.uuid4())
VM={'id':USER,'add':HOST,'port':'443','tls':'tls','sni':SNI,'net':'ws','path':'/test','host':SNI}
FIXTURES=[NODE,'vmess://'+enc(json.dumps(VM)),'ss://'+enc('aes-256-gcm:demo')+END,'socks://'+HOST+':443',
          'hy2://demo'+END+'?sni='+SNI,'trojan://demo'+END+'?sni='+SNI]
KIND={'vless','vmess','trojan','hysteria2','shadowsocks','socks'}
class Protocols(ut.TestCase):
    def check(self,nodes):
        self.assertTrue(p.check(Path(os.environ['TID_SB']),p.config(nodes)))
    def test_six_together(self):
        for body in ['\n'.join(FIXTURES),enc('\r\n'.join(FIXTURES)),json.dumps(FIXTURES)]:
            nodes,issues=sub.inventory(body.encode())
            self.assertEqual({x['type'] for x in nodes},KIND)
            self.assertEqual(issues,{})
        self.check(nodes)
    def test_socks_variants(self):
        info='demo:tester:123'
        variants=['socks://'+info+END,'socks://'+enc(info)+END,'socks://'+enc(info+END),'socks5://demo:tester%3A123'+END]
        for uri in variants:
            with self.subTest(format=variants.index(uri)):
                self.assertEqual(sub.inventory(uri.encode()),([],{'socks':1}))
                item,issues=sub.inventory(uri.encode(),True)
                self.assertEqual(item[0]['password'],'tester:123')
                self.assertEqual(issues,{})
        self.check(item)
    def test_hysteria(self):
        node=sub.outbound('hysteria2://demo:pass@'+HOST+':443,4500-4502,9090?mportHopInt=15&sni='+SNI)
        self.assertEqual(node['server_ports'],['443:443','4500:4502','9090:9090'])
        self.assertEqual(node['password'],'demo:pass')
        self.assertEqual(node['hop_interval'],'15s')
        self.check([node])
    def test_shadowsocks(self):
        methods=['aes-128-gcm','aes-192-gcm','aes-256-gcm','chacha20-ietf-poly1305','xchacha20-ietf-poly1305']
        nodes=[sub.outbound('ss://'+enc(m+':password'+END)) for m in methods]
        nodes.append(sub.outbound('ss://'+enc('2022-blake3-aes-128-gcm:'+enc('x'*16))+END))
        self.check(nodes)
    def test_json(self):
        user=dict(id=USER,alterId=0)
        vm=dict(protocol='vmess',settings={'vnext':[dict(address=HOST,port=443,users=[user])]},
                streamSettings=dict(security='tls',tlsSettings=dict(serverName=SNI)))
        ss=dict(protocol='shadowsocks',settings={'servers':[dict(address=HOST,port=443,method='aes-256-gcm',password='demo')]})
        socks=dict(protocol='socks',settings={'servers':[dict(address=HOST,port=443)]})
        rows=[dict(outbounds=[o,dict(protocol='freedom')]) for o in (vm,ss,socks)]
        nodes,issues=sub.inventory(json.dumps(rows).encode())
        self.assertEqual(issues,{})
        self.assertEqual(len(nodes),3)
        self.check(nodes)
    def test_transports(self):
        nodes=[sub.outbound(NODE+tail) for tail in ('&type=ws&host='+SNI,'&type=httpupgrade&host='+SNI,'&type=grpc&serviceName=test','&type=raw')]
        self.check(nodes)
    def test_report_and_limits(self):
        rows=FIXTURES+['ss://bad','socks://u:p'+END,NODE+'&insecure=1',NODE+'&type=xhttp','unknown://entry']
        nodes,issues=sub.inventory('\n'.join(rows).encode())
        self.assertEqual(len(nodes),6)
        self.assertEqual(issues,dict(unsupported=2,unsafe=1,socks=1,invalid=1))
        nodes,issues=sub.inventory('\n'.join(NODE.replace(':443?',':%d?'%(n+1)) for n in range(66)).encode())
        self.assertEqual((len(nodes),issues),(64,{'limit':2}))
    def test_manager(self):
        rows=FIXTURES+['socks://u:p'+END,NODE+'&type=xhttp']
        m=p.Manager(p.Vault(temp(self)/'sealed',secrets.token_bytes(32)),lambda _:True,lambda:True,lambda _:'\n'.join(rows).encode())
        req=dict(action='import',url=URL,mode='auto',revision=m.info()['revision'])
        info=m.apply(req)
        self.assertEqual(info['issues']['socks'],1)
        self.assertEqual(vg.public_result(dict(info,types=info['types']+[URL],issues=dict(info['issues'],key=1))),info)
        self.assertEqual(m.apply(dict(req,revision=info['revision'],plain_socks='no')),{'error':'invalid'})
        info=m.apply(dict(req,revision=info['revision'],plain_socks='confirm'))
        self.assertEqual(info['count'],7)
        self.assertEqual(info['issues'],{'unsupported':1})
        self.assertEqual(set(info['types']),KIND)
    def test_unsafe(self):
        for uri in (NODE+'&pinSHA256=bad',NODE+'&skip-cert-verify=1',NODE+'&allowInsecure=true','ss://'+enc('aes-128-gcm:x')+END+'/?plugin=unsafe',
                    FIXTURES[4]+'&insecure=1','vmess://'+enc(json.dumps(dict(VM,scy='none'))),'socks://127.0.0.1:8080','socks://a:b'+END+'?tls=1',
                    'hy2://x@'+HOST+':443,65536','ss://'+enc('none:demo')+END):
            self.assertFalse(sub.inventory(uri.encode(),True)[0])

