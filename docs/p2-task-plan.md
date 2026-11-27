# P2 任务计划

> 更新时间：2026-11-27
> 对应路线图：[README 后续计划](../README.md#roadmap)
> 状态：两项 P2 任务均已实现，单元测试与静态检查通过；真机验收已于 2026-11-27 通过（详见文末实测记录）。

## 目标

P2 包含两项任务，均不改变现有 CLI 命令的默认行为：

1. **细粒度上传/下载进度**：异步 Job 通过 `CommandStream` 读取官方 CLI 的实时输出，把百分比写入 `Job.progress`；失败与取消状态保持可观测。
2. **最小 HTTP API**：提供 health、任务提交/查询/取消；API Key 认证，默认只绑定 `127.0.0.1`，不做 HTTP 文件上传。

## P2-1 细粒度上传/下载进度

### 现状与缺口

- `CommandExecutor.execute_stream` 已有 `CommandStream`，但按 `\n` 分行；官方 CLI 的进度条使用 `\r` 回车刷新，现有实现拿不到中间进度。
- `upload`/`download` handler 先写 5%，完成后写 100%，中间过程不可见。
- 取消只能在任务开始前判断；运行中的阻塞 CLI 调用无法中断。

### 实现方案

| 层次 | 变更 |
|---|---|
| 适配层 | `CommandStream._pump` 同时按 `\r`/`\n` 分行；新增 `read_event(timeout)` 与 `ended`，支持轮询取消 |
| 适配层 | 新增 `progress.py`：解析进度条百分比与 `Downloading/Uploading ...` 阶段提示 |
| 适配层 | `PikPakClient.upload_stream` / `download_stream`；`parse_upload_result`、`error_from_output` |
| 服务层 | `TransferService.upload_with_progress` / `download_with_progress`：消费命令流、节流上报、取消时终止子进程 |
| 任务层 | handler 用 `asyncio.to_thread` 执行流式调用；进度经线程安全队列回到事件循环；后台协程轮询 `cancelled()` 并置位 `threading.Event` |
| 存储层 | `update_progress` 只更新 running；`TaskManager` 保证进度单调不回退 |

### 关键约定

- 运行中进度最多上报 99%，100% 只在任务成功时写入。
- 进度变化 ≥ 1% 才写库；百分比不变时最多每秒写一次。
- 取消延迟 ≤ 约 1 秒：0.5 秒轮询取消标记 + 0.5 秒流读取超时。
- 失败保留 `error` 字段并进入既有重试流程；取消后 `mark_succeeded` 不会覆盖 cancelled 状态。
- 取消是协作式的：终止 CLI 子进程后，按现有恢复语义处理残留状态。

### 验收

- 单元测试覆盖：`\r` 分行、`read_event` 超时、进度解析、流式成功/失败/取消、handler 进度与取消。
- 真实 E2E（待人工执行）：`pk jobs upload <大文件>` 后 `pk jobs watch <id>`，应看到连续变化的百分比；`pk jobs cancel <id>` 后状态为 cancelled，且 CLI 子进程退出。

## P2-2 最小 HTTP API

### 范围

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查，不需要 API Key |
| POST | `/api/v1/jobs` | 提交 upload/download 任务，返回 202 + Job |
| GET | `/api/v1/jobs` | 按 status/kind/limit 列出任务 |
| GET | `/api/v1/jobs/{id}` | 查询单个任务状态与进度 |
| POST | `/api/v1/jobs/{id}/cancel` | 取消 pending/running 任务；已结束返回 409 |

明确不做：HTTP 文件上传、文件/分享/传输接口、Web UI、多 Worker 共享会话。

### 实现方案

| 层次 | 变更 |
|---|---|
| 配置 | `Settings.api_key`，环境变量 `PIKPAK_AUTOMATION_API_KEY` |
| API | `api/app.py` 应用工厂 + lifespan 管理数据库；`api/routes.py` 任务路由；`api/dependencies.py` API Key 校验与仓储依赖；`api/schemas.py` 请求/响应模型 |
| 入口 | `pk api [--host] [--port]`，默认读取 `api_host`/`api_port` |
| 测试 | `tests/test_api.py` 覆盖鉴权、提交、查询、过滤、取消、404/409/422、未配置 Key 时失败关闭 |

### 安全约定

- 所有 `/api/v1/*` 路由要求 `X-API-Key`，使用 `secrets.compare_digest` 比较。
- 未配置 `api_key` 时受保护接口返回 503，`pk api` 拒绝启动；不会以无鉴权方式放行。
- 默认绑定 `127.0.0.1`；`/health` 不返回任何账号或任务信息。
- API 只提交任务，不接收文件；文件路径是服务端本地路径，需调用方与 Worker 同机。

## 验证命令

```bash
pytest -q
```

```bash
ruff check . && ruff format --check . && mypy
```

手动验证 API：

```bash
PIKPAK_AUTOMATION_API_KEY=dev-secret pk api --port 8000
```

```bash
curl -H "X-API-Key: dev-secret" http://127.0.0.1:8000/api/v1/jobs
```

## 后续事项

- 真实云端进度字形的最终确认（不同 CLI 版本可能调整进度条模板）。
- 如需远程调用方，再评估 TLS、反向代理与多 Worker 共享数据库/登录会话。

## 真机验收记录（2026-11-27）

通过本地脚本 `data/p2_e2e_verify.py` 在隔离测试目录与独立临时 SQLite 库完成全部 5 项联调验收：

1. **异步上传**：10 MB 随机文件从 `pending` 进入 `succeeded`（`0.0 -> 1.0`）。
2. **异步下载与哈希校验**：下载完成且 SHA-256 与源文件一致（`0.0 -> 1.0`）。
3. **运行中取消与子进程终止**：下载 469.44 MB 既有文件进入 `running` 后执行 `pk jobs cancel`，状态保持 `cancelled`，`pikpak.exe` 子进程退出无新增残留。
4. **失败重试与错误保留**：无效 `file_id` 重试 `2/2` 次后进入 `failed`，保留官方 CLI 错误输出。
5. **最小 HTTP API 联调**：`/health` 返回 200，无/错 `X-API-Key` 返回 401，`POST /api/v1/jobs` 返回 202，任务 `succeeded` 后再次 `/cancel` 返回 409。

### 真机发现的限制

- **官方 CLI 非 TTY 管道静默进度条（已于 2026-11-27 解决）**：已将 `CommandExecutor.execute_stream(..., pty=True)` 升级为伪终端（Windows 使用 `pywinpty` ConPTY，Unix 使用 `pty`），并在 `PikPakClient.upload_stream` / `download_stream` 启用；实测 `TransferService.download_with_progress` 已可采集连续中间百分比（如 `[0.0, 0.0001, 0.0007, 0.0017]`）并支持 `cancel_event` 中断。
- **全新空库并发建表竞争**：多个进程在空 SQLite 文件上同时首次调用 `Database.init()`（`create_all`）时可能触发 `table jobs already exists`，需先由单进程初始化或后续补齐幂等/并发建表保护。
