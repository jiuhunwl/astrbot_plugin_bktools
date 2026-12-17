"""平台专属解析接口（parse_endpoints）的路由/优先级/降级测试。

覆盖：
- 链接 → 平台识别；
- 平台接口按优先级升序、同平台唯一接管；
- 「全部平台」接口参与所有链接的路由；
- 失败按 fallback_to_global 降级，最终回落总解析接口；
- 平台接口的请求头 / POST / 字段映射覆盖；
- 显式小红书接口优先于旧 xhs_parse，旧节在未配置平台接口时继续生效。
"""
from __future__ import annotations

import json
import pathlib
import sys
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk  # noqa: E402

DOUYIN_LINK = "https://v.douyin.com/iRabcdef/"
XHS_LINK = "https://xhslink.cn/o/3YqZJMBSbY6"
BILI_LINK = "https://www.bilibili.com/video/BV1xx411c7mD"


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
    }
    cfg.update(overrides)
    return cfg


def endpoint(**overrides):
    item = {
        "name": "接口A",
        "enable": True,
        "platform": "douyin",
        "endpoint": "https://api.example.com/dy-a",
        "priority": 10,
        "fallback_to_global": True,
        "unique": False,
        "request_method": "",
        "url_param_name": "",
        "headers": {},
        "override_json": "",
    }
    item.update(overrides)
    return item


class EndpointSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads((_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))

    def test_group_and_template(self):
        group = self.schema["parse_endpoints"]
        self.assertEqual(group["type"], "template_list")
        self.assertIn("platform_endpoint", group["templates"])
        items = group["templates"]["platform_endpoint"]["items"]
        for key in (
            "name", "enable", "platform", "endpoint", "priority", "unique",
            "fallback_to_global", "request_method", "url_param_name",
            "headers", "override_json",
        ):
            self.assertIn(key, items, f"parse_endpoints 缺少字段 {key}")
        self.assertEqual(items["platform"]["default"], "any")
        self.assertEqual(items["priority"]["default"], 10)
        self.assertFalse(items["unique"]["default"])
        self.assertTrue(items["fallback_to_global"]["default"])

    def test_platform_options_match_runtime(self):
        options = self.schema["parse_endpoints"]["templates"]["platform_endpoint"][
            "items"
        ]["platform"]["options"]
        self.assertEqual(set(options), set(bk._PARSE_PLATFORMS))


class LinkPlatformTests(unittest.TestCase):
    def test_known_platforms(self):
        cases = [
            (DOUYIN_LINK, "douyin"),
            ("https://www.iesdouyin.com/share/video/7300000000000000000", "douyin"),
            (XHS_LINK, "xiaohongshu"),
            ("https://www.rednote.com/discovery/item/6b0acd09", "xiaohongshu"),
            (BILI_LINK, "bilibili"),
            ("https://b23.tv/AbCdEf", "bilibili"),
            ("https://bili2233.cn/QZxzXGq", "bilibili"),
            ("https://bili.im/AbCdEf", "bilibili"),
            ("https://weibo.com/tv/show/1034:abc", "weibo"),
            ("https://jimeng.jianying.com/video/123", "jimeng"),
            ("https://app.klingai.com/video/123", "kling"),
            ("https://www.jianying.com/video/123", "jianying"),
            ("https://www.qianwen.com/video/123", "qianwen"),
            ("https://www.doubao.com/video-sharing?vid=1", "doubao"),
            ("https://channels.weixin.qq.com/sph/abc", "wechat_channel"),
            ("https://v.kuaishou.com/AbCdEf", "kuaishou"),
        ]
        for url, expected in cases:
            self.assertEqual(bk._link_platform(url), expected, url)

    def test_bilibili_short_links_are_supported(self):
        """b23.tv / bili2233.cn / bili.im 都要能自动识别并展开。"""
        for url in (
            "https://b23.tv/AbCdEf",
            "https://bili2233.cn/QZxzXGq",
            "https://bili.im/AbCdEf",
        ):
            self.assertTrue(bk._video_auto_match(url), url)
            self.assertTrue(bk._supported_share_url(url), url)
            self.assertTrue(bk._needs_short_link_resolve(url), url)

    def test_unknown_platform(self):
        self.assertEqual(bk._link_platform("https://example.com/a"), "")
        self.assertEqual(bk._link_platform(""), "")


