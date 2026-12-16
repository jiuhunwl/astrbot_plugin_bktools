"""官方机器人「一次解析一条消息」合并输出的回归测试。

背景：`official_card_only` 只挡视频/音频本体，挡不住「正在解析」提示、
多个文本节点分开发、封面单独发。v1.7.34 新增 `official_merge_output`
总开关，把文本节点并成一张卡片，并省掉提示消息；显式写死
`official_card_only=false` 时仍尊重原配置。
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest.mock import AsyncMock, patch

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk  # noqa: E402
from test_short_video_card import _MDEvent  # noqa: E402


def _plugin(**message_cfg):
    cfg = {
        "opening_enable": True,
        "opening_text": "正在解析，请稍候…",
        "short_video_text_metadata": True,
    }
    cfg.update(message_cfg)
    return bk.BKToolsPlugin(
        object(),
        {"message": cfg, "video_threshold": {"threshold_enabled": False}},
    )


def _nodes(*texts):
    return [
        bk.Node(name="BKtools", uin=10000, content=[bk.Plain(text)])
        for text in texts
    ]


class MergeHelpersTests(unittest.TestCase):
    def test_merge_plain_nodes(self):
        plugin = _plugin()
        event = _MDEvent("qq_official")
        nodes = _nodes("标题：作品A", "作者：小明", "视频直链：https://x.com/a.mp4")
        merged = plugin._merge_plain_nodes(event, nodes, 4000)
        self.assertEqual(len(merged), 1)
        text = str(merged[0].content[0].text)
        self.assertIn("标题：作品A", text)
        self.assertIn("作者：小明", text)
        self.assertIn("视频直链", text)

    def test_single_plain_node_untouched(self):
        plugin = _plugin()
        nodes = _nodes("标题：作品A")
        self.assertIs(plugin._merge_plain_nodes(_MDEvent("qq_official"), nodes, 4000), nodes)

    def test_overflow_folds_at_sentence_boundary(self):
        plugin = _plugin()
        long_text = ("第一行。" * 300)
        nodes = _nodes(long_text, "尾部字段：值")
        merged = plugin._merge_plain_nodes(_MDEvent("qq_official"), nodes, 600)
        text = str(merged[0].content[0].text)
        self.assertIn("内容过长已折叠", text)
        self.assertLessEqual(len(text), 700)

    def test_enabled_only_on_card_platform(self):
        plugin = _plugin()
        self.assertTrue(plugin._official_merge_output_enabled(_MDEvent("qq_official")))
        self.assertFalse(plugin._official_merge_output_enabled(_MDEvent("aiocqhttp")))

    def test_can_be_disabled(self):
        plugin = _plugin(official_merge_output=False)
        self.assertFalse(plugin._official_merge_output_enabled(_MDEvent("qq_official")))


class MergeDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def _send(self, plugin, nodes, event=None):
        event = event or _MDEvent("qq_official")
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", new=AsyncMock(return_value=None)
        ), patch.object(
            bk.BKToolsPlugin, "_gallery_markdown_sizes", new=AsyncMock(return_value=[])
        ):
            await plugin._send_forward_as_plain(
                event, nodes, ("t", 0), "合并测试"
            )
        return event

    async def test_two_text_nodes_become_one_message(self):
        plugin = _plugin()
        event = await self._send(plugin, _nodes("标题：作品A", "作者：小明"))
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0].markdown, True)

    async def test_disabled_keeps_two_messages(self):
        plugin = _plugin(official_merge_output=False)
        event = await self._send(plugin, _nodes("标题：作品A", "作者：小明"))
        self.assertEqual(len(event.sent), 2)

    async def test_opening_sent_on_merge_by_default(self):
        """官机默认也要发「正在解析」：群里没有任何反馈，用户会以为没反应。"""
        plugin = _plugin()
        event = _MDEvent("qq_official")
        await plugin._maybe_opening(event)
        self.assertEqual(len(event.sent), 1)
        self.assertIn("正在解析", event.sent[0].text)

    async def test_opening_can_be_switched_off_for_card_platforms(self):
        plugin = _plugin(official_opening=False)
        event = _MDEvent("qq_official")
        await plugin._maybe_opening(event)
        self.assertEqual(event.sent, [])

    async def test_opening_kept_when_disabled(self):
        plugin = _plugin(official_merge_output=False)
        event = _MDEvent("qq_official")
        await plugin._maybe_opening(event)
        self.assertEqual(len(event.sent), 1)
        self.assertIn("正在解析", event.sent[0].text)

    async def test_opening_kept_on_non_card_platform(self):
        plugin = _plugin()
        event = _MDEvent("aiocqhttp")
        await plugin._maybe_opening(event)
        self.assertEqual(len(event.sent), 1)

    async def test_explicit_card_only_false_is_respected(self):
        # 用户显式关掉 official_card_only 时，合并模式不应把媒体本体也吞掉。
        # 测试桩里 Plain/Video 是同一个类，这里用独立类让 isinstance 能区分。
        class _Plain:
            def __init__(self, text=""):
                self.text = text

        class _Video:
            def __init__(self, file=""):
                self.file = file

        plugin = _plugin(official_card_only=False)
        nodes = [
            bk.Node(name="BKtools", uin=10000, content=[_Plain("标题：作品A")]),
            bk.Node(name="BKtools", uin=10000, content=[_Video("https://x.com/a.mp4")]),
        ]
        with patch.object(bk, "Plain", _Plain), patch.object(bk, "Video", _Video):
            event = await self._send(plugin, nodes)
        self.assertEqual(len(event.sent), 2)


if __name__ == "__main__":
    unittest.main()
