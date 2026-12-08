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
from urllib.parse import urlparse, urljoin
from zipfile import ZIP_DEFLATED, ZipFile

import requests
from bs4 import BeautifulSoup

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


def download(report):
    """Discover download links from the matching public catalog; use validated HTTPS only."""
    hosts = {"ixdzs8.com", "ixdzs.tw", "ixdzs8.tw", "down7.ixdzs8.com", "down7.ixdzs8.tw"}
    catalog_hosts = ("ixdzs.tw", "ixdzs8.com")
    allowed_paths = {f"/{BOOK}.zip", f"/{BOOK}_tw.zip", f"/{BOOK}_cn.zip"}
    title_forms = ("美漫之亚魔卓装甲", "美漫之亞魔卓裝甲")
    report["catalog_probes"] = []
    report["download_attempts"] = []
    candidates = []
    with requests.Session() as session:
        session.headers["User-Agent"] = USER_AGENT
        for host in catalog_hosts:
            url = f"https://{host}/read/{BOOK}/"
            info = {"url": url}
            report["catalog_probes"].append(info)
            try:
                with session.get(url, timeout=(10, 25), stream=True, allow_redirects=False) as response:
                    info["http"] = response.status_code
                    if response.status_code != 200:
                        continue
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > 5*1024*1024:
                            raise ValueError("Catalog too large")
                soup = BeautifulSoup(bytes(data), "html.parser")
                page_heading = " ".join(x.get_text(" ", strip=True) for x in soup.select("title,h1,h2"))
                if not any(t in page_heading for t in title_forms):
                    info["title_match"] = False
                    continue
                info["title_match"] = True
                chapters = {}
                linked = []
                for a in soup.select("a[href]"):
                    target = urljoin(url, a["href"])
                    u = urlparse(target)
                    if u.scheme != "https" or u.netloc not in hosts:
                        continue
                    if u.path in allowed_paths:
                        linked.append(target)
                    if re.fullmatch(rf"/read/{BOOK}/p\d+\.html", u.path):
                        heading = a.get_text(" ", strip=True)
                        m = HEAD.match(heading)
                        if m:
                            chapters[u.path] = ordinal(m.group(1))
                nums = list(chapters.values())
                info.update(catalog_numbered_links=len(nums),
                            catalog_missing=sorted(set(range(1,TOTAL+1))-set(nums)),
                            catalog_repeated=sorted(n for n,v in Counter(nums).items() if v>1),
                            linked_downloads=list(dict.fromkeys(linked)))
                candidates.extend(linked)
                # Same official host and URL convention previously verified for IXDZS books.
                # Only try the conventional URL after matching this book's public catalog.
                if host == "ixdzs.tw":
                    candidates.append(f"https://down7.ixdzs8.tw/{BOOK}_tw.zip")
                else:
                    candidates.append(DOWNLOAD)
            except (requests.RequestException, ValueError) as exc:
                info["error"] = str(exc)[:400]
        for url in dict.fromkeys(candidates):
            info = {"url": url}
            report["download_attempts"].append(info)
            try:
                with session.get(url, timeout=(15, 120), stream=True, allow_redirects=False) as response:
                    info["http"] = response.status_code
                    if response.status_code != 200:
                        continue
                    if urlparse(response.url).netloc not in hosts:
                        raise ValueError("Unexpected source host")
                    buffer = io.BytesIO()
                    for chunk in response.iter_content(131072):
                        buffer.write(chunk)
                        if buffer.tell() > 50*1024*1024:
                            raise ValueError("Download exceeds 50 MiB")
                    raw = buffer.getvalue()
                    if not raw.startswith(b"PK"):
                        info["error"] = "Not a ZIP"
                        continue
                    report["download_url"] = url
                    return raw
            except (requests.RequestException, ValueError) as exc:
                info["error"] = str(exc)[:400]
    raise RuntimeError("No matching official ZIP available with valid TLS; see catalog and download diagnostics")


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


