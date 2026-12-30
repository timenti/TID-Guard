"""Compile and validate a bilingual GitHub release from docs/RELEASES.md."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = re.compile(r'^## ([0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[1-9][0-9]{0,3})?) · (.+)$', re.M)


# Historical releases keep their original covers. Every new release starts
# with at least one version-specific, locally reviewed panel recording.
ANIMATION = re.compile(r'!\[([^\]\n]+)\]\(\.\./(assets/releases/([A-Za-z0-9.-]+)\.gif)\)')
def animations(body, version, root):
    images = ANIMATION.findall(body)
    if not images or not ANIMATION.match(body):
        raise ValueError('Start the release with a local animated preview')
    if len(images) != len(set(path for _, path, _ in images)) or len(images) > 6:
        raise ValueError('Use one to six distinct demos')
    from PIL import Image, ImageSequence
    import hashlib
    seen = set()
    total = 0
    for alt, rel, stem in images:
        if not alt.strip() or not re.fullmatch(re.escape(version) + r'-[a-z][a-z0-9-]*', stem):
            raise ValueError('Name each demo after the release and feature')
        path = root / rel
        if not path.is_file() or path.is_symlink() or path.resolve().parent != root.resolve() / 'assets/releases':
            raise ValueError('Missing local GIF')
        total += path.stat().st_size
        if path.stat().st_size > 8 * 1024**2 or total > 20 * 1024**2:
            raise ValueError('Release GIF size limit')
        with Image.open(path, formats=['GIF']) as im:
            if not (320 <= im.width <= 1280 and 172 <= im.height <= 720):
                raise ValueError('GIF dimensions outside the preview range')
            if im.info.get('loop') != 0:
                raise ValueError('Preview should loop')
            first = None
            changed = False
            duration = 0
            for index, frame in enumerate(ImageSequence.Iterator(im)):
                duration += frame.info.get('duration', 0)
                if index >= 900 or duration > 45000:
                    raise ValueError('Keep the demo short')
                pixels = frame.convert('RGB').tobytes()
                if first is None:
                    first = pixels
                changed |= first != pixels
            if not changed or duration < 500:
                raise ValueError('Expected visible movement')
        digest = hashlib.sha256(path.read_bytes()).digest()
        if digest in seen:
            raise ValueError('Repeated demo')
        seen.add(digest)
    return [rel for _, rel, _ in images]


def render(version, revision, root=ROOT):
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Expected a full commit ID')
    text = (root / 'docs/RELEASES.md').read_text('utf8')
    headings = list(HEADER.finditer(text))
    selected = [h for h in headings if h[1] == version]
    if len(selected) != 1:
        raise ValueError('A single release heading is required')
    h = selected[0]
    body = text[h.end():].split('\n## ', 1)[0].strip()
    if version == '0.9.3':
        image = f'assets/releases/{version}.png'
        pattern = r'!\[[^\]\n]+\]\(\.\./' + re.escape(image) + r'\)\n'
        if not re.match(pattern, body):
            raise ValueError('Start the release with an illustrated preview and alt text')
        path = root / image
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 2 * 1024**2:
            raise ValueError('Expected a local release PNG up to 2 MiB')
        with path.open('rb') as file:
            header = file.read(24)
        if (header[:8] != b'\x89PNG\r\n\x1a\n' or header[12:16] != b'IHDR'
                or int.from_bytes(header[16:20], 'big') < 640
                or int.from_bytes(header[20:24], 'big') < 172):
            raise ValueError('Release preview must be at least 640 x 172')
        images = [image]
    else:
        images = animations(body, version, root)
    ru, separator, en = body.partition('\n### English\n')
    if not separator or '\n### Русский\n' not in ru or '#### ' not in ru or '#### ' not in en:
        raise ValueError('Both languages need a summary and practical instructions')
    for image in images:
        link = f'https://raw.githubusercontent.com/timenti/TID-Guard/{revision}/{image}'
        body = body.replace('../' + image, link)
    return body + '\n'


if __name__ == '__main__':
    print(render(*sys.argv[1:]), end='')
