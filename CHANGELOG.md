# Changelog

本项目的所有重要更新都会记录在这里。

格式参考 Keep a Changelog，并遵循语义化版本管理思路。

## [v1.7.55] - 2026-12-31

### Changed

- **小红书私聊投递改为独立开关并默认关闭**：配置节从 `message.xhs_private_*`
  迁移到 `xhs_private.*`（`enable` 默认 `false`），设置页单独成组；旧键仍兼容读取。
  机器人未开通私聊时不再自动走私聊，关闭后小红书按普通短视频流程在原会话输出。
- **命令菜单分组**：`/bk帮助` 重排为「解析 / 音乐 / 活动 / 管理」四组，
  支持 `/bk帮助 <分类>` 只查看一类。

## [v1.7.54] - 2026-12-29

### Fixed

- **小红书图片带 Referer 仍 403**：`sns-note-*.xhscdn.com/notes_pre_post/...`
  源站对服务器 IP 返回 403（响应头 `x-ccdn-forbid-code: 001100`），加 Referer
  无效。实测同路径换到 `sns-img-hw.xhscdn.com` 或 `ci.xiaohongshu.com` 返回
  200，新增 `_xhs_image_url_candidates` 生成备选地址，`_download_image_file`
  按「原地址 → sns-img-hw → ci.xiaohongshu」顺序重试。
- 测试增至 13 项。

## [v1.7.53] - 2026-12-29

### Fixed

- **小红书私聊只收到文案、没有图片**：QQ 官方适配器发送 `Image` 远程 URL 时
  自行下载，不带 Referer，xhscdn 返回 403，导致群内图集解析私聊只收到文字。
  媒体模式改为先由插件带浏览器 UA + `Referer: https://www.xiaohongshu.com/`
  下载图片到临时文件，再用本地 `Image` 组件私聊发送，发送后清理临时文件；
  下载失败才退回远程 URL 图片组件。
- 小红书视频下载（`_download_video`）同样对 xhscdn/xiaohongshu 域名补
  Referer 与浏览器 UA，避免视频下载 403。
- 新增 `_download_image_file` / `_make_local_image_node`，测试增至 12 项。

## [v1.7.52] - 2026-12-29

### Fixed

- **小红书私聊投递未生效**：`xhs_private_delivery` 默认改为开启（原默认 false，
  线上未手动打开时仍走群内卡片）；`xhs_private_fallback_group` 默认改为关闭，
  私聊失败不再把作品内容/链接回退发到群里，只发群内失败提示。
- 媒体模式文案额外剔除「视频直链 / 实况链接 / 原声链接 / 头像」等 URL 行，
  只保留标题、作者、正文、标签等纯文案。
- 视频下载后优先 OneBot `upload_private_file`；OneBot 不可用（QQ 官方机器人）
  时改用 `File` 组件经主动消息通道把服务器上的视频作为文件附件发送，仍失败
  才退化为 `Video` 组件。
- 私聊目标解析增加日志（platform / sender / target / 来源 user_openid 或
  sender_id / umo），便于排查 QQ 官方群成员私聊投递失败原因。
- `tests/test_xhs_private_delivery.py` 增至 10 项。

## [v1.7.51] - 2026-12-29

### Changed

- **小红书私聊投递改为媒体直发（`xhs_private_format=media`，新默认）**：
  - 文案（标题/作者/正文/标签）先发一条纯文本，并去掉「原始链接」行；
  - 图片以 `Image` 组件逐张私聊发送原图；
  - 视频由服务器下载到临时文件，经 OneBot `upload_private_file`（base64，
    上限 64 MB）作为视频文件附件发给私聊；下载/上传失败时退化为 `Video` 组件；
  - 任意一段失败且开启 `xhs_private_fallback_group` 时，仅把失败的那一段
    回退到原会话，已成功的不重复发。
  - 原 `attachment`（详情 .txt）与 `detail`（原版式）两种格式保留可选。
  - 新增 3 项媒体模式测试，`tests/test_xhs_private_delivery.py` 共 9 项。

## [v1.7.50] - 2026-12-29

### Added

- **小红书解析结果私聊投递**：配置 `message.xhs_private_delivery`（默认关闭）开启后，
  群内解析小红书链接不再把结果/链接发到群里，而是投递到发送者私聊，群内只发送
  「已私聊发送」提示（`xhs_private_group_notice`，支持 `{user}` 昵称占位符）。
  - `xhs_private_format=attachment`（默认）：把标题/作者/正文/标签/媒体直链/原始
    链接写成 `BKtools_小红书详情_*.txt` 附件，经 OneBot `upload_private_file` 或
    AstrBot 主动消息通道私聊发送，消息正文不含外链；
  - `xhs_private_format=detail`：沿用现有文本/卡片/图片/视频/合并转发版式直接发到
    私聊（平台 id + `FriendMessage` + 发送者 ID）；
  - 私聊解析时同样按所选格式投递；私聊发送失败可按 `xhs_private_fallback_group`
    （默认开）回退到原会话发送，否则群内提示失败原因；
  - 小红书私聊投递时跳过批量完整 JSON 文件分支，避免把原始 JSON 发到私聊。
  - 新增 `tests/test_xhs_private_delivery.py`（6 项：附件内容、私聊会话目标、群内
    只发提示、昵称占位符、失败回退、非小红书链接不受影响），全套 528 条测试通过。

## [v1.7.49] - 2026-12-17

### Changed

- **官方机器人按钮分组排版**：作品主按钮与实况（剧集）按钮分开排。
  - 第一行固定 `原链接` + `原声`；没有原声时 `原链接` 单独一行占满；
  - 实况按钮从下一行开始按每行最多 5 个均衡排布（6 → 3+3，7 → 4+3，9 → 5+4，
    20 → 4 行 ×5），行数 ≤5、单行 ≤5；
  - 实况直链行上限调整为 20（4 行 ×5，第一行留给主按钮），超出的实况继续由
    正文兜底链接显示；
  - 无实况的视频/音乐/MV 卡片保持原有 3/4/5 自适应排版；
  - 新增 `_balanced_row_chunks()` / `_layout_keyboard_rows()` 及 6/7/9/20/24 实况、
    无原声、截图 6 实况 3+3 等测试（全套 514 条通过）。

## [v1.7.48] - 2026-12-17

### Fixed

- **官方机器人卡片按钮已覆盖实况，正文仍重复显示「🎞 播放实况 1 … N」**：
  按钮 URL 是原始直链，而网格正文里的实况链接经过 `_slim_image_url()` 瘦身，
  双方字符串不相等导致 `_strip_button_covered_links()` 判定未覆盖、整行保留。
  现在按钮 URL 与正文 URL 先统一成瘦身形态再比较，全部覆盖时整行删除。
- **纯链接行按链接粒度去重**：按钮装不下（>25 个）时只保留未被按钮覆盖的链接
  （如 26 个实况只装 25 个按钮 → 正文仅显示第 25、26 个播放链接）；按钮关闭或
  发送失败降级时仍使用未删减的完整正文兜底。
- 新增测试：瘦身 URL 与原始按钮 URL 匹配、部分覆盖只留未覆盖链接、7 实况卡片正文
  不再重复链接、26 实况按钮不足时正文仅保留剩余 2 条链接。

## [v1.7.47] - 2026-12-17

### Added

- **支持 B 站新版分享短链 `bili2233.cn`**（同时兼容 `bili.im`）：
  - 自动识别 `bili2233.cn` / `bili.im` 链接，纳入视频自动解析与 `/bk解析` 命令；
  - 请求接口前先用 GET 跟随跳转展开成 `bilibili.com/video/BV...` 长链，短链
    展开失败时保留原链接交给接口兜底；
  - 去重作品 ID 签名补上两个新域名，短链与随后发送的长链能命中同一条作品，
    避免重复解析；
  - 补充 `bili2233.cn` / `bili.im` 的平台识别、短链展开标记与 B 站作品 ID 测试。

## [v1.7.46] - 2026-12-16

### Fixed

- **多实况作品官方机器人按钮只剩少数几个**：QQ 开放平台「消息按钮」文档规定
  keyboard 最多 **5 行、每行最多 5 个按钮（共 25 个）**，单个按钮 label ≤10 字符、
  跳转 URL（`action.data`）≤1024 字节、按钮 id 同一键盘内唯一。旧实现只取前 5 个
  按钮（`pairs[:5]`），摘要文本又只生成前 3 条「实况链接N」行，导致 7 个实况只
  出现 3 个实况按钮、17 个实况同样只剩少数。
  - `_official_button_rows` 按官方上限支持最多 25 个按钮；每行宽度自适应：
    ≤15 个时 3 个/行，16~20 个时 4 个/行，21~25 个时 5 个/行，保证行数 ≤5、
    单行 ≤5；
  - `_MAX_LIVE_LINKS` 由 3 提到 24（25 个按钮槽位预留 1 个给「原始链接」），
    多实况时每个实况最多到第 24 个都有独立按钮；
  - 卡片正文中不再保留「实况链接N：url」原始直链行（由实况配对块 / 按钮接管），
    避免多实况长直链把正文预算吃光；未进入卡片的实况标注「另 N 组实况见原始链接」。
- 新增测试：25 按钮上限与 5 行 × 5 列布局、7 实况（原始链接 + 7 实况）按钮全量保留、
  3/4/5 个每行宽度切换、实况直链行 24 条上限、端到端 7 实况卡片按钮断言。

## [v1.7.44] - 2026-12-02

### Fixed

- **小红书链接被接口判成「解析参数与该平台不匹配」**：2026-12 小红书网页端
  主域名迁到 `rednote.com`，但第三方解析接口（含默认总接口）普遍只认
  `xiaohongshu.com`；`rednote.com` 笔记地址会被判成无法识别平台。新增
  `_xhs_canonical_note_url()`：短链展开 / 登录页还原 / 用户直接发 rednote
  笔记时，把主机名统一改回 `www.xiaohongshu.com`，note id 与 `xsec_token`
  等 query 原样保留。实测 `xhslink.cn/o/N2WZoTmAb7` → 规范化 → 默认总接口
  返回 `code=200`（17 图 + 17 实况）。
- **降级后只报最后一个接口的错误**：平台接口失败、按 `fallback_to_global`
  降级到总接口再失败时，聊天里只看到总接口的报错，看起来像「专属接口没生效」。
  新增 `ParseRouteError`：把每次尝试的接口标签与原始异常带回去，提示变为
  「接口路由失败（已尝试 N 个接口）—— 小红书接口「X」：…；总解析接口：…」。

### Changed

- **平台接口失败默认不再降级到总解析接口**：`short_video` 新增
  `aggregate_fallback`（默认 **关**）。链接已命中平台专属接口（含旧
  `xhs_parse`）时，失败只报该接口的错误，不再请求聚合总接口；需要兜底时
  显式打开，且每条接口的 `fallback_to_global` 仍要开启。这样聚合接口不支持
  某平台时，不会再把它返回的「解析参数与该平台不匹配」盖到专属接口的错误上。

### Added

- `/bk诊断 <链接>` 支持路由预演：输出链接归到的平台、规范化后的地址，以及
  `平台接口@域名 → … → 总解析接口@域名` 的完整尝试链（不展示带 key 的完整地址）。

### Tests

- `tests/test_parse_endpoints.py` 增至 24 条：rednote→xiaohongshu 规范化、
  短链展开到 rednote 后再规范化、路由链全失败时的错误聚合、
  HTTP 400 上游文案渲染；新增「聚合降级默认关闭」用例。
- 全量 497 条测试通过。

## [v1.7.43] - 2026-12-02

### Changed

- **官机卡片排版重做（按选定方案）**：
  - 短视频 / MV 改用「App 分享卡」：标题从 `##` 大标题降为正文加粗，
    作者 · 发布时间（/播放量）合成一行，时长/大小/画质仍用块引用，
    视频/原声/原始链接收成一行；App 卡不再渲染 64px 块级头像，避免
    头像把作者行顶成两段。
  - 音乐卡片保留 `##` 标题 + 方形封面 + 加粗字段，歌词预览统一为
    `**歌词预览**` + 歌词正文（修复旧版「歌词预览」重复出现两次）。
  - 图集/实况网格默认从 8 列 40px 调整为 6 列 56px，缩略图更清楚；
    WebUI 配置默认值与提示同步调整。
