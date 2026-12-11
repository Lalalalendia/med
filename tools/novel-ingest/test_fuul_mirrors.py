"""Offline contract coverage for FUUL-derived MED mirror profiles."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import source_ingest as mod


class Response:
    def __init__(self, body, status=200):
        self.text = body
        self.status_code = status
        self.headers = {"content-type": "text/html; charset=utf-8"}


class Session:
    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        assert kwargs["allow_redirects"] is False
        sequence = self.routes[url]
        return sequence.pop(0) if len(sequence) > 1 else sequence[0]


BODY = "苏寒看着远方，基金会开始新的行动。" * 30
ROOT = "https://twkan.com"
BOOK = ROOT + "/book/100404.html"
TOC = ROOT + "/ajax_novels/chapterlist/100404.html"
ONE = ROOT + "/txt/100404/100"
TWO = ROOT + "/txt/100404/200"
CATALOG = """<ul>
<li><a href="/txt/100404/200">第2章 第二章</a></li>
<li><a href="/txt/100404/100">第1章 第一章</a></li>
<li><a href="/txt/100404/100?x=1">第1章 第一章</a></li>
<li><a href="/txt/555/300">第3章 别的书</a></li>
</ul>"""


class FuulMirrorTests(unittest.TestCase):
    def test_profiles_and_catalog_identity(self):
        for source in ("101kks", "101kanshu", "twkan"):
            host = mod.MIRRORS[source].host
            adapter = mod.make_adapter(source, "https://" + host + "/book/100404.html")
            self.assertTrue(adapter.catalog_url.endswith("/ajax_novels/chapterlist/100404.html"))
            self.assertEqual([x.ordinal for x in adapter.parse_catalog(CATALOG)], [1, 2])
        timo = mod.make_adapter("timotxt", "https://www.timotxt.com/2404580687/")
        self.assertTrue(timo.catalog_url.endswith("/2404580687/dir"))
        self.assertEqual(timo.parse_catalog('<a href="/2404580687/777.html">第20章 大会（20-21章）</a>')[0].ordinal, 20)

    def test_shuba_no_cross_chapter_merge(self):
        adapter = mod.make_adapter("69shuba", "https://www.69shuba.com/book/50.htm")
        url = "https://www.69shuba.com/txt/50/101.htm"
        html = '<div class="txtnav"><h1>第1章</h1><p>' + BODY + '</p><div class="ads">垃圾</div></div><a href="/txt/50/102.htm">下一章</a>'
        self.assertNotIn("垃圾", adapter.parse_body(html))
        self.assertIsNone(mod.next_physical_page("69shuba", url, url, html))
        self.assertEqual(mod.next_physical_page("69shuba", url, url, '<a href="/txt/50/101_2.htm">下一页</a>'),
                         "https://www.69shuba.com/txt/50/101_2.htm")
        with self.assertRaises(ValueError):
            mod.next_physical_page("69shuba", url, url, '<a href="/txt/50/102.htm">下一页</a>')

    def test_transient_retry_only_failed_chapter(self):
        session = Session({
            ROOT + "/robots.txt": [Response("User-agent: *\nAllow: /")],
            TOC: [Response(CATALOG)],
            ONE: [Response('<div id="txtcontent0">' + BODY + '</div>')],
            TWO: [Response("", 503), Response('<div id="txtcontent0">' + BODY + "不同的结尾。</div>")],
        })
        with tempfile.TemporaryDirectory() as td, patch.object(mod.time, "sleep"):
            result = mod.run_ingest(source="twkan", book_url=BOOK, start=1, end=2,
                                    out_dir=Path(td) / "out", session=session, min_chars=100)
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(session.calls.count(ONE), 1)
            self.assertEqual(session.calls.count(TWO), 2)
            self.assertEqual(result["chapters"][1]["attempts"], 2)

    def test_rate_limit_stops_domain_and_preserves_receipts(self):
        session = Session({
            ROOT + "/robots.txt": [Response("User-agent: *\nAllow: /")],
            TOC: [Response(CATALOG)],
            ONE: [Response("", 429)],
        })
        with tempfile.TemporaryDirectory() as td, patch.object(mod.time, "sleep"):
            result = mod.run_ingest(source="twkan", book_url=BOOK, start=1, end=2,
                                    out_dir=Path(td) / "out", session=session, min_chars=100)
            self.assertEqual(result["status"], "PARTIAL")
            self.assertEqual([x["status"] for x in result["chapters"]], ["rate_limited", "deferred"])
            self.assertNotIn(TWO, session.calls)

    def test_catalog_conflicts_and_unresolved_gap(self):
        adapter = mod.make_adapter("twkan", BOOK)
        with self.assertRaises(mod.IngestError):
            adapter.parse_catalog(CATALOG.replace("第2章", "第1章"))
        self.assertEqual(adapter.parse_catalog(CATALOG.replace("第2章", "第3章"))[1].ordinal, 3)

    def test_merged_title_is_only_catalog_evidence(self):
        adapter = mod.make_adapter("timotxt", "https://www.timotxt.com/2404580687/")
        entries = adapter.parse_catalog(
            '<a href="/2404580687/20.html">第20章 大会（20-21章）</a>'
            '<a href="/2404580687/21.html">第22章 第二十二章</a>'
        )
        self.assertEqual([(x.ordinal, x.source_id) for x in entries], [(20, "20"), (22, "21")])
        info = mod.analyze_catalog_ranges([mod.asdict(x) for x in entries], [19, 21])
        self.assertEqual(info["gaps_with_merge_claim"], [21])
        self.assertEqual(info["unexplained_gaps"], [19])
        self.assertFalse(info["merged_title_claims"][0]["body_verified"])
        self.assertEqual(info["merged_title_claims"][0]["unverified_ordinals"], [21])

    def test_merged_claim_conflict_is_not_explained(self):
        adapter = mod.make_adapter("timotxt", "https://www.timotxt.com/2404580687/")
        entries = adapter.parse_catalog(
            '<a href="/2404580687/20.html">第20章 大会（20-22章）</a>'
            '<a href="/2404580687/21.html">第21章 独立章节</a>'
            '<a href="/2404580687/23.html">第23章 结尾</a>'
        )
        info = mod.analyze_catalog_ranges([mod.asdict(x) for x in entries], [22])
        self.assertEqual(info["merged_title_claims"][0]["conflicting_ordinals"], [21])
        self.assertEqual(info["gaps_with_merge_claim"], [])
        self.assertEqual(info["unexplained_gaps"], [22])

    def test_merged_claim_does_not_create_verified_raw(self):
        root = "https://www.timotxt.com"
        session = Session({
            root + "/robots.txt": [Response("User-agent: *\nAllow: /")],
            root + "/2404580687/dir": [Response(
                '<a href="/2404580687/20.html">第20章 大会（20-21章）</a>'
                '<a href="/2404580687/21.html">第22章 下一场景</a>')],
            root + "/2404580687/20.html": [Response('<div class="chapter-content">' + BODY + '</div>')],
            root + "/2404580687/21.html": [Response('<div class="chapter-content">' + BODY + "不同的结尾。</div>")],
        })
        with tempfile.TemporaryDirectory() as td, patch.object(mod.time, "sleep"):
            output = Path(td) / "out"
            result = mod.run_ingest(source="timotxt", book_url=root + "/2404580687/",
                                    start=20, end=22, out_dir=output, session=session, min_chars=100)
            self.assertEqual(result["status"], "PARTIAL")
            self.assertEqual(result["ok_count"], 2)
            self.assertEqual(result["chapters"][1]["status"], "merged_title_unverified")
            self.assertFalse((output / "raw/0021.txt").exists())
            self.assertFalse((output / "combined.txt").exists())
            self.assertFalse(result["catalog_numbering"]["merged_title_claims"][0]["body_verified"])

    def test_ttks_slug_catalog_order_and_unnumbered_records(self):
        book = "sample-book"
        root = "https://ttks.tw/novel/chapters/" + book + "/"
        adapter = mod.make_adapter("ttks", root + "index.html")
        html = (
            '<h3>最新章節</h3><a href="4.html">第3章 最新</a>'
            '<h3>全部章節</h3><a href="1.html">第1章 开头</a>'
            '<a href="2.html">公告</a><a href="3.html">第2章 继续</a>'
            '<a href="4.html?track=1">第3章 结尾</a>'
            '<a href="/novel/chapters/other/5.html">第4章 别的书</a>'
            '<a href="https://www.ttks.tw/novel/chapters/sample-book/5.html">第4章 别的主机</a>'
        )
        self.assertEqual(adapter.catalog_url, root + "index.html")
        self.assertEqual([(x.ordinal, x.source_id) for x in adapter.parse_catalog(html)],
                         [(1, "1"), (2, "3"), (3, "4")])
        self.assertEqual(adapter.catalog_layout["physical_records"], 4)
        self.assertEqual(adapter.catalog_layout["unnumbered_records"][0]["source_id"], "2")
        self.assertEqual(adapter.catalog_layout["method"], "full_catalogue_heading")

    def test_ttks_last_occurrence_fallback(self):
        adapter = mod.make_adapter("ttks", "https://ttks.tw/novel/chapters/sample/index.html")
        html = ('<a href="3.html">第3章 old</a><a href="1.html">第1章 first</a>'
                '<a href="2.html">第2章 second</a><a href="3.html">第3章 final</a>')
        self.assertEqual([x.title for x in adapter.parse_catalog(html)], ["first", "second", "final"])
        self.assertEqual(adapter.catalog_layout["method"], "last_occurrence_fallback")

    def test_ttks_paragraph_reader_and_inline_ad(self):
        adapter = mod.make_adapter("ttks", "https://ttks.tw/novel/chapters/sample/index.html")
        html = ('<div class="content"><p>' + BODY + ' 天天看小說體驗棒，𝓽𝓽𝓴.𝓽𝔀超讚</p>'
                '<p>〖寫到這裡我希望讀者記一下我們域名 天天看小說〗</p>'
                '<p>下一段正文。</p></div><a href="2.html">下一章</a>')
        text = adapter.parse_body(html)
        self.assertIn(BODY, text)
        self.assertIn("下一段正文", text)
        self.assertNotIn("天天看小說", text)
        self.assertIsNone(mod.next_physical_page("ttks", adapter.catalog_url, adapter.catalog_url, html))
        with self.assertRaises(mod.IngestError):
            adapter.parse_body('<title>Just a moment</title><div class="content"><p>Verify you are human</p></div>')

    def test_robots_disallows_before_catalog(self):
        session = Session({ROOT + "/robots.txt": [Response("User-agent: *\nDisallow: /")]})
        with tempfile.TemporaryDirectory() as td:
            result = mod.run_ingest(source="twkan", book_url=BOOK, start=1, end=2,
                                    out_dir=Path(td) / "out", session=session)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(session.calls, [ROOT + "/robots.txt"])


if __name__ == "__main__":
    unittest.main()
