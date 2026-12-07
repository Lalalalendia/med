"""Offline synthetic fixtures only. No live source requests."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone
from zipfile import ZipFile

import shoutu_czbooks_local as m


class TestShoutu(unittest.TestCase):
    def item(self, n):
        return {"title": f"第{n}章 測試", "url": f"{m.BOOK}/test{n}"}

    def raw(self, n, char="測"):
        return (f"<html><head><title>第{n}章 測試</title></head>"
                f"<div class='content'><p>{char * 300}</p>"
                "<script>synthetic junk</script></div></html>").encode()

    def test_numbers(self):
        self.assertEqual(m.number("第五百四十六章"), 546)
        self.assertEqual(m.number("第七十六章"), 76)
        self.assertEqual(m.number("第100章"), 100)

    def test_catalog(self):
        raw = ("<a href='/n/uipc7e/test1'>第一章 測試</a>"
               "<a href='/n/uipc7e/test2'>第二章 測試</a>"
               "<a href='https://invalid.example/test'>第二章 測試</a>").encode()
        self.assertEqual(set(m.catalog(raw, 2)), {1, 2})
        with self.assertRaises(m.Stop):
            m.catalog(raw, 3)

    def test_strict_utf8(self):
        with self.assertRaises(m.Stop):
            m.parse_html(b"\xff\xfe")
        self.assertEqual(m.parse_html("測試".encode("utf-8")).get_text(), "測試")

    def test_conflicting_links(self):
        raw = ("<a href='/n/uipc7e/test1'>第一章</a>"
               "<a href='/n/uipc7e/test2'>第一章</a>").encode()
        with self.assertRaises(m.Stop):
            m.catalog(raw, 1)

    def test_body(self):
        body, han = m.extract(self.raw(1), 1)
        self.assertEqual(han, 300)
        self.assertNotIn("junk", body)
        with self.assertRaises(m.Stop):
            m.extract(self.raw(1), 2)
        with self.assertRaises(m.Stop):
            m.extract("<title>第一章</title><div class='content'>請先登入</div>".encode(), 1)

    def test_assemble_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = m.local_output(Path(tmp) / "output")
            manifest = m.load_manifest(out, 2)
            items = {n: self.item(n) for n in (1, 2)}
            for n, char in ((1, "測"), (2, "試")):
                body, han = m.extract(self.raw(n, char), n)
                data = body.encode()
                m.write_atomic(m.chapter_path(out, n), data)
                manifest["records"][str(n)] = dict(
                    items[n], han_chars=han, body_sha256=m.digest(data),
                    file_sha256=m.digest(data))
            m.assemble(out, manifest, items, 2)
            with ZipFile(out / "shoutu-czbooks-001-002.zip") as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(len(z.namelist()), 4)
                self.assertEqual(json.loads(z.read("manifest.json"))["status"], "COMPLETE")
            m.chapter_path(out, 1).write_text("tampered", encoding="utf-8")
            with self.assertRaises(m.Stop):
                m.assemble(out, manifest, items, 2)

    def test_outside_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / ".git").mkdir()
            with self.assertRaises(m.Stop):
                m.local_output(p / "output")

    def test_retry_after(self):
        now = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
        self.assertEqual(m.rate_limit_wait(None, now), 3600)
        self.assertEqual(m.rate_limit_wait("60", now), 3600)
        self.assertEqual(m.rate_limit_wait("7200", now), 7200)
        self.assertEqual(m.rate_limit_wait("Mon, 07 Dec 2026 15:30:00 GMT", now), 5401)
        self.assertEqual(m.rate_limit_wait("invalid", now), 3600)

    def test_429_wait_once_then_stop(self):
        client = m.Client(10)
        blocked = MagicMock()
        blocked.__enter__.return_value = blocked
        blocked.status_code = 429
        blocked.headers = {"Retry-After": "30"}
        with patch.object(client.session, "get", return_value=blocked) as get:
            with patch.object(m.time, "sleep") as sleep:
                with self.assertRaisesRegex(m.Stop, "429 repeated"):
                    client.get("https://czbooks.net/robots.txt", robots=True)
                self.assertEqual(get.call_count, 2)
                sleep.assert_any_call(3600)

    def test_429_long_retry_after_stops(self):
        client = m.Client(10)
        blocked = MagicMock()
        blocked.__enter__.return_value = blocked
        blocked.status_code = 429
        blocked.headers = {"Retry-After": "86400"}
        with patch.object(client.session, "get", return_value=blocked) as get:
            with patch.object(m.time, "sleep"):
                with self.assertRaisesRegex(m.Stop, "86400"):
                    client.get("https://czbooks.net/robots.txt", robots=True)
                get.assert_called_once()

    def test_client_rejects_unexpected_url(self):
        client = m.Client(3)
        with patch.object(client.session, "get") as get:
            with self.assertRaises(m.Stop):
                client.get("https://invalid.example/")
            get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
