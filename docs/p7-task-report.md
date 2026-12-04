# P7 桌面 GUI 客户端（Desktop Workbench）交接报告

> 交接时间：2026-12-04
> 实施分支：`feat/p7-desktop-gui`（基于 `master` `cee94e4`）
> 设计文档：[P7 桌面 GUI 计划](p7-task-plan.md)
> 当前状态：Phase 1–3 已全部实现并通过单元测试、静态检查与本地服务冒烟验证；交互式 WebView2 窗口与 PyInstaller 实机打包待人工桌面验收。

---

## 1. 交付概览

本次交付在保持纯 Python 打包与零 Node.js 构建链的前提下，为 `pikpak-automation` 完成了原生桌面客户端与现代化工作台 UI 升级：

1. **桌面容器与原生能力（Phase 1）**：基于 `pywebview` + `pystray` 封装内嵌 FastAPI 与异步 Worker/Cron，提供 `pk gui` 与无控制台入口 `pikpak-gui`，支持原生文件/目录选择弹窗、系统资源管理器跳转与关闭最小化托盘后台运行。
2. **Fluent 工作台 UI 重塑（Phase 2）**：移除 `pico.min.css`，引入离线 `alpine.min.js` 与双主题设计系统（`theme.css` + `app.css`），重构为「左侧固定导航 + 顶部状态栏 + 主工作区 + 底部实时任务胶囊」四区布局。
3. **高频自动化页面与打包配置（Phase 3）**：新增 `/tasks`（云下载与清单 `--dry-run` 批量导入）、`/compress`（本地 `7z` 批量压缩与自动上传）、`/settings`（多 Profile、`library_roots` 与环境依赖诊断），并提供 PyInstaller `--noconsole --onedir` 打包配置。

---

## 2. 关键文件清单

### 桌面端核心模块（`src/pikpak_automation/gui/`）
- `src/pikpak_automation/gui/__init__.py`：对外导出 `DesktopBridge`、`TrayController`、`GuiDependencyError`、`run_gui`、`main`。
- `src/pikpak_automation/gui/app.py`：
  - `find_free_port()`：绑定 `127.0.0.1:0` 分配空闲端口，避免与 `8765` 冲突。
  - `wait_for_health()`：轮询 `/health` 就绪探测，支持 `error_check` 快速失败。
  - `EmbeddedServerRunner`：守护线程运行 Uvicorn + 内嵌 Worker/Cron，支持优雅停机与超时兜底取消。
  - `run_gui()` / `main()`：装配 `webview.Window`、`DesktopBridge` 与 `TrayController`。
- `src/pikpak_automation/gui/bridge.py`：`DesktopBridge` 提供 `pick_files()`、`pick_folder()`、`open_local_path()`。
- `src/pikpak_automation/gui/tray.py`：`TrayController` 与程序化图标生成 `create_tray_icon_image()`，提供「显示主窗口」「Worker 状态」「退出应用」及窗口关闭拦截（隐藏到托盘）。

### 服务装配与 CLI 入口
- `src/pikpak_automation/web/server.py`：提取共享服务装配逻辑（`run_embedded_worker`、`create_uvicorn_server`、`serve_web_stack`），供 `pk server serve` 与 `pk gui` 共同复用。
- `src/pikpak_automation/cli/main.py`、`src/pikpak_automation/cli/commands/runtime.py`：注册 `pk gui` 命令（支持 `--workers`、`--no-worker`、`--profile`、`--debug`）。
- `pyproject.toml`：新增 `[project.optional-dependencies]` 的 `gui` 分组及 `[project.gui-scripts]` 入口 `pikpak-gui`。

### Web 前端与新增自动化页面（`src/pikpak_automation/web/`）
- 静态资源：`static/theme.css`（Fluent 浅/深双主题变量）、`static/app.css`（四区工作台样式）、`static/alpine.min.js`（v3.14.8 离线单文件）。
- 布局与状态局部模板：`templates/base.html`、`templates/partials/status.html`、`templates/partials/jobs_summary.html`、`templates/partials/breadcrumbs.html`、`templates/partials/file_table.html`、`templates/partials/job_rows.html`。
- 页面与路由：`routes.py`、`dependencies.py`（新增 `get_pikpak_client`），以及 `files.html`、`jobs.html`、`library.html`、`tasks.html`、`partials/task_import_preview.html`、`compress.html`、`settings.html`。

### 打包与文档
- `packaging/gui_entry.py`、`packaging/pikpak-gui.spec`：PyInstaller `--noconsole --onedir` 配置。
- `README.md`、`docs/p7-task-plan.md`、`docs/p7-task-report.md`。

---

## 3. 测试验证与缺陷修复记录

### 独立 QA 修复的问题
1. **Windows SQLite 锁死与事件循环异常（`gui/app.py`）**：`EmbeddedServerRunner.stop()` 原先在设置 `should_exit = True` 后立即取消所有事件循环任务，导致 FastAPI lifespan 未正常执行 `database.dispose()`。已修复为优先等待 Uvicorn 优雅退出，仅在超时或 `_server` 未就绪时兜底取消任务。
2. **服务启动异常快速失败（`gui/app.py`）**：`wait_for_health()` 增加 `error_check` 回调，后端线程启动失败时立即抛出异常，避免空等 15 秒超时。

### 实测质量门禁（最后一次修改后全量运行）
- **环境安装**：`.venv` 已安装 `pip install -e ".[gui]"`（`pywebview==6.2.1`、`pystray==0.19.5`、`pillow==13.0.0`）。
- **真实内嵌服务冒烟**：`EmbeddedServerRunner(run_worker=False)` 启动后，实测 `/health`、`/`、`/jobs`、`/library`、`/tasks`、`/compress`、`/settings`、`/static/theme.css`、`/static/app.css`、`/static/alpine.min.js`、`/ui/status`、`/ui/jobs/summary` 全部返回 `HTTP 200`，`runner.stop()` 后无数据库文件锁残留。
- **单元测试**：`.\.venv\Scripts\pytest.exe -q` — **323 passed**（覆盖 `tests/test_gui.py` 与 `tests/test_web.py` 全部新增及边界用例）。
- **代码规范**：`.\.venv\Scripts\ruff.exe check .` — **All checks passed!**；`.\.venv\Scripts\ruff.exe format --check .` — **122 files already formatted**。
- **类型检查**：`.\.venv\Scripts\mypy.exe src tests/test_web.py tests/test_gui.py` — **Success: no issues found in 71 source files**（注：全仓库原有 `tests/test_library_service.py:91` 既有类型告警与本次无关）。

---

## 4. 遗留事项与人工桌面验收清单

由于自动化测试运行在无头环境，以下 3 项需在 Windows 桌面会话中人工确认：

1. **交互式桌面窗口验收**：运行 `.\.venv\Scripts\pk.exe gui`，确认 Edge WebView2 窗口正常渲染、浅/深主题切换有效、上传/压缩表单点击「选择文件/目录」能弹出系统原生对话框并回填路径。
2. **托盘后台保活验收**：点击主窗口右上角 `×` 确认最小化到系统托盘，提交一个异步任务确认后台 Worker 正常执行，再通过托盘右键「退出应用」确认进程完全退出。
3. **PyInstaller 实机打包验收**（可选）：
   ```powershell
   pip install pyinstaller
   pyinstaller packaging/pikpak-gui.spec
   ```
   运行 `dist/pikpak-gui/pikpak-gui.exe`，确认无黑框控制台弹出且静态页面/托盘图标加载正常。
