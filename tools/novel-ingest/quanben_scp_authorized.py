"""Authorized Quanben SCP export; public CI publishes encrypted data only."""
import argparse
import hashlib
import io
import json
import re
import sys
import time
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import os

HOST = "www.quanben.io"
ROOT = "/n/wodangyichangshengwuguanliyuannaxienian/"
BASE = "https://" + HOST
CATALOG = BASE + ROOT + "list.html"
AGENT = "NovelSourceIngest/1.0"
BOOK = "我当异常生物管理员那些年"
AUTHOR = "又来的核桃"
AFTERWORD = "迟来的完结感言"
NUMBERED = re.compile(r"^第([0-9零〇一二两兩三四五六七八九十百千]+)[章回]\s*")
CJK = re.compile(r"[\u3400-\u9fff]")
MAGIC = b"QUANBEN-SCP-ENC-V1\n"
PUBKEY = b"""-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAulyUrgpJnaRxGhCPfjD8
DmjspMYcJZ5pHmdiVyzpkcR8oBP3b2AKu47LNzG7CT+kYu0p5XkLnxOjrfcaMPac
DjU+O34v+sxR60Uq9PZLrtIq4b0X+GKpLB00CmMrz1Wzr/jcULoPdupj78YWY6ef
QhUTUC649TK4X0azggFyKIvxIjFRPTIoJsX+vairPHbGMwyf8zbrWmeU1CIs4HkQ
fI6PzZrARP8k/1WJjRdbuf2uZOBnL1bspnIyu18eYdc7BKMrM8GxJawdF8nCBeyc
4cxP4ynKxytr1htYnxsy6bsB55cn6BOILSvqQeD6TG1FuGQF0Sg8PE20IEXe5595
Tk444/FJ8x9mI4XvLm9/CPgYL9CZCPaQJVLjhJmWDcm1kUIbHt1csV2Bnt+QUhjU
Col4LXWbiAlTF7oMi+SvmLE5srGJyQq7rOqhYW1Roy79uEqk+HksKVw0onkBO092
Ff3LgNLj7jm74FJvyCmHv16rrIQiM81ijWFtzxcpbxAHAgMBAAE=
-----END PUBLIC KEY-----
"""

def norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))

def ordinal(title):
    m = NUMBERED.match(title)
    if not m:
        return None
    s = m.group(1)
    if s.isascii():
        return int(s)
    digits = dict(zip("零〇一二两兩三四五六七八九", (0,0,1,2,2,2,3,4,5,6,7,8,9)))
    units = {"十":10, "百":100, "千":1000}
    total = current = 0
    for ch in s:
        if ch in digits:
            current = digits[ch]
        elif ch in units:
            total += (current or 1) * units[ch]
            current = 0
        else:
            raise ValueError("Unsupported chapter number")
    return total + current

def locator(url):
    u = urlsplit(url)
    if (u.scheme, u.netloc) != ("https", HOST) or u.query or u.fragment:
        return None
    m = re.fullmatch(re.escape(ROOT) + r"([1-9]\d*)\.html", u.path)
    return int(m.group(1)) if m else None

def catalog_rows(soup):
    all_text = norm(soup.get_text(" ", strip=True))
    if BOOK not in all_text or AUTHOR not in all_text:
        raise ValueError("Book identity not confirmed")
    rows = {}
    for a in soup.select("a[href]"):
        url = urljoin(CATALOG, a["href"])
        page_id = locator(url)
        title = a.get_text(" ", strip=True)
        if page_id is None or not title or norm(title) in {
            "开始阅读","立即阅读","阅读","继续阅读","最新章节","最新","第一章","上一章","下一章","返回目录","目录"
        }:
            continue
        row = dict(page_id=page_id, url=url, title=title, ordinal=ordinal(title))
        old = rows.get(page_id)
        if old is not None and norm(old["title"]) != norm(title):
            if old["ordinal"] is not None and row["ordinal"] is None:
                continue
            if row["ordinal"] is None or old["ordinal"] is not None:
                raise ValueError(f"Ambiguous catalog title for page {page_id}")
        rows[page_id] = row
    entries = [rows[k] for k in sorted(rows)]
    numbers = [r["ordinal"] for r in entries if r["ordinal"] is not None]
    if numbers != list(range(1,504)):
        raise ValueError(f"Catalog coverage not confirmed: {len(numbers)} numbered records, "
                         f"{len(set(numbers))} distinct; missing={sorted(set(range(1,504))-set(numbers))}")
    if rows.get(513,{}).get("ordinal") != 503 or norm(rows.get(514,{}).get("title","")) != AFTERWORD:
        raise ValueError("Final chapter/afterword not confirmed")
    if set(rows) != set(range(1,515)):
        raise ValueError("Physical catalog page coverage not confirmed; refusing to guess missing entries")
    return entries

