#!/usr/bin/env python3
"""Verify the CZBooks catalogue and requested 140–233 range.
Reuse the proven CZBooks parser and HTTP/robots policy. No prose is persisted.
"""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit
import re
import sys
import requests
from bs4 import BeautifulSoup
import czbooks_uk0ff as base

BOOK = "https://czbooks.net/n/s6177c"
TITLE = "注意，這不是遊戲"
TITLE_ALT = "注意，这不是游戏"
AUTHOR = "一夕成道耶"
FIRST, LAST = 140, 233
COUNT = LAST - FIRST + 1

def safe_chapter(url):
    u = urlsplit(url)
    if (u.scheme != "https" or u.netloc != "czbooks.net" or u.fragment
            or not re.fullmatch(r"/n/s6177c/[A-Za-z0-9_-]+", u.path)):
        return False
    q = parse_qsl(u.query, keep_blank_values=True)
    return not q or (len(q) == 1 and q[0][0] == "chapterNumber"
                     and re.fullmatch(r"[0-9]+", q[0][1]) is not None)

def identity(text):
    return TITLE in text or TITLE_ALT in text

def catalogue(html):
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not identity(heading) or AUTHOR not in soup.get_text(" ", strip=True):
        raise ValueError("book title or author mismatch")
    found = {}
    seen = set()
    for a in soup.select("a[href]"):
        title = a.get_text(" ", strip=True)
        n = base.number_from(title)
        if n is None or not FIRST <= n <= LAST:
            continue
        url = urljoin(BOOK, a["href"])
        if not safe_chapter(url):
            continue
        u = urlsplit(url)
        q = dict(parse_qsl(u.query))
        if q and int(q["chapterNumber"]) != n - 1:
            raise ValueError(f"chapter query mismatch: {n}")
        if n in found and found[n]["url"] != url:
            raise ValueError(f"duplicate chapter number: {n}")
        if url in seen and n not in found:
            raise ValueError("URL mapped to multiple ordinals")
        found[n] = {"number": n, "url": url}
        seen.add(url)
    missing = sorted(set(range(FIRST, LAST + 1)) - found.keys())
    if missing:
        raise ValueError(f"catalogue missing target ordinals: {missing}")
    return [found[n] for n in range(FIRST, LAST + 1)]

def chapter(html, n):
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not identity(title) or base.number_from(title) != n:
        raise ValueError(f"wrong chapter identity or number: {n}")
    body, han = base.extract(html, title, n)
    # A complete chapter should not point to a second page of the same chapter.
    for a in soup.select("a[href]"):
        label = a.get_text(" ", strip=True)
        if label in ("下一頁", "下一页", "下頁", "下页"):
            raise ValueError(f"possible split chapter: {n}")
    return {"number": n, "han_chars": han,
            "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "end_marker": bool(re.search(r"[（(]本章完[）)]", body))}

def scan(out, delay):
    if delay < 2:
        raise ValueError("delay below 2 seconds")
    base.BOOK = BOOK
    base.safe_chapter = safe_chapter
    report = {"source": BOOK, "range": [FIRST, LAST], "expected": COUNT,
              "status": "INCOMPLETE", "chapters": [], "errors": []}
    try:
        s = requests.Session()
        s.headers["User-Agent"] = base.UA
        rp = base.policy(s)
        rows = catalogue(base.load(s, rp, BOOK, delay))
        report["catalogue_count"] = len(rows)
        report["catalogue_sha256"] = hashlib.sha256(
            json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()
        for row in rows:
            try:
                meta = chapter(base.load(s, rp, row["url"], delay), row["number"])
                report["chapters"].append(dict(row, **meta))
                print("PASS", row["number"], meta["han_chars"], flush=True)
            except (ValueError, requests.RequestException) as e:
                report["errors"].append({"number": row["number"], "error": str(e)[:200]})
                print("STOP", row["number"], str(e)[:200], flush=True)
                break
        good = report["chapters"]
        if ([x["number"] for x in good] == list(range(FIRST, LAST + 1))
                and len({x["body_sha256"] for x in good}) == COUNT):
            report["status"] = "PASS"
    except (ValueError, requests.RequestException) as e:
        report["errors"].append({"error": str(e)[:200]})
    report["verified"] = len(report["chapters"])
    report["unverified"] = sorted(set(range(FIRST, LAST + 1)) -
                                 {x["number"] for x in report["chapters"]})
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        f"# CZBooks s6177c: {report['status']}\n\n"
        f"- Verified: {report['verified']}/{COUNT}\n"
        f"- Unverified: {report['unverified']}\n"
        f"- Errors: {report['errors']}\n"
        "- Metadata only; no chapter prose stored.\n", encoding="utf-8")
    print("CENSUS_RESULT", report["status"], report["verified"], "/", COUNT, report["errors"], flush=True)
    return 0 if report["status"] == "PASS" else 2

def selftest():
    links = "".join(f'<a href="/n/s6177c/token{n}?chapterNumber={n-1}">第{n}章</a>'
                    for n in range(FIRST, LAST + 1))
    html = f"<title>{TITLE}</title><div>{AUTHOR}</div>" + links
    assert len(catalogue(html)) == COUNT
    try:
        catalogue(html.replace("chapterNumber=139", "chapterNumber=140"))
    except ValueError:
        pass
    else:
        raise AssertionError("wrong ordinal query accepted")
    assert safe_chapter(BOOK + "/s66ap62i?chapterNumber=139")
    assert not safe_chapter(BOOK + "/token?chapterNumber=139&extra=1")
    assert not safe_chapter("https://example.com/n/s6177c/token")
    synthetic = "這是測試內容。" * 100
    page = f"<title>{TITLE} 第140章</title><article>{synthetic}（本章完）</article>"
    assert chapter(page, 140)["end_marker"]
    for invalid in (page.replace("第140章", "第141章"), page.replace(synthetic, "短")):
        try:
            chapter(invalid, 140)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid chapter accepted")
    print("S6177C_SELFTEST_PASS", flush=True)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--delay", type=float, default=2)
    p.add_argument("--out", type=Path, default=Path("out/s6177c"))
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        sys.exit(scan(a.out, a.delay))
