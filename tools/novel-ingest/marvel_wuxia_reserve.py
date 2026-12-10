#!/usr/bin/env python3
"""Diagnostic audit of CZBooks backup and offline reconciliation of source indexes."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from chapter_coverage_census import PoliteClient
import marvel_wuxia_probe as probe

GAPS = (138, 693, 730, 1384)
TARGETS = {1, 2, 255, 256, 257, 1554} | {
    n + offset for n in GAPS for offset in (-1, 0, 1)
}
NOTICE = re.compile(r"^(?:請假|请假|中秋節快樂|中秋节快乐|感謝|感谢)")


def describe(rows):
    counts = Counter(r["number"] for r in rows if isinstance(r["number"], int))
    return {
        "entries": len(rows),
        "numbered_records": sum(counts.values()),
        "distinct_ordinals": len(counts),
        "missing_numbers": sorted(set(range(1, probe.EXPECTED + 1)) - counts.keys()),
        "duplicate_numbers": {n: c for n, c in counts.items() if c > 1},
        "notices": [r for r in rows if r["number"] is None and NOTICE.search(r["title"])],
        "unclassified": [r for r in rows if r["number"] is None and not NOTICE.search(r["title"])],
        "out_of_range": sorted(n for n in counts if not 1 <= n <= probe.EXPECTED),
    }


def reserve_page(html, row):
    """Use the verified legacy CZBooks content selector when the general parser misses it."""
    try:
        return probe.page("czbooks", html, row["url"], row["number"])
    except ValueError as exc:
        if str(exc) != "chapter body missing or short":
            raise
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one(".content")
    if root is None:
        raise ValueError("CZBooks content container missing")
    if root.select_one("form,iframe"):
        raise ValueError("possible access challenge or embedded reader")
    for a in soup.select("a[href]"):
        target = urlsplit(urljoin(row["url"], a["href"]))
        if a.get_text(" ", strip=True) in probe.NEXT or (
            target.netloc == "czbooks.net" and target.path == urlsplit(row["url"]).path
            and target.query and target.query != urlsplit(row["url"]).query
            and re.search(r"(?:^|&)page=", target.query)
        ):
            raise ValueError("possible split chapter")
    for bad in root.select("script,style,noscript,nav,footer,header,aside,.ad,.ads,.pagination,.chapter-nav"):
        bad.decompose()
    body = "\n".join(root.stripped_strings)
    han = len(re.findall(r"[\u3400-\u9fff]", body))
    if han < 250:
        raise ValueError("CZBooks content short")
    return {"number": row["number"], "title": row["title"], "status": "readable",
            "han_chars": han, "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "selector": ".content", "end_marker": bool(re.search(r"[（(]本章完[）)]", body))}


def audit(delay):
    client = PoliteClient(delay)
    report = {"source": "czbooks", "status": "incomplete", "catalog": [], "pages": [], "errors": []}
    try:
        rows = probe.catalogue("czbooks", client.get(probe.SOURCES["czbooks"][0]))
        report["catalog"] = rows
        report["catalog_summary"] = describe(rows)
        targets = [r for r in rows if r["number"] in TARGETS]
        for row in targets:
            try:
                meta = reserve_page(client.get(row["url"]), row)
                report["pages"].append(dict(meta, url=row["url"]))
                print("CZBOOKS", row["number"], meta["han_chars"], meta["selector"], flush=True)
            except ValueError as exc:
                report["errors"].append({"url": row["url"], "number": row["number"],
                                         "message": str(exc)[:300]})
                print("PARSER_ERROR", row["number"], str(exc), flush=True)
                # Source access errors are handled by the outer exception; this only
                # covers validation errors raised by the body parser.
        report["status"] = "pass" if targets and len(targets) == len(report["pages"]) else "review_required"
    except Exception as exc:
        report["errors"].append({"type": type(exc).__name__, "message": str(exc)[:300]})
    return report


def reconcile(primary, backup):
    """Keep all source records, including repeated numbers and author notices."""
    a = primary["pages"]
    b = backup["catalog"]
    if primary.get("mode") != "full" or primary.get("errors"):
        raise ValueError("full primary census without transport errors required")
    if not a or not b:
        raise ValueError("missing source records")
    ids = []
    for row in a:
        if not probe.safe_url("ixdzs", row["url"]):
            raise ValueError("unexpected primary URL")
        ids.append(int(re.search(r"/p(\d+)\.html", row["url"]).group(1)))
    if ids != list(range(min(ids), max(ids) + 1)):
        raise ValueError("incomplete or unordered physical scan")
    first = next((r for r in primary["catalog"] if r["number"] == 1), None)
    last = next((r for r in primary["catalog"] if r["number"] == probe.EXPECTED), None)
    if not first or not last or a[0]["url"] != first["url"] or a[-1]["url"] != last["url"]:
        raise ValueError("primary endpoint mismatch")
    pa, pb = describe(a), describe(b)
    missing_both = sorted(set(pa["missing_numbers"]) & set(pb["missing_numbers"]))
    duplicates = sorted(set(pa["duplicate_numbers"]) | set(pb["duplicate_numbers"]))
    issue_numbers = sorted(set(pa["missing_numbers"]) | set(pb["missing_numbers"]) | set(duplicates))
    issues = []
    for n in issue_numbers:
        issues.append({
            "number": n,
            "primary_context": [r for r in a if r["number"] in (n-1, n, n+1)],
            "backup_context": [r for r in b if r["number"] in (n-1, n, n+1)],
        })
    return {
        "primary": pa, "backup": pb, "missing_in_both_indexes": missing_both,
        "physical_range": [ids[0], ids[-1]], "physical_records": len(a),
        "primary_duplicate_body_hashes": probe.summary(a)["duplicate_body_hashes"],
        "issues": issues, "primary_records": a,
        "status": "review_required" if issue_numbers or pa["unclassified"] or pb["unclassified"]
                    or probe.summary(a)["duplicate_body_hashes"] else "pass",
    }


def selftest():
    rows = [{"number": 256, "title": "第256章 A"},
            {"number": 256, "title": "第256章 B"},
            {"number": None, "title": "請假條"},
            {"number": None, "title": "Extra"}]
    meta = describe(rows)
    assert meta["duplicate_numbers"] == {256: 2}
    assert meta["numbered_records"] == 2
    assert len(meta["notices"]) == 1 and len(meta["unclassified"]) == 1
    row = {"url": probe.SOURCES["czbooks"][0] + "/fake", "number": 1, "title": "第1章"}
    html = "<h1>第1章</h1><div class='content'>" + "測試內容。" * 100 + "</div>"
    assert reserve_page(html, row)["selector"] == ".content"
    try:
        reserve_page(html.replace("第1章", "第2章"), row)
    except ValueError:
        pass
    else:
        raise AssertionError("incorrect heading accepted")
    print("MARVEL_RESERVE_SELFTEST_PASS")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--delay", type=float, default=2)
    p.add_argument("--primary", type=Path)
    p.add_argument("--backup", type=Path)
    p.add_argument("--out", type=Path, default=Path("out/marvel-wuxia-reserve"))
    args = p.parse_args()
    if args.selftest:
        selftest()
    else:
        if args.delay < 2:
            p.error("minimum delay 2 seconds")
        if bool(args.primary) != bool(args.backup):
            p.error("both reconciliation manifests are required")
        if args.primary:
            data = json.loads(args.primary.read_text(encoding="utf-8"))
            primary = next(r for r in data if r["source"] == "ixdzs")
            backup_data = json.loads(args.backup.read_text(encoding="utf-8"))
            backup = next(r for r in backup_data if r["source"] == "czbooks") if isinstance(backup_data, list) else backup_data
            report = reconcile(primary, backup)
        else:
            report = audit(args.delay)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if "catalog_summary" in report:
            meta = report["catalog_summary"]
            print("CATALOG", meta["entries"], "missing", meta["missing_numbers"], "duplicate", meta["duplicate_numbers"],
                  "notices", len(meta["notices"]), "unclassified", len(meta["unclassified"]))
        print("STATUS", report["status"], "checked", len(report.get("pages", [])), "errors", report.get("errors", []))
        raise SystemExit(0 if report["status"] == "pass" else 2)
