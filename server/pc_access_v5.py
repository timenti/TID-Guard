"""PC Access v5 display verifier. No UI input, vault, network or credential API.

The caller supplies an independent verified console observation and a locally
approved reference. A match is display evidence only, never permission to log in.
"""
from dataclasses import dataclass, field
import time
import datetime
import io
import base64
from PIL import Image, ImageChops

class Refuse(ValueError):
    pass

def require(condition, reason):
    if not condition:
        raise Refuse(reason)


@dataclass(frozen=True)
class Profile:
    target: str
    account: str = field(repr=False)
    profile: str
    revision: str
    session: int
    instance: str
    sequence: int

    @classmethod
    def from_success(cls, status):
        require(status.get("console_state") == "unlocked", "no_verified_binding")
        return cls._previous(status)

    @classmethod
    def observe_locked(cls, status):
        """Only for read-only observation of the previous, still-bound session."""
        require(status.get("console_state") == "locked", "expected_locked")
        profile = cls._previous(status)
        profile.check(status)
        return profile

    @classmethod
    def _previous(cls, status):
        last = status.get("last") or {}
        require(status.get("console_verified") is True and status.get("active") in (None,False)
                and status.get("state") == "ready"
                and status.get("backend_configured") is True and status.get("provisioned") is True
                and last.get("state") == "succeeded" and last.get("code") == "verified_unlocked"
                and last.get("attempt_reserved") is True and last.get("cleanup_complete") is True
                and status.get("console_account_sid") == last.get("account_sid")
                and type(status.get("console_session_id")) is int
                and status.get("console_session_id") == last.get("session_id")
                and status.get("instance") == last.get("instance"), "no_verified_binding")
        v = cls(last.get("target_id"),last.get("account_sid"),last.get("profile_id"),
                last.get("profile_revision"),last.get("session_id"),last.get("instance"),
                last.get("sequence"))
        require(all(type(x) is str and x.strip() for x in (v.target,v.account,v.profile,v.revision,v.instance))
                and type(v.session) is int and v.session>0
                and type(v.sequence) is int and v.sequence>0
                and type(status.get("next_sequence")) is int
                and status["next_sequence"] == v.sequence+1,"invalid_binding")
        return v

    def check(self, status):
        op = status.get("last") or {}
        require(status.get("console_verified") is True and status.get("backend_configured") is True
                and status.get("provisioned") is True and status.get("active") in (None,False)
                and status.get("state") == "ready" and op.get("cleanup_complete") is True
                and op.get("state") == "succeeded" and op.get("code") == "verified_unlocked"
                and op.get("attempt_reserved") is True
                and type(op.get("session_id")) is int and op.get("session_id")==self.session
                and type(op.get("sequence")) is int and op.get("sequence")==self.sequence
                and type(status.get("next_sequence")) is int and status["next_sequence"]==self.sequence+1
                and status.get("instance")==self.instance==op.get("instance")
                and op.get("profile_id")==self.profile and op.get("target_id")==self.target
                and op.get("account_sid")==self.account and op.get("profile_revision")==self.revision,
                "binding_changed")
        require(type(status.get("console_session_id")) is int
                and status.get("console_session_id")==self.session,"session_changed")
        mode=status.get("console_state")
        if mode=="unlocked":
            require(status.get("console_account_sid")==self.account,"wrong_account")
            raise Refuse("already_unlocked")
        if mode=="locked":
            require(status.get("console_account_sid")==self.account,"wrong_account")
        elif mode=="logon":
            # Last successful login cannot bind a new session or its selected user.
            raise Refuse("missing_prelogin_binding")
        else:
            raise Refuse("unknown_console")


@dataclass(frozen=True)
class Sample:
    stream: str
    serial: int
    frame: str
    captured: float
    image: Image.Image = field(repr=False)

    def fresh(self, now):
        require(all(type(x) is str and x.strip() for x in (self.stream,self.frame))
                and type(self.serial) is int and self.serial>0
                and 0<=now-self.captured<.75,"old_frame")
        w,h=self.image.size
        require(640<=w<=4096 and 480<=h<=4096 and w*h<=10_000_000,"geometry")


def decode_fresh(result, started, received, wall):
    header = result["structuredContent"]
    require(header["ok"] is True and header["coordinateSpace"]=="source"
            and header["source"]=="pro-venc-mjpeg" and header["captureMethod"]=="root_snapshot_socket"
            and header["width"]==header["sourceWidth"] and header["height"]==header["sourceHeight"]
            and header["capture"]==header["content"]==dict(left=0,top=0,width=header["width"],height=header["height"]),
            "capture_geometry")
    timestamp = datetime.datetime.fromisoformat(header["capturedAt"].replace("Z","+00:00"))
    require(timestamp.tzinfo is not None and 0<=wall-timestamp.timestamp()<1+(received-started)
            and 0<=received-started<.75, "capture_age")
    images = [p for p in result["content"] if p["type"]=="image"]
    require(len(images)==1 and images[0]["mimeType"]=="image/jpeg","capture_format")
    raw = base64.b64decode(images[0]["data"],validate=True)
    require(len(raw)==header["size"] and 0<len(raw)<=16000000,"capture_size")
    image = Image.open(io.BytesIO(raw))
    require(image.format=="JPEG" and image.size==(header["width"],header["height"]),"capture_dimensions")
    sample = Sample(header["sessionId"],header["sequence"],header["captureId"],started,image)
    sample.fresh(received)
    return sample


