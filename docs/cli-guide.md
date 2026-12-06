# `pk` 命令行（CLI）使用说明书

> 本文档面向使用者，帮助你用最短时间掌握 `pikpak-automation`（入口命令 `pk` / `pikpak-automation`）的核心用法与高频实战案例。
> 如果你需要查看底层官方 `pikpak` CLI 参数，请参考 [官方 CLI 参考](pikpak-cli-reference.md)。

---

## 一、3 分钟快速上手

### 1. 确认环境与登录

```powershell
# 查看帮助与所有主命令
pk --help

# 首次登录（通过设备码授权，凭证由官方 CLI 保存在本地）
pk login

# 查看当前登录状态与账号信息
pk status
```

### 2. 第一组日常操作

```powershell
# 查看云盘根目录
pk file ls

# 查看指定云端路径（路径以 / 开头即可，无需手查 ID）
pk file ls "/Movies"

# 上传本地文件到云端指定目录，并实时监控进度（-w）
pk file upload ./demo.mp4 -p "/Movies" -w

# 下载云端文件到本地当前目录
pk file download "/Movies/demo.mp4"
```

---

## 二、核心概念与通用约定

1. **云端路径 vs 原生 ID**
   - **以 `/` 开头**：自动按云端路径逐级解析（如 `"/Movies/2026"`、`"/"` 表示根目录）。
   - **不以 `/` 开头**：视为 PikPak 原生文件/文件夹 ID（如 `VNabc123...`），兼容所有旧脚本。
2. **多账号隔离（`--profile`）**
   - 全局选项 `--profile <name>` 必须放在 `pk` 之后、子命令之前，用于隔离不同的 `PIKPAK_DIR` 凭证目录：
     ```powershell
     pk --profile work login
     pk --profile work file ls
     ```
3. **脚本友好的 JSON 输出**
   - 绝大多数查询和提交命令都支持 `--json` 参数，便于配合 `jq` 或 PowerShell/Python 脚本处理。
4. **随时查看子命令帮助**
   - 任意层级均支持 `--help`，例如 `pk catalog search --help`、`pk job cron add --help`。

---

## 三、命令分组速查表

| 主命令 | 职责说明 | 常用子命令 |
|---|---|---|
| `pk login` / `pk status` | 设备码登录、查看登录状态 | — |
| `pk file` | 云端文件与目录管理 | `ls` `browse` `get` `find` `tree` `du` `sync` `upload` `download` `mkdir` `mv` `cp` `rename` `rm` `trash` |
| `pk task` | 云下载（磁力/HTTP）与批量导入 | `add` `import` `ls` `get` `watch` `rm` |
| `pk catalog` | 云端文件本地 SQLite 索引库 | `sync` `search` `check-url` `dupes` `cleanup` `stats` `show` `tree` |
| `pk compress` | 本机 7-Zip 批量压缩与自动上传 | `run` `submit` |
| `pk source` | 创作者采集与订阅追踪（`yt-dlp`） | `fetch` `add` `ls` `sync` `stats` `update` `enable` `disable` `rm` |
| `pk share` | 分享链接管理与保存记录 | `create` `ls` `get` `restore` `rm` `history` |
| `pk job` | 本地异步任务队列与 Cron 调度 | `upload` `download` `catalog-sync` `ls` `get` `watch` `cancel` `cron` |
| `pk server` | 启动常驻后台服务 | `worker` `api` `serve` |
| `pk gui` | 启动原生桌面工作台（内嵌 Web UI + 托盘） | — |
| `pk profile` | 多账号凭证管理 | `ls` `rm` |

---

## 四、高频场景使用案例

### 案例 1：多账号配置与切换

```powershell
# 1. 登录第二个账号（名称自定义为 backup）
pk --profile backup login

# 2. 查看本地所有已配置的 profile
pk profile ls

# 3. 使用 backup 账号列出目录
pk --profile backup file ls "/"

# 4. 如需移除本地某个 profile 的凭证（不会删除云端文件）
pk profile rm backup
```

---

### 案例 2：文件浏览、搜索与批量整理

