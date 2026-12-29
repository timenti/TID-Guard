"""Upright HDMI screenshots and normalized coordinates on the selected TID Host display."""
import base64
import io
import json
import math
import re
import time
import threading


POWER_QUERY = {
    "waitFor": {"type":"string","enum":["off_or_asleep","video"]},
    "timeoutMs": {"type":"integer","minimum":100,"maximum":25000},
}
_watch = threading.Lock()


def power_readback(rpc, args, authorized):
    """Wait in the proxy, never in the ATX broker or under its power lock."""
    target = args.get("waitFor")
    if not args:
        start = time.monotonic()
        state = rpc("host_power_status", {})
        return dict(state, sampledAtMs=time.time_ns()//1_000_000,
                    observedMs=round((time.monotonic()-start)*1000))
    timeout = args.get("timeoutMs", 20000)
    if (set(args) - POWER_QUERY.keys() or target not in ("off_or_asleep", "video")
            or type(timeout) is not int or not 100 <= timeout <= 25000):
        raise ValueError("Invalid power observation")
    if not _watch.acquire(blocking=False):
        raise ValueError("A power observation is already running")
    try:
        start = time.monotonic()
        deadline = start + timeout / 1000
        edge = last = None
        samples = 0
        recheck = start + 1
        while True:
            if time.monotonic() >= recheck:
                if not authorized():
                    raise ValueError("Power observation no longer authorized")
                recheck = time.monotonic() + 1
            state = rpc("host_power_status", {})
            now = time.monotonic()
            sampled = time.time_ns() // 1_000_000
            samples += 1
            led, hdmi = state.get("power_led_on"), state.get("hdmi_signal")
            if type(led) is not bool or type(hdmi) is not bool:
                raise ValueError("Power signal unavailable")
            current = (led, hdmi)
            matches = current == ((True, True) if target == "video" else (False, False))
            if not matches:
                edge = None
            elif edge is None or last != current:
                edge = now
            last = current
            stable = edge is not None and now - edge >= .09 and now <= deadline
            if stable or now >= deadline:
                if not authorized():
                    raise ValueError("Power observation no longer authorized")
                return dict(state, matched=stable, samples=samples,
                            firstMatchMs=None if edge is None else round((edge-start)*1000),
                            observedMs=round((now-start)*1000), sampledAtMs=sampled)
            time.sleep(min(.1, deadline-now))
    finally:
        _watch.release()


def _image_result(meta, image):
    return {"structuredContent": meta, "content": [
        {"type": "text", "text": json.dumps(meta, ensure_ascii=False)}, image]}


def timed_result(result, start, ready):
    """Keep the original output schema. MCP metadata never contains input data."""
    end = time.monotonic()
    result.setdefault("_meta", {})["timenti.com/timing"] = {
        "preflightMs":round((ready-start)*1000), "workMs":round((end-ready)*1000),
        "completedAtMs":time.time_ns()//1_000_000,
    }
    return result


def _geometry(state):
    return tuple(state.get(k) for k in ("revision", "mode", "reason", "rotation", "projection"))


def _transform(result, state, args):
    from PIL import Image
    image, = [v for v in result["content"] if v["type"] == "image"]
    meta = dict(result["structuredContent"])
    if image.get("mimeType") != "image/jpeg" or len(image["data"]) > 6*1024*1024:
        raise ValueError("Invalid HDMI image")
    with Image.open(io.BytesIO(base64.b64decode(image["data"], validate=True)), formats=["JPEG"]) as src:
        if src.size != (meta["width"], meta["height"]) or max(src.size)>4096 or src.width*src.height>10_000_000:
            raise ValueError("Invalid HDMI frame size")
        turn = state.get("rotation", 0)
        size = state.get("projection")
        if turn:
            # Browser uses clockwise CSS rotation. Pillow ROTATE_90 is counterclockwise.
            out = src.transpose({90:Image.Transpose.ROTATE_270,180:Image.Transpose.ROTATE_180,
                                 270:Image.Transpose.ROTATE_90}[turn])
        elif size:
            w,h = size
            if type(w) is not int or type(h) is not int or min(w,h)<1:
                raise ValueError("Invalid projected desktop")
            scale = min(1, max(src.size)/max(w,h), math.sqrt(10_000_000/(w*h)))
            out = src.resize((max(1,round(w*scale)),max(1,round(h*scale))), Image.Resampling.BILINEAR)
        else:
            out = src
        width,height = out.size
        x,y,w,h = (args.get(k,0) for k in ("x","y","w","h"))
        if any(type(n) is not int or n<0 for n in (x,y,w,h)):
            raise ValueError("Invalid crop")
        if not w and not h and not x and not y:
            w,h=width,height
        if not w or not h or x+w>width or y+h>height:
            raise ValueError("Crop is outside the upright screen")
        if (w,h)!=(width,height):
            out=out.crop((x,y,x+w,y+h))
        buf=io.BytesIO()
        out.save(buf,format="JPEG",quality=args.get("quality",85))
        raw=buf.getvalue()
    meta.update(width=w,height=h,sourceWidth=width,sourceHeight=height,size=len(raw),
                content=dict(left=0,top=0,width=width,height=height),
                capture=dict(left=x,top=y,width=w,height=h))
    return _image_result(meta,dict(image,data=base64.b64encode(raw).decode("ascii")))


