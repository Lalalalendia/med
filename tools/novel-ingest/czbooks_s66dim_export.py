#!/usr/bin/env python3
"""Permission-gated recovery export for s66dim; never commit chapter prose."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from zipfile import ZIP_DEFLATED, ZipFile

import requests
from bs4 import BeautifulSoup
import czbooks_s66dim_audit as audit
import shoutu_czbooks_local as base
import source_ingest as mirror

CZ_NUMBERS = sorted(audit.WANTED - {550})
TWKAN = "https://twkan.com/book/44775.html"
TITLE_550 = "聯合絞殺"
TITLE_550_SIMPLIFIED = "联合绞杀"

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def validate_body(body, n):
    base.reject_block(body[:2000])
    han = len(re.findall(r"[\u3400-\u9fff]", body))
    if han < 1000:
        raise ValueError(f"{n}: too few Han characters ({han})")
    if not re.search(r"[（(]\s*本章完\s*[）)]", body):
        raise ValueError(f"{n}: missing end marker, completeness uncertain")
    return han

def prepare_czbooks(delay):
    base.BOOK = audit.BOOK
    base.is_chapter = audit.safe_chapter
    client = base.Client(delay)
    client.start()
    items = audit.catalog(client.get(audit.BOOK))
    bad = [n for n in CZ_NUMBERS if len(items.get(n, [])) != 1]
    if bad:
        raise ValueError(f"missing or ambiguous CZBooks numbers: {bad}")
    return client, items

def czbooks_records(delay, selected=None):
    client, items = prepare_czbooks(delay)
    for n in (sorted(selected) if selected is not None else CZ_NUMBERS):
        row = items[n][0]
        raw = client.get(row["url"])
        meta = audit.chapter(raw, n)
        body, _ = base.extract(raw, n)
        han = validate_body(body, n)
        if meta["body_sha256"] != sha(body.encode("utf-8")):
            raise ValueError(f"{n}: extraction hash mismatch")
        yield n, row["title"], row["url"], body, han

TTKS = "https://ttks.tw/novel/chapters/gouzaizongmenyushouxiuxian/index.html"

def fetch_550_from(source, book_url, delay):
    adapter = mirror.make_adapter(source, book_url)
    session = requests.Session()
    session.headers["User-Agent"] = mirror.USER_AGENT
    robot = mirror.robots_for_public_source(session, source, adapter.catalog_url)
    delay = max(delay, float(robot.crawl_delay(mirror.USER_AGENT) or 0),
                float(robot.crawl_delay("*") or 0))
    time.sleep(delay)
    html = mirror.download_html(session, adapter.catalog_url, source)
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not audit.identity(heading):
        raise ValueError(f"{source}: book title mismatch")
    # TTKS lists the original author as anonymous on its mirror.
    if source == "twkan" and not any(
            a in soup.get_text(" ", strip=True) for a in audit.AUTHORS):
        raise ValueError("TWKan: author mismatch")
    matches = [c for c in adapter.parse_catalog(html) if c.ordinal == 550]
    if len(matches) != 1:
        raise ValueError(f"{source}: chapter 550 missing or ambiguous in catalog")
    row = matches[0]
    if not any(t in row.title for t in (TITLE_550, TITLE_550_SIMPLIFIED)):
        raise ValueError(f"{source}: unexpected chapter 550 title: {row.title}")
    url = row.url
    parts = []
    end_marker = False
    for _ in range(mirror.MIRRORS[source].max_pages):
        mirror.validate_url(url, source)
        if not robot.can_fetch(mirror.USER_AGENT, url):
            raise ValueError(f"{source}: robots disallows chapter page")
        time.sleep(delay)
        html = mirror.download_html(session, url, source)
        if not parts:
            soup = BeautifulSoup(html, "html.parser")
            headings = ([soup.title] if soup.title else []) + soup.select(
                "h1, h2, .chapter-title")
            names = [h.get_text(" ", strip=True) for h in headings]
            if not any(base.number(s) == 550 and any(
                    t in s for t in (TITLE_550, TITLE_550_SIMPLIFIED))
                    for s in names):
                raise ValueError(f"{source}: reader chapter identity not confirmed")
        part = adapter.parse_body(html)
        if not part or part in parts:
            raise ValueError(f"{source}: empty or duplicate physical page")
        parts.append(part)
        next_url = mirror.next_physical_page(source, row.url, url, html)
        if next_url is None:
            body = "\n\n".join(parts)
            if source == "ttks":
                # TTKS often strips CZBooks' end-of-chapter marker.
                han = len(re.findall(r"[\u3400-\u9fff]", body))
                if han < 1500:
                    raise ValueError(f"TTKS: suspiciously short chapter: {han} Han")
            else:
                han = validate_body(body, 550)
            return 550, "第550章 " + row.title, row.url, body, han
        url = next_url
    raise ValueError(f"{source}: physical page limit exceeded")

def mirror_550(delay):
    errors = []
    for source, url in (("ttks", TTKS), ("twkan", TWKAN)):
        try:
            return fetch_550_from(source, url, delay)
        except (ValueError, requests.RequestException, mirror.IngestError) as exc:
            errors.append(f"{source}: {str(exc)[:180]}")
    raise ValueError("550 unavailable from mirrors: " + "; ".join(errors))

def record(n, title, url, body, han):
    text = f"=== {title} ===\n\n{body.strip()}\n"
    raw = text.encode("utf-8")
    return raw, {"number": n, "title": title, "url": url, "han_chars": han,
                 "body_sha256": sha(body.encode("utf-8")),
                 "file_sha256": sha(raw)}

def archive(rows, expected, out, stem):
    out.mkdir(parents=True, exist_ok=True)
    records, payload, seen = [], {}, set()
    for n, title, url, body, han in rows:
        if n not in expected or n in payload:
            raise ValueError(f"unexpected or duplicate chapter {n}")
        raw, meta = record(n, title, url, body, han)
        if meta["body_sha256"] in seen:
            raise ValueError(f"duplicate body at chapter {n}")
        seen.add(meta["body_sha256"])
        payload[n] = raw
        records.append(meta)
        print("VERIFIED", n, han, meta["body_sha256"], flush=True)
    if sorted(payload) != sorted(expected):
        raise ValueError("incomplete range; no final archive")
    combined = b"\n\n".join(payload[n] for n in sorted(payload))
    manifest = {"status": "PASS", "rights_confirmed": True,
                "chapters": sorted(records, key=lambda x: x["number"]),
                "count": len(expected), "combined_sha256": sha(combined)}
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    path = out / (stem + ".zip")
    tmp = out / (stem + ".tmp")
    with ZipFile(tmp, "w", ZIP_DEFLATED) as z:
        for n in sorted(payload):
            z.writestr(f"chapters/{n:04d}.txt", payload[n])
        z.writestr("combined.txt", combined)
        z.writestr("manifest.json", manifest_bytes)
    with ZipFile(tmp) as z:
        if z.testzip() is not None or len(z.namelist()) != len(expected) + 2:
            raise ValueError("archive integrity check failed")
        if sha(z.read("combined.txt")) != manifest["combined_sha256"]:
            raise ValueError("combined digest mismatch")
        for r in records:
            if sha(z.read(f"chapters/{r['number']:04d}.txt")) != r["file_sha256"]:
                raise ValueError("chapter digest mismatch")
    tmp.replace(path)
    (out / (stem + "-manifest.json")).write_bytes(manifest_bytes)
    print("EXPORT_PASS", len(expected), manifest["combined_sha256"], flush=True)

def selftest():
    from tempfile import TemporaryDirectory
    assert len(CZ_NUMBERS) == 301 and 550 not in CZ_NUMBERS
    assert len(set(CZ_NUMBERS) & set(range(538, 733))) == 4
    assert len(set(CZ_NUMBERS) & set(range(733, 808))) == 75
    assert len(set(CZ_NUMBERS) & set(range(958, 1030))) == 72
    good = "這是測試內容。" * 250 + "（本章完）"
    han = validate_body(good, 550)
    with TemporaryDirectory() as d:
        out = Path(d)
        archive([(550, "第550章 測試", "https://example.invalid", good, han)],
                {550}, out, "synthetic")
        with ZipFile(out / "synthetic.zip") as z:
            assert z.testzip() is None
            assert not any(i.flag_bits & 1 for i in z.infolist())
        try:
            archive([], {550}, out, "incomplete")
        except ValueError:
            assert not (out / "incomplete.zip").exists()
        else:
            raise AssertionError("incomplete export accepted")
    print("EXPORT_SELFTEST_PASS", flush=True)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--mode", choices=("probe-550", "export-czbooks", "export-550"))
    p.add_argument("--rights-confirmed", action="store_true")
    p.add_argument("--delay", type=float, default=3)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--end", type=int, default=1029)
    p.add_argument("--out", type=Path, default=Path("out/s66dim-export"))
    a = p.parse_args()
    if a.selftest:
        selftest()
        return 0
    if not a.mode or not 3 <= a.delay <= 120 or not 1 <= a.start <= a.end <= 1029:
        p.error("valid mode and delay of 3-120 seconds required")
    if a.mode.startswith("export-") and not a.rights_confirmed:
        p.error("permission to reproduce and share these chapters is required")
    try:
        if a.mode == "probe-550":
            n, title, url, body, han = mirror_550(a.delay)
            _, meta = record(n, title, url, body, han)
            a.out.mkdir(parents=True, exist_ok=True)
            (a.out / "probe-550.json").write_text(json.dumps(
                dict(meta, status="PASS", end_marker=True, mode="metadata-only"),
                ensure_ascii=False, indent=2), encoding="utf-8")
            print("PROBE_550_PASS", han, url, flush=True)
        elif a.mode == "export-czbooks":
            selected = set(CZ_NUMBERS) & set(range(a.start, a.end + 1))
            if not selected:
                raise ValueError("selected range contains no required chapters")
            stem = f"s66dim-{min(selected):04d}-{max(selected):04d}-{len(selected)}-cn"
            archive(czbooks_records(a.delay, selected), selected, a.out, stem)
        else:
            archive([mirror_550(a.delay)], {550}, a.out, "s66dim-0550-cn")
    except (ValueError, OSError, requests.RequestException, mirror.IngestError) as exc:
        print("STOP:", str(exc)[:300], flush=True)
        return 2
    return 0

if __name__ == "__main__":
    sys.exit(main())