- **keyboard 按钮按官方文档重做**：跳转按钮文案改为 2~3 个汉字、不带
  emoji（客户端会自绘链接图标），每行最多 3 个，样式改为蓝色线框；
  卡片与续页结尾不再补 `***`（末尾分割线会被客户端显示成字面星号）。
- **卡片 + 按钮的入口去重**：发送带 keyboard 的卡片时，正文里只由按钮
  覆盖的链接行会被去掉，避免同一屏上下两排入口；按钮发送失败时仍用带
  全部链接的原卡兜底，不会丢播放/原帖入口。
- **官方机器人回复带引用**：解析结果、失败降级文本和「正在解析」提示都会
  引用触发消息（QQ 官方适配器 message_reference）；JSON 原文分片不加引用，
  避免长文本每段都带一条引用。
- **引用消息防重复解析**：用户引用机器人自己发出的卡片（sender_id 命中
  或文本带插件指纹）时，不再从被引用内容里重复选链；引用里再套引用也不
  递归解析，避免同一条链接被反复解析。
- **短视频卡片补上互动统计**：从 `extra.statistics`（当前后端）或顶层
  `statistics` 读取播放量、点赞、评论、收藏、分享，按 `_format_count`
  可读化（0 或缺失自动省略）。
- **音乐 / MV 卡片补上互动统计**：2.0 音乐对象的 `extra` 是平台附加信息，
  兼容 `extra.statistics`、`extra` 直挂与顶层 `statistics`；MV 的播放量、
  点赞、评论拆成独立行，音乐卡新增一行统计块引用。
- **「正在解析」提示提前**：自动解析会在短链展开（HEAD/GET，可能 1-3 秒）
  之前先发提示，不用等展开完才看到反馈；同一事件只提示一次，已去重或正在
  解析的链接不会出现「只提示没结果」。
- **性能优化（减少不必要的等待）**：
  - 短链只在已知短链域名上展开，长链/音乐页/主页地址直接交给接口；
    展开从「HEAD + GET」改为单次 GET（超时 10s → 6s），少一次往返；
  - 多条链接的短链展开改为并发；
  - 封面/图集尺寸与图片可用性探测复用共享 HTTP session/连接池，不再每张图
    新建 `ClientSession`；
  - 平台能力表按事件缓存，避免一次解析里重复扫描平台线索和自定义配置；
  - 解析耗时 ≥1.5s 时日志会打出「短链展开 / 接口」分段耗时，便于定位是
    上游慢还是本地处理慢。
- **作者 / 发布时间改为元信息块**：App 卡里作者、发布时间、时长/大小/画质、
  互动统计各占一行块引用，与「时长」行同一视觉样式，不再是一行裸文本。

### Fixed

- QQ 群聊键盘按钮文案被截成「原… / 播放…」、跳转按钮出现两个链子图标的问题。
- **自动解析被自己的提前去重挡掉**：短链展开前的「是否重复」探测改为真正
  只读（`mark=False`），不再把链接提前登记进共享去重库；否则会出现日志里
  「自动解析命中」后 2 秒又报「去重命中（2 秒前已解析）」、机器人一句话不响。
- **URL 提取去掉 Markdown 包裹符**：用户把链接放在反引号/代码块/加粗里时，
  尾部 ` / *` 不再被当成链接的一部分，避免接口收到带反引号的地址。

## [v1.7.42] - 2026-12-02

### Added

- **总解析接口 + 平台专属接口路由**：设置页新增 `parse_endpoints`
  （🧩 平台专属解析接口，template_list，可加多条）。每条可选：
  - `platform`：抖音 / 快手 / 小红书 / B站 / 微博 / 即梦 / 可灵 / 剪映 /
    千问 / 豆包 / 微信视频号 / 全部平台；
  - `endpoint`、`priority`（数字越小越先）、`unique`（同平台唯一接管）、
    `fallback_to_global`（失败降级）、`request_method` / `url_param_name`、
    `headers`、`override_json`（字段映射覆盖，留空沿用总接口）。
- 路由链路：链接 → 平台识别 → 同平台接口按优先级升序（`unique` 时只留最高
  优先级一条；`any` 接口对所有链接生效）→ 失败按 `fallback_to_global` 逐级
  降级 → 最后落到 `short_video` 总解析接口。每次切换接口同步切换字段映射。
- 旧 `xhs_parse` 变为隐式小红书平台接口：没有显式小红书条目时仍按原逻辑生效，
  显式配置后以 `parse_endpoints` 为准。
- `/bk诊断` 新增「平台接口」行：列出接口数量、平台、优先级、唯一/降级状态。
- `tests/test_parse_endpoints.py`（16 条）：平台识别、优先级排序、唯一接管、
  全部平台匹配、失败降级/不降级、POST 与独立请求头、字段映射覆盖、
  显式小红书接口优先于旧 `xhs_parse`。

### Changed

- `short_video` 描述改为「🌐 总解析接口（兜底）」，语义不变：未配置平台接口时
  所有链接仍只走它。

## [v1.7.41] - 2026-12-02

### Fixed

- **小红书笔记域名迁移到 rednote.com 后解析静默/失败**：实测
  `https://xhslink.cn/o/N2WZoTmAb7` 已 302 到
  `https://www.rednote.com/discovery/item/<note_id>?...xsec_token=...`，
  而插件只把 `xiaohongshu.com` 认作笔记页。结果短链展开后
  `_is_xhs_note_url()` 判假，链接被退回短链（或被自动解析判定为不支持），
  接口拿到短链/风控页只会报「作品不存在」。
  - `_XHS_DOMAINS` 增收 `rednote.com`，`rednote` 笔记页重新进入自动解析、
    `/bk解析` 与小红书专属接口分支；
  - `_is_xhs_note_url()` / `_xhs_unwrap_share_url()` 同时接受
    `xiaohongshu.com` 与 `rednote.com`，登录页 `redirectPath` 还原逻辑对两套
    域名都生效；`/404/sec_*` 风控页仍判为非笔记；
  - `_WORK_ID_SIGNATURES` 的 xhs 条目补上 `rednote.com` / `xhslink.cn`，
    同一条笔记的短链、展开链、rednote 链共享一个去重键。
- `tests/test_xhs_parse.py` 增加 rednote 用例（域名识别、笔记页判定、登录页
  还原、短链展开到 rednote 后直接交给接口），全套 454 条测试通过。

## [v1.7.45] - 2026-12-11

### Changed

- **图集卡片图片改自适应比例**：网格版式过去把每张图强写成正方形
  （`#56px #56px`），3:4 的竖图会被压扁。现在宽度统一用
  `message.official_gallery_grid_thumb`（默认 56px），高度按图片真实
  宽高比计算：3:4 → 56×75、16:9 → 56×32、方图 → 56×56，长图钳制在
  0.4x~2.5x 之间，避免一张 1:5 的图把整行撑满。
- **尺寸探测与 URL 校验合并成一次请求**（`_prepare_gallery_images`）：
  同一张图只取一次文件头，既拿到真实宽高、又能判断瘦身 URL 是否可用
  （不可用回退原图）。图片超过 60 张时跳过探测，统一按 4:3 排版。

### Fixed

- **卡片按瘦身 URL 算预算、却渲染原 URL 导致超限**：瘦身地址探测失败会
  回退成原图（长 60-120 字节），旧顺序是先裁预算再回退，结果整卡比预算
  大 20% 以上。现在先确定最终 URL 与尺寸，再按最终长度裁预算。

## [v1.7.40] - 2026-12-02

### Fixed

- **卡片里出现「图片加载失败」破图**：URL 瘦身对已知图床实测 206，但个别
  域名/签名规则不同，删参数后会 403。新增 `_verify_gallery_urls()`：发送前
  逐张校验（并发 6，只读前 2KB），取不到就**回退原 URL**；图片数 > 24 时跳过
  校验（同源同规则，几十次请求不划算）。
- **「图集：共 8 张」却只看到 3 张，没有任何说明**：现在以摘要里声明的
  「图集：共 N 张」为基准比对实际内嵌数，少放时正文标
  「卡片内 3 张 / 共 8 张｜其余见原始链接」，不会看起来像被吞了。
- **卡片形态不可诊断**：渲染日志补上 `内嵌图=x/y、大图=True/False、字节=N、
  网格=8列/40px`，下次出现版式异常，一条日志就能定位（大图=True 且内嵌
  很少 = `official_gallery_lead_image` 被打开了）。

### Changed

- `_render_player_card_md` 的 `lead_image` 默认值在网格版式下不再生效，
  必须以调用方传参为准；网格版式（默认）永远不画首图大图。

## [v1.7.39] - 2026-12-01

### Fixed

- **官机（QQ 官方机器人）的「正在解析」提示重新回来了**：`_maybe_opening()`
  过去只要 `official_merge_output` 开着就直接 return —— 那是为「一次解析只发
  一条消息」做的取舍，代价是长链接要等好几秒、群里一点反馈都没有，看起来像
  机器人没响应。现在默认照发「BkTools：正在解析，请稍候…」，解析完再出卡片。
  确实不想要这条提示的，把新开关 `message.official_opening` 关掉即可
  （只对走卡片的平台生效，其他平台行为不变）。

## [v1.7.38] - 2026-12-01

### Fixed

- **实况只剩一个播放按钮**：v1.7.37 为省字节把 `official_gallery_live_links`
  默认设成 1，实况作品里只有第一个实况能点开，其余全靠「原始链接」。
  现在语义改成 **0 = 全部列出（默认）**，每个实况都有自己的「🎞 播放实况 N」。
- **实况视频 URL 也做瘦身**：`v3-chameleon.usergrowth.com.cn` 这类视频直链
  473 字节，删掉 `rc/btag/ref/dy_q/l` 后 316 字节，实测仍返回
  `206 video/mp4`（编码参数 a/ch/cr/br/qs/mime_type 一律保留）。

### Changed

- **默认字节预算 3900 → 6400**：一条 17 图 + 7 实况的作品，瘦身后
  图片 200×24 + 视频 320×7 + 元数据 ≈ 6.2KB。3900 装不下，结果就是
  「图全放就没按钮、按钮全列就没图」二选一。6400 让两者同时满足；
  平台若按更小上限拒收，仍由多轮收紧重发兜底。
- **播放入口按预算封顶**：链接总量最多占卡片 55%，超了自动少列几条并标注
  「另 N 组实况见原始链接」，不会再因为链接太多把整张卡片顶爆。

## [v1.7.37] - 2026-12-01

### Fixed

- **一条作品仍然刷出多张卡片（v1.7.36 的漏网路径）**：线上实测「图集 18 张 +
  实况 18 个」的作品，主卡只内嵌 **1 张图 + 10 组实况**，剩下的照样补了一页
  续卡。原因是实况配对块按「对」扣预算（封面 URL + 视频 URL + 72 字节，
  一对约 850 字节），十组实况就把 3900 字节预算吃光，图集图根本没位置。
  现在网格版式把实况封面**并入同一张网格**，播放入口只留前 1 条
  （`message.official_gallery_live_links`，0-3），其余标注「另 N 组实况见原始链接」。
- **正文里的实况直链被扣了两次预算**：`实况链接N：url` 这些行渲染时会被
  配对块接管，但预算仍按原正文计算，等于白扣 1300+ 字节。改成按
  `_strip_live_link_lines()` 后的正文算。

### Added

- **图片 URL 瘦身**（`message.official_image_url_slim`，默认开）：抖音图集
  签名 URL 平均 320 字节，`from/s/se/sc/biz_tag/l` 全是统计参数。实测删掉后
  CDN 仍返回 `206 image/jpeg`，单张 321 → 200 字节，**省 38%**。只对已知
  图床生效，`lk3s / x-expires / x-signature` 原样保留（按 `&` 切原始 query
  判断，不解码重编码，签名不会被改写）。
- **字节预算上限从 4096 提到 8000**（`message.official_gallery_bytes`）：
  3900 是「一次必成」的安全值，往上属于试探，超出平台真实上限会被拒收，
  由收紧重发兜底。
- **收紧重发改成多轮**（0.5 → 0.25 → 0.12），并回传实际发出去的图片，
  后续「卡片内 N 张」的统计不会再算错。
- 网格版式不再逐张探测图片真实尺寸（统一固定边长），少 20+ 个 HEAD 请求，
  卡片快 2-3 秒出来；续页的起始余量补上「🔗 原始链接」行的字节，
  修掉续页 4146 字节超限的问题。

### 实测容量（真实抖音签名 URL，8 列 40px）