def status(call):
    try:
        return call("monitor_list", {})
    except (OSError,ValueError,KeyError):
        return {}


def frame(call, grab, args, state=None):
    if state is None:
        state=status(call)
    if not isinstance(args,dict) or set(args)-{"quality","timeoutMs","x","y","w","h"}:
        raise ValueError("Unknown screenshot arguments")
    if not state.get("rotation") and not state.get("projection"):
        shot=grab(args)
    else:
        quality=args.get("quality",85)
        if type(quality) is not int or not 1<=quality<=100:
            raise ValueError("Invalid JPEG quality")
        native={k:v for k,v in args.items() if k=="timeoutMs"}
        native["quality"]=max(88,quality)
        shot=_transform(grab(native),state,args)
    if state.get("mode") and _geometry(call("monitor_list",{}))!=_geometry(state):
        raise ValueError("Display changed during capture. Request a new screenshot.")
    return shot


def _in_transition(shot):
    # During Windows' display-change animation the whole desktop shrinks.
    # A reduced JPEG decode is enough to see the dark border on all sides.
    from PIL import Image
    image, = [v for v in shot["content"] if v["type"]=="image"]
    with Image.open(io.BytesIO(base64.b64decode(image["data"],validate=True)),formats=["JPEG"]) as src:
        src.draft("L",(1,1))
        w,h=src.size
        if min(w,h)<32:
            return False
        for edge in ((0,0,w,1),(0,h-1,w,h),(0,0,1,h),(w-1,0,w,h)):
            strip=src.crop(edge).convert("L")
            if sum(strip.histogram()[:22]) < .94*strip.width*strip.height:
                return False
    return True


def switch(call,grab,params):
    if (not isinstance(params,dict) or set(params)!={"monitor","revision"} or
            type(params["monitor"]) is not int or not 1<=params["monitor"]<=64 or
            not isinstance(params["revision"],str) or
            re.fullmatch(r"[a-f0-9]{32}",params["revision"]) is None):
        raise ValueError("Invalid display selection")
    started=time.monotonic()
    before=call("monitor_list",{})
    state=call("monitor_select",params)
    switched=time.monotonic()
    if state.get("mode")!=params["monitor"] or state.get("revision")!=params["revision"]:
        raise ValueError("Display changed. Refresh monitor_list.")
    try:
        # Windows confirms before the HDMI receiver drains its prior output.
        # Discard the transition capture locally, never send it over MCP.
        discarded=None
        if _geometry(before)!=_geometry(state):
            try:
                discarded=grab({"quality":35,"timeoutMs":800})["structuredContent"].get("captureId")
            except (ValueError,OSError,KeyError,TypeError):
                pass
            remaining=0.90-(time.monotonic()-switched)
            if remaining>0:
                time.sleep(remaining)
        shot=frame(call,grab,{"quality":72,"timeoutMs":1400},state)
        if _geometry(before)!=_geometry(state) and _in_transition(shot):
            discarded=shot["structuredContent"].get("captureId")
            shot=frame(call,grab,{"quality":72,"timeoutMs":1400},state)
        meta=shot["structuredContent"]
        if discarded and meta.get("captureId")==discarded:
            raise ValueError("HDMI has not advanced")
        image, = [v for v in shot["content"] if v["type"]=="image"]
        info={k:meta[k] for k in ("width","height","sourceWidth","sourceHeight","size","captureId","capturedAt") if k in meta}
        return _image_result(dict(state,screenshot=info,screenshot_ok=True,
                                 switchMs=round((switched-started)*1000),
                                 totalMs=round((time.monotonic()-started)*1000)),image)
    except (ValueError, KeyError, TypeError, OSError, ImportError, RuntimeError):
        # A capture failure must never replay a completed display switch.
        meta=dict(state,screenshot_ok=False,message="Switch accepted. Verify monitor_list and screenshot before input.")
        return {"structuredContent":meta,"content":[{"type":"text","text":json.dumps(meta)}]}