class Source:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": AGENT, "Accept-Language": "zh-CN,zh;q=0.9"})
        self.robot = RobotFileParser()
        self.delay = 3.0
        self.last = 0.0
        response = self.request(BASE+"/robots.txt", timeout=30)
        if response.status_code in (404,410):
            self.robot.parse(["User-agent: *","Allow: /"])
        elif response.status_code == 200 and "<html" not in response.text[:2000].lower():
            if not re.search(r"(?im)^\s*user-agent\s*:", response.text):
                raise ValueError("robots.txt format not recognized")
            if re.search(r"(?im)^\s*(allow|disallow)\s*:[^\r\n#]*[*$]", response.text):
                raise ValueError("robots.txt has wildcard rules; this parser cannot validate them safely")
            self.robot.parse(response.text.splitlines())
        else:
            raise ValueError(f"robots.txt HTTP {response.status_code}; access not confirmed")
        self.delay=max(self.delay,float(self.robot.crawl_delay(AGENT) or 0))
        rate=self.robot.request_rate(AGENT)
        if rate and rate.requests:
            self.delay=max(self.delay,rate.seconds/rate.requests)
        self.last=time.monotonic()

    def request(self, url, timeout):
        """Retry transient transport failures only; never retry access denials."""
        for attempt in range(3):
            time.sleep(max(0,self.delay-(time.monotonic()-self.last)))
            try:
                response=self.session.get(url,timeout=timeout,allow_redirects=False)
            except requests.exceptions.SSLError:
                raise
            except (requests.exceptions.Timeout,requests.exceptions.ConnectionError):
                self.last=time.monotonic()
                if attempt==2:
                    raise
                print(f"Transient network failure; bounded retry {attempt+1}/2",flush=True)
                time.sleep(max(self.delay,15*(2**attempt)))
                continue
            self.last=time.monotonic()
            if response.status_code in (502,503,504) and attempt<2 and not response.headers.get("Retry-After"):
                print(f"Transient HTTP {response.status_code}; bounded retry {attempt+1}/2",flush=True)
                time.sleep(max(self.delay,15*(2**attempt)))
                continue
            return response
        raise AssertionError("Unreachable retry state")

    def get(self,url):
        if url != CATALOG and locator(url) is None:
            raise ValueError("URL outside fixed source")
        if not self.robot.can_fetch(AGENT,url):
            raise ValueError("robots.txt disallows requested page")
        response=self.request(url,timeout=40)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}; stopping without bypass")
        if "html" not in response.headers.get("Content-Type","").lower():
            raise ValueError("Unexpected content type")
        soup=BeautifulSoup(response.content,"html.parser")
        if re.search(r"checking your browser|verify you are human|just a moment|access denied|请完成安全验证", (soup.title.get_text() if soup.title else ""), re.I):
            raise ValueError("Access challenge; stopping")
        return soup


def preview_rows(soup):
    all_text = norm(soup.get_text(" ", strip=True))
    if BOOK not in all_text or AUTHOR not in all_text:
        raise ValueError("Book identity not confirmed")
    rows = {}
    for a in soup.select("a[href]"):
        url = urljoin(CATALOG, a["href"])
        page_id = locator(url)
        title = a.get_text(" ", strip=True)
        if page_id is None or not title:
            continue
        if ordinal(title) is None and norm(title) != AFTERWORD:
            continue
        row = dict(page_id=page_id, url=url, title=title, ordinal=ordinal(title))
        if page_id in rows and norm(rows[page_id]["title"]) != norm(title):
            raise ValueError(f"Conflicting preview title at page {page_id}")
        rows[page_id] = row
    if rows.get(1,{}).get("ordinal") != 1:
        raise ValueError("First chapter not confirmed by public index")
    if rows.get(513,{}).get("ordinal") != 503 or norm(rows.get(514,{}).get("title","")) != AFTERWORD:
        raise ValueError("Final chapter and afterword not confirmed by public index")
    return rows