class BilibiliShortLinkNormalizeTests(unittest.IsolatedAsyncioTestCase):
    """B站新短链必须先在本地展开成 /video/BV... 再请求接口。"""

    def _plugin(self, resolver):
        plugin = bk.BKToolsPlugin.__new__(bk.BKToolsPlugin)
        plugin._resolve_url_redirect = resolver
        return plugin

    async def test_bili2233_expands_before_api(self):
        calls = []

        async def fake_resolve(url, timeout_sec=6):
            calls.append(url)
            return "https://www.bilibili.com/video/BV1Aqsz6mEX6?p=1"

        normalized = await self._plugin(fake_resolve)._normalize_share_link(
            "https://bili2233.cn/QZxzXGq"
        )
        self.assertEqual(
            normalized, "https://www.bilibili.com/video/BV1Aqsz6mEX6?p=1"
        )
        self.assertEqual(calls, ["https://bili2233.cn/QZxzXGq"])

    async def test_bili_im_expands_before_api(self):
        async def fake_resolve(url, timeout_sec=6):
            return "https://www.bilibili.com/video/BV1xx411c7mD"

        normalized = await self._plugin(fake_resolve)._normalize_share_link(
            "https://bili.im/AbCdEf"
        )
        self.assertIn("/video/BV1xx411c7mD", normalized)

    async def test_long_link_is_not_expanded(self):
        async def fake_resolve(url, timeout_sec=6):
            raise AssertionError("长链不应触发短链展开")

        normalized = await self._plugin(fake_resolve)._normalize_share_link(
            "https://www.bilibili.com/video/BV1xx411c7mD"
        )
        self.assertEqual(normalized, "https://www.bilibili.com/video/BV1xx411c7mD")

    async def test_expand_failure_keeps_original(self):
        async def fake_resolve(url, timeout_sec=6):
            raise RuntimeError("network down")

        normalized = await self._plugin(fake_resolve)._normalize_share_link(
            "https://bili2233.cn/QZxzXGq"
        )
        self.assertEqual(normalized, "https://bili2233.cn/QZxzXGq")


class XhsCanonicalTests(unittest.TestCase):
    """rednote.com 笔记地址要改回 xiaohongshu.com 再交给解析接口。"""

    REDNOTE = (
        "https://www.rednote.com/discovery/item/6b0acd09000000002b018c1b"
        "?xsec_token=ABC&type=normal&share_id=1"
    )
    XHS = (
        "https://www.xiaohongshu.com/discovery/item/6b0acd09000000002b018c1b"
        "?xsec_token=ABC&type=normal&share_id=1"
    )

    def test_rednote_rewritten(self):
        out = bk._xhs_canonical_note_url(self.REDNOTE)
        self.assertEqual(out, self.XHS)

    def test_xiaohongshu_unchanged(self):
        self.assertEqual(bk._xhs_canonical_note_url(self.XHS), self.XHS)

    def test_short_link_unchanged(self):
        self.assertEqual(bk._xhs_canonical_note_url(XHS_LINK), XHS_LINK)

    def test_non_xhs_unchanged(self):
        self.assertEqual(bk._xhs_canonical_note_url(DOUYIN_LINK), DOUYIN_LINK)


class XhsNormalizeTests(unittest.IsolatedAsyncioTestCase):
    REDNOTE = XhsCanonicalTests.REDNOTE

    def _plugin(self):
        return bk.BKToolsPlugin(object(), {"short_video": common_cfg()})

    async def test_rednote_note_canonicalized(self):
        plugin = self._plugin()

        async def fake_resolve(url, timeout_sec=10):
            return url

        plugin._resolve_url_redirect = fake_resolve
        out = await plugin._normalize_share_link(self.REDNOTE)
        self.assertTrue(out.startswith(
            "https://www.xiaohongshu.com/discovery/item/6b0acd09"
        ))
        self.assertIn("xsec_token=ABC", out)

    async def test_short_link_resolved_to_rednote_canonicalized(self):
        plugin = self._plugin()

        async def fake_resolve(url, timeout_sec=10):
            return self.REDNOTE

        plugin._resolve_url_redirect = fake_resolve
        out = await plugin._normalize_share_link("https://xhslink.cn/o/N2WZoTmAb7")
        self.assertTrue(out.startswith(
            "https://www.xiaohongshu.com/discovery/item/6b0acd09"
        ))


