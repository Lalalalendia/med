#!/usr/bin/env python3
"""Public catalogue and limited readability audit; never exports chapter prose."""
import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

UA = "MedNovelAvailabilityAudit/1.0 (+https://github.com/Lalalalendia/med)"
BOOK = "https://czbooks.net/n/s6kf66"
ALT = "https://www.69shuba.com/book/88313/"
INTERNAL = "https://21ba.com/book/9135/"
TITLES = ("從嬰兒開始肝成道君", "从婴儿开始肝成道君")
AUTHORS = ("微風醒酒", "微风醒酒")
GAPS = {341: ("水",), 390: ("劍仙", "剑仙"), 417: ("存神",), 510: ("意志如山",)}
TARGETS = set(range(1, 200)) | set(GAPS)
PILOT = [1, 198, 199, 341, 390, 417, 510]
NUM = re.compile(r"第\s*(\d+)\s*章")
CHALLENGES = ("captcha", "verify you are human", "access denied", "請先登入",
              "登录后阅读", "付費閱讀", "付费阅读", "cloudflare ray id")

def norm(s):
    return re.sub(r"\s+", " ", s).strip()

def title_ok(text):
    return any(t in text for t in TITLES)

def safe_link(base, href):
    u = urlsplit(urljoin(base, href))
    b = urlsplit(base)
    if (u.scheme, u.netloc) != ("https", b.netloc) or u.username or u.password or u.fragment:
        return None
    if base == BOOK:
        if not re.fullmatch(r"/n/s6kf66/[A-Za-z0-9_-]+", u.path):
            return None
        q = parse_qsl(u.query, keep_blank_values=True)
        if q and (len(q) != 1 or q[0][0] != "chapterNumber" or not q[0][1].isdigit()):
            return None
    elif base == ALT:
        if not re.fullmatch(r"/book/88313/[A-Za-z0-9_-]+(?:\.htm[l]?)?/?", u.path) or u.query:
            return None
    elif base == INTERNAL:
        # Accept only known same-book chapter paths; do not broaden to other books.
        # This source is checked at catalogue level only.
        if not re.fullmatch(r"/(?:book|read)/9135/[0-9]+\.html", u.path) or u.query:
            return None
    else:
        return None
    return u.geturl()

def catalogue(html, base):
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not title_ok(heading):
        raise ValueError("book title mismatch")
    text = soup.get_text(" ", strip=True)
    author_verified = any(a in text for a in AUTHORS)
    entries = {}
    internal = {}
    internal_diagnostics = []
    internal_title_seen = "魏半仙" in text
    for a in soup.select("a[href]"):
        label = norm(a.get_text(" ", strip=True))
        if base == INTERNAL:
            # Index discovery only: href structures may differ from /book/9135/.
            # Do not request any chapter body here or treat a different book as a match.
            if "魏半仙" not in label:
                continue
            u = urlsplit(urljoin(base, a["href"]))
            origin_ok = ((u.scheme, u.netloc) == ("https", urlsplit(base).netloc)
                         and not u.username and not u.password)
            match = bool(re.search(r"(?<!\d)611\s*(?:[章节節]\s*)?[、，,及与和\-—～至]\s*612(?!\d)", label))
            link = safe_link(base, a["href"])
            diagnostic = {"title": label[:200], "same_origin": origin_ok,
                          "path": u.path[:300] if origin_ok else None,
                          "number_match": match, "strict_url_match": bool(link)}
            internal_diagnostics.append(diagnostic)
            if link and match:
                internal[link] = {"title": label, "url": link, "sections": [611, 612]}
            continue
        link = safe_link(base, a["href"])
        if not link:
            continue
        m = NUM.search(label)
        if not m:
            continue
        n = int(m.group(1))
        if n not in TARGETS:
            continue
        entries.setdefault(n, {})[link] = {"number": n, "title": label, "url": link}
    if base == INTERNAL:
        return {"author_verified": author_verified, "internal_candidates": list(internal.values()),
                "internal_title_seen": internal_title_seen,
                "internal_diagnostics": internal_diagnostics}
    rows = [r for n in sorted(entries) for r in entries[n].values()]
    unique = {n for n, links in entries.items() if len(links) == 1}
    wrong_gaps = [n for n in GAPS if n in unique and not any(
        t in next(iter(entries[n].values()))["title"] for t in GAPS[n])]
    return {"author_verified": author_verified, "rows": rows,
            "initial_unique_count": len(unique & set(range(1, 199))),
            "missing": sorted(TARGETS - set(entries)),
            "ambiguous": {str(n): len(v) for n, v in entries.items() if len(v) != 1},
            "gap_title_mismatch": wrong_gaps,
            "catalogue_sha256": hashlib.sha256(json.dumps(rows, sort_keys=True,
                ensure_ascii=False).encode("utf-8")).hexdigest()}

