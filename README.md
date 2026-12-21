# 迅羽 (XunYu) —— 夸克风下载 + 资源库工作台

一个 Windows 本地桌面软件：把 **FDM 式的多线程下载** 和 **夸克网盘式的资源卡片库** 合在一起。
零账号、零云端，数据全部存在本机 `data/` 目录。

![下载页](docs/screenshot_download.png)
![资源库](docs/screenshot_library.png)
![链接解析](docs/screenshot_parse.png)
![设置](docs/screenshot_settings.png)

## 功能特性

| 模块 | 能力 |
|---|---|
| 下载引擎 | 多线程分片 HTTP/HTTPS 下载、断点续传、暂停/继续/取消、限速、并发数控制 |
| HLS / M3U8 | 粘贴 .m3u8 链接自动选最高码率、分片并发下载合并为 .ts（v1.3 学 Gopeed 2.0）；加密流明确报错、直播按快照下载，见已知限制 |
| FTP / FTPS | ftp:// 链接下载、匿名/URL 内账号、REST 断点续传（v1.3 学 Gopeed 2.0）；ftps:// 加密传输；单文件，不支持整目录 |
| BT / 磁力 | 内置 libtorrent，支持 `magnet:` 磁力与 `.torrent`（未安装时优雅提示，不影响 HTTP 下载） |
| 任务管理 | 队列调度、优先级顺序、状态筛选（全部/下载中/已完成/已暂停）、速度实时刷新 |
| 资源库 | 卡片网格、8 大分类自动归类、搜索、标签/备注、拖拽导入、双击打开 |
| 链接解析 | 直链 / .m3u8 / ftp:// / 磁力 / 夸克分享链接 → 文件列表 → 勾选批量下载；多网盘链接可识别 |
| 剪贴板监听 | 复制磁力自动建任务；复制网盘分享链接（夸克/百度/阿里/迅雷/123）自动跳到解析页 |
| 设置 | 下载目录、线程数、最大并发、全局限速、自动入库、多网盘 Cookie（5 家） |

## 快速开始（双击即可）

1. **双击 `run.bat`** 启动软件（使用自带虚拟环境 `.venv`，无需安装任何东西）。
2. 如果换了一台机器或 `.venv` 被删除：先双击 **`安装依赖.bat`**，再双击 `run.bat`。
3. 启动失败要看报错：双击 `run_console.bat`，窗口里会显示具体错误。

## 页面结构

```
左侧导航
├─ 下载       任务卡片列表 + 新建下载栏 + 状态筛选 + 全部暂停/继续
├─ 资源库     卡片网格（分类 chips / 搜索 / 导入文件、文件夹 / 拖拽 / 右键菜单）
├─ 链接解析   粘贴链接（自动匹配对应网盘 Cookie）→ 解析文件列表 → 下载选中
└─ 设置       下载目录 / 线程数 / 并发 / 限速 / 自动入库 / 剪贴板监听 / 多网盘 Cookie（夸克/百度/阿里云盘/迅雷云盘/123云盘）
```

## 数据内容（SQLite：`data/xunyu.db`）

```
tasks(id, url, name, save_dir, file_path, total_size, downloaded,
      status, kind, error, speed, added_at, completed_at)
resources(id, path, name, ext, category, size, tags, note, created_at)
settings(key, value)
```

任务状态机：`queued → downloading → completed / paused / failed / canceled`

## 架构与目录

```
xunyu/
├─ main.py                     启动入口（QApplication + 依赖组装）
├─ run.bat / run_console.bat / 安装依赖.bat
├─ requirements.txt
├─ app/
│  ├─ config.py                路径、默认设置、分类映射
│  ├─ utils.py                 文件大小/速度格式化、文件名解析
│  ├─ core/
│  │  ├─ db.py                 SQLite 数据层（线程安全 + 轻量迁移）
│  │  ├─ downloader.py         多线程分片下载引擎（核心）
│  │  ├─ hls.py                HLS/M3U8 下载引擎（v1.3）
│  │  ├─ ftp_downloader.py     FTP/FTPS 下载引擎（v1.3，标准库 ftplib）
│  │  ├─ bt_engine.py          libtorrent BT/磁力引擎
│  │  ├─ manager.py            任务调度 / 并发 / 信号总线
│  │  ├─ library.py            资源库导入 / 分类 / 检索
│  │  ├─ providers.py          网盘服务商注册表（名称 / Cookie 设置键 / 提示）
│  │  └─ link_parser.py        链接识别与夸克分享解析
│  └─ ui/
│     ├─ theme.py              夸克风 QSS 主题
│     ├─ main_window.py        侧边导航 + 页面栈 + 剪贴板监听
│     ├─ pages/                下载页 / 资源库页 / 解析页 / 设置页
│     └─ widgets/              TaskCard / ResourceCard / FlowLayout
├─ data/                       运行数据：xunyu.db、下载文件
└─ dev_*.py                    开发测试脚本（见下）
```