| 作品规模 | 3900 字节 | 6000 字节 | 8000 字节 |
| --- | --- | --- | --- |
| 17 张 | 17 张全放（3521B） | 全放 | 全放 |
| 30 张 | 18 张 | 29 张 | 30 张全放（5939B） |
| 80 张 | 18 张 | 29 张 | 40 张 |

## [v1.7.36] - 2026-12-01

### Changed

- **官机图集一条作品只发一张卡片**：`official_merge_output` 的注释一直写着
  「图集不补页」，但发卡代码里根本没有判断，`_send_gallery_continuation`
  照旧一页页补 —— 一条 17 图的作品在群里就是「主卡 + 续 2 + 续 3」。
  新增 `message.official_gallery_single_card`（默认开），主卡发完直接返回，
  装不下的图既不补续页也不再逐张补发，正文标一行
  「卡片内 N 张 / 共 M 张｜其余见原始链接」。关掉该开关才恢复旧的续页行为。
- **图集卡片改网格版式**：参考官机图集卡片的观感，去掉首图大图，改成
  「元数据 + 8 列小方图」：`official_gallery_grid`（默认开）、
  `official_gallery_grid_cols`（默认 8）、`official_gallery_grid_thumb`
  （默认 40px）、`official_gallery_lead_image`（默认关）。省下来的首图高度
  换成好几张缩略图，一屏能看完整本图集；实况封面在网格模式下同宽同尺寸。
- **图集卡片的元数据不再加粗**：网格版式下字段行按普通字重排（`来源/类型、
  作者、图集：共 N 张`），时长/大小/画质压成一行竖线分隔，与参考卡片一致；
  短视频/音乐/MV 卡片仍是加粗标签。
- **图片字节开销按实际标签算**：`_gallery_budget_urls` 增加 `overhead` 参数，
  网格小图（`![12 #40px #40px](url)`）按 20 字节、旧版大图按 28 字节计，
  同样 3900 字节预算能多塞几张，且不会低估导致整条被拒。

### Fixed

- **卡片被平台拒收后不再整条退成纯文本**：正文超预算（40034011 / 40054007）
  时按一半图片收紧重渲染并重发一次，保住卡片版式；只在 `rejected`
  （平台明确拒收、确定没发出去）时触发，超时等「状态不确定」不重发，
  避免一条作品刷出两张卡片。

## [v1.7.35] - 2026-12-01

### Fixed

- **汽水 MV 分享链解析 404**：`music.douyin.com/qishui/share/ugc_video?ugc_video_id=`
  里的 `ugc_video_id` 是抖音作品 ID，不是曲目 `track_id`。旧逻辑按 `track_id`
  处理，`seo_track` 回 `status_code=1000091`「SEO页面歌曲未知」，整条解析失败。
  两者同为 19 位数字，只能靠 URL 语义区分——`_qishui_mv_id()` 先认
  `ugc_video_id` / `douyin.com/video|note/<19位>`，`_qishui_track_id()` 只认
  `track_id` / `/track/`。
- **MV 改走抖音作品详情**：`aweme/v1/aweme/detail/?aweme_id=&aid=392139&device_id=2`，
  三域按序回退（`api3-core-c` → `api.amemv.com` → `aweme.snssdk.com`）。详情里的
  `video.video_model.fallback_api` 原样请求即出全部转码档；拿不到句柄时退回
  `bit_rate[]` / `play_addr*` 明文档（最高 720p）。
- **qAAB 播放地址解密**：`main_url` 是 AES-128-CBC 密文，key/iv 由
  `SHA512(SHA512(seed) || SALT)` 派生。插件内置一份 AES-128 实现（不新增依赖），
  已用 FIPS-197 向量 + Node 侧 14 档逐字节对照。

### Changed

- **汽水 MV 卡片改为「MV 播放器」版式**：字段换成 标题 / 类型 / 作者 / 头像 /
  时长 / 大小 / 画质 / 清晰度档 / 播放量 / 简介 / 视频直链；官方机器人渲染成
  🎬 + 16:9 首帧大图（560x315）+ `[▶ 播放视频]`。不再输出「曲名 / 音频 / 音质」，
  否则会被拉回音乐版式（🎵 + 300x300 封面 + ▶ 播放音乐）。
- **MV 出原画（母带）**：`aweme/v1/play` 的 `ratio=default` 零签名直出母带，
  `api-play-hj` 域的 302 Location 带 `qs=13`（平台自己的母带标记）。
  实测同一条汽水 MV：最高转码 1080p 17.6MB，母带 369,034,825 B / 12.05Mbps。
  取不到母带时不误标，`extra.has_original=false` 并回落最高转码。
- **MV 支持选画质**：`/bk音乐 <链接> [原画|4k|2k|1080p|720p|540p]`；卡片里每档
  单独一行直链，官方机器人渲染成 `▶ 原画 / ▶ 1080p / ▶ 720p` 切换按钮。
  同一分辨率的 `4k`/`2160p`、`2k`/`1440p` 归一成一档，不会出现两个 4K。
- **MV 档位表取全量**：fplay 的 `force_fids` 是「按 fid 过滤」，留着只能拿子集；
  去掉后另取一次，实测 14 档 → 17 档（多出 2K/4K 等档）。
- **封面避开 heic**：`video.cover` 常是 `~tplv-…:0.heic`，QQ 卡片不显示；改模板串
  会破签名，按横竖屏改用 `origin_cover` 首帧或 `dynamic_cover` 的 jpeg 变体。
- **MV 不发语音**：`send_voice_message` 对 MV 不生效；失败提示改为「没有拿到可
  播放的视频直链」。
- 汽水兜底统一为 `_qishui_fallback_parse()`：音频分享页 → MV 作品详情，两条路
  互斥，接口 404 时也能出卡片。

### Tests

- 新增 `tests/test_qishui_mv_card.py`（17 条）：AES FIPS 向量、qAAB 黄金向量、
  作品 ID 提取、档位映射、fplay/明文档两条链、卡片字段、播放器渲染、兜底顺序、
  接口 404 仍出 MV 卡片。
- 全量 422 条用例通过。

## [v1.7.34] - 2026-12-01

### Added

- **官方机器人合并输出** `message.official_merge_output`（默认开启）：一次解析
  收敛为一条消息。省掉独立的「正在解析」提示；多个文本节点合并成一张卡片
  （超出 `official_merge_max_chars` 在换行/句号处折叠）；封面内嵌后不再单独
  发图；视频/音频本体跳过。只在真正走 Markdown 卡片的平台生效，
  其他平台行为不变。
- **显式配置优先**：手工写死 `official_card_only=false` 时，合并模式不再强制
  跳过媒体本体，保留「卡片 + 文件」形态。

### Changed

- 图集续页逻辑保持不变：`batch_output.official_gallery_cards` 仍控制装不下的
  图片补几页续卡，合并输出不会吞掉图片内容。
- 批量响应超阈值走 `direct_json_enabled` 时的完整 JSON 分片不受合并开关影响，
  那是用户显式选择的完整数据输出路径。

### Tests

- 新增 `tests/test_official_merge_output.py`（11 条）：文本节点合并、超长折叠、
  平台判定、开关关闭恢复、解析提示拦截、显式 `official_card_only=false` 保留。
- 全量 405 条用例通过。

## [v1.7.33] - 2026-12-01

### Fixed

- **两个机器人「左脚踩右脚」**：原去重只有一份进程内 `_dedup_cache`，键是
  `platform:group:gid:原始链接`。群里挂两个机器人账号（两个 AstrBot 实例或
  两份部署）时，A 解析完发出的结果被 B 当成新链接再解析，B 的结果又被 A
  收走 —— 两边写各自的进程内存，谁也看不见谁，形成死循环。
- **同一作品不同链接形态漏去重**：短链 `v.douyin.com/xxx`、展开后的作品页、
  带 `utm_*` / `previous_page` 等分享参数的链接，原样做键时三者互不相同。

### Added

- **跨进程共享去重存储** `_SharedLinkDedup`：链接到「最近解析时间 / 触发次数」
  落到一份 JSON 文件，读改写用 `msvcrt` / `flock` 排他锁串行化，原子替换写盘。
  默认路径为系统临时目录 `bktools_link_dedup.json`，同机多实例共用；
  `trigger.dedup_store_path` 可改到共享盘供跨机部署使用。
- **链接规范化 + 作品 ID 归一**：`_normalize_link_key()` 去 scheme / `www.` /
  追踪参数并排序查询串；`_work_id_key()` 提取抖音、小红书、B 站、快手、汽水、
  网易云、QQ 音乐、视频号、微博的作品 ID，短链展开前后归到同一个键。
  `_check_dedup(orig, resolved)` 同时用原始链和展开链生成键。
- **机器人发送者识别**：`_is_bot_sender()` 汇总本进程所有平台实例的账号 ID
  （`platform_manager.get_insts()`）、当前事件的 `self_id`，以及
  `trigger.bot_sender_ids` 手工登记的对端账号；命中即跳过自动解析并占用事件。
- **零宽产物指纹**：`_text_result()` 与 `_send_official_card()` 在输出末尾追加
  24 个不可见字符（U+200B / U+2060 编码 "BKT"）；`on_auto` 检测正文与引用原文
  是否带该指纹，跨机、跨框架都能识别「这是同类插件的产物」而不再解析。
- **回环熔断**：同一键在 `dedup_loop_guard_window_sec`（默认 600 秒）内触发
  超过 `dedup_loop_guard_max`（默认 3）次就拒绝解析，作为最后一道保险。
- `/bk状态` 增加「共享去重」「防互踩拦截」两行，可直接确认哪道闸在生效。

### Changed

- `trigger` 新增 8 个配置项：`dedup_shared_store`、`dedup_shared_window_sec`、
  `dedup_store_path`、`dedup_loop_guard_max`、`dedup_loop_guard_window_sec`、
  `dedup_fingerprint`、`ignore_bot_senders`、`bot_sender_ids`。
- 去重缓存仍按群隔离，跨群解析互不影响；共享文件解锁失败时退化为原进程内去重。

### Tests

- 新增 `tests/test_link_dedup.py`（19 条）：链接规范化、作品 ID 提取、指纹往返、
  跨实例去重命中、窗口过期、回环熔断、会话隔离、机器人发送者与指纹拦截。
- 全量 394 条用例通过。

## [v1.7.32] - 2026-12-01

### Fixed

- **`xhslink.cn` 短链不自动解析**：域名表只有 `xhslink.com`，`.cn` 短链在
  `_video_auto_match()` 阶段就被判为不支持，既不触发解析，也进不了小红书专属
  接口分支。现在 `_XHS_DOMAINS` 收录 `xiaohongshu.com` / `xhslink.com` /
  `xhslink.cn` / `xhs.cn` / `xhsurl.cn` 并整体并入 `_VIDEO_DOMAINS`。
- **登录页地址被当成作品地址**：`xhslink.cn` 短链 302 到
  `www.xiaohongshu.com/login?redirectPath=<笔记地址>`，接口拿登录页只会报
  “作品不存在”。新增 `_xhs_unwrap_share_url()` 从 `redirectPath` 还原真实
  笔记地址（保留 `xsec_token` 等分享参数）。
- **HEAD 展开误判**：小红书短链对 HEAD 返回 404 且不跳转，旧代码拿 `resp.url`
  非空就当已展开返回，GET 分支永远走不到。现在只有 URL 真正变化才返回。

### Changed

- `_reply_short_video()` 入口新增 `_normalize_share_link()`：小红书短链先还原成
  笔记页再请求接口，展开失败保留原链接。
- 自动解析、`/bk解析` 已展开出笔记页时直接复用展开结果，避免二次展开。

### Tests

- `tests/test_xhs_parse.py` 增加 `XhsShareLinkTests`（8 条）：短链域名匹配、
  笔记页识别、登录页还原、无关链接不猜、笔记页不重复展开、展开失败保底。
- 全量 375 条用例通过。

## [v1.7.31] - 2026-12-01

### Added

- **小红书专属解析接口**：设置页新增折叠分组 `xhs_parse`（📕 小红书专属解析
  接口，可选，默认关闭）。开启并填入地址后，`xiaohongshu.com` / `xhslink.com`
  链接优先走该接口，其他平台继续使用 `short_video`。
- `_short_video_cfg(link)`：按链接挑选生效配置。专属节内非空字段覆盖通用节，
  留空字段（`""` / `None`）一律继承通用配置，因此只填 endpoint 即可生效。