def policy(session, base):
    u = urlsplit(base)
    r = session.get(f"{u.scheme}://{u.netloc}/robots.txt",
                    timeout=(8, 25), allow_redirects=False)
    rp = RobotFileParser()
    if r.status_code == 200 and "<html" not in r.text[:400].lower():
        rp.parse(r.text.splitlines())
    elif r.status_code in (404, 410):
        rp.parse(["User-agent: *", "Allow: /"])
    else:
        raise ValueError(f"robots policy unavailable (HTTP {r.status_code})")
    if not rp.can_fetch(UA, base):
        raise ValueError("robots disallows catalogue")
    return rp

def load(session, rp, base, url, min_delay=2):
    if url != base and safe_link(base, url) != url:
        raise ValueError("unsafe or unexpected URL")
    if not rp.can_fetch(UA, url):
        raise ValueError("robots disallows URL")
    # Respect the greater of our own pacing and any published robot limits.
    rate = rp.request_rate(UA)
    delay = max(min_delay, rp.crawl_delay(UA) or 0,
                rate.seconds / rate.requests if rate and rate.requests > 0 else 0)
    time.sleep(delay)
    r = session.get(url, timeout=(8, 35), allow_redirects=False)
    if r.status_code != 200:
        retry_after = r.headers.get("Retry-After", "")
        if r.status_code in (429, 503) and retry_after:
            raise ValueError(f"HTTP {r.status_code}; Retry-After={retry_after[:80]}")
        raise ValueError(f"HTTP {r.status_code}")
    if r.url != url or "html" not in r.headers.get("Content-Type", "").lower():
        raise ValueError("unexpected URL or content type")
    if len(r.content) > 5_000_000:
        raise ValueError("HTML exceeds audit limit")
    r.encoding = r.apparent_encoding or "utf-8"
    soup = BeautifulSoup(r.text, "html.parser")
    heading = soup.title.get_text(" ", strip=True) if soup.title else ""
    if any(c in heading.lower() for c in CHALLENGES):
        raise ValueError("access challenge")
    return r.text

def readability(html, row):
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.title.get_text(" ", strip=True) if soup.title else ""
    m = NUM.search(heading)
    if not title_ok(heading) or not m or int(m.group(1)) != row["number"]:
        raise ValueError("chapter identity mismatch")
    if row["number"] in GAPS and not any(t in heading for t in GAPS[row["number"]]):
        raise ValueError("gap title mismatch")
    roots = [soup.select_one(x) for x in
             ("#content", "#chaptercontent", ".chapter-content", ".read-content",
              ".content", "article", "main")]
    roots = [x for x in roots if x is not None]
    if not roots:
        raise ValueError("no chapter body candidate")
    root = max(roots, key=lambda x: len(x.get_text(" ", strip=True)))
    for bad in root.select("script,style,noscript,iframe,form,nav,footer,header,aside,button,.ad,.ads,.advertisement,.pagination,.chapter-nav,.book-nav"):
        bad.decompose()
    body = "\n".join(norm(x) for x in root.get_text("\n", strip=True).splitlines() if norm(x))
    han = len(re.findall(r"[\u3400-\u9fff]", body))
    if han < 250 or any(c in body[:1000].lower() for c in CHALLENGES):
        raise ValueError("short body or access challenge")
    # Only metadata leaves memory; no chapter prose written, printed or uploaded.
    return {"number": row["number"], "url": row["url"],
            "han_chars_candidate": han, "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "explicit_end_marker": bool(re.search(r"[（(]本章完[）)]", body)),
            "split_page_link": any(norm(a.get_text(" ", strip=True)) in
                                   ("下一頁", "下一页", "下頁", "下页") for a in soup.select("a[href]")),
            "status": "READABLE_CANDIDATE_NOT_COMPLETENESS_PROOF"}

def selftest():
    links = "".join(f'<a href="/n/s6kf66/t{n}?chapterNumber={n+3}">第{n}章 {GAPS.get(n, ("測試",))[0]}</a>'
                    for n in sorted(TARGETS))
    html = f"<title>{TITLES[0]}</title><p>{AUTHORS[0]}</p>{links}"
    c = catalogue(html, BOOK)
    assert c["author_verified"] and c["initial_unique_count"] == 198
    assert not c["missing"] and not c["ambiguous"] and not c["gap_title_mismatch"]
    # The query position is not the chapter number; repeated author notes shift it.
    assert safe_link(BOOK, "/n/s6kf66/t1?chapterNumber=4")
    assert safe_link(BOOK, "https://example.com/n/s6kf66/t1") is None
    assert safe_link(BOOK, "/n/s6kf66/t1?extra=1") is None
    bad = catalogue(html + '<a href="/n/s6kf66/other">第1章</a>', BOOK)
    assert bad["ambiguous"] == {"1": 2}
    assert catalogue(html.replace("第341章 水", "第341章 錯"), BOOK)["gap_title_mismatch"] == [341]
    synthetic = "這是測試內容。" * 100
    page = f"<title>{TITLES[0]} 第341章 水</title><article>{synthetic}（本章完）</article>"
    row = next(r for r in c["rows"] if r["number"] == 341)
    m = readability(page, row)
    assert m["explicit_end_marker"] and "body" not in m
    alt = f'<title>{TITLES[1]}</title><a href="/book/9135/99.html">611、612节 魏半仙</a>'
    assert len(catalogue(alt, INTERNAL)["internal_candidates"]) == 1
    observed = f'<title>{TITLES[1]}</title><a href="/read/9135/4880024.html">611、612节 魏半仙</a>'
    m = catalogue(observed, INTERNAL)
    assert len(m["internal_candidates"]) == 1
    assert m["internal_candidates"][0]["url"] == "https://21ba.com/read/9135/4880024.html"
    assert m["internal_diagnostics"][0]["number_match"]
    assert m["internal_diagnostics"][0]["strict_url_match"]
    assert safe_link(INTERNAL, "/read/9136/4880024.html") is None
    assert safe_link(INTERNAL, "https://example.com/read/9135/4880024.html") is None
    assert safe_link(INTERNAL, "/read/9135/4880024.html?extra=1") is None
    assert safe_link(INTERNAL, "/read/9135/../9136/4880024.html") is None
    assert safe_link(INTERNAL, "/read/9135/4880024.html#x") is None
    print("OFFLINE_SELFTEST_PASS")

