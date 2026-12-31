"""小红书私聊投递独立开关 + /bk帮助 分组菜单测试。

覆盖：
- schema：xhs_private 独立分组，enable 默认 false，旧 message.xhs_private_* 已移除；
- 新节 enable 生效且优先于旧 message 键；
- 旧配置（仅 message.xhs_private_*）继续兼容读取；
- /bk帮助 分组输出、按分类过滤、未知分类提示；
- 所有已注册命令都在菜单里有一行。
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk  # noqa: E402


class XhsPrivateSwitchSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads((_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))

    def test_standalone_group_default_off(self):
        group = self.schema["xhs_private"]
        self.assertEqual(group["type"], "object")
        items = group["items"]
        self.assertFalse(items["enable"]["default"])
        for key in ("format", "group_notice", "fallback_group"):
            self.assertEqual(items[key]["condition"], {"enable": True})

    def test_legacy_message_keys_removed(self):
        msg_items = self.schema["message"]["items"]
        for key in (
            "xhs_private_delivery",
            "xhs_private_format",
            "xhs_private_group_notice",
            "xhs_private_fallback_group",
        ):
            self.assertNotIn(key, msg_items)


class XhsPrivateSwitchConfigTests(unittest.TestCase):
    def _plugin(self, cfg):
        return bk.BKToolsPlugin(object(), cfg)

    def test_new_group_enable_true(self):
        plugin = self._plugin({
            "xhs_private": {
                "enable": True,
                "format": "attachment",
                "group_notice": "已私聊 {user}",
                "fallback_group": True,
            },
            "message": {},
        })
        self.assertEqual(
            plugin._xhs_private_config(),
            (True, "attachment", "已私聊 {user}", True),
        )

    def test_new_group_default_off(self):
        plugin = self._plugin({"xhs_private": {"enable": False}, "message": {}})
        enabled, fmt, notice, fallback = plugin._xhs_private_config()
        self.assertFalse(enabled)
        self.assertEqual(fmt, "media")
        self.assertEqual(notice, bk._XHS_PRIVATE_DEFAULT_NOTICE)
        self.assertFalse(fallback)

    def test_new_group_wins_over_legacy(self):
        plugin = self._plugin({
            "xhs_private": {"enable": False},
            "message": {"xhs_private_delivery": True},
        })
        self.assertFalse(plugin._xhs_private_config()[0])

    def test_legacy_message_keys_still_read(self):
        plugin = self._plugin({
            "message": {
                "xhs_private_delivery": True,
                "xhs_private_format": "detail",
                "xhs_private_group_notice": "旧提示",
                "xhs_private_fallback_group": True,
            },
        })
        self.assertEqual(
            plugin._xhs_private_config(),
            (True, "detail", "旧提示", True),
        )

    def test_invalid_format_falls_back_to_media(self):
        plugin = self._plugin({"xhs_private": {"enable": True, "format": "bogus"}})
        self.assertEqual(plugin._xhs_private_config()[1], "media")


class HelpMenuTests(unittest.TestCase):
    def test_full_menu_grouped(self):
        text = bk._render_help_menu("")
        for heading in ("▌解析", "▌音乐", "▌活动", "▌管理"):
            self.assertIn(heading, text)
        self.assertIn("/bk帮助 <分类>", text)

    def test_filter_by_category(self):
        music = bk._render_help_menu("音乐")
        self.assertIn("▌音乐", music)
        self.assertIn("/bk网易云", music)
        self.assertNotIn("▌解析", music)
        self.assertNotIn("/bk视频", music)

    def test_filter_alias_english(self):
        admin = bk._render_help_menu("admin")
        self.assertIn("▌管理", admin)
        self.assertIn("/bk诊断", admin)
        self.assertNotIn("/bk领奖", admin)

    def test_unknown_category(self):
        text = bk._render_help_menu("不存在")
        self.assertIn("分类不存在", text)
        self.assertIn("解析 / 音乐 / 活动 / 管理", text)

    def test_every_registered_command_listed(self):
        source = (_ROOT / "main.py").read_text(encoding="utf-8")
        commands = set(re.findall(r'@filter\.command\("([^"]+)"\)', source))
        menu = bk._render_help_menu("").lower()
        for cmd in commands:
            self.assertIn(f"/{cmd}".lower(), menu, f"菜单缺少命令 /{cmd}")


if __name__ == "__main__":
    unittest.main()
