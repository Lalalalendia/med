#!/usr/bin/env python3
"""Rights-gated local export from a reviewed IXDZS source census.

Never publishes original prose or uploads an Actions artifact. The reviewed
receipt is mandatory; preserve distinct physical pages even for repeated
printed numbers. Missing ordinals are reported, not silently renumbered.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from bs4 import BeautifulSoup
from chapter_coverage_census import PoliteClient
import marvel_wuxia_probe as probe


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def locator(url):
    if not probe.safe_url("ixdzs", url):
        raise ValueError("unexpected chapter URL")
    return int(re.search(r"/p(\d+)\.html$", url).group(1))


def review(receipt_bytes, approval, lo=2, hi=1582, expected=1554):
    if approval.get("rights_confirmed") is not True:
        raise ValueError("explicit reproduction permission required")
    if approval.get("receipt_sha256") != sha(receipt_bytes):
        raise ValueError("approval does not match census")
    reports = json.loads(receipt_bytes)
    report = next(r for r in reports if r["source"] == "ixdzs")
    if report["index"] != probe.SOURCES["ixdzs"][0] or report["mode"] != "full" or report["errors"]:
        raise ValueError("complete primary-source census required")
    rows = report["pages"]
    if [locator(r["url"]) for r in rows] != list(range(lo, hi + 1)):
        raise ValueError("incomplete or unordered physical scan")
    if rows[0]["number"] != 1 or rows[-1]["number"] != expected:
        raise ValueError("unexpected first/last chapter heading")
    stories = [r for r in rows if r["status"] == "readable"]
    notices = [r for r in rows if r["status"] == "unclassified"]
    if len(stories) + len(notices) != len(rows):
        raise ValueError("unknown source status")
    if any(not isinstance(r["number"], int) or not 1 <= r["number"] <= expected
           or not re.fullmatch(r"[a-f0-9]{64}", r["body_sha256"])
           or r["han_chars"] < 250 for r in stories):
        raise ValueError("invalid story metadata")
    if len({r["body_sha256"] for r in stories}) != len(stories):
        raise ValueError("duplicate bodies must be reconciled before export")
    counts = Counter(r["number"] for r in stories)
    gaps = sorted(set(range(1, expected + 1)) - counts.keys())
    duplicates = {str(n): count for n, count in counts.items() if count > 1}
    exceptions = approval.get("reviewed_exceptions", {})
    if exceptions.get("missing_printed_numbers", []) != gaps:
        raise ValueError("unreviewed missing printed ordinals")
    if exceptions.get("duplicate_printed_numbers", {}) != duplicates:
        raise ValueError("unreviewed repeated printed ordinals")
    if exceptions.get("notice_urls", []) != [r["url"] for r in notices]:
        raise ValueError("unreviewed unnumbered source pages")
    if (gaps or duplicates or notices) and not str(exceptions.get("evidence", "")).strip():
        raise ValueError("exception review evidence required")
    return report, stories, notices, gaps, duplicates


def verified_body(html, row):
    meta = probe.page("ixdzs", html, row["url"], row["number"])
    for key in ("status", "number", "title", "han_chars", "body_sha256", "selector"):
        if meta[key] != row[key]:
            raise ValueError(f"source changed: {row['url']} ({key})")
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one(row["selector"])
    for bad in root.select("script,style,noscript,nav,footer,header,aside,form,iframe,.ad,.ads,.pagination,.chapter-nav"):
        bad.decompose()
    body = "\n".join(root.stripped_strings)
    if sha(body.encode("utf-8")) != row["body_sha256"]:
        raise ValueError("independent extraction hash mismatch")
    return body


def archive(out, receipt_bytes, approval, fetch, lo=2, hi=1582, expected=1554):
    report, stories, notices, gaps, duplicates = review(receipt_bytes, approval, lo, hi, expected)
    out.mkdir(parents=True, exist_ok=True)
    target = out / "marvel-wuxia-131016-cn.zip"
    if target.exists():
        raise ValueError("archive already exists; choose a fresh destination")
    with tempfile.TemporaryDirectory(dir=out) as folder:
        temp = Path(folder) / target.name
        combined = []
        records = []
        with ZipFile(temp, "w", ZIP_DEFLATED) as z:
            for row in stories:
                body = verified_body(fetch(row["url"]), row)
                name = f"chapters/{locator(row['url']):04d}_chapter_{row['number']:04d}.txt"
                raw = (row["title"] + "\n\n" + body + "\n").encode("utf-8")
                z.writestr(name, raw)
                combined.append(raw)
                records.append(dict(row, file=name, file_sha256=sha(raw)))
                print("EXPORT_VERIFIED", locator(row["url"]), row["number"], row["han_chars"], flush=True)
            full = b"\n".join(combined)
            manifest = {
                "source": report["index"], "rights_attested": True,
                "status": "verified_source_snapshot",
                "physical_range": [lo, hi], "story_pages": len(records),
                "source_notices_metadata_only": notices,
                "missing_printed_numbers": gaps, "duplicate_printed_numbers": duplicates,
                "receipt_sha256": sha(receipt_bytes), "reviewed_exceptions": approval.get("reviewed_exceptions", {}),
                "combined_sha256": sha(full), "chapters": records,
            }
            z.writestr("combined.txt", full)
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        with ZipFile(temp) as z:
            if z.testzip() is not None or len(z.namelist()) != len(records) + 2:
                raise ValueError("archive integrity check failed")
            for r in records:
                if sha(z.read(r["file"])) != r["file_sha256"]:
                    raise ValueError("archive member hash mismatch")
            if sha(z.read("combined.txt")) != manifest["combined_sha256"]:
                raise ValueError("combined hash mismatch")
        temp.replace(target)
    return target, manifest


def selftest():
    html = {}
    rows = []
    for p, n in [(2, 1), (3, 2), (4, 2), (5, 3)]:
        url = probe.SOURCES["ixdzs"][0] + f"p{p}.html"
        body = "測試內容。" * 100 + str(p)
        html[url] = f"<h1>第{n}章</h1><article>{body}</article>"
        rows.append(dict(probe.page("ixdzs", html[url], url, n), url=url))
    raw = json.dumps([{"source": "ixdzs", "index": probe.SOURCES["ixdzs"][0],
                       "mode": "full", "errors": [], "pages": rows}]).encode()
    approval = {"rights_confirmed": True, "receipt_sha256": sha(raw),
                "reviewed_exceptions": {"duplicate_printed_numbers": {"2": 2}, "evidence": "synthetic fixture"}}
    with tempfile.TemporaryDirectory() as folder:
        path, manifest = archive(Path(folder), raw, approval, html.__getitem__, 2, 5, 3)
        assert path.is_file() and manifest["story_pages"] == 4
        assert len({r["file"] for r in manifest["chapters"]}) == 4
        for bad in (dict(approval, rights_confirmed=False), dict(approval, receipt_sha256="bad"),
                    dict(approval, reviewed_exceptions={})):
            try:
                review(raw, bad, 2, 5, 3)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid approval accepted")
        changed = html[rows[0]["url"]].replace("測試", "修改")
        try:
            verified_body(changed, rows[0])
        except ValueError:
            pass
        else:
            raise AssertionError("changed text accepted")
        try:
            review(raw, approval, 2, 6, 3)
        except ValueError:
            pass
        else:
            raise AssertionError("partial census accepted")
    print("MARVEL_WUXIA_EXPORT_SELFTEST_PASS")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--rights-confirmed", action="store_true")
    p.add_argument("--receipt", type=Path)
    p.add_argument("--approval", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--delay", type=float, default=2)
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        if not (a.rights_confirmed and a.receipt and a.approval and a.out and a.delay >= 2):
            p.error("permission, full census, reviewed approval, destination and delay >=2 required")
        receipt_bytes = a.receipt.read_bytes()
        approval = json.loads(a.approval.read_text(encoding="utf-8"))
        client = PoliteClient(a.delay)
        target, manifest = archive(a.out, receipt_bytes, approval, client.get)
        print("EXPORT_COMPLETE", manifest["story_pages"], sha(target.read_bytes()), target)
