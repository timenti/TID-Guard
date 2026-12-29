"""One-file HTTPS transfer tickets over NanoKVM's directly connected USB network."""

from base64 import b64encode
import errno
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import nanokvm_control as control


FILES = Path("/var/lib/timenti-kvm-files")
ARCHIVE = Path("/var/lib/timenti-kvm-archive")
TICKETS = Path("/run/timenti-kvm-transfer")
USB_ADDRESS = os.environ.get("TID_USB_ADDRESS", "")
USB_SUBNET = ipaddress.ip_network(USB_ADDRESS + "/24", strict=False) if USB_ADDRESS else None
PORT = 28444
MAX_BYTES = 64 * 1024**2
MAX_BUNDLE_BYTES = 512 * 1024**2
MAX_CHUNK = 48 * 1024
LIFETIME = 180
MAX_FILES = 512
UPLOAD_LOCK = threading.Lock()


def path_for(name):
    if not isinstance(name, str) or not re.fullmatch(r"[\w][\w. -]{0,126}", name) or name.endswith((" ", ".")):
        raise ValueError("Use a single filename in the private transfer folder")
    return FILES / name


def read_path(name):
    path = path_for(name)
    if path.exists() or path.is_symlink():
        return path
    archived = ARCHIVE / path.name
    return archived if archived.exists() or archived.is_symlink() else path


def archive_health(slots, sizes, oldest, now, options):
    """Warnings only. Never expire data, including unfinished transfers."""
    warnings = []
    def limit(name):
        raw = options.get(name, '').strip()
        if not raw:
            return None
        if not re.fullmatch(r'[1-9][0-9]{0,17}', raw):
            warnings.append('invalid_' + name.lower())
            return None
        return int(raw)
    cap = limit('TID_ARCHIVE_WARN_BYTES')
    days = limit('TID_ARCHIVE_WARN_DAYS')
    age = None if oldest is None else max(0, int(now - oldest))
    high = MAX_FILES * 3 // 4
    if slots >= MAX_FILES:
        warnings.append('active_full')
    elif slots >= high:
        warnings.append('rotation_due')
    if cap and sizes[1] >= cap:
        warnings.append('archive_bytes')
    if days and age is not None and age >= days * 86400:
        warnings.append('archive_age')
    return dict(active_slots=slots, free_slots=max(0, MAX_FILES-slots),
                rotate_at=high, rotate_to=MAX_FILES // 2,
                active_bytes=sizes[0], archive_bytes=sizes[1],
                oldest_archive_age_seconds=age, warn_bytes=cap, warn_days=days,
                warnings=warnings)


def list_files():
    files = {}
    sizes = [0, 0]
    slots = 0
    oldest = None
    for root, archived in ((ARCHIVE, True), (FILES, False)):
        for p in root.iterdir():
            # The slot limit includes temporary files. File totals include only
            # completed entries, even if an interrupted move left both copies.
            if not archived:
                slots += 1
            # Only completed, addressable names belong in the catalogue.
            # .transfer-*, .assemble-* and .upload-* remain private while
            # bytes are in flight.  One lstat also avoids following a link
            # or failing when a completed temporary file disappears here.
            try:
                path_for(p.name)
                info = p.lstat()
            except (ValueError, FileNotFoundError):
                continue
            if stat.S_ISREG(info.st_mode):
                sizes[int(archived)] += info.st_size
                if archived:
                    stamp = max(info.st_mtime, info.st_ctime)
                    oldest = stamp if oldest is None else min(oldest, stamp)
                files[p.name] = {"name": p.name, "bytes": info.st_size, "archived": archived}
    return {"files": [files[name] for name in sorted(files)], "active_limit": MAX_FILES,
            "queue": archive_health(slots, sizes, oldest, time.time(), os.environ),
            "active_count": sum(not item['archived'] for item in files.values()),
            "archived_count": sum(item['archived'] for item in files.values())}


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def link_or_copy(source, target):
    try:
        os.link(source, target, follow_symlinks=False)
        return
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
    # Stage on the destination filesystem, then publish without overwriting.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".archive-", delete=False) as copy:
        staged = Path(copy.name)
    try:
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream, staged.open("wb") as copy:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Only regular files can be moved")
            os.fchmod(copy.fileno(), stat.S_IMODE(info.st_mode) & 0o666)
            shutil.copyfileobj(stream, copy, length=1024 * 1024)
            copy.flush()
            os.fsync(copy.fileno())
        os.link(staged, target, follow_symlinks=False)
    finally:
        staged.unlink(missing_ok=True)


