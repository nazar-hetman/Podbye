"""Fetch pinned upstream runtime notices before packaging (build-time only).

Qt attribution files include optional components too; retaining their notices
is intentional so platform/build feature changes cannot silently drop them.
"""
from __future__ import annotations

import concurrent.futures
import json
import posixpath
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
QT_VERSION = "6.11.1"


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "Podbye-release-notices"}), timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def qt_notices(repository):
    tag = "v" + QT_VERSION
    tree = json.loads(fetch(f"https://api.github.com/repos/qt/{repository}/git/trees/{tag}?recursive=1"))
    if tree.get("truncated"):
        raise RuntimeError("Incomplete upstream source tree")
    paths = [item["path"] for item in tree["tree"] if item["path"].startswith("src/")
             and item["path"].endswith("qt_attribution.json")]
    base = f"https://raw.githubusercontent.com/qt/{repository}/{tag}/"
    def attribution(path):
        raw = fetch(base + path)
        entries = json.loads(raw, strict=False)
        entries = entries if isinstance(entries, list) else [entries]
        output = [base + path, raw]
        for entry in entries:
            files = entry.get("LicenseFiles", entry.get("LicenseFile", []))
            files = [files] if isinstance(files, str) else files
            for name in files:
                license_path = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
                output.extend([base + license_path, fetch(base + license_path)])
        return "\n\n".join(output)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return "\n\n".join(pool.map(attribution, sorted(paths)))


def main():
    destination = ROOT / "licenses"
    inputs = {
        "Python-PSF.txt": "https://raw.githubusercontent.com/python/cpython/v3.12.11/LICENSE",
        "Python-third-party.txt": "https://raw.githubusercontent.com/python/cpython/v3.12.11/Doc/license.rst",
        "OpenSSL-Apache-2.0.txt": "https://raw.githubusercontent.com/openssl/openssl/openssl-3.0.16/LICENSE.txt",
        "ICU-Unicode.txt": "https://raw.githubusercontent.com/unicode-org/icu/release-78.1/LICENSE",
        "libffi-MIT.txt": "https://raw.githubusercontent.com/libffi/libffi/v3.4.4/LICENSE",
    }
    for name, url in inputs.items():
        content = fetch(url)
        if len(content) < 500:
            raise RuntimeError(f"Truncated licence: {url}")
        (destination / name).write_text(url + "\n\n" + content, encoding="utf-8")
        print(name, flush=True)
    for repository in ("qtbase", "qtsvg"):
        (destination / f"{repository}-third-party.txt").write_text(qt_notices(repository), encoding="utf-8")
        print(repository + " notices", flush=True)
    base = "https://raw.githubusercontent.com/mhammond/pywin32/b311/"
    (destination / "pywin32-LICENSE.txt").write_text("\n\n".join(
        base + path + "\n\n" + fetch(base + path)
        for path in ("com/License.txt", "win32/License.txt")), encoding="utf-8")


if __name__ == "__main__":
    main()