```powershell
# 交互式浏览云端目录（默认每页 20 条，支持编号进入目录、n/p 翻页、f 过滤、d 批量下载、out 切换保存路径）
pk file browse "/Movies" -o ./downloads
pk file ls "/Movies" -i

# 一次性拉取目录内全部分页条目（适合导出或脚本处理）
pk file ls "/Movies" -a
pk file ls "/Movies" --all --json

# 递归创建多级目录（--parents）
pk file mkdir "/归档/2026/12" --parents

# 搜索文件名包含 "trailer" 的文件，限定在 /Movies 下
pk file find "trailer" --in "/Movies" --type file

# 树状查看目录结构并统计容量
pk file tree "/Movies" --max-depth 2
pk file du "/Movies"

# 移动 / 重命名 / 删除（移入回收站）
pk file mv "/临时/demo.mp4" "/归档/2026/12"
pk file rename "/归档/2026/12/demo.mp4" "movie-final.mp4"
pk file rm "/临时/old.mp4"

# 查看并恢复回收站文件
pk file trash ls
pk file trash restore <fileID>
```

---

### 案例 3：本地目录增量同步与大文件传输

```powershell
# 增量同步本地目录到云端（按名称与大小跳过已存在文件）
pk file sync ./photos "/备份/照片"

# 同步上传 / 下载并实时看进度（适合单个小/中文件）
pk file upload ./video.mp4 -p "/Movies" -w
pk file download "/Movies/video.mp4" -o ./downloads/

# 大文件推荐使用异步任务队列（支持断点重连、重试、取消与进度查询）
pk job upload ./big-archive.7z -p "/备份"
pk job download <fileID> -o ./downloads/big-archive.7z
pk server worker --once   # 消费完当前所有 pending 任务后退出
```

---

### 案例 4：云下载与链接清单批量导入（自动建目录 + 去重）

```powershell
# 1. 添加单个磁力/HTTP 链接到指定路径（目录不存在会自动创建）
pk task add "magnet:?xt=urn:btih:..." --to "/YouTube/某UP主" -w

# 2. 跳过本地索引库中已存在相同来源链接的任务（建议先运行 pk catalog sync）
pk task add "https://example.com/video/123" --to "/YouTube/某UP主" --skip-existing

# 3. 准备清单文件 links.txt（每行格式：`链接` 或 `链接 作者`，# 开头为注释）
# 示例 links.txt:
# https://example.com/v/1 作者A
# https://example.com/v/2 作者B

# 先用 --dry-run 预览解析结果与目标目录（不实际提交）
pk task import ./links.txt --root "/收藏" --dry-run

# 确认无误后正式提交（加上 --job 可交由后台 Worker 异步执行并支持重试）
pk task import ./links.txt --root "/收藏" --job
```

---

### 案例 5：本地索引库秒查、重复清理与导出

> 本地索引库将云端元数据持久化到 SQLite（支持 FTS5 全文检索），一次同步后即可**零网络请求**秒查。

```powershell
# 1. 同步全盘元数据到本地索引（若网络中断可用 --resume 断点续传）
pk catalog sync --delay 0.3
pk catalog sync --resume

# 2. 仅同步指定子目录
pk catalog sync "/Movies"

# 3. 本地秒搜：支持按来源类型、目录、最小体积/时长/分辨率过滤
pk catalog search "1080p" --under "/Movies" --min-size 500MB --min-height 1080
pk catalog search "keyword" --source-type magnet

# 4. 检查某个 URL 是否已经保存过
pk catalog check-url "https://example.com/video/123"

# 5. 查看空间统计（含按文件夹分组）与重复文件
pk catalog stats --by-folder
pk catalog dupes --under "/Movies"

# 6. 生成清理候选报告（默认只读，不会修改云端）
pk catalog cleanup --under "/Movies" --min-height 720 --dupes --empty-folders

# 确认候选列表无误后，加上 --apply 移入云端回收站（可用 trash restore 恢复）
pk catalog cleanup --under "/Movies" --dupes --apply

# 7. 零联网导出某目录的嵌套树形 JSON（含文件 ID）
pk catalog tree "/Movies" --json
```

---

### 案例 6：本地 7-Zip 批量压缩并自动上传

> 会将源目录**第一层**的每个子文件/子文件夹分别压成独立压缩包，校验通过后自动派生 `upload` 任务。

```powershell
# 方式 A：同步执行（适合少量文件）
pk compress run D:\data\raw -o D:\data\out -t 7z -l 5 -v 500m

# 方式 B：提交为异步流水线任务（压缩 -> 7z t 校验 -> 自动上传 -> 上传成功后删源）
pk compress submit D:\data\raw `
  --output D:\data\out `
  --format 7z `
  --level 5 `
  --volume-size 500m `
  --parent "/归档/2026" `
  --delete-source

# 启动 Worker 执行上述压缩与派生的上传流水线
pk server worker
```

> 若设置了环境变量 `PIKPAK_AUTOMATION_COMPRESS_PASSWORD` 或配置了 `compress_password`，压缩时会自动加密，且密码不会明文写入任务数据库。

