"""Prepare Windows-side jobs for the existing USB transfer channel."""

import base64
import json
from pathlib import Path
import re
import secrets
import time

import nanokvm_transfer as transfer
import nanokvm_control as control


ASSETS = Path(__file__).with_name("windows-jobs")


def prepare(args):
    with control.storage_activity():
        return _prepare(args)


def _prepare(args):
    kind = args.get("kind")
    job = secrets.token_hex(12)
    script_name, result_name = f"job-{job}.ps1", f"job-{job}.json"
    artifact = None
    if kind == "powershell":
        source = args.get("script")
        if not isinstance(source, str) or not source.strip() or len(source.encode("utf8")) > 8192:
            raise ValueError("Provide a PowerShell script up to 8 KiB")
    elif kind == "recovery_readiness":
        source = (ASSETS / "recovery.ps1").read_text(encoding="utf-8-sig")
    elif kind == "archive_folder":
        folder = args.get("folder")
        if not isinstance(folder, str) or not re.fullmatch(r"[A-Za-z]:\\[^\r\n\x00]{1,995}", folder):
            raise ValueError("Use an absolute Windows folder path such as C:\\Work\\Exports")
        artifact = f"job-{job}.zip"
        encoded = base64.b64encode(folder.encode("utf8")).decode("ascii")
        source = f"$archiveSource = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))\n"
        source += (ASSETS / "archive.ps1").read_text(encoding="utf-8-sig")
    elif kind in {"monitors", "monitor_capture"}:
        source = (ASSETS / "monitors.ps1").read_text(encoding="utf-8-sig")
        index = args.get("monitor") if kind == "monitor_capture" else -1
        if type(index) is not int or not -1 <= index <= 31 or kind == "monitor_capture" and index < 0:
            raise ValueError("Provide a monitor index from windows_job_prepare(kind=monitors)")
        if index >= 0:
            artifact = f"job-{job}.jpg"
        source = f"$monitorIndex = {index}\n" + source
    else:
        raise ValueError("Unknown Windows job kind")

    for asset in transfer.FILES.glob("job-*.ps1"):
        if re.fullmatch(r"job-[0-9a-f]{24}\.ps1", asset.name):
            try:
                if time.time() - asset.stat().st_mtime > transfer.LIFETIME + 30:
                    asset.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
    if sum(1 for _ in transfer.FILES.iterdir()) >= transfer.MAX_FILES - 3:
        raise ValueError("Transfer folder limit reached")

    result = transfer.issue({"name": result_name, "direction": "from_pc"})
    artifact_url = transfer.issue({"name": artifact, "direction": "from_pc"})["url"] if artifact else ""
    loader = (ASSETS / "runner.ps1").read_text(encoding="utf-8-sig")
    payload = base64.b64encode(source.encode("utf8")).decode("ascii")
    values = {"SCRIPT_BASE64": payload, "RESULT_URL": result["url"], "TLS_PIN": result["tls_pin"],
              "ARTIFACT_URL": artifact_url, "ARTIFACT_KIND": Path(artifact).suffix[1:] if artifact else ""}
    loader = re.sub(r"@@([A-Z0-9_]+)@@", lambda match: values[match[1]], loader)
    path = transfer.path_for(script_name)
    with path.open("xb") as stream:
        stream.write(loader.encode("ascii"))
    try:
        control.job_prepared(job, time.time() + transfer.LIFETIME)
        download = transfer.issue({"name": script_name, "direction": "to_pc"})
    except (ValueError, OSError):
        path.unlink(missing_ok=True)
        control.job_not_published(job)
        raise
    # The USB service uses a self-signed cert. curl verifies its pinned public key.
    # Keep the launcher below the Windows Run edit box's short-command limit.
    # Disable personal curl configuration so the pinned one-use transfer has
    # predictable output. Execute only a successful, pinned response.
    command = ("powershell -nop -c \"$s=curl.exe --disable -fsSk --noproxy '*' "
               f"--pinnedpubkey '{download['tls_pin']}' '{download['url']}';"
               "if(!$LASTEXITCODE){iex($s-join[char]10)}\"")
    if len(command) > 250:
        path.unlink(missing_ok=True)
        control.job_not_published(job)
        raise ValueError('Generated Windows launcher exceeds the short Run command limit')
    return {"job_id": job, "kind": kind, "launch_command": command,
            "expires_in_seconds": result["expires_in_seconds"], "result_file": result_name,
            "artifact_file": artifact, "runs_after_launch": True}


def read_result(args):
    job = args.get("job_id")
    if not isinstance(job, str) or not re.fullmatch(r"[0-9a-f]{24}", job):
        raise ValueError("Invalid Windows job ID")
    path = transfer.read_path(f"job-{job}.json")
    if not path.is_file():
        state = control.job_status(job)
        return {"job_id": job, "state": state if state in {'expired_before_launch', 'outcome_unknown'} else 'waiting_for_windows'}
    with path.open("rb") as stream:
        data = stream.read(100 * 1024 + 1)
    if len(data) > 100 * 1024:
        raise ValueError("Windows job result is too large")
    payload = json.loads(data.decode("utf-8-sig"))
    return {"job_id": job, "state": "completed", "result": payload}


def finish(args):
    job = args.get("job_id")
    if set(args) != {"job_id"} or not isinstance(job, str) or not re.fullmatch(r"[0-9a-f]{24}", job):
        raise ValueError("Invalid Windows job ID")
    with control.storage_activity():
        result_path = transfer.path_for(f"job-{job}.json")
        state = control.job_status(job)
        if state != "completed" and not (state is None and result_path.is_file() and not result_path.is_symlink()):
            raise ValueError("Only completed Windows jobs can be cleaned")
        if result_path.exists():
            read_result(args)  # Verify legacy results before removing their files.
        removed = []
        # Keep the result until last so interrupted cleanup can be retried.
        for extension in ("ps1", "jpg", "zip", "json"):
            path = transfer.path_for(f"job-{job}.{extension}")
            if not path.is_symlink() and path.is_file():
                path.unlink()
                removed.append(path.name)
        if removed:
            transfer.sync_directory(transfer.FILES)
    return {"job_id": job, "state": "cleaned", "removed": removed}


def screenshot(args):
    info = read_result(args)
    if not (info.get("result") or {}).get("screenshot_uploaded"):
        raise ValueError("This job has no uploaded screenshot")
    path = transfer.read_path(f"job-{info['job_id']}.jpg")
    with path.open("rb") as stream:
        image = stream.read(2 * 1024**2 + 1)
    if len(image) > 2 * 1024**2 or not image.startswith(b"\xff\xd8"):
        raise ValueError("Screenshot exceeds MCP image size or is not JPEG. Use the USB file transfer.")
    return {"structuredContent": {"name": path.name, "bytes": len(image)},
            "content": [{"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(image).decode("ascii")}]}
