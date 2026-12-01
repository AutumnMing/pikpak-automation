# 架构设计文档

> 更新时间：2026-11-14
> 对应环境：Python 3.13、官方 PikPak CLI v0.6.0
> 本文描述当前已实现的架构。
> 相关文档：[README](README.md)、[项目知识库](docs/project-knowledge-base.md)、[P2 任务计划](docs/p2-task-plan.md)、[官方 CLI 参考](docs/pikpak-cli-reference.md)

## 一、设计总则

本项目遵循单向依赖、分层解耦、第三方可替换、核心逻辑可测试的原则。

核心设计决策：

1. **封装官方 CLI，而不是直接实现 PikPak HTTP API**
   - 复用官方 CLI 的登录、上传下载、云下载任务、分享等能力。
   - 代价是子进程开销、输出格式依赖，以及部分变更命令只返回纯文本。
2. **依赖方向严格单向**
   - 入口层依赖服务层，服务层依赖适配层/存储层，核心层不依赖业务模块。
3. **业务逻辑集中在服务层**
   - CLI、任务处理器、未来的 API 都只做参数转换和结果展示。
4. **持久化通过存储层隔离**
   - 业务代码不直接拼接 SQL，任务与调度统一通过 Repository 访问 SQLite。
5. **可测试性**
   - 适配层、服务层、任务层都可以通过 fake client / fake executor 进行单元测试。
   - 真实账号 E2E 作为人工验收，不作为默认自动化回归。

当前尚未实现的设计项：

- 统一异常层级与事件总线
- 存储层抽象接口（目前是具体 Repository 实现）
- 多账号 profile

## 二、分层架构

| 层 | 目录 | 当前状态 | 核心职责 |
|---|---|---|---|
| 入口层 | `cli/`、`api/` | 已实现 | 参数校验、调用服务、格式化输出 |
| 业务服务层 | `services/` | 已实现 | 业务规则与多模块编排 |
| 任务调度层 | `tasks/` | 已实现 | 持久化任务、Worker、重试、Cron |
| 适配与存储层 | `adapters/`、`storage/` | 已实现 | 官方 CLI 封装、SQLite 持久化 |
| 核心基础层 | `core/` | 部分实现 | 配置、日志 |

### 1. 入口层（Entry Layer）

**目录**：`cli/`、`api/`

已实现：

- `cli/main.py`：Typer 应用，包含 `login`、`status`、`ls`、`upload`、`download`、`mkdir`、`mv`、`cp`、`rm`
- 子应用：`task`、`share`、`jobs`、`cron`
- 顶层 `worker`：启动本地 Worker 并加载 Cron 调度
- 入口命令：`pk` 与 `pikpak-automation`
- `api/app.py`：FastAPI 应用工厂，lifespan 管理数据库
- `api/routes.py`：`/api/v1/jobs` 提交、查询、取消；`/health`
- `api/dependencies.py`：`X-API-Key` 校验与仓储依赖

边界：

- 允许：参数校验、调用服务、格式化输出、捕获异常并返回退出码
- 禁止：编写业务规则、直接拼接 SQL、直接操作官方 CLI 子进程

### 2. 业务服务层（Service Layer）

**目录**：`services/`

已实现：

- `auth.py`：设备码登录、会话状态机、登出
- `file_service.py`：文件浏览、目录操作、回收站
- `transfer_service.py`：上传、下载、直链、播放地址
- `cloud_task_service.py`：云下载任务
- `share_service.py`：分享与保存记录

边界：

- 允许：业务规则、多模块编排、调用适配层
- 禁止：处理 HTTP 请求、直接拼接 SQL、直接创建子进程

说明：

- 服务层不发布领域事件；当前没有事件总线。
- 服务层返回 Pydantic 模型或字典，不感知 CLI 输出格式。

### 3. 任务调度层（Task Layer）

**目录**：`tasks/`

已实现：

- `models.py`：`JobInfo`、`JobStatus`、`JobContext`、`JobHandler`、`ScheduleInfo`
- `manager.py`：`TaskManager`、Worker 循环、领取任务、重试、取消、恢复
- `handlers.py`：`upload`、`download` 内置处理器
- `scheduler.py`：`JobScheduler`、Cron 校验、APScheduler 集成

边界：

- 允许：任务状态流转、Worker 调度、Cron 触发
- 禁止：在任务层实现具体上传下载逻辑；处理器必须委托给服务层

说明：

- `pk job` 的提交/查询/取消是任务管理操作，直接使用 `JobRepository`。
- 任务执行通过 handler 调用 `TransferService`，不绕过服务层。

### 4. 适配与存储层（Adapter & Storage Layer）