- `fallback_to_common`（默认开启）：专属接口网络异常或业务失败时，自动用
  通用接口重试一次，并同步切回通用字段映射，避免两套字段路径把结果读空。
- `/bk诊断` 增加「小红书接口」检查行：专属生效 / 已启用但地址为空 / 未启用。

### Changed

- `_fetch_short_video()` 改为返回 `(原始 JSON, 作品数据, 实际生效配置)`；
  `_reply_short_video()` 兼容旧的两元组返回（第三方扩展与测试 mock 不受影响）。
- 请求头合并扩展到三档：`http.headers` → `short_video.headers` →
  `xhs_parse.headers`，后者覆盖前者。
- 小红书专属接口的字段映射与通用接口完全同构（26 个 `path_*` + `success_codes`），
  默认值全部为空串，语义为「沿用通用」。

### Tests

- 新增 `tests/test_xhs_parse.py`（17 条）：开关/空地址/非小红书链接回落、
  非空字段覆盖、通用配置不被就地修改、请求头叠加、失败回落与不回落、
  业务码透传 msg，以及 schema 字段与代码读取键一一对应的防回归检查。
- 全量 367 条用例通过。

## [v1.7.30] - 2026-11-30

### Fixed

- **实况封面与播放链接脱节**：卡片把实况封面当普通图集图排进两列网格，3 条
  实况直链堆在正文，续页则完全没有播放入口 —— 用户看到一堆封面不知道哪张
  对应哪个视频。现在按接口的 `live_photo` 配对（image ↔ video）成组渲染：
  一张封面紧接它自己的 `[🎞 播放实况 N]`，组与组之间用 `***` 分割。
- **续页承载实况组**：主卡装不下的实况按「整组」进续页，封面与视频不跨页
  拆开；续页同时承接剩余图集图，顺序与主卡一致（图在前、实况组在后）。
- 续页的图号与实况组号接着主卡往下排，不再从 1 重新开始。

### Changed

- 预算按作品原始顺序分配（图集图 → 实况组），实况组整组保留不切开；
  主卡一对都放不下时宁可全交给续页，也不撑爆 4096 字节被平台整条拒绝。
- 实况直链行不再渲染进正文（由配对块接管），仅在实况组完全没进主卡时保留
  作为兜底入口；按钮行仍按完整正文生成。

### Added

- `_live_photo_pairs()`：从 `live_photo` 取「封面 ↔ 视频」配对。
- `_render_player_card_md(..., live_pairs=, live_pair_sizes=)`：实况配对块渲染。
- `_live_pairs_from_text()`：没有原始数据时按「实况封面张数 + 实况链接行」
  从图集尾部推断配对（普通降级发送路径使用）。

### Tests

- 更新 `BatchLongUrlCardTests` / `BatchOfficialGalleryCardTests` /
  `GalleryReplyFlowTests`，改为校验跨页配对完整、每页 ≤4096 字节、组内
  封面在前链接在后。全量 350 条用例通过。

## [v1.7.29] - 2026-11-30

### Fixed

- **续卡没有实况按钮**：`_send_gallery_continuation()` 之前固定传空按钮行，
  第二页只能看图、点不到实况。现在续页用主卡的完整正文生成同一套按钮行
  （播放实况 / 视频 / 原始链接），每页都能播。
- 普通图集卡片的续页同样修复；按钮按裁剪前的完整正文生成，不受「图片优先」
  丢直链的影响。

### Tests

- 新增 `test_continuation_page_carries_buttons`，全量 350 条用例通过。

## [v1.7.28] - 2026-11-30

### Fixed

- **卡片内图片被压到个位数**：正文预算原来按「字符数 3500」算，抖音签名图
  单条 URL 就有 250+ 字节，17 图 + 7 实况的作品只塞得进 4 张。现改为按
  UTF-8 **字节**计算（默认 3900，平台上限 4096），同一作品主卡可塞 11 张。

### Added

- `batch_output.official_gallery_cards`（默认 3）：单卡装不下的图片按「续卡」
  继续发（续页只放图片 + 原始链接，不重复元数据），17 图作品两页发完。
  0 = 不限制，内部封顶 20 页防刷屏。
- `message.official_gallery_bytes`（默认 3900）：卡片正文字节预算可调。

### Changed

- `message.official_gallery_max_images` 默认改为 `0`（不限张数），仍可填
  1-60 手动截断；官方卡片不再套 `max_images_per_work` 的 9 张限制。
- **图片优先**：字节不足时先丢正文里的 `实况链接N / 视频链接 / 原声链接`
  行（至少保留 1 条），按钮仍按完整文本生成，播放入口不丢；`原始链接` 永不裁剪。
- 展示行改为 `本条 N 张 / 共 M 张（含实况封面 K 张）`，并区分「其余见后续
  续卡或原始链接」与「其余见原始链接」。
- 图集尺寸探测加并发上限（6），图片数量放开后不会一次打几十个请求。

### Tests

- 新增 `CardByteBudgetTests`（5 条）、`BatchLongUrlCardTests`（2 条），
  全量 349 条用例通过。

## [v1.7.27] - 2026-11-30

### Added

- **官方机器人批量图集/实况改发单卡片**：`batch_output.direct_json_enabled`
  命中阈值时，`qq_official` 不再发送完整响应 JSON，而是渲染一张
  内嵌图片的播放器卡片（首图大图 + 两列缩略图 + 原始链接/按钮）。
  几百张图的作品群里只留一条消息，完整列表通过「🔗 原始链接」回看。
  新配置 `batch_output.official_card_mode`（默认开）。
- 卡片正文新增 `展示：卡片内 N 张 / 共 M 张，其余见原始链接`，
  明确告知未内嵌的图片去哪看，避免用户以为丢图。
- `_shrink_card_text()`：压缩超长简介/标签行（URL 行不截断），
  防止 QQ Markdown 正文超限导致整条卡片被拒。

### Fixed

- **新版 AstrBot 以包形式加载插件时 `campaign_manager` 导入失败**：插件目录不在
  `sys.path`，绝对导入抛 `No module named 'campaign_manager'`，活动发放功能被整体
  停用。现在导入前把插件目录补进 `sys.path`，可选模块正常加载。

### Changed

- 批量卡片最多内嵌 `message.official_gallery_max_images` 张（默认 9，上限 12），
  超出部分不再逐张补发；实况直链最多 3 条，视频/实况本体不再单独发送。
- 卡片发送失败时退回纯文本摘要，仍然不发完整 JSON；只有兜底也失败才降级原逻辑。
- 关闭 `official_gallery_in_card` 或 `official_card_mode` 时保持原有
  JSON 文件 / 打包消息输出；NapCat、微信等非卡片平台行为不变。

### Tests

- 新增 `BatchOfficialGalleryCardTests`（6 条）与 `ShrinkCardTextTests`（3 条），
  全量 342 条用例通过。

## [v1.7.26] - 2026-11-12

### Fixed

- **汽水音乐一直返回错误链接（不是接口里的主直链）**：`_music_link_parse`
  对汽水固定「分享页直解优先」，只要分享页 SSR 能解析出来就直接用
  `audioWithLyricsOption.url`，配置的解析接口根本没被调用；而按《音乐解析
  统一 JSON 2.0》，`data.url` 才是上游挑好的主档直链（例：`qs=13` 的 FLAC
  录音室音质 30.27MB），分享页那条常落到低码率副本或已过期地址。
  现在改为**接口优先、分享页兜底**。
- **`data.url` 为空时卡片没有可播链接**：新增 `_music_main_url()`，
  依次尝试 `url` → `download_url` → `music_url`，全缺时按 `quality_type`
  降序从 `qualities[]` 取最高可用档（`locked` / 空 url 档自动跳过）。
- **接口 4xx 直接判死**：汽水接口返回非成功码时改用分享页直解兜底，
  不再把「无权限」这类上游文案原样甩给用户。
- **接口字段不全导致卡片缺行**：主链保留，仅对缺失的
  `cover / album / lyric / singer / duration_ms` 用分享页补齐，**不覆盖 url**。

### Added

- `tests/test_qishui_music_link.py`：9 条回归用例，锁死「主链优先 + 三类兜底」。

## [v1.7.25] - 2026-11-02

### Fixed

- **`/bk点歌 2` 被当成没带序号，只回「用法：/bk点歌 <序号>」**：
  `_cmd_arg` 用 `message_str.startswith("/bk点歌")` 取参数，但群里「引用回复」
  时 AstrBot 会把被引用内容摘要、`[At:xxx]` 占位一并拼进 `message_str`，
  命令词不在开头 → 参数取成空串 → 明明带了序号却报用法。
  现在改为定位命令词最后一次出现的位置，并校验其后必须紧跟空白
  （避免 `bk点歌单` 误匹配）。
- **序号被拼了其它字符就失效**：`2 [表情:12]`、全角 `２` 之类原先
  `isdigit()` 直接判否。新增 `_first_int()` 只取第一段数字，全角与占位符都能识别。
- **文本解析失效时命令完全不可用**：`/bk点歌` 改为声明 `index: str = ""`，
  由 AstrBot 的 CommandFilter 自动注入 `parsed_params`，与文本解析互为兜底。
- **群聊只回一个数字选歌**同样改用 `_as_pure_index()`：允许 `2`、`２`、
  `2 [表情:12]`，但「第2集」「2 首歌」这类含文字的聊天内容不会被误判成点歌。
- **没有搜歌记录时的提示**更明确：说明可能是超过 5 分钟有效期，引导重新搜索。

## [v1.7.24] - 2026-11-02

### Fixed

- **选了 `batch_full_response_mode=file` 却仍然收到打包 JSON 消息**：
  AstrBot 把 JSON 写到自己的 `/tmp/bktools_batch/` 后交给 `File` 组件，
  aiocqhttp 适配器会把它转成 `file:///tmp/...`；AstrBot 与 NapCat / Lagrange
  **不在同一容器**时，协议端读不到这个路径，上传必然失败，代码随即静默降级成
  打包消息——配置看起来完全没生效。现在改为优先走 OneBot 标准文件接口
  （`upload_group_file` / `upload_private_file`）并用 `base64://` 传输文件内容，
  不依赖共享文件系统。
- **摘要卡片发不出去就直接放弃文件**：改为仅告警并继续发送 JSON 文件，
  避免「选了 file 只拿到合并转发」。
- **文件上传超时被当成失败**：上传超时只是没等到回执，协议端通常已经收到；
  原先会再补发一条打包消息造成重复，现在视为已发送。

### Added

- `batch_output.file_transport`：`auto`（默认，base64 优先、超限回退本地路径）/
  `base64`（强制 base64）/ `path`（强制本地路径，仅同容器或共享卷场景）。
- `runtime_limits.file_base64_max_mb`：base64 传输上限，默认 8MB。
- `/bk诊断` 新增「大批量输出」一行：显示发送方式、传输方式与平台文件能力，
  可直接看出为什么会降级成打包消息。

## [v1.7.23] - 2026-11-02

### Fixed

- **普通 QQ 适配器（aiocqhttp / NapCat / Lagrange）发链接没有任何输出**：
  自动解析 handler 原本与 AstrBot 内置 `astrbot.main.on_message` 同为 `priority=0`，
  而内置 handler 先注册、又是 async generator——只要它 yield 了 LLM 请求，
  `StarRequestSubStage` 就停在那里等模型返回，插件 handler 永远轮不到执行，
  群里表现为「发了链接，机器人一声不响，随后模型瞎答一句」。
  现在自动解析以 `priority=1000` 注册（低于内置会话控制 maxsize，高于内置群聊回复），
  先于内置处理器执行。
- **命中可解析链接立即占用事件**：去重命中、并发跳过、功能关闭、解析失败等
  静默分支不再把同一条消息漏给 LLM 重复回答。
- **触发开关默认值兜底**：`trigger.auto_short_video / auto_douyin_profile /
  auto_music_link` 缺键时按默认开启处理，避免旧配置静默关闭自动解析。

### Added

- 新增 `/bk解析 <链接>`：万能解析入口，按链接类型自动分派到短视频 / 音乐 /
  抖音主页，不用记子命令（此前用户敲 `/bk解析` 会被 LLM 当成闲聊）。
- 自动解析命中时输出 INFO 日志（平台、handler 优先级、命中的链接），
  便于确认「到底有没有进插件」。
- `/bk诊断` 增加「群聊主动回复」「自动解析开关 + handler 优先级」两项自检。

## [v1.7.22] - 2026-11-02

