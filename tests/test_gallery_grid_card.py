"""图集单卡网格版式的单元测试（v1.7.36）。

覆盖：网格列数/小图尺寸配置解析、网格渲染（8 列小方图、无首图大图、
元数据去加粗、张数说明行位于网格上方）、图片标签开销按网格计算、
单卡模式下不再补发续页与逐张补发，以及「平台拒收后收紧重发」兜底。
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest.mock import AsyncMock, patch

_ROOT = pathlib.Path(__file__).resolve().parents[1]
for _p in (_ROOT, _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_json_batch_output import bk  # noqa: E402

# 图片可用性校验会真的发 HTTP 请求：测试里统一放行，校验逻辑在 test_short_video_card.ImageUrlVerifyTests 单独覆盖
bk.BKToolsPlugin._probe_image_ok = AsyncMock(return_value=True)
from test_short_video_card import _MDEvent, sample_data  # noqa: E402


def grid_tags(card: str) -> list:
    """取出卡片里的全部图片标签（含尺寸与 alt）。"""
    import re

    return re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", card)


class GridConfigTests(unittest.TestCase):
    """配置解析：默认 6 列 56px、可关、带上下限。"""

    def test_defaults(self):
        self.assertEqual(bk._gallery_grid_cols({}), 6)
        self.assertEqual(bk._gallery_grid_thumb({}), 56)
        self.assertFalse(bk._gallery_lead_image({}))  # 参考卡片没有首图大图
        self.assertTrue(bk._gallery_single_card({}))  # 默认一条作品一张卡片

    def test_grid_switch_off(self):
        self.assertEqual(bk._gallery_grid_cols({"official_gallery_grid": False}), 0)
        self.assertEqual(bk._gallery_grid_cols({"official_gallery_grid_cols": 0}), 0)

    def test_clamped(self):
        self.assertEqual(bk._gallery_grid_cols({"official_gallery_grid_cols": 99}), 10)
        self.assertEqual(bk._gallery_grid_cols({"official_gallery_grid_cols": 1}), 3)
        self.assertEqual(bk._gallery_grid_thumb({"official_gallery_grid_thumb": 4}), 24)
        self.assertEqual(
            bk._gallery_grid_thumb({"official_gallery_grid_thumb": 9999}), 160
        )

    def test_tag_overhead_is_cheaper_in_grid(self):
        self.assertEqual(bk._gallery_tag_overhead(8), bk._GALLERY_GRID_TAG_OVERHEAD)
        self.assertEqual(bk._gallery_tag_overhead(0), bk._GALLERY_TAG_OVERHEAD)
        self.assertLess(bk._gallery_tag_overhead(8), bk._gallery_tag_overhead(0))

    def test_budget_respects_overhead(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(10)]
        base = 200
        old = bk._gallery_budget_urls(urls, base, 400, bk._gallery_tag_overhead(0))
        new = bk._gallery_budget_urls(urls, base, 400, bk._gallery_tag_overhead(8))
        # 同样的字节预算，网格标签能多塞进图片（每张省 8 字节）
        self.assertGreaterEqual(len(new), len(old))


class GridRenderTests(unittest.TestCase):
    """网格渲染：8 列一行、方块小图、元数据去加粗。"""

    def _text(self, count=20):
        return (
            "标题：80张图怀念夏天\n"
            "类型：图集\n"
            "作者：肥羊\n"
            f"图集：共 {count} 张\n"
            "卡片内 16 张 / 共 80 张｜其余见原始链接\n"
            "原始链接：https://v.douyin.com/abc/"
        )

    def test_grid_eight_per_row_square_thumbs(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(20)]
        md = bk._render_player_card_md(
            self._text(),
            gallery_images=urls,
            gallery_sizes=[(1080, 1440)] * 20,
            grid_cols=8,
            grid_thumb_px=40,
            lead_image=False,
            compact_meta=True,
        )
        tags = grid_tags(md)
        self.assertEqual(len(tags), 20)
        # 宽度统一 40px，高度按 1080x1440 的真实比例算成 53px（不再压扁成正方形）
        self.assertEqual(tags[0], ("1 #40px #53px", urls[0]))
        self.assertEqual(tags[7], ("8 #40px #53px", urls[7]))
        # 第一行正好 8 张（空格并排），第 9 张换行
        rows = [line for line in md.splitlines() if line.startswith("![")]
        self.assertEqual(len(rows), 3)  # 8 + 8 + 4
        self.assertEqual(rows[0].count("!["), 8)
        self.assertEqual(rows[2].count("!["), 4)
        # 不画首图大图：没有 520px / 250px 的大图标签
        self.assertNotIn("#520px", md)
        self.assertNotIn("#250px", md)

    def test_compact_meta_has_no_bold_labels(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(3)]
        md = bk._render_player_card_md(
            self._text(), gallery_images=urls, grid_cols=8, lead_image=False,
            compact_meta=True,
        )
        self.assertIn("作者：肥羊", md)
        self.assertNotIn("**作者**", md)
        self.assertIn("图集：共 20 张", md)

    def test_count_line_stays_above_grid(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(3)]
        md = bk._render_player_card_md(
            self._text(), gallery_images=urls, grid_cols=8, lead_image=False,
            compact_meta=True,
        )
        first_img = md.index("![1 ")
        count_pos = md.index("卡片内 16 张")
        # 张数说明在图片上方（参考卡片里「共80张」就在作者下面）
        self.assertLess(count_pos, first_img)
        self.assertIn("卡片内 16 张 / 共 80 张", md)

    def test_lead_image_option_keeps_big_first_picture(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(3)]
        md = bk._render_player_card_md(
            self._text(),
            gallery_images=urls,
            gallery_sizes=[(1080, 1440)] * 3,
            grid_cols=8,
            grid_thumb_px=40,
            lead_image=True,
        )
        # 保留首图大图：1 张放大 + 2 张网格（网格序号接着往下排）
        self.assertEqual(len(grid_tags(md)), 3)
        self.assertIn("#520px", md)
        self.assertIn("![2 #40px #53px](https://x.com/1.jpg)", md)

    def test_cover_not_duplicated_in_grid_mode(self):
        urls = [f"https://x.com/{i}.jpg" for i in range(3)]
        md = bk._render_player_card_md(
            self._text(),
            cover_url=urls[0],
            gallery_images=urls,
            grid_cols=8,
            lead_image=False,
        )
        # 封面并入图集后只出现一次，且不会再单独渲染一张 560x315 封面
        self.assertEqual(md.count(urls[0]), 1)
        self.assertNotIn("#560px", md)


class SingleCardSendTests(unittest.IsolatedAsyncioTestCase):
    """单卡模式：一条作品只发一条消息。"""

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
            img.url = ""
            img.file = u
            nodes.append(bk.Node(name="B", uin=10000, content=[img]))
        return nodes

    def _patches(self):
        return (
            patch.object(bk, "Plain", self._Plain),
            patch.object(
                bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
            ),
        )

    async def test_long_gallery_posts_exactly_one_message(self):
        plugin = self._plugin()
        # 长签名 URL：装不下的图既不能补续页，也不能逐张补发
        urls = [f"https://p3-sign.douyinpic.com/x{i}?x-signature={'a' * 200}" for i in range(30)]
        text = "标题：图集作品\n类型：图集\n图集：共 30 张"
        event = _MDEvent("qq_official")
        p1, p2 = self._patches()
        with p1, p2:
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        self.assertLessEqual(len(card.encode("utf-8")), bk._gallery_byte_budget({}))
        self.assertNotIn("（续 ", card)
        self.assertLess(card.count("!["), 30)
        self.assertIn("卡片内 ", card)

    async def test_rejected_card_retries_tighter_instead_of_plain_text(self):
        plugin = self._plugin()
        urls = [f"https://x.com/{i}.jpg" for i in range(20)]
        text = "标题：图集作品\n类型：图集\n图集：共 20 张"
        event = _MDEvent("qq_official")
        cards = []

        async def _fake_dispatch(self, ev, result, label, **kwargs):
            body = getattr(result, "text", None)
            if body is None:
                body = "\n".join(
                    str(getattr(c, "text", "") or "")
                    for c in getattr(result, "content", []) or []
                )
            cards.append(str(body))
            # 第一次被平台拒收，收紧后成功
            return "rejected" if len(cards) == 1 else "ok"

        p1, p2 = self._patches()
        with p1, p2, patch.object(bk.BKToolsPlugin, "_dispatch_send", _fake_dispatch):
            await plugin._send_forward_as_plain(
                event, self._nodes(text, urls), ("t", 0), "图集"
            )
        self.assertEqual(len(cards), 2)
        self.assertLess(cards[1].count("!["), cards[0].count("!["))
        # 保住卡片版式：没有退化成纯文本摘要
        self.assertIn("## 🖼", cards[1])


class BatchGallerySingleCardTests(unittest.IsolatedAsyncioTestCase):
    """批量路径（超过阈值）同样收敛为一条卡片。"""

    async def test_batch_gallery_one_card(self):
        plugin = bk.BKToolsPlugin(
            object(),
            {
                "message": {"opening_enable": False},
                "batch_output": {
                    "direct_json_enabled": True,
                    "image_count_threshold": 3,
                    "official_card_mode": True,
                },
                "video_threshold": {"threshold_enabled": False},
                "send_reliability": {"retry_max": 0},
            },
        )
        data = sample_data(
            type="image",
            images=[f"https://x.com/{i}.jpg" for i in range(40)],
            live_photo=[],
        )
        j = {"code": 200, "msg": "解析成功", "data": data}
        plugin._fetch_short_video = lambda link: _async((j, data))
        event = _MDEvent("qq_official")
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
        ):
            await plugin._reply_short_video(event, "https://v.douyin.com/abc/")
        self.assertEqual(len(event.sent), 1)
        card = event.sent[0].text
        self.assertLessEqual(len(card.encode("utf-8")), 4096)
        self.assertIn("## 🖼", card)
        self.assertGreater(card.count("!["), 9)
        self.assertNotIn("（续 ", card)
        self.assertNotIn('"code":200', card)


def _async(value):
    async def _inner(*args, **kwargs):
        return value

    return _inner()


if __name__ == "__main__":
    unittest.main()


class ImageUrlSlimTests(unittest.TestCase):
    """图片 URL 瘦身：只删统计参数，签名原样保留，未知图床不动。"""

    def test_drops_tracking_keeps_signature_encoding(self):
        url = (
            "https://p9-sign.douyinpic.com/tos-cn/a~tplv-dy.jpeg"
            "?lk3s=138a59ce&x-expires=1798711200&x-signature=Zv%2F5HVlp%2B%3D"
            "&from=327834062&s=PackSourceEnum_AWEME_DETAIL&se=false&sc=image"
            "&biz_tag=aweme_images&l=20261201182041"
        )
        slim = bk._slim_image_url(url)
        # 签名与过期时间必须逐字节保留（%2F %2B %3D 不能被解码）
        self.assertIn("x-signature=Zv%2F5HVlp%2B%3D", slim)
        self.assertIn("x-expires=1798711200", slim)
        self.assertIn("lk3s=138a59ce", slim)
        # 统计参数全部消失
        for seg in ("from=", "s=Pack", "se=false", "sc=image", "biz_tag=", "l=2026"):
            self.assertNotIn(seg, slim)
        self.assertLess(len(slim), len(url))

    def test_unknown_host_untouched(self):
        url = "https://example.com/a.jpg?x-expires=1&from=3278&l=2026"
        self.assertEqual(bk._slim_image_url(url), url)

    def test_video_host_is_handled(self):
        url = (
            "https://v3-chameleon.usergrowth.com.cn/video/tos/cn/a.mp4"
            "?a=1767&ch=0&cr=3&br=7552&mime_type=video_mp4&rc=abc"
            "&btag=e00088000&dy_q=1767&l=2026&ref=search"
        )
        slim = bk._slim_image_url(url)
        # 编码参数一个都不能少
        for seg in ("a=1767", "ch=0", "cr=3", "br=7552", "mime_type=video_mp4"):
            self.assertIn(seg, slim)
        for seg in ("rc=abc", "btag=", "dy_q=", "l=2026", "ref=search"):
            self.assertNotIn(seg, slim)


class ImagePrepareTests(unittest.IsolatedAsyncioTestCase):
    """_prepare_gallery_images：一次请求同时拿尺寸与可用性，失败回退原图。"""

    def _plugin(self):
        return bk.BKToolsPlugin(object(), {})

    async def test_returns_size_for_reachable_image(self):
        plugin = self._plugin()
        url = "https://p9-sign.douyinpic.com/a?x-expires=1&x-signature=abc"
        with patch.object(
            bk.BKToolsPlugin,
            "_cover_markdown_size",
            AsyncMock(return_value=(1200, 900)),
        ):
            urls, sizes = await plugin._prepare_gallery_images([url], {})
        self.assertEqual(urls, [url])
        self.assertEqual(sizes, [(1200, 900)])

    async def test_falls_back_to_original_when_slim_url_fails(self):
        plugin = self._plugin()
        slim = "https://p9-sign.douyinpic.com/a?x-expires=1&x-signature=abc"
        orig = slim + "&from=3278&l=2026"

        async def _probe(url, max_w, max_h):
            # 瘦身地址取不到，原 URL 可以
            return (800, 600) if url == orig else None

        with patch.object(
            bk.BKToolsPlugin,
            "_cover_markdown_size",
            AsyncMock(side_effect=_probe),
        ):
            urls, sizes = await plugin._prepare_gallery_images(
                [slim], {slim: orig}
            )
        self.assertEqual(urls, [orig])
        self.assertEqual(sizes, [(800, 600)])

    async def test_size_none_when_unreachable(self):
        plugin = self._plugin()
        url = "https://p9-sign.douyinpic.com/a"
        with patch.object(
            bk.BKToolsPlugin, "_cover_markdown_size", AsyncMock(return_value=None)
        ):
            urls, sizes = await plugin._prepare_gallery_images([url], {})
        self.assertEqual(urls, [url])
        self.assertEqual(sizes, [None])

    async def test_skips_probe_for_large_batches(self):
        plugin = self._plugin()
        urls = [f"https://p9-sign.douyinpic.com/{i}" for i in range(80)]
        probe = AsyncMock(return_value=(1, 1))
        with patch.object(bk.BKToolsPlugin, "_cover_markdown_size", probe):
            got_urls, sizes = await plugin._prepare_gallery_images(urls, {})
        self.assertEqual(got_urls, urls)
        self.assertEqual(sizes, [])  # 数量太多，不探测，按 4:3 兜底
        probe.assert_not_awaited()
