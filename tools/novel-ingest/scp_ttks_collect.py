#!/usr/bin/env python3
"""Collect an authorized TTKS book through the existing MED adapter.

No source text is logged. The caller must keep the result private.
Respect robots, request spacing and all access restrictions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import requests

from source_ingest import (
    Chapter, IngestError, USER_AGENT, download_html, fetch_mirror_chapter,
    make_adapter, robots_for_public_source,
)
from fuul_mirrors import analyze_catalog_ranges

BOOK_URL = "https://ttks.tw/novel/chapters/kaijubaoguangshourongwuhekushendunju/index.html"
EXPECTED = set(range(1, 298)) - {21}


def validate_catalog(catalog):
    ordinals = {c.ordinal for c in catalog}
    if len(catalog) != 296 or ordinals != EXPECTED:
        raise IngestError("catalog_changed", "Expected 296 numbered sections, with only author ordinal 21 merged")
    info = analyze_catalog_ranges([asdict(c) for c in catalog], [21])
    if info["gaps_with_merge_claim"] != [21] or info["unexplained_gaps"]:
        raise IngestError("catalog_changed", "The 20-21 merged-title claim no longer matches")
    if len({c.source_id for c in catalog}) != len(catalog):
        raise IngestError("catalog_conflict", "Repeated physical chapter identity")
    return sorted(catalog, key=lambda c: c.ordinal)


def atomic_write(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def validated_body(body):
    chars = len(re.sub(r"\s+", "", body))
    if chars < 400:
        raise IngestError("too_short", "Insufficient chapter text")
    if re.search(r"[\uac00-\ud7af]", body):
        raise IngestError("suspect_encoding", "Hangul detected; chapter requires review")
    return chars


def collect(cfg, root):
    if (cfg["book_url"] != BOOK_URL or cfg["status"] != "requested"
            or cfg["expected_author_last"] != 297
            or cfg["expected_physical_sections"] != 296
            or cfg["merged_author_ordinals"] != [21]
            or not 15 <= cfg["delay_seconds"] <= 120
            or not 60 <= cfg["deadline_seconds"] <= 6000):
        raise ValueError("Invalid collection request")
    root.mkdir(parents=True, exist_ok=False)
    (root / "raw").mkdir()
    report = {"source": "ttks", "book_url": BOOK_URL,
              "expected_sections": 296, "merged_title_claim": [20, 21],
              "status": "in_progress", "chapters": [], "ok_count": 0}
    seen = set()
    started = time.monotonic()

    def flush():
        atomic_write(root / "manifest.json", (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    flush()
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    adapter = make_adapter("ttks", BOOK_URL)
    try:
        robot = robots_for_public_source(session, "ttks", adapter.catalog_url)
        delay = max(float(cfg["delay_seconds"]), float(robot.crawl_delay(USER_AGENT) or 0))
        time.sleep(delay)
        catalog = validate_catalog(adapter.parse_catalog(download_html(session, adapter.catalog_url, "ttks")))
        report["catalog"] = [asdict(c) for c in catalog]
        flush()
        for chapter in catalog:
            if time.monotonic() - started >= cfg["deadline_seconds"]:
                report["stop_reason"] = "run_time_budget"
                break
            row = asdict(chapter)
            try:
                body = fetch_mirror_chapter(adapter, session, robot, chapter, delay)
                chars = validated_body(body)
                raw = (body.strip() + "\n").encode("utf-8")
                digest = hashlib.sha256(raw).hexdigest()
                if digest in seen:
                    raise IngestError("duplicate_body", "Repeated chapter content")
                seen.add(digest)
                name = f"raw/{chapter.ordinal:04d}.txt"
                atomic_write(root / name, raw)
                row.update(status="ok", chars=chars, sha256=digest, raw_file=name)
                report["ok_count"] += 1
            except IngestError as exc:
                row.update(status=exc.status, error=str(exc))
                # All access restrictions stop the source. Never switch host,
                # identity, transport, or rerun to work around a denial.
                if exc.status in {"blocked", "rate_limited", "network_error", "transient_http"}:
                    report["stop_reason"] = exc.status
            report["chapters"].append(row)
            flush()
            print("CHAPTER", chapter.ordinal, row["status"],
                  "SAVED", report["ok_count"], "/ 296", flush=True)
            if report.get("stop_reason"):
                break
    except IngestError as exc:
        report.update(stop_reason=exc.status, error=str(exc))
    finally:
        session.close()
        report["status"] = "complete" if report["ok_count"] == 296 else "partial"
        flush()
    if report["status"] == "complete":
        pieces = []
        for row in report["chapters"]:
            raw = (root / row["raw_file"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise RuntimeError("Stored chapter checksum mismatch")
            pieces.append(f"第{row['ordinal']}章 {row['title']}\n\n" + raw.decode("utf-8").strip())
        atomic_write(root / "combined.txt", ("\n\n".join(pieces) + "\n").encode("utf-8"))
    print("RESULT", json.dumps({"status": report["status"], "saved": report["ok_count"],
                               "expected": 296, "stop_reason": report.get("stop_reason")}), flush=True)
    return 0 if report["status"] == "complete" else 2


def self_test():
    sample = [
        Chapter(n, "示例（20-21章）" if n == 20 else "示例",
                BOOK_URL.replace("index.html", str(n) + ".html"), str(n))
        for n in sorted(EXPECTED)
    ]
    assert len(validate_catalog(sample)) == 296
    try:
        validate_catalog(sample[:-1])
    except IngestError:
        pass
    else:
        raise AssertionError("Incomplete catalogue accepted")
    assert validated_body("正常正文" * 110) == 440
    try:
        validated_body("正常正文" * 110 + "\uac00")
    except IngestError:
        pass
    else:
        raise AssertionError("Corrupt encoding accepted")
    print("Collector offline checks: PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.config or not args.out:
        parser.error("--config and --out are required")
    return collect(json.loads(args.config.read_text(encoding="utf-8")), args.out)


if __name__ == "__main__":
    raise SystemExit(main())
