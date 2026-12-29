"""Only additive hooks, applied to the already verified Guard release."""
def replace_once(s,f,t):
    if s.count(f)!=1:raise ValueError('unexpected base '+f[:30])
    return s.replace(f,t)
def overlay(name,s):
    if name=='guard_gateway.py':
        hook="        if path.startswith('/guard/history/'):"
        s=replace_once(s,hook,'''        if path == '/guard/portable':
            from vpn_guard import owner_request
            return await owner_request(self, identifier, method, query, streaming, body,
                                       ProtocolError, AuthError, strict_json)
'''+hook)
    elif name=='desktop-DDd5J7BG.js':
        k='n&&(0,Q.jsx)(TidHistory,{})'
        s=replace_once(s,k,k+',n&&Q.jsx(TidPortable,{})')
        s='import {vpnButton as tidVpnButton} from "./tid-vpn.js";\n'+s+'\nfunction TidPortable(){return tidVpnButton(Q,Z,Cr)}\n'
    return s

