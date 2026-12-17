"""链接去重 / 两个机器人互相触发的回归测试。

背景：群里同时挂两个机器人账号（两个 AstrBot 实例或两份部署）时，
A 解析完发出的结果被 B 当成新链接再解析，B 的结果又被 A 收走，
两边各写各自的内存缓存，谁也看不见谁 —— 「左脚踩右脚」无限循环。

本文件覆盖三道防线的纯逻辑：
1. 链接规范化 + 作品 ID 归一（短链/长链/带追踪参数归到同一个键）；
2. 共享去重存储（跨实例命中、窗口过期、回环熔断）；
3. 机器人发送者识别与零宽产物指纹；
4. on_auto 入口在命中时确实不触发解析。
"""
from __future__ import annotations

import asyncio
import contextvars
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk  # noqa: E402


class TestLinkKeys(unittest.TestCase):
    def test_tracking_params_are_stripped(self):
        a = bk._normalize_link_key(
            "https://www.douyin.com/video/7300000000000000000?previous_page=app&utm_source=qq"
        )
        b = bk._normalize_link_key(
            "http://douyin.com/video/7300000000000000000/?is_from_webapp=1&sender_device=pc"
        )
        self.assertEqual(a, b)
        self.assertFalse(a.startswith("www."))

    def test_meaningful_params_are_kept(self):
        key = bk._normalize_link_key("https://example.com/p?id=42&utm_medium=x")
        self.assertIn("id=42", key)
        self.assertNotIn("utm_medium", key)

    def test_work_id_douyin(self):
        self.assertEqual(
            bk._work_id_key("https://www.douyin.com/video/7300000000000000000"),
            "douyin:7300000000000000000",
        )
        self.assertEqual(
            bk._work_id_key("https://www.douyin.com/share/video/7300000000000000000?x=1"),
            "douyin:7300000000000000000",
        )

    def test_work_id_xhs_and_music(self):
        self.assertTrue(
            bk._work_id_key("https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b")
            .startswith("xhs:")
        )
        self.assertEqual(
            bk._work_id_key("https://music.163.com/song?id=1901371647"), "netease:1901371647"
        )
        self.assertEqual(
            bk._work_id_key("https://qishui.douyin.com/s/iMabc/?track_id=7400000000000000000"),
            "qishui:7400000000000000000",
        )

    def test_work_id_bilibili(self):
        self.assertEqual(
            bk._work_id_key("https://www.bilibili.com/video/BV1xx411c7mD"),
            "bilibili:bv1xx411c7md",
        )
        self.assertEqual(
            bk._work_id_key("https://www.bilibili.com/video/av170001"),
            "bilibili:av170001",
        )
        # 短链本身没有 BV/av，展开后才由长链补上作品 ID
        self.assertEqual(bk._work_id_key("https://bili2233.cn/QZxzXGq"), "")

    def test_work_id_respects_host(self):
        # 同形参数在不相干域名上不应被当成作品 ID
        self.assertEqual(bk._work_id_key("https://example.com/video/7300000000000000000"), "")

    def test_short_and_long_link_share_work_id(self):
        short_keys = bk._link_keys("https://v.douyin.com/iAbCdEf/")
        long_keys = bk._link_keys("https://www.douyin.com/video/7300000000000000000")
        # 短链本身提取不到作品 ID，规范化键也不同 —— 由展开后的 resolved 补上
        self.assertFalse(set(short_keys) & set(long_keys))
        self.assertIn("w:douyin:7300000000000000000", long_keys)


class TestFingerprint(unittest.TestCase):
    def test_fingerprint_roundtrip(self):
        token = bk._FP_TOKEN
        self.assertTrue(bk._has_link_fingerprint(f"普通正文{token}"))
        self.assertFalse(bk._has_link_fingerprint("普通正文"))

    def test_fingerprint_is_invisible(self):
        # 只由 U+200B / U+2060 组成，渲染时占零宽度
        self.assertEqual(set(bk._FP_TOKEN), {"\u200b", "\u2060"})
        self.assertEqual(len(bk._FP_TOKEN), 24)

    def test_no_false_positive_on_odd_zero_width(self):
        self.assertFalse(bk._has_link_fingerprint("\u200b\u200b\u200b\u200b\u200b\u200b\u200b\u200b"))


class TestSharedStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(pathlib.Path(self.tmp.name) / "link_dedup.json")
        self.store = bk._SharedLinkDedup(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_instance_sees_first(self):
        # 模拟两个 AstrBot 实例：各自 new 一个 store，指向同一份文件
        store_b = bk._SharedLinkDedup(self.path)
        skip, _ = self.store.check(["g1:u:douyin.com/video/1"], window=90,
                                   guard_max=3, guard_window=600, now=1000.0)
        self.assertFalse(skip)
        skip, reason = store_b.check(["g1:u:douyin.com/video/1"], window=90,
                                     guard_max=3, guard_window=600, now=1010.0)
        self.assertTrue(skip)
        self.assertIn("去重命中", reason)

    def test_window_expires(self):
        self.store.check(["k"], window=30, guard_max=3, guard_window=600, now=1000.0)
        skip, _ = self.store.check(["k"], window=30, guard_max=3, guard_window=600, now=1040.0)
        self.assertFalse(skip)

    def test_read_only_check_does_not_register(self):
        """提前探测必须是只读的：不能把链接写进去重库，否则真正解析会被自己挡掉。"""
        keys = ["g1:u:douyin.com/video/1"]
        skip, _ = self.store.check(
            keys, window=90, guard_max=3, guard_window=600, now=1000.0, mark=False
        )
        self.assertFalse(skip)
        # 正式解析仍应放行（只读查询没有登记）
        skip, _ = self.store.check(
            keys, window=90, guard_max=3, guard_window=600, now=1001.0
        )
        self.assertFalse(skip)
        # 正式登记之后才命中
        skip, _ = self.store.check(
            keys, window=90, guard_max=3, guard_window=600, now=1002.0
        )
        self.assertTrue(skip)

    def test_loop_guard_trips(self):
        keys = ["k"]
        for stamp in (1000.0, 1010.0, 1020.0):
            self.store.check(keys, window=90, guard_max=3, guard_window=600, now=stamp)
        skip, reason = self.store.check(keys, window=90, guard_max=3, guard_window=600, now=1060.0)
        self.assertTrue(skip)
        self.assertIn("回环熔断", reason)

    def test_guard_disabled(self):
        keys = ["k"]
        for stamp in (1000.0, 1001.0, 1002.0, 1003.0):
            self.store.check(keys, window=1, guard_max=0, guard_window=600, now=stamp)
        skip, _ = self.store.check(keys, window=1, guard_max=0, guard_window=600, now=1010.0)
        self.assertFalse(skip)

    def test_scopes_are_isolated(self):
        self.store.check(["g1:u:a"], window=90, guard_max=3, guard_window=600, now=1000.0)
        skip, _ = self.store.check(["g2:u:a"], window=90, guard_max=3, guard_window=600, now=1001.0)
        self.assertFalse(skip)

    def test_stats(self):
        self.store.check(["a"], window=90, guard_max=3, guard_window=600, now=1000.0)
        self.store.check(["a"], window=90, guard_max=3, guard_window=600, now=1005.0)
        entries, hits = self.store.stats()
        self.assertEqual(entries, 1)
        self.assertEqual(hits, 2)


class _Policy(dict):
    """_resolve_event_policy 实际返回 dict，这里保持同样的接口。"""

    def __init__(self, config=None):
        super().__init__(
            enabled=True,
            config=config or {},
            scope="aiocqhttp:group:1001",
            features={},
        )


class _FakeEvent:
    def __init__(self, text, sender="2002", self_id="10000", user_id=2002):
        self.message_str = text
        self.user_id = user_id
        self._sender = sender
        self._self_id = self_id
        self.message_obj = types.SimpleNamespace(message=[])
        self.stopped = False

    def get_platform_name(self):
        return "aiocqhttp"

    def get_self_id(self):
        return self._self_id

    def get_sender_id(self):
        return self._sender

    def get_group_id(self):
        return "1001"

    def stop_event(self):
        self.stopped = True

    def plain_result(self, text):
        return types.SimpleNamespace(text=text)

    async def send(self, result):  # pragma: no cover - 只在未拦截时触发
        raise AssertionError("不应发送任何消息")


def _build_plugin(config=None):
    plugin = bk.BKToolsPlugin.__new__(bk.BKToolsPlugin)
    plugin.config = config or {}
    # 用真实 ContextVar：_event_runtime 会 set() 后再 reset()，桩对象必须支持
    plugin._runtime_config_var = contextvars.ContextVar("bk_cfg", default=plugin.config)
    plugin._runtime_scope_var = contextvars.ContextVar(
        "bk_scope", default="aiocqhttp:group:1001"
    )
    plugin._runtime_features_var = contextvars.ContextVar("bk_features", default={})
    plugin.context = types.SimpleNamespace()
    plugin._dedup_cache = {}
    plugin._dedup_skip_stat = {"dedup": 0, "loop": 0, "bot": 0, "fp": 0}
    plugin._last_cache_prune = 0.0
    plugin._parsing_lock = {}
    plugin._active_parse_tasks = {}
    plugin._netease_pick_cache = {}
    plugin._alist_uploaders = {}
    tmp = tempfile.mkdtemp()
    plugin._shared_dedup = bk._SharedLinkDedup(str(pathlib.Path(tmp) / "d.json"))
    return plugin


BASE_CONFIG = {
    "trigger": {
        "auto_short_video": True,
        "auto_music_link": True,
        "auto_douyin_profile": True,
        "dedup_enable": True,
        "dedup_window_sec": 30,
        "dedup_shared_store": True,
        "dedup_shared_window_sec": 90,
        "dedup_loop_guard_max": 3,
        "dedup_loop_guard_window_sec": 600,
        "dedup_fingerprint": True,
        "ignore_bot_senders": True,
        "bot_sender_ids": "",
    }
}
SHARE_URL = "https://v.douyin.com/iAbCdEf/"


class TestOnAutoGuards(unittest.TestCase):
    def _run(self, plugin, event):
        async def _go():
            with patch.object(bk.BKToolsPlugin, "_resolve_event_policy",
                              return_value=_Policy(plugin.config)):
                return await bk.BKToolsPlugin.on_auto(plugin, event)

        return asyncio.run(_go())

    def test_bot_sender_is_skipped(self):
        plugin = _build_plugin(BASE_CONFIG)
        event = _FakeEvent(SHARE_URL, sender="10000", user_id=10000)
        with patch.object(bk.BKToolsPlugin, "_reply_short_video", new=AsyncMock()) as parser:
            self._run(plugin, event)
        parser.assert_not_called()
        self.assertEqual(plugin._dedup_skip_stat["bot"], 1)
        self.assertTrue(event.stopped)

    def test_configured_bot_id_is_skipped(self):
        config = {"trigger": dict(BASE_CONFIG["trigger"], bot_sender_ids="66666,77777")}
        plugin = _build_plugin(config)
        event = _FakeEvent(SHARE_URL, sender="77777", user_id=77777)
        with patch.object(bk.BKToolsPlugin, "_reply_short_video", new=AsyncMock()) as parser:
            self._run(plugin, event)
        parser.assert_not_called()
        self.assertEqual(plugin._dedup_skip_stat["bot"], 1)

    def test_fingerprinted_message_is_skipped(self):
        plugin = _build_plugin(BASE_CONFIG)
        event = _FakeEvent(f"解析结果：某作品{bk._FP_TOKEN}", sender="2002")
        with patch.object(bk.BKToolsPlugin, "_reply_short_video", new=AsyncMock()) as parser:
            self._run(plugin, event)
        parser.assert_not_called()
        self.assertEqual(plugin._dedup_skip_stat["fp"], 1)

    def test_guard_can_be_disabled(self):
        config = {"trigger": dict(BASE_CONFIG["trigger"], ignore_bot_senders=False)}
        plugin = _build_plugin(config)
        event = _FakeEvent(SHARE_URL, sender="10000", user_id=10000)
        parser = AsyncMock()
        with patch.object(bk.BKToolsPlugin, "_reply_short_video", new=parser), \
             patch.object(bk.BKToolsPlugin, "_resolve_url_redirect", new=AsyncMock(return_value=SHARE_URL)), \
             patch.object(bk.BKToolsPlugin, "_check_dedup", return_value=False):
            self._run(plugin, event)
        parser.assert_called_once()


if __name__ == "__main__":
    unittest.main()
