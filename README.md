# pikpak-automation

PikPak 网盘自动化工具，基于分层架构和端口适配器模式实现。当前已完成官方 PikPak CLI 适配、设备码登录、文件浏览、上传下载、基础文件操作、云下载任务、分享管理，以及基于 SQLite 的本地异步任务；HTTP API 仍在规划中。

## 功能状态

### 已实现

- 官方 `pikpak` CLI 适配层（`CommandExecutor` + `PikPakClient`）
- 设备码登录流程管理与 `pk` 命令行入口
- 文件浏览、上传、下载、创建目录、移动、复制、删除
- 云下载任务管理：`pk task add/ls/get/watch/rm`
- 分享管理：`pk share create/ls/get/restore/rm/history`
- 本地异步任务：`pk jobs`、`pk worker`，SQLite 持久化、重试、取消、进度与进程恢复
- Cron 调度基础：`JobScheduler`（尚未暴露 CLI 入口）
- YAML + 环境变量配置，loguru 日志（控制台 + 文件轮转）
- pytest / ruff / mypy 质量检查

### 规划中

- FastAPI HTTP API
- 多账号 profile、登录会话持久化
- Cron 任务的 CLI/API 管理入口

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
pk ls
```

```bash
pk ls <folderID> --json
```

上传与下载：

```bash
pk upload ./movie.mp4 -p <folderID> -w
```

```bash
pk download <fileID>
```

基础文件操作：

```bash
pk mkdir "Movies"
```

```bash
pk mv <fileID> <targetFolderID>
```

```bash
pk cp <fileID> <targetFolderID>
```

```bash
pk rm <fileID>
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
pk jobs upload ./movie.mp4 -p <folderID>
```

```bash
pk jobs download <fileID> -o ./movie.mp4
```

启动 Worker 持续消费 pending 任务：

```bash
pk worker
```

只处理当前任务后退出：

```bash
pk worker --once
```

查看与管理任务：

```bash
pk jobs ls
```

```bash
pk jobs get <jobID>
```

```bash
pk jobs cancel <jobID>
```

```bash
pk jobs watch <jobID>
```

- 任务保存在 `data/pikpak.db`（SQLite），进程重启后自动恢复遗留的 running 任务
- `pk worker --workers N` 设置并发数，`--poll-interval` 设置空闲轮询间隔
- `--max-attempts` 控制失败重试次数
- 上传/下载处理器通过线程执行官方 CLI；由于 CLI 不提供结构化进度，当前进度为阶段性的 5% / 100%
- `JobScheduler` 已提供 Cron 调度基础，尚未暴露 CLI 命令

`pk` 与 `pikpak-automation` 两个命令等价，后者为长别名。`status`、`ls`、`upload`、`download`、`mkdir`、`mv`、`cp`、`rm` 均支持 `--json`；`task`、`share` 子命令也支持 `--json`，`jobs` 子命令除 `watch` 外同样支持。

## 配置

默认配置可直接使用，不需要额外文件。需要自定义时：

```bash
cp config/settings.example.yaml config/settings.yaml
```

也可以用环境变量覆盖，前缀为 `PIKPAK_AUTOMATION_`，例如：

```text
PIKPAK_AUTOMATION_PIKPAK_CLI_PATH=C:\Users\you\.pikpak\pikpak.exe
PIKPAK_AUTOMATION_LOG_LEVEL=DEBUG
```

运行时日志写入 `data/logs/app.log`，`data/` 与 `downloads/` 已加入 `.gitignore`。

## 架构

简化调用链路：

```text
入口层 (cli/api) -> 业务服务层 (services) -> 适配层 (adapters) / 存储层 (storage) -> 核心层 (core)
```

后续加入异步任务后，会增加任务调度层 (tasks)。

```text
pikpak-automation/
├── config/                    # YAML 配置模板
├── src/pikpak_automation/
│   ├── cli/                   # pk 命令行入口（Typer）
│   ├── api/                   # HTTP API 层（规划中）
│   ├── services/              # 登录、文件、传输、任务与分享服务
│   ├── tasks/                 # 异步任务、Worker 与 Cron 调度
│   ├── adapters/pikpak/       # 官方 CLI 适配层
│   ├── storage/               # SQLite 异步持久化
│   └── core/                  # 配置、日志
├── tests/                     # 单元测试
├── data/                      # 运行时日志（不提交）
├── docs/                      # 参考文档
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

## 相关文档

- 官方 CLI 完整用法：[docs/pikpak-cli-reference.md](docs/pikpak-cli-reference.md)
- 架构设计：[ARCHITECTURE.md](ARCHITECTURE.md)
