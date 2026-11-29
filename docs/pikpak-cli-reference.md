# PikPak CLI 使用手册

> 适用版本：pikpak v0.6.0
> 整理日期：2026-11-14
> 资料来源：本机 `pikpak --help` 全量输出、官方 `pikpak-cli` Agent Skill 文档
> 适用平台：Windows / macOS / Linux

---

## 功能目录

- [0. 安装与快速上手](#install)
- [1. 全局约定](#global)
- [2. 认证与账号（auth）](#auth)
- [3. 文件浏览（ls / get）](#browse)
- [4. 文件操作（mkdir / mv / cp / rename / rm / star / unstar）](#file-ops)
- [5. 上传（upload）](#upload)
- [6. 下载（download）](#download)
- [7. 播放（play）](#play)
- [8. 云下载任务（task）](#task)
- [9. 回收站（trash）](#trash)
- [10. 分享（share）](#share)
- [11. 诊断日志与反馈（config / feedback）](#diagnostics)
- [12. MCP 服务（mcp）](#mcp)
- [13. Agent Skill（skill）](#skill)
- [14. 系统维护（version / update / completion）](#system)
- [附录 A：环境变量](#env)
- [附录 B：常见错误码](#errors)
- [附录 C：常用工作流](#workflows)
- [附录 D：不支持的功能](#unsupported)
- [附录 E：本项目内使用提示](#project)

---

<a id="install"></a>

## 0. 安装与快速上手

### 安装方式

**macOS / Linux**

```bash
curl -fsSL https://download.mypikpak.com/cli/install.sh | bash
```

**Windows（PowerShell）**

```powershell
irm https://download.mypikpak.com/cli/install.ps1 | iex
```

**Homebrew**

```bash
brew install pikcloud/tap/pikpak-cli
```

默认安装目录：macOS/Linux 为 `~/.local/bin`，Windows 为 `%USERPROFILE%\.pikpak`。

安装后验证：

```bash
pikpak version
```

输出示例：

```text
pikpak version v0.6.0
```

升级到最新版本：

```bash
pikpak update
```

### 带邀请码安装

安装器会把邀请码写入独立的纯文本 `affiliate` 文件，供下一次 `pikpak auth register` 使用：

```bash
curl -fsSL https://download.mypikpak.com/cli/install.sh | bash -s -- --affiliate <code>
```

```powershell
$env:PIKPAK_AFFILIATE="<code>"; irm https://download.mypikpak.com/cli/install.ps1 | iex
```

Homebrew 用户可以直接在注册时传入：

```bash
brew install pikcloud/tap/pikpak-cli && pikpak auth register --affiliate <code>
```

### 最短上手流程

```bash
pikpak auth login          # 登录（有浏览器时走浏览器，否则走设备码）
pikpak auth status         # 查看账号、会员与容量
pikpak ls                  # 列出根目录
pikpak mkdir "Movies"      # 新建文件夹
pikpak upload ./movie.mp4 -p <folderID> -w
pikpak download <fileID>
```

---

<a id="global"></a>

## 1. 全局约定

### 命令结构

```text
pikpak [全局参数]
pikpak <命令> [子命令] [参数]
```

查看帮助：

```bash
pikpak --help
pikpak <命令> --help
pikpak <命令> <子命令> --help
```

### 全局参数

| 参数 | 说明 |
| --- | --- |
| `-F, --format string` | 输出格式，显式值只接受 `json` 或 `yaml`；默认人类可读文本 |
| `-v, --verbose` | 输出详细日志，便于排障 |
| `-h, --help` | 显示帮助 |
| `--version` | 显示版本，不检查更新 |

### 根目录与 ID

- PikPak 根目录 ID 是**空字符串 `""`**，不是 `/` 或 `/root`。
- 文件 ID、文件夹 ID、任务 ID、分享 ID、反馈 ID 均为字符串。
- ID 来源：
  - 文件/文件夹：`pikpak ls` 或 `pikpak get`
  - 回收站：`pikpak trash ls`
  - 任务：`pikpak task add` 的返回值或 `pikpak task ls`
  - 分享：`pikpak share create` 或 `pikpak share ls`
  - 反馈：`pikpak feedback submit` 的返回值或 `pikpak feedback ls`

### 分页

所有列表类命令一次只返回一页，输出中的 `next_page_token` 用于继续翻页：

```bash
pikpak ls -t <pageToken>
pikpak task ls --token <pageToken>
pikpak trash ls -t <pageToken>
pikpak share ls --token <pageToken>
```

没有 `next_page_token` 即表示已经到最后一页。

### 输出格式与结构化数据

- `-F json`：适合脚本和自动化解析。
- `-F yaml`：结构化但更易读。
- `--raw`：仅 `ls` 和 `get` 支持，直接透传 PikPak API 原始 JSON，包含精简输出被裁剪的字段。
- 人类可读输出中的 `size`、`modified` 是展示字符串（如 `1.2 GB`、`2026-01-01 10:00`），**不要当数字或时间戳解析**。

> 注意：`mkdir`、`mv`、`cp`、`rename`、`rm`、`star`、`unstar`、`task rm`、`share rm` 等变更命令即使加 `-F json` 也可能只输出纯文本（如 `Copied`、`Move-to-trash request accepted ...`）。自动化适配层需要同时兼容 JSON 与纯文本输出。

### 错误与退出码

所有错误输出到 `stderr`，人类可读格式包含：

```text
Error: Failed to get file info
  Code: FILE_NOT_FOUND
  Reason: File does not exist
  Request ID: req-123
  Hint: Check the resource ID with 'pikpak ls' and retry.
```

使用 `-F json` 或 `-F yaml` 时，错误负载以 `error` 为根节点，包含 `code`、`message`、`reason`、`hint`，可能还有 `status`、`request_id`、`trace_id`。

退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功 |
| `1` | 命令或运行时失败 |
| `2` | 参数错误（未知参数、参数数量不对等） |

服务端错误码统一转为大写后输出，匹配时应使用大写形式或忽略大小写。

### 配置文件位置

默认目录为 `~/.pikpak`（Windows 为 `C:\Users\<用户名>\.pikpak`）：

| 文件 | 用途 |
| --- | --- |
| `.credentials.json` | OAuth 登录凭证 |
| `.pat.json` | `auth token` 保存的 Personal Access Token |
| `.device.json` | 稳定的设备 ID（`X-Device-Id`） |
| `settings.json` | CLI 设置 |
| `logs/` | 诊断日志 |
| `affiliate` | 安装器记录的邀请码 |

删除 `.device.json` 会让机器在 PikPak 风控中表现为全新设备。

### 完整命令地图

| 分类 | 命令 |
| --- | --- |
| 认证 | `auth login`、`auth logout`、`auth register`、`auth status`、`auth token` |
| 浏览 | `ls`、`get` |
| 文件操作 | `mkdir`、`cp`、`mv`、`rename`、`rm`、`star`、`unstar` |
| 传输 | `upload`、`download`、`play` |
| 云下载任务 | `task add`、`task get`、`task ls`、`task rm`、`task watch` |
| 回收站 | `trash ls`、`trash restore` |
| 分享 | `share create`、`share get`、`share ls`、`share rm`、`share restore`、`share history` |
| 诊断与反馈 | `config ls`、`config log`、`feedback submit/get/ls/reply/resolve/log` |
| 集成 | `mcp`、`skill install/ls/path/uninstall` |
| 系统 | `version`、`update`、`completion` |

---

<a id="auth"></a>

## 2. 认证与账号（auth）

> 密码登录已不再支持。当前只支持浏览器 OAuth、设备码（Device Flow）和 Personal Access Token。

### 2.1 登录 `pikpak auth login`

```bash
pikpak auth login
pikpak auth login -m browser
pikpak auth login -m device
```

| 参数 | 说明 |
| --- | --- |
| `-m, --method string` | 登录方式：`browser` 或 `device`；不指定时自动检测 |
| `--no-launch-browser` | 不自动打开浏览器，只打印授权 URL |
| `-l, --label string` | 会话标签，默认 `主机名 · 父进程名` |
| `--force` | 即使已登录也重新创建会话 |
| `--scope string` | 预选 OAuth 权限范围，逗号分隔 |
| `--continue string` | 轮询一次设备码状态后退出，配合 `-F json` 使用 |

**浏览器模式**

```bash
pikpak auth login -m browser
```

会打开浏览器；30 秒内无响应时自动回退到设备码模式。

**设备码模式**

```bash
pikpak auth login -m device
```

输出二维码、验证 URL 和用户码，并自动轮询。

**非交互 / AI 场景的设备码流程**

第一步，获取设备码信息：

```bash
pikpak auth login -m device -F json
```

返回字段通常包括：

```json
{
  "device_code": "...",
  "verification_uri": "https://...",
  "user_code": "ABCD-EFGH",
  "expires_in": 600,
  "interval": 5
}
```

第二步，把验证 URL 和用户码交给用户，然后按间隔轮询：

```bash
pikpak auth login --continue <device_code> -F json
```

直到返回的 `status` 为 `success`。

**支持的权限范围（`--scope`）**

| 范围 | 含义 |
| --- | --- |
| `files:read` | 读取文件 |
| `files:write` | 写入文件 |
| `files:manage` | 管理文件 |
| `files:purge` | 清理文件 |
| `cloud_download` | 云下载 |
| `share` | 分享 |
| `invite` | 邀请 |
| `account` | 账号 |

不指定 `--scope` 时由授权服务器应用默认范围。

### 2.2 注册 `pikpak auth register`

```bash
pikpak auth register
pikpak auth register --affiliate <code>
pikpak auth register --affiliate=
pikpak auth register -m device
```

| 参数 | 说明 |
| --- | --- |
| `--affiliate string` | 覆盖安装器记录的邀请码；传空值表示本次注册不使用邀请码 |
| `-m, --method string` | 注册方式：`browser` 或 `device` |
| `--no-launch-browser` | 不自动打开浏览器 |
| `-l, --label string` | 会话标签 |

注意：

- 没有 `--affiliate` 时使用安装器记录的邀请码。
- 使用邀请码完成注册后，记录会被删除。
- `pikpak auth register -F json` 只输出注册链接和交接码（`signup_uri`、`handoff_code`、`qr_png_path`、`expires_in`），**不返回 `device_code`，因此不能用 `--continue` 轮询**。AI 驱动注册时应不带 `-F` 交互执行，或让用户在浏览器注册后再 `auth login`。

### 2.3 登录状态 `pikpak auth status`

```bash
pikpak auth status
pikpak auth status -F json
```

显示登录状态、账号资料、VIP 会员与存储配额。

`-F json` 主要字段：

| 字段 | 说明 |
| --- | --- |
| `logged_in` | 是否已登录 |
| `user_id`、`name`、`email` | 账号信息 |
| `status`、`created` | 账号状态与创建时间 |
| `vip` | 会员类型、状态、到期时间、权益 |
| `storage` | 总容量、已用、回收站占用、是否无限、赠送容量、到期时间 |
| `additional_quotas` | 上传流量、解压次数、空间、回收站保留时长等附加配额 |

未登录时返回：

```json
{
  "logged_in": false
}
```

退出码仍为 `0`。

### 2.4 保存令牌 `pikpak auth token`

```bash
pikpak auth token <token>
```

把 Personal Access Token 保存到 `~/.pikpak/.pat.json`，供非交互场景使用。

凭证优先级：

```text
PIKPAK_TOKEN 环境变量  >  auth token 保存的 PAT  >  auth login 的 OAuth 凭证
```

### 2.5 退出登录 `pikpak auth logout`

```bash
pikpak auth logout
```

只清除本地登录信息，可离线执行，也可在凭证损坏或过期时执行。它**不能**清除环境变量中的 `PIKPAK_TOKEN`。

---

<a id="browse"></a>

## 3. 文件浏览（ls / get）

### 3.1 列目录 `pikpak ls`

```bash
pikpak ls                    # 根目录
pikpak ls <folderID>         # 指定目录
pikpak ls -p <folderID>      # 用参数指定目录
pikpak ls --type file        # 只看文件
pikpak ls --type folder      # 只看文件夹
pikpak ls -l 50              # 每页数量
pikpak ls -t <pageToken>     # 翻页
pikpak ls -F json            # JSON 输出
pikpak ls --raw              # 原始 API JSON
```

| 参数 | 说明 |
| --- | --- |
| 位置参数 `[folderID]` | 要列出的目录 ID，空表示根目录 |
| `-p, --parent string` | 目录 ID；与位置参数同时给出时位置参数优先 |
| `-l, --limit int` | 每页数量，默认 100；小于 10 的值会被服务端按 10 处理 |
| `-t, --token string` | 上一页返回的 `next_page_token` |
| `--type string` | 服务端过滤：`file` 或 `folder` |
| `--raw` | 返回未修改的 PikPak API JSON |

行为说明：

- 只列出未进回收站、且已完成处理的文件。
- `-l` 是“每页请求数量”，不是硬上限；目录结束时可能返回少于一页。
- `--type` 是与 `--raw` 兼容的服务端过滤。

`-F json` 字段：

| 字段 | 说明 |
| --- | --- |
| `id` | 文件或文件夹 ID |
| `parent_id` | 父目录 ID |
| `name` | 名称 |
| `kind` | `file` 或 `folder` |
| `size` | 展示用大小字符串；文件夹为 `-` |
| `mime_type` | MIME 类型，文件夹或未分类文件可能省略 |
| `file_category` | 分类，如 `video` |
| `modified` | 修改时间文本 |
| `hash` | 文件哈希 |

顶层还可能有 `next_page_token`。

### 3.2 文件详情 `pikpak get`

```bash
pikpak get <fileID>
pikpak get <fileID> --url-type download
pikpak get <fileID> --url-type play
pikpak get <fileID> --url-type all
pikpak get <fileID> --raw
```

| 参数 | 说明 |
| --- | --- |
| `--url-type string` | 附带 URL：`download`、`play` 或 `all` |
| `--raw` | 返回原始 API JSON（固定 `usage=ALL`，`--url-type` 被忽略） |

`-F json` 字段：

| 字段 | 说明 |
| --- | --- |
| `id`、`name` | ID 与名称 |
| `type` | `file` 或 `folder`（注意不是 `kind`） |
| `size` | 展示用大小 |
| `mime` | MIME 类型（注意不是 `mime_type`） |
| `hash` | 哈希 |
| `created`、`modified` | 时间文本 |
| `phase` | 处理阶段 |
| `download_url`、`play_url`、`play_resolution` | 仅在指定 `--url-type` 时出现 |

URL 只对文件返回；对文件夹使用 `--url-type` 只得到元数据。

### 3.3 原始输出 `--raw`

`--raw` 适合需要以下字段的场景：

| 原始字段 | 含义 |
| --- | --- |
| `params.duration` | 视频时长（秒，**字符串**） |
| `params.width` / `params.height` | 分辨率（字符串） |
| `params.url` | 来源：磁力链接或 HTTP 链接 |
| `params.task_id` | 产生该文件的离线任务 ID |
| `size` | 字节数字符串 |
| `created_time` / `modified_time` | RFC3339 时间 |
| `medias[]` | 全部可播放版本及编解码信息 |
| `audit` | 审核状态，可识别被屏蔽资源 |
| `thumbnail_link`、`starred`、`trashed` 等 | 精简输出未暴露的字段 |

注意事项：

- `--raw` 始终输出结构化数据，即使不写 `-F`；`-F yaml` 会转换同一份内容。
- 原始字段名与精简输出不同：`kind` 为 `drive#file` / `drive#folder`，`modified_time` 而非 `modified`，`starred` 而非 `star`。
- `params` 对文件夹或非媒体文件可能缺失；`medias` 在转码完成前可能为空。
- 不要用 `file_category` 或 `mime_type` 过滤原始输出，服务端经常省略它们；判断视频的可靠依据是 `params.duration` 是否存在。

常用 `jq` 示例：

```bash
# 时长超过 1 小时的视频（一次 API 调用）
pikpak ls --raw | jq -r '.files[] | select((.params.duration // "0" | tonumber) > 3600) | "\(.name)\t\(.params.duration)s"'

# 4K 文件，按字节大小降序
pikpak ls --raw -l 500 | jq -r '.files[]
  | select(([(.params.width // "0" | tonumber), (.params.height // "0" | tonumber)] | max) >= 3840)
  | [.name, .size] | @tsv' | sort -k2 -rn

# 查看文件来源（磁力或网页链接）
pikpak get <fileID> --raw | jq -r '.params.url'

# 列出全部可播放版本
pikpak get <fileID> --raw | jq -r '.medias[] | "\(.media_name)\t\(.link.url)"'

# 只列文件夹
pikpak ls --raw | jq -r '.files[] | select(.kind == "drive#folder") | .name'
```

### 3.4 搜索功能不可用

当前版本没有 `pikpak search` 命令，服务端搜索 API 未开放。查找文件只能逐层 `ls`，可配合 `-F json` 或 `--raw` 在本地过滤。

---

<a id="file-ops"></a>

## 4. 文件操作（mkdir / mv / cp / rename / rm / star / unstar）

### 4.1 创建文件夹 `pikpak mkdir`

```bash
pikpak mkdir <name>
pikpak mkdir <name> -p <parentID>
```

| 参数 | 说明 |
|---|---|
| `-p, --parent string` | 父目录 ID，省略表示根目录 |

### 4.2 移动 `pikpak mv`

```bash
pikpak mv <id>... <targetFolderID>
pikpak mv <id>... ""
```

- 支持一次移动多个文件或文件夹。
- 最后一个参数是目标文件夹 ID。
- 目标为空字符串 `""` 表示移动到根目录。

### 4.3 复制 `pikpak cp`

```bash
pikpak cp <id>... <targetFolderID>
pikpak cp <id>... ""
```

参数规则与 `mv` 相同。

### 4.4 重命名 `pikpak rename`

```bash
pikpak rename <id> <newName>
```

### 4.5 删除 `pikpak rm`

```bash
pikpak rm <id>
pikpak rm <id1> <id2> <id3>
```

- 只把文件或文件夹移入回收站，**不是永久删除**。
- 恢复使用 `pikpak trash restore <fileID>`。

### 4.6 收藏 `pikpak star` / 取消收藏 `pikpak unstar`

```bash
pikpak star <fileID>
pikpak unstar <fileID>
```

---

<a id="upload"></a>

## 5. 上传（upload）

### 5.1 命令

```bash
pikpak upload <path>
pikpak upload <path> -p <folderID>
pikpak upload <path> -n "remote-name"
pikpak upload <path> -w
```

| 参数 | 说明 |
| --- | --- |
| `-p, --parent string` | 目标文件夹 ID，空表示根目录 |
| `-n, --name string` | 远端名称，默认使用本地文件名 |
| `-w, --watch` | 上传后等待 PikPak 处理完成 |
| `--parallel int` | 并发上传分片数，默认 3 |
| `--part-size string` | 分片大小，例如 `8MB`、`512KB`；默认 6MB，小于该值的文件单请求上传 |
| `--checkpoint string` | 断点续传检查点目录，默认系统临时目录 |

### 5.2 行为说明

- **断点续传**：中断后重新执行同一命令会复用本地检查点继续，而不是从头开始。
- **秒传**：如果 PikPak 已有相同内容的文件，会直接匹配，不传输数据。
- **目录上传**：递归上传整个目录，并在云端重建目录结构。
- 上传过程中显示进度条。

### 5.3 JSON 输出

单文件：

```json
{
  "file_id": "...",
  "name": "...",
  "phase": "...",
  "instant_upload": true,
  "task_id": "..."
}
```

目录：

```json
{
  "root_folder_id": "...",
  "total": 10,
  "succeeded": 10,
  "failed": 0,
  "files": []
}
```

### 5.4 示例

```bash
pikpak mkdir "Uploads"
pikpak upload ./movie.mp4 -p <folderID> -w
pikpak upload ./my-folder
pikpak upload ./big.iso --part-size 8MB --parallel 5
pikpak upload ./movie.mp4 --checkpoint ./ckpt
```

---

<a id="download"></a>

## 6. 下载（download）

### 6.1 命令

```bash
pikpak download <fileID>
pikpak download <fileID> -o ./movie.mp4
pikpak download <fileID> [fileID...]
pikpak download <fileID> --url-only
```

| 参数 | 说明 |
| --- | --- |
| `-o, --output string` | 输出路径，**只能用于单个文件** |
| `--parallel int` | 每个文件的连接数，1-8，默认 8；文件至少 16MB 才会分片 |
| `--url-only` | 只打印下载直链，不下载 |

### 6.2 行为说明

- 不指定 `-o` 时，文件以原始文件名保存到当前目录。
- 多个文件按顺序逐个下载。
- 数据先写入 `<output>.part`，完成后重命名。
- 连接断开时只重试对应的分片。
- 出现 `server returned status 503` 通常表示触发了 PikPak 的连接数限制，可稍后重试或降低 `--parallel`。

### 6.3 只获取链接

```bash
pikpak download <fileID> --url-only
pikpak download <id1> <id2> --url-only
pikpak play <fileID> --url-only
pikpak get <fileID> --url-type download
```

选择建议：

| 需求 | 命令 |
| --- | --- |
| 批量获取直链 | `download --url-only` |
| 单个文件的流媒体地址 | `play --url-only` |
| 同时需要元数据和 URL | `get --url-type` |

没有 `pikpak url` 命令，URL 始终是某个具体命令的参数。

---

<a id="play"></a>

## 7. 播放（play）

```bash
pikpak play <fileID>
pikpak play <fileID> --url-only
pikpak play <fileID> --player mpv
pikpak play <fileID> --player "iina --pip"
```

| 参数 | 说明 |
| --- | --- |
| `--url-only` | 只打印播放 URL |
| `--player string` | 指定播放器可执行文件；带参数时通过 shell 运行 |

行为说明：

- 默认使用系统默认应用打开。
- 自动选择原画（Origin）；没有原画时回退到第一个有效媒体，再回退到 `web_content_link`。
- 不需要先执行 `get --url-type play`。

---

<a id="task"></a>

## 8. 云下载任务（task）

### 8.1 添加任务 `pikpak task add`

```bash
pikpak task add <url>
pikpak task add <url> -p <folderID>
pikpak task add <url> -w
```

别名：`pikpak task add-link <url>`

| 参数 | 说明 |
| --- | --- |
| `-p, --parent string` | 目标文件夹 ID |
| `-w, --watch` | 创建后立即监控任务进度 |

支持磁力链接（`magnet:`）、HTTP/HTTPS 链接等。

`-F json` 返回 `task_id` 和 `file_name`，请保存 `task_id` 供 `task get`、`task watch`、`task rm` 使用。

### 8.2 列出任务 `pikpak task ls`

```bash
pikpak task ls
pikpak task ls -s running,pending
pikpak task ls -l 50
pikpak task ls --token <pageToken>
```

| 参数 | 说明 |
| --- | --- |
| `-l, --limit int` | 每页数量，默认 20 |
| `-s, --phase string` | 状态过滤，逗号分隔：`pending`、`running`、`error`、`complete` |
| `-t, --type string` | 任务类型，默认 `offline` |
| `--token string` | 翻页令牌 |

`-F json` 返回 `tasks`（可能还有 `next_page_token`），每个任务包含 `id`、`name`、`type`、`status`、`progress`、`size`、`updated`。

注意：

- `status` 首字母大写（如 `Running`、`Complete`）。
- `name` 会被截断到 30 个字符。
- **匹配任务必须用 `id`，不能用 `name`。**

### 8.3 查看任务 `pikpak task get`

```bash
pikpak task get <taskID>
```

`-F json` 返回更完整的信息：`id`、`name`、`type`、`status`、`progress`、`file_id`、`file_name`、`file_size`、`created`、`updated`、`message`，以及可能存在的 `subtasks` 数组。

任务完成后，用 `file_id` 去 `play`、`download` 或 `get`。

### 8.4 删除任务 `pikpak task rm`

```bash
pikpak task rm <taskID>
pikpak task rm <taskID...>
pikpak task rm <taskID> --delete-files
```

| 参数 | 说明 |
|---|---|
| `--delete-files` | 同时删除任务关联的文件 |

### 8.5 监控任务 `pikpak task watch`

```bash
pikpak task watch <taskID>
```

实时显示任务状态变化，按 `Ctrl+C` 停止。

---

<a id="trash"></a>

## 9. 回收站（trash）

### 9.1 列出回收站 `pikpak trash ls`

```bash
pikpak trash ls
pikpak trash ls -l 100 -t <pageToken>
```

| 参数 | 说明 |
| --- | --- |
| `-l, --limit int` | 每页数量，默认 100 |
| `-t, --token string` | 翻页令牌 |

`-F json` 返回 `files` 和可选的 `next_page_token`。每个条目包含 `id`、`parent_id`、`name`、`kind`、`size`，可能还有 `delete_time`。

**重要**：`delete_time` 是服务端计划永久删除的时间，不是移入回收站的时间，也不代表固定的保留天数。

### 9.2 恢复 `pikpak trash restore`

```bash
pikpak trash restore <fileID>
pikpak trash restore <id1> <id2> <id3>
```

行为说明：

- 一次提交批量恢复请求。
- 只能恢复到原位置，**没有目标目录参数**；需要换位置时，恢复完成后再用 `pikpak mv`。
- 返回 `accepted` 只表示请求已受理，不代表每个条目都已恢复完成。
- 父目录缺失、重名等冲突由服务端规则处理。

`-F json` 返回：

```json
{
  "status": "accepted",
  "ids": ["..."]
}
```

回收站命令没有“永久删除”“清空回收站”“按名称恢复”“全部恢复”等能力。

---

<a id="share"></a>

## 10. 分享（share）

### 10.1 创建分享 `pikpak share create`

```bash
pikpak share create <fileID...>
pikpak share create <fileID> -t "标题" -e 7
pikpak share create <fileID> -p "自定义密码"
pikpak share create <fileID> -P
pikpak share create <fileID> -r 10
```

| 参数 | 说明 |
| --- | --- |
| `-e, --expiration int` | 有效期天数，`-1` 表示永久，默认 `-1` |
| `-p, --password string` | 自定义提取密码 |
| `-P, --random-password` | 由服务端生成随机密码 |
| `-r, --restore-limit int` | 保存次数限制，`-1` 表示不限，默认 `-1` |
| `-t, --title string` | 分享标题 |

密码模式：

| 写法 | 效果 |
| --- | --- |
| 不写密码参数 | 公开分享，无密码 |
| `-p <password>` | 自定义密码 |
| `-P` | 服务端随机密码 |

`-F json` 返回 `share_id`、`share_url`、`pass_code`、`share_text`。`share_text` 是可直接发送给对方的“链接 + 密码”文本。

### 10.2 查看分享 `pikpak share get`

```bash
pikpak share get <shareID>
pikpak share get <shareID> -p <password>
pikpak share get <shareID> --parent <folderID>
pikpak share get <shareID> -l 50 --token <pageToken>
```

| 参数 | 说明 |
| --- | --- |
| `-p, --password string` | 提取密码 |
| `--parent string` | 浏览分享中的子目录 |
| `-l, --limit int` | 每页数量，默认 100 |
| `--token string` | 翻页令牌 |

`-F json` 返回 `title`、`status`、`files`、`views`、`expiration`、`restore_count_left`、`shared_by`、`file_list`（`id`、`name`、`kind`、`size`）和可选的 `next_page_token`。

`file_list` 中的 `id` 就是 `share restore -f` 需要的文件 ID。

### 10.3 列出我的分享 `pikpak share ls`

```bash
pikpak share ls
pikpak share ls -l 20 --token <pageToken>
```

| 参数 | 说明 |
| --- | --- |
| `-l, --limit int` | 每页数量，默认 20 |
| `--token string` | 翻页令牌 |

`-F json` 返回 `shares` 和可选的 `next_page_token`。每个分享包含 `share_id`、`title`、`status`、`files`、`views`、`expiration`、`created`。

### 10.4 保存分享 `pikpak share restore`

```bash
pikpak share restore <shareID>
pikpak share restore <shareID> -p <password>
pikpak share restore <shareID> --parent <folderID>
pikpak share restore <shareID> -f "id1,id2"
```

| 参数 | 说明 |
| --- | --- |
| `-p, --password string` | 提取密码 |
| `--parent string` | 保存到自己的哪个目录 |
| `-f, --file-ids string` | 只保存指定文件，逗号分隔；空表示全部 |

`-F json` 返回 `restore_status`、`file_id`、`restore_task_id`。

### 10.5 删除分享 `pikpak share rm`

```bash
pikpak share rm <shareID>
pikpak share rm <shareID...>
```

### 10.6 保存记录 `pikpak share history`

```bash
pikpak share history
pikpak share history -l 20 --token <pageToken>
```

`-F json` 返回 `records` 和可选的 `next_page_token`，每条记录包含 `id`、`share_id`、`title`、`created`。

---

<a id="diagnostics"></a>

## 11. 诊断日志与反馈（config / feedback）

### 11.1 查看设置 `pikpak config ls`

```bash
pikpak config ls
pikpak config ls -F json
```

显示设置文件、日志目录、日志开关状态、日志文件数量与大小、邀请码文件。

`-F json` 字段：`settings_path`、`log_recording`、`log_enabled`、`log_expires_at`、`log_dir`、`log_files`、`log_bytes`、`log_disabled_by_env`、`affiliate_path`，有邀请码时还有 `affiliate`。

### 11.2 诊断日志开关 `pikpak config log`

```bash
pikpak config log on
pikpak config log on -d 30m
pikpak config log on -d 0
pikpak config log off
pikpak config log clean
pikpak config log clean -y
```

| 命令 | 说明 |
| --- | --- |
| `config log on` | 开始记录，默认 2 小时 |
| `config log on -d 30m` | 记录 30 分钟 |
| `config log on -d 0` | 一直记录，直到手动关闭 |
| `config log off` | 停止记录，已有文件保留 |
| `config log clean` | 删除已记录的日志文件；不会影响凭证、令牌、设备 ID 或设置 |

日志内容：

- 命令调用、执行结果（错误码、原因、请求 ID）。
- 每个 HTTP 请求一行摘要：方法、路径、查询参数名、状态码、耗时、请求 ID。
- **不记录**请求体、请求头和凭证。
- 文件按天和 2MB 轮转，历史保留 7 天。
- 开关到期会自动关闭；`PIKPAK_NO_LOG=1` 可强制关闭记录。

### 11.3 提交反馈 `pikpak feedback submit`

```bash
pikpak feedback submit "下载卡在 99%" -y
pikpak feedback submit "无法登录" -t ACCOUNT -y
pikpak feedback submit - < report.txt
pikpak feedback submit "缩略图损坏" -i shot.png
pikpak feedback submit "问题依旧" --related 42
```

| 参数 | 说明 |
| --- | --- |
| `-t, --type string` | 问题类型，如 `ACCOUNT`、`VIP`、`DOWNLOAD`、`UPLOAD`、`OTHER`，默认 `OTHER` |
| `-i, --image stringArray` | 附带图片，可重复；单张最大 20MB |
| `--log` | 是否附带诊断日志，默认 `true` |
| `--related int` | 关联之前的反馈 ID |
| `-y, --yes` | 不询问，直接确认附带日志 |
| 内容 `-` | 从标准输入读取反馈内容 |

日志确认规则：

- 诊断日志有内容时，非交互运行必须显式传 `-y`，否则退出码 `2`、错误码 `INVALID_ARGUMENT`。
- 不想附带日志时传 `--log=false`。
- 交互终端下会先打印日志预览，要求输入 `y` 确认。

`-F json` 返回 `feedback_id`、`message_id`、`log_lines`、`log_task_id`、`log_archive`；有图片时还有 `image_message_id`、`image_refs`。

### 11.4 其他反馈命令

```bash
pikpak feedback ls
pikpak feedback get <feedbackID>
pikpak feedback reply <feedbackID> "补充信息" -y
pikpak feedback reply <feedbackID> -i shot.png
pikpak feedback resolve <feedbackID>
pikpak feedback log
pikpak feedback log -l 50 --path
```

| 命令 | 说明 |
| --- | --- |
| `feedback ls` | 列出反馈会话，`Unread` 标记新的客服回复 |
| `feedback get` | 查看完整对话，并把回复标记为已读 |
| `feedback reply` | 追加消息；有图片时正文可省略 |
| `feedback resolve` | 确认问题已解决并关闭会话；仅 `resolved` 状态可确认 |
| `feedback log` | 预览将要附带的日志；`-l` 限制行数，`--path` 打印日志目录 |

### 11.5 报告问题的推荐流程

```bash
pikpak config log on
# 复现问题
pikpak feedback submit "描述问题和复现步骤" -y
pikpak config log off
```

---

<a id="mcp"></a>

## 12. MCP 服务（mcp）

把 PikPak CLI 作为 MCP（Model Context Protocol）服务器暴露给外部 LLM 客户端。

```bash
pikpak mcp
pikpak mcp --port 9090
pikpak mcp --stdio
```

| 参数 | 说明 |
| --- | --- |
| `--port int` | HTTP 模式监听端口，默认 8080 |
| `--stdio` | 使用 stdio 传输，而不是 HTTP |

两种传输模式：

- **Streamable HTTP**（默认）：适合远程 MCP 客户端，默认 `http://localhost:8080`。
- **stdio**：适合本地 MCP 客户端，例如 Claude Desktop 的 command 配置。

---

<a id="skill"></a>

## 13. Agent Skill（skill）

把官方 `pikpak-cli/SKILL.md` 安装到本机 AI 编码代理的技能目录，让代理知道如何驱动 CLI。

### 13.1 安装 `pikpak skill install`

```bash
pikpak skill install                    # 安装到所有已检测到的代理
pikpak skill install claude codex       # 只安装到指定代理
pikpak skill install --project          # 安装到项目级目录
pikpak skill install --dir ~/my/skills  # 安装到任意目录
pikpak skill install --from ./SKILL.md  # 从本地文件、目录或 URL 安装
pikpak skill install --dry-run          # 只显示将要写入的内容
pikpak skill install --force            # 覆盖被编辑过或来源不明的技能目录
pikpak skill install --all              # 包含未安装的代理
```

支持的代理：`claude`、`codex`、`gemini`、`opencode`、`cursor`、`omp`、`goose`、`iflow`、`qwen`、`agents`。

默认技能目录（Windows 示例，其他平台使用对应用户目录）：

| 代理 | 目录 |
| --- | --- |
| claude | `~/.claude/skills/pikpak-cli` |
| codex | `~/.codex/skills/pikpak-cli` |
| gemini | `~/.gemini/skills/pikpak-cli` |
| opencode | `%APPDATA%\opencode\skills\pikpak-cli` |
| cursor | `~/.cursor/skills/pikpak-cli` |
| omp | `~/.omp/agent/skills/pikpak-cli` |
| goose | `%APPDATA%\goose\skills\pikpak-cli` |
| iflow | `~/.iflow/skills/pikpak-cli` |
| qwen | `~/.qwen/skills/pikpak-cli` |
| agents | `~/.agents/skills/pikpak-cli` |

### 13.2 查看状态 `pikpak skill ls`

```bash
pikpak skill ls
pikpak skill ls claude
```

状态含义：

| 状态 | 含义 |
| --- | --- |
| `installed` | 与官方发布文档一致 |
| `outdated` | 由旧版本安装，需要更新 |
| `modified` | 安装后被手动修改 |
| `foreign` | 由其他方式安装 |
| `missing` | 未安装 |

### 13.3 查看目录 `pikpak skill path`

```bash
pikpak skill path
pikpak skill path --all
```

每个目录输出一行，便于脚本使用。

### 13.4 卸载 `pikpak skill uninstall`

```bash
pikpak skill uninstall
pikpak skill uninstall claude
pikpak skill uninstall claude --force
```

只删除 CLI 自己记录的文件；被编辑过或来源不明的目录会保留，除非加 `--force`。

> `pikpak update` 会自动刷新未被修改的已安装技能；设置 `PIKPAK_NO_SKILL_SYNC=1` 可关闭此行为。

---

<a id="system"></a>

## 14. 系统维护（version / update / completion）

### 14.1 版本 `pikpak version`

```bash
pikpak version
pikpak version --check
```

- `--check` 检查是否有新版本。

### 14.2 更新 `pikpak update`

```bash
pikpak update
```

检查新版本并替换当前二进制。设置 `PIKPAK_NO_UPDATE_NOTIFIER=1` 可关闭自动更新提示，但显式执行 `version --check` 和 `update` 仍然有效。

### 14.3 Shell 补全 `pikpak completion`

支持 bash、zsh、fish、PowerShell，均可加 `--no-descriptions` 关闭补全描述。

**bash**

```bash
source <(pikpak completion bash)
```

永久生效（Linux）：

```bash
pikpak completion bash > /etc/bash_completion.d/pikpak
```

**zsh**

```bash
source <(pikpak completion zsh)
```

永久生效（Linux）：

```bash
pikpak completion zsh > "${fpath[1]}/_pikpak"
```

**fish**

```bash
pikpak completion fish | source
```

永久生效：

```bash
pikpak completion fish > ~/.config/fish/completions/pikpak.fish
```

**PowerShell**

```powershell
pikpak completion powershell | Out-String | Invoke-Expression
```

永久生效：把上面命令的输出加入 PowerShell profile。

---

<a id="env"></a>

## 附录 A：环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `PIKPAK_DIR` | 凭证目录 | `~/.pikpak` |
| `PIKPAK_CREDENTIALS` | OAuth 凭证文件完整路径 | `~/.pikpak/.credentials.json` |
| `PIKPAK_TOKEN` | Personal Access Token；优先级最高 | 未设置 |
| `PIKPAK_PAT_PATH` | `auth token` 保存的 PAT 文件路径 | `~/.pikpak/.pat.json` |
| `PIKPAK_VERSION` | 安装时指定的版本（仅安装器读取） | 最新版 |
| `PIKPAK_INSTALL_DIR` | 安装目录（仅安装器读取） | macOS/Linux `~/.local/bin`；Windows `%USERPROFILE%\.pikpak` |
| `PIKPAK_NO_UPDATE_NOTIFIER` | 设为 `1` 关闭自动更新检查与提示 | 未设置 |
| `PIKPAK_NO_LOG` | 设为任意非空值，强制不记录诊断日志 | 未设置 |
| `PIKPAK_NO_SKILL_SYNC` | 设为任意非空值，`update` 不刷新 Agent Skill | 未设置 |
| `PIKPAK_AFFILIATE` | 安装器读取的邀请码；CLI 本身不读取 | 未设置 |

---

<a id="errors"></a>

## 附录 B：常见错误码

| 错误码 | 原因 | 处理建议 |
| --- | --- | --- |
| `UNAUTHENTICATED` / `UNAUTHORIZED` / `TOKEN_EXPIRED` / `TOKEN_REFRESH_FAILED` | 未登录，或会话过期/被撤销；失效凭证会在下次命令时自动清除 | 重新执行 `pikpak auth login` |
| `ACCESS_DENIED` | 授权被拒绝，或令牌缺少该资源权限 | 重新登录并确认权限范围 |
| `FILE_NOT_FOUND` / `INVALID_FILE_ID` / `INVALID_PARENT_ID` | ID 错误 | 用 `pikpak ls` 核对 ID |
| `CREDENTIALS_ERROR` | 凭证文件损坏或缺失 | 重新登录；检查 `PIKPAK_DIR` / `PIKPAK_CREDENTIALS` |
| `FILE_SPACE_NOT_ENOUGH` | 云端空间不足 | `pikpak auth status` 查看配额并清理文件 |
| `TASK_DAILY_CREATE_LIMIT` | 达到每日任务创建上限 | VIP 限制，等待次日重置 |
| `DAILY_CREATE_LIMIT_FREE` | 免费用户每日上限 | 升级 VIP 或等待重置 |
| `TRANSFER_QUOTA_EXCEEDED` | 转存配额用尽 | VIP 限制 |
| `CONNECTED_APPS_QUOTA_EXCEEDED` | 开放平台配额用尽 | 等待重置；上传会保留分片，下载/播放可能被限速到约 100KB/s |
| `TIMEOUT` / `REQUEST_FAILED` / `NETWORK_ERROR` | 网络问题 | 检查网络并重试 |
| `FILESYSTEM_ERROR` | 本地路径不存在或不可读写 | 检查路径与权限 |
| `INVALID_ARGUMENT` / `USAGE_ERROR` | 参数错误，或非交互场景缺少 `-y` 确认 | 用 `--help` 核对参数 |
| `SERVICE_UNAVAILABLE` | 服务端功能未开放（当前为 `search`） | 使用替代方案（`ls`） |
| `COMMAND_FAILED` | 无具体服务码的兜底错误 | 加 `-v` 重试查看详情 |

---

<a id="workflows"></a>

## 附录 C：常用工作流

### 查找并播放视频

```bash
pikpak ls --type file -F json
pikpak play <fileID>
```

### 云下载并监控

```bash
pikpak task add <url> -w
```

或分步：

```bash
pikpak task add <url>
pikpak task watch <taskID>
```

### 下载文件到本地

```bash
pikpak ls --type file -F json
pikpak download <fileID> -o ~/Downloads/movie.mp4
```

### 上传文件或目录

```bash
pikpak mkdir "Uploads"
pikpak upload ./movie.mp4 -p <folderID> -w
pikpak upload ./my-folder
```

### 整理文件

```bash
pikpak mkdir "Movies"
pikpak mv <id1> <id2> <newFolderID>
```

### 创建分享

```bash
pikpak share create <fileID> -t "Movie for you" -e 7 -P
```

### 保存他人分享

```bash
pikpak share get <shareID> -p <password>
pikpak share restore <shareID> -p <password> --parent <folderID>
```

### 找回误删文件

```bash
pikpak trash ls -F json
pikpak trash restore <fileID1> <fileID2>
```

### 报告问题

```bash
pikpak config log on
# 复现问题
pikpak feedback submit "问题描述" -y
pikpak config log off
```

---

<a id="unsupported"></a>

## 附录 D：不支持的功能

| 不支持 | 替代方案 |
| --- | --- |
| `pikpak search` | 服务端搜索 API 关闭，逐层使用 `pikpak ls` 查找 |
| `pikpak url` | `download --url-only`、`play --url-only` 或 `get --url-type` |
| 永久删除 / 清空回收站 / 全部恢复 | `rm` 移入回收站，`trash ls` 查 ID，`trash restore` 恢复 |
| `auth register --continue` | 注册不能非交互轮询；交互执行或浏览器注册后再登录 |
| `pikpak data` | 本地清理使用 `config log clean` |
| 按名称恢复回收站文件 | 先用 `trash ls` 找到 ID，再 `trash restore <id>` |

---

<a id="project"></a>

## 附录 E：本项目内使用提示

> 以下内容属于本项目 `pikpak-automation` 的约定，不是官方 CLI 的功能。

- 项目的 `CommandExecutor` 支持通过 `PIKPAK_CLI_PATH` 环境变量或构造参数指定 CLI 路径；未指定时依次查找 `PATH`、`~/.pikpak/pikpak.exe`（Windows）或 `~/.pikpak/pikpak`。
- `PikPakClient` 是对本手册中命令的类型化封装，统一追加 `-F json`，并把 CLI 的 `error` 负载转换为 `PikPakError`；认证错误会转换为 `PikPakAuthenticationError`。
- 自动化场景建议使用 `PIKPAK_TOKEN` 或 `pikpak auth token`，避免依赖交互式浏览器登录。
- `watch_task` 返回可迭代的命令流，需要终止时使用 `client.executor.terminate(stream.process)`。

---

*本文档基于 pikpak v0.6.0 整理；CLI 升级后如与本文不一致，请以 `pikpak <命令> --help` 的最新输出为准。*
