"""Prepare task-only dependencies at build time, never during a trial."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
LOCK = ROOT / "task-requirements.txt"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pip", action="store_true", help="Use the current Python's pip instead of uv")
    args = parser.parse_args()
    if (sys.platform, platform.machine(), sys.version_info[:2]) != ("linux", "x86_64", (3, 12)):
        parser.error("Build on Linux x86_64 with Python 3.12 to match the task environment")
    target = ROOT / ".task-runtime"
    target.mkdir(exist_ok=True)
    digest = hashlib.sha256(LOCK.read_bytes()).hexdigest()[:16]
    archive = target / f"deps-{digest}.tar.gz"
    installer = ([sys.executable, "-m", "pip", "install", "--no-compile", "--no-cache-dir"] if args.pip
                 else ["uv", "pip", "install", "--python", sys.executable, "--link-mode=copy"])
    with tempfile.TemporaryDirectory(dir=target) as folder:
        deps = Path(folder) / "deps"
        subprocess.run([*installer, "--only-binary=:all:", "--no-deps", "--target", str(deps),
                        "-r", str(LOCK)], check=True)
        tmp = Path(folder) / "bundle.tar.gz"
        with tarfile.open(tmp, "w:gz", compresslevel=3) as tar:
            for item in sorted(deps.iterdir()):
                if item.name not in ("bin", "__pycache__", ".lock"):
                    tar.add(item, arcname=item.name)
        os.replace(tmp, archive)
    print(f"Prepared {archive} ({archive.stat().st_size / 2**20:.1f} MiB)")


if __name__ == "__main__":
    main()
