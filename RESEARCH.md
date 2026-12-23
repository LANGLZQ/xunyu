# 同类调研（v1.6.0，2026-12-22）

原则：只抽契合迅羽（本地单机、无广告/无捆绑/无弹窗）的优点真落地；
需要云端账号、浏览器扩展商店、绕风控或大体积依赖的，只记路线图不硬塞。
以下为本轮实际查阅的来源与逐家抽取点。

| 同类 | 来源 | 抽到的优点 | 本轮落地 |
|---|---|---|---|
| IDM | https://m.internetdownloadmanager.com/features2.html | 动态分片、断点恢复、内置调度器/多队列、分类、批量添加、站点抓取 | 已有分片/调度/分类；本轮补**批量添加**与**重复任务检测**（同链接未完成时不重复建） |
| FDM | https://www.freedownloadmanager.org/features.htm | 流量控制、媒体预览、调度、分类、远程控制、无广告 | 已有预览/流量模式；本轮补**完成/失败系统通知**（远程控制需暴露服务，暂不做） |
| Motrix | https://github.com/agalwood/Motrix | 种子内文件选择、Tracker 自动更新、多档限速、传输统计仪表盘、完成通知、托盘、插件 | 本轮补**托盘+通知、速度曲线/峰值统计**；文件选择/Tracker/插件记路线图 |
| Gopeed | https://github.com/GopeedLab/gopeed | 多协议、批量操作、搜索/状态筛选/分类、通知、自动解压、JS 扩展、REST/CLI/webhook | 已有多协议/筛选；本轮补**排序、批量添加、通知**；自动解压/扩展记路线图（解压已有小狗压缩工具，不重复造） |
| qBittorrent | https://www.cloudwards.net/qbittorrent-review/ | 队列优先、种子内容选择、分类/标签筛选、速度图、RSS、顺序下载、单任务限速 | 本轮补**队列上移/下移/置顶、单任务限速、速度曲线、ETA**；RSS/顺序下载记路线图 |
| XDM | https://github.com/subhra74/xdm | 批量下载、调度队列、分类规则；9.0.13 新增单任务限速、队列调序（下载下一个/上移/下移/移到末尾）、完成动作 | 本轮重点学：**队列调序 + 单任务限速（进行中可调）+ 批量添加** |
| aria2 | https://github.com/aria2/aria2 | 多源/Metalink、校验和（md5/sha1/sha256…）、选择性下载、JSON-RPC、输入文件批量 | 本轮补**校验和真正接通**（此前引擎支持 expected_sha256 但管理器从未传入）、**任务清单导出/导入**（类输入文件）；Metalink/多源记路线图 |
| AB Download Manager | https://techno360.in/ab-download-manager-review/ | 队列/调度、批量粘贴勾选、通配符模式展开、校验和（MD5/SHA-1/SHA-256/SHA-512）、分类、ETA/分片详情 | 本轮补**通配符展开**（如 `file[001-010].zip`）、**多算法校验**、**ETA/百分比** |
| 迅雷 | https://g.pconline.com.cn/x/173/1737245.html | 离线下载（云端代下）、边下边播、多协议任务统一管理 | 边下边播已有预览；离线需云端账号/会员，与本地零账号定位冲突，**不做**（诚实说明） |

## 本轮没做及理由
- 种子内文件选择 / Tracker 自动更新 / RSS / 顺序下载：需要 BT 引擎层改造与真实种子验证，本轮不假装；保留在路线图。
- 浏览器扩展 / 视频嗅探 / JS 扩展 / 远程 Web 管理：涉及扩展商店分发或对外暴露服务与鉴权，单机版先用已有本地接口（127.0.0.1）替代。
- 自动解压：用户已有小狗压缩工具，迅羽内重复实现只会臃肿；完成通知后用户自行解压。
- 云离线下载：需账号与服务器，与「零账号、数据存本机」定位冲突。

# 同类调研追加（v1.7.0，2026-12-22，媒体格式/字幕/播放列表/模板）

原则不变：只学优点、代码自写守许可证（不抄代码/提取器），无广告/会员；
只下载用户有权内容，不绕 DRM/付费墙/登录限制。

