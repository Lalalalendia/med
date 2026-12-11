#!/usr/bin/env python3
"""Public-page novel ingest. No credentials, paywall bypass, or browser evasion.

A source adapter discovers the canonical chapter sequence. Every requested
ordinal receives an explicit receipt; only validated bodies become RAW files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

from fuul_mirrors import (MIRRORS, book_id as mirror_book_id, chapter_id as mirror_chapter_id,
                          catalog_url as mirror_catalog_url, extract_mirror_body,
                          next_physical_page, without_query, analyze_catalog_ranges,
                          ttks_catalog_links)

HOSTS = {
    "royalroad": frozenset({"www.royalroad.com", "royalroad.com"}),
    "webnovel": frozenset({"www.webnovel.com", "webnovel.com"}),
    "uukanshu": frozenset({"uukanshu.cc"}),
    **{key: frozenset({profile.host, "www." + profile.host}) for key, profile in MIRRORS.items()},
}
USER_AGENT = "NovelSourceIngest/1.0 (public chapter pages; no authentication)"
NUMBERED_TITLE = re.compile(r"^\s*(?:chapter\s*)?(\d{1,5})\s*(?:[-:.\u2013\u2014]\s*|\s+)(\S.*?)\s*$", re.I)
BLOCK_PATTERNS = (
    "just a moment", "verify you are human", "checking your browser",
    "captcha", "access denied", "enable javascript and cookies",
    "chapter is locked", "unlock this chapter", "purchase this chapter",
    "login to read", "log in to read",
    "正在验证浏览器", "正在驗證瀏覽器",
)


class IngestError(Exception):
    def __init__(self, status: str, message: str):
        self.status = status
        super().__init__(message)


def validate_url(url: str, source: str) -> str:
    """Restrict all network requests, including discovered links, to trusted HTTPS hosts."""
    if source not in HOSTS:
        raise ValueError(f"Unsupported source: {source}")
    p = urlsplit(url)
    if (p.scheme != "https" or p.hostname not in HOSTS[source]
            or p.username or p.password or p.port not in (None, 443)
            or not p.path.startswith("/")):
        raise ValueError(f"Unsafe or unsupported {source} URL: {url}")
    return url


def source_book_id(url: str, source: str) -> str:
    p = urlsplit(validate_url(url, source))
    if source in MIRRORS:
        result = mirror_book_id(source, p.path)
        if result is None:
            raise ValueError(f"Not a {source} book URL: {url}")
        return result
    if source == "royalroad":
        match = re.match(r"^/fiction/(\d+)(?:/|$)", p.path)
    elif source == "uukanshu":
        match = re.match(r"^/book/(\d+)(?:/|$)", p.path)
    else:
        match = re.match(r"^/book/(?:[^/]*_)?(\d{6,})(?:/|$)", p.path)
    if not match:
        raise ValueError(f"Not a {source} book URL: {url}")
    return match.group(1)


def chapter_identity(url: str, source: str, expected_book_id: str) -> str | None:
    p = urlsplit(validate_url(url, source))
    if source in MIRRORS:
        return mirror_chapter_id(source, p.path, expected_book_id)
    if source == "royalroad":
        m = re.match(r"^/fiction/(\d+)/(?:[^/]+/)?chapter/(\d+)(?:/|$)", p.path)
    elif source == "uukanshu":
        m = re.match(r"^/book/(\d+)/(\d+)\.html$", p.path)
    else:
        m = re.match(r"^/book/(?:[^/]*_)?(\d{6,})/[^/]+_(\d{8,})(?:/|$)", p.path)
    if not m or m.group(1) != expected_book_id:
        return None
    return m.group(2)


def normalize_body(value: str) -> str:
    lines = [re.sub(r"[\t \u00a0]+", " ", x).strip()
             for x in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    result: list[str] = []
    blank = False
    for line in lines:
        if not line:
            if result and not blank:
                result.append("")
            blank = True
        else:
            result.append(line)
            blank = False
    return "\n".join(result).strip()


@dataclass(frozen=True)
class Chapter:
    ordinal: int
    title: str
    url: str
    source_id: str


class PublicHtmlAdapter:
    catalog_selectors: tuple[str, ...] = ()
    content_selectors: tuple[str, ...] = ()

    def __init__(self, source: str, book_url: str):
        self.source = source
        self.book_url = validate_url(book_url, source)
        self.book_id = source_book_id(book_url, source)

    def parse_catalog(self, html: str) -> list[Chapter]:
        soup = BeautifulSoup(html, "html.parser")
        candidates = []
        for selector in self.catalog_selectors:
            candidates.extend(soup.select(selector))
        if not candidates:
            # Fallback is still constrained to same-book, numbered chapter URLs.
            candidates = soup.select("a[href]")
        found: dict[int, Chapter] = {}
        for link in candidates:
            href = link.get("href")
            if not href:
                continue
            url = urljoin(self.book_url, href)
            try:
                chapter_id = chapter_identity(url, self.source, self.book_id)
            except ValueError:
                continue
            if not chapter_id:
                continue
            label = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
            m = NUMBERED_TITLE.match(label)
            if not m:
                # Auxiliary/glossary and unnumbered entries are not story chapters.
                continue
            number = int(m.group(1))
            title = m.group(2).strip()
            if number < 1 or not title:
                continue
            # Contents tables can expose numeric comment/view links.
            # Counts must never be interpreted as chapter ordinals.
            if re.fullmatch(r"\d+\s+(?:comments?|views?|reviews?|likes?|replies)", label, re.I):
                continue
            if self.source == "royalroad":
                parts = urlsplit(url).path.split("/chapter/", 1)[-1].split("/")
                slug = parts[1] if len(parts) > 1 else ""
                slug_number = re.match(r"^(\d{1,5})(?:[-_]|$)", slug)
                if slug_number and int(slug_number.group(1)) != number:
                    continue
            candidate = Chapter(number, title, url, chapter_id)
            prior = found.get(number)
            if prior and prior.source_id != chapter_id:
                raise IngestError(
                    "catalog_conflict",
                    f"Chapter {number} conflict: {prior.title!r} {prior.url} vs {title!r} {url}",
                )
            # Prefer a descriptive title when the same chapter has duplicate anchors.
            if prior is None or len(candidate.title) > len(prior.title):
                found[number] = candidate
        return [found[n] for n in sorted(found)]

    def parse_body(self, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for selector in self.content_selectors:
            node = soup.select_one(selector)
            if not node:
                continue
            # Deliberately no body fallback: a 200 login/error page is not a chapter.
            for junk in node.select(
                "script,style,noscript,iframe,svg,nav,header,footer,form,button,"
                ".author-note,.author-note-portlet,.chapter-nav,.advertisement,"
                ".comments,.chapter-comments,.spoiler-toggle"
            ):
                junk.decompose()
            return normalize_body(node.get_text("\n", strip=True))
        low = soup.get_text(" ", strip=True).lower()
        if any(marker in low for marker in BLOCK_PATTERNS):
            raise IngestError("blocked", "Login, anti-bot, or locked content")
        raise IngestError("missing_body", "No recognised chapter content container")


class RoyalRoadAdapter(PublicHtmlAdapter):
    catalog_selectors = ("#chapters a[href]", ".chapter-row a[href]")
    content_selectors = (".chapter-content", ".chapter-inner.chapter-content")


class WebNovelAdapter(PublicHtmlAdapter):
    catalog_selectors = (
        ".volume-list a[href]", ".chapter-list a[href]", ".cha-list a[href]",
        ".chapter-item a[href]", ".volume a[href]",
    )
    content_selectors = ("#chapterContent", ".cha-content", ".chapter-content")


CHINESE_CHAPTER_TITLE = re.compile(
    r"^\s*第\s*([零〇一二三四五六七八九十百千\d]+)\s*章\s*(.*?)\s*$"
)
CHINESE_DIGITS = {ch: i for i, ch in enumerate("零一二三四五六七八九")}
CHINESE_DIGITS["〇"] = 0
CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000}


def parse_chinese_chapter_number(value: str) -> int | None:
    if value.isdecimal():
        return int(value)
    total = 0
    digit = 0
    for char in value:
        if char in CHINESE_DIGITS:
            digit = CHINESE_DIGITS[char]
        elif char in CHINESE_UNITS:
            total += (digit or 1) * CHINESE_UNITS[char]
            digit = 0
        else:
            return None
    return total + digit


def robots_for_public_source(session: requests.Session, source: str, url: str) -> RobotFileParser | None:
    """Fail closed if the new Chinese source disallows automated fetching."""
    if source != "uukanshu" and source not in MIRRORS:
        return None
    robots_url = urljoin(validate_url(url, source), "/robots.txt")
    try:
        response = session.get(robots_url, timeout=20, allow_redirects=False)
    except requests.RequestException as exc:
        raise IngestError("blocked", f"robots.txt unavailable: {type(exc).__name__}") from exc
    robot = RobotFileParser()
    if response.status_code in (404, 410):
        robot.parse(["User-agent: *", "Allow: /"])
    elif response.status_code == 200 and "<html" not in response.text[:800].lower():
        robot.parse(response.text.splitlines())
    else:
        raise IngestError("blocked", f"robots.txt unavailable: HTTP {response.status_code}")
    if not robot.can_fetch(USER_AGENT, url):
        raise IngestError("blocked", "robots.txt disallows source catalog")
    return robot


class UUKanshuAdapter(PublicHtmlAdapter):
    """Catalog identity derives from Chinese chapter labels, not link position."""
    content_selectors = ("div.content", "#content", ".content")

    def parse_catalog(self, html: str) -> list[Chapter]:
        soup = BeautifulSoup(html, "html.parser")
        found: dict[int, Chapter] = {}
        for link in soup.select("a[href]"):
            url = urljoin(self.book_url, link["href"])
            try:
                source_id = chapter_identity(url, self.source, self.book_id)
            except ValueError:
                continue
            if not source_id:
                continue
            label = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
            match = CHINESE_CHAPTER_TITLE.match(label)
            if not match:
                continue
            ordinal = parse_chinese_chapter_number(match.group(1))
            if ordinal is None or ordinal < 1:
                continue
            title = match.group(2).strip() or f"第{ordinal}章"
            item = Chapter(ordinal, title, url, source_id)
            prior = found.get(ordinal)
            if prior and prior.source_id != source_id:
                raise IngestError(
                    "catalog_conflict",
                    f"Chapter {ordinal} has conflicting source IDs {prior.source_id}/{source_id}",
                )
            if prior is None or len(item.title) > len(prior.title):
                found[ordinal] = item
        return [found[n] for n in sorted(found)]

    def parse_body(self, html: str) -> str:
        if any(marker in html[:12000] for marker in ("正在验证浏览器", "正在驗證瀏覽器")):
            raise IngestError("blocked", "Chinese browser verification challenge")
        body = super().parse_body(html)
        cjk_chars = len(re.findall(r"[\u3400-\u9fff]", body))
        if cjk_chars < 180:
            raise IngestError("too_short", f"Only {cjk_chars} Chinese characters")
        return body


class ChinaMirrorAdapter(PublicHtmlAdapter):
    """FUUL-derived TOC and chapter profiles, with MED's strict URL boundary."""

    @property
    def catalog_url(self) -> str:
        return mirror_catalog_url(self.source, self.book_url, self.book_id)

    def parse_catalog(self, html: str) -> list[Chapter]:
        soup = BeautifulSoup(html, "html.parser")
        found: dict[int, Chapter] = {}
        ids: dict[str, int] = {}
        if self.source == "ttks":
            links, layout = ttks_catalog_links(html, self.catalog_url, self.book_id)
            self.catalog_layout = {"method": layout, "physical_records": len(links),
                                   "unnumbered_records": []}
            groups = [links]
        else:
            groups = [soup.select(selector) for selector in MIRRORS[self.source].catalog_selectors]
        for group in groups:
            for link in group:
                url = without_query(urljoin(self.catalog_url, str(link.get("href") or "")))
                try:
                    source_id = chapter_identity(url, self.source, self.book_id)
                except ValueError:
                    continue
                label = " ".join(link.stripped_strings).strip()
                match = CHINESE_CHAPTER_TITLE.match(label)
                if not source_id or not match:
                    if source_id and self.source == "ttks":
                        self.catalog_layout["unnumbered_records"].append(
                            {"title": label, "url": url, "source_id": source_id})
                    continue
                number = parse_chinese_chapter_number(match.group(1))
                if number is None or not 1 <= number <= 100000:
                    continue
                title = match.group(2).strip() or f"第{number}章"
                prior = found.get(number)
                if ((prior and prior.source_id != source_id)
                        or (source_id in ids and ids[source_id] != number)):
                    raise IngestError("catalog_conflict", f"Conflicting chapter identity: {number}")
                found[number] = Chapter(number, title, url, source_id)
                ids[source_id] = number
            if found:
                break
        if not found and any(marker in soup.get_text(" ", strip=True).lower()
                             for marker in BLOCK_PATTERNS):
            raise IngestError("blocked", "Catalog access restricted")
        return [found[n] for n in sorted(found)]

    def parse_body(self, html: str) -> str:
        body = extract_mirror_body(self.source, html)
        if body is None or not body.strip():
            visible = BeautifulSoup(html, "html.parser").get_text(" ", strip=True).lower()
            if any(marker in visible for marker in BLOCK_PATTERNS):
                raise IngestError("blocked", "Chapter access restricted")
            raise IngestError("missing_body", "No non-empty recognised chapter body")
        if any(marker in body.lower() for marker in BLOCK_PATTERNS):
            raise IngestError("blocked", "Chapter access restricted")
        return normalize_body(body)