def absolute(call, native, name, args, *, verified=None):
    if args.get("coordinateSpace","content") not in ("source","content"):
        raise ValueError("Unknown coordinate space")
    x,y=args.get("x"),args.get("y")
    if any(type(n) not in (int,float) or not 0<=n<=1 for n in (x,y)):
        raise ValueError("Expected normalized coordinates")
    if name=="click_mouse":
        count=args.get("clicks",1)
        if args.get("button") not in ("left","middle","right","back","forward") or type(count) is not int or not 1<=count<=5:
            raise ValueError("Invalid click")
    state=status(call) if verified is None else verified
    if not state.get("mode"):
        return native(name,args)
    point=dict(monitor=state["mode"],revision=state["revision"],x=round(x*65535),y=round(y*65535))
    reply=call("monitor_point",point)
    if reply.get("native") is True:
        if verified is not None:
            raise ValueError("Desktop changed. Verify the current screen.")
        return native(name,args)
    if reply.get("ok") is not True:
        raise ValueError("Pointer movement not confirmed")
    if name=="click_mouse":
        # Relative HID clicks stay at the pointer positioned by TID Host.
        return native(name,dict(mode="relative",button=args["button"],clicks=count))
    return {"structuredContent":{"ok":True},"content":[{"type":"text","text":'{"ok":true}'}]}


VISUAL_ACTIONS = {"move_mouse", "click_mouse", "press_keys", "type_text", "scroll_mouse"}
VISUAL_SCOPE = {"monitor_list", "monitor_select", "screenshot", "pc_status", "hid_release"}
INSPECT_SCOPE = {"monitor_list", "monitor_select", "screenshot", "pc_status", "host_power_status"}


def inspect_desktop(call, console, power, grab, authorized):
    """Single read-only observation. No input, unlock data, stored frames or retries."""
    start = time.monotonic()

    def check():
        signal = power("host_power_status", {})
        current = console()
        if (signal.get("power_led_on") is not True or signal.get("hdmi_signal") is not True
                or current.get("verified") is not True or current.get("console_state") != "unlocked"):
            raise ValueError("An active, verified desktop is required")
        return current.get("console_session_id"), current.get("console_account_sid")

    state = call("monitor_list", {})
    mode, revision = state.get("mode"), state.get("revision")
    if (type(mode) is not int or not 1 <= mode <= 64
            or not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{32}", revision)
            or not isinstance(state.get("monitors"), list)
            or sum(isinstance(m, dict) and type(m.get("id")) is int and m["id"] == mode
                   for m in state["monitors"]) != 1):
        raise ValueError("Cannot identify the selected display")
    identity = check()
    if not authorized():
        raise ValueError("Desktop observation no longer authorized")
    ready = time.monotonic()
    shot = frame(call, grab, {"quality": 65, "timeoutMs": 1000}, state)
    captured = time.monotonic()
    meta = shot["structuredContent"]
    image, = [item for item in shot["content"] if item.get("type") == "image"]
    if (meta.get("ok") is not True or not meta.get("captureId")
            or image.get("mimeType") != "image/jpeg" or not image.get("data")
            or check() != identity or not authorized()):
        raise ValueError("Cannot verify desktop after capture")
    end = time.monotonic()
    if end - start > 1.5:
        raise ValueError("Desktop observation expired")
    info = dict(state, screenshot_ok=True, console_verified=True, console_state="unlocked",
                hdmi_signal=True, power_led_on=True,
                frame={k:meta[k] for k in ("width","height","captureId","capturedAt") if k in meta},
                preflightMs=round((ready-start)*1000), frameCheckMs=round((captured-ready)*1000),
                postprocessMs=round((end-captured)*1000), totalMs=round((end-start)*1000))
    return _image_result(info, image)


