# pikpak-automation

[![CI](https://github.com/AutumnMing/pikpak-automation/actions/workflows/ci.yml/badge.svg)](https://github.com/AutumnMing/pikpak-automation/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-%3E%3D3.13-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

面向 PikPak 网盘的自动化工具箱，提供 **桌面 GUI 客户端**、**本机 Web 控制台**、**命令行（`pk`）** 与 **HTTP API**。基于分层架构与端口适配器模式构建，内置 SQLite 异步任务队列、Cron 定时调度、本地目录索引库、7-Zip 批量压缩自动上传以及多账号隔离能力。

---

## 核心特性

- **桌面 GUI 工作台（`pk gui` / `pikpak-gui`）**：基于 `pywebview` + `pystray` 封装，Fluent 浅/深双主题自适应，支持原生文件/目录选择弹窗与最小化到系统托盘后台运行。
- **本机 Web 控制台（`pk server serve`）**：纯 Python 服务端渲染（FastAPI + Jinja2 + HTMX + Alpine.js），内置文件浏览、作者库统计、云下载导入、7z 压缩与实时任务中心。
- **完整命令行（`pk` / `pikpak-automation`）**：覆盖登录、文件管理（路径/通配符/树形/查重/回收站）、云下载、分享、本地索引库与 Cron 调度，支持 `--json` 结构化输出。
- **SQLite 本地异步任务与 Cron**：持久化队列、进程重启恢复、失败重试、实时进度解析与取消；支持 UTC Cron 定时触发。
- **本地批量压缩流水线（7-Zip）**：按子项批量压缩（`7z`/`zip`、分卷、`7z t` 校验），自动衔接异步上传并按需清理源文件。
- **多账号隔离与最小 HTTP API**：通过 `--profile` 隔离 `PIKPAK_DIR` 凭证；提供带 `X-API-Key` 认证的 `/api/v1/jobs` 接口。

---

## 快速开始

### 环境要求

- **Python >= 3.13**
- 已安装官方 **PikPak CLI**（本项目核心云端能力依赖官方 `pikpak` 二进制，详见 [官方 CLI 参考](docs/pikpak-cli-reference.md)）
- 可选：本机安装 **7-Zip**（`7z`，用于本地批量压缩流水线）
- 支持 Windows / macOS / Linux

#### 安装官方 PikPak CLI

如果本机尚未安装 `pikpak`，请先按系统执行官方安装脚本：

```powershell
# Windows (PowerShell)
irm https://download.mypikpak.com/cli/install.ps1 | iex
```

```bash
# macOS / Linux
curl -fsSL https://download.mypikpak.com/cli/install.sh | bash

# 或使用 Homebrew
brew install pikcloud/tap/pikpak-cli
```

安装完成后验证：

```bash
pikpak version
```

> 若 `pikpak` 不在系统 `PATH` 中，可在 `.env` 中配置 `PIKPAK_AUTOMATION_PIKPAK_CLI_PATH`（默认安装路径通常为 `%USERPROFILE%\.pikpak\pikpak.exe` 或 `~/.local/bin/pikpak`）。

### 安装

```bash
# 克隆仓库并创建虚拟环境
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1

# 仅安装 CLI 与 Web 控制台
pip install -e .

# 安装含桌面 GUI（pywebview + pystray）
pip install -e ".[gui]"

# 安装开发与测试依赖
pip install -e ".[dev,gui]"
```

### 登录

```bash
pk login
pk status
```

首次登录需通过浏览器完成一次设备码授权；凭证由官方 CLI 托管，多账号可通过 `pk --profile work login` 隔离。

---

## 使用方式

### 1. 桌面 GUI（推荐日常使用）

```bash
pk gui
# 或直接启动无控制台入口（安装 gui 依赖后可用）
pikpak-gui
```

- 自动在 `127.0.0.1` 随机空闲端口启动内嵌 Web 服务与异步 Worker/Cron。
- 上传、下载、7z 压缩表单支持调用系统原生文件/目录选择对话框。
- 点击窗口关闭按钮时默认最小化到系统托盘，后台继续执行任务；从托盘菜单选择「退出应用」即可优雅停机。

### 2. 本机 Web 控制台

```bash
pk server serve
# 仅启动 Web UI，不启动内嵌 Worker 且不自动打开浏览器：
pk server serve --port 8765 --no-browser --no-worker
```

默认监听 `http://127.0.0.1:8765`，包含文件浏览（`/`）、作者库（`/library`）、云下载与批量导入（`/tasks`）、7z 压缩（`/compress`）、任务中心（`/jobs`）与账号诊断（`/settings`）。

### 3. 常用 CLI 示例

<details>
<summary>点击展开常用 CLI 命令（文件管理 / 云下载 / 本地索引 / 压缩 / 定时任务 / API）</summary>

#### 文件与目录操作
```bash
pk file ls
pk file tree /Bilibili --depth 2
pk file find "*.mp4"
pk file upload ./movie.mp4 -p <folderID> -w
pk file download <fileID> -o ./downloads/
pk file mkdir "Movies/2026" --parents
pk file trash ls
```

#### 本地索引库与作者归档（`/<平台>/<作者>/<视频>`）
```bash
pk catalog sync /Bilibili
pk catalog stats --by-folder --under /Bilibili --sort count --top 20
pk catalog search mp4 --under /Bilibili/某UP主
pk catalog dupes --under /Bilibili
pk catalog cleanup --under /Bilibili --min-height 720 --min-duration 60

# 云下载直接归档到作者目录，并按本地索引自动去重
pk task add <url> --to /YouTube/某频道 --skip-existing
pk task import links.txt --root /Bilibili --dry-run
pk task import links.txt --root /Bilibili --job
```

#### 本地 7z 批量压缩与自动上传
```bash
pk compress run ./raw_dir -o ./out_dir -t 7z -l 5 --ask-password
pk compress submit ./raw_dir -v 500m -p <folderID> --delete-source
```

> 安全提示：异步压缩任务与日志不保存密码，请通过 `PIKPAK_AUTOMATION_COMPRESS_PASSWORD` 环境变量提供。

#### 异步任务与 Cron 调度
```bash
pk job upload ./movie.mp4 -p <folderID>
pk job ls
pk job cron add daily-upload --cron "0 3 * * *" --kind upload --path ./movie.mp4 -p <folderID>
pk server worker --workers 2
```

#### 最小 HTTP API
```bash
export PIKPAK_AUTOMATION_API_KEY=change-me-to-a-strong-random-key
pk server api --host 127.0.0.1 --port 8000
curl -H "X-API-Key: change-me-to-a-strong-random-key" http://127.0.0.1:8000/api/v1/jobs
```

</details>

---

## 配置说明

默认配置即可开箱使用；如需自定义，可复制示例文件：

```bash
cp config/settings.example.yaml config/settings.yaml
cp .env.example .env
```

敏感配置（如 `PIKPAK_AUTOMATION_API_KEY`、`PIKPAK_AUTOMATION_COMPRESS_PASSWORD`）建议仅放在 `.env` 或环境变量中，勿提交至版本库。

---

## 打包为 Windows 独立可执行文件

```powershell
pip install pyinstaller
pyinstaller packaging/pikpak-gui.spec
```

构建产物位于 `dist/pikpak-gui/pikpak-gui.exe`（无黑框控制台模式，内含 Web 模板与静态资源）。

---

## 架构与开发

```text
入口层 (cli / api / web / gui) -> 业务服务层 (services) -> 适配层 (adapters) / 存储层 (storage) -> 核心层 (core)
```

- **任务调度层（`tasks/`）**：同时服务 CLI、API、Web 与桌面 GUI。
- **质量门禁**：

```bash
pytest
ruff check . && ruff format --check .
mypy
```

GitHub Actions（[.github/workflows/ci.yml](.github/workflows/ci.yml)）会在 push 与 PR 时自动运行测试、格式/类型检查以及 wheel/sdist 打包安装校验。

---

## 文档索引

- CLI 使用说明书：[docs/cli-guide.md](docs/cli-guide.md)
- 架构设计：[ARCHITECTURE.md](ARCHITECTURE.md)
- 项目知识库：[docs/project-knowledge-base.md](docs/project-knowledge-base.md)
- 云盘文件信息与存储方案：[docs/pikpak-file-knowledge-base.md](docs/pikpak-file-knowledge-base.md)
- 桌面 GUI 计划与交接报告：[docs/p7-task-plan.md](docs/p7-task-plan.md) · [docs/p7-task-report.md](docs/p7-task-report.md)
- 官方 CLI 参考：[docs/pikpak-cli-reference.md](docs/pikpak-cli-reference.md)

---

## 免责声明与开源协议

- 本项目为第三方自动化封装工具，依赖用户自行安装的官方 PikPak CLI 与合法账号凭证；请仅用于个人合法云端数据管理与备份，遵守相关服务条款与当地法律法规。
- 本项目基于 [MIT License](LICENSE) 开源。