### Added

- **图集单卡片**：图集作品的图片全部内嵌进同一条播放器卡片（首图大图 +
  其余两列缩略图），不再「一条作品刷 9 条图片消息」。图片按真实宽高比等比缩放
  （只读文件头探测尺寸），竖图/横图都不会被拉伸变形。
- **实况单卡片**：实况封面内嵌进卡片，并新增 `实况链接：<url>` 行，渲染为
  `[🎞 播放实况](url)` 链接；开启 keyboard 权限时同时生成「🎞 播放实况」按钮
  （多个实况依次为「🎞 实况2」「🎞 实况3」，最多 3 个）。
- 新增 `message.official_gallery_in_card`（默认开）、`message.official_gallery_max_images`
  （默认 9，1~12）：控制图集/实况是否内嵌、卡片内最多放几张。
- 新增 `/bk卡片测试 图集 <图片URL...>` 与 `/bk卡片测试 实况 <图片URL...>`：
  不发真实作品也能验证多图内嵌版式与实况按钮。

### Changed

- 卡片内嵌的图片（封面/图集/实况封面）在卡片发送成功后不再单独发送；
  超出上限或超出卡片字符预算的图片仍逐张发送，**不丢图**。
- 卡片整条发送失败时（如某张图转存失败）自动退回纯文本 + 全量图片兜底。
- 独立文本节点 `视频：<url>` / `实况：<url>` 在卡片模式下统一过滤，避免
  「卡片 + 裸链接」重复。
- `/bk卡片测试` 日志与结尾自检补充「内嵌图数量」。

### Fixed

- 图集作品在 QQ 官方机器人上每张图各发一条消息（群里刷屏）。
- 实况作品卡片只有封面、没有可点击的播放/查看入口。
- 实况封面（`live_photo[].image`）此前完全不展示。

### Compatibility

- 仅对 `card` 输出档位（当前为 QQ 官方机器人）生效；NapCat/微信/Telegram 等
  平台输出保持原样。
- 关闭 `official_gallery_in_card` 即恢复 v1.7.21 的「封面 + 逐张图片」行为。

## [v1.7.21] - 2026-11-02

### Added

- **适配器自适应识别**：识别顺序改为「平台名精确 → 平台名特征 token → 平台实例 ID →
  事件类名 → 适配器类名/模块名」。用户在 AstrBot 里改了平台名也能认出适配器。
- 能力位新增 `card`（播放器卡片）、`inline_image`（正文内嵌图片）、`voice`（语音组件）；
  内置表补充企业微信、Slack、KOOK、Satori、MQTT，并把 Telegram/Discord/Lark 等
  从「未知平台（合并转发）」改为各自的真实能力。
- 新增输出档位 `style`：`card` / `markdown` / `forward` / `plain`，短视频、音乐、
  JSON 分片、批量输出统一按档位选择发送方式。
- 新增 `/bk适配器`：显示平台名、实例 ID、事件类、识别方式、能力档案、输出档位、能力位，
  并给出可直接粘贴的 `custom_adapter_caps` 示例。
- `/bk诊断` 增加「能力档案 / 识别方式 / 输出档位 / 卡片 / 内嵌图 / 语音 / 分片长度」。

### Changed

- `message.custom_adapter_caps` 支持 `card` / `inline_image` / `voice` 三个新键，
  并可用 `*` 作为所有平台的兜底配置。
- `_is_wechat_platform()` 改为查询能力表，避免与能力表两套规则打架。
- `/bk卡片测试` 的准入从「是否支持 Markdown」改为「是否具备卡片能力」，非卡片平台给出提示。

### Fixed

- 音乐路径在「支持 Markdown 但不能内嵌图片」的平台上会误用卡片版式（`##`/`![]()` 原样显示），
  现按档位分别渲染。

## [v1.7.20] - 2026-11-02

### Changed

- **音乐解析收敛为「单张播放器卡片」**：此前 `official_card_only` 只覆盖短视频，音乐解析的语音是
  在卡片之前独立发送的，开关管不到，群里会出现「语音 + 卡片 + 封面」多条。现在官方机器人发出
  播放器卡片后不再单独发送语音/音频本体与封面（封面 300×300 内嵌进卡片），卡片内
  `[▶ 播放音乐]`、`[📄 歌词]` 单击即跳转；只有卡片发送失败时才补发纯文本 + 封面 + 语音。
  其他平台（NapCat / 微信等）行为不变。网易云关键词点歌走同一路径，同样只发一张卡片。
- 音乐发送逻辑抽成 `_send_music_result()`，语音发送抽成 `_send_voice_preview()`，便于复用与测试。

### Fixed

- 语音转码失败时，下载到临时目录的 mp3 未被清理（临时文件泄漏）。

## [v1.7.19] - 2026-11-02

### Fixed

- **卡片「🎵 播放原声」整行消失**：原声链接只读 `music.url`，接口改名/缓存返回旧结构时该行直接不渲染。
  现按 `music.url → play_url → play → src → link → download_url → audio →
  play_addr.url_list → music_url → origin_audio_url → audio.url` 逐级兜底，
  兼容 `//host/path` 协议相对地址；配置路径写错时也会退回 `music.url`。

### Added

- 原声信息存在但没有直链时，日志打印本次响应 `music` 的实际字段名，便于定位是字段改名还是上游缺字段。
- `debug.enable` 开启时，卡片发送前输出「卡片原文」，可对照最终 Markdown 查漏行。

## [v1.7.18] - 2026-11-02

### Added

- **`message.official_card_only`（默认开启）**：官方机器人发出播放器卡片后不再单独发送
  视频/音频本体，群里只留一条卡片；卡片内的播放链接单击即可跳转。
  设为 `false` 可恢复「卡片 + 视频」两条的旧行为。

### Changed

- 卡片发送失败（或未走卡片）时仍会补发视频/音频，避免内容丢失。
- `/bk诊断` 的「输出配置」一行新增 `official_card_only` 实际取值。

## [v1.7.17] - 2026-11-02

### Fixed

- **`<qqbot-at-user id="..." />` 原始标签泄露**：AstrBot 的 qqofficial 适配器把 `At` 组件
  拼成该标签写进正文，但带媒体的消息走 `msg_type=7`、纯文本默认走 Markdown（`msg_type=2`），
  两处都不解析它，用户会看到一串 XML（发 `/helps` 时最明显）。
  新增 `on_decorating_result` 钩子，在发送前剥掉无法渲染的 `At` 组件。

### Added

- 配置 `message.official_strip_at`（默认开）：仅在 qq_official 系平台、
  且「含图片/视频/语音/文件」或「走 Markdown」时生效；
  纯文本 + 显式 `use_markdown=False`（标签真能生效）会保留。

## [v1.7.16] - 2026-11-02

### Fixed

- **不 @ 不回话（AstrBot 层）**：`on_auto` 解析完链接后未调用 `stop_event()`，去重命中、
  解析取消等静默分支会让消息继续流向 LLM；LLM 一旦超时重试就会占住会话，
  后续消息被 `ProcessStage` 的 follow-up 机制吞掉，插件 handler 不执行。
  现所有「已消费该链接」的分支统一 `_claim_event(event)`。

### Added

- `/bk诊断` 增加**会话占用自检**（当前会话是否有活跃 Agent 运行）、唤醒前缀、
  群聊 LLM 开关状态，直接区分「平台没推消息」与「消息被会话吞掉」。
- 卡片渲染日志补充按钮为空的**具体原因**：组件缺失 / 配置关闭 / 上次被拒冷却中 /
  卡片内无可跳转链接。

### Changed

- `不支持合并转发，降级为逐条发送` 与 `视频阈值…正常发送` 降为 DEBUG。
  qq_official 的 v2 消息接口没有合并转发类型，拆成「卡片 + 视频」两条属预期行为。

## [v1.7.15] - 2026-11-02

### Fixed

- **视频直链没进卡片**：`视频：<直链>` 原先作为独立 Plain 节点单独发一条消息。官方机器人启用卡片时，
  直链改为写进卡片 `[▶ 播放视频](url)`，并过滤掉重复的独立文本节点。
- **链接被按钮吞掉**：开启 `official_buttons` 时卡片会移除链接行，而自定义 keyboard 属内邀能力、
  多数机器人发不出去 → 链接丢失。现在链接始终保留在正文，按钮仅作额外入口。

### Added

- `message.official_avatar_in_card`（默认开）：作者头像以 64×64 块级小图放进卡片作者名上方；
  卡片模式下不再单独发送「作者头像」文字 + 图片消息。

## [v1.7.14] - 2026-11-02

### Fixed

- **真实解析的封面没有内嵌进卡片**：AstrBot 的 `Image.fromURL()` 只把地址写进 `file`，`url` 字段为空，
  而封面预扫描只读 `url`，导致真实链路永远拿不到封面、又把图片单独发一条。新增
  `_image_public_url()` 依次检查 `url`/`file`/`path`，预扫描与去重判断统一使用。
- 卡片内嵌封面后，同一张图不再重复发送。

### Added

- `_cover_markdown_size()`：读前 256KB 探测封面真实宽高，等比缩放后再写进 Markdown；
  抖音 9:16 竖版封面不再被 560×315 拉伸变形，探测失败自动回退默认尺寸。

## [v1.7.13] - 2026-11-02

### Changed

- 无 keyboard 权限时，卡片链接行改为 Markdown 链接 `[▶ 播放视频](url)`：QQ 原生 Markdown 的
  链接/图片能力自 2026/04 起对全部机器人在群聊、单聊开放，单击即可跳转播放，不再输出裸链接。
- 有按钮权限时仍优先生成 keyboard 按钮行，正文不重复链接，两条路径自动切换。

### Added

- `/bk卡片测试` 不给封面参数时使用 QQ 开放平台文档示例图作样张封面，保证「内嵌封面」链路
  每次都被真实验证。
- `/bk卡片测试` 结束追加【卡片自检】：封面写入情况、按钮组件/配置开关/冷却状态与具体原因。
- `/bk诊断` 增加按钮能力说明：自定义 keyboard 属开放平台「内邀开通」能力，模板按钮需申请。

## [v1.7.12] - 2026-11-02

### Fixed

- 播放器卡片标题重复：标题已作为 `## 🎬 标题` 头部，正文不再重复输出「标题/曲名」字段行。
- 卡片版式顺序调整：作者/平台/原声等字段在前，时长/大小/画质等元信息引用块在后。
- 管理命令在 QQ 官方机器人上误判「权限不足」：官方机器人只返回 openid，填 QQ 号永远不命中。
  现在会优先采信 AstrBot 全局管理员身份（`event.is_admin()`），并在拒绝时回显真实用户 ID。
- `security.admin_user_ids` 兼容字符串形式（逗号/空格/分号分隔），不再因手工填写格式导致不匹配。

### Changed

- `message.official_buttons` 默认改为开启：卡片默认带按钮，未申请 keyboard 权限时自动降级为
  无按钮卡片，并冷却 10 分钟再重试，避免每张卡片都先失败一次。

## [v1.7.11] - 2026-11-02

### Added

- 新增 `/bk卡片测试 [封面URL]`（管理员）：发送一张官方机器人 Markdown 卡片样张，
  用于单独验证 Markdown 渲染、封面内嵌与按钮 keyboard 权限，不依赖解析流程。
- `/bk诊断` 增加平台适配器能力明细（平台名 / 合并转发 / 文件 / Markdown / Markdown API）
  与输出配置快照（official_markdown、official_buttons、pack_forward）。

### Fixed

- 若 AstrBot 版本的 MessageChain 不支持 `use_markdown`，自动关闭 Markdown 排版并
  退回纯文本卡片，避免把 `##`、`**`、`![]()` 等语法原样发给用户。

## [v1.7.10] - 2026-11-02

### Added

- 启动日志打印插件版本与运行文件绝对路径（识别旧模块未重启 / 多份安装）。
- `/bk版本` 与 `/bk诊断` 输出运行文件路径，便于确认实际加载的插件目录。

### Fixed

- 播放器卡片未生效排查支持：版本可自证，日志可定位发送分支。

## [v1.7.9] - 2026-11-02

### Added

- 播放器卡片渲染增加版本诊断日志（`BKtools v* 官方机器人播放器卡片已渲染`），用于确认新版式生效。
- `/bk诊断` 新增官方机器人环境自检：插件版本、Markdown 排版状态、非 @ 消息（群全量模式）配置指引。

### 说明