class EndpointRoutingTests(unittest.TestCase):
    def _plugin(self, endpoints=None, common=None, **extra):
        config = {"short_video": common or common_cfg()}
        if endpoints is not None:
            config["parse_endpoints"] = endpoints
        config.update(extra)
        return bk.BKToolsPlugin(object(), config)

    def test_priority_order(self):
        plugin = self._plugin([
            dict(endpoint(), name="低优先", priority=30),
            dict(endpoint(), name="高优先", priority=5),
        ])
        candidates = plugin._short_video_candidates(DOUYIN_LINK)
        names = [c.get("_endpoint_name") for c in candidates]
        self.assertEqual(names[:2], ["高优先", "低优先"])
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[-1]["endpoint"], "https://api.example.com/dy-a")
        self.assertEqual(plugin._short_video_cfg(DOUYIN_LINK)["_endpoint_name"], "高优先")

    def test_platform_filter(self):
        plugin = self._plugin([
            endpoint(platform="xiaohongshu", endpoint="https://api.example.com/xhs"),
            endpoint(platform="douyin", endpoint="https://api.example.com/dy"),
        ])
        dy = plugin._short_video_cfg(DOUYIN_LINK)
        self.assertEqual(dy["endpoint"], "https://api.example.com/dy")
        xhs = plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(xhs["endpoint"], "https://api.example.com/xhs")
        bili = plugin._short_video_cfg(BILI_LINK)
        self.assertEqual(bili["endpoint"], "https://api.example.com/common")

    def test_unique_keeps_highest_priority(self):
        plugin = self._plugin([
            dict(endpoint(), name="A", priority=5, unique=True),
            dict(endpoint(), name="B", priority=20, unique=True),
        ])
        names = [c.get("_endpoint_name") for c in plugin._short_video_candidates(DOUYIN_LINK)]
        self.assertEqual(names[:1], ["A"])
        self.assertNotIn("B", names)

    def test_non_unique_keeps_both(self):
        plugin = self._plugin([
            dict(endpoint(), name="A", priority=5, unique=False),
            dict(endpoint(), name="B", priority=20, unique=False),
        ])
        names = [c.get("_endpoint_name") for c in plugin._short_video_candidates(DOUYIN_LINK)]
        self.assertEqual(names[:2], ["A", "B"])

    def test_any_platform_matches_everything(self):
        plugin = self._plugin([
            endpoint(platform="douyin", name="抖音", priority=10),
            endpoint(platform="any", name="全平台", priority=50),
        ])
        dy = [c.get("_endpoint_name") for c in plugin._short_video_candidates(DOUYIN_LINK)]
        bili = [c.get("_endpoint_name") for c in plugin._short_video_candidates(BILI_LINK)]
        self.assertEqual(dy[:2], ["抖音", "全平台"])
        self.assertEqual(bili[:1], ["全平台"])

    def test_disabled_and_invalid_entries_skipped(self):
        plugin = self._plugin([
            endpoint(enable=False),
            endpoint(name="坏地址", endpoint="ftp://x"),
        ])
        self.assertEqual(
            plugin._short_video_cfg(DOUYIN_LINK)["endpoint"],
            "https://api.example.com/common",
        )


