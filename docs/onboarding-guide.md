# pikpak-automation 新人开发者学习指南

> 本文档面向刚接手或想学习本项目的开发者，采用**由浅入深**的路线，带你从零看懂项目定位、分层架构、核心技术栈、工程实践与日常开发流程。

---

## 第一阶段：快速建立全局认知（入门）

### 1. 这个项目解决什么问题？

`pikpak-automation` 是一个**本机 PikPak 网盘自动化工具**。它的核心设计哲学是：**不重复造轮子（不逆向 HTTP API），而是用 Python 封装官方 `pikpak` CLI 与本机 `7z` 工具**，在此之上补齐：

- 类型化的 Python 服务层与统一异常处理
- 本地异步任务队列（断点恢复、失败指数退避重试、取消、实时进度）
- Cron 定时调度与最小 HTTP API
- 多账号隔离（`--profile`）
- 本地 7-Zip 批量压缩 + 校验 + 自动上传流水线
- 云盘本地索引库（快速搜索、目录树、查重、URL 查重）

### 2. 第一天上手：跑通本地环境

```powershell
# 1. 激活虚拟环境后运行全量测试
pytest -q

# 2. 代码规范与类型检查
ruff check .
ruff format --check .
mypy

# 3. 查看 CLI 入口
pk --help
```

### 3. 目录结构与分层地图

项目采用标准的 `src` 布局，依赖方向严格**自上而下**，禁止逆向依赖：

```text
入口层 (cli / api)
   │
   ▼
任务调度层 (tasks) ──▶ 业务服务层 (services)
                          │
                          ▼
适配层 (adapters) ◀───────┴───────▶ 存储层 (storage)
   │                                   │
   ▼                                   ▼
外部进程 (pikpak.exe / 7z.exe)      SQLite (data/pikpak.db)
```

| 目录 | 职责 | 新人阅读建议 |
| --- | --- | --- |
| `core/` | 配置（`Settings`）与日志（`loguru`） | 最先看，理解配置如何加载 |
| `adapters/pikpak/` | 封装官方 `pikpak` CLI 的子进程执行与输出解析 | 理解“如何安全调用外部 CLI” |
| `adapters/sevenzip/` | 封装本机 `7z` 的压缩、`-bsp1` 进度解析与 `7z t` 校验 | 理解流式子进程与密码脱敏 |
| `services/` | 业务编排（登录、文件、传输、分享、云下载、压缩、索引） | 核心业务逻辑所在地 |
| `storage/` | SQLAlchemy 异步引擎、ORM 模型、`JobRepository`、`CatalogRepository` | 理解状态机与 SQLite FTS5 |
| `tasks/` | `TaskManager`、`JobScheduler`（Cron）、内置任务处理器 | 理解异步 Worker 与线程桥接 |
| `cli/` | 基于 Typer 的 `pk` 命令行入口 | 理解命令装配与统一错误输出 |
| `api/` | 基于 FastAPI 的最小 HTTP API | 理解依赖注入与 API Key 鉴权 |

---

## 第二阶段：基础工具链与语言特性（筑基）

在深入业务代码前，先掌握本项目高频使用的 5 个基础工具/库：

1. **Python 3.13 + 类型注解**
   - 项目全面使用现代类型语法（`str | None`、`list[str]`、泛型 `def _run_streaming[T](...)`）。
   - `mypy` 开启了 `check_untyped_defs = true` 和 `no_implicit_optional = true`，所有函数签名都应带完整类型。
2. **Pydantic v2 与 `pydantic-settings`**
   - 数据模型（`PikPakFile`、`JobInfo`、`CompressResult`）全部基于 `BaseModel`，自带校验与 `.model_dump()` JSON 序列化。
   - `Settings`（[config.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/core/config.py)）演示了多配置源优先级：`初始化参数 > 环境变量 (PIKPAK_AUTOMATION_*) > .env > config/settings.yaml`。
3. **Typer（CLI 框架）**
   - 通过 Python 类型注解 + `Annotated[..., typer.Option(...)]` 自动生成 `--help`、参数校验与子命令树（`pk job`、`pk job cron`、`pk compress`、`pk catalog` 等）。
4. **Ruff（Lint + Format）**
   - 替代传统的 flake8 + isort + black，一条命令完成代码风格检查与格式化。
5. **Pytest + `pytest-asyncio`**
   - `pyproject.toml` 配置了 `asyncio_mode = "auto"`，异步测试函数可直接 `async def test_...()` 运行。

---

## 第三阶段：核心工程模式与进阶技术（进阶）

当你开始修改或新增功能时，会遇到以下 6 个核心工程问题，项目里都有现成范式可参考：

### 1. 子进程执行与流式进度解析（`adapters/`）

- **一次性命令 vs 流式命令**：短命令用 `subprocess.run(..., capture_output=True)`；上传、下载、7z 压缩等长耗时命令用 `subprocess.Popen` + 双后台线程（`stdout` / `stderr`）按 `\r` 与 `\n` 切分输出，避免管道缓冲区写满死锁。
- **Windows 兼容**：使用 `CREATE_NO_WINDOW` 避免弹窗；非 TTY 管道下部分 CLI 会隐藏进度条，因此在 `executor.py` 中对需要进度条的命令使用 `pywinpty`（ConPTY）模拟伪终端。
- **安全规范**：`7z -p<密码>` 参数在日志与异常信息中必须通过 `_redact_args` 脱敏为 `-p***`，且绝不写入数据库。

