"""Verify the one MCP catalogue and archive contents without executing archive code."""
import argparse
import ast
import json
from pathlib import Path
import re
import tarfile

ROOT = Path(__file__).resolve().parents[1]
GROUPS = ("HEALTH", "VIEW", "DESKTOP", "WINDOWS_READ", "PC_UNLOCK", "MONITOR_CONTROL",
          "FILES", "ISO", "ATX", "HID", "MEDIA", "USB")
NATIVE = {"screenshot", "click_mouse", "move_mouse", "scroll_mouse", "press_keys", "type_text"}
SERVICE = {"windows_stage_command", "windows_execute_command", "windows_job_finish"}
V5 = {"pc_unlock", "pc_unlock_result"}
PATTERN = re.compile(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
                     rb"(?:gh[pousr]_|github_pat_|sk-proj-)[a-zA-Z0-9_-]{24,}|"
                     rb"(?:AKIA|ASIA)[A-Z0-9]{16}\b|https?://[^/\s:@]+:[^/\s@]+@")

def validate_files(files):
    for name, body in files.items():
        parts = name.split("/")
        if (not re.fullmatch(r"[a-zA-Z0-9_./-]+",name) or
                any(k in ("", ".", "..", ".env", ".git", "__pycache__") for k in parts)
                or name.lower().endswith((".key", ".pem", ".pfx", ".p12", ".env", ".sqlite", ".db", ".log"))):
            raise ValueError("Unexpected release path")
        if PATTERN.search(body):
            raise ValueError("Potential secret in reviewed input: "+name)


def profiles(source):
    groups = {}
    def parse(node):
        if isinstance(node, ast.Name):
            return groups[node.id]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return parse(node.left) | parse(node.right)
        if isinstance(node, ast.Set):
            names = [ast.literal_eval(v) for v in node.elts]
            if len(names) == len(set(names)) and all(isinstance(n,str) for n in names):
                return set(names)
        raise ValueError("Unexpected profile syntax")
    for item in ast.parse(source).body:
        if isinstance(item, ast.Assign) and len(item.targets)==1 and isinstance(item.targets[0],ast.Name):
            key=item.targets[0].id
            if key in GROUPS:
                if key in groups:
                    raise ValueError("Duplicate profile")
                groups[key]=parse(item.value)
    if set(groups)!=set(GROUPS) or groups["PC_UNLOCK"] != V5 | {"pc_status"}:
        raise ValueError("Profile list or V5 scope changed")
    return groups


def literal_tools(node):
    if not isinstance(node,ast.List):
        raise ValueError("Expected explicit tool definitions")
    for item in node.elts:
        if isinstance(item,ast.Call) and isinstance(item.func,ast.Name) and item.func.id in ("tool","_tool"):
            yield ast.literal_eval(item.args[0])
        elif isinstance(item,ast.Dict):
            names=[v for k,v in zip(item.keys,item.values) if isinstance(k,ast.Constant) and k.value=="name"]
            if len(names)==1:
                yield ast.literal_eval(names[0])
            else:
                raise ValueError("Expected one tool name")
        else:
            raise ValueError("Unexpected tool declaration")


def registrations(data,module="mcp_extra"):
    """Read only the registration table, never matches in comments or handlers."""
    result=None
    for node in ast.parse(data["server/"+module+".py"]).body:
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="TOOLS" for t in node.targets):
            if result is None:
                result=list(literal_tools(node.value))
            elif isinstance(node.value,ast.ListComp):
                expected=ast.parse('[item for item in TOOLS if item["name"] not in {"pc_status", "pc_unlock", "pc_unlock_result"}]',mode="eval").body
                if ast.dump(node.value)!=ast.dump(expected):
                    raise ValueError("Unexpected tool filter")
                result=[n for n in result if n not in V5 | {"pc_status"}]
            else:
                raise ValueError("Duplicate table")
        if isinstance(node,ast.Expr) and isinstance(node.value,ast.Call):
            call=node.value
            if isinstance(call.func,ast.Attribute) and ast.unparse(call.func.value)=="TOOLS":
                if call.func.attr!="extend" or len(call.args)!=1 or result is None:
                    raise ValueError("Unexpected registration")
                arg=call.args[0]
                if module=="mcp_extra" and ast.unparse(arg) in ("nanokvm_hid_reset.TOOLS","nanokvm_observer.TOOLS"):
                    result.extend(registrations(data,arg.value.id))
                else:
                    result.extend(literal_tools(arg))
    if not result or len(set(result))!=len(result):
        raise ValueError("Missing or repeated registration")
    return result


