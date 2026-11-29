# P6 本机 Web UI（FastAPI + Jinja2 + HTMX）计划

> 更新时间：2026-11-29
> 相关文档：[P5 计划](p5-task-plan.md)、[架构说明](../ARCHITECTURE.md)、[项目知识库](project-knowledge-base.md)、[官方 CLI 手册](pikpak-cli-reference.md)
> 状态：已实现
>
> 实际实现说明：配置项复用 `Settings.default_profile`、`Settings.pikpak_cli_path`、`Settings.pikpak_timeout` 与 `Settings.data_dir / "downloads"`；`JobRepository.cancel` 返回 `bool`，取消后通过 `repository.get` 获取最新状态渲染单行。

## 目标

为 `pk` CLI 增加一个**只在本机使用**的 Web 控制台，降低普通用户的使用门槛：

- 新命令 `pk serve`：一条命令启动 Web UI、内嵌 Worker 和 Cron 调度，并自动打开浏览器；
- 第一版（MVP）交付两个页面：**文件浏览**、**任务中心**；
- 技术栈只用 Python：**FastAPI + Jinja2 + HTMX**，不引入 Node，也不需要前端构建步骤。

## 关键决策（已确认）

| 决策 | 结论 | 理由 |
|---|---|---|
| Web 框架 | 复用现有 FastAPI，**不用 Django** | 避免两套框架、两套 ORM；FastAPI 原生支持异步和 SSE |
| 前端 | Jinja2 模板 + HTMX（静态文件放进项目）+ Pico.css | 只用 Python，`pip install` 后直接可用 |
| 使用场景 | 只在本机使用，强制绑定 `127.0.0.1` | 不需要多用户认证、Docker 或移动端适配 |
| 上传方式 | 在页面里填写**本机文件路径**，提交 upload Job，由官方 CLI 上传 | 浏览器不传大文件，复用现有上传进度逻辑 |
| 进度刷新 | MVP 用 HTMX 每 2 秒轮询；后续迭代改为 SSE | 先求简单可用 |
| 默认端口 | 8765 | 和 `pk api` 的端口错开 |

---

## 现有代码要点（实施前必读）

- `src/pikpak_automation/api/app.py`：`create_app(settings)` 在 lifespan 中初始化 `Database`，并设置 `app.state.repository`（`JobRepository`）和 `app.state.catalog_repository`。
- `src/pikpak_automation/api/dependencies.py`：`require_api_key`（**只用于 `/api/v1`**）、`get_repository`、`get_catalog_repository`。
- `src/pikpak_automation/api/routes.py`：`/api/v1/jobs` 的提交、列表、详情、取消，可参考其中的 Job 状态常量 `_TERMINAL_STATUSES`。
- `src/pikpak_automation/services/file_service.py`：`FileService(client)` 的方法都是**同步**的，例如 `list_files`、`resolve_path`、`create_folder`、`rename`、`delete`、`du`、`get_file`。在 async 路由中必须用 `starlette.concurrency.run_in_threadpool` 调用。
- `src/pikpak_automation/storage/repository.py`：`JobRepository.create(kind, payload, max_attempts=...)`、`list_jobs(status=, kind=, limit=)`、`get`、`cancel`、`list_schedules(enabled=True)`。
- `src/pikpak_automation/cli/commands/runtime.py`：`api` 命令（uvicorn）和 `_run_worker`（`TaskManager` + `JobScheduler`）。`pk serve` 要把这两部分合并到同一个事件循环。
- `src/pikpak_automation/cli/common.py`：`get_settings()`、`job_repository(settings)`，以及 profile 相关逻辑。CLI 中构造 `FileService` / `PikPakClient` 的方式请参照 `cli/commands/files.py`。
- upload/download Job 的 payload 格式请参照 `tasks/handlers.py` 和 `cli/commands/jobs.py`，**不要自己发明字段**。

---

## 新增目录结构