- 「官方机器人必须 @ 才解析」：经排查 AstrBot qqofficial 适配器已实现 `group_message_create`（全量模式）事件与 `public_messages` 订阅，插件侧无过滤——根因是 QQ 平台权限未开：需在 QQ 开放平台开通「接收所有消息」，并由群主在群设置里把机器人消息范围改为「接收全部消息」。

## [v1.7.8] - 2026-11-02

### Added

- **官方机器人播放器卡片**：解析卡片重构为富 Markdown 版式——
  `## 🎬/🎵 标题` 头部、内嵌封面图（视频 560x315 / 音乐 300x300，开放平台自动转存公网图片）、
  字段加粗行、时长/大小/画质/音质块引用行、结尾分割线，对标官方原生 Markdown 全量语法
  （2026/04 起群聊/单聊已对全部机器人开放，无需申请）。
- **按钮 emoji 化**：跳转按钮 label 升级为 ▶ 播放视频 / 🎵 播放原声 / ▶ 播放音乐 / 📄 歌词 / 🔗 原始链接 / 🏠 主页。
- 开启按钮时长链接行从卡片正文移除（按钮代替），关闭时保留为可点击 `<URL>` 形式。
- 已内嵌卡片的封面图不再单独重复发送。
- 卡片发送失败（如图片转存失败）自动兜底纯文本重发。

## [v1.7.7] - 2026-11-02

### Added

- 适配《音乐解析统一 JSON 格式 2.0》（2026-10-31）的字段与卡片展示：
  - 字段默认路径改为 2.0 字段名优先：曲名 `name`、歌手 `singer`（含 `artists[].name`）、专辑 `album`、封面 `cover`、音质标签 `label`（已是中文直接展示）、码率 `br`；1.0 旧字段（albumname/artistsname/ar_name/al_name/pic 等）全部保留为兜底候选，未升级的后端不受影响
  - 卡片新增行：**时长**（`full_duration_ms`/`duration_ms` 毫秒换算 mm:ss）、**音质档**（`qualities[]` 多档摘要，如 `极高音质 1.84MB / 无损音质（无权限）`，最多 5 档、locked 档标注无权限）、`type=mv` 时显示 **类型：MV**、`preview: true` 时时长后追加 **（试听片段）** 提示
  - `label`/`level` 均缺失时按 2.0 `quality_type` 统一编号映射中文标签（1=标准音质 … 6=空间音频）
  - 歌词为空时回退读取翻译歌词 `tlyric`
- 配置默认值同步（`netease.parse_author/parse_cover/parse_album/parse_quality`、`link_only_music.qishui_title_path/qishui_author_path/qishui_cover_path`）：已保存过配置的实例沿用旧值，靠候选链自动兜底 2.0/1.0

### Fixed

- 专辑兜底链顺序修正：1.0 的 `al_name`（真实专辑字段）优先于 `albumname`（1.0 汽水里存的是曲名），避免把曲名当专辑展示

## [v1.7.6] - 2026-11-02

### Added

- 官方机器人「卡片 + 按钮」完整形态：
  - 按钮行升级为**多按钮**：除「原始链接」外，摘要卡片里的 视频直链/原声链接/音频直链/歌词链接 等链接行自动变为对应跳转按钮（单行最多 5 个，超过 1024 字节的直链自动跳过——QQ keyboard action data 上限）
  - **正常解析路径**（合并转发降级发送）也支持按钮：官方机器人每次解析输出 = Markdown 卡片 + 按钮行
  - **音乐解析**适配官方机器人：此前直接发 Nodes 合并转发（官方机器人不支持，会异常），现在改为 Markdown 卡片发送 + 可选按钮（音频直链/原始分享链接）
  - 卡片+按钮发送失败（未申请 keyboard 权限等）自动降级为无按钮 Markdown 卡片，保证结果必达

### Fixed

- 音乐解析在 QQ 官方机器人/微信系平台不再尝试发送 Nodes 合并转发（官方机器人本就不支持）

## [v1.7.5] - 2026-11-02

### Added

- QQ 官方机器人 Markdown 输出优化（基于 AstrBot qqofficial 适配器的 `use_markdown_` 能力）：
  - 摘要卡片在官方机器人上按 Markdown 排版发送（字段标签加粗，如 `**标题**：xxx`），观感更好；机器人未获得原生 Markdown 权限时 AstrBot 适配器自动回退纯文本，开启无副作用
  - JSON 原文分片强制纯文本发送（`use_markdown=False`），避免 JSON 被 Markdown 渲染破坏
  - 新增 `message.official_markdown` 配置（默认开启），关闭后官方机器人一律发纯文本
- 新增 `message.official_buttons` 配置（默认关闭）：批量输出摘要卡片附带「原始链接」跳转按钮（inline keyboard，基于 ActionRow/Button 可移植组件）。需要官方平台 keyboard 权限，未授权发送失败时自动降级为无按钮摘要重发；AstrBot 版本过旧无按钮组件时自动停用
- 适配器能力表新增 `markdown` 能力位（`qq_official=True`，其余平台 `False`），`message.custom_adapter_caps` 支持按平台自定义 `markdown` 覆盖

### Changed

- 不支持合并转发的平台降级路径（`_send_forward_as_plain`）：Plain 文本卡片改走普通文本消息并按平台能力附加 Markdown 排版标记；微信平台能力不变、文本内容与旧版一致

## [v1.7.4] - 2026-11-02

### Added

- 平台适配器能力自动适配：新增 `_adapter_caps`，按 `get_platform_name()` 匹配内置能力表（`forward` 合并转发 / `file` 文件发送 / `text_chunk_chars` 文本分片长度）
  - `qq_official`（QQ 官方机器人）：不支持合并转发与任意文件上传，长 JSON 与批量响应自动降级为普通文本分片（默认 1000 字符/片）
  - `aiocqhttp`/NapCat/OneBot 系：合并转发 + 文件均支持（行为不变）
  - 微信系（wechatpadpro/gewechat 等）：逐条分片（行为不变）
  - telegram/discord/lark：支持文件、不支持合并转发；dingtalk：仅文本分片
  - 未知平台：沿用旧版合并转发行为，保证兼容
- 新增 `message.custom_adapter_caps` 配置（JSON 字符串）：按平台名自定义适配器能力（`forward`/`file`/`text_chunk_chars`），新适配器无需改代码即可接入；非法 JSON 忽略并告警

### Changed

- `_send_json_result`、`_send_batch_full_response`、`_send_packed_or_json` 的微信专属分支统一改为按适配器能力判断

## [v1.7.3] - 2026-11-02

### Fixed

- 修复批量输出（图集/实况数量超阈值）时合并转发消息发送失败的问题：NapCat 对过大的合并转发返回 `ActionFailed retcode=1200`（`send_forward_msg` 失败，res_id 为空），且失败后不再重发，导致完整响应彻底丢失

### Added

- 新增 `message.batch_full_response_mode` 配置，默认 `file`：先发送可读摘要卡片（普通文本），再把完整响应（已脱敏）保存为 `BKtools_解析响应_<时间戳>.json` 文件发送，走 `upload_file` 接口而不经过转发消息通道
- `forward` 选项保留原打包合并转发行为；file 模式发送失败（含 JSON 超过输出大小限制）时自动降级为打包消息，保证结果不丢失
- 微信平台不支持文件发送，维持原有的逐条分片逻辑

## [v1.7.2] - 2026-11-02

### Fixed

- 移除音乐直链的展示截断（v1.6.6 引入的 `message.shorten_music_link`）：截断后的链接（以 `…` 结尾）复制出去无法使用，音频/歌词直链现在始终完整展示
- 移除对应的 `message.shorten_music_link` 配置项（已保存过该配置的实例会自动忽略）

## [v1.7.1] - 2026-10-19

### Fixed

- 修复 QQ 引用消息自动解析时传参残缺的问题（`{"url":["https://v.douyin.com/WM5"]}`）：客户端引用长文本会在约第 79 字符处截断并追加 `...`，插件 `_extract_urls` 把尾部的连续省略号当作「结尾标点」剥掉，于是把 `https://v.douyin.com/WM5` 这种残链当成完整链接送接口，解析必然失败

### Changed

- 自动解析的选链逻辑重写（`_select_parse_urls`）：现在会读取引用/回复消息段（Reply 组件）里**被引用消息的完整原文**（适配器通过 `get_msg` 拉取的全量文本）一并参与选链，完整链接优先于截断链接；用户自己发送的完整链接始终优先于引用内容
- 尾部连续省略号（`...` / `…`）的链接会被判定为「疑似截断残链」；当只剩残链、没有任何完整链接时，不再白白请求接口，改为提示「链接不完整：请直接发送完整链接，或复制整段分享文案后单独发送」，并记录警告日志
- 新增 `_quoted_message_texts`（按特征属性识别 Reply 组件，避免对 AstrBot 版本的硬依赖）与 `_extract_url_candidates`；`_extract_urls` 保留原签名作为兼容入口
- 新增 `tests/test_quoted_link.py`（14 个用例）：直接发送分享文案回归、截断标记、引用原文优先、仅剩残链提示、去重、异常 `message_obj` 不抛错等

### Fixed（可选模块缺文件不再拖垮整个插件）

- 修复部署目录缺少 `campaign_manager` / `open_api_client` / `github_star` / `survey_adapter` 时报 `No module named 'campaign_manager'`、**整个插件加载失败**（短视频/音乐解析一起不可用）的问题：可选模块改为 fail-soft 导入，缺失时仅停用活动发放并记录警告，核心解析完全不受影响；`/bk领奖`、`/bk活动`、`/bk开放Key` 会给出「请用完整插件包重新安装」的明确提示
- 修复 v1.7.0 遗留的 `self._campaign_mgr` **实例属性遮蔽同名方法**问题：`__init__` 里的编排器实例属性与惰性构建方法重名，导致 `/bk领奖`、`/bk活动` 一调用就抛 `TypeError: 'NoneType' object is not callable`；方法已更名为 `_campaign_ensure`（属性名不变），原测试只覆盖子模块、没走到这条链路所以未暴露
- `package_plugin.py` 的打包清单补上 v1.7.0 的 4 个新模块，否则打出的 zip 装上必报缺模块

## [v1.7.0] - 2026-10-15

### Added

- 开放 API 活动发放：新增 `open_api` 与 `campaigns` 两组配置。群内用 `/bk领奖 <活动ID>` 领取活动奖励；管理端用 `/bk开放Key`（校验接口 Key 连通性与权限）与 `/bk活动`（查看活动列表、`重载` 强制重建配置）
- 双门禁：GitHub star 校验 + 问卷校验（卷王 / 自定义 HTTP 两种 provider），两个条件都通过才发奖
- 本地防刷：同会话冷却（`cooldown_sec`）、每日领取上限（`max_claims_per_chat_day`）、按用户 / IP 次数限制；参与记录原子写入且只增不删
- `/bk状态` 与 `/bk诊断` 增加活动发放就绪状态与开放 API Key 配置校验结果（可识别脱敏占位值）
- 新增模块 `open_api_client.py`（开放 API 客户端）、`campaign_manager.py`（活动编排 + 本地状态存储）、`survey_adapter.py`（问卷校验适配）、`github_star.py`（star 校验），配套 `tests/test_openapi_campaign.py`

### Changed

- 活动条目用 `type_code`（兑换码类型代码，如 `NEWBIE`）指向奖励类型，不再要求填写数字 ID。旧配置里的 `type_id` 字段仍被识别（纯数字时按数字 ID 传给平台），无需改动即可平滑升级
- `_conf_schema.json` 由 16 组配置扩展到 18 组（纯新增，原有分组未改动）

### Fixed

- 修复成功响应的 `code: 0` 被当成失败：原先 `int(payload.get("code") or -1)` 会把 0 变成 -1，导致所有成功的发奖调用被判失败并重试
- 修复本地防刷时间戳解析失效：ISO 8601 时间串无法被 `%Y-%m-%d %H:%M:%S` 解析，冷却与每日上限实际完全未生效；现改为 `fromisoformat` 优先 + 多格式兜底，且非空但非法的时间串返回 `None` 而不是当有效时间
- 修复冷却期内被误标记为「未开始」的问题
- 修复问卷成功判定大小写敏感（Python `True` vs `"true"`）导致已提交用户被判未提交的问题
- 修复问卷 provider 构建失败被静默跳过（fail-open）的问题：现改为整体停用活动发放
- 修复 `_claim_inner` 引用未定义变量 `chat_ref` 导致的 `NameError`
- 修复 `campaigns` 条目的 `star` / `survey` 子配置被当作字典切片处理导致的 `TypeError: unhashable type: 'slice'`
- 修复 HTTP 可靠性配置键名与开放 API 客户端入参不匹配导致的 `TypeError`：`retry_backoff_ms`（毫秒）与 `circuit_failure_threshold` 现在显式映射为 `retry_backoff_sec` / `circuit_threshold`，不再直接 splat 整个配置节

