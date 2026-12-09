"""Stage exact unmodified LGPL sources alongside release binary downloads."""
from __future__ import annotations
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen

SOURCES = {
    "qt-everywhere-src-6.11.1.tar.xz": "https://download.qt.io/official_releases/qt/6.11/6.11.1/single/qt-everywhere-src-6.11.1.tar.xz",
    "pyside-setup-everywhere-src-6.11.1.tar.xz": "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.1-src/pyside-setup-everywhere-src-6.11.1.tar.xz",
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        destination = args.destination / name
        print(f"Downloading {name}", flush=True)
        with tempfile.NamedTemporaryFile(dir=args.destination, delete=False) as output:
            temporary = Path(output.name)
            try:
                with urlopen(url, timeout=120) as response:
                    shutil.copyfileobj(response, output, 1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            except BaseException:
                output.close()
                temporary.unlink(missing_ok=True)
                raise
        if temporary.stat().st_size < 1_000_000:
            temporary.unlink()
            raise RuntimeError(f"Truncated source archive: {name}")
        os.replace(temporary, destination)
        with destination.open("rb") as source:
            checksum = hashlib.file_digest(source, "sha256").hexdigest()
        print(f"{checksum}  {name}", flush=True)


if __name__ == "__main__":
    main()