def ranges(flags):
    begin=None
    for i,yes in enumerate((*flags,False)):
        if yes and begin is None:
            begin=i
        elif not yes and begin is not None:
            yield begin,i
            begin=None


def field_position(image):
    """Locate a unique active input underline. No fixed monitor coordinates."""
    w,h=image.size
    # Search below the label. Reject unknown themes, dialogs and ambiguous lines.
    left=max(0,w//2-min(w//2,min(w,h)//2))
    top=h//2
    bottom=min(h,top+min(w,h)*2//5)
    crop=image.crop((left,top,w-left,bottom)).convert("RGB")
    r,g,b=crop.split()
    blue=ImageChops.subtract(b,r).point(lambda x:255 if x>=40 else 0)
    blue=ImageChops.darker(blue,ImageChops.subtract(b,g).point(lambda x:255 if x>=14 else 0))
    mid=blue.width//2
    col=blue.crop((mid,0,mid+1,blue.height)).tobytes()
    options=[]
    for y0,y1 in ranges(col):
        if y1-y0>max(6,min(w,h)//80):
            continue
        row=blue.crop((0,(y0+y1-1)//2,blue.width,(y0+y1-1)//2+1)).tobytes()
        for x0,x1 in ranges(row):
            length=x1-x0
            if (max(112,min(w,h)*.10)<=length<=min(w*.76,min(w,h)*.75)
                    and abs(x0+x1-2*mid)<=max(6,length*.05)):
                options.append((left+x0,top+y1,left+x1))
    require(len(options)==1,"field_not_unique" if options else "no_focused_field")
    return options[0]


def segments(frame):
    """Positive list of named controls, in units of measured input width.
    Do not include surrounding wallpaper, the photograph or an image of the PC.
    """
    x,y,end=field_position(frame)
    width=end-x
    mid=frame.width//2
    roles={}
    # The label and provider must both be present. Nothing above the label is used.
    for role,half,upper,lower in (
            ("label",.96,.687,.555),("provider",.137,.532,.368),
            ("prompt",.68,.342,.165),("input",.535,.15,-.03),
            ("recovery",.62,-.054,-.193)):
        box=(mid-round(half*width), y-round(upper*width),
             mid+round(half*width),y-round(lower*width))
        require(0<=box[0]<box[2]<=frame.width and 0<=box[1]<box[3]<=frame.height,"incomplete_panel")
        part=frame.crop(box).convert("L")
        lo,hi=part.getextrema()
        require(hi-lo>=38 and sum(part.histogram()[lo+33:])>=12,"missing_"+role)
        roles[role]=part
    return (x,y,end),roles


@dataclass(frozen=True)
class VisualReference:
    profile: Profile
    size: tuple
    position: tuple
    fields: dict = field(repr=False)


def reference_from_approved_empty(profile, image):
    """Only for a locally reviewed EMPTY field. Never called by verification."""
    pos,parts=segments(image)
    return VisualReference(profile,image.size,pos,parts)


def compare(reference, sample):
    require(sample.size==reference.size,"geometry_changed")
    pos,parts=segments(sample)
    require(pos==reference.position,"field_moved")
    require(parts.keys()==reference.fields.keys(),"incomplete_reference")
    for role,actual in parts.items():
        expected=reference.fields[role]
        require(actual.size==expected.size,"layout_changed")
        # No mean over the entire display and no inferred masks. Reject a
        # changed glyph in any monitored control, including the empty field.
        h=ImageChops.difference(actual,expected).histogram()
        require(not sum(h[33:]) and sum((k-12)*n for k,n in enumerate(h) if k>12)<=256,
                "changed_"+role)


class Verifier:
    """One bounded observation, fail closed. No retries after mismatch."""
    def __init__(self, reference, status, now=time.monotonic):
        self.ref=reference
        self.now=now
        reference.profile.check(status)
        self.mode=status["console_state"]
        self.seq=status.get("next_sequence")
        require(type(self.seq) is int and self.seq>0,"invalid_sequence")
        self.start=now()
        self.prev=None
        self.stream=None
        self.seen=set()
        self.closed=False
        self.complete=False
        self.latest=None

    def feed(self,sample):
        require(not self.closed,"finished")
        self.closed=True
        now=self.now()
        require(0<=now-self.start<2.0,"timeout")
        sample.fresh(now)
        if self.prev is None:
            self.since=sample.captured
            self.stream=sample.stream
        else:
            require(self.stream==sample.stream and sample.serial>self.prev,"stream_changed")
            require(self.latest<sample.captured and sample.captured-self.latest<.75,"capture_gap")
        require(sample.captured>=self.start,"old_frame")
        require(sample.frame not in self.seen and len(self.seen)<24,"frame_replay")
        compare(self.ref,sample.image)
        self.seen.add(sample.frame)
        self.prev=sample.serial
        self.latest=sample.captured
        self.complete=len(self.seen)>=3 and self.latest-self.since>=.70
        self.closed=False
        return self.complete

    def finish(self, status):
        require(not self.closed,"finished")
        self.closed=True
        self.ref.profile.check(status)
        require(status.get("next_sequence")==self.seq and status.get("console_state")==self.mode,
                "console_changed")
        now=self.now()
        require(self.complete and 0<=now-self.start<2 and 0<=now-self.latest<.75,
                "insufficient_evidence")
        return "display_consistent"
