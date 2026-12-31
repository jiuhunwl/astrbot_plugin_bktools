"""
AstrBot 插件：BugPk 工具集（短视频解析、网易云搜歌、多平台音乐链解析）。
说明：音乐搜索仅走网易云配置；QQ/汽水/酷我等仅支持分享链接解析。
v1.7.0 起新增开放 API 活动发放：/bk领奖 走平台 /open-api/redeem-codes
（GitHub star + 问卷双校验），/bk开放Key 与 /bk活动 为管理命令。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import ipaddress
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from functools import wraps
from collections.abc import Iterable, Mapping
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import (
    parse_qs, quote, quote_plus, unquote, urlencode, urljoin, urlparse, urlsplit,
    urlunsplit,
)

import aiohttp

from astrbot.api import logger
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.message_components import (
    At,
    File,
    Image,
    Node,
    Nodes,
    Plain,
    Record,
    Video,
)

# 按钮组件（ActionRow/Button）为较新版本 AstrBot 才有的可移植组件，
# QQ 官方机器人适配器会把它转成 inline keyboard。老版本缺失时 fail-soft，
# 只停用按钮功能，不影响其余消息输出。
try:
    from astrbot.api.message_components import ActionRow, Button

    _BUTTONS_READY = True
except Exception:  # pragma: no cover - 旧版 AstrBot 无按钮组件
    ActionRow = None  # type: ignore[assignment]
    Button = None  # type: ignore[assignment]
    _BUTTONS_READY = False

# 引用回复组件（Reply）单独导入：旧版 AstrBot 缺失时只关闭引用回复，
# 不能把按钮功能一起拖下水。QQ 官方适配器会把 Reply 转成 message_reference。
try:
    from astrbot.api.message_components import Reply as _ReplyComponent

    _REPLY_READY = True
except Exception:  # pragma: no cover - 旧版 AstrBot 无 Reply 组件
    _ReplyComponent = None  # type: ignore[assignment]
    _REPLY_READY = False
from astrbot.api.star import Context, Star, register
from astrbot.core.star.filter.event_message_type import EventMessageType

# AstrBot 新版以包形式加载插件（data.plugins.astrbot_plugin_bktools.main），
# 插件目录本身不在 sys.path 上；下面的可选模块用的是绝对导入（campaign_manager
# / github_star / open_api_client / survey_adapter），缺路径时会抛
# "No module named 'campaign_manager'"，活动发放功能被整体停用。
# 这里把插件目录补进 sys.path（仅本进程、只加一次），让绝对导入能找到同目录模块。
_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _PLUGIN_DIR not in sys.path:
    sys.path.insert(0, _PLUGIN_DIR)

# 开放 API 活动发放是可选功能。部分部署方式（只覆盖 main.py 的手动更新、旧版增量覆盖）
# 会缺少配套模块，曾导致 "No module named 'campaign_manager'" 让整个插件加载失败，
# 连短视频/音乐解析一起不可用。这里对可选模块做 fail-soft 导入：缺失时只停用活动发放。
try:
    from campaign_manager import (
        CampaignManager,
        CampaignStateStore,
        ClaimResult,
    )
    from github_star import GitHubStarVerifier
    import open_api_client as _oca
    from open_api_client import KEY_TYPE_ADMIN, OpenApiClient, OpenApiError
    import survey_adapter as _sa

    _CAMPAIGN_READY = True
except Exception as _campaign_import_exc:  # pragma: no cover - 仅部署缺文件时触发
    CampaignManager = None  # type: ignore[assignment]
    CampaignStateStore = None  # type: ignore[assignment]
    ClaimResult = None  # type: ignore[assignment]
    GitHubStarVerifier = None  # type: ignore[assignment]
    _oca = None  # type: ignore[assignment]
    KEY_TYPE_ADMIN = None  # type: ignore[assignment]
    OpenApiClient = None  # type: ignore[assignment]
    OpenApiError = None  # type: ignore[assignment]
    _sa = None  # type: ignore[assignment]
    _CAMPAIGN_READY = False
    logger.warning(
        "可选模块缺失，活动发放功能已停用（短视频/音乐解析不受影响）: %s: %s",
        type(_campaign_import_exc).__name__,
        _campaign_import_exc,
    )


def _patch_astrbot_dict_config_preservation() -> None:
    """修复 AstrBot 框架缺陷：dict 类型配置项（自由键值对）无法保存/被清空。

    两个独立缺陷：
    1. 老版本（如 v4.25.5）的 DEFAULT_VALUE_MAP 不含 "dict" 类型，
       _config_schema_to_default_config() 遇到 schema 中 "type": "dict" 会直接抛
       TypeError（"不受支持的配置类型 dict"），导致插件配置无法初始化，WebUI
       里保存请求头不生效。补丁向 DEFAULT_VALUE_MAP 原地注入 "dict": {}（与原
       dict 对象同一引用，老代码处立即生效），master 及后续版本本身已支持，
       补丁幂等无害。
    2. AstrBotConfig.check_config_integrity() 会把 schema 中默认值为空 dict 的
       配置项（如 short_video.headers / http.headers 等 "type": "dict" 项）当作
       “子配置”递归白名单清理：用户添加的键不在参考配置中，判定为“多余键”被
       丢弃，同时 has_new=True 触发立即写回，导致用户保存的请求头在插件热
       重载后永久丢失。补丁与官方修复 PR（AstrBotDevs/AstrBot#9516，修复
       issue #9512）等价：参考值为空 dict 时直接保留用户全部键值对，不再递归
       清理；非空参考值（object 子配置）行为保持不变。补丁幂等、可安全重复加载。
    """

    try:
        from astrbot.core.config import default as _cfg_default
        from astrbot.core.config.astrbot_config import AstrBotConfig

        # 缺陷 1：老版本 DEFAULT_VALUE_MAP 不识别 dict / template_list 类型
        # （template_list 自 v4.10.4 引入，活动配置 campaigns 依赖它）
        for _extra_type, _extra_default in (("dict", {}), ("template_list", [])):
            if _extra_type not in _cfg_default.DEFAULT_VALUE_MAP:
                _cfg_default.DEFAULT_VALUE_MAP[_extra_type] = _extra_default
                logger.info("[bktools] 已为 DEFAULT_VALUE_MAP 注入 %s 类型支持", _extra_type)

        if getattr(AstrBotConfig, "_bktools_dict_preservation_patched", False):
            return

        # 新版核心已内置 schema 感知的 dict 配置保留（AstrBotDevs/AstrBot#9516）：
        # check_config_integrity 增加 schema 参数，按 "type": "dict" 保留自由键值对。
        # 此时旧签名补丁多余且不兼容（不接受 schema），直接跳过以免所有插件配置加载失败。
        try:
            _accepts_schema = "schema" in inspect.signature(
                AstrBotConfig.check_config_integrity
            ).parameters
        except (TypeError, ValueError):
            _accepts_schema = False
        if _accepts_schema:
            AstrBotConfig._bktools_dict_preservation_patched = True
            logger.info(
                "[bktools] 新版核心已内置 dict 配置保留（schema），跳过 check_config_integrity 补丁"
            )
            return

        def _check_config_integrity(self, refer_conf, conf, path=""):
            has_new = False
            new_conf = {}
            for key, value in refer_conf.items():
                if key not in conf:
                    new_conf[key] = value
                    has_new = True
                elif conf[key] is None:
                    new_conf[key] = value
                    has_new = True
                elif isinstance(value, dict):
                    if not isinstance(conf[key], dict):
                        new_conf[key] = value
                        has_new = True
                    elif not value:
                        # 参考值为空 dict（dict 类型自由键值对配置项）：
                        # 保留用户的全部键值对，不进行递归清理
                        new_conf[key] = conf[key]
                    else:
                        child_has_new = self.check_config_integrity(
                            value,
                            conf[key],
                            path + "." + key if path else key,
                        )
                        new_conf[key] = conf[key]
                        has_new |= child_has_new
                else:
                    new_conf[key] = conf[key]
            for key in list(conf.keys()):
                if key not in refer_conf:
                    path_ = path + "." + key if path else key
                    logger.info("Config key removed: %s", path_)
                    has_new = True
            if list(conf.keys()) != list(new_conf.keys()):
                if path:
                    logger.info("Config key order fixed: %s", path)
                else:
                    logger.info("Config key order fixed")
                has_new = True
            conf.clear()
            conf.update(new_conf)
            return has_new

        AstrBotConfig.check_config_integrity = _check_config_integrity
        AstrBotConfig._bktools_dict_preservation_patched = True
        logger.info(
            "[bktools] 已应用 dict 类型配置补丁（DEFAULT_VALUE_MAP 注入 + 完整性保留，AstrBotDevs/AstrBot#9512 等价修复）"
        )
    except ImportError:
        # 框架版本差异导致无法导入时静默跳过，不影响插件主功能
        logger.info("[bktools] AstrBotConfig 不可导入，跳过 dict 类型配置补丁")
    except Exception as exc:  # pragma: no cover - 防御性兜底
        logger.info("[bktools] dict 类型配置补丁应用失败: %s", exc)


_patch_astrbot_dict_config_preservation()
try:
    from .bktools_runtime import (
        CircuitOpenError,
        RuntimeManager,
        SafeHttpClient,
        TaskState,
    )
except ImportError:
    from bktools_runtime import (
        CircuitOpenError,
        RuntimeManager,
        SafeHttpClient,
        TaskState,
    )
try:
    from .bktools_updater import (
        GITHUB_API,
        REPOSITORY,
        UpdateInfo,
        compare_versions,
        install_archive,
        metadata_version,
    )
except ImportError:
    from bktools_updater import (
        GITHUB_API,
        REPOSITORY,
        UpdateInfo,
        compare_versions,
        install_archive,
        metadata_version,
    )


PLUGIN_VERSION = "1.7.55"


def _cfg(root: Any, *keys: str, default: Any = None) -> Any:
    if not isinstance(root, dict):
        return default
    cur: Any = root
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


# 常见接口鉴权参数名：出现在 URL query 或普通文本中时会被打码，防止接口 key 泄露
_SENSITIVE_QUERY_KEYS = re.compile(
    r"([\s?&](?:key|keys|token|secret|sign|signature|sig|access_key|accesskey|"
    r"api_key|apikey|app_key|appkey|auth|authorization|cookie|password|"
    r"passwd|pwd|credential|cred)=)[^&\s]*",
    re.IGNORECASE,
)
_URL_PATTERN = re.compile(r"https?://[^\s\"'<>，。；]+", re.IGNORECASE)


def _sanitize_user_error(err: Any, limit: int = 200) -> str:
    """把异常/文本转换为可安全展示给用户的内容。

    解析接口 endpoint 常带鉴权参数（key/token/sign 等），异常文本里若混入完整
    接口地址会直接泄露给聊天内所有成员。这里隐藏 URL、对敏感 query 参数打码、
    压缩空白并截断长度；完整错误仍保留在服务端日志中供排查。
    """
    text = str(err or "").strip()
    if not text:
        return "未知错误（详情见日志）"
    if text.startswith("非 JSON 响应"):
        # 接口返回正文可能包含敏感信息，不向用户透传原始内容
        return "接口返回非 JSON 数据（详情见日志）"
    text = _URL_PATTERN.sub("（接口地址已隐藏）", text)
    text = _SENSITIVE_QUERY_KEYS.sub(r"\1***", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit] + "…"
    return text or "未知错误（详情见日志）"


# ── 统一响应契约（video-parser-json-contract）字段格式化 ────────────────────
# 固定使用 Asia/Shanghai 计算 publish_time，避免受服务器本地时区影响；
# 极少数缺少 tzdata 的环境回退到固定 UTC+8。
try:
    from zoneinfo import ZoneInfo as _ZoneInfo

    _CN_TZ: Any = _ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 缺少 tzdata 时回退
    _CN_TZ = timezone(timedelta(hours=8))

_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")
# 资源类型 → 展示用中文标签（未知类型保留原值）
_RESOURCE_TYPE_LABELS = {"video": "视频", "image": "图集", "live": "实况"}
# 统一契约里可能承载标签的字段路径（按优先级）
_TAG_PATHS = ("extra.tags", "tags", "extra.tag_list", "tag_list", "extra.topics")

# 各平台适配器对消息组件的内置支持能力（自适应输出的事实来源）。
# forward:      Nodes 合并转发（把整条解析结果打包成「聊天记录」卡片）
# file:         File 组件发送文件（JSON 原文等）
# markdown:     Markdown 富文本消息（AstrBot use_markdown_ 标记；语法方言各平台不同）
# card:         支持本插件的「播放器卡片」版式（标题/内嵌封面/引用块/分割线）
# inline_image: 图片可直接写在正文里（Markdown 图片语法，无需单独发一条）
# voice:        Record 语音组件
# text_chunk_chars: 普通文本分片长度
#
# style 由能力推导，决定最终输出结构（见 _caps_style）：
#   card    → 单张播放器卡片（QQ 官方机器人）
#   markdown→ Markdown 文本（不内嵌图片）
#   forward → 合并转发
#   plain   → 纯文本 + 独立图片逐条发送
#
# 说明：只有 qq_official 同时具备 markdown + card + inline_image（QQ 原生 Markdown
# 支持 `![alt #wpx #hpx](url)`）；其余平台即使正文支持少量 Markdown，也不支持
# 内嵌图片，卡片会变成「一堆原始符号」，因此 card/inline_image 一律 False。
_ADAPTER_CAPS_DEFAULT: Dict[str, Dict[str, Any]] = {
    "aiocqhttp": {
        "forward": True, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": True, "text_chunk_chars": 3500,
    },
    "qq_official": {
        "forward": False, "file": False, "markdown": True,
        "card": True, "inline_image": True, "voice": True, "text_chunk_chars": 1000,
    },
    "wechat": {
        "forward": False, "file": False, "markdown": False,
        "card": False, "inline_image": False, "voice": True, "text_chunk_chars": 1500,
    },
    "telegram": {
        "forward": False, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": True, "text_chunk_chars": 3500,
    },
    "discord": {
        "forward": False, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": False, "text_chunk_chars": 1800,
    },
    "slack": {
        "forward": False, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": False, "text_chunk_chars": 3500,
    },
    "lark": {
        "forward": False, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": True, "text_chunk_chars": 3000,
    },
    "dingtalk": {
        "forward": False, "file": False, "markdown": False,
        "card": False, "inline_image": False, "voice": False, "text_chunk_chars": 1500,
    },
    "wecom": {
        "forward": False, "file": False, "markdown": False,
        "card": False, "inline_image": False, "voice": True, "text_chunk_chars": 1500,
    },
    "kook": {
        "forward": False, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": False, "text_chunk_chars": 3500,
    },
    "satori": {
        "forward": True, "file": True, "markdown": False,
        "card": False, "inline_image": False, "voice": True, "text_chunk_chars": 3500,
    },
    "mqtt": {
        "forward": False, "file": False, "markdown": False,
        "card": False, "inline_image": False, "voice": False, "text_chunk_chars": 1500,
    },
}

# 平台名/适配器特征 token → 内置能力表键（按序匹配，具体 token 在前）。
# 匹配范围：平台名 → 平台实例 ID → 事件类名 → 适配器类名/模块名，
# 因此即使用户把平台名改成 "mybot"，只要适配器是 qqofficial 也能识别出来。
_ADAPTER_CAPS_MATCHERS: Tuple[Tuple[str, str], ...] = (
    ("aiocqhttp", "aiocqhttp"),
    ("onebot", "aiocqhttp"),
    ("napcat", "aiocqhttp"),
    ("lagrange", "aiocqhttp"),
    ("shamrock", "aiocqhttp"),
    ("llonebot", "aiocqhttp"),
    ("cqhttp", "aiocqhttp"),
    ("qq_official", "qq_official"),
    ("qqofficial", "qq_official"),
    ("qqbot", "qq_official"),
    ("qq_official_adapter", "qq_official"),
    ("telegram", "telegram"),
    ("tg_bot", "telegram"),
    ("discord", "discord"),
    ("slack", "slack"),
    ("lark", "lark"),
    ("feishu", "lark"),
    ("dingtalk", "dingtalk"),
    ("dingding", "dingtalk"),
    ("wecom", "wecom"),
    ("wework", "wecom"),
    ("qyweixin", "wecom"),
    ("wechat", "wechat"),
    ("weixin", "wechat"),
    ("gewechat", "wechat"),
    ("padpro", "wechat"),
    ("webchat", "wechat"),
    ("kook", "kook"),
    ("satori", "satori"),
    ("mqtt", "mqtt"),
)

# ── 音乐卡片字段规范化 ────────────────────────────────────────────────────
# 音乐平台内部标识 → 展示名（未知标识保留原值，避免出现 "平台：qishui" 这类内部代号）
_MUSIC_PLATFORM_LABELS = {
    "netease": "网易云音乐",
    "qq": "QQ音乐",
    "qishui": "汽水音乐",
    "kuwo": "酷我音乐",
}
# 上游常见的"未知"占位符：与真正缺失等价，不应原样展示给用户
# （汽水音乐部分原声/无版权曲目会返回 artistsname = "未知艺术家"）
_META_PLACEHOLDERS = frozenset(
    {
        "未知", "未知艺术家", "未知歌手", "未知歌曲", "未知作者", "未知名称",
        "未知专辑", "暂无", "无", "none", "null", "nil", "n/a", "na",
        "unknown", "unknown artist", "-", "--", "—", "－",
    }
)
# 音质等级英文 → 中文（未收录的值原样保留）
_MUSIC_QUALITY_LABELS = {
    "standard": "标准", "low": "低", "medium": "中", "high": "高",
    "higher": "较高", "highest": "极高", "exhigh": "极高", "lossless": "无损",
    "hires": "Hi-Res", "sq": "无损", "hq": "高",
}

# 音乐解析统一 JSON 2.0：quality_type（音频跨平台统一编号）→ 中文标签。
# label / level 均缺失时的兜底展示（mv 的 quality_type 走视频编号，不适用本表）。
_MUSIC_QUALITY_TYPE_LABELS = {
    0: "低音质", 1: "标准音质", 2: "较高音质", 3: "极高音质",
    4: "无损音质", 5: "录音室音质", 6: "空间音频",
}


def _format_duration_from_ms(value: Any) -> str:
    """毫秒时长 → mm:ss / hh:mm:ss（音乐 2.0 的 duration_ms 原生单位）。"""
    if isinstance(value, bool):
        return ""
    try:
        seconds = float(value) / 1000.0
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    return _format_duration(int(seconds))


def _summarize_music_qualities(qualities: Any, *, max_items: int = 5) -> str:
    """把 2.0 的 qualities[] 摘要为可读文本："极高音质 1.84MB / 无损音质 8.9MB"。

    只统计有可用地址的档位；locked（无权限）档显示"（无权限）"；超过
    max_items 截断并追加"等"。
    """
    if not isinstance(qualities, list):
        return ""
    parts: List[str] = []
    for item in qualities:
        if not isinstance(item, dict) or len(parts) >= max_items:
            break
        label = _clean_meta(item.get("label")) or _clean_meta(item.get("level"))
        if not label:
            qt = item.get("quality_type")
            label = _MUSIC_QUALITY_TYPE_LABELS.get(qt if isinstance(qt, int) else -1, "")
        if not label:
            continue
        size_text = _clean_meta(item.get("size_label")) or _format_audio_size(
            item.get("size")
        )
        locked = item.get("locked") is True or _clean_meta(
            item.get("locked")
        ).lower() in ("true", "1")
        if locked:
            suffix = "（无权限）"
        elif _clean_meta(item.get("url")):
            suffix = f" {size_text}" if size_text else ""
        else:
            # 无地址且未标记 locked：按无权限处理（契约下 url 空即锁定）
            suffix = "（无权限）"
        parts.append(f"{label}{suffix}")
    if not parts:
        return ""
    text = " / ".join(parts)
    total = len([q for q in qualities if isinstance(q, dict)])
    if total > max_items:
        text += f" 等共{total}档"
    return text


def _music_quality_rank(item: Any) -> int:
    """qualities[] 排序键：quality_type 越大音质越高（0 低音质 … 6 空间音频）。"""
    if not isinstance(item, dict):
        return -1
    qt = item.get("quality_type")
    if isinstance(qt, bool) or not isinstance(qt, int):
        return -1
    return qt


def _music_main_url(data: Any) -> str:
    """取音乐 2.0 的主档直链。

    契约里 `data.url` 就是主档（上游已按可用性挑好的最高档），
    `qualities[]` 只是并列表；因此仅当 url / download_url / music_url 全缺时，
    才按 quality_type 降序从 qualities[] 挑一条可播地址（locked 档 url 为空，
    自然被跳过），避免主链缺失时卡片整行变成空。
    """
    if not isinstance(data, dict):
        return ""
    for key in ("url", "download_url", "music_url"):
        url = _pick_http_url(data.get(key))
        if url:
            return url
    qualities = data.get("qualities")
    if not isinstance(qualities, list):
        return ""
    ranked = [
        item for item in qualities
        if isinstance(item, dict) and _pick_http_url(item.get("url"))
    ]
    if not ranked:
        return ""
    ranked.sort(key=_music_quality_rank, reverse=True)
    return _pick_http_url(ranked[0].get("url"))


# 「字段标签：值」形态的卡片文本行（QQ 官方机器人 Markdown 排版用）。
# 标签为 2~10 个非空白、非冒号字符；JSON 行、无冒号行不匹配。
_MD_FIELD_LINE_RE = re.compile(r"^([^\s：:]{2,10})(?:：|:)\s*(\S.*)$")
# 「字段标签：URL」整行形态（官方机器人按钮跳转候选行，
# 如 视频直链/原声链接/音频直链/歌词链接；兼容 Markdown 化后的 **标签**： 行）
_BUTTON_LINK_LINE_RE = re.compile(
    r"^(?:\*\*)?([^\s：:*]{2,6})(?:\*\*)?(?:：|:)\s*(https?://\S+)\s*$"
)
# 只承载「视频/实况：<直链>」的独立文本节点（官方机器人卡片已内含播放链接，需去重）
_VIDEO_LINK_ONLY_RE = re.compile(r"^(?:视频|实况)[：:]\s*https?://\S+$")


def _markdownize_card_text(text: str) -> str:
    """把纯文本摘要卡片转换为 Markdown 排版（仅加粗字段标签）。

    只处理「标签：值」形态的行；URL 行的标签同样加粗（值保持原样，链接仍可
    复制）。JSON 原文行（以 { [ " 开头）原样保留，避免破坏结构。
    非官方机器人平台不应调用本函数——加粗星号会被当普通字符显示。
    """
    out: List[str] = []
    for line in str(text).splitlines():
        stripped = line.lstrip()
        m = _MD_FIELD_LINE_RE.match(line)
        if m and "://" not in m.group(1) and stripped[:1] not in ('{', '[', '"'):
            out.append(f"**{m.group(1)}**：{m.group(2)}")
        else:
            out.append(line)
    return "\n".join(out)


# 官方机器人播放器卡片：URL 字段行 → 按钮 emoji 文案（label 上限 10 字符）
_PLAYER_BUTTON_LABELS = {
    "视频直链": "▶ 播放视频",
    "原声链接": "🎵 播放原声",
    "音频": "▶ 播放音乐",
    "音频直链": "▶ 播放音乐",
    "歌词链接": "📄 歌词",
    "原始链接": "🔗 原始链接",
    "主页链接": "🏠 主页",
    "实况链接": "🎞 播放实况",
}
_PLAYER_MUSIC_FIELDS = ("曲名", "音频")
_PLAYER_QUOTE_FIELDS = ("时长", "大小", "画质", "音质")
# 互动统计字段：统一放进卡片元信息块的最后一行
_PLAYER_STAT_FIELDS = ("播放量", "点赞", "评论", "收藏", "分享")
# 一张作品里有多个实况时的序号后缀（实况链接2 / 实况链接3 …）
_LIVE_LINK_SEQ_RE = re.compile(r"^(实况链接)(\d+)$")
# ── QQ 开放平台「消息按钮」上限（官方文档：消息按钮 / 发送群聊消息）────────
# keyboard.content.rows 最多 5 行，每行最多 5 个按钮（合计 25 个）；
# 单个按钮 render_data.label 最多 10 字符（超长由适配器静默截断）；
# 跳转按钮 action.data（URL）不得超过 1024 字节；同一键盘内按钮 id 必须唯一。
# 行数 >5 或单行 >5 时 AstrBot qqofficial 适配器会直接抛 ValueError，
# 导致整条带按钮的卡片被拒发并降级为无按钮卡片。
_QQ_KEYBOARD_MAX_ROWS = 5
_QQ_KEYBOARD_MAX_BUTTONS_PER_ROW = 5
_QQ_KEYBOARD_MAX_BUTTONS = _QQ_KEYBOARD_MAX_ROWS * _QQ_KEYBOARD_MAX_BUTTONS_PER_ROW
# 按钮少时仍按每行 3 个排（5 个一行太窄，文案会被截成省略号）；按钮多到
# 3 个一行超过 5 行放不下时，自动放宽为 4 个/行、5 个/行，把 25 个槽位用满。
_QQ_KEYBOARD_PREFERRED_BUTTONS_PER_ROW = 3
# 含实况的作品：第 1 行固定留给作品主按钮（原链接 / 原声），剩下 4 行 ×
# 每行最多 5 个 = 20 个按钮给实况；超过 20 个实况的链接由正文兜底显示。
_MAX_LIVE_LINKS = (_QQ_KEYBOARD_MAX_ROWS - 1) * _QQ_KEYBOARD_MAX_BUTTONS_PER_ROW

# ── 图集 / 实况：单卡片内嵌图片版式 ────────────────────────────────────────
# QQ 原生 Markdown 没有「九宫格」语法，只能把图片按块级排列：
# 首图大图 + 其余两列缩略图。宽高按真实比例等比缩放，避免被平台拉伸变形。
_GALLERY_LEAD_MAX = (520, 520)
_GALLERY_THUMB_MAX = (250, 250)
_GALLERY_THUMBS_PER_ROW = 2
# ── 图集「网格」版式（单卡图集观感）─────────────────────────────────────
# 参考官机图集卡片：元数据压在顶部，图片按 6 列小方图铺成网格，整本图集
# 一条消息看完。不画首图大图不只是为了好看 —— 首图那张标签本身要占掉
# 一整行大图的高度，省下的字节全部给后面多塞几张图（URL 才是真成本）。
# 6 列 56px 是清晰度和张数的折中：8 列 40px 缩略图太小，4 列又放不下几张。
_GALLERY_GRID_COLS = 6
_GALLERY_GRID_THUMB_PX = 56
# 网格图片标签除 URL 以外的固定字节：`![12 #40px #40px](` + `)`
_GALLERY_GRID_TAG_OVERHEAD = 20
# 旧版大图标签的固定开销：`![图集 9 #250px #250px](` + `)`
_GALLERY_TAG_OVERHEAD = 28
# 卡片正文字节预算：QQ 开放平台 markdown content 上限 4096 字节，留一点余量。
# 按 UTF-8 字节算而不是字符数：中文占 3 字节，按字符算会低估真实长度。
# 图片按顺序塞到预算用尽为止，数量不做硬限制（配置 official_gallery_max_images=0）。
_GALLERY_CARD_BYTE_BUDGET = 3900
# 卡片正文里「可牺牲」的直链行：预算不够时从尾部先丢这些，把空间让给图片。
# 「原始链接」不在其中 —— 那是回看完整列表的唯一入口，必须保留。
_CARD_DROPPABLE_LINK_RE = re.compile(
    r"^(实况链接\d*|视频链接|原声链接|音频直链|音频链接|音乐链接)：https?://"
)
# 只针对实况直链行：卡片里由配对块渲染，正文不再重复
_CARD_DROPPABLE_LIVE_RE = re.compile(r"^实况链接\d*：https?://")
# 摘要卡片文本里出现这些标记 → 判定为图集/实况作品，可以内嵌多图
_GALLERY_CARD_MARKERS = ("图集：共", "图集:共", "实况：共", "实况:共")
# 单卡模式下的张数说明行（「卡片内 12 张 / 共 80 张｜其余见原始链接」），
# 渲染时跟元数据排在一起、位于网格上方
_GALLERY_COUNT_LINE_RE = re.compile(r"^卡片内\s*\d+\s*张")
# 摘要里的「图集：共 N 张」——卡片内实际内嵌张数少于它时，要如实标出来，
# 否则群里看到「共 8 张」却只有 3 张，会以为是插件吞图
_GALLERY_DECLARED_RE = re.compile(r"图集[：:]\s*共\s*(\d+)\s*张")


# /bk卡片测试 的默认封面：QQ 开放平台 Markdown 文档里的示例图（公网可访问，
# 平台会下载转存）。仅用于样张自检，不参与真实解析。
_DEMO_COVER_URL = (
    "https://resource5-1255303497.cos.ap-guangzhou.myqcloud.com/"
    "abcmouse_word_watch/markdown/building.png"
)


# ── 图片 URL 瘦身 ────────────────────────────────────────────────────────
# 抖音图集签名 URL 平均 317 字节，其中 `from/s/se/sc/biz_tag/l` 全是统计参数：
# 实测删掉后 CDN 仍返回 206 + image/jpeg（只留 lk3s / x-expires / x-signature
# 这三个真正参与校验的），单张从 321 掉到 192 字节 —— 同样 3900 字节预算能
# 多放 60% 的图，这才是「一张卡片装完整本图集」的关键，跟图片显示尺寸无关
# （`#30px` 和 `#250px` 只差 2 字节，URL 才是成本）。
_SLIM_DROP_PARAMS = frozenset(
    {
        # 图片侧统计参数
        "from", "s", "se", "sc", "biz_tag", "l", "is_ai", "rc", "dy_q",
        "region", "watermark", "aid", "device_platform", "ts", "utm_source",
        "utm_medium", "utm_campaign", "share_token", "share_from",
        # 视频侧统计参数（a / ch / cr / br / qs / mime_type 等编码参数一律保留）
        "btag", "ref", "source", "sp", "ut",
    }
)
# 只动这几家图床：它们的签名只认 lk3s / x-expires / x-signature，
# 其余图床的参数可能是必需的，一律原样保留（宁可长一点也不冒 403 的险）。
_SLIM_HOST_SUFFIXES = (
    # 图片
    "douyinpic.com", "douyin.com", "iesdouyin.com", "snssdk.com",
    "byteimg.com", "xhscdn.com", "qpic.cn", "hdslb.com", "kugou.com",
    # 实况/视频（v3-chameleon.usergrowth.com.cn、v3-web.douyinvod.com 等）
    "douyinvod.com", "usergrowth.com.cn", "byteicdn.com", "douyincdn.com",
    "ixigua.com", "pstatp.com",
)


def _slim_image_url(url: str) -> str:
    """去掉图片 URL 里的纯统计参数（只动已知图床，其余原样返回）。

    按 `&` 切原始 query 后逐段判断，**不解码不重编码** —— `x-signature`
    里的 `%2F` / `%2B` / `%3D` 原样保留，避免签名被改写后 403。
    """
    u = str(url or "").strip()
    if "?" not in u or not u.startswith(("http://", "https://")):
        return u
    try:
        sp = urlsplit(u)
    except ValueError:
        return u
    host = (sp.hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in _SLIM_HOST_SUFFIXES):
        return u
    segments = sp.query.split("&")
    kept = [
        seg
        for seg in segments
        if seg and seg.split("=", 1)[0].strip().lower() not in _SLIM_DROP_PARAMS
    ]
    if len(kept) == len(segments):
        return u
    return urlunsplit((sp.scheme, sp.netloc, sp.path, "&".join(kept), ""))


def _slim_image_url_list(urls: Iterable[str], enabled: bool = True) -> List[str]:
    """按开关批量瘦身（保持顺序与长度，便于和原 URL 列表一一对应）。"""
    items = [str(u or "").strip() for u in urls]
    if not enabled:
        return items
    return [_slim_image_url(u) for u in items]


def _qq_md_image(url: str, width: int, height: int, alt: str = "cover") -> str:
    """QQ 原生 Markdown 内嵌图片语法（开放平台自动转存公网图片）。

    官方文档格式：![text #宽度px #高度px](图片URL)；URL 非 http(s) 返回空串。
    """
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        return ""
    return f"![{alt} #{int(width)}px #{int(height)}px]({u})"


# MV 卡片里的「切换画质」行标签：原画 / 4K / 2K / 1080p …
_MV_GEAR_LABEL_RE = re.compile(r"^(原画|4K\+?|2K|\d{3,4}p)$")


def _player_button_label(label: str) -> str:
    """字段标签 → 按钮/链接文案（「实况链接2」这类带序号的复用首个映射）。"""
    text = str(label or "").strip()
    mapped = _PLAYER_BUTTON_LABELS.get(text)
    if mapped:
        return mapped
    m = _LIVE_LINK_SEQ_RE.match(text)
    if m:
        return f"🎞 实况{m.group(2)}"
    # 画质按钮：▶ 原画 / ▶ 1080p
    if _MV_GEAR_LABEL_RE.match(text):
        return f"▶ {text}"
    return f"🔗 {text}"


# inline keyboard 按钮文案（与卡片正文的 Markdown 链接文案分开）。
# 依据 QQ 开放平台「消息按钮」文档：单行最多 5 个按钮，按钮排得越密
# 单个按钮越窄，label 一长就被客户端截成「播放…」；跳转按钮（type=0）
# 客户端还会自绘一个链接图标，label 里再带 🔗 就会出现两个链子图标。
# 因此按钮统一用 2~3 个汉字、不带 emoji，保证完整显示。
_QQ_KEYBOARD_LABELS = {
    "视频直链": "视频",
    "原声链接": "原声",
    "音频": "音乐",
    "音频直链": "音乐",
    "歌词链接": "歌词",
    "原始链接": "原链接",
    "主页链接": "主页",
    "实况链接": "实况",
}
# 按钮文案兜底上限：3 个汉字（约 9 字节）在 3 按钮一行时仍能完整显示
_QQ_KEYBOARD_LABEL_MAX = 3


def _keyboard_button_label(label: str) -> str:
    """字段标签 → keyboard 按钮文案（短到不会被客户端省略号截断）。"""
    text = str(label or "").strip()
    mapped = _QQ_KEYBOARD_LABELS.get(text)
    if mapped:
        return mapped
    m = _LIVE_LINK_SEQ_RE.match(text)
    if m:
        return f"实况{m.group(2)}"
    # 画质按钮（原画 / 4K / 1080p）本身够短，原样使用
    if _MV_GEAR_LABEL_RE.match(text):
        return text
    # 未知字段：去掉 emoji、空格等装饰字符再压短
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "", text) or "链接"
    return cleaned[:_QQ_KEYBOARD_LABEL_MAX]


# 实况按钮（剧集型按钮）的文案：实况 / 实况2 … 实况20
_LIVE_BUTTON_LABEL_RE = re.compile(r"^实况\d*$")
# 作品主按钮：固定排在第一行（有原声时两个并排，没有原声时原链接单独一行）
_QQ_KEYBOARD_PRIMARY_LABELS = ("原链接", "原声")


def _balanced_row_chunks(
    items: List[Any], max_per_row: int, max_rows: int
) -> List[List[Any]]:
    """按「行数最少、每行尽量平均」切分按钮。

    每行不超过 max_per_row，总行数不超过 max_rows；放不下的尾部按钮不进入
    keyboard（调用方的正文兜底逻辑会把它们作为普通链接显示）。
    """
    if not items or max_per_row <= 0 or max_rows <= 0:
        return []
    picked = list(items)[: max_per_row * max_rows]
    count = len(picked)
    row_count = (count + max_per_row - 1) // max_per_row
    base, extra = divmod(count, row_count)
    out: List[List[Any]] = []
    idx = 0
    for i in range(row_count):
        size = base + (1 if i < extra else 0)
        out.append(picked[idx : idx + size])
        idx += size
    return out


def _layout_keyboard_rows(labeled_items: List[Tuple[str, Any]]) -> List[List[Any]]:
    """把带文案标签的按钮排成 keyboard 行（遵守 QQ 5 行 × 每行 5 个上限）。

    - 没有实况按钮：沿用旧规则（≤15 个 3 个/行；16~20 个 4 个/行；21~25 个
      5 个/行），保持视频/音乐/MV 卡片既有版式；
    - 有实况按钮：第一行固定放作品主按钮「原链接 / 原声」——两个都有就并排，
      缺原声时原链接单独一行占满；其它作品按钮（视频/音乐/歌词/画质等）紧随
      其后；实况按钮从下一行开始按每行最多 5 个均衡排（6 个 → 3+3，7 个 →
      4+3，9 个 → 5+4，20 个 → 4 行 ×5），每行都尽量排满且文案显示正常。
    """
    items = [(str(label or ""), button) for label, button in labeled_items]
    if not items:
        return []
    lives = [b for label, b in items if _LIVE_BUTTON_LABEL_RE.match(label)]
    if not lives:
        buttons = [b for _label, b in items[:_QQ_KEYBOARD_MAX_BUTTONS]]
        count = len(buttons)
        per_row = max(
            _QQ_KEYBOARD_PREFERRED_BUTTONS_PER_ROW,
            (count + _QQ_KEYBOARD_MAX_ROWS - 1) // _QQ_KEYBOARD_MAX_ROWS,
        )
        per_row = min(per_row, _QQ_KEYBOARD_MAX_BUTTONS_PER_ROW)
        return [buttons[i : i + per_row] for i in range(0, count, per_row)]

    rows: List[List[Any]] = []
    primary: List[Any] = []
    used: set = set()
    for want in _QQ_KEYBOARD_PRIMARY_LABELS:
        for label, button in items:
            if label == want and id(button) not in used:
                primary.append(button)
                used.add(id(button))
                break
    if primary:
        rows.append(primary)  # 第一行：原链接 + 原声（有哪个放哪个）

    others = [
        button
        for label, button in items
        if not _LIVE_BUTTON_LABEL_RE.match(label) and id(button) not in used
    ]
    if others:
        # 其它作品主按钮放在实况前面，但至少给实况留 1 行
        reserve = 1 if lives else 0
        available = max(0, _QQ_KEYBOARD_MAX_ROWS - len(rows) - reserve)
        rows.extend(
            _balanced_row_chunks(
                others, _QQ_KEYBOARD_PREFERRED_BUTTONS_PER_ROW, available
            )
        )

    remaining_rows = max(0, _QQ_KEYBOARD_MAX_ROWS - len(rows))
    rows.extend(
        _balanced_row_chunks(lives, _QQ_KEYBOARD_MAX_BUTTONS_PER_ROW, remaining_rows)
    )
    return rows


# 卡片正文里的 Markdown 链接（`![` 开头的图片语法不匹配）
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\((https?://[^)\s]+)\)")
# 动作链接行里允许出现的分隔符：删掉链接后只剩这些字符 → 整行都是入口
_LINK_LINE_SEPARATORS = (
    "·", "｜", "|", " ", "\t", "\u200b", "\u200c", "\u200d", "\ufeff",
)


def _button_url_set(button_rows: List[Any]) -> set:
    """收集键盘按钮已覆盖的 URL，用于从正文里删掉重复的动作链接。"""
    urls: set = set()
    for row in button_rows or []:
        for button in getattr(row, "buttons", None) or []:
            action = getattr(button, "action", None)
            url = str(getattr(action, "url", "") or "").strip()
            if url:
                urls.add(url)
    return urls


def _strip_button_covered_links(card_md: str, covered: set) -> str:
    """删掉已被键盘按钮覆盖的正文链接，避免同屏上下两排入口。

    规则：
    - 图片行（`![`）与带说明文字的行保持原样，不整行删；
    - 纯链接行里，被按钮覆盖的链接直接去掉；全被覆盖则整行删除，
      只剩一部分（按钮装不下 / URL 超 1024 字节 / 按钮未启用）时保留
      未被覆盖的那些链接，作为正文兜底入口；
    - 按钮 URL 来自未瘦身的原始直链，而正文实况/视频链接可能是
      `_slim_image_url` 去掉统计参数后的地址，两边先统一成瘦身形态再比较，
      否则会被误判成「未覆盖」而让整行重复链接留在卡片上。
    """
    if not covered:
        return str(card_md or "")
    covered_norm: set = set()
    for raw_url in covered:
        url = str(raw_url or "").strip()
        if not url:
            continue
        covered_norm.add(url)
        covered_norm.add(_slim_image_url(url))

    def _is_covered(url: str) -> bool:
        return url in covered_norm or _slim_image_url(url) in covered_norm

    out: List[str] = []
    for line in str(card_md or "").splitlines():
        links = _MD_LINK_RE.findall(line)
        if not links or "![" in line:
            out.append(line)
            continue
        remainder = _MD_LINK_RE.sub("", line)
        for token in _LINK_LINE_SEPARATORS:
            remainder = remainder.replace(token, "")
        if remainder.strip():
            out.append(line)  # 链接前后还有文字（说明/标题），不能整行删
            continue
        kept = [
            m.group(0)
            for m in _MD_LINK_RE.finditer(line)
            if not _is_covered(m.group(2))
        ]
        if kept:
            out.append(" ".join(kept))
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _is_gallery_card_text(text: str) -> bool:
    """摘要卡片是否属于图集/实况作品（只有这类作品才需要卡片内嵌多图）。"""
    body = str(text or "")
    return any(marker in body for marker in _GALLERY_CARD_MARKERS)


def _byte_len(text: str) -> int:
    """UTF-8 字节数（QQ markdown 限制按字节算）。"""
    return len(str(text or "").encode("utf-8"))


def _gallery_image_limit(msg_cfg: Dict[str, Any], default: int = 0) -> int:
    """卡片内嵌图片数量上限；0 或负数 = 不限（只受字节预算约束）。"""
    return max(0, _to_int(msg_cfg.get("official_gallery_max_images"), default))


# 默认卡片预算：一条 17 图 + 7 实况的作品（图片 URL 瘦身后各 200 字节、
# 实况视频 320 字节）连元数据约 6.2KB，3900 装不下 —— 图全放就没有播放入口，
# 播放入口全列就没有图。默认按 6400 给足，两样都能要。
# 平台若真按 4096 拒收，`_resend_gallery_card_tighter()` 会收紧重发兜底。
_GALLERY_DEFAULT_BUDGET = 6400


def _gallery_byte_budget(msg_cfg: Dict[str, Any]) -> int:
    """卡片正文字节预算（默认 6400，可配置 600-8000）。"""
    raw = _to_int(msg_cfg.get("official_gallery_bytes"), _GALLERY_DEFAULT_BUDGET)
    return max(600, min(8000, raw))


def _gallery_continuation_pages(batch_cfg: Dict[str, Any]) -> int:
    """单卡装不下时最多再发几页续卡（0 = 不限，硬保护 20 页防刷屏）。"""
    raw = _to_int(batch_cfg.get("official_gallery_cards"), 3)
    if raw <= 0:
        return 20
    return max(1, min(20, raw))


def _gallery_grid_cols(msg_cfg: Dict[str, Any]) -> int:
    """图集卡片的网格列数；0 = 关闭网格（回到首图大图 + 两列缩略图）。

    参考版式是 6 列小方图：一屏能看完整本图集，比「一张大图 + 两列中图」
    省掉的首图位可以直接换成好几张缩略图。6 列比 8 列单图更清楚。
    """
    if not bool(msg_cfg.get("official_gallery_grid", True)):
        return 0
    raw = _to_int(msg_cfg.get("official_gallery_grid_cols"), _GALLERY_GRID_COLS)
    if raw <= 0:
        return 0
    return max(3, min(10, raw))


def _gallery_grid_thumb(msg_cfg: Dict[str, Any]) -> int:
    """网格小方图的边长（px）。列数 × 边长要能塞进卡片宽度，默认 6×56。"""
    raw = _to_int(msg_cfg.get("official_gallery_grid_thumb"), _GALLERY_GRID_THUMB_PX)
    return max(24, min(160, raw))


def _gallery_lead_image(msg_cfg: Dict[str, Any]) -> bool:
    """网格版式里是否仍保留一张首图大图（默认否，参考卡片没有大图）。"""
    return bool(msg_cfg.get("official_gallery_lead_image", False))


def _gallery_single_card(msg_cfg: Dict[str, Any]) -> bool:
    """图集是否严格一条消息（默认是：装不下的图不再补发续卡）。

    官机的观感问题全部来自「主卡 + 续页」：一条作品刷出好几张卡片。开启后
    只有一张卡，末尾标注卡片内张数，其余交给「原始链接」。
    """
    return bool(msg_cfg.get("official_gallery_single_card", True))


# 「实况播放入口」配置填这个值（或更大）= 全部实况都列出来
_LIVE_LINKS_ALL = 99


def _gallery_live_link_limit(msg_cfg: Dict[str, Any]) -> int:
    """网格版式里列出几条实况播放入口；**0 = 全部**（默认）。

    一条抖音实况视频直链瘦身后约 320 字节，等于 1.5 张图的预算；七个实况
    全列大约 2200 字节。默认全列（每个实况都能点开），想把这些字节让给
    图片的人再把它调成 1-3。
    """
    raw = _to_int(msg_cfg.get("official_gallery_live_links"), 0)
    if raw <= 0:
        return _LIVE_LINKS_ALL
    return max(1, min(_LIVE_LINKS_ALL, raw))


def _budget_live_links(
    pairs: List[Tuple[str, str]], limit: int, budget: int
) -> Tuple[List[Tuple[str, str]], int]:
    """按预算挑出能列几条实况播放入口，返回 (选中的对, 占用的字节数)。

    链接再多也不能把整张卡片顶爆：最多占预算的 55%，超了就少列几条，
    剩下的由「另 N 组实况见原始链接」兜住。预算极小、连一条都放不下时
    返回空列表（卡片仍能发出，只是没有播放入口）。
    """
    cap = max(0, int(budget * 0.55))
    picked: List[Tuple[str, str]] = []
    used = 0
    for pair in pairs:
        if len(picked) >= max(0, int(limit)):
            break
        vid = str(pair[1] or "").strip() if len(pair) > 1 else ""
        cost = (_byte_len(vid) + 24) if vid else 24
        if picked and used + cost > cap:
            break
        picked.append(pair)
        used += cost
    return picked, used


def _gallery_tag_overhead(grid_cols: int) -> int:
    """单张图片标签除 URL 以外的字节开销（网格小图标签更省）。"""
    return _GALLERY_GRID_TAG_OVERHEAD if grid_cols else _GALLERY_TAG_OVERHEAD


def _gallery_card_title(
    data: Any, payload: Dict[str, Any], cfg_sv: Dict[str, Any], fallback: str
) -> str:
    """续页卡片的标题：取作品标题/简介首行，压成单行短串。"""
    raw = _rel_data(data, cfg_sv.get("path_title") or "title", payload) or _rel_data(
        data, cfg_sv.get("path_desc") or "desc", payload
    )
    title = " ".join(str(raw or "").split())
    if not title:
        title = str(fallback or "图集")
    return title[:30]


def _gallery_declared_count(text: str) -> int:
    """摘要里声明的图集张数（「图集：共 N 张」），没有则返回 0。"""
    m = _GALLERY_DECLARED_RE.search(str(text or ""))
    try:
        return int(m.group(1)) if m else 0
    except (TypeError, ValueError):
        return 0


def _with_gallery_count_line(text: str, line: str) -> str:
    """把「卡片内 N 张 / 共 M 张」插在「图集：共 M 张」那一行之后。

    参考卡片的张数说明就贴在作者/张数下面、图片网格上方；直接追加到正文
    末尾会跑到图片后面，看起来像脚注。
    """
    marker = line.strip()
    if not marker:
        return text
    rows = str(text or "").splitlines()
    for idx, raw in enumerate(rows):
        head = raw.strip()
        if head.startswith(("图集：共", "图集:共", "实况：共", "实况:共")):
            rows.insert(idx + 1, marker)
            return "\n".join(rows)
    return f"{str(text or '').rstrip()}\n{marker}"


def _gallery_budget_urls(
    urls: Iterable[str],
    base_bytes: int,
    budget: int = _GALLERY_CARD_BYTE_BUDGET,
    overhead: int = _GALLERY_TAG_OVERHEAD,
) -> List[str]:
    """按卡片正文字节预算裁剪内嵌图片（至少保留首图）。

    图片按原始顺序塞进卡片，塞到预算用尽为止；调用方可以先用
    `_drop_card_link_lines()` 把非必要的直链行挤掉，腾出空间多放几张图。
    首图无条件保留：一张都没有的图集卡片没有意义。

    overhead 是单张标签除 URL 外的固定字节（网格小图比旧版大图更省），
    按实际标签宽度传，避免预算算多了导致整条卡片被平台拒收。
    """
    out: List[str] = []
    used = max(0, int(base_bytes))
    limit = max(200, int(budget))
    tag_cost = max(0, int(overhead))
    for raw in urls:
        u = str(raw or "").strip()
        if not u:
            continue
        cost = _byte_len(u) + tag_cost
        if out and used + cost > limit:
            break
        out.append(u)
        used += cost
    return out


def _live_pair_cost(pair: Tuple[str, str]) -> int:
    """一组实况（封面图 + 播放链接 + 分割线）在正文里占的字节数。"""
    img, vid = pair
    # `![实况 3 #250px #250px](url)` + `[🎞 播放实况 3](url)` + `***`
    return _byte_len(img) + _byte_len(vid) + 72


def _budget_live_pairs(
    pairs: Iterable[Tuple[str, str]],
    base_bytes: int,
    budget: int = _GALLERY_CARD_BYTE_BUDGET,
    force_first: bool = True,
) -> List[Tuple[str, str]]:
    """按字节预算裁剪实况配对块，**整对保留**（默认至少留第一对）。

    实况的封面与视频是绑定的：只放封面不放链接，用户点了没有反应；只留
    链接不放封面，又看不出是哪一张。所以这里按「对」为单位塞，装不下的整对
    交给续页，不切开。

    `force_first=False` 用于主卡片：前面可能已经被图集图片占满预算，此时宁可
    一对都不放（全交给续页），也不能撑爆 4096 字节让整条卡片被平台拒绝。
    """
    out: List[Tuple[str, str]] = []
    used = max(0, int(base_bytes))
    limit = max(200, int(budget))
    for pair in pairs:
        cost = _live_pair_cost(pair)
        if out and used + cost > limit:
            break
        if not out and not force_first and used + cost > limit:
            break
        out.append(pair)
        used += cost
    return out


def _live_pairs_from_text(
    text: str, gallery: List[str]
) -> List[Tuple[str, str]]:
    """没有原始数据时，从摘要文本 + 图集尾部推断实况「封面 ↔ 视频」配对。

    图集/实况作品的图片追加顺序固定为「封面 → 图集图 → 实况封面」，所以
    `实况封面：共 K 张` 说明了末尾 K 张的身份。实况链接行按序对应前若干张
    封面（正文只列前几条链接，配对也按同样的顺序取）。
    """
    vids: List[str] = []
    for line in str(text or "").splitlines():
        s = line.strip()
        if not _CARD_DROPPABLE_LIVE_RE.match(s):
            continue
        url = s.split("：", 1)[1].strip() if "：" in s else ""
        if url.startswith(("http://", "https://")) and url not in vids:
            vids.append(url)
    if not vids:
        return []
    m = re.search(r"实况封面[：:]\s*共\s*(\d+)\s*张", str(text or ""))
    cover_n = int(m.group(1)) if m else 0
    if cover_n < len(vids) or len(gallery) < cover_n:
        return []
    covers = gallery[-cover_n:]
    return [(covers[i], vids[i]) for i in range(len(vids))]


def _strip_live_link_lines(text: str) -> str:
    """去掉「实况链接N：url」行。

    卡片模式下这些直链由实况配对块渲染（封面下方紧跟自己的链接），正文里
    再写一遍既重复又白占字节；纯文本/其它平台仍走原文本，不经过这里。
    """
    kept: List[str] = []
    for line in str(text or "").splitlines():
        if _CARD_DROPPABLE_LIVE_RE.match(line.strip()):
            continue
        kept.append(line)
    return "\n".join(kept)


def _drop_card_link_lines(text: str, keep: int = 1) -> str:
    """丢一条「可牺牲」的直链行（实况/视频/原声），给图片腾出字节。

    从后往前丢（实况链接3 → 2 → 视频链接），`keep` 指定至少保留几条，
    保证卡片里始终有播放实况的入口；`原始链接` 行不参与丢弃。
    没有可丢的行时原样返回，调用方据此停止循环。
    """
    lines = str(text or "").splitlines()
    hits = [i for i, line in enumerate(lines) if _CARD_DROPPABLE_LINK_RE.match(line.strip())]
    if len(hits) <= max(0, int(keep)):
        return text
    drop = hits[-1]
    return "\n".join(lines[:drop] + lines[drop + 1:])


def _shrink_card_text(text: str, line_max: int = 140) -> str:
    """压缩卡片正文里的超长行（简介/标签），避免正文超过平台长度上限。

    只截断纯文本行；以 URL 结尾的行（视频直链/实况链接/原始链接）必须保持
    完整，截断会让链接失效。图片行由 _gallery_budget_urls 单独控制。
    """
    out: List[str] = []
    for line in str(text or "").splitlines():
        if len(line) > line_max and not re.search(r"https?://\S+$", line):
            out.append(line[:line_max].rstrip() + "…")
        else:
            out.append(line)
    return "\n".join(out)


def _render_player_card_md(
    text: str,
    *,
    cover_url: str = "",
    buttons_enabled: bool = False,
    cover_size: Optional[Tuple[int, int]] = None,
    gallery_images: Optional[List[str]] = None,
    gallery_sizes: Optional[List[Optional[Tuple[int, int]]]] = None,
    live_pairs: Optional[List[Tuple[str, str]]] = None,
    live_pair_sizes: Optional[List[Optional[Tuple[int, int]]]] = None,
    grid_cols: int = 0,
    grid_thumb_px: int = _GALLERY_GRID_THUMB_PX,
    lead_image: bool = True,
    compact_meta: bool = False,
    live_link_limit: int = _MAX_LIVE_LINKS,
) -> str:
    """把摘要卡片文本渲染为 QQ 官方机器人「播放器卡片」Markdown。

    版式（仅官方原生 Markdown 场景使用，语法见 QQ 开放平台文档）：
    - `## 🎬/🎵 标题` 头部（按 卡片是否含 曲名/音频 字段自动识别音乐）；
    - 内嵌封面图（视频 560x315、音乐 300x300，开放平台转存公网图片）；
    - 纯视频/MV 走「App 分享卡」版式：标题用正文加粗（不再 `##` 大标题），
      作者/发布时间、时长/大小/画质、互动统计各占一行块引用，链接收成一行；
    - 音乐卡片保留 `##` 标题 + 方形封面 + 加粗字段，时长/音质用块引用；
    - 图集/实况：图片全部内嵌进同一张卡片（首图大图 + 其余两列缩略图），
      让一条作品只留一张卡片，而不是每张图各发一条消息；
    - grid_cols>0 时改用「网格」版式：等宽小方图按 grid_cols 列铺开，
      lead_image=False 连首图大图也不画（参考官机图集卡片的观感），
      compact_meta=True 把字段行去掉加粗、块引用压成一行竖线分隔的短行；
    - 实况（live_pairs）：封面图 + 该封面自己的播放链接成对成组，组间用
      `***` 分割 —— 实况的 image 与 video 一一对应，不能拆开排；
    - URL 字段保留为 Markdown 链接（buttons_enabled 只决定是否额外挂
      keyboard 按钮；按钮权限不可靠，链接不能丢）；
    - 结尾不补 `***` 分割线：末尾没有后续段落时 QQ 客户端会把它渲染成
      字面星号，正好顶在 keyboard 按钮上方；解析失败时退回 Markdownize 结果。
    """
    fields: List[Tuple[str, str]] = []
    extra: List[str] = []
    for line in str(text).splitlines():
        s = line.strip()
        if not s:
            continue
        if s[:1] in ("{", "[", '"'):
            extra.append(s)
            continue
        m = _MD_FIELD_LINE_RE.match(s)
        if m and "://" not in m.group(1):
            fields.append((m.group(1).strip("*"), m.group(2).strip()))
        elif _GALLERY_COUNT_LINE_RE.match(s):
            # 「卡片内 N 张 / 共 M 张」这类张数说明跟元数据同级，排在图片上方
            # （参考卡片里「共80张」就在标题/作者下面，不在图片后面）
            fields.append(("", s))
        else:
            extra.append(s)
    if not fields:
        return _markdownize_card_text(text)
    label_set = {label for label, _ in fields}
    # 类型=MV 时强制走视频版式（🎬 + 16:9 大图 + ▶ 播放视频）：
    # 曲名/音频 一旦同时存在会把卡片拉回音乐版式（🎵 + 300x300 封面）
    is_mv = any(
        label == "类型" and str(value).strip().upper() == "MV" for label, value in fields
    )
    is_music = (not is_mv) and any(key in label_set for key in _PLAYER_MUSIC_FIELDS)
    is_live = any(label == "类型" and value == "实况" for label, value in fields)
    alt_prefix = "实况" if is_live else "图集"
    title = ""
    for key in ("曲名", "标题"):
        for label, value in fields:
            if label == key and value and value != "—":
                title = " ".join(value.split())
                break
        if title:
            break
    if len(title) > 32:
        title = title[:32] + "…"

    # 实况配对：封面 / 视频都是公网 URL 才成对。配对块自带播放链接，所以
    # 配对块的封面从图集里剔除，避免同一张图在卡片里出现两次。
    pairs: List[Tuple[str, str]] = []
    pair_sizes = list(live_pair_sizes or [])
    for raw in live_pairs or []:
        img = str(raw[0] or "").strip()
        vid = str(raw[1] or "").strip() if len(raw) > 1 else ""
        if not _is_http_url(img):
            continue
        if not _is_http_url(vid):
            vid = ""
        pairs.append((img, vid))
    # 网格版式下实况改成「封面进网格 + 链接集中」：
    # 旧版每对都是 `***` + 250px 封面 + 一行播放链接，一对要吃掉
    # 封面URL + 视频URL + 72 字节 —— 十组实况就能把整张卡片的预算吃光，
    # 图集图只剩一两张的位置（17 图 + 7 实况的主卡只塞进 5 张图就是这么来的）。
    grid_live = bool(grid_cols) and bool(pairs)
    if grid_live:
        pair_covers: set = set()  # 封面不再从图集里剔除，直接进网格
    else:
        pair_covers = {img for img, _ in pairs}

    # 图集/实况图片：去重保序，只有公网 URL 能内嵌
    gallery: List[str] = []
    sizes: List[Optional[Tuple[int, int]]] = []
    raw_sizes = list(gallery_sizes or [])
    for idx, raw in enumerate(gallery_images or []):
        u = str(raw or "").strip()
        if not _is_http_url(u) or u in gallery or u in pair_covers:
            continue
        gallery.append(u)
        sizes.append(raw_sizes[idx] if idx < len(raw_sizes) else None)
    # 封面不在图集里（例如作品封面与图集首图不同）时，把它并入图集做首图，
    # 避免「有图集就不画封面」导致封面丢失
    if (
        gallery
        and _is_http_url(cover_url)
        and cover_url not in gallery
        and cover_url not in pair_covers
    ):
        gallery.insert(0, cover_url)
        sizes.insert(0, cover_size if cover_size else None)  # 尺寸列表跟着前移

    def _native_size(index: int) -> Tuple[int, int]:
        """探测到的图片尺寸（仅用于取宽高比）；探测失败按 4:3 渲染。"""
        if 0 <= index < len(sizes):
            size = sizes[index]
            if isinstance(size, tuple) and len(size) == 2:
                try:
                    width, height = int(size[0]), int(size[1])
                except (TypeError, ValueError):
                    width = height = 0
                if width > 0 and height > 0:
                    return width, height
        return 4, 3

    emoji = "🎵" if is_music else (
        "🎞" if (is_live or pairs) else ("🖼" if gallery else "🎬")
    )
    # App 分享卡版式：纯视频/MV 卡片（无图集、无实况、非音乐）不再用 `##`
    # 大标题，标题降为正文加粗，作者/时间合成一行，元信息仍用块引用 ——
    # 整张卡更接近抖音原生分享卡。
    is_app_card = not is_music and not is_live and not gallery and not pairs
    if is_app_card:
        out: List[str] = [f"**{title or '播放卡片'}**"]
    else:
        out: List[str] = [f"## {emoji} {title or '播放卡片'}"]
    # 网格版式：图集不再画首图大图（参考卡片就是纯网格），除非显式要求保留
    use_grid = bool(grid_cols) and bool(gallery)
    grid_px = max(16, int(grid_thumb_px or _GALLERY_GRID_THUMB_PX))
    draw_lead = (not use_grid) or bool(lead_image)
    head = ""
    if gallery and draw_lead:
        lead_w, lead_h = _fit_cover_size(*_native_size(0), *_GALLERY_LEAD_MAX)
        head = _qq_md_image(gallery[0], lead_w, lead_h, alt=f"{alt_prefix} 1")
    if not head and cover_url and not gallery:
        if cover_size and len(cover_size) == 2:
            img_w, img_h = int(cover_size[0]), int(cover_size[1])
        else:
            img_w, img_h = (300, 300) if is_music else (560, 315)
        head = _qq_md_image(cover_url, img_w, img_h)
    if head:
        out.extend(("", head))
    quote_bits: List[str] = []
    stat_bits: List[str] = []
    body: List[str] = []
    app_meta: List[str] = []
    app_stats: List[str] = []
    app_body: List[str] = []
    app_links: List[str] = []
    avatar_url = ""
    for label, value in fields:
        # 头像不是跳转目标：取出来单独作为小图，避免被当成「🔗 头像」链接
        if label == "头像":
            if value.startswith(("http://", "https://")):
                avatar_url = value
            continue
    for label, value in fields:
        if label in ("标题", "曲名", "头像"):
            continue  # 标题已做成 heading，头像单独渲染
        if not label:
            # 「卡片内 N 张 / 共 M 张」这类无标签行：原样成段，不加冒号
            (app_body if is_app_card else body).append(value)
            continue
        is_url = value.startswith(("http://", "https://"))
        # 实况直链已由配对块渲染（封面下紧贴自己的播放链接），正文不再重复
        if pairs and (label == "实况链接" or _LIVE_LINK_SEQ_RE.match(label)):
            continue
        if label in _PLAYER_QUOTE_FIELDS:
            quote_bits.append(f"{label} {value}")
        elif label in _PLAYER_STAT_FIELDS:
            (app_stats if is_app_card else stat_bits).append(f"{label} {value}")
        elif is_url:
            # Markdown 链接写进正文：有没有 keyboard 权限都能单击跳转
            link_md = f"[{_player_button_label(label)}]({value})"
            (app_links if is_app_card else body).append(link_md)
        elif is_app_card:
            # App 卡：作者/发布时间进元信息块，类型不展示
            if label == "作者":
                app_meta.insert(0, f"作者 {value}")
            elif label == "发布时间":
                app_meta.append(f"发布时间 {value}")
            elif label == "类型":
                continue
            elif label == "标签":
                app_body.append(
                    value
                    if value.startswith("#")
                    else " ".join(f"#{tag}" for tag in value.split())
                )
            elif label == "简介":
                app_body.append(value)
            else:
                app_body.append(f"{label}：{value}")
        else:
            if label == "作者" and avatar_url:
                # QQ 原生 Markdown 不支持行内图文混排，头像只能作为块级小图贴在作者上方
                body.append(f"![avatar #64px #64px]({avatar_url})")
            # 网格版式用普通字重（参考卡片里 来源/作者/张数 都是正文样式），
            # 加粗标签留给短视频/音乐卡片，避免图集卡片看起来像字段表
            body.append(f"{label}：{value}" if compact_meta else f"**{label}**：{value}")
    if is_app_card:
        meta_lines: List[str] = []
        # 作者、发布时间各占一行；时长等参数与互动统计各压成一行
        meta_lines.extend(app_meta)
        if quote_bits:
            meta_lines.append(" · ".join(quote_bits))
        if app_stats:
            meta_lines.append(" · ".join(app_stats))
        if meta_lines:
            # 连续 `>` 行在 QQ Markdown 里是同一个块引用：
            # 作者、发布时间、参数、统计逐行排列，视觉上对齐
            out.extend(("", *[f"> {line}" for line in meta_lines]))
        if app_body:
            out.extend(("", *app_body))
        if app_links:
            out.extend(("", " · ".join(app_links)))
    else:
        if body:
            out.extend(("", *body))
        if quote_bits:
            # 紧凑模式下把 时长/大小/画质 压成一行竖线分隔，省掉块引用的缩进感
            sep = " ｜ " if compact_meta else " · "
            out.extend(
                ("", sep.join(quote_bits) if compact_meta else "> " + sep.join(quote_bits))
            )
        if stat_bits:
            # 音乐卡：互动统计单独一行，样式与时长行一致
            out.extend(("", "> " + " · ".join(stat_bits)))
    # 图集/实况其余图片：网格版式按 grid_cols 列铺小方图，旧版两列一排
    # （Markdown 无表格/网格语法，靠空格并排，由客户端自行折行）
    thumbs: List[str] = []
    start = 1 if draw_lead else 0
    for index in range(start, len(gallery)):
        if use_grid:
            # 自适应比例：宽度统一用配置的边长，高度按真实宽高比算 ——
            # 强写正方形会把 3:4 的竖图压扁（封面尤其明显）。
            # 探测不到尺寸时按 4:3 兜底；极端长图钳制在 0.4x~2.5x 之间，
            # 否则一张 1:5 的竖图能把整行撑到半屏。
            native_w, native_h = _native_size(index)
            img_w = grid_px
            img_h = int(round(grid_px * native_h / max(1, native_w)))
            img_h = max(int(grid_px * 0.4), min(img_h, int(grid_px * 2.5)))
            img = _qq_md_image(gallery[index], img_w, img_h, alt=str(index + 1))
        else:
            img_w, img_h = _fit_cover_size(*_native_size(index), *_GALLERY_THUMB_MAX)
            img = _qq_md_image(
                gallery[index], img_w, img_h, alt=f"{alt_prefix} {index + 1}"
            )
        if img:
            thumbs.append(img)
    per_row = int(grid_cols) if use_grid else _GALLERY_THUMBS_PER_ROW
    rows = [
        " ".join(thumbs[i : i + per_row]) for i in range(0, len(thumbs), per_row)
    ]
    if rows:
        out.extend(("", *rows))
    # 实况配对块：一张封面 + 它自己的播放链接，成组出现，组间 `***` 分隔。
    # 实况的 image / video 是同一段动态的两面，拆开排就没有意义了。
    # 网格版式例外：封面已经在上面那张网格里，这里只列播放链接（最多
    # _MAX_LIVE_LINKS 条），把省下来的字节留给图片。
    if grid_live:
        live_links = [
            f"[🎞 播放实况 {idx + 1}]({vid})"
            for idx, (_img, vid) in enumerate(pairs)
            if vid
        ]
        link_limit = max(0, int(live_link_limit))
        if live_links and link_limit:
            out.extend(("", " ".join(live_links[:link_limit])))
    for idx, (img_url, vid_url) in enumerate(pairs if not grid_live else []):
        size = (
            pair_sizes[idx]
            if idx < len(pair_sizes) and isinstance(pair_sizes[idx], tuple)
            else None
        )
        if isinstance(size, tuple) and len(size) == 2:
            try:
                native = (int(size[0]), int(size[1]))
            except (TypeError, ValueError):
                native = (4, 3)
            if min(native) <= 0:
                native = (4, 3)
        else:
            native = (4, 3)
        img_w, img_h = _fit_cover_size(*native, *_GALLERY_THUMB_MAX)
        img = _qq_md_image(img_url, img_w, img_h, alt=f"实况 {idx + 1}")
        if not img:
            continue
        out.extend(("", "***", "", img))
        if vid_url:
            out.append(f"[🎞 播放实况 {idx + 1}]({vid_url})")
    if extra:
        # 音乐歌词：extra 里第一行是「歌词预览：」，标题由这里统一加粗，
        # 避免正文再出现一遍裸标签（旧版会重复显示「歌词预览」两次）。
        lyric_lines = [line for line in extra if line.strip() != "歌词预览："]
        if is_music and lyric_lines and any(
            "歌词" in line or len(line) > 40 for line in lyric_lines
        ):
            out.extend(("", "**歌词预览**", *lyric_lines))
        else:
            out.extend(("", *extra))
    return "\n".join(out)


def _clean_meta(value: Any) -> str:
    """清洗上游元数据：None / 空白 / 占位符统一视为无内容。"""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).strip()
    if not text or text.lower() in _META_PLACEHOLDERS:
        return ""
    return text


def _first_meta(data: Any, paths: Iterable[Any], json_root: Any) -> str:
    """按候选路径顺序取第一个有效值（跳过空值与"未知"占位符）。"""
    for path in paths:
        if not path:
            continue
        value = _clean_meta(_rel_data(data, str(path), json_root))
        if value:
            return value
    return ""


def _format_audio_size(value: Any) -> str:
    """音频大小：纯数字按 1024 进制换算；已是 "26.86 MB" 之类的文本原样保留。"""
    text = _clean_meta(value)
    if not text:
        return ""
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return _format_size_label(text)
    return text


def _format_bitrate(value: Any) -> str:
    """码率：bps → kbps / Mbps 可读文本。"""
    text = _clean_meta(value)
    if not text:
        return ""
    try:
        bps = float(text)
    except (TypeError, ValueError):
        return ""
    if not bps > 0:
        return ""
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.2f}".rstrip("0").rstrip(".") + "Mbps"
    return f"{bps / 1000:.0f}kbps"


def _format_music_quality(value: Any) -> str:
    """音质等级：命中映射表返回中文，否则原样返回。"""
    text = _clean_meta(value)
    if not text:
        return ""
    return _MUSIC_QUALITY_LABELS.get(text.lower(), text)


def _is_http_url(text: Any) -> bool:
    return str(text or "").strip().lower().startswith(("http://", "https://"))


# LRC 时间轴 [01:20.30]、汽水音乐逐字标签 <0,260,0> 与 [1980,1990] 行首时间轴
_LRC_TIMESTAMP_RE = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]|\[\d+,\d+(?:,\d+)*\]")
_KARAOKE_TAG_RE = re.compile(r"<\d+(?:,\d+){1,3}>")


def _clean_lyric_preview(lyric: Any, *, max_lines: int = 6, max_chars: int = 300) -> str:
    """把 LRC / 逐字歌词转为可读纯文本预览（去掉时间轴与卡拉OK标签）。"""
    text = str(lyric or "").strip()
    if not text:
        return ""
    candidates: List[str] = []
    for raw in text.splitlines() or [text]:
        line = _KARAOKE_TAG_RE.sub("", _LRC_TIMESTAMP_RE.sub("", raw)).strip()
        if line:
            candidates.append(line)
    if not candidates:
        candidates = [text]
    truncated = len(candidates) > max_lines
    preview = "\n".join(candidates[:max_lines])
    if len(preview) > max_chars:
        return preview[:max_chars] + "…"
    return preview + "…" if truncated else preview


def _extract_music_fields(
    data: Any,
    json_root: Any,
    *,
    title_p: str = "",
    author_p: str = "",
    cover_p: str = "",
    audio_p: str = "",
    lyric_p: str = "",
    album_p: str = "",
    size_p: str = "",
    level_p: str = "",
) -> Dict[str, str]:
    """按统一契约抽取音乐字段：多路径兜底 + 占位符过滤 + 可读化转换。

    配置的字段路径优先，其后跟随各平台常见字段名兜底，避免上游改字段后
    卡片直接变成 `曲名：—`。候选顺序以《音乐解析统一 JSON 格式 2.0》
    字段名（name/singer/album/label/br/duration_ms/qualities[]）为先，
    1.0 旧字段名（albumname/artistsname/ar_name/al_name 等）作为兜底保留。
    """
    data_obj = data if isinstance(data, dict) else {}
    # 2.0：type=music（音频）/mv（音乐视频）；1.0 无此字段
    mtype = str(data_obj.get("type") or "").strip().lower()
    # 2.0：试听片段标记（boolean，_clean_meta 会过滤 bool，需单独读取）
    preview = data_obj.get("preview") is True or _clean_meta(
        data_obj.get("preview")
    ).lower() in ("true", "1")
    qualities_text = _summarize_music_qualities(data_obj.get("qualities"))
    audio = _first_meta(data, (audio_p, "url", "download_url", "music_url"), json_root)
    if not audio:
        # 2.0 兼容：主 url 缺失时按 quality_type 降序取最高可播档位
        audio = _music_main_url(data_obj)
    level_raw = _first_meta(
        data, (level_p, "label", "level", "video_meta.quality", "quality"), json_root
    )
    level_text = _format_music_quality(level_raw)
    if not level_text:
        # 2.0：label/level 均缺失时按 quality_type 统一编号映射中文标签
        qt = data_obj.get("quality_type")
        if isinstance(qt, int) and not isinstance(qt, bool):
            level_text = _MUSIC_QUALITY_TYPE_LABELS.get(qt, "")
    # 互动统计：2.0 的 extra 是平台附加信息，字段不固定；兼容
    # extra.statistics（视频 3.0 口径）、extra 直挂（MV 旧口径）与顶层 statistics。
    extra_obj = data_obj.get("extra") if isinstance(data_obj.get("extra"), dict) else {}
    stats_obj: Any = {}
    for candidate in (
        extra_obj.get("statistics"),
        data_obj.get("statistics"),
        extra_obj.get("stats"),
        data_obj.get("stats"),
    ):
        if isinstance(candidate, dict) and candidate:
            stats_obj = candidate
            break
    if not stats_obj and any(
        key in extra_obj
        for key in (
            "play_count", "digg_count", "comment_count",
            "collect_count", "share_count",
        )
    ):
        stats_obj = extra_obj
    return {
        "title": _first_meta(
            data,
            (title_p, "name", "title", "songname", "song_name", "albumname"),
            json_root,
        ),
        "author": _first_meta(
            data,
            (
                author_p, "singer", "artists.0.name", "artistsname",
                "artist_name", "artist", "author", "ar_name", "singers",
            ),
            json_root,
        ),
        "avatar": _first_meta(
            data, ("artists.0.avatar", "author_info.avatar_url", "extra.author_avatar"), json_root
        ),
        "desc": _first_meta(data, ("extra.desc", "desc", "description"), json_root),
        "play": _format_count(stats_obj.get("play_count")),
        "digg": _format_count(stats_obj.get("digg_count")),
        "comment": _format_count(stats_obj.get("comment_count")),
        "collect": _format_count(stats_obj.get("collect_count")),
        "share": _format_count(stats_obj.get("share_count")),
        "cover": _first_meta(
            data, (cover_p, "cover", "pic", "cover_url", "artistsmedium_avatar_url.0"), json_root
        ),
        "audio": audio,
        "lyric": _first_meta(data, (lyric_p, "lyric", "tlyric"), json_root),
        "album": _first_meta(
            # 1.0 汽水的 albumname 存的是曲名而非专辑名，故 al_name 优先于 albumname
            data, (album_p, "album", "al_name", "albumname"), json_root
        ),
        "size": _format_audio_size(
            _first_meta(data, (size_p, "size", "Size", "video_meta.size"), json_root)
        ),
        "format": _first_meta(
            data, ("format", "Format", "video_meta.vtype", "video_meta.codec_type", "Codec"), json_root
        ).upper(),
        "level": level_text,
        "bitrate": _format_bitrate(
            _first_meta(data, ("br", "Bitrate", "bitrate", "video_meta.bitrate"), json_root)
        ),
        "duration": _format_duration_from_ms(
            _first_meta(data, ("full_duration_ms", "duration_ms"), json_root)
        ),
        "preview": "1" if preview else "",
        "mtype": mtype,
        "qualities": qualities_text,
    }


def _format_mv_card(
    plat: str,
    fields: Mapping[str, str],
    *,
    gear_links: Optional[List[Tuple[str, str]]] = None,
    selected_url: str = "",
) -> str:
    """MV 卡片：按「播放器」版式排，字段名与短视频卡片对齐。

    `_render_player_card_md` 认「标题/视频直链」为视频卡片，会画出 16:9 大图
    和「▶ 播放视频」；纯文本平台（合并转发/逐条）则是一段可复制的摘要。
    刻意不输出「曲名/音频」：那两个标签会把卡片拉回音乐版式（🎵 + 300x300 封面）。

    gear_links 是「档位名 → 直链」：每档单独一行，官方机器人会把它们变成
    「▶ 原画 / ▶ 1080p …」按钮，等于给了个画质选择器。选中档已经在
    「视频直链」里，这里跳过避免同一 URL 出现两次。
    """
    lines = [f"平台：{_MUSIC_PLATFORM_LABELS.get(plat, plat)}"]
    lines.append(f"标题：{fields['title']}" if fields.get("title") else "标题：—")
    lines.append("类型：MV")
    if fields.get("author"):
        lines.append(f"作者：{fields['author']}")
    if fields.get("avatar"):
        lines.append(f"头像：{fields['avatar']}")
    if fields.get("duration"):
        lines.append(f"时长：{fields['duration']}")
    if fields.get("size"):
        lines.append(f"大小：{fields['size']}")
    quality_bits = [fields[k] for k in ("level", "format", "bitrate") if fields.get(k)]
    if quality_bits:
        lines.append("画质：" + " · ".join(quality_bits))
    if fields.get("qualities"):
        lines.append(f"清晰度档：{fields['qualities']}")
    for stat_label, stat_key in (
        ("播放量", "play"), ("点赞", "digg"), ("评论", "comment"),
        ("收藏", "collect"), ("分享", "share"),
    ):
        if fields.get(stat_key):
            lines.append(f"{stat_label}：{fields[stat_key]}")
    desc = str(fields.get("desc") or "").strip()
    if desc and desc != str(fields.get("title") or "").strip():
        lines.append(f"简介：{desc}")
    lines.append(f"视频直链：{str(fields.get('audio') or '').strip()}")
    # 切换画质：每档一条，最多 4 条（卡片正文有 4096 字节上限，直链动辄 700+ 字符）
    picked = str(selected_url or fields.get("audio") or "").strip()
    for label, url in (gear_links or [])[:5]:
        link = str(url or "").strip()
        if not link or link == picked:
            continue
        candidate = f"{label}：{link}"
        # 超预算就不再追加：宁可少一个按钮，也不要平台拒收整条卡片
        if _byte_len("\n".join([*lines, candidate])) > _GALLERY_CARD_BYTE_BUDGET:
            break
        lines.append(candidate)
    return "\n".join(lines)


def _format_music_card(
    plat: str,
    fields: Mapping[str, str],
    *,
    gear_links: Optional[List[Tuple[str, str]]] = None,
    selected_url: str = "",
) -> str:
    """渲染音乐解析卡片：平台名中文化，空字段按契约省略对应行。

    音频/歌词直链始终完整展示（截断后的链接无法复制使用）。
    2.0 新增：type=mv 类型行、时长（毫秒换算）与试听片段提示、
    qualities[] 多音质摘要行。type=mv 走 `_format_mv_card` 的视频版式。
    """
    if str(fields.get("mtype") or "").strip().lower() == "mv":
        return _format_mv_card(
            plat, fields, gear_links=gear_links, selected_url=selected_url
        )
    lines = [f"平台：{_MUSIC_PLATFORM_LABELS.get(plat, plat)}"]
    lines.append(f"曲名：{fields['title']}" if fields.get("title") else "曲名：—")
    if fields.get("author"):
        lines.append(f"艺人：{fields['author']}")
    if fields.get("album"):
        lines.append(f"专辑：{fields['album']}")
    if fields.get("duration"):
        duration_line = f"时长：{fields['duration']}"
        if fields.get("preview"):
            duration_line += "（试听片段）"
        lines.append(duration_line)
    if fields.get("size"):
        lines.append(f"大小：{fields['size']}")
    quality_bits = [fields[k] for k in ("format", "level", "bitrate") if fields.get(k)]
    if quality_bits:
        lines.append("音质：" + " · ".join(quality_bits))
    if fields.get("qualities"):
        lines.append(f"音质档：{fields['qualities']}")
    for stat_label, stat_key in (
        ("播放量", "play"), ("点赞", "digg"), ("评论", "comment"),
        ("收藏", "collect"), ("分享", "share"),
    ):
        if fields.get(stat_key):
            lines.append(f"{stat_label}：{fields[stat_key]}")
    lines.append(f"音频：{str(fields.get('audio') or '').strip()}")
    lyric = str(fields.get("lyric") or "")
    if lyric:
        if _is_http_url(lyric):
            lines.append(f"歌词链接：{lyric.strip()}")
        else:
            preview = _clean_lyric_preview(lyric)
            if preview:
                lines.append("歌词预览：\n" + preview)
    return "\n".join(lines)


def _format_size_label(size: Any) -> str:
    """把字节数格式化为 1024 进制标签（≤2 位小数、不留尾随 0）。

    契约示例：39245943 -> "37.43MB"、1048576 -> "1MB"、0 -> ""。
    """
    if isinstance(size, bool):
        return ""
    try:
        value = float(size)
    except (TypeError, ValueError):
        return ""
    if not (value > 0) or value != value or value in (float("inf"), float("-inf")):
        return ""
    index = 0
    while value >= 1024 and index < len(_SIZE_UNITS) - 1:
        value /= 1024.0
        index += 1
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text}{_SIZE_UNITS[index]}"


def _format_duration(seconds: Any) -> str:
    """把秒数格式化为 mm:ss / hh:mm:ss；非法、非正数返回空串。"""
    if isinstance(seconds, bool):
        return ""
    try:
        total = float(seconds)
    except (TypeError, ValueError):
        return ""
    if not (total > 0) or total != total or total in (float("inf"), float("-inf")):
        return ""
    total_int = int(total)
    hours, remainder = divmod(total_int, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _normalize_unix_seconds(value: Any) -> int:
    """把作品时间戳归一化为 Unix 秒。

    契约要求：≥ 1000000000000 的数值按毫秒处理（除以 1000 并截断小数），
    仅接受可表示、有限的合法时间戳，其余返回 0。
    """
    if isinstance(value, bool):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not (number > 0) or number != number or number in (float("inf"), float("-inf")):
        return 0
    if number >= 1_000_000_000_000:
        number /= 1000.0
    seconds = int(number)
    if seconds < 1 or seconds > 253402300799:  # 9999-12-31 23:59:59 UTC 上界
        return 0
    return seconds


def _format_publish_time(create_time: Any, publish_time: Any = None) -> str:
    """优先采用接口已格式化的 publish_time，否则由 create_time 推导。

    推导结果固定为 Asia/Shanghai 的 YYYY-MM-DD HH:mm:ss；未知返回空串。
    """
    text = str(publish_time or "").strip()
    if text and ("-" in text or ":" in text):
        return text
    seconds = _normalize_unix_seconds(create_time or text)
    if not seconds:
        return ""
    try:
        moment = datetime.fromtimestamp(seconds, tz=_CN_TZ)
    except (OverflowError, OSError, ValueError):
        return ""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _normalize_resource_type(value: Any) -> str:
    return str(value or "").strip().lower()


def _to_int(value: Any, default: int) -> int:
    """容错地把配置值转为 int：None/空/非数字回退默认值，避免解析崩溃。"""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _first_int(value: Any) -> int:
    """从文本里取出第一个整数（兼容全角数字与夹杂占位符）。

    指令参数常被客户端拼上别的字符，例如 `2[表情:1]` 或全角 `２`，
    直接 `isdigit()` 会判失败，用户看到的就是「用法：/bk点歌 <序号>」。
    这里只取第一段数字，取不到返回 0。
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    match = re.search(r"\d+", str(value or ""))
    if not match:
        return 0
    try:
        return int(match.group())
    except ValueError:
        return 0


def _as_pure_index(text: str) -> int:
    """整条消息就是「选第 N 个」时返回 N，否则返回 0。

    允许夹杂表情/At 这类占位符（`2`、全角 `２`、`2 [表情:12]` 都算）；
    含实际文字（如「第2集」「2 首歌」）一律不认，避免把聊天内容当点歌。
    """
    cleaned = re.sub(r"\[[^\]]*\]", "", str(text or "")).strip()
    if not cleaned or not re.fullmatch(r"\d+", cleaned):
        return 0
    try:
        return int(cleaned)
    except ValueError:
        return 0


# 明确属于凭据的键名 token（按非字母数字切分后做精确匹配，避免误伤
# monkey/author/design 这类普通单词）。
_SENSITIVE_KEY_TOKENS = frozenset(
    {
        "key", "keys", "token", "tokens", "secret", "sign", "signature", "sig",
        "accesskey", "apikey", "appkey", "auth", "authorization", "cookie",
        "cookies", "password", "passwd", "pwd", "credential", "credentials", "cred",
        # 开放 Key（opk_ / opka_）：配置回显与批量输出都要打码
        "openkey", "opk", "opka", "openapi",
    }
)

# 配置回显被脱敏后的占位形态（如 opka_**** / sk-****abcd / ********）：
# 这类值存回配置后根本不能用，必须明确提示，而不是当成有效 Key 静默失败。
_SENSITIVE_REDACTED_KEY_RE = re.compile(r"[*•×]{4,}")

# 活动领取结果 → 聊天文案（GRANTED 单独走成功模板，不在表里）；
# 可选模块缺失时 ClaimResult 为 None，此时活动功能整体停用，表保持为空即可
_CLAIM_USER_TEXT = {
    ClaimResult.CAMPAIGN_NOT_FOUND: "没有找到这个活动 ID，用 /bk活动 列表 查看当前可参与的活动。",
    ClaimResult.CAMPAIGN_DISABLED: "这个活动已经关闭了。",
    ClaimResult.CAMPAIGN_NOT_STARTED: "这个活动还没开始，请稍后再来。",
    ClaimResult.CAMPAIGN_EXPIRED: "这个活动已经结束了。",
    ClaimResult.ALREADY_CLAIMED: "你在这个活动已经领过一次了，同一聊天账号每个活动限领一次。",
    ClaimResult.COOLDOWN: "刚刚领过奖啦，稍微等一会儿再来。",
    ClaimResult.IN_PROGRESS: "上一次领取还在处理中，稍等几秒再试一次。",
    ClaimResult.STAR_NOT_CONFIGURED: "这个活动需要 GitHub 用户名，用法：/bk领奖 <活动ID> <GitHub用户名>",
    ClaimResult.STAR_NOT_STARRED: "还没 star 这个仓库哦，先去 star 再来领奖。",
    ClaimResult.STAR_USER_NOT_FOUND: "没找到这个 GitHub 用户名，请检查后重试（不含空格与大写）。",
    ClaimResult.SURVEY_NOT_CONFIGURED: "这个活动的问卷没配置好，先找管理员处理一下。",
    ClaimResult.SURVEY_NOT_MATCH: "联系方式和问卷记录对不上，请确认填表用的号码/邮箱一致。",
    ClaimResult.SURVEY_UNAVAILABLE: "问卷查询服务暂时繁忙，请稍后再试。",
    ClaimResult.KEY_TYPE_FORBIDDEN: "当前开放 Key 是普通用户 Key，没有发奖权限，请让管理员换成管理员作用域 Key（opka_）。",
    ClaimResult.SCOPE_DENIED: "当前开放 Key 没有发奖权限（scope 不足），请联系管理员。",
    ClaimResult.RATE_LIMITED: "领奖太频繁了，请稍后再试。",
    ClaimResult.IP_FORBIDDEN: "当前网络出口没有加白名单，请联系管理员把出口 IP 加进开放 Key 白名单。",
    ClaimResult.GENERATE_FAILED: "服务暂时繁忙，请稍后再试。",
    ClaimResult.CONFIG_ERROR: "活动配置有误，请联系管理员。",
} if ClaimResult is not None else {}


def _is_sensitive_key(key: str) -> bool:
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(key).lower()) if t]
    if not tokens:
        return False
    if any(t in _SENSITIVE_KEY_TOKENS for t in tokens):
        return True
    # 兼容 apiKey / accessToken 这类无分隔的驼峰或拼接写法
    return "".join(tokens) in _SENSITIVE_KEY_TOKENS


def _redact_sensitive(value: Any, depth: int = 0) -> Any:
    """发送完整响应到聊天前，递归遮蔽明显属于凭据的键值。

    批量输出会把接口完整响应发到群聊，响应中若夹带 token/cookie 等字段
    会构成凭据泄露；这里仅遮蔽键名命中敏感词的项，其余结构原样保留。
    错误提示路径由 _sanitize_user_error 负责，二者互补。
    """
    if depth > 12:
        return value
    if isinstance(value, dict):
        return {
            key: ("***" if isinstance(key, str) and _is_sensitive_key(key)
                  else _redact_sensitive(item, depth + 1))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_sensitive(item, depth + 1) for item in value)
    return value


# 从 "(upstream: xxx)" 中还原上游接口给出的业务错误文本
_UPSTREAM_DETAIL_RE = re.compile(r"upstream:\s*(.+?)\)\s*$", re.DOTALL)
# 这些是接口的通用成功文案，不代表有效错误信息，命中时改用本地友好提示
_GENERIC_SUCCESS_MSGS = frozenset(
    {"解析成功", "成功", "ok", "success", "succeed", "done", "200"}
)


def _extract_upstream_detail(err: Any) -> str:
    """取出 aiohttp 5xx 异常里已透传的上游 msg 片段并脱敏。

    诊断辅助代码本身不得抛出异常，否则会用一个无关的错误覆盖原始失败；
    因此这里对 message 与 str(err) 分别做保护。
    """
    raw = ""
    try:
        raw = getattr(err, "message", None) or ""
    except Exception:
        raw = ""
    if not raw:
        try:
            raw = str(err or "")
        except Exception:
            raw = ""
    match = _UPSTREAM_DETAIL_RE.search(str(raw))
    if not match:
        return ""
    return _sanitize_user_error(match.group(1), limit=120)


class ParseRouteError(Exception):
    """平台接口路由链全部失败：保留每次尝试的接口标签与原始异常。

    只抛最后一个接口的错误会让用户以为「专属接口没生效、被降级到总接口」，
    实际是专属接口失败后按配置降级、总接口也失败。这里把整条链路带回去，
    由 ``_describe_parse_error`` 渲染成可读提示。
    """

    def __init__(self, attempts: List[Tuple[str, str, Exception]]):
        self.attempts = list(attempts)
        labels = "、".join(label for label, _endpoint, _exc in self.attempts)
        super().__init__(f"接口路由失败：{labels}")


def _describe_parse_error(err: Any, label: str = "解析") -> str:
    """把解析异常转成面向用户的友好提示。

    - 接口/网络故障（5xx、超时、连接失败、熔断）→ 友好提示，不暴露原始响应码；
    - 上游给出了可读 msg → 一并带上，便于用户判断；
    - 业务失败（接口正常返回但 code 非成功）→ 直接透传接口 msg。

    label 用于业务失败兜底文案，例如 label="抖音主页解析" → "抖音主页解析失败：…"。
    """
    if isinstance(err, ParseRouteError):
        parts: List[str] = []
        for attempt_label, _endpoint, exc in err.attempts[-3:]:
            parts.append(f"{attempt_label}：{_describe_parse_error(exc, '解析')}")
        return (
            f"接口路由失败（已尝试 {len(err.attempts)} 个接口）—— "
            + "；".join(parts)
        )
    if isinstance(err, CircuitOpenError):
        return _sanitize_user_error(err) or "解析服务暂时不可用，请稍后重试"
    if isinstance(err, aiohttp.ClientResponseError):
        status = int(getattr(err, "status", 0) or 0)
        upstream = _extract_upstream_detail(err)
        tail = f"（{upstream}）" if upstream else ""
        if status == 429:
            return f"解析接口请求过于频繁{tail}，请稍后重试"
        if status >= 500:
            return f"解析接口暂时不可用{tail}，请稍后重试"
        if status in (401, 403):
            # 网关对无效 Key 会明确回 401/403 + 可读原因；没有原因时更可能是
            # 边缘/WAF 的瞬时拒绝，不应让用户误以为接口配置写错了。
            lowered = upstream.lower()
            if upstream and any(word in lowered for word in ("key", "鉴权", "权限", "auth")):
                return f"解析接口鉴权失败{tail}，请检查 API Key 配置"
            if status == 401:
                return f"解析接口鉴权失败{tail}，请检查 API Key 配置"
            return f"解析接口暂时拒绝了请求{tail}，请稍后重试"
        if status == 404:
            return f"解析接口未找到内容{tail}，请确认链接有效"
        if status >= 400:
            return f"解析请求被接口拒绝{tail}，请稍后重试"
        return f"解析接口返回异常{tail}，请稍后重试"
    if isinstance(err, (asyncio.TimeoutError, aiohttp.ServerTimeoutError)):
        return "解析接口响应超时，请稍后重试"
    if isinstance(err, aiohttp.ClientConnectionError):
        return "无法连接解析接口，请检查网络或接口地址是否正确"
    if isinstance(err, ValueError):
        text = _sanitize_user_error(err, limit=160)
        if text:
            return f"{label}失败：{text}"
    return f"{label}失败，请稍后重试（详情见服务端日志）"


def _empty_result_hint(json_root: Any, cfg_sv: Dict[str, Any]) -> str:
    """接口返回成功但没有可用媒体时，优先透传接口 msg。"""
    msg = str(get_path(json_root, cfg_sv.get("path_msg") or "msg") or "").strip()
    if msg and msg.lower() not in _GENERIC_SUCCESS_MSGS and msg not in _GENERIC_SUCCESS_MSGS:
        return f"未解析到有效内容：{_sanitize_user_error(msg, limit=160)}"
    return "未解析到有效内容（作品可能已删除、设为私密，或该链接暂不支持解析）"


def _plain_config_value(value: Any) -> Any:
    """把 AstrBotConfig/dict 子类转换为普通容器，避免 deepcopy 协议冲突。"""
    if isinstance(value, Mapping):
        return {
            str(key): _plain_config_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_plain_config_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_plain_config_value(item) for item in value)
    if isinstance(value, set):
        return {_plain_config_value(item) for item in value}
    return value


def _deep_merge_dict(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """递归合并为普通配置容器，不触发框架对象的 deepcopy 魔术方法。"""
    result: Dict[str, Any] = _plain_config_value(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge_dict(result[key], value)
        else:
            result[key] = _plain_config_value(value)
    return result


def _apply_tri_state(target: Dict[str, Any], path: Tuple[str, str], state: Any) -> None:
    """把 inherit/enable/disable 三态设置写入目标配置。"""
    normalized = str(state or "inherit").strip().lower()
    if normalized not in {"enable", "disable"}:
        return
    section, key = path
    section_cfg = target.setdefault(section, {})
    if isinstance(section_cfg, dict):
        section_cfg[key] = normalized == "enable"


def _event_scoped(feature: Optional[str] = None, *, silent: bool = False):
    """为命令和自动事件应用当前群的启用策略与有效配置。"""

    def decorator(func):
        @wraps(func)
        async def wrapped(self, event: AstrMessageEvent, *args, **kwargs):
            with self._event_runtime(event) as policy:
                if policy is None:
                    if not silent:
                        await self._send_disabled_notice(event)
                    return None
                if feature and not self._feature_enabled(feature):
                    if not silent:
                        await self._send_feature_disabled_notice(event, feature)
                    return None
                return await func(self, event, *args, **kwargs)

        return wrapped

    return decorator


def _tracked_parse(func):
    """登记解析任务并应用当前会话并发限制，供停止命令真正取消。"""

    @wraps(func)
    async def wrapped(self, *args, **kwargs):
        task = None
        try:
            async with self._track_parse_task():
                task = asyncio.current_task()
                self._runtime_manager.set_state(TaskState.PARSING)
                return await func(self, *args, **kwargs)
        except asyncio.CancelledError:
            self._runtime_manager.finish_task(task, TaskState.CANCELLED)
            logger.info("解析任务已取消: scope=%s, handler=%s", self._runtime_scope(), func.__name__)
            return None
        except Exception as ex:
            self._runtime_manager.finish_task(task, TaskState.FAILED)
            self._runtime_manager.set_state(TaskState.FAILED, str(ex))
            raise
        finally:
            self._runtime_manager.cleanup_scope(self._runtime_scope())

    return wrapped


def _management_only(func):
    """限制清理、停止和诊断等管理命令的调用权限。"""

    @wraps(func)
    async def wrapped(self, event: AstrMessageEvent, *args, **kwargs):
        if not await self._is_management_allowed(event):
            sender = self._event_sender_id(event)
            scope_id = self._event_group_id(event)
            logger.info(
                "管理命令被拒绝：%s，用户=%s，会话=%s",
                getattr(func, "__name__", "?"), sender, scope_id or "私聊",
            )
            lines = ["权限不足：该命令仅限授权管理员使用。", f"你的用户 ID：{sender}"]
            if scope_id:
                lines.append(f"当前群 ID：{scope_id}")
            lines.append(
                "把上面的用户 ID 加入「插件配置 → security → 全局授权用户 ID」即可。"
            )
            lines.append(
                "注意：QQ 官方机器人拿到的是 openid（不是 QQ 号），所以按 QQ 号填写不会命中。"
            )
            await event.send(event.plain_result("\n".join(lines)))
            return None
        return await func(self, event, *args, **kwargs)

    return wrapped


def _parse_success_codes(s: str) -> set:
    out: set = set()
    for part in (s or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            out.add(part)
    return out


def get_path(obj: Any, path: str) -> Any:
    if obj is None or not path:
        return None
    cur = obj
    for raw in path.split("."):
        if cur is None:
            return None
        key = raw
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, list):
            try:
                idx = int(key)
                cur = cur[idx] if 0 <= idx < len(cur) else None
            except ValueError:
                return None
        else:
            return None
    return cur


def _rel_data(data_root: Any, rel: str, json_root: Dict[str, Any]) -> Any:
    if not rel:
        return None
    if rel.startswith("data.") or rel.startswith("result."):
        return get_path(json_root, rel)
    return get_path(data_root, rel)


_MUSIC_URL_FALLBACK_PATHS = (
    "music.url",
    "music.play_url",
    "music.play",
    "music.src",
    "music.link",
    "music.download_url",
    "music.audio",
    "music.play_addr.url_list",
    "music_url",
    "origin_audio_url",
    "audio.url",
)


def _pick_http_url(value: Any) -> str:
    """从字符串/字典/列表中取第一个 http(s) 地址（兼容 `//host/path`）。"""
    if isinstance(value, str):
        u = value.strip()
        if u.startswith("//"):
            return "https:" + u
        return u if u.startswith(("http://", "https://")) else ""
    if isinstance(value, dict):
        for key in ("url", "play_url", "play", "src", "link", "download_url"):
            u = _pick_http_url(value.get(key))
            if u:
                return u
        for key in ("url_list", "urls"):
            u = _pick_http_url(value.get(key))
            if u:
                return u
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            u = _pick_http_url(item)
            if u:
                return u
    return ""


def _first_music_url(
    cfg_sv: Dict[str, Any], data: Any, json_root: Dict[str, Any]
) -> str:
    """取原声/背景音乐直链。

    先按用户配置的路径取，取不到再按常见字段兜底——接口把 `music.url`
    改名成 `play_url` / `src` 或返回 `url_list` 时，卡片里的「播放原声」
    不至于整行消失。
    """
    configured = str(cfg_sv.get("path_music_url") or "").strip()
    paths = ([configured] if configured else []) + list(_MUSIC_URL_FALLBACK_PATHS)
    seen = set()
    for path in paths:
        if not path or path in seen:
            continue
        seen.add(path)
        u = _pick_http_url(_rel_data(data, path, json_root))
        if u:
            return u
    return ""


def _code_ok(j: Dict[str, Any], path_code: str, ok: set) -> bool:
    c = get_path(j, path_code)
    if c is None and path_code in ("code", "status"):
        c = get_path(j, "code")
        if c is None:
            c = get_path(j, "status")
    if c is None:
        return False
    try:
        c_int = int(c)
        return c_int in ok or str(c) in ok
    except (ValueError, TypeError):
        return c in ok or str(c) in ok


def _first_video_url(data: Any, cfg_sv: Dict[str, Any], json_root: Dict[str, Any]) -> Optional[str]:
    u = _rel_data(data, cfg_sv.get("path_video_url") or "url", json_root)
    if u:
        return str(u)
    bl = _rel_data(
        data, cfg_sv.get("path_video_backup_list") or "video_backup", json_root
    )
    if isinstance(bl, list):
        for x in bl:
            if x:
                return str(x)
    return None


def _live_photo_items(data: Any, cfg_sv: Dict[str, Any], j: Dict[str, Any]) -> List[Dict[str, Any]]:
    """返回实况相册条目列表（原样保留 image/video 配对结构）。"""
    lp = _rel_data(data, cfg_sv.get("path_live_photo_list") or "live_photo", j)
    if not isinstance(lp, list):
        return []
    return [item for item in lp if isinstance(item, dict)]


def _live_photo_videos(data: Any, cfg_sv: Dict[str, Any], j: Dict[str, Any]) -> List[str]:
    sub = (cfg_sv.get("path_live_photo_video") or "video").strip() or "video"
    out: List[str] = []
    for item in _live_photo_items(data, cfg_sv, j):
        u = get_path(item, sub)
        if u:
            s = str(u).strip()
            if s:
                out.append(s)
    return out


def _live_photo_images(data: Any, cfg_sv: Dict[str, Any], j: Dict[str, Any]) -> List[str]:
    """返回实况相册的封面图（image）列表，用于统计与展示。"""
    sub = (cfg_sv.get("path_live_photo_image") or "image").strip() or "image"
    out: List[str] = []
    for item in _live_photo_items(data, cfg_sv, j):
        u = get_path(item, sub)
        if u:
            s = str(u).strip()
            if s:
                out.append(s)
    return out


def _live_photo_pairs(
    data: Any, cfg_sv: Dict[str, Any], j: Dict[str, Any]
) -> List[Tuple[str, str]]:
    """实况「封面图 ↔ 视频直链」配对列表。

    接口返回的 live_photo 是 `[{image, video}, ...]`：每个条目一个封面 +
    一段短视频，二者一一对应。卡片里必须按对渲染 —— 光有一堆封面图配几条
    链接，用户没法知道哪张封面播哪个视频。缺视频的条目保留封面、链接留空。
    """
    img_sub = (cfg_sv.get("path_live_photo_image") or "image").strip() or "image"
    vid_sub = (cfg_sv.get("path_live_photo_video") or "video").strip() or "video"
    out: List[Tuple[str, str]] = []
    for item in _live_photo_items(data, cfg_sv, j):
        img = str(get_path(item, img_sub) or "").strip()
        vid = str(get_path(item, vid_sub) or "").strip()
        if not img.startswith(("http://", "https://")):
            continue
        if not vid.startswith(("http://", "https://")):
            vid = ""
        out.append((img, vid))
    return out


def _collect_tags(data: Any, cfg_sv: Dict[str, Any], j: Dict[str, Any]) -> List[str]:
    """从接口响应中收集作品标签（去重保序、限制长度）。"""
    configured = str(cfg_sv.get("path_tags") or "").strip()
    paths = [configured] if configured else []
    paths.extend(p for p in _TAG_PATHS if p not in paths)
    for path in paths:
        raw = _rel_data(data, path, j)
        if isinstance(raw, dict):
            raw = list(raw.keys())
        if not isinstance(raw, list):
            continue
        out: List[str] = []
        for item in raw:
            if isinstance(item, dict):
                item = item.get("name") or item.get("title") or item.get("tag_name")
            text = str(item or "").strip().lstrip("#")
            if text and text not in out:
                out.append(text)
        if out:
            return out[:12]
    return []


def _image_public_url(comp: Any) -> str:
    """取图片组件的公网 URL。

    AstrBot 的 `Image.fromURL()` 只把地址写进 `file`，`url` 字段是空的；
    微信/QQ 适配器回传的组件还可能只填 `path`。三处都要看，否则永远拿不到封面。
    """
    for attr in ("url", "file", "path"):
        try:
            value = str(getattr(comp, attr, "") or "").strip()
        except Exception:
            continue
        if value.startswith(("http://", "https://")):
            return value
    return ""


# AstrBot 内置 astrbot.main.on_message（群聊上下文 / 主动回复）的 priority 是 0，
# 且它是个 async generator：一旦它 yield 了 LLM 请求，StarRequestSubStage 就会停在
# 那个 handler 上等模型跑完，所有同为 priority=0 的插件 handler 都轮不到执行。
# 表现就是「普通 QQ 适配器直接发链接没有任何输出」，而带 /命令 的消息因为
# is_at_or_wake_command 为真、内置 handler 提前返回，反而能正常触发。
# 因此自动解析必须抢在它前面；AstrBot 自己的会话控制（maxsize）仍排在最前。
_AUTO_HANDLER_PRIORITY = 1000


def _auto_event_filter(priority: int = _AUTO_HANDLER_PRIORITY):
    """注册「全部消息类型」的自动解析 handler，并尽量提高调度优先级。

    新版 AstrBot 的 ``event_message_type(EVENT_TYPE, priority=N)`` 会把 N 写进
    handler 的 extras_configs，StarHandlerRegistry 按 -priority 排序；
    旧版不接受该参数，此时退回无优先级注册，保证插件仍能正常加载。
    """
    try:
        return filter.event_message_type(EventMessageType.ALL, priority=priority)
    except TypeError:  # pragma: no cover - 仅老版本 AstrBot 会走到
        return filter.event_message_type(EventMessageType.ALL)


def _claim_event(event: Any) -> None:
    """插件已消费这条消息：阻止后续 handler 与 LLM 再回复一遍。

    AstrBot 的 ProcessStage 只在 ``event._has_send_oper`` 为真时才跳过 LLM。
    去重命中、解析被取消等「静默返回」分支没有发送动作，消息会继续流向
    LLM，被当成普通聊天内容再答一次——既费 token，也会把会话占住，导致
    后续消息被 follow-up 机制吞掉（表现为「发链接不回话」）。
    """
    try:
        event.stop_event()
    except Exception:
        pass


def _fit_cover_size(width: int, height: int, max_w: int, max_h: int) -> Tuple[int, int]:
    """按原始宽高等比缩放到不超过 (max_w, max_h) 的展示尺寸。"""
    if width <= 0 or height <= 0:
        return max_w, max_h
    scale = min(max_w / float(width), max_h / float(height))
    return max(1, int(width * scale)), max(1, int(height * scale))


def _make_image_node(url: str) -> Optional[Image]:
    if not url:
        return None
    u = str(url).strip()
    node: Any = None
    try:
        maker = getattr(Image, "fromURL", None)
        if callable(maker):
            node = maker(u)
    except Exception:
        node = None
    if node is None:
        try:
            node = Image(file=u)
        except Exception:
            return None
    try:
        # 标记媒体类型：私聊媒体投递按此分流（测试桩里各组件共用同一个类）
        setattr(node, "_bktools_media_kind", "image")
    except Exception:
        pass
    return node


def _make_local_image_node(path: str) -> Optional[Image]:
    """把本地图片路径包装成 Image 组件（避免适配器再去远程下载）。"""
    p = str(path or "").strip()
    if not p:
        return None
    node: Any = None
    try:
        maker = getattr(Image, "fromFileSystem", None)
        if callable(maker):
            node = maker(p)
    except Exception:
        node = None
    if node is None:
        try:
            node = Image(file=p)
        except Exception:
            return None
    try:
        setattr(node, "_bktools_media_kind", "image")
    except Exception:
        pass
    return node


def _make_video_node(url: str) -> Optional[Video]:
    if not url:
        return None
    u = str(url).strip()
    node: Any = None
    try:
        maker = getattr(Video, "fromURL", None)
        if callable(maker):
            node = maker(u)
    except Exception:
        node = None
    if node is None:
        try:
            node = Video(file=u)
        except Exception:
            return None
    try:
        setattr(node, "_bktools_media_kind", "video")
    except Exception:
        pass
    return node


def _chain_to_forward_nodes(
    chain: List[Any],
    sender_name: str,
    sender_id: Any,
) -> List[Node]:
    if not chain:
        return []
    flat: List[Node] = []
    for n in chain:
        if n is None:
            continue
        # 主页作品列表本身已经构造了 Node；再次包一层会形成 Node -> Node
        # 的非法嵌套，部分平台会因此拒绝合并转发。
        if isinstance(n, Node):
            flat.append(n)
        else:
            flat.append(Node(name=sender_name, uin=sender_id, content=[n]))
    return flat


# ── 官方机器人「打包消息」：把 Nodes 折叠成一条自定义 Markdown ──────────────
# QQ 官方发送接口没有合并转发类型（msg_type 只有 0 文本 / 2 Markdown / 7 富媒体 /
# 8 图文卡片），合并转发（入站 message_type=102 聊天记录）只存在于接收方向。
# 官方机器人生态里的通用做法是把 Nodes 全部节点折叠进一条自定义 Markdown
# （msg_type=2）：节点正文按序展开、相邻节点用独占一行的 `***` 分隔，图片用官方
# Markdown 图片语法内嵌（`![alt #wpx #hpx](url)`），整份内容一次发出。参考
# QBridge 的 send_group_forward_msg 实现（节点按序展开、分隔线隔开）。
_OFFICIAL_PACK_NODE_SEP = "\n\n***\n\n"
_OFFICIAL_PACK_MAX_CHARS = 4000


def _component_http_url(comp: Any) -> str:
    """取组件的公网 URL：先按组件属性取，测试桩等只填位置参数时再看 args。"""
    url = _image_public_url(comp)
    if url:
        return url
    args = getattr(comp, "args", None)
    if isinstance(args, (tuple, list)):
        for arg in args:
            if isinstance(arg, str) and arg.startswith(("http://", "https://")):
                return arg.strip()
    return ""


def _node_component_to_markdown(comp: Any) -> str:
    """单个消息组件 → 官方 Markdown 片段；节点文本保留原样，媒体转链接/图片。"""
    if comp is None:
        return ""
    if isinstance(comp, Plain):
        return str(getattr(comp, "text", "") or "").strip()
    if isinstance(comp, Image):
        url = _component_http_url(comp)
        return _qq_md_image(url, 320, 240, alt="image") if url else ""
    if isinstance(comp, Video):
        url = _component_http_url(comp)
        return f"[▶ 视频]({url})" if url else ""
    if isinstance(comp, Record):
        url = _component_http_url(comp)
        return f"[🎵 音频]({url})" if url else ""
    if isinstance(comp, File):
        url = _component_http_url(comp)
        name = str(getattr(comp, "name", "") or "文件").strip() or "文件"
        return f"[📎 {name}]({url})" if url else ""
    return ""


def _fold_nodes_to_official_markdown(
    nodes: Iterable[Any], max_chars: int = _OFFICIAL_PACK_MAX_CHARS
) -> str:
    """把合并转发 Nodes 折叠成一条官方自定义 Markdown（官方渠道的打包形态）。

    节点之间用 `***`（QQ 原生 Markdown 支持的水平分割线）隔开，效果等同
    NapCat 合并转发里一条条节点按序排开；超长时在节点边界截断并标注折叠，
    避免整条消息超过平台上限被拒收。
    """
    parts: List[str] = []
    for node in nodes or []:
        content = getattr(node, "content", None) or []
        if not isinstance(content, (list, tuple)):
            content = [content]
        lines: List[str] = []
        for comp in content:
            piece = _node_component_to_markdown(comp)
            if piece:
                lines.append(piece)
        text = "\n".join(lines).strip()
        if text:
            parts.append(text)
    if not parts:
        return ""
    limit = max(500, int(max_chars or _OFFICIAL_PACK_MAX_CHARS))
    out = ""
    for part in parts:
        candidate = part if not out else out + _OFFICIAL_PACK_NODE_SEP + part
        if len(candidate) > limit and out:
            out += "\n\n…（内容过长已折叠）"
            break
        out = candidate
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


# ── 小红书解析结果私聊投递：群内只发提示，结果进入发送者私聊 ──────────────────
# 群聊里的 xiaohongshu.com / xhslink.com 链接容易被 QQ 客户端或平台风控拦成
# 「安全提示」，私聊通道相对宽松；默认把解析详情写成一个 .txt 附件投递到私聊，
# 消息正文只有文件名、不含任何外链。
_XHS_PRIVATE_DEFAULT_NOTICE = "已将小红书解析结果私聊发送，请查看私聊消息。"
_XHS_PRIVATE_FAIL_NOTICE = "私聊发送失败，请先添加机器人好友或私聊机器人后再试。"


def _safe_component_url(comp: Any) -> str:
    """取组件的可读来源地址；File.file 属性可能触发同步下载，改用 file_。"""
    attrs = ("url", "path", "file_") if isinstance(comp, File) else ("url", "file", "path")
    for attr in attrs:
        try:
            val = getattr(comp, attr, None)
        except Exception:
            val = None
        if isinstance(val, str) and val.strip() and not val.strip().startswith("base64://"):
            return val.strip()
    args = getattr(comp, "args", None)
    if isinstance(args, (tuple, list)):
        for arg in args:
            if isinstance(arg, str) and arg.strip() and not arg.strip().startswith("base64://"):
                return arg.strip()
    return ""


def _node_detail_lines(node: Any) -> List[str]:
    """合并转发节点 → 纯文本详情行（递归展开节点内容）。"""
    content = getattr(node, "content", None) or []
    if not isinstance(content, (list, tuple)):
        content = [content]
    lines: List[str] = []
    for comp in content:
        lines.extend(_component_detail_lines(comp))
    return lines


def _component_detail_lines(comp: Any) -> List[str]:
    """单个消息组件 → 纯文本详情行（用于详情附件与 OneBot 私聊兜底）。"""
    if comp is None:
        return []
    # Plain 放在最前：测试桩里各组件共用同一个类，不能再按后面的 Node/Nodes 分支判走。
    if isinstance(comp, Plain):
        text = str(getattr(comp, "text", "") or "").strip()
        return [text] if text else []
    if isinstance(comp, Nodes):
        lines: List[str] = []
        for node in getattr(comp, "nodes", None) or []:
            lines.extend(_node_detail_lines(node))
        return lines
    if isinstance(comp, Node):
        return _node_detail_lines(comp)
    if isinstance(comp, At):
        qq = str(getattr(comp, "qq", "") or "").strip()
        return [f"@{qq}"] if qq else []
    if isinstance(comp, Image):
        url = _safe_component_url(comp)
        return [f"🖼 图片：{url}" if url else "🖼 图片"]
    if isinstance(comp, Video):
        url = _safe_component_url(comp)
        return [f"🎬 视频：{url}" if url else "🎬 视频"]
    if isinstance(comp, Record):
        url = _safe_component_url(comp)
        return [f"🎵 音频：{url}" if url else "🎵 音频"]
    if isinstance(comp, File):
        fname = str(getattr(comp, "name", "") or "文件").strip() or "文件"
        url = _safe_component_url(comp)
        return [f"📎 文件：{fname}（{url}）" if url else f"📎 文件：{fname}"]
    # 按钮等可移植组件：旧版本没有 ActionRow/Button 时走通用属性兜底
    for attr in ("fallback_text", "text", "label"):
        val = getattr(comp, attr, None)
        if isinstance(val, str) and val.strip():
            return [val.strip()]
    args = getattr(comp, "args", None)
    if isinstance(args, (tuple, list)):
        parts = [str(a).strip() for a in args if isinstance(a, str) and a.strip()]
        if parts:
            return [" ".join(parts)]
    kwargs = getattr(comp, "kwargs", None)
    if isinstance(kwargs, dict):
        parts = [
            str(v).strip()
            for k, v in kwargs.items()
            if k in ("name", "file", "url", "text") and isinstance(v, str) and v.strip()
        ]
        if parts:
            return [" ".join(parts)]
    return []


def _message_result_components(result: Any) -> List[Any]:
    """从 MessageEventResult / MessageChain / 测试桩元组中取出组件列表。"""
    chain = getattr(result, "chain", None)
    if chain is not None:
        return list(chain)
    if isinstance(result, tuple) and len(result) == 2 and result[0] in ("plain", "chain"):
        kind, payload = result
        if kind == "plain":
            return [Plain(str(payload))]
        return list(payload) if isinstance(payload, (list, tuple)) else [payload]
    if isinstance(result, (list, tuple)):
        return list(result)
    if isinstance(result, str):
        return [Plain(result)]
    return []


def _message_result_detail_text(result: Any) -> str:
    """把一次发送结果还原成可读文本（详情附件正文）。"""
    lines: List[str] = []
    for comp in _message_result_components(result):
        lines.extend(_component_detail_lines(comp))
    return "\n".join(line for line in lines if line.strip()).strip()


def _message_result_to_onebot_segments(result: Any) -> List[Dict[str, Any]]:
    """把发送结果转换为 OneBot 私聊消息段；合并转发节点展开成文本。"""
    segments: List[Dict[str, Any]] = []
    for comp in _message_result_components(result):
        if comp is None:
            continue
        if isinstance(comp, Plain):
            text = str(getattr(comp, "text", "") or "")
            if text.strip():
                segments.append({"type": "text", "data": {"text": text}})
            continue
        if isinstance(comp, Nodes):
            for node in getattr(comp, "nodes", None) or []:
                lines = _node_detail_lines(node)
                if lines:
                    segments.append({"type": "text", "data": {"text": "\n".join(lines)}})
            continue
        if isinstance(comp, Node):
            lines = _node_detail_lines(comp)
            if lines:
                segments.append({"type": "text", "data": {"text": "\n".join(lines)}})
            continue
        if isinstance(comp, At):
            qq = str(getattr(comp, "qq", "") or "").strip()
            if qq:
                segments.append({"type": "at", "data": {"qq": qq}})
        elif isinstance(comp, Image):
            url = _safe_component_url(comp)
            if url:
                segments.append({"type": "image", "data": {"file": url}})
        elif isinstance(comp, Video):
            url = _safe_component_url(comp)
            if url:
                segments.append({"type": "video", "data": {"file": url}})
        elif isinstance(comp, Record):
            url = _safe_component_url(comp)
            if url:
                segments.append({"type": "record", "data": {"file": url}})
        else:
            lines = _component_detail_lines(comp)
            text = "\n".join(line for line in lines if line.strip())
            if text:
                segments.append({"type": "text", "data": {"text": text}})
    return segments


class _GrouplessMessageObject:
    """屏蔽原消息上的群标识：私聊文件上传等辅助逻辑据此走 user_id 分支。"""

    def __init__(self, original: Any):
        self._original = original

    def __getattr__(self, name: str) -> Any:
        if name in ("group_id", "room_id", "channel_id"):
            return ""
        return getattr(self._original, name)


class _XhsPrivateDeliveryEvent:
    """把 event.send 重定向到发送者私聊的轻量事件代理。

    - attachment=True：不发任何即时消息，把结果序列化成文本缓存，流程结束后
      统一写成一个 .txt 附件投递到私聊；
    - media=True：缓存文本/图片/视频/文件组件，流程结束后按「文本消息 → 图片
      → 视频文件附件」逐条投递到私聊（视频由服务器下载后以文件方式上传）；
    - 两者都不是：每个发送结果直接走私聊通道（文本/图片/视频/卡片）；
    - 私聊通道失败且 fallback_group=True 时回退到原会话发送，保证结果不丢。
    """

    _bktools_xhs_private_proxy = True

    def __init__(
        self,
        plugin: Any,
        event: Any,
        *,
        attachment: bool,
        fallback_group: bool,
        target_id: str,
        target_umo: str,
        source_link: str,
        media: bool = False,
    ):
        self._plugin = plugin
        self._event = event
        self._attachment = bool(attachment)
        self._media = bool(media) and not self._attachment
        self._fallback_group = bool(fallback_group)
        self._target_id = target_id
        self._target_umo = target_umo
        self._source_link = source_link
        self._buffer: List[str] = []
        self._media_components: List[Any] = []
        self.sent_ok = 0
        self.had_failure = False
        self.fell_back_to_group = False
        if self._media:
            self._bktools_xhs_private_media_proxy = True

    @property
    def original_event(self) -> Any:
        return self._event

    @property
    def attachment_mode(self) -> bool:
        return self._attachment

    @property
    def media_mode(self) -> bool:
        return self._media

    @property
    def media_components(self) -> List[Any]:
        return self._media_components

    @property
    def target_id(self) -> str:
        return self._target_id

    @property
    def target_umo(self) -> str:
        return self._target_umo

    @property
    def source_link(self) -> str:
        return self._source_link

    @property
    def buffered_text(self) -> str:
        return "\n\n".join(part for part in self._buffer if part).strip()

    @property
    def message_obj(self) -> Any:
        original = getattr(self._event, "message_obj", None)
        return _GrouplessMessageObject(original if original is not None else object())

    @property
    def group_id(self) -> str:
        return ""

    @property
    def room_id(self) -> str:
        return ""

    @property
    def channel_id(self) -> str:
        return ""

    @property
    def unified_msg_origin(self) -> str:
        return self._target_umo

    def get_group_id(self) -> str:
        return ""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._event, name)

    async def send(self, result: Any) -> None:
        if self._attachment:
            text = _message_result_detail_text(result)
            if text:
                self._buffer.append(text)
            return
        if self._media:
            for comp in _message_result_components(result):
                if comp is None:
                    continue
                # Plain 与已标记媒体放最前：测试桩里各组件共用同一个类，
                # 不能先按 Nodes/Node 判走。
                if isinstance(comp, Plain) or getattr(comp, "_bktools_media_kind", ""):
                    self._media_components.append(comp)
                elif isinstance(comp, Nodes):
                    for node in getattr(comp, "nodes", None) or []:
                        self._media_components.extend(
                            getattr(node, "content", None) or []
                        )
                elif isinstance(comp, Node):
                    self._media_components.extend(getattr(comp, "content", None) or [])
                else:
                    self._media_components.append(comp)
            return
        try:
            await self._plugin._send_private_result(
                self._event,
                result,
                target_id=self._target_id,
                target_umo=self._target_umo,
                source_link=self._source_link,
            )
            self.sent_ok += 1
        except Exception as ex:
            self.had_failure = True
            if not self._fallback_group:
                raise
            logger.warning(
                "小红书解析结果私聊发送失败，按配置回退到原会话发送: %s", ex
            )
            await self._event.send(result)
            self.fell_back_to_group = True

    async def flush_attachment(self) -> bool:
        if not self._attachment or not self.buffered_text:
            return False
        ok = await self._plugin._send_xhs_private_attachment(self)
        if ok:
            self.sent_ok += 1
        elif not self.fell_back_to_group:
            self.had_failure = True
        return ok

    async def flush_media(self) -> bool:
        """按文本/图片/视频把缓存组件投递到私聊，返回是否全部成功。"""
        if not self._media or not self._media_components:
            return False
        ok = await self._plugin._send_xhs_private_media(self)
        if ok:
            self.sent_ok += 1
        elif not self.fell_back_to_group:
            self.had_failure = True
        return ok


class AlistUploader:
    """Alist 文件上传封装"""

    def __init__(self, config: Dict[str, Any]):
        alist_cfg = config.get("alist", {}) or {}
        self._enable = alist_cfg.get("enable", False)
        self._url = (alist_cfg.get("url") or "").strip().rstrip("/")
        self._username = (alist_cfg.get("username") or "").strip()
        self._password = (alist_cfg.get("password") or "").strip()
        self._upload_path = (alist_cfg.get("upload_path") or "/").strip()
        self._chunk_size = (alist_cfg.get("chunk_size_mb", 10) or 10) * 1024 * 1024
        self._timeout = (alist_cfg.get("request_timeout", 60) or 60)
        self._token: Optional[str] = None

    @property
    def is_enabled(self) -> bool:
        return self._enable and bool(self._url and self._username and self._password)

    async def _login(self) -> bool:
        """登录获取 token"""
        if not self._url:
            return False
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.post(
                    f"{self._url}/api/auth/login",
                    json={"username": self._username, "password": self._password}
                ) as resp:
                    if resp.status != 200:
                        return False
                    data = await resp.json()
                    if data.get("code") == 200:
                        self._token = data.get("data", {}).get("token")
                        return bool(self._token)
        except Exception as e:
            logger.warning("Alist 登录失败: %s", str(e))
        return False

    async def _get_headers(self) -> Optional[Dict[str, str]]:
        """获取认证头"""
        if not self._token:
            if not await self._login():
                return None
        return {"Authorization": self._token}

    async def upload_file(self, file_path: str, file_name: Optional[str] = None, share_url: Optional[str] = None) -> Optional[str]:
        """上传单个文件，返回 Alist 链接"""
        if not self.is_enabled:
            return None
        headers = await self._get_headers()
        if not headers:
            return None
        if share_url:
            md5_name = hashlib.md5(share_url.encode('utf-8')).hexdigest()
            ext = os.path.splitext(file_name or os.path.basename(file_path))[1] or '.mp4'
            file_name = md5_name + ext
        else:
            file_name = file_name or os.path.basename(file_path)
        file_size = os.path.getsize(file_path)
        upload_path = f"{self._upload_path.rstrip('/')}/{file_name}"
        encoded_path = quote(upload_path, safe="/")
        try:
            with open(file_path, "rb") as f:
                file_data = f.read()
            put_headers = {
                **headers,
                "Content-Length": str(file_size),
                "File-Path": encoded_path,
                "Content-Type": "application/octet-stream",
            }
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.put(
                    f"{self._url}/api/fs/put",
                    headers=put_headers,
                    data=file_data
                ) as resp:
                    text = await resp.text()
                    if resp.status == 200:
                        result = await resp.json()
                        if result.get("code") == 200:
                            return f"{self._url.rstrip('/')}/d{upload_path}"
                        logger.warning("Alist 上传失败: code=%d, msg=%s", result.get("code"), result.get("message"))
                    else:
                        logger.warning("Alist 上传失败: HTTP %d, body=%s", resp.status, text[:200])
        except Exception as e:
            logger.warning("Alist 上传异常: %s", str(e))
        return None


def _ip_is_public(value: str) -> bool:
    try:
        return ipaddress.ip_address(value).is_global
    except ValueError:
        return False


async def _validate_public_http_url(url: str) -> str:
    """拒绝非 HTTP(S)、凭据 URL、非常用端口及解析到内网的地址。"""
    value = str(url or "").strip()
    parsed = urlparse(value)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("仅允许 http/https URL")
    if not parsed.hostname:
        raise ValueError("URL 缺少主机名")
    if parsed.username or parsed.password:
        raise ValueError("URL 不允许包含用户名或密码")
    try:
        port = parsed.port
    except ValueError as ex:
        raise ValueError("URL 端口无效") from ex
    if port not in (None, 80, 443):
        raise ValueError(f"不允许访问端口 {port}")

    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("不允许访问本机地址")
    if _ip_is_public(host):
        return value
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("不允许访问非公网 IP")

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.run_in_executor(
            None, lambda: socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        )
    except socket.gaierror as ex:
        raise ValueError("域名解析失败") from ex
    addresses = {str(info[4][0]).split("%", 1)[0] for info in infos if info[4]}
    if not addresses or any(not _ip_is_public(address) for address in addresses):
        raise ValueError("域名解析到非公网地址")
    return value


def _public_url_trace_config() -> aiohttp.TraceConfig:
    trace = aiohttp.TraceConfig()

    async def _check_redirect(session, trace_config_ctx, params):
        location = params.response.headers.get("Location")
        if location:
            await _validate_public_http_url(urljoin(str(params.url), location))

    trace.on_request_redirect.append(_check_redirect)
    return trace


async def _download_video(url: str, timeout_sec: int = 300, max_size_mb: int = 500) -> Optional[str]:
    """下载视频文件到临时目录，返回文件路径"""
    try:
        safe_url = await _validate_public_http_url(url)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout_sec),
            trace_configs=[_public_url_trace_config()],
        ) as session:
            headers = {"User-Agent": "Mozilla/5.0"}
            try:
                host = (urlparse(str(safe_url)).hostname or "").lower()
            except Exception:
                host = ""
            if host.endswith("xhscdn.com") or "xiaohongshu.com" in host:
                # 小红书 CDN 要求 Referer，否则 403
                headers = {
                    "User-Agent": _BROWSER_UA,
                    "Referer": "https://www.xiaohongshu.com/",
                }
            async with session.get(
                safe_url,
                headers=headers,
                max_redirects=5,
            ) as resp:
                if resp.status != 200:
                    logger.warning("下载视频失败: HTTP %d", resp.status)
                    return None
                content_length = resp.headers.get('Content-Length')
                if content_length and int(content_length) > max_size_mb * 1024 * 1024:
                    logger.warning("视频文件太大: %.2f MB > %d MB限制", int(content_length) / 1024 / 1024, max_size_mb)
                    return None
                fd, temp_path = tempfile.mkstemp(suffix=".mp4", prefix="bktools_video_")
                downloaded = 0
                try:
                    with os.fdopen(fd, 'wb') as f:
                        async for chunk in resp.content.iter_chunked(8192):
                            downloaded += len(chunk)
                            if downloaded > max_size_mb * 1024 * 1024:
                                logger.warning("视频超出大小限制: %.2f MB > %d MB", downloaded / 1024 / 1024, max_size_mb)
                                os.unlink(temp_path)
                                return None
                            f.write(chunk)
                    logger.info("视频下载成功: %s (%.2f MB)", temp_path, downloaded / 1024 / 1024)
                    return temp_path
                except asyncio.CancelledError:
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass
                    raise
                except Exception as e:
                    logger.warning("写入视频临时文件失败: %s", str(e))
                    try:
                        os.unlink(temp_path)
                    except Exception:
                        pass
                    return None
    except Exception as e:
        logger.warning("下载视频失败: %s", str(e))
        return None


# 图片通用水印/防盗链头：小红书 xhscdn 对无 Referer 的下载直接回 403，
# 适配器自带的 MediaResolver 不带 Referer，所以私聊投递前由插件自己取图。
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_XHS_IMAGE_HEADERS = (
    {
        "User-Agent": _BROWSER_UA,
        "Referer": "https://www.xiaohongshu.com/",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    },
    {"User-Agent": _BROWSER_UA},
)
_IMAGE_EXT_BY_CT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}


def _xhs_image_url_candidates(url: str) -> List[str]:
    """为 xhscdn 图片生成备用抓取地址。

    xhscdn 的 ``sns-note-*.xhscdn.com/notes_pre_post/...`` 源站在部分网络
    直接返回 403（x-ccdn-forbid-code），同路径换到 ``sns-img-hw.xhscdn.com``
    或 ``ci.xiaohongshu.com`` 可正常取到（实测 200）。
    """
    out: List[str] = [url]
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:
        return out
    if host.endswith("xhscdn.com") and host != "sns-img-hw.xhscdn.com":
        for alt in ("sns-img-hw.xhscdn.com", "ci.xiaohongshu.com"):
            swapped = urlsplit(url)._replace(netloc=alt).geturl()
            if swapped not in out:
                out.append(swapped)
    return out


async def _download_image_file(
    url: str, timeout_sec: int = 20, max_size_mb: int = 20
) -> Optional[str]:
    """下载远程图片到临时文件并返回路径；失败返回 None。

    每个候选地址依次尝试带 Referer/浏览器 UA 的头和仅浏览器 UA 的头；
    对 xhscdn 域名还会换 ``sns-img-hw.xhscdn.com`` / ``ci.xiaohongshu.com``
    重试，绕开 ``notes_pre_post`` 源站对服务器 IP 的 403。
    """
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        return None
    try:
        safe_url = await _validate_public_http_url(u)
    except Exception as ex:
        logger.debug("图片地址校验失败: %s（%s）", u, ex)
        return None
    max_bytes = max(1, max_size_mb) * 1024 * 1024
    last_status = 0
    candidates: List[str] = []
    for cand in _xhs_image_url_candidates(safe_url):
        if cand == safe_url:
            candidates.append(cand)
            continue
        try:
            candidates.append(await _validate_public_http_url(cand))
        except Exception as ex:
            logger.debug("图片备用地址校验失败: %s（%s）", cand, ex)
    for cand in candidates:
        for headers in _XHS_IMAGE_HEADERS:
            tmp = ""
            try:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=timeout_sec),
                    trace_configs=[_public_url_trace_config()],
                ) as session:
                    async with session.get(
                        cand, headers=headers, max_redirects=5
                    ) as resp:
                        last_status = resp.status
                        if resp.status != 200:
                            continue
                        ct = (
                            str(resp.headers.get("Content-Type") or "")
                            .split(";")[0]
                            .strip()
                            .lower()
                        )
                        if ct and not ct.startswith("image/"):
                            logger.debug("图片下载返回非图片类型 %s: %s", ct, cand)
                            continue
                        cl = resp.headers.get("Content-Length")
                        if cl and cl.isdigit() and int(cl) > max_bytes:
                            logger.warning(
                                "小红书图片过大已跳过: %.2f MB", int(cl) / 1024 / 1024
                            )
                            return None
                        suffix = _IMAGE_EXT_BY_CT.get(ct, ".jpg")
                        fd, tmp = tempfile.mkstemp(
                            suffix=suffix, prefix="bktools_img_"
                        )
                        downloaded = 0
                        try:
                            with os.fdopen(fd, "wb") as fh:
                                async for chunk in resp.content.iter_chunked(16384):
                                    downloaded += len(chunk)
                                    if downloaded > max_bytes:
                                        raise ValueError("图片超出大小限制")
                                    fh.write(chunk)
                        except BaseException:
                            try:
                                os.unlink(tmp)
                            except OSError:
                                pass
                            tmp = ""
                            raise
                        if downloaded <= 0:
                            try:
                                os.unlink(tmp)
                            except OSError:
                                pass
                            continue
                        logger.debug("图片下载成功: %s（%d 字节）", cand, downloaded)
                        return tmp
            except asyncio.CancelledError:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                raise
            except Exception as ex:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                logger.debug("图片下载失败: %s（%s）", cand, ex)
    if last_status:
        logger.warning("图片下载失败: HTTP %d（%s）", last_status, u)
    return None


async def _get_url_content_length(url: str, timeout_sec: int = 15) -> Optional[int]:
    """通过 HEAD 请求获取远程文件大小（字节），失败返回 None"""
    try:
        safe_url = await _validate_public_http_url(url)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout_sec),
            headers={"User-Agent": "Mozilla/5.0"},
            trace_configs=[_public_url_trace_config()],
        ) as session:
            async with session.head(
                safe_url, allow_redirects=True, max_redirects=5
            ) as resp:
                if resp.status in (200, 206):
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        return int(cl)
    except Exception as e:
        logger.debug("获取文件大小失败: %s, url=%s", e, url)
    return None


# 客户端引用/转发长文本时会在 URL 中间截断并追加省略号（QQ 引用约在第 79 字符处截断），
# 例如 "https://v.douyin.com/WM5..."。尾部连续省略号是"链接不完整"的强信号。
_TRUNCATED_URL_TAIL_RE = re.compile(r"(?:\.{2,}|…+)$")


def _extract_url_candidates(text: str) -> List[Tuple[str, bool]]:
    """从文本提取 (链接, 是否疑似被截断)。

    处理中文/英文结尾标点，避免复制分享文案时把标点一起带进链接；
    尾部原本是连续省略号的链接会被标记为"疑似截断"（残链，解析必然失败）。
    """
    tail_punc = ".,!?;:)]}，。！？；：）】》」』、…`*"
    out: List[Tuple[str, bool]] = []
    for match in re.finditer(r"https?://[^\s\]>\"']+", text or ""):
        raw = match.group(0)
        url = raw.rstrip(tail_punc)
        if not url:
            continue
        out.append((url, bool(_TRUNCATED_URL_TAIL_RE.search(raw))))
    return out


def _extract_urls(text: str) -> List[str]:
    return [url for url, _ in _extract_url_candidates(text)]


def _quoted_message_texts(event: AstrMessageEvent) -> List[str]:
    """取出引用/回复消息段里被引用消息的完整文本。

    引用消息时 `event.message_str` 只含用户新输入的内容，可能为空；
    部分客户端还会把引用内容截断成 "https://v.douyin.com/WM5..." 这类残链。
    被引用消息的完整原文保存在 Reply 组件上（适配器通过 get_msg 拉取全量文本）。

    通过特征属性（sender_id / sender_nickname）识别引用组件，
    避免直接 import Reply 造成对 AstrBot 版本的硬依赖。

    引用的是机器人自己发出的消息（或文本带本插件指纹）时整段跳过：
    那通常是上一条解析结果，里面已经有播放/原帖链接，再解析一次就是重复。
    引用里再套引用也不递归取文本，避免同一条链接被重复选入。
    """
    texts: List[str] = []
    try:
        self_id = str(event.get_self_id() or "").strip()
    except Exception:
        self_id = ""
    try:
        chain = getattr(getattr(event, "message_obj", None), "message", None) or []
    except Exception:
        chain = []
    for comp in chain:
        if not (hasattr(comp, "sender_id") or hasattr(comp, "sender_nickname")):
            continue
        sender_id = str(getattr(comp, "sender_id", "") or "").strip()
        if self_id and sender_id and sender_id == self_id:
            continue  # 引用的是机器人自己的消息：不再解析自家卡片里的链接
        for attr in ("message_str", "text"):
            value = getattr(comp, attr, None)
            if value:
                texts.append(str(value))
                break
        for sub in getattr(comp, "chain", None) or []:
            if hasattr(sub, "sender_id") or hasattr(sub, "sender_nickname"):
                continue  # 引用里再套引用：不递归解析
            value = getattr(sub, "text", None)
            if isinstance(value, str) and value:
                texts.append(value)
    seen: set = set()
    ordered: List[str] = []
    for item in texts:
        item = str(item).strip()
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    # 带插件指纹的引用文本同样是自家产物（sender_id 对不上时靠它兜底）
    return [item for item in ordered if not _has_link_fingerprint(item)]


def _select_parse_urls(text: str, quoted_texts: Iterable[str]) -> Tuple[List[str], bool]:
    """选出用于解析的链接列表，并返回是否拿到"完整可用"的链接。

    优先级：本消息完整链接 > 引用消息完整链接 > 疑似截断链接（仅在没有完整链接时保留，
    供上层给出"链接不完整"提示）。返回值第二项为 False 时，列表里的链接都不可信。
    """
    good: List[str] = []
    bad: List[str] = []
    seen: set = set()

    def _add(candidates: List[Tuple[str, bool]]) -> None:
        for url, truncated in candidates:
            if url in seen:
                continue
            seen.add(url)
            (bad if truncated else good).append(url)

    _add(_extract_url_candidates(text))
    for quoted in quoted_texts:
        _add(_extract_url_candidates(quoted))
    if good:
        return good, True
    return bad, False


async def _download_audio(url: str, timeout_sec: int = 60, max_size_mb: int = 10) -> Optional[str]:
    """下载音频文件到临时目录，返回文件路径"""
    try:
        safe_url = await _validate_public_http_url(url)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout_sec),
            trace_configs=[_public_url_trace_config()],
        ) as session:
            async with session.get(safe_url, max_redirects=5) as resp:
                if resp.status != 200:
                    logger.warning("下载音频失败: HTTP %d", resp.status)
                    return None

                content_length = resp.headers.get('Content-Length')
                if content_length and int(content_length) > max_size_mb * 1024 * 1024:
                    logger.warning("音频文件太大: %.2f MB > %d MB限制", int(content_length) / 1024 / 1024, max_size_mb)
                    return None

                fd, temp_path = tempfile.mkstemp(suffix=".mp3", prefix="bktools_audio_")
                try:
                    downloaded = 0
                    with os.fdopen(fd, 'wb') as f:
                        async for chunk in resp.content.iter_chunked(8192):
                            downloaded += len(chunk)
                            if downloaded > max_size_mb * 1024 * 1024:
                                logger.warning("音频文件超出大小限制: %d MB > %d MB", downloaded / 1024 / 1024, max_size_mb)
                                f.close()
                                try:
                                    os.unlink(temp_path)
                                except Exception:
                                    pass
                                return None
                            f.write(chunk)
                    logger.info("音频下载成功: %s (%.2f MB)", temp_path, downloaded / 1024 / 1024)
                    return temp_path
                except asyncio.CancelledError:
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass
                    raise
                except Exception as e:
                    logger.warning("写入临时文件失败: %s, 路径: %s", str(e), temp_path)
                    try:
                        os.unlink(temp_path)
                    except Exception:
                        pass
                    return None
    except Exception as e:
        logger.warning("下载音频失败: %s", str(e))
        return None


def _cleanup_temp_files() -> Tuple[int, int]:
    cache_dir = tempfile.gettempdir()
    prefixes = ("bktools_audio_", "bktools_video_", "bktools_voice_")
    count = 0
    size = 0
    for name in os.listdir(cache_dir):
        if not name.startswith(prefixes):
            continue
        path = os.path.join(cache_dir, name)
        try:
            size += os.path.getsize(path)
            os.unlink(path)
            count += 1
        except OSError:
            pass
    return count, size


def _convert_to_wav(input_path: str, max_duration_sec: int = 60) -> Optional[str]:
    """将音频文件转换为 wav 格式，并限制时长"""
    try:
        from pydub import AudioSegment
        
        # 加载音频文件
        audio = AudioSegment.from_file(input_path)
        
        # 限制时长
        if len(audio) > max_duration_sec * 1000:
            audio = audio[:max_duration_sec * 1000]
            logger.info("音频已截断至 %d 秒", max_duration_sec)
        
        # 转换为 wav 格式
        fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="bktools_voice_")
        os.close(fd)
        
        audio.export(wav_path, format="wav")
        logger.info("音频转换成功: %s", wav_path)
        
        # 删除原始文件
        if os.path.exists(input_path):
            os.unlink(input_path)
        
        return wav_path
    except ImportError:
        logger.warning("pydub 未安装，无法转换音频格式")
        return None
    except Exception as e:
        logger.error("音频转换失败: %s", e)
        return None


# ---------------------------------------------------------------------------
# 链接去重 / 机器人互踩（回环）防护
#
# 原实现只有一份进程内 ``Dict[str, float]`` 缓存，键是 ``platform:group:gid:url``。
# 群里同时挂两个机器人账号时（两个 AstrBot 实例、同机两份部署、或同一实例两个
# 适配器），A 解析完发出的结果被 B 当成新链接收走，B 的结果又被 A 收走 —— 两边
# 各写各的内存缓存，谁也看不见谁，「左脚踩右脚」无限循环。
#
# 这里补齐四层：
#   1. 共享去重存储（落盘 + 排他锁）：同机多实例共用一份「链接 → 解析时间」；
#   2. 链接规范化 + 作品 ID 归一：短链/长链/带追踪参数的链接归到同一个键；
#   3. 产物指纹：本插件发出的每条消息尾巴带零宽标记，跨机器也能认出来；
#   4. 回环熔断：同一键短时间内被反复触发超过阈值，直接拒绝解析。
# ---------------------------------------------------------------------------

# 追踪类参数不参与去重键：带上它们每次分享都是「新链接」，去重永远命中不了
_TRACKING_PARAMS = frozenset({
    "from", "from_source", "from_source_id", "from_spmid", "share_source",
    "share_medium", "share_token", "share_id", "share_plat", "share_session_id",
    "share_tag", "source", "channel", "enter_from", "sender_device", "web_id",
    "timestamp", "_t", "t", "tt_from", "clicktime", "scene", "ref", "referer",
    "referrer", "is_copy_url", "is_from_webapp", "app_id", "spmid", "seid",
    "unique_k", "vd_source", "buvid", "share_app_id", "share_app_name",
    "previous_page", "previous_page_type", "enter_method", "title",
    "comment_scene", "traffic_source", "traffic_source_id",
})
_TRACKING_PARAM_PREFIXES = ("utm_", "share_", "from_", "is_from_", "wx_", "utm")

# 平台 + 作品 ID 归一表：命中后短链展开前后、卡片里的直链、分享页链接都会落到
# 同一个键，不依赖 URL 长得一样。host 用于避免把别站同名的参数当作品 ID。
_WORK_ID_SIGNATURES: Tuple[Tuple[str, Tuple[str, ...], Tuple["re.Pattern[str]", ...]], ...] = (
    (
        "douyin",
        ("douyin.com", "iesdouyin.com"),
        (
            re.compile(r"/(?:share/)?(?:video|note|slides|gallery)/(\d{6,})"),
            re.compile(r"[?&](?:modal_id|aweme_id|item_id|vid)=(\d{6,})"),
        ),
    ),
    (
        "xhs",
        ("xiaohongshu.com", "rednote.com", "xhslink.com", "xhslink.cn"),
        (
            re.compile(r"/(?:explore|discovery/item|item)/([0-9a-fA-F]{16,32})"),
            re.compile(r"[?&](?:noteId|note_id)=([0-9a-fA-F]{16,32})"),
        ),
    ),
    (
        "bilibili",
        ("bilibili.com", "b23.tv", "bili2233.cn", "bili.im"),
        (
            re.compile(r"(BV[0-9A-Za-z]{10})"),
            re.compile(r"/video/(av\d+)", re.IGNORECASE),
        ),
    ),
    (
        "kuaishou",
        ("kuaishou.com", "gifshow.com", "chenzhongtech.com"),
        (
            re.compile(r"/short-video/([0-9A-Za-z_-]{6,})"),
            re.compile(r"[?&](?:photoId|photo_id)=([0-9A-Za-z_-]{6,})"),
        ),
    ),
    (
        "qishui",
        ("qishui.douyin.com", "music.douyin.com", "qishui.com"),
        (
            re.compile(r"[?&#]track_id=(\d{5,})"),
            re.compile(r"/track/(\d{5,})"),
        ),
    ),
    (
        "netease",
        ("music.163.com", "163cn.tv", "y.music.163.com"),
        (
            re.compile(r"/(?:song|track|m)/(\d{4,})"),
            re.compile(r"[?&#](?:id|ids)=(\d{4,})"),
        ),
    ),
    (
        "qqmusic",
        ("y.qq.com", "i.y.qq.com", "c6.y.qq.com"),
        (
            re.compile(r"/songDetail/([0-9A-Za-z]{10,})"),
            re.compile(r"[?&]songmid=([0-9A-Za-z]{10,})"),
        ),
    ),
    (
        "wechat_channel",
        ("channels.weixin.qq.com", "finder.video.qq.com"),
        (
            re.compile(r"[?&](?:finderFeedId|feedId|objectId)=([\w-]{6,})"),
        ),
    ),
    (
        "weibo",
        ("weibo.com", "weibo.cn"),
        (
            re.compile(r"/(?:tv/show|detail|status)/([0-9A-Za-z]{6,})"),
        ),
    ),
)

# 零宽指纹：用 U+200B / U+2060 把 "BKT" 编码进去，正文里肉眼不可见，
# 但会被原样带到对方机器人的 message_str 里，用来识别「这是本插件的产物」。
_FP_ZERO = "\u200b"
_FP_ONE = "\u2060"
_FP_TAG = "BKT"
_FP_RE = re.compile(r"[\u200b\u2060]{16,}")


def _link_fingerprint() -> str:
    """生成固定的零宽产物标记（24 个不可见字符，8 bit × 3 字符）。"""
    bits = "".join(format(ord(ch), "08b") for ch in _FP_TAG)
    return "".join(_FP_ONE if bit == "1" else _FP_ZERO for bit in bits)


_FP_TOKEN = _link_fingerprint()


def _has_link_fingerprint(text: str) -> bool:
    """判断文本里是否带本插件产物标记。"""
    raw = str(text or "")
    if not raw or (_FP_ZERO not in raw and _FP_ONE not in raw):
        return False
    for match in _FP_RE.finditer(raw):
        code = match.group(0)
        if len(code) % 8:
            continue
        chars = []
        for index in range(0, len(code), 8):
            chunk = code[index : index + 8]
            value = int("".join("1" if ch == _FP_ONE else "0" for ch in chunk), 2)
            if value == 0:
                break
            chars.append(chr(value))
        if _FP_TAG in "".join(chars):
            return True
    return False


def _normalize_link_key(url: str) -> str:
    """把链接压成稳定的去重键：去 scheme、去 www、去追踪参数、参数排序。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if not raw.lower().startswith(("http://", "https://")):
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw.lower()
    host = (parsed.hostname or "").rstrip(".").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return raw.lower()
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    kept: List[Tuple[str, str]] = []
    for key, values in parse_qs(parsed.query, keep_blank_values=True).items():
        lower = key.lower()
        if lower in _TRACKING_PARAMS or lower.startswith(_TRACKING_PARAM_PREFIXES):
            continue
        for value in values:
            kept.append((lower, value))
    kept.sort()
    query = urlencode(kept) if kept else ""
    return f"{host}{path}" + (f"?{query}" if query else "")


def _work_id_key(url: str) -> str:
    """提取平台作品 ID；取不到返回空串。

    短链展开前后的 URL 一定不同，但作品 ID 相同 —— 用它做键才能让
    「v.douyin.com/xxx」和「douyin.com/video/7300…」互相认出来。
    """
    host = _url_host(url)
    if not host:
        return ""
    decoded = unquote(str(url or ""))
    for platform, hosts, patterns in _WORK_ID_SIGNATURES:
        if not any(_host_matches(host, domain) for domain in hosts):
            continue
        for pattern in patterns:
            match = pattern.search(decoded)
            if match:
                return f"{platform}:{match.group(1).lower()}"
    return ""


def _link_keys(url: str) -> List[str]:
    """一条链接的全部去重键（规范化键 + 作品 ID 键）。"""
    keys: List[str] = []
    normalized = _normalize_link_key(url)
    if normalized:
        keys.append(f"u:{normalized}")
    work_id = _work_id_key(url)
    if work_id:
        keys.append(f"w:{work_id}")
    return keys


@contextmanager
def _exclusive_file_lock(lock_path: str):
    """对锁文件加排他锁（Windows: msvcrt，POSIX: flock）。

    只串行化「读-改-写」这一小段，持有时间在毫秒级。Windows 的 LK_LOCK
    每 1 秒重试一次、最多阻塞 10 秒，比并发写坏 JSON 更能接受。
    加锁失败时退化为无锁执行，不阻断解析。
    """
    handle = None
    try:
        folder = os.path.dirname(lock_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        handle = open(lock_path, "a+b")
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except Exception as ex:
        logger.debug("链接去重文件锁获取失败（退化为无锁）: %s", ex)
        handle = None
    try:
        yield
    finally:
        if handle is not None:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                handle.close()
            except Exception:
                pass


class _SharedLinkDedup:
    """跨进程共享的链接去重存储（单 JSON 文件 + 排他锁）。

    结构：``{"v": 1, "items": {"<scope>:<linkkey>": {"ts": 1790000000.0, "n": 1}}}``
    - ``ts``：该键最近一次「被允许解析」的时间，命中时不再刷新，保证窗口自然过期；
    - ``n``：窗口内被触发的累计次数，用于回环熔断（两个机器人互刷时 n 会迅速上涨）。
    """

    def __init__(self, path: str):
        self.path = path
        self.lock_path = f"{path}.lock"

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        except Exception as ex:
            logger.debug("读取共享去重存储失败（按空处理）: %s", ex)
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, items: Dict[str, Any]) -> None:
        folder = os.path.dirname(self.path)
        tmp_path = f"{self.path}.{os.getpid()}.tmp"
        try:
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {"v": 1, "items": items},
                    handle,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            # 先写临时文件再原子替换：并发读到半截文件会解析失败，等于去重失效
            os.replace(tmp_path, self.path)
        except Exception as ex:
            logger.debug("写入共享去重存储失败（不影响本次解析）: %s", ex)
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass

    def check(
        self,
        keys: List[str],
        *,
        window: float,
        guard_max: int,
        guard_window: float,
        now: Optional[float] = None,
        mark: bool = True,
    ) -> Tuple[bool, str]:
        """判断是否应跳过；返回 (是否跳过, 原因)。

        mark=False 为纯查询：既不登记新链接，也不累加命中次数、不写文件。
        自动解析在短链展开前会先探一次是否重复，必须是只读的，否则会把链接
        提前写进共享库，随后的真正解析反而被自己判成重复而跳过。
        """
        if not keys:
            return False, ""
        stamp = time.time() if now is None else now
        keep_after = stamp - max(window, guard_window)
        with _exclusive_file_lock(self.lock_path):
            raw_items = self._load().get("items")
            items: Dict[str, Any] = raw_items if isinstance(raw_items, dict) else {}
            # 顺带回收过期键，避免文件无限增长
            items = {
                key: value
                for key, value in items.items()
                if isinstance(value, dict) and float(value.get("ts") or 0) >= keep_after
            }
            skip = False
            reason = ""
            for key in keys:
                record = items.get(key)
                if not isinstance(record, dict):
                    continue
                last = float(record.get("ts") or 0)
                hits = int(record.get("n") or 0)
                if guard_max > 0 and hits >= guard_max and (stamp - last) < guard_window:
                    skip = True
                    reason = f"回环熔断（{int(stamp - last)} 秒内已触发 {hits} 次）"
                    break
                if (stamp - last) < window:
                    skip = True
                    reason = f"去重命中（{int(stamp - last)} 秒前已解析）"
                    break
            if mark:
                if skip:
                    # 命中不刷新 ts：否则每次互踩都把窗口续期，用户永远发不出去
                    for key in keys:
                        record = items.get(key)
                        if isinstance(record, dict):
                            record["n"] = int(record.get("n") or 0) + 1
                        else:
                            items[key] = {"ts": stamp, "n": 1}
                else:
                    for key in keys:
                        items[key] = {"ts": stamp, "n": 1}
                if len(items) > 5000:  # 硬上限，防止异常场景把文件撑爆
                    newest = sorted(
                        items.items(),
                        key=lambda item: float(item[1].get("ts") or 0),
                        reverse=True,
                    )[:2500]
                    items = dict(newest)
                self._save(items)
        return skip, reason

    def stats(self) -> Tuple[int, int]:
        """返回 (条目数, 累计触发次数)，供 /bk状态 展示。"""
        items = self._load().get("items")
        if not isinstance(items, dict):
            return 0, 0
        total = 0
        for value in items.values():
            if isinstance(value, dict):
                total += int(value.get("n") or 0)
        return len(items), total


def _url_host(url: str) -> str:
    try:
        return (urlparse(str(url or "")).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""


def _host_matches(host: str, domain: str) -> bool:
    normalized = str(domain or "").rstrip(".").lower()
    return bool(host and normalized and (host == normalized or host.endswith(f".{normalized}")))


def _is_qishui_url(url: str) -> bool:
    host = _url_host(url)
    return any(
        _host_matches(host, domain)
        for domain in ("qishui.douyin.com", "music.douyin.com", "qishui.com")
    )


# 汽水分享页按移动端 UA 返回完整 SSR 数据（音频直链 + 歌词 + 曲目信息）
_QISHUI_PAGE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 "
    "Mobile/15E148 Safari/604.1 Edg/122.0.0.0"
)
_QISHUI_ROUTER_DATA_RE = re.compile(r"_ROUTER_DATA\s*=\s*(\{.*?\});", re.S)


def _qishui_track_id(text: str) -> str:
    """从汽水分享链接（含短链跳转结果）中提取 track_id。"""
    raw = unquote(str(text or ""))
    match = re.search(r"(?:[?&#]track_id=|/track/)(\d{5,})", raw)
    return match.group(1) if match else ""


def _qishui_lyric_text(lyrics: Any) -> str:
    """把汽水逐字歌词转换成 LRC 文本，复用音乐卡片歌词预览。"""
    if not isinstance(lyrics, dict):
        return ""
    sentences = lyrics.get("sentences")
    if not isinstance(sentences, list):
        return ""
    lines: List[str] = []
    for sentence in sentences:
        if not isinstance(sentence, dict):
            continue
        text = str(sentence.get("text") or "").strip()
        if not text:
            words = sentence.get("words")
            if isinstance(words, list):
                text = "".join(
                    str(word.get("text") or "")
                    for word in words
                    if isinstance(word, dict)
                ).strip()
        if not text:
            continue
        try:
            start_ms = max(0, int(sentence.get("startMs") or 0))
        except (TypeError, ValueError):
            start_ms = 0
        minutes, remainder = divmod(start_ms, 60_000)
        seconds, millis = divmod(remainder, 1000)
        lines.append(f"[{minutes:02d}:{seconds:02d}.{millis:03d}]{text}")
    return "\n".join(lines)


def _parse_qishui_share_html(html: str) -> Optional[Dict[str, Any]]:
    """解析汽水分享页 SSR 数据，提取音频直链与曲目信息。

    上游 beta-luna 的 seo_track 已不再返回 track_player，配置接口会因此
    解析失败；分享页的 _ROUTER_DATA 仍保留完整数据，作为独立兜底。
    """
    match = _QISHUI_ROUTER_DATA_RE.search(str(html or ""))
    if not match:
        return None
    try:
        root = json.loads(match.group(1))
    except (json.JSONDecodeError, TypeError):
        return None
    page = get_path(root, "loaderData.track_page")
    if not isinstance(page, dict):
        return None
    option = page.get("audioWithLyricsOption")
    if not isinstance(option, dict):
        return None
    audio = str(option.get("url") or "").strip()
    if not _is_http_url(audio):
        return None
    track = option.get("trackInfo") if isinstance(option.get("trackInfo"), dict) else {}
    album = track.get("album") if isinstance(track.get("album"), dict) else {}
    artists = track.get("artists") if isinstance(track.get("artists"), list) else []
    author = str(option.get("artistName") or "").strip()
    if not author and artists and isinstance(artists[0], dict):
        author = str(artists[0].get("name") or "").strip()
    title = str(option.get("trackName") or track.get("name") or "").strip()
    duration_ms = track.get("duration")
    if not isinstance(duration_ms, (int, float)) or isinstance(duration_ms, bool):
        duration_ms = 0
    if duration_ms <= 0:
        try:
            duration_ms = int(float(option.get("duration") or 0) * 1000)
        except (TypeError, ValueError):
            duration_ms = 0
    return {
        "name": title,
        "singer": author,
        "album": str(album.get("name") or "").strip(),
        "cover": str(option.get("coverURL") or "").strip(),
        "url": audio,
        "lyric": _qishui_lyric_text(option.get("lyrics")),
        "duration_ms": int(duration_ms or 0),
    }


# ── 汽水 MV（音乐视频）──────────────────────────────────────────────────────
# 汽水 MV 分享页（music.douyin.com/qishui/share/ugc_video?ugc_video_id=…）只给抖音
# 作品 ID，页面上没有曲目 track_id：拿它打 seo_track 只会回
# status_code=1000091「SEO页面歌曲未知」，音频链路对 MV 完全无效。
# MV 的播放档位只能从作品详情取：
#   aweme_detail.video.video_model.fallback_api → fplay 全档（main_url 是 qAAB 密文）
#   aweme_detail.video.bit_rate[] / play_addr*  → 明文档位兜底（最高只到 540p）
_QISHUI_UGC_VIDEO_RE = re.compile(r"[?&]ugc_video_id=(\d{15,20})", re.I)
_QISHUI_AWEME_PAGE_RE = re.compile(
    r"douyin\.com/(?:share/)?(?:video|note|slides)/(\d{15,20})", re.I
)
# 三域实测免签 200，按序回退（api2-normal-c.amemv.com 不通）
_QISHUI_AWEME_HOSTS = (
    "https://api3-core-c.amemv.com",
    "https://api.amemv.com",
    "https://aweme.snssdk.com",
)
_QISHUI_AWEME_DETAIL_PATH = "/aweme/v1/aweme/detail/"
# aid=392139 + device_id=2 是实测可过的游客组合；aid=1128 的详情不带 fplay 句柄
_QISHUI_AWEME_AID = "392139"
_QISHUI_AWEME_DEVICE_ID = "2"
# 视频 3.0 档位编号：360p=1 480p=2 540p=2 720p=4 1080p=8 2K=16 4K=32 原画=64
_VIDEO_QUALITY_TABLE = {
    "360p": ("360p", 1),
    "480p": ("480p", 2),
    "540p": ("540p", 2),
    "720p": ("720p", 4),
    "1080p": ("1080p", 8),
    # 值里的 level 一律用规范名（4k/2k → 2160p/1440p），展示名走 _VIDEO_LEVEL_LABELS
    "1440p": ("1440p", 16),
    "2k": ("1440p", 16),
    "2160p": ("2160p", 32),
    "4k": ("2160p", 32),
    "original": ("original", 64),
}
# level → 展示名（level 是合并键，展示要好看）
_VIDEO_LEVEL_LABELS = {"1440p": "2K", "2160p": "4K", "4k+": "4K+", "original": "原画"}
# 用户可输入的画面档位别名（/bk音乐 <链接> 原画）
_MV_LEVEL_INPUTS = {
    "原画": "original", "源的画": "original", "母带": "original", "original": "original",
    "4k+": "4k+", "4k": "2160p", "2160": "2160p", "2160p": "2160p",
    "2k": "1440p", "1440": "1440p", "1440p": "1440p",
    "1080": "1080p", "1080p": "1080p", "720": "720p", "720p": "720p",
    "540": "540p", "540p": "540p", "480": "480p", "480p": "480p",
    "360": "360p", "360p": "360p",
}
# 原画（母带）口：aweme/v1/play 的 ratio=default，零签名直出母带。
#   GET https://api-play-hj.amemv.com/aweme/v1/play/?video_id=<vid>
#        &ratio=default&lr=unwatermarked&aid=638&watermark=0
#   → 302 → CDN；hj 域的 Location 带 qs=13（平台自己的母带标记）与 br
# 实测同一条汽水 MV：最高转码 1080p 17.6MB vs 母带 352MB
_QISHUI_PLAY_HOSTS = (
    "https://api-play-hj.amemv.com",
    "https://aweme.snssdk.com",
    "https://api-play.amemv.com",
)
_QISHUI_PLAY_QUERY = {
    "ratio": "default", "lr": "unwatermarked", "aid": "638", "watermark": "0",
}
_QISHUI_ORIGIN_QS_RE = re.compile(r"[?&]qs=13(?:&|$)")
# qAAB 的 KDF 盐（与 qishui-music/core.js 的 QAAB_SALT_HEX 同源）
_QISHUI_QAAB_SALT_HEX = (
    "4dd4c2e6b83162090e52b3c7a6733ba41cb2462b829ab58a196b39db57177524"
    "f49baf7f08e8d68d26a72e37c1a95a2f1f05a51892aef2949732b62a38aadd58"
)

# AES-128 标准 S 盒 / 逆 S 盒（公开常量）。刻意不引 cryptography/pycryptodome：
# 插件只解几百字节的播放地址，纯 Python 实现足够，且不用给用户加安装依赖。
_AES_SBOX_HEX = (
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_AES_INV_SBOX_HEX = (
    "52096ad53036a538bf40a39e81f3d7fb"
    "7ce339829b2fff87348e4344c4dee9cb"
    "547b9432a6c2233dee4c950b42fac34e"
    "082ea16628d924b2765ba2496d8bd125"
    "72f8f66486689816d4a45ccc5d65b692"
    "6c704850fdedb9da5e154657a78d9d84"
    "90d8ab008cbcd30af7e45805b8b34506"
    "d02c1e8fca3f0f02c1afbd0301138a6b"
    "3a9111414f67dcea97f2cfcef0b4e673"
    "96ac7422e7ad3585e2f937e81c75df6e"
    "47f11a711d29c5896fb7620eaa18be1b"
    "fc563e4bc6d279209adbc0fe78cd5af4"
    "1fdda8338807c731b11210592780ec5f"
    "60517fa919b54a0d2de57a9f93c99cef"
    "a0e03b4dae2af5b0c8ebbb3c83539961"
    "172b047eba77d626e169146355210c7d"
)
_AES_SBOX = bytes.fromhex(_AES_SBOX_HEX)
_AES_INV_SBOX = bytes.fromhex(_AES_INV_SBOX_HEX)


def _aes_xtime(value: int) -> int:
    value <<= 1
    return (value ^ 0x1B) & 0xFF if value & 0x100 else value & 0xFF


def _aes_mul(a: int, b: int) -> int:
    """GF(2^8) 乘法（AES 多项式 x^8 + x^4 + x^3 + x + 1）。"""
    out = 0
    while b:
        if b & 1:
            out ^= a
        a = _aes_xtime(a)
        b >>= 1
    return out


def _aes128_expand_key(key: bytes) -> List[List[int]]:
    words = [list(key[i * 4:(i + 1) * 4]) for i in range(4)]
    rcon = 1
    for index in range(4, 44):
        temp = list(words[index - 1])
        if index % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_AES_SBOX[byte] for byte in temp]
            temp[0] ^= rcon
            rcon = _aes_xtime(rcon)
        words.append([words[index - 4][k] ^ temp[k] for k in range(4)])
    return words


def _aes_decrypt_block(block: bytes, words: List[List[int]]) -> bytes:
    """AES 单块解密；state 用扁平 16 字节，state[r + 4c] 即字节序。"""
    state = list(block)

    def add_round_key(round_no: int) -> None:
        for column in range(4):
            word = words[round_no * 4 + column]
            for row in range(4):
                state[row + 4 * column] ^= word[row]

    def inv_shift_rows() -> None:
        for row in range(1, 4):
            cells = [state[row + 4 * column] for column in range(4)]
            cells = cells[-row:] + cells[:-row]  # 第 r 行循环右移 r 字节
            for column in range(4):
                state[row + 4 * column] = cells[column]

    def inv_sub_bytes() -> None:
        for index in range(16):
            state[index] = _AES_INV_SBOX[state[index]]

    def inv_mix_columns() -> None:
        for column in range(4):
            a0, a1, a2, a3 = (state[row + 4 * column] for row in range(4))
            state[0 + 4 * column] = (
                _aes_mul(a0, 14) ^ _aes_mul(a1, 11) ^ _aes_mul(a2, 13) ^ _aes_mul(a3, 9)
            )
            state[1 + 4 * column] = (
                _aes_mul(a0, 9) ^ _aes_mul(a1, 14) ^ _aes_mul(a2, 11) ^ _aes_mul(a3, 13)
            )
            state[2 + 4 * column] = (
                _aes_mul(a0, 13) ^ _aes_mul(a1, 9) ^ _aes_mul(a2, 14) ^ _aes_mul(a3, 11)
            )
            state[3 + 4 * column] = (
                _aes_mul(a0, 11) ^ _aes_mul(a1, 13) ^ _aes_mul(a2, 9) ^ _aes_mul(a3, 14)
            )

    add_round_key(10)
    for round_no in range(9, 0, -1):
        inv_shift_rows()
        inv_sub_bytes()
        add_round_key(round_no)
        inv_mix_columns()
    inv_shift_rows()
    inv_sub_bytes()
    add_round_key(0)
    return bytes(state)


def _aes128_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-128-CBC 解密并按 PKCS#7 去填充。"""
    if len(key) != 16 or len(iv) != 16 or not data or len(data) % 16:
        raise ValueError("AES-128-CBC 参数非法")
    words = _aes128_expand_key(key)
    previous = iv
    out = bytearray()
    for offset in range(0, len(data), 16):
        block = data[offset:offset + 16]
        plain = _aes_decrypt_block(block, words)
        out.extend(bytes(a ^ b for a, b in zip(plain, previous)))
        previous = block
    pad = out[-1] if out else 0
    if 1 <= pad <= 16:
        del out[-pad:]
    return bytes(out)


def _qishui_b64_bytes(text: str) -> bytes:
    """汽水/抖音的 base64 变体：URL-safe、可能用 $ @ # 代替 + / =、尾部无填充。"""
    raw = str(text or "").strip()
    if not raw:
        return b""
    for candidate in (raw, raw.replace("$", "+").replace("@", "/").replace("#", "=")):
        normalized = candidate.replace("-", "+").replace("_", "/").rstrip("=")
        normalized += "=" * (-len(normalized) % 4)
        try:
            return base64.b64decode(normalized, validate=True)
        except Exception:
            continue
    return b""


def _qishui_qaab_url(token: str, key_seed: str) -> str:
    """解 qAAB 播放地址：base64 → 去 4 字节头 → AES-128-CBC。

    key/iv 由 SHA512(SHA512(seed) || SALT) 派生（前 16 字节做 key，16~32 做 iv）。
    明文本身就是 URL；http(s) 直链原样返回。解不出返回空串。
    """
    value = str(token or "").strip()
    if not value:
        return ""
    if _is_http_url(value):
        return value
    seed = _qishui_b64_bytes(key_seed)
    payload = _qishui_b64_bytes(value)
    if not seed or len(payload) <= 4:
        return ""
    digest = hashlib.sha512(
        hashlib.sha512(seed).digest() + bytes.fromhex(_QISHUI_QAAB_SALT_HEX)
    ).digest()
    try:
        plain = _aes128_cbc_decrypt(digest[:16], digest[16:32], payload[4:])
    except Exception:
        return ""
    url = plain.decode("utf-8", "ignore").strip()
    return url if _is_http_url(url) else ""


def _qishui_mv_id(text: str) -> str:
    """从汽水 MV 分享链 / 抖音作品页提取 aweme_id。

    ⚠️ ugc_video_id 是抖音作品 ID，不是汽水 track_id。两者同为 19 位数字，
    只能靠 URL 语义区分，所以必须先认 ugc_video_id / /video/<id>。
    """
    raw = unquote(str(text or ""))
    match = _QISHUI_UGC_VIDEO_RE.search(raw) or _QISHUI_AWEME_PAGE_RE.search(raw)
    return match.group(1) if match else ""


def _video_level(meta: Mapping[str, Any]) -> Tuple[str, int]:
    """视频档位 → (level, quality_type)。level 已归一（4k/2k → 2160p/1440p）。

    归一很关键：同一分辨率的两种写法必须合成一档，否则卡片上会出现
    「4K」和「2160p」两条，用户没法选。
    """
    definition = str(meta.get("definition") or "").strip().lower()
    quality = str(meta.get("quality") or "").strip().lower()
    if quality == "original" or definition == "original":
        return _VIDEO_QUALITY_TABLE["original"]
    if definition in _VIDEO_QUALITY_TABLE:
        return _VIDEO_QUALITY_TABLE[definition]
    height = _to_int(meta.get("vheight") or meta.get("height"), 0)
    for name, threshold in (
        ("2160p", 2160), ("1440p", 1440), ("1080p", 1080),
        ("720p", 720), ("540p", 540), ("480p", 480), ("360p", 1),
    ):
        if height >= threshold:
            return _VIDEO_QUALITY_TABLE[name]
    return "", 0


def _strip_force_fids(url: str) -> str:
    """去掉 fplay 的 force_fids：该参数是「按 fid 过滤」，留着只会拿到子集。

    实测同一条作品：带 detail 下发的 12 个 token → 14 档，去掉 → 17 档，
    多出来的是 4K/2K 之类被过滤掉的档位。
    """
    text = str(url or "")
    if not text or "force_fids=" not in text:
        return ""
    return re.sub(r"[?&]force_fids=[^&]*", "", text)


def _normalize_mv_level(value: str) -> str:
    """用户输入的画质词 → 内部 level（原画/1080p/4k…）；空或未知按 auto。"""
    text = str(value or "").strip().lower()
    return _MV_LEVEL_INPUTS.get(text, "auto")


def _select_mv_gear(qualities: Any, level: str = "auto") -> Optional[Dict[str, Any]]:
    """在 qualities[] 里挑一档：精确命中 → 不高于目标的最高档 → 最低档。"""
    usable = [
        item for item in (qualities or [])
        if isinstance(item, dict) and _is_http_url(item.get("url"))
    ]
    if not usable:
        return None
    if not level or level == "auto":
        return usable[0]
    for item in usable:
        if item.get("level") == level:
            return item
    target = _VIDEO_QUALITY_TABLE.get(level, ("", 0))[1]
    lower = [item for item in usable if _to_int(item.get("quality_type"), 0) <= target]
    return lower[0] if lower else usable[-1]


def _split_music_arg(arg: str) -> Tuple[str, str]:
    """把「链接 [画质]」拆开：末位命中画质别名才算，链接里的斜杠不受影响。"""
    text = str(arg or "").strip()
    if not text:
        return "", ""
    parts = text.split()
    if len(parts) >= 2 and parts[-1].lower() in _MV_LEVEL_INPUTS:
        return " ".join(parts[:-1]), parts[-1].lower()
    return text, ""


def _format_count(value: Any) -> str:
    """播放量/点赞数的可读化：16211214 → 1621.1万。"""
    if isinstance(value, bool):
        return ""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    if number >= 100_000_000:
        return f"{number / 100_000_000:.1f}".rstrip("0").rstrip(".") + "亿"
    if number >= 10_000:
        return f"{number / 10_000:.1f}".rstrip("0").rstrip(".") + "万"
    return str(number)


def _qishui_mv_cover(video: Mapping[str, Any]) -> str:
    """MV 封面：横屏作品优先取首帧（16:9，播放器卡片的门面）。

    `video.cover` 常见 `~tplv-…:0.heic`，浏览器/QQ 卡片都显示不了；
    同图的 `.jpeg` 变体在 `dynamic_cover` 里，改模板串会破坏签名，只能换字段。
    """
    landscape = _to_int(video.get("width"), 0) > _to_int(video.get("height"), 0)
    order = (
        ("origin_cover", "dynamic_cover", "cover") if landscape
        else ("cover", "dynamic_cover", "origin_cover")
    )
    for key in order:
        value = video.get(key)
        if not isinstance(value, dict):
            continue
        for url in value.get("url_list") or []:
            text = str(url or "")
            if _is_http_url(text) and ".heic" not in text.lower():
                return text
    for key in order:
        url = _pick_http_url(video.get(key))
        if url:
            return url
    return ""


def _qishui_mv_payload(
    detail: Mapping[str, Any],
    fplay: Optional[Mapping[str, Any]] = None,
    *,
    extra_fplays: Optional[List[Mapping[str, Any]]] = None,
    origin: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """作品详情（+ fplay 响应）→ 音乐 2.0 的 type=mv 对象。

    fplay 一条响应就包含全部转码档；拿不到 fplay 句柄时退回明文档
    （bit_rate[] / play_addr*），代价是最高只到 720p、且没有 1080p 正常档。
    """
    if not isinstance(detail, dict) or not detail:
        return None
    video = detail.get("video") if isinstance(detail.get("video"), dict) else {}
    author = detail.get("author") if isinstance(detail.get("author"), dict) else {}
    music = detail.get("music") if isinstance(detail.get("music"), dict) else {}
    stats = detail.get("statistics") if isinstance(detail.get("statistics"), dict) else {}
    model: Dict[str, Any] = {}
    raw_model = video.get("video_model")
    if isinstance(raw_model, dict):
        model = raw_model
    elif isinstance(raw_model, str) and raw_model.strip():
        try:
            parsed = json.loads(raw_model)
            model = parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            model = {}

    duration_ms = _to_int(detail.get("duration"), 0) or _to_int(video.get("duration"), 0)
    gears: List[Dict[str, Any]] = []

    def push(
        url: str,
        level: str,
        quality_type: int,
        *,
        br: Any = 0,
        size: Any = 0,
        codec: str = "",
        width: Any = 0,
        height: Any = 0,
        md5: str = "",
        via: str = "primary",
    ) -> None:
        if not url or not level:
            return
        byte_size = _to_int(size, 0)
        gears.append({
            "label": _VIDEO_LEVEL_LABELS.get(level, level),
            "level": level,
            "quality_type": quality_type,
            "url": url,
            "br": _to_int(br, 0),
            "size": byte_size,
            "size_label": _format_size_label(byte_size),
            "format": "mp4",
            "codec": str(codec or "").lower(),
            "md5": str(md5 or ""),
            "width": _to_int(width, 0),
            "height": _to_int(height, 0),
            "duration_ms": duration_ms,
            "preview": False,
            "locked": False,
            "vip": False,
            "via": via,
            "expire_at": 0,
        })

    # 详情自带的 fallback_api 带 force_fids（只筛子集）；去掉 force_fids 的宽表
    # 才有完整档位（实测 14 档 → 17 档），两份都收，按 level 收敛
    for index, payload in enumerate([fplay, *(extra_fplays or [])]):
        info = get_path(payload or {}, "video_info.data")
        if not (isinstance(info, dict) and info):
            continue
        seed = _clean_meta(info.get("key_seed")) or _clean_meta(model.get("key_seed"))
        block = info.get("video_list") or {}
        if isinstance(block, list):
            items = block
        elif isinstance(block, dict):
            items = list(block.values())
        else:
            items = []
        via = "primary" if index == 0 else "wide"
        for item in items[:48]:
            if not isinstance(item, dict):
                continue
            meta = item.get("video_meta") if isinstance(item.get("video_meta"), dict) else item
            level, quality_type = _video_level(meta)
            url = _qishui_qaab_url(
                item.get("main_url") or item.get("backup_url_1")
                or item.get("backup_url") or "",
                str(seed or ""),
            )
            push(
                url, level, quality_type,
                br=meta.get("real_bitrate") or meta.get("bitrate"),
                size=meta.get("size"),
                codec=str(meta.get("codec_type") or ""),
                width=meta.get("vwidth") or meta.get("width"),
                height=meta.get("vheight") or meta.get("height"),
                md5=str(meta.get("file_hash") or ""),
                via=via,
            )

    # 明文档：bit_rate[] 每档自带 definition（在 video_extra 这个 JSON 字符串里）
    for gear in video.get("bit_rate") or []:
        if not isinstance(gear, dict):
            continue
        addr = gear.get("play_addr") if isinstance(gear.get("play_addr"), dict) else {}
        meta = gear.get("video_extra")
        if isinstance(meta, str) and meta.strip():
            try:
                meta = json.loads(meta)
            except (json.JSONDecodeError, TypeError):
                meta = {}
        level, quality_type = _video_level(meta if isinstance(meta, dict) else {})
        codec = "bytevc1" if gear.get("is_bytevc1") else (
            "h265" if gear.get("is_h265") else "h264"
        )
        push(
            _pick_http_url(addr), level, quality_type,
            br=gear.get("bit_rate"),
            size=addr.get("data_size"),
            codec=codec,
            width=addr.get("width"),
            height=addr.get("height"),
            md5=str(addr.get("file_hash") or ""),
            via="fallback",
        )
    base_codec = "bytevc1" if video.get("is_bytevc1") else "h264"
    for key, codec in (
        ("play_addr", base_codec),
        ("play_addr_h264", "h264"),
        ("play_addr_265", "h265"),
        ("play_addr_lowbr", base_codec),
    ):
        addr = video.get(key)
        if not isinstance(addr, dict):
            continue
        level, quality_type = _video_level({
            "height": addr.get("height") or video.get("height"),
            "width": addr.get("width") or video.get("width"),
        })
        push(
            _pick_http_url(addr), level, quality_type,
            size=addr.get("data_size"),
            codec=codec,
            width=addr.get("width"),
            height=addr.get("height"),
            md5=str(addr.get("file_hash") or ""),
            via="fallback",
        )

    # 原画（母带）单独一条：它不是转码档，qs=13 端口给的
    if isinstance(origin, dict) and origin.get("url"):
        gears.append(dict(origin))

    # 同档收敛：同 level 多编码/多码率只留体积最大的一份
    best: Dict[str, Dict[str, Any]] = {}
    for gear in gears:
        old = best.get(gear["level"])
        if old is None or gear["size"] > old["size"] or (
            gear["size"] == old["size"] and gear["br"] > old["br"]
        ):
            best[gear["level"]] = gear
    qualities = sorted(
        best.values(), key=lambda q: (-q["quality_type"], -q["size"])
    )
    if not qualities:
        return None

    music_title = _clean_meta(music.get("title"))
    name = ""
    if music_title and not re.search(r"创作的原声|的原声|original sound", music_title, re.I):
        name = music_title
    if not name:
        desc = _clean_meta(detail.get("desc"))
        name = re.sub(r"#[^\s#]+", "", desc).strip() or desc
    singer = _clean_meta(author.get("nickname")) or _clean_meta(music.get("author"))
    avatar = _pick_http_url(author.get("avatar_medium")) or _pick_http_url(
        author.get("avatar_thumb")
    )
    main = qualities[0]
    return {
        "type": "mv",
        "platform": "qishui",
        "id": str(detail.get("aweme_id") or ""),
        "name": name,
        "singer": singer,
        "artists": (
            [{"id": str(author.get("uid") or ""), "name": singer, "avatar": avatar}]
            if singer else []
        ),
        "album": "",
        "album_id": "",
        "cover": _qishui_mv_cover(video),
        "duration_ms": duration_ms,
        "full_duration_ms": duration_ms,
        "preview": False,
        "vid": str((video.get("play_addr") or {}).get("uri") or model.get("video_id") or ""),
        "lyric": "",
        "tlyric": "",
        "url": main["url"],
        "level": main["level"],
        "label": main["label"],
        "quality_type": main["quality_type"],
        "br": main["br"],
        "size": main["size"],
        "size_label": main["size_label"],
        "format": "mp4",
        "codec": main["codec"],
        "md5": main["md5"],
        "qualities": qualities,
        "extra": {
            "media_type": "video",
            # 是否真的拿到母带：false 时 level=original 会降级到最高转码
            "has_original": any(q["level"] == "original" for q in qualities),
            "aweme_id": str(detail.get("aweme_id") or ""),
            "music_id": str(music.get("id_str") or music.get("id") or ""),
            "music_title": music_title,
            "music_author": _clean_meta(music.get("author")),
            "original_sound": bool(music.get("is_original_sound")),
            "desc": _clean_meta(detail.get("desc")),
            "play_count": _to_int(stats.get("play_count"), 0),
            "digg_count": _to_int(stats.get("digg_count"), 0),
            "comment_count": _to_int(stats.get("comment_count"), 0),
        },
    }


# 小红书域名集合：短链域名会 302 到笔记页，必须一并认作可解析链接。
# 2026-12 起小红书网页端主域名迁到 rednote.com（xhslink.cn 短链实测 302 到
# https://www.rednote.com/discovery/item/<id>），老域名 xiaohongshu.com 也会
# 跟随跳转，所以两套域名都要认，否则展开后认不出笔记页、接口拿短链解析失败。
_XHS_DOMAINS = frozenset((
    "xiaohongshu.com", "rednote.com",
    "xhslink.com", "xhslink.cn", "xhs.cn", "xhsurl.cn",
))
# 笔记详情页所在的主域名（含迁移后的 rednote）
_XHS_NOTE_HOSTS = ("xiaohongshu.com", "rednote.com")

# 视频自动解析域名集合（O(1) 查询）
_VIDEO_DOMAINS = frozenset((
    "douyin.com", "iesdouyin.com", "kuaishou.com",
    "bilibili.com", "b23.tv", "bili2233.cn", "bili.im",
    "weibo.com", "weibo.cn",
    "jimengai.com", "klingai.com", "jianying.com", "qianwen.com",
    "doubao.com", "weixin.qq.com",
)) | _XHS_DOMAINS


def _is_xhs_url(url: str) -> bool:
    """检测是否为小红书链接（含 xhslink.com / xhslink.cn 短链）。"""
    host = _url_host(url)
    return any(_host_matches(host, domain) for domain in _XHS_DOMAINS)


def _is_xhs_note_url(url: str) -> bool:
    """检测是否为小红书笔记详情页（非登录页、非短链）。

    域名同时接受 xiaohongshu.com 与迁移后的 rednote.com；路径保持三选一，
    避免把 ``/404/sec_...`` 这类风控页误当成笔记。
    """
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if not any(_host_matches(host, domain) for domain in _XHS_NOTE_HOSTS):
        return False
    path = parsed.path.lower()
    return "/discovery/item/" in path or "/explore/" in path or "/item/" in path


def _xhs_unwrap_share_url(url: str) -> str:
    """把小红书跳转出来的登录页 / 风控页还原成真实笔记地址。

    xhslink.cn / xhslink.com 多数情况不是 302 到笔记页，而是跳到
    ``https://www.xiaohongshu.com/login?redirectPath=<编码后的笔记地址>``
    （rednote.com 迁移后同样存在）。这个地址直接丢给解析接口只会拿到
    登录页，接口按“作品不存在”失败，所以从 redirectPath 里把原始笔记链接
    捞出来。

    另外网页端在无 Cookie 访问时会跳到 ``/404/sec_<token>?originalUrl=<真实地址>``
    这类风控中间页，originalUrl 里同样能还原笔记地址。
    """
    u = str(url or "").strip()
    if not u:
        return u
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    if not any(_host_matches(host, domain) for domain in _XHS_NOTE_HOSTS):
        return u
    path = parsed.path.lower()
    if not (path.startswith("/login") or path.startswith("/404") or "sec_" in path):
        return u
    try:
        qs = parse_qs(parsed.query)
    except ValueError:
        return u
    keys = ("redirectPath", "redirect_path", "redirect", "originalUrl", "original_url")
    for key in keys:
        for value in qs.get(key) or []:
            candidate = unquote(str(value)).strip()
            if _is_xhs_note_url(candidate):
                return candidate
    return u


_XHS_REQUEST_HOST = "www.xiaohongshu.com"


def _xhs_canonical_note_url(url: str) -> str:
    """把 rednote.com 笔记地址改回 www.xiaohongshu.com 再交给解析接口。

    2026-12 小红书网页端主域名迁到 rednote.com，但绝大多数第三方解析接口
    （含默认总接口）只认 xiaohongshu.com；rednote 地址会被判成
    「无法识别平台 / 解析参数与该平台不匹配」。这里只替换主机名，
    note id、xsec_token 等路径与 query 原样保留。
    """
    u = str(url or "").strip()
    if not u or not _is_xhs_note_url(u):
        return u
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    if _host_matches(host, "xiaohongshu.com"):
        return u
    if not _host_matches(host, "rednote.com"):
        return u
    netloc = _XHS_REQUEST_HOST
    try:
        if parsed.port:
            netloc = f"{netloc}:{parsed.port}"
    except ValueError:
        pass
    return urlunsplit(
        (parsed.scheme or "https", netloc, parsed.path, parsed.query, parsed.fragment)
    )


def _is_doubao_video_url(url: str) -> bool:
    """检测是否为豆包视频链接"""
    parsed = urlparse(str(url or ""))
    return _host_matches((parsed.hostname or "").lower(), "doubao.com") and "/video-sharing" in parsed.path.lower()


def _is_doubao_image_url(url: str) -> bool:
    """检测是否为豆包对话图片链接"""
    parsed = urlparse(str(url or ""))
    return _host_matches((parsed.hostname or "").lower(), "doubao.com") and "/thread/" in parsed.path.lower()


def _is_wechat_video_url(url: str) -> bool:
    """检测是否为微信视频号链接"""
    parsed = urlparse(str(url or ""))
    return _host_matches((parsed.hostname or "").lower(), "weixin.qq.com") and "/sph/" in parsed.path.lower()


def _video_auto_match(url: str) -> bool:
    if _is_qishui_url(url):
        return False
    if _is_doubao_video_url(url) or _is_doubao_image_url(url):
        return True
    if _is_wechat_video_url(url):
        return True
    host = _url_host(url)
    return any(_host_matches(host, domain) for domain in _VIDEO_DOMAINS)


def _music_platform(url: str) -> Optional[str]:
    host = _url_host(url)
    if _host_matches(host, "music.163.com") or _host_matches(host, "163cn.tv"):
        return "netease"
    if _host_matches(host, "y.qq.com") or (
        _host_matches(host, "qq.com") and "/n/ryqq" in urlparse(str(url or "")).path.lower()
    ):
        return "qq"
    if _is_qishui_url(url):
        return "qishui"
    if _host_matches(host, "kuwo.cn"):
        return "kuwo"
    return None


def _supported_share_url(url: str) -> bool:
    return bool(
        _video_auto_match(url)
        or _music_platform(url)
        or _is_douyin_profile_url(url)
    )


# 需要 HTTP 展开的已知短链域名；长链、音乐页、主页地址都带作品/用户 ID，
# 直接交给接口即可，没必要再多发一次 HEAD/GET。
_SHORT_LINK_HOSTS = (
    "v.douyin.com", "v.iesdouyin.com", "xhslink.com", "xhslink.cn",
    "xhs.cn", "xhsurl.cn", "b23.tv", "bili2233.cn", "bili.im",
    "v.kuaishou.com", "163cn.tv", "c.y.qq.com",
)


def _needs_short_link_resolve(url: str) -> bool:
    host = _url_host(url)
    return any(_host_matches(host, domain) for domain in _SHORT_LINK_HOSTS)


# ---------------------------------------------------------------------------
# 解析接口路由：🌐 总解析接口 + 🧩 平台专属接口
#
# 设置页新增 ``parse_endpoints``（template_list）：每条可单独选择平台、填
# 接口地址与优先级。链接进来先按域名归到平台，再按「优先级升序 → 同名平台
# 只取一条（唯一）→ 失败按 fallback_to_global 逐级降级 → 最后落到总解析
# 接口」。旧 ``xhs_parse`` 节作为小红书的隐式平台接口继续生效。
# ---------------------------------------------------------------------------
_PARSE_PLATFORM_HOSTS: Dict[str, Tuple[str, ...]] = {
    "douyin": ("douyin.com", "iesdouyin.com"),
    "kuaishou": ("kuaishou.com", "gifshow.com", "chenzhongtech.com"),
    "xiaohongshu": tuple(_XHS_DOMAINS),
    "bilibili": ("bilibili.com", "b23.tv", "bili2233.cn", "bili.im"),
    "weibo": ("weibo.com", "weibo.cn"),
    "jimeng": ("jimengai.com",),
    "kling": ("klingai.com",),
    "jianying": ("jianying.com",),
    "qianwen": ("qianwen.com",),
    "doubao": ("doubao.com",),
    "wechat_channel": ("weixin.qq.com",),
}

_PARSE_PLATFORM_LABELS: Dict[str, str] = {
    "any": "全部平台",
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
    "bilibili": "B站",
    "weibo": "微博",
    "jimeng": "即梦",
    "kling": "可灵",
    "jianying": "剪映",
    "qianwen": "千问",
    "doubao": "豆包",
    "wechat_channel": "微信视频号",
}

_PARSE_PLATFORMS = frozenset(("any", *_PARSE_PLATFORM_HOSTS))


def _link_platform(url: str) -> str:
    """把链接归到平台标识；不认识的链接返回空串（只走总解析接口）。"""
    u = str(url or "").strip()
    if not u:
        return ""
    if _is_doubao_video_url(u) or _is_doubao_image_url(u):
        return "doubao"
    if _is_wechat_video_url(u):
        return "wechat_channel"
    host = _url_host(u)
    if host.startswith("jimeng.") and _host_matches(host, "jianying.com"):
        return "jimeng"
    if _is_xhs_url(u):
        return "xiaohongshu"
    for platform, domains in _PARSE_PLATFORM_HOSTS.items():
        if platform in ("doubao", "wechat_channel", "xiaohongshu"):
            continue
        if any(_host_matches(host, domain) for domain in domains):
            return platform
    return ""


def _extract_netease_song_id(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    m = re.search(r"(?:id|ids)=([0-9]+)", s, flags=re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r"\b([0-9]{5,})\b", s)
    return m.group(1) if m else ""


def _is_douyin_profile_url(url: str) -> bool:
    """检测是否为抖音用户主页链接"""
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    path_lower = parsed.path.lower()
    if _host_matches(host, "v.douyin.com"):
        # v.douyin.com/xxxx 是不透明短链，既可能指向作品也可能指向主页。
        # 在重定向展开前不能把它默认认作主页，否则普通短视频会误入主页解析。
        return "/user/" in path_lower or "/profile/" in path_lower
    return _host_matches(host, "douyin.com") and "/user/" in path_lower


def _profile_items_from_response(
    payload: Dict[str, Any], configured_path: str = ""
) -> List[Dict[str, Any]]:
    """兼容常见主页接口列表结构，并优先尊重显式字段配置。"""
    candidates: List[str] = []
    configured = str(configured_path or "").strip()
    if configured:
        candidates.append(configured)
    candidates.extend(
        (
            "data",
            "data.items",
            "data.works",
            "data.aweme_list",
            "data.videos",
            "data.list",
            "items",
            "works",
            "aweme_list",
            "videos",
            "list",
        )
    )
    seen = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        value = get_path(payload, path)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


# 活动门禁状态 → /bk活动 列表里的中文标签（键与 GateValue 取值一一对应）
_GATE_STATUS_TEXT: Dict[str, str] = {
    "granted": "🟢 进行中，可领奖",
    "already_claimed": "⚪ 已领取过",
    "campaign_not_started": "⏳ 未开始",
    "campaign_expired": "⏹ 已结束",
    "campaign_disabled": "⏹ 已关闭",
    "cooldown": "⏳ 冷却中",
}


# 命令菜单分组：名称 / 匹配别名 / (命令用法, 说明)。
# 保持与 @filter.command 注册一一对应，新增命令时同步补一行，避免菜单漏项。
_BK_HELP_GROUPS: Tuple[Tuple[str, Tuple[str, ...], Tuple[Tuple[str, str], ...]], ...] = (
    ("解析", ("解析", "parse"), (
        ("/bk解析 <链接>", "万能解析：短视频 / 音乐 / 抖音主页"),
        ("/bk视频 <链接>", "短视频解析（别名 /bktv）"),
        ("/bk主页 <链接>", "抖音主页作品列表"),
        ("/bk停止解析", "停止当前会话解析任务（管理员）"),
    )),
    ("音乐", ("音乐", "music"), (
        ("/bk音乐 <链接>", "音乐链接解析：QQ / 汽水 / 酷我 / 网易"),
        ("/bk网易云 <关键词>", "网易云搜索（别名 /bk搜歌）"),
        ("/bk点歌 <序号>", "选择最近一次网易云搜索结果"),
    )),
    ("活动", ("活动", "act"), (
        ("/bk领奖 /bk领奖码", "领取已配置的活动奖励（需先完成对应任务）"),
        ("/bk开放Key", "校验开放 API Key（管理员）"),
        ("/bk活动", "查看 / 重载活动配置（管理员）"),
    )),
    ("管理", ("管理", "admin"), (
        ("/bk状态", "当前群有效配置与任务状态（管理员）"),
        ("/bk诊断", "检查接口、依赖与安全防护（管理员）"),
        ("/bk适配器", "适配器识别结果与输出档位"),
        ("/bk卡片测试 [封面URL]", "官方机器人卡片样张，前缀「图集/实况」验证多图（管理员）"),
        ("/bk清理缓存", "清理插件临时缓存文件"),
        ("/bk版本", "当前版本与更新仓库"),
        ("/bk检查更新", "检查 GitHub 新版本（管理员）"),
        ("/bk更新插件", "从官方 GitHub 仓库安全更新（管理员）"),
    )),
)


def _render_help_menu(arg: str = "") -> str:
    """按分组渲染 /bk帮助 菜单；arg 为分类名（解析/音乐/活动/管理，含英文别名）。"""
    key = str(arg or "").strip().lower()
    lines: List[str] = ["【BKtools 命令菜单】"]
    selected: Optional[str] = None
    if key:
        for name, aliases, _ in _BK_HELP_GROUPS:
            if key == name.lower() or key in aliases:
                selected = name
                break
        if selected is None:
            lines.append("分类不存在，可用分类：解析 / 音乐 / 活动 / 管理")
            return "\n".join(lines)
    for name, _, items in _BK_HELP_GROUPS:
        if selected and name != selected:
            continue
        lines.append("")
        lines.append(f"▌{name}")
        width = max(len(cmd) for cmd, _ in items)
        for cmd, desc in items:
            lines.append(f" {cmd.ljust(width)}  {desc}")
    if not selected:
        lines.append("")
        lines.append("发送 /bk帮助 <分类> 可只看一类；如 /bk帮助 音乐")
    return "\n".join(lines)


@register(
    "astrbot_plugin_bktools",
    "jiuhunwl",
    "BugPk 工具：支持群级配置的短视频解析、网易云搜歌与多平台音乐解析",
    PLUGIN_VERSION
)
class BKToolsPlugin(Star):
    def __init__(self, context: Context, config: Optional[Dict[str, Any]] = None):
        super().__init__(context)
        self.config: Dict[str, Any] = (
            _plain_config_value(config) if isinstance(config, Mapping) else {}
        )
        self._netease_pick_cache: Dict[str, Dict[str, Any]] = {}
        self._dedup_cache: Dict[str, float] = {}
        self._alist_uploaders: Dict[str, AlistUploader] = {}
        # 跨进程去重存储：默认放在系统临时目录（同机所有 AstrBot 实例都能看到，
        # 即使各自装在不同的 data/plugins/ 目录），挡住「A 解析完、B 再解析一遍」
        # 的互踩循环。可用 trigger.dedup_store_path 改到共享盘做跨机去重。
        _init_tr = _cfg(self.config, "trigger", default={}) or {}
        _store_path = str(_init_tr.get("dedup_store_path", "") or "").strip()
        if not _store_path:
            _store_path = os.path.join(tempfile.gettempdir(), "bktools_link_dedup.json")
        self._shared_dedup = _SharedLinkDedup(_store_path)
        self._dedup_skip_stat: Dict[str, int] = {"dedup": 0, "loop": 0, "bot": 0, "fp": 0}
        self._runtime_config_var: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
            "bktools_runtime_config", default=None
        )
        self._runtime_scope_var: ContextVar[str] = ContextVar(
            "bktools_runtime_scope", default="global"
        )
        self._runtime_features_var: ContextVar[Optional[Dict[str, bool]]] = ContextVar(
            "bktools_runtime_features", default=None
        )
        self._active_parse_tasks: Dict[str, set[asyncio.Task]] = {}
        self._scope_semaphores: Dict[Tuple[str, int], asyncio.Semaphore] = {}
        self._last_cache_prune: float = 0.0
        self._started_at: float = time.time()
        self._runtime_manager = RuntimeManager()
        self._http_client = SafeHttpClient(
            self._runtime_manager, _public_url_trace_config
        )
        self._update_lock = asyncio.Lock()
        # 停止代次按群/私聊会话隔离，避免 A 群的停止命令中断 B 群任务。
        self._parse_cancel_generation: Dict[str, int] = {}
        self._parsing_lock: Dict[str, bool] = {}  # 解析锁，防止同一链接重复解析
        # 活动发放（v1.7.0）：编排器惰性构建，配置变更后按指纹重建
        self._campaign_mgr: Optional[CampaignManager] = None
        self._campaign_fingerprint_saved: Optional[Tuple[Any, ...]] = None
        self._campaign_lock = asyncio.Lock()
        # 当次领取内有效的聊天联系方式（只用于问卷请求体，不落日志/状态文件）
        self._claim_contact: Dict[str, Dict[str, str]] = {}
        logger.info(
            "BKtools v%s 已加载，运行文件：%s",
            PLUGIN_VERSION,
            os.path.abspath(__file__),
        )

    def _runtime_config(self) -> Dict[str, Any]:
        return self._runtime_config_var.get() or self.config

    def _runtime_scope(self) -> str:
        return self._runtime_scope_var.get()

    @staticmethod
    def _event_platform(event: AstrMessageEvent) -> str:
        try:
            return str(event.get_platform_name() or "unknown").strip().lower()
        except Exception:
            return "unknown"

    @staticmethod
    def _event_group_id(event: AstrMessageEvent) -> str:
        try:
            getter = getattr(event, "get_group_id", None)
            if callable(getter):
                value = getter()
                if value:
                    return str(value).strip()
        except Exception:
            pass
        for attr in ("group_id", "room_id", "channel_id"):
            value = getattr(event, attr, None)
            if value:
                return str(value).strip()
        message_obj = getattr(event, "message_obj", None)
        value = getattr(message_obj, "group_id", None) if message_obj else None
        return str(value).strip() if value else ""

    @staticmethod
    def _event_sender_id(event: AstrMessageEvent) -> str:
        try:
            getter = getattr(event, "get_sender_id", None)
            if callable(getter):
                value = getter()
                if value:
                    return str(value).strip()
        except Exception:
            pass
        for attr in ("user_id", "sender_id"):
            value = getattr(event, attr, None)
            if value:
                return str(value).strip()
        return "unknown"

    @staticmethod
    def _event_nickname(event: AstrMessageEvent) -> str:
        """尽力取发送者昵称（活动问卷 contact_source=chat_member 用）；取不到返回空。"""
        for attr in ("sender_nickname", "nickname", "group_nickname", "sender_nick"):
            value = getattr(event, attr, None)
            if isinstance(value, str) and value.strip():
                return value.strip()
        try:
            message_obj = getattr(event, "message_obj", None)
            if message_obj is not None:
                for attr in ("sender_nickname", "nickname", "group_nickname"):
                    value = getattr(message_obj, attr, None)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        except Exception:
            pass
        return ""

    def _scope_for_event(self, event: AstrMessageEvent) -> str:
        platform = self._event_platform(event)
        group_id = self._event_group_id(event)
        if group_id:
            return f"{platform}:group:{group_id}"
        return f"{platform}:private:{self._event_sender_id(event)}"

    def _find_group_override(
        self, group_id: str, platform: str, overrides: Any
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(overrides, list):
            return None
        wildcard: Optional[Dict[str, Any]] = None
        for item in overrides:
            if not isinstance(item, dict):
                continue
            if str(item.get("group_id") or "").strip() != group_id:
                continue
            configured_platform = str(item.get("platform") or "").strip().lower()
            if configured_platform == platform:
                return item
            if not configured_platform and wildcard is None:
                wildcard = item
        return wildcard

    def _resolve_event_policy(self, event: AstrMessageEvent) -> Dict[str, Any]:
        group_cfg = _cfg(self.config, "group_control", default={}) or {}
        platform = self._event_platform(event)
        group_id = self._event_group_id(event)
        scope = self._scope_for_event(event)
        features = {
            "short_video": True,
            "douyin_profile": True,
            "netease": True,
            "music": True,
        }

        if not group_id:
            return {
                "enabled": bool(group_cfg.get("private_chat_enabled", True)),
                "config": _plain_config_value(self.config),
                "features": features,
                "scope": scope,
            }

        override = self._find_group_override(
            group_id, platform, group_cfg.get("group_overrides", [])
        )
        mode = str(group_cfg.get("mode") or "all").strip().lower()
        if mode == "selected":
            enabled = bool(override and override.get("enabled", True))
        else:
            enabled = bool(override.get("enabled", True)) if override else True

        effective = _plain_config_value(self.config)
        if override:
            feature_cfg = override.get("features", {}) or {}
            if isinstance(feature_cfg, dict):
                for key in features:
                    if key in feature_cfg:
                        features[key] = bool(feature_cfg.get(key))

            raw_override = override.get("override_json", "{}")
            parsed_override: Dict[str, Any] = {}
            if isinstance(raw_override, dict):
                parsed_override = raw_override
            elif isinstance(raw_override, str) and raw_override.strip():
                try:
                    loaded = json.loads(raw_override)
                    if isinstance(loaded, dict):
                        parsed_override = loaded
                    else:
                        logger.warning("群 %s 的高级覆盖必须是 JSON 对象", group_id)
                except json.JSONDecodeError as ex:
                    logger.warning("群 %s 的高级覆盖 JSON 无效: %s", group_id, ex)
            # 群覆盖不能反向修改群控制规则本身。
            parsed_override = dict(parsed_override)
            for protected_section in ("group_control", "security", "runtime_limits", "updates"):
                parsed_override.pop(protected_section, None)
            if parsed_override:
                effective = _deep_merge_dict(effective, parsed_override)

            behavior = override.get("behavior", {}) or {}
            if isinstance(behavior, dict):
                mappings = {
                    "auto_short_video": ("trigger", "auto_short_video"),
                    "auto_douyin_profile": ("trigger", "auto_douyin_profile"),
                    "auto_music_link": ("trigger", "auto_music_link"),
                    "pack_forward": ("message", "pack_forward"),
                    "opening_enable": ("message", "opening_enable"),
                    "send_voice_message": ("message", "send_voice_message"),
                    "force_link_enabled": ("video_threshold", "force_link_enabled"),
                    "direct_json_enabled": ("batch_output", "direct_json_enabled"),
                }
                for key, path in mappings.items():
                    _apply_tri_state(effective, path, behavior.get(key))

        return {
            "enabled": enabled,
            "config": effective,
            "features": features,
            "scope": scope,
        }

    @contextmanager
    def _event_runtime(self, event: AstrMessageEvent):
        policy = self._resolve_event_policy(event)
        if not policy.get("enabled"):
            yield None
            return
        config_token = self._runtime_config_var.set(policy["config"])
        scope_token = self._runtime_scope_var.set(str(policy["scope"]))
        feature_token = self._runtime_features_var.set(policy["features"])
        try:
            yield policy
        finally:
            self._runtime_features_var.reset(feature_token)
            self._runtime_scope_var.reset(scope_token)
            self._runtime_config_var.reset(config_token)

    def _feature_enabled(self, feature: str) -> bool:
        features = self._runtime_features_var.get() or {}
        return bool(features.get(feature, True))

    def _security_cfg(self) -> Dict[str, Any]:
        return _cfg(self._runtime_config(), "security", default={}) or {}

    @staticmethod
    def _normalize_admin_ids(raw: Any) -> set:
        """归一化授权用户 ID：兼容 list 与逗号/空格/分号分隔的字符串。"""
        items: List[str] = []
        if isinstance(raw, str):
            items = re.split(r"[\s,，;；]+", raw)
        elif isinstance(raw, (list, tuple, set)):
            for entry in raw:
                if isinstance(entry, str):
                    items.extend(re.split(r"[\s,，;；]+", entry))
                elif entry is not None:
                    items.append(str(entry))
        return {str(x).strip() for x in items if str(x).strip()}

    async def _is_management_allowed(self, event: AstrMessageEvent) -> bool:
        cfg = self._security_cfg()
        mode = str(cfg.get("management_permission") or "admin_only").lower()
        if mode == "everyone":
            return True
        sender_id = self._event_sender_id(event)
        configured_admins = self._normalize_admin_ids(cfg.get("admin_user_ids"))
        if sender_id in configured_admins:
            return True
        # AstrBot 全局管理员：命中 admins_id 时框架会把 event.role 置为 admin。
        # QQ 官方机器人等平台取不到真实 QQ 号（只有 openid），这条兜底可免去手工填 ID。
        if mode != "allowlist_only":
            try:
                if event.is_admin():
                    return True
            except Exception:
                pass
        if mode == "allowlist_only":
            return False
        if not self._event_group_id(event) or not bool(cfg.get("allow_group_admins", True)):
            return False
        try:
            group = await event.get_group()
        except Exception as ex:
            logger.warning("获取群管理员信息失败: %s", ex)
            return False
        if not group:
            return False
        owner = str(getattr(group, "group_owner", "") or "")
        admins = {str(x) for x in (getattr(group, "group_admins", None) or [])}
        return sender_id == owner or sender_id in admins

    def _scope_concurrency_limit(self) -> int:
        cfg = self._security_cfg()
        try:
            return max(1, min(int(cfg.get("max_concurrent_tasks_per_scope", 2)), 10))
        except (TypeError, ValueError):
            return 2

    @asynccontextmanager
    async def _track_parse_task(self):
        scope = self._runtime_scope()
        task = asyncio.current_task()
        if task is None:
            yield
            return
        tasks = self._active_parse_tasks.setdefault(scope, set())
        tasks.add(task)
        self._runtime_manager.register_task(scope)
        limit = self._scope_concurrency_limit()
        semaphore = self._scope_semaphores.setdefault(
            (scope, limit), asyncio.Semaphore(limit)
        )
        try:
            async with semaphore:
                yield
        finally:
            record = self._runtime_manager.tasks.get(task)
            if record and record.state not in {TaskState.CANCELLED, TaskState.FAILED}:
                self._runtime_manager.finish_task(task, TaskState.COMPLETED)
            tasks.discard(task)
            if not tasks:
                self._active_parse_tasks.pop(scope, None)
            self._runtime_manager.remove_task(task)

    def _cancel_scope_tasks(self) -> int:
        current = asyncio.current_task()
        tasks = list(self._active_parse_tasks.get(self._runtime_scope(), set()))
        count = 0
        for task in tasks:
            if task is current or task.done():
                continue
            task.cancel()
            count += 1
        return count

    def _prune_runtime_caches(self, *, force: bool = False) -> None:
        now = time.time()
        cfg = self._security_cfg()
        try:
            interval = max(10, int(cfg.get("cache_prune_interval_sec", 60)))
        except (TypeError, ValueError):
            interval = 60
        if not force and now - self._last_cache_prune < interval:
            return
        self._last_cache_prune = now
        try:
            ttl = max(30, int(cfg.get("runtime_cache_ttl_sec", 600)))
        except (TypeError, ValueError):
            ttl = 600
        self._dedup_cache = {
            key: ts for key, ts in self._dedup_cache.items() if now - ts <= ttl
        }
        self._netease_pick_cache = {
            key: value
            for key, value in self._netease_pick_cache.items()
            if now - float(value.get("ts", 0)) <= ttl
        }
        for key in [key for key, locked in self._parsing_lock.items() if not locked]:
            self._parsing_lock.pop(key, None)
        limits = self._runtime_limits_cfg()
        try:
            max_entries = max(32, min(int(limits.get("runtime_cache_max_entries", 1000)), 10000))
        except (TypeError, ValueError):
            max_entries = 1000
        if len(self._dedup_cache) > max_entries:
            newest = sorted(self._dedup_cache.items(), key=lambda item: item[1], reverse=True)
            self._dedup_cache = dict(newest[:max_entries])
        if len(self._netease_pick_cache) > max_entries:
            newest = sorted(
                self._netease_pick_cache.items(),
                key=lambda item: float(item[1].get("ts", 0)),
                reverse=True,
            )
            self._netease_pick_cache = dict(newest[:max_entries])
        self._runtime_manager.prune(ttl, max_entries)
        if len(self._alist_uploaders) > 16:
            self._alist_uploaders.clear()

    async def _send_disabled_notice(self, event: AstrMessageEvent) -> None:
        group_cfg = _cfg(self.config, "group_control", default={}) or {}
        text = str(
            group_cfg.get("disabled_message")
            or "当前群未启用 BKtools，请联系管理员调整插件群聊设置。"
        ).strip()
        if text:
            await event.send(event.plain_result(text))

    async def _send_feature_disabled_notice(
        self, event: AstrMessageEvent, feature: str
    ) -> None:
        names = {
            "short_video": "短视频解析",
            "douyin_profile": "抖音主页解析",
            "netease": "网易云搜歌",
            "music": "音乐链接解析",
        }
        display_name = names.get(feature, feature)
        await event.send(
            event.plain_result(f"当前群已关闭{display_name}功能。")
        )

    def _get_alist(self) -> Optional[AlistUploader]:
        config = self._runtime_config()
        alist_cfg = _cfg(config, "alist", default={}) or {}
        if not bool(alist_cfg.get("enable", False)):
            return None
        cache_key = json.dumps(alist_cfg, ensure_ascii=False, sort_keys=True, default=str)
        uploader = self._alist_uploaders.get(cache_key)
        if uploader is None:
            uploader = AlistUploader(config)
            self._alist_uploaders[cache_key] = uploader
        return uploader if uploader.is_enabled else None

    def _configured_bot_ids(self) -> set:
        """读取 trigger.bot_sender_ids（人工登记的机器人账号，逗号/空格分隔）。"""
        tr = _cfg(self._runtime_config(), "trigger", default={}) or {}
        raw = str(tr.get("bot_sender_ids", "") or "")
        if not raw.strip():
            return set()
        ids = set()
        for part in re.split(r"[\s,，;；|]+", raw):
            part = part.strip()
            if part:
                ids.add(part)
        return ids

    def _framework_bot_ids(self) -> set:
        """收集本进程内所有平台实例的机器人账号 ID。

        同一 AstrBot 实例挂两个账号时，A 发出的消息事件由 B 的适配器接收，
        ``event.get_self_id()`` 只返回 B，sender 却是 A —— 必须把 A 的账号也
        算进「机器人」集合，否则 A 的解析结果会被 B 再解析一遍。
        """
        ids: set = set()
        try:
            manager = getattr(self.context, "platform_manager", None)
            getter = getattr(manager, "get_insts", None) if manager else None
            insts = list(getter()) if callable(getter) else []
        except Exception:
            insts = []
        for inst in insts:
            for attr in ("client_self_id", "self_id", "bot_id", "uin", "account_id"):
                try:
                    value = getattr(inst, attr, None)
                except Exception:
                    continue
                if isinstance(value, (str, int)) and str(value).strip():
                    ids.add(str(value).strip())
        return ids

    def _is_bot_sender(self, event: AstrMessageEvent) -> bool:
        """判断消息是否由机器人账号（自己或同群另一个机器人）发出。"""
        tr = _cfg(self._runtime_config(), "trigger", default={}) or {}
        if not tr.get("ignore_bot_senders", True):
            return False
        sender = self._event_sender_id(event)
        if not sender or sender in ("unknown", "0"):
            return False
        ids = self._configured_bot_ids()
        try:
            self_id = str(event.get_self_id() or "").strip()
        except Exception:
            self_id = ""
        if self_id:
            ids.add(self_id)
        ids |= self._framework_bot_ids()
        ids.discard("")
        return sender in ids

    def _dedup_settings(self) -> Dict[str, Any]:
        """把 trigger 里的去重参数一次读全，非法值全部退回默认。"""
        tr = _cfg(self._runtime_config(), "trigger", default={}) or {}

        def _int(key: str, default: int, low: int, high: int) -> int:
            try:
                return max(low, min(int(tr.get(key, default) or default), high))
            except (TypeError, ValueError):
                return default

        window = _int("dedup_window_sec", 30, 1, 3600)
        shared_window = max(window, _int("dedup_shared_window_sec", 90, 1, 86400))
        guard_max = _int("dedup_loop_guard_max", 3, 0, 50)
        guard_window = max(
            shared_window, _int("dedup_loop_guard_window_sec", 600, 1, 86400)
        )
        return {
            "enable": bool(tr.get("dedup_enable", True)),
            "window": window,
            "shared_window": shared_window,
            "shared_store": bool(tr.get("dedup_shared_store", True)),
            "guard_max": guard_max,
            "guard_window": guard_window,
        }

    def _check_dedup(
        self, url: str, resolved: str = "", *, mark: bool = True
    ) -> bool:
        """检查链接是否在去重窗口期内返回 True 表示需要跳过（已解析过）。

        三层叠加：进程内缓存（快路径）→ 共享文件存储（跨实例）→ 回环熔断。
        键同时覆盖「规范化链接」与「平台作品 ID」，所以短链展开前后、
        带不带分享追踪参数的链接都能落到同一个键上。

        mark=False 只查询不登记：自动解析要在短链展开前先判断是否重复，
        避免提前把链接写进去重缓存、导致后面真正的解析被自己挡掉。
        """
        settings = self._dedup_settings()
        if not settings["enable"]:
            return False
        self._prune_runtime_caches()
        now = time.time()
        scope = self._runtime_scope()

        keys: List[str] = []
        for candidate in (url, resolved):
            for key in _link_keys(candidate):
                if key not in keys:
                    keys.append(key)
        if not keys:
            return False

        # 1) 进程内快路径
        for key in keys:
            cache_key = f"{scope}:{key}"
            last_time = self._dedup_cache.get(cache_key)
            if last_time and (now - last_time) < settings["window"]:
                self._dedup_skip_stat["dedup"] += 1
                logger.info("链接去重命中（进程内，scope=%s）: %s", scope, url)
                return True

        # 2) 共享存储：同机另一个实例写进去的记录在这里被看到
        if settings["shared_store"]:
            try:
                skip, reason = self._shared_dedup.check(
                    [f"{scope}:{key}" for key in keys],
                    window=settings["shared_window"],
                    guard_max=settings["guard_max"],
                    guard_window=settings["guard_window"],
                    now=now,
                    mark=mark,
                )
            except Exception as ex:
                logger.debug("共享去重存储异常（放行本次解析）: %s", ex)
                skip, reason = False, ""
            if skip:
                counter = "loop" if reason.startswith("回环") else "dedup"
                self._dedup_skip_stat[counter] += 1
                logger.warning("链接去重跳过解析（%s，scope=%s）: %s", reason, scope, url)
                return True

        if mark:
            for key in keys:
                self._dedup_cache[f"{scope}:{key}"] = now
        return False

    def _debug_cfg(self) -> Tuple[bool, int]:
        d = _cfg(self._runtime_config(), "debug", default={}) or {}
        return bool(d.get("enable", False)), int(d.get("max_chars", 800) or 800)

    def _new_parse_token(self) -> Tuple[str, int]:
        scope = self._runtime_scope()
        return scope, self._parse_cancel_generation.get(scope, 0)

    def _is_parse_cancelled(self, token: Tuple[str, int]) -> bool:
        scope, generation = token
        return generation != self._parse_cancel_generation.get(scope, 0)

    def _cancel_active_parses(self) -> None:
        scope = self._runtime_scope()
        self._parse_cancel_generation[scope] = (
            self._parse_cancel_generation.get(scope, 0) + 1
        )

    def _runtime_limits_cfg(self) -> Dict[str, Any]:
        return _cfg(self._runtime_config(), "runtime_limits", default={}) or {}

    def _http_reliability_cfg(self) -> Dict[str, Any]:
        return _cfg(self._runtime_config(), "http_reliability", default={}) or {}

    def _open_api_http_kwargs(self) -> Dict[str, Any]:
        """把 http / http_reliability 配置映射成 OpenApiClient 的入参名。

        两个分组的键名与客户端入参名并不一致（退避单位是毫秒、熔断阈值叫法不同），
        直接 **splat 会因未知关键字抛 TypeError 并导致整个活动模块静默不可用，
        所以这里显式逐个映射、只输出客户端真正接受的键。
        """
        http_cfg = _cfg(self._runtime_config(), "http", default={}) or {}
        reliability = self._http_reliability_cfg()

        timeout_sec = int(http_cfg.get("timeout_sec", 45) or 45)
        user_agent = str(http_cfg.get("user_agent") or "").strip()[:512]

        retry_count = int(reliability.get("retry_count", 2) or 0)
        retry_backoff_ms = int(reliability.get("retry_backoff_ms", 500) or 0)
        circuit_threshold = int(reliability.get("circuit_failure_threshold", 5) or 1)
        circuit_recovery_sec = int(reliability.get("circuit_recovery_sec", 60) or 60)

        kwargs: Dict[str, Any] = {
            "timeout_sec": max(1, min(timeout_sec, 600)),
            "retry_count": max(0, min(retry_count, 10)),
            "retry_backoff_sec": max(0.0, retry_backoff_ms / 1000.0),
            "circuit_threshold": max(1, min(circuit_threshold, 100)),
            "circuit_recovery_sec": max(1, min(circuit_recovery_sec, 3600)),
        }
        # 用户未配置 UA 时交给客户端默认值，避免空串覆盖
        if user_agent:
            kwargs["user_agent"] = user_agent
        return kwargs

    def _send_key(self, label: str, payload: Dict[str, Any]) -> str:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return f"{self._runtime_scope()}:{label}:{digest}"

    def _send_reliability_cfg(self) -> Dict[str, Any]:
        return _cfg(self._runtime_config(), "send_reliability", default={}) or {}

    @staticmethod
    def _classify_send_error(ex: BaseException) -> str:
        """把 event.send 抛出的异常分类为发送策略依据。

        返回:
          - "timeout":   平台响应超时（如 aiocqhttp 的 "WebSocket API call
            timeout"）。请求可能已送达并在处理中，也可能已丢失 —— 状态不确定，
            重发相同内容可能造成重复消息。
          - "retryable": 连接层失败（适配器未连接/断连、HTTP 网络错误等），
            消息确定未送达，重试安全且有恢复可能。
          - "rejected":  平台明确拒绝或本地错误（ActionFailed、构造错误等），
            消息未送达但重试通常无意义。
        """
        if isinstance(ex, asyncio.TimeoutError):
            return "timeout"
        message = str(ex or "").lower()
        if "timeout" in message or "timed out" in message:
            return "timeout"
        name = type(ex).__name__.lower()
        if (
            "networkerror" in name
            or "apinotavailable" in name
            or "connection" in name
            or "connection" in message
            or "websocket" in message
        ):
            return "retryable"
        return "rejected"

    async def _dispatch_send(
        self,
        event: AstrMessageEvent,
        result: Any,
        label: str,
        *,
        retry_same_payload: bool,
    ) -> str:
        """调用 event.send 并返回发送结果分类。

        - "ok":      平台已确认发送成功
        - "timeout": 平台响应超时，状态不确定；不重发相同内容（防重复）
        - "failed":  发送失败（确定性失败按配置重试后仍失败，或不可重试）
        """
        policy = self._send_reliability_cfg()
        try:
            retry_max = max(0, min(int(policy.get("retry_max", 2) or 0), 5))
        except (TypeError, ValueError):
            retry_max = 2
        try:
            backoff = max(
                0.0, min(float(policy.get("retry_backoff_ms", 800) or 0) / 1000, 10.0)
            )
        except (TypeError, ValueError):
            backoff = 0.8
        attempt = 0
        while True:
            attempt += 1
            try:
                await event.send(result)
                logger.info("%s发送成功（第 %d 次尝试）", label, attempt)
                return "ok"
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                kind = self._classify_send_error(ex)
                if kind == "timeout":
                    logger.warning(
                        "%s发送超时（第 %d 次尝试），平台在适配器时限内未返回结果，"
                        "消息是否已送达状态不确定；为避免重复，不重发相同内容。"
                        "原始错误: %s",
                        label, attempt, ex,
                    )
                    return "timeout"
                if kind == "retryable" and retry_same_payload and attempt <= retry_max:
                    logger.warning(
                        "%s发送失败（连接类错误，第 %d/%d 次尝试，%s后重试）: %s",
                        label, attempt, retry_max + 1,
                        f"{backoff * 1000:.0f}ms" if backoff > 0 else "立即", ex,
                    )
                    if backoff > 0:
                        await asyncio.sleep(backoff)
                    continue
                logger.warning(
                    "%s发送失败（第 %d 次尝试后放弃，消息未送达平台）: %s",
                    label, attempt, ex,
                )
                return "failed"

    async def _send_json_result(
        self,
        event: AstrMessageEvent,
        payload: Dict[str, Any],
        parse_token: Tuple[str, int],
        reason: str,
        header_text: Optional[str] = None,
        link_url: Optional[str] = None,
    ) -> bool:
        """把接口响应作为消息发送。

        - 未提供 header_text：短 JSON 走单条纯文本，长 JSON 走一条合并转发分片。
        - 提供 header_text（批量超阈值）：固定走「可读摘要卡片 + 完整响应」的
          打包消息，保证既能看到关键信息，又保留完整接口响应。
        - 微信协议端不支持 Nodes，统一降级为逐条普通消息。
        """
        if self._is_parse_cancelled(parse_token):
            logger.info("%s前收到停止解析指令，取消发送 JSON", reason)
            return False
        header = (header_text or "").strip()
        # 完整响应可能夹带凭据字段，发到聊天前先遮蔽
        json_text = json.dumps(
            _redact_sensitive(payload),
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        encoded = json_text.encode("utf-8")
        limits = self._runtime_limits_cfg()
        text_limit = max(256, int(limits.get("json_text_max_chars", 3500) or 3500))
        configured_json_limit = limits.get(
            "json_output_max_bytes",
            limits.get("json_file_max_bytes", 2 * 1024 * 1024),
        )
        json_limit = max(text_limit, int(configured_json_limit or 0))
        try:
            caps = self._adapter_caps(event)
            if not caps["forward"]:
                # 平台不支持 Nodes 合并转发（微信系 / QQ 官方机器人等），
                # 统一改为分条普通文本发送，分片长度按适配器能力取值。
                # 官方机器人启用 Markdown 时：摘要卡片按 Markdown 排版发送
                # （加粗字段标签），JSON 原文分片强制纯文本避免被渲染破坏。
                if len(encoded) > json_limit:
                    raise ValueError("解析 JSON 超过配置的输出大小限制")
                md_on = self._official_markdown_enabled(event)
                header_md = _markdownize_card_text(header) if header and md_on else ""
                pieces: List[str] = [header_md] if header_md else (
                    [header] if header else []
                )
                if len(json_text) <= text_limit:
                    pieces.append(json_text)
                else:
                    chunk_size = max(256, min(text_limit, caps["text_chunk_chars"]))
                    pieces.extend(
                        json_text[index : index + chunk_size]
                        for index in range(0, len(json_text), chunk_size)
                    )
                button_rows: List[Any] = []
                if header_md:
                    if self._official_buttons_enabled(event):
                        button_rows = self._official_button_rows(header_md, link_url or "")
                sent_any = False
                for index, piece in enumerate(pieces):
                    if self._is_parse_cancelled(parse_token):
                        logger.info("%s分片发送过程中收到停止指令", reason)
                        break
                    is_header = bool(header_md) and index == 0
                    if is_header:
                        outcome = await self._send_official_card(
                            event, piece, button_rows, f"{reason}摘要",
                            parse_token=parse_token,
                        )
                    else:
                        outcome = await self._dispatch_send(
                            event,
                            self._text_result(event, piece, markdown=False),
                            f"{reason}（普通消息分片）",
                            retry_same_payload=True,
                        )
                    if outcome == "ok":
                        sent_any = True
                if not sent_any:
                    logger.warning("%s，平台分片均未发送成功（%s）", reason, caps["name"])
                return sent_any
            if len(json_text) <= text_limit and not header:
                result = event.plain_result(json_text)
            else:
                if len(encoded) > json_limit:
                    raise ValueError("解析 JSON 超过配置的输出大小限制")
                max_nodes = max(
                    1,
                    min(_to_int(limits.get("json_forward_max_nodes"), 100), 200),
                )
                if header:
                    max_nodes = max(1, max_nodes - 1)  # 预留摘要卡片节点
                # 以一条合并转发承载完整内容，避免本地 /tmp 文件在
                # AstrBot 与 OneBot/NapCat 分离部署时无法跨容器读取。
                chunk_size = max(text_limit, (len(json_text) + max_nodes - 1) // max_nodes)
                chunks = [
                    json_text[index : index + chunk_size]
                    for index in range(0, len(json_text), chunk_size)
                ]
                name, uid = self._bot_identity(event)
                nodes: List[Node] = []
                if header:
                    nodes.append(Node(name=name, uin=uid, content=[Plain(header)]))
                nodes.extend(
                    Node(name=name, uin=uid, content=[Plain(chunk)])
                    for chunk in chunks
                )
                result = event.chain_result([Nodes(nodes)])
        except Exception as ex:
            logger.error("%s，构造解析 JSON 消息失败: %s", reason, ex)
            try:
                await event.send(event.plain_result("解析结果发送失败，请稍后重试或联系管理员查看诊断信息。"))
            except Exception:
                logger.error("发送 JSON 失败提示也失败: %s", reason)
            return False

        self._runtime_manager.set_state(TaskState.SENDING)
        outcome = await self._dispatch_send(
            event, result, f"{reason}（JSON）", retry_same_payload=True
        )
        if outcome == "ok":
            return True
        # 超时/失败后不再重发相同 JSON（防重复），由上层决定是否释放去重标记。
        logger.warning("%s，JSON 发送未确认成功（%s），不再重发", reason, outcome)
        return False

    async def _upload_file_via_onebot(
        self,
        event: AstrMessageEvent,
        fpath: str,
        fname: str,
        blob: bytes,
        label: str,
        transport: str = "auto",
        max_mb_override: Optional[int] = None,
    ) -> bool:
        """跨容器发送文件：走 OneBot 标准 upload_group_file / upload_private_file。

        AstrBot 与协议端（NapCat / Lagrange）**不同容器**时，AstrBot 写出的
        `/tmp/...` 在协议端不可见：`File(file=/tmp/x.json)` 会被适配器转成
        `file:///tmp/x.json`，上传必然失败，最终静默降级成「打包消息」——
        这就是「选了 file 却仍收到合并转发」的真正原因。

        这里直接用 OneBot 的 `base64://` 把文件内容送进 action，不依赖共享
        文件系统；同容器/挂载共享卷场景可用 transport=path 走本地路径省流量。

        transport:
        - auto：base64 优先，超过 file_base64_max_mb 时回退本地路径
        - base64：强制 base64（超限直接失败，避免误判为已发送）
        - path：强制本地路径（AstrBot 与协议端同容器/共享卷）
        """
        bot = getattr(event, "bot", None)
        call_action = getattr(bot, "call_action", None)
        if not callable(call_action):
            return False
        try:
            group_id = str(event.get_group_id() or "").strip()
            user_id = str(event.get_sender_id() or "").strip()
        except Exception:
            return False
        is_group = bool(group_id)
        target_raw = group_id or user_id
        if not target_raw.isdigit():
            return False

        limits = self._runtime_limits_cfg()
        payload_file = ""
        if transport != "path":
            default_max_mb = _to_int(limits.get("file_base64_max_mb"), 8)
            max_mb = max(1, int(max_mb_override if max_mb_override is not None else default_max_mb))
            max_bytes = max_mb * 1024 * 1024
            if len(blob) <= max_bytes:
                payload_file = "base64://" + base64.b64encode(blob).decode("ascii")
            elif transport == "base64":
                logger.warning(
                    "%s，文件 %d 字节超过 base64 传输上限 %d 字节；"
                    "请调大 runtime_limits.file_base64_max_mb 或改用共享卷",
                    label, len(blob), max_bytes,
                )
                return False
            else:
                logger.info(
                    "%s，文件 %d 字节超过 base64 上限 %d 字节，回退本地路径传输"
                    "（协议端与 AstrBot 不同容器时会失败，建议调大上限或挂载共享卷）",
                    label, len(blob), max_bytes,
                )
        if not payload_file:
            payload_file = fpath

        action = "upload_group_file" if is_group else "upload_private_file"
        params: Dict[str, Any] = {
            "file": payload_file,
            "name": fname,
            "group_id" if is_group else "user_id": int(target_raw),
        }
        try:
            await call_action(action, **params)
        except Exception as ex:
            logger.warning("%s，OneBot %s 上传失败: %s", label, action, ex)
            return False
        logger.info(
            "%s，已通过 OneBot %s 上传（%s，%d 字节）",
            label, action,
            "base64" if payload_file.startswith("base64://") else "本地路径",
            len(blob),
        )
        return True

    async def _send_batch_as_file(
        self,
        event: AstrMessageEvent,
        payload: Dict[str, Any],
        header: str,
        parse_token: Tuple[str, int],
        reason: str,
    ) -> bool:
        """把完整响应保存为 JSON 文件发送（默认批量输出方式）。

        NapCat 对过大的合并转发经常报 retcode 1200（send_forward_msg 失败），
        文件发送走 upload_file 接口，不经过转发消息通道，稳定性好得多。
        先发可读摘要卡片（普通文本），再发 JSON 文件。

        返回 False 表示文件方式未成功，调用方应降级为打包消息。
        """
        if self._is_parse_cancelled(parse_token):
            logger.info("%s前收到停止解析指令，取消发送 JSON 文件", reason)
            return False
        json_text = json.dumps(
            _redact_sensitive(payload),
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        encoded = json_text.encode("utf-8")
        limits = self._runtime_limits_cfg()
        json_limit = max(
            65536,
            int(
                limits.get(
                    "json_output_max_bytes",
                    limits.get("json_file_max_bytes", 2 * 1024 * 1024),
                )
                or 0,
            ),
        )
        if len(encoded) > json_limit:
            logger.warning(
                "%s，JSON 大小 %d 字节超过输出限制 %d 字节，改走打包消息",
                reason, len(encoded), json_limit,
            )
            return False

        if header:
            self._runtime_manager.set_state(TaskState.SENDING)
            outcome = await self._dispatch_send(
                event, event.plain_result(header), f"{reason}（摘要卡片）",
                retry_same_payload=True,
            )
            if outcome != "ok":
                # 摘要只是锦上添花：发不出去也要保证 JSON 文件送到，
                # 否则用户选了 file 却只看到打包消息
                logger.warning(
                    "%s，摘要卡片发送未确认成功（%s），继续尝试发送 JSON 文件",
                    reason, outcome,
                )
            if self._is_parse_cancelled(parse_token):
                logger.info("%s摘要发送后收到停止解析指令，取消发送 JSON 文件", reason)
                return False

        stamp = time.strftime("%Y%m%d_%H%M%S")
        fname = f"BKtools_解析响应_{stamp}_{os.getpid() % 10000}.json"
        fdir = os.path.join(tempfile.gettempdir(), "bktools_batch")
        try:
            os.makedirs(fdir, exist_ok=True)
            fpath = os.path.join(fdir, fname)
            with open(fpath, "wb") as fh:
                fh.write(encoded)
        except OSError as ex:
            logger.error("%s，写出 JSON 文件失败: %s", reason, ex)
            return False

        batch_cfg = _cfg(self._runtime_config(), "batch_output", default={}) or {}
        transport = str(batch_cfg.get("file_transport", "auto") or "auto").strip().lower()
        if transport not in ("auto", "base64", "path"):
            transport = "auto"
        file_label = f"{reason}（JSON 文件）"

        # 首选 OneBot 文件接口：base64 传输可跨容器，不依赖共享临时目录
        self._runtime_manager.set_state(TaskState.SENDING)
        if transport != "path" and await self._upload_file_via_onebot(
            event, fpath, fname, encoded, file_label, transport=transport
        ):
            # 内容已经通过 base64 送进协议端，本地临时文件没有留存价值
            try:
                os.remove(fpath)
            except OSError:
                pass
            return True

        self._runtime_manager.set_state(TaskState.SENDING)
        outcome = await self._dispatch_send(
            event,
            event.chain_result([File(name=fname, file=fpath)]),
            file_label,
            retry_same_payload=True,
        )
        if outcome == "ok":
            logger.info("%s，JSON 文件发送成功: %s", reason, fpath)
            return True
        if outcome == "timeout":
            # 文件已经推给协议端，超时只是没等到回执；此时再发打包消息会重复
            logger.warning(
                "%s，文件上传超时（协议端可能已收到），为避免重复不再改发打包消息: %s",
                reason, fpath,
            )
            return True
        logger.warning(
            "%s，JSON 文件发送未确认成功（%s），改走打包消息；"
            "若 AstrBot 与协议端分容器部署，请确认 batch_output.file_transport 未被设为 path",
            reason, outcome,
        )
        # 发送失败时清掉刚写出的临时文件，避免堆积
        try:
            os.remove(fpath)
        except OSError:
            pass
        return False

    async def _send_batch_gallery_card(
        self,
        event: AstrMessageEvent,
        payload: Dict[str, Any],
        data: Any,
        cfg_sv: Dict[str, Any],
        link: str,
        parse_token: Tuple[str, int],
        reason: str,
    ) -> bool:
        """批量图集/实况：官方机器人单卡片输出，不发送完整响应 JSON。

        版式与普通图集卡片一致（网格小图 + 链接/按钮），差别在于超出卡片容量
        的图片不再逐张补发、也不再补发续卡：一条作品只留一条消息，完整列表
        通过卡片里的「🔗 原始链接」回看。几百张图的作品不会再刷屏，也不会把
        整个接口响应打成分片文本。

        返回 False 表示卡片和纯文本兜底都没发出去，调用方应降级完整响应。
        """
        if self._is_parse_cancelled(parse_token):
            logger.info("%s前收到停止解析指令，取消发送批量卡片", reason)
            return False
        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        batch_cfg = _cfg(self._runtime_config(), "batch_output", default={}) or {}
        # 卡片内嵌图片数量：0 = 不限，全部交给字节预算决定（几百张的图集也按
        # 顺序塞到 4096 字节用尽为止，不再人为截到 9/12 张）。
        gallery_limit = _gallery_image_limit(msg_cfg, default=0)
        card_budget = _gallery_byte_budget(msg_cfg)
        grid_cols = _gallery_grid_cols(msg_cfg)
        grid_thumb = _gallery_grid_thumb(msg_cfg)
        lead_image = _gallery_lead_image(msg_cfg)
        tag_overhead = _gallery_tag_overhead(grid_cols)
        # 一条作品 = 一张卡片：默认不再补续页；关掉该开关才恢复「主卡 + 续页」
        single_card = _gallery_single_card(msg_cfg)
        av = _rel_data(data, cfg_sv.get("path_author_avatar") or "author.avatar", payload)
        avatar_url = str(av).strip() if av else ""
        if not bool(msg_cfg.get("official_avatar_in_card", True)):
            avatar_url = ""

        text = self._format_short_video_text(
            cfg_sv,
            data,
            payload,
            # 卡片是唯一消息，视频/实况直链必须写进正文，否则无可点播放入口
            include_video_line=True,
            include_live_line=True,
            show_extended=bool(msg_cfg.get("show_extended_metadata", True)),
            avatar_url=avatar_url,
        )
        if text == "（无文本信息）":
            text = f"标题：{reason}"
        if bool(msg_cfg.get("pack_append_original_link", True)):
            stripped = (link or "").strip()
            if stripped and stripped not in text:
                text = f"{text.rstrip()}\n原始链接：{stripped}"
        # 简介/标签可能上千字，先压缩再算图片预算，避免正文超限整条被拒
        text = _shrink_card_text(text)

        urls: List[str] = []

        def _add_media(raw: Any) -> None:
            u = str(raw or "").strip()
            if u.startswith(("http://", "https://")) and u not in urls:
                urls.append(u)

        _add_media(_rel_data(data, cfg_sv.get("path_cover") or "cover", payload))
        imgs = _rel_data(data, cfg_sv.get("path_images_list") or "images", payload)
        if isinstance(imgs, list):
            for item in imgs:
                _add_media(item)
        live_cover_urls = _live_photo_images(data, cfg_sv, payload)
        for item in live_cover_urls:
            _add_media(item)
        live_cover_count = len(live_cover_urls)
        # 实况「封面 ↔ 视频」配对：卡片里按对渲染，封面下方紧跟自己的播放链接
        pairs_all = _live_photo_pairs(data, cfg_sv, payload)
        pair_covers = {img for img, _ in pairs_all}

        # 正文可能为腾字节丢掉了直链行，按钮仍按完整文本生成，
        # 实况/视频的播放入口不会因为正文裁剪而消失。
        text_full = text
        # 正文里的「实况链接N：url」行由实况配对块 / 按钮接管，不再计入正文
        # 预算；否则多实况（最多 24 条长直链）会把预算吃光，图片和配对块都
        # 塞不进去。按钮仍用未裁剪的 text_full 生成。
        if pairs_all:
            text = _strip_live_link_lines(text)
        # 图片 URL 瘦身：抖音图集签名串里大半是统计参数，删掉能省 40% 字节，
        # 卡片正文（4096 上限）因此能多放六成图片。跳过去重的仍然是原 URL。
        slim_on = bool(msg_cfg.get("official_image_url_slim", True))
        slim_images = _slim_image_url_list(urls, slim_on)
        slim_map = dict(zip(urls, slim_images))
        slim_pairs = [
            (
                _slim_image_url(img) if slim_on else img,
                _slim_image_url(vid) if slim_on else vid,
            )
            for img, vid in pairs_all
        ]
        # 按作品原始顺序排版：图集图在前、实况对在后。
        # 预算先按「实况直链行照常渲染」保守算一轮；如果实况对真的进了主卡，
        # 那些行会被配对块接管、不再渲染，再收紧一轮把腾出的字节给图片。
        if grid_cols:
            # 网格版式：实况封面直接进网格（每张只算一个 URL 的字节），
            # 实况播放链接只留前几条独占几行预算，不再按「对」整块扣字节。
            gallery_pool = list(urls)
            pool = slim_images if gallery_limit <= 0 else slim_images[:gallery_limit]
            pairs_sel, live_link_bytes = _budget_live_links(
                slim_pairs, _gallery_live_link_limit(msg_cfg), card_budget
            )
            # 正文里的「实况链接N：url」行会被网格下方的播放入口接管，
            # 预算必须按「去掉这些行之后」的正文算，否则同一批 URL 被扣两次
            # 预算，能放的图片白白少了好几张
            base_full = (
                _byte_len(_strip_live_link_lines(text)) + 200 + live_link_bytes
            )
            base_stripped = base_full
            # 先取最终 URL（瘦身地址不可用会回退原图）与真实尺寸，再按最终
            # 长度裁预算 —— 顺序反了会按短 URL 算预算、却渲染长 URL，整卡超限
            reverse = {v: k for k, v in slim_map.items() if v != k} if slim_on else {}
            pool, pool_sizes = await self._prepare_gallery_images(pool, reverse)
            selected = _gallery_budget_urls(pool, base_full, card_budget, tag_overhead)
            gallery_sizes = pool_sizes[: len(selected)]
            if len(pairs_all) > len(pairs_sel):
                # 只放了前几条播放入口，剩下的实况去原始链接点
                text = (
                    f"{text.rstrip()}\n另 {len(pairs_all) - len(pairs_sel)} "
                    "组实况见原始链接"
                )
        else:
            gallery_pool = [u for u in urls if u not in pair_covers]
            pool = [
                slim_map.get(u, u)
                for u in (
                    gallery_pool if gallery_limit <= 0 else gallery_pool[:gallery_limit]
                )
            ]
            base_full = _byte_len(text) + 200
            base_stripped = _byte_len(_strip_live_link_lines(text)) + 200
            selected = _gallery_budget_urls(pool, base_full, card_budget, tag_overhead)
            img_bytes = sum(_byte_len(u) + tag_overhead for u in selected)
            pairs_sel = _budget_live_pairs(
                slim_pairs,
                base_full + img_bytes,
                card_budget,
                force_first=not selected,
            )
            if pairs_sel:
                selected = _gallery_budget_urls(
                    pool, base_stripped, card_budget, tag_overhead
                )
                img_bytes = sum(_byte_len(u) + tag_overhead for u in selected)
                pairs_sel = _budget_live_pairs(
                    slim_pairs,
                    base_stripped + img_bytes,
                    card_budget,
                    force_first=not selected,
                )
            if len(pairs_all) > len(pairs_sel):
                # 装不下的实况组由原始链接兜底（按钮里仍有全部实况入口）
                text = (
                    f"{text.rstrip()}\n另 {len(pairs_all) - len(pairs_sel)} "
                    "组实况见原始链接"
                )
        # 去重后的可内嵌图片数；摘要声明了「共 N 张」时以声明值为准，
        # 少放的部分必须显示出来（否则看起来像吞图）
        total_media = max(len(urls), _gallery_declared_count(text))
        inlined = selected + [img for img, _ in pairs_sel]
        shown_count = len(set(inlined))
        if total_media > shown_count > 0:
            note = f"（含实况封面 {live_cover_count} 张）" if live_cover_count else ""
            # 还会补发续卡时别写「其余见原始链接」——图其实在后面的消息里
            more_cards = (not single_card) and _gallery_continuation_pages(batch_cfg) > 0
            tail = "其余见后续续卡或原始链接" if more_cards else "其余见原始链接"
            text = _with_gallery_count_line(
                text,
                f"卡片内 {shown_count} 张 / 共 {total_media} 张{note}，{tail}",
            )

        if pairs_sel:
            pairs_sel = [
                (
                    next((k for k, v in reverse.items() if v == img), img),
                    vid,
                )
                for img, vid in pairs_sel
            ]
        pair_sizes = (
            await self._gallery_markdown_sizes([img for img, _ in pairs_sel])
            if pairs_sel and not grid_cols
            else []
        )
        rows = (
            self._official_button_rows(text_full, link or "")
            if self._official_buttons_enabled(event)
            else []
        )
        card_md = _render_player_card_md(
            text,
            cover_url="",
            buttons_enabled=bool(rows),
            gallery_images=selected,
            gallery_sizes=gallery_sizes,
            live_pairs=pairs_sel,
            live_pair_sizes=pair_sizes,
            grid_cols=grid_cols,
            grid_thumb_px=grid_thumb,
            lead_image=lead_image,
            compact_meta=bool(grid_cols),
            live_link_limit=len(pairs_sel),
        )

        self._runtime_manager.set_state(TaskState.SENDING)
        outcome = await self._send_official_card(
            event, card_md, rows, f"{reason}卡片", parse_token=parse_token
        )
        tightened = False
        if outcome == "rejected" and (selected or pairs_sel):
            # 超预算被拒：逐级砍图重发，保住卡片版式（否则会退成纯文本）
            outcome, selected, pairs_sel = await self._resend_gallery_card_tighter(
                event,
                text=text,
                gallery=selected,
                pairs=pairs_sel,
                button_rows=rows,
                label=f"{reason}卡片",
                parse_token=parse_token,
                grid_cols=grid_cols,
                grid_thumb_px=grid_thumb,
                lead_image=lead_image,
                compact_meta=bool(grid_cols),
            )
            if outcome == "ok":
                inlined = selected + [img for img, _ in pairs_sel]
                shown_count = len(set(inlined))
                tightened = True
        if outcome == "ok":
            logger.info(
                "%s，官方机器人单卡片已发送（内嵌 %d/%d 张图 + %d 组实况，"
                "%d 张未单独发送，卡片 %d 字节%s）",
                reason, shown_count, total_media, len(pairs_sel),
                max(0, total_media - shown_count), _byte_len(card_md),
                "（已按平台拒收收紧）" if tightened else "",
            )
            if single_card:
                # 单卡模式：绘制不下的图不再补发续卡，避免一条作品刷出好几张卡片
                if total_media > len(inlined):
                    logger.info(
                        "%s，单卡模式已跳过剩余 %d 张图的续页补发",
                        reason, max(0, total_media - len(inlined)),
                    )
                return True
            # 单卡装不下的图/实况对继续用「续页」发，避免看起来像丢图
            # 续页同样用瘦身后的 URL；网格版式下实况封面已经在图集序列里，
            # 不再按「对」补发（否则同一张封面会在续页重复出现）
            await self._send_gallery_continuation(
                event,
                title=_gallery_card_title(data, payload, cfg_sv, reason),
                image_urls=(
                    slim_images[len(selected):] if grid_cols else gallery_pool[len(selected):]
                ),
                live_pairs=[] if grid_cols else pairs_all[len(pairs_sel):],
                budget=card_budget,
                max_pages=_gallery_continuation_pages(batch_cfg),
                link=link or "",
                reason=reason,
                parse_token=parse_token,
                button_text=text_full,
                first_image_no=len(selected) + 1,
                first_pair_no=len(pairs_sel) + 1,
                per_row=grid_cols,
                thumb_px=grid_thumb,
            )
            return True

        # 卡片失败（多为图片转存失败）：退回纯文本摘要，仍然不发完整 JSON，
        # 保持「批量内容不刷屏」的承诺；兜底也失败才让上层发 JSON。
        logger.warning("%s，批量卡片发送失败（%s），退回纯文本摘要", reason, outcome)
        fb = await self._dispatch_send(
            event,
            event.plain_result(text),
            f"{reason}批量卡片（纯文本兜底）",
            retry_same_payload=True,
        )
        return fb == "ok"

    async def _send_gallery_continuation(
        self,
        event: AstrMessageEvent,
        *,
        title: str,
        image_urls: List[str],
        budget: int,
        max_pages: int,
        link: str,
        reason: str,
        parse_token: Tuple[str, int],
        button_text: str = "",
        live_pairs: Optional[List[Tuple[str, str]]] = None,
        first_image_no: int = 1,
        first_pair_no: int = 1,
        per_row: int = 0,
        thumb_px: int = _GALLERY_GRID_THUMB_PX,
    ) -> List[str]:
        """把主卡片装不下的图片/实况按「续页」继续发出，返回已发出去的图片 URL。

        续页放图片 + 实况配对块 + 原始链接，不重复元数据（元数据已占主卡字节，
        续页把预算留给图片）。实况按「封面 + 自己的播放链接」成组渲染，组间
        `***` 分隔，和主卡版式一致。按钮行按主卡那份完整正文生成 —— 实况/视频
        播放入口在续页同样可用。任何一页失败只记日志并停止续发，不影响已发出
        的主卡片。

        仅当用户显式关闭「单卡」开关时才会走到这里。per_row>0 时图片按该列数
        铺成网格小方图（与主卡版式一致），否则退回每行一张的旧版大图。
        """
        rest = [u for u in image_urls if u]
        rest_pairs: List[Tuple[str, str]] = list(live_pairs or [])
        if (not rest and not rest_pairs) or max_pages <= 0:
            return []
        # 续页按钮与主卡一致（实况/视频/原始链接），避免第二页只能看图不能播
        rows: List[Any] = []
        if button_text and self._official_buttons_enabled(event):
            rows = self._official_button_rows(button_text, link or "")
        per_row = max(0, min(10, int(per_row or 0)))
        thumb_px = max(24, min(160, int(thumb_px or _GALLERY_GRID_THUMB_PX)))
        tag_overhead = _gallery_tag_overhead(per_row)
        sent_pages = 0
        sent_urls: List[str] = []
        head = f"## 🖼 {title}" if title else "## 🖼 图集"
        while (rest or rest_pairs) and sent_pages < max_pages:
            if self._is_parse_cancelled(parse_token):
                break
            page_no = sent_pages + 2
            prefix = f"{head}（续 {page_no}）"
            parts = [prefix, ""]
            # 起始余量要含「🔗 原始链接」那一行和每行换行符的开销，
            # 否则图片塞满后再加上链接行，整页就会超过 4096 被平台拒收
            used = _byte_len(prefix) + 160 + (_byte_len(link) + 40 if link else 0)
            # 实况对整对进续页：封面与视频绑在一起，不跨页拆开
            # 与主卡顺序保持一致：图集图在前、实况对在后
            take = _gallery_budget_urls(rest, used, budget, tag_overhead)
            used += sum(_byte_len(u) + tag_overhead for u in take)
            page_pairs: List[Tuple[str, str]] = []
            while rest_pairs:
                cost = _live_pair_cost(rest_pairs[0])
                if page_pairs and used + cost > budget:
                    break
                page_pairs.append(rest_pairs.pop(0))
                used += cost
            if not take and not page_pairs:
                break
            pair_sizes = (
                await self._gallery_markdown_sizes([p[0] for p in page_pairs])
                if page_pairs
                else []
            )
            for pidx, (img_url, vid_url) in enumerate(page_pairs):
                pair_no = (
                    first_pair_no
                    + len(live_pairs or [])
                    - len(rest_pairs)
                    - len(page_pairs)
                    + pidx
                )
                sz = pair_sizes[pidx] if pidx < len(pair_sizes) else None
                w, h = sz if sz else _GALLERY_THUMB_MAX
                if per_row:
                    w = h = thumb_px
                img = _qq_md_image(img_url, w, h, alt=f"实况 {pair_no}")
                if not img:
                    continue
                parts.extend(("***", "", img))
                if vid_url:
                    parts.append(f"[🎞 播放实况 {pair_no}]({vid_url})")
            if take:
                sizes = await self._gallery_markdown_sizes(take)
                parts.extend(("", ""))
                base_no = first_image_no + (len(image_urls) - len(rest)) - 1
                page_thumbs: List[str] = []
                for idx, (u, sz) in enumerate(zip(take, sizes)):
                    w, h = sz if sz else _GALLERY_THUMB_MAX
                    if per_row:
                        w = h = thumb_px
                        img = _qq_md_image(u, w, h, alt=str(base_no + idx + 1))
                    else:
                        img = _qq_md_image(u, w, h, alt=f"图集 {base_no + idx + 1}")
                    if img:
                        page_thumbs.append(img)
                if per_row:
                    parts.extend(
                        " ".join(page_thumbs[i : i + per_row])
                        for i in range(0, len(page_thumbs), per_row)
                    )
                else:
                    parts.extend(page_thumbs)
            if link:
                parts.append(f"[🔗 原始链接]({link})")
            # 不补结尾 `***`：末尾分割线会被 QQ 客户端显示成字面星号，
            # 顶在 keyboard 按钮上方（与主卡保持一致）
            outcome = await self._send_official_card(
                event,
                "\n".join(parts),
                rows,
                f"{reason}卡片续页",
                parse_token=parse_token,
            )
            if outcome != "ok":
                logger.warning(
                    "%s，续页 %d 发送失败（%s），停止续发", reason, page_no, outcome
                )
                break
            sent_pages += 1
            sent_urls.extend(p[0] for p in page_pairs)
            sent_urls.extend(take)
            rest = rest[len(take):]
        if sent_pages:
            logger.info("%s，已补发 %d 页续卡承接剩余图片", reason, sent_pages)
        return sent_urls

    async def _send_batch_full_response(
        self,
        event: AstrMessageEvent,
        payload: Dict[str, Any],
        data: Any,
        cfg_sv: Dict[str, Any],
        link: str,
        parse_token: Tuple[str, int],
        reason: str,
    ) -> bool:
        """批量内容超阈值：把接口完整响应作为文件或打包消息发送。

        默认（batch_full_response_mode=file）：可读摘要卡片 + JSON 文件。
        mode=forward：可读摘要卡片 + 完整响应分片的合并转发消息。
        """
        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        header = ""
        if bool(msg_cfg.get("short_video_text_metadata", True)):
            header = self._format_short_video_text(
                cfg_sv, data, payload, include_video_line=False
            )
            if header == "（无文本信息）":
                header = ""
        if header and bool(msg_cfg.get("pack_append_original_link", True)):
            stripped = (link or "").strip()
            if stripped and stripped not in header:
                header = f"{header.rstrip()}\n原始链接：{stripped}"
        mode = str(msg_cfg.get("batch_full_response_mode", "file") or "file").strip().lower()
        caps = self._adapter_caps(event)
        if mode == "file" and caps["file"]:
            if await self._send_batch_as_file(event, payload, header, parse_token, reason):
                return True
            logger.info("%s，JSON 文件方式未成功，降级为打包消息", reason)
        elif mode == "file":
            logger.info(
                "平台 %s 不支持文件发送（batch_full_response_mode=file），按适配器能力改走打包/分片消息",
                caps["name"],
            )
        return await self._send_json_result(
            event, payload, parse_token, reason,
            header_text=header or None, link_url=link,
        )

    async def _send_forward_as_plain(
        self,
        event: AstrMessageEvent,
        forward_nodes: List[Node],
        parse_token: Tuple[str, int],
        label: str,
        link_url: Optional[str] = None,
        live_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> bool:
        """不支持合并转发的平台降级：把合并转发节点逐条作为普通消息发送。

        微信系 / QQ 官方机器人等平台不支持 Nodes，每个 Node 的 content 为
        组件列表（Plain/Image/Video 等），逐个组件独立发送；任一发送失败不
        阻断后续节点（尽力而为），期间可响应停止指令。
        官方机器人：首个文本卡片渲染为播放器卡片（内嵌封面图 + 加粗字段 +
        块引用元信息），开启 message.official_buttons 时长链接转为按钮行，
        卡片发送失败自动兜底纯文本重发。
        """
        sent_any = False
        first_card = True
        cover_url = ""
        card_sent = False
        skipped_media = 0
        style = self._output_style(event)
        md_on = style in ("card", "markdown")
        card_mode = style == "card"
        msg_cfg_all = _cfg(self._runtime_config(), "message", default={}) or {}
        merge_mode = card_mode and self._official_merge_output_enabled(event)
        if merge_mode:
            # 合并输出：所有文本节点塞进同一张卡片，媒体节点排在后面由
            # card_only 跳过。官方机器人不支持合并转发，这是唯一的一消息形态。
            try:
                merge_limit = int(msg_cfg_all.get("official_merge_max_chars", 4000))
            except (TypeError, ValueError):
                merge_limit = 4000
            forward_nodes = self._merge_plain_nodes(event, forward_nodes, merge_limit)
        # 显式写死 official_card_only=false 时尊重用户选择，合并模式不覆盖；
        # 只有用户没表态时才由合并模式兜底跳过媒体本体。
        explicit_card_only_off = (
            "official_card_only" in msg_cfg_all
            and not bool(msg_cfg_all.get("official_card_only"))
        )
        card_only = card_mode and (
            self._official_card_only_enabled(event)
            or (merge_mode and not explicit_card_only_off)
        )
        try:
            caps_name = self._adapter_caps(event)["name"]
        except Exception:
            caps_name = "unknown"
        # 图集/实况卡片：把作品里的图片全部内嵌进同一条卡片消息
        card_msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        gallery_in_card = card_mode and bool(
            card_msg_cfg.get("official_gallery_in_card", True)
        )
        gallery_limit = _gallery_image_limit(card_msg_cfg, default=0)
        gallery_budget = _gallery_byte_budget(card_msg_cfg)
        gallery_grid_cols = _gallery_grid_cols(card_msg_cfg)
        gallery_grid_thumb = _gallery_grid_thumb(card_msg_cfg)
        gallery_lead = _gallery_lead_image(card_msg_cfg)
        gallery_tag_cost = _gallery_tag_overhead(gallery_grid_cols)
        # 一条作品 = 一张卡片：默认不再补续页（续页数量由
        # message.official_gallery_single_card 控制，关掉才补）
        gallery_single_card = _gallery_single_card(card_msg_cfg)
        # 预扫描全部公网图片组件（保持发送顺序、去重）：
        # 首张作为视频/音乐卡片封面，其余在图集/实况卡片里内嵌
        image_urls: List[str] = []
        for node in forward_nodes:
            content = getattr(node, "content", None)
            for comp in content if isinstance(content, list) else ():
                if isinstance(comp, Image):
                    u = _image_public_url(comp)
                    if u and u not in image_urls:
                        image_urls.append(u)
        cover_url = image_urls[0] if image_urls else ""
        # 已内嵌进卡片的图片：卡片发送成功后不再单独发送（避免一条作品刷屏）
        inlined_urls: set = set()
        for node in forward_nodes:
            if self._is_parse_cancelled(parse_token):
                logger.info("%s降级发送过程中收到停止指令", label)
                return sent_any
            content = getattr(node, "content", None)
            components = content if isinstance(content, list) else [node]
            for comp in components:
                if self._is_parse_cancelled(parse_token):
                    logger.info("%s降级发送过程中收到停止指令", label)
                    return sent_any
                if isinstance(comp, Plain):
                    # 文本卡片：官方机器人启用 Markdown 时渲染播放器卡片；
                    # 其余平台保持与旧版一致的纯文本行为
                    text = str(getattr(comp, "text", "") or "")
                    if not md_on:
                        send_result = self._text_result(event, text)
                        first_card = False
                    elif first_card and card_mode:
                        first_card = False
                        try:
                            dbg_on, dbg_len = self._debug_cfg()
                            if dbg_on:
                                logger.info(
                                    "[BKtools][debug] 卡片原文（渲染前）：\n%s",
                                    text[: max(100, dbg_len)],
                                )
                        except Exception:
                            pass
                        btn_on = self._official_buttons_enabled(event)
                        rows = (
                            self._official_button_rows(text, link_url or "")
                            if btn_on
                            else []
                        )
                        # 按钮为空的真实原因（避免日志里只看到 按钮=False 无从判断）
                        btn_note = ""
                        if not btn_on:
                            if not _BUTTONS_READY:
                                btn_note = "当前 AstrBot 无 ActionRow/Button 组件"
                            else:
                                card_msg_cfg = (
                                    _cfg(self._runtime_config(), "message", default={}) or {}
                                )
                                if not bool(card_msg_cfg.get("official_buttons", True)):
                                    btn_note = "配置 official_buttons=false"
                                else:
                                    remain = int(
                                        float(getattr(self, "_button_block_until", 0) or 0)
                                        - time.time()
                                    )
                                    btn_note = (
                                        f"上次被平台拒绝，冷却中（剩余 {remain}s）"
                                        if remain > 0
                                        else "未启用"
                                    )
                        elif not rows:
                            btn_note = "卡片内没有可跳转的链接字段"
                        # 图集/实况：把作品图片全部塞进同一张卡片
                        gallery_urls: List[str] = []
                        gallery_sizes: List[Optional[Tuple[int, int]]] = []
                        pairs_sel: List[Tuple[str, str]] = []
                        pairs_all: List[Tuple[str, str]] = []
                        gallery_pool: List[str] = []
                        pair_sizes: List[Optional[Tuple[int, int]]] = []
                        text_full = text
                        # 卡片正文里的封面 URL（未走图集卡片时就是原 URL）
                        slim_cover = cover_url
                        if (
                            gallery_in_card
                            and len(image_urls) > 1
                            and _is_gallery_card_text(text)
                        ):
                            text_full = text  # 按钮与续页按完整正文生成，不受裁剪影响
                            # 实况配对：优先用上层传来的真实 image/video 配对，
                            # 没有时按「实况封面张数 + 实况链接行」从图集尾部推断
                            pairs_all = (
                                list(live_pairs)
                                if live_pairs
                                else _live_pairs_from_text(text, image_urls)
                            )
                            pair_covers = {p[0] for p in pairs_all}
                            # 实况直链行由配对块 / 按钮接管，正文不再保留（多实况
                            # 最多 24 条长直链，全留在正文会把预算吃光）
                            if pairs_all:
                                text = _strip_live_link_lines(text)
                            # 图片 URL 瘦身开关（卡片正文里的 URL 一律用精简版，
                            # 预算也按精简长度算；去重/跳过仍按原 URL 集合）
                            slim_on = bool(
                                card_msg_cfg.get("official_image_url_slim", True)
                            )
                            slim_cover = (
                                _slim_image_url(cover_url) if slim_on else cover_url
                            )
                            if gallery_grid_cols:
                                # 网格版式：实况封面并入网格，播放链接只留前几条
                                # 独占几行预算（旧版按「对」整块扣字节，十组实况
                                # 就能把卡片塞满，图集图只剩一两张的位置）
                                #
                                # 同时给图片 URL 瘦身：抖音签名串里的
                                # from/s/se/sc/biz_tag/l 全是统计参数，删掉后
                                # CDN 仍 206，单张 321→192 字节，同样预算能多放
                                # 六成图片。跳过去重仍按原 URL 集合判断。
                                slim_images = _slim_image_url_list(
                                    image_urls, slim_on
                                )
                                slim_pairs = [
                                    (
                                        _slim_image_url(img) if slim_on else img,
                                        _slim_image_url(vid) if slim_on else vid,
                                    )
                                    for img, vid in pairs_all
                                ]
                                gallery_pool = list(image_urls)
                                candidates = (
                                    slim_images
                                    if gallery_limit <= 0
                                    else slim_images[:gallery_limit]
                                )
                                pairs_sel, live_link_bytes = _budget_live_links(
                                    slim_pairs,
                                    _gallery_live_link_limit(card_msg_cfg),
                                    gallery_budget,
                                )
                                base_full = (
                                    _byte_len(_strip_live_link_lines(text))
                                    + 200
                                    + live_link_bytes
                                )
                                base_stripped = base_full
                                gallery_urls = _gallery_budget_urls(
                                    candidates,
                                    base_full,
                                    gallery_budget,
                                    gallery_tag_cost,
                                )
                                if len(pairs_all) > len(pairs_sel):
                                    text = (
                                        f"{text.rstrip()}\n另 "
                                        f"{len(pairs_all) - len(pairs_sel)} 组实况见原始链接"
                                    )
                            else:
                                slim_pairs = [
                                    (
                                        _slim_image_url(img) if slim_on else img,
                                        _slim_image_url(vid) if slim_on else vid,
                                    )
                                    for img, vid in pairs_all
                                ]
                                gallery_pool = [
                                    u for u in image_urls if u not in pair_covers
                                ]
                                candidates = _slim_image_url_list(
                                    gallery_pool
                                    if gallery_limit <= 0
                                    else gallery_pool[:gallery_limit],
                                    slim_on,
                                )
                                # 按作品原始顺序：图集图在前、实况对在后。
                                # 先按「实况直链行照常渲染」保守算一轮；实况对真进了
                                # 主卡时那些行会被配对块接管，再收紧一轮把字节让给图。
                                base_full = _byte_len(text) + 200
                                base_stripped = (
                                    _byte_len(_strip_live_link_lines(text)) + 200
                                )
                                # 先取最终 URL（瘦身不可用会回退原图）与尺寸，
                                # 再按最终长度裁预算，避免「按短 URL 算、渲染长 URL」
                                reverse = {}
                                if slim_on:
                                    reverse = {
                                        v: k
                                        for k, v in zip(
                                            gallery_pool
                                            if gallery_limit <= 0
                                            else gallery_pool[:gallery_limit],
                                            _slim_image_url_list(
                                                gallery_pool
                                                if gallery_limit <= 0
                                                else gallery_pool[:gallery_limit],
                                                True,
                                            ),
                                        )
                                        if v != k
                                    }
                                candidates, candidate_sizes = (
                                    await self._prepare_gallery_images(
                                        candidates, reverse
                                    )
                                )
                                gallery_urls = _gallery_budget_urls(
                                    candidates,
                                    base_full,
                                    gallery_budget,
                                    gallery_tag_cost,
                                )
                                gallery_sizes = candidate_sizes[: len(gallery_urls)]
                                img_bytes = sum(
                                    _byte_len(u) + gallery_tag_cost
                                    for u in gallery_urls
                                )
                                pairs_sel = _budget_live_pairs(
                                    slim_pairs,
                                    base_full + img_bytes,
                                    gallery_budget,
                                    force_first=not gallery_urls,
                                )
                                if pairs_sel:
                                    gallery_urls = _gallery_budget_urls(
                                        candidates,
                                        base_stripped,
                                        gallery_budget,
                                        gallery_tag_cost,
                                    )
                                    img_bytes = sum(
                                        _byte_len(u) + gallery_tag_cost
                                        for u in gallery_urls
                                    )
                                    pairs_sel = _budget_live_pairs(
                                        slim_pairs,
                                        base_stripped + img_bytes,
                                        gallery_budget,
                                        force_first=not gallery_urls,
                                    )
                                if len(pairs_all) > len(pairs_sel):
                                    # 装不下的实况组由原始链接兜底（按钮仍有全部入口）
                                    text = (
                                        f"{text.rstrip()}\n另 "
                                        f"{len(pairs_all) - len(pairs_sel)} 组实况见原始链接"
                                    )
                            # 单卡模式装不下的图不再补发：正文标一行张数，
                            # 让用户知道完整列表在卡片里的「🔗 原始链接」
                            shown_n = len(set(gallery_urls) | {p[0] for p in pairs_sel})
                            total_n = max(
                                len(image_urls), _gallery_declared_count(text)
                            )
                            if gallery_single_card and 0 < shown_n < total_n:
                                text = _with_gallery_count_line(
                                    text,
                                    f"卡片内 {shown_n} 张 / 共 {total_n} 张｜"
                                    "其余见原始链接",
                                )
                            if pairs_sel:
                                pair_sizes = await self._gallery_markdown_sizes(
                                    [p[0] for p in pairs_sel]
                                )
                        cover_size = (
                            await self._cover_markdown_size(cover_url, 560, 560)
                            if cover_url and not gallery_urls
                            else None
                        )
                        card_md = _render_player_card_md(
                            text,
                            cover_url=(
                                ""
                                if slim_cover in {p[0] for p in pairs_sel}
                                else slim_cover
                            ),
                            buttons_enabled=bool(rows),
                            cover_size=cover_size,
                            gallery_images=gallery_urls,
                            gallery_sizes=gallery_sizes,
                            live_pairs=pairs_sel,
                            live_pair_sizes=pair_sizes,
                            grid_cols=gallery_grid_cols,
                            grid_thumb_px=gallery_grid_thumb,
                            lead_image=gallery_lead,
                            compact_meta=bool(gallery_grid_cols),
                            live_link_limit=len(pairs_sel),
                        )
                        logger.info(
                            "BKtools v%s 官方机器人播放器卡片已渲染"
                            "（平台=%s, 封面=%s, 按钮=%s, 内嵌图=%d/%d, 实况组=%d, "
                            "大图=%s, 字节=%d, 网格=%d列/%dpx%s）",
                            PLUGIN_VERSION, caps_name, bool(cover_url), bool(rows),
                            len(gallery_urls),
                            max(len(image_urls), _gallery_declared_count(text)),
                            len(pairs_sel),
                            gallery_lead,
                            _byte_len(card_md),
                            gallery_grid_cols, gallery_grid_thumb,
                            f"；{btn_note}" if btn_note else "",
                        )
                        if rows:
                            outcome = await self._send_official_card(
                                event, card_md, rows, f"{label}卡片",
                                parse_token=parse_token,
                            )
                        else:
                            outcome = await self._dispatch_send(
                                event,
                                self._text_result(event, card_md, markdown=True),
                                f"{label}卡片",
                                retry_same_payload=True,
                            )
                        if outcome == "rejected" and (gallery_urls or pairs_sel):
                            # 超预算被拒：逐级收紧图片重发，保住卡片版式
                            outcome, gallery_urls, pairs_sel = (
                                await self._resend_gallery_card_tighter(
                                    event,
                                    text=text,
                                    gallery=gallery_urls,
                                    pairs=pairs_sel,
                                    button_rows=rows,
                                    label=f"{label}卡片",
                                    parse_token=parse_token,
                                    grid_cols=gallery_grid_cols,
                                    grid_thumb_px=gallery_grid_thumb,
                                    lead_image=gallery_lead,
                                    compact_meta=bool(gallery_grid_cols),
                                )
                            )
                        if outcome == "ok":
                            sent_any = True
                            card_sent = True
                            # 卡片确实发出后才允许跳过已内嵌的图片；
                            # 非官方平台（不走卡片）仍要正常发送图片
                            if gallery_urls:
                                inlined_urls.update(gallery_urls)
                            if pairs_sel:
                                inlined_urls.update(p[0] for p in pairs_sel)
                            elif cover_url and not gallery_urls:
                                inlined_urls.add(cover_url)
                            # 单卡模式：一条作品的全部图片都由这张卡片承接（内嵌的
                            # 已经在卡片里，装不下的由「原始链接」兜底），既不再补
                            # 续页，也不再逐张补发图片 —— 否则又会退回多条消息。
                            if gallery_single_card and gallery_in_card and (
                                gallery_urls or pairs_sel
                            ):
                                inlined_urls.update(gallery_pool)
                                inlined_urls.update(p[0] for p in pairs_all)
                            # 卡片按字节装不下的图/实况对用续页发，保持「一条作品
                            # 一组卡片」，不至于退化成逐张刷屏。
                            # 续页用瘦身后的 URL；网格版式下实况封面已并入图集序列，
                            # 不再按「对」补发，避免同一张封面重复出现。
                            rest_imgs: List[str] = []
                            rest_pairs: List[Tuple[str, str]] = []
                            if gallery_in_card and not gallery_single_card:
                                rest_imgs = _slim_image_url_list(
                                    gallery_pool, slim_on
                                )[len(gallery_urls):]
                                if not gallery_grid_cols:
                                    rest_pairs = pairs_all[len(pairs_sel):]
                            if (rest_imgs or rest_pairs) and (
                                gallery_urls or pairs_sel
                            ):
                                cfg_batch = _cfg(
                                    self._runtime_config(),
                                    "batch_output",
                                    default={},
                                ) or {}
                                head_line = text.strip().splitlines()[0] if text.strip() else ""
                                title = head_line.lstrip("#").strip() or label
                                sent_urls = await self._send_gallery_continuation(
                                    event,
                                    title=title[:30],
                                    image_urls=rest_imgs,
                                    live_pairs=rest_pairs,
                                    budget=gallery_budget,
                                    max_pages=_gallery_continuation_pages(cfg_batch),
                                    link=link_url or "",
                                    reason=label,
                                    parse_token=parse_token,
                                    button_text=text_full,
                                    first_image_no=len(gallery_urls) + 1,
                                    first_pair_no=len(pairs_sel) + 1,
                                    per_row=gallery_grid_cols,
                                    thumb_px=gallery_grid_thumb,
                                )
                                inlined_urls.update(sent_urls)
                        else:
                            # 播放器卡片发送失败（如图片转存失败），退回纯文本兜底
                            fb = await self._dispatch_send(
                                event,
                                event.plain_result(text),
                                f"{label}卡片（纯文本兜底）",
                                retry_same_payload=True,
                            )
                            if fb == "ok":
                                sent_any = True
                        continue
                    else:
                        card_md = _markdownize_card_text(text)
                        send_result = self._text_result(event, card_md)
                else:
                    if (
                        card_sent
                        and isinstance(comp, Image)
                        and _image_public_url(comp) in inlined_urls
                    ):
                        # 图片已内嵌进卡片（封面 / 图集 / 实况封面），不再单独发送
                        continue
                    if (
                        card_sent
                        and card_only
                        and isinstance(comp, (Video, Record))
                        and not isinstance(comp, Image)
                    ):
                        # 卡片已发出，且卡片里带可点击的播放链接：视频/音频
                        # 本体属于重复内容，跳过（QQ 官方机器人无法合并转发，
                        # 否则必然形成「卡片 + 视频」两条）
                        skipped_media += 1
                        continue
                    send_result = event.chain_result([comp])
                outcome = await self._dispatch_send(
                    event,
                    send_result,
                    f"{label}节点",
                    retry_same_payload=True,
                )
                if outcome == "ok":
                    sent_any = True
        if skipped_media:
            logger.info(
                "%s：官方机器人只发卡片，已跳过 %d 个视频/音频本体"
                "（卡片内播放链接仍可点击；如需保留文件请关闭 message.official_card_only）",
                label, skipped_media,
            )
        return sent_any

    async def _send_packed_or_json(
        self,
        event: AstrMessageEvent,
        forward_nodes: List[Node],
        raw_json: Dict[str, Any],
        parse_token: Tuple[str, int],
        label: str,
        link_url: Optional[str] = None,
        live_pairs: Optional[List[Tuple[str, str]]] = None,
    ) -> bool:
        """合并转发至多发送一次；超时/失败时降级发送解析 JSON 兜底，保证结果不丢失。"""
        send_key = self._send_key(label, raw_json)
        if not self._runtime_manager.claim_send(send_key):
            logger.info("跳过重复发送: %s", label)
            return False
        if not forward_nodes:
            logger.warning("%s没有可用的合并转发节点，直接发送解析 JSON", label)
            return await self._send_json_result(
                event, raw_json, parse_token, f"{label}无法构造合并转发",
                link_url=link_url,
            )

        caps = self._adapter_caps(event)
        if not caps["forward"]:
            # 平台不支持 Nodes 合并转发（微信系 / QQ 官方机器人等，会渲染异常
            # 或直接被拒绝），降级为逐条普通消息/组件发送。
            # 注意：这是预期行为，不是异常。qq_official 的 v2 消息接口没有
            # 「合并转发」类型，只能拆成 卡片 + 视频/音频 等独立消息发送。
            logger.debug(
                "%s平台 %s 不支持合并转发（平台原生限制），按 %d 个节点逐条发送",
                label, caps["name"], len(forward_nodes),
            )
            if self._official_pack_forward_enabled(event):
                # 官方机器人「打包消息」：没有合并转发类型，节点折叠成一条
                # 自定义 Markdown（*** 分隔）一次发出，形态接近合并转发。
                logger.debug(
                    "%s平台 %s 无合并转发类型，改用打包消息（%d 个节点 → 1 条 Markdown）",
                    label, caps["name"], len(forward_nodes),
                )
                return await self._send_official_packed_markdown(
                    event, forward_nodes, parse_token, label, link_url=link_url
                )
            return await self._send_forward_as_plain(
                event, forward_nodes, parse_token, label,
                link_url=link_url, live_pairs=live_pairs,
            )

        if self._is_parse_cancelled(parse_token):
            logger.info("%s发送前收到停止解析指令", label)
            return False
        try:
            packed_result = event.chain_result([Nodes(forward_nodes)])
        except Exception as ex:
            logger.warning("%s在调用发送接口前构造失败，改为发送解析 JSON: %s", label, ex)
            return await self._send_json_result(
                event, raw_json, parse_token, f"{label}构造失败"
            )

        self._runtime_manager.set_state(TaskState.SENDING)
        outcome = await self._dispatch_send(
            event, packed_result, label, retry_same_payload=True
        )
        if outcome == "ok":
            return True

        # —— 打包消息未确认送达 ——
        # 说明：AstrBot 的通用发送接口没有跨平台幂等消息 ID。超时（timeout）
        # 意味着平台在适配器时限（默认 180 秒）内没有返回结果，而实测中 NapCat
        # 往往仍在后台下载/上传大视频，会在数分钟后才真正把打包消息送达——
        # 即“延迟送达”而非“丢失”。因此：
        #   1) 绝不重发相同的打包消息（避免 v1.6.2 修复的“三份重复打包消息”回归）；
        #   2) 默认不追加 JSON 兜底（timeout_fallback=none），否则会与迟到的
        #      打包消息构成重复；仅在用户显式开启 timeout_fallback=json 时才
        #      降级发送，接受与迟到消息重复、换取立即拿到结果。
        policy = self._send_reliability_cfg()
        try:
            grace = max(0, min(int(policy.get("timeout_grace_sec", 5) or 0), 120))
        except (TypeError, ValueError):
            grace = 5
        fallback_mode = str(policy.get("timeout_fallback", "none") or "none").strip().lower()
        release_on_failure = bool(policy.get("release_claim_on_failure", True))

        if outcome == "timeout" and fallback_mode == "none":
            if release_on_failure:
                self._runtime_manager.release_send(send_key)
            logger.warning(
                "%s发送超时且未配置 JSON 兜底：平台可能在后台继续处理（大视频下载/"
                "上传较慢，预计数分钟后送达），并非一定丢失；为避免与迟到送达的"
                "打包消息重复，不再发送兜底，已释放去重标记。若长时间未收到，请"
                "重发相同链接再次触发解析。原始错误: %s",
                label,
                outcome,
            )
            return False

        if outcome == "timeout" and grace > 0:
            logger.info("%s等待 %d 秒缓冲，给平台追送结果的机会…", label, grace)
            await asyncio.sleep(grace)
            if self._is_parse_cancelled(parse_token):
                logger.info("%s缓冲等待期间收到停止解析指令，取消兜底发送", label)
                return False

        logger.warning(
            "%s打包消息%s，降级发送解析 JSON 兜底",
            label,
            "超时未确认" if outcome == "timeout" else "发送失败",
        )
        ok = await self._send_json_result(
            event, raw_json, parse_token,
            f"{label}打包消息{'超时' if outcome == 'timeout' else '发送失败'}后降级",
            link_url=link_url,
        )
        if not ok and release_on_failure:
            # 兜底也没发出去：释放去重标记，允许用户稍后手动重发相同链接
            self._runtime_manager.release_send(send_key)
            logger.info("%s兜底发送也未成功，已释放去重标记，用户可稍后重试", label)
        return ok

    def _event_scope_key(self, event: AstrMessageEvent) -> str:
        """为“搜歌后选序号”生成会话级 key，尽量按会话隔离。"""
        for attr in ("session_id", "conversation_id", "chat_id", "room_id"):
            v = getattr(event, attr, None)
            if v:
                return f"{event.get_platform_name()}:{v}"
        gid = (
            getattr(event, "group_id", None)
            or getattr(event, "room_id", None)
            or getattr(event, "channel_id", None)
            or "global"
        )
        sender = (
            getattr(event, "user_id", None)
            or getattr(event, "sender_id", None)
            or "user"
        )
        return f"{event.get_platform_name()}:{gid}:{sender}"

    def _cache_pick_candidates(
        self, event: AstrMessageEvent, keyword: str, candidates: List[Dict[str, Any]]
    ) -> None:
        self._prune_runtime_caches()
        self._netease_pick_cache[self._event_scope_key(event)] = {
            "keyword": keyword,
            "items": candidates,
            "ts": time.time(),
        }

    def _read_pick_candidates(self, event: AstrMessageEvent, ttl_sec: int = 300) -> List[Dict[str, Any]]:
        cached = self._netease_pick_cache.get(self._event_scope_key(event))
        if not isinstance(cached, dict):
            return []
        ts = float(cached.get("ts") or 0)
        if time.time() - ts > ttl_sec:
            self._netease_pick_cache.pop(self._event_scope_key(event), None)
            return []
        items = cached.get("items")
        return items if isinstance(items, list) else []

    async def _netease_pick_by_index(self, event: AstrMessageEvent, index: int) -> bool:
        items = self._read_pick_candidates(event)
        if not items:
            return False
        if index < 1 or index > len(items):
            await event.send(
                event.plain_result(f"序号超出范围，请输入 1 ~ {len(items)}。")
            )
            return True
        picked = items[index - 1]
        sid = str(picked.get("id") or "").strip()
        if not sid:
            await event.send(event.plain_result("该条结果缺少歌曲ID，请换一个序号试试。"))
            return True
        await event.send(
            event.plain_result(
                f"已选择：{picked.get('name') or '未知歌曲'}（id={sid}），正在解析…"
            )
        )
        # 复用现有网易云链解析流程：构造标准 song URL，按 netease.link_parse 配置返回音频信息
        await self._music_link_parse(event, f"https://music.163.com/song?id={sid}")
        return True

    def _http_cfg(self) -> Tuple[int, str]:
        h = _cfg(self._runtime_config(), "http", default={}) or {}
        return int(h.get("timeout_sec", 45)), str(
            h.get(
                "user_agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            )
        )

    def _is_wechat_platform(self, event: AstrMessageEvent) -> bool:
        """判断是否微信系平台（gewechat/wechatpadpro/webchat 等）。

        微信协议端对 Nodes 合并转发（com.tencent.multimsg「聊天记录」卡片）支持
        有限：节点昵称不生效、内容拼接为「昵称: 内容」、易被客户端限制，因此
        能力表里 forward=False。这里统一查能力表，避免两套规则各说各话。
        """
        try:
            return self._adapter_caps(event).get("profile") == "wechat"
        except Exception:
            return False

    @staticmethod
    def _adapter_hints(event: AstrMessageEvent) -> List[Tuple[str, str]]:
        """收集识别适配器用的线索，返回 [(小写线索, 来源)]，按可信度排序。

        顺序：平台名 → 平台实例 ID → 事件类名 → 适配器/元数据类名与模块名。
        平台名通常就是适配器类型（qq_official / aiocqhttp …），但用户可以在
        AstrBot 里改平台名；改完后仍能靠事件类名、适配器模块名认出适配器。
        """
        raw: List[Tuple[str, str]] = []
        for getter, source in (
            ("get_platform_name", "平台名"),
            ("get_platform_id", "平台实例 ID"),
        ):
            try:
                fn = getattr(event, getter, None)
                value = str(fn() if callable(fn) else "").strip()
            except Exception:
                value = ""
            if value:
                raw.append((value, source))
        raw.append((type(event).__name__, "事件类名"))
        for attr in ("platform", "platform_meta", "adapter"):
            try:
                obj = getattr(event, attr, None)
            except Exception:
                obj = None
            if obj is None:
                continue
            raw.append((type(obj).__name__, "适配器类名"))
            module = str(getattr(obj, "__module__", "") or "")
            if module:
                raw.append((module.rsplit(".", 1)[-1], "适配器模块"))
        hints: List[Tuple[str, str]] = []
        seen: List[str] = []
        for value, source in raw:
            low = str(value or "").strip().lower()
            if low and low not in seen:
                seen.append(low)
                hints.append((low, source))
        return hints

    @staticmethod
    def _match_builtin_caps(
        hints: List[Tuple[str, str]],
    ) -> Tuple[Optional[str], Optional[Dict[str, Any]], str]:
        """按线索匹配内置能力表，返回 (能力表键, 能力, 识别方式)。"""
        if not hints:
            return None, None, ""
        # 1) 平台名精确命中（qq_official / aiocqhttp / wechat …）
        first, first_source = hints[0]
        if first_source == "平台名" and first in _ADAPTER_CAPS_DEFAULT:
            return first, _ADAPTER_CAPS_DEFAULT[first], "平台名"
        # 2) 平台名特征 token → 平台实例 ID → 事件类/适配器类/模块名
        for hint, source in hints:
            for token, key in _ADAPTER_CAPS_MATCHERS:
                if token in hint:
                    return key, _ADAPTER_CAPS_DEFAULT[key], source
        return None, None, ""

    @staticmethod
    def _caps_style(caps: Mapping[str, Any]) -> str:
        """由能力推导输出档位：card / markdown / forward / plain。"""
        if caps.get("card"):
            return "card"
        if caps.get("markdown"):
            return "markdown"
        if caps.get("forward"):
            return "forward"
        return "plain"

    def _adapter_caps(self, event: AstrMessageEvent) -> Dict[str, Any]:
        """查询当前适配器的消息能力（自适应输出的事实来源）。

        返回字段：
        - forward / file / markdown / card / inline_image / voice: 能力位
        - text_chunk_chars: 普通文本分片长度
        - name: 平台名；profile: 命中的能力表键；matched_by: 识别方式
        - adapter: 事件类名；style: 输出档位（card/markdown/forward/plain）

        匹配顺序：用户自定义（message.custom_adapter_caps，精确匹配平台名，
        可用 `*` 作为所有平台的兜底）> 内置能力表（平台名精确 > token 特征 >
        事件类/适配器类/模块名）> 未知平台沿用旧版「合并转发」行为。
        """
        cached = getattr(event, "_bktools_adapter_caps", None)
        if isinstance(cached, dict):
            return cached
        try:
            name = str(event.get_platform_name() or "").strip().lower()
        except Exception:
            name = ""
        hints = self._adapter_hints(event)
        profile, builtin, matched_by = self._match_builtin_caps(hints)
        if builtin is not None:
            caps = dict(builtin)
        else:
            # 未知平台：保持与旧版一致的合并转发行为，出问题可由用户自定义覆盖
            caps = {
                "forward": True, "file": True, "markdown": False,
                "card": False, "inline_image": False, "voice": True,
                "text_chunk_chars": 3500,
            }
        caps["name"] = name or "unknown"
        caps["profile"] = profile or "generic"
        caps["matched_by"] = matched_by or "未知平台（默认合并转发）"
        caps["adapter"] = type(event).__name__

        raw = ""
        try:
            raw = str(
                (_cfg(self._runtime_config(), "message", default={}) or {}).get(
                    "custom_adapter_caps"
                )
                or ""
            ).strip()
        except Exception:
            raw = ""
        if raw:
            try:
                custom = json.loads(raw)
            except Exception as ex:
                logger.warning("message.custom_adapter_caps 不是合法 JSON，已忽略: %s", ex)
                custom = None
            if isinstance(custom, dict):
                over = custom.get(name)
                if not isinstance(over, dict) and isinstance(custom.get("*"), dict):
                    over = custom["*"]
                if isinstance(over, dict):
                    for key in (
                        "forward", "file", "markdown", "card", "inline_image", "voice",
                    ):
                        if key in over:
                            caps[key] = bool(over[key])
                    tc = over.get("text_chunk_chars")
                    if tc is not None:
                        caps["text_chunk_chars"] = _to_int(
                            tc, caps["text_chunk_chars"]
                        )
                    caps["matched_by"] = f"{caps['matched_by']}+自定义覆盖"
                    logger.info(
                        "平台 %s 使用自定义适配器能力: forward=%s, file=%s, markdown=%s, "
                        "card=%s, inline_image=%s, voice=%s, text_chunk_chars=%s",
                        caps["name"], caps["forward"], caps["file"],
                        caps.get("markdown", False), caps.get("card", False),
                        caps.get("inline_image", False), caps.get("voice", False),
                        caps["text_chunk_chars"],
                    )
        caps["text_chunk_chars"] = max(
            200, min(_to_int(caps.get("text_chunk_chars"), 3500), 20000)
        )
        caps["style"] = self._caps_style(caps)
        try:
            # 同一事件内会被调用很多次（提示/渲染/发送/按钮），
            # 缓存后不再重复做平台线索扫描和自定义配置解析。
            setattr(event, "_bktools_adapter_caps", caps)
        except Exception:
            pass
        return caps

    def _output_style(self, event: AstrMessageEvent) -> str:
        """当前事件的**实际**输出档位（在能力表之上叠加配置与运行时能力）。

        能力表说能发 Markdown，但 AstrBot 版本过旧（没有 use_markdown_ 标记）
        或用户关掉了 official_markdown 时，卡片/富文本都不可用；这时退回合并
        转发或纯文本，避免把 `##`、`**`、`![]()` 原样发出去。
        """
        caps = self._adapter_caps(event)
        if caps.get("card") and self._official_markdown_enabled(event):
            return "card"
        if caps.get("markdown") and self._official_markdown_enabled(event):
            return "markdown"
        return "forward" if caps.get("forward") else "plain"

    def _markdown_api_available(self, event: AstrMessageEvent) -> bool:
        """当前 AstrBot 版本的 MessageChain 是否支持 use_markdown 标记。

        早于原生 Markdown 支持的 AstrBot 没有该方法，此时强行发送 Markdown
        语法只会把 `##`、`**`、`![]()` 原样显示出来，观感比纯文本更差，因此
        探测不到就直接关闭 Markdown 排版。
        """
        try:
            return hasattr(event.plain_result(""), "use_markdown")
        except Exception:
            return False

    def _official_markdown_enabled(self, event: AstrMessageEvent) -> bool:
        """官方机器人（qq_official 系）是否启用 Markdown 排版输出。

        需同时满足：适配器能力表 markdown=True（内置 qq_official 或用户自定义
        开启）且 message.official_markdown 配置未关闭（默认开启）。AstrBot 的
        qqofficial 适配器在机器人未获得原生 Markdown 权限时会把 msg_type=2
        自动回退为纯文本，因此开启该选项是安全的。
        """
        try:
            caps = self._adapter_caps(event)
            if not caps.get("markdown"):
                return False
            if not self._markdown_api_available(event):
                return False
            msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
            return bool(msg_cfg.get("official_markdown", True))
        except Exception:
            return False

    def _official_card_only_enabled(self, event: AstrMessageEvent) -> bool:
        """官方机器人是否只发播放器卡片（跳过视频/音频/语音本体）。

        QQ 官方机器人没有合并转发，卡片与媒体只能分两条发；用户若只想要
        「一条卡片 + 可点击播放链接」，开启该开关即可省掉后面的媒体消息。
        短视频与音乐解析共用此开关；非官方平台不受影响（走不到卡片分支）。
        """
        try:
            msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
            return bool(msg_cfg.get("official_card_only", True))
        except Exception:
            return True

    def _official_merge_output_enabled(self, event: AstrMessageEvent) -> bool:
        """官方机器人「一次解析 = 一条消息」总开关。

        ``official_card_only`` 只挡媒体本体，挡不住「正在解析」提示、多个文本
        节点分开发、图集续页。这里把它们统一收敛：不走提示、文本节点合并成
        一张卡片、图集不补页、媒体本体跳过。只在真正走卡片的平台生效。
        """
        try:
            if self._output_style(event) != "card":
                return False
            msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
            return bool(msg_cfg.get("official_merge_output", True))
        except Exception:
            return False

    def _official_pack_forward_enabled(self, event: AstrMessageEvent) -> bool:
        """官方机器人是否把 Nodes 折叠成单条自定义 Markdown（打包消息）。

        默认关闭：现有多节点路径已经把纯文本节点合成一张卡片，图集/视频还有
        专属版式；打开后全部节点（含媒体链接）折叠成一条 Markdown 一次发出，
        形态最接近 NapCat 的合并转发。只在支持卡片 + Markdown 的平台生效。
        """
        try:
            msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
            if not bool(msg_cfg.get("official_pack_forward", False)):
                return False
            caps = self._adapter_caps(event)
            if not (caps.get("card") and caps.get("markdown")):
                return False
            return self._official_markdown_enabled(event)
        except Exception:
            return False

    async def _send_official_packed_markdown(
        self,
        event: AstrMessageEvent,
        forward_nodes: List[Node],
        parse_token: Tuple[str, int],
        label: str,
        link_url: Optional[str] = None,
    ) -> bool:
        """官方机器人打包消息：全部节点折叠成一条自定义 Markdown 发送。

        官方发送接口没有合并转发类 msg_type，这里把 Nodes 展开成一条
        Markdown（节点之间 `***` 分隔），经官方卡片通道（msg_type=2，可挂
        keyboard 按钮）一次发出；纯媒体节点没有可折叠文本时退回逐组件发送。
        """
        if self._is_parse_cancelled(parse_token):
            logger.info("%s发送前收到停止解析指令", label)
            return False
        md = _fold_nodes_to_official_markdown(forward_nodes)
        if not md:
            return await self._send_forward_as_plain(
                event, forward_nodes, parse_token, label, link_url=link_url
            )
        if self._output_style(event) == "card":
            md = _markdownize_card_text(md)
        button_rows: List[Any] = []
        try:
            if link_url and self._official_buttons_enabled(event):
                button_rows = self._official_button_rows(md, link_url)
        except Exception as ex:
            logger.debug("%s打包消息按钮构造失败，按无按钮发送: %s", label, ex)
            button_rows = []
        outcome = await self._send_official_card(
            event, md, button_rows, f"{label}打包", parse_token=parse_token
        )
        if outcome == "ok":
            return True
        logger.warning("%s官方打包消息未确认送达（%s）", label, outcome)
        return False

    def _merge_plain_nodes(
        self, event: AstrMessageEvent, nodes: List[Any], max_chars: int
    ) -> List[Any]:
        """把多个 Plain 节点合成一个，媒体节点按原顺序排在后面。

        官方机器人没有合并转发，每个 Plain 都是一条独立消息；合并后字段卡片
        只渲染一次。超长正文在句子/换行边界截断，避免平台拒收整条消息。
        """
        texts: List[str] = []
        media: List[Any] = []
        for node in nodes:
            content = getattr(node, "content", None)
            parts = content if isinstance(content, list) else [node]
            for comp in parts:
                if isinstance(comp, Plain):
                    value = str(getattr(comp, "text", "") or "").strip()
                    if value:
                        texts.append(value)
                else:
                    media.append(comp)
        if len(texts) <= 1:
            return nodes
        combined = "\n\n".join(texts)
        limit = max(500, min(int(max_chars or 4000), 12000))
        if len(combined) > limit:
            head = combined[:limit]
            cut = max(head.rfind("\n"), head.rfind("。"), head.rfind("；"))
            if cut > limit // 2:
                head = head[:cut + 1]
            combined = f"{head}\n…（内容过长已折叠）"
        name, uid = self._bot_identity(event)
        merged: List[Any] = [Node(name=name, uin=uid, content=[Plain(combined)])]
        merged.extend(Node(name=name, uin=uid, content=[comp]) for comp in media)
        return merged

    def _batch_official_card_ready(self, event: AstrMessageEvent) -> bool:
        """批量超阈值时是否改用官方机器人单卡片（替代完整响应 JSON）。

        三个条件同时满足才生效：当前事件真正走卡片版式（qq_official 且
        official_markdown 可用）、batch_output.direct_json_enabled 已打开
        （否则根本进不到批量分支）、batch_output.official_card_mode 未被关闭。
        其余平台（NapCat / 微信 / Telegram 等）保持原有 JSON 文件或打包消息，
        不做任何行为变化。
        """
        try:
            if self._output_style(event) != "card":
                return False
            msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
            if not bool(msg_cfg.get("official_gallery_in_card", True)):
                # 用户明确关闭了「图片内嵌进卡片」，批量场景也尊重该选择，
                # 继续走原来的完整响应方式，避免出现意料之外的卡片版式。
                return False
            batch_cfg = _cfg(self._runtime_config(), "batch_output", default={}) or {}
            return bool(batch_cfg.get("official_card_mode", True))
        except Exception:
            return False

    def _official_buttons_enabled(self, event: AstrMessageEvent) -> bool:
        """是否尝试发送 keyboard 按钮行。

        默认开启；按钮组件缺失（AstrBot 版本过旧）或最近一次因未授权 keyboard
        失败时自动跳过，避免每张卡片都先失败一次再降级。
        """
        if not _BUTTONS_READY:
            return False
        try:
            block_until = float(getattr(self, "_button_block_until", 0) or 0)
        except (TypeError, ValueError):
            block_until = 0.0
        if time.time() < block_until:
            return False
        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        return bool(msg_cfg.get("official_buttons", True))

    def _with_fingerprint(self, text: str) -> str:
        """给发出的文本追一段零宽产物标记。

        对方机器人（甚至另一台机器上的同款插件）收到这条消息时，靠
        `_has_link_fingerprint` 就能认出「这是同类插件的输出」而不再解析，
        这是唯一不依赖共享磁盘、不依赖框架内部信息的防回环手段。
        零宽字符不参与渲染，Markdown 卡片和纯文本都不受影响。
        """
        tr = _cfg(self._runtime_config(), "trigger", default={}) or {}
        if not tr.get("dedup_fingerprint", True):
            return text
        raw = str(text or "")
        if not raw or _has_link_fingerprint(raw):
            return raw
        return f"{raw}{_FP_TOKEN}"

    def _reply_component(self, event: AstrMessageEvent) -> Any:
        """构造出站引用组件（仅 QQ 官方机器人；适配器会转成 message_reference）。

        Reply.id 直接交给本条事件的消息 ID：官方适配器发现它不是 REFIDX_
        前缀时会回退到消息自身的 msg_idx，正好引用触发解析的那条用户消息。
        """
        if not _REPLY_READY or _ReplyComponent is None:
            return None
        try:
            if self._adapter_caps(event).get("profile") != "qq_official":
                return None
            message_id = str(
                getattr(getattr(event, "message_obj", None), "message_id", "") or ""
            ).strip()
            if not message_id:
                return None
            return _ReplyComponent(id=message_id)
        except Exception:
            return None

    def _text_result(
        self,
        event: AstrMessageEvent,
        text: str,
        *,
        markdown: Optional[bool] = None,
    ):
        """构造纯文本结果并按平台能力补 use_markdown_ 标记。

        markdown 三态：
        - None：跟随能力表与配置（官方机器人默认启用 Markdown）；
        - True：强制 Markdown（仅官方机器人实际生效，其余平台忽略该标记）；
        - False：强制纯文本（JSON 原文分片等场景，避免被 Markdown 渲染破坏）。

        官方机器人会额外带上引用组件（引用触发消息）；JSON 原文分片
        （markdown=False）不加引用，避免长文本分段时每段都带一条引用。
        """
        body = self._with_fingerprint(text)
        reply = self._reply_component(event) if markdown is not False else None
        if reply is not None:
            res = event.chain_result([reply, Plain(body)])
        else:
            res = event.plain_result(body)
        try:
            if markdown is False:
                res.use_markdown(False)
            elif markdown is True:
                res.use_markdown(True)
            elif markdown is None and self._official_markdown_enabled(event):
                res.use_markdown(True)
        except Exception:
            # 老版本 AstrBot 无 use_markdown 方法时静默忽略，保持纯文本行为
            pass
        return res

    def _official_button_rows(
        self, card_text: str = "", link_url: str = ""
    ) -> List[Any]:
        """从摘要卡片与原始链接构造 URL 按钮行（官方机器人 inline keyboard）。

        - 「原始链接」排最前；卡片里的 视频直链/原声链接/音频直链/实况链接
          等行作为附加跳转按钮（每个按钮 = 一个 URL action）；
        - 按钮文案走 _keyboard_button_label：2~3 个汉字、不带 emoji，
          避免客户端把 label 截成「播放…」、以及跳转按钮的链接图标重复；
        - 按钮分两类排版（_layout_keyboard_rows）：
          · 作品主按钮「原链接 / 原声」固定在第一行——两个都有就并排，缺原声时
            原链接单独一行；
          · 实况按钮（实况 / 实况2 …）从下一行起按每行最多 5 个均衡排
            （6 个 → 3+3，9 个 → 5+4），每行都排满且文案显示正常；
          · 没有实况按钮时沿用旧规则（≤15 个 3 个/行，16~20 个 4 个/行，
            21~25 个 5 个/行）；
        - 总行数 ≤5、每行 ≤5 个（官方文档硬上限），每个按钮的 URL
          （action data）不得超过 1024 字节，超长或非法链接直接跳过；
        - 放不进 keyboard 的链接会保留在正文里（_strip_button_covered_links 只
          删按钮已覆盖的链接），入口不会丢；
        - AstrBot 版本过旧无按钮组件时返回空列表（自动停用按钮）。
        """
        if not _BUTTONS_READY or ActionRow is None or Button is None:
            return []
        pairs: List[Tuple[str, str]] = []
        seen: set = set()
        stripped_link = (link_url or "").strip()
        if stripped_link.startswith(("http://", "https://")):
            pairs.append(("原始链接", stripped_link))
            seen.add(stripped_link)
        for line in str(card_text or "").splitlines():
            m = _BUTTON_LINK_LINE_RE.match(line)
            if not m:
                continue
            label, url = m.group(1), m.group(2).strip()
            if label in ("头像", "封面"):
                continue  # 图片字段不做跳转按钮
            if url in seen:
                continue
            seen.add(url)
            pairs.append((label[:10], url))
        labeled: List[Tuple[str, Any]] = []
        stamp = int(time.time() * 1000) % 1000000000
        for offset, (label, url) in enumerate(pairs):
            if len(url.encode("utf-8")) > 1024:
                continue
            label = _keyboard_button_label(label)
            try:
                button = Button(
                    id=f"bktools_link_{stamp}_{offset}",
                    label=label,
                    action=Button.UrlAction(url=url),
                    # 官方文档稳定可用的只有 0（灰色线框）/ 1（蓝色线框）；
                    # qqofficial 适配器把 SUCCESS 映射为 1，PRIMARY 是 3
                    # （白底红字），和卡片风格不搭。
                    style=Button.Style.SUCCESS,
                )
            except Exception as ex:
                logger.debug("构造按钮 %s 失败: %s", label, ex)
                continue
            labeled.append((label, button))
        if not labeled:
            return []
        try:
            rows = _layout_keyboard_rows(labeled)
            if not rows:
                return []
            return [ActionRow(buttons=row) for row in rows]
        except Exception as ex:
            logger.debug("构造按钮行失败: %s", ex)
            return []

    async def _cover_markdown_size(
        self, url: str, max_w: int, max_h: int
    ) -> Optional[Tuple[int, int]]:
        """探测封面真实宽高，按等比缩放给出 Markdown 展示尺寸。

        抖音/快手的封面多为 9:16 竖图，若直接写成 560x315 会被平台拉伸变形；
        这里只读前 256KB 取尺寸（PIL 解析文件头即可），失败就返回 None 走默认值。
        """
        target = str(url or "").strip()
        if not target.startswith(("http://", "https://")):
            return None
        raw = b""
        try:
            session = await self._http_client.get_session(6, "Mozilla/5.0")
            async with session.get(target, headers=headers) as resp:
                if resp.status not in (200, 206):
                    return None
                raw = await resp.content.read(262144)
        except Exception as ex:
            logger.debug("封面尺寸探测失败（按默认尺寸渲染）: %s", ex)
            return None
        try:
            import io as _io

            from PIL import Image as _PILImage

            with _PILImage.open(_io.BytesIO(raw)) as im:
                width, height = im.size
        except Exception as ex:
            logger.debug("封面尺寸解析失败（按默认尺寸渲染）: %s", ex)
            return None
        if not width or not height:
            return None
        return _fit_cover_size(int(width), int(height), int(max_w), int(max_h))

    async def _prepare_gallery_images(
        self, urls: List[str], fallback: Dict[str, str], limit: int = 60
    ) -> Tuple[List[str], List[Optional[Tuple[int, int]]]]:
        """一次请求同时拿到「可访问」与「真实宽高」，供网格按比例排版。

        两件事必须一起做：卡片里的图片要按原始比例显示（强写正方形会把 3:4
        的竖图压扁），而瘦身后的 URL 又要确认能取到（否则群里是破图）。
        这里读一次图片头就能同时判断——成功则拿到尺寸，失败则用原 URL 重试
        一次；仍失败就保留原样、尺寸留空（渲染按 4:3 兜底）。

        返回 (最终 URL 列表, 与之对齐的尺寸列表)。图片超过 limit 张时不再
        逐张探测（几十次请求不划算），全部按 4:3 排版、URL 原样使用。
        """
        items = [str(u or "").strip() for u in urls]
        if not items or len(items) > max(1, int(limit)):
            return items, []
        sem = asyncio.Semaphore(6)

        async def _one(u: str) -> Tuple[str, Optional[Tuple[int, int]]]:
            async with sem:
                size = await self._cover_markdown_size(u, 1200, 1200)
            if size:
                return u, size
            fallback_url = str(fallback.get(u, "") or "").strip()
            if fallback_url and fallback_url != u:
                logger.info("图片瘦身地址取不到，回退原 URL：%s", u[:80])
                async with sem:
                    retry = await self._cover_markdown_size(
                        fallback_url, 1200, 1200
                    )
                return fallback_url, retry
            return u, None

        results = await asyncio.gather(*[_one(u) for u in items], return_exceptions=True)
        final_urls: List[str] = []
        sizes: List[Optional[Tuple[int, int]]] = []
        for res, origin in zip(results, items):
            if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], str):
                final_urls.append(res[0])
                sizes.append(res[1] if isinstance(res[1], tuple) else None)
            else:
                final_urls.append(origin)
                sizes.append(None)
        return final_urls, sizes

    async def _gallery_markdown_sizes(
        self, urls: List[str]
    ) -> List[Optional[Tuple[int, int]]]:
        """并发探测图集图片尺寸，用于按真实宽高比排版（失败项返回 None）。

        只读每张图前 256KB 的文件头，失败不抛错：对应图片按 4:3 默认比例渲染，
        绝不会因为某张图探测失败而让整张卡片发不出去。
        """
        if not urls:
            return []
        # 卡片内图片数量不再有硬上限（几百张的图集按字节预算塞满），
        # 探测必须限流，否则一次几十个 HEAD 请求会被图床限速甚至超时。
        sem = asyncio.Semaphore(6)

        async def _probe(u: str) -> Optional[Tuple[int, int]]:
            async with sem:
                return await self._cover_markdown_size(u, 1200, 1200)

        results = await asyncio.gather(
            *[_probe(u) for u in urls],
            return_exceptions=True,
        )
        return [r if isinstance(r, tuple) else None for r in results]

    async def _resend_gallery_card_tighter(
        self,
        event: AstrMessageEvent,
        *,
        text: str,
        gallery: List[str],
        pairs: List[Tuple[str, str]],
        button_rows: List[Any],
        label: str,
        parse_token: Optional[Tuple[str, int]],
        grid_cols: int = 0,
        grid_thumb_px: int = _GALLERY_GRID_THUMB_PX,
        lead_image: bool = True,
        compact_meta: bool = False,
        keep_ratio: float = 0.5,
        max_rounds: int = 3,
    ) -> Tuple[str, List[str], List[Tuple[str, str]]]:
        """卡片被平台拒收（多为正文超预算 40034011 / 40054007）时逐级收紧重发。

        只砍图片、不动正文：每轮按 keep_ratio 递减（0.5 → 0.25 → 0.12），
        直到平台收下或轮次用尽。只在 outcome == "rejected"（平台明确拒收、
        确定没发出去）时调用，超时这种「状态不确定」的情况绝不重发，避免
        同一张作品刷出两条卡片。

        返回 (outcome, 实际发出去的图片, 实际发出去的实况组)。
        """
        ratio = max(0.1, min(1.0, keep_ratio))
        sub_gallery = list(gallery)
        sub_pairs = list(pairs)
        outcome = "rejected"
        for _ in range(max(1, int(max_rounds))):
            sub_gallery = sub_gallery[: max(1, int(len(sub_gallery) * ratio))]
            sub_pairs = sub_pairs[: max(0, int(len(sub_pairs) * ratio))]
            sizes = (
                await self._gallery_markdown_sizes(sub_gallery)
                if sub_gallery and not grid_cols
                else []
            )
            pair_sizes = (
                await self._gallery_markdown_sizes([p[0] for p in sub_pairs])
                if sub_pairs and not grid_cols
                else []
            )
            card_md = _render_player_card_md(
                text,
                cover_url="",
                buttons_enabled=bool(button_rows),
                gallery_images=sub_gallery,
                gallery_sizes=sizes,
                live_pairs=sub_pairs,
                live_pair_sizes=pair_sizes,
                grid_cols=grid_cols,
                grid_thumb_px=grid_thumb_px,
                lead_image=lead_image,
                compact_meta=compact_meta,
            )
            logger.info(
                "%s，卡片被平台拒收，收紧到 %d 图 + %d 组实况（%d 字节）后重发",
                label, len(sub_gallery), len(sub_pairs), _byte_len(card_md),
            )
            outcome = await self._send_official_card(
                event, card_md, button_rows, f"{label}（收紧重发）",
                parse_token=parse_token,
            )
            if outcome == "ok":
                return outcome, sub_gallery, sub_pairs
            if outcome != "rejected":
                break
        return outcome, [], []

    async def _send_official_card(
        self,
        event: AstrMessageEvent,
        card_md: str,
        button_rows: List[Any],
        label: str,
        parse_token: Optional[Tuple[str, int]] = None,
    ) -> str:
        """官方机器人发送 Markdown 卡片（可带按钮行），失败自动降级无按钮。

        卡片+按钮发送时，正文里只由「按钮已覆盖的链接」组成的行会被去掉，
        避免同屏出现上下两排一样的入口；按钮发送失败时降级用原卡（保留
        全部链接），保证没有 keyboard 权限时入口不丢。

        parse_token 为 None 时（如音乐解析路径）跳过停止解析检查。
        返回 _dispatch_send 的 outcome（ok/timeout/failed/rejected）。
        """
        if button_rows:
            lean_md = _strip_button_covered_links(
                card_md, _button_url_set(button_rows)
            )
            if not lean_md.strip():
                lean_md = card_md  # 卡片只有链接时不做删减，宁可重复也不发空卡
            components: List[Any] = []
            reply = self._reply_component(event)
            if reply is not None:
                components.append(reply)
            components.append(Plain(self._with_fingerprint(lean_md)))
            components.extend(button_rows)
            res = event.chain_result(components)
            try:
                res.use_markdown(True)
            except Exception:
                pass
            outcome = await self._dispatch_send(
                event, res, f"{label}（卡片+按钮）", retry_same_payload=True
            )
            if outcome == "ok" or (
                parse_token is not None and self._is_parse_cancelled(parse_token)
            ):
                return outcome
            logger.info("%s，按钮消息发送失败（多为未申请 keyboard 权限），降级为无按钮卡片", label)
            # 10 分钟内不再尝试按钮，避免每张卡片都先失败一次
            self._button_block_until = time.time() + 600
        return await self._dispatch_send(
            event,
            self._text_result(event, card_md, markdown=True),
            f"{label}（卡片）",
            retry_same_payload=True,
        )

    def _bot_identity(self, event: AstrMessageEvent) -> Tuple[str, Any]:
        name = "BKtools"
        platform = event.get_platform_name()
        sid = event.get_self_id()
        if platform not in ("wechatpadpro", "webchat", "gewechat"):
            try:
                sid = int(sid)
            except (ValueError, TypeError):
                sid = 10000
        return name, sid

    async def _maybe_opening(self, event: AstrMessageEvent) -> None:
        """发送「正在解析」提示。

        官机（走卡片的平台）过去为了「一次解析一条消息」把提示吞掉了，但用户在
        群里看不到任何反馈，长链接解析要等好几秒，观感上像没反应。现在默认照发，
        真想省掉这条提示时把 message.official_opening 关掉即可。

        同一事件只发一次：自动解析会在短链展开（网络请求）前先提示，后续
        _reply_* 里再调用时直接跳过，避免重复。
        """
        if getattr(event, "_bktools_opening_sent", False):
            return
        msg = _cfg(self._runtime_config(), "message", default={}) or {}
        if not msg.get("opening_enable"):
            return
        if self._output_style(event) == "card" and not bool(
            msg.get("official_opening", True)
        ):
            return
        text = (msg.get("opening_text") or "").strip()
        if not text:
            return
        # 统一前缀，避免用户在配置里重复维护
        prefix = "BkTools："
        if not text.lower().startswith(prefix.lower()):
            text = prefix + text
        # 官方机器人会把这条提示也做成引用回复（引用触发解析的消息）
        await event.send(self._text_result(event, text))
        try:
            setattr(event, "_bktools_opening_sent", True)
        except Exception:
            pass

    # ── 小红书解析结果私聊投递 ─────────────────────────────────────────────
    def _xhs_private_config(self) -> Tuple[bool, str, str, bool]:
        """读取小红书私聊投递配置：enabled / format / group_notice / fallback。

        format:
        - media（默认）：文案文本 + 图片原图 + 视频下载后作为文件附件；
        - attachment：全部详情写成 .txt 附件；
        - detail：按原版式（文本/卡片/合并转发）直接私聊。
        """
        # 新配置节 xhs_private 为唯一入口；旧键 message.xhs_private_* 仅作兼容读取，
        # 避免已部署配置升级后失效。
        root = self._runtime_config()
        xhs_cfg = _cfg(root, "xhs_private", default=None)
        msg_cfg = _cfg(root, "message", default={}) or {}
        if not isinstance(xhs_cfg, dict):
            xhs_cfg = {}
        if "enable" in xhs_cfg:
            enabled = bool(xhs_cfg.get("enable", False))
        else:
            enabled = bool(msg_cfg.get("xhs_private_delivery", False))
        raw_fmt = xhs_cfg.get("format") or msg_cfg.get("xhs_private_format", "media")
        fmt = str(raw_fmt or "media").strip().lower()
        if fmt not in ("media", "attachment", "detail"):
            fmt = "media"
        raw_notice = xhs_cfg.get("group_notice")
        if raw_notice is None:
            raw_notice = msg_cfg.get("xhs_private_group_notice", None)
        notice = _XHS_PRIVATE_DEFAULT_NOTICE if raw_notice is None else str(raw_notice)
        if "fallback_group" in xhs_cfg:
            fallback = bool(xhs_cfg.get("fallback_group", False))
        else:
            fallback = bool(msg_cfg.get("xhs_private_fallback_group", False))
        return enabled, fmt, notice, fallback

    def _format_xhs_group_notice(self, notice: str, event: AstrMessageEvent) -> str:
        text = str(notice or "")
        if "{user}" in text:
            text = text.replace("{user}", self._event_nickname(event) or "")
        return text.strip()

    def _private_target_for_event(self, event: AstrMessageEvent) -> Tuple[str, str]:
        """推导发送者的私聊目标 ID 与 unified_msg_origin（platform_id:FriendMessage:id）。"""
        sender = self._event_sender_id(event)
        if not sender or sender in ("unknown", "0"):
            raise ValueError("无法确定私聊目标用户 ID")
        platform_id = ""
        getter = getattr(event, "get_platform_id", None)
        if callable(getter):
            try:
                platform_id = str(getter() or "").strip()
            except Exception:
                platform_id = ""
        if not platform_id:
            meta = getattr(event, "platform_meta", None)
            platform_id = str(getattr(meta, "id", "") or "").strip()
        if not platform_id:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            platform_id = umo.split(":", 1)[0].strip() if umo else ""
        if not platform_id:
            raise ValueError("无法确定平台实例 ID（platform_meta.id 为空）")
        target = sender
        target_src = "sender_id"
        message_obj = getattr(event, "message_obj", None)
        raw = getattr(message_obj, "raw_message", None)
        author = getattr(raw, "author", None) if raw is not None else None
        for obj in (author, getattr(message_obj, "sender", None)):
            if obj is None:
                continue
            try:
                val = obj.get("user_openid") if isinstance(obj, dict) else getattr(obj, "user_openid", None)
            except Exception:
                val = None
            if isinstance(val, str) and val.strip():
                target = val.strip()
                target_src = "user_openid"
                break
        try:
            mtype = event.get_message_type()
            mtype_val = getattr(mtype, "value", str(mtype))
        except Exception:
            mtype_val = ""
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        if mtype_val == "FriendMessage" and umo:
            target_umo = umo
        else:
            target_umo = f"{platform_id}:FriendMessage:{target}"
        logger.info(
            "小红书私聊目标解析：platform=%s，sender=%s，target=%s（来源=%s），umo=%s",
            platform_id, sender, target, target_src, target_umo,
        )
        return target, target_umo

    async def _send_private_via_onebot(
        self, event: AstrMessageEvent, result: Any, target_id: str
    ) -> bool:
        """OneBot 兜底：直接 call_action send_private_msg（群临时会话/好友均可）。"""
        bot = getattr(event, "bot", None)
        call_action = getattr(bot, "call_action", None)
        if not callable(call_action):
            return False
        tid = str(target_id or "").strip()
        if not tid.isdigit():
            return False
        segments = _message_result_to_onebot_segments(result)
        if not segments:
            return False
        await call_action("send_private_msg", user_id=int(tid), message=segments)
        logger.info("小红书解析结果已通过 OneBot send_private_msg 私聊发送：target=%s", tid)
        return True

    async def _send_private_result(
        self,
        event: AstrMessageEvent,
        result: Any,
        *,
        target_id: Optional[str] = None,
        target_umo: Optional[str] = None,
        source_link: str = "",
    ) -> bool:
        """把一条发送结果投递到私聊：优先 AstrBot context.send_message，再 OneBot 兜底。"""
        if not target_id or not target_umo:
            tid, tumo = self._private_target_for_event(event)
            target_id = target_id or tid
            target_umo = target_umo or tumo
        errors: List[Exception] = []
        ctx = getattr(self, "context", None)
        ctx_send = getattr(ctx, "send_message", None) if ctx is not None else None
        if callable(ctx_send):
            try:
                ret = await ctx_send(target_umo, result)
                if ret is not False:
                    logger.info("小红书解析结果已私聊发送：target=%s", target_id)
                    return True
                errors.append(RuntimeError("context.send_message 返回 False（未找到匹配平台）"))
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                errors.append(ex)
        try:
            if await self._send_private_via_onebot(event, result, target_id):
                return True
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            errors.append(ex)
        if errors:
            raise errors[-1]
        raise RuntimeError("当前平台不支持主动私聊发送")

    async def _send_group_notice(self, event: AstrMessageEvent, text: str) -> None:
        text = str(text or "").strip()
        if not text:
            return
        try:
            await event.send(event.plain_result(text))
        except Exception as ex:
            logger.warning("群内私聊发送提示发送失败: %s", ex)

    async def _send_xhs_private_attachment(
        self, proxy: _XhsPrivateDeliveryEvent
    ) -> bool:
        """把小红书详情写成一个 .txt 附件投递到发送者私聊。

        失败时依次尝试：OneBot upload_private_file → context 发送 File 组件 →
        纯文本私聊 →（允许回退时）原会话文件/文本发送。
        """
        body = proxy.buffered_text
        if not body:
            return False
        original = proxy.original_event
        link = (proxy.source_link or "").strip()
        stamp = time.strftime("%Y%m%d_%H%M%S")
        fname = f"BKtools_小红书详情_{stamp}_{os.getpid() % 10000}.txt"
        header = "【小红书解析详情】\n"
        if link:
            header += f"原始链接：{link}\n"
        header += f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        header += "=" * 32 + "\n"
        content = header + body + "\n"
        data = content.encode("utf-8-sig")

        batch_cfg = _cfg(self._runtime_config(), "batch_output", default={}) or {}
        transport = str(batch_cfg.get("file_transport", "auto") or "auto").strip().lower()
        if transport not in ("auto", "base64", "path"):
            transport = "auto"

        fdir = os.path.join(tempfile.gettempdir(), "bktools_private")
        fpath = ""
        try:
            os.makedirs(fdir, exist_ok=True)
            fpath = os.path.join(fdir, fname)
            with open(fpath, "wb") as fh:
                fh.write(data)
        except OSError as ex:
            logger.warning("写小红书详情附件失败: %s", ex)
            fpath = ""

        ok = False
        try:
            # 1) OneBot upload_private_file（base64 传输可跨容器）
            if fpath:
                try:
                    ok = await self._upload_file_via_onebot(
                        proxy, fpath, fname, data, "小红书详情附件", transport=transport
                    )
                except Exception as ex:
                    logger.warning("小红书私聊附件 OneBot 上传异常: %s", ex)
            # 2) AstrBot 主动消息通道发送 File 组件
            if not ok and fpath:
                try:
                    file_result = original.chain_result([File(name=fname, file=fpath)])
                    await self._send_private_result(
                        original, file_result,
                        target_id=proxy.target_id, target_umo=proxy.target_umo,
                        source_link=link,
                    )
                    ok = True
                except Exception as ex:
                    logger.warning("小红书私聊附件发送失败: %s", ex)
            # 3) 纯文本私聊兜底（附件不可用时至少让详情送达）
            if not ok:
                try:
                    await self._send_private_result(
                        original, original.plain_result(content),
                        target_id=proxy.target_id, target_umo=proxy.target_umo,
                        source_link=link,
                    )
                    ok = True
                except Exception as ex:
                    logger.warning("小红书私聊附件文本兜底也失败: %s", ex)
            if ok:
                logger.info(
                    "小红书解析详情附件已私聊发送：target=%s，%d 字节",
                    proxy.target_id, len(data),
                )
                return True
            if not proxy._fallback_group:
                return False

            # 4) 回退到触发解析的原会话
            logger.warning("小红书私聊附件发送失败，按配置回退到原会话发送")
            try:
                group_id = self._event_group_id(original)
                gok = False
                if fpath and group_id:
                    try:
                        gok = await self._upload_file_via_onebot(
                            original, fpath, fname, data,
                            "小红书详情附件（回退）", transport=transport,
                        )
                    except Exception as ex:
                        logger.warning("小红书详情附件群文件回退失败: %s", ex)
                if not gok and fpath:
                    try:
                        await original.send(
                            original.chain_result([File(name=fname, file=fpath)])
                        )
                        gok = True
                    except Exception as ex:
                        logger.warning("小红书详情附件原会话文件发送失败: %s", ex)
                if not gok:
                    await original.send(original.plain_result(content))
                    gok = True
                if gok:
                    proxy.fell_back_to_group = True
                    return False
            except Exception as ex:
                logger.warning("小红书详情附件回退发送也失败: %s", ex)
            return False
        finally:
            if fpath:
                try:
                    os.remove(fpath)
                except OSError:
                    pass

    async def _send_xhs_private_media(
        self, proxy: _XhsPrivateDeliveryEvent
    ) -> bool:
        """媒体模式：文本一条 → 图片逐张 → 视频下载后以文件附件上传私聊。

        视频不在私聊里发链接，统一由服务器下载到临时文件再走
        `upload_private_file`（base64/共享卷）或 File 组件投递；图片直接以
        Image 组件发送原图。任何一段失败且允许回退时，只把失败的那一段
        发回原会话，已成功的不重复发。
        """
        comps = list(proxy.media_components)
        if not comps:
            return False
        original = proxy.original_event
        link = (proxy.source_link or "").strip()
        text_parts: List[str] = []
        images: List[Any] = []
        videos: List[Any] = []
        others: List[Any] = []
        for comp in comps:
            kind = str(getattr(comp, "_bktools_media_kind", "") or "")
            if not kind:
                if isinstance(comp, Plain):
                    kind = "text"
                elif isinstance(comp, Image):
                    kind = "image"
                elif isinstance(comp, Video):
                    kind = "video"
            if kind == "text":
                t = str(getattr(comp, "text", "") or "").strip()
                if t:
                    text_parts.append(t)
            elif kind == "image":
                images.append(comp)
            elif kind == "video":
                videos.append(comp)
            else:
                others.append(comp)

        batch_cfg = _cfg(self._runtime_config(), "batch_output", default={}) or {}
        transport = str(batch_cfg.get("file_transport", "auto") or "auto").strip().lower()
        if transport not in ("auto", "base64", "path"):
            transport = "auto"

        delivered = 0
        failed = 0

        async def _deliver(result: Any, label: str) -> bool:
            nonlocal delivered, failed
            try:
                await self._send_private_result(
                    original, result,
                    target_id=proxy.target_id, target_umo=proxy.target_umo,
                    source_link=link,
                )
                delivered += 1
                return True
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                failed += 1
                logger.warning("小红书%s私聊发送失败: %s", label, ex)
                if proxy._fallback_group:
                    try:
                        await original.send(result)
                        proxy.fell_back_to_group = True
                    except Exception as ex2:
                        logger.warning("小红书%s回退原会话发送失败: %s", label, ex2)
                return False

        # 1) 文案：标题/作者/正文合并成一条文本先发；媒体已直接送达，
        #    去掉原始链接与媒体直链/头像等 URL 行，避免群里/私聊里的链接风控。
        if text_parts:
            joined = "\n".join(text_parts)
            drop_prefixes = (
                "原始链接：", "原始链接:",
                "视频直链：", "视频直链:",
                "实况链接",
                "原声链接：", "原声链接:",
                "头像：", "头像:",
            )
            joined = "\n".join(
                ln for ln in joined.splitlines()
                if not ln.strip().startswith(drop_prefixes)
            ).strip()
            if joined:
                await _deliver(original.plain_result(joined), "文案")

        # 2) 图片：先由服务器带 Referer/浏览器 UA 下载到临时文件再发本地图，
        #    避免 QQ 官方适配器直接拉 xhscdn 时缺 Referer 被 403；
        #    下载失败再退回原 URL 图片组件（OneBot 等适配器可自行下载）。
        for idx, comp in enumerate(images, 1):
            url = _image_public_url(comp) or _safe_component_url(comp)
            ok = False
            tmp = ""
            if url:
                try:
                    tmp = await _download_image_file(url) or ""
                    if tmp:
                        local = _make_local_image_node(tmp)
                        if local is not None:
                            ok = await _deliver(original.chain_result([local]), f"图片({idx})")
                        if ok:
                            logger.info("小红书图片(%d)已下载并私聊发送: %s", idx, url)
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    logger.warning("小红书图片下载/私聊发送失败: %s", ex)
                finally:
                    if tmp:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
            if not ok:
                await _deliver(original.chain_result([comp]), f"图片({idx})")

        # 3) 视频：服务器下载后作为文件附件上传，失败再退化为 Video 组件
        for idx, comp in enumerate(videos, 1):
            url = _image_public_url(comp) or _safe_component_url(comp)
            sent = False
            tmp = ""
            if url:
                try:
                    tmp = await _download_video(url) or ""
                    if tmp:
                        with open(tmp, "rb") as fh:
                            blob = fh.read()
                        stamp = time.strftime("%Y%m%d_%H%M%S")
                        fname = f"小红书视频_{stamp}_{idx}.mp4"
                        sent = await self._upload_file_via_onebot(
                            proxy, tmp, fname, blob, "小红书视频附件",
                            transport=transport, max_mb_override=64,
                        )
                        if sent:
                            delivered += 1
                        else:
                            # OneBot 不可用（QQ 官方机器人等）：用 File 组件经
                            # 主动消息通道把服务器上的视频作为文件附件上传。
                            try:
                                fresult = original.chain_result(
                                    [File(name=fname, file=tmp)]
                                )
                                await self._send_private_result(
                                    original, fresult,
                                    target_id=proxy.target_id,
                                    target_umo=proxy.target_umo,
                                    source_link=link,
                                )
                                delivered += 1
                                sent = True
                            except asyncio.CancelledError:
                                raise
                            except Exception as ex:
                                logger.warning("小红书视频文件附件私聊发送失败: %s", ex)
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    logger.warning("小红书视频下载/上传失败: %s", ex)
                finally:
                    if tmp:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
            if not sent:
                await _deliver(original.chain_result([comp]), f"视频({idx})")

        # 4) 其他组件（音频/文件/按钮等）按组件逐条发
        for comp in others:
            await _deliver(original.chain_result([comp]), "组件")

        if failed:
            proxy.had_failure = True
        if delivered:
            logger.info(
                "小红书解析结果已私聊投递：target=%s，文本 %d 段，图片 %d 张，视频 %d 个，成功 %d 项，失败 %d 项",
                proxy.target_id, len(text_parts), len(images), len(videos), delivered, failed,
            )
        return delivered > 0

    @staticmethod
    def _loads_response_json(raw: bytes, preview_encoding: str = "utf-8") -> Dict[str, Any]:
        """解析接口 JSON；去除 UTF-8 BOM（部分 PHP 会在正文前输出 ﻿）。"""
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode(preview_encoding, errors="replace")
            text = text.lstrip("\ufeff\u200b").strip()
        else:
            text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"非 JSON 响应: {text[:200]}…") from e

    @staticmethod
    def _parse_headers_config(raw: Any) -> Dict[str, str]:
        """把 headers 配置解析为请求头字典。

        兼容两种形态：dict（旧版/直接配置）或 JSON 文本（WebUI 文本编辑器，
        如 {"Authorization": "Bearer xxx"}）；非法内容返回空字典并记日志。
        """
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if v is not None}
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return {}
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, TypeError) as ex:
                logger.warning("自定义请求头 JSON 解析失败，已忽略: %s（%s）", text[:80], ex)
                return {}
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items() if v is not None}
            logger.warning("自定义请求头配置格式错误（应为 JSON 对象），已忽略: %s", text[:80])
        return {}

    def _merged_request_headers(self, *sections: str) -> Dict[str, str]:
        """合并自定义请求头：全局 http.headers + 各接口节 headers（后者覆盖前者）。

        各节内配置为 JSON 文本或字典，形如 {"Authorization": "Bearer xxx", ...}。
        """
        merged: Dict[str, str] = {}
        global_headers = _cfg(self._runtime_config(), "http", "headers", default={}) or {}
        merged.update(self._parse_headers_config(global_headers))
        for section in sections:
            sec_headers = _cfg(self._runtime_config(), section, "headers", default={}) or {}
            merged.update(self._parse_headers_config(sec_headers))
        return merged

    async def _session_get_json(
        self,
        session: aiohttp.ClientSession,
        url: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        return await self._request_json("GET", url, headers=headers)

    async def _session_post_form(
        self,
        session: aiohttp.ClientSession,
        url: str,
        data: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        return await self._request_json("POST", url, data=data, headers=headers)

    async def _request_json(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        timeout_sec, ua = self._http_cfg()
        reliability = self._http_reliability_cfg()
        limits = self._runtime_limits_cfg()
        merged_headers = self._merged_request_headers()
        if headers:
            merged_headers.update({str(k): str(v) for k, v in headers.items()})
        raw = await self._http_client.request_bytes(
            method,
            url,
            headers=merged_headers or None,
            timeout_sec=timeout_sec,
            user_agent=ua,
            max_response_bytes=max(
                64 * 1024,
                int(limits.get("max_api_response_bytes", 5 * 1024 * 1024) or 0),
            ),
            retries=max(0, min(int(reliability.get("retry_count", 2) or 0), 5)),
            backoff_sec=max(
                0.0, min(float(reliability.get("retry_backoff_ms", 500) or 0) / 1000, 10.0)
            ),
            circuit_threshold=max(
                1, min(int(reliability.get("circuit_failure_threshold", 5) or 5), 20)
            ),
            circuit_recovery_sec=max(
                5, min(int(reliability.get("circuit_recovery_sec", 60) or 60), 3600)
            ),
            **kwargs,
        )
        return self._loads_response_json(raw)

    async def _resolve_url_redirect(self, url: str, timeout_sec: int = 6) -> str:
        """仅展开受支持平台的公网 HTTP(S) 短链接。

        小红书短链常跳到 ``/login?redirectPath=<笔记地址>``，这里统一还原成
        真实笔记页，避免把登录页地址交给解析接口。

        只对已知短链域名发请求；长链/音乐/主页地址本身带作品 ID，直接返回。
        用单次 GET 跟随跳转（不读正文）：HEAD 在部分短链上不返回跳转，
        先 HEAD 再 GET 会白白多一次往返。
        """
        u = (url or "").strip()
        if (
            not u
            or not _supported_share_url(u)
            or not _needs_short_link_resolve(u)
        ):
            return u
        _, ua = self._http_cfg()
        try:
            safe_url = await _validate_public_http_url(u)
            session = await self._http_client.get_session(timeout_sec, ua)
            async with session.get(
                safe_url, allow_redirects=True, max_redirects=5
            ) as resp:
                final_u = str(resp.url)
                if final_u:
                    return _xhs_unwrap_share_url(final_u)
        except Exception as ex:
            logger.debug("安全展开短链接 GET 失败: %s", ex)
        return u

    def _base_short_video_cfg(self) -> Dict[str, Any]:
        """🌐 总解析接口配置（short_video 节），作为所有平台接口的字段底座。"""
        base_raw = _cfg(self._runtime_config(), "short_video", default={}) or {}
        base: Dict[str, Any] = dict(base_raw) if isinstance(base_raw, dict) else {}
        for marker in (
            "_xhs_override", "_endpoint_override", "_endpoint_name",
            "_endpoint_platform", "_endpoint_priority", "_next_on_failure",
            "_endpoint_headers",
        ):
            base.pop(marker, None)
        base["_header_sections"] = ("short_video",)
        base["_next_on_failure"] = False
        return base

    @staticmethod
    def _parse_endpoint_overrides(raw: Any) -> Dict[str, Any]:
        """解析平台接口的字段映射覆盖 JSON；非法内容忽略并保留总接口映射。"""
        if isinstance(raw, dict):
            data: Any = raw
        elif isinstance(raw, str) and raw.strip():
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("平台接口字段映射 JSON 无效，已忽略: %s", raw[:80])
                return {}
        else:
            return {}
        if not isinstance(data, dict):
            logger.warning("平台接口字段映射必须是 JSON 对象，已忽略")
            return {}
        protected = {
            "name", "enable", "platform", "endpoint", "priority", "unique",
            "fallback_to_global", "headers", "request_method", "url_param_name",
        }
        return {str(k): v for k, v in data.items() if str(k) not in protected}

    def _parse_endpoint_entries(
        self, config: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """读取并归一化 🧩 平台专属接口列表（无效条目直接跳过）。"""
        raw = _cfg(config or self._runtime_config(), "parse_endpoints", default=[]) or []
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            return []
        entries: List[Dict[str, Any]] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            if not bool(item.get("enable", True)):
                continue
            endpoint = str(item.get("endpoint") or "").strip()
            parsed = urlparse(endpoint)
            if not (
                endpoint
                and parsed.scheme in {"http", "https"}
                and parsed.hostname
            ):
                if endpoint:
                    logger.warning("平台接口「%s」地址无效，已跳过: %s",
                                   item.get("name") or index + 1, endpoint[:120])
                continue
            platform = str(item.get("platform") or "any").strip().lower()
            if platform not in _PARSE_PLATFORMS:
                logger.warning("平台接口「%s」平台标识未知（%s），按 any 处理",
                               item.get("name") or index + 1, platform)
                platform = "any"
            try:
                raw_priority = item.get("priority", 10)
                if raw_priority is None or str(raw_priority).strip() == "":
                    raw_priority = 10
                priority = int(raw_priority)
            except (TypeError, ValueError):
                priority = 10
            method = str(item.get("request_method") or "").strip().upper()
            entries.append({
                "index": index,
                "name": str(item.get("name") or "").strip() or f"接口{index + 1}",
                "platform": platform,
                "endpoint": endpoint,
                "priority": max(0, min(priority, 10000)),
                "fallback": bool(item.get("fallback_to_global", True)),
                "unique": bool(item.get("unique", False)),
                "request_method": method if method in {"GET", "POST"} else "",
                "url_param_name": str(item.get("url_param_name") or "").strip(),
                "headers": self._parse_headers_config(item.get("headers") or {}),
                "override": self._parse_endpoint_overrides(item.get("override_json")),
            })
        return entries

    def _endpoint_cfg(
        self, base: Dict[str, Any], entry: Dict[str, Any]
    ) -> Dict[str, Any]:
        """把一条平台接口叠加到总解析接口配置上，带路由标记便于日志/诊断。"""
        merged = dict(base)
        for key, value in (entry.get("override") or {}).items():
            merged[key] = value
        if entry.get("request_method"):
            merged["request_method"] = entry["request_method"]
        if entry.get("url_param_name"):
            merged["url_param_name"] = entry["url_param_name"]
        merged["endpoint"] = entry["endpoint"]
        merged["_endpoint_override"] = True
        merged["_endpoint_name"] = entry["name"]
        merged["_endpoint_platform"] = entry["platform"]
        merged["_endpoint_priority"] = entry["priority"]
        merged["_endpoint_headers"] = dict(entry.get("headers") or {})
        merged["_header_sections"] = ("short_video",)
        merged["_next_on_failure"] = bool(entry.get("fallback"))
        return merged

    def _legacy_xhs_cfg(self, base: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """旧「📕 小红书专属解析接口」→ 隐式的小红书平台接口。"""
        xhs_raw = _cfg(self._runtime_config(), "xhs_parse", default={}) or {}
        if not isinstance(xhs_raw, dict) or not bool(xhs_raw.get("enable", False)):
            return None
        if not str(xhs_raw.get("endpoint") or "").strip():
            # 开关打开但地址没填：视为未配置，静默回落总接口
            return None
        merged = dict(base)
        for key, value in xhs_raw.items():
            if key in ("enable", "advanced_settings", "headers", "fallback_to_common"):
                continue
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            merged[key] = value
        merged["_xhs_override"] = True
        merged["_endpoint_name"] = "小红书专属接口"
        merged["_endpoint_platform"] = "xiaohongshu"
        merged["_header_sections"] = ("short_video", "xhs_parse")
        merged["_next_on_failure"] = self._xhs_fallback_enabled()
        return merged

    def _short_video_candidates(self, link: str = "") -> List[Dict[str, Any]]:
        """按链接生成接口尝试链：平台接口（按优先级/唯一性）→ 总解析接口。"""
        base = self._base_short_video_cfg()
        platform = _link_platform(link)
        matched: List[Dict[str, Any]] = []
        for entry in self._parse_endpoint_entries():
            target = entry["platform"]
            if target != "any" and target != platform:
                continue
            matched.append(entry)
        matched.sort(key=lambda e: (e["priority"], e["index"]))
        picked: List[Dict[str, Any]] = []
        seen_unique: set = set()
        for entry in matched:
            key = entry["platform"]
            if entry["unique"] and key in seen_unique:
                logger.warning(
                    "平台接口唯一性生效：%s 已由更高优先级接口接管，忽略「%s」",
                    _PARSE_PLATFORM_LABELS.get(key, key), entry["name"],
                )
                continue
            if entry["unique"]:
                seen_unique.add(key)
            picked.append(entry)
        candidates: List[Dict[str, Any]] = [
            self._endpoint_cfg(base, entry) for entry in picked
        ]
        if platform == "xiaohongshu" and not any(
            entry["platform"] == "xiaohongshu" for entry in picked
        ):
            legacy = self._legacy_xhs_cfg(base)
            if legacy:
                candidates.insert(0, legacy)
        # 总解析接口只在两种情况下进入候选链：
        # 1) 链接没有命中任何平台专属接口（总接口是唯一选择）；
        # 2) 显式打开 short_video.aggregate_fallback（默认关）。
        # 平台接口失败时默认不再「降级」到聚合接口 —— 聚合接口往往不支持
        # 该平台，只会返回「解析参数与该平台不匹配」，把真正的失败原因盖住。
        if not candidates or bool(base.get("aggregate_fallback", False)):
            candidates.append(base)
        return candidates

    def _short_video_cfg(self, link: str = "") -> Dict[str, Any]:
        """返回按链接命中的第一个接口配置（无平台配置时为总解析接口）。"""
        if not link:
            return self._base_short_video_cfg()
        candidates = self._short_video_candidates(link)
        return candidates[0] if candidates else self._base_short_video_cfg()

    @staticmethod
    def _endpoint_label(cfg_sv: Dict[str, Any]) -> str:
        if cfg_sv.get("_endpoint_name"):
            platform = cfg_sv.get("_endpoint_platform") or "any"
            return (
                f"{_PARSE_PLATFORM_LABELS.get(platform, platform)}"
                f"接口「{cfg_sv['_endpoint_name']}」"
            )
        if cfg_sv.get("_xhs_override"):
            return "小红书专属接口"
        return "总解析接口"

    def _xhs_fallback_enabled(self) -> bool:
        xhs = _cfg(self._runtime_config(), "xhs_parse", default={}) or {}
        if not isinstance(xhs, dict):
            return True
        return bool(xhs.get("fallback_to_common", True))

    async def _short_video_request(
        self, cfg_sv: Dict[str, Any], link: str
    ) -> Dict[str, Any]:
        """按给定配置发起一次接口调用，返回原始 JSON。"""
        endpoint = (cfg_sv.get("endpoint") or "").strip().rstrip("?&")
        if not endpoint:
            raise ValueError(
                "未配置小红书解析 endpoint"
                if cfg_sv.get("_xhs_override")
                else "未配置短视频 endpoint"
            )
        param = cfg_sv.get("url_param_name") or "url"
        method = (cfg_sv.get("request_method") or "GET").upper()
        # 平台接口的请求头叠加在总接口之后；旧小红书节保持原有节顺序。
        sections = tuple(cfg_sv.get("_header_sections") or ("short_video",))
        sv_headers = self._merged_request_headers(*sections)
        entry_headers = cfg_sv.get("_endpoint_headers") or {}
        if isinstance(entry_headers, dict):
            sv_headers.update(
                {str(k): str(v) for k, v in entry_headers.items() if v is not None}
            )
        if method == "POST":
            return await self._request_json(
                "POST", endpoint, headers=sv_headers, data={param: link}
            )
        q = urlencode({param: link})
        sep = "&" if "?" in endpoint else "?"
        return await self._request_json("GET", f"{endpoint}{sep}{q}", headers=sv_headers)

    @staticmethod
    def _short_video_data(
        cfg_sv: Dict[str, Any], j: Dict[str, Any]
    ) -> Dict[str, Any]:
        """按配置校验业务码并取出作品数据对象。"""
        path_root = (cfg_sv.get("path_data_root") or "data").strip() or "data"
        data = get_path(j, path_root)
        if not isinstance(data, dict):
            data = {}
        ok = _parse_success_codes(str(cfg_sv.get("success_codes", "200")))
        if not _code_ok(j, cfg_sv.get("path_code") or "code", ok):
            # 业务失败：透传接口 msg；msg 缺失时给可读兜底，不暴露原始响应码
            msg = str(get_path(j, cfg_sv.get("path_msg") or "msg") or "").strip()
            raise ValueError(msg or "接口未返回有效内容")
        return data

    async def _fetch_short_video(
        self, link: str
    ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        """抓取作品数据，返回 (原始 JSON, 作品数据, 实际生效的字段映射配置)。

        按链接走接口路由链：平台专属接口（优先级升序、同平台唯一）→ 失败按
        ``fallback_to_global`` 逐级降级 → 最后落到总解析接口（short_video）。
        每次切换接口都会同步切换字段映射，避免两套接口路径不同读空数据。
        """
        candidates = self._short_video_candidates(link)
        if not candidates:
            raise ValueError("未配置短视频 endpoint")
        first = candidates[0]
        if first.get("_endpoint_override") or first.get("_xhs_override"):
            logger.info(
                "解析接口命中：平台=%s，接口=%s，优先级=%s，候选链=%d",
                _PARSE_PLATFORM_LABELS.get(
                    _link_platform(link) or "any", _link_platform(link) or "any"
                ),
                self._endpoint_label(first),
                first.get("_endpoint_priority", "-"),
                len(candidates),
            )
        last_exc: Optional[Exception] = None
        attempts: List[Tuple[str, str, Exception]] = []
        for index, cfg_sv in enumerate(candidates):
            try:
                j = await self._short_video_request(cfg_sv, link)
                return j, self._short_video_data(cfg_sv, j), cfg_sv
            except Exception as ex:
                last_exc = ex
                attempts.append(
                    (
                        self._endpoint_label(cfg_sv),
                        str(cfg_sv.get("endpoint") or ""),
                        ex,
                    )
                )
                if not bool(cfg_sv.get("_next_on_failure")):
                    if len(attempts) > 1:
                        raise ParseRouteError(attempts) from ex
                    raise
                nxt = candidates[index + 1] if index + 1 < len(candidates) else None
                logger.warning(
                    "接口不可用（%s：%s），降级到%s: %s",
                    self._endpoint_label(cfg_sv),
                    ex,
                    self._endpoint_label(nxt) if nxt else "无可用接口",
                    link,
                )
        if last_exc is not None:
            if len(attempts) > 1:
                raise ParseRouteError(attempts) from last_exc
            raise last_exc
        raise ValueError("未配置短视频 endpoint")

    def _format_short_video_text(
        self,
        cfg_sv: Dict[str, Any],
        data: Any,
        j: Dict[str, Any],
        *,
        include_video_line: bool = True,
        include_live_line: bool = False,
        show_extended: bool = True,
        avatar_url: str = "",
    ) -> str:
        lines: List[str] = []
        title = _rel_data(data, cfg_sv.get("path_title") or "title", j) or ""
        desc = _rel_data(data, cfg_sv.get("path_desc") or "desc", j) or ""
        typ = _normalize_resource_type(_rel_data(data, cfg_sv.get("path_type") or "type", j))
        an = _rel_data(data, cfg_sv.get("path_author_name") or "author.name", j) or ""
        vurl = _first_video_url(data, cfg_sv, j)

        imgs = _rel_data(data, cfg_sv.get("path_images_list") or "images", j)
        img_count = len(imgs) if isinstance(imgs, list) else 0
        live_count = len(_live_photo_items(data, cfg_sv, j))
        live_img_count = len(_live_photo_images(data, cfg_sv, j))
        # 接口未给出 type 时按实际载荷推断，保证卡片信息完整
        if not typ:
            if live_count:
                typ = "live"
            elif img_count:
                typ = "image"
            elif vurl:
                typ = "video"

        # 视频类元信息（统一契约：图集/实况的 duration/size/quality 为空或 null）
        is_video_like = typ == "video" or bool(vurl)
        duration_s = ""
        size_label = ""
        quality_s = ""
        if show_extended and is_video_like:
            duration_s = _format_duration(
                _rel_data(data, cfg_sv.get("path_duration") or "duration", j)
            )
            size_label = _format_size_label(
                _rel_data(data, cfg_sv.get("path_size") or "size", j)
            )
            if not size_label:
                # size 缺失/为 0 时，退回接口给出的 size_label（契约允许为空串）
                provided = str(
                    _rel_data(data, cfg_sv.get("path_size_label") or "size_label", j) or ""
                ).strip()
                if provided:
                    size_label = provided
            quality_s = str(
                _rel_data(data, cfg_sv.get("path_quality") or "quality", j) or ""
            ).strip()

        # 互动统计：不同接口可能放在 `extra.statistics`（当前后端就是这个）、
        # 顶层 `statistics` 或 `extra` 直挂；0 或缺失由 _format_count 自动省略。
        stat_values: List[Tuple[str, str]] = []
        if show_extended and is_video_like:
            stats_obj: Any = {}
            for stat_path in ("extra.statistics", "statistics", "extra.stats", "stats"):
                candidate = _rel_data(data, stat_path, j)
                if isinstance(candidate, dict) and candidate:
                    stats_obj = candidate
                    break
            if not stats_obj:
                extra_obj = _rel_data(data, "extra", j)
                if isinstance(extra_obj, dict) and any(
                    key in extra_obj
                    for key in (
                        "play_count", "digg_count", "comment_count",
                        "collect_count", "share_count",
                    )
                ):
                    stats_obj = extra_obj
            if isinstance(stats_obj, dict):
                for stat_label, stat_key in (
                    ("播放量", "play_count"),
                    ("点赞", "digg_count"),
                    ("评论", "comment_count"),
                    ("收藏", "collect_count"),
                    ("分享", "share_count"),
                ):
                    stat_text = _format_count(stats_obj.get(stat_key))
                    if stat_text:
                        stat_values.append((stat_label, stat_text))

        tags: List[str] = _collect_tags(data, cfg_sv, j) if show_extended else []

        if title:
            lines.append(f"标题：{title}")
        if typ:
            lines.append(f"类型：{_RESOURCE_TYPE_LABELS.get(typ, typ)}")
        if an:
            lines.append(f"作者：{an}")
        if avatar_url:
            # 官方机器人播放器卡片会把这一行渲染成作者名下的小头像
            lines.append(f"头像：{avatar_url}")
        if duration_s:
            lines.append(f"时长：{duration_s}")
        if size_label:
            lines.append(f"大小：{size_label}")
        if quality_s:
            lines.append(f"画质：{quality_s}")
        for stat_label, stat_text in stat_values:
            lines.append(f"{stat_label}：{stat_text}")
        if img_count:
            lines.append(f"图集：共 {img_count} 张")
        if live_count:
            lines.append(f"实况：共 {live_count} 个")
            if live_img_count:
                lines.append(f"实况封面：共 {live_img_count} 张")
        if tags:
            lines.append("标签：" + " ".join(f"#{t}" for t in tags))
        if desc and str(desc) != str(title):
            lines.append(f"简介：{desc}")
        if vurl and include_video_line:
            lines.append(f"视频直链：{vurl}")
        if include_live_line:
            # 实况只有封面图 + 短视频片段，卡片里没有可点的播放入口；
            # 这里给出实况直链，渲染时成为「🎞 播放实况」链接/按钮。
            live_links = _live_photo_videos(data, cfg_sv, j)
            for index, live_url in enumerate(live_links[:_MAX_LIVE_LINKS]):
                label = "实况链接" if index == 0 else f"实况链接{index + 1}"
                lines.append(f"{label}：{live_url}")
        mt = _rel_data(data, cfg_sv.get("path_music_title") or "music.title", j) or ""
        ma = _rel_data(data, cfg_sv.get("path_music_author") or "music.author", j) or ""
        mu = _first_music_url(cfg_sv, data, j)
        if mt or ma or mu:
            parts = [x for x in (str(mt) if mt else "", str(ma) if ma else "") if x]
            lines.append("原声：" + " / ".join(parts))
            if mu:
                lines.append(f"原声链接：{mu}")
            else:
                # 有原声信息但没有直链：多为接口本次响应缺字段（缓存/字段改名），
                # 打出实际字段名便于判断是改配置还是等上游修复
                music_obj = _rel_data(data, "music", j)
                if isinstance(music_obj, dict):
                    keys = ",".join(sorted(str(k) for k in music_obj.keys())[:10])
                else:
                    keys = type(music_obj).__name__
                logger.info(
                    "短视频原声缺少直链（music 字段=%s）：本次响应没有可用的音乐直链，"
                    "卡片不会显示「播放原声」；如接口字段改名可在"
                    "「背景音乐直链字段路径」中指定。",
                    keys or "空对象",
                )
        if show_extended and is_video_like:
            published = _format_publish_time(
                _rel_data(data, cfg_sv.get("path_create_time") or "create_time", j),
                _rel_data(data, cfg_sv.get("path_publish_time") or "publish_time", j),
            )
            if published:
                lines.append(f"发布时间：{published}")
        return "\n".join(lines) if lines else "（无文本信息）"

    async def _normalize_share_link(self, link: str) -> str:
        """请求接口前展开受支持的短链，并规范小红书域名。

        小红书短链会跳到登录页，必须还原成笔记地址；B站 b23.tv / bili2233.cn /
        bili.im 短链则展开成 ``/video/BV...`` 长链，接口识别更稳定，去重键也能和
        用户随后发送的长链对上。展开失败时保留原链接，交给接口自己处理。
        """
        original = (link or "").strip()
        u = _xhs_canonical_note_url(original)
        if u != original:
            logger.info("小红书笔记域名已规范为 xiaohongshu.com: %s", u)
        if not u:
            return u

        if _is_xhs_url(u) and not _is_xhs_note_url(u):
            try:
                resolved = await self._resolve_url_redirect(u)
            except Exception as ex:
                logger.debug("小红书短链展开失败，按原链接请求: %s（%s）", u, ex)
                return u
            # 幂等：_resolve_url_redirect 已还原过登录页，这里兜住其它展开实现
            resolved = _xhs_unwrap_share_url(resolved)
            resolved = _xhs_canonical_note_url(resolved)
            if _is_xhs_note_url(resolved):
                if resolved != u:
                    logger.info("小红书短链已还原为笔记地址: %s -> %s", u, resolved)
                return resolved
            return u

        if _link_platform(u) == "bilibili" and _needs_short_link_resolve(u):
            try:
                resolved = await self._resolve_url_redirect(u)
            except Exception as ex:
                logger.debug("B站短链展开失败，按原链接请求: %s（%s）", u, ex)
                return u
            if resolved and resolved != u and _link_platform(resolved) == "bilibili":
                logger.info("B站短链已展开: %s -> %s", u, resolved)
                return resolved
        return u

    @_tracked_parse
    async def _reply_short_video(self, event: AstrMessageEvent, link: str) -> None:
        """短视频解析入口：小红书可按配置改走私聊投递。

        - 群聊命中 xhs_private_delivery：解析结果发到发送者私聊，群内只发提示；
        - 私聊解析：detail 模式照常直接发，attachment 模式也走详情附件；
        - 非小红书链接、功能关闭、或已经处于私聊代理事件内时直接走原流程。
        """
        if getattr(event, "_bktools_xhs_private_proxy", False):
            await self._reply_short_video_core(event, link)
            return
        try:
            is_xhs = _is_xhs_url(link)
        except Exception:
            is_xhs = False
        enabled, fmt, notice, fallback = self._xhs_private_config()
        if not enabled or not is_xhs:
            await self._reply_short_video_core(event, link)
            return
        group_id = self._event_group_id(event)
        if not group_id and fmt not in ("media", "attachment"):
            await self._reply_short_video_core(event, link)
            return
        try:
            target_id, target_umo = self._private_target_for_event(event)
        except Exception as ex:
            logger.warning("小红书私聊投递目标解析失败，按普通流程发送: %s", ex)
            await self._reply_short_video_core(event, link)
            return

        proxy = _XhsPrivateDeliveryEvent(
            self,
            event,
            attachment=(fmt == "attachment"),
            media=(fmt == "media"),
            fallback_group=fallback,
            target_id=target_id,
            target_umo=target_umo,
            source_link=link,
        )
        if group_id:
            # 群内保留「正在解析」提示（自动解析可能在展开短链前已发过，同一事件不重复）
            await self._maybe_opening(event)
            proxy._bktools_opening_sent = True
        elif fmt in ("attachment", "media"):
            proxy._bktools_opening_sent = True
        else:
            proxy._bktools_opening_sent = bool(
                getattr(event, "_bktools_opening_sent", False)
            )

        error: Optional[Exception] = None
        try:
            await self._reply_short_video_core(proxy, link)
            if fmt == "attachment":
                await proxy.flush_attachment()
            elif fmt == "media":
                await proxy.flush_media()
        except Exception as ex:
            error = ex
            logger.warning("小红书私聊投递流程异常: %s", ex)

        if not group_id:
            if error is not None:
                raise error
            return
        if proxy.fell_back_to_group:
            return
        if proxy.sent_ok > 0:
            await self._send_group_notice(
                event, self._format_xhs_group_notice(notice, event)
            )
        elif proxy.had_failure or error is not None:
            await self._send_group_notice(event, _XHS_PRIVATE_FAIL_NOTICE)

    async def _reply_short_video_core(self, event: AstrMessageEvent, link: str) -> None:
        parse_token = self._new_parse_token()
        await self._maybe_opening(event)
        if self._is_parse_cancelled(parse_token):
            logger.info("短视频解析在请求接口前被停止: %s", link)
            return

        started_at = time.perf_counter()
        link = await self._normalize_share_link(link)
        normalized_at = time.perf_counter()
        try:
            fetched = await self._fetch_short_video(link)
        except Exception as e:
            if self._is_parse_cancelled(parse_token):
                logger.info("短视频解析已停止，不再发送失败消息: %s", link)
                return
            logger.warning("短视频解析失败: %s，链接: %s", e, link)
            await event.send(event.plain_result(_describe_parse_error(e)))
            return
        fetched_at = time.perf_counter()
        elapsed_ms = (fetched_at - started_at) * 1000
        if elapsed_ms >= 1500:
            logger.info(
                "短视频解析耗时较高：归一/展开 %.0fms，接口 %.0fms（%s）",
                (normalized_at - started_at) * 1000,
                (fetched_at - normalized_at) * 1000,
                link,
            )

        # 兼容旧签名：只返回 (json, data) 时按链接重新挑选配置
        if isinstance(fetched, tuple) and len(fetched) == 3:
            j, data, cfg_sv = fetched
        else:
            j, data = fetched
            cfg_sv = self._short_video_cfg(link)

        if self._is_parse_cancelled(parse_token):
            logger.info("短视频解析在接口返回后被停止: %s", link)
            return

        self._runtime_manager.set_state(TaskState.BUILDING)

        # cfg_sv 来自实际生效的接口（小红书专属或通用），字段映射随之切换
        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}

        vurl = _first_video_url(data, cfg_sv, j)
        live_vs = _live_photo_videos(data, cfg_sv, j)
        live_covers = _live_photo_images(data, cfg_sv, j)
        video_urls: List[str] = []
        if vurl:
            video_urls.append(str(vurl).strip())
        for lv in live_vs:
            if lv and lv not in video_urls:
                video_urls.append(lv)

        imgs = _rel_data(data, cfg_sv.get("path_images_list") or "images", j)
        img_list: List[str] = []
        img_total_count = 0
        if isinstance(imgs, list):
            img_total_count = len(imgs)
            lim = max(1, _to_int(msg_cfg.get("max_images_per_work"), 9))
            # 官方卡片的图走字节预算（装不下还有续页），不再套「每作品最多
            # N 张」的数量限制；其他平台保持原限制，避免一次刷出几十张图。
            if bool(msg_cfg.get("official_gallery_in_card", True)) and (
                self._output_style(event) == "card"
            ):
                lim = len(imgs)
            for x in imgs[:lim]:
                if x:
                    img_list.append(str(x).strip())

        # 批量输出控制：检查图集/实况数量是否超过阈值。
        # 配置解析一律走 _to_int 容错，避免 WebUI 留空(None)导致 int() 崩溃而
        # 让整个解析流程直接失败。
        batch_cfg = _cfg(self._runtime_config(), "batch_output", default={}) or {}
        direct_json_enabled = bool(batch_cfg.get("direct_json_enabled", False))
        img_threshold = _to_int(batch_cfg.get("image_count_threshold"), 20)
        live_threshold = _to_int(batch_cfg.get("live_photo_count_threshold"), 10)

        # 小红书私聊投递开启时跳过批量 JSON/文件分支：走普通结果链后由私聊代理
        # 统一缓冲成详情附件（或私聊逐条发送），避免把完整 JSON 直接发到私聊。
        xhs_private_proxy = bool(getattr(event, "_bktools_xhs_private_proxy", False))
        if direct_json_enabled and not xhs_private_proxy:
            live_count = len(live_vs)
            if img_total_count > img_threshold or live_count > live_threshold:
                # 官方机器人：改为单卡片输出，不再把完整响应当消息发出去。
                # 卡片能内嵌的图片有限，但一条作品只留一条消息，完整列表
                # 由「原始链接」承接，几百张图的作品也不会刷屏。
                if self._batch_official_card_ready(event):
                    logger.info(
                        "批量输出: 图集(%d)超过阈值(%d)或实况(%d)超过阈值(%d)，"
                        "官方机器人改发单卡片（不输出完整响应 JSON）",
                        img_total_count, img_threshold, live_count, live_threshold,
                    )
                    if await self._send_batch_gallery_card(
                        event,
                        j,
                        data,
                        cfg_sv,
                        link,
                        parse_token,
                        f"批量内容超过阈值（图集 {img_total_count} 张 / 实况 {live_count} 个）",
                    ):
                        return
                    logger.warning("批量卡片未发出，降级为完整响应输出")
                logger.info(
                    "批量输出: 图集数量(%d)超过阈值(%d)或实况数量(%d)超过阈值(%d)，"
                    "发送完整响应的打包消息",
                    img_total_count, img_threshold, live_count, live_threshold,
                )
                await self._send_batch_full_response(
                    event,
                    j,
                    data,
                    cfg_sv,
                    link,
                    parse_token,
                    f"批量内容超过阈值（图集 {img_total_count} 张 / 实况 {live_count} 个）",
                )
                return

        cover = _rel_data(data, cfg_sv.get("path_cover") or "cover", j)
        cover_s = str(cover).strip() if cover else ""
        av = _rel_data(data, cfg_sv.get("path_author_avatar") or "author.avatar", j)
        av_s = str(av).strip() if av else ""

        # 接口成功但没有任何可用媒体：按契约不透传原始响应，改为可读提示
        # （优先使用接口 msg，例如“作品不存在/已删除”）。
        if not video_urls and not img_list and not cover_s:
            logger.warning(
                "短视频解析成功但无可用媒体，链接: %s，接口 msg: %s",
                link,
                get_path(j, cfg_sv.get("path_msg") or "msg"),
            )
            await event.send(event.plain_result(_empty_result_hint(j, cfg_sv)))
            return

        pack_send_video = bool(msg_cfg.get("pack_send_video", True))
        pack_include_cover = bool(msg_cfg.get("pack_include_cover", True))
        text_meta = bool(msg_cfg.get("short_video_text_metadata", True))
        show_extended = bool(msg_cfg.get("show_extended_metadata", True))

        # 视频文件大小阈值控制
        vth = _cfg(self._runtime_config(), "video_threshold", default={}) or {}
        force_link = bool(vth.get("force_link_enabled", False))
        threshold_on = bool(vth.get("threshold_enabled", True))
        threshold_mb = _to_int(vth.get("threshold_mb"), 100)

        # 视频资源会在后续作为 Video 节点或独立直链节点加入消息，元信息中
        # 不再重复展示同一个地址。
        # 例外：官方机器人走 Markdown 卡片，视频直链要作为卡片里的「播放视频」
        # 链接出现，因此无论是否单独发送 Video 节点，卡片都保留该行。
        # 用输出档位而不是「是否支持 Markdown」判定：只有真正走卡片版式的平台
        # 才需要把链接/实况行写进正文，纯 Markdown 文本平台保持旧输出。
        card_mode = self._output_style(event) == "card"
        # 没有文本卡片（short_video_text_metadata 关闭）时，视频直链必须单独发
        card_active = card_mode and text_meta
        avatar_in_card = card_active and bool(
            msg_cfg.get("official_avatar_in_card", True)
        )
        include_video_line = (not bool(video_urls)) or card_active
        text = self._format_short_video_text(
            cfg_sv,
            data,
            j,
            include_video_line=include_video_line,
            include_live_line=card_active,
            show_extended=show_extended,
            avatar_url=av_s if avatar_in_card else "",
        )
        if bool(msg_cfg.get("pack_append_original_link", True)) and link:
            original_line = f"原始链接：{link.strip()}"
            if link.strip() and link.strip() not in text:
                text = f"{text.rstrip()}\n{original_line}"

        chain: List[Any] = []
        if text_meta and text.strip():
            chain.append(Plain(text))
        elif not text_meta and not (video_urls or img_list or cover_s):
            chain.append(Plain("解析完成"))

        if video_urls:
            if self._is_parse_cancelled(parse_token):
                logger.info("短视频解析在构造视频节点前被停止: %s", link)
                return

            if pack_include_cover:
                # 卡片会把图片内嵌进同一条消息，实况封面也一并放进去；
                # 非卡片平台实况视频本身就含首帧画面，维持旧版输出不变。
                cover_candidates: List[str] = [cover_s] if cover_s else []
                if card_active:
                    cover_candidates.extend(live_covers)
                seen_cover: set = set()
                for cu in cover_candidates:
                    key = str(cu or "").strip()
                    if not key or key in seen_cover:
                        continue
                    seen_cover.add(key)
                    ci = _make_image_node(key)
                    if ci:
                        chain.append(ci)
            alist = self._get_alist()
            upload_only = alist.is_enabled and _cfg(self._runtime_config(), "alist", "upload_only", default=False) if alist else False
            for vu in video_urls:
                if self._is_parse_cancelled(parse_token):
                    logger.info("短视频解析在处理视频资源时被停止: %s", link)
                    return

                vu_str = str(vu).strip()
                if pack_send_video:
                    # 阈值检查：决定是否应发送链接而非直接传输视频文件
                    send_as_link = False
                    if force_link:
                        # 全局强制链接发送开关开启，直接发送链接
                        send_as_link = True
                        logger.debug("视频阈值: 全局强制链接发送开关已启用，使用链接发送: %s", vu_str)
                    elif threshold_on:
                        # 阈值开关开启，检测文件大小
                        try:
                            file_size = await _get_url_content_length(vu_str)
                            if self._is_parse_cancelled(parse_token):
                                logger.info("短视频解析在检测文件大小后被停止: %s", link)
                                return
                            if file_size is not None:
                                size_mb = file_size / (1024 * 1024)
                                if size_mb > threshold_mb:
                                    send_as_link = True
                                    logger.info(
                                        "视频阈值: 文件大小 %.2f MB 超过阈值 %d MB，改用直链发送",
                                        size_mb, threshold_mb,
                                    )
                                else:
                                    logger.debug(
                                        "视频阈值: 文件大小 %.2f MB 未超过阈值 %d MB，正常发送",
                                        size_mb, threshold_mb,
                                    )
                            else:
                                logger.warning("视频阈值: 无法获取文件大小，按正常流程发送")
                        except Exception as e:
                            logger.warning("视频阈值: 检测文件大小异常: %s，按正常流程发送", e)

                    if send_as_link:
                        chain.append(Plain(f"视频：{vu_str}"))
                    elif alist:
                        temp_video: Optional[str] = None
                        try:
                            temp_video = await _download_video(vu_str)
                            if self._is_parse_cancelled(parse_token):
                                logger.info("短视频解析在下载视频后被停止: %s", link)
                                return
                            if temp_video:
                                alist_url = await alist.upload_file(temp_video, share_url=vu_str)
                                if self._is_parse_cancelled(parse_token):
                                    logger.info("短视频解析在上传视频后被停止: %s", link)
                                    return
                                if alist_url:
                                    chain.append(Plain(alist_url))
                                    if not upload_only:
                                        vn = _make_video_node(vu_str)
                                        if vn:
                                            chain.append(vn)
                                else:
                                    chain.append(Plain(f"视频：{vu_str}"))
                            else:
                                chain.append(Plain(f"视频：{vu_str}"))
                        except Exception as e:
                            logger.warning("Alist 上传失败: %s", str(e))
                            chain.append(Plain(f"视频：{str(vu).strip()}"))
                        finally:
                            if temp_video:
                                try:
                                    os.unlink(temp_video)
                                except Exception:
                                    pass
                    else:
                        vn = _make_video_node(vu_str)
                        chain.append(vn if vn is not None else Plain(f"视频：{vu_str}"))
                else:
                    chain.append(Plain(f"视频：{vu_str}"))
        else:
            for u in img_list:
                if self._is_parse_cancelled(parse_token):
                    logger.info("短视频解析在处理图片资源时被停止: %s", link)
                    return

                im = _make_image_node(u)
                if im:
                    chain.append(im)
            if not img_list and pack_include_cover and cover_s:
                ci = _make_image_node(cover_s)
                if ci:
                    chain.append(ci)

        if av_s and av_s != cover_s and not card_active:
            chain.append(Plain("作者头像"))
            ai = _make_image_node(av_s)
            if ai:
                chain.append(ai)

        if card_active:
            # 卡片里已有 [▶ 播放视频] 与作者头像，去掉重复的独立文本/图片节点
            chain = [
                c
                for c in chain
                if not (
                    isinstance(c, Plain)
                    and _VIDEO_LINK_ONLY_RE.match(
                        str(getattr(c, "text", "") or "").strip()
                    )
                )
            ]

        pack = bool(msg_cfg.get("pack_forward", True))
        if getattr(event, "_bktools_xhs_private_media_proxy", False):
            # 媒体模式要拿到拆开的 Plain/Image/Video 组件，不能折叠成转发节点
            pack = False
        name, uid = self._bot_identity(event)

        if self._is_parse_cancelled(parse_token):
            logger.info("短视频解析在发送结果前被停止: %s", link)
            return

        if pack:
            flat = _chain_to_forward_nodes(chain, name, uid)
            await self._send_packed_or_json(
                event, flat, j, parse_token, "短视频解析结果", link_url=link,
                live_pairs=_live_photo_pairs(data, cfg_sv, j),
            )
            return

        for comp in chain:
            if self._is_parse_cancelled(parse_token):
                logger.info("短视频非打包发送过程中收到停止指令: %s", link)
                return
            await self._dispatch_send(
                event,
                event.chain_result([comp]),
                "短视频解析结果节点",
                retry_same_payload=True,
            )

    async def _fetch_douyin_profile(self, profile_url: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        cfg_sv = _cfg(self._runtime_config(), "short_video", default={}) or {}
        endpoint = (cfg_sv.get("endpoint") or "").strip().rstrip("?&")
        if not endpoint:
            raise ValueError("未配置短视频 endpoint")
        param = cfg_sv.get("url_param_name") or "url"
        method = (cfg_sv.get("request_method") or "GET").upper()
        sv_headers = self._merged_request_headers("short_video")
        if method == "POST":
            j = await self._request_json("POST", endpoint, headers=sv_headers, data={param: profile_url})
        else:
            q = urlencode({param: profile_url})
            sep = "&" if "?" in endpoint else "?"
            j = await self._request_json("GET", f"{endpoint}{sep}{q}", headers=sv_headers)
        ok = _parse_success_codes(str(cfg_sv.get("success_codes", "200")))
        if not _code_ok(j, cfg_sv.get("path_code") or "code", ok):
            msg = get_path(j, cfg_sv.get("path_msg") or "msg") or "接口返回失败"
            raise ValueError(str(msg))
        profile_path = str(cfg_sv.get("profile_items_path") or "").strip()
        return j, _profile_items_from_response(j, profile_path)

    def _format_profile_item_text(
        self,
        item: Dict[str, Any],
        j: Dict[str, Any],
    ) -> str:
        lines: List[str] = []
        author = str(item.get("author", ""))
        typ = str(item.get("type", ""))
        desc = str(item.get("desc", ""))
        create_time = str(item.get("create_time", ""))
        duration = item.get("duration")
        mt = str(item.get("music_title", ""))
        ma = str(item.get("music_author", ""))
        stats = item.get("statistics", {}) or {}
        digg = str(stats.get("digg_count", "0"))
        comment = str(stats.get("comment_count", "0"))
        share = str(stats.get("share_count", "0"))
        collect = str(stats.get("collect_count", "0"))
        play = str(stats.get("play_count", "0"))

        if author:
            lines.append(f"👤 {author}")
        if typ:
            type_emoji = "🎬" if typ == "video" else "🖼️"
            lines.append(f"{type_emoji} 类型：{typ}")
        if desc:
            desc_short = str(desc)[:100] + "..." if len(str(desc)) > 100 else str(desc)
            lines.append(f"📝 {desc_short}")
        if create_time:
            lines.append(f"⏰ {create_time}")
        if duration:
            lines.append(f"⏳ 时长：{float(duration):.1f}秒")
        lines.append(f"📊 赞:{digg} 评:{comment} 转:{share} 藏:{collect} ▶️:{play}")
        if mt or ma:
            lines.append(f"🎵 原声：{mt} - {ma}" if mt and ma else f"🎵 原声：{mt or ma}")
        return "\n".join(lines)

    @_tracked_parse
    async def _reply_douyin_profile(self, event: AstrMessageEvent, profile_url: str) -> None:
        parse_token = self._new_parse_token()
        await self._maybe_opening(event)
        if self._is_parse_cancelled(parse_token):
            logger.info("抖音主页解析在请求接口前被停止: %s", profile_url)
            return

        try:
            j, items = await self._fetch_douyin_profile(profile_url)
        except Exception as e:
            if self._is_parse_cancelled(parse_token):
                logger.info("抖音主页解析已停止，不再发送失败消息: %s", profile_url)
                return
            logger.warning("抖音主页解析失败: %s，链接: %s", e, profile_url)
            await event.send(event.plain_result(_describe_parse_error(e, "抖音主页解析")))
            return

        if self._is_parse_cancelled(parse_token):
            logger.info("抖音主页解析在接口返回后被停止: %s", profile_url)
            return

        if not items:
            await event.send(event.plain_result("未获取到作品数据"))
            return

        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}

        pagination = j.get("pagination", {}) or {}
        total = pagination.get("total", len(items))
        has_more = pagination.get("has_more", False)

        name, uid = self._bot_identity(event)
        nodes: List[Node] = []

        header_text = f"🎭 抖音主页作品列表（共 {total} 个作品）"
        nodes.append(Node(name=name, uin=uid, content=[Plain(header_text)]))

        max_items = min(len(items), int(msg_cfg.get("search_result_limit", 8) or 8))

        for i in range(max_items):
            item = items[i]
            if not isinstance(item, dict):
                continue
            item_text = self._format_profile_item_text(item, j)
            nodes.append(Node(name=name, uin=uid, content=[Plain(item_text)]))

            typ = str(item.get("type", ""))
            cover = str(item.get("cover", ""))

            if typ == "video":
                vurl = str(item.get("url", ""))
                if vurl:
                    vn = _make_video_node(vurl)
                    if vn:
                        nodes.append(Node(name=name, uin=uid, content=[vn]))
            elif typ == "image":
                images_data = item.get("images")
                if isinstance(images_data, list):
                    max_imgs = int(msg_cfg.get("max_images_per_work", 9) or 9)
                    for img_url in images_data[:max_imgs]:
                        if img_url:
                            im = _make_image_node(str(img_url))
                            if im:
                                nodes.append(Node(name=name, uin=uid, content=[im]))

            if cover:
                ci = _make_image_node(str(cover))
                if ci:
                    nodes.append(Node(name=name, uin=uid, content=[ci]))

        if has_more:
            nodes.append(Node(name=name, uin=uid, content=[Plain(f"⚠️ 还有更多作品未显示，请访问原主页查看完整列表")]))

        pack = bool(msg_cfg.get("pack_forward", True))
        if pack and nodes:
            flat = _chain_to_forward_nodes(nodes, name, uid)
            await self._send_packed_or_json(
                event, flat, j, parse_token, "抖音主页作品列表", link_url=profile_url
            )
            return

        for node in nodes:
            if self._is_parse_cancelled(parse_token):
                logger.info("抖音主页非打包发送过程中收到停止指令: %s", profile_url)
                return
            await self._dispatch_send(
                event,
                event.chain_result([node]),
                "抖音主页作品列表节点",
                retry_same_payload=True,
            )

    @_tracked_parse
    async def _netease_search(self, event: AstrMessageEvent, keyword: str) -> None:
        ne = _cfg(self._runtime_config(), "netease", default={}) or {}
        ep = (ne.get("search_endpoint") or "").strip()
        if not ep:
            await event.send(
                event.plain_result(
                    "未配置网易云搜索接口。请在插件配置中填写 netease.search_endpoint（仅网易云支持关键词搜索）。"
                )
            )
            return
        await self._maybe_opening(event)
        method = (ne.get("search_method") or "GET").upper()
        kparam = ne.get("search_keyword_param") or "keywords"
        extra: Dict[str, Any] = {}
        try:
            extra = json.loads(ne.get("search_extra_params_json") or "{}")
        except json.JSONDecodeError:
            extra = {}
        if isinstance(extra, dict) and "type" not in extra and "Type" not in extra:
            extra = {"type": "search", **extra}
        params = {**extra, kparam: keyword}
        ne_headers = self._merged_request_headers("netease")
        try:
            if method == "POST":
                j = await self._request_json("POST", ep, headers=ne_headers, data=params)
            else:
                q = urlencode(params, quote_via=quote_plus)
                sep = "&" if "?" in ep else "?"
                j = await self._request_json("GET", f"{ep}{sep}{q}", headers=ne_headers)
        except Exception as e:
            logger.warning("网易云搜索失败: %s", e)
            await event.send(event.plain_result(_describe_parse_error(e, "网易云搜索")))
            return
        dbg, dbg_len = self._debug_cfg()
        if dbg:
            try:
                logger.info(
                    "[BKtools][debug] netease.search raw: %s",
                    str(j)[:dbg_len],
                )
            except Exception:
                pass
        ok = _parse_success_codes(str(ne.get("search_success_codes", "200")))
        if not _code_ok(j, ne.get("search_path_code") or "code", ok):
            m = get_path(j, ne.get("search_path_msg") or "msg") or "搜索失败"
            await event.send(event.plain_result(str(m)))
            return
        lp = (ne.get("search_list_path") or "data.songs").strip()
        items = get_path(j, lp)
        if not isinstance(items, list):
            await event.send(event.plain_result("搜索无结果或列表路径配置不对。"))
            return
        lim = int((_cfg(self._runtime_config(), "message", default={}) or {}).get("search_result_limit", 8))
        lines: List[str] = []
        candidates: List[Dict[str, Any]] = []
        for i, it in enumerate(items[:lim]):
            if not isinstance(it, dict):
                continue
            nm = get_path(it, ne.get("search_item_name") or "name")
            ar = get_path(it, ne.get("search_item_artist") or "artists")
            sid = get_path(it, ne.get("search_item_id") or "id")
            alb = get_path(it, ne.get("search_item_album") or "album")
            line = f"{i + 1}. {nm or '—'}"
            if ar:
                line += f" — {ar}"
            if alb:
                line += f" 《{alb}》"
            if sid is not None:
                line += f"  (id={sid})"
            lines.append(line)
            candidates.append(
                {
                    "id": sid,
                    "name": str(nm or "").strip(),
                    "artist": str(ar or "").strip(),
                }
            )
        if not lines:
            await event.send(event.plain_result("没有可展示的搜索结果。"))
            return
        self._cache_pick_candidates(event, keyword, candidates)
        header = f"网易云搜索「{keyword}」：\n" + "\n".join(lines)
        header += (
            "\n\n请输入序号选歌（如 `1`），或使用 `/bk点歌 1`。"
            "\n提示：其他音乐平台请直接发分享链接使用「音乐解析」，不支持关键词搜索。"
        )
        await event.send(event.plain_result(header))

    async def _send_voice_preview(
        self, event: AstrMessageEvent, audio: str, msg_cfg: Dict[str, Any]
    ) -> bool:
        """把音频直链转成语音（Record）发送；任何失败只记日志并返回 False。

        「单卡片」模式下不再调用（卡片里已有可点击的播放链接），仅在卡片
        发送失败时作为兜底，保证用户至少还能听到声音。
        """
        temp_audio: Optional[str] = None
        wav_path: Optional[str] = None
        try:
            logger.info("尝试发送语音消息: %s", audio)
            max_size_mb = _to_int(msg_cfg.get("voice_max_size_mb"), 10)
            temp_audio = await _download_audio(
                str(audio), timeout_sec=self._http_cfg()[0], max_size_mb=max_size_mb
            )
            if not temp_audio:
                return False
            wav_path = _convert_to_wav(
                temp_audio,
                max_duration_sec=_to_int(msg_cfg.get("voice_max_duration"), 60),
            )
            if not (wav_path and os.path.exists(str(wav_path))):
                logger.warning("音频转换失败")
                return False
            wav_path = str(wav_path)
            await event.send(event.chain_result([Record(file=wav_path, url=wav_path)]))
            logger.info("语音消息发送成功")
            return True
        except Exception as e:
            logger.warning("发送语音消息失败: %s", e)
            return False
        finally:
            for path in {wav_path, temp_audio}:
                if not path:
                    continue
                try:
                    if os.path.exists(str(path)):
                        os.unlink(str(path))
                except OSError:
                    pass

    async def _qishui_share_parse(self, link: str) -> Optional[Dict[str, Any]]:
        """直接解析汽水分享页；接口 4xx / 业务失败时用它兜底。

        上游 seo_track 已移除 track_player，配置接口即便返回 200 也拿不到
        音频；分享页 SSR 数据仍完整，因此优先用它，失败再回退接口。
        """
        candidates: List[str] = []
        track_id = _qishui_track_id(link)
        if track_id:
            candidates.append(
                f"https://music.douyin.com/qishui/share/track?track_id={track_id}"
            )
        if str(link or "").strip():
            candidates.append(str(link).strip())
        if not track_id:
            resolved = await self._resolve_url_redirect(link)
            resolved_id = _qishui_track_id(resolved)
            if resolved_id:
                candidates.insert(
                    0,
                    f"https://music.douyin.com/qishui/share/track?track_id={resolved_id}",
                )
            elif resolved and resolved not in candidates:
                candidates.append(resolved)

        timeout_sec, _ = self._http_cfg()
        reliability = self._http_reliability_cfg()
        limits = self._runtime_limits_cfg()
        max_bytes = max(
            512 * 1024,
            min(
                4 * 1024 * 1024,
                int(limits.get("max_api_response_bytes", 5 * 1024 * 1024) or 0),
            ),
        )
        for url in candidates[:3]:
            try:
                raw = await self._http_client.request_bytes(
                    "GET",
                    url,
                    timeout_sec=max(10, timeout_sec),
                    user_agent=_QISHUI_PAGE_UA,
                    max_response_bytes=max_bytes,
                    retries=max(
                        0, min(int(reliability.get("retry_count", 2) or 0), 1)
                    ),
                    backoff_sec=0.3,
                    circuit_threshold=max(
                        1, min(int(reliability.get("circuit_failure_threshold", 5) or 5), 20)
                    ),
                    circuit_recovery_sec=max(
                        5, min(int(reliability.get("circuit_recovery_sec", 60) or 60), 3600)
                    ),
                    allow_redirects=True,
                    max_redirects=5,
                )
            except Exception as ex:
                logger.info("汽水分享页直解失败: %s", ex)
                continue
            data = _parse_qishui_share_html(raw.decode("utf-8", errors="replace"))
            if data:
                logger.info(
                    "汽水分享页直解成功: track=%s, title=%s",
                    track_id or "-",
                    data.get("name") or "-",
                )
                return data
        return None

    async def _qishui_mv_parse(
        self, link: str, aweme_id: str = ""
    ) -> Optional[Dict[str, Any]]:
        """汽水 MV：抖音作品详情 → fplay 全档（qAAB 解密）。

        MV 分享页只有 ugc_video_id（= aweme_id），页面上没有 track_id，音频链路
        对它拿不到任何东西（seo_track 回 1000091「SEO页面歌曲未知」）。作品详情
        是免签可用的口子：一次请求就带 `video.video_model.fallback_api`，再用它
        换全部转码档；拿不到 fplay 句柄时由明文档兜底（最高 540p）。
        """
        target = str(aweme_id or "").strip() or _qishui_mv_id(link)
        if not target:
            resolved = await self._resolve_url_redirect(link)
            target = _qishui_mv_id(resolved)
        if not target:
            logger.info("汽水 MV：链接里没有作品 ID（%s）", link)
            return None
        timeout_sec, _ = self._http_cfg()
        reliability = self._http_reliability_cfg()
        limits = self._runtime_limits_cfg()
        max_bytes = max(
            512 * 1024,
            min(
                4 * 1024 * 1024,
                int(limits.get("max_api_response_bytes", 5 * 1024 * 1024) or 0),
            ),
        )
        retries = max(0, min(int(reliability.get("retry_count", 2) or 0), 1))
        circuit_threshold = max(
            1, min(int(reliability.get("circuit_failure_threshold", 5) or 5), 20)
        )
        circuit_recovery = max(
            5, min(int(reliability.get("circuit_recovery_sec", 60) or 60), 3600)
        )

        async def fetch_json(url: str) -> Dict[str, Any]:
            raw = await self._http_client.request_bytes(
                "GET",
                url,
                timeout_sec=max(10, timeout_sec),
                user_agent=_QISHUI_PAGE_UA,
                max_response_bytes=max_bytes,
                retries=retries,
                backoff_sec=0.3,
                circuit_threshold=circuit_threshold,
                circuit_recovery_sec=circuit_recovery,
                allow_redirects=True,
                max_redirects=3,
            )
            return self._loads_response_json(raw)

        detail: Optional[Dict[str, Any]] = None
        for host in _QISHUI_AWEME_HOSTS:
            url = (
                f"{host}{_QISHUI_AWEME_DETAIL_PATH}?aweme_id={target}"
                f"&aid={_QISHUI_AWEME_AID}&device_id={_QISHUI_AWEME_DEVICE_ID}"
            )
            try:
                payload = await fetch_json(url)
            except Exception as ex:
                logger.info("汽水 MV 作品详情失败(%s): %s", host, ex)
                continue
            candidate = payload.get("aweme_detail") if isinstance(payload, dict) else None
            if isinstance(candidate, dict) and candidate:
                detail = candidate
                break
        if not detail:
            logger.info("汽水 MV：作品详情为空（aweme_id=%s）", target)
            return None

        video = detail.get("video") if isinstance(detail.get("video"), dict) else {}
        model: Dict[str, Any] = {}
        raw_model = video.get("video_model")
        if isinstance(raw_model, dict):
            model = raw_model
        elif isinstance(raw_model, str) and raw_model.strip():
            try:
                parsed = json.loads(raw_model)
                model = parsed if isinstance(parsed, dict) else {}
            except (json.JSONDecodeError, TypeError):
                model = {}
        fallback = _clean_meta(get_path(model, "fallback_api.fallback_api"))
        fplays: List[Dict[str, Any]] = []
        if fallback:
            try:
                # 原样请求：URL 自带 force_fids / vps / vquality，自己拼参数会掉档
                fplays.append(await fetch_json(fallback))
            except Exception as ex:
                logger.info("汽水 MV fplay 失败: %s", ex)
        wide_url = _strip_force_fids(fallback)
        if wide_url:
            try:
                # 去掉 force_fids 的宽表：完整档位（14 档 → 17 档）
                fplays.append(await fetch_json(wide_url))
            except Exception as ex:
                logger.info("汽水 MV fplay 宽表失败: %s", ex)
        data = _qishui_mv_payload(
            detail, fplays[0] if fplays else None, extra_fplays=fplays[1:]
        )
        if not data:
            logger.info("汽水 MV：没有可用播放档（aweme_id=%s）", target)
            return None
        # 原画（母带）单独走 aweme/v1/play 的 ratio=default，与转码档无关
        vid = str(data.get("vid") or "")
        best = data["qualities"][0] if data.get("qualities") else {}
        origin = await self._qishui_mv_origin(
            vid,
            {
                "size": _to_int(best.get("size"), 0),
                "width": _to_int(best.get("width"), 0),
                "height": _to_int(best.get("height"), 0),
                "duration_ms": _to_int(data.get("full_duration_ms"), 0),
            },
        )
        if origin:
            rebuilt = _qishui_mv_payload(
                detail, fplays[0] if fplays else None,
                extra_fplays=fplays[1:], origin=origin,
            )
            if rebuilt:
                data = rebuilt
        logger.info(
            "汽水 MV 解析成功: aweme=%s, title=%s, level=%s, 原画=%s, gears=%s",
            target,
            data.get("name") or "-",
            data.get("level") or "-",
            "有" if data.get("extra", {}).get("has_original") else "无",
            len(data.get("qualities") or []),
        )
        return data

    async def _qishui_fallback_parse(self, link: str) -> Optional[Dict[str, Any]]:
        """汽水兜底：音频分享页 → MV 作品详情。

        两条兜底互斥：MV 分享页没有 track_id（音频链路必败），音频链接也没有
        aweme_id（作品链路必败）。分享页先试，它拿不到再按作品解析。
        """
        share = await self._qishui_share_parse(link)
        if share:
            return share
        return await self._qishui_mv_parse(link)

    async def _mv_origin_gear(
        self, session: Any, location: str, meta: Mapping[str, Any], *, trusted: bool
    ) -> Optional[Dict[str, Any]]:
        """把原画 Location 变成一条档位；只读 2 字节取总长度，不下载内容。"""
        total = 0
        try:
            async with session.get(location, headers={"Range": "bytes=0-1"}) as resp:
                content_range = str(resp.headers.get("Content-Range") or "")
                total = _to_int(content_range.split("/")[-1], 0)
                await resp.read()
        except Exception as ex:
            logger.debug("汽水 MV 原画体积探测失败: %s", ex)
            total = 0
        if not trusted and not total:
            return None
        br = 0
        match = re.search(r"[?&]br=(\d+)", location)
        if match:
            br = int(match.group(1)) * 1000
        return {
            "label": "原画",
            "level": "original",
            "quality_type": 64,
            "url": location,
            "br": br,
            "size": total,
            "size_label": _format_size_label(total),
            "format": "mp4",
            "codec": "",
            "md5": "",
            "width": _to_int(meta.get("width"), 0),
            "height": _to_int(meta.get("height"), 0),
            "duration_ms": _to_int(meta.get("duration_ms"), 0),
            "preview": False,
            "locked": False,
            "vip": False,
            "via": "origin",
            "expire_at": 0,
        }

    async def _qishui_mv_origin(
        self, vid: str, meta: Mapping[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """原画（母带）：aweme/v1/play 的 ratio=default，零签名直出母带。

        `302` 的 Location 就是母带 CDN 地址；`api-play-hj` 域会带 `qs=13`
        （平台自己的母带标记）。另两域给同一文件但不带参数，只在 hj 不可用时
        按体积差兜底——宁可不出原画，也不把转码误标成原画。

        实测同一条汽水 MV：最高转码 1080p 17.6MB，母带 352MB（12049kbps）。
        """
        video_id = str(vid or "").strip()
        if not video_id:
            return None
        timeout_sec, ua = self._http_cfg()
        query = urlencode({"video_id": video_id, **_QISHUI_PLAY_QUERY})
        try:
            session = await self._http_client.get_session(max(10, timeout_sec), ua)
        except Exception as ex:
            logger.debug("汽水 MV 原画口建会话失败: %s", ex)
            return None
        unmarked: List[str] = []
        for host in _QISHUI_PLAY_HOSTS:
            try:
                async with session.get(
                    f"{host}/aweme/v1/play/?{query}", allow_redirects=False
                ) as resp:
                    if resp.status not in (301, 302):
                        continue
                    location = str(resp.headers.get("Location") or "").strip()
                    await resp.read()
            except Exception as ex:
                logger.debug("汽水 MV 原画口失败(%s): %s", host, ex)
                continue
            if not _is_http_url(location):
                continue
            if _QISHUI_ORIGIN_QS_RE.search(location):
                return await self._mv_origin_gear(session, location, meta, trusted=True)
            unmarked.append(location)
        baseline = _to_int(meta.get("size"), 0)
        for location in unmarked[:1]:
            gear = await self._mv_origin_gear(session, location, meta, trusted=False)
            if gear and baseline > 0 and gear["size"] >= baseline * 1.5:
                return gear
        return None

    @_tracked_parse
    async def _music_link_parse(
        self, event: AstrMessageEvent, link: str, level: str = ""
    ) -> None:
        plat = _music_platform(link)
        ne = _cfg(self._runtime_config(), "netease", default={}) or {}
        lo = _cfg(self._runtime_config(), "link_only_music", default={}) or {}
        timeout_sec, ua = self._http_cfg()
        headers = {"User-Agent": ua}
        to = aiohttp.ClientTimeout(total=timeout_sec)

        endpoint = ""
        url_key = "url"
        method = "GET"
        use_kuwo_paths = False
        netease_parse_extra: Dict[str, Any] = {}
        netease_song_id = ""
        album_p = ""
        size_p = ""
        level_p = ""

        req_link = link
        try:
            async with aiohttp.ClientSession(timeout=to, headers=headers) as session:
                if not plat:
                    resolved = await self._resolve_url_redirect(req_link)
                    if resolved:
                        req_link = resolved
                        plat = _music_platform(req_link)
                if plat == "netease":
                    expanded = await self._expand_netease_short_link(session, req_link)
                    if expanded:
                        req_link = expanded
        except Exception:
            pass

        if not plat:
            logger.warning("无法识别音乐平台链接: %s", req_link)
            await event.send(event.plain_result(f"无法识别音乐平台链接：{req_link}"))
            return

        if plat == "netease":
            endpoint = (
                (ne.get("link_parse_endpoint") or "").strip()
                or (ne.get("search_endpoint") or "").strip()
            )
            url_key = ne.get("link_url_param") or "url"
            method = (ne.get("link_method") or "GET").upper()
            if not endpoint:
                await event.send(
                    event.plain_result(
                        "未配置网易云接口地址：请填写 link_parse_endpoint 或 search_endpoint。"
                    )
                )
                return
            try:
                netease_parse_extra = json.loads(
                    ne.get("link_parse_extra_params_json") or "{}"
                )
            except json.JSONDecodeError:
                netease_parse_extra = {}
            if not netease_parse_extra:
                netease_parse_extra = {"type": "json", "level": "standard"}
            netease_song_id = _extract_netease_song_id(req_link)
            path_code = ne.get("parse_path_code") or "code"
            path_msg = ne.get("parse_path_msg") or "msg"
            ok = _parse_success_codes(str(ne.get("parse_success_codes", "200")))
            droot = (ne.get("parse_data_root") or "data").strip() or "data"
            title_p = ne.get("parse_title") or "name"
            author_p = ne.get("parse_author") or "singer"
            cover_p = ne.get("parse_cover") or "cover"
            audio_p = ne.get("parse_audio_url") or "url"
            lyric_p = ne.get("parse_lyric") or "lyric"
            album_p = ne.get("parse_album") or "album"
            size_p = ne.get("parse_size") or "size"
            level_p = ne.get("parse_quality") or "label"
        else:
            if plat == "qq":
                endpoint = (lo.get("qq_endpoint") or "").strip()
                url_key = lo.get("qq_url_param") or "url"
            elif plat == "qishui":
                endpoint = (lo.get("qishui_endpoint") or "").strip()
                url_key = lo.get("qishui_url_param") or "url"
            else:
                endpoint = (lo.get("kuwo_endpoint") or "").strip()
                url_key = lo.get("kuwo_url_param") or "url"
                use_kuwo_paths = True
            if not endpoint and plat != "qishui":
                await event.send(event.plain_result(f"未配置 {plat} 解析 endpoint。"))
                return
            path_code = lo.get("generic_path_code") or "code"
            path_msg = lo.get("generic_path_msg") or "msg"
            ok = _parse_success_codes(str(lo.get("generic_success_codes", "200")))
            droot = (lo.get("generic_data_root") or "data").strip() or "data"
            lyric_p = ""
            if plat == "qq":
                title_p = lo.get("generic_title") or "name"
                author_p = lo.get("generic_author") or "author"
                cover_p = lo.get("generic_cover") or "cover"
                audio_p = lo.get("generic_audio_url") or "url"
                lyric_p = lo.get("qq_lyric_path") or "lrc_data"
            elif plat == "qishui":
                # 2.0 字段名（name/singer/album/cover）优先；1.0 旧字段
                # （albumname/artistsname/artistsmedium_avatar_url.0）
                # 由 _extract_music_fields 的候选链兜底
                title_p = lo.get("qishui_title_path") or "name"
                author_p = lo.get("qishui_author_path") or "singer"
                audio_p = lo.get("qishui_audio_path") or "url"
                cover_p = lo.get("qishui_cover_path") or "cover"
                lyric_p = lo.get("qishui_lyric_path") or "lyric"
            elif use_kuwo_paths:
                title_p = lo.get("kuwo_title_path") or "title"
                author_p = lo.get("kuwo_author_path") or "artist"
                audio_p = lo.get("kuwo_audio_path") or "music_url"
                cover_p = lo.get("kuwo_cover_path") or "pic"
                lyric_p = lo.get("kuwo_lyric_path") or "lyrics_url"

        await self._maybe_opening(event)
        # 汽水：配置接口优先。音乐 2.0 契约里 `data.url` 是主档直链（上游挑好的
        # 最高可用档），分享页 SSR 的 audioWithLyricsOption.url 只是另一条链路，
        # 常落到低码率/试听或已过期的地址，所以只做兜底，不再抢跑。
        direct_data: Optional[Dict[str, Any]] = None
        if plat == "qishui" and not endpoint:
            # 未配置接口时才走分享页直解（纯浏览器渲染链路）；MV 分享页没有音频，
            # 由 _qishui_fallback_parse 继续转作品详情
            direct_data = await self._qishui_fallback_parse(req_link or link)
        if direct_data is None and not endpoint:
            await event.send(event.plain_result(f"未配置 {plat} 解析 endpoint。"))
            return

        j: Dict[str, Any] = {}
        if direct_data is None:
            req_params: Dict[str, Any] = {url_key: req_link}
            if plat == "netease":
                req_params = {**netease_parse_extra, url_key: req_link}
            # 附加自定义请求头：全局 http.headers + 对应接口节（netease 或 link_only_music）
            api_headers = self._merged_request_headers(
                "netease" if plat == "netease" else "link_only_music"
            )
            if api_headers:
                headers = {**headers, **api_headers}
            try:
                async with aiohttp.ClientSession(timeout=to, headers=headers) as session:
                    if method == "POST":
                        j = await self._session_post_form(
                            session, endpoint, req_params, headers=api_headers
                        )
                    else:
                        q = urlencode(req_params, quote_via=quote_plus)
                        sep = "&" if "?" in endpoint else "?"
                        j = await self._session_get_json(
                            session, f"{endpoint}{sep}{q}", headers=api_headers
                        )

                    # 某些 163_music 部署在 type=json 场景下对 url 参数兼容较弱：
                    # 若首轮返回成功但关键信息为空，自动回退为 ids=<song_id> 重试一次。
                    if plat == "netease" and netease_song_id:
                        data0 = get_path(j, droot)
                        if not isinstance(data0, dict):
                            data0 = {}
                        title0 = _rel_data(data0, title_p, j) or ""
                        audio0 = _rel_data(data0, audio_p, j) or ""
                        need_retry_ids = not (str(title0).strip() or str(audio0).strip())
                        if need_retry_ids:
                            retry_params = dict(netease_parse_extra)
                            retry_params.pop(url_key, None)
                            retry_params["ids"] = netease_song_id
                            if method == "POST":
                                j2 = await self._session_post_form(
                                    session, endpoint, retry_params, headers=api_headers
                                )
                            else:
                                q2 = urlencode(retry_params, quote_via=quote_plus)
                                sep2 = "&" if "?" in endpoint else "?"
                                j2 = await self._session_get_json(
                                    session, f"{endpoint}{sep2}{q2}", headers=api_headers
                                )
                            if _code_ok(j2, path_code, ok):
                                j = j2
            except Exception as e:
                logger.warning("音乐解析失败: %s", e)
                await event.send(event.plain_result(_describe_parse_error(e, "音乐解析")))
                return

        dbg, dbg_len = self._debug_cfg()
        if dbg:
            try:
                logger.info(
                    "[BKtools][debug] netease.parse raw: %s",
                    str(j)[:dbg_len],
                )
            except Exception:
                pass

        if direct_data is not None:
            data = direct_data
        elif not _code_ok(j, path_code, ok):
            # 汽水：接口业务失败（4xx / 非 200 code）时仍可用分享页兜底，
            # 避免一次拒绝就把整条解析链路判死。
            share = await self._qishui_fallback_parse(req_link or link) if plat == "qishui" else None
            if share:
                logger.info("汽水接口返回非成功码，改用分享页直解兜底")
                data = share
            else:
                m = get_path(j, path_msg) or "解析失败"
                if dbg:
                    try:
                        logger.info(
                            "[BKtools][debug] netease.parse failed_code raw: %s",
                            str(j)[:dbg_len],
                        )
                    except Exception:
                        pass
                await event.send(event.plain_result(str(m)))
                return
        else:
            data = get_path(j, droot)
            if not isinstance(data, dict):
                data = {}
            # 兼容 163_music 的 type=json 返回：字段可能直接在根对象上（无 data 包裹）
            # 示例：{status:200, name:..., ar_name:..., url:...}
            if plat == "netease" and (not data):
                if isinstance(j, dict) and any(k in j for k in ("name", "url", "ar_name", "al_name", "pic")):
                    data = j
            if plat == "qishui":
                if not _music_main_url(data):
                    # 200 但拿不到可播主链：整份改用分享页 / MV 作品详情
                    share = await self._qishui_fallback_parse(req_link or link)
                    if share:
                        logger.info("汽水接口无主档直链，改用分享页直解兜底")
                        data = share
                else:
                    # 接口主链保留；只补接口缺的展示字段（封面/专辑/歌词/
                    # 艺术家），绝不覆盖 url —— 分享页地址可能是低码率副本。
                    missing = [
                        key for key in ("cover", "album", "lyric", "singer", "duration_ms")
                        if not _clean_meta(data.get(key))
                    ]
                    if missing:
                        share = await self._qishui_share_parse(req_link or link)
                        if share:
                            for key in missing:
                                if _clean_meta(share.get(key)):
                                    data[key] = share[key]

        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}

        # 字段缺失/占位符不展示，并按候选路径兜底，避免出现
        # “曲名：—”与“艺人：未知艺术家”（汽水音乐原声/无版权曲目）这类上游噪声。
        mf = _extract_music_fields(
            data,
            j,
            title_p=title_p,
            author_p=author_p,
            cover_p=cover_p,
            audio_p=audio_p,
            lyric_p=lyric_p,
            album_p=album_p,
            size_p=size_p,
            level_p=level_p,
        )
        title = mf["title"]
        author = mf["author"]
        cover = mf["cover"]
        audio = mf["audio"]

        if dbg:
            try:
                logger.info(
                    "[BKtools][debug] 音乐解析(%s) data: title=%r, author=%r, audio=%r, album=%r, size=%r, format=%r, level=%r, bitrate=%r, raw_data=%s",
                    plat,
                    title,
                    author,
                    audio,
                    mf["album"],
                    mf["size"],
                    mf["format"],
                    mf["level"],
                    mf["bitrate"],
                    str(data)[:dbg_len],
                )
            except Exception:
                pass

        # 标题/艺人为空时留一条诊断日志（不含凭据），便于定位上游字段变动
        if not title or not author:
            try:
                data_keys = (
                    sorted(data.keys())[:20] if isinstance(data, dict) else type(data).__name__
                )
            except Exception:
                data_keys = "?"
            logger.info(
                "[BKtools] 音乐解析字段缺失（平台=%s，缺失=%s，data_keys=%s）",
                plat,
                ",".join(n for n, v in (("title", title), ("author", author)) if not v) or "-",
                data_keys,
            )

        # 没有可播地址时整条结果不可用，给出友好提示而不是一张空卡片
        if not audio:
            logger.warning("音乐解析未返回可播直链（平台=%s，链接=%s）", plat, req_link)
            await event.send(
                event.plain_result(
                    "MV 解析失败：没有拿到可播放的视频直链，请稍后重试或换一个分享链接。"
                    if str(mf.get("mtype") or "").strip().lower() == "mv"
                    else "音乐解析失败：接口未返回可播放的音频直链，请稍后重试或换一个分享链接。"
                )
            )
            return

        is_mv = str(mf.get("mtype") or "").strip().lower() == "mv"
        gear_links: List[Tuple[str, str]] = []
        if is_mv:
            qualities = data.get("qualities") if isinstance(data, dict) else None
            picked = _select_mv_gear(qualities, _normalize_mv_level(level)) if level else None
            if picked:
                # 用户在命令里点了画质：主档换成它，其余展示字段跟着走
                audio = str(picked.get("url") or "")
                mf = {
                    **mf,
                    "audio": audio,
                    "level": picked.get("label") or picked.get("level") or "",
                    "size": picked.get("size_label") or "",
                    "bitrate": _format_bitrate(picked.get("br")),
                    "codec": picked.get("codec") or "",
                }
            gear_links = [
                (str(item.get("label") or item.get("level") or ""), str(item.get("url") or ""))
                for item in (qualities or [])
                if isinstance(item, dict) and _is_http_url(item.get("url"))
            ]
            text = _format_music_card(
                plat, mf, gear_links=gear_links, selected_url=str(audio or "")
            )
        else:
            text = _format_music_card(plat, mf)
        await self._send_music_result(
            event,
            text,
            cover=str(cover or ""),
            audio=str(audio or ""),
            req_link=req_link,
            msg_cfg=msg_cfg,
            is_mv=is_mv,
        )

    async def _send_music_result(
        self,
        event: AstrMessageEvent,
        text: str,
        *,
        cover: str = "",
        audio: str = "",
        req_link: str = "",
        msg_cfg: Optional[Dict[str, Any]] = None,
        is_mv: bool = False,
    ) -> None:
        """发送音乐解析结果。

        官方机器人（不支持合并转发 + 能渲染 Markdown）收敛为「单张播放器卡片」：
        封面内嵌进卡片、音频直链成为可点击的 `[▶ 播放音乐]`；开启
        message.official_card_only 时不再单独发送语音本体，只有卡片发送失败
        才补发，保证用户至少能听。其他平台保持原有行为（语音 → 文本 → 封面）。

        is_mv=True 时按「MV 播放器」出卡片：封面按 16:9 摆（`_format_mv_card`
        已把字段换成 标题/作者/画质/视频直链），且不发语音（MV 是视频不是音频）。
        """
        msg_cfg = msg_cfg or {}
        # 发送文本消息和封面（官方机器人走「单张播放器卡片」）
        music_caps = self._adapter_caps(event)
        style = self._output_style(event)
        # card：播放器卡片；markdown：Markdown 文本；forward：合并转发；plain：逐条纯文本
        md_on = style in ("card", "markdown")
        card_mode = style == "card"
        # 显式写死 official_card_only=false 时尊重原配置，否则由合并输出兜底。
        # msg_cfg 可能只是调用方传来的子集，runtime config 也要一并检查。
        runtime_msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        explicit_card_only_off = any(
            not bool(cfg.get("official_card_only"))
            for cfg in (msg_cfg, runtime_msg_cfg)
            if "official_card_only" in cfg
        )
        card_only = card_mode and (
            self._official_card_only_enabled(event)
            or (
                self._official_merge_output_enabled(event)
                and not explicit_card_only_off
            )
        )
        want_voice = (
            bool(msg_cfg.get("send_voice_message"))
            and bool(audio)
            and bool(music_caps.get("voice"))
            and not is_mv
        )
        card_sent = False

        # 语音（音频本体）：常规顺序先发；单卡片模式下推迟，只在卡片发送失败时兜底
        if want_voice and not card_only:
            await self._send_voice_preview(event, audio, msg_cfg)

        if not music_caps["forward"]:
            # 不支持 Nodes（QQ 官方机器人 / 微信系）：卡片文本逐条发送。
            # 官方机器人渲染播放器卡片（内嵌封面），音频/歌词等长链接成为可
            # 点击的 Markdown 链接（有 keyboard 权限时为按钮），卡片发送失败
            # 兜底纯文本。
            if card_mode:
                rows: List[Any] = []
                if self._official_buttons_enabled(event):
                    rows = self._official_button_rows(text, req_link or "")
                music_cover = str(cover or "").strip()
                # MV 用 16:9 画框（播放器观感），普通音乐仍是 1:1 封面
                music_size = None
                if music_cover:
                    box = (560, 315) if is_mv else (300, 300)
                    music_size = await self._cover_markdown_size(music_cover, *box)
                card_md = _render_player_card_md(
                    text,
                    cover_url=music_cover,
                    buttons_enabled=bool(rows),
                    cover_size=music_size,
                )
                logger.info(
                    "BKtools v%s 官方机器人音乐播放器卡片已渲染"
                    "（封面=%s, 按钮=%s%s）",
                    PLUGIN_VERSION, bool(music_cover), bool(rows),
                    ""
                    if rows
                    else "；按钮未启用（组件缺失/配置关闭/冷却中/无可跳转链接）",
                )
                if rows:
                    outcome = await self._send_official_card(
                        event, card_md, rows, "音乐卡片"
                    )
                else:
                    outcome = await self._dispatch_send(
                        event,
                        self._text_result(event, card_md, markdown=True),
                        "音乐卡片",
                        retry_same_payload=True,
                    )
                if outcome == "ok":
                    card_sent = True
                else:
                    await event.send(event.plain_result(text))
            elif md_on:
                # 有 Markdown 但不能内嵌图片的平台：加粗标签 + 保留完整链接，
                # 封面随后单独发送（不放 ![]()，否则会原样显示语法）
                await event.send(
                    self._text_result(event, _markdownize_card_text(text), markdown=True)
                )
            else:
                await event.send(self._text_result(event, text))
            # 封面：只有「已内嵌进卡片且卡片确实发出」才跳过，否则会丢封面
            if cover and not (card_mode and card_sent):
                ci = _make_image_node(str(cover))
                if ci:
                    await event.send(event.chain_result([ci]))
            if card_only and want_voice:
                if card_sent:
                    logger.info(
                        "音乐：官方机器人只发卡片，已跳过语音/音频本体"
                        "（卡片内「▶ 播放音乐」仍可点击；"
                        "如需保留语音请关闭 message.official_card_only）"
                    )
                else:
                    # 卡片没发出去时补发语音，保证至少能听
                    await self._send_voice_preview(event, audio, msg_cfg)
        elif msg_cfg.get("pack_forward") and cover:
            name, uid = self._bot_identity(event)
            cov_node = _make_image_node(str(cover))
            nodes = [Node(name=name, uin=uid, content=[Plain(text)])]
            if cov_node:
                nodes.append(Node(name=name, uin=uid, content=[cov_node]))
            await event.send(event.chain_result([Nodes(nodes)]))
        else:
            await event.send(event.plain_result(text))
            if cover:
                ci = _make_image_node(str(cover))
                if ci:
                    await event.send(event.chain_result([ci]))

    def _cmd_arg(self, event: AstrMessageEvent, *aliases: str) -> str:
        """取出命令后的参数文本。

        不能假设命令一定在消息开头：群里「引用回复」时 AstrBot 会把被引用
        内容的前缀一并拼进 message_str，前面还会出现 `[At:xxx]`、引用摘要等
        占位符。原先用 startswith 判断，命令匹配上了却取不到参数，表现为
        `/bk点歌 2` 被当成「没带序号」。这里改为定位命令词最后一次出现的位置，
        并校验其后必须紧跟空白，避免 `bk点歌单` 之类的误匹配。
        """
        candidates: List[str] = []
        for raw in (
            getattr(event, "message_str", "") or "",
            event.get_message_str() if hasattr(event, "get_message_str") else "",
        ):
            text = str(raw or "").strip()
            if text and text not in candidates:
                candidates.append(text)
        for t in candidates:
            for a in aliases:
                for p in (f"/{a}", a):
                    idx = t.rfind(p)
                    while idx >= 0:
                        end = idx + len(p)
                        if end >= len(t) or t[end] in " \t\r\n\u3000":
                            tail = t[end:].strip()
                            if tail:
                                return tail
                            break
                        idx = t.rfind(p, 0, idx)
        return ""

    def _cmd_index_arg(self, event: AstrMessageEvent, *aliases: str) -> int:
        """解析命令里的序号：优先 AstrBot 注入的 parsed_params，再退回文本提取。

        AstrBot 的 CommandFilter 会按 handler 签名把参数放进
        `event.get_extra("parsed_params")`；它和文本解析互为兜底，避免任一
        路径失效时命令直接不可用。数字提取兼容全角（２）和混入表情占位的情况。
        """
        for key in ("index", "arg", "num"):
            try:
                params = event.get_extra("parsed_params") or {}
            except Exception:
                params = {}
            if isinstance(params, dict) and key in params:
                found = _first_int(str(params.get(key) or ""))
                if found:
                    return found
        return _first_int(self._cmd_arg(event, *aliases))

    def _updates_cfg(self) -> Dict[str, Any]:
        return _cfg(self.config, "updates", default={}) or {}

    async def _github_bytes(self, url: str, max_bytes: int) -> bytes:
        safe_url = await _validate_public_http_url(url)
        timeout_sec, ua = self._http_cfg()
        reliability = self._http_reliability_cfg()
        return await self._http_client.request_bytes(
            "GET",
            safe_url,
            timeout_sec=max(10, timeout_sec),
            user_agent=ua,
            max_response_bytes=max_bytes,
            retries=max(0, min(int(reliability.get("retry_count", 2) or 0), 3)),
            backoff_sec=max(
                0.0, min(float(reliability.get("retry_backoff_ms", 500) or 0) / 1000, 5.0)
            ),
            circuit_threshold=max(
                1, min(int(reliability.get("circuit_failure_threshold", 5) or 5), 20)
            ),
            circuit_recovery_sec=max(
                5, min(int(reliability.get("circuit_recovery_sec", 60) or 60), 3600)
            ),
            allow_redirects=True,
            max_redirects=5,
        )

    async def _check_github_update(self) -> UpdateInfo:
        release_error: Optional[Exception] = None
        try:
            raw = await self._github_bytes(f"{GITHUB_API}/releases/latest", 1024 * 1024)
            release = self._loads_response_json(raw)
            latest = str(release.get("tag_name") or "").strip()
            download_url = str(release.get("zipball_url") or "").strip()
            if latest and download_url:
                compare_versions(latest, PLUGIN_VERSION)
                return UpdateInfo(
                    current_version=f"v{PLUGIN_VERSION}",
                    latest_version=latest,
                    download_url=download_url,
                    source="GitHub Release",
                    release_url=str(release.get("html_url") or ""),
                    notes=str(release.get("body") or "")[:1000],
                )
        except Exception as ex:
            release_error = ex
            logger.info("读取 GitHub Release 失败，回退到默认分支: %s", ex)

        try:
            repo_raw = await self._github_bytes(GITHUB_API, 512 * 1024)
            repo_info = self._loads_response_json(repo_raw)
            branch = str(repo_info.get("default_branch") or "main").strip()
            if not re.fullmatch(r"[0-9A-Za-z._/-]+", branch) or ".." in branch:
                raise ValueError("GitHub 默认分支名称异常")
            metadata_url = (
                f"https://raw.githubusercontent.com/{REPOSITORY}/{branch}/metadata.yaml"
            )
            metadata_raw = await self._github_bytes(metadata_url, 128 * 1024)
            latest = metadata_version(metadata_raw.decode("utf-8-sig"))
            return UpdateInfo(
                current_version=f"v{PLUGIN_VERSION}",
                latest_version=latest,
                download_url=f"https://codeload.github.com/{REPOSITORY}/zip/refs/heads/{branch}",
                source=f"GitHub {branch} 分支",
                release_url=f"https://github.com/{REPOSITORY}",
            )
        except Exception as branch_error:
            raise RuntimeError(
                f"无法检查 GitHub 更新；Release: {release_error or '无可用版本'}；仓库分支: {branch_error}"
            ) from branch_error

    @filter.command("bk版本")
    @_event_scoped()
    async def cmd_version(self, event: AstrMessageEvent):
        """显示插件版本与更新仓库。"""
        await event.send(
            event.plain_result(
                f"BKtools v{PLUGIN_VERSION}\n"
                f"运行文件：{os.path.abspath(__file__)}\n"
                f"更新仓库：https://github.com/{REPOSITORY}\n"
                "管理员可使用 /bk检查更新 和 /bk更新插件。"
            )
        )

    @filter.command("bk检查更新")
    @_event_scoped()
    @_management_only
    async def cmd_check_update(self, event: AstrMessageEvent):
        """从官方 GitHub 仓库检查新版本。"""
        try:
            info = await self._check_github_update()
            if info.available:
                text = (
                    f"发现 BKtools 新版本：{info.latest_version}\n"
                    f"当前版本：v{PLUGIN_VERSION}\n来源：{info.source}\n"
                    "使用 /bk更新插件 可下载并安装，安装后必须重启 AstrBot。"
                )
            else:
                text = f"BKtools 当前已是最新版本：v{PLUGIN_VERSION}（{info.source}）"
            await event.send(event.plain_result(text))
        except Exception as ex:
            logger.warning("检查插件更新失败: %s", ex)
            await event.send(event.plain_result(f"检查更新失败：{ex}"))

    @filter.command("bk更新插件")
    @_event_scoped()
    @_management_only
    async def cmd_update_plugin(self, event: AstrMessageEvent):
        """从官方 GitHub 仓库下载、验证、备份并安装新版本。"""
        cfg = self._updates_cfg()
        if not bool(cfg.get("self_update_enabled", True)):
            await event.send(event.plain_result("插件自更新已在后台配置中关闭。"))
            return
        if self._update_lock.locked():
            await event.send(event.plain_result("已有插件更新任务正在执行，请稍后再试。"))
            return
        async with self._update_lock:
            try:
                info = await self._check_github_update()
                if not info.available:
                    await event.send(event.plain_result(f"当前已是最新版本：v{PLUGIN_VERSION}"))
                    return
                max_mb = max(1, min(int(cfg.get("max_download_mb", 20) or 20), 100))
                archive = await self._github_bytes(info.download_url, max_mb * 1024 * 1024)
                backup, count = await asyncio.to_thread(
                    install_archive,
                    archive,
                    os.path.dirname(os.path.abspath(__file__)),
                    expected_version=info.latest_version,
                )
                await event.send(
                    event.plain_result(
                        f"BKtools 已更新到 {info.latest_version}，共替换 {count} 个文件。\n"
                        f"备份目录：{backup}\n"
                        "请立即完整重启 AstrBot 后再继续使用插件。"
                    )
                )
            except Exception as ex:
                logger.exception("插件自更新失败")
                await event.send(event.plain_result(f"插件更新失败，已尽量回滚：{ex}"))

    @filter.command("bk状态")
    @_event_scoped()
    @_management_only
    async def cmd_status(self, event: AstrMessageEvent):
        """查看当前群/会话的有效配置与运行状态。"""
        self._prune_runtime_caches(force=True)
        cfg = self._runtime_config()
        features = self._runtime_features_var.get() or {}
        trigger = _cfg(cfg, "trigger", default={}) or {}
        message = _cfg(cfg, "message", default={}) or {}
        group_control = _cfg(self.config, "group_control", default={}) or {}
        scope = self._runtime_scope()
        active = len(self._active_parse_tasks.get(scope, set()))
        states = self._runtime_manager.state_counts(scope)
        state_text = "、".join(f"{key}={value}" for key, value in sorted(states.items())) or "无"
        open_circuits = sum(
            1 for state in self._runtime_manager.circuits.values() if state.opened_until > time.time()
        )
        uptime = max(0, int(time.time() - self._started_at))
        try:
            shared_entries, shared_hits = self._shared_dedup.stats()
        except Exception:
            shared_entries, shared_hits = 0, 0
        feature_text = "、".join(
            name
            for key, name in (
                ("short_video", "短视频"),
                ("douyin_profile", "抖音主页"),
                ("netease", "网易云"),
                ("music", "音乐链接"),
            )
            if features.get(key, True)
        ) or "无"
        text = (
            "【BKtools 当前状态】\n"
            f"会话：{scope}\n"
            f"群聊模式：{group_control.get('mode', 'all')}\n"
            f"可用功能：{feature_text}\n"
            f"自动短视频：{bool(trigger.get('auto_short_video', True))}\n"
            f"自动主页：{bool(trigger.get('auto_douyin_profile', True))}\n"
            f"自动音乐：{bool(trigger.get('auto_music_link', True))}\n"
            f"合并转发：{bool(message.get('pack_forward', True))}\n"
            f"活动解析任务：{active}\n"
            f"任务状态：{state_text}\n"
            f"接口熔断：{open_circuits}\n"
            f"活动发放：{self._open_api_status_text()}\n"
            f"HTTP 会话：{'已连接' if self._http_client.session and not self._http_client.session.closed else '未建立'}\n"
            f"去重缓存：{len(self._dedup_cache)}\n"
            f"共享去重：{shared_entries} 条（累计触发 {shared_hits} 次）\n"
            f"防互踩拦截：机器人 {self._dedup_skip_stat.get('bot', 0)} / "
            f"指纹 {self._dedup_skip_stat.get('fp', 0)} / "
            f"去重 {self._dedup_skip_stat.get('dedup', 0)} / "
            f"熔断 {self._dedup_skip_stat.get('loop', 0)}\n"
            f"点歌缓存：{len(self._netease_pick_cache)}\n"
            f"运行时长：{uptime // 3600} 小时 {(uptime % 3600) // 60} 分钟"
        )
        await event.send(event.plain_result(text))

    @filter.command("bk诊断")
    @_event_scoped()
    @_management_only
    async def cmd_diagnostics(self, event: AstrMessageEvent):
        """检查依赖、接口配置与关键安全控制。"""
        cfg = self._runtime_config()
        trigger = _cfg(cfg, "trigger", default={}) or {}
        checks: List[str] = []
        checks.append(f"ℹ️ 插件版本：v{PLUGIN_VERSION}")
        checks.append(f"ℹ️ 运行文件：{os.path.abspath(__file__)}")
        for label, path in (
            ("短视频接口", ("short_video", "endpoint")),
            ("网易云搜索", ("netease", "search_endpoint")),
            ("网易云解析", ("netease", "link_parse_endpoint")),
        ):
            value = str(_cfg(cfg, *path, default="") or "").strip()
            parsed = urlparse(value)
            ok = bool(value and parsed.scheme in {"http", "https"} and parsed.hostname)
            checks.append(f"{'✅' if ok else '❌'} {label}：{'已配置' if ok else '地址无效或为空'}")
        xhs = _cfg(cfg, "xhs_parse", default={}) or {}
        if not isinstance(xhs, dict):
            xhs = {}
        xhs_endpoint = str(xhs.get("endpoint") or "").strip()
        xhs_parsed = urlparse(xhs_endpoint)
        xhs_ok = bool(
            xhs.get("enable", False)
            and xhs_endpoint
            and xhs_parsed.scheme in {"http", "https"}
            and xhs_parsed.hostname
        )
        if xhs_ok:
            xhs_state = "专属接口生效" + (
                "，失败回落通用" if xhs.get("fallback_to_common", True) else "，失败直接报错"
            )
        elif xhs.get("enable", False):
            xhs_state = "已启用但地址为空或无效，按通用接口处理"
        else:
            xhs_state = "未启用，按通用接口处理"
        checks.append(f"{'✅' if xhs_ok else 'ℹ️'} 小红书接口：{xhs_state}")
        endpoint_entries = self._parse_endpoint_entries(cfg)
        raw_endpoint_cfg = _cfg(cfg, "parse_endpoints", default=[]) or []
        if isinstance(raw_endpoint_cfg, dict):
            raw_endpoint_cfg = list(raw_endpoint_cfg.values())
        configured_endpoints = (
            len([x for x in raw_endpoint_cfg if isinstance(x, dict)])
            if isinstance(raw_endpoint_cfg, list)
            else 0
        )
        if endpoint_entries:
            bits = []
            for entry in sorted(
                endpoint_entries, key=lambda e: (e["priority"], e["index"])
            ):
                flag = "唯一" if entry["unique"] else "并列"
                fallback = "可降级" if entry["fallback"] else "不降级"
                bits.append(
                    f"{_PARSE_PLATFORM_LABELS.get(entry['platform'], entry['platform'])}"
                    f"/{entry['name']}（P{entry['priority']}，{flag}，{fallback}）"
                )
            shown = "；".join(bits[:6]) + ("…" if len(bits) > 6 else "")
            checks.append(f"✅ 平台接口：{len(endpoint_entries)} 条 —— {shown}")
        elif configured_endpoints:
            checks.append(
                f"⚠️ 平台接口：已配置 {configured_endpoints} 条，但没有可用条目"
                "（地址为空/不是 http(s)/被停用），请求会落到总解析接口"
            )
        else:
            checks.append("ℹ️ 平台接口：未配置，全部链接走总解析接口")
        aggregate_fallback = bool(
            _cfg(cfg, "short_video", "aggregate_fallback", default=False)
        )
        checks.append(
            "ℹ️ 总接口降级："
            + (
                "开（平台接口失败会请求总解析接口）"
                if aggregate_fallback
                else "关（平台接口失败只报该接口错误，不再请求总接口）"
            )
        )
        checks.append(f"{'✅' if shutil.which('ffmpeg') else '⚠️'} ffmpeg：{'可用' if shutil.which('ffmpeg') else '未找到，语音转换不可用'}")
        try:
            import pydub  # noqa: F401
            pydub_ok = True
        except ImportError:
            pydub_ok = False
        checks.append(f"{'✅' if pydub_ok else '⚠️'} pydub：{'可用' if pydub_ok else '未安装，语音转换不可用'}")
        try:
            await _validate_public_http_url("http://127.0.0.1/")
        except ValueError:
            ssrf_ok = True
        else:
            ssrf_ok = False
        checks.append(f"{'✅' if ssrf_ok else '❌'} URL 安全防护：{'正常' if ssrf_ok else '异常'}")
        now = time.time()
        opened = [
            state for state in self._runtime_manager.circuits.values()
            if state.opened_until > now
        ]
        failures = sum(state.failures for state in self._runtime_manager.circuits.values())
        last_errors = [state.last_error for state in self._runtime_manager.circuits.values() if state.last_error]
        checks.append(f"{'⚠️' if opened else '✅'} 接口健康：失败计数 {failures}，熔断 {len(opened)}")
        if last_errors:
            sanitized = re.sub(r"https?://[^\s]+", "[URL已隐藏]", last_errors[-1])
            checks.append(f"ℹ️ 最近错误：{sanitized[:160]}")
        alist_cfg = _cfg(cfg, "alist", default={}) or {}
        if alist_cfg.get("enable"):
            alist_ok = all(alist_cfg.get(key) for key in ("url", "username", "password"))
            checks.append(f"{'✅' if alist_ok else '❌'} Alist：{'配置完整' if alist_ok else '缺少地址或账号密码'}")
        open_api_cfg = self._open_api_cfg()
        if open_api_cfg.get("enabled"):
            api_key = str(open_api_cfg.get("api_key") or "").strip()
            has_key = bool(api_key) and _SENSITIVE_REDACTED_KEY_RE.search(api_key) is None
            checks.append(
                "✅ 开放 API：已启用，接口 Key 已配置"
                if has_key
                else "❌ 开放 API：已启用，但接口 Key 为空或仍是脱敏值"
            )
        else:
            checks.append("⚠️ 开放 API：未启用，/bk领奖 活动发放不可用")
        campaigns_raw = self._campaigns_raw()
        if campaigns_raw:
            checks.append(f"✅ 活动配置：共 {len(campaigns_raw)} 个活动")
        else:
            checks.append("⚠️ 活动配置：未配置任何活动（campaigns 为空）")
        # 适配器识别自检：平台名 / 识别方式 / 输出档位 / 能力位
        try:
            caps = self._adapter_caps(event)
            msg_cfg_diag = _cfg(cfg, "message", default={}) or {}
            style = self._output_style(event)
            style_label = {
                "card": "播放器卡片（单条）",
                "markdown": "Markdown 文本",
                "forward": "合并转发",
                "plain": "纯文本 + 独立图片",
            }.get(style, style)
            checks.append(
                f"ℹ️ 平台适配器：{caps.get('name') or '未知'}"
                f"｜档案：{caps.get('profile')}"
                f"｜识别：{caps.get('matched_by')}"
                f"｜输出档位：{style_label}"
            )
            checks.append(
                "ℹ️ 适配器能力："
                f"合并转发{'✓' if caps.get('forward') else '✗'}"
                f"｜文件{'✓' if caps.get('file') else '✗'}"
                f"｜Markdown{'✓' if caps.get('markdown') else '✗'}"
                f"｜卡片{'✓' if caps.get('card') else '✗'}"
                f"｜内嵌图{'✓' if caps.get('inline_image') else '✗'}"
                f"｜语音{'✓' if caps.get('voice') else '✗'}"
                f"｜Markdown API{'✓' if self._markdown_api_available(event) else '✗'}"
                f"｜按钮组件{'✓' if _BUTTONS_READY else '✗'}"
                f"｜分片{caps.get('text_chunk_chars')}"
            )
            checks.append(
                "ℹ️ 输出配置："
                f"official_markdown={bool(msg_cfg_diag.get('official_markdown', True))}"
                f"，official_buttons={bool(msg_cfg_diag.get('official_buttons', True))}"
                f"，official_strip_at={bool(msg_cfg_diag.get('official_strip_at', True))}"
                f"，official_card_only={bool(msg_cfg_diag.get('official_card_only', True))}"
                f"，pack_forward={bool(msg_cfg_diag.get('pack_forward', True))}"
            )
            if caps.get("markdown") or caps.get("name") == "qq_official":
                md_on = self._official_markdown_enabled(event)
                checks.append(
                    f"{'✅' if md_on else '⚠️'} 官方机器人：v{PLUGIN_VERSION}，Markdown 排版"
                    f"{'已启用' if md_on else '未启用（检查 message.official_markdown）'}"
                )
                checks.append(
                    "ℹ️ 非@消息：需在 QQ 开放平台开通「接收所有消息」，且群主在群设置"
                    "里把机器人消息范围改为「接收全部消息」，否则群里必须 @ 机器人才触发"
                )
                checks.append("ℹ️ 渲染自检：发送 /bk卡片测试 可直接验证 Markdown 与按钮是否生效")
                if not _BUTTONS_READY:
                    checks.append(
                        "⚠️ 按钮组件缺失：当前 AstrBot 无 ActionRow/Button，需升级 AstrBot；"
                        "卡片正文链接仍可单击跳转"
                    )
                elif not bool(msg_cfg_diag.get("official_buttons", True)):
                    checks.append(
                        "⚠️ 按钮已关闭：message.official_buttons=false；"
                        "卡片正文链接仍可单击跳转"
                    )
                else:
                    checks.append(
                        "ℹ️ 按钮：QQ 自定义 keyboard 属「内邀开通」能力，未开通时自动降级为正文链接"
                    )
        except Exception:
            pass
        # 唤醒 / 会话占用自检：这两项决定「不 @ 能不能触发」以及
        # 「消息会不会被 follow-up 吞掉」，属于 AstrBot 核心而非插件逻辑。
        try:
            from astrbot.core.utils.session_waiter import (
                FILTERS as _SESSION_FILTERS,
                USER_SESSIONS as _USER_SESSIONS,
            )

            busy = False
            for _sf in tuple(_SESSION_FILTERS):
                try:
                    _sid = _sf.filter(event)
                except Exception:
                    continue
                _session = _USER_SESSIONS.get(_sid)
                if _session and not _session.session_controller.future.done():
                    busy = True
                    break
            checks.append(
                "⚠️ 会话占用：当前会话有活跃的 Agent 运行，新消息会被当成追问"
                "（follow-up）吞掉，插件 handler 根本不会执行——这是「发链接不回话」"
                "最常见的原因，等它跑完或重启 AstrBot 再试"
                if busy
                else "✅ 会话占用：当前无活跃 Agent 运行，消息会正常进入插件"
            )
        except Exception as ex:
            checks.append(f"ℹ️ 会话占用：无法检测（{type(ex).__name__}）")
        try:
            astrbot_cfg = self.context.get_config()
            wake_prefix = list(astrbot_cfg.get("wake_prefix") or [])
            checks.append(
                "ℹ️ 唤醒前缀："
                + ("、".join(str(p) for p in wake_prefix) if wake_prefix else "（未设置）")
            )
            provider_cfg = astrbot_cfg.get("provider_settings") or {}
            checks.append(
                "ℹ️ 群聊 LLM："
                + (
                    "已启用（未 @ 的普通消息会交给大模型；模型一超时就会占住会话，"
                    "建议给机器人配响应快的模型，或在群聊里关闭 LLM 自动回复）"
                    if bool(provider_cfg.get("enable", True))
                    else "已关闭（群消息只由插件处理，不会占用会话）"
                )
            )
            ltm_cfg = astrbot_cfg.get("provider_ltm_settings") or {}
            active_cfg = ltm_cfg.get("active_reply") or {}
            checks.append(
                "ℹ️ 群聊主动回复：已开启（未 @ 的消息也会交给大模型）"
                f"；自动解析 handler 优先级={_AUTO_HANDLER_PRIORITY}，"
                "会抢在它前面处理链接，解析期间该消息不会再被模型回答"
                if bool(active_cfg.get("enable", False))
                else "✅ 群聊主动回复：未开启，未 @ 的链接只由插件处理"
            )
            checks.append(
                "ℹ️ 自动解析："
                f"短视频{'开' if trigger.get('auto_short_video', True) else '关'}"
                f"／主页{'开' if trigger.get('auto_douyin_profile', True) else '关'}"
                f"／音乐{'开' if trigger.get('auto_music_link', True) else '关'}"
                f"；优先级={_AUTO_HANDLER_PRIORITY}"
                "（低于内置会话控制，高于内置群聊回复）"
            )
            batch_diag = _cfg(self._runtime_config(), "batch_output", default={}) or {}
            mode_diag = str(
                msg_cfg_diag.get("batch_full_response_mode", "file") or "file"
            ).strip().lower()
            transport_diag = str(
                batch_diag.get("file_transport", "auto") or "auto"
            ).strip().lower()
            if not bool(batch_diag.get("direct_json_enabled", False)):
                checks.append("ℹ️ 大批量输出：未开启（不会走 JSON 文件或打包消息）")
            elif bool(batch_diag.get("official_card_mode", True)) and caps.get(
                "card"
            ) and self._official_markdown_enabled(event):
                checks.append(
                    "ℹ️ 大批量输出：官方机器人改发单卡片"
                    "（不输出完整 JSON；超出卡片的图片由「原始链接」回看）"
                )
            elif mode_diag != "file":
                checks.append("ℹ️ 大批量输出：forward（按配置显式发送打包合并转发）")
            else:
                hint = {
                    "auto": "base64 优先，可跨容器",
                    "base64": "强制 base64，可跨容器",
                    "path": "本地路径，仅同容器/共享卷可用",
                }.get(transport_diag, transport_diag)
                checks.append(
                    "ℹ️ 大批量输出：file / "
                    f"{transport_diag}（{hint}）"
                    f"｜平台文件能力{'✓' if caps.get('file') else '✗（自动改走打包消息）'}"
                    "；AstrBot 与协议端分容器时请用 auto 或 base64"
                )
        except Exception:
            pass
        arg = self._cmd_arg(event, "bk诊断")
        link = next(iter(_extract_urls(arg)), "")
        if link:
            try:
                normalized = await self._normalize_share_link(link)
                platform = _link_platform(normalized) or "unknown"
                parsed_norm = urlparse(normalized)
                shown = f"{parsed_norm.scheme}://{parsed_norm.netloc}{parsed_norm.path}"
                chain = self._short_video_candidates(normalized)
                route = []
                for candidate in chain:
                    host = _url_host(str(candidate.get("endpoint") or "")) or "未配置"
                    route.append(f"{self._endpoint_label(candidate)}@{host}")
                checks.append(
                    "🧭 链接路由预演：平台="
                    f"{_PARSE_PLATFORM_LABELS.get(platform, platform)}；"
                    f"规范化后={shown}"
                )
                checks.append("    " + " → ".join(route))
            except Exception as ex:
                checks.append(f"🧭 链接路由预演失败：{type(ex).__name__}")
        await event.send(event.plain_result("【BKtools 诊断】\n" + "\n".join(checks)))

    @filter.command("bk卡片测试")
    @_event_scoped()
    @_management_only
    async def cmd_card_test(self, event: AstrMessageEvent, image_url: str = ""):
        """发送一张官方机器人 Markdown 卡片样张，验证渲染与按钮权限。

        用法：
        - `/bk卡片测试 [封面图片URL]`：视频卡片样张；
        - `/bk卡片测试 图集 <图片URL...>`：图集卡片样张（验证多图内嵌版式）；
        - `/bk卡片测试 实况 <图片URL...>`：实况卡片样张（封面 + 实况按钮）。
        说明：若看到 `##`、`**`、`![]()` 原样出现，说明适配器/平台未启用 Markdown；
        开启 message.official_buttons 时样张会附带按钮，用于验证 keyboard 权限。
        """
        caps = self._adapter_caps(event)
        if not caps.get("card"):
            await event.send(
                event.plain_result(
                    f"当前平台「{caps.get('name') or '未知'}」没有「播放器卡片」能力"
                    f"（档案 {caps.get('profile')}，输出档位 {caps.get('style')}），"
                    "Markdown 卡片不适用。\n"
                    "想看当前平台的实际输出方式，发送 /bk适配器。"
                )
            )
            return
        if not self._markdown_api_available(event):
            await event.send(
                event.plain_result(
                    "当前 AstrBot 版本的 MessageChain 不支持 use_markdown 标记，"
                    "发不出 Markdown 卡片。请升级 AstrBot 后重试（插件要求 v4.10.4+）。"
                )
            )
            return
        md_on = self._official_markdown_enabled(event)
        if not md_on:
            await event.send(
                event.plain_result(
                    "Markdown 排版已被关闭：请在 WebUI 插件配置 message.official_markdown 中开启。"
                )
            )
            return
        raw = str(image_url or "").strip()
        parts = raw.split()
        urls = [p for p in parts if p.startswith(("http://", "https://"))]
        gallery_mode = ""
        if any(p in ("图集", "gallery", "image") for p in parts):
            gallery_mode = "image"
        elif any(p in ("实况", "live") for p in parts):
            gallery_mode = "live"
        cover = urls[0] if urls else _DEMO_COVER_URL
        cover_source = "自定义 URL" if urls else "样张封面"
        gallery_images: List[str] = []
        gallery_sizes: List[Optional[Tuple[int, int]]] = []
        if gallery_mode:
            # 图集/实况样张：参数里的图片全部内嵌，没给图片就退回样张封面
            gallery_images = urls or [cover]
            if len(gallery_images) > 1:
                gallery_sizes = await self._gallery_markdown_sizes(gallery_images)
            count = len(gallery_images)
            sample_lines = [
                "标题：图集卡片测试" if gallery_mode == "image" else "标题：实况卡片测试",
                f"类型：{'图集' if gallery_mode == 'image' else '实况'}",
                "作者：BKtools",
                f"平台：{caps.get('name')}",
                f"图集：共 {count} 张",
            ]
            if gallery_mode == "live":
                sample_lines.extend(
                    (
                        f"实况：共 {count} 个",
                        f"实况封面：共 {count} 张",
                        "实况链接：https://example.com/bktools-live-1.mp4",
                    )
                )
            sample = "\n".join(sample_lines)
        else:
            sample = "\n".join(
                [
                    "标题：卡片渲染测试",
                    "作者：BKtools",
                    f"平台：{caps.get('name')}",
                    "时长：00:20",
                    "大小：1.20MB",
                    "画质：original",
                    "原声：BKtools 创作的原声",
                    "视频直链：https://example.com/bktools-card-test.mp4",
                ]
            )
        btn_on = self._official_buttons_enabled(event)
        rows = self._official_button_rows(sample, "") if btn_on else []
        # 样张与真实图集卡片同版式（网格列数/小图尺寸跟随配置），
        # 否则自检看到的版式和线上不一致，等于白测
        demo_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        demo_grid = _gallery_grid_cols(demo_cfg)
        card_md = _render_player_card_md(
            sample,
            cover_url=cover,
            buttons_enabled=bool(rows),
            gallery_images=gallery_images,
            gallery_sizes=gallery_sizes,
            grid_cols=demo_grid,
            grid_thumb_px=_gallery_grid_thumb(demo_cfg),
            lead_image=_gallery_lead_image(demo_cfg),
            compact_meta=bool(demo_grid),
        )
        logger.info(
            "BKtools v%s 卡片测试：平台=%s，Markdown API=%s，按钮=%s，封面=%s（%s），内嵌图=%d",
            PLUGIN_VERSION, caps.get("name"), True, bool(rows), bool(cover),
            cover_source, len(gallery_images),
        )
        block_before = float(getattr(self, "_button_block_until", 0) or 0)
        if rows:
            outcome = await self._send_official_card(
                event, card_md, rows, "卡片测试"
            )
        else:
            outcome = await self._dispatch_send(
                event,
                self._text_result(event, card_md, markdown=True),
                "卡片测试",
                retry_same_payload=True,
            )
        if outcome != "ok":
            await event.send(
                event.plain_result(
                    "卡片发送失败，已按纯文本兜底。常见原因：机器人未获得 Markdown/keyboard "
                    "权限，或 AstrBot 适配器版本过旧（详见 AstrBot 日志）。"
                )
            )
        elif rows and float(getattr(self, "_button_block_until", 0) or 0) > block_before:
            await event.send(
                event.plain_result(
                    "按钮发送失败（多为未申请 keyboard 权限），已降级为无按钮卡片。"
                    "开通权限后 10 分钟内会自动重试。"
                )
            )
        # 自检结论：把「为什么没有封面/按钮」直接说清楚，避免反复猜
        raw_btn_on = bool(
            (_cfg(self._runtime_config(), "message", default={}) or {}).get(
                "official_buttons", True
            )
        )
        remain = max(
            0, int(float(getattr(self, "_button_block_until", 0) or 0) - time.time())
        )
        if not _BUTTONS_READY:
            btn_state = "✗ 组件缺失：当前 AstrBot 不含 ActionRow/Button，按钮发不出去（升级 AstrBot）"
        elif not raw_btn_on:
            btn_state = "✗ 配置关闭：把 message.official_buttons 改成开启"
        elif remain > 0:
            btn_state = f"⚠️ 冷却中（{remain} 秒）：上次被平台拒绝，冷却结束后自动重试"
        elif rows:
            btn_state = "✓ 已随卡片发出"
        else:
            btn_state = "⚠️ 未构造出按钮：卡片里没有可跳转的链接行"
        report = [
            f"封面：已写入 Markdown 图片（{cover_source}）；若卡片没显示图片，说明平台未转存该图",
            f"按钮：{btn_state}",
            f"卡片：{'Markdown 渲染已发出' if outcome == 'ok' else '发送失败，已兜底纯文本'}",
        ]
        if not rows:
            report.append(
                "提示：QQ 自定义按钮（keyboard）属「内邀开通」能力，多数机器人发不出；"
                "此时卡片正文里的链接同样可以单击跳转，不影响播放。"
            )
        await event.send(event.plain_result("【卡片自检】\n" + "\n".join(report)))

    @filter.command("bk适配器")
    @_event_scoped()
    async def cmd_adapter_profile(self, event: AstrMessageEvent):
        """显示当前适配器的识别结果与自适应输出档位。"""
        caps = self._adapter_caps(event)
        style = self._output_style(event)
        style_label = {
            "card": "播放器卡片（Markdown + 内嵌封面，单条）",
            "markdown": "Markdown 文本（加粗/链接，不内嵌图片）",
            "forward": "合并转发（Nodes）",
            "plain": "纯文本 + 独立图片（逐条）",
        }.get(style, style)
        platform_id = ""
        try:
            getter = getattr(event, "get_platform_id", None)
            if callable(getter):
                platform_id = str(getter() or "").strip()
        except Exception:
            platform_id = ""
        msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
        custom_raw = str(msg_cfg.get("custom_adapter_caps") or "").strip()
        head = f"平台名：{caps.get('name')}"
        if platform_id:
            head += f"（实例 {platform_id}）"
        lines = [
            "【BKtools 适配器自检】",
            head,
            f"事件类：{caps.get('adapter')}",
            f"识别方式：{caps.get('matched_by')}",
            f"能力档案：{caps.get('profile')}",
            f"输出档位：{style_label}",
            "能力位："
            f"合并转发{'✓' if caps.get('forward') else '✗'} "
            f"文件{'✓' if caps.get('file') else '✗'} "
            f"Markdown{'✓' if caps.get('markdown') else '✗'} "
            f"卡片{'✓' if caps.get('card') else '✗'} "
            f"内嵌图{'✓' if caps.get('inline_image') else '✗'} "
            f"语音{'✓' if caps.get('voice') else '✗'}",
            f"文本分片：{caps.get('text_chunk_chars')} 字",
            f"自定义覆盖：{'已配置' if custom_raw else '未配置'}",
        ]
        if style == "card":
            lines.append("说明：输出单张播放器卡片，封面内嵌、链接可点，卡片内直接播放。")
        elif style == "forward":
            lines.append("说明：整条结果合并转发；图片作为独立节点，不内嵌正文。")
        else:
            lines.append("说明：逐条发送文本与图片；长文本按上面的分片长度切分。")
        template = json.dumps(
            {
                str(caps.get("name") or "*"): {
                    "forward": bool(caps.get("forward")),
                    "file": bool(caps.get("file")),
                    "markdown": bool(caps.get("markdown")),
                    "card": bool(caps.get("card")),
                    "inline_image": bool(caps.get("inline_image")),
                    "voice": bool(caps.get("voice")),
                    "text_chunk_chars": int(caps.get("text_chunk_chars") or 0),
                }
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        lines.append(f"自定义模板：message.custom_adapter_caps = {template}（改哪项填哪项）")
        await event.send(event.plain_result("\n".join(lines)))

    @filter.command("bk帮助")
    @_event_scoped()
    async def cmd_help(self, event: AstrMessageEvent):
        """BKtools 命令菜单（按分类展示，可加分类名只看一类）"""
        arg = self._cmd_arg(event, "bk帮助").strip().lower()
        await event.send(event.plain_result(_render_help_menu(arg)))

    @filter.command("bk视频")
    @_event_scoped("short_video")
    async def cmd_video_slash(self, event: AstrMessageEvent):
        """短视频解析"""
        arg = self._cmd_arg(event, "bk视频")
        if not arg:
            await event.send(event.plain_result("用法：/bk视频 <作品链接>"))
            return
        await self._reply_short_video(event, arg)

    @filter.command("bktv")
    @_event_scoped("short_video")
    async def cmd_video_alias(self, event: AstrMessageEvent):
        """短视频解析（简写）"""
        arg = self._cmd_arg(event, "bktv")
        if not arg:
            await event.send(event.plain_result("用法：/bktv <作品链接>"))
            return
        await self._reply_short_video(event, arg)

    @filter.command("bk解析")
    @_event_scoped()
    async def cmd_parse_any(self, event: AstrMessageEvent):
        """万能解析：按链接类型自动分派到短视频 / 音乐 / 抖音主页"""
        arg = self._cmd_arg(event, "bk解析")
        if not arg:
            await event.send(
                event.plain_result(
                    "用法：/bk解析 <作品或分享链接>\n"
                    "自动识别短视频、音乐、抖音主页，不用记具体子命令。"
                )
            )
            return
        urls, _ = _select_parse_urls(arg, ())
        target = urls[0] if urls else arg.strip()
        # 命令解析同样先提示再做短链展开，避免展开耗时导致「没反应」
        if urls and _supported_share_url(target):
            await self._maybe_opening(event)
        try:
            resolved = await self._resolve_url_redirect(target)
        except Exception:
            resolved = target
        if self._feature_enabled("music") and (
            _is_qishui_url(resolved)
            or _music_platform(resolved)
            or _music_platform(target)
        ):
            await self._music_link_parse(event, target)
            return
        if self._feature_enabled("douyin_profile") and (
            _is_douyin_profile_url(resolved) or _is_douyin_profile_url(target)
        ):
            await self._reply_douyin_profile(event, target)
            return
        if self._feature_enabled("short_video") and (
            _video_auto_match(resolved) or _video_auto_match(target)
        ):
            # 已展开成笔记页时直接用展开结果，省掉解析入口再一次短链展开
            await self._reply_short_video(
                event, resolved if _is_xhs_note_url(resolved) else target
            )
            return
        await event.send(
            event.plain_result(
                "没有识别到受支持的链接。\n"
                "支持短视频（抖音/快手/小红书等）、音乐（网易云/QQ音乐/汽水/酷我）"
                "与抖音主页；也可以直接用 /bk视频、/bk音乐、/bk主页。"
            )
        )

    @filter.command("bk主页")
    @_event_scoped("douyin_profile")
    async def cmd_douyin_profile(self, event: AstrMessageEvent):
        """抖音主页作品列表解析"""
        arg = self._cmd_arg(event, "bk主页")
        if not arg:
            await event.send(event.plain_result("用法：/bk主页 <抖音用户主页链接>"))
            return
        await self._reply_douyin_profile(event, arg)

    @filter.command("bk网易云")
    @_event_scoped("netease")
    async def cmd_netease(self, event: AstrMessageEvent):
        """网易云音乐搜索（仅此平台支持关键词搜索）"""
        arg = self._cmd_arg(event, "bk网易云")
        if not arg:
            await event.send(event.plain_result("用法：/bk网易云 <关键词>"))
            return
        await self._netease_search(event, arg)

    @filter.command("bk搜歌")
    @_event_scoped("netease")
    async def cmd_netease_alias(self, event: AstrMessageEvent):
        """同 bk网易云"""
        arg = self._cmd_arg(event, "bk搜歌")
        if not arg:
            await event.send(event.plain_result("用法：/bk搜歌 <关键词>（仅网易云）"))
            return
        await self._netease_search(event, arg)

    @filter.command("bk点歌")
    @_event_scoped("netease")
    async def cmd_netease_pick(self, event: AstrMessageEvent, index: str = ""):
        """按序号选择最近搜索结果

        `index` 由 AstrBot 的 CommandFilter 依据 handler 签名自动注入
        （parsed_params），与文本解析互为兜底：客户端给命令拼了引用摘要、
        At 占位或表情时，任一路径能取到序号即可，不再误报「用法」。
        """
        num = _first_int(index) or self._cmd_index_arg(event, "bk点歌")
        if not num:
            await event.send(event.plain_result("用法：/bk点歌 <序号>（例如 /bk点歌 1）"))
            return
        ok = await self._netease_pick_by_index(event, num)
        if not ok:
            await event.send(
                event.plain_result(
                    "没有可选的搜歌结果（或已超过 5 分钟有效期），"
                    "请先使用 /bk网易云 <关键词> 重新搜索。"
                )
            )

    @filter.command("bk音乐")
    @_event_scoped("music")
    async def cmd_music(self, event: AstrMessageEvent):
        """音乐链接解析（不支持关键词；非网易平台仅链接）"""
        arg = self._cmd_arg(event, "bk音乐")
        if not arg:
            await event.send(
                event.plain_result(
                    "用法：/bk音乐 <分享链接> [画质]\n"
                    "画质（仅汽水 MV 支持）：原画 / 4k / 2k / 1080p / 720p / 540p\n"
                    "说明：QQ/汽水/酷我只支持链接解析；搜歌请用 /bk网易云"
                )
            )
            return
        link, level = _split_music_arg(arg)
        await self._music_link_parse(event, link, level)

    @filter.command("bk清理缓存")
    @_event_scoped()
    @_management_only
    async def cmd_cleanup_cache(self, event: AstrMessageEvent):
        """清理本插件的临时缓存文件"""
        try:
            count, size = _cleanup_temp_files()
            self._prune_runtime_caches(force=True)
            await event.send(event.plain_result(f"已清理 {count} 个缓存文件，释放 {size / 1024 / 1024:.2f} MB"))
        except Exception as e:
            await event.send(event.plain_result(f"清理失败: {str(e)}"))

    @filter.command("bk停止解析")
    @_event_scoped()
    @_management_only
    async def cmd_stop_parsing(self, event: AstrMessageEvent):
        """停止当前群或私聊会话的解析任务、截断输出并清理缓存"""
        # 递增当前会话取消代次；其他群和私聊会话不受影响。
        self._cancel_active_parses()
        cancelled_tasks = self._cancel_scope_tasks()

        # 清理缓存文件
        try:
            count, size = _cleanup_temp_files()
            if count > 0:
                await event.send(event.plain_result(f"已停止当前会话解析任务 {cancelled_tasks} 个，已清理 {count} 个缓存文件，释放 {size / 1024 / 1024:.2f} MB"))
            else:
                await event.send(event.plain_result(f"已停止当前会话解析任务 {cancelled_tasks} 个"))
        except Exception as e:
            await event.send(event.plain_result(f"已停止当前会话解析，但清理缓存失败: {str(e)}"))

    # ============================================================= 活动发放（v1.7.0）
    #
    # 🔴 核心边界：插件只**生成并发放** CDK，绝不代兑——开放 Key 的 owner 是
    # 持有账号，代兑会把奖励发到管理员账号。
    # 双门禁：插件 open_api.enabled（默认关）+ 平台 systemsettings open_api.enabled，
    # 任一关闭即整体停用；发放链路失败一律 fail-closed，网络/结构异常按「服务繁忙」
    # 收敛，绝不放行。联系方式只进问卷请求体，不落日志与状态文件。

    def _open_api_cfg(self) -> Dict[str, Any]:
        return _cfg(self._runtime_config(), "open_api", default={}) or {}

    def _campaigns_raw(self) -> List[Dict[str, Any]]:
        # 走运行时配置（与其他配置节一致），这样单群覆盖里的 campaigns 才会生效；
        # 直接读 self.config 会绕过覆盖，导致群级活动配置被静默忽略。
        raw = _cfg(self._runtime_config(), "campaigns", default=[])
        return list(_plain_config_value(raw)) if isinstance(raw, list) else []

    def _survey_providers_raw(self) -> List[Dict[str, Any]]:
        raw = self._open_api_cfg().get("survey_providers")
        return list(_plain_config_value(raw)) if isinstance(raw, list) else []

    def _chat_claim_key(self, event: AstrMessageEvent) -> str:
        """聊天维度的领取标识：运行时 scope + 群/会话 + 发送者。"""
        return f"{self._runtime_scope()}:{self._event_group_id(event)}:{self._event_sender_id(event)}"

    def _event_contact_map(self, event: AstrMessageEvent) -> Dict[str, str]:
        """当前事件里能取到的聊天身份（供 contact_source=chat_member 的问卷用）。"""
        nickname = self._event_nickname(event)
        sender = self._event_sender_id(event)
        return {
            "nickname": nickname,
            "nick": nickname,
            "name": nickname,
            "group_nickname": nickname,
            "qq": sender,
            "id": sender,
            "sender_id": sender,
        }

    def _chat_member_contact_provider(self, chat_key: str, contact_field_id: str) -> str:
        """chat_member_provider：按 contact_field_id 从当次领取的上下文取联系方式。"""
        contact = self._claim_contact.get(chat_key) or {}
        return str(contact.get(str(contact_field_id or "").strip()) or "").strip()

    @staticmethod
    def _state_file_path(raw: Any) -> str:
        """状态文件路径：绝对/相对当前目录直接沿用，裸文件名落到插件 data 目录。"""
        text = str(raw or "").strip()
        if not text:
            text = "campaign_state.json"
        if os.path.isabs(text) or text.startswith(("./", "../")):
            return text
        return os.path.join("data", "plugin_data", "astrbot_plugin_bktools", text)

    def _campaign_fingerprint(self) -> Tuple[Any, ...]:
        """影响编排器构建的配置指纹；变化则下次调用时重建。

        必须覆盖**构建期读到的每一项**：活动模板和问卷 provider 也在构建期
        被 load_campaigns / build_survey_verifier 消费，漏掉它们会让「只改
        活动列表」这类改动被静默忽略，得靠 /bk活动 重载 才能生效。
        """
        cfg = self._open_api_cfg()
        return (
            str(cfg.get("base_url") or "").strip(),
            str(cfg.get("api_key") or "").strip(),
            str(cfg.get("key_type") or "opka_").strip(),
            bool(cfg.get("verify_tls", True)),
            str(cfg.get("github_token") or "").strip(),
            self._state_file_path(cfg.get("state_file")),
            int(cfg.get("cooldown_sec", 0) or 0),
            int(cfg.get("max_claims_per_chat_day", 0) or 0),
            self._config_digest(self._survey_providers_raw()),
            self._config_digest(self._campaigns_raw()),
        )

    @staticmethod
    def _config_digest(items: List[Dict[str, Any]]) -> str:
        """把配置列表转成稳定可比较的字符串（键排序，不可序列化对象走 default=str）。"""
        return json.dumps(items, ensure_ascii=False, sort_keys=True, default=str)


    def _campaign_build(self) -> Optional[str]:
        """（重）构建编排器。返回 None = 成功；否则返回停用原因（fail-closed）。"""
        cfg = self._open_api_cfg()
        base_url = str(cfg.get("base_url") or "").strip()
        api_key = str(cfg.get("api_key") or "").strip()
        key_type = str(cfg.get("key_type") or "opka_").strip()
        client: Optional[OpenApiClient] = None
        try:
            client = OpenApiClient(
                base_url,
                api_key,
                key_type,
                verify_tls=bool(cfg.get("verify_tls", True)),
                runtime=self._runtime_manager,
                trace_factory=_public_url_trace_config,
                **self._open_api_http_kwargs(),
            )
        except (TypeError, ValueError) as ex:
            logger.warning("活动发放不可用（配置无效）: %s", ex)
            return "开放 API 配置无效（base_url / api_key 缺失或格式不对）"
        if not client.can_generate:
            return "当前开放 Key 为普通用户 Key（opk_），没有发奖权限，请配置管理员作用域 Key（opka_）"

        verifiers: Dict[str, _sa.SurveyVerifier] = {}
        providers = self._survey_providers_raw()
        if providers:
            for provider_cfg in providers:
                provider_type = str(provider_cfg.get("type") or "").strip().lower()
                verifier = _sa.build_survey_verifier(provider_cfg)
                if verifier is None:
                    # 显式配置的 provider 构建失败不能静默跳过——否则会退化成
                    # 「问卷不校验也照样发奖」，属 fail-open，必须整体停用。
                    logger.error("问卷 provider 构建失败，活动发放整体停用: type=%s", provider_type)
                    return f"问卷 provider 配置无效（type={provider_type or '空'}）"
                verifiers[provider_type] = verifier
        else:
            # 无 provider 配置：只要活动开启问卷校验就整体停用，绝不静默跳过校验
            if any((item.get("survey") or {}).get("enabled") for item in self._campaigns_raw()):
                return "有活动开启了问卷校验但未配置 open_api.survey_providers"

        reliability = self._http_reliability_cfg()
        timeout_sec = int(reliability.get("timeout_sec", 30) or 30)
        try:
            star_verifier = GitHubStarVerifier(
                str(cfg.get("github_token") or ""),
                timeout_sec=max(5, min(timeout_sec, 60)),
            )
            state_store = CampaignStateStore(self._state_file_path(cfg.get("state_file")))
            manager = CampaignManager(
                client=client,
                state_store=state_store,
                star_verifier=star_verifier,
                survey_verifiers=verifiers,
                chat_member_provider=self._chat_member_contact_provider,
                cooldown_sec=int(cfg.get("cooldown_sec", 0) or 0),
                max_claims_per_chat_day=int(cfg.get("max_claims_per_chat_day", 0) or 0),
            )
        except (TypeError, ValueError) as ex:
            logger.warning("活动发放不可用（构建失败）: %s", ex)
            return "活动发放初始化失败"
        manager.load_campaigns(self._campaigns_raw())
        self._campaign_mgr = manager
        self._campaign_fingerprint_saved = self._campaign_fingerprint()
        logger.info("活动发放已就绪: 活动 %d 个，问卷 provider %d 个", len(manager.campaigns()), len(verifiers))
        return None

    async def _campaign_ensure(self, *, force: bool = False) -> Tuple[Optional[CampaignManager], Optional[str]]:
        """惰性构建/复用编排器，返回 (manager, 停用原因)。

        注意方法名不能叫 `_campaign_mgr`：`__init__` 里的同名**实例属性**存的是
        编排器实例，会遮蔽类方法，导致 `await self._campaign_mgr()` 直接
        `TypeError: 'NoneType' object is not callable`（v1.7.0 遗留 bug）。

        force=True 用于管理命令的「强制重建」：直接丢弃旧实例再按当前配置重建，
        不比对指纹，这样临时改动配置后 /bk活动 能立刻看到效果。
        """
        if not _CAMPAIGN_READY:
            return None, "可选模块缺失，活动发放功能停用（请用完整插件包重新安装）"
        async with self._campaign_lock:
            if force:
                self._campaign_mgr = None
                self._campaign_fingerprint_saved = None
            fingerprint = self._campaign_fingerprint()
            if self._campaign_mgr is not None and self._campaign_fingerprint_saved == fingerprint:
                return self._campaign_mgr, None
            reason = self._campaign_build()
            if reason:
                return None, reason
            return self._campaign_mgr, None

    async def _open_api_test(self) -> Tuple[bool, str]:
        """连通性 + 读 scope 校验：GET /open-api/account。"""
        if not _CAMPAIGN_READY:
            return False, "可选模块缺失，活动发放功能停用（请用完整插件包重新安装）"
        cfg = self._open_api_cfg()
        base_url = str(cfg.get("base_url") or "").strip()
        api_key = str(cfg.get("api_key") or "").strip()
        key_type = str(cfg.get("key_type") or "opka_").strip()
        if not (base_url and api_key):
            return False, "open_api.base_url / api_key 未配置"
        client = OpenApiClient(
            base_url, api_key, key_type, verify_tls=bool(cfg.get("verify_tls", True)),
            runtime=self._runtime_manager, trace_factory=_public_url_trace_config,
            **self._open_api_http_kwargs(),
        )
        try:
            data = await client.get_account()
            if not isinstance(data, dict) or not data:
                return False, "接口响应为空"
            enabled = data.get("openApiEnabled")
            username = str(data.get("username") or data.get("nickname") or "-")
            # bool 字面量 True/False 显示为「开/关」；None 表示上游未返回该字段
            if enabled is True:
                switch = "已开启"
            elif enabled is False:
                switch = "已关闭（未开启时任何调用都会被拒）"
            else:
                switch = "未返回"
            return True, f"连通正常，账号 {username}，平台开放 API 开关：{switch}"
        except OpenApiError as ex:
            extra = ""
            if getattr(ex, "code", "") == "openapi.ip_forbidden" and getattr(ex, "client_ip", ""):
                extra = f"（出口 IP {ex.client_ip}，请把它加进开放 Key 白名单）"
            return False, f"{ex.describe()}{extra}"
        except (TypeError, ValueError) as ex:
            return False, f"配置异常: {ex}"
        finally:
            await client.close()

    # ------------------------------------------------------------- 命令

    @filter.command("bk领奖")
    @_event_scoped("campaign")
    async def cmd_claim(self, event: AstrMessageEvent):
        """活动领取 CDK"""
        await self._run_claim(event, self._cmd_arg(event, "bk领奖"))

    @filter.command("bk领奖码")
    @_event_scoped("campaign")
    async def cmd_claim_alias(self, event: AstrMessageEvent):
        """活动领取 CDK（简写）"""
        await self._run_claim(event, self._cmd_arg(event, "bk领奖码"))

    async def _run_claim(self, event: AstrMessageEvent, arg: str) -> None:
        manager, reason = await self._campaign_ensure()
        if manager is None:
            await event.send(event.plain_result(f"活动领奖暂不可用：{reason or '未配置'}"))
            return
        parts = re.split(r"\s+", str(arg or "").strip())
        campaign_id = parts[0] if parts else ""
        login = parts[1] if len(parts) > 1 else ""
        if not campaign_id:
            live = [cid for cid, item in manager.campaigns().items() if item.enabled]
            if len(live) == 1:
                campaign_id = live[0]
            else:
                await event.send(
                    event.plain_result(
                        "用法：/bk领奖 <活动ID> <GitHub用户名>\n"
                        + (f"可用活动：{'、'.join(live)}" if live else "当前没有进行中的活动，用 /bk活动 列表 查看详情。")
                    )
                )
                return
        key = self._chat_claim_key(event)
        self._claim_contact[key] = self._event_contact_map(event)
        try:
            result = await manager.claim(
                key,
                campaign_id,
                login,
                chat_ref=f"{self._runtime_scope()}:{self._event_group_id(event)}",
            )
        finally:
            self._claim_contact.pop(key, None)
        definition = manager.get(result.campaign_id) or manager.get(campaign_id)
        if result.result is ClaimResult.GRANTED:
            url = str(self._open_api_cfg().get("redeem_url") or "").strip()
            text = (
                "🎉 领取成功，下面是你的专属兑换码：\n"
                f"CDK：{result.code}\n"
                + (f"兑换入口：{url}\n" if url else "登录平台后进入「兑换码」页面自行兑换。\n")
                + "兑换码会自动绑定到你的平台账号，请自己登录后兑换，不要外传。"
            )
        else:
            text = _CLAIM_USER_TEXT.get(result.result, "服务暂时繁忙，请稍后再试。")
            if result.result is ClaimResult.STAR_NOT_STARRED and definition:
                text += f"请先去 star {definition.star.owner}/{definition.star.repo} 再来领奖。"
        if result.detail:
            logger.info(
                "活动领奖: campaign=%s chat=%s result=%s %s",
                result.campaign_id, key, result.result.value, result.detail,
            )
        await event.send(event.plain_result(text))

    async def _open_api_status_text(self) -> str:
        """开放 API 状态（Key 全程只出掩码）。"""
        if not _CAMPAIGN_READY:
            return "【开放 API 状态】\n可选模块缺失，活动发放功能停用（短视频/音乐解析不受影响）。\n请用完整插件包重新安装后重试。"
        cfg = self._open_api_cfg()
        enabled = bool(cfg.get("enabled", False))
        base_url = str(cfg.get("base_url") or "").strip()
        api_key = str(cfg.get("api_key") or "").strip()
        key_type = str(cfg.get("key_type") or "opka_").strip()
        key_text = _oca.mask_key(api_key)
        if api_key and not api_key.startswith(key_type):
            key_text += "（前缀与 key_type 不一致）"
        if api_key and base_url and not base_url.startswith("https://"):
            key_text += "（接口地址非 https，建议改用 https）"
        manager, reason = await self._campaign_ensure()
        lines = [
            "【开放 API 状态】",
            f"功能开关：{'开启' if enabled else '关闭（open_api.enabled=false，领奖不可用）'}",
            f"接口地址：{base_url or '未配置'}",
            f"开放 Key：{key_text if key_text else '未配置'}",
            f"Key 作用域：{key_type}{'（管理员作用域）' if key_type == KEY_TYPE_ADMIN else '（普通用户，无发奖权限）'}",
            f"证书校验：{'开启' if cfg.get('verify_tls', True) else '关闭'}",
            f"GitHub Token：{'已配置' if str(cfg.get('github_token') or '') else '未配置（star 校验走匿名配额 60 次/小时）'}",
            f"状态文件：{self._state_file_path(cfg.get('state_file'))}",
            f"兑换入口：{str(cfg.get('redeem_url') or '') or '未配置（领取成功时不附链接）'}",
        ]
        if manager is not None:
            lines.append(f"活动配置：{len(manager.campaigns())} 个已加载")
        else:
            lines.append(f"活动配置：未就绪（{reason or '未知原因'}）")
        return "\n".join(lines)

    @filter.command("bk开放Key")
    @_event_scoped("campaign")
    @_management_only
    async def cmd_openkey(self, event: AstrMessageEvent):
        """开放 API 状态 / 连通性测试（管理员）"""
        await self._openkey_action(event, self._cmd_arg(event, "bk开放Key", "bk开放key"))

    @filter.command("bk开放key")
    @_event_scoped("campaign")
    @_management_only
    async def cmd_openkey_alias(self, event: AstrMessageEvent):
        """开放 API 状态 / 连通性测试（管理员，小写）"""
        await self._openkey_action(event, self._cmd_arg(event, "bk开放key", "bk开放Key"))

    async def _openkey_action(self, event: AstrMessageEvent, arg: str) -> None:
        action = str(arg or "").strip()
        if action in ("测试", "test", "连通", "check"):
            await event.send(event.plain_result("正在测试开放 API 连通性…"))
            ok, message = await self._open_api_test()
            await event.send(event.plain_result(f"{'✅' if ok else '❌'} 开放 API 测试：{message}"))
            return
        await event.send(event.plain_result(await self._open_api_status_text()))

    @filter.command("bk活动")
    @_event_scoped("campaign")
    @_management_only
    async def cmd_campaign(self, event: AstrMessageEvent):
        """活动列表 / 重载配置（管理员）"""
        await self._campaign_action(event, self._cmd_arg(event, "bk活动"))

    async def _campaign_action(self, event: AstrMessageEvent, arg: str) -> None:
        action = str(arg or "").strip()
        if action in ("重载", "reload"):
            manager, reason = await self._campaign_ensure(force=True)
            if manager is None:
                await event.send(event.plain_result(f"❌ 重载失败：{reason or '未知原因'}"))
                return
            await event.send(
                event.plain_result(f"✅ 活动配置已重载，当前 {len(manager.campaigns())} 个活动。")
            )
            return
        manager, reason = await self._campaign_ensure()
        if manager is None:
            await event.send(event.plain_result(f"活动发放未就绪：{reason or '未知原因'}"))
            return
        campaigns = manager.campaigns()
        if not campaigns:
            await event.send(event.plain_result("当前没有配置活动（campaigns 为空）。"))
            return
        lines = ["【活动列表】"]
        now = time.time()
        for cid, definition in sorted(campaigns.items()):
            gate = manager.check_gate(definition, now_ts=now)
            status = _GATE_STATUS_TEXT.get(gate.value, "⚪ 已关闭")
            gates: List[str] = []
            if definition.star.enabled:
                gates.append(f"star {definition.star.owner}/{definition.star.repo}")
            if definition.survey.enabled:
                gates.append(f"问卷 {definition.survey.provider or '未指定'}")
            line = f"{cid} — {definition.name or cid}：{status}"
            if gates:
                line += "（" + "、".join(gates) + "）"
            lines.append(line)
        await event.send(event.plain_result("\n".join(lines)))

    @filter.on_decorating_result()
    async def _strip_qq_official_at(self, event: AstrMessageEvent):
        """QQ 官方机器人：剥掉无法渲染的 At 占位标签。

        AstrBot 的 qqofficial 适配器把 At 组件拼成
        ``<qqbot-at-user id="..." />`` 写进正文（``_parse_to_qqofficial``），但：

        - 消息含图片/视频/语音/文件时走 ``msg_type=7``，其 ``content`` 不解析该标签；
        - 纯文本默认走 Markdown（``msg_type=2``），Markdown 同样不解析。

        于是用户会看到一长串原始 XML（发 ``/helps`` 时最明显：菜单图 + 标签文本）。
        只有「纯文本 + 显式 use_markdown=False」时标签才真正生效，这种组合保留。
        """
        try:
            platform_name = self._event_platform(event)
            if not any(
                token in platform_name
                for token in ("qq_official", "qqofficial", "qqbot")
            ):
                return
            msg_cfg = _cfg(self._runtime_config(), "message", default={}) or {}
            if not bool(msg_cfg.get("official_strip_at", True)):
                return
            result = event.get_result()
            if result is None:
                return
            chain = getattr(result, "chain", None)
            if not isinstance(chain, list) or not chain:
                return
            has_at = any(isinstance(c, At) for c in chain)
            if not has_at:
                return
            has_media = any(
                isinstance(c, (Image, Video, Record, File)) for c in chain
            )
            use_md = getattr(result, "use_markdown_", None)
            if not has_media and use_md is False:
                return  # 纯文本 + 关闭 Markdown：标签能正常渲染，保留
            stripped = [c for c in chain if not isinstance(c, At)]
            if not stripped or len(stripped) == len(chain):
                return  # 只有 At 的消息不能剥成空
            result.chain = stripped
            logger.debug(
                "已移除 QQ 官方消息中无法渲染的 At 标签（%d 个）",
                len(chain) - len(stripped),
            )
        except Exception as ex:
            logger.debug("清理 QQ 官方 At 标签失败（已忽略）: %s", ex)

    @_auto_event_filter()
    @_event_scoped(silent=True)
    async def on_auto(self, event: AstrMessageEvent):
        """自动触发短视频 / 音乐链

        注册优先级高于 AstrBot 内置的群聊主动回复（priority=0），否则未 @ 的
        普通链接会被内置 on_message 先送进 LLM，此 handler 永远执行不到。
        """
        user_id = getattr(event, 'user_id', None)
        if user_id == 0:
            return
        tr = _cfg(self._runtime_config(), "trigger", default={}) or {}
        text = event.message_str or ""
        quoted_texts = _quoted_message_texts(event)
        # 防回环第 1 道闸：机器人账号发出的消息一律不解析。
        # 群里挂两个机器人时，A 的解析结果会被 B 当成用户消息再解析，
        # B 的结果又被 A 收走 —— 进程内缓存放不住这种情况，必须入口掐掉。
        if self._is_bot_sender(event):
            self._dedup_skip_stat["bot"] += 1
            logger.info(
                "自动解析跳过机器人消息（防互踩）：sender=%s，平台=%s，self=%s",
                self._event_sender_id(event),
                self._event_platform(event),
                getattr(event, "get_self_id", lambda: "?")() if hasattr(event, "get_self_id") else "?",
            )
            _claim_event(event)
            return
        # 防回环第 2 道闸：消息正文带本插件的零宽产物指纹。
        # 这一条不依赖进程、不依赖同机，跨实例/跨机器都能认出「自己人发的」。
        for candidate_text in [text, *quoted_texts]:
            if _has_link_fingerprint(candidate_text):
                self._dedup_skip_stat["fp"] += 1
                logger.info(
                    "自动解析跳过本插件产物消息（指纹命中，防互踩）：sender=%s",
                    self._event_sender_id(event),
                )
                _claim_event(event)
                return
        # 直接回序号选歌：兼容全角数字与「2 [表情]」这类带占位符的输入
        index_only = _as_pure_index(text)
        if index_only and self._feature_enabled("netease"):
            picked = await self._netease_pick_by_index(event, index_only)
            if picked:
                _claim_event(event)
                return
        # 引用/回复消息：message_str 可能为空，或被客户端截断成 "https://v.douyin.com/WM5..."；
        # 被引用消息的完整原文保存在 Reply 组件上，作为候选来源一并参与选链
        urls, has_complete = _select_parse_urls(text, quoted_texts)
        if not urls:
            return
        # 拦截命令消息，避免命令处理器和自动触发重复执行
        text_stripped = text.strip()
        if text_stripped.startswith("/bk") or text_stripped.startswith("bk"):
            return
        # 命中本插件能处理的链接就立刻占住事件：
        # 后面的去重命中、并发跳过、功能被关闭等「静默返回」都不该再让内置
        # 主动回复把同一条消息交给 LLM（否则表现为插件不吭声、模型瞎答一句）。
        supported = [u for u in urls if _supported_share_url(u)]
        if supported:
            logger.info(
                "自动解析命中（平台=%s，handler 优先级=%s）: %s",
                self._event_platform(event),
                _AUTO_HANDLER_PRIORITY,
                supported,
            )
            _claim_event(event)
        if not has_complete:
            # 只剩被截断的残链，请求接口必然失败，给出提示而不是白白消耗一次解析
            logger.warning("自动解析跳过截断链接（引用长文本被客户端截断）: %s", urls)
            await event.send(
                event.plain_result(
                    "链接不完整：客户端引用长文本时会截断内容，导致解析失败。\n"
                    "请直接发送完整链接，或复制整段分享文案后单独发送。"
                )
            )
            _claim_event(event)
            return

        # 短链展开是网络请求（HEAD/GET 最多 10 秒），先把「正在解析」发出去，
        # 再做展开，避免用户点完链接几秒内看不到任何反馈。
        # 已命中去重/正在解析的链接不提前提示，避免「提示了却没有结果」。
        auto_features_on = (
            (self._feature_enabled("music") and tr.get("auto_music_link", True))
            or (
                self._feature_enabled("douyin_profile")
                and tr.get("auto_douyin_profile", True)
            )
            or (
                self._feature_enabled("short_video")
                and tr.get("auto_short_video", True)
            )
        )

        def _fresh(candidate: str) -> bool:
            if self._check_dedup(candidate, mark=False):
                return False
            return not any(
                key.endswith(f":{candidate}")
                for key, held in self._parsing_lock.items()
                if held
            )

        if auto_features_on and supported and any(_fresh(u) for u in supported):
            await self._maybe_opening(event)

        resolved_values = await asyncio.gather(
            *(self._resolve_url_redirect(u) for u in urls),
            return_exceptions=True,
        )
        resolved_urls = [
            value if isinstance(value, str) else original
            for value, original in zip(resolved_values, urls)
        ]

        def _matched(check_fn, orig, resolved):
            return check_fn(resolved) or (orig != resolved and check_fn(orig))

        runtime_scope = self._runtime_scope()
        for i, resolved in enumerate(resolved_urls):
            orig = urls[i]

            if self._feature_enabled("music") and tr.get("auto_music_link", True):
                if _is_qishui_url(resolved) or _matched(_is_qishui_url, orig, resolved):
                    # 使用解析锁防止重复解析
                    lock_key = f"{runtime_scope}:music_link:{orig}"
                    if self._parsing_lock.get(lock_key):
                        logger.info("音乐链接解析任务已在进行中，跳过: %s", orig)
                        return
                    self._parsing_lock[lock_key] = True
                    if self._check_dedup(orig, resolved):
                        self._parsing_lock.pop(lock_key, None)
                        return
                    try:
                        await self._music_link_parse(event, orig)
                    finally:
                        self._parsing_lock.pop(lock_key, None)
                    _claim_event(event)
                    return

                if _matched(_music_platform, orig, resolved):
                    # 使用解析锁防止重复解析
                    lock_key = f"{runtime_scope}:music_link:{orig}"
                    if self._parsing_lock.get(lock_key):
                        logger.info("音乐链接解析任务已在进行中，跳过: %s", orig)
                        return
                    self._parsing_lock[lock_key] = True
                    if self._check_dedup(orig, resolved):
                        self._parsing_lock.pop(lock_key, None)
                        return
                    try:
                        await self._music_link_parse(event, orig)
                    finally:
                        self._parsing_lock.pop(lock_key, None)
                    _claim_event(event)
                    return

        for i, resolved in enumerate(resolved_urls):
            orig = urls[i]

            if self._feature_enabled("douyin_profile") and tr.get("auto_douyin_profile", True):
                if _matched(_is_douyin_profile_url, orig, resolved):
                    # 使用解析锁防止重复解析
                    lock_key = f"{runtime_scope}:douyin_profile:{orig}"
                    if self._parsing_lock.get(lock_key):
                        logger.info("抖音主页解析任务已在进行中，跳过: %s", orig)
                        return
                    self._parsing_lock[lock_key] = True
                    if self._check_dedup(orig, resolved):
                        self._parsing_lock.pop(lock_key, None)
                        return
                    try:
                        await self._reply_douyin_profile(event, orig)
                    finally:
                        self._parsing_lock.pop(lock_key, None)
                    _claim_event(event)
                    return

        for i, resolved in enumerate(resolved_urls):
            orig = urls[i]

            if self._feature_enabled("short_video") and tr.get("auto_short_video", True):
                if _matched(_video_auto_match, orig, resolved) and not _is_douyin_profile_url(resolved):
                    # 使用解析锁防止重复解析
                    lock_key = f"{runtime_scope}:short_video:{orig}"
                    if self._parsing_lock.get(lock_key):
                        logger.info("短视频解析任务已在进行中，跳过: %s", orig)
                        return
                    self._parsing_lock[lock_key] = True
                    if self._check_dedup(orig, resolved):
                        self._parsing_lock.pop(lock_key, None)
                        return
                    try:
                        # 展开结果已是小红书笔记页时直接用它，避免重复展开短链；
                        # 去重与并发锁仍按原始链接计算。
                        await self._reply_short_video(
                            event, resolved if _is_xhs_note_url(resolved) else orig
                        )
                    finally:
                        self._parsing_lock.pop(lock_key, None)
                    _claim_event(event)
                    return

    async def terminate(self):
        """卸载插件时取消活动任务并释放运行时缓存。"""
        tasks = [
            task
            for scope_tasks in self._active_parse_tasks.values()
            for task in scope_tasks
            if not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active_parse_tasks.clear()
        self._scope_semaphores.clear()
        self._dedup_cache.clear()
        self._netease_pick_cache.clear()
        self._parsing_lock.clear()
        self._alist_uploaders.clear()
        self._runtime_manager.cleanup_all()
        await self._http_client.close()
        _cleanup_temp_files()
