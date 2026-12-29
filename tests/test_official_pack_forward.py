"""官方机器人「打包消息」（Nodes 折叠成一条自定义 Markdown）的回归测试。

背景：QQ 官方发送接口没有合并转发类型（msg_type 仅 0/2/7/8），合并转发只在
接收方向存在（message_type=102 聊天记录）。official_pack_forward 打开后，
把 Nodes 按序折叠进一条自定义 Markdown（节点间 `***` 分隔），经官方卡片
通道一次发出，形态对齐 QBridge 等适配器在官方渠道的合并转发实现。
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
        "opening_enable": False,
        "official_markdown": True,
        "official_buttons": False,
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


class FoldNodesTests(unittest.TestCase):
    def test_plain_nodes_joined_with_separator(self):
        md = bk._fold_nodes_to_official_markdown(_nodes("标题：作品A", "作者：小明"))
        self.assertEqual(md, "标题：作品A\n\n***\n\n作者：小明")

    def test_empty_nodes(self):
        self.assertEqual(bk._fold_nodes_to_official_markdown([]), "")
        empty = [bk.Node(name="BKtools", uin=10000, content=[bk.Plain("   ")])]
        self.assertEqual(bk._fold_nodes_to_official_markdown(empty), "")

    def test_overflow_folds_at_node_boundary(self):
        md = bk._fold_nodes_to_official_markdown(
            _nodes("第一段" * 100, "第二段" * 100), max_chars=500
        )
        self.assertIn("第一段", md)
        self.assertNotIn("第二段", md)
        self.assertIn("内容过长已折叠", md)
        self.assertLessEqual(len(md), 540)


class GateTests(unittest.TestCase):
    def test_disabled_by_default(self):
        plugin = _plugin()
        self.assertFalse(plugin._official_pack_forward_enabled(_MDEvent("qq_official")))

    def test_enabled_on_official_bot(self):
        plugin = _plugin(official_pack_forward=True)
        self.assertTrue(plugin._official_pack_forward_enabled(_MDEvent("qq_official")))

    def test_not_applied_to_non_card_platform(self):
        plugin = _plugin(official_pack_forward=True)
        self.assertFalse(plugin._official_pack_forward_enabled(_MDEvent("aiocqhttp")))


class SendTests(unittest.IsolatedAsyncioTestCase):
    async def test_packed_forward_goes_out_as_single_markdown_message(self):
        plugin = _plugin(official_pack_forward=True)
        event = _MDEvent("qq_official")
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", new=AsyncMock(return_value=None)
        ), patch.object(
            bk.BKToolsPlugin, "_gallery_markdown_sizes", new=AsyncMock(return_value=[])
        ):
            sent = await plugin._send_packed_or_json(
                event,
                _nodes("标题：作品A", "作者：小明", "视频直链：https://x.com/a.mp4"),
                {"code": 200},
                ("global", 0),
                "短视频解析结果",
            )
        self.assertTrue(sent)
        self.assertEqual(len(event.sent), 1)
        self.assertTrue(event.sent[0].markdown)
        text = str(event.sent[0].text)
        self.assertIn("**标题**：作品A", text)
        self.assertIn("**作者**：小明", text)
        self.assertEqual(text.count("***"), 2)

    async def test_disabled_keeps_legacy_multi_message_path(self):
        plugin = _plugin()
        event = _MDEvent("qq_official")
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", new=AsyncMock(return_value=None)
        ), patch.object(
            bk.BKToolsPlugin, "_gallery_markdown_sizes", new=AsyncMock(return_value=[])
        ):
            sent = await plugin._send_packed_or_json(
                event, _nodes("标题：作品A", "作者：小明"), {"code": 200},
                ("global", 0), "短视频解析结果",
            )
        self.assertTrue(sent)
        # 旧路径把两个节点合并成一张卡片（official_merge_output 默认开）
        self.assertEqual(len(event.sent), 1)
        self.assertNotIn("***", str(event.sent[0].text))


if __name__ == "__main__":
    unittest.main()