### 下载引擎原理

1. 探测请求（`Range: bytes=0-0`）判断总大小与是否支持 Range。
2. 支持 Range：切成 N 片，每片独立线程写 `文件.xypart{i}`，元数据存 `文件.xymeta`。
3. 暂停时线程退出但**分片与元数据保留**，恢复时按每个分片的已有字节数续传，最后按序合并。
4. 不支持 Range：单线程流式下载到 `.xypart`。
5. 速度限制用令牌桶；进度通过信号总线（0.6s 节流）刷到界面与数据库。

### 扩展新网盘解析器

在 `app/core/link_parser.py` 里仿照 `parse_quark()` 增加 `parse_xxx()`，
在 `parse_link()` 的 `kind` 分支中接入，页面无需改动。

### 网盘 Cookie 管理

| 网盘 | 链接特征 | 设置键 | 当前状态 |
|---|---|---|---|
| 夸克网盘 | `pan.quark.cn/s/...` | `quark_cookie` | 第一层目录免 Cookie 可列；换直链需 Cookie |
| 百度网盘 | `pan.baidu.com/s/...` | `baidu_cookie` | 已识别链接、保存 Cookie，解析器待接入 |
| 阿里云盘 | `aliyundrive.com` / `alipan.com` | `aliyun_cookie` | 同上 |
| 迅雷云盘 | `pan.xunlei.com/s/...` | `xunlei_cookie` | 同上 |
| 123云盘 | `123pan.com/s/...` | `p123_cookie` | 同上 |

- 设置页一次维护 5 家 Cookie，保存到本机 SQLite（不上传）。
- 解析页粘贴链接后按链接类型自动切换对应网盘的 Cookie 输入框并回填已保存值；切换前自动把上一条存回。
- 新增网盘：在 `app/core/providers.py` 的 `CLOUD_PROVIDERS` 加一条，并在 `link_parser.py` 加识别正则与解析器。

## 开发与测试

```bash
# 界面离屏渲染截图（不弹窗）
.venv\Scripts\python.exe dev_smoke.py
# 下载引擎单测：完整下载 / 暂停续传 / 取消（校验 MD5）
.venv\Scripts\python.exe dev_download_test.py
# 集成测试：调度器 + SQLite + 自动入库 + 暂停恢复
.venv\Scripts\python.exe dev_integration_test.py
# 功能自检：默认设置 / 四页面 / 下载闭环 / 资源库 / 多网盘 Cookie / 真实夸克链接第一层解析
.venv\Scripts\python.exe dev_functional_check.py
```

## 个性化定制点

| 想改什么 | 改哪里 |
|---|---|
| 软件名 / 副标题 | `app/__init__.py` 的 `APP_NAME`、`app/ui/main_window.py` 的 Logo 文案 |
| 主题色 / 圆角 / 字体 | `app/ui/theme.py` 顶部的颜色常量与 QSS |
| 默认下载目录、默认线程数、默认并发 | `app/config.py` 的 `DEFAULT_SETTINGS` |
| 分类规则（按扩展名） | `app/config.py` 的 `CATEGORY_MAP` |
| 资源卡片尺寸 | `app/ui/widgets/resource_card.py` 的 `setFixedSize(236, 158)` |
| 任务卡片高度 | `app/ui/widgets/task_card.py` 的 `setFixedHeight(106)` |
| 网盘列表 / Cookie 条目 | `app/core/providers.py` 的 `CLOUD_PROVIDERS` |
| 夸克接口字段 | `app/core/link_parser.py`（官方接口变动时改这里） |

