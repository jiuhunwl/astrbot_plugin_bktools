"""小红书解析结果私聊投递回归测试。

覆盖：
- 群内触发：结果走私聊，群内只发提示、不出现链接/正文；
- 私聊触发：attachment 模式同样走详情附件；
- attachment 模式：把详情写成 .txt 附件，经 OneBot upload_private_file 发送；
- detail 模式：通过 context.send_message 发到 platform_id:FriendMessage:<sender>；
- 私聊失败：按配置回退原会话发送；
- 群提示支持 {user} 昵称占位符。
"""
from __future__ import annotations

import base64
import os
import pathlib
import sys
import unittest
from unittest.mock import AsyncMock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests"))

from test_json_batch_output import bk, _ResultTuple  # noqa: E402

bk.BKToolsPlugin._probe_image_ok = AsyncMock(return_value=True)

XHS_LINK = "https://www.xiaohongshu.com/explore/66a1b2c3d4e5f6a7b8c9d0e1"
DOUYIN_LINK = "https://v.douyin.com/iRabcdef/"


class _TypeStub:
    def __init__(self, value):
        self.value = value


class _Sender:
    def __init__(self, user_id):
        self.user_id = str(user_id)


class _MessageObj:
    def __init__(self, group_id, sender_id):
        self.group_id = group_id or ""
        self.sender = _Sender(sender_id)
        self.raw_message = None


class _Bot:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def call_action(self, action, **params):
        self.calls.append((action, params))
        if self.fail:
            raise RuntimeError("OneBot not available")
        return {"message_id": 1}


class _Context:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def send_message(self, umo, result):
        self.calls.append((umo, result))
        if self.fail:
            return False
        return True


class _Event:
    def __init__(
        self,
        *,
        group_id="123456",
        sender_id="20001",
        nickname="小明",
        ctx=None,
        bot=None,
    ):
        self.group_id = group_id
        self.sender_id = sender_id
        self.sender_nickname = nickname
        self.user_id = sender_id
        self.message_obj = _MessageObj(group_id, sender_id)
        self.bot = bot if bot is not None else _Bot()
        self.context = ctx if ctx is not None else _Context()
        self.sent = []

    def get_platform_name(self):
        return "aiocqhttp"

    def get_platform_id(self):
        return "aiocqhttp"

    def get_self_id(self):
        return "10000"

    def get_group_id(self):
        return self.group_id or ""

    def get_sender_id(self):
        return self.sender_id

    def get_message_type(self):
        return _TypeStub("GroupMessage" if self.group_id else "FriendMessage")

    @property
    def unified_msg_origin(self):
        if self.group_id:
            return f"aiocqhttp:GroupMessage:{self.group_id}"
        return f"aiocqhttp:FriendMessage:{self.sender_id}"

    def plain_result(self, text):
        return _ResultTuple("plain", text)

    def chain_result(self, chain):
        return _ResultTuple("chain", chain)

    async def send(self, result):
        self.sent.append(result)


def _cfg(**msg_overrides):
    message = {
        "opening_enable": False,
        "pack_forward": False,
        "xhs_private_delivery": True,
        "xhs_private_format": "attachment",
        "xhs_private_group_notice": "已将小红书解析结果私聊发送，请查看私聊消息。",
        "xhs_private_fallback_group": True,
    }
    message.update(msg_overrides)
    return {
        "message": message,
        "short_video": {"endpoint": "https://api.example.com/xhs"},
        "video_threshold": {"threshold_enabled": False},
        "alist": {"enable": False},
    }


def _sv_cfg():
    return {
        "path_title": "title",
        "path_desc": "desc",
        "path_author": "author.name",
        "path_author_avatar": "author.avatar",
        "path_cover": "cover",
        "path_images_list": "images",
        "path_video": "video",
        "path_live_photos": "live_photo",
        "success_codes": "200",
        "path_code": "code",
        "path_msg": "msg",
    }


def _payload():
    return {
        "code": 200,
        "data": {
            "title": "测试小红书笔记标题",
            "desc": "这是笔记正文 detail body",
            "author": {"name": "作者A", "avatar": ""},
            "cover": "https://cdn.example.com/cover.jpg",
            "images": ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.jpg"],
            "video": "",
            "live_photo": [],
            "tags": ["测试标签"],
        },
    }


def _make_plugin(event, **msg_overrides):
    event.context = event.context
    return bk.BKToolsPlugin(event.context, _cfg(**msg_overrides))


def _patch_fetch(plugin, cfg_sv=None):
    payload = _payload()
    cfg = cfg_sv or _sv_cfg()
    plugin._fetch_short_video = AsyncMock(return_value=(payload, payload["data"], cfg))
    return payload