def normalize_known_typo(records, report, expected=TOTAL):
    """Only the independently corroborated chapter-313/331 typo is allowed."""
    if report["verified"]:
        return records, report
    if expected != 615 or len(records) != expected:
        return records, report
    observed = [r["number"] for r in records]
    wanted = list(range(1, expected+1))
    known = wanted.copy()
    known[312] = 331
    if (observed != known or report["short_chapters"] or report["duplicate_bodies"]):
        return records, report
    entry = records[312]
    original = entry["heading"]
    if not any(t in original for t in ("客厅中的黑影", "客廳中的黑影")):
        return records, report
    if not any(t in records[330]["heading"] for t in ("自杀小队", "自殺小隊")):
        return records, report
    entry["original_number"] = entry["number"]
    entry["original_heading"] = original
    entry["number"] = 313
    entry["heading"] = HEAD.sub(lambda m: "第313章 " + m.group(2).strip(), original, count=1)
    if entry["heading"] == original:
        raise ValueError("Known typo normalization did not change heading")
    report["source_strict_order"] = report["strict_order"]
    report["source_missing"] = report["missing"]
    report["source_repeated_numbers"] = report["repeated_numbers"]
    report["normalizations"] = [{
        "position": 313, "source_number": 331, "normalized_number": 313,
        "source_heading": original, "normalized_heading": entry["heading"],
        "body_sha256": entry["sha256"],
        "independent_catalogue": "https://www.readnovel.com/bookquery/peqbmimisk"
    }]
    report["entries"] = [{k:v for k,v in r.items() if k != "body"} for r in records]
    report["strict_order"] = [r["number"] for r in records] == wanted
    report["missing"] = []
    report["repeated_numbers"] = []
    report["verified"] = report["strict_order"]
    return records, report


def publish(records, report, out):
    if not report["verified"]:
        raise ValueError("Source failed chapter count/order/body integrity; review status.json")
    path = out / f"ixdzs-{BOOK}-1-{report['expected']}-cn.zip"
    payloads = {}
    manifest = {"source": INDEX, "title": "美漫之亚魔卓装甲", "author": "迷途陌客",
                "rights_confirmed": True, "source_zip_sha256": report["source_zip_sha256"],
                "normalizations": report.get("normalizations", []), "chapters": []}
    for r in records:
        name = f"chapters/{r['number']:04d}.txt"
        data = (r["heading"] + "\n\n" + r["body"] + "\n").encode("utf-8")
        payloads[name] = data
        manifest["chapters"].append({"number": r["number"], "file": name, "sha256": digest(data), "body_sha256": r["sha256"], "han": r["han"],
                                     "source_number": r.get("original_number", r["number"]),
                                     "source_heading": r.get("original_heading", r["heading"])})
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
    # Synthetic full-length source with the one documented typo.
    typo_fixture = "\n".join(
        f"第{331 if n == 313 else n}章 "
        + ("客廳中的黑影" if n == 313 else "自殺小隊VS少年泰坦" if n == 331 else "測試")
        + "\n" + "甲乙丙丁測試文本"*40 + str(n)
        for n in range(1, TOTAL+1)
    )
    rr, ar = inspect(typo_fixture)
    assert not ar["verified"]
    original_hash = rr[312]["sha256"]
    rr, ar = normalize_known_typo(rr, ar)
    assert ar["verified"] and rr[312]["number"] == 313 and rr[312]["sha256"] == original_hash
    assert rr[312]["original_number"] == 331 and rr[330]["number"] == 331
    rr, ar = inspect(typo_fixture.replace("客廳中的黑影", "其他標題"))
    assert not normalize_known_typo(rr, ar)[1]["verified"]
    rr, ar = inspect(typo_fixture.replace("第314章", "第315章"))
    assert not normalize_known_typo(rr, ar)[1]["verified"]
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
        raw = download(report)
        report.update(source_zip_sha256=digest(raw), source_zip_bytes=len(raw))
        text, encoding = extract(raw)
        records, audit = inspect(text)
        records, audit = normalize_known_typo(records, audit)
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
