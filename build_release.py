"""Create a Windows installation ZIP using only the listed source files."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent
FILES = (
    "Install-CodexQuotaHud.cmd",
    "README.md",
    "Start-CodexQuotaHud.cmd",
    "app.py",
    "composer.ps1",
    "composer_locator.py",
    "composer_reader.cs",
    "docs/plus-preview.png",
    "docs/pro-preview.png",
    "panel.css",
    "panel.html",
    "panel.js",
    "requirements-win-x64.txt",
    "usage.py",
    "window_target.py",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="Release version, for example 0.1.0")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("Use a three-part release version")

    sources = {}
    for name in FILES:
        source = ROOT / name
        if source.resolve() != source or not source.is_file():
            raise SystemExit(f"Expected a regular source file: {name}")
        data = source.read_bytes()
        sources[name] = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") if source.suffix == ".cmd" else data

    output_dir = ROOT / "dist"
    output_dir.mkdir(exist_ok=True)
    archive = output_dir / f"CodexQuotaHud-{args.version}-windows-x64.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        for name, data in sources.items():
            bundle.writestr(name, data)
    checksum = sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    print(archive)
    print(checksum)


if __name__ == "__main__":
    main()
