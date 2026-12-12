"""Download verified ISO files onto NanoKVM and expose only read-only virtual media."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


ROOT = Path("/data/timenti-iso")
LUN = Path("/sys/kernel/config/usb_gadget/g0/functions/mass_storage.disk0/lun.0")
HOSTS = {
    "www.microsoft.com", "download.microsoft.com", "software-download.microsoft.com",
    "software.download.prss.microsoft.com", "software-static.download.prss.microsoft.com",
    "releases.ubuntu.com", "cdimage.ubuntu.com", "cdimage.debian.org",
}
LIMIT = 16 * 1024**3
FREE_RESERVE = 2 * 1024**3
LOCK = threading.Lock()
MOUNT_LOCK = threading.Lock()
JOB = {}


def image_path(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,118}\.iso", name):
        raise ValueError("Use a plain .iso filename without directories")
    return ROOT / name


def digest_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Fa-f0-9]{64}", value):
        raise ValueError("An official SHA-256 digest of 64 hex characters is required")
    return value.lower()


def check_url(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 3000:
        raise ValueError("Invalid ISO URL")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in HOSTS or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("Use an HTTPS image URL from a supported official publisher")


class PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def sidecar(path):
    return path.with_suffix(".iso.verified.json")


def image_identity(path):
    info = path.stat()
    return {"bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "inode": info.st_ino}


def checked_image(path):
    if path.is_symlink() or not path.is_file() or sidecar(path).is_symlink():
        raise ValueError("ISO does not exist or is not a regular file")
    try:
        recorded = json.loads(sidecar(path).read_text())
    except (OSError, ValueError):
        raise ValueError("ISO needs verified SHA-256 before mounting")
    if not isinstance(recorded, dict) or any(recorded.get(k) != v for k, v in image_identity(path).items()):
        raise ValueError("ISO changed since verification")
    digest_value(recorded.get("sha256"))
    return recorded


def update_job(**fields):
    with LOCK:
        JOB.update(fields)


def calculate(stream, output=None, limit=LIMIT):
    digest = hashlib.sha256()
    total = 0
    last = 0.0
    while block := stream.read(1024 * 1024):
        total += len(block)
        if total > limit:
            raise ValueError("Image exceeds available storage or the 16 GiB limit")
        digest.update(block)
        if output is not None:
            output.write(block)
        if time.monotonic() - last >= 2:
            update_job(bytes_processed=total)
            last = time.monotonic()
    update_job(bytes_processed=total)
    return digest.hexdigest()


def record(path, digest):
    info = {**image_identity(path), "sha256": digest}
    temp = sidecar(path).with_suffix(".tmp")
    temp.write_text(json.dumps(info))
    os.replace(temp, sidecar(path))


def open_source(url, headers=None):
    opener = build_opener(ProxyHandler({}), PublisherRedirect())
    request = Request(url, headers={"User-Agent": "NanoKVM ISO manager", **(headers or {})})
    return opener.open(request, timeout=45)


def download_ranges(url, output, length):
    """Return False if this publisher cannot serve independent byte ranges."""
    with open_source(url, {"Range": "bytes=0-0"}) as probe:
        if probe.status != 206 or probe.headers.get("Content-Range") != f"bytes 0-0/{length}":
            return False
    completed = [0] * 4
    progress_lock = threading.Lock()
    output.truncate(length)
    fd = output.fileno()

    def copy_range(index):
        start = length * index // 4
        end = length * (index + 1) // 4 - 1
        position = start
        for attempt in range(3):
            if position > end:
                return
            try:
                with open_source(url, {"Range": f"bytes={position}-{end}"}) as source:
                    expected = f"bytes {position}-{end}/{length}"
                    if source.status != 206 or source.headers.get("Content-Range") != expected:
                        raise ValueError("Publisher did not honor the requested byte range")
                    while position <= end:
                        block = source.read(min(1024 * 1024, end - position + 1))
                        if not block:
                            raise OSError("Incomplete ISO byte range")
                        pending = memoryview(block)
                        while pending:
                            written = os.pwrite(fd, pending, position)
                            if written <= 0:
                                raise OSError("Could not store ISO byte range")
                            pending = pending[written:]
                            position += written
                        with progress_lock:
                            completed[index] = position - start
                            update_job(bytes_processed=sum(completed))
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)
        if position != end + 1:
            raise ValueError("Incomplete ISO byte range")

    update_job(phase="downloading")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(copy_range, range(4)))
    return True


def run_job(path, expected, url=None):
    partial = path.with_suffix(".part")
    try:
        if url:
            limit = min(LIMIT, shutil.disk_usage(ROOT).free - FREE_RESERVE)
            if limit <= 0:
                raise ValueError("Insufficient storage on NanoKVM")
            with open_source(url) as source, partial.open("x+b") as output:
                length = int(source.headers.get("Content-Length") or 0)
                if not 0 <= length <= limit:
                    raise ValueError("Image will not fit on NanoKVM")
                update_job(expected_bytes=length or None)
                if (length >= 256 * 1024**2 and source.headers.get("Accept-Ranges", "").lower() == "bytes"
                        and download_ranges(url, output, length)):
                    update_job(phase="verifying", bytes_processed=0)
                    output.seek(0)
                    actual = calculate(output)
                else:
                    update_job(phase="downloading")
                    actual = calculate(source, output, limit)
                if actual != expected:
                    raise ValueError("SHA-256 did not match the publisher value")
                output.flush()
                os.fsync(output.fileno())
            if partial.stat().st_size < 65536:
                raise ValueError("The downloaded file is too small to be an ISO")
            os.link(partial, path)
        else:
            before = image_identity(path)
            with path.open("rb") as source:
                update_job(expected_bytes=before["bytes"])
                actual = calculate(source)
            if actual != expected or image_identity(path) != before:
                raise ValueError("SHA-256 mismatch or ISO changed during verification")
        record(path, actual)
        update_job(state="verified", sha256=actual)
    except (OSError, ValueError) as error:
        update_job(state="failed", error=f"{type(error).__name__}: {getattr(error, 'reason', str(error))}"[:225])
    finally:
        if url:
            partial.unlink(missing_ok=True)


def media_status():
    mounted = (LUN / "file").read_text().strip() if LUN.is_dir() else ""
    images = []
    for path in sorted(ROOT.glob("*.iso")):
        if not path.is_symlink() and path.is_file():
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            image = {"name": path.name, "bytes": size, "verified": False}
            try:
                receipt = checked_image(path)
            except (ValueError, OSError):
                pass
            else:
                image.update(verified=True, sha256=receipt["sha256"])
            images.append(image)
    with LOCK:
        job = JOB.copy()
    return {"virtual_drive": LUN.is_dir(), "mounted": Path(mounted).name if mounted else None,
            "read_only": LUN.is_dir() and (LUN / "ro").read_text().strip() == "1",
            "cdrom": LUN.is_dir() and (LUN / "cdrom").read_text().strip() == "1",
            "images": images, "job": job}


def media_job(tool, args):
    if tool == "iso_status":
        return media_status()
    path = image_path(args.get("name"))
    expected = digest_value(args.get("sha256"))
    url = args.get("url") if tool == "iso_download" else None
    if tool == "iso_download":
        check_url(url)
        if path.exists() or path.is_symlink() or path.with_suffix(".part").exists():
            raise ValueError("An image or download already exists under that name")
    elif not path.is_file() or path.is_symlink():
        raise ValueError("ISO was not found")
    with LOCK:
        if JOB.get("state") == "running":
            raise ValueError("Another ISO download or verification is running")
        JOB.clear()
        JOB.update(state="running", name=path.name, bytes_processed=0)
        threading.Thread(target=run_job, args=(path, expected, url), daemon=True).start()
    return {"state": "running", "name": path.name}


def media_mount(tool, args):
    if args.get("confirm") is not True:
        raise ValueError("Explicit confirmation required to change virtual media")
    with MOUNT_LOCK:
        current = (LUN / "file").read_text().strip()
        if tool == "iso_eject":
            if not current:
                return {"mounted": None}
            if Path(current).parent != ROOT:
                raise ValueError("The mounted image belongs to a different tool")
            (LUN / "file").write_text("\n")
            if (LUN / "file").read_text().strip():
                raise ValueError("The PC prevented ejecting the ISO")
            return {"mounted": None}
        path = image_path(args.get("name"))
        checked_image(path)
        if current and current != str(path):
            raise ValueError("Eject the currently mounted virtual media first")
        if not current:
            (LUN / "ro").write_text("1")
            (LUN / "cdrom").write_text("1")
            (LUN / "file").write_text(str(path))
        if (LUN / "file").read_text().strip() != str(path) or (LUN / "ro").read_text().strip() != "1":
            raise ValueError("Read-only attachment could not be verified")
        return {"mounted": path.name, "read_only": True,
                "cdrom": (LUN / "cdrom").read_text().strip() == "1"}
