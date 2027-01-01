"""Build the web page into web/dist. It runs the same Python code as the command line tool.

Usage: python web/build.py
"""

import base64
import hashlib
import io
import json
import shutil
import tarfile
import urllib.request
from pathlib import Path

WEB = Path(__file__).parent
DIST = WEB / "dist"
PACKAGE = WEB.parent / "src" / "jw_library_merger"

# Python for browsers, pinned to the exact contents of this release
PYODIDE = "https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz"
PYODIDE_SHA512 = (
    "74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="
)
PYODIDE_FILES = [
    "pyodide.mjs",
    "pyodide.asm.mjs",
    "pyodide.asm.wasm",
    "pyodide-lock.json",
    "python_stdlib.zip",
]


def main():
    with urllib.request.urlopen(PYODIDE) as response:
        archive = response.read()
    if base64.b64encode(hashlib.sha512(archive).digest()).decode() != PYODIDE_SHA512:
        raise SystemExit("The Pyodide download does not match its checksum")

    shutil.rmtree(DIST, ignore_errors=True)
    (DIST / "pyodide").mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for name in PYODIDE_FILES:
            with tar.extractfile(f"package/{name}") as file:
                (DIST / "pyodide" / name).write_bytes(file.read())
    for name in ("index.html", "worker.js"):
        shutil.copy(WEB / name, DIST / name)
    sources = {path.name: path.read_text("utf-8") for path in sorted(PACKAGE.glob("*.py"))}
    (DIST / "merger.json").write_text(json.dumps(sources, indent=1), "utf-8")
    print(f"Built {DIST}")


if __name__ == "__main__":
    main()