def navigation_row(soup, url, expected_id, previews):
    if locator(url) != expected_id:
        raise ValueError(f"Unexpected linked page at ordinal {expected_id}")
    headings = [x.get_text(" ",strip=True) for x in soup.select("h1")]
    if len(headings) != 1 or not headings[0]:
        raise ValueError(f"Unique chapter heading not found at page {expected_id}")
    title = headings[0]
    row = dict(page_id=expected_id, url=url, title=title, ordinal=ordinal(title))
    if expected_id in previews:
        expected = previews[expected_id]
        if norm(title) != norm(expected["title"]):
            raise ValueError(f"Preview/reader heading disagreement at page {expected_id}")
    next_urls = set()
    for a in soup.select("a[href]"):
        label = norm(a.get_text(" ",strip=True))
        if label not in {"下一页","下一章","下一节","下一頁","下一個章節","下一個","下一篇","下一章>>","下一页>>"}:
            continue
        candidate=urljoin(url,a["href"])
        if locator(candidate) is not None:
            next_urls.add(candidate)
        elif candidate != CATALOG and not a["href"].startswith(("#","javascript:")):
            raise ValueError(f"Unexpected forward navigation at page {expected_id}")
    if expected_id < 514:
        if len(next_urls)!=1:
            raise ValueError(f"Unique public next link not found at page {expected_id}")
        next_url=next(iter(next_urls))
        if locator(next_url)!=expected_id+1:
            raise ValueError(f"Nonconsecutive public next link at page {expected_id}")
    else:
        if next_urls:
            raise ValueError("Unexpected additional chapter after known afterword")
        next_url=None
    return row,next_url

def body(soup, row):
    headers = [norm(x.get_text(" ",strip=True)) for x in soup.select("h1,h2,.chaptertitle,.chapter-title")]
    if norm(row["title"]) not in headers:
        raise ValueError(f"Chapter heading mismatch at page {row['page_id']}")
    if soup.select_one("form[action*='login'],.paywall,.chapter-locked,.captcha"):
        raise ValueError("Access restriction")
    if any(re.search(r"/\d+[_-]\d+\.html$", urlsplit(urljoin(row["url"],a["href"])).path) for a in soup.select("a[href]")):
        raise ValueError("Split-page navigation detected; needs separate validation")
    for selector in ("[itemprop=articleBody]","#content","#articlebody","#chaptercontent",".articlebody",".article-content",".read-content",".chapter-content"):
        node = soup.select_one(selector)
        if not node:
            continue
        node = BeautifulSoup(str(node),"html.parser")
        for element in node.select("script,style,iframe,noscript,svg,nav,header,footer,button,form,.ad,.ads,.advertisement,.chapter-nav,.author-note,.comments"):
            element.decompose()
        paragraphs = [p.get_text("",strip=True) for p in node.select("p")]
        paragraphs = [p for p in paragraphs if p]
        if not paragraphs:
            paragraphs=[s.strip() for s in node.get_text("\n",strip=True).splitlines() if s.strip()]
        text="\n\n".join(paragraphs).strip()
        n=len(CJK.findall(text))
        minimum=100 if row["ordinal"] is None else 300
        if n < minimum or len(paragraphs) < 3:
            continue
        if re.search(r"请先登录|登录后阅读|购买本章|解锁本章|请完成安全验证|内容未加载",text[:200]):
            raise ValueError("Login/payment/challenge/placeholder")
        return text+"\n", n
    raise ValueError(f"Unrecognized or short body at page {row['page_id']}")

