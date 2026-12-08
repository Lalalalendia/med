#!/usr/bin/env python3
"""Permission-confirmed IXDZS 169023 ZIP export; no access-control bypass."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse
from zipfile import ZIP_DEFLATED, ZipFile

import requests

BOOK = "169023"
TOTAL = 615
INDEX = f"https://ixdzs8.com/read/{BOOK}/"
DOWNLOAD = f"https://down7.ixdzs8.com/{BOOK}.zip"
OUT = Path(f"out/authorized-ixdzs-{BOOK}")
DIGITS = dict(zip("零〇一二两兩三四五六七八九", (0,0,1,2,2,2,3,4,5,6,7,8,9)))
UNITS = {"十": 10, "百": 100, "千": 1000}
HEAD = re.compile(r"^[ \t\u3000\ufeff]*第[ \t]*([0-9０-９零〇一二两兩三四五六七八九十百千]+)[ \t]*章[ \t：:]?([^\n]{0,100})$", re.M)
HAN = re.compile(r"[\u3400-\u9fff]")
MIN_HAN = 200
USER_AGENT = "MedAuthorizedBookExport/1.0 (+https://github.com/Lalalalendia/med)"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ordinal(token):
    if token.isdecimal():
        return int(token)
    if not any(ch in UNITS for ch in token):
        return int("".join(str(DIGITS[ch]) for ch in token))
    total = current = 0
    for ch in token:
        if ch in UNITS:
            total += (current or 1) * UNITS[ch]
            current = 0
        else:
            current = DIGITS[ch]
    return total + current


def decode(raw):
    for encoding in ("utf-8-sig", "utf-16", "gb18030", "big5"):
        if encoding == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        try:
            text = raw.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeError:
            continue
        if HEAD.search(text) and len(HAN.findall(text)) >= MIN_HAN:
            return text, encoding
    raise ValueError("No readable Chinese chapter headings in TXT")


def download():
    with requests.Session() as session:
        session.headers["User-Agent"] = USER_AGENT
        with session.get(DOWNLOAD, timeout=(15, 120), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError(f"Official ZIP HTTP {response.status_code}; no alternate access attempted")
            if urlparse(response.url).netloc != "down7.ixdzs8.com":
                raise ValueError("Unexpected source host")
            buffer = io.BytesIO()
            for chunk in response.iter_content(131072):
                buffer.write(chunk)
                if buffer.tell() > 50 * 1024 * 1024:
                    raise ValueError("Download exceeds 50 MiB")
            return buffer.getvalue()


def extract(raw):
    with ZipFile(io.BytesIO(raw)) as archive:
        files = [f for f in archive.infolist() if not f.is_dir()]
        if sum(f.file_size for f in files) > 80 * 1024 * 1024:
            raise ValueError("Expanded archive exceeds 80 MiB")
        if archive.testzip() is not None:
            raise ValueError("Source archive CRC failure")
        entries = [f for f in files if f.filename.lower().endswith((".txt", ".text"))]
        if len(entries) != 1:
            raise ValueError(f"Expected a single combined TXT, found {len(entries)}; manual review required")
        return decode(archive.read(entries[0]))


def inspect(text, expected=TOTAL):
    matches = list(HEAD.finditer(text))
    records = []
    for i, match in enumerate(matches):
        body = text[match.end():matches[i+1].start() if i+1 < len(matches) else len(text)].strip()
        n = ordinal(match.group(1))
        records.append({"number": n, "heading": match.group(0).strip(),
                        "body": body, "han": len(HAN.findall(body)),
                        "sha256": digest(body.encode("utf-8"))})
    numbers = [r["number"] for r in records]
    counts = Counter(numbers)
    hashes = Counter(r["sha256"] for r in records)
    report = {
        "expected": expected,
        "observed": len(records),
        "missing": sorted(set(range(1, expected+1)) - set(numbers)),
        "repeated_numbers": sorted(n for n, count in counts.items() if count > 1),
        "out_of_range": sorted(set(numbers) - set(range(1, expected+1))),
        "short_chapters": [{"number": r["number"], "han": r["han"]} for r in records if r["han"] < MIN_HAN],
        "duplicate_bodies": [r["number"] for r in records if hashes[r["sha256"]] > 1],
        "strict_order": numbers == list(range(1, expected+1)),
        "total_han": sum(r["han"] for r in records),
        "entries": [{k:v for k,v in r.items() if k != "body"} for r in records],
    }
    report["verified"] = report["strict_order"] and not report["short_chapters"] and not report["duplicate_bodies"]
    return records, report


def publish(records, report, out):
    if not report["verified"]:
        raise ValueError("Source failed chapter count/order/body integrity; review status.json")
    path = out / f"ixdzs-{BOOK}-1-{report['expected']}-cn.zip"
    payloads = {}
    manifest = {"source": INDEX, "title": "美漫之亚魔卓装甲", "author": "迷途陌客",
                "rights_confirmed": True, "source_zip_sha256": report["source_zip_sha256"],
                "chapters": []}
    for r in records:
        name = f"chapters/{r['number']:04d}.txt"
        data = (r["heading"] + "\n\n" + r["body"] + "\n").encode("utf-8")
        payloads[name] = data
        manifest["chapters"].append({"number": r["number"], "file": name, "sha256": digest(data), "han": r["han"]})
    payloads["combined.txt"] = b"\n\n".join(payloads.values())
    manifest["combined_sha256"] = digest(payloads["combined.txt"])
    payloads["manifest.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        for name, data in payloads.items():
            z.writestr(name, data)
    with ZipFile(path) as z:
        if z.testzip() is not None or len(z.namelist()) != len(records)+2:
            raise ValueError("Output archive validation failed")
        for name, data in payloads.items():
            if digest(z.read(name)) != digest(data):
                raise ValueError("Output hash mismatch")
    return {"archive": path.name, "archive_sha256": digest(path.read_bytes()),
            "archive_bytes": path.stat().st_size, "combined_sha256": manifest["combined_sha256"]}


def selftest():
    assert [ordinal(n) for n in ("一", "二十", "一百零一", "六百一十五", "６１５")] == [1,20,101,615,615]
    fixture = "\n".join(f"第{n}章 测试\n" + ("甲乙丙丁测试文本"*40) + str(i) for i,n in enumerate(("一","二","三")))
    records, report = inspect(fixture, 3)
    assert report["verified"] and len(records) == 3
    assert not inspect(fixture.replace("第二章", "第四章"), 3)[1]["verified"]
    assert not inspect(fixture.replace("第三章", "第二章"), 3)[1]["verified"]
    assert not inspect(fixture.replace("甲乙丙丁测试文本"*40, "短"), 3)[1]["verified"]
    duplicate = "\n".join(f"第{n}章 测试\n" + "甲乙丙丁测试文本"*40 for n in (1,2,3))
    assert not inspect(duplicate, 3)[1]["verified"]
    raw = io.BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr("source.txt", fixture.encode("utf-8"))
    extracted, encoding = extract(raw.getvalue())
    assert extracted == fixture and encoding == "utf-8-sig"
    with TemporaryDirectory() as d:
        report["source_zip_sha256"] = digest(raw.getvalue())
        result = publish(records, report, Path(d))
        assert result["archive_bytes"] > 0
    print("OFFLINE_SELFTEST_PASS")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rights-confirmed", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    if args.selftest:
        selftest()
        return
    if not args.rights_confirmed:
        parser.error("Permission confirmation required")
    args.out.mkdir(parents=True, exist_ok=True)
    report = {"source": INDEX, "expected": TOTAL, "verified": False, "completed": False}
    try:
        raw = download()
        report.update(source_zip_sha256=digest(raw), source_zip_bytes=len(raw))
        text, encoding = extract(raw)
        records, audit = inspect(text)
        report.update(audit, encoding=encoding)
        if not report["verified"]:
            raise ValueError("Chapter integrity check failed; inspect diagnostic status")
        report.update(publish(records, report, args.out))
        report["completed"] = True
        print("COMPLETE_VERIFIED", json.dumps({k:v for k,v in report.items() if k != "entries"}, ensure_ascii=False))
    except Exception as exc:
        report.update(error_type=type(exc).__name__, error=str(exc)[:500])
        report["verified"] = False
        raise
    finally:
        (args.out / "status.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        print("AUDIT", json.dumps({k:v for k,v in report.items() if k != "entries"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
