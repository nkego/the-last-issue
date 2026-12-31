"""Install rights-cleared cover files locally, then synchronize the catalog.

Run: python3 import_covers.py /path/to/authorized-covers --confirm-authorized
Use --partial only for an intentionally incomplete collection.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEST = ROOT / "assets" / "covers"
VALID = {".jpg", ".jpeg", ".png", ".webp", ".gif"}

def image_valid(path):
    with path.open("rb") as f:
        header = f.read(12)
    suffix = path.suffix.lower()
    return (
        suffix in {".jpg", ".jpeg"} and header.startswith(b"\xff\xd8\xff")
        or suffix == ".png" and header.startswith(b"\x89PNG\r\n\x1a\n")
        or suffix == ".webp" and header.startswith(b"RIFF") and header[8:12] == b"WEBP"
        or suffix == ".gif" and header[:6] in (b"GIF87a", b"GIF89a")
    )

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--confirm-authorized", action="store_true", help="Confirm authorization to copy and publish these exact images.")
    parser.add_argument("--webp", action="store_true", help="Convert static source images to WebP using cwebp (install via brew install webp).")
    parser.add_argument("--partial", action="store_true", help="Allow fewer than all years.")
    args = parser.parse_args()
    if not args.confirm_authorized:
        parser.error("Confirm the rights to copy and publish the selected files first.")
    if not args.source.is_dir():
        parser.error("Source must be a directory.")
    catalog_path = ROOT / "catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    by_year = {item["year"]: item for item in catalog}
    found = {}
    for path in sorted(args.source.iterdir()):
        if not path.is_file() or path.suffix.lower() not in VALID:
            continue
        match = re.match(r"^(\d{4})(?:$|[ _.-])", path.stem)
        if not match or int(match.group(1)) not in by_year:
            continue
        year = int(match.group(1))
        if year in found:
            parser.error(f"More than one image for {year}. Select the correct cover.")
        if path.stat().st_size < 32 or not image_valid(path):
            parser.error(f"Invalid image: {path.name}")
        found[year] = path
    if not found:
        parser.error("No year-named images found. Example: 1925.jpg or 2026.png")
    missing = sorted(set(by_year) - set(found))
    if missing and not args.partial:
        parser.error(f"Missing {len(missing)} years: {', '.join(map(str, missing))}")
    if args.webp:
        if not shutil.which("cwebp"):
            parser.error("cwebp is not installed. Run brew install webp or omit --webp.")
        if any(path.suffix.lower() == ".gif" for path in found.values()):
            parser.error("GIF is not supported in --webp mode. Supply static JPEG, PNG or WebP files.")
    with tempfile.TemporaryDirectory(prefix="last-issue-") as tmp:
        if args.webp:
            converted = {}
            for year, source in found.items():
                target = Path(tmp) / f"{year}.webp"
                if source.suffix.lower() == ".webp":
                    shutil.copyfile(source, target)
                else:
                    subprocess.run(["cwebp", "-quiet", "-q", "88", "-metadata", "none", str(source), "-o", str(target)], check=True)
                if not image_valid(target):
                    parser.error(f"Invalid WebP for {year}")
                converted[year] = target
            found = converted
        install(found, by_year, catalog_path, catalog, parser)
    print(f"Installed {len(found)} local covers. Missing: {len(missing)}.")

def install(found, by_year, catalog_path, catalog, parser):
    # Preflight existing files before modifying anything.
    targets = {}
    for year, source in found.items():
        ext = ".jpg" if source.suffix.lower() == ".jpeg" else source.suffix.lower()
        target = DEST / f"{year}{ext}"
        if target.exists() and target.resolve() != source.resolve() and target.read_bytes() != source.read_bytes():
            parser.error(f"Refusing to overwrite an existing different file: {target.name}")
        old = by_year[year].get("localImage")
        if old and old != f"assets/covers/{target.name}":
            parser.error(f"Already mapped a different local image for {year}: {old}")
        targets[year] = (source, target)
    DEST.mkdir(parents=True, exist_ok=True)
    for year, (source, target) in targets.items():
        if target.resolve() != source.resolve() and not target.exists():
            shutil.copyfile(source, target)
        by_year[year]["localImage"] = f"assets/covers/{target.name}"
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, str(ROOT / "sync_catalog.py")], check=True)

if __name__ == "__main__":
    main()
