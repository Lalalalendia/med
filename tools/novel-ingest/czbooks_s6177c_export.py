#!/usr/bin/env python3
"""Rights-gated export of the verified CZBooks s6177c chapter range."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

import requests
import czbooks_s6177c as book

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def validate_receipt(report):
    rows = report["chapters"]
    if (report["source"] != book.BOOK or report["range"] != [book.FIRST, book.LAST]
            or report["status"] != "PASS"
            or report.get("errors") or report.get("unverified")
            or [r["number"] for r in rows] != list(range(book.FIRST, book.LAST + 1))
            or len({r["body_sha256"] for r in rows}) != book.COUNT
            or not all(r["end_marker"] and book.safe_chapter(r["url"]) for r in rows)):
        raise ValueError("metadata receipt is incomplete or invalid")
    return rows

def write_archive(out, report, texts):
    rows = validate_receipt(report)
    if set(texts) != {r["number"] for r in rows}:
        raise ValueError("chapter coverage mismatch")
    files = []
    combined_parts = []
    for row in rows:
        number = row["number"]
        body = texts[number]
        if sha(body.encode("utf-8")) != row["body_sha256"]:
            raise ValueError(f"chapter changed: {number}")
        raw = (f"第{number}章\n\n" + body + "\n").encode("utf-8")
        name = f"chapters/{number:04d}.txt"
        files.append((name, raw, dict(row, file=name, file_sha256=sha(raw))))
        combined_parts.append(raw)
    combined = b"\n".join(combined_parts)
    manifest = dict(report, status="PASS", rights_attested=True,
                    combined_sha256=sha(combined),
                    chapters=[record for _, _, record in files])
    out.mkdir(parents=True, exist_ok=True)
    target = out / "s6177c-140-233-cn.zip"
    with tempfile.TemporaryDirectory(dir=out) as folder:
        temp = Path(folder) / target.name
        with ZipFile(temp, "w", ZIP_DEFLATED) as z:
            for name, raw, _ in files:
                z.writestr(name, raw)
            z.writestr("combined.txt", combined)
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        with ZipFile(temp) as z:
            if z.testzip() is not None or len(z.namelist()) != book.COUNT + 2:
                raise ValueError("archive integrity check failed")
            for name, raw, _ in files:
                if sha(z.read(name)) != sha(raw):
                    raise ValueError("archive member hash mismatch")
            if sha(z.read("combined.txt")) != manifest["combined_sha256"]:
                raise ValueError("combined hash mismatch")
        temp.replace(target)
    return target, manifest

def collect(report, out, delay, rights_confirmed):
    if not rights_confirmed:
        raise ValueError("operator must attest reproduction and artifact-sharing rights")
    if delay < 2:
        raise ValueError("delay below 2 seconds")
    rows = validate_receipt(report)
    book.base.BOOK = book.BOOK
    book.base.safe_chapter = book.safe_chapter
    with requests.Session() as s:
        s.headers["User-Agent"] = book.base.UA
        rp = book.base.policy(s)
        current = book.catalogue(book.base.load(s, rp, book.BOOK, delay))
        if sha(json.dumps(current, sort_keys=True).encode("utf-8")) != report["catalogue_sha256"]:
            raise ValueError("source catalogue changed since census")
        if [(r["number"], r["url"]) for r in rows] != [(r["number"], r["url"]) for r in current]:
            raise ValueError("catalogue locator mismatch")
        texts = {}
        for r in rows:
            n = r["number"]
            html = book.base.load(s, rp, r["url"], delay)
            meta = book.chapter(html, n)
            if any(meta[k] != r[k] for k in ("body_sha256", "han_chars", "end_marker")):
                raise ValueError(f"metadata changed at {n}")
            body, _ = book.base.extract(html, book.TITLE, n)
            texts[n] = body
            print("VERIFIED", n, meta["han_chars"], flush=True)
    return write_archive(out, report, texts)

def selftest():
    texts = {n: ("測試內容" * 100 + str(n) + "（本章完）")
             for n in range(book.FIRST, book.LAST + 1)}
    report = {"source": book.BOOK, "range": [book.FIRST, book.LAST],
              "status": "PASS", "errors": [], "unverified": [],
              "chapters": [{"number": n, "url": book.BOOK + f"/test{n}",
                            "end_marker": True, "body_sha256": sha(body.encode("utf-8"))}
                           for n, body in texts.items()]}
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        target, manifest = write_archive(out, report, texts)
        assert target.is_file() and len(manifest["chapters"]) == book.COUNT
        for invalid in (dict(texts, **{}), dict(texts)):
            invalid[book.FIRST] = "changed"
            try:
                write_archive(out, report, invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("changed text was accepted")
        try:
            collect(report, out, 2, False)
        except ValueError:
            pass
        else:
            raise AssertionError("rights gate failed")
    print("S6177C_EXPORT_SELFTEST_PASS", flush=True)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--rights-confirmed", action="store_true")
    p.add_argument("--receipt", type=Path)
    p.add_argument("--out", type=Path, default=Path("out/s6177c-export"))
    p.add_argument("--delay", type=float, default=2)
    a = p.parse_args()
    if a.selftest:
        selftest()
    else:
        if not a.rights_confirmed or a.receipt is None:
            p.error("explicit rights confirmation and verified metadata receipt required")
        report = json.loads(a.receipt.read_text(encoding="utf-8"))
        target, manifest = collect(report, a.out, a.delay, a.rights_confirmed)
        print("EXPORT_PASS", len(manifest["chapters"]), manifest["combined_sha256"], target, flush=True)