**目录**：`adapters/`、`storage/`

适配层：

- `adapters/pikpak/executor.py`：`CommandExecutor`、`CommandStream`
- `adapters/pikpak/client.py`：`PikPakClient`、`PikPakError`
- `adapters/pikpak/models.py`：文件、任务、分享等 Pydantic 模型
- 外部边界是**官方 `pikpak` CLI**，不是 PikPak HTTP API

存储层：

- `storage/database.py`：SQLAlchemy 异步引擎、会话工厂、建表
- `storage/models.py`：`Job`、`Schedule` ORM 模型
- `storage/repository.py`：`JobRepository`，任务与调度仓储

边界：

- 允许：协议转换、数据模型转换、异常封装、底层技术实现
- 禁止：包含业务规则、跨域业务编排

说明：

- 存储层目前是具体实现，尚未定义 Repository Protocol。
- 数据库变更使用 `Base.metadata.create_all`，没有 Alembic 迁移。

### 5. 核心基础层（Core Layer）

**目录**：`core/`

已实现：

- `config.py`：pydantic-settings、YAML、`.env`、环境变量
- `logging.py`：loguru 控制台与文件日志，接管标准库 logging

未实现：

- `core/exceptions.py`：统一异常体系
- 事件总线

边界：

- 允许：通用配置、日志、基础工具
- 禁止：依赖业务层、包含业务逻辑

## 三、依赖调用规则

### 合法调用链路

```text
同步 CLI：
cli/ -> services/ -> adapters/pikpak/PikPakClient
     -> CommandExecutor -> 官方 pikpak CLI

异步任务提交：
cli/jobs -> storage/JobRepository -> SQLite

异步任务执行：
cli/worker -> tasks/TaskManager -> tasks/handlers
           -> services/TransferService -> PikPakClient -> 官方 CLI

Cron：
cli/cron -> storage/JobRepository(schedules) -> SQLite
cli/worker -> tasks/JobScheduler -> TaskManager.submit
           -> jobs -> Worker -> handlers -> services
```

### 禁止行为

1. 下层反向依赖上层，例如 `core` 导入 `services`。
2. 入口层直接操作 `PikPakClient`、`CommandExecutor` 或 SQLAlchemy。
3. 在适配层或入口层编写业务规则。
4. 任务处理器绕过服务层直接操作适配层。
5. 未来的 API 路由绕过服务层直接调用适配层。

### 已存在的例外

- `pk job`、`pk job cron` 的管理操作直接使用 `JobRepository`，因为它们属于任务层自身的状态管理，不涉及 PikPak 业务规则。
- `cli/worker` 直接组装 `TaskManager`、handlers 和 `JobScheduler`，这是入口层对任务层的组合，不包含业务逻辑。

## 四、核心模块设计

### 4.1 官方 CLI 适配层

`CommandExecutor`：

- 一次性命令使用 `subprocess.run`，流式命令使用 `Popen` + 双线程读取 stdout/stderr。
- `stdin=DEVNULL`，避免命令等待交互。
- 输出按 UTF-8 解码，`errors="replace"`。
- Windows 使用 `CREATE_NO_WINDOW`。
- 可执行文件解析顺序：显式参数 -> `PIKPAK_CLI_PATH` -> `PATH` -> `~/.pikpak/pikpak.exe`。
- 超时抛 `CommandTimeoutError`，携带部分输出。
- `CommandStream` 按 `\r` 与 `\n` 分行，兼容进度条回车刷新；`read_event(timeout)` 支持轮询取消，`ended` 表示流结束。

`PikPakClient`：

- `_json()`：追加 `-F json`，用于支持 JSON 输出的命令。
- `_run()`：用于 `download`、`play`、`auth logout` 等无 JSON 输出的命令。
- `_mutation()`：用于 `mkdir`、`mv`、`cp`、`rename`、`rm`、`star`、`unstar`、`task rm`、`share rm` 等变更命令。
  - 这些命令即使加 `-F json` 也可能只输出纯文本。
  - `_mutation()` 同时兼容 JSON 与纯文本，纯文本时返回 `{"status": "ok", "message": "..."}`。
- 错误映射为 `PikPakError`；认证类错误映射为 `PikPakAuthenticationError`。
- 根目录 ID 是空字符串 `""`。
- `upload_stream()` / `download_stream()`：返回 `CommandStream`，用于异步 Job 的实时进度。
- `progress.py`：解析官方 CLI 进度条（百分比、`Downloading/Uploading` 阶段提示），剥离 ANSI 控制序列。

### 4.2 登录与会话

