"""One-off import from publisher URLs after the repository owner confirms rights."""
import argparse
import concurrent.futures
import io
import json
import os
import re
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent
DEST = ROOT / "assets" / "covers"
ALLOWED = {"media.newyorker.com", "www.newyorker.com"}
MAX_BYTES = 20 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 30_000_000

def checked_url(url):
    p = urlparse(url)
    if p.scheme != "https" or p.hostname not in ALLOWED or p.username or p.password:
        raise ValueError(f"Unexpected publisher URL: {url}")
    return url

def fetch(url, kind):
    checked_url(url)
    for attempt in range(3):
        try:
            request = Request(url, headers={
                "User-Agent": "TheLastIssue/1.0 (authorized cover collection)",
                "Accept": "image/*" if kind == "image" else "text/html",
            })
            with urlopen(request, timeout=30) as resp:
                checked_url(resp.geturl())
                mime = resp.headers.get_content_type()
                if (kind == "image" and not mime.startswith("image/")) or (kind == "html" and mime != "text/html"):
                    raise ValueError(f"Unexpected content type: {mime}")
                data = resp.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError("File exceeds size limit")
                return data
        except HTTPError as exc:
            if exc.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise
            delay = exc.headers.get("Retry-After", "")
            time.sleep(min(60, int(delay)) if delay.isdigit() else 5 * (attempt + 1))
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))

class CoverImages(HTMLParser):
    def __init__(self, title):
        super().__init__(convert_charrefs=True)
        self.title = re.sub(r"[^\w]+", " ", title.lower()).strip()
        self.urls = []
    def handle_starttag(self, tag, attrs):
        if tag != "img":
            return
        a = dict(attrs)
        alt = re.sub(r"[^\w]+", " ", a.get("alt", "").lower()).strip()
        if not self.title or self.title not in alt:
            return
        for u in [a.get("src"), a.get("data-src")]:
            if u and urlparse(u).hostname == "media.newyorker.com":
                self.urls.append(u)
        for u in a.get("srcset", "").split(","):
            candidate = u.strip().split()[0] if u.strip() else ""
            if candidate and urlparse(candidate).hostname == "media.newyorker.com":
                self.urls.append(candidate)

def encode(data, destination):
    with Image.open(io.BytesIO(data)) as original:
        original.seek(0)
        im = ImageOps.exif_transpose(original)
        w, h = im.size
        # Reject artwork that is obviously not a full portrait-oriented magazine cover.
        if w < 220 or h < 300 or not 0.48 <= w / h <= 0.90:
            raise ValueError(f"Unexpected cover dimensions: {w}x{h}")
        im.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGB")
        tmp = destination.with_suffix(".tmp")
        im.save(tmp, format="WEBP", quality=90, method=5)
        with Image.open(tmp) as check:
            check.verify()
        os.replace(tmp, destination)
        return w, h

def acquire(record):
    year = record["year"]
    destination = DEST / f"{year}.webp"
    errors = []
    source = record.get("image")
    if source:
        try:
            w, h = encode(fetch(source, "image"), destination)
            return year, source, f"{w}x{h}", None
        except (OSError, ValueError, TimeoutError) as e:
            errors.append(str(e))
    # If the existing catalog URL is stale or points at a wide story image,
    # use a matching cover image explicitly present on the public issue page.
    try:
        page = fetch(record["url"], "html").decode("utf-8", errors="replace")
        parser = CoverImages(record.get("title", ""))
        parser.feed(page)
        for candidate in list(dict.fromkeys(parser.urls))[:4]:
            if candidate == source:
                continue
            try:
                w, h = encode(fetch(candidate, "image"), destination)
                return year, candidate, f"{w}x{h}", None
            except (OSError, ValueError, TimeoutError) as e:
                errors.append(str(e))
    except (OSError, ValueError, TimeoutError) as e:
        errors.append(str(e))
    return year, None, None, "; ".join(errors)[:700] or "No matching portrait image"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-authorized", action="store_true")
    parser.add_argument("--jobs", type=int, default=3, choices=[1, 2, 3])
    args = parser.parse_args()
    if not args.confirm_authorized:
        parser.error("Authorization to download and publish must be confirmed")
    catalog_path = ROOT / "catalog.json"
    records = json.loads(catalog_path.read_text(encoding="utf-8"))
    if [r["year"] for r in records] != list(range(1925, 2027)):
        raise ValueError("Unexpected catalog years")
    for record in records:
        checked_url(record["url"])
        checked_url(record["image"])
    DEST.mkdir(parents=True, exist_ok=True)
    by_year = {r["year"]: r for r in records}
    pending = [r for r in records if not r.get("localImage") or not (ROOT / r["localImage"]).is_file()]
    failed = []
    installed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for year, source, size, error in pool.map(acquire, pending):
            if error:
                failed.append((year, error))
                print(f"FAILED {year}: {error}", flush=True)
                continue
            record = by_year[year]
            record["localImage"] = f"assets/covers/{year}.webp"
            record["localSource"] = record["url"]
            record["localRights"] = "Repository owner confirms publication permission"
            record["image"] = source
            record["imageAuthorized"] = True
            installed += 1
            print(f"OK {year}: {size}", flush=True)
    total = sum(bool(r.get("localImage") and (ROOT / r["localImage"]).is_file()) for r in records)
    for r in records:
        if r.get("localImage") and not (ROOT / r["localImage"]).is_file():
            r.pop("localImage", None)
    if installed:
        catalog_path.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        html = ROOT / "index.html"
        s = html.read_text(encoding="utf-8")
        s = s.replace("if(r.localRights)add('p',tr('Общественное достояние в США (Wikimedia Commons).','Public domain in the United States (Wikimedia Commons).'));", "if(r.localRights?.startsWith('Public domain'))add('p',tr('Общественное достояние в США (Wikimedia Commons).','Public domain in the United States (Wikimedia Commons).'));")
        html.write_text(s, encoding="utf-8")
        subprocess.run([sys.executable, str(ROOT / "sync_catalog.py")], check=True)
        readme = ROOT / "README.md"
        text = readme.read_text(encoding="utf-8")
        text = re.sub(r"В проект добавлены 3 обложки из Wikimedia Commons \(1925–1927\).*?Для остальных 99 записей локальные файлы отсутствуют\.", f"Локально размещено {total} из 102 обложек. Обложки 1925–1927 из Wikimedia Commons; для остальных добавленных файлов владелец репозитория подтвердил разрешение на распространение, ссылки на выпуски указаны в каталоге.", text)
        readme.write_text(text, encoding="utf-8")
        credits = DEST / "SOURCES.md"
        lines = ["# Cover sources", "", "Publication permission for publisher-sourced files was confirmed by the repository owner. Wikimedia images retain their individual public-domain notices.", "", "| Year | Artist | Source |", "| --- | --- | --- |"]
        for r in records:
            if r.get("localImage"):
                artist = r.get("artist", "").replace("|", "\\|")
                lines.append(f"| {r['year']} | {artist} | [Source]({r.get('localSource',r['url'])}) |")
        credits.write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(f"LOCAL COVERS: {total}/102; newly installed: {installed}; failed: {len(failed)}", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"## Local covers: {total}/102\n\nInstalled {installed} additional covers.\n\n")
            for year, error in failed:
                out.write(f"- {year}: {error}\n")
    if pending and not installed:
        return 2
    return 0

if __name__ == "__main__":
    sys.exit(main())