def _decode_upload(params):
    raw = params.get("file", "")
    if raw.startswith("base64://"):
        return base64.b64decode(raw[len("base64://"):]).decode("utf-8-sig")
    return raw


class XhsPrivateDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_attachment_sends_txt_privately_and_only_notice_in_group(self):
        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event)
        _patch_fetch(plugin)

        await plugin._reply_short_video(event, XHS_LINK)

        # 私聊附件：OneBot upload_private_file
        uploads = [c for c in event.bot.calls if c[0] == "upload_private_file"]
        self.assertEqual(len(uploads), 1)
        action, params = uploads[0]
        self.assertEqual(params["user_id"], 20001)
        self.assertTrue(str(params["name"]).endswith(".txt"))
        content = _decode_upload(params)
        self.assertIn("【小红书解析详情】", content)
        self.assertIn("测试小红书笔记标题", content)
        self.assertIn("这是笔记正文 detail body", content)
        self.assertIn(XHS_LINK, content)

        # 群内只发提示，不出现解析正文与链接
        self.assertEqual(len(event.sent), 1)
        kind, text = event.sent[0]
        self.assertEqual(kind, "plain")
        self.assertIn("私聊发送", text)
        self.assertNotIn("测试小红书笔记标题", text)
        self.assertNotIn("xiaohongshu.com", text)

    async def test_private_chat_attachment_also_uses_txt_attachment(self):
        event = _Event(group_id="", sender_id="20002")
        plugin = _make_plugin(event)
        _patch_fetch(plugin)

        await plugin._reply_short_video(event, XHS_LINK)

        uploads = [c for c in event.bot.calls if c[0] == "upload_private_file"]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0][1]["user_id"], 20002)
        self.assertIn("测试小红书笔记标题", _decode_upload(uploads[0][1]))
        # 私聊触发不再发群提示
        self.assertEqual(event.sent, [])

    async def test_group_detail_mode_sends_to_private_session_via_context(self):
        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event, xhs_private_format="detail")
        _patch_fetch(plugin)

        await plugin._reply_short_video(event, XHS_LINK)

        self.assertTrue(event.context.calls)
        umo, result = event.context.calls[0]
        self.assertEqual(umo, "aiocqhttp:FriendMessage:20001")
        detail = bk._message_result_detail_text(result)
        self.assertIn("测试小红书笔记标题", detail)
        # 群内只有提示
        self.assertEqual(len(event.sent), 1)
        self.assertIn("私聊发送", event.sent[0][1])
        self.assertNotIn("测试小红书笔记标题", event.sent[0][1])

    async def test_group_notice_supports_user_placeholder(self):
        event = _Event(group_id="123456", sender_id="20001", nickname="小红薯")
        plugin = _make_plugin(event, xhs_private_group_notice="已私聊发送给 {user}")
        _patch_fetch(plugin)

        await plugin._reply_short_video(event, XHS_LINK)

        self.assertEqual(len(event.sent), 1)
        self.assertEqual(event.sent[0][1], "已私聊发送给 小红薯")

    async def test_private_failure_falls_back_to_original_group(self):
        event = _Event(group_id="123456", sender_id="20001")
        event.bot = _Bot(fail=True)
        event.context = _Context(fail=True)
        plugin = _make_plugin(event, xhs_private_format="detail")
        _patch_fetch(plugin)

        await plugin._reply_short_video(event, XHS_LINK)

        # 私聊全部失败 -> 回退到群内发送结果，不再追加“已私聊发送”提示
        self.assertTrue(event.sent)
        merged = "\n".join(
            bk._message_result_detail_text(item) for item in event.sent
        )
        self.assertIn("测试小红书笔记标题", merged)
        self.assertNotIn("已将小红书解析结果私聊发送", merged)

    async def test_non_xhs_link_keeps_normal_group_flow(self):
        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event)
        _patch_fetch(plugin)

        await plugin._reply_short_video(event, DOUYIN_LINK)

        uploads = [c for c in event.bot.calls if c[0] == "upload_private_file"]
        self.assertEqual(uploads, [])
        self.assertTrue(event.sent)
        merged = "\n".join(
            bk._message_result_detail_text(item) for item in event.sent
        )
        self.assertIn("测试小红书笔记标题", merged)

    async def test_media_mode_sends_text_then_images_to_private(self):
        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event, xhs_private_format="media")
        _patch_fetch(plugin)

        with unittest.mock.patch.object(
            bk, "_download_image_file", AsyncMock(return_value=None)
        ):
            await plugin._reply_short_video(event, XHS_LINK)

        # 私聊：第一条是文案文本，随后是两条图片组件
        self.assertEqual(len(event.context.calls), 3)
        umos = {c[0] for c in event.context.calls}
        self.assertEqual(umos, {"aiocqhttp:FriendMessage:20001"})
        kind, text = event.context.calls[0][1]
        self.assertEqual(kind, "plain")
        self.assertIn("测试小红书笔记标题", text)
        self.assertIn("这是笔记正文 detail body", text)
        self.assertNotIn("原始链接", text)
        self.assertNotIn("xiaohongshu.com", text)
        for _, result in event.context.calls[1:]:
            chain = result[1]
            self.assertEqual(len(chain), 1)
            comp = chain[0]
            self.assertEqual(getattr(comp, "_bktools_media_kind", ""), "image")
        img_urls = [c[1][1][0].args[0] for c in event.context.calls[1:]]
        self.assertEqual(
            img_urls,
            ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.jpg"],
        )
        # 没有再把详情写成 txt
        self.assertEqual(
            [c for c in event.bot.calls if c[0] == "upload_private_file"], []
        )
        # 群内只有提示
        self.assertEqual(len(event.sent), 1)
        self.assertIn("私聊发送", event.sent[0][1])
        self.assertNotIn("测试小红书笔记标题", event.sent[0][1])

    async def test_media_mode_downloads_images_locally_before_private_send(self):
        """xhscdn 对适配器裸下载返回 403：应先用带 Referer 的下载结果发本地图。"""
        import tempfile

        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event, xhs_private_format="media")
        _patch_fetch(plugin)

        fd, tmp = tempfile.mkstemp(suffix=".jpg", prefix="bktools_img_test_")
        with open(fd, "wb") as fh:
            fh.write(b"FAKEJPG")
        try:
            with unittest.mock.patch.object(
                bk, "_download_image_file", AsyncMock(return_value=tmp)
            ):
                await plugin._reply_short_video(event, XHS_LINK)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

        # 文案 + 2 张本地图
        self.assertEqual(len(event.context.calls), 3)
        for _, result in event.context.calls[1:]:
            comp = result[1][0]
            self.assertEqual(getattr(comp, "_bktools_media_kind", ""), "image")
            # 本地路径已写进组件，不再是远程 URL
            img_ref = str(comp.kwargs.get("file") or (comp.args[0] if comp.args else ""))
            self.assertFalse(img_ref.startswith("http"))
            self.assertEqual(img_ref, tmp)

    async def test_xhs_image_url_candidates_rewrite_forbidden_host(self):
        """sns-note-*.xhscdn.com 源站 403 时应生成 sns-img-hw / ci.xiaohongshu 备选地址。"""
        src = (
            "https://sns-note-i4.xhscdn.com/notes_pre_post/abc"
            "?imageView2/2/w/1080/format/png"
        )
        cands = bk._xhs_image_url_candidates(src)
        self.assertEqual(cands[0], src)
        self.assertIn(
            "https://sns-img-hw.xhscdn.com/notes_pre_post/abc"
            "?imageView2/2/w/1080/format/png",
            cands,
        )
        self.assertIn(
            "https://ci.xiaohongshu.com/notes_pre_post/abc"
            "?imageView2/2/w/1080/format/png",
            cands,
        )
        # 非 xhscdn 域名不生成备选
        self.assertEqual(
            bk._xhs_image_url_candidates("https://cdn.example.com/1.jpg"),
            ["https://cdn.example.com/1.jpg"],
        )

    async def test_download_image_file_uses_referer_header(self):
        """下载函数首个请求应带 Referer，避免 xhscdn 403。"""
        import aiohttp

        class _FakeContent:
            async def iter_chunked(self, _n):
                yield b"\xff\xd8\xff\xe0JPEGDATA"

        class _FakeResp:
            status = 200
            headers = {"Content-Type": "image/jpeg"}

            def __init__(self):
                self.content = _FakeContent()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        seen_headers = []

        class _FakeSession:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def get(self, url, headers=None, max_redirects=5):
                seen_headers.append(dict(headers or {}))
                return _FakeResp()

        from unittest.mock import patch

        with patch.object(bk.aiohttp, "ClientSession", _FakeSession), patch.object(
            bk, "_validate_public_http_url", AsyncMock(return_value="https://sns.example.com/a.jpg")
        ):
            path = await bk._download_image_file("https://sns.example.com/a.jpg")
        try:
            self.assertTrue(path)
            self.assertEqual(seen_headers[0].get("Referer"), "https://www.xiaohongshu.com/")
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), b"\xff\xd8\xff\xe0JPEGDATA")
        finally:
            if path and os.path.exists(path):
                os.remove(path)

    async def test_media_mode_uploads_video_as_private_file_attachment(self):
        import tempfile

        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event, xhs_private_format="media")
        payload = _payload()
        payload["data"]["images"] = []
        payload["data"]["cover"] = ""
        payload["data"]["video"] = "https://cdn.example.com/v.mp4"
        cfg = _sv_cfg()
        cfg["path_video_url"] = "video"
        plugin._fetch_short_video = AsyncMock(
            return_value=(payload, payload["data"], cfg)
        )

        fd, tmp = tempfile.mkstemp(suffix=".mp4")
        with open(fd, "wb") as fh:
            fh.write(b"FAKEVIDEO")
        try:
            with unittest.mock.patch.object(
                bk, "_download_video", AsyncMock(return_value=tmp)
            ):
                await plugin._reply_short_video(event, XHS_LINK)
        finally:
            try:
                import os

                os.remove(tmp)
            except OSError:
                pass

        uploads = [c for c in event.bot.calls if c[0] == "upload_private_file"]
        self.assertEqual(len(uploads), 1)
        action, params = uploads[0]
        self.assertEqual(params["user_id"], 20001)
        self.assertTrue(str(params["name"]).endswith(".mp4"))
        raw = params["file"]
        self.assertTrue(raw.startswith("base64://"))
        self.assertEqual(base64.b64decode(raw[len("base64://"):]), b"FAKEVIDEO")
        # 文案仍然先发
        kind, text = event.context.calls[0][1]
        self.assertEqual(kind, "plain")
        self.assertIn("测试小红书笔记标题", text)
        self.assertNotIn("视频直链", text)
        # 群内只有提示
        self.assertEqual(len(event.sent), 1)
        self.assertIn("私聊发送", event.sent[0][1])

    async def test_media_mode_official_platform_uploads_video_as_file_component(self):
        import tempfile

        class _NoActionBot:
            pass

        event = _Event(group_id="123456", sender_id="20001", bot=_NoActionBot())
        plugin = _make_plugin(event, xhs_private_format="media")
        payload = _payload()
        payload["data"]["images"] = []
        payload["data"]["cover"] = ""
        payload["data"]["video"] = "https://cdn.example.com/v.mp4"
        cfg = _sv_cfg()
        cfg["path_video_url"] = "video"
        plugin._fetch_short_video = AsyncMock(
            return_value=(payload, payload["data"], cfg)
        )

        fd, tmp = tempfile.mkstemp(suffix=".mp4")
        with open(fd, "wb") as fh:
            fh.write(b"FAKEVIDEO2")
        try:
            with unittest.mock.patch.object(
                bk, "_download_video", AsyncMock(return_value=tmp)
            ):
                await plugin._reply_short_video(event, XHS_LINK)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

        # bot 无 call_action（QQ 官方适配器）：走 context 发 File 组件
        self.assertTrue(event.context.calls)
        file_comps = []
        for _, result in event.context.calls[1:]:
            comp = result[1][0]
            if getattr(comp, "kwargs", {}).get("name"):
                file_comps.append(comp)
        self.assertEqual(len(file_comps), 1)
        self.assertTrue(str(file_comps[0].kwargs["name"]).endswith(".mp4"))
        self.assertEqual(file_comps[0].kwargs["file"], tmp)
        self.assertEqual(len(event.sent), 1)
        self.assertIn("私聊发送", event.sent[0][1])

    async def test_media_mode_video_download_failure_falls_back_to_video_component(self):
        event = _Event(group_id="123456", sender_id="20001")
        plugin = _make_plugin(event, xhs_private_format="media")
        payload = _payload()
        payload["data"]["images"] = []
        payload["data"]["cover"] = ""
        payload["data"]["video"] = "https://cdn.example.com/v.mp4"
        cfg = _sv_cfg()
        cfg["path_video_url"] = "video"
        plugin._fetch_short_video = AsyncMock(
            return_value=(payload, payload["data"], cfg)
        )

        with unittest.mock.patch.object(
            bk, "_download_video", AsyncMock(return_value=None)
        ):
            await plugin._reply_short_video(event, XHS_LINK)

        self.assertEqual(
            [c for c in event.bot.calls if c[0] == "upload_private_file"], []
        )
        media = [
            c[1][1][0]
            for c in event.context.calls[1:]
            if getattr(c[1][1][0], "_bktools_media_kind", "") == "video"
        ]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0].args[0], "https://cdn.example.com/v.mp4")


if __name__ == "__main__":
    unittest.main()
