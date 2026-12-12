"""Authenticated, bounded previews of immutable Exchange objects.

This module never trusts an extension as a MIME type, publishes source bytes as
HTML/SVG, or starts a decoder command selected by a filename. Rendering uses a
single disposable, resource-limited child with explicit decoder allowlists.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import threading
import time

from exchange_core import BLOCK, ExchangeError, fail, identity, open_regular, secure_dir, syncdir

MAX_INPUT = 32 * 1024 * 1024
MAX_PDF_INPUT = 64 * 1024 * 1024
MAX_VIDEO_INPUT = 256 * 1024 * 1024 * 1024
MAX_OUTPUT = 4 * 1024 * 1024
TEXT_LIMIT = 64 * 1024
CACHE_BYTES = 64 * 1024 * 1024
CACHE_ENTRIES = 256
WORKER_SECONDS = 8
CAPABILITIES_SECONDS = 15
WORKER = Path(__file__).with_name('exchange_preview_worker.py')
IMAGE_EXTENSIONS = frozenset(('.jpg', '.jpeg', '.jpe', '.png', '.webp', '.gif', '.bmp', '.tif', '.tiff'))
TEXT_EXTENSIONS = frozenset(('.txt', '.md', '.json', '.csv', '.tsv', '.log', '.ini', '.cfg', '.conf',
    '.yaml', '.yml', '.toml', '.py', '.js', '.ts', '.css', '.sh', '.ps1', '.sql', '.svg', '.html',
    '.htm', '.xml', '.c', '.cpp', '.h', '.hpp', '.rs', '.go', '.java', '.rb', '.bat', '.cmd'))
PDF_EXTENSIONS = frozenset(('.pdf',))
HEIF_EXTENSIONS = frozenset(('.heic', '.heif'))
VIDEO_FORMATS = {'.mp4': 'video_mov', '.m4v': 'video_mov', '.mov': 'video_mov',
                 '.webm': 'video_matroska', '.mkv': 'video_matroska', '.avi': 'video_avi'}
CACHE_NAME = re.compile(r'([a-f0-9]{32})-([a-f0-9]{64})-(thumbnail|image)-(?:p1|p2-(?:image|text|pdf|heif|video_mov|video_matroska|video_avi))\.jpg\Z')
TEMP_NAME = re.compile(r'preview-tmp-([0-9]+)-[a-f0-9]{32}\Z')
# A process has one decoder across all internal and removable volumes.
RENDERER = threading.BoundedSemaphore(1)
CAPABILITIES_LOCK = threading.Lock()
_capabilities_cache = None


def run_worker(command, *, pass_fds=(), timeout=WORKER_SECONDS):
    """Kill the entire decoder group on timeout, including native children."""
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, pass_fds=pass_fds, start_new_session=True,
        env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'OMP_NUM_THREADS': '1'})
    try:
        stdout, unused = process.communicate(timeout=timeout)
        if process.returncode:
            # A resource limit may kill the wrapper before its native child.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return subprocess.CompletedProcess(command, process.returncode, stdout, b'')
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise


def capabilities():
    """Probe trusted decoders once in a child, not in the HTTP process."""
    global _capabilities_cache
    with CAPABILITIES_LOCK:
        if _capabilities_cache is None:
            try:
                # The probe never decodes user content; serialize it with renderers.
                with RENDERER:
                    result = run_worker([sys.executable, '-I', '-B', str(WORKER), '--capabilities'], timeout=CAPABILITIES_SECONDS)
                decoded = json.loads(result.stdout[:4096]) if result.returncode == 0 else {}
                _capabilities_cache = {key: decoded.get(key) is True for key in ('images', 'text', 'pdf', 'video', 'heif')}
            except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
                _capabilities_cache = {key: False for key in ('images', 'text', 'pdf', 'video', 'heif')}
        enabled = dict(_capabilities_cache)
    return {
        'images': {'enabled': enabled['images'], 'extensions': sorted(IMAGE_EXTENSIONS), 'max_input_bytes': MAX_INPUT},
        'text': {'enabled': enabled['text'], 'extensions': sorted(TEXT_EXTENSIONS), 'read_bytes': TEXT_LIMIT, 'thumbnail': enabled['text']},
        'pdf': {'enabled': enabled['pdf'], 'extensions': sorted(PDF_EXTENSIONS), 'max_input_bytes': MAX_PDF_INPUT, 'first_page_only': True},
        'video': {'enabled': enabled['video'], 'extensions': sorted(VIDEO_FORMATS), 'max_input_bytes': MAX_VIDEO_INPUT, 'frame_only': True},
        'heif': {'enabled': enabled['heif'], 'extensions': sorted(HEIF_EXTENSIONS), 'max_input_bytes': MAX_INPUT},
        'thumbnail_edge': 320, 'image_edge': 2048,
    }


@dataclass
class Artifact:
    stream: object
    length: int
    content_type: str
    headers: dict
    check: object

    def chunks(self):
        left = self.length
        while left:
            self.check()
            block = self.stream.read(min(BLOCK, left))
            if not block:
                fail('preview_failed', 'Копия предпросмотра изменилась; скачайте оригинал')
            left -= len(block)
            yield block


def jpeg_dimensions(raw):
    if not raw.startswith(b'\xff\xd8'):
        fail('preview_failed', 'Не удалось прочитать предпросмотр')
    offset = 2
    while offset + 4 <= len(raw):
        if raw[offset] != 0xff:
            break
        marker = raw[offset + 1]
        if marker == 0xff:
            offset += 1; continue
        size = int.from_bytes(raw[offset + 2:offset + 4], 'big')
        if size < 2 or offset + 2 + size > len(raw):
            break
        if marker == 0xc0 and size >= 8:
            height = int.from_bytes(raw[offset + 5:offset + 7], 'big')
            width = int.from_bytes(raw[offset + 7:offset + 9], 'big')
            return width, height
        offset += size + 2
    fail('preview_failed', 'Не удалось прочитать размеры предпросмотра')


class Previews:
    def __init__(self, store, *, cache_bytes=CACHE_BYTES, cache_entries=CACHE_ENTRIES):
        self.store, self.cache = store, store.meta / 'previews'
        self.cache_bytes, self.cache_entries = cache_bytes, cache_entries
        self.renderer = RENDERER
        self.cache_lock = threading.Lock()

    def _guard(self):
        return self.store.download_guard()

    def _live_cache_keys(self, keys):
        with self.store._locked() as db:
            return {key for key in keys if db.execute(
                'SELECT 1 FROM objects WHERE id=? AND sha=? AND deleted=0 AND purged=0', key).fetchone()}

    def _source(self, oid, authorized):
        if not authorized():
            fail('unauthorized', 'Требуется вход')
        with self.store._locked() as db:
            row = dict(self.store._object(db, oid))
            fd = open_regular(self.store.objects / row['id'])
            try:
                if identity(os.fstat(fd)) != (row['dev'], row['ino'], row['size'], row['mtime']):
                    fail('file_changed', 'Опубликованный объект изменился')
                if not re.fullmatch('[a-f0-9]{64}', row['sha']):
                    fail('preview_failed', 'Недопустимые метаданные файла')
            except BaseException:
                os.close(fd); raise
        return row, fd

    def _check(self, row, source, authorized):
        if not authorized():
            fail('unauthorized', 'Доступ к предпросмотру отозван')
        with self.store._locked() as db:
            current = self.store._object(db, row['id'])
            if (current['dev'], current['ino'], current['size'], current['mtime'], current['sha']) != (
                    row['dev'], row['ino'], row['size'], row['mtime'], row['sha']):
                fail('file_changed', 'Опубликованный объект изменился')
        if identity(os.fstat(source)) != (row['dev'], row['ino'], row['size'], row['mtime']):
            fail('file_changed', 'Опубликованный объект изменился')

    def _cached(self, path, kind):
        try:
            fd = open_regular(path)
        except FileNotFoundError:
            return None
        except OSError:
            fail('preview_failed', 'Недопустимая копия предпросмотра')
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077 or not 0 < info.st_size <= MAX_OUTPUT:
                fail('preview_failed', 'Недопустимая копия предпросмотра')
            width, height = jpeg_dimensions(os.read(fd, min(info.st_size, 65536)))
            edge = 320 if kind == 'thumbnail' else 2048
            if not 0 < width <= edge or not 0 < height <= edge:
                fail('preview_failed', 'Недопустимые размеры предпросмотра')
            os.lseek(fd, 0, os.SEEK_SET)
            os.utime(fd, None)
            return os.fdopen(fd, 'rb'), info.st_size, width, height
        except BaseException:
            os.close(fd); raise

    def _prune(self, keep=None):
        with self.cache_lock:
            records = []
            candidates = []
            for path in self.cache.iterdir():
                match = CACHE_NAME.fullmatch(path.name)
                if not match:
                    temp = TEMP_NAME.fullmatch(path.name)
                    if temp:
                        info = path.lstat()
                        if time.time() - info.st_mtime > 60 or not Path('/proc', temp[1]).exists():
                            path.unlink(missing_ok=True)
                    continue
                candidates.append((path, match))
            live = self._live_cache_keys({(match[1], match[2]) for path, match in candidates})
            for path, match in candidates:
                info = path.lstat()
                if (match[1], match[2]) not in live or not stat.S_ISREG(info.st_mode):
                    path.unlink(missing_ok=True); continue
                records.append((info.st_mtime, info.st_size, path))
            total, count = sum(row[1] for row in records), len(records)
            for modified, size, path in sorted(records):
                if total <= self.cache_bytes and count <= self.cache_entries:
                    break
                if path == keep:
                    continue
                path.unlink(missing_ok=True); total -= size; count -= 1
            syncdir(self.cache)

    def _render(self, source, path, kind, source_format='image'):
        if not self.renderer.acquire(blocking=False):
            fail('preview_busy', 'Готовится другое превью; повторите через секунду')
        temporary, output = None, None
        try:
            cached = self._cached(path, kind)
            if cached:
                return cached
            self._prune()
            reserve = (self.store.reservation(MAX_OUTPUT + 4096) if hasattr(self.store, 'reservation')
                       else nullcontext())
            if not hasattr(self.store, 'reservation') and self.store.capacity()['available_for_new_upload_bytes'] < MAX_OUTPUT + 4096:
                fail('insufficient_space', 'Недостаточно свободного места для предпросмотра')
            with reserve:
                temporary = self.cache / ('preview-tmp-' + str(os.getpid()) + '-' + secrets.token_hex(16))
                output = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                command = [sys.executable, '-I', '-B', str(WORKER), '--source-fd', str(source),
                           '--output-fd', str(output), '--kind', kind, '--format', source_format]
                try:
                    result = run_worker(command, pass_fds=(source, output), timeout=WORKER_SECONDS)
                except subprocess.TimeoutExpired:
                    fail('preview_timeout', 'Предпросмотр занял слишком много времени; скачайте оригинал')
                try:
                    status = json.loads(result.stdout[:1024])
                except (ValueError, UnicodeError):
                    status = {}
                if result.returncode or status.get('ok') is not True:
                    reason = status.get('reason')
                    if reason == 'unsupported':
                        fail('preview_unsupported', 'Этот формат не поддерживает предпросмотр')
                    if reason == 'too_large':
                        fail('preview_too_large', 'Файл превышает лимит обработки; скачайте оригинал')
                    if reason == 'timeout':
                        fail('preview_timeout', 'Достигнут лимит обработки; скачайте оригинал')
                    if result.returncode in (-signal.SIGXCPU, -signal.SIGKILL):
                        fail('preview_timeout', 'Достигнут лимит обработки; скачайте оригинал')
                    fail('preview_failed', 'Не удалось подготовить предпросмотр; скачайте оригинал')
                size = os.fstat(output).st_size
                if not 0 < size <= MAX_OUTPUT or status.get('bytes') != size:
                    fail('preview_failed', 'Не удалось сохранить предпросмотр')
                os.fsync(output); os.close(output); output = None
                os.replace(temporary, path); temporary = None; syncdir(self.cache)
            cached = self._cached(path, kind)
            if not cached:
                fail('preview_failed', 'Не удалось сохранить предпросмотр')
            try:
                self._prune(keep=path)
            except BaseException:
                cached[0].close()
                raise
            return cached
        finally:
            if output is not None:
                os.close(output)
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            self.renderer.release()

    @contextmanager
    def open(self, oid, kind, authorized):
        if kind not in {'thumbnail', 'image', 'text'}:
            fail('preview_unsupported', 'Неизвестный вид предпросмотра')
        # The shared USB FD lease encloses source reads, child lifetime, cache
        # reads and the entire response, including cache hits and failures.
        with self._guard():
            row, source = self._source(oid, authorized)
            stream = None
            try:
                suffix = Path(row['name']).suffix.casefold()
                check = lambda: self._check(row, source, authorized)
                if kind == 'text':
                    if suffix not in TEXT_EXTENSIONS:
                        fail('preview_unsupported', 'Для этого файла доступно скачивание оригинала')
                    raw = os.read(source, min(row['size'], TEXT_LIMIT + 4))
                    encoding = ('utf-32' if raw.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff'))
                                else 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
                    text = raw.decode(encoding, errors='replace')
                    if '\x00' in text or sum(ord(c) < 32 and c not in '\r\n\t' for c in text) > max(4, len(text) // 100):
                        fail('preview_unsupported', 'Файл содержит двоичные данные; скачайте оригинал')
                    data = text.encode('utf-8')
                    truncated = row['size'] > len(raw) or len(data) > TEXT_LIMIT
                    data = data[:TEXT_LIMIT].decode('utf-8', errors='ignore').encode('utf-8')
                    stream = io.BytesIO(data)
                    artifact = Artifact(stream, len(data), 'text/plain; charset=utf-8',
                                        {'X-Preview-Truncated': '1' if truncated else '0'}, check)
                else:
                    source_format, limit = ('image', MAX_INPUT)
                    if suffix in TEXT_EXTENSIONS:
                        source_format, limit = 'text', None
                    elif suffix in PDF_EXTENSIONS:
                        source_format, limit = 'pdf', MAX_PDF_INPUT
                    elif suffix in HEIF_EXTENSIONS:
                        source_format = 'heif'
                    elif suffix in VIDEO_FORMATS:
                        source_format, limit = VIDEO_FORMATS[suffix], MAX_VIDEO_INPUT
                    elif suffix not in IMAGE_EXTENSIONS:
                        fail('preview_unsupported', 'Этот формат не поддерживает предпросмотр')
                    if row['size'] < 0 or (source_format != 'text' and row['size'] == 0) or (limit is not None and row['size'] > limit):
                        fail('preview_too_large', 'Файл слишком велик для предпросмотра; скачайте оригинал')
                    secure_dir(self.cache, 0o700)
                    path = self.cache / (row['id'] + '-' + row['sha'] + '-' + kind + '-p2-' + source_format + '.jpg')
                    cached = self._cached(path, kind) or self._render(source, path, kind, source_format)
                    stream, length, width, height = cached
                    artifact = Artifact(stream, length, 'image/jpeg',
                                        {'X-Preview-Width': str(width), 'X-Preview-Height': str(height)}, check)
                check()
                yield artifact
            finally:
                if stream is not None:
                    stream.close()
                os.close(source)