class EndpointFetchTests(unittest.IsolatedAsyncioTestCase):
    def _plugin(self, endpoints=None, common=None, **extra):
        config = {"short_video": common or common_cfg()}
        if endpoints is not None:
            config["parse_endpoints"] = endpoints
        config.update(extra)
        return bk.BKToolsPlugin(object(), config)

    async def test_fallback_to_global(self):
        plugin = self._plugin(
            [dict(endpoint(), name="会失败")],
            common=common_cfg(aggregate_fallback=True),
        )
        urls = []

        async def fake_request(method, url, headers=None, **kwargs):
            urls.append(url)
            if "/dy-a" in url:
                raise ValueError("接口未返回有效内容")
            return {"code": 200, "data": {"title_common": "总接口标题"}}

        plugin._request_json = fake_request
        j, data, cfg = await plugin._fetch_short_video(DOUYIN_LINK)
        self.assertEqual(len(urls), 2)
        self.assertIn("/common", urls[1])
        self.assertNotIn("_endpoint_override", cfg)
        self.assertEqual(cfg["path_title"], "title_common")

    async def test_platform_failure_does_not_fall_back_by_default(self):
        """总接口降级默认关闭：平台接口失败就报自己的错，不再请求聚合接口。"""
        plugin = self._plugin([
            dict(endpoint(), name="小红书接口", platform="xiaohongshu",
                 endpoint="https://api.example.com/xhs-a")
        ])
        urls = []

        async def fake_request(method, url, headers=None, **kwargs):
            urls.append(url)
            if "/xhs-a" in url:
                raise ValueError("小红书接口自己的错误")
            return {"code": 200, "data": {"title_common": "总接口标题"}}

        plugin._request_json = fake_request
        with self.assertRaises(ValueError) as ctx:
            await plugin._fetch_short_video(XHS_LINK)
        self.assertEqual(len(urls), 1)
        self.assertIn("小红书接口自己的错误", str(ctx.exception))
        self.assertNotIn("总接口标题", str(ctx.exception))

    async def test_no_fallback_stops_chain(self):
        plugin = self._plugin([
            dict(endpoint(), name="会失败", fallback_to_global=False)
        ])
        calls = []

        async def fake_request(method, url, headers=None, **kwargs):
            calls.append(url)
            raise ValueError("boom")

        plugin._request_json = fake_request
        with self.assertRaises(ValueError):
            await plugin._fetch_short_video(DOUYIN_LINK)
        self.assertEqual(len(calls), 1)

    async def test_route_error_reports_every_attempt(self):
        """专属接口失败 + 总接口失败时，提示要带出整条链路，而不是只报最后一个。"""
        plugin = self._plugin(
            [
                dict(endpoint(), name="小红书接口", platform="xiaohongshu",
                     endpoint="https://api.example.com/xhs")
            ],
            common=common_cfg(aggregate_fallback=True),
        )

        async def fake_request(method, url, headers=None, **kwargs):
            if "/xhs" in url:
                raise ValueError("解析参数与该平台不匹配")
            raise ValueError("总接口也不支持该平台")

        plugin._request_json = fake_request
        with self.assertRaises(bk.ParseRouteError) as ctx:
            await plugin._fetch_short_video(XHS_LINK)
        text = bk._describe_parse_error(ctx.exception)
        self.assertIn("已尝试 2 个接口", text)
        self.assertIn("小红书接口", text)
        self.assertIn("总解析接口", text)
        self.assertIn("解析参数与该平台不匹配", text)
        self.assertIn("总接口也不支持该平台", text)

    async def test_endpoint_post_and_headers(self):
        plugin = self._plugin(
            [dict(endpoint(), request_method="POST", url_param_name="link",
                  headers={"Authorization": "Bearer endpoint"})],
            http={"headers": {"Authorization": "Bearer global", "X-Global": "1"}},
        )
        seen = {}

        async def fake_request(method, url, headers=None, **kwargs):
            seen.update({"method": method, "url": url, "headers": headers or {},
                         "data": kwargs.get("data")})
            return {"code": 200, "data": {"title": "ok"}}

        plugin._request_json = fake_request
        await plugin._fetch_short_video(DOUYIN_LINK)
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["url"], "https://api.example.com/dy-a")
        self.assertEqual(seen["data"], {"link": DOUYIN_LINK})
        self.assertEqual(seen["headers"].get("Authorization"), "Bearer endpoint")
        self.assertEqual(seen["headers"].get("X-Global"), "1")

    async def test_override_json_applied(self):
        plugin = self._plugin([
            dict(endpoint(), override_json='{"path_title":"note.title","path_images_list":"note.images"}')
        ])

        async def fake_request(method, url, headers=None, **kwargs):
            return {"code": 200, "data": {"note": {"title": "T", "images": ["a"]}}}

        plugin._request_json = fake_request
        j, data, cfg = await plugin._fetch_short_video(DOUYIN_LINK)
        self.assertEqual(cfg["path_title"], "note.title")
        self.assertEqual(cfg["path_images_list"], "note.images")
        self.assertEqual(data["note"]["title"], "T")

    async def test_explicit_xhs_endpoint_beats_legacy(self):
        plugin = bk.BKToolsPlugin(
            object(),
            {
                "short_video": common_cfg(),
                "xhs_parse": {
                    "enable": True,
                    "endpoint": "https://api.example.com/xhs-legacy",
                    "fallback_to_common": True,
                },
                "parse_endpoints": [
                    endpoint(platform="xiaohongshu", name="小红书新接口",
                             endpoint="https://api.example.com/xhs-new")
                ],
            },
        )
        cfg = plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(cfg["endpoint"], "https://api.example.com/xhs-new")
        self.assertNotIn("_xhs_override", cfg)

    async def test_legacy_xhs_still_used_without_endpoints(self):
        plugin = bk.BKToolsPlugin(
            object(),
            {
                "short_video": common_cfg(),
                "xhs_parse": {
                    "enable": True,
                    "endpoint": "https://api.example.com/xhs-legacy",
                    "fallback_to_common": True,
                },
            },
        )
        cfg = plugin._short_video_cfg(XHS_LINK)
        self.assertEqual(cfg["endpoint"], "https://api.example.com/xhs-legacy")
        self.assertTrue(cfg.get("_xhs_override"))


class ErrorDescribeTests(unittest.TestCase):
    def test_http_400_upstream_detail(self):
        import aiohttp
        from multidict import CIMultiDict
        from yarl import URL

        info = aiohttp.RequestInfo(
            URL("https://api.example.com/x"), "GET", CIMultiDict(),
            URL("https://api.example.com/x"),
        )
        err = aiohttp.ClientResponseError(
            info, (), status=400,
            message="bad request (upstream: 解析参数与该平台不匹配)",
        )
        text = bk._describe_parse_error(err)
        self.assertIn("解析请求被接口拒绝", text)
        self.assertIn("解析参数与该平台不匹配", text)


if __name__ == "__main__":
    unittest.main()
