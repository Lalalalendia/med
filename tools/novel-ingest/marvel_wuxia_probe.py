#!/usr/bin/env python3
"""Marvel Wuxia source audit. Persist metadata, never chapter prose."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, parse_qsl

from bs4 import BeautifulSoup
from chapter_coverage_census import PoliteClient
from czbooks_uk0ff import number_from

EXPECTED = 1554
SOURCES = {
    "ixdzs": ("https://ixdzs8.com/read/131016/", r"/read/131016/p[0-9]+\.html"),
    "czbooks": ("https://czbooks.net/n/u2m1d", r"/n/u2m1d/[A-Za-z0-9_-]+"),
}
TITLES = ("电影世界里的侠客", "電影世界裡的俠客", "漫威里的侠客", "漫威裡的俠客")
AUTHORS = ("炎定终生", "炎定終生")
SELECTORS = ("#chaptercontent", "#chapter-content", "#txtcontent", "#txt", ".chapter-content",
             ".read-content", ".novel-content", "#content", "article")
NEXT = {"下一頁", "下一页", "下頁", "下页", "继续阅读", "繼續閱讀"}
SAMPLE = (1, 2, 3, 10, 50, 100, 250, 500, 750, 1000, 1250, 1500, 1554)


def ordinal(title):
    try:
        return number_from(title)
    except ValueError:
        return None


def safe_url(source, url):
    base, pattern = SOURCES[source]
    bits = urlsplit(url)
    if bits.scheme != "https" or bits.netloc != urlsplit(base).netloc or bits.fragment:
        return False
    if not re.fullmatch(pattern, bits.path):
        return False
    query = parse_qsl(bits.query, keep_blank_values=True)
    return not query or (source == "czbooks" and len(query) == 1
                         and query[0][0] == "chapterNumber" and query[0][1].isdigit())


def catalogue(source, html):
    base = SOURCES[source][0]
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not any(t in title for t in TITLES) or not any(a in soup.get_text(" ", strip=True) for a in AUTHORS):
        raise ValueError("book title or author mismatch")
    found = {}
    for link in soup.select("a[href]"):
        url = urljoin(base, link["href"]).split("#", 1)[0]
        if not safe_url(source, url):
            continue
        label = link.get_text(" ", strip=True)
        n = ordinal(label)
        if url not in found or (found[url]["number"] is None and n is not None):
            found[url] = {"url": url, "number": n, "title": label[:200]}
    if not found:
        raise ValueError("no catalog chapter links")
    return list(found.values())


def page(source, html, url, expected=None):
    if not safe_url(source, url):
        raise ValueError("unsafe chapter URL")
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one("h1") or soup.title
    title = heading.get_text(" ", strip=True) if heading else ""
    n = ordinal(title)
    if expected is not None and n != expected:
        raise ValueError("chapter heading mismatch")
    if n is None or not 1 <= n <= EXPECTED:
        return {"number": n, "title": title[:200], "status": "unclassified"}
    for a in soup.select("a[href]"):
        label = a.get_text(" ", strip=True)
        target = urlsplit(urljoin(url, a["href"]))
        if label in NEXT or (target.path.startswith(urlsplit(url).path.removesuffix(".html") + "_")
                             and target.netloc == urlsplit(url).netloc):
            raise ValueError("possible split chapter")
    for selector in SELECTORS:
        root = soup.select_one(selector)
        if root is None:
            continue
        for bad in root.select("script,style,noscript,nav,footer,header,aside,form,iframe,.ad,.ads,.pagination,.chapter-nav"):
            bad.decompose()
        body = "\n".join(root.stripped_strings)
        han = len(re.findall(r"[\u3400-\u9fff]", body))
        if han < 250:
            continue
        return {"number": n, "title": title[:200], "status": "readable",
                "han_chars": han, "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                "selector": selector, "end_marker": bool(re.search(r"[（(]本章完[）)]", body))}
    raise ValueError("chapter body missing or short")


def summary(rows):
    readable = [r for r in rows if r.get("status") == "readable"]
    counts = Counter(r["number"] for r in readable)
    hashes = Counter(r["body_sha256"] for r in readable)
    return {"readable": len(readable), "distinct_numbers": len(counts),
            "missing_numbers": sorted(set(range(1, EXPECTED + 1)) - counts.keys()),
            "duplicate_numbers": {n: c for n, c in counts.items() if c > 1},
            "duplicate_body_hashes": sum(c - 1 for c in hashes.values()),
            "unclassified_pages": [r["url"] for r in rows if r.get("status") == "unclassified"]}


def audit(source, delay, full=False):
    base = SOURCES[source][0]
    report = {"source": source, "index": base, "mode": "full" if full else "pilot",
              "status": "incomplete", "catalog": [], "pages": [], "errors": []}
    try:
        client = PoliteClient(delay)
        rows = catalogue(source, client.get(base))
        report["catalog"] = rows
        numbers = Counter(r["number"] for r in rows if r["number"] is not None)
        report["catalog_missing_numbers"] = sorted(set(range(1, EXPECTED + 1)) - numbers.keys())
        report["catalog_duplicate_numbers"] = {n: c for n, c in numbers.items() if c > 1}
        if full and source == "ixdzs":
            first = [r for r in rows if r["number"] == 1]
            last = [r for r in rows if r["number"] == EXPECTED]
            if len(first) != 1 or len(last) != 1:
                raise ValueError("ambiguous physical endpoints")
            lo, hi = [int(re.search(r"/p(\d+)\.html", r[0]["url"]).group(1)) for r in (first, last)]
            if not (1 <= lo <= hi <= 2000 and hi - lo + 1 >= EXPECTED):
                raise ValueError("unexpected physical range")
            known = {r["url"]: r["number"] for r in rows}
            targets = [{"url": base + f"p{i}.html", "number": known.get(base + f"p{i}.html")}
                       for i in range(lo, hi + 1)]
        elif full:
            targets = [r for r in rows if r["number"] is not None]
        else:
            targets = [r for r in rows if r["number"] in SAMPLE]
            if source == "ixdzs":
                # Partial catalog: sample the published intermediate anchor links too.
                numbered = [r for r in rows if r["number"] is not None]
                ordered = sorted(numbered, key=lambda r: r["number"])
                if ordered:
                    targets += [ordered[round(i * (len(ordered) - 1) / 8)] for i in range(9)]
            targets = list({r["url"]: r for r in targets}.values())
        if not targets:
            raise ValueError("empty target set")
        for r in targets:
            meta = page(source, client.get(r["url"]), r["url"], r["number"])
            report["pages"].append(dict(meta, url=r["url"]))
            print(source, meta["number"], meta["status"], meta.get("han_chars", 0), flush=True)
        totals = summary(report["pages"])
        report["status"] = ("review_required" if full and (totals["missing_numbers"]
                            or totals["duplicate_numbers"] or totals["duplicate_body_hashes"]
                            or totals["unclassified_pages"]) else "pass")
        if not full and (not {1, EXPECTED}.issubset({r["number"] for r in report["pages"] if r["status"] == "readable"})
                         or totals["duplicate_body_hashes"]):
            report["status"] = "review_required"
    except Exception as exc:
        report["errors"].append({"type": type(exc).__name__, "message": str(exc)[:300]})
    report["totals"] = summary(report["pages"])
    return report


def selftest():
    fixture = '<title>电影世界里的侠客</title><p>炎定终生</p><a href="/read/131016/p2.html">第一章</a>'
    assert catalogue("ixdzs", fixture)[0]["number"] == 1
    assert ordinal("第一千五百五十四章") == EXPECTED
    assert safe_url("ixdzs", SOURCES["ixdzs"][0] + "p2.html")
    assert not safe_url("ixdzs", "https://example.com/read/131016/p2.html")
    assert not safe_url("ixdzs", SOURCES["ixdzs"][0] + "p2.html?foo=bar")
    synthetic = "這是一段測試文本。" * 100
    html = "<h1>第一章</h1><article>" + synthetic + "</article>"
    assert page("ixdzs", html, SOURCES["ixdzs"][0] + "p2.html", 1)["status"] == "readable"
    for bad in (html.replace("第一章", "第二章"), html + '<a href="p2_2.html">下一页</a>'):
        try:
            page("ixdzs", bad, SOURCES["ixdzs"][0] + "p2.html", 1)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid page accepted")
    print("MARVEL_WUXIA_SELFTEST_PASS")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--full", action="store_true")
    p.add_argument("--source", choices=(*SOURCES, "both"), default="both")
    p.add_argument("--delay", type=float, default=2)
    p.add_argument("--out", type=Path, default=Path("out/marvel-wuxia"))
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        if a.delay < 2:
            p.error("minimum delay 2 seconds")
        reports = [audit(s, a.delay, a.full) for s in (SOURCES if a.source == "both" else (a.source,))]
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "manifest.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = ["# Marvel Wuxia source metadata", "", "| Source | Catalog links | Readable pages | Status |",
                 "|---|---:|---:|---|"]
        for report in reports:
            lines.append(f"| {report['source']} | {len(report['catalog'])} | {report['totals']['readable']} | {report['status']} |")
        for report in reports:
            lines.append(f"\n{report['source']} errors: {report['errors']}")
        (a.out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        raise SystemExit(0 if any(r["status"] == "pass" for r in reports) else 2)