---

### 案例 7：创作者订阅与视频元数据追踪（`pk source`）

```powershell
# 1. 一次性抓取指定站点博主最新视频，先 --dry-run 预览
pk source fetch pornhub anastangel --limit 10 --dry-run

# 2. 抓取并提交 PikPak 云下载，同时开启二阶段详情与热度指标追踪（--track）
pk source fetch pornhub anastangel --limit 10 --track --skip-existing

# 3. 添加长期订阅并批量同步所有已启用订阅
pk source add pornhub anastangel --limit 15
pk source ls
pk source sync

# 4. 查看已追踪视频的最新播放/点赞热度与增量
pk source stats --limit 20

# 5. 遇到站点反爬或规则更新时，热更新 yt-dlp
pk source update

# 6. 按 YYYYMMDD_HHMMSS_唯一ID 整理存量目录并检测同 ID 重复（支持 --dry-run 预览）
pk source organize "/Pornhub/comatozze" --site pornhub --author comatozze --dry-run
pk source organize "/Pornhub/comatozze" --site pornhub --author comatozze

# 7. 补漏处理已完成离线下载但尚未重命名的任务
pk source reconcile
```

---

### 案例 8：本地异步任务队列与 Cron 定时任务

```powershell
# 查看 / 实时监控 / 取消本地异步任务
pk job ls
pk job ls --status running
pk job watch <jobID>
pk job cancel <jobID>

# 提交异步索引同步任务
pk job catalog-sync "/Movies"

# 添加 Cron 定时任务（5 段 Cron 表达式，使用 UTC 时间）
# 示例：每天 UTC 02:00 自动执行全盘 catalog_sync
pk job cron add daily-sync --cron "0 2 * * *" --kind catalog_sync

# 示例：每周日 UTC 03:00 自动压缩并上传指定目录
pk job cron add weekly-backup --cron "0 3 * * 0" --kind compress --path D:\data\raw --parent "/备份"

# 管理 Cron 调度
pk job cron ls
pk job cron disable weekly-backup
pk job cron enable weekly-backup
pk job cron rm weekly-backup

# 启动常驻 Worker（同时加载已启用的 Cron 调度）
pk server worker
```

---

### 案例 9：启动 Web 控制台、HTTP API 与桌面 GUI

```powershell
# 1. 一键启动本机 Web 控制台（默认 127.0.0.1:8765，内嵌 Worker 与 Cron，自动打开浏览器）
pk server serve

# 仅启动 Web 界面（不启动内嵌 Worker 且不弹窗）
pk server serve --port 8765 --no-worker --no-browser

# 2. 启动纯 HTTP API 服务（需配置 PIKPAK_AUTOMATION_API_KEY）
pk server api

# 3. 启动原生桌面工作台（需安装 gui 可选依赖：pip install -e ".[gui]"）
pk gui
```

---

### 案例 10：分享链接管理

```powershell
# 创建分享（有效期 7 天，使用随机提取码 -P；-e -1 表示永久）
pk share create "/Movies/demo.mp4" -t "电影分享" -e 7 -P

# 查看我的分享列表与保存历史
pk share ls
pk share history

# 查看他人分享详情并转存到自己的指定目录
pk share get <shareID> -p <提取码>
pk share restore <shareID> -p <提取码> --parent "/来自朋友"

# 删除分享
pk share rm <shareID>
```

---

## 五、常见问题与注意事项

1. **为什么提交了 `pk job` / `pk compress submit` 却一直处于 `pending`？**
   - `pk job` 只负责把任务写入本地 SQLite 队列，必须有运行中的 Worker 才会消费执行。请启动 `pk server worker`（或运行 `pk server serve` / `pk gui`，它们已内嵌 Worker）。
2. **`--skip-existing` 为什么没有跳过重复链接？**
   - `--skip-existing` 依赖本地索引库 `cloud_files` 进行离线比对，使用前请先运行一次 `pk catalog sync`。
3. **`pk catalog cleanup` 会直接删文件吗？**
   - 不会。默认只输出只读候选报告，只有显式传入 `--apply` 时才会将文件移入云端回收站（仍可通过 `pk file trash restore` 恢复）。
4. **Windows 下遇到 `7z` 或 `yt-dlp` 找不到怎么办？**
   - 可在 `config/settings.yaml` 或 `.env` 中通过环境变量配置路径（前缀 `PIKPAK_AUTOMATION_`），也可以运行 `pk server serve` 后在 `/settings` 页面查看环境诊断状态。
