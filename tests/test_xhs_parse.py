"""小红书专属解析接口（xhs_parse）的配置合并与回落行为测试。

覆盖：
- 未启用 / 地址为空 → 完全走通用短视频配置；
- 命中小红书链接且配置完整 → 专属接口接管，留空字段沿用通用；
- 专属接口异常 → 回落通用接口并按通用字段映射解析；
- fallback_to_common=false → 直接抛错，不静默换接口。
"""
from __future__ import annotations

import json
import pathlib
import sys
import unittest
from unittest.mock import AsyncMock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk  # noqa: E402

XHS_LINK = "https://www.xiaohongshu.com/explore/66a1b2c3d4e5f6a7b8c9d0e1"


def common_cfg(**overrides):
    cfg = {
        "endpoint": "https://api.example.com/common",
        "request_method": "GET",
        "url_param_name": "url",
        "path_data_root": "data",
        "path_code": "code",
        "success_codes": "200",
        "path_msg": "msg",
        "path_title": "title_common",
        "path_images_list": "images_common",
        # 测试环境显式打开总接口降级，覆盖「专属接口失败 → 总接口」的分支；
        # 生产默认关闭（见 short_video.aggregate_fallback）。
        "aggregate_fallback": True,
    }
    cfg.update(overrides)
    return cfg


def xhs_cfg(**overrides):
    cfg = {
        "enable": True,
        "endpoint": "https://api.example.com/xhs",
        "request_method": "",
        "url_param_name": "",
        "path_title": "",
        "path_images_list": "note.images",
        "fallback_to_common": True,
    }
    cfg.update(overrides)
    return cfg


class XhsProfileTests(unittest.TestCase):
    def _plugin(self, xhs=None, common=None):
        config = {"short_video": common if common is not None else common_cfg()}
        if xhs is not None:
            config["xhs_parse"] = xhs
        return bk.BKToolsPlugin(object(), config)

    def test_disabled_uses_common(self):
        plugin = self._plugin(xhs=dict(xhs_cfg(), enable=False))
        cfg = plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(cfg["endpoint"], "https://api.example.com/common")
        self.assertNotIn("_xhs_override", cfg)

    def test_missing_xhs_section_uses_common(self):
        plugin = self._plugin()
        self.assertEqual(
            plugin._short_video_cfg(XHS_LINK)["endpoint"], "https://api.example.com/common"
        )

    def test_empty_endpoint_uses_common(self):
        plugin = self._plugin(xhs=dict(xhs_cfg(), endpoint="   "))
        cfg = plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(cfg["endpoint"], "https://api.example.com/common")
        self.assertNotIn("_xhs_override", cfg)

    def test_non_xhs_link_uses_common(self):
        plugin = self._plugin(xhs=xhs_cfg())
        cfg = plugin._short_video_cfg("https://v.douyin.com/iRabcdef/")
        self.assertEqual(cfg["endpoint"], "https://api.example.com/common")
        self.assertNotIn("_xhs_override", cfg)

    def test_xhs_short_link_hits_override(self):
        plugin = self._plugin(xhs=xhs_cfg())
        cfg = plugin._short_video_cfg("https://xhslink.com/a/AbCdEf")
        self.assertTrue(cfg.get("_xhs_override"))
        self.assertEqual(cfg["endpoint"], "https://api.example.com/xhs")

    def test_blank_fields_inherit_common(self):
        plugin = self._plugin(xhs=xhs_cfg())
        cfg = plugin._short_video_cfg(XHS_LINK)
        # 专属接口只改 endpoint 与图集路径，其余字段沿用通用
        self.assertEqual(cfg["path_title"], "title_common")
        self.assertEqual(cfg["path_images_list"], "note.images")
        self.assertEqual(cfg["url_param_name"], "url")
        self.assertEqual(cfg["request_method"], "GET")
        self.assertEqual(cfg["success_codes"], "200")

    def test_common_custom_path_preserved(self):
        plugin = self._plugin(common=common_cfg(path_title="data.title"), xhs=xhs_cfg())
        cfg = plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(cfg["path_title"], "data.title")

    def test_common_config_not_mutated(self):
        plugin = self._plugin(xhs=xhs_cfg())
        plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(plugin.config["short_video"]["endpoint"], "https://api.example.com/common")
        self.assertNotIn("_xhs_override", plugin.config["short_video"])

    def test_fallback_flag(self):
        self.assertTrue(self._plugin(xhs=xhs_cfg())._xhs_fallback_enabled())
        self.assertFalse(
            self._plugin(xhs=dict(xhs_cfg(), fallback_to_common=False))._xhs_fallback_enabled()
        )
        self.assertTrue(self._plugin()._xhs_fallback_enabled())