- 登录使用 Device Flow，首次必须人工浏览器授权。
- 官方 CLI 负责持久化 OAuth 凭证到 `~/.pikpak/`，后续命令自动复用。
- `AuthService` 只管理待授权会话，不保存 access/refresh token。
- 会话状态：
  - `idle`
  - `pending`
  - `authorized`
  - `expired`
  - `failed`
  - `reauth_required`
- 待授权会话保存在进程内存中；进程重启后丢失，但已完成登录凭证不受影响。
- 凭证失效时标记 `reauth_required`，不会自动重新登录。
- 无人值守场景使用 `PIKPAK_TOKEN` 或 `pikpak auth token`。

### 4.3 存储层

表：

- `jobs`：本地异步任务
- `schedules`：Cron 调度配置

`Job` 关键字段：

- `id`、`kind`、`status`
- `payload`、`result`、`error`、`message`
- `progress`、`attempts`、`max_attempts`
- `created_at`、`updated_at`、`started_at`、`finished_at`

Job 状态机：

```text
pending -> running -> succeeded
pending -> cancelled
running -> cancelled
running -> pending    (失败重试, attempts < max_attempts)
running -> failed     (失败且 attempts >= max_attempts)
running -> pending    (Worker 重启, recover_running)
```

`JobRepository` 关键语义：

- `create`：创建 pending 任务
- `claim_next`：原子领取最早 pending 任务并置为 running
- `update_progress`：只更新 running 任务
- `mark_succeeded`：running -> succeeded；被取消后不会覆盖
- `mark_failed`：递增 attempts；未超过 max_attempts 时回到 pending
- `cancel`：pending/running -> cancelled
- `recover_running`：进程重启后 running -> pending

`Schedule` 关键字段：

- `id`、`kind`、`payload`、`cron`、`enabled`
- `created_at`、`updated_at`

### 4.4 任务层

`TaskManager`：

- `submit`、`get`、`list_jobs`、`cancel`
- `run_once`：处理当前所有 pending 任务后返回
- `run_forever`：启动多个 Worker 并阻塞到 `stop()`
- Worker 循环：领取任务 -> 执行 handler -> 更新状态
- 失败重试没有退避延迟，立即重新排队
- 取消是协作式的：后台协程每 0.5 秒检查取消标记，流式读取循环终止子进程
- 未知任务类型直接 failed，不重试

内置 handler：

- `upload`：通过 `asyncio.to_thread` 调用 `TransferService.upload_with_progress`
- `download`：通过 `asyncio.to_thread` 调用 `TransferService.download_with_progress`
- 进度来自官方 CLI 进度条：`adapters/pikpak/progress.py` 解析百分比，经线程安全队列回到事件循环
- 进度按 ≥1% 或 ≥1 秒节流写库，运行中最多 99%，100% 只在成功后写入
- 取消后 handler 返回 `{"cancelled": True}`，仓储状态保持 cancelled

`JobScheduler`：

- 基于 APScheduler `AsyncIOScheduler`
- 使用标准 5 段 Cron 表达式，时区固定 UTC
- `validate_cron` 在写入前校验表达式
- 触发时调用 `TaskManager.submit` 生成普通 Job
- 调度配置保存在 `schedules` 表
- `pk server worker` 启动时加载已启用的调度
- 新增/删除调度后需要重启 Worker；停机期间错过的触发不补跑
- `pk server worker --once` 不加载 Cron 调度

### 4.5 HTTP API

- `pk server api` 通过 uvicorn 启动 `create_app(settings)`，默认 `127.0.0.1:8000`
- 路由前缀 `/api/v1`，只做任务管理：
  - `POST /jobs`：提交 upload/download，返回 202
  - `GET /jobs`：按 `status`、`kind`、`limit` 列出
  - `GET /jobs/{id}`：查询状态与实时进度
  - `POST /jobs/{id}/cancel`：取消 pending/running；已结束返回 409
  - `GET /health`：公开
- 鉴权：`X-API-Key` 与 `Settings.api_key` 用 `secrets.compare_digest` 比较
- 未配置 `api_key` 时受保护接口返回 503，`pk server api` 拒绝启动
- API 直接使用 `JobRepository` 提交任务，执行仍由 Worker 完成
- 不做 HTTP 文件上传；不做文件、分享、传输接口

### 4.6 CLI 结构

- `pk` 与 `pikpak-automation` 指向 `pikpak_automation.cli.main:run`
- `run()` 先重配置非 TTY 输出为 UTF-8，再初始化日志，最后启动 Typer
- 子应用：
  - `task`：云下载任务
  - `share`：分享管理
  - `jobs`：本地异步任务
  - `cron`：Cron 定时任务
