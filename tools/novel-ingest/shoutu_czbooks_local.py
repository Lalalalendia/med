#!/usr/bin/env python3
"""Local-only import of explicitly authorized chapter pages. No access bypass."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

import requests
from bs4 import BeautifulSoup
from protego import Protego

BOOK = "https://czbooks.net/n/uipc7e"
HOST = "czbooks.net"
EXPECTED = 546
AGENT = "MED-AuthorizedLocalImport/1.0"
PATTERN = re.compile(r"第\s*([零〇一二三四五六七八九十百千两兩0-9]+)\s*章")
DIGITS = dict(zip("零一二三四五六七八九", range(10)))
DIGITS.update({"〇": 0, "两": 2, "兩": 2})
UNITS = {"十": 10, "百": 100, "千": 1000}
BLOCK = ("captcha", "verifyyouarehuman", "accessdenied", "justamoment",
         "請先登入", "請先登錄", "请先登录", "付費閱讀", "付费阅读",
         "登录后阅读", "請購買後閱讀", "请购买后阅读",
         "頁面內容正在審核中", "页面内容正在审核中")
SELECTORS = ("#chaptercontent", "#content", ".chapter-content",
             ".read-content", ".content")
TRASH = ("script,style,noscript,iframe,form,nav,footer,header,aside,button,"
         ".ad,.ads,.advertisement,.pagination,.chapter-nav,.book-nav")


class Stop(ValueError):
    pass


def number(text: str):
    match = PATTERN.search(text)
    if not match:
        return None
    raw = match.group(1)
    if raw.isdecimal():
        return int(raw)
    total = digit = 0
    for char in raw:
        if char in DIGITS:
            digit = DIGITS[char]
        elif char in UNITS:
            total += (digit or 1) * UNITS[char]
            digit = 0
        else:
            return None
    return total + digit


def is_chapter(url: str) -> bool:
    p = urlsplit(url)
    return (p.scheme == "https" and p.netloc == HOST and not p.query
            and not p.fragment
            and bool(re.fullmatch(r"/n/uipc7e/[A-Za-z0-9_-]+", p.path)))


def reject_block(text: str):
    compact = re.sub(r"\s+", "", text.lower())
    if any(token in compact for token in BLOCK):
        raise Stop("access restriction or placeholder; no bypass")


def rate_limit_wait(value: str | None, now: datetime | None = None) -> int:
    """Honor Retry-After, and use a conservative one-hour floor."""
    minimum = 3600
    seconds = minimum
    if value:
        try:
            if value.strip().isdigit():
                seconds = int(value.strip())
            else:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                seconds = int((date - (now or datetime.now(timezone.utc))).total_seconds()) + 1
        except (ValueError, TypeError, OverflowError):
            seconds = minimum
    return max(minimum, seconds)


class Client:
    def __init__(self, delay: float):
        self.delay = max(3.0, delay)
        self.last = 0.0
        self.rate_limit_waited = False
        self.policy = None
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": AGENT,
                                     "Accept": "text/html,text/plain;q=0.9"})

    def get(self, url: str, *, robots=False) -> bytes:
        if robots:
            if url != "https://" + HOST + "/robots.txt":
                raise Stop("unexpected robots URL")
        elif url != BOOK and not is_chapter(url):
            raise Stop("unexpected chapter URL")
        elif self.policy is None or not self.policy.can_fetch(url, AGENT):
            raise Stop("robots.txt disallows URL")
        while True:
            time.sleep(max(0.0, self.delay - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            with self.session.get(url, timeout=(10, 35), stream=True,
                                  allow_redirects=False) as response:
                if response.headers.get("cf-mitigated"):
                    raise Stop("challenge; no bypass")
                if response.status_code == 429:
                    if self.rate_limit_waited:
                        raise Stop("HTTP 429 repeated after cooldown; stop")
                    wait = rate_limit_wait(response.headers.get("Retry-After"))
                    if wait > 7200:
                        raise Stop(f"HTTP 429: server requests {wait}s cooldown; stop")
                    self.rate_limit_waited = True
                    self.delay = max(self.delay, 15.0)
                else:
                    if robots and response.status_code in (404, 410):
                        return b""
                    if response.status_code != 200:
                        raise Stop(f"HTTP {response.status_code}; no redirects or bypass")
                    ct = response.headers.get("Content-Type", "").lower()
                    if robots and "html" in ct:
                        raise Stop("robots returned HTML")
                    if not robots and "html" not in ct:
                        raise Stop("unexpected content type")
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > 5_000_000:
                            raise Stop("response exceeded size limit")
                    return bytes(data)
            print(f"RATE_LIMIT HTTP 429; waiting {wait}s before a single retry",
                  flush=True)
            time.sleep(wait)

    def start(self):
        raw = self.get("https://" + HOST + "/robots.txt", robots=True)
        try:
            rules = raw.decode("utf-8-sig", errors="strict")
        except UnicodeError as exc:
            raise Stop("invalid robots encoding") from exc
        if rules.strip() and not re.search(
            r"(?im)^\s*(user-agent|sitemap|#)\s*[: ]", rules
        ):
            raise Stop("unrecognized robots format")
        self.policy = Protego.parse(rules)
        self.delay = max(self.delay, float(self.policy.crawl_delay(AGENT) or 0))
        if not self.policy.can_fetch(BOOK, AGENT):
            raise Stop("robots disallows catalog")


def parse_html(raw: bytes) -> BeautifulSoup:
    # CZBooks serves UTF-8. Avoid heuristic encodings on short Chinese pages.
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeError as exc:
        raise Stop("invalid UTF-8 HTML; cannot validate source") from exc
    return BeautifulSoup(text, "html.parser")


def catalog(raw: bytes, expected: int = EXPECTED) -> dict:
    soup = parse_html(raw)
    reject_block(soup.get_text(" ", strip=True))
    found = {}
    urls = {}
    for a in soup.select("a[href]"):
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        n = number(title)
        url = urljoin(BOOK, a["href"])
        if not n or not 1 <= n <= expected or not is_chapter(url):
            continue
        if n in found and found[n]["url"] != url:
            raise Stop(f"ambiguous catalog links for chapter {n}")
        if url in urls and urls[url] != n:
            raise Stop(f"one URL refers to different chapters: {n}")
        urls[url] = n
        if n not in found or len(title) > len(found[n]["title"]):
            found[n] = {"title": title, "url": url}
    missing = sorted(set(range(1, expected + 1)) - found.keys())
    if missing:
        raise Stop(f"catalog incomplete: {len(found)}/{expected}; missing {missing}")
    return found


def extract(raw: bytes, ordinal: int) -> tuple[str, int]:
    soup = parse_html(raw)
    headings = [soup.title] if soup.title else []
    headings += soup.select("h1, h2, .chapter-title")
    titles = [h.get_text(" ", strip=True) for h in headings]
    for title in titles:
        reject_block(title)
    nums = {n for n in map(number, titles) if n is not None}
    if nums != {ordinal}:
        raise Stop(f"chapter heading mismatch: expected {ordinal}, found {sorted(nums)}")
    root = next((node for sel in SELECTORS
                 if (node := soup.select_one(sel)) is not None), None)
    if root is None:
        raise Stop("chapter container not found")
    for node in root.select(TRASH):
        node.decompose()
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip()
             for line in root.get_text("\n", strip=True).splitlines()]
    body = "\n".join(line for line in lines if line)
    reject_block(body[:2000])
    han = len(re.findall(r"[\u3400-\u9fff]", body))
    if han < 250:
        raise Stop(f"chapter too short: {han} Han characters")
    return body, han


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def write_atomic(path: Path, data: bytes):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def load_manifest(out: Path, expected: int):
    path = out / "manifest.json"
    if not path.exists():
        return {"source": BOOK, "expected": expected,
                "status": "INCOMPLETE", "records": {}}
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("source") != BOOK or value.get("expected") != expected:
        raise Stop("output directory belongs to another import")
    if not isinstance(value.get("records"), dict):
        raise Stop("invalid manifest")
    return value


def chapter_path(out: Path, n: int) -> Path:
    return out / "chapters" / f"{n:04d}.txt"


def verify_record(out: Path, n: int, record: dict, item: dict):
    path = chapter_path(out, n)
    if record.get("url") != item["url"]:
        raise Stop(f"chapter {n}: catalog URL changed")
    if not path.is_file() or digest(path.read_bytes()) != record.get("file_sha256"):
        raise Stop(f"chapter {n}: missing or modified saved file")
    return record["body_sha256"]


def local_output(path: Path) -> Path:
    path = path.expanduser().resolve()
    if any((p / ".git").exists() for p in (path, *path.parents)):
        raise Stop("output must be outside a Git working tree")
    path.mkdir(parents=True, exist_ok=True)
    (path / "chapters").mkdir(exist_ok=True)
    return path


def assemble(out: Path, manifest: dict, items: dict, expected: int):
    records = manifest["records"]
    if set(records) != {str(n) for n in range(1, expected + 1)}:
        raise Stop("cannot assemble incomplete range")
    hashes = [verify_record(out, n, records[str(n)], items[n])
              for n in range(1, expected + 1)]
    if len(set(hashes)) != expected:
        raise Stop("duplicate chapter bodies")
    combined = b"\n\n".join(chapter_path(out, n).read_bytes()
                             for n in range(1, expected + 1))
    write_atomic(out / "combined.txt", combined)
    final = dict(manifest, status="COMPLETE", combined_sha256=digest(combined))
    archive = out / f"shoutu-czbooks-001-{expected:03d}.zip"
    tmp = archive.with_suffix(".zip.tmp")
    with ZipFile(tmp, "w", ZIP_DEFLATED) as z:
        for n in range(1, expected + 1):
            p = chapter_path(out, n)
            z.write(p, f"chapters/{p.name}")
        z.write(out / "combined.txt", "combined.txt")
        z.writestr("manifest.json", json_bytes(final))
    with ZipFile(tmp) as z:
        if z.testzip() is not None:
            raise Stop("archive checksum verification failed")
    tmp.replace(archive)
    write_atomic(out / "manifest.json", json_bytes(final))
    print(f"COMPLETE {expected}/{expected}; ZIP: {archive}", flush=True)


def collect(out: Path, delay: float):
    client = Client(delay)
    client.start()
    items = catalog(client.get(BOOK))
    print(f"CATALOG {len(items)}/{EXPECTED}", flush=True)
    manifest = load_manifest(out, EXPECTED)
    manifest["status"] = "INCOMPLETE"
    manifest.pop("combined_sha256", None)
    records = manifest["records"]
    seen = set()
    for key, record in records.items():
        n = int(key)
        if key != str(n) or n not in items:
            raise Stop("unexpected saved chapter number")
        sha = verify_record(out, n, record, items[n])
        if sha in seen:
            raise Stop("duplicate saved chapter bodies")
        seen.add(sha)
    write_atomic(out / "manifest.json", json_bytes(manifest))
    for n in range(1, EXPECTED + 1):
        key = str(n)
        if key in records:
            continue
        item = items[n]
        body, han = extract(client.get(item["url"]), n)
        body_sha = digest(body.encode("utf-8"))
        if body_sha in seen:
            raise Stop(f"chapter {n}: duplicate prose")
        data = (item["title"] + "\nSource: " + item["url"] +
                "\n\n" + body + "\n").encode("utf-8")
        path = chapter_path(out, n)
        if path.exists() and digest(path.read_bytes()) != digest(data):
            raise Stop(f"chapter {n}: untracked existing file differs")
        write_atomic(path, data)
        records[key] = dict(item, han_chars=han, body_sha256=body_sha,
                            file_sha256=digest(data))
        seen.add(body_sha)
        write_atomic(out / "manifest.json", json_bytes(manifest))
        print(f"PASS {len(records)}/{EXPECTED} chapter={n} han={han}", flush=True)
    assemble(out, manifest, items, EXPECTED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorized", action="store_true",
                        help="confirm authorization for this source and local copies")
    parser.add_argument("--out", type=Path,
                        default=Path.home() / "med-private" / "shoutu-czbooks-001-546")
    parser.add_argument("--delay", type=float, default=3.0)
    args = parser.parse_args()
    if not args.authorized:
        parser.error("explicit authorization is required")
    if not 3.0 <= args.delay <= 120.0:
        parser.error("--delay must be between 3 and 120 seconds")
    try:
        collect(local_output(args.out), args.delay)
    except KeyboardInterrupt:
        print("STOP: interrupted; rerun the same command to resume", file=sys.stderr)
        return 130
    except (Stop, ValueError, OSError, requests.RequestException) as exc:
        print("STOP:", exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