class XhsFetchTests(unittest.IsolatedAsyncioTestCase):
    def _plugin(self, xhs):
        return bk.BKToolsPlugin(
            object(), {"short_video": common_cfg(), "xhs_parse": xhs}
        )

    async def test_request_goes_to_xhs_endpoint(self):
        plugin = self._plugin(xhs_cfg())
        calls = []

        async def fake_request(method, url, headers=None, **kwargs):
            calls.append((method, url, headers or {}, kwargs))
            return {"code": 200, "data": {"title": "笔记标题", "note": {"images": ["a.jpg"]}}}

        plugin._request_json = fake_request
        j, data, cfg = await plugin._fetch_short_video(XHS_LINK)
        self.assertEqual(len(calls), 1)
        self.assertIn("api.example.com/xhs", calls[0][1])
        self.assertIn("url=", calls[0][1])
        self.assertTrue(cfg.get("_xhs_override"))
        self.assertEqual(data["title"], "笔记标题")

    async def test_xhs_headers_merged_before_common(self):
        plugin = bk.BKToolsPlugin(
            object(),
            {
                "short_video": common_cfg(),
                "xhs_parse": dict(xhs_cfg(), headers={"Authorization": "Bearer xhs"}),
                "http": {"headers": {"User-Agent": "UA-A", "Authorization": "Bearer global"}},
            },
        )
        seen = {}

        async def fake_request(method, url, headers=None, **kwargs):
            seen.update(headers or {})
            return {"code": 200, "data": {}}

        plugin._request_json = fake_request
        await plugin._fetch_short_video(XHS_LINK)
        self.assertEqual(seen.get("Authorization"), "Bearer xhs")
        self.assertEqual(seen.get("User-Agent"), "UA-A")

    async def test_failure_falls_back_to_common(self):
        plugin = self._plugin(xhs_cfg())
        urls = []

        async def fake_request(method, url, headers=None, **kwargs):
            urls.append(url)
            if "/xhs" in url:
                raise ValueError("接口未返回有效内容")
            return {"code": 200, "data": {"title_common": "通用标题"}}

        plugin._request_json = fake_request
        j, data, cfg = await plugin._fetch_short_video(XHS_LINK)
        self.assertEqual(len(urls), 2)
        self.assertIn("/common", urls[1])
        self.assertNotIn("_xhs_override", cfg)
        # 回落时字段映射同步切回通用配置
        self.assertEqual(cfg["path_title"], "title_common")

    async def test_failure_without_fallback_raises(self):
        plugin = self._plugin(dict(xhs_cfg(), fallback_to_common=False))

        async def fake_request(method, url, headers=None, **kwargs):
            raise ValueError("boom")

        plugin._request_json = fake_request
        with self.assertRaises(ValueError):
            await plugin._fetch_short_video(XHS_LINK)

    async def test_business_code_failure_raises_msg(self):
        plugin = self._plugin(xhs_cfg())

        async def fake_request(method, url, headers=None, **kwargs):
            return {"code": 404, "msg": "笔记不存在"}

        plugin._request_json = fake_request
        with self.assertRaises(bk.ParseRouteError) as ctx:
            await plugin._fetch_short_video(XHS_LINK)
        text = bk._describe_parse_error(ctx.exception)
        self.assertIn("笔记不存在", text)


