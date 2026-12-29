"""Shared panel metrics. Pure data and deterministic text measurement, no I/O."""
from functools import lru_cache

SIZE = (320, 172)
FONT = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
FONT_BOLD = FONT.replace('.ttf','-Bold.ttf')
MAX_FPS = 60
FRAME = 1/MAX_FPS
# Coordinates of the existing artwork. Motion is sampled at fractional phases.
PHASES = 48
CROSSFADE = .18
SPINNER_HZ = MAX_FPS
CLOCK_STEPS = round(.18*MAX_FPS)
CLOCK_INTERVAL = FRAME
TOOL = '#242426'
TOOL_EDGE = '#39393e'
CANVAS = 'black'
WHITE = '#f6f6f7'
MUTED = '#b4b4ba'
GROUP = '#19191b'
RULE = '#343436'
RED = '#ff847c'
CONNECTED = '#67d38c'
PENDING = '#dbb46f'
CONTROL = '#1b1c1f'
KEY = '#303136'
KEY_PRESSED = '#505157'
KEY_PRIMARY_PRESSED = '#bdbdc5'
KEY_PRIMARY = '#f5f5f7'
CELL = '#1a1a1d'
CELL_EDGE = '#28282b'
OFF = '#444448'
PRIMARY = '#f4f4f6'
DANGER = '#ff948e'
DISABLED = '#a2a2a8'
ON = '#30d158'
FOCUS = 'white'
FOCUS_DARK = '#54545a'
CONTROL_RADIUS = 13
GROUP_RADIUS = 17
FOCUS_WIDTH = 2
HEADING = 19
BODY = 17
VALUE = 16
NOTE = 14
HEADER_END = 41
ROW = 43
DETAIL_ROW = 64
GAP = 9
GROUP_LEFT = 2
GROUP_RIGHT = 317
GUTTER = 307
LEFT = 18
VALUE_RIGHT = 298
SWITCH_X = 277
BACK = (0,0,50,39)
TOGGLE = (254,0,319,39)
BACK_RIM = (4,2,40,38)
TOOL_RIM = (278,2,314,38)
# Each tool shares a logical identity, a generous hit target and a tighter visible rim.
HEADER_ACTIONS = {
    'dates': ((172,0,270,40), (176,2,266,38)),
    'sort': ((271,0,319,40), TOOL_RIM),
    'ping': ((189,0,273,39), (195,2,267,38)),
    'renew': ((274,0,319,39), TOOL_RIM),
}
PER_PAGE = 3
DETAIL_COUNT = 2

@lru_cache(maxsize=32)
def tracks(count, compact=True, split=None):
    """Inclusive y intervals shared by paint, hit testing, scrolling and dial."""
    limit = PER_PAGE if compact else DETAIL_COUNT
    if not 0 <= count <= limit or (split is not None and not 0 < split < count):
        raise ValueError('bad LCD group boundaries')
    height = ROW if compact else DETAIL_ROW
    if split is not None:
        height -= (GAP + count - 1) // count
    y = HEADER_END
    result = []
    for i in range(count):
        if i == split:
            y += GAP
        result.append((y, y+height-1))
        y += height
    if y > SIZE[1]:
        raise ValueError('LCD layout exceeds viewport')
    return tuple(result)

def fit(face, value, width, size=BODY, bold=False, tail=False, minimum=13):
    """Shrink before truncation. No string cache for private or mutable data."""
    text = ''.join(c for c in str(value) if c.isprintable())[:180]
    while size > minimum and face(size,bold).getlength(text) > width:
        size -= 1
    font = face(size,bold)
    if font.getlength(text) > width:
        end = text[-4:] if tail else ''
        while end and font.getlength('…'+end) > width:
            end = end[1:]
        head = text[:-len(end)] if end else text
        while head and font.getlength(head+'…'+end) > width:
            head = head[:-1]
        text = head+'…'+end if font.getlength('…') <= width else ''
    return text, font

def wrap_words(text, font, width):
    """Journal only. Keep words together and split a single very long word if needed."""
    lines = []
    line = ''
    for word in text.split():
        trial = line+' '+word if line else word
        if font.getlength(trial) <= width:
            line = trial
            continue
        if line:
            lines.append(line)
        line = ''
        for ch in word:
            if line and font.getlength(line+ch) > width:
                lines.append(line)
                line = ''
            line += ch
    if line:
        lines.append(line)
    return lines

