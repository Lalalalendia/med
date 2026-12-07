#!/usr/bin/env python3
"""Authorized collection of one novel. No authentication or access-control bypass."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import unittest
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urldefrag, parse_qs
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from source_ingest import CHINESE_CHAPTER_TITLE, parse_chinese_chapter_number, normalize_body

TITLE = "什么？她们都是真实存在的？"
AUTHOR = "鸡蛋战士"
TARGET = 381
SOURCES = [
    ("sgshu", "https://www.sgshu.com/id128209/"),
    ("shengxuxu", "https://www.shengxuxu.info/240504/"),
    ("fy4", "https://www.fy4.net/fy/0217614750831/"),
    ("youwei", "https://www.youweisw.com/ywsk/38514750799/"),
    ("qiumao", "https://m.czqiumao.com/qiu/22915432861/"),
    ("aidu38", "https://www.aidu38.com/aid/26314750840/"),
    ("zhgjwdw", "https://www.zhgjwdw.com/book/110306.html"),
    ("bokank", "https://m.bokank.com/novel-5/14750817/"),
    ("huoshan", "https://www.hsrnsw1.org/xshs/215061/"),
]
UA = "NovelSourceIngest/1.0"
SELECTORS = (
    "#chaptercontent", "#chapterContent", "#content", "#BookText",
    ".chapter-content", ".read-content", ".readcontent", ".reader-content",
)
GATES = ("just a moment", "verify you are human", "access denied",
         "checking your browser", "login to read", "purchase this chapter",
         "请登录后阅读", "请登录后继续阅读", "本章为付费章节", "请订阅本章",
         "正在验证浏览器", "正在驗證瀏覽器", "人机验证")

class Reject(Exception):
    pass

def compact(s):
    return re.sub(r"\s+", "", s).replace("?", "？")

def chapter_number(s):
    m = CHINESE_CHAPTER_TITLE.match(s.strip())
    if not m:
        return None
    return parse_chinese_chapter_number(m.group(1))

class Client:
    def __init__(self, base):
        self.base = base
        self.host = urlsplit(base).hostname
        self.session = requests.Session()
        self.session.headers["User-Agent"] = UA
        self.delay = 3
        self.last = 0.0
        self.robot = None
        p = urlsplit(base)
        robots_url = p.scheme + "://" + p.netloc + "/robots.txt"
        r = self.request(robots_url, robots=True)
        self.robot = RobotFileParser()
        if r.status_code in (404, 410):
            self.robot.parse(["User-agent: *", "Allow: /"])
        elif r.status_code == 200 and "<html" not in r.text[:2000].lower() and "<!doctype" not in r.text[:2000].lower():
            self.robot.parse(r.text.splitlines())
        else:
            raise Reject("robots.txt unavailable or denied")
        self.delay = max(self.delay, self.robot.crawl_delay(UA) or 0)
        rate = self.robot.request_rate(UA)
        if rate and rate.requests:
            self.delay = max(self.delay, rate.seconds / rate.requests)

    def validate(self, url):
        p = urlsplit(url)
        if (p.hostname != self.host or p.scheme not in ("http", "https")
                or p.username or p.password or p.port not in (None, 80, 443)):
            raise Reject("URL outside fixed source")
        if urlsplit(self.base).scheme == "https" and p.scheme != "https":
            raise Reject("HTTPS downgrade")
        return url

    def request(self, url, robots=False):
        for _ in range(4):
            self.validate(url)
            if not robots and not self.robot.can_fetch(UA, url):
                raise Reject("robots.txt disallows URL")
            time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
            r = self.session.get(url, timeout=(10, 25), allow_redirects=False)
            self.last = time.monotonic()
            if r.status_code in (301, 302, 303, 307, 308):
                target = urljoin(url, r.headers.get("Location", ""))
                if urlsplit(url).scheme == "https" and urlsplit(target).scheme != "https":
                    raise Reject("redirect downgrade")
                if not r.headers.get("Location") or target == url:
                    raise Reject("invalid redirect")
                print("REDIRECT", urlsplit(url).hostname, "->", urlsplit(target).hostname, urlsplit(target).path[:160], flush=True)
                self.validate(target)
                url = target
                continue
            if r.status_code in (401, 403, 429, 451):
                raise Reject(f"access denied/rate limited HTTP {r.status_code}")
            if not robots and r.status_code != 200:
                raise Reject(f"HTTP {r.status_code}")
            if not robots and len(r.content) > 8_000_000:
                raise Reject("oversized HTML")
            if r.encoding in (None, "ISO-8859-1"):
                r.encoding = r.apparent_encoding or "utf-8"
            return r
        raise Reject("too many redirects")

def parse_catalog(html, base, page_url=None):
    soup = BeautifulSoup(html, "html.parser")
    headings = " ".join(n.get_text(" ", strip=True) for n in soup.select("h1,title"))
    if compact(TITLE) not in compact(headings) or AUTHOR not in soup.get_text(" ", strip=True):
        raise Reject("catalog title or author mismatch")
    page_url = page_url or base
    prefix = urlsplit(base).path.rstrip("/") + "/"
    direct = {}
    groups = {}
    stats = {"anchors": 0, "numbered": 0, "same_host": 0, "same_prefix": 0, "examples": []}
    def add(mapping, n, row):
        if n in mapping and mapping[n]["url"] != row["url"]:
            raise Reject(f"conflicting URLs for chapter {n}")
        if n not in mapping or len(row["title"]) > len(mapping[n]["title"]):
            mapping[n] = row
    for a in soup.select("a[href]"):
        stats["anchors"] += 1
        label = a.get_text(" ", strip=True)
        n = chapter_number(label)
        if n is None or n < 1:
            continue
        stats["numbered"] += 1
        url = urldefrag(urljoin(page_url, a["href"]))[0]
        p = urlsplit(url)
        if len(stats["examples"]) < 5:
            stats["examples"].append({"ordinal":n,"host":p.hostname,"path":p.path[:200],"scheme":p.scheme})
        if (p.hostname != urlsplit(base).hostname or p.scheme not in ("http","https")
                or p.username or p.password or p.port not in (None,80,443)
                or (urlsplit(base).scheme == "https" and p.scheme != "https")
                or p.path == urlsplit(base).path):
            continue
        stats["same_host"] += 1
        row = {"ordinal": n, "title": label, "url": url, "catalog_url":base}
        if p.path.startswith(prefix) and p.path != prefix:
            stats["same_prefix"] += 1
            add(direct,n,row)
            continue
        # A book catalog may link to a different directory on the same host.
        # Require a coherent path family and book identity on every chapter.
        parent, _, name = p.path.rpartition("/")
        family = re.sub(r"\d+(?=(?:\.[a-zA-Z0-9]+)?$)", "{chapter}", name)
        if family == name:
            continue
        group = groups.setdefault((parent,family),{})
        add(group,n,dict(row,require_book_identity=True))
    print("CATALOG_DIAGNOSTICS", json.dumps(stats,ensure_ascii=False),flush=True)
    candidates = [direct] + [g for g in groups.values() if contiguous(g) >= 350]
    candidates = [g for g in candidates if g and len({c["url"] for c in g.values()})==len(g)]
    if not candidates:
        raise Reject("empty catalog or duplicate chapter URLs")
    candidates.sort(key=contiguous,reverse=True)
    if len(candidates)>1 and contiguous(candidates[0])==contiguous(candidates[1]) and candidates[0]!=candidates[1]:
        raise Reject("ambiguous chapter URL families")
    return candidates[0]

CHAPTER_MARK = re.compile(r"第\s*([零〇一二三四五六七八九十百千\d]+)\s*章")

def heading_matches(value, chapter):
    value = compact(value)
    expected = compact(chapter["title"])
    expected_mark = CHAPTER_MARK.match(expected)
    suffix = expected[expected_mark.end():].lstrip("：:-—") if expected_mark else ""
    markers = list(CHAPTER_MARK.finditer(value))
    if markers:
        for mark in markers:
            if parse_chinese_chapter_number(mark.group(1)) != chapter["ordinal"]:
                continue
            actual = value[mark.end():].lstrip("：:-—")
            if not suffix or actual.startswith(suffix):
                return True
        return False
    # Some readers display only the descriptive title in their heading.
    # Require exact agreement with a substantial catalog title; never guess.
    return len(suffix) >= 6 and value == suffix

def parse_body(html, chapter, *, selectors=SELECTORS, allow_pagination=False, min_cjk=400):
    soup = BeautifulSoup(html, "html.parser")
    page = soup.get_text(" ", strip=True)
    if any(x in page.lower() for x in GATES):
        raise Reject("authentication, paid content, or challenge")
    heads = [x.get_text(" ", strip=True) for x in soup.select(
        "h1,h2,h3,title,.chapter-title,.read-title,.reader-title,.chaptername,.chapter_name")]
    heads += [x.get("content","") for x in soup.select(
        'meta[property="og:title"],meta[name="twitter:title"]')]
    if not any(heading_matches(h,chapter) for h in heads):
        print("HEADING_DIAGNOSTICS", json.dumps({
            "ordinal":chapter["ordinal"],"url":chapter.get("url"),
            "headings":[h[:160] for h in heads[:12]],
            "containers":[{"selector":s,"chars":len(n.get_text(strip=True))}
                          for s in SELECTORS if (n:=soup.select_one(s)) is not None],
        },ensure_ascii=False),flush=True)
        raise Reject("chapter heading missing or ordinal/title mismatch")
    if chapter.get("require_book_identity"):
        book_url = chapter["catalog_url"]
        titles = " ".join(heads + [n.get_text(" ",strip=True) for n in soup.select(".breadcrumb,.bookname,.book-title")])
        backlink = any(urldefrag(urljoin(chapter["url"],a["href"]))[0].rstrip("/") == book_url.rstrip("/")
                       for a in soup.select("a[href]"))
        if compact(TITLE) not in compact(titles) and not backlink:
            raise Reject("alternate-path chapter book identity unverified")
    if not allow_pagination and any(re.fullmatch(r"\s*(?:下一[页頁]|下[一]?[页頁]|继续阅读下一[页頁])\s*[>»]*\s*",
                        a.get_text(" ", strip=True)) for a in soup.select("a[href]")):
        raise Reject("pagination requires a verified source-specific adapter")
    candidates = []
    for sel in selectors:
        node = soup.select_one(sel)
        if not node:
            continue
        clone = BeautifulSoup(str(node), "html.parser")
        for junk in clone.select("script,style,noscript,iframe,svg,nav,header,footer,form,button,.advertisement,.ads,.chapter-nav,.comments,.read-nav"):
            junk.decompose()
        body = normalize_body(clone.get_text("\n", strip=True))
        chars = len(re.findall(r"[\u3400-\u9fff]", body))
        if chars >= min_cjk and chars / max(len(re.sub(r"\s", "", body)),1) >= .45:
            candidates.append((sel,body,chars))
    if not candidates:
        print("BODY_DIAGNOSTICS",json.dumps({
            "ordinal":chapter["ordinal"],
            "nodes":[{"tag":n.name,"id":n.get("id"),"class":n.get("class"),
                      "chars":len(n.get_text(strip=True))}
                     for n in sorted(soup.select("article,main,div[id],div[class]"),
                         key=lambda n:len(n.get_text(strip=True)),reverse=True)[:12]]
        },ensure_ascii=False),flush=True)
        raise Reject("no plausible recognized chapter body")
    sel, body, chars = candidates[0]
    for _, other, _ in candidates[1:]:
        if body != other and body not in other and other not in body:
            raise Reject("ambiguous body containers")
    if len(body) > 150_000:
        raise Reject("implausibly long chapter")
    return body, sel, chars

SGSHU_PAGE_LABEL = re.compile(r"^(?:下一[页頁]|下[页頁]|继续阅读下一[页頁]|[>»]+)\s*[>»]*$")
SGSHU_PREVIEW = re.compile(r"本章未完|本章尚未读完|试读结束|剩余内容.{0,12}(?:登录|订阅|付费)|(?:请|需)登录.{0,12}阅读|请订阅本章|阅读全文需|开通会员.{0,12}阅读")

def sgshu_next_part(soup, page_url, chapter_url):
    root = urlsplit(chapter_url)
    stem = root.path.removesuffix(".html")
    targets = set()
    observed = []
    for a in soup.select("a[href]"):
        label = a.get_text(" ",strip=True)
        if not (SGSHU_PAGE_LABEL.fullmatch(label) or "next" in (a.get("rel") or [])):
            continue
        target = urldefrag(urljoin(page_url,a["href"]))[0]
        p = urlsplit(target)
        observed.append({"label":label[:40],"path":p.path[:160],"same_host":p.netloc==root.netloc})
        if p.scheme != root.scheme or p.netloc != root.netloc or p.username or p.password:
            continue
        q = parse_qs(p.query)
        same_file_page = p.path==root.path and len(q)==1 and (
            ("page" in q and len(q["page"])==1 and q["page"][0].isdigit()) or
            ("p" in q and len(q["p"])==1 and q["p"][0].isdigit()))
        same_stem_page = not q and bool(re.fullmatch(re.escape(stem)+r"[_-]\d+\.html",p.path))
        if (same_file_page or same_stem_page) and target != page_url and target != chapter_url:
            targets.add(target)
    print("SGSHU_PART_LINKS",json.dumps(observed,ensure_ascii=False),flush=True)
    if len(targets)>1:
        raise Reject("ambiguous same-chapter continuation")
    return next(iter(targets),None)

def read_sgshu_chapter(client,row,first_response=None):
    """Read only explicitly linked public pages of the same chapter."""
    response = first_response or client.request(row["url"])
    visited = set()
    pieces = []
    digests = set()
    for _ in range(12):
        if response.url in visited:
            raise Reject("chapter page loop")
        visited.add(response.url)
        ctype = response.headers.get("Content-Type","").split(";")[0].lower()
        if response.status_code != 200 or ctype not in ("text/html","application/xhtml+xml",""):
            raise Reject("unexpected chapter-part HTTP response")
        soup = BeautifulSoup(response.text,"html.parser")
        article = soup.select_one("article.font_max")
        if article is None:
            raise Reject("SGshu reading article absent")
        next_url = sgshu_next_part(soup,response.url,row["url"])
        if any(x in response.text.lower() for x in GATES):
            raise Reject("authentication, paid content, or challenge")
        visible = soup.get_text(" ",strip=True)
        if SGSHU_PREVIEW.search(visible) and not next_url:
            raise Reject("preview/incomplete marker without public continuation")
        body,sel,chars = parse_body(response.text,row,selectors=("article.font_max",),
                                    allow_pagination=bool(next_url),min_cjk=150)
        sha = hashlib.sha256(body.encode()).hexdigest()
        if sha in digests:
            raise Reject("duplicate chapter parts")
        digests.add(sha)
        pieces.append(body)
        print("SGSHU_PART",row["ordinal"],len(pieces),chars,"more",bool(next_url),flush=True)
        if not next_url:
            joined = normalize_body("\n\n".join(pieces))
            total = len(re.findall(r"[\u3400-\u9fff]",joined))
            # The official publicly readable chapter 1 is substantially longer
            # than the 710-character article observed in the previous run.
            # A minimum is only a truncation screen, not proof of completeness.
            minimum = 1200 if row["ordinal"]==1 else 1000
            if total<minimum:
                raise Reject(f"possible truncated chapter: {total} CJK chars < {minimum}; no explicit continuation")
            if SGSHU_PREVIEW.search(joined):
                raise Reject("remaining preview/incomplete marker in chapter text")
            return joined,"article.font_max",total
        if next_url in visited:
            raise Reject("chapter continuation loop")
        response = client.request(next_url)
    raise Reject("chapter part limit exceeded")

def read_chapter(client, row):
    response = client.request(row["url"])
    soup = BeautifulSoup(response.text, "html.parser")
    content_type = response.headers.get("Content-Type","").split(";")[0].lower()
    scripts = soup.find_all("script")
    info = {
        "ordinal":row["ordinal"], "host":urlsplit(response.url).hostname,
        "status":response.status_code,"content_type":content_type,
        "bytes":len(response.content),"visible_chars":len(soup.get_text(strip=True)),
        "headings":len(soup.select("title,h1,h2,h3")),
        "scripts":len(scripts), "external_scripts":sum(bool(s.get("src")) for s in scripts),
        "forms":len(soup.select("form")), "has_html":soup.html is not None,
        "has_body":soup.body is not None,
        "challenge_marker":any(x in response.text.lower() for x in GATES),
    }
    if content_type not in ("text/html","application/xhtml+xml",""):
        print("RESPONSE_DIAGNOSTICS",json.dumps(info),flush=True)
        raise Reject("non-HTML chapter response; source-specific authorized export required")
    if info["challenge_marker"] or not response.content.strip():
        print("RESPONSE_DIAGNOSTICS",json.dumps(info),flush=True)
        raise Reject("challenge or empty response")
    try:
        if urlsplit(row["url"]).hostname == "www.sgshu.com":
            return read_sgshu_chapter(client,row,response)
        return parse_body(response.text,row)
    except Reject:
        print("RESPONSE_DIAGNOSTICS",json.dumps(info),flush=True)
        raise

def contiguous(catalog):
    end = 0
    while end+1 in catalog:
        end += 1
    return end

def sgshu_catalog_pages(html, page_url, base):
    """Only explicit same-book pagination URLs, never guessed URLs or script execution."""
    soup = BeautifulSoup(html, "html.parser")
    result = set()
    root = urlsplit(base)
    book_prefix = root.path.rstrip("/")
    for node in soup.select("a[href],select option[value]"):
        label = node.get_text(" ",strip=True)
        if node.name == "a":
            raw = node.get("href","")
            if chapter_number(label) is not None:
                continue
            if not (re.fullmatch(r"\s*(?:\d{1,4}|下一页|下一頁|下页|下頁|上一页|上一頁|末页|尾页|首页|下一页[>»]+|[>»]+)\s*",label)
                    or "next" in (node.get("rel") or [])
                    or re.search(r"\d+\s*[-~—至]\s*\d+",label)):
                continue
        else:
            raw = node.get("value","")
            if not re.search(r"\d+\s*[-~—至]\s*\d+|第\s*\d+\s*页",label):
                continue
        url = urldefrag(urljoin(page_url,raw))[0]
        p = urlsplit(url)
        if (p.scheme != root.scheme or p.netloc != root.netloc or p.username or p.password):
            continue
        if not (p.path.rstrip("/") == book_prefix or p.path.startswith(book_prefix+"/")
                or re.fullmatch(re.escape(book_prefix)+r"[_-]\d+(?:\.html)?",p.path)):
            continue
        if url != page_url and url != base and (p.path != root.path or p.query != root.query):
            result.add(url)
    return sorted(result)

def read_sgshu_catalog(client, response, base, catalog):
    """Expand only advertised catalog links and retain verified rows on partial failure."""
    visited = {response.url}
    queued = sgshu_catalog_pages(response.text,response.url,base)
    print("SGSHU_PAGINATION",len(queued),flush=True)
    for _ in range(8):
        if not queued:
            break
        url = queued.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            page = client.request(url)
            extra = parse_catalog(page.text,base,page.url)
            for n,row in extra.items():
                if n in catalog and catalog[n]["url"] != row["url"]:
                    raise Reject(f"conflicting SGshu page entry {n}")
            catalog.update(extra)
            if len({r["url"] for r in catalog.values()})!=len(catalog):
                raise Reject("duplicate chapter URLs in combined catalog")
            queued.extend(u for u in sgshu_catalog_pages(page.text,page.url,base)
                          if u not in visited and u not in queued)
            print("SGSHU_CATALOG_PAGE",len(extra),contiguous(catalog),flush=True)
        except (Reject,requests.RequestException,ValueError) as e:
            print("SGSHU_CATALOG_PAGE_STOP",str(e)[:300],flush=True)
            break
    return catalog

def collect(out):
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"title": TITLE, "author": AUTHOR, "target": TARGET,
                "status": "RUNNING", "probes": [], "chapters": []}
    def save():
        manifest["ok_count"] = sum(c["status"] == "ok" for c in manifest["chapters"])
        manifest["missing"] = sorted(set(range(1, TARGET+1)) - {c["ordinal"] for c in manifest["chapters"] if c["status"] == "ok"})
        (out/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    save()
    choices = []
    catalog_dir = out / "catalogs"
    catalog_dir.mkdir(exist_ok=True)
    # Previous live probes returned gates, TLS failure or HTTP 403. Do not retry their chapter bodies.
    previously_blocked = {"fy4", "youwei", "qiumao", "aidu38", "bokank", "shengxuxu", "zhgjwdw", "huoshan"}
    for source,url in SOURCES:
        if source in previously_blocked:
            manifest["probes"].append({"source":source,"url":url,"status":"skipped_previous_access_failure"})
            save()
            continue
        probe = {"source":source,"url":url}
        manifest["probes"].append(probe)
        try:
            client = Client(url)
            resp = client.request(url)
            catalog = parse_catalog(resp.text, resp.url)
            if source == "sgshu":
                catalog = read_sgshu_catalog(client,resp,resp.url,catalog)
            end = contiguous(catalog)
            probe.update(status="catalog_ok", count=len(catalog), contiguous=end,
                         max_number=max(catalog), missing=[n for n in range(1,TARGET+1) if n not in catalog])
            (catalog_dir / (source + ".json")).write_text(json.dumps({"title":TITLE,"source":source,"catalog_url":resp.url,"contiguous":end,"chapters":[catalog[n] for n in sorted(catalog)]},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            if source not in previously_blocked and end >= 1:
                choices.append((min(end,TARGET), source,client,catalog))
            elif source in previously_blocked:
                probe["body_status"] = "not_retried_previous_access_failure"
        except (Reject, requests.RequestException, ValueError) as e:
            probe.update(status="rejected",reason=str(e)[:400])
        print(source,probe["status"],probe.get("contiguous"),probe.get("reason",""),flush=True)
        save()
    if not choices:
        manifest["status"] = "CATALOG_ONLY_NO_AVAILABLE_BODY_SOURCE"
        save()
        return 2
    choices.sort(key=lambda x:x[0], reverse=True)
    selected = None
    for end, source, client, catalog in choices:
        try:
            pilot = {}
            for n in [1]:
                row = catalog[n]
                pilot[n] = read_chapter(client,row)
            if len({hashlib.sha256(x[0].encode()).hexdigest() for x in pilot.values()}) != len(pilot):
                raise Reject("duplicate pilot bodies")
            selected = (end,source,client,catalog,pilot)
            break
        except (Reject, requests.RequestException, ValueError) as e:
            print("PILOT_REJECTED",source,n,str(e)[:400],flush=True)
            manifest["probes"].append({"source":source,"status":"pilot_rejected","ordinal":n,"reason":str(e)[:400]})
            save()
    if selected is None:
        manifest["status"] = "NO_VERIFIED_BODY"
        save()
        return 2
    end,source,client,catalog,pilot = selected
    manifest.update(source=source, contiguous_target=end)
    save()
    chapter_dir = out/"chapters"
    chapter_dir.mkdir(exist_ok=True)
    seen = set()
    for n in range(1,end+1):
        row = dict(catalog[n])
        try:
            if n in pilot:
                body,sel,chars = pilot[n]
            else:
                body,sel,chars = read_chapter(client,row)
            digest = hashlib.sha256(body.encode()).hexdigest()
            if digest in seen:
                raise Reject("duplicate chapter body")
            seen.add(digest)
            name = f"{n:04d}.txt"
            (chapter_dir/name).write_text(row["title"]+"\n\n"+body+"\n",encoding="utf-8")
            row.update(status="ok",file="chapters/"+name,sha256_body=digest,cjk_chars=chars,selector=sel)
        except (Reject,requests.RequestException,ValueError) as e:
            row.update(status="rejected",reason=str(e)[:400])
            manifest["chapters"].append(row)
            manifest["status"]="PARTIAL"
            save()
            print("STOP",n,row["reason"],flush=True)
            return 2
        manifest["chapters"].append(row)
        save()
        print("OK",n,"/",end,"CJK",chars,flush=True)
    manifest["status"]="PASS" if end==TARGET else "PARTIAL"
    manifest["ok_count"]=len(seen)
    manifest["missing"]=[n for n in range(1,TARGET+1) if n not in {c["ordinal"] for c in manifest["chapters"] if c["status"]=="ok"}]
    save()
    return 0 if end==TARGET else 2

class FixtureTests(unittest.TestCase):
    def test_numbers_and_catalog(self):
        html=f'<h1>{TITLE}</h1><p>{AUTHOR}</p><a href="1.html">第一章：甲</a><a href="2.html">第二章：乙</a><a href="3.html">公告</a>'
        self.assertEqual(contiguous(parse_catalog(html,"https://example.com/123/")),2)
        self.assertEqual(chapter_number("第三百八十一章：标题"),381)
        self.assertEqual(chapter_number("第372章"),372)
        with self.assertRaises(Reject):
            parse_catalog(html+'<a href="other.html">第一章：甲</a>',"https://example.com/123/")
    def test_alternate_catalog_path(self):
        html=f'<h1>{TITLE}</h1><p>{AUTHOR}</p>'
        html += "".join(f'<a href="/read/123/{n}.html">第{n}章：测试</a>' for n in range(1,381))
        cat=parse_catalog(html,"https://example.com/book/123/")
        self.assertEqual(contiguous(cat),380)
        self.assertTrue(cat[1]["require_book_identity"])
        chapter='<h1>第1章：测试</h1><div id="content">'+("这是测试文字。"*100)+'</div>'
        with self.assertRaises(Reject):
            parse_body(chapter,cat[1])
        self.assertGreater(parse_body(f'<title>{TITLE}</title>'+chapter,cat[1])[2],400)

    def test_heading_metadata(self):
        row={"ordinal":1,"title":"第一章：这是测试章节标题"}
        body='<div id="content">'+("这是测试文字。"*100)+'</div>'
        self.assertGreater(parse_body('<title>第1章：这是测试章节标题 - 书名</title>'+body,row)[2],400)
        self.assertGreater(parse_body('<h3>这是测试章节标题</h3>'+body,row)[2],400)
        with self.assertRaises(Reject):
            parse_body('<title>第2章：这是测试章节标题 - 书名</title>'+body,row)
        with self.assertRaises(Reject):
            parse_body('<title>第1章：不同的章节名称</title>'+body,row)
        with self.assertRaises(Reject):
            parse_body('<title>第1章：这是测试章节标题</title>'+body+'<p>本章为付费章节</p>',row)

    def test_response_diagnostics(self):
        from unittest.mock import Mock
        client=Mock()
        response=requests.Response()
        response.status_code=200
        response.url="https://example.com/1.html"
        response.headers["Content-Type"]="text/html"
        response._content=b'<script src="/reader.js"></script>'
        client.request.return_value=response
        with self.assertRaises(Reject):
            read_chapter(client,{"ordinal":1,"title":"第一章：甲","url":response.url})
        response.headers["Content-Type"]="application/json"
        response._content=b'{"error":"unavailable"}'
        with self.assertRaises(Reject):
            read_chapter(client,{"ordinal":1,"title":"第一章：甲","url":response.url})

    def test_sgshu_chapter_pagination(self):
        from unittest.mock import Mock
        base="https://www.sgshu.com/id128209/100727.html"
        row={"ordinal":1,"title":"第一章：测试","url":base}
        def response(url,article,nav=""):
            r=requests.Response()
            r.status_code=200
            r.url=url
            r.headers["Content-Type"]="text/html; charset=utf-8"
            r.encoding="utf-8"
            r._content=(f'<h1>第一章：测试</h1><article class="font_max">{article}</article>{nav}').encode()
            return r
        first=response(base,"这是测试文字。"*115,'<a href="100727_2.html">下一页</a>')
        second=response(base.replace(".html","_2.html"),"另一段测试正文。"*115,'<a href="100728.html">下一章</a>')
        client=Mock()
        client.request.return_value=second
        body,selector,count=read_sgshu_chapter(client,row,first)
        self.assertGreaterEqual(count,1200)
        self.assertEqual(selector,"article.font_max")
        client.request.assert_called_once_with(second.url)
        short=response(base,"这是测试文字。"*90,'<a href="100728.html">下一章</a>')
        with self.assertRaises(Reject):
            read_sgshu_chapter(client,row,short)
        cross=BeautifulSoup('<a href="https://other.example/100727_2.html">下一页</a>',"html.parser")
        self.assertIsNone(sgshu_next_part(cross,base,base))
        gate=response(base,"这是测试文字。"*220,"<p>试读结束</p>")
        with self.assertRaises(Reject):
            read_sgshu_chapter(client,row,gate)

    def test_sgshu_catalog_pagination(self):
        base="https://example.com/id128209/"
        html='<a href="?page=2">下一页</a><a href="/id128209/2.html">第二章：乙</a><a href="https://other.example/?page=2">下一页</a><a href="/id555/">下一页</a>'
        self.assertEqual(sgshu_catalog_pages(html,base,base),[base+"?page=2"])
        html=f'<h1>{TITLE}</h1><p>{AUTHOR}</p><a href="2.html">第二章：乙</a>'
        self.assertEqual(parse_catalog(html,base,base+"?page=2")[2]["url"],base+"2.html")

    def test_body_and_pagination(self):
        row={"ordinal":1,"title":"第一章：甲"}
        html='<h1>第一章：甲</h1><div id="content">'+("这是测试文字。"*100)+'</div>'
        self.assertGreater(parse_body(html,row)[2],400)
        with self.assertRaises(Reject):
            parse_body(html+'<a href="2.html">下一页</a>',row)
        with self.assertRaises(Reject):
            parse_body(html.replace("第一章","第二章"),row)

if __name__=="__main__":
    if "--test" in sys.argv:
        unittest.main(argv=[sys.argv[0]])
    else:
        sys.exit(collect(Path("out/what-they-are-all-real")))
