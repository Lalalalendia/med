#!/usr/bin/env python3
"""Operator-attested export from accessible public chapter pages.

No authentication, challenge solving, hidden text recovery, or rate limit bypass.
Raw content stays on the runner; the workflow publishes only an encrypted artifact.
The 21ba catalog is metadata only because its sampled body contains unrelated prose.
The gzjkoa catalog is metadata only; the site has displayed a review restriction.
TTKS is provisional: textual corruption and completeness need independent review.
"""
import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile, ZIP_DEFLATED

from bs4 import BeautifulSoup
from chapter_coverage_census import PoliteClient

START, END = 399, 499
TTKS = "https://ttks.tw/novel/chapters/wocaishitudimendesuishenlaoyeye/index.html"
BA = "https://21ba.com/book/4714/"
GZ = "https://www.gzjkoa.com/shu/us.html"
INDEXES = (
    ("ttks", TTKS, r"/novel/chapters/wocaishitudimendesuishenlaoyeye/(?!index\.html$)[A-Za-z0-9_-]+\.html"),
    ("21ba", BA, r"/read/4714/\d+\.html"),
    ("gzjkoa", GZ, r"/shu/us/\d+\.html"),
)
TITLE = re.compile(r"^第\s*([0-9零〇一二三四五六七八九十百千两兩]+)\s*章")
CJK = re.compile(r"[\u3400-\u9fff]")
SELECTORS = (
    "#chaptercontent", "#chapter-content", "#chapterContent", "#TextContent",
    "#txt", "#content", ".chapter-content", ".read-content", ".novel-content",
    ".article-content", "article", ".content",
)
BLOCK = ("页面内容正在审核中", "当前页面暂不予展示", "頁面內容正在審核中",
         "當前頁面暫不予展示", "付费阅读", "付費閱讀", "购买本章", "購買本章",
         "本章未完", "本章尚未完", "下一页继续", "下一頁繼續")
PAGINATED = re.compile(r"(?:\(|（)\s*(\d+)\s*/\s*(\d+)\s*(?:\)|）)")


def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def guarded_html(html):
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)
    if any(marker in text for marker in BLOCK):
        raise ValueError("Access restriction or incomplete-page marker")
    return soup


def catalog(name, html, index, path_pattern):
    soup = guarded_html(html)
    rows = []
    seen = set()
    started = False
    for a in soup.select("a[href]"):
        title = a.get_text(" ", strip=True)
        url = urljoin(index, a["href"]).split("#", 1)[0]
        u = urlsplit(url)
        if u.scheme != "https" or u.netloc != urlsplit(index).netloc:
            continue
        if not re.fullmatch(path_pattern, u.path) or u.query:
            continue
        # The newest-chapters teaser precedes the chronological index.
        if not started:
            if "我成老" not in title or not re.match(r"^第(?:一|1)章", title):
                continue
            started = True
        if url in seen:
            continue
        seen.add(url)
        if not TITLE.match(title) and not title.startswith(("番外", "外傳", "外传")):
            continue
        rows.append({"title": title, "url": url})
    if not started:
        raise ValueError("Chronological catalog start not found")
    if name == "ttks":
        result = {}
        for r in rows:
            m = TITLE.match(r["title"])
            if m and m.group(1).isascii() and m.group(1).isdigit():
                n = int(m.group(1))
                if START <= n <= END:
                    if n in result:
                        raise ValueError(f"Duplicate normalized TTKS chapter {n}")
                    result[n] = r
        if START not in result or "彳亍" not in result[START]["title"]:
            raise ValueError("Chapter 399 title anchor mismatch")
        if sorted(result) != list(range(START, max(result) + 1)):
            raise ValueError("Noncontiguous TTKS catalog")
        return result
    anchors = [i for i, r in enumerate(rows)
               if "彳亍" in r["title"] and i > 0 and
               ("略懂皮毛" in rows[i-1]["title"])]
    if len(anchors) != 1:
        raise ValueError("Ambiguous continuation anchor")
    tail = rows[anchors[0]:]
    # One story ordinal per actual record, including repeated printed numbers.
    if len(tail) not in (100, 101):
        raise ValueError(f"Unexpected continuation record count: {len(tail)}")
    if not any("世界苏醒" in r["title"] or "世界甦醒" in r["title"] for r in tail):
        raise ValueError("Final story anchor missing")
    return {START + i: row for i, row in enumerate(tail)}


def extract(html, ordinal, expected_title):
    soup = guarded_html(html)
    heading = soup.select_one("h1") or soup.title
    if not heading:
        raise ValueError("Missing chapter heading")
    heading = heading.get_text(" ", strip=True)
    m = TITLE.match(heading)
    if not m or m.group(1) != str(ordinal):
        raise ValueError("Heading ordinal mismatch")
    if compact(expected_title) not in compact(heading) and compact(heading) not in compact(expected_title):
        raise ValueError("Heading title mismatch")
    p = PAGINATED.search(heading)
    if p and p.group(2) != "1":
        raise ValueError("Chapter divided over multiple pages")
    for a in soup.select("a[href]"):
        if re.search(r"下一[页頁]|下[页頁]", a.get_text(" ", strip=True)):
            raise ValueError("Possible chapter pagination")
    candidates = []
    for sel in SELECTORS:
        for node in soup.select(sel):
            # Do not recover hidden or script-protected text.
            for bad in node.select("script,style,nav,footer,header,aside,form,iframe,button,[hidden],[aria-hidden=true]"):
                bad.decompose()
            for bad in list(node.select("[style]")):
                if bad.parent is not None and re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", bad.get("style", ""), re.I):
                    bad.decompose()
            for br in node.find_all("br"):
                br.replace_with("\n")
            for paragraph in node.find_all("p"):
                paragraph.insert_before("\n")
                paragraph.insert_after("\n")
            lines = []
            for line in node.get_text("", strip=False).splitlines():
                line = line.strip()
                if not line or compact(line) == compact(expected_title):
                    continue
                if ("解書荒" in line and "天天看" in line) or line in ("上一章", "下一章", "目錄", "返回目錄"):
                    continue
                lines.append(line)
            body = "\n\n".join(lines)
            count = len(CJK.findall(body))
            if count >= 800:
                candidates.append((count, body, sel))
        # Prefer specific known body containers over broad wrappers.
        if candidates:
            break
    if not candidates:
        raise ValueError("No substantial visible chapter body")
    count, body, selector = max(candidates, key=lambda x:x[0])
    if len(body) > 40000:
        raise ValueError("Unexpectedly large body")
    if re.search(r"(?:上一章|下一章|返回目錄).*(?:上一章|下一章|返回目錄)", body):
        raise ValueError("Navigation mixed into body")
    return body, count, selector