```
src/pikpak_automation/web/
  __init__.py          # 导出 mount_web(app)
  app.py               # mount_web(app): 挂载 StaticFiles、Jinja2Templates、页面路由、安全中间件
  routes.py            # 页面路由 + HTMX 局部片段路由
  dependencies.py      # get_file_service()、get_templates()
  security.py          # LocalOnlyMiddleware：Host / Origin 校验
  templates/
    base.html          # 布局、顶栏、导航；引入 /static/htmx.min.js、/static/pico.min.css
    files.html
    jobs.html
    partials/
      file_table.html
      breadcrumbs.html
      job_rows.html
      toast.html
  static/
    htmx.min.js        # htmx 2.x 官方压缩版，直接放进项目
    pico.min.css       # Pico CSS 2.x
    app.css
```

---

## 任务分解

### T1 依赖与打包
- [ ] `pyproject.toml` 新增依赖 `jinja2`、`python-multipart`，固定版本，风格和现有依赖保持一致。
- [ ] 打包配置：保留 `include-package-data = false`，新增
  ```toml
  [tool.setuptools.package-data]
  "pikpak_automation.web" = ["templates/**/*", "static/*"]
  ```
- [ ] CI（`.github/workflows/ci.yml`）的 wheel 验证步骤：增加检查，确认安装后的包里有 `web/templates/base.html` 和 `web/static/htmx.min.js`。

### T2 Web 骨架与安全
- [ ] `web/app.py` 中实现 `mount_web(app)`：
  - `app.mount("/static", StaticFiles(packages=[("pikpak_automation.web", "static")]))`；
  - 用 `Jinja2Templates`，通过 `importlib.resources` 定位模板目录；
  - `include_router(web_router)`，**不加** `require_api_key`；
  - 添加 `LocalOnlyMiddleware`。
- [ ] `create_app(settings, *, enable_web: bool = False)`：`enable_web=True` 时调用 `mount_web`。`pk api` 的行为保持不变。
- [ ] `LocalOnlyMiddleware`：
  - `Host` 头必须是 `127.0.0.1:<port>`、`localhost:<port>` 或 `[::1]:<port>`，否则返回 403（防 DNS rebinding）；
  - 对非 GET/HEAD 请求，`Origin`（没有就看 `Referer`）必须是同源，否则返回 403（简化版 CSRF 防护）；
  - `/health` 和 `/api/v1/*` 跳过 Origin 校验（它们由 API Key 保护）。

### T3 文件浏览页 `/`
- [ ] `GET /?path=/xxx` 或 `GET /?id=<folderId>`：渲染整页，包括面包屑和文件表格。
- [ ] `GET /ui/files?id=...`（HTMX 片段）：只返回 `partials/file_table.html`，点击文件夹时局部刷新，并用 `hx-push-url` 同步地址栏。
- [ ] 表格列：图标（文件夹/文件）、名称、大小（`format_bytes`）、修改时间、操作（下载、重命名、删除）。
- [ ] `POST /ui/folders`（name、parent_id）：新建文件夹，完成后刷新表格。
- [ ] `POST /ui/files/{id}/rename`：通过 `hx-prompt` 输入新名称。
- [ ] `POST /ui/files/delete`（支持多个 ids）：用 `hx-confirm` 二次确认，提示“文件会移入回收站”。
- [ ] `POST /ui/files/{id}/download`（本地目标目录，默认取配置中的下载目录）：创建 download Job，返回 toast：“已提交任务，可前往任务中心查看”。
- [ ] `POST /ui/upload`（local_path、parent_id）：在服务端校验本地路径存在，然后创建 upload Job。
- [ ] 出错处理：把 `PikPakClient` 或 `FileService` 的异常转换成 toast 片段（HTTP 200，加 `HX-Retarget: #toast`），不能把整页搞坏。
- [ ] 支持多选（复选框）和批量删除。

### T4 任务中心页 `/jobs`
- [ ] `GET /jobs?status=`：整页，提供状态筛选标签（全部/运行中/排队/成功/失败/已取消）。
- [ ] `GET /ui/jobs?status=`（片段）：`job_rows.html`。表格容器使用 `hx-trigger="every 2s"`；当列表中没有 running/pending 的任务时，在响应里返回 `HX-Trigger` 停止轮询（或者只对未结束的行轮询）。
- [ ] 每行显示：ID 前 8 位、类型、状态徽章、`<progress>` 进度条（百分比 + 速度/阶段文字，字段名以 `JobInfo` 为准）、创建时间、错误信息（悬停查看）、取消按钮（只有未结束的任务才显示）。
- [ ] `POST /ui/jobs/{id}/cancel`：调用 `repository.cancel`，返回更新后的这一行。