### Security

- 发放链路一律 fail-closed：配置缺失、Key 无发奖权限、provider 未配置、网络或结构异常都按「暂不可用」收敛，绝不放行
- GitHub token 缺失时 star 条件一律不通过，不降级为放行
- 联系方式只进入问卷请求体，不落日志、不落状态文件
- 参与记录文件只增不删，防止通过删除记录重复领取

## [v1.6.6] - 2026-09-21

### Added

- 音乐卡片补充字段：大小、音质（格式 / 音质等级 / 码率，如 `FLAC · 较高 · 130kbps`）；汽水音乐会从 `video_meta.size`、`video_meta.quality`、`video_meta.vtype`、`video_meta.bitrate` 自动取值，QQ / 酷我 / 网易云的 `size`、`level` 也会转换为可读文本
- 新增 `message.shorten_music_link` 配置（默认开启）：音频/歌词直链超过 96 字符时以 `…` 截断，避免超长链接刷屏；完整地址仍用于语音发送与下载

### Fixed

- 修复音乐卡片显示内部平台代号的问题：`平台：qishui` → `平台：汽水音乐`，同时兼容 `qq` / `kuwo` / `netease`
- 修复上游返回占位符时原样展示的问题：`未知艺术家` / `未知歌手` / `unknown` / `-` 等一律视为无内容，不再出现在卡片里
- 修复音乐字段映射过窄导致 `曲名：—` 的问题：标题 / 艺人 / 封面 / 音频 / 专辑 / 歌词改为多路径兜底（如标题按 `albumname` → `title` → `name` → `songname` 依次尝试）
- 修复接口未返回音频直链时仍发送一张空卡片（只显示 `音频：—`）的问题：现在改为友好提示，并记录一条不含凭据的诊断日志
- 歌词为链接（酷我等平台返回 `lyrics_url`）时改以「歌词链接」展示，不再当作歌词正文预览
- 标题或艺人为空时输出一条诊断日志（平台 + 缺失字段 + 响应字段名），便于定位上游字段变动
- 语音发送的 `voice_max_size_mb` / `voice_max_duration` 改走容错解析，配置留空（`None`）时不再抛 `TypeError`

## [v1.6.5] - 2026-09-21

### Added

- 消息整合卡片按统一响应契约（video-parser-json-contract）补齐字段，固定顺序输出：标题、类型、作者、时长、大小、画质、图集数、实况数、实况封面数、标签、简介、原声、原声链接、视频直链、发布时间、原始链接
- 视频展示 `size`（按 1024 进制换算为 `37.43MB` 这类标签，≤2 位小数、无尾随 0）、`duration`（格式化为 `00:15` / `1:01:01`）、`quality`、`extra.tags` 标签
- 图集保留「图集：共 N 张」；实况额外展示「实况：共 N 个」与「实况封面：共 N 张」
- 展示发布时间：`create_time` 毫秒时间戳自动除以 1000 归一化，`publish_time` 按 Asia/Shanghai 推导（接口已格式化的值优先沿用），非法/缺失一律留空，不用当前时间冒充
- 新增字段路径配置：`path_duration`、`path_size`、`path_size_label`、`path_quality`、`path_create_time`、`path_publish_time`、`path_tags`、`path_live_photo_image`，以及 `message.show_extended_metadata` 开关

### Fixed

- 修复批量输出阈值配置留空（`None`）或填写非数字时 `int()` 抛 `TypeError`、导致整个解析流程失败的问题；配置读取统一走容错解析
- 修复批量输出把整段原始 JSON 当作普通文本刷屏的问题：现在固定发送「可读摘要卡片 + 完整接口响应」的合并转发打包消息，微信平台降级为逐条普通消息
- 修复解析失败时直接暴露原始响应码/内部异常文本的问题：接口与网络故障改为友好中文提示（不再出现 `502, message=...`），业务失败透传接口 `msg`，接口成功但无可用媒体时优先透传接口说明

### Security

- 批量输出会把接口完整响应发送到聊天，发送前递归遮蔽键名命中 `token`/`api_key`/`cookie`/`password` 等凭据词的字段；`monkey`/`author` 这类普通单词不会被误伤
- 诊断辅助代码不再因异常对象自身 `__str__` 失败而抛出二次异常、覆盖原始错误

## [v1.6.4] - 2026-08-18

### Fixed

- 修复解析接口返回 5xx（如 502）时只显示通用 `upstream server error`、无法看到上游真实错误的问题：现在会尽力读取上游错误响应体，优先提取 `msg`/`message`/`error`/`detail` 等业务字段透传给用户（非 JSON 则剥离 HTML 提取文本），并对 URL 隐藏、敏感参数打码后展示；完整错误仍保留在服务端日志
- 修复 WebUI 配置面板中自定义请求头输入框一直显示 loading 的问题：`dict` 类型误加了 `editor_mode` 导致前端代码编辑器加载失败，已移除；现在显示为原生「逐条添加键值对」输入框
- 修复自定义请求头「保存后重载即丢失」的问题：根因是 AstrBot 框架 `AstrBotConfig.check_config_integrity()` 会把 schema 中默认值为空 `dict` 的配置项（如各处的 `headers`）当作「子配置」白名单递归清理——用户添加的键不在参考配置中被判定为多余键丢弃，且 `has_new=True` 触发立即写回，导致保存的请求头在插件热重载后永久丢失。插件启动时对框架应用等价官方修复补丁（AstrBotDevs/AstrBot issue #9512 / PR #9516）：参考值为空 dict 时直接保留用户全部键值对，不再递归清理；非空参考值（object 子配置）行为保持不变；补丁幂等、可安全重复加载
- 修复 AstrBot 老版本（如 v4.25.5）中自定义请求头「根本保存不了」的问题：老版本框架的 `DEFAULT_VALUE_MAP` 不含 `dict` 类型，插件配置 `_conf_schema.json` 中 4 处 `type: "dict"` 会让 `_config_schema_to_default_config()` 直接抛 `TypeError: 不受支持的配置类型 dict`，导致配置无法初始化、WebUI 保存不生效。插件启动时向 `DEFAULT_VALUE_MAP` 原地注入 `"dict": {}`（老代码处立即生效），master 及后续版本本身已支持该类型，注入幂等无害
- 多平台适配（重点微信系 gewechat/wechatpadpro）：微信协议端不支持 Nodes 合并转发，会渲染为 `com.tencent.multimsg`「聊天记录」卡片（节点昵称不生效、内容被拼接为「昵称: 内容」、易被客户端限制）。现在微信平台上：作品打包/列表自动降级为逐条普通消息发送，长 JSON 自动分条普通文本发送，不再产生聊天记录卡片
- 修复短视频/抖音主页/网易云/音乐解析失败时，将异常原文（可能包含带鉴权 key 的完整接口地址）直接发送到聊天消息导致接口 key 泄露的问题：发送给用户前统一脱敏（隐藏 URL、对 key/token/sign 等敏感 query 参数打码、截断长度），完整错误仅保留在服务端日志
- 修复短视频解析结果发送出现 `WebSocket API call timeout` 时日志误导的问题：实测中该超时多为「延迟送达」——平台（如 NapCat）仍在后台下载/上传大视频，约数分钟后才真正发出打包卡片，并非消息丢失
- 修复发送失败后去重标记（600 秒）阻止用户手动重发相同链接的问题：打包消息未确认送达时自动释放去重标记

### Changed

- 接口业务失败（如解析接口返回 429 满载）时只向用户发送友好提示（含接口 message），不把原始 JSON 发送到聊天；完整响应仅记录日志
- 新增自定义请求头支持：`http.headers` 全局请求头（附加到所有解析接口请求），`short_video.headers` / `netease.headers` / `link_only_music.headers` 各接口节请求头（同名项覆盖全局），均以「逐条键值对」形式在 WebUI 配置，支持 Authorization/Referer/Cookie 等；代码层同时兼容 JSON 文本形态（旧配置自动迁移）
- 新增 `send_reliability` 配置节：`retry_max`（连接类失败重试次数）、`retry_backoff_ms`（重试退避）、`timeout_fallback`（超时兜底策略，默认 none）、`timeout_grace_sec`（超时后缓冲秒数）、`release_claim_on_failure`（失败后释放去重标记）
- 超时（状态不确定）处理策略：不重发相同打包消息（避免 v1.6.2 修复的重复打包消息问题回归）；默认不追加 JSON 兜底（`timeout_fallback=none`），因为平台会延迟送达打包消息，追加 JSON 会与其构成重复；如希望超时后立即拿到结果（含视频直链），可将 `timeout_fallback` 设为 `json`（接受与迟到打包消息重复的代价）
- 发送逻辑按异常类型分类：超时（状态不确定）与平台明确拒绝（ActionFailed 等）不重试；连接类错误（适配器断连等，确定未送达）按配置自动重试
- 完善发送日志：区分发送成功、超时（延迟送达提示）、连接类失败重试、平台拒绝、JSON 兜底成功/失败等状态，便于排查

## [v1.6.3] - 2026-07-18

### Fixed

- 修复大批量内容超过阈值后，将 JSON 临时文件路径 `/tmp/bktools_json_*.json` 交给独立 OneBot/NapCat 容器读取而触发 `ENOENT`、最终没有发送结果的问题
- 长 JSON 不再依赖 AstrBot 本地临时文件，避免容器、远程适配器和主机之间路径不共享

### Changed

- 短 JSON 继续作为一条普通文本发送
- 长 JSON 改为一条合并转发中的连续文本分片，内容仍为完整接口 JSON，不会逐个发送作品或图片
- 新增 `runtime_limits.json_output_max_bytes` 和 `runtime_limits.json_forward_max_nodes`
- 旧 `json_file_max_bytes` 配置继续作为兼容回退值

## [v1.6.2] - 2026-07-12

### Fixed

- 修复平台实际已接收合并消息、但适配器随后抛出异常时，插件按照默认重试次数连续发送三份相同打包消息的问题
- 合并转发改为至多一次发送：调用 `event.send()` 后出现异常时视为发送状态不确定，不重试且不追加 JSON
- JSON 回退发送同样采用至多一次策略，避免发送成功后适配器报错又补发失败提示
- 只有在调用发送接口前能够确认的消息构建失败，才回退发送一条完整 JSON

### Changed

- `message.pack_retry_count` 与 `message.pack_retry_delay_ms` 为兼容旧配置继续保留，但从本版本起不再执行不确定状态下的盲目重试

## [v1.6.1] - 2026-07-12

### Fixed

- 修复普通 `v.douyin.com/短码` 被误判为抖音用户主页，导致短视频解析提示“未获取到作品数据”的问题
- 抖音不透明短链现在先展开重定向，再根据最终 `/video/` 或 `/user/` 地址选择解析流程
- 主页作品列表兼容 `data`、`data.items`、`data.works`、`data.aweme_list`、`data.videos` 等常见接口结构

### Added

- 新增高级配置 `short_video.profile_items_path`，自定义主页接口时可明确指定作品列表路径；留空时自动识别

## [v1.6.0] - 2026-07-11

### Added

- 新增 `/bk版本`、`/bk检查更新` 和 `/bk更新插件` 命令
- 优先通过 GitHub Releases 检查更新；没有 Release 时读取仓库默认分支的 `metadata.yaml`
- 新增安全更新安装器：版本和插件名校验、必要文件校验、Zip Slip 防护、下载大小限制、旧文件备份与失败回滚
- 新增 `updates.self_update_enabled` 与 `updates.max_download_mb` 配置

### Security

- 更新源固定为 `jiuhunwl/astrbot_plugin_bktools`，更新命令沿用插件管理员权限控制
- 单群高级配置不能开启全局已关闭的自更新功能
- GitHub 下载和重定向继续应用公网 URL、DNS 和重定向目标安全校验

### Fixed

- 4xx 响应不再累计接口熔断失败次数，只对网络错误、超时和 5xx 计入熔断

## [v1.5.1] - 2026-07-11