def selftest():
    h = '<a href="460.html">第450章 last</a><a href="1.html">第一章 我成老爺爺了？</a><a href="409.html">第399章 彳亍</a><a href="410.html">第400章 test</a>'
    rows = catalog("ttks", h, TTKS, INDEXES[0][2])
    assert sorted(rows) == [399, 400]
    assert rows[399]["url"].endswith("/409.html")
    assert digest("甲") != digest("乙")
    body, count, _ = extract('<h1>第399章 彳亍</h1><article><p>' + '測試內容'*300 + '</p><p hidden>不應輸出</p></article>', 399, "第399章 彳亍")
    assert count == 1200 and "不應輸出" not in body
    for invalid in ("<h1>第398章 彳亍</h1>", "<h1>第399章 彳亍</h1><p>短</p>", "<h1>第399章 彳亍</h1><p>当前页面暂不予展示</p>"):
        try:
            extract(invalid, 399, "第399章 彳亍")
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid fixture accepted")
    print("SELFTEST_PASS")


def run(out, rights):
    if not rights:
        raise SystemExit("Operator reproduction-rights attestation required")
    out.mkdir(parents=True, exist_ok=True)
    raw = out / "private"
    raw.mkdir(exist_ok=True)
    report = {"book": "我才是徒弟们的随身老爷爷？", "expected": END - START + 1,
              "rights_attested_by_operator": True, "sources": {}, "chapters": []}
    client = PoliteClient(2.5)
    catalogs = {}
    for name, url, pattern in INDEXES:
        try:
            rows = catalog(name, client.get(url), url, pattern)
            catalogs[name] = rows
            report["sources"][name] = {"status": "catalog_only", "count": len(rows),
                                       "first": min(rows), "last": max(rows)}
        except Exception as exc:
            report["sources"][name] = {"status": "blocked_or_unverified", "error": str(exc)[:240]}
        print(name, report["sources"][name], flush=True)
    hashes = set()
    good = []
    stop = False
    ttks = catalogs.get("ttks", {})
    for n in range(START, END + 1):
        row = {"ordinal": n, "status": "missing_or_unverified", "catalogs": {
            name: rows[n] for name, rows in catalogs.items() if n in rows
        }}
        if n in ttks and not stop:
            try:
                meta = ttks[n]
                html = client.get(meta["url"])
                body, count, selector = extract(html, n, meta["title"])
                sha = digest(body)
                if sha in hashes:
                    raise ValueError("Exact duplicate body")
                hashes.add(sha)
                payload = meta["title"] + "\n\n" + body + "\n"
                (raw / f"{n:04d}.txt").write_text(payload, encoding="utf-8")
                good.append((n, payload))
                row.update(status="provisional_body", source="ttks", cjk_chars=count,
                           sha256=sha, selector=selector)
            except Exception as exc:
                row.update(status="rejected", error=str(exc)[:240])
                # Network/access refusals stop the source instead of retrying.
                if isinstance(exc, (RuntimeError, FileNotFoundError)) or "restriction" in str(exc):
                    stop = True
        report["chapters"].append(row)
        print(n, row["status"], row.get("cjk_chars", ""), flush=True)
    report["collected_provisional"] = len(good)
    report["verified_complete"] = False
    report["missing_or_unverified"] = [r["ordinal"] for r in report["chapters"] if r["status"] != "provisional_body"]
    report["notes"] = ["TTKS may contain textual corruption; no independent body comparison performed.",
                       "21ba sample contains unrelated prose; not used for export.",
                       "gzjkoa has displayed a review restriction; no chapter export attempted."]
    data = json.dumps(report, ensure_ascii=False, indent=2)
    (out / "manifest.json").write_text(data + "\n", encoding="utf-8")
    if good:
        archive = raw / "chapters-399-499-provisional.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as z:
            for n, body in good:
                z.writestr(f"chapters/{n:04d}.txt", body)
            z.writestr("combined.txt", "\n\n".join(body for _, body in good))
            z.writestr("manifest.json", data)
        with ZipFile(archive) as z:
            assert z.testzip() is None
        print("PROVISIONAL_ZIP", len(good), hashlib.sha256(archive.read_bytes()).hexdigest(), flush=True)
    print("PROVISIONAL", len(good), "OF", END-START+1, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--rights-confirmed", action="store_true")
    p.add_argument("--out", type=Path, default=Path("out/disciple-grandpa"))
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        run(a.out, a.rights_confirmed)