def make_adapter(source: str, book_url: str) -> PublicHtmlAdapter:
    classes = {"royalroad": RoyalRoadAdapter, "webnovel": WebNovelAdapter,
               "uukanshu": UUKanshuAdapter}
    if source in MIRRORS:
        return ChinaMirrorAdapter(source, book_url)
    if source not in classes:
        raise ValueError(f"Unknown source: {source}")
    return classes[source](source, book_url)


def download_html(session: requests.Session, url: str, source: str) -> str:
    validate_url(url, source)
    try:
        response = session.get(url, timeout=30, allow_redirects=False)
    except requests.RequestException as exc:
        raise IngestError("network_error", f"{type(exc).__name__}: {exc}") from exc
    # Never follow a redirect to login, another domain, or an anti-bot gate.
    if 300 <= response.status_code < 400:
        raise IngestError("blocked", f"HTTP redirect {response.status_code} (not followed)")
    if source in MIRRORS and response.status_code == 429:
        raise IngestError("rate_limited", "HTTP 429; stop this run and respect Retry-After: "
                          + str(response.headers.get("Retry-After", "unspecified")))
    if source in MIRRORS and response.status_code in (500, 502, 503, 504):
        raise IngestError("transient_http", f"HTTP {response.status_code}")
    if response.status_code in (401, 402, 403, 429, 451):
        raise IngestError("blocked", f"HTTP {response.status_code}")
    if response.status_code != 200:
        raise IngestError("http_error", f"HTTP {response.status_code}")
    if "html" not in response.headers.get("content-type", "").lower():
        raise IngestError("invalid_response", "Expected HTML response")
    if (source == "uukanshu" or source in MIRRORS) and hasattr(response, "apparent_encoding"):
        response.encoding = response.apparent_encoding or response.encoding or "utf-8"
    return response.text