# Optional crop of a new, already oriented desktop frame. Never changes input
# coordinates or permits input. Retain all pixels in the requested rectangle.
REGION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "description": ("Lossless PNG of this upright screen rectangle only. Include expected "
                    "full-frame dimensions. Input coordinates remain full-frame. "
                    "Use a fresh full view if context or focus is uncertain."),
    "properties": {k: {"type": "integer", "minimum": 0 if k in ("left","top") else 1,
                       "maximum": 4096}
                   for k in ("left","top","width","height","sourceWidth","sourceHeight")},
    "required": ["left","top","width","height","sourceWidth","sourceHeight"]
}


def checked_region(area):
    if (type(area) is not dict or set(area) != set(REGION_SCHEMA["required"])
            or any(type(v) is not int or v<0 or v>4096 for v in area.values())):
        raise ValueError("Invalid desktop rectangle")
    x,y,w,h,sw,sh = [area[k] for k in REGION_SCHEMA["required"]]
    if (min(w,h)<1 or x+w>sw or y+h>sh or w*h>768*1024 or sw*sh>10_000_000):
        raise ValueError("Desktop rectangle outside limits")
    return x,y,w,h,sw,sh


def crop_reply(result, region):
    """Package one verified capture, with immutable global geometry and ID."""
    from PIL import Image
    x,y,w,h,sw,sh = checked_region(region)
    data = result["structuredContent"]
    meta = data["frame"]
    if (data.get("screenshot_ok") is not True or not meta.get("captureId")
            or (meta.get("width"),meta.get("height")) != (sw,sh) or "capture" in meta):
        raise ValueError("Changed source geometry")
    image, = [v for v in result["content"] if v.get("type")=="image"]
    if image.get("mimeType")!="image/jpeg" or len(image["data"])>6*1024*1024:
        raise ValueError("Invalid desktop source")
    buf=io.BytesIO()
    with Image.open(io.BytesIO(base64.b64decode(image["data"],validate=True)), formats=["JPEG"]) as src:
        if src.size!=(sw,sh):
            raise ValueError("Unexpected desktop size")
        src.crop((x,y,x+w,y+h)).convert("RGB").save(buf,"PNG",compress_level=2)
    raw=buf.getvalue()
    area=dict(left=x,top=y,width=w,height=h)
    frame_meta=dict(meta,sourceWidth=sw,sourceHeight=sh,width=w,height=h,capture=area)
    return _image_result(dict(data,frame=frame_meta),
                         dict(type="image",mimeType="image/png",
                              data=base64.b64encode(raw).decode("ascii")))


