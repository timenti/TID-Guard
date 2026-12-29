"""V5 display checks. No input, card access or network operations."""

from PIL import ImageChops, ImageFilter, ImageOps
from pc_access_v5 import require, ranges


def _edge_mask(image, left, top, right, bottom, gap):
    """Same RGB differences and 3x3 filter for any window of the edge map."""
    def band(offset):
        tile = image.crop((left, top+offset, right, bottom+offset))
        return tile if tile.mode == "RGB" else tile.convert("RGB")
    a, b, c = band(0), band(-gap), band(gap)
    diff = ImageChops.darker(ImageChops.difference(a,b), ImageChops.difference(a,c))
    r,g,b = diff.split()
    mask = ImageChops.lighter(r, ImageChops.lighter(g,b)).point(lambda n: 255 if n >= 42 else 0)
    return mask.filter(ImageFilter.MedianFilter(3))


def field(image):
    """Evaluate every centre candidate, including competing or off-centre rows."""
    w, h = image.size
    unit = min(w, h)
    span = min(w//2, unit//2)
    top = h//2
    gap = max(3, unit//300)
    mid = w//2
    start = top+gap
    stop = min(h, top+unit*2//5)-gap
    require(span >= 2 and stop > start, "no_focused_field")
    # A 3x3 median only depends on the one-pixel halo. First compute
    # the complete centre column, then the full width of every candidate
    # row. Clip the halo only at the original image-region boundaries.
    strip = _edge_mask(image, mid-1, start, mid+2, stop, gap)
    column = strip.crop((1, 0, 2, strip.height)).tobytes()
    candidates = [(a,b) for a,b in ranges(column) if b-a <= 2*gap]
    # Bound processing on noisy input. Never discard extra candidates.
    dense = (_edge_mask(image, mid-span, start, mid+span, stop, gap)
             if len(candidates)>8 else None)
    options = []
    for y0,y1 in candidates:
        y = (y0+y1-1)//2
        if dense is not None:
            row = dense.crop((0,y,dense.width,y+1)).tobytes()
        else:
            line = start+y
            first = max(start, line-1)
            mask = _edge_mask(image, mid-span, first, mid+span, min(stop,line+2), gap)
            row = mask.crop((0,line-first,mask.width,line-first+1)).tobytes()
        for x0,x1 in ranges(row):
            length = x1-x0
            if (max(112,unit*.10) <= length <= min(w*.76,unit*.75)
                    and abs(x0+x1-2*span) <= max(6,length*.05)):
                options.append((w//2-span+x0, top+gap+y1, w//2-span+x1))
    require(len(options)==1, "field_not_unique" if options else "no_focused_field")
    return options[0]


def controls(image):
    x,y,end = field(image)
    width = end-x
    mid = image.width//2
    parts = {}
    # No avatar, wallpaper or field contents are sent to OCR. Each control
    # must remain present, including the recovery link outside the input.
    for role,half,upper,lower in (
            ("label",.96,.687,.555), ("prompt",.68,.342,.165),
            ("input",.535,.15,-.03), ("recovery",.62,-.054,-.193)):
        box = (mid-round(half*width), y-round(upper*width),
               mid+round(half*width), y-round(lower*width))
        require(0<=box[0]<box[2]<=image.width and 0<=box[1]<box[3]<=image.height,
                "incomplete_panel")
        part = image.crop(box).convert("L")
        lo,hi = part.getextrema()
        require(hi-lo >= 38 and sum(part.histogram()[lo+33:]) >= 12, "missing_"+role)
        parts[role] = part
    return (x,y,end), parts


def label_crop(part):
    """Remove background around the unambiguous single line above the prompt."""
    mask = part.point(lambda p: 255 if p>=158 else 0)
    box = mask.getbbox()
    require(box and box[0] > 0 and box[2] < part.width
            and abs(box[0]+box[2]-part.width) <= part.width*.08
            and box[3]-box[1] >= part.height*.36, "account_unreadable")
    return ImageOps.expand(ImageOps.invert(mask.crop(box)),border=8,fill=255)


def empty_panel(parts, expected=None):
    """Keep only thresholded text contours of an approved empty prompt.

    Never learn an example at sign-in time. Reject password dots, scrolling
    fields, an extra control inside the box or a missing placeholder.
    """
    import base64
    import zlib

    data = {}
    for role in ("label", "prompt", "input", "recovery"):
        part = parts[role]
        if role == "input":
            w,h = part.size
            # Only the blank-field placeholder at the start can be bright.
            inner = part.crop((round(.055*w),round(.23*h),round(.95*w),round(.74*h)))
            mask = inner.point(lambda p: 255 if p>=139 else 0)
            box = mask.getbbox()
            # A reviewed reference can contain either phase. Wait only when
            # the two edges differ by a single caret, then require a fresh
            # comparison including that edge. Never accept a masked field.
            if expected is not None:
                from PIL import Image
                old = zlib.decompress(base64.b64decode(expected["input"],validate=True))
                ref = Image.frombytes("1",mask.size,old)
                diff = ImageChops.difference(ref,mask.convert("1"))
                edge = diff.crop((0,0,1,diff.height)).convert("L").tobytes()
                strokes = list(ranges(edge))
                if len(strokes)==1 and strokes[0][1]-strokes[0][0] >= mask.height*.55:
                    other = diff.crop((1,0,diff.width,diff.height))
                    if sum(other.histogram()[1:]) <= 3:
                        require(False,"caret_transition")
            require(box and box[0] < inner.width*.08 and box[2] < inner.width*.51
                    and box[2]-box[0] >= inner.width*.15 and box[3]-box[1]>=inner.height*.36,
                    "empty_prompt_unverified")
        else:
            mask = part.point(lambda p: 255 if p>=158 else 0)
            require(mask.getbbox(), "missing_"+role)
        data[role] = base64.b64encode(zlib.compress(mask.convert("1").tobytes())).decode("ascii")
    return data


def steady(check, image, next_image, clock, delay, *, return_checked=False):
    """Wait for a complete match, without masking or relaxing a single pixel."""
    deadline = clock()+.95
    for _ in range(6):
        try:
            checked = check(image)
            return checked if return_checked else image
        except ValueError as exc:
            if str(exc)!="caret_transition" or clock()>=deadline:
                raise
        delay(.045)
        image = next_image()
    require(False, "caret_not_settled")


def compare_empty(reference, current):
    """Compare every control separately. No averaging over the wallpaper."""
    import base64
    import zlib

    for role in ("label", "prompt", "input", "recovery"):
        expected,seen = [zlib.decompress(base64.b64decode(v[role],validate=True))
                         for v in (reference,current)]
        require(len(expected)==len(seen) and len(expected)>0,"layout_changed")
        changed = sum((x ^ y).bit_count() for x,y in zip(expected,seen))
        require(changed <= max(3,sum(x.bit_count() for x in expected)//30), "changed_"+role)