## 已知限制（如实说明）

- **夸克解析**依赖夸克网页公开接口，接口随时可能变动；实测第一层目录**无需 Cookie** 即可列出（文件/文件夹与条目数）；换取下载直链需要登录 Cookie（解析页可填，后续再做完整支持）。当前只列第一层目录，不递归子文件夹。
- **BT/磁力**依赖 `libtorrent`（已随 requirements 安装在 `.venv` 里）；磁力下载速度取决于做种情况，当前不获取种子内的具体文件名列表。
- 百度网盘 / 阿里云盘 / 迅雷云盘 / 123云盘已支持链接识别与 Cookie 保存（设置页 / 解析页自动匹配），分享解析器尚未内置（预留扩展点）。
- **HLS/M3U8**（v1.3）：只认路径以 `.m3u8` 结尾的链接；自动选最高码率一路合并为 `.ts`（fMP4 初始化段则合并为 `.mp4`）。**加密流**（`EXT-X-KEY` 的 METHOD 不是 NONE，如 AES-128/SAMPLE-AES）明确报错，迅羽不尝试解密；**直播流**（无 `EXT-X-ENDLIST`）按快照处理，只下载抓取播放列表时已有的分片，不持续追直播；不单独抓取独立音轨/字幕轨（`EXT-X-MEDIA`）。总大小为码率估算或未知，完成时以落盘大小为准。
- **FTP**（v1.3）：`ftp://` 是明文协议，账号密码与内容都不加密，能用 `ftps://` 就优先用它；URL 里的密码会随任务保存在本机数据库（日志/报错不回显密码）。只下载单个文件，链接指向目录会明确报错，不做整目录递归；部分服务器不支持 SIZE/REST 时总大小未知、续传自动改为从头下载。
- 单机单用户软件，无账号系统与云同步。

## v1.1 优化（2026-12-21 检查后修复）
- 修复服务器忽略 Range 时分片写入整文件导致合并损坏（严重）
- 合并分片先写临时文件并校验大小，校验通过才替换
- 单线程下载支持断点续传；关闭软件改为暂停任务（不再删任务记录）
- BT 限速改为下载限速；完成时记录真实文件路径
- 数据库字段白名单、搜索通配符转义、资源库清理失效登记
- 打包：`python build.py` 或 GitHub Actions 三平台自动打包
- 永远无广告、无捆绑、无弹窗

## v1.2 加强（2026-12-21，学习主流下载工具）
- 学 FDM/XDM：计划任务下载时段、流量模式（慢速时段限速）、全部完成自动关机/休眠（设置页配置）
- 学 FDM/IDM：本地接口接收浏览器任务 `POST http://127.0.0.1:18080/api/add`（只监听本机，可设 token）；按类型自动分文件夹；任务优先级
- 学 Gopeed：ed2k 链接识别（暂不能下载电驴，如实提示）
- 五家网盘统一提取 share_id 与提取码；下载失败自动重试、SHA-256 校验；资源库批量操作
- 打包瘦身：PySide6-Essentials + 排除无用 Qt 模块

## v1.3.0 加强（2026-12-22，学习 Gopeed 2.0）
- 学 Gopeed 2.0（2026-11 新增 FTP、HLS/M3U8 下载）：迅羽补齐这两类协议，粘贴 `.m3u8` 或 `ftp://` 链接即可建任务下载
- HLS：master 选最高码率、相对 URL 分片、并发+重试+按序合并 `.ts`、暂停续传；加密流报错、直播快照（见已知限制）
- FTP：匿名/URL 内账号、REST 断点续传、断线重连、ftps:// 加密；整目录不支持（见已知限制）
- 测试扩至 19 个；永远无广告、无捆绑、无弹窗

## 后续路线图（学 Motrix/qBittorrent/Gopeed/IDM）
- 种子内文件选择性下载 + Tracker 自动更新
- 深色模式、托盘运行、完成通知
- JS 扩展机制给特定网站加解析；远程/Web 管理界面
- 百度/阿里/迅雷/123 解析器（合法途径，需用户自己的 Cookie）
- 视频嗅探、未下载完音视频预览、ed2k 下载引擎