def same_contents(source, target):
    with source.open("rb") as left, target.open("rb") as right:
        if os.fstat(left.fileno()).st_size != os.fstat(right.fileno()).st_size:
            return False
        while block := left.read(1024 * 1024):
            if block != right.read(len(block)):
                return False
        return right.read(1) == b""


def archive_action(name, args):
    if set(args) != {'name'}:
        raise ValueError('Supply one file name')
    active = path_for(args.get('name'))
    archived = ARCHIVE / active.name
    source, target = (active, archived) if name == 'file_archive' else (archived, active)
    with control.storage_activity():
        if source.is_symlink() or target.is_symlink():
            raise ValueError('Symbolic links are not supported')
        if not source.exists() and target.is_file():
            return {'name': active.name, 'archived': name == 'file_archive', 'changed': False}
        if not source.is_file():
            raise ValueError('Source is unavailable')
        if target.exists():
            if not target.is_file() or not (os.path.samefile(source, target) or same_contents(source, target)):
                raise ValueError('Destination already exists with different contents')
        else:
            if name == 'file_restore' and sum(1 for _ in FILES.iterdir()) >= MAX_FILES:
                raise ValueError('Active transfer folder is full; archive another file first')
            link_or_copy(source, target)
        sync_directory(target.parent)
        source.unlink()
        sync_directory(source.parent)
    return {'name': active.name, 'archived': name == 'file_archive', 'changed': True}


