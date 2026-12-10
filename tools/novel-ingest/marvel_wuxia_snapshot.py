#!/usr/bin/env python3
"""Single-pass authorized source snapshot. Keep all pages; analyze later."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZipFile

from bs4 import BeautifulSoup
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from chapter_coverage_census import PoliteClient
import marvel_wuxia_probe as probe

BASE = probe.SOURCES["ixdzs"][0]
FIRST, LAST = 1, 1582
AAD = b"med-ixdzs-131016-snapshot-v1"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def extract(html):
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one("h1") or soup.title
    title = heading.get_text(" ", strip=True) if heading else ""
    for selector in (*probe.SELECTORS, ".content"):
        node = soup.select_one(selector)
        if node is None:
            continue
        for bad in node.select("script,style,noscript,nav,footer,header,aside,form,iframe,.ad,.ads,.pagination,.chapter-nav"):
            bad.decompose()
        body = "\n".join(node.stripped_strings)
        if body.strip():
            return title, body, selector
    return title, "", None


def retry_transient(fetch, url):
    """Retry only temporary network failures; never retry access denials."""
    for attempt in range(3):
        try:
            return fetch(url)
        except RuntimeError as error:
            if str(error) not in (
                "Request failed: ConnectionError",
                "Request failed: ConnectTimeout",
                "Request failed: ReadTimeout",
                "Request failed: Timeout",
            ) or attempt == 2:
                raise
            print("RETRY_NETWORK", attempt + 1, url, flush=True)
            time.sleep(15 * (attempt + 1))


def collect(fetch, out, start=FIRST, end=LAST):
    rows = []
    with ZipFile(out, "w", ZIP_DEFLATED) as z:
        index = fetch(BASE)
        z.writestr("source-index.html", index)
        # Minimal identity check; use the known physical range, not printed ordinals.
        soup = BeautifulSoup(index, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if not any(t in title for t in probe.TITLES):
            raise ValueError("book title mismatch")
        if not any(a in soup.get_text(" ", strip=True) for a in probe.AUTHORS):
            raise ValueError("book author mismatch")
        for p in range(start, end + 1):
            url = BASE + f"p{p}.html"
            row = {"physical": p, "url": url}
            try:
                html = fetch(url)
            except FileNotFoundError as e:
                rows.append(dict(row, status="not_found", error=str(e)))
                print("MISSING", p, flush=True)
                continue
            except Exception as e:
                rows.append(dict(row, status="stopped", error=str(e)[:300]))
                print("STOP", p, type(e).__name__, flush=True)
                break
            raw = html.encode("utf-8")
            name = f"html/{p:04d}.html"
            z.writestr(name, raw)
            row.update(status="saved", html_file=name, html_sha256=sha(raw))
            try:
                title, body, selector = extract(html)
                row.update(title=title, number=probe.ordinal(title), selector=selector)
                if body:
                    text = (title + "\n\n" + body + "\n").encode("utf-8")
                    txt = f"pages/{p:04d}.txt"
                    z.writestr(txt, text)
                    row.update(text_file=txt, text_sha256=sha(text), characters=len(body))
            except Exception as e:
                row["parser_error"] = str(e)[:300]
            rows.append(row)
            print("SAVED", p, row.get("number"), row.get("characters", 0), flush=True)
        saved = sum(r["status"] == "saved" for r in rows)
        report = {"source": BASE, "range": [start, end], "requested": end-start+1,
                  "saved": saved, "visited": len(rows),
                  "status": "complete_snapshot" if saved == end-start+1 else "partial_snapshot",
                  "pages": rows}
        z.writestr("manifest.json", json.dumps(report, ensure_ascii=False, indent=2))
    with ZipFile(out) as z:
        if z.testzip() is not None:
            raise ValueError("ZIP integrity failure")
    return report


def encrypt(src, dest, public_key):
    key = os.urandom(32)
    nonce = os.urandom(12)
    public = serialization.load_pem_public_key(public_key.read_bytes())
    wrapped = public.encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                              algorithm=hashes.SHA256(), label=AAD))
    data = AESGCM(key).encrypt(nonce, src.read_bytes(), AAD)
    with ZipFile(dest, "w", ZIP_DEFLATED) as z:
        z.writestr("wrapped-key.bin", wrapped)
        z.writestr("nonce.bin", nonce)
        z.writestr("ciphertext.bin", data)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--rights-confirmed", action="store_true")
    p.add_argument("--key", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--start", type=int, default=FIRST)
    p.add_argument("--end", type=int, default=LAST)
    a = p.parse_args()
    if not a.rights_confirmed:
        p.error("permission required")
    if not FIRST <= a.start <= a.end <= LAST:
        p.error("invalid physical page range")
    a.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        raw = Path(folder) / "snapshot.zip"
        client = PoliteClient(2)
        report = collect(lambda url: retry_transient(client.get, url), raw, a.start, a.end)
        dest = a.out / "ixdzs-131016-encrypted.zip"
        encrypt(raw, dest, a.key)
    summary = {k: v for k, v in report.items() if k != "pages"}
    summary.update(encrypted_sha256=sha(dest.read_bytes()), bytes=dest.stat().st_size)
    (a.out / "status.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("SNAPSHOT", json.dumps(summary), flush=True)
    raise SystemExit(0 if report["status"] == "complete_snapshot" else 2)