class XhsSchemaTests(unittest.TestCase):
    """配置项防回归：schema 字段必须与代码读取的键一致。"""

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads((_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))

    def test_group_exists(self):
        self.assertIn("xhs_parse", self.schema)
        self.assertEqual(self.schema["xhs_parse"]["type"], "object")

    def test_field_paths_mirror_short_video(self):
        sv = self.schema["short_video"]["items"]
        xhs = self.schema["xhs_parse"]["items"]
        mirrored = [k for k in sv if k.startswith("path_") or k == "success_codes"]
        self.assertGreater(len(mirrored), 20)
        for key in mirrored:
            self.assertIn(key, xhs, f"xhs_parse 缺少字段 {key}")
            # 留空表示沿用通用配置，合并逻辑依赖空串判断
            self.assertEqual(xhs[key].get("default"), "", f"{key} 默认值必须为空")

    def test_core_keys(self):
        items = self.schema["xhs_parse"]["items"]
        for key in ("enable", "endpoint", "headers", "request_method",
                    "url_param_name", "fallback_to_common", "advanced_settings"):
            self.assertIn(key, items)
        self.assertFalse(items["enable"]["default"])
        self.assertTrue(items["fallback_to_common"]["default"])
        self.assertEqual(items["endpoint"]["default"], "")


