#!/usr/bin/env python3
"""CZBooks s66dim recovery census. Metadata only, no chapter prose persisted.

Use the existing MED client, including robots, rate limiting, HTTP and
challenge checks. Match printed chapter numbers, not the ordinal in a URL.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qsl, urljoin, urlsplit

import requests
import shoutu_czbooks_local as base

BOOK = "https://czbooks.net/n/s66dim"
TITLES = ("苟在宗門禦獸修仙", "苟在宗門御獸修仙", "苟在宗门御兽修仙")
AUTHORS = ("賣書小情郎", "卖书小情郎")
GAPS = (538, 550, 605, 721, 723)
WANTED = set(GAPS) | set(range(733, 1030))
PROBES = set(GAPS) | {733, 734, 800, 900, 1029}

def safe_chapter(url):
    p = urlsplit(url)
    q = parse_qsl(p.query, keep_blank_values=True)
    return (p.scheme == "https" and p.netloc == "czbooks.net"
            and not p.fragment
            and re.fullmatch(r"/n/s66dim/[A-Za-z0-9_-]+", p.path) is not None
            and (not q or (len(q) == 1 and q[0][0] == "chapterNumber"
                           and q[0][1].isascii() and q[0][1].isdigit())))

def identity(text):
    return any(t in text for t in TITLES)

def catalog(raw):
    soup = base.parse_html(raw)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not identity(title) or not any(a in soup.get_text(" ", strip=True) for a in AUTHORS):
        raise base.Stop("book identity mismatch")
    found = defaultdict(dict)
    for a in soup.select("a[href]"):
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        n = base.number(title)
        url = urljoin(BOOK, a["href"])
        if n is None or n < 1 or not safe_chapter(url):
            continue
        path = urlsplit(url).path
        candidate = {"number": n, "title": title, "url": url}
        if path not in found[n] or len(title) > len(found[n][path]["title"]):
            found[n][path] = candidate
    if not found:
        raise base.Stop("no chapter links")
    return {n: sorted(v.values(), key=lambda row: row["url"])
            for n, v in sorted(found.items())}

def chapter(raw, n):
    soup = base.parse_html(raw)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not identity(title) or base.number(title) != n:
        raise base.Stop("chapter title mismatch")
    body, han = base.extract(raw, n)
    if any(a.get_text(" ", strip=True) in {"下一頁", "下一页", "下頁", "下页"}
           for a in soup.select("a[href]")):
        raise base.Stop("possible split chapter")
    return {"han_chars": han,
            "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "end_marker": bool(re.search(r"[（(]\s*本章完\s*[）)]", body))}

def scan(out, delay):
    if not 3 <= delay <= 120:
        raise ValueError("delay must be between 3 and 120 seconds")
    base.BOOK = BOOK
    base.is_chapter = safe_chapter
    report = {"source": BOOK, "mode": "metadata-only",
              "requested": sorted(WANTED), "expected": len(WANTED),
              "status": "INCOMPLETE", "catalog": [], "probes": [],
              "errors": []}
    try:
        client = base.Client(delay)
        client.start()
        found = catalog(client.get(BOOK))
        report["latest_number"] = max(found)
        report["catalog_unique_numbers"] = len(found)
        report["catalog"] = [r for n in sorted(WANTED & found.keys()) for r in found[n]]
        report["missing"] = sorted(WANTED - found.keys())
        report["ambiguous"] = sorted(n for n in WANTED & found.keys() if len(found[n]) != 1)
        report["catalog_sha256"] = hashlib.sha256(
            json.dumps(report["catalog"], ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
        print("CATALOG", len(WANTED & found.keys()), "/", len(WANTED),
              "LATEST", max(found), "MISSING", report["missing"],
              "AMBIGUOUS", report["ambiguous"], flush=True)
        for n in sorted(PROBES):
            if n not in found or len(found[n]) != 1:
                continue
            row = found[n][0]
            try:
                meta = chapter(client.get(row["url"]), n)
                report["probes"].append(dict(row, status="PASS", **meta))
                print("PROBE", n, "PASS", meta["han_chars"],
                      "END_MARKER", meta["end_marker"], flush=True)
            except (base.Stop, ValueError, requests.RequestException) as exc:
                report["errors"].append({"number": n, "error": str(exc)[:240]})
                print("PROBE_STOP", n, str(exc)[:240], flush=True)
                break
        report["status"] = "CATALOG_VERIFIED"
        if report["missing"] or report["ambiguous"] or report["errors"]:
            report["status"] = "PARTIAL"
    except (base.Stop, ValueError, requests.RequestException) as exc:
        report["errors"].append({"error": str(exc)[:240]})
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        "# CZBooks s66dim recovery census\n\n"
        f"- Status: {report['status']}\n"
        f"- Requested: {len(WANTED)}\n"
        f"- Matched unique target numbers: {len({x['number'] for x in report['catalog']})}\n"
        f"- Missing: {report.get('missing', 'not determined')}\n"
        f"- Ambiguous: {report.get('ambiguous', 'not determined')}\n"
        f"- Successful representative probes: {len(report['probes'])}\n"
        f"- Errors: {report['errors']}\n"
        "- No chapter text written or uploaded. Probes are not complete coverage.\n",
        encoding="utf-8")
    print("CENSUS_RESULT", report["status"], len(report["probes"]), report["errors"], flush=True)
    return 0 if report["status"] in {"CATALOG_VERIFIED", "PARTIAL"} else 2

def selftest():
    assert len(WANTED) == 302
    assert safe_chapter(BOOK + "/abc?chapterNumber=732")
    assert not safe_chapter(BOOK + "/abc?other=1")
    assert not safe_chapter("https://example.com/n/s66dim/abc")
    html = ("<title>" + TITLES[0] + "</title><p>" + AUTHORS[0] + "</p>"
            '<a href="/n/s66dim/a?chapterNumber=720">第721章 測試</a>'
            '<a href="/n/s66dim/b?chapterNumber=730">第733章 測試</a>'
            '<a href="/n/s66dim/b">第733章</a>'
            '<a href="/n/s66dim/c">第733章 異常</a>')
    found = catalog(html.encode())
    assert len(found[721]) == 1 and len(found[733]) == 2
    body = "測試內容。" * 100
    raw = ("<title>" + TITLES[0] + " 第733章</title>"
           '<div id="chaptercontent">' + body + "（本章完）</div>").encode()
    assert chapter(raw, 733)["end_marker"]
    try:
        chapter(raw, 734)
    except base.Stop:
        pass
    else:
        raise AssertionError("wrong chapter accepted")
    print("S66DIM_SELFTEST_PASS")

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--out", type=Path, default=Path("out/s66dim"))
    p.add_argument("--delay", type=float, default=3)
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        sys.exit(scan(a.out, a.delay))
