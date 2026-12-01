# pikpak-automation 项目知识库

> 更新时间：2026-11-14
> 适用环境：Python 3.13、官方 PikPak CLI v0.6.0
> 用途：后续开发会话的上下文入口。开始新功能前，先阅读 [README](../README.md) 和本文。
> 官方 CLI 的完整命令参考：[pikpak-cli-reference.md](pikpak-cli-reference.md)

## 目录

- [1. 项目定位与当前状态](#overview)
- [2. 代码地图](#code-map)
- [3. 调用链路与依赖方向](#architecture)
- [4. 关键设计](#design)
- [5. CLI 命令地图](#cli-map)
- [6. Job 状态机](#job-state)
- [7. 配置与环境变量](#config)
- [8. 测试与质量](#testing)
- [9. 真实 CLI 行为与坑点](#cli-gotchas)
- [10. 端到端验收流程](#e2e)
- [11. 已知限制与技术债](#limitations)
- [12. 开发约定](#conventions)
- [13. 相关文档](#docs)

<a id="overview"></a>
## 1. 项目定位与当前状态

`pikpak-automation` 是一个本机 PikPak 自动化工具，核心思路是**封装官方 `pikpak` CLI**，而不是直接实现 PikPak HTTP API。这样复用了官方 CLI 的登录、上传下载、云下载任务、分享等能力，同时用 Python 提供类型化接口、业务服务和本地异步任务。

### 已实现

- 官方 CLI 适配层：`CommandExecutor`、`PikPakClient`、Pydantic 数据模型
- 设备码登录：`AuthService`、`pk login`、`pk status`
- 文件操作：`ls`（含 `--short`/`--id-only`）、`find`、`tree`、`du`、`sync`、`upload`、`download`、`mkdir`（含 `--parents`）、`mv`、`cp`、`rm`（支持原生 ID、`/` 开头路径解析与通配符匹配）、`pk file trash ls/restore`
- 云下载任务：`pk task add/ls/get/watch/rm`
- 分享管理：`pk share create/ls/get/restore/rm/history`
- 本地异步任务：`pk job`、`pk server worker`
- SQLite 持久化、失败重试、取消、进程重启恢复
- Cron 定时任务：`pk job cron add/ls/rm`，Worker 启动时加载已启用调度
- 细粒度上传/下载进度：解析官方 CLI 进度条，实时写入 Job，取消时终止子进程
- 最小 HTTP API：`pk server api`，health + 任务提交/查询/取消（含 `upload`/`download`/`compress`/`catalog_sync`）+ `/api/v1/catalog/*` 本地索引查询，API Key 认证
- 多账号 profile：`pk --profile <name>`、`pk profile ls/rm`，通过 `PIKPAK_DIR` 隔离凭证（2026-11-29 已完成双账号真机隔离验收）
- 本地 7z 批量压缩流水线：`pk compress run/submit`，`7z t` 校验、派生上传与安全删源（2026-11-29 已完成压缩 + 上传真机端到端验收）
- 云盘本地索引库：`pk catalog sync/search/tree/show/check-url/dupes/stats`，冷热分离双表（`cloud_nodes` + `cloud_file_details`）+ SQLite FTS5 全文检索 + 指数退避重试
- 文件详情与重命名：`pk file get`（支持 `--raw`）与 `pk file rename`（支持 `/路径`）
- 真实异步上传/下载验收（2026-11-14）
- 配置、loguru 日志、pytest/ruff/mypy

### 规划中

- 启动 `pk server api` 进行真机 HTTP 接口端到端验收

### 当前基线

- 主分支提交：以 `git log --oneline -1` 为准
- 测试数量：243
- 代码质量：ruff、格式检查、mypy 全部通过
- P0 真实异步上传/下载验收已通过（2026-11-14）
- 详细路线图见 README 的 [后续计划](../README.md#roadmap)

<a id="code-map"></a>
## 2. 代码地图

| 路径 | 职责 |
|---|---|
| `src/pikpak_automation/adapters/pikpak/executor.py` | `CommandExecutor`、`CommandStream`、CLI 路径解析、超时与终止 |
| `src/pikpak_automation/adapters/pikpak/client.py` | `PikPakClient`、`PikPakError`、认证错误映射、JSON/纯文本兼容 |
| `src/pikpak_automation/adapters/pikpak/models.py` | 文件、任务、分享、上传结果等 Pydantic 模型 |
| `src/pikpak_automation/adapters/pikpak/progress.py` | 官方 CLI 进度条解析（百分比与阶段提示） |
| `src/pikpak_automation/adapters/sevenzip/runner.py` | `SevenZipRunner`、7z 定位、`-bsp1` 进度解析、取消清理与 `7z t` 校验 |
| `src/pikpak_automation/core/config.py` | `Settings`、YAML/环境变量加载、默认路径 |
| `src/pikpak_automation/core/logging.py` | loguru 配置、标准库 logging 转发 |
| `src/pikpak_automation/services/auth.py` | 登录会话状态机、Device Flow 轮询、登出 |
| `src/pikpak_automation/services/file_service.py` | 文件浏览、目录操作、回收站 |
| `src/pikpak_automation/services/transfer_service.py` | 上传、下载、直链、播放地址 |
| `src/pikpak_automation/services/cloud_task_service.py` | 云下载任务 |
| `src/pikpak_automation/services/share_service.py` | 分享与保存记录 |
| `src/pikpak_automation/services/compress_service.py` | 扫描第一层子项、命名跳过、批量压缩、校验与删源 |
| `src/pikpak_automation/services/catalog_service.py` | `ls --raw` BFS 遍历采集云端元数据、本地搜索与查重 |
| `src/pikpak_automation/storage/database.py` | SQLAlchemy 异步引擎、会话工厂、建表 |
| `src/pikpak_automation/storage/models.py` | `Job`、`Schedule`、`CloudFile`、`SyncRun` ORM 模型 |
| `src/pikpak_automation/storage/repository.py` | `JobRepository`，任务与 Cron 调度仓储 |
| `src/pikpak_automation/storage/catalog_repository.py` | `CatalogRepository`，云端文件索引批量 Upsert 与查询 |
| `src/pikpak_automation/tasks/models.py` | `JobInfo`、`JobStatus`、`JobContext`、`JobHandler`、`ScheduleInfo` |
| `src/pikpak_automation/tasks/manager.py` | `TaskManager`、Worker 循环、重试、取消 |
| `src/pikpak_automation/tasks/handlers.py` | upload/download/compress/catalog_sync 内置处理器 |
| `src/pikpak_automation/tasks/scheduler.py` | `JobScheduler`、Cron 校验、APScheduler 集成 |
| `src/pikpak_automation/cli/main.py` | `pk` Typer 根应用装配与入口 |
| `src/pikpak_automation/cli/common.py` | CLI 公共错误处理、工厂函数与仓储上下文 |
| `src/pikpak_automation/cli/commands/` | 按领域拆分的 CLI 命令模块（auth/files/task/share/jobs/cron/compress/catalog/profile/trash/runtime） |
| `src/pikpak_automation/api/app.py` | FastAPI 应用工厂与 lifespan |
| `src/pikpak_automation/api/routes.py` | `/api/v1/jobs` 提交、查询、取消路由 |
| `src/pikpak_automation/api/dependencies.py` | API Key 校验与任务仓储依赖 |
| `src/pikpak_automation/api/schemas.py` | API 请求/响应模型 |
| `tests/` | 单元测试与 CLI 测试 |
| `docs/pikpak-cli-reference.md` | 官方 CLI 完整用法 |
| `config/settings.example.yaml` | 应用配置模板 |

<a id="architecture"></a>
## 3. 调用链路与依赖方向

```text
CLI (cli/main.py)
  -> services/*
    -> adapters/pikpak/PikPakClient
      -> adapters/pikpak/CommandExecutor
        -> 官方 pikpak CLI

CLI jobs/worker
  -> tasks/TaskManager
    -> storage/JobRepository -> SQLite
    -> tasks/handlers
      -> services/TransferService
        -> PikPakClient

HTTP API (api/app.py)
  -> api/routes.py
    -> storage/JobRepository -> SQLite
```

API 只提交与查询任务；任务执行仍由 `pk server worker` 通过 `TaskManager` + handlers 完成。

依赖原则：

- CLI 不直接操作数据库、不直接调用 `PikPakClient`，统一通过 services 或 tasks。
- services 不感知 CLI 输出格式，返回 Pydantic 模型或字典。
- storage 只负责持久化，不包含业务规则。
- core 不依赖业务模块。
- 适配层负责第三方差异，业务层负责编排。

> 注：`pk job` 的提交/查询直接使用 `JobRepository`，因为这些是任务层的管理操作；任务执行通过 `TaskManager` + handlers 走 services。

<a id="design"></a>
## 4. 关键设计

### 4.1 官方 CLI 适配层

`CommandExecutor`：

- 使用 `subprocess.run` 执行一次性命令，`subprocess.Popen` + 双线程读取流式命令。
- `stdin=DEVNULL`，避免命令等待交互。
- 输出按 UTF-8 解码，`errors="replace"`。
- Windows 下使用 `CREATE_NO_WINDOW`。
- 可执行文件解析顺序：显式构造参数 -> `PIKPAK_CLI_PATH` -> `PATH` -> `~/.pikpak/pikpak.exe`。
- 超时抛 `CommandTimeoutError`，携带部分输出。
- `CommandStream` 暴露 `process`、`read_event(timeout)`、`ended`、`wait()`、`close()`，可终止子进程。
- 读取线程按 `\r` 和 `\n` 同时分行，兼容官方 CLI 进度条的回车刷新。
- `read_event(timeout)` 超时返回 `None`，调用方据此轮询取消标记；`ended` 为真表示流真正结束。

`PikPakClient`：

- `_json()`：追加 `-F json`，用于浏览、详情、上传、任务、分享等支持 JSON 的命令。
- `_run()`：用于 `download`、`play`、`auth logout` 等无 JSON 输出的命令。
- `_mutation()`：用于 `mkdir`、`mv`、`cp`、`rename`、`rm`、`star`、`unstar`、`task rm`、`share rm` 等变更命令。这些命令即使加 `-F json` 也可能只输出纯文本；`_mutation` 会返回 `{"status": "ok", "message": "..."}`。
- 错误映射：CLI 的错误 JSON 转为 `PikPakError`，认证类错误码转为 `PikPakAuthenticationError`。
- 根目录 ID 是空字符串 `""`。

### 4.2 登录与会话

- 登录方式：Device Flow；首次需要人工浏览器授权一次。
- 官方 CLI 负责保存 OAuth 凭证：`~/.pikpak/.credentials.json`；后续命令自动复用和刷新。
- `AuthService` 只管理**待授权会话**，不保存 access/refresh token。
- 会话状态：
  - `idle`
  - `pending`
  - `authorized`
  - `expired`
  - `failed`
  - `reauth_required`
- 待授权会话保存在进程内存中；进程重启会丢失，但已完成的登录凭证不受影响。
- `AuthService` 提供 `start_login`、`poll_login`、`get_status`、`ensure_authenticated`、`cancel_login`、`logout`。
- `pk login` 打印授权 URL、用户码、到期时间，并按 `interval` 轮询；Ctrl+C 取消。
- 凭证失效时标记 `reauth_required`；不会自动重新登录（需要人工或 PAT）。
- 无人值守场景可使用 `PIKPAK_TOKEN` 或 `pikpak auth token`。

### 4.3 业务服务

| 服务 | 主要方法 |
|---|---|
| `AuthService` | `start_login`、`poll_login`、`get_status`、`ensure_authenticated`、`cancel_login`、`logout` |
| `FileService` | `list_files`、`iter_files`、`get_file`、`create_folder`、`move`、`copy`、`rename`、`delete`、`star`、`unstar`、`list_trash`、`restore_trash` |
| `TransferService` | `upload`、`download`、`upload_with_progress`、`download_with_progress`、`download_urls`、`play_url` |
| `CloudTaskService` | `add`、`list_tasks`、`iter_tasks`、`get`、`delete`、`watch` |
| `ShareService` | `create`、`list_shares`、`get`、`restore`、`delete`、`history` |

### 4.4 存储层

- 使用 SQLAlchemy 2.x async + `aiosqlite`。
- 默认数据库：`sqlite+aiosqlite:///data/pikpak.db`。
- 内存测试使用 `sqlite+aiosqlite:///:memory:` + `StaticPool`。
- `Database.init()` 使用 `Base.metadata.create_all` 建表；**没有 Alembic 迁移**，修改表结构时需要手动处理。
- `Job` 关键字段：
  - `id`、`kind`、`status`
  - `payload`、`result`、`error`、`message`
  - `progress`、`attempts`、`max_attempts`
  - `created_at`、`updated_at`、`started_at`、`finished_at`
- `JobRepository` 关键语义：
  - `create`：创建 pending 任务
  - `claim_next`：原子领取最早 pending 任务并置为 running
  - `update_progress`：只更新 running 任务
  - `mark_succeeded`：running -> succeeded；如果已被取消则不会覆盖
  - `mark_failed`：递增 attempts；未超过 max_attempts 时回到 pending，否则 failed
  - `cancel`：pending/running -> cancelled；已结束任务返回 False
  - `recover_running`：进程重启后 running -> pending

### 4.5 任务层

`TaskManager`：

- `submit`、`get`、`list_jobs`、`cancel`
- `run_once`：处理当前所有 pending 任务后返回；会先恢复 running 任务
- `run_forever`：启动多个 Worker 并阻塞，`stop()` 后取消 Worker
- 每个 Worker 循环领取任务，执行 handler，更新状态
- 失败重试没有退避延迟，会立即重新排队
- 取消是尽力而为：handler 在 `asyncio.to_thread` 中执行阻塞 CLI 调用时无法中断；取消后结果会被丢弃，下次启动通过 `recover_running` 恢复
- 未知任务类型直接标记 failed，不重试

内置 handlers：

- `upload` payload：`path`、`parent_id`、`name`、`parallel`、`part_size`
- `download` payload：`file_id`、`output`、`parallel`
- 通过 `asyncio.to_thread` 调用同步的 `TransferService`
- 使用 `upload_with_progress` / `download_with_progress` 读取 `CommandStream`：
  - `adapters/pikpak/progress.py` 解析百分比与阶段提示
  - 进度经线程安全队列回到事件循环，按 ≥1% 或 ≥1 秒节流写库
  - 运行中最多写 99%，100% 只在成功后写入
  - 后台协程每 0.5 秒检查 `cancelled()`，置位 `threading.Event` 后由服务终止子进程
  - 取消后 handler 返回 `{"cancelled": True}`；仓储已把状态置为 cancelled，`mark_succeeded` 不会覆盖
- 失败仍按原有重试机制处理，`error` 字段保留 CLI 输出

`JobScheduler`：

- 基于 APScheduler `AsyncIOScheduler`
- `add_cron_job` 使用标准 5 段 Cron 表达式，时区固定 UTC
- `validate_cron` 在写入前校验表达式
- 触发时调用 `TaskManager.submit` 生成普通 Job
- 调度配置持久化在 SQLite `schedules` 表
- `pk job cron add/ls/rm` 管理配置；`pk server worker` 启动时加载已启用的调度
- 新增或删除调度后需要重启 Worker 才会生效
- `pk server worker --once` 不加载 Cron 调度

### 4.6 CLI 结构

- `pk` 和 `pikpak-automation` 两个入口指向 `pikpak_automation.cli.main:run`。
- `run()` 会先把非 TTY 输出重配置为 UTF-8，再初始化日志，最后启动 Typer。
- 子应用：
  - `task`：云下载任务
  - `share`：分享管理
  - `jobs`：本地异步任务
  - `cron`：Cron 定时任务
- 顶层 `worker`：启动本地 Worker，并加载已启用的 Cron 调度。
- 错误统一走 `_command_errors()`：鉴权错误额外提示 `pk login`；数据库错误和参数错误以退出码 1 返回。
- `--json` 约定：`status/ls/upload/download/mkdir/mv/cp/rm` 支持；`task/share/cron` 子命令支持；`jobs` 除 `watch` 外支持。

### 4.7 配置与日志

- `Settings` 使用 pydantic-settings。
- 配置源优先级：初始化参数 > 环境变量 > `.env` > `config/settings.yaml`。
- 环境变量前缀：`PIKPAK_AUTOMATION_`。
- 配置文件路径可用 `PIKPAK_AUTOMATION_CONFIG` 覆盖，默认 `config/settings.yaml`。
- 日志使用 loguru；标准库 logging 通过 `InterceptHandler` 转发。
- 控制台 + `data/logs/app.log`，10MB 轮转，保留 7 天。
- `data/` 和 `downloads/` 已加入 `.gitignore`。

### 4.8 最小 HTTP API

- `pk server api [--host] [--port]` 用 uvicorn 启动 `api.create_app(settings)`，默认 `127.0.0.1:8000`。
- 路由前缀 `/api/v1`，只操作任务：
  - `POST /jobs`：提交 upload/download，返回 202 + `JobInfo`
  - `GET /jobs`：按 `status`、`kind`、`limit` 列出
  - `GET /jobs/{id}`：查询状态与实时进度
  - `POST /jobs/{id}/cancel`：取消 pending/running；已结束返回 409
  - `GET /health`：公开，不返回账号或任务信息
- 鉴权：`X-API-Key` 与 `Settings.api_key` 用 `secrets.compare_digest` 比较。
- 未配置 `api_key` 时受保护接口返回 503，`pk server api` 拒绝启动，属于失败关闭。
- 数据库随 lifespan 初始化与释放；API 不执行任务，任务仍由 `pk server worker` 消费。
- 不做 HTTP 文件上传；`payload.path` 是 Worker 所在机器的本地路径。
- 路由通过 `JobRepository` 提交/查询，与 `pk job` 的管理语义一致。

<a id="cli-map"></a>
## 5. CLI 命令地图

| 命令 | 子命令 | 说明 |
|---|---|---|
| `pk login` | - | 设备码登录 |
| `pk status` | - | 登录状态与账号信息 |
| `pk file ls` | - | 列目录 |
| `pk file upload` | - | 上传 |
| `pk file download` | - | 下载 |
| `pk file mkdir` | - | 创建文件夹 |
| `pk file mv` | - | 移动 |
| `pk file cp` | - | 复制 |
| `pk file rm` | - | 移入回收站 |
| `pk task` | `add/ls/get/watch/rm` | 云下载任务 |
| `pk share` | `create/ls/get/restore/rm/history` | 分享管理 |
| `pk job` | `upload/download/ls/get/cancel/watch` | 本地异步任务 |
| `pk job cron` | `add/ls/rm` | Cron 定时任务 |
| `pk server worker` | - | 启动 Worker 和 Cron 调度，支持 `--workers/--once/--poll-interval` |
| `pk server api` | - | 启动最小 HTTP API，支持 `--host/--port` |

<a id="job-state"></a>
## 6. Job 状态机

```text
pending -> running -> succeeded
pending -> cancelled
running -> cancelled
running -> pending    (失败重试, attempts < max_attempts)
running -> failed     (失败且 attempts >= max_attempts)
running -> pending    (Worker 重启, recover_running)
```

注意事项：

- `mark_succeeded` 和 `update_progress` 只更新 running 任务，避免取消后又被覆盖。
- `claim_next` 使用 `UPDATE ... WHERE id = (SELECT ... LIMIT 1) RETURNING`，在 SQLite 上原子领取。
- `run_once` 会调用 `recover_running`，不要和正在运行的 Worker 同时使用。
- 失败重试立即执行，没有指数退避。

<a id="config"></a>
## 7. 配置与环境变量

`Settings` 默认值：

| 字段 | 默认值 | 说明 |
|---|---|---|
| `app_name` | `pikpak-automation` | 应用名 |
| `data_dir` | `data` | 运行时数据目录 |
| `log_dir` | `data/logs` | 日志目录 |
| `log_level` | `INFO` | 日志级别 |
| `database_url` | `sqlite+aiosqlite:///data/pikpak.db` | 任务数据库 |
| `pikpak_cli_path` | `None` | 官方 CLI 路径 |
| `pikpak_timeout` | `60` | 单次命令超时秒数 |
| `api_host` | `127.0.0.1` | `pk server api` 绑定地址 |
| `api_port` | `8000` | `pk server api` 监听端口 |
| `api_key` | `None` | HTTP API 的 `X-API-Key`；未设置时 API 拒绝服务 |
| `worker_concurrency` | `2` | Worker 默认并发数 |
| `profiles_dir` | `None` | 多账号 profile 根目录，未设置时为 `<data_dir>/profiles` |
| `default_profile` | `None` | 默认使用的账号 profile 名称（未传 `--profile` 时回退） |
| `sevenzip_path` | `None` | 本机 `7z` 可执行文件路径，未设置时自动探测 |
| `compress_format` | `7z` | 默认压缩格式（`7z` 或 `zip`） |
| `compress_level` | `5` | 默认压缩级别（`0-9`） |
| `compress_volume_size` | `None` | 默认分卷大小（如 `500m`） |
| `compress_password` | `None` | 默认压缩密码（**不写入 Job payload 与日志**） |
| `compress_delete_source` | `False` | 校验及上传成功后是否默认删除源文件 |

> 配置建议：普通默认值可放在 `config/settings.yaml`（或通过 `PIKPAK_AUTOMATION_CONFIG` 指定路径）；`api_key`、`compress_password` 等敏感字段建议放在 `.env` 或环境变量（`PIKPAK_AUTOMATION_API_KEY`、`PIKPAK_AUTOMATION_COMPRESS_PASSWORD`），避免明文写入 YAML。

环境变量示例：

```text
PIKPAK_AUTOMATION_PIKPAK_CLI_PATH=C:\Users\you\.pikpak\pikpak.exe
PIKPAK_AUTOMATION_LOG_LEVEL=DEBUG
PIKPAK_AUTOMATION_DATABASE_URL=sqlite+aiosqlite:///data/pikpak.db
```

官方 CLI 自己的环境变量（`PIKPAK_TOKEN`、`PIKPAK_DIR` 等）与项目配置前缀不同，详见官方 CLI 参考文档。

<a id="testing"></a>
## 8. 测试与质量

当前测试：243 个，全部通过。

运行方式：

```bash
pytest -q
```

```bash
ruff check . && ruff format --check .
```

```bash
mypy
```

测试策略：

- 适配层：`FakeExecutor` 记录命令参数并返回预设 `CommandResult`
- 服务层：`MagicMock(spec=PikPakClient)` 验证参数与返回值
- CLI：Typer `CliRunner` + 打补丁的 `_build_client` / `_build_auth_service` / `get_settings`
- 存储与任务：`unittest.IsolatedAsyncioTestCase`，使用临时文件 SQLite；内存 SQLite 仅用于简单存储测试
- HTTP API：`fastapi.testclient.TestClient`（会运行 lifespan）+ 临时文件 SQLite，覆盖鉴权与 404/409/422
- 流式传输：`FakeStream` 按预设事件逐条返回，验证进度、取消与失败
- 真实 CLI 测试：`RealCliTests` 只验证版本；完整 E2E 使用本地脚本，不进入提交

注意：

- 不要 mock 掉真实 CLI 的全部行为来替代 E2E；关键链路需要真实账号验收。
- 取消 Worker 的测试使用文件 SQLite，避免 `StaticPool` 连接被取消后得到空内存库。

<a id="cli-gotchas"></a>
## 9. 真实 CLI 行为与坑点

1. **变更命令忽略 `-F json`**
   `mkdir`、`mv`、`cp`、`rename`、`rm`、`star`、`unstar`、`task rm`、`share rm` 即使加 `-F json`，也可能只输出 `Copied`、`Move-to-trash request accepted ...` 等纯文本。`PikPakClient._mutation()` 必须兼容 JSON 与纯文本。

2. **根目录 ID 是空字符串**
   不是 `/`、`/root` 或 `0`。

3. **`auth status` 未登录时退出码为 0**
   返回 `{"logged_in": false}`，不是错误。

4. **任务列表字段**
   `task ls` 的 `status` 是首字母大写（如 `Running`、`Complete`）；`name` 会被截断到 30 个字符。匹配任务要用 `id`，不要用 `name`。

5. **任务详情的 status 可能包含阶段**
   实测 `task get` 可能返回 `Complete (PHASE_TYPE_COMPLETE)`，模型按字符串保留。

6. **回收站 `delete_time`**
   是服务端计划永久删除的时间，不是移入回收站的时间。

7. **分享创建密码参数**
   `-p` 是自定义提取码，`-P` 是随机提取码；`share get/restore` 的 `-p` 是提取密码。

8. **下载连接限制**
   出现 `503` 通常是 PikPak 连接数限制，降低 `--parallel` 或稍后重试。

9. **没有永久删除、搜索、`url` 命令**
   回收站只能恢复；没有永久删除/清空；没有 `search`；链接通过 `download --url-only`、`play --url-only`、`get --url-type` 获取。

10. **`pikpak` 与 `pk` 不是同一个命令**
    官方命令是 `pikpak`；项目命令是 `pk` / `pikpak-automation`。

11. **Windows 管道中文乱码**
    CLI 的 `run()` 对非 TTY 输出强制 UTF-8。若通过其他入口调用，注意编码。

<a id="e2e"></a>
## 10. 端到端验收流程

真实账号验收需要人工完成一次 Device Flow 授权。

推荐步骤：

1. `pk login`，在浏览器完成授权。
2. `pk status` 确认 `logged_in=true`。
3. 创建两个临时目录：`pk file mkdir pk-e2e-<时间戳>-a`、`-b`。
4. 上传两个内容不同的临时文件到目录 A：`pk file upload <file> -p <folderID> -w`。
5. `pk file ls <folderA> --type file --json` 确认文件。
6. 下载其中一个文件并比较内容：`pk file download <fileID> -o <path>`。
7. `pk file cp <fileA> <folderB>`，`pk file mv <fileB> <folderB>`，确认两个目录的文件分布。
8. `pk file rm <fileIDs...>`，再 `pk file rm <folderA> <folderB>` 清理测试目录。
9. 确认根目录没有 `pk-e2e-*` 残留。

本地已有验收脚本：

- `data/e2e_verify.py`：同步命令 E2E
- `data/jobs_e2e_verify.py`：P0 异步上传/下载 E2E

两个脚本都位于被忽略的 `data/` 目录，失败时会尽力把测试目录移入回收站。

P0 异步验收结果（2026-11-14）：

- 上传 Job 从 pending 进入 succeeded，返回云端 `file_id`
- 下载 Job 从 pending 进入 succeeded，返回本地路径
- 下载文件 SHA-256 与源文件一致
- 测试文件与目录已移入回收站，根目录无残留
- 本地 `data/pikpak.db` 中保留了两条 succeeded 测试 Job，可按需清理

P2 真机验收结果（2026-11-27）：

- 异步上传（10 MB）与下载（SHA-256 一致）均从 `pending` 进入 `succeeded`
- 运行中 `pk job cancel` 成功终止 `pikpak.exe` 子进程，任务保持 `cancelled`
- 无效 `file_id` 按 `--max-attempts 2` 重试后进入 `failed` 并保留 `error`
- `pk server api` 联调：`/health` 200、鉴权 401、提交 202、已结束取消 409 均符合预期
- 真机进度说明：`upload_stream` / `download_stream` 通过 `execute_stream(..., pty=True)` 使用伪终端（Windows `pywinpty` ConPTY / Unix `pty`），已实测可实时采集官方 `pikpak.exe v0.6.0` 进度条百分比；测试目录已移入回收站

真实验收注意：

- 不要在仓库中保存账号、邮箱、设备码、token 或凭证文件。
- 测试数据只删除自己创建的目录和文件。
- 官方 CLI 不能永久删除，测试目录会进入回收站，等待服务端清理。
- 首次验收曾发现“变更命令只输出纯文本”的兼容性问题，修复后已加入单元测试。

<a id="limitations"></a>
## 11. 已知限制与技术债

- 进度解析依赖官方 CLI 的文本进度条；CLI 升级若改变模板需要回归 `progress.py`。
- 取消是协作式的，最长约 1 秒延迟；被终止的子进程不会自动清理 `.part` 残留文件。
- API 未做 TLS 与限流；默认只适合本机或反向代理后的内部调用。
- 取消操作无法中断 `asyncio.to_thread` 之外的阻塞代码；终止由流式读取循环完成。
- 登录的 pending 会话只存在内存中；进程重启后需要重新发起，但已完成凭证不受影响。
- 单账号：官方 CLI 凭证按操作系统用户隔离；多账号需要按 `PIKPAK_DIR` 做 profile。
- 文件 SQLite 已启用 WAL 模式与 5 秒 `busy_timeout`，`Database.init()` 使用 `BEGIN IMMEDIATE` 避免多进程并发建表竞争。
- 没有 Alembic 迁移；表结构变更需要手动迁移或重建数据库。
- Cron 配置修改后需要重启 `pk server worker` 才会生效；已支持 `enable`/`disable` 与下次执行时间展示。
- Cron 表达式固定使用 UTC，暂不支持按调度指定时区。
- Worker 停机期间错过的 Cron 触发不会补跑，只会在下一个匹配时间执行。
- 失败重试已支持指数退避（默认基数 2s、上限 60s，`run_once` 保持立即重试）。
- 测试主要使用 fake，真实 E2E 不是自动化回归测试的一部分。
- `run_once` 与 `run_forever` 不应同时使用。
- 7-Zip 密码通过 `-p` 参数传入子进程（7z 无 stdin 读密码选项），同机其他进程可在进程命令行中看到；数据库与日志中已做脱敏/不落盘处理。

<a id="conventions"></a>
## 12. 开发约定

- Python >= 3.13，src 布局。
- 数据模型使用 Pydantic v2；数据库使用 SQLAlchemy 2.x async + `aiosqlite`。
- CLI 使用 Typer；日志使用 loguru。
- 代码标识符使用英文；代码注释使用中文，标点使用英文半角（遵循用户全局 `CLAUDE.md`）。
- 新增功能的基本步骤：
  1. 适配层：在 `PikPakClient` 增加命令封装（注意 JSON/纯文本差异）
  2. 服务层：在对应 `services/*.py` 增加业务方法
  3. 入口层：在 `cli/main.py` 增加 Typer 子命令
  4. 测试：补服务与 CLI 测试
  5. 文档：更新 README / 本知识库
- 新增 Job handler：
  1. 在 `tasks/handlers.py` 实现 `JobHandler`
  2. 在 `build_builtin_handlers` 注册
  3. 校验 payload，明确进度与取消语义
  4. 补 handler、TaskManager 和 CLI 测试
- 提交前保持 `pytest -q`、`ruff check .`、`ruff format --check .`、`mypy` 全绿。
- 不要提交 `data/`、`.env`、`downloads/`、`~/.pikpak` 下的凭证、SQLite 数据库或验收临时文件。

<a id="docs"></a>
## 13. 相关文档

- [README](../README.md)：功能状态、CLI 用法、后续计划
- [P2 任务计划](p2-task-plan.md)：细粒度进度与 HTTP API 的方案和验收
- [官方 CLI 完整用法](pikpak-cli-reference.md)
- [架构设计](../ARCHITECTURE.md)
- [配置模板](../config/settings.example.yaml)