def _region_grid(shot, area):
    """Small ephemeral luma samples for frame scheduling. Never authorize input."""
    from PIL import Image
    x,y,w,h,sw,sh=checked_region(area)
    data=shot["structuredContent"]
    image,=[i for i in shot["content"] if i.get("type")=="image"]
    if (data.get("ok") is not True or not data.get("captureId")
            or (data["width"],data["height"])!=(sw,sh)
            or image.get("mimeType")!="image/jpeg" or len(image["data"])>6*1024*1024):
        raise ValueError("Invalid region sample")
    with Image.open(io.BytesIO(base64.b64decode(image["data"],validate=True)), formats=["JPEG"]) as pic:
        if pic.size!=(sw,sh):
            raise ValueError("Frame dimensions changed")
        pic.draft("L",(max(1,sw//4),max(1,sh//4)))
        pw,ph=pic.size
        box=(x*pw//sw,y*ph//sh,((x+w)*pw+sw-1)//sw,((y+h)*ph+sh-1)//sh)
        return pic.crop(box).convert("L").resize((32,20)).tobytes()


def _region_capture(read, area, valid, earliest, clock=time.monotonic, sleep=time.sleep):
    """Use the settling interval to detect transitions. Never repeat the HID action."""
    previous=None
    seen=set()
    # Limit work on video or a continuously animated desktop.
    until=earliest+0.78
    for attempt in range(5):
        if attempt:
            if not valid():
                raise ValueError("Console changed during observation")
            remaining=earliest-clock()
            if remaining>0:
                sleep(remaining)
        shot=read()
        key=shot["structuredContent"].get("captureId")
        if not key or key in seen:
            raise ValueError("Duplicate or missing transition frame")
        seen.add(key)
        grid=_region_grid(shot,area)
        if previous is not None:
            motional=sum(abs(a-b)>12 for a,b in zip(previous,grid))
            if motional<=len(grid)//40 or clock()>=until:
                break
        previous=grid
    # Return only a new frame. The caller still verifies identity and the client
    # independently checks its target and context, including on timeout.
    return shot,len(seen)


TILE_SCHEMA = {
    "type":"object", "additionalProperties":False,
    "description": ("For an unlocked desktop, return up to ten small UI areas in one vertical PNG, "
                    "with original coordinates in frame.tiles. Use only public UI controls for "
                    "optional hint (8x8 row-major grayscale thumbnail, hex). Hints only schedule "
                    "a fresh preview. Verify actual pixels and focus independently before any next action."),
    "properties":{
        "sourceWidth":{"type":"integer","minimum":1,"maximum":4096},
        "sourceHeight":{"type":"integer","minimum":1,"maximum":4096},
        "areas":{"type":"array","minItems":1,"maxItems":10,"items":{
            "type":"object","additionalProperties":False,
            "properties":{**{k:REGION_SCHEMA["properties"][k] for k in ("left","top","width","height")},
                          "hint":{"type":"string","pattern":"^[a-f0-9]{128}$"}},
            "required":["left","top","width","height"]}}
    },
    "required":["sourceWidth","sourceHeight","areas"]
}


def _tile_plan(spec):
    if (type(spec) is not dict or set(spec)!=set(TILE_SCHEMA["required"])
            or type(spec["areas"]) is not list or not 1<=len(spec["areas"])<=10):
        raise ValueError("Invalid UI areas")
    width=height=0
    plan=[]
    for box in spec["areas"]:
        if type(box) is not dict or set(box)-{"left","top","width","height","hint"}:
            raise ValueError("Invalid UI area")
        hint=box.get("hint")
        if "hint" in box and (type(hint) is not str or not re.fullmatch("[a-f0-9]{128}",hint)):
            raise ValueError("Invalid UI hint")
        rect={k:v for k,v in box.items() if k!="hint"}
        x,y,w,h,sw,sh=checked_region(dict(rect,sourceWidth=spec["sourceWidth"],
                                         sourceHeight=spec["sourceHeight"]))
        if w<8 or h<8 or w*h>65536:
            raise ValueError("Invalid tile size")
        width=max(width,w)
        plan.append((dict(rect,row=height),bytes.fromhex(hint) if hint else None))
        height+=h
    if width*height>512*1024 or height>4096:
        raise ValueError("Combined UI areas too large")
    return (sw,sh),(width,height),plan


def _tiles_once(shot, plan, seen):
    from PIL import Image
    source,size,areas=plan
    data=shot["structuredContent"]
    image,=[i for i in shot["content"] if i.get("type")=="image"]
    key=data.get("captureId")
    if (data.get("ok") is not True or not key or key in seen
            or (data["width"],data["height"])!=source
            or image.get("mimeType")!="image/jpeg" or len(image["data"])>6*1024*1024):
        raise ValueError("Invalid tile source")
    seen.add(key)
    matched=True
    canvas=Image.new("RGB",size)
    with Image.open(io.BytesIO(base64.b64decode(image["data"],validate=True)),formats=["JPEG"]) as pic:
        if pic.size!=source:
            raise ValueError("Unexpected frame dimensions")
        for rect,hint in areas:
            x,y,w,h=(rect[k] for k in ("left","top","width","height"))
            part=pic.crop((x,y,x+w,y+h)).convert("RGB")
            if hint is not None:
                grid=part.convert("L").resize((8,8),resample=Image.Resampling.BOX).tobytes()
                matched &= sum(abs(a-b) for a,b in zip(grid,hint))<=64*9
            canvas.paste(part,(0,rect["row"]))
    return canvas,matched


def _observe_tiles(read,valid,plan,settle,clock=time.monotonic):
    # No held HID lease, no retries of actions. Only poll fresh frames on an
    # authorized desktop. A missed hint returns real pixels for client review.
    start=clock()
    seen=set()
    time.sleep(settle/1000)
    for count in range(1,7):
        if count>1 and not valid():
            raise ValueError("Console changed during preview")
        shot=read()
        canvas,matched=_tiles_once(shot,plan,seen)
        if matched or clock()-start>=1.55:
            break
    out=io.BytesIO()
    canvas.save(out,"PNG",compress_level=2)
    if not valid():
        raise ValueError("Console changed while packing preview")
    source,size,areas=plan
    data=shot["structuredContent"]
    meta={k:data[k] for k in ("captureId","capturedAt") if k in data}
    meta.update(sourceWidth=source[0],sourceHeight=source[1],width=size[0],height=size[1],
                tiles=[rect for rect,_ in areas])
    return meta,{"type":"image","mimeType":"image/png",
                 "data":base64.b64encode(out.getvalue()).decode("ascii")},count,matched


def visual_schema(tool, *, allow_region=True):
    """Keep the original vendor arguments and result available to older clients."""
    spec = tool.get("inputSchema", {})
    if tool.get("name") not in VISUAL_ACTIONS or not isinstance(spec.get("properties"), dict):
        return tool
    fields = dict(spec["properties"])
    fields["visual"] = {
        "type":"object", "additionalProperties":False,
        "required":["monitor","revision","focus_verified"],
        "properties":{
            "monitor":{"type":"integer","minimum":1,"maximum":64},
            "revision":{"type":"string","pattern":"^[a-f0-9]{32}$"},
            "focus_verified":{"type":"boolean","enum":[True]},
            "settleMs":{"type":"integer","minimum":0,"maximum":400},
        },
        "description":"Only on a verified unlocked desktop. One short input plus fresh upright JPEG. "
                      "Use absolute coordinates, or move_mouse relative with two integer deltas (-127..127) on a visible mirrored landscape desktop. Inspect the result before further input. Never replay on capture failure.",
    }
    if allow_region:
        fields["visual"]["properties"]["tiles"] = TILE_SCHEMA
        fields["visual"]["properties"]["region"] = dict(REGION_SCHEMA,
            description=REGION_SCHEMA["description"]+" With settleMs >= 250 on clicks and shortcuts, "
                        "observe the requested area for motion before returning, within a bounded time. "
                        "Always verify the target independently.")
    if tool["name"] == "move_mouse":
        fields["visual"]["properties"]["pointerPreview"] = {
            "type":"boolean", "enum":[True],
            "description":"Absolute move only. Return a fresh PNG crop around the requested point. "
                          "Never infer focus from a crop. Coordinates stay relative to the full display."}
    return dict(tool,inputSchema=dict(spec,properties=fields))


def checked_console(rpc):
    s=rpc("pc_status",{})
    if (s.get("console_verified") is not True or s.get("console_state")!="unlocked"
            or not s.get("console_account_sid") or s.get("console_session_id") is None):
        raise ValueError("Verified unlocked console required")
    return dict(verified=True,console_state="unlocked",console_session_id=s["console_session_id"],
                console_account_sid=s["console_account_sid"])


def live_capture(snapshot, native, authorized, args):
    """Use only the already configured observer. Never request a cached frame."""
    if snapshot is None:
        return native(args)
    if not authorized():
        raise ValueError("Capture no longer authorized")
    try:
        result = snapshot(args)
    except (ValueError, OSError):
        # A fresh native capture rechecks access. Never dispatch input here.
        if not authorized():
            raise ValueError("Capture no longer authorized") from None
        return native(args)
    meta = result.get("structuredContent", {})
    if (meta.get("ok") is not True or meta.get("source") != "pro-venc-mjpeg"
            or not meta.get("captureId") or not authorized()):
        raise ValueError("Unverified capture")
    return result


def _pointer_preview(shot, x, y):
    # frame() already returned an upright image and checked the display revision.
    meta = shot["structuredContent"]
    width, height = meta["width"], meta["height"]
    if (meta.get("ok") is not True or not meta.get("captureId")
            or any(type(v) is not int or not 1 <= v <= 4096 for v in (width, height))):
        raise ValueError("Invalid pointer frame")
    w, h = min(width, 480), min(height, 320)
    left = min(width-w, max(0, round(x*(width-1))-w//2))
    top = min(height-h, max(0, round(y*(height-1))-h//2))
    from PIL import Image
    image, = [v for v in shot["content"] if v["type"] == "image"]
    if image.get("mimeType") != "image/jpeg" or len(image["data"]) > 6*1024*1024:
        raise ValueError("Invalid pointer image")
    buf = io.BytesIO()
    with Image.open(io.BytesIO(base64.b64decode(image["data"],validate=True)), formats=["JPEG"]) as src:
        if src.size != (width,height) or width*height > 10_000_000:
            raise ValueError("Pointer geometry mismatch")
        src.crop((left,top,left+w,top+h)).save(buf, "PNG", compress_level=1)
    raw = buf.getvalue()
    return _image_result(dict(meta,width=w,height=h,sourceWidth=width,sourceHeight=height,size=len(raw),
        capture=dict(left=left,top=top,width=w,height=h)),
        dict(type="image",mimeType="image/png",data=base64.b64encode(raw).decode("ascii")))


def visual_step(call, console, native, grab, guard, release, name, params):
    """One action per observation. Do not retain input text or screenshots."""
    start=time.monotonic()
    args=dict(params)
    ctx=args.pop("visual",None)
    if (name not in VISUAL_ACTIONS or not isinstance(ctx,dict)
            or set(ctx)-{"monitor","revision","focus_verified","settleMs","pointerPreview","region","tiles"}
            or ctx.get("focus_verified") is not True or type(ctx.get("monitor")) is not int
            or not 1<=ctx["monitor"]<=64 or not isinstance(ctx.get("revision"),str)
            or not re.fullmatch("[a-f0-9]{32}",ctx["revision"])):
        raise ValueError("Verify the current monitor and focus before input")
    tile_plan=None
    if "tiles" in ctx:
        if "region" in ctx or "pointerPreview" in ctx:
            raise ValueError("Choose one preview type")
        tile_plan=_tile_plan(ctx["tiles"])
    if "region" in ctx:
        checked_region(ctx["region"])
        if "pointerPreview" in ctx:
            raise ValueError("Choose one preview type")
    if "pointerPreview" in ctx and (ctx["pointerPreview"] is not True or
            name!="move_mouse" or args.get("mode")!="absolute"):
        raise ValueError("Preview requires absolute movement")
    settle=ctx.get("settleMs",50 if name=="move_mouse" else 100)
    if type(settle) is not int or not 0<=settle<=400:
        raise ValueError("Invalid frame delay")
    pointer=name in ("move_mouse","click_mouse")
    relative=name=="move_mouse" and args.get("mode")=="relative"
    if relative:
        if (set(args)!={"mode","deltaX","deltaY"}
                or any(type(args[k]) is not int or abs(args[k])>127 for k in ("deltaX","deltaY"))
                or not (args["deltaX"] or args["deltaY"])):
            raise ValueError("Use a single short relative movement")
    elif pointer:
        allowed={"x","y","mode","coordinateSpace"}
        if name=="click_mouse":
            allowed.update(("button","clicks"))
        if (set(args)-allowed or args.get("mode")!="absolute" or
                type(args.get("clicks",1)) is not int or not 1<=args.get("clicks",1)<=2):
            raise ValueError("Use one absolute pointer action")
    elif name=="type_text":
        args.setdefault("delayMs",4)
        if (set(args)-{"text","delayMs"} or not isinstance(args.get("text"),str)
                or not re.fullmatch(r"[ -~]{1,24}",args["text"])
                or type(args["delayMs"]) is not int or not 0<=args["delayMs"]<=40):
            raise ValueError("Use short printable text only")
    elif name=="press_keys":
        keys=args.get("keys")
        if (set(args)-{"keys","holdMs"} or not isinstance(keys,list) or not 1<=len(keys)<=6
                or any(not isinstance(k,str) or not re.fullmatch("[A-Za-z][A-Za-z0-9]{1,23}",k) for k in keys)
                or type(args.get("holdMs",50)) is not int or not 20<=args.get("holdMs",50)<=300):
            raise ValueError("Use a single short key chord")
    elif set(args)!={"deltaY"} or type(args["deltaY"]) is not int or not 1<=abs(args["deltaY"])<=4:
        raise ValueError("Use a small scroll step")

    def desktop():
        s=console()
        if s.get("verified") is not True or s.get("console_state")!="unlocked":
            return None
        # Compare optional broker identities locally. Never include them in a frame.
        return (s.get("console_session_id"), s.get("console_account_sid"))

    sent=False
    def send(action,arguments):
        nonlocal sent
        if action == "click_mouse":
            # A monitor_point request can stall on USB after positioning the
            # pointer. Never send a late HID click into a different desktop.
            if (time.monotonic()-start>1.5 or _geometry(call("monitor_list",{}))!=_geometry(state)
                    or desktop()!=identity or time.monotonic()-start>1.5):
                raise ValueError("Pointer moved. Click cancelled. Verify the current desktop.")
        sent=True
        reply=native(action,arguments)
        answer=reply.get("structuredContent") or {}
        complete = answer.get("ok") is True
        if action == "type_text":
            complete = (type(answer.get("typed")) is int and answer["typed"] == len(arguments["text"])
                        and answer.get("skippedCount") == 0 and answer.get("ok",True) is True)
        if reply.get("isError") or not complete or answer.get("skippedCount"):
            raise ValueError("Incomplete input")
        return reply

    try:
        with guard():
            state=call("monitor_list",{})
            identity=desktop()
            if (state.get("mode")!=ctx["monitor"] or state.get("revision")!=ctx["revision"]
                    or identity is None or time.monotonic()-start>1.5):
                raise ValueError("Verify the current desktop. Input was not started.")
            if relative and (state.get("reason")!="mirrored" or state.get("rotation")!=0):
                raise ValueError("Verify an unrotated mirrored monitor before relative movement")
            ready=time.monotonic()
            result=absolute(call,send,name,args,verified=state) if pointer and not relative else send(name,args)
            done=time.monotonic()
    except Exception:
        if not sent:
            raise
        # The broker acquires desktop.lock itself. Never call it while holding that lock.
        try:
            release()
        except Exception:
            raise ValueError("Input and release unconfirmed. Stop and check HID.") from None
        raise ValueError("Input outcome unknown. Neutral reports sent. Do not replay.") from None
    returned=result.get("structuredContent") or {}
    info={k:returned[k] for k in ("ok","typed","skippedCount") if type(returned.get(k)) in (bool,int)}
    info.update(inputReturned=True,screenshot_ok=False,preflightMs=round((ready-start)*1000),
                actionMs=round((done-ready)*1000))
    try:
        def capture_once(options):
            before=time.monotonic()
            raw=grab(options)
            info["captureMs"]=info.get("captureMs",0)+round((time.monotonic()-before)*1000)
            return raw
        def read_frame():
            return frame(call,capture_once,{"timeoutMs":1000,"quality":65},state)
        if tile_plan is not None:
            meta,image,count,matched=_observe_tiles(read_frame,lambda:desktop()==identity,tile_plan,settle)
            info.update(screenshot_ok=True,frame=meta,monitor=ctx["monitor"],revision=ctx["revision"],
                        regionSamples=count,hintMatched=matched,settleMs=settle,
                        observationMs=round((time.monotonic()-done)*1000),
                        totalMs=round((time.monotonic()-start)*1000))
            return _image_result(info,image)
        if "region" in ctx and settle>=250 and name in ("press_keys","click_mouse"):
            # Only explicit longer transition observations use the additional
            # checks. Immediate previews, pointer motion and typing stay single-shot.
            capture=time.monotonic()
            shot,count=_region_capture(read_frame,ctx["region"],lambda: desktop()==identity,
                                       done+settle/1000)
            info.update(regionSamples=count,settleMs=settle,
                        observationMs=round((time.monotonic()-capture)*1000))
        else:
            time.sleep(settle/1000)
            capture=time.monotonic()
            info["settleMs"]=round((capture-done)*1000)
            shot=read_frame()
        if ctx.get("pointerPreview"):
            shot=_pointer_preview(shot,args["x"],args["y"])
        image,=[i for i in shot["content"] if i.get("type")=="image"]
        meta=shot["structuredContent"]
        if not meta.get("captureId") or ("region" not in ctx and desktop()!=identity):
            raise ValueError("Frame or desktop not verified")
        info["postprocessMs"]=max(0,round((time.monotonic()-capture)*1000)-info["captureMs"])
        info.update(screenshot_ok=True,monitor=ctx["monitor"],revision=ctx["revision"],
                    frame={k:meta[k] for k in ("captureId","capturedAt","width","height") if k in meta},
                    frameCheckMs=round((time.monotonic()-capture)*1000),
                    totalMs=round((time.monotonic()-start)*1000))
        if ctx.get("pointerPreview"):
            info["frame"].update({k:meta[k] for k in ("sourceWidth","sourceHeight","capture")})
        result=_image_result(info,image)
        if "region" in ctx:
            result=crop_reply(result,ctx["region"])
            if desktop()!=identity:
                raise ValueError("Console changed while preparing region")
            meta=result["structuredContent"]
            meta["regionMs"]=round((time.monotonic()-capture)*1000)-info["frameCheckMs"]
            meta["totalMs"]=round((time.monotonic()-start)*1000)
            result["content"][0]["text"]=json.dumps(meta)
        return result
    except Exception:
        info["screenshot_ok"]=False
        info.pop("frame",None)
        info["message"]="Input returned. Verify a new screenshot before continuing. Do not replay."
        return {"structuredContent":info,"content":[{"type":"text","text":json.dumps(info)}]}
