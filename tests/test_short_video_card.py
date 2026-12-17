"""短视频整合卡片、批量打包、错误分类与脱敏的单元测试。

覆盖统一响应契约（video-parser-json-contract）中的 size/size_label、
duration、create_time/publish_time 归一化与展示，以及批量阈值打包行为。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk, _Event  # noqa: E402

# 图片可用性校验会真的发 HTTP 请求：测试里统一放行，校验逻辑在 test_short_video_card.ImageUrlVerifyTests 单独覆盖
bk.BKToolsPlugin._probe_image_ok = AsyncMock(return_value=True)


def extract_text(obj):
    """递归提取 mock 组件中的字符串文本。"""
    out = []
    if isinstance(obj, str):
        return [obj]
    for attr in ("args", "content"):
        value = getattr(obj, attr, None)
        if not value:
            continue
        items = value if isinstance(value, (list, tuple)) else [value]
        for item in items:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, (list, tuple)):
                for sub in item:
                    out.extend(extract_text(sub))
            elif hasattr(item, "args") or hasattr(item, "content"):
                out.extend(extract_text(item))
    return out


def sample_data(**overrides):
    data = {
        "type": "live",
        "title": "漂亮的御姐有杀气。#短发爽",
        "desc": "漂亮的御姐有杀气。#短发爽",
        "author": {"name": "口水狗狗！", "id": "1", "avatar": ""},
        "cover": "",
        "url": None,
        "quality": "",
        "duration": None,
        "size": 0,
        "size_label": "",
        "create_time": 1700000000,
        "publish_time": "2023-11-15 06:13:20",
        "images": ["https://x.com/1.jpg"],
        "live_photo": [{"image": "https://x.com/l1.jpg", "video": "https://x.com/l1.mp4"}],
        "music": {
            "title": "@我每天都很困创作的原声",
            "author": "我每天都很困",
            "url": "https://cdn.example/music.mp3",
        },
        "extra": {},
    }
    data.update(overrides)
    return data


class ContractFormatTests(unittest.TestCase):
    """契约字段格式化（size_label / duration / publish_time）。"""

    def test_size_label_contract_examples(self):
        self.assertEqual(bk._format_size_label(39245943), "37.43MB")
        self.assertEqual(bk._format_size_label(1048576), "1MB")
        self.assertEqual(bk._format_size_label(0), "")
        self.assertEqual(bk._format_size_label(1024), "1KB")
        self.assertEqual(bk._format_size_label("2048"), "2KB")

    def test_size_label_rejects_invalid(self):
        for bad in (None, "", "abc", -1, float("nan"), float("inf"), True):
            self.assertEqual(bk._format_size_label(bad), "", f"bad={bad!r}")

    def test_duration_format(self):
        self.assertEqual(bk._format_duration(15.25), "00:15")  # 截断小数秒
        self.assertEqual(bk._format_duration(75), "01:15")
        self.assertEqual(bk._format_duration(3661), "1:01:01")
        self.assertEqual(bk._format_duration(0), "")
        self.assertEqual(bk._format_duration(-5), "")
        self.assertEqual(bk._format_duration("bad"), "")

    def test_normalize_unix_seconds(self):
        # 秒保持不变，毫秒按契约除以 1000
        self.assertEqual(bk._normalize_unix_seconds(1700000000), 1700000000)
        self.assertEqual(bk._normalize_unix_seconds(1700000000123), 1700000000)
        self.assertEqual(bk._normalize_unix_seconds(0), 0)
        self.assertEqual(bk._normalize_unix_seconds(None), 0)
        self.assertEqual(bk._normalize_unix_seconds(True), 0)

    def test_publish_time_uses_asia_shanghai(self):
        # 1700000000 = 2023-11-15 06:13:20 Asia/Shanghai (UTC+8)
        self.assertEqual(
            bk._format_publish_time(1700000000, ""), "2023-11-15 06:13:20"
        )
        # 已格式化的接口值优先沿用
        self.assertEqual(
            bk._format_publish_time(0, "2020-01-01 00:00:00"), "2020-01-01 00:00:00"
        )
        # 非法值 → 空串，绝不用当前时间冒充
        self.assertEqual(bk._format_publish_time(0, ""), "")

    def test_collect_tags_dedup_and_priority(self):
        data = sample_data(extra={"tags": ["a", "#b", "a", ""]})
        j = {"data": data}
        self.assertEqual(bk._collect_tags(data, {}, j), ["a", "b"])


class RedactionTests(unittest.TestCase):
    """完整响应发送前的凭据脱敏。"""

    def test_sensitive_keys_masked(self):
        payload = {
            "token": "t",
            "api_key": "k",
            "apiKey": "k2",
            "nested": {"cookie": "c", "accessKey": "a"},
            "list": [{"password": "p"}],
        }
        out = bk._redact_sensitive(payload)
        self.assertEqual(out["token"], "***")
        self.assertEqual(out["api_key"], "***")
        self.assertEqual(out["apiKey"], "***")
        self.assertEqual(out["nested"]["cookie"], "***")
        self.assertEqual(out["nested"]["accessKey"], "***")
        self.assertEqual(out["list"][0]["password"], "***")

    def test_benign_keys_preserved(self):
        payload = {"monkey": "m", "author": "a", "size_label": "1MB", "msg": "ok"}
        out = bk._redact_sensitive(payload)
        self.assertEqual(out["monkey"], "m")
        self.assertEqual(out["author"], "a")
        self.assertEqual(out["size_label"], "1MB")
        self.assertEqual(out["msg"], "ok")


class ParseErrorHintTests(unittest.TestCase):
    """错误分类：接口故障给友好提示，业务失败透传 msg。"""

    def test_http_5xx_friendly_with_upstream_msg(self):
        err = bk.aiohttp.ClientResponseError(
            None, (), status=502,
            message="upstream server error (upstream: 服务暂时不可用)",
        )
        text = bk._describe_parse_error(err)
        self.assertIn("服务暂时不可用", text)  # 透传上游 msg
        self.assertNotIn("502", text)  # 不暴露原始响应码
        self.assertNotIn("message=", text)

    def test_http_429_and_4xx(self):
        err429 = bk.aiohttp.ClientResponseError(None, (), status=429, message="")
        self.assertIn("过于频繁", bk._describe_parse_error(err429))
        err400 = bk.aiohttp.ClientResponseError(None, (), status=400, message="")
        self.assertIn("拒绝", bk._describe_parse_error(err400))

    def test_http_4xx_auth_and_transient(self):
        """403 带 Key 原因时提示鉴权；无原因时按瞬时拒绝提示，避免误判配置。"""
        auth = bk.aiohttp.ClientResponseError(
            None, (), status=403,
            message="upstream client error (upstream: API Key无效)",
        )
        text = bk._describe_parse_error(auth)
        self.assertIn("API Key无效", text)
        self.assertIn("鉴权", text)
        self.assertNotIn("请检查接口配置", text)

        transient = bk.aiohttp.ClientResponseError(
            None, (), status=403, message="Forbidden"
        )
        self.assertIn("稍后重试", bk._describe_parse_error(transient))

        missing = bk.aiohttp.ClientResponseError(None, (), status=404, message="")
        self.assertIn("未找到", bk._describe_parse_error(missing))

    def test_timeout_and_connection(self):
        self.assertIn("超时", bk._describe_parse_error(asyncio.TimeoutError()))
        self.assertIn(
            "无法连接", bk._describe_parse_error(bk.aiohttp.ClientConnectionError("x"))
        )

    def test_business_value_error_passthrough(self):
        text = bk._describe_parse_error(ValueError("作品不存在或已删除"))
        self.assertEqual(text, "解析失败：作品不存在或已删除")

    def test_business_error_masks_url(self):
        text = bk._describe_parse_error(
            ValueError("bad link http://api.example.com/x?key=SECRET")
        )
        self.assertNotIn("SECRET", text)
        self.assertNotIn("api.example.com", text)

    def test_label_prefix(self):
        self.assertEqual(
            bk._describe_parse_error(ValueError("作品已删除"), "抖音主页解析"),
            "抖音主页解析失败：作品已删除",
        )

    def test_empty_result_hint_passthrough_msg(self):
        j = {"code": 200, "msg": "作品不存在或已删除", "data": {}}
        self.assertIn("作品不存在", bk._empty_result_hint(j, {}))
        # 通用成功文案不作为错误信息
        j2 = {"code": 200, "msg": "解析成功", "data": {}}
        self.assertNotIn("解析成功", bk._empty_result_hint(j2, {}))


class CardFormatTests(unittest.TestCase):
    """整合卡片字段与顺序。"""

    def _card(self, data, config=None):
        plugin = bk.BKToolsPlugin(object(), config or {})
        j = {"code": 200, "msg": "解析成功", "data": data}
        return plugin._format_short_video_text({}, data, j, include_video_line=False)

    def test_avatar_line_follows_author(self):
        plugin = bk.BKToolsPlugin(object(), {})
        data = {"author": {"name": "A", "avatar": "https://x.com/a.jpg"}}
        j = {"code": 200, "msg": "解析成功", "data": data}
        text = plugin._format_short_video_text(
            {}, data, j, include_video_line=False, avatar_url="https://x.com/a.jpg"
        )
        self.assertIn("作者：A", text)
        self.assertIn("头像：https://x.com/a.jpg", text)
        self.assertLess(text.index("作者：A"), text.index("头像："))

    def test_video_stats_lines(self):
        # 3.0 规范：统计在 data.extra.statistics 下（顶层 statistics 也兼容）
        data = sample_data(
            type="video",
            url="https://x.com/v.mp4",
            extra={
                "statistics": {
                    "play_count": 16211214,
                    "digg_count": 137287,
                    "comment_count": 320,
                    "collect_count": 0,
                    "share_count": 45,
                }
            },
        )
        text = self._card(data)
        self.assertIn("播放量：1621.1万", text)
        self.assertIn("点赞：13.7万", text)
        self.assertIn("评论：320", text)
        self.assertIn("分享：45", text)
        self.assertNotIn("收藏：", text)  # 0 不展示

    def test_live_card_fields(self):
        text = self._card(sample_data())
        for expected in (
            "标题：漂亮的御姐有杀气。#短发爽",
            "类型：实况",
            "作者：口水狗狗！",
            "图集：共 1 张",
            "实况：共 1 个",
            "实况封面：共 1 张",
            "原声：@我每天都很困创作的原声 / 我每天都很困",
            "原声链接：",
        ):
            self.assertIn(expected, text)

    def test_video_card_metadata(self):
        data = sample_data(
            type="video",
            url="https://x.com/v.mp4",
            quality="1080p",
            duration=15.25,
            size=39245943,
            size_label="过期的旧标签",  # 必须按数值重算
            images=[],
            live_photo=[],
            extra={"tags": ["壁纸"]},
        )
        text = self._card(data)
        self.assertIn("类型：视频", text)
        self.assertIn("时长：00:15", text)
        self.assertIn("大小：37.43MB", text)
        self.assertNotIn("过期的旧标签", text)
        self.assertIn("画质：1080p", text)
        self.assertIn("标签：#壁纸", text)
        self.assertIn("发布时间：2023-11-15 06:13:20", text)

    def test_image_card_has_no_video_meta(self):
        data = sample_data(
            type="image", url=None, images=[f"https://x.com/{i}.jpg" for i in range(3)],
            live_photo=[],
        )
        text = self._card(data)
        self.assertIn("类型：图集", text)
        self.assertIn("图集：共 3 张", text)
        self.assertNotIn("大小：", text)
        self.assertNotIn("时长：", text)

    def test_type_inferred_when_missing(self):
        data = sample_data(type="", live_photo=[], images=["https://x.com/a.jpg"])
        self.assertIn("类型：图集", self._card(data))

    def test_music_url_falls_back_when_configured_path_wrong(self):
        """配置了不存在的音乐路径时，仍能退回 music.url，链接不会整行消失。"""
        plugin = bk.BKToolsPlugin(object(), {})
        data = sample_data()
        j = {"code": 200, "data": data}
        text = plugin._format_short_video_text(
            {"path_music_url": "music.audio_url"},
            data,
            j,
            include_video_line=False,
        )
        self.assertIn("原声链接：https://cdn.example/music.mp3", text)

    def test_music_url_accepts_variant_fields(self):
        """接口把 url 改名成 play_url / url_list 时也能取到直链。"""
        plugin = bk.BKToolsPlugin(object(), {})
        data = sample_data(
            music={"title": "T", "author": "A", "play_url": "https://x.com/a.mp3"}
        )
        j = {"code": 200, "data": data}
        text = plugin._format_short_video_text({}, data, j, include_video_line=False)
        self.assertIn("原声链接：https://x.com/a.mp3", text)

        # 抖音原始结构：music.play_addr.url_list[]，且为协议相对地址
        data2 = sample_data(
            music={"title": "T", "author": "A", "play_addr": {"url_list": ["//x.com/b.mp3"]}}
        )
        j2 = {"code": 200, "data": data2}
        text2 = plugin._format_short_video_text({}, data2, j2, include_video_line=False)
        self.assertIn("原声链接：https://x.com/b.mp3", text2)

    def test_music_without_url_keeps_plain_line(self):
        """确实没有直链时只保留「原声：」说明，不产生空的链接行。"""
        plugin = bk.BKToolsPlugin(object(), {})
        data = sample_data(music={"title": "T", "author": "A"})
        j = {"code": 200, "data": data}
        text = plugin._format_short_video_text({}, data, j, include_video_line=False)
        self.assertIn("原声：T / A", text)
        self.assertNotIn("原声链接：", text)

    def test_show_extended_can_be_disabled(self):
        plugin = bk.BKToolsPlugin(object(), {})
        data = sample_data()
        j = {"code": 200, "data": data}
        text = plugin._format_short_video_text(
            {}, data, j, include_video_line=False, show_extended=False
        )
        self.assertNotIn("标签：", text)
        self.assertNotIn("发布时间：", text)


class BatchOutputTests(unittest.IsolatedAsyncioTestCase):
    """批量阈值 → 完整响应打包消息。"""

    def _plugin(self, batch_cfg, message_cfg=None):
        cfg = {
            "batch_output": batch_cfg,
            "message": {"opening_enable": False},
            # 关闭视频大小探测，避免测试发起真实网络请求
            "video_threshold": {"threshold_enabled": False},
        }
        if message_cfg:
            cfg["message"].update(message_cfg)
        return bk.BKToolsPlugin(object(), cfg)

    async def _reply(self, plugin, data):
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _Event()
        await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        return event

    async def test_threshold_sends_one_packed_message_with_header_and_json(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": 3,
             "live_photo_count_threshold": 10},
            message_cfg={"batch_full_response_mode": "forward"},
        )
        event = await self._reply(plugin, data)
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0][0], "chain")
        texts = extract_text(event.sent[0][1][0])
        joined = "\n".join(texts)
        self.assertIn("标题：", joined)      # 摘要卡片
        self.assertIn('"code":200', joined)  # 完整响应
        self.assertIn('"images"', joined)

    async def test_threshold_default_sends_summary_plus_json_file(self):
        """默认 file 模式：摘要卡片（普通文本）+ JSON 文件（File 组件）。"""
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": 3,
             "live_photo_count_threshold": 10}
        )
        event = await self._reply(plugin, data)
        self.assertEqual(len(event.sent), 2)
        kind0, payload0 = event.sent[0]
        self.assertEqual(kind0, "plain")
        self.assertIn("标题：", payload0)
        kind1, payload1 = event.sent[1]
        self.assertEqual(kind1, "chain")
        (comp,) = payload1
        self.assertEqual(comp.kwargs.get("name", "").startswith("BKtools_解析响应_"), True)
        fpath = comp.kwargs.get("file")
        self.assertTrue(os.path.exists(fpath))
        with open(fpath, "rb") as fh:
            content = json.loads(fh.read().decode("utf-8"))
        self.assertEqual(content["code"], 200)
        self.assertIn("images", content["data"])
        os.remove(fpath)

    async def test_threshold_file_mode_redacts_credentials(self):
        data = sample_data(extra={"token": "SECRET"})
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": 0,
             "live_photo_count_threshold": 0}
        )
        event = await self._reply(plugin, data)
        kind, payload = event.sent[1]
        (comp,) = payload
        with open(comp.kwargs.get("file"), "rb") as fh:
            content = fh.read().decode("utf-8")
        self.assertNotIn("SECRET", content)
        self.assertIn('"token":"***"', content)
        os.remove(comp.kwargs.get("file"))

    async def test_threshold_file_send_failure_falls_back_to_forward(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": 3,
             "live_photo_count_threshold": 10}
        )
        # 仅让「JSON 文件」这一步失败（如 NapCat 读不到本地文件），其余照常成功
        real_dispatch = plugin._dispatch_send

        async def _fail_file_only(event_, result, label, **kw):
            if label.endswith("（JSON 文件）"):
                return "failed"
            return await real_dispatch(event_, result, label, **kw)

        plugin._dispatch_send = _fail_file_only
        event = await self._reply(plugin, data)
        kinds = [k for k, _ in event.sent]
        self.assertEqual(kinds, ["plain", "chain"])
        texts = "\n".join(extract_text(event.sent[-1][1][0]))
        self.assertIn('"code":200', texts)

    async def test_batch_file_oversize_returns_false_without_sending(self):
        """JSON 超过输出限制时，文件方式直接放弃（不发出任何消息），交由打包消息兜底。"""
        data = sample_data(images=["https://x.com/1.jpg"])
        plugin = self._plugin({})
        plugin._runtime_limits_cfg = lambda: {"json_output_max_bytes": 16}
        event = _Event()
        ok = await plugin._send_batch_as_file(
            event, {"code": 200, "data": data}, "摘要", ("t", 1), "测试"
        )
        self.assertFalse(ok)
        self.assertEqual(event.sent, [])

    async def test_threshold_none_config_does_not_crash(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": None,
             "live_photo_count_threshold": None}
        )
        event = await self._reply(plugin, data)  # 不应抛 TypeError
        self.assertGreaterEqual(len(event.sent), 1)

    async def test_threshold_string_config_parsed(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": "3",
             "live_photo_count_threshold": "10"},
            message_cfg={"batch_full_response_mode": "forward"},
        )
        event = await self._reply(plugin, data)
        joined = "\n".join(extract_text(event.sent[0][1][0]))
        self.assertIn('"code":200', joined)

    async def test_below_threshold_sends_normal_card(self):
        data = sample_data(images=["https://x.com/1.jpg"])
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": 20,
             "live_photo_count_threshold": 10}
        )
        event = await self._reply(plugin, data)
        joined = "\n".join(extract_text(event.sent[0][1][0]))
        self.assertIn("标题：", joined)
        self.assertNotIn('"code":200', joined)  # 未触发完整响应

    async def test_batch_payload_redacts_credentials(self):
        data = sample_data(extra={"token": "SECRET", "tags": ["t"]})
        plugin = self._plugin(
            {"direct_json_enabled": True, "image_count_threshold": 0,
             "live_photo_count_threshold": 0},
            message_cfg={"batch_full_response_mode": "forward"},
        )
        event = await self._reply(plugin, data)
        joined = "\n".join(extract_text(event.sent[0][1][0]))
        self.assertNotIn("SECRET", joined)
        self.assertIn('"token":"***"', joined)

    async def test_empty_result_passes_through_interface_msg(self):
        plugin = self._plugin({"direct_json_enabled": False})
        j = {"code": 200, "msg": "作品不存在或已删除", "data": {"images": [], "live_photo": []}}
        plugin._fetch_short_video = lambda link: _async((j, j["data"]))
        event = _Event()
        await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        self.assertEqual(len(event.sent), 1)
        self.assertIn("作品不存在", str(event.sent[0][1]))

    async def test_error_hint_is_friendly(self):
        plugin = self._plugin({"direct_json_enabled": False})

        async def boom(link):
            raise bk.aiohttp.ClientResponseError(
                None, (), status=502,
                message="upstream server error (upstream: 服务暂时不可用)",
            )

        plugin._fetch_short_video = boom
        event = _Event()
        await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        text = str(event.sent[0][1])
        self.assertIn("服务暂时不可用", text)
        self.assertNotIn("502", text)


class MusicMetaTests(unittest.TestCase):
    """音乐字段清洗：占位符过滤、多路径兜底与可读化转换。"""

    def test_placeholder_values_filtered(self):
        for bad in ("未知艺术家", "未知歌手", "未知", "unknown", "Unknown Artist", "-", "—", "n/a", "none"):
            self.assertEqual(bk._clean_meta(bad), "", bad)
        self.assertEqual(bk._clean_meta(None), "")
        self.assertEqual(bk._clean_meta("   "), "")
        self.assertEqual(bk._clean_meta("周杰伦"), "周杰伦")
        self.assertEqual(bk._clean_meta(0), "0")

    def test_first_meta_skips_empty_and_placeholder(self):
        data = {"albumname": "", "artistsname": "未知艺术家", "name": "夜曲"}
        self.assertEqual(bk._first_meta(data, ("albumname", "name"), {}), "夜曲")
        self.assertEqual(
            bk._first_meta(data, ("artistsname", "artist", "author"), {}), ""
        )

    def test_paths_fall_back_when_configured_path_missing(self):
        # 上游改了字段名：配置的 albumname/artistsname 缺失，仍需兜底到 title/artist
        data = {"title": "来自天堂的魔鬼", "artist": "Zxxy", "url": "https://x/a.m4a"}
        fields = bk._extract_music_fields(
            data, {}, title_p="albumname", author_p="artistsname", audio_p="url"
        )
        self.assertEqual(fields["title"], "来自天堂的魔鬼")
        self.assertEqual(fields["author"], "Zxxy")
        self.assertEqual(fields["audio"], "https://x/a.m4a")

    def test_size_and_bitrate_readable(self):
        self.assertEqual(bk._format_audio_size(487203), "475.78KB")
        self.assertEqual(bk._format_audio_size("26.86 MB"), "26.86 MB")
        self.assertEqual(bk._format_audio_size(""), "")
        self.assertEqual(bk._format_bitrate(129916), "130kbps")
        self.assertEqual(bk._format_bitrate(1119746), "1.12Mbps")
        self.assertEqual(bk._format_bitrate(None), "")

    def test_quality_label_mapping(self):
        self.assertEqual(bk._format_music_quality("higher"), "较高")
        self.assertEqual(bk._format_music_quality("lossless"), "无损")
        self.assertEqual(bk._format_music_quality("未知"), "")
        self.assertEqual(bk._format_music_quality("96k"), "96k")


class MusicCardTests(unittest.TestCase):
    """音乐卡片渲染：平台名、字段顺序与长链接截断。"""

    QISHUI = {
        "url": "https://v11-luna.douyinvod.com/" + "a" * 400,
        "video_meta": {
            "quality": "higher",
            "vtype": "m4a",
            "codec_type": "aac",
            "bitrate": 129916,
            "size": 487203,
        },
        "albumname": "来自天堂的魔鬼",
        "artistsname": "Zxxy（加勒比Music）",
        "artistsmedium_avatar_url": ["https://p3.douyinpic.com/avatar.jpeg"],
    }

    def _fields(self, data, **kw):
        kw.setdefault("title_p", "albumname")
        kw.setdefault("author_p", "artistsname")
        kw.setdefault("audio_p", "url")
        return bk._extract_music_fields(data, {"data": data}, **kw)

    def test_platform_label_is_chinese(self):
        card = bk._format_music_card("qishui", self._fields(self.QISHUI))
        self.assertTrue(card.startswith("平台：汽水音乐\n"))
        self.assertNotIn("qishui", card)
        self.assertIn("平台：QQ音乐", bk._format_music_card("qq", self._fields(self.QISHUI)))
        self.assertIn("平台：酷我音乐", bk._format_music_card("kuwo", self._fields(self.QISHUI)))
        self.assertIn("平台：网易云音乐", bk._format_music_card("netease", self._fields(self.QISHUI)))

    def test_qishui_card_reads_video_meta(self):
        card = bk._format_music_card("qishui", self._fields(self.QISHUI))
        self.assertIn("曲名：来自天堂的魔鬼", card)
        self.assertIn("艺人：Zxxy（加勒比Music）", card)
        self.assertIn("大小：475.78KB", card)
        self.assertIn("音质：M4A · 较高 · 130kbps", card)

    def test_unknown_artist_line_omitted(self):
        data = dict(self.QISHUI, artistsname="未知艺术家")
        card = bk._format_music_card("qishui", self._fields(data))
        self.assertNotIn("未知艺术家", card)
        self.assertNotIn("艺人：", card)

    def test_audio_url_always_full_link(self):
        """直链必须完整展示——截断过的链接复制出去没法用。"""
        card = bk._format_music_card("qishui", self._fields(self.QISHUI))
        audio_line = [ln for ln in card.splitlines() if ln.startswith("音频：")][0]
        self.assertEqual(audio_line, "音频：" + self.QISHUI["url"])
        self.assertNotIn("…", audio_line)

    def test_missing_title_renders_dash(self):
        card = bk._format_music_card("qishui", self._fields({"url": "https://x/a.mp3"}))
        self.assertIn("曲名：—", card)

    def test_karaoke_lyric_is_cleaned(self):
        data = dict(
            self.QISHUI,
            lyric="[1980,1990]<0,260,0>风<260,240,0>扬\n[5740,2430]<0,270,0>谁<280,240,0>执",
        )
        card = bk._format_music_card("qishui", self._fields(data))
        self.assertIn("歌词预览：\n风扬\n谁执", card)
        self.assertNotIn("<0,260,0>", card)
        self.assertNotIn("[1980,1990]", card)

    def test_lyric_preview_is_capped(self):
        data = dict(self.QISHUI, lyric="\n".join(f"第{i}行歌词" for i in range(20)))
        card = bk._format_music_card("qishui", self._fields(data))
        preview = card.split("歌词预览：\n", 1)[1]
        self.assertEqual(len(preview.splitlines()), 6)
        self.assertTrue(preview.endswith("…"))

    def test_lyric_url_rendered_as_link(self):
        data = dict(self.QISHUI, lyric="https://x.com/lrc")
        card = bk._format_music_card("qishui", self._fields(data))
        self.assertIn("歌词链接：https://x.com/lrc", card)
        self.assertNotIn("歌词预览", card)


class QishuiSharePageTests(unittest.TestCase):
    """汽水分享页直解：接口 4xx / 上游字段缺失时的兜底解析。"""

    HTML = (
        "<html><script>_ROUTER_DATA = "
        + json.dumps(
            {
                "loaderData": {
                    "track_page": {
                        "audioWithLyricsOption": {
                            "url": "https://v5-luna.douyinvod.com/audio.m4a",
                            "trackName": "说给左耳听",
                            "artistName": "汐美",
                            "coverURL": "https://p3-luna.douyinpic.com/cover.jpg",
                            "duration": 264.707,
                            "trackInfo": {
                                "album": {"name": "说给左耳听"},
                                "duration": 264707,
                                "artists": [{"name": "汐美"}],
                            },
                            "lyrics": {
                                "sentences": [
                                    {"startMs": 0, "text": "第一句"},
                                    {"startMs": 13957, "words": [{"text": "第二"}, {"text": "句"}]},
                                ]
                            },
                        }
                    }
                }
            },
            ensure_ascii=False,
        )
        + ";</script></html>"
    )

    def test_track_id_extraction(self):
        self.assertEqual(
            bk._qishui_track_id(
                "https://music.douyin.com/qishui/share/track?track_id=7682963923364743185&a=1"
            ),
            "7682963923364743185",
        )
        self.assertEqual(
            bk._qishui_track_id("https://www.qishui.com/track/7682963923364743185"),
            "7682963923364743185",
        )
        self.assertEqual(bk._qishui_track_id("https://qishui.douyin.com/s/abc/"), "")

    def test_parse_share_html(self):
        data = bk._parse_qishui_share_html(self.HTML)
        self.assertIsNotNone(data)
        self.assertEqual(data["name"], "说给左耳听")
        self.assertEqual(data["singer"], "汐美")
        self.assertEqual(data["album"], "说给左耳听")
        self.assertEqual(data["cover"], "https://p3-luna.douyinpic.com/cover.jpg")
        self.assertEqual(data["url"], "https://v5-luna.douyinvod.com/audio.m4a")
        self.assertEqual(data["duration_ms"], 264707)
        self.assertIn("[00:00.000]第一句", data["lyric"])
        self.assertIn("[00:13.957]第二句", data["lyric"])

    def test_no_audio_returns_none(self):
        html = self.HTML.replace(
            "https://v5-luna.douyinvod.com/audio.m4a", ""
        )
        self.assertIsNone(bk._parse_qishui_share_html(html))
        self.assertIsNone(bk._parse_qishui_share_html("<html>no data</html>"))


def _async(value):
    async def _coro():
        return value

    return _coro()


class _EventOnPlatform(_Event):
    """模拟 get_platform_name 返回不同平台的 Event。"""

    def __init__(self, platform):
        super().__init__()
        self._platform = platform

    def get_platform_name(self):
        return self._platform


class AdapterCapsTests(unittest.IsolatedAsyncioTestCase):
    """平台适配器能力：官方机器人/微信自动降级 + 自定义适配器覆盖。"""

    def _plugin(self, message_cfg=None, batch_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        top = {
            "message": cfg,
            "video_threshold": {"threshold_enabled": False},
        }
        if batch_cfg is not None:
            top["batch_output"] = batch_cfg
        return bk.BKToolsPlugin(object(), top)

    def test_builtin_caps_matching(self):
        plugin = self._plugin()
        self.assertTrue(plugin._adapter_caps(_EventOnPlatform("aiocqhttp"))["forward"])
        self.assertTrue(plugin._adapter_caps(_EventOnPlatform("aiocqhttp"))["file"])
        # QQ 官方机器人：不支持合并转发与文件
        caps = plugin._adapter_caps(_EventOnPlatform("qq_official"))
        self.assertFalse(caps["forward"])
        self.assertFalse(caps["file"])
        self.assertEqual(caps["text_chunk_chars"], 1000)
        # NapCat 自定义平台名（特征 token 匹配）
        self.assertTrue(plugin._adapter_caps(_EventOnPlatform("napcat_custom"))["forward"])
        # 微信系
        self.assertFalse(plugin._adapter_caps(_EventOnPlatform("wechatpadpro"))["forward"])
        # 未知平台：沿用旧行为（合并转发）
        caps = plugin._adapter_caps(_EventOnPlatform("some_new_adapter"))
        self.assertTrue(caps["forward"])
        self.assertTrue(caps["file"])

    def test_custom_caps_override(self):
        plugin = self._plugin({
            "custom_adapter_caps": json.dumps(
                {"mybot": {"forward": False, "file": True, "text_chunk_chars": 800}}
            )
        })
        caps = plugin._adapter_caps(_EventOnPlatform("MyBot"))
        self.assertFalse(caps["forward"])
        self.assertTrue(caps["file"])
        self.assertEqual(caps["text_chunk_chars"], 800)

    def test_custom_caps_invalid_json_ignored(self):
        plugin = self._plugin({"custom_adapter_caps": "{not json"})
        # 非法 JSON 不抛错，aiocqhttp 用内置能力
        self.assertTrue(plugin._adapter_caps(_EventOnPlatform("aiocqhttp"))["forward"])

    async def test_json_result_on_official_bot_sends_plain_chunks(self):
        """QQ 官方机器人：长 JSON 不走合并转发，按 1000 字符分片发普通文本。"""
        plugin = self._plugin()
        big = {"code": 200, "data": {"pad": "x" * 5000}}
        event = _EventOnPlatform("qq_official")
        ok = await plugin._send_json_result(event, big, ("t", 0), "测试")
        self.assertTrue(ok)
        kinds = [k for k, _ in event.sent]
        self.assertTrue(kinds and all(k == "plain" for k in kinds))
        self.assertGreater(len(kinds), 1)  # 5000+ 字符被按 1000 字符分片
        joined = "".join(str(t) for _, t in event.sent)
        self.assertIn('"code":200', joined)

    async def test_batch_file_mode_skipped_on_official_bot(self):
        """批量超阈值 + file 模式：官方机器人不支持文件 → 自动降级为分片文本。"""
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            batch_cfg={"direct_json_enabled": True, "image_count_threshold": 3,
                       "live_photo_count_threshold": 10}
        )
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _EventOnPlatform("qq_official")
        await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        kinds = [k for k, _ in event.sent]
        self.assertTrue(kinds)
        self.assertNotIn("chain", kinds)  # 没有任何合并转发
        self.assertTrue(all(k == "plain" for k in kinds))

    async def test_batch_file_mode_still_used_on_napcat(self):
        """回归：NapCat（aiocqhttp）平台批量输出仍走文件模式。"""
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(5)])
        plugin = self._plugin(
            batch_cfg={"direct_json_enabled": True, "image_count_threshold": 3,
                       "live_photo_count_threshold": 10}
        )
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _EventOnPlatform("aiocqhttp")
        await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        kinds = [k for k, _ in event.sent]
        self.assertEqual(kinds, ["plain", "chain"])  # 摘要 + JSON 文件


class _QQOfficialMessageEvent(_EventOnPlatform):
    """平台名被改成 mybot，但事件类仍是 QQ 官方机器人。"""

    def __init__(self):
        super().__init__("mybot")


class _AiocqhttpMessageEvent(_EventOnPlatform):
    def __init__(self):
        super().__init__("mybot")


class _WechatPadProMessageEvent(_EventOnPlatform):
    def __init__(self):
        super().__init__("mybot")


class AdapterAutoDetectTests(unittest.IsolatedAsyncioTestCase):
    """适配器自适应：识别方式、能力档案、输出档位与配置降级。"""

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(object(), {"message": cfg})

    def test_matrix_profiles_and_styles(self):
        plugin = self._plugin()
        cases = {
            "qq_official": ("qq_official", "card"),
            "aiocqhttp": ("aiocqhttp", "forward"),
            "napcat_custom": ("aiocqhttp", "forward"),
            "lagrange_onebot": ("aiocqhttp", "forward"),
            "wechatpadpro": ("wechat", "plain"),
            "gewechat": ("wechat", "plain"),
            "telegram": ("telegram", "plain"),
            "discord": ("discord", "plain"),
            "slack": ("slack", "plain"),
            "feishu": ("lark", "plain"),
            "dingtalk": ("dingtalk", "plain"),
            "wecom_bot": ("wecom", "plain"),
            "kook": ("kook", "plain"),
            "satori": ("satori", "forward"),
            "mqtt": ("mqtt", "plain"),
        }
        for name, (profile, style) in cases.items():
            with self.subTest(platform=name):
                caps = plugin._adapter_caps(_EventOnPlatform(name))
                self.assertEqual(caps["profile"], profile)
                self.assertEqual(caps["style"], style)

    def test_detect_by_event_class_when_platform_renamed(self):
        """平台名被改（mybot）时，靠事件类名仍能认出适配器。"""
        plugin = self._plugin()
        caps = plugin._adapter_caps(_QQOfficialMessageEvent())
        self.assertEqual(caps["profile"], "qq_official")
        self.assertIn("事件类名", caps["matched_by"])
        self.assertTrue(caps["card"])
        self.assertTrue(caps["inline_image"])
        self.assertEqual(plugin._output_style(_QQOfficialMessageEvent()), "card")

        self.assertEqual(
            plugin._adapter_caps(_AiocqhttpMessageEvent())["profile"], "aiocqhttp"
        )
        self.assertEqual(
            plugin._adapter_caps(_WechatPadProMessageEvent())["profile"], "wechat"
        )

    def test_capability_bits_per_profile(self):
        plugin = self._plugin()
        official = plugin._adapter_caps(_EventOnPlatform("qq_official"))
        self.assertTrue(official["markdown"] and official["card"] and official["inline_image"])
        self.assertFalse(official["forward"] or official["file"])
        self.assertEqual(official["text_chunk_chars"], 1000)

        napcat = plugin._adapter_caps(_EventOnPlatform("aiocqhttp"))
        self.assertTrue(napcat["forward"] and napcat["file"] and napcat["voice"])
        self.assertFalse(napcat["card"] or napcat["inline_image"])

        wechat = plugin._adapter_caps(_EventOnPlatform("wechatpadpro"))
        self.assertFalse(wechat["forward"] or wechat["file"] or wechat["card"])
        self.assertEqual(wechat["text_chunk_chars"], 1500)

    def test_unknown_platform_falls_back_to_legacy_forward(self):
        plugin = self._plugin()
        caps = plugin._adapter_caps(_EventOnPlatform("brand_new_adapter"))
        self.assertTrue(caps["forward"])
        self.assertEqual(caps["profile"], "generic")
        self.assertEqual(caps["style"], "forward")

    def test_markdown_config_off_degrades_card_to_plain(self):
        """关掉 official_markdown 后，卡片平台降级为纯文本（该平台无合并转发）。"""
        plugin = self._plugin({"official_markdown": False})
        self.assertEqual(plugin._output_style(_EventOnPlatform("qq_official")), "plain")
        caps = plugin._adapter_caps(_EventOnPlatform("qq_official"))
        self.assertTrue(caps["card"])  # 能力仍在，只是本次不使用

    def test_custom_override_new_keys(self):
        plugin = self._plugin({
            "custom_adapter_caps": json.dumps(
                {"mybot": {"card": True, "inline_image": True, "voice": False}}
            )
        })
        caps = plugin._adapter_caps(_EventOnPlatform("mybot"))
        self.assertTrue(caps["card"])
        self.assertEqual(caps["style"], "card")
        self.assertFalse(caps["voice"])
        self.assertIn("自定义覆盖", caps["matched_by"])

    def test_custom_override_wildcard(self):
        """`*` 作为所有平台兜底，可强制逐条发送。"""
        plugin = self._plugin({
            "custom_adapter_caps": json.dumps({"*": {"forward": False}})
        })
        caps = plugin._adapter_caps(_EventOnPlatform("aiocqhttp"))
        self.assertFalse(caps["forward"])
        self.assertEqual(caps["style"], "plain")


class _MDResult:
    """记录 use_markdown 标记的 mock 发送结果。"""

    def __init__(self, kind, text=None, content=None):
        self.kind = kind
        self.text = text
        self.content = content
        self.markdown = None  # 未设置

    def use_markdown(self, use):
        self.markdown = use
        return self


class _MDEvent(_EventOnPlatform):
    """plain_result/chain_result 返回可记录 use_markdown 标记的对象。"""

    def __init__(self, platform):
        super().__init__(platform)
        self.sent = []

    def plain_result(self, text):
        return _MDResult("plain", text=text)

    def chain_result(self, content):
        return _MDResult("chain", content=content)

    async def send(self, result):
        self.sent.append(result)


class MarkdownizeTests(unittest.TestCase):
    """卡片文本 Markdown 化：仅加粗「标签：值」行的标签。"""

    def test_bold_field_labels(self):
        text = "标题：测试视频\n类型：视频\n作者：小明"
        out = bk._markdownize_card_text(text)
        self.assertEqual(
            out,
            "**标题**：测试视频\n**类型**：视频\n**作者**：小明",
        )

    def test_url_value_kept_intact(self):
        text = "视频直链：https://example.com/a.mp4"
        out = bk._markdownize_card_text(text)
        self.assertEqual(out, "**视频直链**：https://example.com/a.mp4")

    def test_json_line_untouched(self):
        text = '{"code":200,"data":{"url":"x"}}'
        self.assertEqual(bk._markdownize_card_text(text), text)

    def test_lines_without_colon_untouched(self):
        text = "作者头像"
        self.assertEqual(bk._markdownize_card_text(text), text)

    def test_ascii_colon_supported(self):
        self.assertEqual(
            bk._markdownize_card_text("size: 12MB"),
            "**size**：12MB",
        )

    def test_empty_value_line_untouched(self):
        self.assertEqual(bk._markdownize_card_text("简介："), "简介：")


class OfficialMarkdownTests(unittest.IsolatedAsyncioTestCase):
    """QQ 官方机器人 Markdown 输出：摘要加粗排版 + JSON 分片强制纯文本。"""

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(
            object(),
            {"message": cfg, "video_threshold": {"threshold_enabled": False}},
        )

    def test_caps_markdown_flags(self):
        plugin = self._plugin()
        self.assertTrue(plugin._adapter_caps(_EventOnPlatform("qq_official"))["markdown"])
        self.assertFalse(plugin._adapter_caps(_EventOnPlatform("aiocqhttp"))["markdown"])
        # 未知平台默认关闭 Markdown
        self.assertFalse(
            plugin._adapter_caps(_EventOnPlatform("some_new_adapter"))["markdown"]
        )

    def test_custom_caps_markdown_override(self):
        plugin = self._plugin({
            "custom_adapter_caps": json.dumps({"mybot": {"markdown": True}})
        })
        self.assertTrue(plugin._adapter_caps(_EventOnPlatform("MyBot"))["markdown"])

    def test_official_markdown_config_toggle(self):
        plugin = self._plugin()
        self.assertTrue(plugin._official_markdown_enabled(_EventOnPlatform("qq_official")))
        self.assertFalse(plugin._official_markdown_enabled(_EventOnPlatform("aiocqhttp")))
        off = self._plugin({"official_markdown": False})
        self.assertFalse(off._official_markdown_enabled(_EventOnPlatform("qq_official")))

    async def test_official_header_markdownized_and_json_plain(self):
        """官方机器人：摘要卡片 Markdown 排版，JSON 分片强制纯文本。"""
        plugin = self._plugin()
        big = {"code": 200, "data": {"pad": "x" * 5000}}
        event = _MDEvent("qq_official")
        ok = await plugin._send_json_result(
            event, big, ("t", 0), "测试", header_text="标题：测试视频\n类型：视频",
        )
        self.assertTrue(ok)
        self.assertGreaterEqual(len(event.sent), 2)
        first, *rest = event.sent
        self.assertEqual(first.markdown, True)
        self.assertIn("**标题**：测试视频", first.text)
        joined = "".join(str(p.text) for p in rest)
        self.assertIn('"code":200', joined)
        for piece in rest:
            self.assertEqual(piece.markdown, False)

    async def test_official_markdown_disabled_keeps_plain(self):
        """关闭 official_markdown：摘要不做 Markdown 化，全部强制纯文本。"""
        plugin = self._plugin({"official_markdown": False})
        event = _MDEvent("qq_official")
        ok = await plugin._send_json_result(
            event, {"code": 200}, ("t", 0), "测试", header_text="标题：测试视频",
        )
        self.assertTrue(ok)
        self.assertEqual(len(event.sent), 2)
        for piece in event.sent:
            self.assertEqual(piece.markdown, False)
        self.assertNotIn("**标题**", event.sent[0].text)

    async def test_napcat_untouched_by_markdown_logic(self):
        """回归：aiocqhttp 平台不走 Markdown 标记（保持旧纯文本行为）。"""
        plugin = self._plugin()
        event = _MDEvent("aiocqhttp")
        ok = await plugin._send_json_result(
            event, {"code": 200}, ("t", 0), "测试", header_text="标题：测试",
        )
        self.assertTrue(ok)
        for piece in event.sent:
            self.assertIsNone(piece.markdown)

    async def test_button_attached_and_fallback_without_button(self):
        """开启按钮：摘要带按钮发送；无 keyboard 权限失败时降级无按钮重发。"""
        plugin = self._plugin({"official_buttons": True})
        event = _MDEvent("qq_official")

        async def send(result):
            if result.kind == "chain":  # 按钮消息模拟无权限失败
                raise RuntimeError("keyboard not allowed")
            event.sent.append(result)

        event.send = send
        with patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            ok = await plugin._send_json_result(
                event, {"code": 200}, ("t", 0), "测试",
                header_text="标题：测试", link_url="https://v.douyin.com/abc/",
            )
        self.assertTrue(ok)
        self.assertEqual(len(event.sent), 2)
        # 第一条是无按钮降级卡片（Markdown），第二条是 JSON 分片
        self.assertEqual(event.sent[0].markdown, True)
        self.assertEqual(event.sent[1].markdown, False)

    async def test_forward_plain_first_card_with_buttons(self):
        """正常解析降级路径：官方机器人首卡片附按钮行（卡片+按钮形态）。"""
        plugin = self._plugin({"official_buttons": True})
        card = bk.Plain()
        card.text = "标题：测试\n视频直链：https://x.com/v.mp4"
        nodes = [
            bk.Node(name="B", uin=10000, content=[card]),
            bk.Node(name="B", uin=10000, content=[bk.Image("https://x.com/1.jpg")]),
        ]
        event = _MDEvent("qq_official")
        with patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            sent = await plugin._send_forward_as_plain(
                event, nodes, ("t", 0), "测试降级",
                link_url="https://v.douyin.com/abc",
            )
        self.assertTrue(sent)
        first = event.sent[0]
        self.assertEqual(first.kind, "chain")
        self.assertEqual(first.markdown, True)
        # [Plain 播放器卡片, ActionRow 按钮行]
        self.assertEqual(len(first.content), 2)
        labels = [b.label for b in first.content[1].buttons]
        self.assertEqual(labels[0], "原链接")
        self.assertIn("视频", labels)

    async def test_buttons_default_off_no_button_message(self):
        """默认配置不开按钮：只有纯摘要消息，没有 chain 形态按钮消息。"""
        plugin = self._plugin()
        event = _MDEvent("qq_official")
        ok = await plugin._send_json_result(
            event, {"code": 200}, ("t", 0), "测试",
            header_text="标题：测试", link_url="https://v.douyin.com/abc/",
        )
        self.assertTrue(ok)
        self.assertTrue(all(p.kind == "plain" for p in event.sent))

    async def test_forward_as_plain_markdownizes_card_on_official(self):
        """官方机器人降级逐条发送：Plain 卡片被 Markdown 化。"""
        plugin = self._plugin()
        card = bk.Plain()
        card.text = "标题：测试视频"  # 测试桩组件无 text 参数，手动补属性
        nodes = [
            bk.Node(name="BKtools", uin=10000, content=[card]),
            bk.Node(name="BKtools", uin=10000, content=[bk.Image("https://x.com/1.jpg")]),
        ]
        event = _MDEvent("qq_official")
        sent_any = await plugin._send_forward_as_plain(
            event, nodes, ("t", 0), "测试降级"
        )
        self.assertTrue(sent_any)
        # 合并输出默认开启：封面内嵌进卡片，不再单独发一条图片消息
        self.assertEqual(len(event.sent), 1)
        # 标题已作为卡片头部，正文不再重复「标题」字段行
        self.assertIn("**测试视频**", event.sent[0].text)
        self.assertNotIn("**标题**", event.sent[0].text)
        self.assertEqual(event.sent[0].markdown, True)


class _StubButton:
    """按钮组件测试桩（模拟 bk.Button 接口）。"""

    class Style:
        PRIMARY = "primary"
        SUCCESS = "success"

    class UrlAction:
        def __init__(self, url):
            self.url = url

    def __init__(self, id, label, action, style=None):
        self.id = id
        self.label = label
        self.action = action
        self.style = style


class _StubActionRow:
    def __init__(self, buttons):
        self.buttons = buttons


class OfficialButtonRowsTests(unittest.TestCase):
    """官方机器人按钮行：多按钮 + 超长 URL 过滤 + 组件缺失停用。"""

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(
            object(),
            {"message": cfg, "video_threshold": {"threshold_enabled": False}},
        )

    def _rows(self, plugin, card, link):
        with patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            return plugin._official_button_rows(card, link)

    def test_link_and_card_urls(self):
        plugin = self._plugin()
        card = "曲名：歌\n音频直链：https://m.example.com/a.mp3\n歌词链接：https://l.example.com/x"
        rows = self._rows(plugin, card, "https://v.douyin.com/abc")
        # 3 个按钮（原链接 / 音乐 / 歌词）刚好排一行，文案不带 emoji
        self.assertEqual(len(rows), 1)
        labels = [b.label for b in rows[0].buttons]
        self.assertEqual(labels, ["原链接", "音乐", "歌词"])
        urls = [b.action.url for b in rows[0].buttons]
        self.assertEqual(urls[0], "https://v.douyin.com/abc")

    def test_oversize_url_skipped(self):
        """超过 1024 字节的直链不能作为按钮（QQ keyboard action data 上限）。"""
        plugin = self._plugin()
        card = "视频直链：https://x.com/" + "a" * 2000
        rows = self._rows(plugin, card, "https://v.douyin.com/abc")
        labels = [b.label for b in rows[0].buttons]
        self.assertEqual(labels, ["原链接"])

    def test_components_missing_returns_empty(self):
        """AstrBot 无按钮组件（_BUTTONS_READY False）→ 空列表自动停用。"""
        plugin = self._plugin()
        self.assertEqual(plugin._official_button_rows("标题：x", "https://a.com"), [])

    def test_no_urls_returns_empty(self):
        plugin = self._plugin()
        self.assertEqual(self._rows(plugin, "标题：x", ""), [])

    def test_max_twenty_five_buttons_official_limit(self):
        """QQ 官方键盘硬上限：最多 5 行 × 每行 5 个 = 25 个按钮。"""
        plugin = self._plugin()
        card = "".join(f"链接{i}：https://x.com/{i}\n" for i in range(40))
        rows = self._rows(plugin, card, "https://v.douyin.com/abc")
        self.assertEqual(sum(len(r.buttons) for r in rows), 25)
        self.assertLessEqual(len(rows), bk._QQ_KEYBOARD_MAX_ROWS)
        self.assertTrue(
            all(len(r.buttons) <= bk._QQ_KEYBOARD_MAX_BUTTONS_PER_ROW for r in rows)
        )
        self.assertEqual([len(r.buttons) for r in rows], [5, 5, 5, 5, 5])
        ids = [b.id for r in rows for b in r.buttons]
        self.assertEqual(len(ids), len(set(ids)))

    def test_multi_live_buttons_all_kept(self):
        """7 个实况 + 原始链接：8 个按钮全部保留（旧版只取前 5 个）。"""
        plugin = self._plugin()
        lines = ["标题：实况作品", "类型：实况", "实况：共 7 个"]
        for i in range(7):
            label = "实况链接" if i == 0 else f"实况链接{i + 1}"
            lines.append(f"{label}：https://x.com/l{i + 1}.mp4")
        rows = self._rows(plugin, "\n".join(lines), "https://v.douyin.com/abc")
        labels = [b.label for r in rows for b in r.buttons]
        self.assertEqual(labels[0], "原链接")
        self.assertEqual(
            labels[1:],
            ["实况", "实况2", "实况3", "实况4", "实况5", "实况6", "实况7"],
        )
        # 第一行只有原链接（无原声）；实况 7 个按 4+3 均衡排
        self.assertEqual([len(r.buttons) for r in rows], [1, 4, 3])
        self.assertEqual([b.label for b in rows[0].buttons], ["原链接"])

    def test_live_layout_primary_row_then_live_rows(self):
        """截图版式：第一行原链接 + 原声，下面实况按每行 3~5 个均衡排。"""
        plugin = self._plugin()
        lines = ["标题：实况作品", "实况：共 9 个"]
        for i in range(9):
            label = "实况链接" if i == 0 else f"实况链接{i + 1}"
            lines.append(f"{label}：https://x.com/l{i + 1}.mp4")
        lines.append("原声链接：https://cdn.example/music.mp3")
        rows = self._rows(plugin, "\n".join(lines), "https://v.douyin.com/abc")
        labels = [[b.label for b in r.buttons] for r in rows]
        self.assertEqual(labels[0], ["原链接", "原声"])
        self.assertEqual(
            labels[1],
            ["实况", "实况2", "实况3", "实况4", "实况5"],
        )
        self.assertEqual(labels[2], ["实况6", "实况7", "实况8", "实况9"])
        self.assertEqual([len(r.buttons) for r in rows], [2, 5, 4])

    def test_live_layout_six_live_three_plus_three(self):
        """6 个实况 + 原链接 + 原声：第一行两个主按钮，实况 3+3。"""
        plugin = self._plugin()
        lines = ["实况：共 6 个"]
        for i in range(6):
            label = "实况链接" if i == 0 else f"实况链接{i + 1}"
            lines.append(f"{label}：https://x.com/l{i + 1}.mp4")
        lines.append("原声链接：https://cdn.example/music.mp3")
        rows = self._rows(plugin, "\n".join(lines), "https://v.douyin.com/abc")
        labels = [[b.label for b in r.buttons] for r in rows]
        self.assertEqual(labels[0], ["原链接", "原声"])
        self.assertEqual(labels[1], ["实况", "实况2", "实况3"])
        self.assertEqual(labels[2], ["实况4", "实况5", "实况6"])

    def test_live_layout_without_audio_keeps_original_alone(self):
        """没有原声时第一行只放原链接一个按钮。"""
        plugin = self._plugin()
        lines = ["实况：共 2 个", "实况链接：https://x.com/l1.mp4",
                 "实况链接2：https://x.com/l2.mp4"]
        rows = self._rows(plugin, "\n".join(lines), "https://v.douyin.com/abc")
        labels = [[b.label for b in r.buttons] for r in rows]
        self.assertEqual(labels, [["原链接"], ["实况", "实况2"]])

    def test_live_layout_caps_at_20_live_buttons(self):
        """第一行主按钮占 1 行后，实况最多 4 行 × 5 个 = 20 个按钮。"""
        plugin = self._plugin()
        lines = ["实况：共 24 个"]
        for i in range(24):
            label = "实况链接" if i == 0 else f"实况链接{i + 1}"
            lines.append(f"{label}：https://x.com/l{i + 1}.mp4")
        lines.append("原声链接：https://cdn.example/music.mp3")
        rows = self._rows(plugin, "\n".join(lines), "https://v.douyin.com/abc")
        self.assertEqual([len(r.buttons) for r in rows], [2, 5, 5, 5, 5])
        self.assertEqual(sum(len(r.buttons) for r in rows), 22)

    def test_row_width_widens_only_after_fifteen_buttons(self):
        """按钮 ≤15 仍 3 个/行；16~20 放宽到 4 个/行；21~25 用 5 个/行。"""
        plugin = self._plugin()
        for link_count, expected_per_row, expected_rows in (
            (14, 3, 5), (19, 4, 5), (24, 5, 5)
        ):
            card = "".join(f"链接{i}：https://x.com/{i}\n" for i in range(link_count))
            rows = self._rows(plugin, card, "https://v.douyin.com/abc")
            self.assertEqual(sum(len(r.buttons) for r in rows), link_count + 1)
            self.assertLessEqual(len(rows), bk._QQ_KEYBOARD_MAX_ROWS)
            self.assertEqual(len(rows[0].buttons), expected_per_row)
            self.assertEqual(len(rows), expected_rows)


class StripCoveredLinksTests(unittest.TestCase):
    """卡片+按钮发送：正文里被按钮覆盖的链接行要删掉，不重复入口。"""

    def test_line_of_covered_links_removed(self):
        md = "**T**\n\n[▶ 播放视频](https://x.com/v) · [🔗 原始链接](https://x.com/o)"
        out = bk._strip_button_covered_links(
            md, {"https://x.com/v", "https://x.com/o"}
        )
        self.assertEqual(out, "**T**")

    def test_uncovered_link_keeps_line(self):
        md = "[▶ 播放视频](https://x.com/v) · [🔗 原始链接](https://x.com/o)"
        out = bk._strip_button_covered_links(md, {"https://x.com/v"})
        self.assertIn("[🔗 原始链接](https://x.com/o)", out)

    def test_image_line_kept(self):
        md = "![cover #560px #315px](https://x.com/c.jpg)"
        out = bk._strip_button_covered_links(md, {"https://x.com/c.jpg"})
        self.assertEqual(out, md)

    def test_text_with_link_kept(self):
        md = "来源：[抖音](https://x.com/o)"
        out = bk._strip_button_covered_links(md, {"https://x.com/o"})
        self.assertEqual(out, md)

    def test_slimmed_body_link_matches_raw_button_url(self):
        """正文实况链接被瘦身、按钮用原始直链时必须仍判定为已覆盖。"""
        raw = (
            "https://v3-chameleon.usergrowth.com.cn/video/tos/cn/a.mp4"
            "?a=1767&rc=abc&btag=e00088000&dy_q=1767&l=2026&ref=search"
        )
        slim = bk._slim_image_url(raw)
        self.assertNotEqual(raw, slim)
        md = f"[🎞 播放实况 1]({slim}) [🎞 播放实况 2]({raw})"
        self.assertEqual(bk._strip_button_covered_links(md, {raw}), "")

    def test_partial_covered_line_keeps_only_uncovered_links(self):
        """按钮装不下时：已覆盖的链接删掉，只留没被覆盖的兜底链接。"""
        md = (
            "[🎞 播放实况 1](https://x.com/1.mp4) "
            "[🎞 播放实况 2](https://x.com/2.mp4)"
        )
        out = bk._strip_button_covered_links(md, {"https://x.com/1.mp4"})
        self.assertEqual(out, "[🎞 播放实况 2](https://x.com/2.mp4)")


class ButtonDedupSendTests(unittest.IsolatedAsyncioTestCase):
    """卡片+按钮路径：正文不再带按钮已覆盖的链接，失败时原卡兜底。"""

    class _Reply:
        def __init__(self, id=""):
            self.id = id

    def _plugin(self):
        return bk.BKToolsPlugin(object(), {"message": {"opening_enable": False}})

    def _rows(self, plugin, text, link):
        with patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            return plugin._official_button_rows(text, link)

    def _full_card(self, text):
        return bk._render_player_card_md(
            text, cover_url="https://x.com/c.jpg"
        )

    async def test_button_card_omits_covered_links(self):
        plugin = self._plugin()
        text = (
            "标题：T\n作者：A\n视频直链：https://x.com/v.mp4\n"
            "原始链接：https://x.com/o"
        )
        rows = self._rows(plugin, text, "https://x.com/o")
        event = _MDEvent("qq_official")
        with patch.object(
            plugin, "_dispatch_send", AsyncMock(return_value="ok")
        ) as send:
            outcome = await plugin._send_official_card(
                event, self._full_card(text), rows, "测试"
            )
        self.assertEqual(outcome, "ok")
        result = send.call_args[0][1]
        self.assertEqual(result.kind, "chain")
        plain = result.content[0].text
        self.assertIn("**T**", plain)
        self.assertNotIn("[▶ 播放视频](https://x.com/v.mp4)", plain)
        self.assertNotIn("[🔗 原始链接](https://x.com/o)", plain)

    async def test_button_failure_falls_back_to_full_card(self):
        plugin = self._plugin()
        text = (
            "标题：T\n作者：A\n视频直链：https://x.com/v.mp4\n"
            "原始链接：https://x.com/o"
        )
        rows = self._rows(plugin, text, "https://x.com/o")
        event = _MDEvent("qq_official")
        with patch.object(
            plugin,
            "_dispatch_send",
            AsyncMock(side_effect=["failed", "ok"]),
        ) as send:
            outcome = await plugin._send_official_card(
                event, self._full_card(text), rows, "测试"
            )
        self.assertEqual(outcome, "ok")
        self.assertEqual(send.call_count, 2)
        fallback = send.call_args_list[1][0][1]
        self.assertEqual(fallback.kind, "plain")
        self.assertIn("[▶ 播放视频](https://x.com/v.mp4)", fallback.text)
        self.assertIn("[🔗 原始链接](https://x.com/o)", fallback.text)
        self.assertGreater(plugin._button_block_until, 0)

    async def test_official_card_has_reply_quote(self):
        plugin = self._plugin()
        text = (
            "标题：T\n作者：A\n视频直链：https://x.com/v.mp4\n"
            "原始链接：https://x.com/o"
        )
        rows = self._rows(plugin, text, "https://x.com/o")
        event = _MDEvent("qq_official")
        event.message_obj = types.SimpleNamespace(message_id="ROBOT1.0_test")
        with patch.object(bk, "_REPLY_READY", True), \
                patch.object(bk, "_ReplyComponent", self._Reply), \
                patch.object(
                    plugin, "_dispatch_send", AsyncMock(return_value="ok")
                ) as send:
            await plugin._send_official_card(
                event, self._full_card(text), rows, "测试"
            )
        result = send.call_args[0][1]
        self.assertIsInstance(result.content[0], self._Reply)
        self.assertEqual(result.content[0].id, "ROBOT1.0_test")
        self.assertIn("**T**", result.content[1].text)

    def test_text_result_quote_rules(self):
        plugin = self._plugin()
        event = _MDEvent("qq_official")
        event.message_obj = types.SimpleNamespace(message_id="ROBOT1.0_test")
        with patch.object(bk, "_REPLY_READY", True), \
                patch.object(bk, "_ReplyComponent", self._Reply):
            res = plugin._text_result(event, "hello", markdown=True)
            raw = plugin._text_result(event, "{}", markdown=False)
        self.assertEqual(res.kind, "chain")
        self.assertIsInstance(res.content[0], self._Reply)
        self.assertIn("hello", res.content[1].text)
        # JSON 原文分片（markdown=False）不加引用，避免每段都带一条
        self.assertEqual(raw.kind, "plain")


class MusicV2FormatTests(unittest.TestCase):
    """音乐解析统一 JSON 2.0 适配：新字段默认优先、1.0 字段兜底、卡片新行。"""

    V2 = {
        "type": "music",
        "platform": "qishui",
        "id": "7387697402612500481",
        "name": "示例歌曲",
        "singer": "示例歌手",
        "artists": [{"id": "64229713379884", "name": "示例歌手2", "avatar": "https://p3.example.com/a.jpeg"}],
        "album": "示例专辑",
        "cover": "https://p3.example.com/cover.jpeg",
        "duration_ms": 252794,
        "full_duration_ms": 252794,
        "preview": False,
        "lyric": "[00:00.240]示例第一行\n[00:04.000]示例第二行",
        "url": "https://v11-luna.douyinvod.com/xxx",
        "level": "highest",
        "label": "极高音质",
        "quality_type": 3,
        "br": 257694,
        "size": 1930486,
        "size_label": "1.84MB",
        "format": "m4a",
        "codec": "aac",
        "qualities": [
            {"label": "极高音质", "level": "highest", "quality_type": 3,
             "url": "https://x/h.m4a", "size_label": "1.84MB"},
            {"label": "无损音质", "level": "lossless", "quality_type": 4,
             "url": "", "locked": True},
        ],
    }

    def _fields(self, data, **kw):
        return bk._extract_music_fields(data, {"data": data}, **kw)

    def test_v2_fields_extracted_with_new_defaults(self):
        """2.0 新默认路径（name/singer/album/label）直接命中。"""
        f = self._fields(self.V2)
        self.assertEqual(f["title"], "示例歌曲")
        self.assertEqual(f["author"], "示例歌手")
        self.assertEqual(f["album"], "示例专辑")
        self.assertEqual(f["cover"], "https://p3.example.com/cover.jpeg")
        self.assertEqual(f["level"], "极高音质")  # label 原样展示（已是中文）
        self.assertEqual(f["bitrate"], "258kbps")  # 2.0 br（bit/s）
        self.assertEqual(f["size"], "1.84MB")
        self.assertEqual(f["duration"], "04:12")  # full_duration_ms 毫秒换算
        self.assertEqual(f["preview"], "")
        self.assertEqual(f["mtype"], "music")

    def test_v1_fields_fall_back_from_new_defaults(self):
        """回归：1.0 字段（albumname/artistsname/ar_name/al_name/pic）仍可兜底。"""
        v1 = {
            "albumname": "来自天堂的魔鬼",
            "artistsname": "Zxxy",
            "ar_name": "Zxxy",
            "al_name": "同名专辑",
            "pic": "https://p3.douyinpic.com/x.jpeg",
            "url": "https://x/a.m4a",
        }
        # 模拟已升级为新默认路径的配置（旧后端字段全部 miss）
        f = self._fields(v1, title_p="name", author_p="singer", album_p="album",
                         level_p="label")
        self.assertEqual(f["title"], "来自天堂的魔鬼")
        self.assertEqual(f["author"], "Zxxy")
        self.assertEqual(f["album"], "同名专辑")
        self.assertEqual(f["cover"], "https://p3.douyinpic.com/x.jpeg")

    def test_v2_card_lines(self):
        card = bk._format_music_card("qishui", self._fields(self.V2))
        self.assertNotIn("类型：", card)  # music 类型不显示类型行
        self.assertIn("时长：04:12", card)
        self.assertNotIn("试听片段", card)
        self.assertIn("音质：M4A · 极高音质 · 258kbps", card)
        self.assertIn("音质档：极高音质 1.84MB / 无损音质（无权限）", card)
        self.assertIn("歌词预览：\n示例第一行\n示例第二行", card)

    def test_v2_preview_flag(self):
        data = dict(self.V2, preview=True, duration_ms=30000)
        card = bk._format_music_card("qishui", self._fields(data))
        self.assertIn("时长：04:12（试听片段）", card)

    def test_v2_mv_type_line(self):
        data = dict(self.V2, type="mv")
        card = bk._format_music_card("qishui", self._fields(data))
        self.assertIn("类型：MV", card)

    def test_quality_type_label_fallback(self):
        """label/level 均缺失时按 quality_type 统一编号映射中文标签。"""
        data = {
            "name": "歌", "quality_type": 4,
            "url": "https://x/a.flac",
            "qualities": [],
        }
        f = self._fields(data)
        self.assertEqual(f["level"], "无损音质")

    def test_qualities_summary_capped(self):
        qs = [
            {"label": f"档位{i}", "quality_type": i, "url": f"https://x/{i}"}
            for i in range(7)
        ]
        text = bk._summarize_music_qualities(qs)
        self.assertTrue(text.endswith("等共7档"))
        self.assertEqual(text.count(" / "), 4)  # 最多 5 项


class PlayerCardRenderTests(unittest.TestCase):
    """QQ 官方机器人播放器卡片 Markdown 渲染（v1.7.8）。"""

    def test_video_card_header_image_quote(self):
        text = (
            "标题：测试视频\n类型：视频\n作者：BugPk\n时长：01:20\n"
            "大小：1.74MB\n画质：original\n视频直链：https://x.com/v.mp4\n"
            "原始链接：https://v.douyin.com/abc/"
        )
        out = bk._render_player_card_md(
            text, cover_url="https://x.com/cover.jpg", buttons_enabled=True,
        )
        self.assertTrue(out.startswith("**测试视频**"))
        self.assertIn("![cover #560px #315px](https://x.com/cover.jpg)", out)
        self.assertIn("> 时长 01:20 · 大小 1.74MB · 画质 original", out)
        # App 分享卡：作者进块引用元信息行（不加大标题、不加粗标签）
        self.assertIn("> 作者 BugPk", out)
        # 链接始终以 Markdown 链接形式保留（keyboard 权限不可靠）；
        # 结尾不再补 ***（末尾分割线会被客户端显示成字面星号）
        self.assertIn("[▶ 播放视频](https://x.com/v.mp4)", out)
        self.assertIn("[🔗 原始链接](https://v.douyin.com/abc/)", out)
        self.assertNotIn("***", out)

    def test_music_card_square_image_keep_urls_without_buttons(self):
        text = (
            "平台：网易云\n曲名：歌\n艺人：A\n时长：04:12（试听片段）\n"
            "音频：https://m.example.com/a.mp3"
        )
        out = bk._render_player_card_md(text, cover_url="https://x.com/c.jpg")
        self.assertIn("## 🎵 歌", out)
        self.assertIn("![cover #300px #300px](https://x.com/c.jpg)", out)
        self.assertIn("**艺人**：A", out)
        # 无按钮权限时链接行转成 Markdown 链接，单击同样可跳转播放
        self.assertIn("[▶ 播放音乐](https://m.example.com/a.mp3)", out)

    def test_cover_size_keeps_aspect_ratio(self):
        """竖版封面按等比缩放，避免被 560x315 拉伸变形。"""
        text = "标题：竖屏\n封面：https://x.com/p.jpg"
        out = bk._render_player_card_md(
            text, cover_url="https://x.com/p.jpg", cover_size=(315, 560)
        )
        self.assertIn("![cover #315px #560px](https://x.com/p.jpg)", out)

    def test_image_public_url_reads_file_field(self):
        """AstrBot 的 Image.fromURL 只写 file，url 为空；预扫描必须兼容。"""
        class _Img:
            url = ""
            file = "https://cdn.example.com/cover.jpg"
            path = ""

        self.assertEqual(
            bk._image_public_url(_Img()), "https://cdn.example.com/cover.jpg"
        )

        class _Local:
            url = ""
            file = "file:///tmp/a.jpg"
            path = "/tmp/a.jpg"

        self.assertEqual(bk._image_public_url(_Local()), "")

    def test_fit_cover_size_portrait_and_landscape(self):
        self.assertEqual(bk._fit_cover_size(1080, 1920, 560, 560), (315, 560))
        self.assertEqual(bk._fit_cover_size(1280, 720, 560, 560), (560, 315))
        self.assertEqual(bk._fit_cover_size(0, 0, 560, 315), (560, 315))

    def test_no_fields_falls_back_to_markdownize(self):
        text = "自由文本没有字段行"
        self.assertEqual(
            bk._render_player_card_md(text), bk._markdownize_card_text(text)
        )

    def test_long_title_truncated(self):
        text = "标题：" + "长" * 40
        out = bk._render_player_card_md(text)
        header = out.splitlines()[0]
        self.assertTrue(header.startswith("**"))
        self.assertTrue(header.endswith("…**"))
        # 头部截断到 32 字（加 emoji 前缀后整行不超过 40 字符）
        self.assertLessEqual(len(header), 40)


class PlayerCardSendTests(unittest.IsolatedAsyncioTestCase):
    """播放器卡片发送：封面内嵌跳过重复图片、卡片失败兜底纯文本。"""

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(
            object(),
            {"message": cfg, "video_threshold": {"threshold_enabled": False}},
        )

    async def test_embedded_cover_image_not_resent(self):
        """封面已内嵌卡片时，不再单独发送同 URL 的 Image 组件。"""
        plugin = self._plugin()

        class _Plain:
            """独立 Plain 类（桩的 Plain/Image 同类，无法区分组件类型）。"""

            def __init__(self, text=""):
                self.text = text

        card = _Plain("标题：测试视频")
        img = bk.Image("https://x.com/1.jpg")
        # 复现 AstrBot 的 Image.fromURL：只填 file，url 为空串（v1.7.14 修复的根因）
        img.url = ""
        img.file = "https://x.com/1.jpg"
        nodes = [
            bk.Node(name="B", uin=10000, content=[card]),
            bk.Node(name="B", uin=10000, content=[img]),
        ]
        event = _MDEvent("qq_official")
        with patch.object(bk, "Plain", _Plain):
            sent_any = await plugin._send_forward_as_plain(
                event, nodes, ("t", 0), "测试降级"
            )
        self.assertTrue(sent_any)
        # 仅播放器卡片一条消息；Image 未重复发送
        self.assertEqual(len(event.sent), 1)
        self.assertIn("![cover #560px #315px](https://x.com/1.jpg)", event.sent[0].text)

    async def test_card_only_skips_video_body(self):
        """默认只发卡片：视频本体不再单独发一条。"""
        plugin = self._plugin()  # 未显式配置 → official_card_only 默认 True

        class _Plain:
            def __init__(self, text=""):
                self.text = text

        class _Video:
            def __init__(self, file=""):
                self.file = file

        card = _Plain("标题：测试视频\n视频直链：https://x.com/v.mp4")
        vid = _Video("https://x.com/v.mp4")
        nodes = [
            bk.Node(name="B", uin=10000, content=[card]),
            bk.Node(name="B", uin=10000, content=[vid]),
        ]
        event = _MDEvent("qq_official")
        with patch.object(bk, "Plain", _Plain), patch.object(bk, "Video", _Video):
            sent_any = await plugin._send_forward_as_plain(
                event, nodes, ("t", 0), "测试降级"
            )
        self.assertTrue(sent_any)
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0].markdown, True)
        self.assertIn("[▶ 播放视频](https://x.com/v.mp4)", event.sent[0].text)

    async def test_card_only_disabled_sends_video(self):
        """official_card_only=false 时恢复「卡片 + 视频」两条。"""
        plugin = self._plugin({"official_card_only": False})

        class _Plain:
            def __init__(self, text=""):
                self.text = text

        class _Video:
            def __init__(self, file=""):
                self.file = file

        card = _Plain("标题：测试视频\n视频直链：https://x.com/v.mp4")
        vid = _Video("https://x.com/v.mp4")
        nodes = [
            bk.Node(name="B", uin=10000, content=[card]),
            bk.Node(name="B", uin=10000, content=[vid]),
        ]
        event = _MDEvent("qq_official")
        with patch.object(bk, "Plain", _Plain), patch.object(bk, "Video", _Video):
            await plugin._send_forward_as_plain(event, nodes, ("t", 0), "测试降级")
        self.assertEqual(len(event.sent), 2)

    async def test_card_only_keeps_video_when_card_failed(self):
        """卡片没发出去时仍要发视频，避免用户什么都拿不到。"""
        plugin = self._plugin()

        class _Plain:
            def __init__(self, text=""):
                self.text = text

        class _Video:
            def __init__(self, file=""):
                self.file = file

        card = _Plain("标题：测试视频")
        vid = _Video("https://x.com/v.mp4")
        nodes = [
            bk.Node(name="B", uin=10000, content=[card]),
            bk.Node(name="B", uin=10000, content=[vid]),
        ]
        event = _MDEvent("qq_official")
        original_send = event.send

        async def send(result):
            if result.markdown is True:  # Markdown 卡片发送失败
                raise RuntimeError("media transfer failed")
            await original_send(result)

        event.send = send
        with patch.object(bk, "Plain", _Plain), patch.object(bk, "Video", _Video):
            await plugin._send_forward_as_plain(event, nodes, ("t", 0), "测试降级")
        # 纯文本兜底 1 条 + 视频 1 条
        self.assertEqual(len(event.sent), 2)
        self.assertIsInstance(event.sent[1].content[0], _Video)

    async def test_card_failure_falls_back_to_plain_text(self):
        """播放器卡片发送失败（如图片转存失败）时兜底纯文本重发。"""
        plugin = self._plugin()
        card = bk.Plain()
        card.text = "标题：测试视频"
        nodes = [bk.Node(name="B", uin=10000, content=[card])]
        event = _MDEvent("qq_official")

        async def send(result):
            if result.markdown is True:  # Markdown 卡片模拟发送失败
                raise RuntimeError("media transfer failed")
            event.sent.append(result)

        event.send = send
        sent_any = await plugin._send_forward_as_plain(
            event, nodes, ("t", 0), "测试降级"
        )
        self.assertTrue(sent_any)
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0].markdown, None)  # 纯文本兜底
        self.assertIn("标题：测试视频", event.sent[0].text)


class MusicSingleCardTests(unittest.IsolatedAsyncioTestCase):
    """音乐解析：官方机器人收敛为「单张播放器卡片」。"""

    TEXT = (
        "平台：网易云\n曲名：测试歌曲\n艺人：测试歌手\n时长：04:12\n"
        "大小：3.2MB\n音频：https://x.com/a.mp3\n歌词链接：https://x.com/l.lrc"
    )
    COVER = "https://x.com/c.jpg"
    AUDIO = "https://x.com/a.mp3"

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(object(), {"message": cfg})

    async def _run(self, plugin, event, *, msg_cfg, dispatch_ok=True):
        """驱动 _send_music_result，替掉网络与真实发送。"""
        cards = []
        voice_calls = []

        async def fake_dispatch(ev, result, label, *, retry_same_payload):
            cards.append((label, result))
            return "ok" if dispatch_ok else "failed"

        async def fake_voice(ev, audio, cfg):
            voice_calls.append(audio)
            return True

        async def no_cover_size(url, w, h):
            return None

        with patch.object(plugin, "_dispatch_send", fake_dispatch), patch.object(
            plugin, "_send_voice_preview", fake_voice
        ), patch.object(plugin, "_cover_markdown_size", no_cover_size):
            await plugin._send_music_result(
                event,
                self.TEXT,
                cover=self.COVER,
                audio=self.AUDIO,
                msg_cfg=msg_cfg,
            )
        return cards, voice_calls

    async def test_single_card_skips_voice_and_separate_cover(self):
        plugin = self._plugin()
        event = _MDEvent("qq_official")
        cards, voice_calls = await self._run(
            plugin, event, msg_cfg={"send_voice_message": True}
        )
        # 只有一张卡片；语音本体与封面都不再单独发
        self.assertEqual([label for label, _ in cards], ["音乐卡片"])
        self.assertEqual(voice_calls, [])
        self.assertEqual(event.sent, [])
        card = cards[0][1].text
        self.assertIn("![cover #300px #300px](https://x.com/c.jpg)", card)
        self.assertIn("[▶ 播放音乐](https://x.com/a.mp3)", card)
        self.assertIn("[📄 歌词](https://x.com/l.lrc)", card)
        self.assertNotIn("***", card.replace(bk._FP_TOKEN, ""))

    async def test_card_only_disabled_sends_voice_first(self):
        plugin = self._plugin({"official_card_only": False})
        event = _MDEvent("qq_official")
        cards, voice_calls = await self._run(
            plugin, event, msg_cfg={"send_voice_message": True}
        )
        self.assertEqual(len(cards), 1)
        self.assertEqual(voice_calls, [self.AUDIO])
        self.assertEqual(event.sent, [])  # 封面已内嵌，不重复

    async def test_card_failure_keeps_text_cover_and_voice(self):
        plugin = self._plugin()
        event = _MDEvent("qq_official")
        cards, voice_calls = await self._run(
            plugin, event, msg_cfg={"send_voice_message": True}, dispatch_ok=False
        )
        self.assertEqual(len(cards), 1)
        # 卡片失败 → 纯文本兜底 + 封面 + 语音（至少能听、能看到封面）
        self.assertEqual(len(event.sent), 2)
        self.assertIn("曲名：测试歌曲", event.sent[0].text)
        self.assertEqual(voice_calls, [self.AUDIO])

    async def test_non_official_platform_keeps_text_and_cover(self):
        plugin = self._plugin({"official_card_only": True})
        event = _MDEvent("aiocqhttp")
        cards, voice_calls = await self._run(
            plugin, event, msg_cfg={"send_voice_message": False}
        )
        self.assertEqual(cards, [])  # 不走卡片
        self.assertEqual(len(event.sent), 2)
        self.assertIn("曲名：测试歌曲", event.sent[0].text)
        self.assertFalse(event.sent[0].markdown)


class MarkdownApiProbeTests(unittest.TestCase):
    """AstrBot 老版本无 use_markdown 时应自动关闭 Markdown 排版。"""

    def _plugin(self):
        return bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False},
                "video_threshold": {"threshold_enabled": False},
            },
        )

    def test_missing_use_markdown_disables_card(self):
        class _Bare(_EventOnPlatform):
            def plain_result(self, text):
                return ("plain", text)

        plugin = self._plugin()
        event = _Bare("qq_official")
        self.assertFalse(plugin._markdown_api_available(event))
        self.assertFalse(plugin._official_markdown_enabled(event))

    def test_supported_api_enables_card(self):
        plugin = self._plugin()
        event = _EventOnPlatform("qq_official")
        self.assertTrue(plugin._markdown_api_available(event))
        self.assertTrue(plugin._official_markdown_enabled(event))

    def test_non_official_platform_never_markdown(self):
        plugin = self._plugin()
        self.assertFalse(
            plugin._official_markdown_enabled(_EventOnPlatform("aiocqhttp"))
        )


class PlayerCardLayoutTests(unittest.TestCase):
    """播放器卡片版式：标题不重复、元信息排在正文之后。"""

    def test_title_not_duplicated_in_body(self):
        out = bk._render_player_card_md("标题：测试视频\n作者：小明")
        self.assertTrue(out.startswith("**测试视频**"))
        self.assertNotIn("**标题**", out)

    def test_music_title_not_duplicated(self):
        out = bk._render_player_card_md("曲名：晴天\n艺人：周杰伦\n音频：https://x.com/a.mp3")
        self.assertTrue(out.startswith("## 🎵 晴天"))
        self.assertNotIn("**曲名**", out)

    def test_meta_quote_after_author(self):
        out = bk._render_player_card_md("标题：T\n作者：A\n时长：01:00")
        self.assertLess(out.index("> 作者 A"), out.index("> 时长"))

    def test_video_meta_block_author_time_and_stats(self):
        text = (
            "标题：T\n作者：A\n发布时间：2026-12-01 20:31\n时长：01:20\n"
            "大小：1.74MB\n画质：original\n点赞：2.3万\n评论：1200\n"
            "收藏：8000\n分享：300"
        )
        out = bk._render_player_card_md(text)
        self.assertIn("> 作者 A", out)
        self.assertIn("> 发布时间 2026-12-01 20:31", out)
        self.assertIn("> 时长 01:20 · 大小 1.74MB · 画质 original", out)
        self.assertIn("> 点赞 2.3万 · 评论 1200 · 收藏 8000 · 分享 300", out)

    def test_avatar_not_rendered_in_app_card(self):
        """App 分享卡不再放块级头像，作者行保持一行；头像也不会变成链接。"""
        out = bk._render_player_card_md(
            "标题：T\n作者：A\n头像：https://x.com/av.jpg"
        )
        self.assertNotIn("![avatar", out)
        self.assertTrue(out.endswith("> 作者 A"))
        self.assertNotIn("🔗 头像", out)

    def test_buttons_do_not_remove_url_lines(self):
        """keyboard 权限不可靠：链接始终留在正文，按钮失败也不会丢链接。"""
        text = "标题：T\n视频直链：https://x.com/v.mp4"
        without = bk._render_player_card_md(text, buttons_enabled=False)
        with_btn = bk._render_player_card_md(text, buttons_enabled=True)
        self.assertIn("[▶ 播放视频](https://x.com/v.mp4)", without)
        self.assertIn("[▶ 播放视频](https://x.com/v.mp4)", with_btn)


class ManagementPermissionTests(unittest.IsolatedAsyncioTestCase):
    """管理权限：ID 归一化、AstrBot 全局管理员兜底、openid 白名单。"""

    def _plugin(self, security=None):
        return bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False},
                "security": {"management_permission": "admin_only", **(security or {})},
                "video_threshold": {"threshold_enabled": False},
            },
        )

    def test_normalize_admin_ids(self):
        norm = bk.BKToolsPlugin._normalize_admin_ids
        self.assertEqual(norm("1, 2，3\n4"), {"1", "2", "3", "4"})
        self.assertEqual(norm([1, "2", ""]), {"1", "2"})
        self.assertEqual(norm(None), set())
        self.assertEqual(norm(""), set())

    async def test_global_admin_allowed(self):
        class _AdminEvent(_EventOnPlatform):
            def is_admin(self):
                return True

        plugin = self._plugin()
        self.assertTrue(await plugin._is_management_allowed(_AdminEvent("qq_official")))

    async def test_allowlist_only_ignores_global_admin(self):
        class _AdminEvent(_EventOnPlatform):
            def is_admin(self):
                return True

        plugin = self._plugin({"management_permission": "allowlist_only"})
        self.assertFalse(await plugin._is_management_allowed(_AdminEvent("qq_official")))

    async def test_openid_in_allowlist(self):
        class _OpenidEvent(_EventOnPlatform):
            def get_sender_id(self):
                return "A1B2C3D4E5"

        plugin = self._plugin(
            {"management_permission": "allowlist_only", "admin_user_ids": ["A1B2C3D4E5"]}
        )
        self.assertTrue(await plugin._is_management_allowed(_OpenidEvent("qq_official")))


class ClaimEventTests(unittest.TestCase):
    """插件消费链接后必须 stop_event，否则消息会继续流向 LLM 再答一遍。"""

    def test_claim_calls_stop_event(self):
        class _Ev:
            stopped = False

            def stop_event(self):
                self.stopped = True

        ev = _Ev()
        bk._claim_event(ev)
        self.assertTrue(ev.stopped)

    def test_claim_without_stop_event_is_silent(self):
        bk._claim_event(object())  # 不抛异常即通过


class _ImgComp:
    """独立桩：stub 里 Image/Plain 共用 _Component，会让 isinstance 误判。"""

    def __init__(self, url=""):
        self.url = url
        self.file = url


class _TxtComp:
    def __init__(self, text=""):
        self.text = text


class _AtComp:
    def __init__(self, qq=None):
        self.qq = qq


class _OtherComp:
    def __init__(self, *args, **kwargs):
        pass


class OfficialAtStripTests(unittest.IsolatedAsyncioTestCase):
    """QQ 官方消息里的 At 标签：无法渲染时必须剥掉，能渲染时保留。"""

    class _Ev:
        def __init__(self, platform, chain, use_md=None):
            self._platform = platform
            self.result = types.SimpleNamespace(
                chain=list(chain), use_markdown_=use_md
            )

        def get_platform_name(self):
            return self._platform

        def get_result(self):
            return self.result

    def setUp(self):
        # stub 里 Image/Plain/Video/Record/File 共用 _Component，isinstance 会互相
        # 误判（At 也会被当成媒体）；统一换成互不相关的独立类，贴近真实 AstrBot。
        for name, cls in (
            ("Image", _ImgComp),
            ("Plain", _TxtComp),
            ("Video", _OtherComp),
            ("Record", _OtherComp),
            ("File", _OtherComp),
            ("At", _AtComp),
        ):
            patcher = patch.object(bk, name, cls)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _plugin(self, strip=True):
        return bk.BKToolsPlugin(object(), {"message": {"official_strip_at": strip}})

    async def test_strip_at_when_media_present(self):
        ev = self._Ev("qq_official", [_ImgComp("u"), _AtComp("123")], use_md=None)
        await self._plugin()._strip_qq_official_at(ev)
        self.assertEqual(len(ev.result.chain), 1)
        self.assertIsInstance(ev.result.chain[0], _ImgComp)

    async def test_strip_at_when_markdown_default(self):
        ev = self._Ev("qq_official", [_TxtComp("hi"), _AtComp("123")], use_md=None)
        await self._plugin()._strip_qq_official_at(ev)
        self.assertEqual(len(ev.result.chain), 1)

    async def test_keep_at_for_plain_text_without_markdown(self):
        ev = self._Ev("qq_official", [_TxtComp("hi"), _AtComp("123")], use_md=False)
        await self._plugin()._strip_qq_official_at(ev)
        self.assertEqual(len(ev.result.chain), 2)

    async def test_other_platform_untouched(self):
        ev = self._Ev("aiocqhttp", [_TxtComp("hi"), _AtComp("123")], use_md=None)
        await self._plugin()._strip_qq_official_at(ev)
        self.assertEqual(len(ev.result.chain), 2)

    async def test_config_disabled_keeps_at(self):
        ev = self._Ev("qq_official", [_TxtComp("hi"), _AtComp("123")], use_md=None)
        await self._plugin(strip=False)._strip_qq_official_at(ev)
        self.assertEqual(len(ev.result.chain), 2)

    async def test_only_at_is_not_stripped_to_empty(self):
        ev = self._Ev("qq_official", [_AtComp("123")], use_md=None)
        await self._plugin()._strip_qq_official_at(ev)
        self.assertEqual(len(ev.result.chain), 1)


class GalleryCardRenderTests(unittest.TestCase):
    """v1.7.22 图集/实况：多图内嵌版式、比例自适应与字符预算。"""

    def test_gallery_images_inlined_lead_plus_thumbs(self):
        text = (
            "标题：九宫格\n类型：图集\n图集：共 3 张\n"
            "原始链接：https://v.douyin.com/x/"
        )
        urls = [f"https://x.com/{i}.jpg" for i in (1, 2, 3)]
        out = bk._render_player_card_md(
            text,
            cover_url=urls[0],
            gallery_images=urls,
            gallery_sizes=[(1080, 1440), (1440, 1080), (800, 800)],
        )
        # 图集卡片头部用图集 emoji，首图按真实比例放大且不再重复渲染封面板块
        self.assertTrue(out.startswith("## 🖼 九宫格"))
        self.assertEqual(out.count(urls[0]), 1)
        self.assertNotIn("![cover", out)
        self.assertIn("![图集 1 #390px #520px](https://x.com/1.jpg)", out)
        self.assertIn("![图集 2 #250px #187px](https://x.com/2.jpg)", out)
        self.assertIn("![图集 3 #250px #250px](https://x.com/3.jpg)", out)

    def test_gallery_thumbs_two_per_row(self):
        text = "标题：横图\n图集：共 3 张"
        urls = [f"https://x.com/{i}.jpg" for i in (1, 2, 3)]
        out = bk._render_player_card_md(
            text, gallery_images=urls, gallery_sizes=[(800, 600)] * 3
        )
        # 第 2、3 张排在同一行（Markdown 无网格语法，用空格并排）
        row = next(line for line in out.splitlines() if "图集 2" in line)
        self.assertIn("图集 3", row)

    def test_gallery_ignores_non_http_and_duplicates(self):
        text = "标题：图集\n图集：共 2 张"
        out = bk._render_player_card_md(
            text,
            cover_url="https://x.com/cover.jpg",
            gallery_images=[
                "file:///tmp/a.jpg",
                "https://x.com/a.jpg",
                "https://x.com/a.jpg",
            ],
        )
        # 非公网 URL 不参与内嵌；重复 URL 只出现一次
        self.assertNotIn("file:///tmp/a.jpg", out)
        self.assertEqual(out.count("https://x.com/a.jpg"), 1)
        # 封面不在图集里 → 并入图集做首图，不丢封面
        self.assertIn("![图集 1 #520px #390px](https://x.com/cover.jpg)", out)

    def test_gallery_budget_keeps_first_and_drops_overflow(self):
        urls = [f"https://x.com/{'a' * 100}-{i}.jpg" for i in range(3)]
        kept = bk._gallery_budget_urls(urls, base_bytes=3700)
        # 首图必须保留（否则卡片完全没有图），超预算的后续图片不进卡片
        self.assertEqual(kept, [urls[0]])

    def test_gallery_budget_allows_short_urls(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(9)]
        self.assertEqual(bk._gallery_budget_urls(urls, base_bytes=200), urls)

    def test_video_card_unchanged_without_gallery(self):
        text = "标题：视频\n视频直链：https://x.com/v.mp4"
        out = bk._render_player_card_md(text, cover_url="https://x.com/c.jpg")
        self.assertTrue(out.startswith("**视频**"))
        self.assertIn("![cover #560px #315px](https://x.com/c.jpg)", out)


class LiveLinkLineTests(unittest.TestCase):
    """实况链接行：只在卡片档位输出，交给卡片渲染成可点链接/按钮。"""

    def _text(self, **kwargs):
        plugin = bk.BKToolsPlugin(object(), {})
        data = sample_data(
            images=[],
            live_photo=[
                {"image": "https://x.com/l1.jpg", "video": "https://x.com/l1.mp4"},
                {"image": "https://x.com/l2.jpg", "video": "https://x.com/l2.mp4"},
            ],
        )
        j = {"code": 200, "msg": "解析成功", "data": data}
        return plugin._format_short_video_text({}, data, j, include_video_line=False, **kwargs)

    def test_live_lines_in_card_mode(self):
        text = self._text(include_live_line=True)
        self.assertIn("实况链接：https://x.com/l1.mp4", text)
        self.assertIn("实况链接2：https://x.com/l2.mp4", text)

    def test_live_lines_absent_without_card(self):
        self.assertNotIn("实况链接", self._text())

    def test_live_link_count_capped(self):
        """多实况：直链行上限 = 4 行 × 5 个实况按钮（第一行留给原链接/原声）。"""
        plugin = bk.BKToolsPlugin(object(), {})
        data = sample_data(
            images=[],
            live_photo=[
                {"image": f"https://x.com/{i}.jpg", "video": f"https://x.com/{i}.mp4"}
                for i in range(30)
            ],
        )
        j = {"code": 200, "data": data}
        text = plugin._format_short_video_text(
            {}, data, j, include_video_line=False, include_live_line=True
        )
        self.assertIn("实况链接20：", text)
        self.assertNotIn("实况链接21：", text)
        # 5 个实况全部列出（旧版到第 3 个就截断，多实况只剩少数按钮）
        self.assertIn("实况链接5：", text)

    def test_live_button_labels(self):
        self.assertEqual(bk._player_button_label("实况链接"), "🎞 播放实况")
        self.assertEqual(bk._player_button_label("实况链接2"), "🎞 实况2")
        self.assertEqual(bk._player_button_label("视频直链"), "▶ 播放视频")


class GalleryCardSendTests(unittest.IsolatedAsyncioTestCase):
    """图集/实况单卡片发送：内嵌图片不再单独刷屏，未内嵌的仍单独发送。"""

    class _Plain:
        def __init__(self, text=""):
            self.text = text

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(
            object(),
            {
                "message": cfg,
                "video_threshold": {"threshold_enabled": False},
                "send_reliability": {"retry_max": 0},
            },
        )

    def _nodes(self, text, urls):
        nodes = [bk.Node(name="B", uin=10000, content=[self._Plain(text)])]
        for u in urls:
            img = bk.Image(u)
            # 复现 AstrBot 的 Image.fromURL：只填 file，url 为空串
            img.url = ""
            img.file = u
            nodes.append(bk.Node(name="B", uin=10000, content=[img]))
        return nodes

    def _patches(self):
        return (
            patch.object(bk, "Plain", self._Plain),
            patch.object(
                bk.BKToolsPlugin,
                "_cover_markdown_size",
                AsyncMock(return_value=None),
            ),
        )

    async def test_gallery_card_inlines_all_images(self):
        plugin = self._plugin()
        urls = [f"https://x.com/{i}.jpg" for i in (1, 2, 3)]
        text = "标题：图集作品\n类型：图集\n图集：共 3 张"
        event = _MDEvent("qq_official")
        p1, p2 = self._patches()
        with p1, p2:
            sent = await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        self.assertTrue(sent)
        # 只发一条卡片；三张图全部内嵌，不再逐张单独发送
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        for u in urls:
            self.assertIn(u, card)
        # 网格版式：默认 6 列 56px 小图，宽度固定、高度按真实比例；
        # 探测不到尺寸时按 4:3 兜底（56x42）
        self.assertEqual(card.count("!["), 3)
        self.assertIn("![1 #56px #42px](https://x.com/1.jpg)", card)

    async def test_gallery_overflow_images_not_resent_in_single_card_mode(self):
        """单卡模式：装不下的图既不补续页也不再逐张补发。"""
        plugin = self._plugin({"official_gallery_max_images": 2})
        urls = [f"https://x.com/{i}.jpg" for i in range(1, 5)]
        text = "标题：图集作品\n图集：共 4 张"
        event = _MDEvent("qq_official")
        p1, p2 = self._patches()
        with p1, p2:
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        # 只有一条卡片：内嵌 2 张，另外 2 张交给「原始链接」
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        self.assertIn(urls[0], card)
        self.assertIn(urls[1], card)
        self.assertNotIn(urls[2], card)
        self.assertNotIn("（续 ", card)

    async def test_gallery_overflow_images_sent_separately(self):
        plugin = self._plugin(
            {"official_gallery_max_images": 2, "official_gallery_single_card": False}
        )
        urls = [f"https://x.com/{i}.jpg" for i in range(1, 5)]
        text = "标题：图集作品\n图集：共 4 张"
        event = _MDEvent("qq_official")
        p1, p2 = self._patches()
        with p1, p2:
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        # 1 张主卡（内嵌 2 张）+ 1 页续卡（剩余 2 张）：不丢图，也不逐张刷屏
        self.assertEqual(len(event.sent), 2)
        card = event.sent[0].text
        self.assertIn(urls[0], card)
        self.assertIn(urls[1], card)
        self.assertNotIn(urls[2], card)
        cont = event.sent[1].text
        self.assertIn("续 2", cont)
        self.assertIn(urls[2], cont)
        self.assertIn(urls[3], cont)

    async def test_gallery_switch_off_keeps_legacy_sending(self):
        plugin = self._plugin({"official_gallery_in_card": False})
        urls = [f"https://x.com/{i}.jpg" for i in (1, 2, 3)]
        text = "标题：图集作品\n图集：共 3 张"
        event = _MDEvent("qq_official")
        p1, p2 = self._patches()
        with p1, p2:
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        # 旧行为：封面内嵌卡片（跳过首图），其余两张单独发送
        self.assertEqual(len(event.sent), 3)
        card = event.sent[0].text
        self.assertIn(urls[0], card)
        self.assertNotIn(urls[1], card)

    async def test_live_card_inlines_covers_and_live_buttons(self):
        plugin = self._plugin({"official_buttons": True})
        urls = ["https://x.com/l1.jpg", "https://x.com/l2.jpg"]
        text = (
            "标题：实况作品\n类型：实况\n实况：共 2 个\n实况封面：共 2 张\n"
            "实况链接：https://x.com/l1.mp4\n实况链接2：https://x.com/l2.mp4"
        )
        event = _MDEvent("qq_official")
        p1, p2 = self._patches()
        with p1, p2, patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "实况",
                link_url="https://v.douyin.com/live/",
            )
        self.assertEqual(len(event.sent), 1)
        result = event.sent[0]
        rows = [c for c in (result.content or []) if isinstance(c, _StubActionRow)]
        labels = [b.label for r in rows for b in r.buttons]
        self.assertEqual([b.label for b in rows[0].buttons], ["原链接"])
        self.assertIn("实况", labels)
        self.assertIn("实况2", labels)
        # 两张实况封面都内嵌在卡片里；按钮已覆盖两个实况 → 正文不重复链接
        card = result.content[0].text
        self.assertIn(urls[0], card)
        self.assertIn(urls[1], card)
        self.assertNotIn("[🎞 播放实况", card)

    async def test_card_failure_still_sends_every_image(self):
        plugin = self._plugin()
        urls = [f"https://x.com/{i}.jpg" for i in (1, 2, 3)]
        text = "标题：图集作品\n图集：共 3 张"
        event = _MDEvent("qq_official")

        async def send(result):
            if getattr(result, "markdown", None):
                raise RuntimeError("markdown not allowed")
            event.sent.append(result)

        event.send = send
        p1, p2 = self._patches()
        with p1, p2:
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        # 卡片失败 → 纯文本兜底 + 三张图逐张发送（一张都不能丢）
        self.assertEqual(len(event.sent), 4)


class GalleryReplyFlowTests(unittest.IsolatedAsyncioTestCase):
    """端到端：图集/实况作品在官方机器人上只留一条卡片消息。"""

    class _Plain:
        def __init__(self, text=""):
            self.text = text

    class _Node:
        """独立 Node 桩：测试桩里 Node 与 Image 同类，会让 _chain_to_forward_nodes
        把图片误判成已包好的 Node（生产环境两者是不同类）。"""

        def __init__(self, name="", uin=0, content=None):
            self.name = name
            self.uin = uin
            self.content = list(content or [])

    class _Video:
        """独立 Video 桩：同类桩会让「跳过视频本体」的 isinstance 判断失效。"""

        def __init__(self, file=""):
            self.file = file

        @classmethod
        def fromURL(cls, url):
            return cls(url)

    def _plugin(self, message_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        return bk.BKToolsPlugin(
            object(),
            {
                "message": cfg,
                "video_threshold": {"threshold_enabled": False},
                "send_reliability": {"retry_max": 0},
            },
        )

    async def _reply(self, plugin, data):
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _MDEvent("qq_official")
        await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        return event

    @staticmethod
    def _stub_image(url):
        img = bk.Image(url)
        img.url = ""
        img.file = str(url)
        return img

    def _patches(self):
        return (
            patch.object(bk, "Plain", self._Plain),
            patch.object(bk, "Node", self._Node),
            patch.object(bk, "Video", self._Video),
            patch.object(bk, "_make_image_node", self._stub_image),
            patch.object(
                bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
            ),
        )

    async def test_image_work_yields_single_card_with_all_images(self):
        urls = [f"https://x.com/g{i}.jpg" for i in range(1, 4)]
        data = sample_data(
            type="image",
            url=None,
            images=urls,
            live_photo=[],
            music={},
            cover=urls[0],
        )
        plugin = self._plugin()
        p1, p2, p3, p4, p5 = self._patches()
        with p1, p2, p3, p4, p5:
            event = await self._reply(plugin, data)
        # 一条卡片消息，三张图都在正文里，没有额外的图片消息
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        for u in urls:
            self.assertIn(u, card)
        self.assertIn("## 🖼 ", card)
        self.assertIn("[🔗 原始链接](https://v.douyin.com/abc/)", card)

    async def test_live_work_yields_card_with_covers_and_live_link(self):
        pairs = [
            {"image": f"https://x.com/l{i}.jpg", "video": f"https://x.com/l{i}.mp4"}
            for i in (1, 2)
        ]
        data = sample_data(
            type="live",
            url=None,
            images=[],
            live_photo=pairs,
            music={},
            cover=pairs[0]["image"],
        )
        plugin = self._plugin()
        p1, p2, p3, p4, p5 = self._patches()
        with p1, p2, p3, p4, p5:
            event = await self._reply(plugin, data)
        # 实况视频本体不再单独发送；封面 + 自己的播放链接成组出现在卡片里
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        self.assertIn(pairs[0]["image"], card)
        self.assertIn(pairs[1]["image"], card)
        self.assertIn("[🎞 播放实况 1](https://x.com/l1.mp4)", card)
        self.assertIn("[🎞 播放实况 2](https://x.com/l2.mp4)", card)
        # 网格版式：封面全部进同一张网格，播放入口集中在网格下方
        first = card.index(pairs[0]["image"])
        self.assertLess(first, card.index("[🎞 播放实况 1]"))
        self.assertIn(pairs[1]["image"], card.split("[🎞 播放实况 1]")[0])

    async def test_multi_live_card_keeps_all_live_buttons(self):
        """7 个实况：卡片按钮应含原始链接 + 7 个实况（旧版只给 5 个）。"""
        pairs = [
            {"image": f"https://x.com/l{i}.jpg", "video": f"https://x.com/l{i}.mp4"}
            for i in range(1, 8)
        ]
        data = sample_data(
            type="live",
            url=None,
            images=[],
            live_photo=pairs,
            music={},
            cover=pairs[0]["image"],
        )
        plugin = self._plugin()
        p1, p2, p3, p4, p5 = self._patches()
        with p1, p2, p3, p4, p5, \
                patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            event = await self._reply(plugin, data)
        self.assertEqual(len(event.sent), 1)
        result = event.sent[0]
        rows = [c for c in (result.content or []) if isinstance(c, _StubActionRow)]
        self.assertTrue(rows)
        self.assertLessEqual(len(rows), bk._QQ_KEYBOARD_MAX_ROWS)
        labels = [b.label for row in rows for b in row.buttons]
        self.assertEqual(labels[0], "原链接")
        self.assertEqual(
            labels[1:],
            ["实况", "实况2", "实况3", "实况4", "实况5", "实况6", "实况7"],
        )
        # 无原声：第一行只有原链接；实况 7 个按 4+3 均衡排
        self.assertEqual([len(r.buttons) for r in rows], [1, 4, 3])
        # 按钮已覆盖全部实况 → 正文不再重复显示「🎞 播放实况 N」链接行
        card = result.content[0].text
        self.assertNotIn("[🎞 播放实况", card)

    async def test_live_links_kept_in_body_when_buttons_insufficient(self):
        """26 个实况超过按钮上限（20）：正文只保留按钮装不下的实况链接。"""
        pairs = [
            {"image": f"https://x.com/l{i}.jpg", "video": f"https://x.com/l{i}.mp4"}
            for i in range(1, 27)
        ]
        data = sample_data(
            type="live",
            url=None,
            images=[],
            live_photo=pairs,
            music={},
            cover=pairs[0]["image"],
        )
        plugin = self._plugin()
        p1, p2, p3, p4, p5 = self._patches()
        with p1, p2, p3, p4, p5, \
                patch.object(bk, "_BUTTONS_READY", True), \
                patch.object(bk, "Button", _StubButton), \
                patch.object(bk, "ActionRow", _StubActionRow):
            event = await self._reply(plugin, data)
        self.assertEqual(len(event.sent), 1)
        result = event.sent[0]
        rows = [c for c in (result.content or []) if isinstance(c, _StubActionRow)]
        self.assertEqual(sum(len(r.buttons) for r in rows), 21)  # 原链接 + 20 个实况
        card = result.content[0].text
        # 已覆盖的 1..20 在正文里删除，只保留按钮装不下的 21..26
        self.assertNotIn("[🎞 播放实况 1]", card)
        self.assertNotIn("[🎞 播放实况 20]", card)
        self.assertIn("[🎞 播放实况 21](https://x.com/l21.mp4)", card)
        self.assertIn("[🎞 播放实况 26](https://x.com/l26.mp4)", card)


class _AutoEvent(_Event):
    """普通 QQ 适配器（aiocqhttp）群消息事件桩。"""

    def __init__(self, text, platform="aiocqhttp", group_id="488287632"):
        super().__init__()
        self.message_str = text
        self._platform = platform
        self._group_id = group_id
        self._stopped = False

    def get_platform_name(self):
        return self._platform

    def get_group_id(self):
        return self._group_id

    def get_sender_id(self):
        return "2823280574"

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped


class AutoHandlerPriorityTests(unittest.TestCase):
    """自动解析必须抢在内置群聊回复（priority=0）之前注册。"""

    def test_auto_filter_passes_priority(self):
        recorded = {}

        def fake(event_type, **kwargs):
            recorded["type"] = event_type
            recorded.update(kwargs)
            return lambda func: func

        with patch.object(bk.filter, "event_message_type", fake):
            bk._auto_event_filter()
        self.assertEqual(recorded["type"], bk.EventMessageType.ALL)
        self.assertEqual(recorded["priority"], bk._AUTO_HANDLER_PRIORITY)

    def test_priority_is_above_builtin_handler(self):
        # 内置 astrbot.main.on_message 的 priority 是 0
        self.assertGreater(bk._AUTO_HANDLER_PRIORITY, 0)

    def test_falls_back_when_priority_unsupported(self):
        def legacy(event_type):
            return lambda func: func

        with patch.object(bk.filter, "event_message_type", legacy):
            decorator = bk._auto_event_filter()
        self.assertTrue(callable(decorator))


class AutoTriggerDispatchTests(unittest.IsolatedAsyncioTestCase):
    """未 @ 的普通链接也要自动解析，并且不给 LLM 留抢答窗口。"""

    def _plugin(self):
        return bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False, "short_video_text_metadata": True},
                "video_threshold": {"threshold_enabled": False},
                "trigger": {
                    "auto_short_video": True,
                    "auto_douyin_profile": True,
                    "auto_music_link": True,
                    "dedup_shared_store": False,  # 测试之间不共享磁盘缓存
                },
                "send_reliability": {"retry_max": 0},
            },
        )

    async def test_bare_link_is_claimed_and_parsed(self):
        plugin = self._plugin()
        plugin._resolve_url_redirect = AsyncMock(side_effect=lambda u: u)
        plugin._reply_short_video = AsyncMock()
        event = _AutoEvent("https://v.douyin.com/yLYdbVXfcJw/")
        await plugin.on_auto(event)
        # 解析前已占用事件：内置主动回复不会再把同一条消息交给模型
        self.assertTrue(event.is_stopped())
        plugin._reply_short_video.assert_awaited_once()
        self.assertEqual(
            plugin._reply_short_video.await_args.args[1],
            "https://v.douyin.com/yLYdbVXfcJw/",
        )

    async def test_duplicate_link_is_claimed_but_not_parsed_twice(self):
        plugin = self._plugin()
        plugin._resolve_url_redirect = AsyncMock(side_effect=lambda u: u)
        plugin._reply_short_video = AsyncMock()
        await plugin.on_auto(_AutoEvent("https://v.douyin.com/yLYdbVXfcJw/"))
        second = _AutoEvent("https://v.douyin.com/yLYdbVXfcJw/")
        await plugin.on_auto(second)
        self.assertEqual(plugin._reply_short_video.await_count, 1)
        self.assertTrue(second.is_stopped())

    async def test_plain_chat_is_left_untouched(self):
        plugin = self._plugin()
        plugin._reply_short_video = AsyncMock()
        event = _AutoEvent("今天天气不错")
        await plugin.on_auto(event)
        self.assertFalse(event.is_stopped())
        plugin._reply_short_video.assert_not_awaited()

    async def test_command_text_is_skipped(self):
        plugin = self._plugin()
        plugin._reply_short_video = AsyncMock()
        event = _AutoEvent("bk视频 https://v.douyin.com/yLYdbVXfcJw/")
        await plugin.on_auto(event)
        self.assertFalse(event.is_stopped())
        plugin._reply_short_video.assert_not_awaited()


class ParseAnyCommandTests(unittest.IsolatedAsyncioTestCase):
    """/bk解析：按链接类型自动分派，避免用户猜子命令。"""

    def _plugin(self):
        return bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False, "short_video_text_metadata": True},
                "video_threshold": {"threshold_enabled": False},
                "send_reliability": {"retry_max": 0},
            },
        )

    async def test_routes_video_link(self):
        plugin = self._plugin()
        plugin._resolve_url_redirect = AsyncMock(side_effect=lambda u: u)
        plugin._reply_short_video = AsyncMock()
        await plugin.cmd_parse_any(_AutoEvent("/bk解析 https://v.douyin.com/abc/"))
        plugin._reply_short_video.assert_awaited_once()

    async def test_routes_music_link(self):
        plugin = self._plugin()
        plugin._resolve_url_redirect = AsyncMock(side_effect=lambda u: u)
        plugin._music_link_parse = AsyncMock()
        await plugin.cmd_parse_any(
            _AutoEvent("/bk解析 https://music.163.com/song?id=123")
        )
        plugin._music_link_parse.assert_awaited_once()

    async def test_unknown_link_gets_hint(self):
        plugin = self._plugin()
        plugin._resolve_url_redirect = AsyncMock(side_effect=lambda u: u)
        event = _AutoEvent("/bk解析 https://example.com/x")
        await plugin.cmd_parse_any(event)
        self.assertTrue(event.sent)
        self.assertIn("没有识别到受支持的链接", str(event.sent[0]))


class _OneBotEvent(_MDEvent):
    """带 OneBot bot 桩的事件：记录 call_action，模拟 NapCat 协议端。"""

    def __init__(
        self,
        platform="aiocqhttp",
        group_id="2823280574",
        user_id="488287632",
        fail=None,
    ):
        super().__init__(platform)
        self.group_id = group_id
        self.user_id = user_id
        self.calls = []
        self.fail = fail
        self.bot = self

    def get_group_id(self):
        return self.group_id

    def get_sender_id(self):
        return self.user_id

    async def call_action(self, action, **params):
        self.calls.append((action, params))
        if self.fail:
            raise self.fail
        return {"status": "ok", "retcode": 0}


class CrossContainerFileTests(unittest.IsolatedAsyncioTestCase):
    """AstrBot 与 NapCat 分容器：JSON 文件必须走 base64，不能依赖 /tmp 路径。"""

    def _plugin(self, batch_cfg=None, limits=None):
        return bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False},
                "video_threshold": {"threshold_enabled": False},
                "batch_output": {"direct_json_enabled": True, **(batch_cfg or {})},
                "runtime_limits": limits or {},
            },
        )

    async def test_group_upload_uses_base64(self):
        plugin = self._plugin()
        event = _OneBotEvent()
        blob = '{"data":{"k":"中文"}}'.encode()
        ok = await plugin._upload_file_via_onebot(
            event, "/tmp/bktools_batch/x.json", "x.json", blob, "测试"
        )
        self.assertTrue(ok)
        action, params = event.calls[0]
        self.assertEqual(action, "upload_group_file")
        self.assertEqual(params["group_id"], 2823280574)
        self.assertEqual(params["name"], "x.json")
        self.assertTrue(params["file"].startswith("base64://"))
        self.assertEqual(base64.b64decode(params["file"][9:]), blob)

    async def test_private_upload_uses_user_id(self):
        plugin = self._plugin()
        event = _OneBotEvent(group_id="")
        ok = await plugin._upload_file_via_onebot(
            event, "/tmp/x.json", "x.json", b"{}", "测试"
        )
        self.assertTrue(ok)
        action, params = event.calls[0]
        self.assertEqual(action, "upload_private_file")
        self.assertEqual(params["user_id"], 488287632)

    async def test_path_transport_keeps_local_path(self):
        plugin = self._plugin()
        event = _OneBotEvent()
        ok = await plugin._upload_file_via_onebot(
            event, "/tmp/x.json", "x.json", b"{}", "测试", transport="path"
        )
        self.assertTrue(ok)
        self.assertEqual(event.calls[0][1]["file"], "/tmp/x.json")

    async def test_oversize_falls_back_to_path_in_auto(self):
        plugin = self._plugin(limits={"file_base64_max_mb": 1})
        event = _OneBotEvent()
        blob = b"x" * (2 * 1024 * 1024)
        ok = await plugin._upload_file_via_onebot(
            event, "/tmp/big.json", "big.json", blob, "测试"
        )
        self.assertTrue(ok)
        self.assertEqual(event.calls[0][1]["file"], "/tmp/big.json")

    async def test_oversize_fails_fast_in_base64_mode(self):
        plugin = self._plugin(limits={"file_base64_max_mb": 1})
        event = _OneBotEvent()
        ok = await plugin._upload_file_via_onebot(
            event,
            "/tmp/big.json",
            "big.json",
            b"x" * (2 * 1024 * 1024),
            "测试",
            transport="base64",
        )
        self.assertFalse(ok)
        self.assertEqual(event.calls, [])

    async def test_upload_failure_returns_false(self):
        plugin = self._plugin()
        event = _OneBotEvent(fail=RuntimeError("upload_group_file not supported"))
        ok = await plugin._upload_file_via_onebot(
            event, "/tmp/x.json", "x.json", b"{}", "测试"
        )
        self.assertFalse(ok)

    async def test_no_onebot_bot_returns_false(self):
        plugin = self._plugin()
        event = _MDEvent("aiocqhttp")  # 没有 bot / call_action
        ok = await plugin._upload_file_via_onebot(
            event, "/tmp/x.json", "x.json", b"{}", "测试"
        )
        self.assertFalse(ok)

    async def test_batch_file_uses_onebot_and_skips_forward(self):
        """选了 file 就必须发文件：OneBot 上传成功后不再发打包消息。"""
        plugin = self._plugin()
        event = _OneBotEvent()
        payload = {"code": 200, "data": {"items": list(range(50))}}
        ok = await plugin._send_batch_as_file(
            event, payload, "标题：测试", ("tok", 0), "批量测试"
        )
        self.assertTrue(ok)
        self.assertEqual(event.calls[0][0], "upload_group_file")
        # 只发了摘要卡片，没有合并转发/纯文本兜底
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0].kind, "plain")

    async def test_batch_file_header_failure_still_sends_file(self):
        """摘要卡片发不出去也要发文件，不能直接降级成打包消息。"""

        class _HeaderFailEvent(_OneBotEvent):
            async def send(self, result):
                raise RuntimeError("header send failed")

        plugin = self._plugin()
        event = _HeaderFailEvent()
        ok = await plugin._send_batch_as_file(
            event, {"code": 200}, "标题：测试", ("tok", 0), "批量测试"
        )
        self.assertTrue(ok)
        self.assertEqual(event.calls[0][0], "upload_group_file")


class NeteasePickArgTests(unittest.IsolatedAsyncioTestCase):
    """点歌序号解析：引用前缀、全角数字、表情占位都要能取到序号。"""

    def _plugin(self):
        return bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False},
                "video_threshold": {"threshold_enabled": False},
                "netease": {},
            },
        )

    def test_cmd_arg_handles_quote_prefix(self):
        plugin = self._plugin()
        event = _AutoEvent("[引用消息(机器人: 网易云搜索「大雨还在下」)] /bk点歌 2")
        self.assertEqual(plugin._cmd_arg(event, "bk点歌"), "2")

    def test_cmd_arg_handles_at_placeholder(self):
        plugin = self._plugin()
        event = _AutoEvent("[At:123456] bk点歌 3")
        self.assertEqual(plugin._cmd_arg(event, "bk点歌"), "3")

    def test_cmd_arg_ignores_partial_word(self):
        plugin = self._plugin()
        event = _AutoEvent("/bk点歌单 2")
        self.assertEqual(plugin._cmd_arg(event, "bk点歌"), "")

    def test_first_int(self):
        self.assertEqual(bk._first_int("2"), 2)
        self.assertEqual(bk._first_int("２"), 2)  # 全角
        self.assertEqual(bk._first_int("2[表情:12]"), 2)
        self.assertEqual(bk._first_int("abc"), 0)

    def test_as_pure_index(self):
        self.assertEqual(bk._as_pure_index("2"), 2)
        self.assertEqual(bk._as_pure_index("２"), 2)
        self.assertEqual(bk._as_pure_index("2 [表情:12]"), 2)
        # 含实际文字不算选歌，避免把聊天内容当序号
        self.assertEqual(bk._as_pure_index("第2集"), 0)
        self.assertEqual(bk._as_pure_index("2 首歌"), 0)

    async def test_pick_command_selects_second(self):
        plugin = self._plugin()
        plugin._netease_pick_by_index = AsyncMock(return_value=True)
        event = _AutoEvent("/bk点歌 2")
        await plugin.cmd_netease_pick(event)
        plugin._netease_pick_by_index.assert_awaited_once_with(event, 2)

    async def test_pick_command_with_quote_prefix(self):
        plugin = self._plugin()
        plugin._netease_pick_by_index = AsyncMock(return_value=True)
        event = _AutoEvent("[引用消息(机器人: 列表)] /bk点歌 3")
        await plugin.cmd_netease_pick(event)
        plugin._netease_pick_by_index.assert_awaited_once_with(event, 3)

    async def test_pick_command_full_width_digit(self):
        plugin = self._plugin()
        plugin._netease_pick_by_index = AsyncMock(return_value=True)
        event = _AutoEvent("/bk点歌 ２")
        await plugin.cmd_netease_pick(event)
        plugin._netease_pick_by_index.assert_awaited_once_with(event, 2)

    async def test_pick_command_uses_injected_param(self):
        """AstrBot 注入的 index 优先，文本解析失效时也能选歌。"""
        plugin = self._plugin()
        plugin._netease_pick_by_index = AsyncMock(return_value=True)
        event = _AutoEvent("随便聊一句")  # message_str 里没有命令
        await plugin.cmd_netease_pick(event, index="4")
        plugin._netease_pick_by_index.assert_awaited_once_with(event, 4)

    async def test_pick_without_arg_shows_usage(self):
        plugin = self._plugin()
        event = _AutoEvent("/bk点歌")
        await plugin.cmd_netease_pick(event)
        self.assertTrue(any("用法" in str(item) for item in event.sent))


class BatchOfficialGalleryCardTests(unittest.IsolatedAsyncioTestCase):
    """批量超阈值：官方机器人改发单卡片，不再输出完整响应 JSON。"""

    def _plugin(self, batch_cfg=None, message_cfg=None):
        cfg = {"opening_enable": False, "short_video_text_metadata": True}
        cfg.update(message_cfg or {})
        batch = {
            "direct_json_enabled": True,
            "image_count_threshold": 3,
            "live_photo_count_threshold": 3,
            "official_card_mode": True,
        }
        batch.update(batch_cfg or {})
        return bk.BKToolsPlugin(
            object(),
            {
                "message": cfg,
                "batch_output": batch,
                "video_threshold": {"threshold_enabled": False},
                "send_reliability": {"retry_max": 0},
            },
        )

    async def _reply(self, plugin, data, platform="qq_official"):
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _MDEvent(platform) if platform == "qq_official" else _EventOnPlatform(platform)
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
        ):
            await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        return event

    async def test_official_bot_large_gallery_sends_one_card_without_json(self):
        data = sample_data(
            type="image",
            images=[f"https://x.com/{i}.jpg" for i in range(30)],
            live_photo=[],
        )
        event = await self._reply(self._plugin(), data)
        # 一条卡片消息，没有任何 JSON 分片
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0].kind, "plain")
        self.assertTrue(event.sent[0].markdown)
        card = event.sent[0].text
        self.assertIn("## 🖼", card)
        self.assertNotIn('"code":200', card)
        self.assertIn("https://v.douyin.com/abc/", card)
        # 数量不设硬上限：按正文 4096 字节预算尽量塞，超出部分留在原始链接里
        self.assertGreater(card.count("!["), 9)
        self.assertLessEqual(len(card.encode("utf-8")), 4096)
        self.assertIn("共 30 张", card)
        # 单卡：不再补发续页（旧版会刷出好几张卡片）
        self.assertNotIn("（续 ", card)

    async def test_official_bot_large_live_sends_one_card(self):
        live = [
            {"image": f"https://x.com/l{i}.jpg", "video": f"https://x.com/l{i}.mp4"}
            for i in range(40)
        ]
        data = sample_data(type="live", images=[], live_photo=live, cover="")
        event = await self._reply(self._plugin(), data)
        texts = [str(getattr(r, "text", "") or "") for r in event.sent]
        # 一条作品只留一张卡片：实况组装不下的整组进「原始链接」，不再补页
        self.assertEqual(len(texts), 1)
        self.assertIn("实况：共 40 个", texts[0])
        self.assertLessEqual(len(texts[0].encode("utf-8")), 4096)
        self.assertNotIn('"live_photo"', texts[0])
        self.assertNotIn("（续 ", texts[0])
        # 实况按「封面 + 自己的链接」成组，序号从 1 连续往下排，不重不漏
        joined = texts[0]
        numbers = [
            int(n) for n in __import__("re").findall(r"\[🎞 播放实况 (\d+)\]", joined)
        ]
        # 每个实况都有自己的播放入口（短链接能全部列进来）
        self.assertEqual(numbers, list(range(1, 41)))
        self.assertIn("https://x.com/l0.mp4", joined)
        self.assertGreater(joined.count("!["), 5)
        self.assertNotIn("组实况见原始链接", joined)

    async def test_official_card_mode_off_falls_back_to_json(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(10)])
        plugin = self._plugin({"official_card_mode": False})
        event = await self._reply(plugin, data)
        joined = "\n".join(str(getattr(r, "text", "") or "") for r in event.sent)
        self.assertIn('"code":200', joined)
        self.assertNotIn("## 🖼", joined)

    async def test_napcat_keeps_json_file_output(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(10)])
        event = await self._reply(self._plugin(), data, platform="aiocqhttp")
        kinds = [k for k, _ in event.sent]
        self.assertEqual(kinds, ["plain", "chain"])  # 摘要 + JSON 文件
        self.assertNotIn("![图集", str(event.sent[0][1]))

    async def test_gallery_in_card_off_keeps_json_output(self):
        """关闭「图片内嵌进卡片」后，批量场景仍按完整响应输出。"""
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(10)])
        plugin = self._plugin(message_cfg={"official_gallery_in_card": False})
        event = await self._reply(plugin, data)
        joined = "\n".join(str(getattr(r, "text", "") or "") for r in event.sent)
        self.assertIn('"code":200', joined)
        self.assertNotIn("## 🖼", joined)

    async def test_card_failure_falls_back_to_plain_text_not_json(self):
        data = sample_data(images=[f"https://x.com/{i}.jpg" for i in range(10)])
        plugin = self._plugin()
        plugin._send_official_card = AsyncMock(return_value="failed")
        event = await self._reply(plugin, data)
        self.assertEqual(len(event.sent), 1)
        text = str(event.sent[0].text)
        self.assertIn("标题：", text)
        self.assertNotIn('"code":200', text)


class ShrinkCardTextTests(unittest.TestCase):
    def test_long_text_line_truncated(self):
        out = bk._shrink_card_text("简介：" + "x" * 500)
        self.assertLessEqual(len(out), 141)
        self.assertTrue(out.endswith("…"))

    def test_url_line_kept_intact(self):
        url = "https://example.com/" + "a" * 300
        line = f"视频直链：{url}"
        self.assertEqual(bk._shrink_card_text(line), line)

    def test_short_lines_untouched(self):
        text = "标题：测试\n图集：共 3 张"
        self.assertEqual(bk._shrink_card_text(text), text)


class CardByteBudgetTests(unittest.TestCase):
    """卡片正文按字节算预算，图片优先，直链行可牺牲。"""

    def test_byte_len_counts_utf8(self):
        self.assertEqual(bk._byte_len("abc"), 3)
        self.assertEqual(bk._byte_len("中文"), 6)

    def test_image_limit_zero_means_unlimited(self):
        self.assertEqual(bk._gallery_image_limit({}), 0)
        self.assertEqual(bk._gallery_image_limit({"official_gallery_max_images": 0}), 0)
        self.assertEqual(bk._gallery_image_limit({"official_gallery_max_images": 5}), 5)
        self.assertEqual(bk._gallery_image_limit({"official_gallery_max_images": "abc"}), 0)

    def test_byte_budget_clamped(self):
        self.assertEqual(bk._gallery_byte_budget({}), 6400)
        # 上限放到 8000：允许试探平台真实容量，超了有收紧重发兜底
        self.assertEqual(bk._gallery_byte_budget({"official_gallery_bytes": 99999}), 8000)
        self.assertEqual(bk._gallery_byte_budget({"official_gallery_bytes": 0}), 600)

    def test_drop_link_lines_keeps_first_and_original_link(self):
        text = (
            "标题：测试\n"
            "实况链接：https://x.com/1.mp4\n"
            "实况链接2：https://x.com/2.mp4\n"
            "实况链接3：https://x.com/3.mp4\n"
            "原始链接：https://v.douyin.com/abc/"
        )
        once = bk._drop_card_link_lines(text, keep=1)
        self.assertNotIn("实况链接3", once)  # 从尾部先丢
        self.assertIn("实况链接：", once)
        self.assertIn("原始链接：", once)  # 回看入口永不丢
        twice = bk._drop_card_link_lines(once, keep=1)
        self.assertNotIn("实况链接2", twice)
        # 只剩 1 条时不再丢，返回原文（调用方据此停止循环）
        self.assertEqual(bk._drop_card_link_lines(twice, keep=1), twice)

    def test_drop_link_lines_without_links_is_noop(self):
        text = "标题：测试\n图集：共 3 张"
        self.assertEqual(bk._drop_card_link_lines(text), text)


class BatchLongUrlCardTests(unittest.IsolatedAsyncioTestCase):
    """真实抖音签名 URL（240+ 字节）下：图片优先，卡片不超 4096 字节。"""

    def _long_url(self, tag, idx):
        return (
            f"https://p3-pc-sign.douyinpic.com/tos-cn-i-0813/{tag}{idx}"
            "~tplv-dy-aweme-images:q75.webp?biz_tag=aweme_images&from=327834062"
            "&lk3s=138a59ce&s=PackSourceEnum_AWEME_DETAIL&sc=image&se=false"
            f"&x-expires=1796000000&x-signature={tag}{idx}AbCdEfGhIjKlMnOpQrStUvWxYz0123%3D"
        )

    async def test_long_urls_prefer_images_over_live_links(self):
        imgs = [self._long_url("i", i) for i in range(17)]
        live = [
            {"image": self._long_url("lc", i), "video": self._long_url("lv", i)}
            for i in range(7)
        ]
        data = sample_data(type="image", images=imgs, live_photo=live)
        plugin = BatchOfficialGalleryCardTests()._plugin()
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _MDEvent("qq_official")
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
        ):
            await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        # 单卡：签名 URL 再长也只发一条卡片消息
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        # 内嵌张数明显多于旧的固定 9 张上限下的实际结果（旧逻辑只有 4 张）
        self.assertGreater(card.count("!["), 4)
        self.assertLessEqual(len(card.encode("utf-8")), bk._gallery_byte_budget({}))
        self.assertIn("https://v.douyin.com/abc/", card)
        self.assertNotIn('"code":200', card)
        # 签名 URL 很长（探测失败会回退原图，比瘦身后更长），预算内能放多少
        # 放多少，但必须如实标注，且整卡不超预算
        self.assertGreater(card.count("!["), 10)
        self.assertEqual(card.count("播放实况"), 7)
        self.assertNotIn("（续 ", card)
        # 实况是「封面 + 自己的链接」成组出现，序号从 1 连续往下排
        for i in range(card.count("![实况")):
            self.assertIn(f"[🎞 播放实况 {i + 1}]", card)
            self.assertIn(self._long_url("lc", i), card)

    async def test_continuation_pages_when_single_card_off(self):
        """关闭「图集单卡」后恢复旧行为：主卡装不下就补续页，续页也带按钮。"""
        imgs = [self._long_url("i", i) for i in range(17)]
        live = [
            {"image": self._long_url("lc", i), "video": self._long_url("lv", i)}
            for i in range(7)
        ]
        data = sample_data(type="image", images=imgs, live_photo=live)
        plugin = BatchOfficialGalleryCardTests()._plugin(
            message_cfg={
                "official_gallery_single_card": False,
                "official_gallery_bytes": 2000,  # 小预算，逼出多页续卡
            }
        )
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _MDEvent("qq_official")
        calls = []

        async def _fake_send(self, ev, card_md, rows, label, **kwargs):
            calls.append((label, rows, card_md))
            return "ok"

        fake_rows = [["🎞 播放实况", "https://x/1"], ["🔗 原始链接", "https://x/o"]]
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
        ), patch.object(
            bk.BKToolsPlugin, "_official_buttons_enabled", lambda self, ev: True
        ), patch.object(
            bk.BKToolsPlugin, "_official_button_rows", lambda self, text, link: fake_rows
        ), patch.object(
            bk.BKToolsPlugin, "_send_official_card", _fake_send
        ):
            await plugin._reply_short_video(event, "https://v.douyin.com/abc/")

        self.assertGreaterEqual(len(calls), 2)  # 主卡 + 至少一页续卡
        main_rows = calls[0][1]
        self.assertTrue(main_rows)
        for label, rows, md in calls[1:]:
            self.assertEqual(rows, fake_rows)  # 每页续卡按钮与主卡一致
            self.assertIn("（续 ", md)
        # 跨页统计：图集 17 张 + 实况封面 7 张一张不少
        joined = "\n".join(md for _, _, md in calls)
        self.assertEqual(joined.count("!["), 24)
        for md in (m for _, _, m in calls):
            self.assertLessEqual(len(md.encode("utf-8")), 2200)

    async def test_explicit_image_limit_still_respected(self):
        imgs = [self._long_url("i", i) for i in range(17)]
        data = sample_data(type="image", images=imgs, live_photo=[])
        plugin = BatchOfficialGalleryCardTests()._plugin(
            message_cfg={"official_gallery_max_images": 5}
        )
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _MDEvent("qq_official")
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
        ):
            await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        card = event.sent[0].text
        # 显式数量上限仍然生效，且多出的图不再单独补发
        self.assertEqual(card.count("!["), 5)
        self.assertEqual(len(event.sent), 1)


if __name__ == "__main__":
    unittest.main()
