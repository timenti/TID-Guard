"""Disposable bounded renderers. Only inherited FDs contain user data.

No original filename, metadata, exception detail or subprocess output is logged.
The parent owns a process group and kills every decoder before releasing its
source lease. Limits are installed here, never through threaded preexec_fn.
"""
import argparse
from contextlib import closing
import io
import json
import math
import os
from pathlib import Path
import resource
import stat
import sys
import warnings

MAX_INPUT = 32 * 1024 * 1024
MAX_PDF_INPUT = 64 * 1024 * 1024
MAX_VIDEO_INPUT = 256 * 1024 * 1024 * 1024
MAX_OUTPUT = 4 * 1024 * 1024
TEXT_LIMIT = 64 * 1024
MAX_JPEG_PIXELS = 80_000_000
MAX_RASTER_PIXELS = 16_000_000
FORMATS = ('JPEG', 'PNG', 'WEBP', 'GIF', 'BMP', 'TIFF')
SOURCE_FORMATS = ('image', 'text', 'pdf', 'heif', 'video_mov', 'video_matroska', 'video_avi')
FONT = '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf'
MAX_VIDEO_READ = 32 * 1024 * 1024


class Reject(Exception):
    pass


def limits(media=False, heif=False, *, trusted_probe=False):
    # Native FFmpeg shared-library mappings need virtual address space, not
    # resident RAM. DATA bounds its writable heap and anonymous mmap on Linux.
    address = (384 if media else 224 if heif else 160) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (address,) * 2)
    if media or heif:
        resource.setrlimit(resource.RLIMIT_DATA, ((128 if heif else 96) * 1024 * 1024,) * 2)
    # Importing all trusted decoders on ARM64 takes longer than one render.
    # The expanded CPU budget is never used while decoding a user file.
    resource.setrlimit(resource.RLIMIT_CPU, (12, 13) if trusted_probe else (6, 7))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)


def add_dependencies():
    # -I ignores PYTHONPATH; only the installer-owned sibling is permitted.
    # No user-writable source/cache directory is ever added to sys.path.
    directory = Path(__file__).with_name('previewdeps')
    try:
        info, owner = directory.lstat(), Path(__file__).stat().st_uid
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
        raise Reject('unsupported')
    sys.path.insert(0, str(directory))


def pillow():
    from PIL import Image, ImageFile
    Image.MAX_IMAGE_PIXELS = MAX_JPEG_PIXELS
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    warnings.simplefilter('error', Image.DecompressionBombWarning)
    return Image


def save_jpeg(image, output_fd, edge, *, transpose=True):
    from PIL import Image, ImageOps
    if transpose:
        ImageOps.exif_transpose(image, in_place=True)
    image.thumbnail((edge, edge), Image.Resampling.LANCZOS, reducing_gap=3.0)
    if 'A' in image.getbands() or 'transparency' in image.info:
        rgba = image.convert('RGBA')
        rgb = Image.new('RGB', rgba.size, (242, 243, 245))
        rgb.paste(rgba, mask=rgba.getchannel('A'))
        rgba.close()
    else:
        rgb = image.convert('RGB')
    try:
        rgb.info.clear()
        os.lseek(output_fd, 0, os.SEEK_SET)
        os.ftruncate(output_fd, 0)
        with os.fdopen(os.dup(output_fd), 'wb') as output:
            rgb.save(output, format='JPEG', quality=80, optimize=False,
                     progressive=False, exif=b'', icc_profile=None)
            output.flush(); os.fsync(output.fileno())
        width, height = rgb.size
    finally:
        rgb.close()
    size = os.fstat(output_fd).st_size
    if not 0 < size <= MAX_OUTPUT:
        raise Reject('too_large')
    return {'ok': True, 'width': width, 'height': height, 'bytes': size}


def image_preview(source_fd, output_fd, edge, heif=False):
    Image = pillow()
    if heif:
        from pillow_heif import register_heif_opener
        register_heif_opener(decode_threads=1, thumbnails=True, depth_images=False, aux_images=False)
        formats = ('HEIF',)
        # A pinned inherited FD gives libheif lazy seekable reads. Passing a
        # BinaryIO to this plugin would eagerly copy the compressed input.
        source = '/proc/self/fd/' + str(source_fd)
    else:
        formats = FORMATS
        source = os.fdopen(os.dup(source_fd), 'rb')
    try:
        with Image.open(source, formats=formats) as image:
            if not heif:
                image.seek(0)
            width, height = image.size
            pixels = width * height
            if min(width, height) < 1 or max(width, height) > 65535:
                raise Reject('too_large')
            if image.format == 'JPEG':
                if pixels > MAX_JPEG_PIXELS:
                    raise Reject('too_large')
                image.draft('RGB', (edge, edge))
            elif heif:
                if pixels > MAX_JPEG_PIXELS:
                    raise Reject('too_large')
                # draft requires both requested dimensions to fit; a square
                # request wrongly rejects a normal 320x240 phone thumbnail.
                scale = min(1.0, edge / max(width, height))
                image.draft(None, (max(1, round(width * scale)), max(1, round(height * scale))))
                # Large phone originals can still have a safe, genuine embedded
                # preview. Use it at its native size when the full image would
                # exceed the decoded-pixel budget, including the expanded view.
                if image.width * image.height > MAX_RASTER_PIXELS:
                    for candidate in (1024, 512, 320, 160):
                        scale = min(1.0, candidate / max(width, height))
                        image.draft(None, (max(1, round(width * scale)), max(1, round(height * scale))))
                        if image.width * image.height <= MAX_RASTER_PIXELS:
                            break
                if image.width * image.height > MAX_RASTER_PIXELS:
                    raise Reject('too_large')
            elif pixels > MAX_RASTER_PIXELS:
                raise Reject('too_large')
            image.load()
            return save_jpeg(image, output_fd, edge)
    finally:
        if not heif:
            source.close()


