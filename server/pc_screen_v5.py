"""Standby/clock front end. Only a verified locked session may advance.

An authenticated caller must supply its own authorized desktop controls.
No power operation, clicks, arbitrary keys, login API or credential access.
"""
from dataclasses import dataclass
import io
import os
import re
import subprocess
import threading
import time

from pc_access_v5 import Refuse, require, segments

def digit_band(im):
    # Work in units of the shorter edge. Locate a central row of four
    # bright glyphs and two separated colon dots, with a smaller date below.
    from PIL import Image
    w,h = im.size
    unit = min(w,h)
    cw = round(unit * .60)
    cw += cw%2
    region = im.crop((w//2-cw//2, 0, w//2+cw//2, round(unit*.50)))
    im = region.convert("L").resize((432,360), Image.Resampling.BILINEAR)
    mask = im.point(lambda p: 255 if p>=168 else 0)
    raw = mask.tobytes()
    counts = [raw[i:i+432].count(255) for i in range(0,len(raw),432)]
    def runs(vals, minimum):
        start=None
        for i,v in enumerate(list(vals)+[0]):
            if v>=minimum and start is None:
                start=i
            if v<minimum and start is not None:
                yield start,i
                start=None
    for top,bot in runs(counts,14):
        height=bot-top
        if not 30<=height<=105 or not 53<=top<=200:
            continue
        band=mask.crop((0,top,432,bot))
        cols=band.transpose(Image.Transpose.TRANSPOSE).tobytes()
        groups=[(a,b) for a,b in runs([cols[i:i+height].count(255) for i in range(0,len(cols),height)],3) if b-a>3]
        if len(groups) not in (4,5):continue
        pos=len(groups)-3
        left,right=groups[0][0],groups[-1][1]
        if abs(left+right-432)>height*.42 or not 2.0*height<right-left<4.2*height:continue
        valid=True
        for j,(a,b) in enumerate(groups):
            box=band.crop((a,0,b,height)).getbbox()
            if box is None:valid=False;break
            if j==pos:
                bits=band.crop((a,0,b,height)).tobytes()
                dots=list(runs([bits[k:k+b-a].count(255) for k in range(0,len(bits),b-a)],2))
                if (len(dots)!=2 or not .07*height<=b-a<=.29*height or
                        not .22*height<dots[1][0]-dots[0][0]<.68*height):
                    valid=False
            elif box[3]-box[1]<.85*height or not .19*height<=b-a<=.87*height:
                valid=False
        if not valid:continue
        # A thin date font can have a few sparse rows within one line.
        date=counts[bot+int(height*.2):bot+int(height*1.1)]
        if not any(.1*height<=b-a<=.49*height and max(date[a:b])>=20
                   for a,b in runs(date,8)):
            continue
        return (left,top,right,bot),band.crop((left,0,right,height))
    return None

def _clock_process():
    # Keep an unprivileged service unprivileged. Only the root diagnostic
    # needs to drop privileges before running OCR.
    drop = dict(user=65534,group=65534,extra_groups=()) if os.geteuid()==0 else {}
    return subprocess.Popen(["/usr/bin/tesseract","stdin","stdout","--psm","7","-c","tessedit_char_whitelist=0123456789:"],
          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
          env={"OMP_THREAD_LIMIT":"1"},cwd="/",close_fds=True,
          **drop)


def _dispose(child):
    with child:
        if child.poll() is None:
            child.kill()
            child.wait()


class _ClockSlot:
    """One empty, single-use OCR pipe. Never store a frame or a decision."""
    def __init__(self):
        self.lock = threading.Lock()
        self.item = None
        self.retry_after = 0.

    def expire(self, child):
        with self.lock:
            if self.item is None or self.item[0] is not child:
                return
            self.item = None
        _dispose(child)

    def prime(self):
        with self.lock:
            now = time.monotonic()
            if self.item is not None or now < self.retry_after:
                return
            self.retry_after = now + 6
            child = None
            try:
                child = _clock_process()
                timer = threading.Timer(6, self.expire, args=(child,))
                timer.daemon = True
                self.item = child, timer, now + 6
                timer.start()
            except (OSError, RuntimeError, subprocess.SubprocessError):
                self.item = None
                if child is not None:
                    _dispose(child)

    def take(self):
        with self.lock:
            if self.item is None:
                return None
            child, timer, deadline = self.item
            self.item = None
            timer.cancel()
        if time.monotonic() < deadline and child.poll() is None:
            return child
        _dispose(child)
        return None


clock_slot = _ClockSlot()


def read_clock(band):
    from PIL import ImageOps
    buf=io.BytesIO()
    ImageOps.expand(ImageOps.invert(band),border=12,fill=255).save(buf,"PPM")
    # Same input, process privileges, deadline and validation on both paths.
    # A consumed or failed read is never retried with another frame.
    child = clock_slot.take() or _clock_process()
    try:
        out, _ = child.communicate(buf.getvalue(), timeout=2.2)
        if child.returncode:
            raise Refuse("unconfirmed_clock")
    finally:
        _dispose(child)
    raw=out.strip()
    if not re.fullmatch(rb"[0-9]{1,2}:[0-9]{2}",raw):return ""
    return raw.decode("ascii").zfill(5)

def time_matches(minute):
    return minute in {time.strftime("%H:%M",time.localtime(time.time()+k)) for k in (-60,0,60)}


def quiet_dark(image):
    # A black picture alone has no authority to trigger keyboard input.
    return image.convert("L").getextrema()[1] < 24


def clock_shape(image):
    band = digit_band(image)
    if not band:
        return None
    rect, strokes = band
    return rect, strokes.tobytes()


def confirm_clock(image):
    band = digit_band(image)
    require(band is not None, "clock_absent")
    minute = read_clock(band[1])
    require(time_matches(minute), "unconfirmed_clock")
    return minute, (band[0],band[1].tobytes())


@dataclass(frozen=True)
class ScreenEvent:
    outcome: str
    woken: bool
    dismissed: bool
    elapsed_ms: int


class Transition:
    """One-use transaction bound to the same verified console observation.

    Inputs are callbacks from a caller holding the authorized desktop session.
    The read-only CLI never supplies any input callback. It only observes.
    """
    def __init__(self, profile, status, capture, *, clock=time.monotonic, delay=time.sleep,
                 release=None):
        self.profile, self.status, self.capture = profile, status, capture
        self.clock, self.delay = clock, delay
        self.used = False
        self.seen = set()
        self.last = None
        self.release = release
        self.current = None

    def _release(self):
        if self.current is not None and self.release is not None:
            self.release(self.current)
        self.current=None

    def _checked_frame(self):
        self._release()
        self.profile.check(self.status())
        require(self.clock()<self.end, "observation_timeout")
        frame = self.capture()
        self.current=frame
        now = self.clock()
        frame.fresh(now)
        require(now < self.end and frame.captured>=self.start, "observation_timeout")
        require(frame.frame not in self.seen and len(self.seen)<72,"replay")
        if self.last:
            require(frame.stream==self.last[0] and frame.serial>self.last[1]
                    and frame.captured>self.last[2]
                    and frame.image.size==self.last[3],"stream_changed")
        self.seen.add(frame.frame)
        self.last=(frame.stream,frame.serial,frame.captured,frame.image.size)
        return frame

    def _before(self,frame):
        self.profile.check(self.status())
        require(0<=self.clock()-frame.captured<.65 and self.clock()<self.end,"late_action")

    def run(self,controls):
        require(not self.used,"already_used")
        self.used=True
        self.start=self.clock()
        self.end=self.start+9.
        try:
            return self._run(controls)
        finally:
            self._release()

    def _run(self,controls):
        wake=dismissed=False
        frame=self._checked_frame()
        if quiet_dark(frame.image):
            self.delay(.08)
            frame=self._checked_frame()
            if quiet_dark(frame.image):
                require(controls.power_and_hid_ready() is True,"unknown_power_or_hid")
                self._before(frame)
                require(controls.nudge_once() is True,"wake_unconfirmed")
                wake=True
                until=min(self.end,self.clock()+4.)
                while quiet_dark(frame.image):
                    require(self.clock()<until,"display_still_dark")
                    self.delay(.10)
                    frame=self._checked_frame()
        if clock_shape(frame.image):
            minute, expected=confirm_clock(frame.image)
            seen=frame.captured
            require(controls.power_and_hid_ready() is True,"unknown_power_or_hid")
            frame=self._checked_frame()
            require(frame.captured-seen<3 and clock_shape(frame.image)==expected
                    and time_matches(minute),"clock_changed")
            self._before(frame)
            require(controls.dismiss_clock_once() is True,"dismissal_unconfirmed")
            dismissed=True
            frame=self._checked_frame()
        # A visible panel is not proof of identity, focus or authorization.
        until=min(self.end,self.clock()+3.)
        count=0
        key=None
        while self.clock()<until:
            require(not quiet_dark(frame.image),"screen_went_dark")
            if clock_shape(frame.image):
                require(dismissed and count==0,"unexpected_clock")
            else:
                try:
                    loc,parts=segments(frame.image)
                except Refuse as exc:
                    if count or not dismissed or str(exc)!="no_focused_field":
                        raise
                else:
                    for part in parts.values():
                        part.close()
                    if not count:
                        key=loc
                        first=frame.captured
                    require(key==loc and len(parts)==5,"layout_changed")
                    count+=1
                    if count>=3 and frame.captured-first>=.70:
                        self._before(frame)
                        return ScreenEvent("geometry_only",wake,dismissed,
                                           round(1000*(self.clock()-self.start)))
            self.delay(.12 if not count else .24)
            frame=self._checked_frame()
        raise Refuse("panel_timeout")
