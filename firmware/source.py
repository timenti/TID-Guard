"""Fetch only the published Sipeed source tree. No flash writes, no SSH."""
from pathlib import Path
import subprocess
import sys

REMOTE = "https://github.com/sipeed/NanoKVM-Pro.git"
TAG = "1.2.16"
COMMIT = "3b45b354118570fbf8257e13237ae1d793c78c39"


def main():
    dst = Path(sys.argv[1] if len(sys.argv) > 1 else "NanoKVM-Pro-" + TAG).resolve()
    if dst.exists():
        raise SystemExit("Choose an unused directory")
    subprocess.run(["git", "clone", "--no-checkout", "--depth=1", "--single-branch", "--branch",
                    TAG, REMOTE, str(dst)], check=True)
    cmd = ["git", "-C", str(dst)]
    revision = subprocess.check_output(cmd + ["rev-parse", "HEAD"], text=True).strip()
    if revision != COMMIT:
        raise SystemExit("Source revision mismatch. Checkout stopped.")
    subprocess.run(cmd + ["checkout", "--detach", COMMIT], check=True)
    for artifact in ("LICENSE", "server/service/ai/mcp.go", "web/src/api/ai.ts"):
        if not (dst / artifact).is_file():
            raise SystemExit("Missing component: " + artifact)
    print("Sipeed NanoKVM Pro " + TAG + " · " + COMMIT)


if __name__ == "__main__":
    main()
