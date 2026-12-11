"""Public mirror contracts adapted from FUUL main e7f900f1.

Only deterministic URL/DOM rules are transferred here. No browser evasion,
challenge solving, credentials, or cross-host redirects.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup


@dataclass(frozen=True)
class MirrorProfile:
    host: str
    catalog_path: str
    chapter_path: str
    catalog_selectors: tuple[str, ...]
    content_selectors: tuple[str, ...]
    max_pages: int = 1
    min_delay: float = 0.8


AJAX_PATH = "/ajax_novels/chapterlist/{id}.html"
TXT_PATH = r"/txt/(?P<book>\d+)/(?P<chapter>\d+)(?:\.html?)?/?"
MIRRORS = {
    "101kks": MirrorProfile("101kks.com", AJAX_PATH, TXT_PATH,
                           ("a[href*='/txt/']",), ("#txtcontent",)),
    "101kanshu": MirrorProfile("101kanshu.com", AJAX_PATH, TXT_PATH,
                              ("li a[href*='/txt/']", "a[href*='/txt/']"), ("#txtcontent",)),
    "twkan": MirrorProfile("twkan.com", AJAX_PATH, TXT_PATH,
                         ("ul li a[href*='/txt/']", "li a[href*='/txt/']"),
                         ("#txtcontent0", "#txtcontent", ".txtnav")),
    "69shuba": MirrorProfile("69shuba.com", "/book/{id}/", TXT_PATH,
                           ("li[data-num] a", "div.qustime ul li a", ".tabsnav .qustime ul li a"),
                           (".txtnav", "#txtcontent"), max_pages=2),
    "ttks": MirrorProfile("ttks.tw", "/novel/chapters/{id}/index.html",
                          r"/novel/chapters/(?P<book>[A-Za-z0-9_-]+)/(?P<chapter>\d+)\.html/?",
                          ("a[href*='/novel/chapters/']",),
                          ("div.content:nth-of-type(4)", "#content", "#chaptercontent",
                           "#chapter-content", ".chapter-content", ".read-content",
                           ".readcontent", ".article-content", ".articlebody", ".content")),
    "timotxt": MirrorProfile("timotxt.com", "/{id}/dir",
                            r"/(?P<book>\d+)/(?P<chapter>\d+)\.html/?",
                            (".all.flex a[href]", ".all a[href]", ".chaplist a[href]",
                             "a[href$='.html']"), (".chapter-content",), min_delay=1.65),
}

REMOVE_CSS = (
    "script,style,noscript,template,iframe,nav,header,footer,form,button,"
    ".ads,.ad,.advert,.advertisement,#ad,#ads,.banner,.adsbygoogle,"
    ".hide720.txtinfo,.chase-book-btn,.chapter-nav,.author-note,.chapter-comments"
)
NAV_LABELS = frozenset({
    "上一章", "下一章", "上一页", "下一页", "上一頁", "下一頁",
    "目录", "目錄", "返回目录", "返回目錄", "加入书签", "加入書籤",
    "收藏本章", "回到顶部", "回到頂部",
})
CONTINUATION_LABELS = frozenset({"下一页", "下一頁", "下页", "下頁", "next page"})
PROMO = re.compile(
    r"^(?:请|請).{0,18}(?:收藏|记住|記住|牢记|牢記).{0,24}"
    r"(?:本站|本网站|本網站|网址|網址|域名|书签|書籤).{0,100}$"
)
CONTINUATION_NOTICE = re.compile(r"(?:本章未完|本章未完結|本章未完结).{0,80}(?:下一页|下一頁|继续阅读|繼續閱讀)")
URL_ONLY = re.compile(r"^(?:https?://|www\.)\S+$", re.I)


def catalog_url(source: str, book_url: str, book_id: str) -> str:
    return urljoin(book_url, MIRRORS[source].catalog_path.format(id=book_id))


def book_id(source: str, path: str) -> str | None:
    if source == "ttks":
        match = re.fullmatch(r"/novel/chapters/([A-Za-z0-9_-]+)(?:/index\.html)?/?", path)
        return match.group(1) if match else None
    pattern = (r"/(\d+)(?:/dir)?/?" if source == "timotxt"
               else r"/book/(\d+)(?:\.html?|/index\.html|/)?")
    match = re.fullmatch(pattern, path)
    return match.group(1) if match else None


def chapter_id(source: str, path: str, expected_book: str) -> str | None:
    match = re.fullmatch(MIRRORS[source].chapter_path, path)
    if not match or match.group("book") != expected_book:
        return None
    return match.group("chapter")


def without_query(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def extract_mirror_body(source: str, html: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    if source == "ttks":
        return extract_ttks_paragraphs(soup)
    for selector in MIRRORS[source].content_selectors:
        node = soup.select_one(selector)
        if node is None:
            continue
        for child in list(node.select(REMOVE_CSS + ",h1")):
            if child.parent is not None:
                child.decompose()
        for br in node.find_all("br"):
            br.replace_with("\n")
        lines = []
        for raw in node.get_text("\n", strip=True).splitlines():
            line = raw.strip()
            if line in NAV_LABELS or URL_ONLY.fullmatch(line) or PROMO.fullmatch(line):
                continue
            if CONTINUATION_NOTICE.fullmatch(line):
                continue
            lines.append(line)
        return "\n".join(lines).strip()
    return None


def next_physical_page(source: str, first_url: str, current_url: str, html: str) -> str | None:
    """Never use a next-chapter link as a continuation of a logical chapter.

    An advertised but unverified continuation fails closed rather than silently
    producing a truncated chapter. 69shuba supports exactly the same chapter ID
    with a numeric physical-page suffix (for example 123_2.htm).
    """
    soup = BeautifulSoup(html, "html.parser")
    notices = bool(CONTINUATION_NOTICE.search(soup.get_text(" ", strip=True)))
    links = []
    for anchor in soup.select("a[href]"):
        label = " ".join(anchor.stripped_strings).strip().lower()
        if label in CONTINUATION_LABELS:
            links.append(urljoin(current_url, str(anchor["href"])))
    if not links:
        if notices:
            raise ValueError("Continuation advertised but next-page URL absent")
        return None
    first = urlsplit(first_url)
    if MIRRORS[source].max_pages <= 1:
        raise ValueError("Unexpected physical continuation for single-page profile")
    stem = re.sub(r"\.html?$", "", first.path.rstrip("/"))
    expected = re.compile(re.escape(stem) + r"_2(?:\.html?)?/?$")
    for url in links:
        p = urlsplit(url)
        if (p.scheme == "https" and p.netloc == first.netloc
                and expected.fullmatch(p.path) and not p.query and not p.fragment
                and url != current_url):
            return url
    raise ValueError("Unverified or repeated physical continuation URL")


# Explicit parenthesized author label only; never infer a merged chapter from a
# missing URL, adjacent IDs, body length, or a reference to another chapter.
MERGED_TITLE_RANGE = re.compile(
    r"[（(]\s*(?:第\s*)?([0-9]{1,6})\s*章?\s*[-–—至~～]\s*"
    r"(?:第\s*)?([0-9]{1,6})\s*章\s*[）)]\s*$"
)


def analyze_catalog_ranges(entries: list[dict], gaps: list[int]) -> dict:
    """Distinguish a title's range claim from independently observed chapters.

    This is TOC evidence only. A matching title does not prove that the claimed
    chapters' text is complete, and never creates another RAW entry.
    """
    present = {row["ordinal"] for row in entries}
    claims = []
    owners: dict[int, list[int]] = {}
    for row in entries:
        match = MERGED_TITLE_RANGE.search(row["title"])
        if not match:
            continue
        start, end = map(int, match.groups())
        if start != row["ordinal"] or not 1 <= end - start <= 20 or end > 100000:
            continue
        missing = [n for n in range(start + 1, end + 1) if n not in present]
        conflicts = [n for n in range(start + 1, end + 1) if n in present]
        claims.append({
            "start": start, "end": end, "source_id": row["source_id"],
            "source_url": row["url"], "title": row["title"],
            "unverified_ordinals": missing, "conflicting_ordinals": conflicts,
            "body_verified": False,
        })
        for number in missing:
            owners.setdefault(number, []).append(start)
    ambiguous = {n for n, starts in owners.items() if len(starts) != 1}
    for claim in claims:
        overlaps = sorted(set(claim["unverified_ordinals"]) & ambiguous)
        claim["conflicting_ordinals"] = sorted(set(claim["conflicting_ordinals"]) | set(overlaps))
    explained = {
        n for claim in claims if not claim["conflicting_ordinals"]
        for n in claim["unverified_ordinals"]
    }
    return {
        "merged_title_claims": claims,
        "gaps_with_merge_claim": sorted(set(gaps) & explained),
        "unexplained_gaps": sorted(set(gaps) - explained),
    }


def ttks_catalog_links(html: str, catalog_url: str, book: str) -> tuple[list, str]:
    """Port FUUL's full-catalogue heading and last-occurrence DOM rules.

    Filter same-book and same-origin links before ordering. Retain unnumbered
    records for diagnostics; the existing MED numbered RAW pipeline remains
    keyed by author number, not by physical record position.
    """
    soup = BeautifulSoup(html, "html.parser")
    origin = urlsplit(catalog_url).netloc

    def valid(anchor):
        url = urlsplit(urljoin(catalog_url, str(anchor.get("href") or "")))
        if (url.scheme != "https" or url.netloc != origin
                or not chapter_id("ttks", url.path, book)
                or not anchor.get_text(" ", strip=True)):
            return None
        return url.path.rstrip("/")

    heading = next((node for node in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
                    if any(m in node.get_text(" ", strip=True)
                           for m in ("全部章節", "全部章节"))), None)
    if heading is not None:
        found = {}
        for link in heading.find_all_next("a", href=True):
            key = valid(link)
            if key:
                found.setdefault(key, link)
        if found:
            return list(found.values()), "full_catalogue_heading"
    found = {}
    for link in soup.find_all("a", href=True):
        key = valid(link)
        if key:
            # Remove and reinsert to retain the last DOM position.
            found.pop(key, None)
            found[key] = link
    return list(found.values()), "last_occurrence_fallback"


def strip_ttks_ad(line: str) -> str:
    """Remove a site promotion suffix but keep any preceding genuine prose."""
    normalized = unicodedata.normalize("NFKC", line)
    compact = re.sub(r"\s+", "", normalized).lower()
    site = ("天天看小說" in normalized or "天天看小说" in normalized
            or "ttks.tw" in compact or "ttk.tw" in compact)
    promo = any(x in normalized for x in
                ("域名", "本站", "收藏", "記住", "记住", "超順暢", "超顺畅",
                 "超實用", "超实用", "體驗棒", "体验棒", "超讚", "超赞", "本書首發", "本书首发"))
    if not site or not promo:
        return line
    markers = ("〖寫到這裡", "〖写到这里", "〖記住本站域名", "〖记住本站域名",
               "本書首發", "本书首发", "天天看小說", "天天看小说")
    positions = [line.find(m) for m in markers if m in line]
    if not positions:
        return line
    return line[:min(positions)].rstrip(" \t，,、；;：:")


def extract_ttks_paragraphs(soup: BeautifulSoup) -> str | None:
    # Paragraph-specific, bounded reader containers; no whole-page fallback.
    for child in list(soup.select(REMOVE_CSS)):
        if child.parent is not None:
            child.decompose()
    candidates = []
    for rank, selector in enumerate(MIRRORS["ttks"].content_selectors):
        for node in soup.select(selector):
            lines = [strip_ttks_ad(" ".join(p.stripped_strings).strip())
                     for p in node.select("p")]
            lines = [line for line in lines if line and line not in NAV_LABELS]
            body = "\n".join(lines)
            if len(re.findall(r"[\u3400-\u9fff]", body)) >= 100:
                candidates.append((len(lines), len(body), -rank, body))
    if not candidates:
        return None
    return max(candidates)[-1]