def audit(out):
    out.mkdir(parents=True, exist_ok=True)
    report = {"book": TITLES[1], "author": AUTHORS[1], "mode": "metadata-only",
              "requested_external": sorted(set(range(1, 199)) | set(GAPS)),
              "boundary_external": 199, "requested_internal": [611, 612],
              "sources": {}, "prose_exported": 0}
    for base in (BOOK, ALT, INTERNAL):
        data = {"status": "NOT_VERIFIED"}
        report["sources"][base] = data
        try:
            with requests.Session() as session:
                session.headers["User-Agent"] = UA
                rp = policy(session, base)
                data.update(catalogue(load(session, rp, base, base), base))
                data["status"] = "CATALOGUE_READ"
                if base == BOOK:
                    if not data["author_verified"]:
                        raise ValueError("catalogue author not verified")
                    data["pilot"] = []
                    data["pilot_errors"] = []
                    for n in PILOT:
                        rows = [r for r in data["rows"] if r["number"] == n]
                        if len(rows) != 1:
                            data["pilot_errors"].append({"number": n, "error": "missing or ambiguous catalogue entry"})
                            continue
                        try:
                            data["pilot"].append(readability(load(session, rp, base, rows[0]["url"]), rows[0]))
                        except (ValueError, requests.RequestException) as exc:
                            data["pilot_errors"].append({"number": n, "error": str(exc)[:180]})
                            # Stop this source on the first HTTP/access failure; do not retry or bypass.
                            break
        except (ValueError, requests.RequestException) as exc:
            data["status"] = "NOT_VERIFIED"
            data["error"] = str(exc)[:200]
        print(base, data["status"], "initial", data.get("initial_unique_count"),
              "pilot", len(data.get("pilot", [])), "internal", len(data.get("internal_candidates", [])),
              "error", data.get("error"), flush=True)
    cz = report["sources"][BOOK]
    alt = report["sources"][ALT]
    it = report["sources"][INTERNAL]
    coverage = (cz["status"] == "CATALOGUE_READ" and cz.get("author_verified")
                and not cz.get("missing") and not cz.get("ambiguous")
                and not cz.get("gap_title_mismatch"))
    report["external_status"] = "CATALOGUE_AND_PILOT_PASS" if (
        coverage and len(cz.get("pilot", [])) == len(PILOT)
        and len({r["body_sha256"] for r in cz["pilot"]}) == len(PILOT)) else "INCOMPLETE"
    report["internal_status"] = "CATALOGUE_LINK_PASS" if (
        len(it.get("internal_candidates", [])) == 1) else "UNRESOLVED"
    report["status"] = "CATALOGUE_AND_PILOT_PASS" if (
        report["external_status"] == "CATALOGUE_AND_PILOT_PASS"
        and report["internal_status"] == "CATALOGUE_LINK_PASS") else "INCOMPLETE"
    print("EXTERNAL_STATUS", report["external_status"], flush=True)
    print("INTERNAL_STATUS", report["internal_status"],
          json.dumps(it.get("internal_diagnostics", []), ensure_ascii=False), flush=True)
    (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(
        f"# DAO recovery audit: {report['status']}\n\n"
        f"- CZBooks unique initial catalogue links: {cz.get('initial_unique_count', 0)}/198\n"
        f"- CZBooks pilot readable candidates: {len(cz.get('pilot', []))}/{len(PILOT)}\n"
        f"- 69shuba unique initial catalogue links: {alt.get('initial_unique_count', 0)}/198\n"
        f"- 21ba internal 611–612 candidates: {len(it.get('internal_candidates', []))}\n"
        "- New full texts exported: 0 (metadata-only audit).\n"
        "- No bypass of access restrictions. Full import requires work-specific rights confirmation.\n",
        encoding="utf-8")
    return 0 if report["status"] == "CATALOGUE_AND_PILOT_PASS" else 2

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--out", type=Path, default=Path("out/dao-s6kf66-audit"))
    args = p.parse_args()
    if args.selftest:
        selftest()
    else:
        raise SystemExit(audit(args.out))
