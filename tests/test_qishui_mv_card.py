"""汽水 MV：作品详情解析 + 卡片式 MV 播放器。

背景：汽水 MV 分享页（`music.douyin.com/qishui/share/ugc_video?ugc_video_id=…`）
只给抖音作品 ID，页面上没有曲目 `track_id`。旧逻辑把它当 `track_id` 丢给音频
链路，`seo_track` 回 `status_code=1000091`「SEO页面歌曲未知」，整条解析 404。

本测试锁死三件事：

1. `ugc_video_id` 必须当 aweme_id 处理，且不能被识别成 track_id；
2. 作品详情 → fplay 全档（qAAB 走纯 Python AES 解密）能拿到 1080p；
3. 卡片出的是「MV 播放器」版式：标题/类型/作者/画质/清晰度档/视频直链，
   官方机器人渲染成 🎬 + 16:9 大图 + 「▶ 播放视频」。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import unittest
from unittest.mock import AsyncMock, patch

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk, _Event  # noqa: E402

AID = "7699713521537404201"
VID = "v0300fg10000dbde027og65v8lqpl5sg"
SHARE_LINK = "https://qishui.douyin.com/s/i4RYNUob/"
SHARE_URL = f"https://music.douyin.com/qishui/share/ugc_video?ugc_video_id={AID}&sec_sharer_id=x"
TRACK_URL = "https://music.douyin.com/qishui/share/track?track_id=7387697402612500481"

# Node 侧用同一份 KDF 生成的黄金向量（seed + 密文 → 明文 URL）
QAAB_SEED = "qishui-mv-test-seed"
QAAB_URL = "https://cdn.example.com/qishui/a.mp4"
QAAB_TOKEN = (
    "qAABABYWYEcWeOXG7G3aPkJZHVRXCUyx5VR2BwCV7Tm/L/iMrHhg8bfY16fIR+ZUCV8eZQ=="
)


def make_detail(*, with_model: bool = True) -> dict:
    video = {
        "width": 1920,
        "height": 1080,
        "duration": 239271,
        "is_bytevc1": 1,
        # 真机上 video.cover 是 heic，浏览器/QQ 卡片都不显示
        "cover": {"url_list": ["https://p.example.com/c~tplv-autoq:0.heic"]},
        "dynamic_cover": {"url_list": ["https://p.example.com/c~tplv-autoq:0.jpeg"]},
        "origin_cover": {"url_list": ["https://p.example.com/o~tplv-dy-360p.jpeg"]},
        "play_addr": {
            "uri": VID, "width": 1024, "height": 576, "data_size": 15977219,
            "url_list": ["https://v.example.com/base.mp4?qs=0"],
        },
        "play_addr_h264": {
            "width": 1024, "height": 576, "data_size": 15977219,
            "url_list": ["https://v.example.com/h264.mp4?qs=0"],
        },
        "bit_rate": [
            {
                "is_bytevc1": 1, "is_h265": 1, "bit_rate": 172507, "format": "mp4",
                "play_addr": {
                    "width": 1280, "height": 720, "data_size": 5159505,
                    "file_hash": "fh-720", "url_list": ["https://v.example.com/720.mp4"],
                },
                "video_extra": json.dumps({"definition": "720p", "quality": "adapt_lowest"}),
            },
        ],
    }
    if with_model:
        video["video_model"] = json.dumps({
            "video_id": VID,
            "media_type": "video",
            "fallback_api": {
                "fallback_api": f"https://vas-lf-x.snssdk.com/video/fplay/1/{'e' * 32}/{VID}?aid=392139&device_id=2",
            },
        })
    return {
        "aweme_id": AID,
        "desc": "“是不是我不够成熟” #戴上耳机#音乐分享",
        "duration": 239271,
        "author": {
            "uid": "3934507417208464",
            "nickname": "遥远与晴music",
            "avatar_medium": {"url_list": ["https://p.example.com/avatar.jpeg"]},
        },
        "music": {
            "id_str": "7699713603814918939",
            "title": "@遥远与晴music创作的原声",
            "author": "遥远与晴music",
            "is_original_sound": True,
        },
        "statistics": {"play_count": 16211214, "digg_count": 137287, "comment_count": 320},
        "video": video,
    }


FPLAY_PAYLOAD = {
    "video_info": {
        "data": {
            "video_duration": 239.271,
            "key_seed": "",
            "video_list": {
                "a": {
                    "definition": "1080p", "quality": "normal", "vtype": "mp4",
                    "codec_type": "h264", "vwidth": 1920, "vheight": 1080,
                    "bitrate": 591053, "size": 17677734,
                    "main_url": "https://v.example.com/1080.mp4",
                },
                "b": {
                    "definition": "540p", "quality": "normal", "vtype": "mp4",
                    "codec_type": "h264", "vwidth": 1024, "vheight": 576,
                    "bitrate": 534196, "size": 15977219,
                    "main_url": "https://v.example.com/540.mp4",
                },
            },
        },
    },
}


class AesAndQaabTests(unittest.TestCase):
    """qAAB 解密：纯 Python AES 必须和 Node 侧逐字节一致。"""

    def test_aes128_block_matches_fips197(self):
        key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        cipher = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
        plain = bytes.fromhex("00112233445566778899aabbccddeeff")
        words = bk._aes128_expand_key(key)
        self.assertEqual(bk._aes_decrypt_block(cipher, words), plain)

    def test_qaab_decodes_golden_vector(self):
        self.assertEqual(bk._qishui_qaab_url(QAAB_TOKEN, QAAB_SEED), QAAB_URL)

    def test_qaab_passthrough_and_bad_input(self):
        self.assertEqual(bk._qishui_qaab_url("https://x/y.mp4", ""), "https://x/y.mp4")
        self.assertEqual(bk._qishui_qaab_url("", QAAB_SEED), "")
        self.assertEqual(bk._qishui_qaab_url("qAABAAAA", QAAB_SEED), "")


class QishuiMvIdTests(unittest.TestCase):
    """ugc_video_id 是作品 ID，不是 track_id。"""

    def test_share_page_id(self):
        self.assertEqual(bk._qishui_mv_id(SHARE_URL), AID)

    def test_douyin_video_page_id(self):
        self.assertEqual(bk._qishui_mv_id(f"https://www.douyin.com/video/{AID}"), AID)

    def test_track_link_is_not_mv(self):
        self.assertEqual(bk._qishui_mv_id(TRACK_URL), "")
        self.assertEqual(bk._qishui_track_id(TRACK_URL), "7387697402612500481")

    def test_video_level_mapping(self):
        self.assertEqual(bk._video_level({"definition": "1080p"}), ("1080p", 8))
        self.assertEqual(bk._video_level({"definition": "2k"}), ("1440p", 16))
        self.assertEqual(bk._video_level({"definition": "4k"}), ("2160p", 32))
        self.assertEqual(bk._video_level({"quality": "original"}), ("original", 64))
        self.assertEqual(bk._video_level({"height": 720}), ("720p", 4))
        self.assertEqual(bk._video_level({"height": 1280}), ("1080p", 8))
        self.assertEqual(bk._video_level({}), ("", 0))


class QishuiMvPayloadTests(unittest.TestCase):
    """作品详情 → 音乐 2.0 的 type=mv 对象。"""

    def test_fplay_gears_win(self):
        data = bk._qishui_mv_payload(make_detail(), FPLAY_PAYLOAD)
        self.assertIsNotNone(data)
        self.assertEqual(data["type"], "mv")
        self.assertEqual(data["id"], AID)
        self.assertEqual(data["vid"], VID)
        self.assertEqual(data["name"], "“是不是我不够成熟”")  # desc 去话题
        self.assertEqual(data["singer"], "遥远与晴music")
        self.assertEqual(data["level"], "1080p")
        self.assertEqual(data["quality_type"], 8)
        self.assertEqual(data["size"], 17677734)
        self.assertEqual(data["size_label"], "16.86MB")
        self.assertEqual(data["format"], "mp4")
        self.assertEqual(data["full_duration_ms"], 239271)
        levels = [q["level"] for q in data["qualities"]]
        self.assertEqual(levels, ["1080p", "720p", "540p"])
        self.assertEqual(data["extra"]["play_count"], 16211214)
        self.assertEqual(data["extra"]["music_id"], "7699713603814918939")
        self.assertTrue(data["extra"]["original_sound"])

    def test_cover_avoids_heic_and_prefers_landscape_frame(self):
        data = bk._qishui_mv_payload(make_detail(), FPLAY_PAYLOAD)
        # 横屏作品取首帧（16:9），且不能是 heic
        self.assertEqual(data["cover"], "https://p.example.com/o~tplv-dy-360p.jpeg")
        self.assertNotIn(".heic", data["cover"])

    def test_static_fallback_caps_at_720p(self):
        data = bk._qishui_mv_payload(make_detail(with_model=False), None)
        self.assertIsNotNone(data)
        # 明文档最高只到 720p：play_addr* 是 1024x576(540p)，bit_rate[] 那档是 720p
        self.assertEqual(data["level"], "720p")
        self.assertTrue(all(q["via"] == "fallback" for q in data["qualities"]))
        self.assertEqual(
            sorted(q["level"] for q in data["qualities"]), ["540p", "720p"]
        )

    def test_empty_detail_returns_none(self):
        self.assertIsNone(bk._qishui_mv_payload({}, None))
        self.assertIsNone(bk._qishui_mv_payload({"aweme_id": AID, "video": {}}, None))


class QishuiMvCardTests(unittest.TestCase):
    """MV 卡片：播放器版式，不能被音乐版式盖掉。"""

    def _card(self) -> str:
        data = bk._qishui_mv_payload(make_detail(), FPLAY_PAYLOAD)
        fields = bk._extract_music_fields(data, {"code": 200, "data": data})
        self.assertEqual(fields["mtype"], "mv")
        return bk._format_music_card("qishui", fields)

    def test_card_fields_are_video_shaped(self):
        card = self._card()
        self.assertIn("标题：“是不是我不够成熟”", card)
        self.assertIn("类型：MV", card)
        self.assertIn("作者：遥远与晴music", card)
        self.assertIn("时长：03:59", card)
        self.assertIn("大小：16.86MB", card)
        self.assertIn("画质：1080p · MP4 · 591kbps", card)
        self.assertIn("清晰度档：1080p 16.86MB / 720p 4.92MB / 540p 15.24MB", card)
        self.assertIn("播放量：1621.1万", card)
        self.assertIn("点赞：13.7万", card)
        self.assertIn("评论：320", card)
        self.assertIn("https://v.example.com/1080.mp4", card)
        # 音乐版式字段必须消失
        self.assertNotIn("曲名：", card)
        self.assertNotIn("音频：", card)
        self.assertNotIn("音质：", card)

    def test_player_card_is_mv_layout(self):
        card = self._card()
        md = bk._render_player_card_md(card, cover_url="https://p.example.com/o.jpeg")
        self.assertTrue(md.startswith("**"))
        self.assertIn("#560px #315px", md)  # 16:9 播放器画框
        self.assertIn("[▶ 播放视频](https://v.example.com/1080.mp4)", md)
        self.assertIn("> 时长 03:59 · 大小 16.86MB · 画质 1080p", md)
        self.assertNotIn("🎵", md)
        self.assertNotIn("播放音乐", md)

    def test_music_card_stats_block(self):
        payload = {
            "type": "music", "name": "江南", "singer": "林俊杰",
            "url": "https://v.example.com/a.flac", "duration_ms": 267947,
            "size_label": "30.27MB", "format": "flac", "label": "录音室音质",
            "extra": {"statistics": {"play_count": 23000, "digg_count": 1200}},
        }
        fields = bk._extract_music_fields(payload, {"data": payload})
        card = bk._format_music_card("qishui", fields)
        self.assertIn("播放量：2.3万", card)
        self.assertIn("点赞：1200", card)
        md = bk._render_player_card_md(card, cover_url="https://p.example.com/c.jpeg")
        self.assertIn("> 播放量 2.3万 · 点赞 1200", md)

    def test_music_card_layout_unchanged(self):
        payload = {
            "type": "music", "name": "江南", "singer": "林俊杰",
            "url": "https://v.example.com/a.flac", "duration_ms": 267947,
            "size_label": "30.27MB", "format": "flac", "label": "录音室音质",
            "br": 947682,
        }
        fields = bk._extract_music_fields(payload, {"data": payload})
        card = bk._format_music_card("qishui", fields)
        self.assertIn("曲名：江南", card)
        self.assertIn(f"音频：{payload['url']}", card)
        md = bk._render_player_card_md(card, cover_url="https://p.example.com/c.jpeg")
        self.assertTrue(md.startswith("## 🎵 "))
        self.assertIn("#300px #300px", md)


class QishuiMvResolveTests(unittest.TestCase):
    """兜底顺序：音频分享页 → MV 作品详情。"""

    def test_fallback_uses_mv_when_share_page_empty(self):
        plugin = bk.BKToolsPlugin(object(), {})
        with patch.object(plugin, "_qishui_share_parse", AsyncMock(return_value=None)), \
             patch.object(plugin, "_qishui_mv_parse", AsyncMock(return_value={"type": "mv"})) as mv:
            data = asyncio.run(plugin._qishui_fallback_parse(SHARE_URL))
        self.assertEqual(data, {"type": "mv"})
        mv.assert_awaited_once_with(SHARE_URL)

    def test_fallback_does_not_touch_mv_when_share_page_hits(self):
        plugin = bk.BKToolsPlugin(object(), {})
        with patch.object(plugin, "_qishui_share_parse", AsyncMock(return_value={"name": "江南"})), \
             patch.object(plugin, "_qishui_mv_parse", AsyncMock()) as mv:
            data = asyncio.run(plugin._qishui_fallback_parse(SHARE_URL))
        self.assertEqual(data, {"name": "江南"})
        mv.assert_not_awaited()

    def test_music_link_parse_emits_mv_card(self):
        """接口 404（线上现状）时，MV 分享链仍要出播放器卡片。"""
        plugin = bk.BKToolsPlugin(
            object(), {"link_only_music": {"qishui_endpoint": "https://api.example.com/qsmusic"}}
        )
        event = _Event()
        mv_data = bk._qishui_mv_payload(make_detail(), FPLAY_PAYLOAD)
        sent = {}

        async def fake_get(session, url, headers=None):
            return {"code": 404, "msg": "获取失败", "data": None}

        async def fake_send(ev, text, **kw):
            sent["text"] = text
            sent["is_mv"] = kw.get("is_mv")
            sent["cover"] = kw.get("cover")

        async def run():
            with patch.object(plugin, "_session_get_json", side_effect=fake_get), \
                 patch.object(plugin, "_qishui_share_parse", AsyncMock(return_value=None)), \
                 patch.object(plugin, "_qishui_mv_parse", AsyncMock(return_value=mv_data)), \
                 patch.object(plugin, "_maybe_opening", AsyncMock()), \
                 patch.object(plugin, "_send_music_result", side_effect=fake_send):
                await plugin._music_link_parse(event, SHARE_LINK)

        asyncio.run(run())
        self.assertTrue(sent["is_mv"])
        self.assertIn("类型：MV", sent["text"])
        self.assertIn("视频直链：https://v.example.com/1080.mp4", sent["text"])
        self.assertEqual(sent["cover"], "https://p.example.com/o~tplv-dy-360p.jpeg")


if __name__ == "__main__":
    unittest.main()


class _FakeResp:
    def __init__(self, status, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self._body = body

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, routes):
        self._routes = routes

    def get(self, url, **kwargs):
        for prefix, factory in self._routes:
            if url.startswith(prefix):
                return factory(url, kwargs)
        return _FakeResp(404, {})


class _FakeHttpClient:
    def __init__(self, session):
        self._session = session

    async def get_session(self, timeout, user_agent):
        return self._session


class QishuiMvOriginTests(unittest.TestCase):
    """原画（母带）口：aweme/v1/play 的 ratio=default。"""

    def _plugin_with(self, routes):
        plugin = bk.BKToolsPlugin(object(), {})
        plugin._http_client = _FakeHttpClient(_FakeSession(routes))
        return plugin

    def test_origin_detected_by_qs13(self):
        location = "https://cdn.example.com/master.mp4?a=638&br=12049&qs=13"
        routes = [
            ("https://api-play-hj.amemv.com/", lambda u, k: _FakeResp(302, {"Location": location})),
            (location, lambda u, k: _FakeResp(206, {"Content-Range": "bytes 0-1/369034825"})),
        ]
        gear = asyncio.run(
            self._plugin_with(routes)._qishui_mv_origin(VID, {"size": 17677734, "width": 1920, "height": 1080})
        )
        self.assertIsNotNone(gear)
        self.assertEqual(gear["level"], "original")
        self.assertEqual(gear["label"], "原画")
        self.assertEqual(gear["quality_type"], 64)
        self.assertEqual(gear["size"], 369034825)
        self.assertEqual(gear["size_label"], "351.94MB")
        self.assertEqual(gear["br"], 12049000)
        self.assertEqual(gear["via"], "origin")

    def test_unmarked_location_needs_size_gap(self):
        """hj 域没 qs=13 时，体积不明显大于最高转码就不认原画。"""
        location = "https://cdn.example.com/same.mp4?a=638"
        routes = [
            ("https://api-play-hj.amemv.com/", lambda u, k: _FakeResp(302, {"Location": location})),
            (location, lambda u, k: _FakeResp(206, {"Content-Range": "bytes 0-1/17677734"})),
        ]
        gear = asyncio.run(
            self._plugin_with(routes)._qishui_mv_origin(VID, {"size": 17677734})
        )
        self.assertIsNone(gear)

    def test_no_master_returns_none(self):
        routes = [("https://api-play-hj.amemv.com/", lambda u, k: _FakeResp(404, {}))]
        gear = asyncio.run(self._plugin_with(routes)._qishui_mv_origin(VID, {"size": 1}))
        self.assertIsNone(gear)


class QishuiMvGearPickTests(unittest.TestCase):
    """画质档位：选择、降级、命令参数拆分。"""

    def test_split_music_arg(self):
        self.assertEqual(
            bk._split_music_arg(f"https://qishui.douyin.com/s/abc/ 原画"),
            ("https://qishui.douyin.com/s/abc/", "原画"),
        )
        self.assertEqual(
            bk._split_music_arg(f"https://qishui.douyin.com/s/abc/"),
            ("https://qishui.douyin.com/s/abc/", ""),
        )
        # 末尾不是画质词就不拆（避免把链接尾段当画质）
        self.assertEqual(
            bk._split_music_arg("https://example.com/a b"),
            ("https://example.com/a b", ""),
        )

    def test_normalize_mv_level(self):
        self.assertEqual(bk._normalize_mv_level("原画"), "original")
        self.assertEqual(bk._normalize_mv_level("4K"), "2160p")
        self.assertEqual(bk._normalize_mv_level("1080p"), "1080p")
        self.assertEqual(bk._normalize_mv_level(""), "auto")

    def test_select_mv_gear(self):
        gears = [
            {"level": "original", "quality_type": 64, "url": "https://x/u1.mp4", "size": 369034825},
            {"level": "1080p", "quality_type": 8, "url": "https://x/u2.mp4", "size": 17677734},
            {"level": "540p", "quality_type": 2, "url": "https://x/u3.mp4", "size": 15977219},
        ]
        self.assertEqual(bk._select_mv_gear(gears, "auto")["url"], "https://x/u1.mp4")
        self.assertEqual(bk._select_mv_gear(gears, "original")["url"], "https://x/u1.mp4")
        self.assertEqual(bk._select_mv_gear(gears, "1080p")["url"], "https://x/u2.mp4")
        # 缺档降级到不高于目标的最高档（要 4K 但只有 1080p → 给 1080p，不擅自给原画）
        self.assertEqual(bk._select_mv_gear(gears, "2160p")["url"], "https://x/u2.mp4")
        # 要原画但作品没有母带 → 回落最高转码
        transcodes = [g for g in gears if g["level"] != "original"]
        self.assertEqual(bk._select_mv_gear(transcodes, "original")["url"], "https://x/u2.mp4")
        self.assertEqual(bk._select_mv_gear([], "original"), None)

    def test_payload_with_origin(self):
        origin = {
            "label": "原画", "level": "original", "quality_type": 64,
            "url": "https://cdn.example.com/master.mp4?qs=13",
            "br": 12049000, "size": 369034825, "size_label": "351.94MB",
            "format": "mp4", "codec": "", "md5": "", "width": 1920, "height": 1080,
            "duration_ms": 239271, "preview": False, "locked": False, "vip": False,
            "via": "origin", "expire_at": 0,
        }
        data = bk._qishui_mv_payload(make_detail(), FPLAY_PAYLOAD, origin=origin)
        self.assertEqual(data["level"], "original")
        self.assertEqual(data["quality_type"], 64)
        self.assertEqual(data["size"], 369034825)
        self.assertTrue(data["extra"]["has_original"])
        self.assertEqual([q["level"] for q in data["qualities"]], ["original", "1080p", "720p", "540p"])

    def test_card_renders_gear_switch_links(self):
        origin = {
            "label": "原画", "level": "original", "quality_type": 64,
            "url": "https://cdn.example.com/master.mp4?qs=13",
            "br": 12049000, "size": 369034825, "size_label": "351.94MB",
            "format": "mp4", "codec": "", "md5": "", "width": 1920, "height": 1080,
            "duration_ms": 239271, "preview": False, "locked": False, "vip": False,
            "via": "origin", "expire_at": 0,
        }
        data = bk._qishui_mv_payload(make_detail(), FPLAY_PAYLOAD, origin=origin)
        fields = bk._extract_music_fields(data, {"code": 200, "data": data})
        links = [(q["label"], q["url"]) for q in data["qualities"]]
        card = bk._format_music_card(
            "qishui", fields, gear_links=links, selected_url=data["url"]
        )
        self.assertIn("画质：原画 · MP4 · 12.05Mbps", card)
        self.assertIn("清晰度档：原画 351.94MB / 1080p 16.86MB", card)
        self.assertIn("视频直链：https://cdn.example.com/master.mp4?qs=13", card)
        # 选中档不重复出现；其余档各一行，官方机器人会渲染成切换按钮
        self.assertEqual(card.count("master.mp4"), 1)
        self.assertIn("1080p：https://v.example.com/1080.mp4", card)
        md = bk._render_player_card_md(card, cover_url="https://p.example.com/o.jpeg")
        self.assertIn("[▶ 播放视频]", md)
        self.assertIn("[▶ 1080p]", md)
        self.assertEqual(bk._player_button_label("1080p"), "▶ 1080p")
        self.assertEqual(bk._player_button_label("原画"), "▶ 原画")