def text_preview(source_fd, output_fd, edge):
    from PIL import Image, ImageDraw, ImageFont
    raw = os.read(source_fd, TEXT_LIMIT + 4)
    encoding = ('utf-32' if raw.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff'))
                else 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
    text = raw.decode(encoding, errors='replace')
    if '\x00' in text or sum(ord(c) < 32 and c not in '\r\n\t' for c in text) > max(4, len(text) // 100):
        raise Reject('unsupported')
    # Render a real first page, using literal glyphs rather than a markup parser.
    # The 2x source improves small text antialiasing while keeping RAM tiny.
    height = min(2048, edge * 2)
    width = round(height / math.sqrt(2))
    with Image.new('RGB', (width, height), (250, 249, 246)) as page:
        draw = ImageDraw.Draw(page)
        margin = max(18, round(width * .065))
        font_size = max(16, round(width / 31))
        font = ImageFont.truetype(FONT, font_size, layout_engine=ImageFont.Layout.BASIC)
        advance = max(1, font.getlength('M'))
        columns = max(12, int((width - 2 * margin) / advance))
        step = round(font_size * 1.5)
        y = margin
        for line in text.splitlines()[:160]:
            line = ''.join(c if ord(c) >= 32 or c == '\t' else ' ' for c in line[:4096]).expandtabs(4)
            chunks = [line[i:i + columns] for i in range(0, min(len(line), columns * 8), columns)] or ['']
            for chunk in chunks:
                if y + step > height - margin:
                    return save_jpeg(page, output_fd, edge, transpose=False)
                draw.text((margin, y), chunk, fill=(38, 45, 54), font=font, stroke_width=0)
                y += step
        return save_jpeg(page, output_fd, edge, transpose=False)


def pdf_preview(source_fd, output_fd, edge):
    if b'%PDF-' not in os.pread(source_fd, 1024, 0):
        raise Reject('unsupported')
    import pypdfium2 as pdfium
    pillow()
    with os.fdopen(os.dup(source_fd), 'rb') as source:
        with pdfium.PdfDocument(source) as document:
            if not len(document):
                raise Reject('unsupported')
            # Default non-V8 PDFium wheel. No form environment or document/page
            # actions are created; only page zero's passive bitmap is rendered.
            with closing(document[0]) as page:
                width, height = page.get_size()
                if not all(math.isfinite(v) and 0 < v <= 14400 for v in (width, height)):
                    raise Reject('too_large')
                scale = min(4.0, edge / max(width, height))
                with closing(page.render(scale=scale, may_draw_forms=False, draw_annots=False,
                                         limit_image_cache=True, rev_byteorder=True,
                                         fill_color=(255, 255, 255, 255))) as bitmap:
                    with bitmap.to_pil() as image:
                        if image.width > edge + 1 or image.height > edge + 1:
                            raise Reject('too_large')
                        return save_jpeg(image, output_fd, edge, transpose=False)


class BoundedReader(io.RawIOBase):
    """Seek without a source copy, and bound total decoder reads independently."""
    def __init__(self, source, limit=MAX_VIDEO_READ):
        super().__init__()
        self.source, self.remaining = source, limit

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.source.tell()

    def seek(self, offset, whence=os.SEEK_SET):
        return self.source.seek(offset, whence)

    def read(self, size=-1):
        if self.remaining <= 0 or size < 0 or size > MAX_VIDEO_READ:
            raise Reject('too_large')
        result = self.source.read(min(size, self.remaining))
        self.remaining -= len(result)
        return result


def deny_external_io(*unused):
    raise Reject('unsupported')


def video_preview(source_fd, output_fd, edge, source_format):
    header = os.pread(source_fd, 64, 0)
    if source_format == 'video_mov':
        if len(header) < 12 or header[4:8] not in (b'ftyp', b'moov', b'mdat', b'wide', b'free'):
            raise Reject('unsupported')
        demuxer, options = 'mov', {'enable_drefs': '0', 'use_absolute_path': '0'}
    elif source_format == 'video_matroska':
        if not header.startswith(b'\x1a\x45\xdf\xa3'):
            raise Reject('unsupported')
        demuxer, options = 'matroska', {}
    else:
        if not (header.startswith(b'RIFF') and header[8:12] == b'AVI '):
            raise Reject('unsupported')
        demuxer, options = 'avi', {}
    import av
    av.logging.set_level(av.logging.PANIC)
    Image = pillow()
    options.update({'protocol_whitelist': 'file', 'probesize': str(1024 * 1024),
                    'analyzeduration': '1000000', 'threads': '1'})
    with os.fdopen(os.dup(source_fd), 'rb') as source:
        reader = BoundedReader(source)
        with av.open(reader, mode='r', format=demuxer, options=options,
                     io_open=deny_external_io, buffer_size=32768, timeout=(3, 3)) as container:
            if len(container.streams) > 32 or not container.streams.video:
                raise Reject('unsupported')
            stream = container.streams.video[0]
            stream.codec_context.thread_count = 1
            stream.codec_context.thread_type = 'NONE'
            if not 0 < stream.width * stream.height <= MAX_RASTER_PIXELS:
                raise Reject('too_large')
            for index, packet in enumerate(container.demux(stream)):
                if index > 256:
                    raise Reject('too_large')
                for frame in packet.decode():
                    if not 0 < frame.width * frame.height <= MAX_RASTER_PIXELS:
                        raise Reject('too_large')
                    aspect = float(stream.sample_aspect_ratio or 1)
                    if not math.isfinite(aspect) or not .1 <= aspect <= 10:
                        raise Reject('unsupported')
                    display_width = frame.width * aspect
                    scale = min(1.0, edge / max(display_width, frame.height))
                    width, height = max(1, round(display_width * scale)), max(1, round(frame.height * scale))
                    with frame.to_image(width=width, height=height, threads=1) as image:
                        rotation = frame.rotation
                        if rotation:
                            with image.rotate(rotation, expand=True) as rotated:
                                return save_jpeg(rotated, output_fd, edge, transpose=False)
                        return save_jpeg(image, output_fd, edge, transpose=False)
            raise Reject('unsupported')


def decoder_capabilities():
    result = {key: False for key in ('images', 'text', 'pdf', 'video', 'heif')}
    try:
        Image = pillow()
        Image.init()
        result['images'] = all(name in Image.OPEN for name in FORMATS)
        from PIL import ImageFont
        ImageFont.truetype(FONT, 16, layout_engine=ImageFont.Layout.BASIC)
        result['text'] = True
    except Exception:
        pass
    try:
        import pypdfium2
        result['pdf'] = bool(pypdfium2.PYPDFIUM_INFO)
    except Exception:
        pass
    try:
        import pillow_heif
        result['heif'] = bool(pillow_heif.libheif_info().get('HEIF'))
    except Exception:
        pass
    try:
        import av
        result['video'] = bool(av.library_versions.get('libavcodec'))
    except Exception:
        pass
    return result


def render(source_fd, output_fd, kind, source_format='image'):
    info, outinfo = os.fstat(source_fd), os.fstat(output_fd)
    if not stat.S_ISREG(info.st_mode) or not stat.S_ISREG(outinfo.st_mode):
        raise Reject('unsupported')
    limit = (MAX_PDF_INPUT if source_format == 'pdf' else MAX_VIDEO_INPUT if source_format.startswith('video_')
             else None if source_format == 'text' else MAX_INPUT)
    if info.st_size < 0 or (source_format != 'text' and info.st_size == 0) or (limit is not None and info.st_size > limit):
        raise Reject('too_large')
    edge = 320 if kind == 'thumbnail' else 2048
    if source_format == 'text':
        return text_preview(source_fd, output_fd, edge)
    if source_format == 'pdf':
        return pdf_preview(source_fd, output_fd, edge)
    if source_format.startswith('video_'):
        return video_preview(source_fd, output_fd, edge, source_format)
    return image_preview(source_fd, output_fd, edge, heif=source_format == 'heif')


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--source-fd', type=int)
    parser.add_argument('--output-fd', type=int)
    parser.add_argument('--kind', choices=('thumbnail', 'image'))
    parser.add_argument('--format', choices=SOURCE_FORMATS, default='image')
    parser.add_argument('--capabilities', action='store_true')
    args = parser.parse_args()
    try:
        limits(args.capabilities or args.format.startswith('video_'), heif=args.format == 'heif',
               trusted_probe=args.capabilities)
        add_dependencies()
        if args.capabilities:
            result = decoder_capabilities()
        elif args.source_fd is None or args.output_fd is None or args.kind is None:
            raise Reject('unsupported')
        else:
            result = render(args.source_fd, args.output_fd, args.kind, args.format)
    except Reject as exc:
        result = {'ok': False, 'reason': str(exc)}
    except (MemoryError, OverflowError):
        result = {'ok': False, 'reason': 'too_large'}
    except Exception as exc:
        # Pillow classes are imported only inside this disposable process.
        reason = ('too_large' if type(exc).__name__ in ('DecompressionBombError', 'DecompressionBombWarning')
                  else 'unsupported' if type(exc).__name__ in ('UnidentifiedImageError', 'ModuleNotFoundError') else 'decode')
        result = {'ok': False, 'reason': reason}
    os.write(1, (json.dumps(result, separators=(',', ':')) + '\n').encode())
    return 0 if args.capabilities or result.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
