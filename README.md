# pikpak-automation

[![CI](https://github.com/AutumnMing/pikpak-automation/actions/workflows/ci.yml/badge.svg)](https://github.com/AutumnMing/pikpak-automation/actions/workflows/ci.yml)

PikPak 网盘自动化工具，基于分层架构和端口适配器模式实现。当前已完成官方 PikPak CLI 适配、设备码登录、文件浏览、上传下载、基础文件操作、云下载任务、分享管理、基于 SQLite 的本地异步任务，以及带 API Key 认证的最小 HTTP API。

## 功能状态

### 已实现

- 官方 `pikpak` CLI 适配层（`CommandExecutor` + `PikPakClient`）
- 设备码登录流程管理与 `pk` 命令行入口
- 文件浏览、搜索、树状展示、空间统计、增量同步、上传、下载、创建目录、移动、复制、删除（支持原生 ID、`/` 开头云端路径解析与通配符批量匹配、`pk file find`、`pk file tree`、`pk file du`、`pk file sync`、`pk file mkdir --parents`、`pk file trash ls/restore`）
- 云下载任务管理：`pk task add/ls/get/watch/rm`
- 分享管理：`pk share create/ls/get/restore/rm/history`
- 本地异步任务：`pk job`、`pk server worker`，SQLite 持久化、重试、取消、进度与进程恢复
- 细粒度上传/下载进度：通过 `CommandStream` 解析官方 CLI 进度条，实时写入 Job；取消时终止子进程
- 真实异步上传/下载验收（2026-11-14）：Job 全链路 succeeded，下载内容哈希一致
- Cron 定时任务：`pk job cron add/ls/rm`，Worker 启动时加载已启用的调度
- 本地批量压缩：`pk compress run/submit`，调用本机 `7z` 分项压缩、校验，并可自动衔接上传与删源
- 最小 HTTP API：`pk server api`，health + 任务提交/查询/取消，API Key 认证
- 多账号 profile：`pk --profile <name>` 与 `pk profile ls/rm`，通过 `PIKPAK_DIR` 隔离凭证目录，支持异步任务与 Cron 调度透传
- YAML + 环境变量配置，loguru 日志（控制台 + 文件轮转）
- pytest / ruff / mypy 质量检查
- GitHub Actions CI：push 与 PR 自动运行 pytest、ruff、mypy，并构建 wheel/sdist 后在干净环境验证 `pk` 与 `pikpak-automation` 入口

### 规划中

详见 [后续计划](#roadmap)。

## 环境要求

- Python >= 3.13
- 已安装官方 PikPak CLI，可用 `pikpak version` 验证
- macOS / Linux / Windows

## 快速开始

创建并激活虚拟环境：

```bash
python -m venv .venv
source .venv/Scripts/activate
```

PowerShell 使用 `.venv\Scripts\Activate.ps1`。

安装项目与开发依赖：

```bash
pip install -e ".[dev]"
```

登录：

```bash
pk login
```

首次登录需要浏览器授权一次。OAuth 凭证由官方 CLI 保存在 `~/.pikpak/`，后续命令自动复用。

查看登录状态：

```bash
pk status
```

列出目录：

```bash
pk file ls
```

```bash
pk file ls <folderID> --json
```

上传与下载：

```bash
pk file upload ./movie.mp4 -p <folderID> -w
```

```bash
pk file download <fileID>
```

基础文件操作：

```bash
pk file mkdir "Movies"
```

```bash
pk file mv <fileID> <targetFolderID>
```

```bash
pk file cp <fileID> <targetFolderID>
```

```bash
pk file rm <fileID>
```

### 云下载任务

添加磁力或 HTTP 链接任务：

```bash
pk task add <magnet-or-url> -p <folderID> -w
```

查看与管理任务：

```bash
pk task ls
```

```bash
pk task get <taskID>
```

```bash
pk task watch <taskID>
```

```bash
pk task rm <taskID> --delete-files
```

`pk task add -w` 会在创建后立即监控进度；`pk task watch` 持续输出任务状态，按 Ctrl+C 停止。`task rm --delete-files` 会同时删除任务关联文件，请谨慎使用。

### 分享管理

创建分享：

```bash
pk share create <fileID>... -t "标题" -e 7 -P
```

- `-e` 有效期天数，`-1` 表示永久
- `-p <code>` 自定义提取码，`-P` 使用随机提取码
- `-r` 保存次数限制，`-1` 表示不限

查看与管理：

```bash
pk share ls
```

```bash
pk share get <shareID> -p <提取码>
```

```bash
pk share restore <shareID> -p <提取码> --parent <folderID>
```

```bash
pk share rm <shareID>
```

```bash
pk share history
```

`share restore -f <id1,id2>` 可以只保存分享中的指定文件；`share history` 查看自己的保存记录。

### 本地异步任务与 Worker

提交异步任务：

```bash
pk job upload ./movie.mp4 -p <folderID>
```

```bash
pk job download <fileID> -o ./movie.mp4
```

启动 Worker 持续消费 pending 任务：

```bash
pk server worker
```

只处理当前任务后退出：

```bash
pk server worker --once
```

查看与管理任务：

```bash
pk job ls
```

```bash
pk job get <jobID>
```

```bash
pk job cancel <jobID>
```

```bash
pk job watch <jobID>
```

- 任务保存在 `data/pikpak.db`（SQLite），进程重启后自动恢复遗留的 running 任务
- `pk server worker --workers N` 设置并发数，`--poll-interval` 设置空闲轮询间隔
- `--max-attempts` 控制失败重试次数
- 上传/下载处理器通过线程执行官方 CLI，并解析其进度条输出，实时写入任务进度
- 运行中的 `pk job cancel` 会终止对应的 CLI 子进程，任务状态保持 `cancelled`
- Cron 定时任务通过 `pk job cron` 管理，配置保存在同一个 SQLite 数据库

### 本地索引：按作者/文件夹维护

适用于 `/<平台>/<作者>/<视频>` 的目录结构（如 `/Pornhub/<模特名>`、`/YouTube/<UP主>`）。平台和作者都是普通文件夹，无需程序识别域名。

```bash
pk catalog sync /Pornhub                                  # 先同步索引
pk catalog stats --by-folder --under /Pornhub             # 按作者文件夹统计文件数/大小/最近更新
pk catalog stats --by-folder --under /YouTube --sort count --top 20
pk catalog stats --by-folder --depth 2                    # 统计第二级目录
pk catalog search mp4 --under /Pornhub/某模特              # 限定目录搜索
pk catalog dupes --under /Pornhub                         # 限定目录查重
```

`--sort` 可选 `size/count/name/recent`；`config/settings.yaml` 配置 `library_roots: [/Pornhub, /YouTube]` 后，`--by-folder` 不带 `--under` 时会逐个平台根目录汇总。

云下载直接归档到作者目录（目录不存在自动创建），并可基于本地索引跳过已入库的链接：

```bash
pk task add <url> --to /YouTube/某UP主
pk task add <url> --to /Pornhub/某模特 --skip-existing   # 索引中已有相同来源链接则跳过
```

批量导入链接（清单每行 `链接[ 作者]`，`#` 为注释；作者缺省用 `--author`）：

```bash
pk task import links.txt --root /Pornhub --dry-run     # 先预览目标目录
pk task import links.txt --root /Pornhub               # 逐条提交，单条失败不影响其余，默认按索引去重
pk task import links.txt --root /YouTube --job         # 作为异步任务由 pk server worker 执行（可取消/重试）
```

清理候选报告（默认只读；`--apply` 才会移入云端回收站，可用 `pk file trash restore` 恢复）：

```bash
pk catalog cleanup --under /Pornhub --min-height 720 --min-duration 60   # 低清晰度 / 过短
pk catalog cleanup --under /Pornhub --dupes --empty-folders              # 重复(保留最早一份) / 空文件夹
pk catalog cleanup --under /Pornhub/某模特 --min-height 720 --apply      # 确认后移入回收站
```

清理前请先完整 `pk catalog sync`，否则未扫描的目录会被误判为空；执行 `--apply` 后需重新同步索引。Web UI（`pk server serve`）新增「作者库」页面 `/library`，可按作者目录汇总、排序、逐级下钻并在目录内搜索。

### 本地批量压缩（7-Zip）

对源目录第一层的每个文件/子目录分别压缩（支持 `7z`/`zip`、压缩级别、分卷、`7z t` 校验、失败跳过重试与自动衔接上传）：

```bash
# 同步批量压缩（交互式输入密码，不入库）
pk compress run ./raw_dir -o ./out_dir -t 7z -l 5 --ask-password

# 压缩校验后自动上传并删除源文件
pk compress run ./raw_dir -p <folderID> --delete-source

# 提交为异步 compress 任务（压缩成功后自动派生 upload 任务）
pk compress submit ./raw_dir -v 500m -p <folderID> --delete-source
```

> 安全说明：异步任务、Cron 与日志均不保存压缩密码，请通过配置 `compress_password` 或环境变量 `PIKPAK_AUTOMATION_COMPRESS_PASSWORD` 提供；因 7-Zip 无 stdin 读密码参数，调用 `7z -p` 时同机其他进程在进程命令行中可见该参数。

### Cron 定时任务

添加调度（Cron 表达式使用 UTC）：

```bash
pk job cron add daily-upload --cron "0 3 * * *" --kind upload --path ./movie.mp4 -p <folderID>
```

```bash
pk job cron add nightly-download --cron "30 1 * * *" --kind download --file-id <fileID> -o ./downloads/movie.mp4
```

列出与删除：

```bash
pk job cron ls
```

```bash
pk job cron rm daily-upload
```

- 调度配置保存在 `data/pikpak.db` 的 `schedules` 表
- `pk server worker` 启动时加载所有已启用的调度；新增或删除后需重启 Worker
- 触发后生成普通待处理 Job，由 Worker 按现有重试和取消机制执行
- Worker 停机期间错过的触发不会补跑，只会在下一个匹配时间执行
- `pk server worker --once` 只处理当前任务，不加载 Cron 调度

### 最小 HTTP API

先设置 API Key（必填），再启动：

```bash
export PIKPAK_AUTOMATION_API_KEY=change-me
```

```bash
pk server api
```

默认绑定 `127.0.0.1:8000`，可用 `--host` / `--port` 覆盖。所有 `/api/v1/*` 请求需要 `X-API-Key` 头：

```bash
curl -H "X-API-Key: change-me" http://127.0.0.1:8000/api/v1/jobs
```

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查，不需要 API Key |
| POST | `/api/v1/jobs` | 提交任务，`{"kind": "upload", "payload": {"path": "./a.txt"}}` |
| GET | `/api/v1/jobs` | 列出任务，支持 `status`、`kind`、`limit` |
| GET | `/api/v1/jobs/{id}` | 查询任务状态与进度 |
| POST | `/api/v1/jobs/{id}/cancel` | 取消任务；已结束返回 409 |

- API 只负责提交与查询，任务仍由 `pk server worker` 执行
- 未配置 `api_key` 时受保护接口返回 503，`pk server api` 拒绝启动
- 不做 HTTP 文件上传；上传路径是 Worker 所在机器的本地路径

`pk` 与 `pikpak-automation` 两个命令等价，后者为长别名。

命令分组：`pk login/status`、`pk file`（文件管理，含 `trash`）、`pk task`、`pk share`、`pk catalog`、`pk compress`、`pk job`（异步任务，含 `cron`）、`pk server`（`worker/api/serve`）、`pk profile`。旧写法（`pk ls`、`pk worker`、`pk jobs`、`pk cron`、`pk trash` 等）仍可用，但已在 `--help` 中隐藏。

`status`、`file` 下的 `ls/upload/download/mkdir/mv/cp/rm` 均支持 `--json`；`task`、`share`、`job cron` 子命令也支持 `--json`，`job` 子命令除 `watch` 外同样支持。

<a id="roadmap"></a>
## 后续计划

> 本节面向后续开发会话。开始新功能前，请先阅读 [项目知识库](docs/project-knowledge-base.md)。

当前测试 243 个通过；主分支提交以 `git log --oneline -1` 为准。

P0 真实异步上传/下载验收已于 2026-11-14 通过：上传/下载 Job 均从 pending 进入 succeeded，下载文件哈希与源文件一致，测试文件和目录已移入回收站。

P2 两项任务已于 2026-11-14 实现，并已于 2026-11-27 完成真机端到端验收（注：官方 CLI v0.6.0 在非 TTY 管道下静默进度条，真机进度表现为 `0.0 -> 1.0`），详见 [P2 任务计划](docs/p2-task-plan.md)。

ARCHITECTURE.md 已于 2026-11-14 同步到当前实现，补充了官方 CLI 适配、任务层、Cron、SQLite 与最小 HTTP API 设计。

P3 CI 与发布已于 2026-11-15 完成：[.github/workflows/ci.yml](.github/workflows/ci.yml) 在 push 与 PR 上运行 pytest/ruff/mypy，并构建 wheel/sdist、在干净虚拟环境安装 wheel 后验证 `pk --help` 与 `pikpak-automation --help`。

P3 多账号 profile 已于 2026-11-29 完成双账号真机隔离验收：支持 `pk --profile <name>` 全局参数、`pk profile ls/rm` 管理，以及 `jobs`/`cron`/`api` 通过 `payload.profile` 隔离 `PIKPAK_DIR`；默认账号与 `myuyu` 独立登录、列目录均互不覆盖凭证。

P4 本地批量压缩（7-Zip）与自动上传流水线已于 2026-11-29 完成真机端到端验收：`pk compress submit` 触发 `7z` 压缩与 `7z t` 校验后自动派生 `upload` 任务并上传至 PikPak，上传成功后按 `--delete-source` 清理本地源文件。

以下按优先级排列：

| 优先级 | 任务 | 目标与验收 |
|---|---|---|
| 待验收 | `pk server api` 真机 HTTP 接口端到端验收 | 启动 `pk server api` 验证任务提交（含 `compress`/`catalog_sync`）与 `/api/v1/catalog/*` 查询 |

### 暂不做

- 完整的 FastAPI 文件、分享、传输接口：等 Web UI 或远程调用方明确后再做
- Web UI、Docker、MCP 集成：不在当前范围
- 永久删除回收站文件：官方 CLI 不支持
- 多 Worker 共享登录会话：凭证由官方 CLI 管理，多进程登录需要单独设计

### 开发前检查

1. 阅读 [项目知识库](docs/project-knowledge-base.md)
2. `git status` 确认工作区干净
3. 运行 `pytest -q`、`ruff check .`、`mypy`
4. 涉及真实云端操作时，先创建临时测试目录，结束后用 `pk file rm` 移入回收站

## 配置

默认配置可直接使用，不需要额外文件。需要自定义时：

```bash
cp config/settings.example.yaml config/settings.yaml
```

也可以通过 `PIKPAK_AUTOMATION_CONFIG` 指定自定义 YAML 路径，或用环境变量 / `.env` 覆盖，前缀为 `PIKPAK_AUTOMATION_`，例如：

```text
PIKPAK_AUTOMATION_PIKPAK_CLI_PATH=C:\Users\you\.pikpak\pikpak.exe
PIKPAK_AUTOMATION_LOG_LEVEL=DEBUG
PIKPAK_AUTOMATION_API_KEY=change-me
PIKPAK_AUTOMATION_COMPRESS_PASSWORD=your-secret
```

`api_key` 只在运行 `pk server api` 时需要，缺失时 API 受保护接口返回 503；`api_key` 与 `compress_password` 等敏感项建议放在 `.env` 或环境变量中，避免明文写入 YAML。

运行时日志写入 `data/logs/app.log`，`data/` 与 `downloads/` 已加入 `.gitignore`。

## 架构

简化调用链路：

```text
入口层 (cli/api) -> 业务服务层 (services) -> 适配层 (adapters) / 存储层 (storage) -> 核心层 (core)
```

任务调度层 (tasks) 同时服务 CLI、API 与 Worker。

```text
pikpak-automation/
├── config/                    # YAML 配置模板
├── src/pikpak_automation/
│   ├── cli/                   # pk 命令行入口（Typer）
│   ├── api/                   # 最小 HTTP API（FastAPI）
│   ├── services/              # 登录、文件、传输、任务与分享服务
│   ├── tasks/                 # 异步任务、Worker 与 Cron 调度
│   ├── adapters/pikpak/       # 官方 CLI 适配层
│   ├── storage/               # SQLite 异步持久化
│   └── core/                  # 配置、日志
├── tests/                     # 单元测试
├── data/                      # 运行时日志与 SQLite 数据库（不提交）
├── docs/                      # 参考文档与项目知识库
├── pyproject.toml
├── .env.example
├── README.md
└── ARCHITECTURE.md
```

## 开发与测试

```bash
pytest
```

```bash
ruff check . && ruff format --check .
```

```bash
mypy
```

GitHub Actions 在 Python 3.13 上运行上述同一组命令（[.github/workflows/ci.yml](.github/workflows/ci.yml)），额外执行打包校验：构建 wheel 与 sdist，在干净虚拟环境安装 wheel，并验证 `pk --help` 与 `pikpak-automation --help` 均可用。

本地复现打包校验：

```bash
python -m pip install build && python -m build --outdir dist
```

```bash
python -m venv /tmp/pkg-check && /tmp/pkg-check/bin/pip install dist/*.whl && /tmp/pkg-check/bin/pk --help && /tmp/pkg-check/bin/pikpak-automation --help
```

## 相关文档

- 项目知识库：[docs/project-knowledge-base.md](docs/project-knowledge-base.md)
- 云盘文件信息与本地存储方案：[docs/pikpak-file-knowledge-base.md](docs/pikpak-file-knowledge-base.md)
- 本地批量压缩计划（P4）：[docs/p4-task-plan.md](docs/p4-task-plan.md)
- 本地索引库计划（P5）：[docs/p5-task-plan.md](docs/p5-task-plan.md)
- 官方 CLI 完整用法：[docs/pikpak-cli-reference.md](docs/pikpak-cli-reference.md)
- 架构设计：[ARCHITECTURE.md](ARCHITECTURE.md)


## Web UI（本机控制台）

通过 `pk server serve` 可一键启动只在本机（`127.0.0.1:8765`）监听的 Web 控制台，并内嵌异步 Worker 与 Cron 调度：

```bash
pk server serve
# 仅启动 Web UI，不启动内嵌 Worker 且不自动打开浏览器：
pk server serve --port 8765 --no-browser --no-worker
```

- **文件浏览（`/`）**：逐层浏览云盘目录、面包屑导航、新建文件夹、重命名、批量删除、提交下载任务及填写本机路径提交上传任务。
- **任务中心（`/jobs`）**：按状态筛选任务，每 2 秒自动轮询进度，支持取消未结束的任务。
- **云下载（`/tasks`）**：提交单个磁力/HTTP 链接，或按清单批量导入（支持 Dry-Run 预览目标目录与查重、异步任务提交）。
- **7z 压缩（`/compress`）**：选择本地源目录与输出目录、配置格式/级别/分卷/自动上传，提交后台压缩任务。
- **账号与设置（`/settings`）**：查看当前 Profile、本地多账号凭证状态、`library_roots` 与 `pikpak`/`7z`/SQLite 环境诊断。

## 桌面 GUI（`pk gui`）

基于 `pywebview` + `pystray` 的纯 Python 桌面工作台，内嵌本机 FastAPI 与异步 Worker/Cron：

1. 安装桌面依赖：

```bash
pip install -e ".[gui]"
```

2. 启动桌面工作台：

```bash
pk gui
# 或使用无控制台脚本入口：
pikpak-gui
```

- **原生文件/目录选择**：在桌面窗口内上传文件、选择下载目录或设置 7z 压缩源目录时，自动启用系统原生文件/文件夹选择弹窗（浏览器访问 `pk server serve` 时自动降级为文本路径输入）。
- **系统托盘常驻**：点击窗口右上角关闭按钮将最小化到系统托盘，后台 Worker 与 Cron 调度继续运行；通过托盘菜单「退出应用」可优雅停机并结束进程。
- **无控制台打包（Windows `--onedir --noconsole`）**：

```bash
pip install pyinstaller
pyinstaller packaging/pikpak-gui.spec
```

打包产物位于 `dist/pikpak-gui/pikpak-gui.exe`，已内置 `web/templates` 与 `web/static` 静态资源。