BOARD_MODULES = frozenset(('nanokvm_windows_jobs','nanokvm_pc_hid_backend'))
JOB_ASSETS = frozenset(('archive','monitors','recovery','runner'))

def check_board(data):
    """Verify the appliance dependency set independently of the limited launcher."""
    tree = ast.parse(data['server/mcp_extra.py'])
    bindings = [(stmt.targets[0].id, ast.literal_eval(stmt.value.args[0]))
                for stmt in tree.body if isinstance(stmt, ast.Assign)
                and len(stmt.targets)==1 and isinstance(stmt.targets[0],ast.Name)
                and isinstance(stmt.value,ast.Call) and isinstance(stmt.value.func,ast.Name)
                and stmt.value.func.id=='_board_module' and len(stmt.value.args)==1]
    if sorted(bindings)!=sorted((n,n) for n in BOARD_MODULES):
        raise ValueError('Appliance entry point differs from reviewed module bindings')
    for name in BOARD_MODULES:
        body=data.get('server/'+name+'.py')
        if not body:
            raise ValueError('Missing appliance module '+name)
        compile(body,name+'.py','exec')
    assets = re.findall(rb'^for asset in ([a-z ]+); do$',data['install.sh'],re.M)
    if (len(assets)!=1 or sorted(assets[0].decode('ascii').split())!=sorted(JOB_ASSETS)
            or b'install -m 0644 "server/windows-jobs/$asset.ps1" "$app/windows-jobs/$asset.ps1"' not in data['install.sh']):
        raise ValueError('Windows task asset installation differs')
    required={'server/windows-jobs/'+n+'.ps1' for n in JOB_ASSETS}
    if {n for n in data if n.startswith('server/windows-jobs/')}!=required or not all(data[p].strip() for p in required):
        raise ValueError('Missing or extra Windows task asset')

def check(data):
    validate_files(data)
    check_board(data)
    modules, = re.findall(rb"^for module in ([a-z0-9_ -]+); do$",data["install.sh"],re.M)
    if sorted('server/'+m+'.py' for m in modules.decode('ascii').split())!=sorted(
            n for n in data if n.startswith('server/') and n.endswith('.py')):
        raise ValueError("MCP installer and server manifest differ")
    expected=json.loads(data["docs/mcp-catalogue.json"])
    extra=set(registrations(data))
    groups=profiles(data["server/start.py"])
    if len(expected)!=48 or expected!=sorted(extra|NATIVE) or extra & NATIVE:
        raise ValueError("Full catalogue differs from MCP registrations")
    if set.union(*groups.values())!=set(expected)-SERVICE:
        raise ValueError("Launcher scopes differ from MCP catalogue")
    scope={"health":"HEALTH", "view":"VIEW", "desktop":"DESKTOP", "--files":"FILES",
           "--iso":"ISO", "--atx":"ATX", "--files --usb-interface":"USB", "--hid":"HID",
           "--iso --media":"MEDIA", "--windows-read":"WINDOWS_READ",
           "--monitor-control":"MONITOR_CONTROL", "--pc-unlock":"PC_UNLOCK"}
    documented=[]
    for row in data["docs/TOOLS.md"].decode("utf8").splitlines():
        if not row.startswith("| ") or "\x60" not in row:
            continue
        _,label,_,column,_=row.split("|")
        names=re.findall(r"\x60([a-z0-9_]+)\x60", column)
        label=label.strip()
        if label=="Служба KVM":
            allowed=SERVICE
        elif label=="--windows-read или --pc-unlock":
            allowed=groups["WINDOWS_READ"] & groups["PC_UNLOCK"]
        else:
            allowed=groups[scope[label]]
            if label=="view":
                allowed=allowed-groups["HEALTH"]
            if label=="desktop":
                allowed=allowed-groups["VIEW"]
        if not names or not set(names)<=allowed or column.count("\x60")!=2*len(names):
            raise ValueError("Wrong documented permission group")
        documented.extend(names)
    if sorted(documented)!=expected:
        raise ValueError("Documentation differs from MCP catalogue")
    return dict(total=len(expected),native=len(NATIVE),extension=len(extra),profiles=len(expected)-len(SERVICE),
                service_only=len(SERVICE),public_catalogue="MATCH")


