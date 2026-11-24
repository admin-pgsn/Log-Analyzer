"""Builds the deployment zip for an Azure App Service (Linux, Python 3.12). Runs INSIDE the Linux image made by Dockerfile.single
(see build-zip.ps1), so every installed package is the Linux build Azure needs, and nothing has to be installed on Azure.

Zip layout (it is unpacked to /home/site/wwwroot):
  startup.sh                      the startup command
  backend/                        the application (code, migrations)       -- no data, keys, uploads, tests
  frontend/dist, cdr-dist, ipdr-dist   the built web pages
  .python_packages/lib/site-packages   the installed Python packages
  models/                         the search model (real files, no links)
"""
import os
import shutil
import sys
import zipfile
from pathlib import Path

OUT = Path(sys.argv[1])
APP = Path("/srv/case-search")
SITE_PACKAGES = Path(sys.argv[2])  # /opt/venv/lib/python3.12/site-packages
STARTUP = Path(sys.argv[3])

SKIP_DIRS = {"__pycache__", "tests", "data", "evaluation", "samples", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
SKIP_FILES = {".env"}


def add_tree(z: zipfile.ZipFile, src: Path, dest: str, skip_dirs=frozenset(), follow=False) -> int:
    n = 0
    for root, dirs, files in os.walk(src, followlinks=follow):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for name in files:
            if name in SKIP_FILES or name.endswith((".pyc", ".pyo")):
                continue
            path = Path(root) / name
            if not path.is_file():  # a broken link
                continue
            z.write(path, f"{dest}/{path.relative_to(src).as_posix()}")
            n += 1
    return n


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        zi = zipfile.ZipInfo("startup.sh", date_time=(2026, 1, 1, 0, 0, 0))
        zi.external_attr = 0o755 << 16
        z.writestr(zi, STARTUP.read_bytes().replace(b"\r\n", b"\n"), zipfile.ZIP_DEFLATED)
        print("backend        ", add_tree(z, APP / "backend", "backend", SKIP_DIRS), "files")
        for name in ("dist", "cdr-dist", "ipdr-dist"):
            print(f"frontend/{name:9}", add_tree(z, APP / "frontend" / name, f"frontend/{name}"), "files")
        print("packages       ", add_tree(z, SITE_PACKAGES, ".python_packages/lib/site-packages", {"__pycache__"}), "files")
        # The Hugging Face cache stores each file once under blobs/ and links to it from snapshots/: write the linked files (real
        # copies) and leave blobs/ out, so the zip holds the model once and needs no links.
        models = APP / "backend" / "models"
        count = 0
        for root, dirs, files in os.walk(models, followlinks=True):
            dirs[:] = [d for d in dirs if d != "blobs"]
            for name in files:
                path = Path(root) / name
                if path.is_file():
                    z.write(path, f"models/{path.relative_to(models).as_posix()}")
                    count += 1
        print("model          ", count, "files")
    print(f"zip: {OUT}  {OUT.stat().st_size / 1e6:.0f} MB")


main()