- 顶层 `api`：启动最小 HTTP API（需要 `api_key`）
- 错误处理统一走 `_command_errors()`：
  - 认证错误额外提示 `pk login`
  - 数据库错误、参数错误以退出码 1 返回
- `--json` 约定：
  - 顶层 `status/ls/upload/download/mkdir/mv/cp/rm`
  - `task/share/cron` 子命令
  - `jobs` 除 `watch` 外

### 4.7 配置与日志

配置：

- `Settings` 使用 pydantic-settings
- 优先级：初始化参数 > 环境变量 > `.env` > `config/settings.yaml`
- 环境变量前缀：`PIKPAK_AUTOMATION_`
- 默认数据库：`sqlite+aiosqlite:///data/pikpak.db`

日志：

- loguru 控制台 + `data/logs/app.log`
- 10MB 轮转，保留 7 天
- 标准库 logging 通过 `InterceptHandler` 转发到 loguru

## 五、核心执行流程

### 5.1 同步文件操作

1. 用户执行 `pk file ls`、`pk file upload`、`pk file download` 等命令。
2. 入口层校验参数，调用对应服务。
3. 服务通过 `PikPakClient` 组装官方 CLI 参数。
4. `CommandExecutor` 启动子进程，读取 JSON 或纯文本输出。
5. 适配层转换为 Pydantic 模型或字典。
6. 入口层格式化输出，返回退出码。

### 5.2 异步上传/下载 Job

1. `pk job upload` / `pk job download` 将任务写入 `jobs` 表，状态为 pending。
2. `pk server worker` 启动 `TaskManager`，创建 Worker 循环。
3. Worker 调用 `claim_next` 原子领取任务，状态变为 running。
4. 根据 `kind` 找到 handler，执行上传或下载。
5. handler 通过 `asyncio.to_thread` 调用流式 `TransferService`，消费 `CommandStream`。
6. 进度解析后节流写入 `jobs.progress`；取消标记触发子进程终止。
7. 成功后 `mark_succeeded`；失败按 `max_attempts` 重试或标记 failed。
8. 进程重启时 `recover_running` 把遗留 running 任务重新排队。

### 5.3 Cron 定时任务

1. `pk job cron add` 校验 Cron 表达式，将调度写入 `schedules` 表。
2. `pk server worker` 启动时读取所有 enabled 调度。
3. 为每个调度注册 APScheduler 任务，启动调度器。
4. 到点触发时调用 `TaskManager.submit`，生成 pending Job。
5. Worker 按普通异步任务流程执行。
6. 修改调度后需重启 Worker；停机期间错过的触发不补跑。

### 5.4 HTTP API 任务提交

1. 客户端带 `X-API-Key` 调用 `/api/v1/jobs`。
2. 依赖项校验 API Key 与请求体，失败返回 401/422。
3. 路由通过 `JobRepository.create` 写入 pending Job。
4. 客户端轮询 `GET /api/v1/jobs/{id}` 查看进度；取消走 `POST /jobs/{id}/cancel`。
5. Worker 按普通异步任务流程执行，API 不执行任务。

### 5.5 登录流程

1. `pk login` 调用 `AuthService.start_login`。
2. 官方 CLI 返回设备码、验证 URL、用户码。
3. 入口层展示授权信息，按 interval 轮询。
4. 用户完成浏览器授权后，官方 CLI 保存 OAuth 凭证。
5. `AuthService` 标记 authorized；后续命令直接复用凭证。

## 六、技术选型

| 技术组件 | 当前用途 | 说明 |
|---|---|---|
| 官方 PikPak CLI | 所有云端能力 | 通过子进程封装；不是直接 HTTP API |
| Pydantic v2 | 数据模型、配置、任务信息 | 统一校验与序列化 |
| Typer | CLI | 子命令、帮助、类型转换 |
| SQLAlchemy 2.x async | 任务与调度持久化 | 异步 ORM |
| aiosqlite | SQLite 异步驱动 | 默认本地数据库 |
| APScheduler | Cron 调度 | `AsyncIOScheduler` |
| loguru | 日志 | 控制台 + 文件轮转 |
| pydantic-settings | 配置 | YAML + 环境变量 |
| pytest / ruff / mypy | 质量保障 | 单元测试、lint、类型检查 |
| FastAPI / uvicorn | 最小 HTTP API | `pk server api` 启动，任务提交/查询/取消 |
| httpx | 预留 | 当前未用于 PikPak 调用；测试经 starlette TestClient 使用 |

## 七、扩展开发规范

### 新增业务命令

