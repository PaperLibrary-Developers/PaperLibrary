"""各版本更新说明（GitHub Release notes）：解析、HTML 提纯、缓存累积与降级。

不联网：feed 用内联 fixture，拉取函数注入。
"""
from __future__ import annotations

import html
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from paperlib.update import notes  # noqa: E402


def _entry(tag, title, body_html, updated="2026-11-24T06:14:45Z", repo="PaperLibrary-Developers/PaperLibrary"):
    return """
  <entry>
    <id>tag:github.com,2008:Repository/1/%s</id>
    <updated>%s</updated>
    <link rel="alternate" type="text/html" href="https://github.com/%s/releases/tag/%s"/>
    <title>%s</title>
    <content type="html">%s</content>
  </entry>""" % (tag, updated, repo, tag, html.escape(title), html.escape(body_html))


def _feed(*entries):
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            + "".join(entries) + "</feed>").encode("utf-8")


V201_BODY = """<h1>PaperLibrary v2.0.1（HELIX）更新说明</h1>
<ul>
<li>发布日期：2026-11-24</li>
<li>版本：2.0.1（tag <code>v2.0.1</code>）</li>
<li>对比版本：v2.0（2.0.0）</li>
</ul>
<h2>本次更新看点</h2>
<ol>
<li><strong>主页卡片更紧凑</strong>：卡片更矮。</li>
<li><strong>打开原文目录不再躲在后台</strong>：前台焦点正常。</li>
</ol>
<h2>更新内容</h2>
<h3>界面</h3>
<ul>
<li>主页改为紧凑布局（<code>99995acc</code>）。</li>
<li>新增前端单测。</li>
</ul>
<script>alert(1)</script>
<img src="x" onerror="alert(2)">"""

V20_BODY = """<h1>PaperLibrary v2.0（HELIX）更新说明</h1>
<ul><li>发布日期：2026-11-23</li><li>对比版本：v1.9.1（1.9.1）</li></ul>
<h2>本次更新看点</h2>
<ol><li>代号改为 HELIX。</li><li>主页改成文件夹卡片入口。</li><li>图表随入库自动提取。</li></ol>"""


def fixture_feed():
    return _feed(
        _entry("v2.0", "PaperLibrary v2.0 HELIX", V20_BODY,
               updated="2026-11-23T16:48:13Z"),
        _entry("v2.0.1", "PaperLibrary v2.0.1 HELIX", V201_BODY),
    )


class ParseFeedTest(unittest.TestCase):
    def test_parses_both_versions_newest_first(self):
        items = notes.parse_feed(fixture_feed(), "2026-11-29T00:00:00Z")
        self.assertEqual([item["tag"] for item in items], ["v2.0.1", "v2.0"])
        top = items[0]
        self.assertEqual(top["id"], "v2.0.1")
        self.assertEqual(top["version"], "2.0.1")
        self.assertEqual(top["title"], "PaperLibrary v2.0.1 HELIX")
        self.assertEqual(top["badge"], "版本更新 · v2.0.1")
        self.assertEqual(top["date"], "2026-11-24")
        self.assertEqual(top["url"],
                         "https://github.com/PaperLibrary-Developers/PaperLibrary/releases/tag/v2.0.1")
        self.assertEqual(len(top["bullets"]), 2)
        self.assertIn("主页卡片更紧凑：卡片更矮。", top["bullets"][0])
        # 元信息块不算更新条目；脚本内容也不能被计入（V201_BODY 里塞了 <script>）
        self.assertEqual(top["body"], "从 v2.0（2.0.0）升级到 v2.0.1，本版共 4 项更新。")

    def test_major_bump_uses_big_update_badge(self):
        items = notes.parse_feed(fixture_feed(), "")
        self.assertEqual(items[1]["badge"], "重大更新 · v2.0")

    def test_html_is_stripped_and_scripts_never_reach_output(self):
        items = notes.parse_feed(fixture_feed(), "")
        dumped = json.dumps(items, ensure_ascii=False)
        self.assertNotIn("<script", dumped)
        self.assertNotIn("onerror", dumped)
        self.assertNotIn("alert(1)", dumped)
        self.assertNotIn("<", dumped)

    def test_blocks_keep_list_structure(self):
        blocks = notes.html_to_blocks("<h2>看点</h2><ol><li>甲</li><li>乙</li></ol>")
        self.assertEqual(blocks, [("h2", "看点"), ("li", "甲"), ("li", "乙")])

    def test_bad_feed_raises_notes_error(self):
        with self.assertRaises(notes.NotesError):
            notes.parse_feed(b"")
        with self.assertRaises(notes.NotesError):
            notes.parse_feed(b"not xml")
        with self.assertRaises(notes.NotesError):
            notes.parse_feed(b'<?xml version="1.0"?><!DOCTYPE x><feed/>')
        with self.assertRaises(notes.NotesError):
            notes.parse_feed(b"<rss></rss>")

    def test_broken_entry_does_not_sink_the_feed(self):
        feed = _feed(_entry("v2.0.1", "ok", V201_BODY),
                     '<entry><title>missing link</title></entry>')
        items = notes.parse_feed(feed, "")
        self.assertEqual([item["tag"] for item in items], ["v2.0.1"])


class CacheAndDegradeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pl-notes-"))
        # 失败退避是进程级状态，逐用例重置避免互相影响
        notes._last_failure_ts = 0.0

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fetch_then_cache_then_stale(self):
        calls = []

        def fake_fetch():
            calls.append(1)
            return fixture_feed()

        first = notes.load(self.tmp, fetch=fake_fetch, now=1_000_000.0)
        self.assertEqual(first["source"], "github")
        self.assertTrue(first["ok"])
        self.assertEqual(first["current"]["tag"], "v2.0.1")
        self.assertEqual(len(first["history"]), 2)
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.tmp / notes.CACHE_NAME).is_file())

        second = notes.load(self.tmp, fetch=fake_fetch, now=1_000_000.0 + 60)
        self.assertEqual(second["source"], "cache")
        self.assertEqual(len(calls), 1)

        def boom():
            raise OSError("network down")

        third = notes.load(self.tmp, fetch=boom, now=1_000_000.0 + notes.CACHE_TTL_SECONDS + 1)
        self.assertEqual(third["source"], "stale-cache")
        self.assertEqual(third["current"]["tag"], "v2.0.1")

    def test_history_accumulates_across_feed_windows(self):
        old = notes.load(self.tmp, fetch=lambda: _feed(_entry("v1.8", "v1.8", V20_BODY)),
                         now=1000.0)
        self.assertEqual(old["current"]["tag"], "v1.8")
        new = notes.load(self.tmp,
                         fetch=lambda: fixture_feed(),
                         now=1000.0 + notes.CACHE_TTL_SECONDS + 1)
        tags = [item["tag"] for item in new["history"]]
        self.assertEqual(tags, ["v2.0.1", "v2.0", "v1.8"])

    def test_no_cache_and_failure_reports_none(self):
        notes._last_failure_ts = 0.0

        def boom():
            raise OSError("network down")

        result = notes.load(self.tmp, fetch=boom, now=1.0)
        self.assertEqual(result["source"], "none")
        self.assertFalse(result["ok"])
        self.assertIsNone(result["current"])
        self.assertEqual(result["history"], [])
        self.assertEqual(sorted(result), ["current", "fetchedAt", "history", "ok", "source"])

    def test_failure_backoff_stops_retrying(self):
        calls = []

        def boom():
            calls.append(1)
            raise OSError("network down")

        start = 10_000.0
        self.assertEqual(notes.load(self.tmp, fetch=boom, now=start)["source"], "none")
        self.assertEqual(notes.load(self.tmp, fetch=boom, now=start + 60)["source"], "none")
        self.assertEqual(len(calls), 1, "退避窗口内不应再次请求网络")
        notes.load(self.tmp, fetch=boom, now=start + notes.FAIL_BACKOFF_SECONDS + 1)
        self.assertEqual(len(calls), 2, "退避窗口过后应重试一次")

    def test_failure_backoff_serves_cache_without_network(self):
        notes.load(self.tmp, fetch=fixture_feed, now=2000.0)
        calls = []

        def boom():
            calls.append(1)
            raise OSError("network down")

        failed = notes.load(self.tmp, fetch=boom, now=2000.0 + notes.CACHE_TTL_SECONDS + 1)
        self.assertEqual(failed["source"], "stale-cache")
        again = notes.load(self.tmp, fetch=boom, now=2000.0 + notes.CACHE_TTL_SECONDS + 60)
        self.assertEqual(again["source"], "stale-cache")
        self.assertEqual(len(calls), 1)

    def test_corrupt_cache_is_ignored(self):
        (self.tmp / notes.CACHE_NAME).write_text("{not json", encoding="utf-8")
        result = notes.load(self.tmp, fetch=fixture_feed, now=5.0)
        self.assertEqual(result["source"], "github")
        self.assertEqual(result["current"]["tag"], "v2.0.1")

    def test_merge_keeps_unknown_and_prefers_fresh(self):
        cached = [{"id": "v1.0", "tag": "v1.0", "title": "old"}]
        fresh = [{"id": "v1.0", "tag": "v1.0", "title": "new"},
                 {"id": "v1.1", "tag": "v1.1", "title": "next"}]
        merged = notes.merge_entries(cached, fresh)
        self.assertEqual([item["tag"] for item in merged], ["v1.1", "v1.0"])
        self.assertEqual(merged[1]["title"], "new")


if __name__ == "__main__":
    unittest.main()