### 2. 异步事件循环与阻塞线程的桥接（`tasks/handlers.py`）

- `TaskManager` 运行在 `asyncio` 事件循环中，而 `subprocess` 流式读取是阻塞 I/O。
- **标准解法**（见 `_run_streaming`）：
  1. 用 `asyncio.to_thread` 把阻塞调用放到工作线程。
  2. 工作线程通过 `loop.call_soon_threadsafe(queue.put_nowait, update)` 把进度投递回事件循环。
  3. 后台协程定期轮询 `context.cancelled()`，一旦取消则置位 `threading.Event`，由工作线程终止子进程。

### 3. SQLite 异步持久化与并发控制（`storage/`）

- **WAL 模式与锁等待**：文件数据库启用了 SQLite WAL 模式和 `busy_timeout`，`Database.init()` 使用 `BEGIN IMMEDIATE` 避免多进程同时建表竞争。
- **原子领取任务**：`JobRepository.claim_next()` 保证多个 Worker 并发时不会重复领取同一个 `pending` 任务。
- **冷热分离与全文检索（Catalog）**：`cloud_nodes` 存轻量目录树，`cloud_file_details` 存完整详情 JSON，配合 SQLite **FTS5** 虚拟表实现毫秒级本地文件名/路径检索。

### 4. 跨任务流水线与幂等重试（`compress -> upload`）

- **派生子任务**：`JobContext.submit_job()` 允许 `compress` 任务在全部压缩与 `7z t` 校验通过后，按压缩项派生独立的 `upload` 任务，使压缩与上传可以独立重试、独立取消。
- **跨 Job 状态传递**：开启 `--delete-source` 且启用上传时，源文件不会在压缩完立刻删除，而是把源路径放进派生 `upload` Job 的 `cleanup_paths` 中，等上传真正成功后才安全删除。
- **幂等重试**：压缩失败重试时，已生成的压缩包会自动跳过，未完成的半成品在失败或取消时会被清理。

### 5. 多账号隔离（`--profile`）

- 官方 `pikpak` CLI 通过 `PIKPAK_DIR` 环境变量决定凭证存放位置。
- 项目在构建 `CommandExecutor` 时，根据 `--profile` 或 `payload.profile` 动态注入 `PIKPAK_DIR=data/profiles/<name>`，从而实现命令行与异步 Worker 的多账号完全隔离。

### 6. 最小 HTTP API 与依赖注入（`api/`）

- 使用 FastAPI 的 `app.state` 托管数据库连接与仓储，通过 `Depends(require_api_key)` 实现 `X-API-Key` 鉴权（未配置 `api_key` 时受保护接口 fail-closed 返回 `503`）。

---

## 第四阶段：测试策略与 CI 规范（实战）

| 层级 | 测试替身 / 方式 | 关键注意事项 |
| --- | --- | --- |
| `adapters/` | `FakeExecutor` / mock `_spawn` | 验证命令参数拼接、错误码映射、密码脱敏 |
| `services/` | `MagicMock(spec=...)` | 验证业务编排逻辑与边界条件 |
| `tasks/` & `storage/` | **临时文件 SQLite** | 涉及取消或多线程测试时，避免 `:memory:` 因连接关闭丢失状态 |
| `cli/` | Typer `CliRunner` + `monkeypatch` | 提示信息（如密码输入）输出到 `stderr`（`err=True`），保证 `--json` 输出纯净 |
| `api/` | FastAPI `TestClient` | 覆盖 `202`/`401`/`404`/`409`/`422`/`503` |
| CI 流水线 | GitHub Actions（`.github/workflows/ci.yml`） | 每次 push/PR 自动跑 `pytest`、`ruff check`、`ruff format --check`、`mypy` 及 wheel 打包安装冒烟测试 |

---

## 第五阶段：推荐阅读顺序（按这个顺序读代码最快）

1. [config.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/core/config.py) — 了解所有配置项与环境变量
2. [main.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/cli/main.py) & [common.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/cli/common.py) — 了解 CLI 入口与依赖组装
3. [executor.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/adapters/pikpak/executor.py) & [runner.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/adapters/sevenzip/runner.py) — 了解子进程封装与流式读取
4. [transfer_service.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/services/transfer_service.py) & [compress_service.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/services/compress_service.py) — 了解业务服务编排
5. [manager.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/tasks/manager.py) & [handlers.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/tasks/handlers.py) — 了解异步 Worker 与跨线程进度/取消
6. [repository.py](file:///d:/coding/py_projects/pikpak-automation/src/pikpak_automation/storage/repository.py) — 了解任务状态机与 SQLite 持久化
7. [project-knowledge-base.md](file:///d:/coding/py_projects/pikpak-automation/docs/project-knowledge-base.md) — 作为日常开发的速查手册
