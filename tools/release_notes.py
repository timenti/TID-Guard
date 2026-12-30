"""Compile and validate a bilingual GitHub release from docs/RELEASES.md."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = re.compile(r'^## ([0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[1-9][0-9]{0,3})?) · (.+)$', re.M)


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
    ru, separator, en = body.partition('\n### English\n')
    if not separator or '\n### Русский\n' not in ru or '#### ' not in ru or '#### ' not in en:
        raise ValueError('Both languages need a summary and practical instructions')
    link = f'https://raw.githubusercontent.com/timenti/TID-Guard/{revision}/{image}'
    return body.replace('../' + image, link, 1) + '\n'


if __name__ == '__main__':
    print(render(*sys.argv[1:]), end='')