### Fixed

- 修复 AstrBot v4.25.5 配置对象与 `copy.deepcopy()` 不兼容导致事件处理入口报 `'NoneType' object is not callable` 的问题
- 配置初始化、群策略解析和高级覆盖合并改为递归生成普通 Python 容器，避免触发框架对象的 `__setstate__`/动态属性协议
- 新增 AstrBotConfig 风格 `dict` 子类回归测试

## [v1.5.0] - 2026-07-11

### Added

- 新增独立运行时模块，统一管理任务状态、发送幂等键、临时文件、接口健康和熔断状态
- 解析接口支持网络错误、超时和 5xx 有限重试，并按接口提供失败计数、熔断和自动恢复
- 超长 JSON 结果改为单个 `bktools-result.json` 文件回退，禁止拆成逐作品消息
- 新增接口响应、JSON 文件和运行时缓存容量上限

### Changed

- 解析接口与安全短链展开复用统一 `aiohttp.ClientSession`，插件卸载时主动关闭
- `/bk状态` 增加任务状态、HTTP 会话和熔断数量，`/bk诊断` 增加接口健康与脱敏错误
- 单群高级配置不能覆盖全局 `runtime_limits` 资源安全限制
- 打包文件新增 `bktools_runtime.py`，版本统一更新为 v1.5.0

### Fixed

- 同一会话同一解析结果增加发送幂等保护，降低命令与自动触发并发造成的重复输出
- 停止、失败和卸载流程统一回收任务登记的临时 JSON 文件

## [v1.4.0] - 2026-07-10

### Security

- **修复任意 URL 请求/SSRF 风险**：自动触发不再请求非支持平台 URL；媒体下载、文件大小检测和短链接重定向均校验协议、凭据、端口、DNS 结果及每次重定向目标
- **严格域名匹配**：使用主机名边界匹配，拒绝 `douyin.com.evil.example` 等伪装域名
- **保护安全配置**：单群 `override_json` 不能覆盖 `group_control` 和 `security`，避免群级配置降低全局安全策略
- **新增管理命令权限**：停止解析、清理缓存、状态和诊断命令默认仅允许群主、群管理员或全局授权用户执行

### Added

- **真正取消解析任务**：按群/私聊登记活动任务，停止命令使用任务取消中断 HTTP、下载和等待中的解析
- **单会话并发限制**：可配置每个群或私聊最多同时执行的解析任务数
- **运行时缓存回收**：定期清理去重、点歌和完成后的解析锁缓存，卸载插件时释放任务、缓存和临时文件
- **新增 `/bk状态`**：查看当前会话有效配置、启用功能、活动任务和缓存数量
- **新增 `/bk诊断`**：检查接口地址、ffmpeg、pydub、Alist 配置和 URL 安全防护
- **新增自动化回归测试**：覆盖 SSRF、伪装域名、权限控制、群白名单、任务取消和缓存回收

### Fixed

- **清理范围不完整**：缓存清理现同时处理音频、视频和语音转换临时文件
- **解析锁残留**：任务结束后直接移除锁键，不再长期保留 `False` 状态条目

## [v1.3.0] - 2026-07-10

### Added

- **新增群聊启用范围控制**：默认对所有群启用，也可切换为“仅单群配置列表中的群启用”；未设置时保持原有全开启行为
- **新增单群功能开关**：可分别控制短视频作品、抖音主页、网易云搜歌和音乐链接解析，关闭后自动触发与手动命令同时停用
- **新增单群行为覆盖**：支持独立覆盖自动解析、合并转发、解析提示、音乐语音、大视频直链和批量 JSON 输出
- **新增高级群配置 JSON**：可为某群覆盖任意全局配置，例如图片展示数、视频阈值、重试参数或接口地址
- **新增平台限定匹配**：相同群聊 ID 可按 `aiocqhttp`、`telegram`、`discord` 等平台分别配置

### Changed

- **任务状态按群隔离**：停止解析仅中断当前群任务，不再影响其他群或私聊会话
- **去重与解析锁按群隔离**：同一链接可在不同群正常解析，同时继续阻止单群内重复触发
- **群配置使用任务级上下文**：并发群聊各自使用独立有效配置，避免临时覆盖全局配置产生串群

## [v1.2.9] - 2026-07-10

### Changed

- **重新设计插件设置页**：常用配置前置，设置分组增加图标、清晰标题和用途说明，减少字段堆叠感
- **高级配置按需显示**：短视频、网易云、其他音乐平台和 HTTP 字段映射默认收起，通过“显示高级设置”开关展开
- **关联配置动态显示**：重试参数、语音限制、Alist 凭据、视频阈值、批量 JSON 阈值和调试长度仅在对应功能启用时显示
- **优化输入控件**：数值范围改用滑块与数字输入组合，请求方式增加可读下拉标签，JSON 参数启用代码编辑器
- **统一配置文案**：补齐字段名称、提示、建议范围和风险说明，移除未使用且会产生空白分组的缓存配置项

### Fixed

- **修复“附带原始分享链接”设置未生效**：开启后会在短视频文字信息末尾真实附加原始链接
- **修复关闭 Video 组件后的发送异常**：`pack_send_video=false` 时正确使用视频直链，不再因未初始化变量中断发送，也不会在元信息与资源节点中重复展示同一链接

## [v1.2.8] - 2026-07-10

### Fixed

- **修复停止解析偶发失效**：使用解析任务取消代次替代会被新任务重置的全局布尔标志，停止指令可稳定截断所有已启动的短视频与主页解析输出
- **修复合并转发与单条消息同时发送**：合并转发失败后不再逐作品降级发送，避免平台已接收打包消息但客户端抛错时产生混合输出
- **修复主页作品打包节点嵌套**：已构造的 `Node` 不再被重复包装，提升群聊合并转发兼容性

### Added

- **新增合并转发重试**：支持配置 `pack_retry_count` 与 `pack_retry_delay_ms`；重试全部失败后仅发送接口返回的完整 JSON
- **恢复插件打包脚本**：可使用 `python package_plugin.py` 生成 AstrBot WebUI 可直接上传的 zip

## [v1.2.7] - 2026-06-09

### Fixed

- **增强停止解析指令**：停止解析时自动清理缓存文件，并在发送过程中响应停止指令

## [v1.2.6] - 2026-06-08

### Fixed

- **增强解析锁机制**：为所有解析任务添加实例级解析锁，防止同一链接被多个事件处理器重复解析

## [v1.2.5] - 2026-06-08

### Fixed

- **修复重复发送问题**：解决命令处理器和自动触发同时执行导致重复发送消息的问题
- **修复变量引用错误**：修复视频链接变量引用不一致的问题

## [v1.2.4] - 2026-06-08

### Added

- **新增停止解析指令**：`bk停止解析` - 可强制结束当前解析任务并截断输出
- **新增批量内容输出控制**：图集/实况数量超过阈值时可直接输出JSON响应
  - `direct_json_enabled`：启用直接输出JSON功能
  - `image_count_threshold`：图集数量阈值（默认20）
  - `live_photo_count_threshold`：实况数量阈值（默认10）

## [v1.2.3] - 2026-05-16

### Added

- **视频文件大小阈值控制**：增加文件大小阈值判断机制，当视频文件超过设定值时自动发送资源链接而非直接传输文件
  - 新增 `video_threshold` 配置组，包含以下参数：
    - `force_link_enabled`：全局强制链接发送总开关（优先级最高，启用时始终发送链接）
    - `threshold_enabled`：阈值触发链接发送功能开关（仅在全局开关关闭时生效）
    - `threshold_mb`：文件大小阈值（MB），默认 100MB
  - 通过 HEAD 请求检测远程视频文件大小，避免不必要的下载开销
  - 完善的错误处理：文件大小检测失败时自动回退到正常发送流程

## [v1.2.2] - 2026-05-16

### Added

- **新增豆包（doubao.com）域名识别**：短视频自动解析支持识别豆包对话视频和图片链接
  - 支持 `/video-sharing` 路径的视频链接
  - 支持 `/thread/` 路径的对话图片链接
- **新增微信视频号（weixin.qq.com）域名识别**：短视频自动解析支持识别微信视频号链接
  - 支持 `/sph/` 路径的视频号链接

### Fixed

- **修复短视频打包功能间歇性失效问题**：简化 `_chain_to_forward_nodes` 函数，移除可能导致打包不一致的特殊分组逻辑

## [v1.2.1] - 2026-04-24

### Added

- **新增即梦（jimengai.com/klingai.com/jianying.com）域名识别**：短视频自动解析支持识别即梦视频链接
- **新增千问（qianwen.com）域名识别**：支持识别千问生图分享链接

## [v1.2.0] - 2026-04-24

### Added

- **新增 Alist 上传功能**：视频先下载到服务器，再上传到 Alist，返回直链
- **新增 `upload_only` 配置**：可选择仅上传直链，或同时发送视频文件和直链
- **新增 Alist 配置分组**：地址、账号、密码、上传路径、分片大小等均可配置
- **新增 `_download_video` 函数**：支持大视频下载，带大小限制
- **新增链接去重功能**：短时间内相同链接只会解析一次

### Changed

- **修复 Alist API 调用**：改用 `PUT /api/fs/put` 接口上传文件
- 更新版本号至 v1.1.8

## [v1.1.5] - 2026-04-18

### Added

- **自动解析功能增强**：支持短链接重定向解析，根据真实URL类型分配解析接口
- **新增 `_resolve_short_url` 函数**：自动解析短链接获取真实URL

### Fixed

- 修复 `user_id` 判断逻辑错误导致的自动解析不执行问题
- 修复合并转发消息发送失败时崩溃的问题，添加降级处理

### Changed

- 更新版本号至 v1.1.5

## [v1.1.4] - 2026-04-18

### Fixed

- 修复 `v.douyin.com` 短链接被误判为短视频的问题
- 修复机器人自身消息中的链接被重复解析的问题
- 移除解析结果中多余的"原始链接"显示

### Changed

- 更新版本号至 v1.1.4

## [v1.1.3] - 2026-04-18

### Changed

- 简化抖音主页解析配置，复用聚合接口
- 移除作品列表中的重复分享链接显示
- 修复 `_chain_to_forward_nodes` 参数缺失问题
- 更新版本号至 v1.1.3

## [v1.1.2] - 2026-04-18

### Added

- **语音消息发送功能**：支持将解析的音乐自动转换为语音消息发送（需要安装 `pydub` 和 `ffmpeg` 依赖）
- **配置选项**：`send_voice_message` 和 `voice_max_duration` 配置项
- **抖音主页解析功能**：新增 `/bk主页` 命令，支持解析抖音用户主页作品列表
- **自动触发**：新增 `auto_douyin_profile` 配置项，可自动识别抖音主页链接

### Fixed

- 修复汽水音乐（`qishui`）分享链接解析异常问题，提升链接识别与解析稳定性
- 修复汽水音乐链接被误识别为抖音短视频的问题
- 修复 `SyntaxError: 'return' outside function` 缩进错误
- 修复 `register_star() got an unexpected keyword argument 'icon'` 兼容性问题

### Changed

- 优化汽水音乐链接识别优先级，`music.douyin.com` 和 `qishui.douyin.com` 域名优先识别为音乐
- 更新版本号至 v1.1.2

## [v1.1.1] - 2026-04-17

### Added

- **语音消息发送功能**：支持将解析的音乐自动转换为语音消息发送（需要安装 `pydub` 和 `ffmpeg` 依赖）
- **配置选项**：`send_voice_message` 和 `voice_max_duration` 配置项

### Fixed

- 修复汽水音乐（`qishui`）分享链接解析异常问题，提升链接识别与解析稳定性
- 修复汽水音乐链接被误识别为抖音短视频的问题
- 修复 `SyntaxError: 'return' outside function` 缩进错误
- 修复 `register_star() got an unexpected keyword argument 'icon'` 兼容性问题

### Changed

- 优化汽水音乐链接识别优先级，`music.douyin.com` 和 `qishui.douyin.com` 域名优先识别为音乐
- 更新版本号至 v1.1.1

## [v1.1.0] - 2026-04-16

### Added

- 新增插件图标（BugPk API 官方图标）
- 版本号同步更新
- 文档优化

## [v1.0.0] - 2026-04-15

### Added

- 初始版本发布
- 支持短视频解析（抖音、快手、小红书等）
- 支持网易云搜歌
- 支持音乐链接解析（QQ音乐、汽水音乐、酷我）