def fetch_mirror_chapter(adapter, session, robot, chapter, delay):
    """Collect verified physical pages without crossing the chapter boundary."""
    current_url = chapter.url
    parts = []
    for _ in range(MIRRORS[adapter.source].max_pages):
        validate_url(current_url, adapter.source)
        if not robot.can_fetch(USER_AGENT, current_url):
            raise IngestError("blocked", "robots.txt disallows chapter page")
        time.sleep(delay)
        html = download_html(session, current_url, adapter.source)
        body = adapter.parse_body(html)
        if body in parts:
            raise IngestError("duplicate_page", "Repeated physical page")
        parts.append(body)
        try:
            next_url = next_physical_page(adapter.source, chapter.url, current_url, html)
        except ValueError as exc:
            raise IngestError("incomplete_pagination", str(exc)) from exc
        if next_url is None:
            return "\n\n".join(parts)
        current_url = next_url
    raise IngestError("incomplete_pagination", "Physical-page limit reached")


def collect_mirror_range(adapter, session, robot, lookup, start, end, out_dir, delay, min_chars):
    """FUUL pending-only passes, bounded for CI; keep explicit receipts for gaps.

    Retry transient network/5xx failures only. Do not retry access denials or
    switch transports to get past them. A 429 stops further domain requests.
    """
    rows = {}
    pending = []
    for number in range(start, end + 1):
        chapter = lookup.get(number)
        if chapter is None:
            rows[number] = {"ordinal": number, "status": "missing_from_catalog"}
        else:
            rows[number] = {**asdict(chapter), "attempts": 0, "status": "pending"}
            pending.append(number)
    stopped = False
    for pass_no in range(3):
        if not pending or stopped:
            break
        remaining = []
        dynamic = 0.0
        for number in pending:
            row = rows[number]
            if stopped:
                if row["status"] == "pending":
                    row.update(status="deferred", error="Domain access restricted in this run")
                continue
            row["attempts"] += 1
            try:
                body = fetch_mirror_chapter(adapter, session, robot, lookup[number],
                                            delay + pass_no * 1.0 + dynamic)
                chars = len(re.sub(r"\s+", "", body))
                if chars < min_chars:
                    raise IngestError("too_short", f"Only {chars} non-whitespace chars")
                if re.search(r"[\uac00-\ud7af]", body):
                    raise IngestError("suspect_encoding", "Hangul detected in Chinese source; review required")
                raw_file = f"raw/{number:04d}.txt"
                raw = (body + "\n").encode("utf-8")
                (out_dir / raw_file).write_bytes(raw)
                row.pop("error", None)
                row.update(status="ok", chars=chars, sha256=hashlib.sha256(raw).hexdigest(),
                           raw_file=raw_file)
                dynamic = max(0.0, dynamic - 1.0)
            except IngestError as exc:
                row.update(status=exc.status, error=str(exc))
                if exc.status in ("network_error", "transient_http"):
                    remaining.append(number)
                    dynamic = min(12.0, dynamic + 1.0)
                if exc.status in ("rate_limited", "blocked"):
                    stopped = True
            except OSError as exc:
                row.update(status="write_error", error=str(exc))
        pending = remaining
        if pending and not stopped and pass_no < 2:
            time.sleep(3)
    return [rows[n] for n in range(start, end + 1)]