| 同类 | 来源 | 抽到的优点 | 本轮落地 / 没做 |
|---|---|---|---|
| yt-dlp（重点） | https://devhints.io/yt-dlp ；https://man.archlinux.org/man/yt-dlp.1.txt | `-F` 先列格式（编号/分辨率/编码/大小）再 `-f` 选；`--list-subs/--write-subs/--sub-langs/--convert-subs srt`；播放列表 `--playlist-items 1-5,8` 与下载归档去重；输出模板 `%(title)s.%(ext)s`、`%(playlist_index)03d`；「只下载你有权下载的内容、尊重站点条款」 | 落地：下载页「媒体解析」列 HLS 变体流（分辨率/码率/编码/帧率）与直链信息后选定下载；字幕轨列举+勾选下载+vtt→srt；m3u 播放列表条目勾选入队+去重+上限；文件名模板（基础占位+补零+防穿越清洗）；CLI `-F/-f best\|worst\|720p\|编号/--list-subs/--write-subs/-o/-P/--playlist/--flat-playlist/--playlist-items`。没做：上千站点私有提取器、音视频分离流合并（需 ffmpeg）、嵌字幕/元数据、自动字幕——定位与依赖不符，不假装 |
| youtube-dl | https://learnlinux.appsved.com/man/youtube-dl.html | `-F/-f/-o` 与字幕/播放列表的原始范式，模板字段设计 | 同上落地基础版；其站点提取器与后处理链没做（理由同 yt-dlp） |
| gallery-dl | https://www.x-cmd.com/install/gallery-dl/ | 文件名/目录模板、下载归档（SQLite）防重复下载、批量 URL 文件 | 落地：模板 + 播放列表/任务去重（复用已有重复检测）。没做：图站提取器、浏览器 Cookie 提取、表达式过滤器（与下载定位/隐私不符） |
| Streamlink | https://streamlink.github.io/cli/tutorial.html | 先列可用流（180p…1080p60，标 best/worst）再按名选择；HLS 变体解析 | 落地：格式列表按码率排序、最高一路标注、best/worst/720p 选择器。没做：直播持续追流/推给播放器（迅羽是下载工具，直播仍快照）、插件体系 |
| Lux（原 annie） | https://raw.githubusercontent.com/iawia002/lux/master/README.md | `-i` 只看流列表（质量/容器/大小）、`-f` 选流、`-p` 播放列表+条目范围、字幕下载 | 落地：同上列举-选择-播放列表范围。没做：各站提取器、VIP 适配、ffmpeg 合并 |
| N_m3u8DL-RE | https://github.com/nilaoda/n_m3u8dl-re/blob/HEAD/README.en.md | 解析清单后选轨（视频/音频/字幕，含分辨率/码率/语言）、保存名模式变量、m3u 频道列表 | 落地：HLS 变体+字幕轨选择、模板变量、m3u 条目解析。没做：DASH/MSS、解密（明确不做）、ffmpeg 混流、直播录制 |
| you-get | https://topgit.dev/repo/soimort/you-get | `--info` 先列流再选、字幕存 SRT、播放列表 | 落地：同上。没做：站点抓取提取器、Cookie 登录抓取 |

## 本轮没做及理由（诚实短板）
- 不解析各视频站私有接口/网页提取器：直链与 HLS 播放列表之外的页面
  链接（如视频站播放页）迅羽不会提取格式，请用站点允许的方式取得
  直链/.m3u8 后再解析；不绕 DRM/付费墙/登录限制，加密 HLS 只列出
  并标注、下载明确报错。
- 独立音轨不单独下载/混流（无 ffmpeg 依赖）；字幕只做外挂下载与
  vtt→srt 基础转换，不嵌字幕、不做 ASS/弹幕/自动翻译字幕。
- 外挂字幕发现只探同名与常见语言后缀（.srt/.vtt/.zh/.en 等）的
  HEAD 请求，服务器对不存在文件也返回 200 的可能误判（已排除 HTML）。
- 播放列表只解析 m3u 条目（上限 500、去重），本地相对路径条目过滤；
  不做频道/订阅增量更新。

# 同类调研追加（v1.8.0，2026-12-23 早轮，归档/批量文件/缺失检测）

原则不变：只学优点、代码自写守许可证，无广告/会员；不真用 BT 下
外部文件、不做盗版网盘解析。

| 同类 | 来源 | 抽到的优点 | 本轮落地 / 没做 |
|---|---|---|---|
| Motrix 2.6/2.7（2026-12-14/19） | https://github.com/agalwood/Motrix/releases | 已完成文件被移走标「缺失」保留记录、放回自动恢复、权限错误不算缺失；批量编号重命名+预览 | 落地：任务卡「文件缺失」标注；CLI --numbered（dry-run 预览）。没做：yt-dlp 视频页预览/ffmpeg 混流 |
| yt-dlp（download-archive） | https://ytdlp.org/guides/yt-dlp-download-archive | 归档纯文本记已下、重跑只下新的、--break-on-existing、失败不入档 | 落地：CLI --download-archive 覆盖单条/播放列表/批量 + --break-on-existing。没做：站点提取器 |
| aria2 1.37（input file/dry-run） | https://aria2.org/doc/ | -i 批量文件、缩进选项、Tab 镜像、--dry-run | 落地：CLI --batch-file/-a（out=/dir=/sha256=、上限 500、镜像只下第一个并标注、sha256 校验不符不入档）+ --dry-run。没做：多源镜像分片、JSON-RPC、Metalink |
| Gopeed/qBittorrent/IDM/FDM/XDM/AB（复查） | 既有调研 | 批量/队列/限速/校验/托盘已在 v1.6 落地 | 无新增重复落地；种子文件选择/RSS/扩展仍路线图 |
| 迅雷（复查） | 既有调研 | 离线云代下 | 仍不做：需账号会员，与零账号定位冲突 |
