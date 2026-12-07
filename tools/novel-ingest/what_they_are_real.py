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
from urllib.parse import urljoin, urlsplit, urldefrag
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from source_ingest import CHINESE_CHAPTER_TITLE, parse_chinese_chapter_number, normalize_body

TITLE = "什么？她们都是真实存在的？"
AUTHOR = "鸡蛋战士"
TARGET = 381
SOURCES = [
    ("shengxuxu", "http://www.shengxuxu.net/240504/"),
    ("fy4", "https://www.fy4.net/fy/0217614750831/"),
    ("youwei", "https://www.youweisw.com/ywsk/38514750799/"),
    ("qiumao", "https://m.czqiumao.com/qiu/22915432861/"),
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

def parse_catalog(html, base):
    soup = BeautifulSoup(html, "html.parser")
    headings = " ".join(n.get_text(" ", strip=True) for n in soup.select("h1,title"))
    if compact(TITLE) not in compact(headings) or AUTHOR not in soup.get_text(" ", strip=True):
        raise Reject("catalog title or author mismatch")
    found = {}
    prefix = urlsplit(base).path.rstrip("/") + "/"
    for a in soup.select("a[href]"):
        label = a.get_text(" ", strip=True)
        n = chapter_number(label)
        if n is None or n < 1:
            continue
        url = urldefrag(urljoin(base, a["href"]))[0]
        p = urlsplit(url)
        if (p.hostname != urlsplit(base).hostname or p.scheme not in ("http","https")
                or not p.path.startswith(prefix) or p.path == prefix):
            continue
        if n in found and found[n]["url"] != url:
            raise Reject(f"conflicting URLs for chapter {n}")
        if n not in found or len(label) > len(found[n]["title"]):
            found[n] = {"ordinal": n, "title": label, "url": url}
    if not found or len({c["url"] for c in found.values()}) != len(found):
        raise Reject("empty catalog or duplicate chapter URLs")
    return found

def parse_body(html, chapter):
    soup = BeautifulSoup(html, "html.parser")
    heads = [x.get_text(" ", strip=True) for x in soup.select("h1,h2,.chapter-title")]
    if not any(chapter_number(h) == chapter["ordinal"] for h in heads):
        raise Reject("chapter heading missing or ordinal mismatch")
    heading = next(h for h in heads if chapter_number(h) == chapter["ordinal"])
    label = compact(chapter["title"])
    if len(label) > 10 and compact(heading) != label:
        raise Reject("chapter title mismatch")
    page = soup.get_text(" ", strip=True)
    if any(x in page.lower() for x in GATES):
        raise Reject("authentication, paid content, or challenge")
    if any(re.fullmatch(r"\s*(?:下一[页頁]|下[一]?页|继续阅读下一页)\s*[>»]?\s*",
                        a.get_text(" ", strip=True)) for a in soup.select("a[href]")):
        raise Reject("pagination requires a verified source-specific adapter")
    candidates = []
    for sel in SELECTORS:
        node = soup.select_one(sel)
        if not node:
            continue
        clone = BeautifulSoup(str(node), "html.parser")
        for junk in clone.select("script,style,noscript,iframe,svg,nav,header,footer,form,button,.advertisement,.ads,.chapter-nav,.comments,.read-nav"):
            junk.decompose()
        body = normalize_body(clone.get_text("\n", strip=True))
        chars = len(re.findall(r"[\u3400-\u9fff]", body))
        if chars >= 400 and chars / max(len(re.sub(r"\s", "", body)),1) >= .45:
            candidates.append((sel,body,chars))
    if not candidates:
        raise Reject("no plausible recognized chapter body")
    sel, body, chars = candidates[0]
    for _, other, _ in candidates[1:]:
        if body != other and body not in other and other not in body:
            raise Reject("ambiguous body containers")
    if len(body) > 150_000:
        raise Reject("implausibly long chapter")
    return body, sel, chars

def contiguous(catalog):
    end = 0
    while end+1 in catalog:
        end += 1
    return end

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
    for source,url in SOURCES:
        probe = {"source":source,"url":url}
        manifest["probes"].append(probe)
        try:
            client = Client(url)
            resp = client.request(url)
            catalog = parse_catalog(resp.text, resp.url)
            end = contiguous(catalog)
            probe.update(status="catalog_ok", count=len(catalog), contiguous=end,
                         max_number=max(catalog), missing=[n for n in range(1,TARGET+1) if n not in catalog])
            if end >= 379:
                choices.append((min(end,TARGET), source,client,catalog))
        except (Reject, requests.RequestException, ValueError) as e:
            probe.update(status="rejected",reason=str(e)[:400])
        print(source,probe["status"],probe.get("contiguous"),probe.get("reason",""),flush=True)
        save()
    if not choices:
        manifest["status"] = "NO_VERIFIED_CATALOG"
        save()
        return 2
    choices.sort(key=lambda x:x[0], reverse=True)
    selected = None
    for end, source, client, catalog in choices:
        try:
            pilot = {}
            for n in sorted({1, min(2,end), end}):
                row = catalog[n]
                pilot[n] = parse_body(client.request(row["url"]).text,row)
            if len({hashlib.sha256(x[0].encode()).hexdigest() for x in pilot.values()}) != len(pilot):
                raise Reject("duplicate pilot bodies")
            selected = (end,source,client,catalog,pilot)
            break
        except (Reject, requests.RequestException, ValueError) as e:
            manifest["probes"].append({"source":source,"status":"pilot_rejected","reason":str(e)[:400]})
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
                body,sel,chars = parse_body(client.request(row["url"]).text,row)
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
