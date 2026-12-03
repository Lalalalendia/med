#!/usr/bin/env python3
"""Metadata-only chapter verification for IXDZS book 527698, chapters 1-20.

Never writes, uploads, or commits novel prose. Stops on denied robots/access.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

INDEX = "https://ixdzs8.com/read/527698/"
UA = "MedChapterMetadataProbe/1.0 (+https://github.com/Lalalalendia/med)"
PATH = re.compile(r"^/read/527698/p([0-9]+)\.html$")
NUM = re.compile(r"第\s*([0-9]+)\s*章")
BLOCK = ("captcha", "verify you are human", "just a moment",
         "正在验证", "安全驗證", "人機驗證", "access denied")
SELECTORS = ("article", "#content", "#chaptercontent", "#txtcontent",
             ".chapter-content", ".read-content", "#chapter")


def extract_catalog(html, base_url, start, end):
    """Index by *displayed* chapter number, not the URL's pNNN locator.

    IXDZS may use a path number different from the printed chapter ordinal.
    The actual chapter heading is validated again on the chapter page.
    """
    soup = BeautifulSoup(html, "html.parser")
    found = {}
    seen_urls = {}
    for a in soup.select("a[href]"):
        url = urljoin(base_url, a.get("href", ""))
        bits = urlsplit(url)
        if bits.scheme != "https" or bits.netloc.lower() != "ixdzs8.com":
            continue
        match = PATH.fullmatch(bits.path)
        if not match:
            continue
        title = a.get_text(" ", strip=True)
        label = NUM.search(title)
        if not label:
            continue
        chapter = int(label.group(1))
        if not start <= chapter <= end:
            continue
        url_number = int(match.group(1))
        if chapter in found and found[chapter]["url"] != url:
            raise ValueError(f"Multiple URLs for chapter {chapter}: {found[chapter]['url']} and {url}")
        if url in seen_urls and seen_urls[url] != chapter:
            raise ValueError(f"Same URL serves chapters {seen_urls[url]} and {chapter}: {url}")
        seen_urls[url] = chapter
        found[chapter] = {
            "url": url, "catalog_title": title[:200],
            "url_number": url_number, "number_mismatch": chapter != url_number,
        }
    return found


def detect_split_links(html, n, current_url):
    """Identify explicit same-chapter continuation pages, without copying prose."""
    soup = BeautifulSoup(html, "html.parser")
    found = set()
    current = urlsplit(current_url)
    # Continuation is tied to the URL locator, which need not equal the chapter ordinal.
    locator = PATH.fullmatch(current.path)
    if not locator:
        raise ValueError(f"Invalid chapter URL in split-page check: {current_url}")
    pattern = re.compile(r"^/read/527698/p" + re.escape(locator.group(1)) + r"(?:[_-][0-9]+)\.html$")
    for anchor in soup.select("a[href]"):
        url = urljoin(current_url, anchor.get("href", ""))
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc.lower() != "ixdzs8.com":
            continue
        label = anchor.get_text(" ", strip=True).lower()
        explicit = bool(pattern.fullmatch(target.path))
        continuation_query = (
            target.path == current.path
            and target.query != current.query
            and (parse_qs(target.query).get("page") or parse_qs(target.query).get("p"))
            and any(marker in label for marker in ("下一頁", "下页", "下一页", "繼續", "继续"))
        )
        if explicit or continuation_query:
            found.add(url)
    return sorted(found)


def inspect(html, n):
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    heading = soup.select_one("h1")
    if heading:
        title = heading.get_text(" ", strip=True)
    if any(v in title.lower() for v in BLOCK):
        return {"state": "challenge", "page_title": title[:180]}
    m = NUM.search(title)
    if not m or int(m.group(1)) != n:
        return {"state": "title_mismatch", "page_title": title[:180]}
    candidates = [soup.select_one(sel) for sel in SELECTORS]
    candidates = [x for x in candidates if x is not None]
    if not candidates:
        return {"state": "body_selector_missing", "page_title": title[:180]}
    root = max(candidates, key=lambda x: len(x.get_text(" ", strip=True)))
    for node in root.select("script,style,nav,form,iframe,footer,header"):
        node.decompose()
    body = " ".join(root.stripped_strings)
    cjk = len(re.findall(r"[\u3400-\u9fff]", body))
    return {
        "state": "readable" if cjk >= 250 else "short_or_unverified",
        "page_title": title[:180], "cjk_chars": cjk,
        "body_chars": len(body),
        "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
    }



def backfill_missing_prefix(session, rp, catalog, start, end, delay, limit=500):
    """Inspect preceding pNNN pages to recover chapters absent from a truncated catalog.

    Derive the starting URL from a verified index entry. Never infer chapter
    numbers from URL numbers: require each chapter's actual H1 and readable
    body before indexing it. Stops on access challenges or an unresolved gap.
    """
    if not catalog:
        raise ValueError("No numbered chapter links in source index")
    anchor_number = min(n for n in catalog if n >= start)
    anchor = catalog[anchor_number]
    if anchor_number == start:
        return {"anchor": anchor_number, "probed": 0, "added": []}
    locator = anchor["url_number"]
    missing = set(range(start, min(anchor_number, end + 1)))
    added = []
    probed = 0
    for current in range(locator - 1, max(0, locator - limit) - 1, -1):
        if not missing:
            break
        url = f"https://ixdzs8.com/read/527698/p{current}.html"
        if not rp.can_fetch(UA, url):
            raise ValueError(f"robots.txt forbids preceding URL p{current}")
        time.sleep(delay)
        response = session.get(url, timeout=(8, 25))
        if response.status_code in (403, 429, 503):
            raise ValueError(f"Source blocked access at p{current}: {response.status_code}")
        response.raise_for_status()
        final = urlsplit(response.url)
        if (final.scheme != "https" or final.netloc.lower() != "ixdzs8.com"
                or final.path != f"/read/527698/p{current}.html"):
            raise ValueError(f"Unexpected preceding chapter redirect p{current}: {response.url}")
        doc = BeautifulSoup(response.text, "html.parser")
        header = doc.select_one("h1") or doc.title
        title = header.get_text(" ", strip=True) if header else ""
        match = NUM.search(title)
        if not match or any(word in title.lower() for word in BLOCK):
            raise ValueError(f"Unverifiable preceding chapter p{current}: {title[:120]}")
        n = int(match.group(1))
        check = inspect(response.text, n)
        if check["state"] != "readable" or detect_split_links(response.text, n, response.url):
            raise ValueError(f"Incomplete preceding chapter p{current}: {check['state']}")
        probed += 1
        if n in catalog and catalog[n]["url"] != url:
            raise ValueError(f"Two different URLs claim chapter {n}")
        if n in missing:
            catalog[n] = {
                "url": url, "url_number": current, "catalog_title": title[:200],
                "number_mismatch": n != current, "backfilled": True,
            }
            missing.remove(n)
            added.append(n)
        print(f"BACKFILL p{current} => chapter {n} ({check['cjk_chars']} CJK)", flush=True)
        if n < start:
            break
    if missing:
        raise ValueError(f"Cannot verify missing earlier chapters: {sorted(missing)}")
    return {"anchor": anchor_number, "probed": probed, "added": sorted(added)}



def audit(start, end, delay):
    result = {
        "source": INDEX, "range": [start, end],
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "policy": "METADATA ONLY: no original chapter text stored",
        "chapters": [],
    }
    s = requests.Session()
    s.headers["User-Agent"] = UA
    try:
        robots = s.get("https://ixdzs8.com/robots.txt", timeout=(8, 20))
        result["robots_http"] = robots.status_code
        if robots.status_code != 200 or "user-agent:" not in robots.text.lower():
            result["state"] = "robots_unavailable"
            return result
        rp = RobotFileParser()
        rp.parse(robots.text.splitlines())
        if not rp.can_fetch(UA, INDEX):
            result["state"] = "robots_disallow"
            return result
        index = s.get(INDEX, timeout=(8, 25))
        result["index_http"] = index.status_code
        if index.status_code != 200:
            result["state"] = "index_unavailable"
            return result
        catalog = extract_catalog(index.text, index.url, start, 999999)
        result["index_links"] = len(catalog)
        result["backfill"] = backfill_missing_prefix(s, rp, catalog, start, end, delay)
        links = {n: row for n, row in catalog.items() if start <= n <= end}
        result["catalog_links_in_range"] = len(links)
        result["number_mismatches"] = [
            {"chapter": n, "url_number": v["url_number"], "catalog_title": v["catalog_title"]}
            for n, v in sorted(links.items()) if v["number_mismatch"]
        ]
        for n in range(start, end + 1):
            row = {"chapter": n}
            if n not in links:
                row["state"] = "missing_link"
                result["chapters"].append(row)
                continue
            row.update(links[n])
            if not rp.can_fetch(UA, row["url"]):
                row["state"] = "robots_disallow"
                result["chapters"].append(row)
                continue
            time.sleep(delay)
            try:
                response = s.get(row["url"], timeout=(8, 25))
                row["http_status"] = response.status_code
                if response.status_code in (403, 429, 503):
                    row["state"] = "access_denied"
                    result["chapters"].append(row)
                    result["state"] = "blocked_stop"
                    break
                if response.status_code != 200:
                    row["state"] = "http_error"
                else:
                    final = urlsplit(response.url)
                    if (final.scheme != "https" or final.netloc.lower() != "ixdzs8.com"
                            or not PATH.fullmatch(final.path)
                            or final.path != urlsplit(row["url"]).path):
                        row["state"] = "unexpected_redirect"
                        row["final_url"] = response.url
                    else:
                        row.update(inspect(response.text, n))
                        row["possible_split_pages"] = detect_split_links(response.text, n, response.url)
                        if row["possible_split_pages"]:
                            row["state"] = "continuation_page_unverified"
            except requests.RequestException as error:
                row["state"] = "network_error"
                row["error_type"] = type(error).__name__
            result["chapters"].append(row)
            print(f"{n}: {row['state']} ({row.get('cjk_chars', 0)} CJK)", flush=True)
        result.setdefault("state", "audit_complete")
    except (requests.RequestException, ValueError) as error:
        result["state"] = "error"
        result["error_type"] = type(error).__name__
        result["error"] = str(error)[:200]
    return result


def save(result, out):
    out.mkdir(parents=True, exist_ok=True)
    expected = set(range(result["range"][0], result["range"][1] + 1))
    good = [row for row in result["chapters"] if row["state"] == "readable"]
    unique = {row["body_sha256"] for row in good}
    present = {row["chapter"] for row in good}
    split = sorted(row["chapter"] for row in result["chapters"]
                   if row.get("possible_split_pages"))
    short = sorted(row["chapter"] for row in good if row.get("cjk_chars", 0) < 1100)
    result["totals"] = {
        "requested": len(expected), "readable": len(good),
        "unverified": sorted(expected - present),
        "unique_body_hashes": len(unique),
        "possible_split_chapters": split,
        "short_chapters_review": short,
        "all_verified": present == expected and len(unique) == len(expected) and not split
    }
    (out / "manifest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    t = result["totals"]
    (out / "summary.md").write_text(
        "# IXDZS book 527698: chapter-range probe (metadata only)\n\n"
        f"- Result: {result['state']}\n"
        f"- Chapter URLs found: {result.get('catalog_links_in_range', 0)}\n"
        f"- Verified readable chapter pages: {t['readable']}/{t['requested']}\n"
        f"- Unverified ordinals: {t['unverified']}\n"
        f"- Unique text fingerprints: {t['unique_body_hashes']}\n"
        f"- Possible same-chapter continuation pages: {t['possible_split_chapters']}\n"
        f"- Short chapters requiring manual completeness review: {t['short_chapters_review']}\n\n"
        "Readable pages do not prove that chapters are complete; compare against "
        "another permitted reference before claiming full RAW completeness.\n\n"
        "No novel chapter prose was downloaded to artifacts or committed to git.\n",
        encoding="utf-8")
    return t["all_verified"]


def selftest():
    html = '<a href="/read/527698/p660.html">第660章 伊塔努：天賜良機</a>'
    got = extract_catalog(html, INDEX, 660, 660)
    assert got[660]["url"] == "https://ixdzs8.com/read/527698/p660.html"
    shifted = extract_catalog('<a href="/read/527698/p667.html">第660章 Test</a>', INDEX, 660, 660)
    assert shifted[660]["url_number"] == 667 and shifted[660]["number_mismatch"]
    try:
        extract_catalog('<a href="/read/527698/p667.html">第660章</a>'
                        '<a href="/read/527698/p668.html">第660章</a>', INDEX, 660, 660)
    except ValueError:
        pass
    else:
        raise AssertionError("Duplicate chapter number was not rejected")
    sample = "這是一段測試中文。" * 50
    assert inspect("<h1>第660章 標題</h1><article>" + sample + "</article>", 660)["state"] == "readable"
    assert inspect("<h1>第187章 標題</h1><article>" + sample + "</article>", 660)["state"] == "title_mismatch"
    single = '<a href="/read/527698/p187.html">下一章</a>'
    assert not detect_split_links(single, 660, "https://ixdzs8.com/read/527698/p660.html")
    multi = '<a href="/read/527698/p660_2.html">下一頁</a>'
    assert detect_split_links(multi, 660, "https://ixdzs8.com/read/527698/p660.html")
    assert detect_split_links('<a href="?page=2">下一頁</a>', 660,
                              "https://ixdzs8.com/read/527698/p660.html")
    print("SELFTEST_PASS")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--end", type=int, default=20)
    p.add_argument("--delay", type=float, default=2.0)
    p.add_argument("--out", type=Path, default=Path("out/ixdzs-527698"))
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()
    if args.selftest:
        selftest()
        sys.exit(0)
    if args.start < 1 or args.end < args.start or args.end - args.start >= 50 or args.delay < 2:
        p.error("Invalid range or delay")
    report = audit(args.start, args.end, args.delay)
    ok = save(report, args.out)
    print(json.dumps(report["totals"], ensure_ascii=False), flush=True)
    sys.exit(0 if ok else 2)