1. 适配层：在 `PikPakClient` 增加命令封装，区分 JSON、纯文本、流式输出。
2. 服务层：在 `services/` 增加业务方法。
3. 入口层：在 `cli/main.py` 增加 Typer 命令或子命令。
4. 测试：补服务与 CLI 测试。
5. 文档：更新 README 和项目知识库。

### 新增 Job handler

1. 在 `tasks/handlers.py` 实现 `JobHandler`。
2. 在 `build_builtin_handlers` 注册。
3. 校验 payload，明确进度和取消语义。
4. 补 handler、TaskManager 和 CLI 测试。

### 新增 Cron 调度类型

1. 确认 payload 能被现有 handler 消费。
2. 在 `pk job cron add` 增加参数或 payload 构造逻辑。
3. 使用 `validate_cron` 校验表达式。
4. 确认 Worker 启动加载逻辑无需修改。

### 新增存储模型/表

1. 在 `storage/models.py` 定义 ORM 模型。
2. 在 `JobRepository` 或新 Repository 中增加方法。
3. `Database.init` 会通过 `create_all` 创建新表。
4. 注意：没有 Alembic；已有数据库的结构变更需要手动迁移。

### 扩展 HTTP API

1. 路由放在 `api/routes.py`，按资源增加 `APIRouter`；需要拆文件时保持 `/api/v1` 前缀。
2. 通过 `Depends(get_repository)` 或服务依赖复用底层能力，禁止在路由中写业务逻辑。
3. 需要鉴权的路由挂在带 `Depends(require_api_key)` 的 router 下；公开接口单独声明。
4. 请求/响应模型放在 `api/schemas.py`，复用 `tasks/models.py` 的 `JobInfo`。
5. 不做 HTTP 文件上传；需要多 Worker 时，先补齐调度/登录会话的共享存储方案。

## 八、已知限制与技术债

- 进度解析依赖官方 CLI 文本进度条，CLI 升级改变模板时需要回归 `progress.py`。
- 取消为协作式，最长约 1 秒延迟；终止后不自动清理 `.part` 残留文件。
- HTTP API 未提供 TLS、限流和多用户；适合本机或反向代理后的内部调用。
- API 与 Worker 必须共用同一 SQLite 数据库；多 Worker 共享会话仍未设计。
- 登录的 pending 会话只存在内存中；已完成凭证由官方 CLI 持久化。
- 单账号：官方 CLI 凭证按操作系统用户隔离；多账号需要按 `PIKPAK_DIR` 做 profile。
- 文件 SQLite 已启用 WAL 模式与 5 秒 `busy_timeout`，并在建表时使用 `BEGIN IMMEDIATE` 避免多进程竞争；仍不建议极高并发多进程写同一库。
- 没有 Alembic 迁移；表结构变更需要手动处理。
- Cron 配置修改后需要重启 Worker；Cron 固定 UTC；停机期间错过的触发不补跑；已支持 `enable`/`disable` 与下次执行时间展示。
- 失败重试已支持指数退避（默认基数 2s、上限 60s，通过 `next_run_at` 调度；`run_once` 保持立即重试）。
- `run_once` 与 `run_forever` 不应同时使用。
- 统一异常层级、事件总线尚未实现。
- 存储层尚未抽象 Protocol；当前直接依赖具体 `JobRepository`。
- httpx 仅由测试中的 TestClient 间接使用，业务代码未直接调用。

## 九、模块文档索引

- [README](README.md)：功能状态、CLI 用法、后续计划
- [项目知识库](docs/project-knowledge-base.md)：实现细节、坑点、验收流程
- [P2 任务计划](docs/p2-task-plan.md)：细粒度进度与 HTTP API 的实现方案
- [官方 CLI 参考](docs/pikpak-cli-reference.md)：官方命令完整用法
- [适配层](src/pikpak_automation/adapters/pikpak/)
- [服务层](src/pikpak_automation/services/)
- [任务层](src/pikpak_automation/tasks/)
- [存储层](src/pikpak_automation/storage/)
- [核心层](src/pikpak_automation/core/)
- [CLI 入口](src/pikpak_automation/cli/main.py)
- [HTTP API](src/pikpak_automation/api/)


### Web UI 层（`src/pikpak_automation/web/`）

- 与 `cli/`、`api/` 平级，均依赖 `services/` 与 `storage/`。
- 基于 FastAPI + Jinja2 + HTMX + Pico.css，静态资源与模板随包分发，无前端构建步骤。
- 通过 `LocalOnlyMiddleware` 强制校验本机 `Host`（`127.0.0.1` / `localhost` / `[::1]`）及写请求的同源 `Origin`/`Referer`。