def source_tree(bundle):
    runtime=bundle.sources()
    paths=(ROOT/"tools/source-list.txt").read_text("ascii").splitlines()
    if paths!=sorted(set(paths)) or set(paths)&runtime.keys():
        raise ValueError("Duplicate source path")
    data=dict(runtime)
    for name in paths:
        path=ROOT/name
        if not path.resolve().is_relative_to(ROOT) or path.resolve()!=path:
            raise ValueError("Indirect source path")
        data[name]=path.read_bytes()
    validate_files(data)
    return data


def inspect(path, expected=None):
    if __package__:
        from . import bundle
    else:
        import bundle
    with tarfile.open(path, "r:*") as archive:
        files={}
        seen=set()
        prefix=None
        total=0
        for item in archive:
            root,sep,name=item.name.partition("/")
            if prefix is None:
                prefix=root
            if (root!=prefix or item.name in seen or len(seen)>=2000 or
                not re.fullmatch(r"TID-Guard(?:-[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?)?",root)):
                raise ValueError("Unexpected archive root or duplicate")
            seen.add(item.name)
            if item.isdir() and root!="TID-Guard" and (not sep or all(x not in ("",".","..") for x in name.split("/"))):
                continue
            total+=item.size
            if not sep or not item.isfile() or not 0<item.size<=64*1024**2 or total>256*1024**2:
                raise ValueError("Unexpected archive member")
            files[name]=archive.extractfile(item).read()
    if prefix is None:
        raise ValueError("Empty archive")
    result=check(files)
    if prefix=="TID-Guard":
        if expected is None:
            code=files['storage/exchange_windows.py']
            def get(pattern):
                matches=re.findall(pattern,code)
                if len(matches)!=1:
                    raise ValueError("Cannot verify package configuration")
                return matches[0].decode('ascii')
            cfg=bundle.parameters(get(rb"'storage_origin': 'https://([^']+)'"),
                                  get(rb"usb_kvm_ipv4='([^']+)'"),get(rb"usb_host_ipv4='([^']+)'"))
            expected=bundle.components(bundle.sources(),cfg)[0]
    else:
        expected=source_tree(bundle)
    if files.keys()!=expected.keys():
        raise ValueError("Archive paths differ from the approved list")
    for n,raw in files.items():
        ref=expected[n]
        if prefix!="TID-Guard" and not n.startswith('guard/web/') and not n.endswith(('.ico','.png','.gif','.mp4')):
            ref,raw=(b.replace(b'\r\n',b'\n') for b in (ref,raw))
        if ref!=raw:
            raise ValueError("Archive content differs: "+n)
    return dict(result,members=len(files))


if __name__=="__main__":
    import sys
    sys.path.insert(0,str(ROOT/"tools"))
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    try:
        print(json.dumps(inspect(parser.parse_args().archive),sort_keys=True))
    except (OSError,ValueError,TypeError,KeyError,IndexError,SyntaxError,tarfile.TarError) as error:
        parser.exit(2,"HOLD: archive or catalogue mismatch ("+type(error).__name__+").\n")