### T5 顶栏信息
- [ ] 显示当前 profile、登录状态（调用 `AuthService`，结果缓存 30 秒）、空间占用（如果 `du` 太慢，可以先不显示或异步加载 `hx-trigger="load"`）。
- [ ] 未登录时，在页面顶部显示提示：“请先在终端执行 `pk login`”（MVP 不做网页登录）。

### T6 `pk serve` 命令
- [ ] 在 `cli/commands/runtime.py` 中新增 `serve` 命令，并在 `register` 中注册。
  - 参数：`--port`（默认 8765）、`--no-browser`、`--workers`（默认 `settings.worker_concurrency`）、`--no-worker`（只启动 UI）。
  - **强制 host=127.0.0.1**，不提供 `--host`。
- [ ] 实现方式：
  ```python
  async def _serve(settings, port, workers, open_browser, run_worker):
      config = uvicorn.Config(
          create_app(settings, enable_web=True), host="127.0.0.1", port=port, log_config=None
      )
      server = uvicorn.Server(config)
      tasks = [asyncio.create_task(server.serve())]
      if run_worker:
          tasks.append(asyncio.create_task(_run_worker(settings, workers, False, 1.0)))
      if open_browser:
          # 等 server.started 变为 True 后再调用 webbrowser.open
          ...
      # 任意一个任务结束或收到 Ctrl+C 时：设置 server.should_exit = True，取消其余任务，然后退出
  ```
- [ ] 支持 `pk --profile xxx serve`：profile 通过 `common.get_settings()` 传进去，Web 页面显示当前 profile。
- [ ] 端口被占用时给出友好提示（退出码 1）。

### T7 测试
- [ ] `tests/test_web.py`（`fastapi.testclient.TestClient`，FileService 和 JobRepository 用 mock 或临时 SQLite）：
  - `/` 和 `/jobs` 页面渲染成功，返回 200，并包含关键元素；
  - HTMX 片段路由只返回片段（不含 `<html>`）；
  - 新建文件夹、重命名、删除、下载、上传都会调用对应的 service 或创建正确的 Job；
  - 上传时本地路径不存在 → 返回错误 toast；
  - Host 不合法 → 403；跨源 POST → 403；同源 POST → 通过；
  - 未开启 `enable_web` 时，`/` 返回 404（保证 `pk api` 不受影响）；
  - 取消 Job 后，返回行的状态为 cancelled。
- [ ] `tests/test_serve_cli.py`：patch `_serve`，检查参数是否正确传递、`--no-browser` 和 `--no-worker` 是否生效。
- [ ] 运行 `pytest`、`ruff check`、`ruff format --check`、`mypy`，全部通过。

### T8 文档
- [ ] README 增加“Web UI”一节，包括 `pk serve` 的用法和截图位置，并更新“已实现”列表。
- [ ] `ARCHITECTURE.md` 增加 `web/` 层说明：它和 CLI、API 平级，都依赖 `services/`。
- [ ] 完成后，把本文档的状态改为“已实现”，并补充实际偏差。

---

## 验收标准

1. 执行 `pip install -e ".[dev]"` 后运行 `pk serve`，3 秒内浏览器自动打开 `http://127.0.0.1:8765`。
2. 可以逐层浏览云盘目录，面包屑导航正确，刷新页面后仍停留在当前目录。
3. 新建文件夹、重命名、删除（需二次确认）都能成功，表格局部刷新。
4. 提交下载后，任务中心能看到进度从 0% 增长到 100%，最终状态为 succeeded；取消正在运行的任务后，状态为 cancelled。
5. 填写本机路径上传后，任务成功，云端出现该文件。
6. 用局域网 IP 访问，或从其他源站发起 POST，都会被拒绝。
7. `pk api` 的行为和现有测试**完全不受影响**。
8. CI 全部通过，wheel 中包含模板和静态文件。

## 不在本期范围（后续迭代）

- 用 SSE 实时推送进度，替代轮询
- 网页设备码登录（二维码）
- 可视化 Cron 编辑器
- 云下载（离线任务）、分享、回收站、压缩上传、Catalog 搜索页面
- 每个操作“复制为 CLI 命令”
- 深色模式切换（Pico 已支持自动跟随系统）
