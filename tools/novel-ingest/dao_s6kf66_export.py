#!/usr/bin/env python3
"""Title-specific authorized RAW recovery. No novel prose is committed or logged."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

import requests
from bs4 import BeautifulSoup
import dao_s6kf66_census as base

CATALOGUE_SHA = "2c1cd16b99da754d3ee1ca902d6297af968976c81193bcdf82c75aa014d595d3"
PILOT_SHA = {
    1: "c246e19bdb747cfa8926a0a69ce743d7a7ac804ab51c6ce7ddb9bfaaf98ac602",
    198: "3754d780ef19d74a8fb6475d58f4ddd44c8b1d0e4b533548595f13a455f8ed5e",
    199: "40b6adbf01a3a363b5ec311f30c1b0e6d184706ff33295a3051d120acd4bffc8",
    341: "a8cdd0caa33655ae6cb143cf99f2465ea6c6a07cfb54c1f7b1a4a5c1bfb086de",
    390: "8d8b8e1bf8d23929b1c4bdc643a6e576269d11889527af0fa3918ce0f1dd0f15",
    417: "c273fb9dedda03882922e7a688a62c766ac8d2e9b53ff15c769b31f49e29bad5",
    510: "1e57ba786964f782ffbbc76c6a9426c70da6a3dc54b6902f5c6115e570b7e2bb",
}
INTERNAL_URL = "https://21ba.com/read/9135/4880024.html"
GROUPS = {"gaps": sorted(base.GAPS), "initial": list(range(1, 199)),
          "initial-resume": list(range(128, 199)), "internal": ["611-612"]}
READERS = ("#content", "#chaptercontent", ".chapter-content", ".read-content",
           ".content", "article", "main")
TRASH = ("script,style,noscript,iframe,form,nav,footer,header,aside,button,"
         ".ad,.ads,.advertisement,.pagination,.chapter-nav,.book-nav")
END = re.compile(r"[（(]本章完[）)]")
SPLIT = ("下一頁", "下一页", "下頁", "下页")
PAIR = re.compile(r"(?<!\d)611\s*(?:[章节節]\s*)?[、，,及与和\-—～至]\s*612(?!\d)")

def digest(data):
    return hashlib.sha256(data).hexdigest()

def extract_body(html, selectors=READERS, prefer_specific=False):
    soup = BeautifulSoup(html, "html.parser")
    roots = [soup.select_one(x) for x in selectors]
    roots = [x for x in roots if x is not None]
    if not roots:
        raise ValueError("no chapter body candidate")
    root = roots[0] if prefer_specific else max(roots, key=lambda x: len(x.get_text(" ", strip=True)))
    selector_hint = root.get("id") or " ".join(root.get("class", [])) or root.name
    for bad in root.select(TRASH):
        bad.decompose()
    body = "\n".join(base.norm(x) for x in root.get_text("\n", strip=True).splitlines() if base.norm(x))
    han = len(re.findall(r"[\u3400-\u9fff]", body))
    if han < 250 or any(c in body[:1000].lower() for c in base.CHALLENGES):
        raise ValueError("short body or access challenge")
    return soup, body, han, selector_hint

def external(html, row):
    check = base.readability(html, row)
    _, body, han, selector = extract_body(html)
    if digest(body.encode("utf-8")) != check["body_sha256"] or han != check["han_chars_candidate"]:
        raise ValueError("export extraction differs from audited extraction")
    n = row["number"]
    if n in PILOT_SHA and check["body_sha256"] != PILOT_SHA[n]:
        raise ValueError("pilot body changed since run 48297588361")
    if check["split_page_link"]:
        raise ValueError("possible split chapter; export stopped")
    if not check["explicit_end_marker"]:
        # Save readable material for manual review; never claim it was verified complete.
        quality = "REVIEW_NO_END_MARKER"
    else:
        quality = "END_MARKER_PRESENT"
    return body, {"number": n, "title": row["title"], "url": row["url"],
                  "han_chars": han, "body_sha256": check["body_sha256"],
                  "selector": selector, "quality": quality,
                  "explicit_end_markers": len(END.findall(body))}

def internal_page_number(url):
    u = base.urlsplit(url)
    if (u.scheme, u.netloc) != ("https", "21ba.com") or u.username or u.password or u.fragment:
        return None
    m = re.fullmatch(r"/read/9135/4880024(?:_(\d+))?\.html", u.path)
    if not m:
        return None
    q = base.parse_qsl(u.query, keep_blank_values=True)
    if q:
        if m.group(1) or len(q) != 1 or q[0][0] not in ("page", "p") or not q[0][1].isdigit():
            return None
        n = int(q[0][1])
    else:
        n = int(m.group(1) or 1)
    return n if 1 <= n <= 16 else None

def load_internal_page(session, rp, url):
    if (internal_page_number(url) or 0) <= 1 or not rp.can_fetch(base.UA, url):
        raise ValueError("unapproved internal continuation URL")
    base.time.sleep(2)
    r = session.get(url, timeout=(8, 35), allow_redirects=False)
    if r.status_code != 200:
        raise ValueError(f"internal continuation HTTP {r.status_code}")
    if r.url != url or "html" not in r.headers.get("Content-Type", "").lower() or len(r.content) > 5_000_000:
        raise ValueError("unexpected internal continuation response")
    r.encoding = r.apparent_encoding or "utf-8"
    return r.text

def internal(html, row, fetch_next=None):
    selectors = ("#chaptercontent", "#chapterContent", ".chapter-content",
                 ".read-content", "#content", ".article-content", ".txt-content",
                 "#readcontent", "#readContent", "#read-content", ".readcontent",
                 ".readContent", "#txt", ".txt", "#chapter_content", ".chapter_content",
                 ".content", "article", "main")
    url = row["url"]
    bodies, pages, total = [], [], 0
    for page in range(1, 17):
        probe = BeautifulSoup(html, "html.parser")
        heading = probe.title.get_text(" ", strip=True) if probe.title else ""
        heads = " ".join(x.get_text(" ", strip=True) for x in probe.select("h1,h2")[:8])
        identity = heading + " " + heads
        if not base.title_ok(identity) or "魏半仙" not in identity or not PAIR.search(identity):
            raise ValueError("internal title/book/section number mismatch")
        if any(c in heading.lower() for c in base.CHALLENGES):
            raise ValueError("access challenge")
        candidates = []
        for sel in selectors:
            node = probe.select_one(sel)
            if node is not None:
                candidates.append({"selector": sel, "han": len(re.findall(r"[\u3400-\u9fff]", node.get_text(" ", strip=True)))})
        print("INTERNAL_DOM_CANDIDATES", page, json.dumps(candidates, ensure_ascii=False), flush=True)
        _, body, han, selector = extract_body(html, selectors, prefer_specific=True)
        sha = digest(body.encode("utf-8"))
        if any(p["body_sha256"] == sha for p in pages):
            raise ValueError("repeated page body")
        bodies.append(body)
        pages.append({"page": page, "url": url, "han_chars": han, "body_sha256": sha,
                      "selector": selector})
        total += han
        if total > 30000:
            raise ValueError("internal reader candidate unexpectedly large")
        links = {}
        next_labels = []
        for a in probe.select("a[href]"):
            label = base.norm(a.get_text(" ", strip=True))
            target = base.urljoin(url, a["href"])
            n = internal_page_number(target)
            if n == page + 1:
                links[target] = label[:80]
            if label in SPLIT or label in ("下一页", "下一頁", "下页", "下頁"):
                next_labels.append({"label": label, "same_chapter_page": n, "same_origin": base.urlsplit(target).netloc == "21ba.com"})
        print("INTERNAL_PAGINATION", page, json.dumps({"next": links, "next_labels": next_labels}, ensure_ascii=False), flush=True)
        if not links:
            if next_labels:
                raise ValueError("possible continuation outside verified same-chapter URL rules")
            break
        if len(links) != 1 or fetch_next is None or page == 16:
            raise ValueError("ambiguous or unavailable internal continuation")
        url = next(iter(links))
        html = fetch_next(url)
    if total < 1500:
        raise ValueError(f"internal combined block suspiciously short ({total} Han)")
    body = "\n\n".join(bodies)
    return body, {"number": "611-612", "title": row["title"], "url": row["url"],
                  "sections": [611, 612], "han_chars": total,
                  "body_sha256": digest(body.encode("utf-8")), "pages": pages,
                  "quality": "REVIEW_INTERNAL_BOUNDARIES",
                  "explicit_end_markers": len(END.findall(body))}

def store(out, report, body, meta):
    if any(r["body_sha256"] == meta["body_sha256"] for r in report["chapters"]):
        raise ValueError("duplicate body across requested entries")
    n = meta["number"]
    path = "chapters/%04d.txt" % n if isinstance(n, int) else "chapters/internal_611-612.txt"
    data = (meta["title"] + "\n\n" + body + "\n").encode("utf-8")
    (out / path).write_bytes(data)
    meta.update(file=path, file_sha256=digest(data), file_bytes=len(data))
    report["chapters"].append(meta)
    print("SAVED", n, meta["han_chars"], meta["quality"], meta["body_sha256"], flush=True)

def write_receipt(out, report):
    expected = GROUPS[report["group"]]
    got = [r["number"] for r in report["chapters"]]
    report["missing"] = [n for n in expected if n not in got]
    report["review"] = [r["number"] for r in report["chapters"]
                        if r["quality"] != "END_MARKER_PRESENT"]
    report["status"] = "COMPLETE_CAPTURE" if not report["missing"] and not report["errors"] else "PARTIAL_CAPTURE"
    report["verified_files"] = len(got)
    report["han_chars"] = sum(r["han_chars"] for r in report["chapters"])
    if got:
        combined = b"\n\n".join((out / r["file"]).read_bytes().rstrip(b"\n")
                                for r in report["chapters"]) + b"\n"
        (out / "combined.txt").write_bytes(combined)
        report["combined_sha256"] = digest(combined)
    (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        f"# DAO authorized recovery: {report['group']}\n\n"
        f"- Capture status: {report['status']}\n"
        f"- Saved: {len(got)}/{len(expected)}\n"
        f"- Han characters: {report['han_chars']}\n"
        f"- Missing: {report['missing']}\n"
        f"- Review flags: {report['review']}\n"
        f"- Combined SHA256: {report.get('combined_sha256')}\n"
        "- Captured source text is not proof of authorial completeness.\n"
        "- Work-specific reproduction permission attested by requester; no prose committed to Git.\n",
        encoding="utf-8")
    # Verify the exact files and combined digest before publishing the local artifact.
    for r in report["chapters"]:
        if digest((out / r["file"]).read_bytes()) != r["file_sha256"]:
            raise ValueError("local file hash mismatch")
    if got and digest((out / "combined.txt").read_bytes()) != report["combined_sha256"]:
        raise ValueError("combined hash mismatch")
    archive = out.parent / ("dao-s6kf66-" + report["group"] + "-cn.zip")
    with ZipFile(archive, "w", ZIP_DEFLATED) as z:
        for r in report["chapters"]:
            z.write(out / r["file"], r["file"])
        for name in ("combined.txt", "manifest.json", "summary.md"):
            if (out / name).is_file():
                z.write(out / name, name)
    with ZipFile(archive) as z:
        if z.testzip() is not None:
            raise ValueError("zip CRC verification failed")
        for r in report["chapters"]:
            if digest(z.read(r["file"])) != r["file_sha256"]:
                raise ValueError("zip member hash mismatch")
        if got and digest(z.read("combined.txt")) != report["combined_sha256"]:
            raise ValueError("zip combined hash mismatch")
    print("CAPTURE_RESULT", report["group"], report["status"], len(got), "/", len(expected),
          "REVIEW", report["review"], "ZIP_SHA256", digest(archive.read_bytes()), flush=True)
    return 0 if report["status"] == "COMPLETE_CAPTURE" else 2

def collect(group, out):
    out.mkdir(parents=True, exist_ok=False)
    (out / "chapters").mkdir()
    report = {"book": base.TITLES[1], "author": base.AUTHORS[1], "group": group,
              "permission_attested": True, "audit_run": 48297588361,
              "expected": GROUPS[group], "chapters": [], "errors": []}
    source = base.INTERNAL if group == "internal" else base.BOOK
    report["source"] = source
    try:
        with requests.Session() as s:
            s.headers["User-Agent"] = base.UA
            rp = base.policy(s, source)
            # Resume with a conservative sequential pace after the earlier 429.
            delay = 8 if group == "initial-resume" else 2
            c = base.catalogue(base.load(s, rp, source, source, min_delay=delay), source)
            if not c["author_verified"]:
                raise ValueError("author identity not verified")
            if group == "internal":
                rows = c["internal_candidates"]
                if len(rows) != 1 or rows[0]["url"] != INTERNAL_URL:
                    raise ValueError("internal catalogue identity changed")
                row = rows[0]
                body, meta = internal(base.load(s, rp, source, row["url"]), row,
                                      lambda u: load_internal_page(s, rp, u))
                store(out, report, body, meta)
            else:
                if c["missing"] or c["ambiguous"] or c["gap_title_mismatch"]:
                    raise ValueError("catalogue coverage changed")
                if c["catalogue_sha256"] != CATALOGUE_SHA:
                    raise ValueError("catalogue fingerprint changed since successful audit")
                report["catalogue_sha256"] = CATALOGUE_SHA
                rows = {r["number"]: r for r in c["rows"]}
                for n in GROUPS[group]:
                    row = rows[n]
                    body, meta = external(base.load(s, rp, source, row["url"], min_delay=delay), row)
                    store(out, report, body, meta)
                if group in ("initial", "initial-resume"):
                    row = rows[199]
                    _, meta = external(base.load(s, rp, source, row["url"], min_delay=delay), row)
                    report["boundary_199"] = meta
    except (ValueError, requests.RequestException) as e:
        # Keep previous verified entries, stop on a challenge or HTTP error; no bypass.
        report["errors"].append({"error": str(e)[:250]})
        print("STOP", type(e).__name__, str(e)[:250], flush=True)
    return write_receipt(out, report)

def selftest():
    assert GROUPS["initial-resume"] == list(range(128, 199))
    import tempfile
    from unittest.mock import patch
    body = "這是測試資料。" * 400 + "（本章完）"
    html = f"<title>{base.TITLES[0]} 第341章 水</title><article>{body}</article>"
    row = {"number": 341, "title": "第341章 水", "url": base.BOOK + "/test"}
    with patch.dict(PILOT_SHA, {341: digest(body.encode())}):
        b, m = external(html, row)
        assert b == body and m["quality"] == "END_MARKER_PRESENT"
        try:
            external(html + '<a href="/split">下一頁</a>', row)
        except ValueError:
            pass
        else:
            raise AssertionError("split page accepted")
    pair = {"title": "611、612节 魏半仙", "url": INTERNAL_URL}
    _, m = internal(f"<title>{base.TITLES[1]} 611、612节 魏半仙</title><article>{body}</article>", pair)
    assert m["sections"] == [611, 612] and m["quality"] == "REVIEW_INTERNAL_BOUNDARIES"
    assert internal_page_number(INTERNAL_URL.replace(".html", "_2.html")) == 2
    assert internal_page_number(INTERNAL_URL + "?page=2") == 2
    assert internal_page_number(INTERNAL_URL.replace("9135", "9136") + "?page=2") is None
    assert internal_page_number("https://example.com/read/9135/4880024_2.html") is None
    page_title = f"<title>{base.TITLES[1]} 611、612节 魏半仙</title>"
    next_url = INTERNAL_URL.replace(".html", "_2.html")
    page1 = page_title + "<article>" + ("測試甲。" * 300) + "</article>" + f'<a href="{next_url}">下一页</a>'
    page2 = page_title + "<article>" + ("測試乙。" * 300) + "（本章完）</article>"
    joined, paired = internal(page1, pair, lambda u: page2 if u == next_url else "")
    assert len(paired["pages"]) == 2 and "測試甲" in joined and "測試乙" in joined

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "internal"
        (out / "chapters").mkdir(parents=True)
        report = {"group": "internal", "chapters": [], "errors": []}
        store(out, report, body, m)
        assert write_receipt(out, report) == 0
        assert report["status"] == "COMPLETE_CAPTURE"
    print("AUTHORIZED_EXPORT_SELFTEST_PASS", flush=True)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--rights-confirmed", action="store_true")
    p.add_argument("--group", choices=GROUPS)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        if not a.rights_confirmed or not a.group or a.out is None:
            p.error("title-specific rights confirmation, group and output required")
        raise SystemExit(collect(a.group, a.out))