def read_chunk(args):
    path = read_path(args.get("name"))
    offset, length = args.get("offset"), args.get("length")
    if type(offset) is not int or offset < 0 or type(length) is not int or not 1 <= length <= MAX_CHUNK:
        raise ValueError(f"Use a nonnegative offset and length between 1 and {MAX_CHUNK}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or offset > info.st_size:
            raise ValueError("File unavailable or offset beyond end of file")
        stream.seek(offset)
        data = stream.read(length)
    next_offset = offset + len(data)
    return {"name": path.name, "offset": offset, "next_offset": next_offset,
            "eof": next_offset >= info.st_size, "bytes": len(data), "encoding": "base64",
            "data": b64encode(data).decode("ascii")}


def issue(args):
    if not USB_SUBNET:
        raise ValueError("USB exchange is disabled")
    name, direction = args.get("name"), args.get("direction")
    path = path_for(name)
    if direction not in {"to_pc", "from_pc"}:
        raise ValueError("Specify to_pc or from_pc")
    if direction == "to_pc":
        path = read_path(name)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BUNDLE_BYTES:
            raise ValueError("File missing or exceeds 512 MiB")
    elif path.exists() or path.is_symlink() or (ARCHIVE / path.name).exists() or (ARCHIVE / path.name).is_symlink():
        raise ValueError("An upload cannot overwrite an existing file")
    try:
        pin = (TICKETS / "public-key-pin").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        raise ValueError("USB exchange is not ready") from None
    if not re.fullmatch(r"sha256//[A-Za-z0-9+/]{43}=", pin):
        raise ValueError("USB exchange is not ready")
    for ticket in TICKETS.glob("*.ticket"):
        try:
            if time.time() - ticket.stat().st_mtime > LIFETIME + 30:
                ticket.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
    if sum(1 for _ in TICKETS.glob("*.ticket")) >= 24:
        raise ValueError("Too many transfer tickets. Wait for expiry.")
    token = secrets.token_urlsafe(24)
    with (TICKETS / f"{token}.ticket").open("x", encoding="utf8") as stream:
        json.dump({"name": name, "direction": direction, "expires": time.time() + LIFETIME}, stream)
    return {"name": name, "direction": direction,
            "url": f"https://{USB_ADDRESS}:{PORT}/transfer/{token}", "expires_in_seconds": LIFETIME,
            "tls_pin": pin,
            "max_bytes": MAX_BUNDLE_BYTES if direction == "to_pc" else MAX_BYTES}


def assemble(args):
    name, parts, expected = args.get("name"), args.get("parts"), args.get("sha256")
    target = path_for(name)
    if not isinstance(parts, list) or not 1 <= len(parts) <= 32:
        raise ValueError("Provide 1 to 32 uploaded part filenames in order")
    sources = [read_path(part) for part in parts]
    if target in sources or len(set(sources)) != len(sources) or os.path.lexists(target) or os.path.lexists(ARCHIVE / target.name):
        raise ValueError("The output must be new and part filenames must be distinct")
    if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
        raise ValueError("Provide the original SHA-256 to verify the assembled file")
    total = 0
    digest = hashlib.sha256()
    with control.storage_activity(), UPLOAD_LOCK, tempfile.NamedTemporaryFile(dir=FILES, prefix=".assemble-") as output:
        if sum(1 for _ in FILES.iterdir()) > MAX_FILES:
            raise ValueError("Transfer folder limit reached")
        for path in sources:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as part:
                info = os.fstat(part.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES or total + info.st_size > MAX_BUNDLE_BYTES:
                    raise ValueError("Each part is limited to 64 MiB and the assembled file to 512 MiB")
                if shutil.disk_usage(FILES).free < info.st_size + MAX_BYTES:
                    raise ValueError("Insufficient disk space for the assembled file")
                while block := part.read(1024 * 1024):
                    digest.update(block)
                    output.write(block)
                total += info.st_size
        actual = digest.hexdigest()
        if actual != expected.lower():
            raise ValueError("Assembled SHA-256 mismatch. The parts were kept for retry.")
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, target)
    return {"name": name, "bytes": total, "sha256": actual, "parts_kept": True}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, message, *args):
        pass

    def send_json(self, status, value):
        data = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def claim(self, direction):
        match = re.fullmatch(r"/transfer/([A-Za-z0-9_-]{32})", self.path)
        if not match or ipaddress.ip_address(self.client_address[0]) not in USB_SUBNET:
            return None
        path = TICKETS / f"{match[1]}.ticket"
        try:
            ticket = json.loads(path.read_text())
            if ticket.get("direction") != direction or time.time() >= ticket.get("expires", 0):
                return None
            target = read_path(ticket.get("name")) if direction == 'to_pc' else path_for(ticket.get("name"))
            path.unlink()
            return target
        except (OSError, ValueError):
            return None

    def do_GET(self):
        gate = control.usb_activity()
        try:
            gate.__enter__()
        except (ValueError, OSError):
            self.send_json(409, {'error': 'USB control is busy or requires recovery'})
            return
        try:
            self.download()
        finally:
            gate.__exit__(None, None, None)

    def download(self):
        path = self.claim("to_pc")
        if path is None:
            self.send_json(404, {"error": "Transfer expired or unavailable"})
            return
        try:
            stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
        except OSError:
            self.send_json(404, {"error": "File unavailable"})
            return
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BUNDLE_BYTES:
                self.send_json(409, {"error": "File unavailable or oversized"})
                return
            raw_range = self.headers.get("Range")
            start, end = 0, info.st_size - 1
            if raw_range:
                wanted = re.fullmatch(r"bytes=([0-9]{1,12})-([0-9]{0,12})", raw_range)
                if not wanted:
                    self.send_json(416, {"error": "Use a single explicit byte range"})
                    return
                start = int(wanted[1])
                end = min(end, int(wanted[2])) if wanted[2] else end
                if start > end:
                    self.send_json(416, {"error": "Requested offset beyond end of file"})
                    return
            count = end - start + 1
            try:
                control.job_launched(path.name)
            except (ValueError, OSError):
                self.send_json(409, {'error': 'Windows job cannot be launched'})
                return
            self.send_response(206 if raw_range else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(count))
            self.send_header("Accept-Ranges", "bytes")
            if raw_range:
                self.send_header("Content-Range", f"bytes {start}-{end}/{info.st_size}")
            self.end_headers()
            try:
                stream.seek(start)
                remaining = count
                while remaining and (block := stream.read(min(remaining, 1024 * 1024))):
                    self.wfile.write(block)
                    remaining -= len(block)
            except (OSError, ConnectionError):
                return

    def do_PUT(self):
        gate = control.storage_activity()
        try:
            gate.__enter__()
        except (ValueError, OSError):
            self.send_json(409, {'error': 'USB control is busy or requires recovery'})
            return
        try:
            self.upload()
        finally:
            gate.__exit__(None, None, None)

    def upload(self):
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BYTES:
            self.send_json(413, {"error": "Content-Length must be at most 64 MiB"})
            return
        path = self.claim("from_pc")
        if path is None:
            self.send_json(404, {"error": "Transfer expired or unavailable"})
            return
        digest = hashlib.sha256()
        try:
            if os.path.lexists(ARCHIVE / path.name):
                raise OSError('The logical filename already exists in the archive')
            with UPLOAD_LOCK, tempfile.NamedTemporaryFile(dir=FILES, prefix=".transfer-") as temp:
                if sum(1 for _ in FILES.iterdir()) > MAX_FILES or shutil.disk_usage(FILES).free < length + MAX_BYTES:
                    raise OSError("Not enough transfer space")
                remaining = length
                while remaining:
                    block = self.rfile.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise OSError("Incomplete upload")
                    temp.write(block)
                    digest.update(block)
                    remaining -= len(block)
                temp.flush()
                os.fsync(temp.fileno())
                os.link(temp.name, path)
        except OSError:
            self.send_json(409, {"error": "Upload incomplete or target exists"})
            return
        try:
            control.job_completed(path.name)
        except (ValueError, OSError):
            self.send_json(409, {'error': 'File stored, but Windows job completion was not confirmed'})
            return
        self.send_json(201, {"name": path.name, "bytes": length, "sha256": digest.hexdigest()})


class TransferServer(ThreadingHTTPServer):
    def process_request_thread(self, request, address):
        try:
            request.settimeout(5)
            connection = self.tls_context.wrap_socket(request, server_side=True)
        except OSError:
            self.close_request(request)
            return
        super().process_request_thread(connection, address)

    def handle_error(self, request, address):
        # An interrupted client must not expose its one-time URL in logs.
        return


def listener(cert):
    if not USB_SUBNET or USB_SUBNET.version != 4 or not USB_SUBNET.is_private:
        raise ValueError("Dedicated private USB IPv4 required")
    key = cert.with_suffix(".key")
    pem = subprocess.check_output(["openssl", "x509", "-in", cert, "-pubkey", "-noout"])
    der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=pem)
    pin = "sha256//" + b64encode(hashlib.sha256(der).digest()).decode("ascii")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server = TransferServer((USB_ADDRESS, PORT), Handler)
    try:
        server.tls_context = context
        (TICKETS / "public-key-pin").write_text(pin, encoding="ascii")
        return server
    except BaseException:
        server.server_close()
        raise


def main():
    with listener(Path("/var/lib/timenti-kvm-transfer/tls.crt")) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
