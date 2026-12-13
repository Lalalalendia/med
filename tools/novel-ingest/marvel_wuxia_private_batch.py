#!/usr/bin/env python3
"""Verify the next ten IXDZS story chapters; deliver a plain ZIP only privately.

Public workflow artifacts contain metadata, never chapter text or HTML.
The operator's collection authorization is documented in novels/ixdzs/131016/README.md.
A private Drive destination must be explicitly configured before any archive is written.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

import requests
from bs4 import BeautifulSoup
from chapter_coverage_census import PoliteClient
import marvel_wuxia_probe as probe

BASE = probe.SOURCES["ixdzs"][0]
TARGET = list(range(937, 947))
FIRST, LAST = 948, 968
NAME = "marvel-wuxia-source-0937-0946.zip"
FIELDS = "id,name,mimeType,size,sha256Checksum,parents,shared,driveId,capabilities(canAddChildren)"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def retry(fetch, url):
    for attempt in range(3):
        try:
            return fetch(url)
        except RuntimeError as exc:
            if str(exc) not in {
                "Request failed: ConnectionError", "Request failed: ConnectTimeout",
                "Request failed: ReadTimeout", "Request failed: Timeout",
            } or attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def body_from(html, selector):
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one(selector)
    if root is None:
        raise ValueError("verified selector missing")
    for bad in root.select("script,style,noscript,nav,footer,header,aside,form,iframe,.ad,.ads,.pagination,.chapter-nav"):
        bad.decompose()
    return "\n".join(root.stripped_strings)


def scan(fetch, keep=False):
    probe.catalogue("ixdzs", retry(fetch, BASE))
    rows, files = [], {}
    numbers, hashes = [], set()
    for physical in range(FIRST, LAST + 1):
        url = BASE + f"p{physical}.html"
        try:
            html = retry(fetch, url)
        except FileNotFoundError:
            rows.append({"physical": physical, "status": "physical_not_found"})
            continue
        meta = probe.page("ixdzs", html, url)
        number = meta.get("number")
        row = dict(meta, physical=physical, url=url)
        rows.append(row)
        if number not in TARGET or meta["status"] != "readable":
            if isinstance(number, int) and number > TARGET[-1]:
                break
            continue
        if number in numbers or meta["body_sha256"] in hashes:
            raise ValueError("duplicate target chapter or content")
        if number != TARGET[len(numbers)]:
            raise ValueError("unexpected chapter sequence")
        numbers.append(number)
        hashes.add(meta["body_sha256"])
        if keep:
            body = body_from(html, meta["selector"])
            if digest(body.encode("utf-8")) != meta["body_sha256"]:
                raise ValueError("extraction fingerprint mismatch")
            txt = (meta["title"] + "\n\n" + body + "\n").encode("utf-8")
            raw = html.encode("utf-8")
            txt_name, html_name = f"pages/{physical:04d}.txt", f"html/{physical:04d}.html"
            row.update(text_file=txt_name, html_file=html_name,
                       text_sha256=digest(txt), html_sha256=digest(raw))
            files[txt_name], files[html_name] = txt, raw
        print("VERIFIED", physical, number, meta["han_chars"], flush=True)
        if numbers == TARGET:
            break
    report = {"book": 131016, "source": BASE, "target": TARGET,
              "verified": numbers, "missing": sorted(set(TARGET)-set(numbers)),
              "physical_range": [FIRST, LAST], "pages": rows,
              "status": "complete" if numbers == TARGET else "incomplete"}
    return report, files


def pack(path, report, files):
    if report["verified"] != TARGET:
        raise ValueError("refusing incomplete archive")
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            z.writestr(name, data)
        z.writestr("manifest.json", json.dumps(report, ensure_ascii=False, indent=2))
    with ZipFile(path) as z:
        if z.testzip() is not None or any(x.flag_bits & 1 for x in z.infolist()):
            raise ValueError("plain ZIP verification failed")
        for name, data in files.items():
            if digest(z.read(name)) != digest(data):
                raise ValueError("member hash mismatch")
    return digest(path.read_bytes())


def drive_request(token, method, url, **kwargs):
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = "Bearer " + token
    response = requests.request(method, url, headers=headers,
                                timeout=(15, 90), allow_redirects=False, **kwargs)
    if response.status_code not in (200, 201):
        raise RuntimeError("private Drive request failed: HTTP " + str(response.status_code))
    return response.json()


def check_destination(token, folder):
    if not folder or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for ch in folder):
        raise ValueError("invalid private folder identifier")
    result = drive_request(token, "GET", "https://www.googleapis.com/drive/v3/files/" + folder,
                           params={"fields": FIELDS, "supportsAllDrives": "true"})
    if (result.get("mimeType") != "application/vnd.google-apps.folder"
            or result.get("shared") is not False or result.get("driveId")
            or not result.get("capabilities", {}).get("canAddChildren")):
        raise RuntimeError("destination is not a verified writable private My Drive folder")


def upload(token, folder, archive, sha):
    # A multipart/related upload: credentials are never sent to the novel source.
    boundary = "med_" + uuid.uuid4().hex
    meta = json.dumps({"name": NAME, "mimeType": "application/zip", "parents": [folder]}).encode()
    marker = ("--" + boundary).encode()
    body = (marker + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n" + meta
            + b"\r\n" + marker + b"\r\nContent-Type: application/zip\r\n\r\n"
            + archive.read_bytes() + b"\r\n" + marker + b"--\r\n")
    result = drive_request(token, "POST", "https://www.googleapis.com/upload/drive/v3/files",
                           params={"uploadType": "multipart", "fields": FIELDS},
                           headers={"Content-Type": "multipart/related; boundary=" + boundary},
                           data=body)
    file_id = result.get("id")
    if not file_id:
        raise RuntimeError("Drive upload receipt missing")
    verified = drive_request(token, "GET", "https://www.googleapis.com/drive/v3/files/" + file_id,
                             params={"fields": FIELDS})
    if (verified.get("sha256Checksum") != sha
            or int(verified.get("size", -1)) != archive.stat().st_size
            or folder not in verified.get("parents", [])
            or verified.get("shared") is not False):
        raise RuntimeError("Drive upload receipt could not be verified")


def selftest():
    from unittest.mock import patch
    content = "这是一段合成测试文本。" * 100
    with patch.object(probe, "catalogue", return_value=[{"number": 937}]), \
         patch.object(probe, "ordinal", side_effect=lambda s: int(s.split()[0])):
        def fixture(url):
            if url == BASE:
                return "<title>fixture</title>"
            physical = int(url.split("/p")[-1].split(".")[0])
            return f"<h1>{physical - 11} fixture</h1><article>{content}{physical}</article>"
        report, files = scan(fixture, keep=True)
        assert report["verified"] == TARGET and len(files) == 20
        _, metadata_only = scan(fixture, keep=False)
        assert metadata_only == {}
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / NAME
            assert len(pack(archive, report, files)) == 64
    print("PLAIN_ZIP_SELFTEST_PASS")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--rights-confirmed", action="store_true")
    parser.add_argument("--report", type=Path, default=Path("out/marvel-wuxia-0937-0946/metadata.json"))
    args = parser.parse_args()
    if args.self_test:
        selftest()
        return 0
    if not args.rights_confirmed:
        parser.error("collection authorization required")
    token = os.environ.get("MED_SOURCE_DRIVE_ACCESS_TOKEN", "")
    folder = os.environ.get("MED_SOURCE_DRIVE_FOLDER_ID", "")
    private = bool(token and folder)
    report = {"book": 131016, "target": TARGET, "status": "not_started",
              "delivery": "private_destination_missing"}
    exit_code = 2
    try:
        if private:
            check_destination(token, folder)
            report["delivery"] = "private_destination_verified"
        result, files = scan(PoliteClient(2).get, keep=private)
        report.update(result)
        if result["verified"] == TARGET and private:
            with tempfile.TemporaryDirectory() as root:
                archive = Path(root) / NAME
                sha = pack(archive, result, files)
                report.update(zip_sha256=sha, zip_bytes=archive.stat().st_size,
                              delivery="upload_attempted")
                upload(token, folder, archive, sha)
            report["delivery"] = "verified_private_drive_upload"
            exit_code = 0
        elif not private:
            report["delivery"] = "blocked_private_destination_missing"
            exit_code = 3
    except Exception as exc:
        # Keep public logs strictly metadata-only, including on failure.
        report["error_type"] = type(exc).__name__
        report["status"] = "failed"
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("RESULT", report["status"], report["delivery"],
              len(report.get("verified", [])), flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
