"""汽水音乐：主档直链来源的回归测试。

背景：音乐 2.0 接口的 `data.url` 是主档直链（上游挑好的最高可用档），
分享页 SSR 的 audioWithLyricsOption.url 只是另一条链路，常落到低码率副本。
插件曾经「分享页直解优先」，导致接口即便返回了正确的主链接也不会被使用。
本测试锁死三条行为：

1. 配了接口 → 接口优先，返回链接 == data.url，分享页不介入；
2. 接口业务失败（ok=False）→ 分享页兜底，不直接把错误抛给用户；
3. 接口 200 但没有可播主链 → 分享页兜底。
"""
from __future__ import annotations

import asyncio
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

MAIN_URL = "https://v6-default.365yg.com/MAIN.flac?qs=13"
SHARE_URL = "https://v26-default.365yg.com/SHARE.m4a?qs=3"
SHARE_LINK = "https://qishui.douyin.com/s/abc/"


def v2_payload(url: str = MAIN_URL, **overrides) -> dict:
    data = {
        "type": "music",
        "platform": "qishui",
        "id": "6849389661337438210",
        "name": "江南",
        "singer": "林俊杰",
        "artists": [{"id": "96002438550", "name": "林俊杰"}],
        "album": "第二天堂",
        "cover": "https://p3-luna.douyinpic.com/img/cover~c5_375x375.jpg",
        "duration_ms": 267947,
        "full_duration_ms": 267947,
        "preview": False,
        "lyric": "[00:36.880]风到这里就是黏",
        "url": url,
        "level": "hi_res",
        "label": "录音室音质",
        "quality_type": 5,
        "br": 947682,
        "size": 31741048,
        "size_label": "30.27MB",
        "format": "flac",
        "qualities": [
            {"label": "录音室音质", "quality_type": 5, "url": url, "size": 31741048},
            {"label": "低音质", "quality_type": 0, "url": "https://v26-default.365yg.com/LOW.m4a",
             "size": 1118953},
        ],
    }
    data.update(overrides)
    return {"code": 200, "msg": "解析成功-iga", "data": data}


class QishuiMainUrlTests(unittest.TestCase):
    """主链抽取：data.url 优先，qualities[] 只在主链缺失时兜底。"""

    def test_main_url_prefers_data_url(self):
        payload = v2_payload()
        self.assertEqual(bk._music_main_url(payload["data"]), MAIN_URL)

    def test_main_url_falls_back_to_highest_quality(self):
        data = v2_payload()["data"]
        data.pop("url")
        # qualities 里 quality_type 5 最大，应被选中
        self.assertEqual(bk._music_main_url(data), MAIN_URL)

    def test_main_url_skips_locked_or_empty(self):
        data = {
            "qualities": [
                {"label": "受损档", "quality_type": 9, "url": ""},
                {"label": "锁定档", "quality_type": 8, "url": "", "locked": True},
                {"label": "标准音质", "quality_type": 1, "url": "https://x/std.m4a"},
            ]
        }
        self.assertEqual(bk._music_main_url(data), "https://x/std.m4a")

    def test_fields_audio_uses_main_url(self):
        payload = v2_payload()
        fields = bk._extract_music_fields(
            payload["data"], payload, title_p="name", author_p="singer",
            cover_p="cover", audio_p="url", lyric_p="lyric",
            album_p="album", size_p="size", level_p="",
        )
        self.assertEqual(fields["audio"], MAIN_URL)
        self.assertEqual(fields["title"], "江南")
        self.assertEqual(fields["size"], "30.27MB")
        self.assertEqual(fields["bitrate"], "948kbps")
        self.assertEqual(fields["duration"], "04:27")

    def test_card_audio_line_is_main_url(self):
        payload = v2_payload()
        fields = bk._extract_music_fields(payload["data"], payload)
        card = bk._format_music_card("qishui", fields)
        self.assertIn(f"音频：{MAIN_URL}", card)
        self.assertNotIn(SHARE_URL, card)


class QishuiParseOrderTests(unittest.TestCase):
    """解析顺序：接口优先，分享页只在接口不可用时兜底。"""

    def _run(self, payload, *, config=None):
        plugin = bk.BKToolsPlugin(object(), config if config is not None else {
            "link_only_music": {"qishui_endpoint": "https://api.example.com/qsmusic"}
        })
        event = _Event()
        state = {"api": 0, "share": 0, "sent": {}}

        async def fake_get(session, url, headers=None):
            state["api"] += 1
            return payload

        async def fake_share(link):
            state["share"] += 1
            return {"name": "江南", "singer": "林俊杰", "url": SHARE_URL}

        async def fake_send(ev, text, **kw):
            state["sent"] = {"text": text, "audio": kw.get("audio")}

        async def run():
            with patch.object(plugin, "_session_get_json", side_effect=fake_get), \
                 patch.object(plugin, "_qishui_share_parse", side_effect=fake_share), \
                 patch.object(plugin, "_maybe_opening", AsyncMock()), \
                 patch.object(plugin, "_send_music_result", side_effect=fake_send):
                await plugin._music_link_parse(event, SHARE_LINK)

        asyncio.run(run())
        return state

    def test_endpoint_first_and_share_not_used(self):
        state = self._run(v2_payload())
        self.assertEqual(state["api"], 1)
        self.assertEqual(state["share"], 0)
        self.assertEqual(state["sent"]["audio"], MAIN_URL)

    def test_failed_code_falls_back_to_share(self):
        state = self._run({"code": 403, "msg": "无权限"})
        self.assertEqual(state["share"], 1)
        self.assertEqual(state["sent"]["audio"], SHARE_URL)

    def test_success_without_url_falls_back_to_share(self):
        payload = v2_payload()
        payload["data"]["url"] = ""
        payload["data"]["qualities"] = []
        state = self._run(payload)
        self.assertEqual(state["share"], 1)
        self.assertEqual(state["sent"]["audio"], SHARE_URL)

    def test_no_endpoint_uses_share_page(self):
        state = self._run({}, config={})
        self.assertEqual(state["api"], 0)
        self.assertEqual(state["share"], 1)
        self.assertEqual(state["sent"]["audio"], SHARE_URL)


if __name__ == "__main__":
    unittest.main()