class XhsShareLinkTests(unittest.IsolatedAsyncioTestCase):
    """短链认得出来、登录页能还原、笔记页不重复展开。"""

    LOGIN_URL = (
        "https://www.xiaohongshu.com/login?redirectPath=https%3A%2F%2Fwww.xiaohongshu.com"
        "%2Fdiscovery%2Fitem%2F6afc45c2000000002a038a97%3Fxsec_token%3DABC%253D%26type%3Dnormal"
    )

    def test_short_domains_are_auto_parsed(self):
        for host in ("xhslink.cn", "xhslink.com", "xhs.cn", "xhsurl.cn",
                     "www.xiaohongshu.com"):
            url = f"https://{host}/o/3YqZJMBSbY6"
            self.assertTrue(bk._video_auto_match(url), host)
            self.assertTrue(bk._is_xhs_url(url), host)

    def test_rednote_domain_is_auto_parsed(self):
        """小红书网页端已迁到 rednote.com，笔记页必须继续被认作可解析链接。"""
        url = "https://www.rednote.com/discovery/item/6b0acd09000000002b018c1b"
        self.assertTrue(bk._is_xhs_url(url))
        self.assertTrue(bk._video_auto_match(url))
        self.assertTrue(bk._is_xhs_note_url(url))
        # 风控/404 页不能被当成笔记页
        self.assertFalse(bk._is_xhs_note_url(
            "https://www.rednote.com/404/sec_QxvBcRdj?source=xhs_sec_server"
        ))

    def test_note_url_detection(self):
        self.assertTrue(bk._is_xhs_note_url(
            "https://www.xiaohongshu.com/discovery/item/6afc45c2000000002a038a97"
        ))
        self.assertTrue(bk._is_xhs_note_url(
            "https://www.xiaohongshu.com/explore/66a1b2c3"
        ))
        self.assertFalse(bk._is_xhs_note_url("https://xhslink.cn/o/3YqZJMBSbY6"))
        self.assertFalse(bk._is_xhs_note_url(
            "https://www.xiaohongshu.com/login?redirectPath=x"
        ))
        self.assertFalse(bk._is_xhs_note_url("https://v.douyin.com/abc/"))

    def test_login_redirect_unwrapped(self):
        real = bk._xhs_unwrap_share_url(self.LOGIN_URL)
        self.assertTrue(real.startswith(
            "https://www.xiaohongshu.com/discovery/item/6afc45c2000000002a038a97"
        ))
        self.assertNotIn("/login", real)
        self.assertTrue(bk._is_xhs_note_url(real))

    def test_rednote_login_redirect_unwrapped(self):
        login = (
            "https://www.rednote.com/login?redirectPath=https%3A%2F%2Fwww.rednote.com"
            "%2Fdiscovery%2Fitem%2F6b0acd09000000002b018c1b%3Fxsec_token%3DABC"
        )
        real = bk._xhs_unwrap_share_url(login)
        self.assertTrue(real.startswith(
            "https://www.rednote.com/discovery/item/6b0acd09000000002b018c1b"
        ))
        self.assertTrue(bk._is_xhs_note_url(real))

    def test_rednote_sec_page_unwrapped(self):
        """无 Cookie 访问会落到 /404/sec_*?originalUrl=...，也要还原笔记地址。"""
        sec = (
            "https://www.rednote.com/404/sec_QxvBcRdj?source=xhs_sec_server"
            "&originalUrl=http%3A%2F%2Fwww.rednote.com%2Fdiscovery%2Fitem"
            "%2F6b0acd09000000002b018c1b"
        )
        real = bk._xhs_unwrap_share_url(sec)
        self.assertTrue(real.startswith(
            "http://www.rednote.com/discovery/item/6b0acd09000000002b018c1b"
        ))
        self.assertTrue(bk._is_xhs_note_url(real))

    def test_unwrap_ignores_unrelated(self):
        plain = "https://www.xiaohongshu.com/explore/66a1b2c3"
        self.assertEqual(bk._xhs_unwrap_share_url(plain), plain)
        self.assertEqual(bk._xhs_unwrap_share_url(""), "")
        # 登录页里没有笔记地址时原样返回，不猜
        self.assertEqual(
            bk._xhs_unwrap_share_url("https://www.xiaohongshu.com/login?redirectPath=%2Fhome"),
            "https://www.xiaohongshu.com/login?redirectPath=%2Fhome",
        )

    async def test_note_url_not_expanded_again(self):
        plugin = bk.BKToolsPlugin(object(), {"short_video": {"endpoint": "https://x/p"}})
        called = []

        async def fake_resolve(url, timeout_sec=10):
            called.append(url)
            return url

        plugin._resolve_url_redirect = fake_resolve
        note = "https://www.xiaohongshu.com/explore/66a1b2c3d4e5f6a7b8c9d0e1"
        self.assertEqual(await plugin._normalize_share_link(note), note)
        self.assertEqual(called, [])

    async def test_short_link_normalized_from_login_redirect(self):
        plugin = bk.BKToolsPlugin(object(), {"short_video": {"endpoint": "https://x/p"}})

        async def fake_resolve(url, timeout_sec=10):
            return self.LOGIN_URL

        plugin._resolve_url_redirect = fake_resolve
        out = await plugin._normalize_share_link("https://xhslink.cn/o/3YqZJMBSbY6")
        self.assertTrue(out.startswith("https://www.xiaohongshu.com/discovery/item/"))

    async def test_short_link_normalized_to_rednote_note(self):
        """xhslink.cn 现在 302 到 rednote.com，展开后规范为 xiaohongshu.com 再交给接口。"""
        plugin = bk.BKToolsPlugin(object(), {"short_video": {"endpoint": "https://x/p"}})
        note = "https://www.rednote.com/discovery/item/6b0acd09000000002b018c1b"

        async def fake_resolve(url, timeout_sec=10):
            return note

        plugin._resolve_url_redirect = fake_resolve
        out = await plugin._normalize_share_link("https://xhslink.cn/o/N2WZoTmAb7")
        self.assertEqual(
            out,
            "https://www.xiaohongshu.com/discovery/item/6b0acd09000000002b018c1b",
        )
        self.assertTrue(bk._is_xhs_note_url(out))

    async def test_expand_failure_keeps_original(self):
        plugin = bk.BKToolsPlugin(object(), {"short_video": {"endpoint": "https://x/p"}})

        async def fake_resolve(url, timeout_sec=10):
            raise RuntimeError("network down")

        plugin._resolve_url_redirect = fake_resolve
        short = "https://xhslink.cn/o/3YqZJMBSbY6"
        self.assertEqual(await plugin._normalize_share_link(short), short)

    async def test_non_xhs_link_untouched(self):
        plugin = bk.BKToolsPlugin(object(), {"short_video": {"endpoint": "https://x/p"}})
        called = []

        async def fake_resolve(url, timeout_sec=10):
            called.append(url)
            return url

        plugin._resolve_url_redirect = fake_resolve
        url = "https://v.douyin.com/iRabcdef/"
        self.assertEqual(await plugin._normalize_share_link(url), url)
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
