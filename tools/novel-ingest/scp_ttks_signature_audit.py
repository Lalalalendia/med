"""Metadata-only independent mirror comparison; never save chapter prose."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
import unicodedata
from pathlib import Path

import requests

from source_ingest import (
    IngestError, USER_AGENT, download_html, fetch_mirror_chapter, make_adapter,
    robots_for_public_source,
)

# Context-derived TimoTXT character substitutions; not a proof of restoration.
PAIRS = "놅的 깊了 놇在 놆是 꺶大 눓地 껗上 놊不 놋有 떘下 꿗中 그人 놛他 꿛手 눕出 놖我 누到 늅成 늀就 땣能 떚子 돗它 놚要 꺆力 땤而 꾫巨 눃生 껙口 껣之 녊正 놙只 껩也 놌和 뀪以 뀞心 녦可 꽭天 굛十 녪石 께小 녈打 뇾用 뀘方 땡百 껥已 꿨化 극入 땢同 녤本 눒作 꿯反 늌外 덿主 꿧片 뀙火 놂平 늄令 늁分 껜千 녿右 껧己 꺲工 녡世 꽬夫 꺘三 꾿切 꾉五 뇽叫 눑代 놘由 눂失 눁四 꺳才 꼐及 뀧巴 뎃年 껚山 꺗又 껡亡 냭未 뀗文 괗二 꽮元 꿂日 꿁少 녢古 놀布 뎀市 귷八 뀖六 굜丁 깇九 꽱扎 꿤升 꾬牙 꾊支 녨左 꿀止 녍扔 늂乎 녌功 늵包 꺱土 꼋久 꺅刀 꿵父 꿷今 꿩仇 꼎凡 꿮爪 냬末 늉句 뀔勾 냪幻 꺛干 꼍丸 꾮互 꽗叉 궝七 뀬予 꿰介 녠甘 꼊么 녉巧 뀑丹 꺴寸 꾩匹 꾨尤 뀐欠 뀫允 껛巾 껦弓 꿦仁 꿸凶 늳冬 꿭斤 꿢午 꿻氏 꺵丈 꼌勺 꼇川 꾦犬"
MAP = str.maketrans({p[0]: p[1] for p in PAIRS.split()})


def normal(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text) if c.isalnum()).lower()


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compare(text, ref):
    fixed = text.translate(MAP)
    # Index raw AND tentatively restored windows so anchor matches are not
    # dependent on the inferred substitutions in the original document.
    positions = {}
    for value in (text, fixed):
        for i in range(len(value) - 15):
            key = digest(value[i:i + 16])[:16]
            positions.setdefault(key, set()).add(i)
    anchors = []
    for a in ref["anchors"]:
        hits = positions.get(a["hash64"], set())
        position = min(hits, key=lambda x: (abs(x - a["position"]), x)) if hits else None
        anchors.append({"reference_position": a["position"], "mirror_position": position,
                        "offset": None if position is None else position - a["position"]})
    matches = sum(a["mirror_position"] is not None for a in anchors)
    equal = digest(fixed) == ref["sha256"]
    return {
        "status": "normalized_equal" if equal else "different_or_normalization",
        "reference_length": ref["length"], "mirror_length": len(text),
        "length_delta": len(text) - ref["length"],
        "normalized_sha256_equal": equal, "anchor_matches": matches,
        "anchor_total": len(anchors), "anchors": anchors,
        "hangul_count": len(re.findall(r"[\uac00-\ud7af]", text)),
        "mirror_normalized_sha256": digest(fixed),
    }


def strip_heading(body, chapter):
    lines = body.splitlines()
    if lines and re.fullmatch(r"第\s*\d+\s*章", lines[0].strip()):
        lines = lines[1:]
    value = normal("".join(lines))
    title = normal(f"第{chapter.ordinal}章{chapter.title}")
    if value.translate(MAP).startswith(title):
        value = value[len(title):]
    return value


def self_test(cfg):
    value = normal("一二三四五六七八九十，古老的測試文字繼續。")
    ref = {"length": len(value), "sha256": digest(value),
           "anchors": [{"position": 0, "hash64": digest(value[:16])[:16]}]}
    assert compare(value, ref)["normalized_sha256_equal"]
    extended = compare(value + "新文字", ref)
    assert not extended["normalized_sha256_equal"] and extended["anchor_matches"] == 1
    assert extended["length_delta"] == 3
    assert len(cfg["rows"]) == 32
    assert len({r["chapter"] for r in cfg["rows"]}) == 32
    for r in cfg["rows"]:
        assert len(r["anchors"]) == 6 and re.fullmatch(r"[a-f0-9]{64}", r["sha256"])
        assert all(0 <= a["position"] <= r["length"] - 16 for a in r["anchors"])
        assert all(re.fullmatch(r"[a-f0-9]{16}", a["hash64"]) for a in r["anchors"])


def completed_rows(cfg, previous):
    """Reuse only well-formed successful receipts for this exact reference."""
    if previous is None:
        return {}
    for key in ("book_url", "source_docx_sha256", "normalization"):
        if previous.get(key) != cfg[key]:
            raise ValueError(f"Checkpoint identity mismatch: {key}")
    refs = {r["chapter"]: r for r in cfg["rows"]}
    done = {}
    seen = set()
    for row in previous["rows"]:
        chapter = row["chapter"]
        if chapter in seen or chapter not in refs:
            raise ValueError(f"Invalid checkpoint chapter: {chapter}")
        seen.add(chapter)
        if "anchor_matches" not in row:
            continue
        ref = refs[chapter]
        anchors = row.get("anchors", [])
        if (row.get("reference_length") != ref["length"]
                or row.get("anchor_total") != len(ref["anchors"])
                or len(anchors) != len(ref["anchors"])
                or [a["reference_position"] for a in anchors] !=
                   [a["position"] for a in ref["anchors"]]
                or row["anchor_matches"] != sum(a["mirror_position"] is not None for a in anchors)
                or row.get("length_delta") != row.get("mirror_length", 0) - ref["length"]
                or not re.fullmatch(r"[a-f0-9]{64}", row.get("mirror_normalized_sha256", ""))):
            raise ValueError(f"Invalid completed receipt: {chapter}")
        done[chapter] = row
    return done


def summarize(cfg, rows):
    compared = [r for r in rows if "anchor_matches" in r]
    return {
        "requested": len(cfg["rows"]), "compared": len(compared),
        "normalized_equal": sum(r["normalized_sha256_equal"] for r in compared),
        "all_anchors_match": sum(r["anchor_matches"] == r["anchor_total"] for r in compared),
        "length_equal": sum(r["length_delta"] == 0 for r in compared),
    }


def run(cfg, output, previous=None, min_delay=10.0):
    output.parent.mkdir(parents=True, exist_ok=True)
    done = completed_rows(cfg, previous)
    report = {"book_url": cfg["book_url"], "source_docx_sha256": cfg["source_docx_sha256"],
              "normalization": cfg["normalization"], "rows": list(done.values()),
              "status": "in_progress", "reused_receipts": len(done)}

    def flush():
        report["rows"].sort(key=lambda row: row["chapter"])
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def record(row):
        report["rows"].append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        flush()

    if len(done) == len(cfg["rows"]):
        report["status"] = "complete"
        report["summary"] = summarize(cfg, report["rows"])
        flush()
        print("SUMMARY", json.dumps(report["summary"]), flush=True)
        return 0
    adapter = make_adapter("ttks", cfg["book_url"])
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    flush()
    try:
        robot = robots_for_public_source(session, "ttks", adapter.catalog_url)
        delay = max(min_delay, float(robot.crawl_delay(USER_AGENT) or 0))
        time.sleep(delay)
        catalog = adapter.parse_catalog(download_html(session, adapter.catalog_url, "ttks"))
        lookup = {row.ordinal: row for row in catalog}
        report["catalog_count"] = len(lookup)
        report["catalog_has_21"] = 21 in lookup
        if not lookup:
            raise IngestError("catalog_missing", "No chapter links found")
    except IngestError as e:
        report.update(status="catalog_unavailable", error_status=e.status, error=str(e))
        flush()
        print(json.dumps({"status": report["status"], "error": str(e)}, ensure_ascii=False))
        return 2
    stopped = False
    for ref in cfg["rows"]:
        number = ref["chapter"]
        if number in done:
            continue
        row = {"chapter": number}
        if stopped:
            record(dict(row, status="not_requested_after_block"))
            continue
        chapter = lookup.get(number)
        if chapter is None:
            record(dict(row, status="not_in_catalog"))
            continue
        row["source_id"] = chapter.source_id
        row["source_url"] = chapter.url
        try:
            body = fetch_mirror_chapter(adapter, session, robot, chapter, delay)
            result = compare(strip_heading(body, chapter), ref)
            record(dict(row, **result))
        except IngestError as e:
            record(dict(row, status=e.status, error=str(e)))
            if e.status in {"blocked", "rate_limited"}:
                stopped = True
    report["summary"] = summarize(cfg, report["rows"])
    report["status"] = "complete" if report["summary"]["compared"] == len(cfg["rows"]) else "partial"
    flush()
    print("SUMMARY", json.dumps(report["summary"]), flush=True)
    return 0 if report["status"] == "complete" else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--delay", type=float, default=10.0)
    args = parser.parse_args()
    cfg = json.loads(args.reference.read_text(encoding="utf-8"))
    self_test(cfg)
    previous = json.loads(args.previous.read_text(encoding="utf-8")) if args.previous else None
    done = completed_rows(cfg, previous)
    if args.delay < 10:
        parser.error("--delay must be at least 10 seconds")
    if args.self_test:
        if previous is not None:
            summary = summarize(cfg, list(done.values()))
            assert summary == previous["summary"], "Checkpoint summary mismatch"
            print("Validated checkpoint:", json.dumps(summary))
        print("Signature comparison self-test: PASS")
        return 0
    if not args.output:
        parser.error("--output required")
    return run(cfg, args.output, previous=previous, min_delay=args.delay)


if __name__ == "__main__":
    raise SystemExit(main())