def encrypt(data):
    pub=serialization.load_pem_public_key(PUBKEY)
    key=AESGCM.generate_key(bit_length=256)
    nonce=os.urandom(12)
    wrapped=pub.encrypt(key,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    return MAGIC+len(wrapped).to_bytes(2,"big")+wrapped+nonce+AESGCM(key).encrypt(nonce,data,MAGIC)

def run(out, tail=False):
    start_page=377 if tail else 1
    start_ordinal=371 if tail else 1
    expected_story=504-start_ordinal
    expected_pages=515-start_page
    out.mkdir(parents=True,exist_ok=True)
    receipt={"status":"NOT_COMPLETE","source":CATALOG,"expected_story_chapters":expected_story,"start_page":start_page,"start_ordinal":start_ordinal,
             "verified_story_chapters":0,"verified_source_pages":0,"visited_source_pages":0,
             "omitted_supplements":[]}
    records=[]
    combined=[]
    files=io.BytesIO()
    def save():
        (out/"receipt.json").write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    def finalize(path, status):
        data=("\n\n".join(combined)+"\n").encode("utf-8")
        manifest={"source":CATALOG,"discovery":"public_next_links","status":status,
                  "chapters":records,"omitted_supplements":receipt["omitted_supplements"],
                  "combined_sha256":hashlib.sha256(data).hexdigest(),
                  "verified_story_chapters":receipt["verified_story_chapters"],
                  "start_page":start_page,"start_ordinal":start_ordinal}
        with zipfile.ZipFile(files,"a",compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("combined.txt",data)
            z.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2))
        with zipfile.ZipFile(files) as z:
            if z.testzip() is not None:
                raise ValueError("ZIP CRC check failed")
            for r in records:
                if hashlib.sha256(z.read(r["file"])).hexdigest()!=r["file_sha256"]:
                    raise ValueError("ZIP hash check failed")
            if hashlib.sha256(z.read("combined.txt")).hexdigest()!=manifest["combined_sha256"]:
                raise ValueError("Combined hash check failed")
        ciphertext=encrypt(files.getvalue())
        (out/path).write_bytes(ciphertext)
        return hashlib.sha256(ciphertext).hexdigest()
    try:
        source=Source()
        previews=preview_rows(source.get(CATALOG))
        receipt["catalog_preview_entries"]=len(previews)
        receipt["status"]="PREVIEW_VERIFIED"
        receipt["discovery"]="public_next_links"
        save()
        print(f"Preview verified: {len(previews)} entries; following public next links",flush=True)
        hashes_seen=set()
        seen_story=[]
        current_url=previews[1]["url"]
        if tail:
            predecessor=BASE+ROOT+"376.html"
            row,current_url=navigation_row(source.get(predecessor),predecessor,376,previews)
            if row["ordinal"]!=370 or locator(current_url)!=377:
                raise ValueError("Verified prefix boundary changed")
        with zipfile.ZipFile(files,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for page_id in range(start_page,515):
                soup=source.get(current_url)
                row,next_url=navigation_row(soup,current_url,page_id,previews)
                number=row["ordinal"]
                if number is not None:
                    if number != len(seen_story)+start_ordinal or number>503:
                        raise ValueError(f"Unexpected story ordinal {number} at page {page_id}; expected {len(seen_story)+start_ordinal}")
                try:
                    text,n=body(soup,row)
                except ValueError as exc:
                    # Only the independently diagnosed non-story notice is eligible.
                    # Never waive a story-body or access restriction failure.
                    known_notices={168:"改名了",377:"开新书啦！！！！"}
                    if (page_id not in known_notices or number is not None or norm(row["title"])!=norm(known_notices[page_id])
                            or str(exc)!=f"Unrecognized or short body at page {page_id}"):
                        raise
                    node=soup.select_one("[itemprop=articleBody]")
                    if node is None or CJK.search(node.get_text()):
                        raise
                    receipt["omitted_supplements"].append({**row,"reason":"Verified non-story notice; source body has no CJK text","next_url":next_url})
                    receipt["visited_source_pages"]+=1
                    save()
                    print(f"Recorded omitted non-story notice at page {page_id}",flush=True)
                    current_url=next_url
                    continue
                digest=hashlib.sha256(text.encode("utf-8")).hexdigest()
                if digest in hashes_seen:
                    raise ValueError(f"Duplicate body at page {page_id}")
                hashes_seen.add(digest)
                name=f"chapters/{number:04d}.txt" if number is not None else f"supplement/page-{page_id:04d}.txt"
                full=row["title"]+"\n\n"+text
                data=full.encode("utf-8")
                z.writestr(name,data)
                combined.append(full.rstrip())
                records.append({**row,"file":name,"cjk_chars":n,"body_sha256":digest,"file_sha256":hashlib.sha256(data).hexdigest(),"next_url":next_url})
                if number is not None:
                    seen_story.append(number)
                receipt["verified_source_pages"]+=1
                receipt["visited_source_pages"]+=1
                receipt["verified_story_chapters"]+=int(number is not None)
                receipt["status"]="COLLECTING"
                save()
                if page_id==start_page or page_id%25==0 or page_id==514:
                    print(f"Visited {page_id}/514 physical pages, {receipt['verified_story_chapters']}/{expected_story} numbered chapters in this range",flush=True)
                current_url=next_url
            if seen_story != list(range(start_ordinal,504)) or current_url is not None:
                raise ValueError("Final public navigation coverage check failed")
        if (receipt["verified_story_chapters"]!=expected_story or receipt["visited_source_pages"]!=expected_pages
                or len(records)+len(receipt["omitted_supplements"])!=expected_pages):
            raise ValueError("Completeness gate failed")
        archive_status=("COMPLETE_TAIL" if tail else "COMPLETE_STORY")+("_SUPPLEMENTS_PARTIAL" if receipt["omitted_supplements"] else "_ENCRYPTED")
        digest=finalize("quanben-scp.zip.enc",archive_status)
        receipt.update(status=archive_status,encrypted_sha256=digest,cjk_chars=sum(r["cjk_chars"] for r in records))
    except Exception as exc:
        receipt.update(status="BLOCKED_OR_INCOMPLETE",error=type(exc).__name__+": "+str(exc)[:700])
        if records:
            try:
                # The with block has closed the partial ZIP. Repack only validated records.
                prior=files
                files=io.BytesIO()
                with zipfile.ZipFile(prior) as original, zipfile.ZipFile(files,"w",compression=zipfile.ZIP_DEFLATED) as partial:
                    for row in records:
                        data=original.read(row["file"])
                        if hashlib.sha256(data).hexdigest()!=row["file_sha256"]:
                            raise ValueError("Partial archive hash mismatch")
                        partial.writestr(row["file"],data)
                receipt["partial_encrypted_sha256"]=finalize("quanben-scp-partial.zip.enc","PARTIAL")
            except Exception as partial_exc:
                receipt["partial_archive_error"]=type(partial_exc).__name__+": "+str(partial_exc)[:300]
        save()
        print(json.dumps(receipt,ensure_ascii=False),flush=True)
        return 1
    save()
    print(json.dumps(receipt,ensure_ascii=False),flush=True)
    return 0

def self_test():
    assert [ordinal(s) for s in ["第一章","第十章","第十一章","第二百五十二章","第五百零三章","第503章",AFTERWORD]]==[1,10,11,252,503,503,None]
    assert locator(BASE+ROOT+"513.html")==513
    assert locator("https://example.com"+ROOT+"513.html") is None
    links=[]
    for i in range(1,515):
        title=(f"第{i}章 test" if i<=502 else (f"Extra {i}" if i<=512 else ("第503章 test" if i==513 else AFTERWORD)))
        links.append(f'<a href="{i}.html">{title}</a>')
    soup=BeautifulSoup(f"<h1>{BOOK}</h1><p>{AUTHOR}</p>"+"".join(links),"html.parser")
    rows=catalog_rows(soup)
    assert len(rows)==514
    assert rows[-2]["ordinal"]==503
    sample=BeautifulSoup("<h1>第1章 test</h1><div id='content'>"+("<p>示例文字段落。"*1+"测"*110+"</p>")*3+"</div>","html.parser")
    assert body(sample,rows[0])[1]>=300
    assert encrypt(b"fixture").startswith(MAGIC)
    try:
        catalog_rows(BeautifulSoup(f"<h1>{BOOK}</h1><p>{AUTHOR}</p>"+"".join(links[1:]),"html.parser"))
    except ValueError:
        pass
    else:
        raise AssertionError("Missing entry accepted")
    preview=preview_rows(soup)
    assert preview[1]["ordinal"]==1 and preview[513]["ordinal"]==503
    linked=BeautifulSoup("<h1>第1章 test</h1><a href='2.html'>下一页</a>","html.parser")
    row,next_url=navigation_row(linked,BASE+ROOT+"1.html",1,preview)
    assert row["ordinal"]==1 and next_url==BASE+ROOT+"2.html"
    broken=BeautifulSoup("<h1>第1章 test</h1><a href='3.html'>下一页</a>","html.parser")
    try:
        navigation_row(broken,BASE+ROOT+"1.html",1,preview)
    except ValueError:
        pass
    else:
        raise AssertionError("Skipped next page accepted")
    from unittest.mock import Mock, patch
    src=Source.__new__(Source)
    src.session=Mock()
    src.delay=3.0
    src.last=0.0
    ok=Mock(status_code=200,headers={})
    with patch.object(time,"sleep"):
        src.session.get.side_effect=[requests.exceptions.ConnectTimeout("fixture"),ok]
        assert src.request(BASE+"/robots.txt",30) is ok
        assert src.session.get.call_count==2
        for status in (403,429,503):
            src.session.get.reset_mock()
            denied=Mock(status_code=status,headers={"Retry-After":"120"} if status==503 else {})
            src.session.get.side_effect=[denied]
            assert src.request(BASE+"/robots.txt",30) is denied
            assert src.session.get.call_count==1
        src.session.get.reset_mock()
        src.session.get.side_effect=[requests.exceptions.ConnectTimeout("fixture")]*3
        try:
            src.request(BASE+"/robots.txt",30)
        except requests.exceptions.ConnectTimeout:
            pass
        else:
            raise AssertionError("Exhausted retry accepted")
        assert src.session.get.call_count==3
    print("Offline regression checks passed")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--authorized",action="store_true")
    p.add_argument("--tail",action="store_true")
    p.add_argument("--out",type=Path,default=Path("out/quanben-scp"))
    args=p.parse_args()
    if args.self_test:
        self_test()
    elif args.authorized:
        sys.exit(run(args.out,tail=args.tail))
    else:
        p.error("Explicit authorization required")