def run_ingest(
    *, source: str, book_url: str, start: int, end: int, out_dir: Path,
    delay: float = 1.5, min_chars: int = 400, catalog_only: bool = False,
    book_key: str = "untitled", rulate_url: str = "", notion_book_url: str = "",
    session: requests.Session | None = None,
) -> dict:
    range_limit = 200 if source == "uukanshu" or source in MIRRORS else 30
    if start < 1 or end < start or end - start + 1 > range_limit:
        raise ValueError(f"Invalid range (1..{range_limit} chapters per run)")
    if delay < 0.5 or min_chars < 100:
        raise ValueError("Delay must be >= 0.5s and min_chars >= 100")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", book_key):
        raise ValueError("book_key must be a lowercase ASCII slug")
    adapter = make_adapter(source, book_url)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError("Output directory must be empty; stale RAW is unsafe")
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = out_dir / "raw"
    raw_dir.mkdir()
    session = session or requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en,en-US;q=0.9"})
    rows: list[dict] = []
    catalog: list[Chapter] = []
    error: str | None = None
    catalog_error: str | None = None

    robot = None
    try:
        catalog_target = adapter.catalog_url if isinstance(adapter, ChinaMirrorAdapter) else adapter.book_url
        robot = robots_for_public_source(session, source, catalog_target)
        if source in MIRRORS:
            delay = max(delay, MIRRORS[source].min_delay, float(robot.crawl_delay(USER_AGENT) or 0))
            time.sleep(delay)
        html = download_html(session, catalog_target, source)
        catalog = adapter.parse_catalog(html)
        if not catalog:
            raise IngestError("catalog_missing", "No numbered same-book chapter links")
    except IngestError as exc:
        catalog_error = exc.status
        error = str(exc)

    if robot is not None:
        delay = max(delay, float(robot.crawl_delay(USER_AGENT) or 0))
    lookup = {item.ordinal: item for item in catalog}
    numbers = set(lookup)
    missing_in_catalog = [n for n in range(1, max(numbers) + 1) if n not in numbers] if numbers else []
    catalog_ranges = analyze_catalog_ranges(
        [asdict(item) for item in catalog], missing_in_catalog
    ) if source in MIRRORS else None
    if catalog and not catalog_only and source in MIRRORS:
        rows = collect_mirror_range(adapter, session, robot, lookup, start, end, out_dir, delay, min_chars)
        # No successful receipt or RAW file is created for a title-only claim.
        claimed_gaps = set(catalog_ranges["gaps_with_merge_claim"])
        for row in rows:
            if row["status"] == "missing_from_catalog" and row["ordinal"] in claimed_gaps:
                row.update(status="merged_title_unverified",
                           error="Author title claims a combined chapter; content completeness unverified")
    elif catalog and not catalog_only:
        for ordinal in range(start, end + 1):
            chapter = lookup.get(ordinal)
            if not chapter:
                rows.append({"ordinal": ordinal, "status": "missing_from_catalog"})
                continue
            item = asdict(chapter)
            try:
                if robot and not robot.can_fetch(USER_AGENT, chapter.url):
                    raise IngestError("blocked", "robots.txt disallows this chapter")
                html = download_html(session, chapter.url, source)
                body = adapter.parse_body(html)
                chars = len(re.sub(r"\s+", "", body))
                if chars < min_chars:
                    raise IngestError("too_short", f"Only {chars} non-whitespace chars")
                raw_file = f"raw/{ordinal:04d}.txt"
                (out_dir / raw_file).write_text(body + "\n", encoding="utf-8")
                item.update(status="ok", chars=chars,
                            sha256=hashlib.sha256((body + "\n").encode("utf-8")).hexdigest(),
                            raw_file=raw_file)
            except IngestError as exc:
                item.update(status=exc.status, error=str(exc))
            except OSError as exc:
                item.update(status="write_error", error=str(exc))
            rows.append(item)
            if ordinal < end:
                time.sleep(delay)

    # Preserve the established RoyalRoad/WebNovel batch semantics:
    # Chinese full-book export adds a stricter exact-duplicate gate only there.
    if source == "uukanshu" or source in MIRRORS:
        known_hashes: dict[str, int] = {}
        for row in rows:
            if row.get("status") != "ok":
                continue
            prior = known_hashes.get(row["sha256"])
            if prior is not None:
                row["status"] = "duplicate_body"
                row["error"] = f"Exact duplicate of chapter {prior}"
            else:
                known_hashes[row["sha256"]] = row["ordinal"]

    successful = [row for row in rows if row["status"] == "ok"]
    failures = [row for row in rows if row["status"] != "ok"]
    if catalog_error:
        status = "BLOCKED" if catalog_error in ("blocked", "rate_limited") else "CATALOG_ERROR"
    elif catalog_only:
        status = "CATALOG_ONLY"
    elif failures:
        status = "PARTIAL"
    else:
        status = "PASS"

    manifest = {
        "schema_version": 1, "book_key": book_key, "source": source,
        "book_url": adapter.book_url, "book_id": adapter.book_id,
        "rulate_url": rulate_url or None, "notion_book_url": notion_book_url or None,
        "requested": {"start": start, "end": end},
        "catalog_count": len(catalog), "catalog_gaps": missing_in_catalog,
        "catalog_error": catalog_error, "catalog_error_message": error,
        "catalog": [asdict(x) for x in catalog],
        "status": status, "ok_count": len(successful),
        "failed_count": len(failures), "chapters": rows,
    }
    if catalog_ranges is not None:
        manifest["catalog_numbering"] = catalog_ranges
    if source == "ttks" and hasattr(adapter, "catalog_layout"):
        manifest["catalog_layout"] = adapter.catalog_layout
    # Handoff is a receipt, NOT a Notion sync or a translation completion claim.
    handoff = {
        "schema_version": 1, "book_key": book_key,
        "notion_book_url": notion_book_url or None,
        "rulate_url": rulate_url or None,
        "source_language": "zh" if source == "uukanshu" or source in MIRRORS else "en",
        "source": source, "source_book_url": adapter.book_url,
        "ingest_status": status, "notion_sync": "not_performed",
        "ready_for_review": status == "PASS",
        "chapters": [
            {"ordinal": r["ordinal"], "title": r["title"],
             "source_url": r["url"], "raw_file": r["raw_file"],
             "sha256": r["sha256"], "chars": r["chars"],
             "ru_verified": False, "ru_status": "unverified"}
            for r in successful
        ],
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "handoff.json").write_text(
        json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Novel source ingest", "", f"- Book: {book_key}", f"- Platform: {source}",
        f"- Book URL: {adapter.book_url}", f"- Catalog entries: {len(catalog)}",
        f"- Catalog gaps: {missing_in_catalog}", f"- Requested: {start}-{end}",
        f"- Status: **{status}**", f"- Verified RAW: {len(successful)}/{len(rows) if rows else end - start + 1}",
        "- Notion synchronization: **NOT PERFORMED**", "",
    ]
    if catalog_ranges is not None:
        lines.extend([
            f"- Gaps claimed by merged titles (text unverified): {catalog_ranges['gaps_with_merge_claim']}",
            f"- Unexplained catalog gaps: {catalog_ranges['unexplained_gaps']}",
        ])
    if error:
        lines.append(f"- Catalog error: {catalog_error}: {error}")
    if failures:
        lines += ["## Failed chapters"] + [
            f"- {row['ordinal']}: {row['status']} {row.get('error', '')}" for row in failures
        ]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    # A combined TXT is created only for a complete, unique, gapless corpus.
    if ((source == "uukanshu" or source in MIRRORS) and status == "PASS" and not missing_in_catalog
            and start == 1 and end == len(catalog)):
        pieces = []
        for row in sorted(successful, key=lambda x: x["ordinal"]):
            body = (out_dir / row["raw_file"]).read_text(encoding="utf-8").strip()
            pieces.append(f"第{row['ordinal']}章 {row['title']}\n\n{body}")
        (out_dir / "combined.txt").write_text(
            "\n\n".join(pieces) + "\n", encoding="utf-8"
        )
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", required=True, choices=sorted(HOSTS))
    ap.add_argument("--book-url", required=True)
    ap.add_argument("--book-key", default="untitled")
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=5)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--min-chars", type=int, default=400)
    ap.add_argument("--rulate-url", default="")
    ap.add_argument("--notion-book-url", default="")
    ap.add_argument("--catalog-only", action="store_true")
    args = ap.parse_args()
    try:
        result = run_ingest(
            source=args.source, book_url=args.book_url, book_key=args.book_key,
            start=args.start, end=args.end, out_dir=args.out_dir, delay=args.delay,
            min_chars=args.min_chars, rulate_url=args.rulate_url,
            notion_book_url=args.notion_book_url, catalog_only=args.catalog_only,
        )
    except (ValueError, OSError) as exc:
        print(f"INVALID INPUT: {exc}", file=sys.stderr)
        return 2
    print((args.out_dir / "summary.md").read_text(encoding="utf-8"))
    return 0 if result["status"] in ("PASS", "CATALOG_ONLY") else 1


if __name__ == "__main__":
    raise SystemExit(main())
