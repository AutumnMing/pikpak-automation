# P6 本机 Web UI 测试报告

> 测试时间：2026-11-29  
> 测试环境：Windows + `.venv`（Python 3.13）+ 真实 PikPak 已登录账号（`Profile: default`）  
> 目标服务：`pk serve --no-browser`（`http://127.0.0.1:8765`）  
> 相关计划：[P6 任务计划](p6-task-plan.md)

---

## 1. 测试结论概览

| 阶段 | 结果 | 说明 |
|---|---|---|
| **自动化基线检查** | **基本通过（1 项格式提示）** | `pytest`（249 passed）、`ruff check`、`mypy src` 全部通过；`ruff format --check` 提示 `docs\p6-task-plan.md` 有 1 处代码块格式待调整 |
| **真实环境 E2E 测试** | **核心链路通过（发现 1 个异常堆栈）** | `pk serve` 启动、浏览器渲染 `/` 与 `/jobs`、顶栏状态、安全中间件（Host / Origin 403 拦截）均正常；端口被占用时虽返回退出码 `1`，但输出了未捕获的 `OSError` / `CancelledError` 堆栈 |

---

## 2. 自动化基线检查结果

| 检查项 | 命令 | 结果 | 详情 |
|---|---|---|---|
| **单元测试** | `.venv\Scripts\pytest.exe -q` | **通过** | `249 passed, 1 warning in 26.54s`（`StarletteDeprecationWarning`） |
| **代码规范** | `.venv\Scripts\ruff.exe check .` | **通过** | `All checks passed!` |
| **代码格式** | `.venv\Scripts\ruff.exe format --check .` | **未通过** | 95 个文件已格式化，`docs\p6-task-plan.md`（L121）有 1 处代码块可重排 |
| **类型检查** | `.venv\Scripts\mypy.exe src` | **通过** | `Success: no issues found in 57 source files` |

---

## 3. 真实环境 E2E 测试结果

### 3.1 CLI 启动与生命周期
* **正常启动（`pk serve --no-browser`）**：**通过**。成功启动 Uvicorn（`http://127.0.0.1:8765`）及内嵌任务 Worker（并发数 `2`）。
* **端口被占用（`pk serve --no-browser` 重复启动）**：**部分通过（体验待优化）**。进程正确以退出码 `1` 退出，但未捕获 `[Errno 10048]` 异常，终端打印了完整的 `OSError` 及 `aiosqlite` `CancelledError` 堆栈，而非计划中预期的友好错误提示。

### 3.2 安全边界与中间件（`LocalOnlyMiddleware`）
| 测试项 | 请求方式 | 实测状态码 | 预期状态码 | 结果 |
|---|---|---|---|---|
| 合法本地访问 | `GET http://127.0.0.1:8765/` | `200` | `200` | **通过** |
| 非法 Host（DNS Rebinding 防护） | `GET /` 携带 `Host: evil.com:8765` | `403` | `403` | **通过** |
| 跨源 POST（CSRF 防护） | `POST /ui/folders` 携带 `Origin: http://evil.com` | `403` | `403` | **通过** |
| `/health` 跨源豁免 | `GET /health` 携带 `Origin: http://evil.com` | `200` | `200` | **通过** |

### 3.3 真实浏览器 UI 验证（`/` 与 `/jobs`）
* **页面加载与静态资源**：`/`、`/jobs` 均返回 `200`；`/static/pico.min.css`、`/static/app.css`、`/static/htmx.min.js` 及 `/ui/status` 均返回 `200`，控制台无报错。
* **顶栏信息**：正确显示 `PikPak 控制台`、导航链接（`文件浏览`、`任务中心`）、`Profile: default` 及绿色 `已登录` 状态徽章。
* **文件浏览页（`/`）**：正确渲染面包屑（`根目录`）、操作区（`新建文件夹`、`上传到当前目录`、`批量删除选中`）及文件列表（实测展示云盘根目录下 15 个真实文件夹及操作按钮）。
* **任务中心页（`/jobs`）**：正确渲染 6 个状态筛选标签（`全部`、`运行中`、`排队`、`成功`、`失败`、`已取消`）及任务表格（实测展示 4 条历史任务，状态均为 `succeeded` / `100% · 已完成`）。

### 3.4 未执行项说明
* 为避免对真实云盘目录与文件产生写操作污染，本次未在真实账号上执行**新建文件夹、重命名、删除、真实文件上传/下载及取消运行中任务**等变更类 E2E 用例（相关逻辑已在 `pytest` 249 个单元测试中覆盖）。

---

## 4. 发现的问题与建议

1. **【低优先级】端口占用提示不友好**：`pk serve` 在端口已被占用时（WinError 10048）直接抛出 `OSError` 与 `aiosqlite` 清理堆栈。建议在 `src/pikpak_automation/cli/commands/runtime.py` 中捕获 `OSError` 并输出简明提示（如 `端口 8765 已被占用，请使用 --port 指定其他端口`）后退出。
2. **【低优先级】文档代码块格式**：`docs/p6-task-plan.md` 第 121 行未通过 `ruff format --check .`，可执行 `ruff format docs/p6-task-plan.md` 修复。
