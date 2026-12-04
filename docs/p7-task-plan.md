# P7 桌面 GUI 客户端（Desktop Workbench）计划

> 更新时间：2026-12-04
> 相关文档：[P5 计划](p5-task-plan.md)、[P4 计划](p4-task-plan.md)、[项目知识库](project-knowledge-base.md)、[架构设计](../ARCHITECTURE.md)
> 状态：已完成 Phase 1–3 开发与单元测试验证（待 Windows 实机无黑框打包验收）

## 目标

基于现有 `pk server serve` 本机 Web 控制台与 `services`/`tasks` 分层架构，为 `pikpak-automation` 增加原生桌面 GUI 入口（`pk gui` / 无控制台桌面应用），实现：

- **纯 Python 桌面壳**：不引入 Electron 或 Node.js 构建链，继续保持现有纯 Python 开发、测试与 CI 打包流程；
- **现代桌面工作台体验**：将现有 PicoCSS 极简页面升级为 Fluent 风格云盘工作台（固定侧边栏、浅/深双主题自适应、高密度列表、底部实时任务状态条）；
- **桌面原生能力补齐**：原生文件/文件夹选择弹窗、系统托盘常驻与最小化后台运行（保持 Worker 与 Cron 持续工作）、无黑框启动与独立打包分发。

---

## 技术栈与架构决策

### 1. 桌面容器：`pywebview` + `pystray`
- **`pywebview`**：Windows 下直接复用系统内置 Edge WebView2（macOS 使用 WebKit，Linux 使用 GTK/QT WebKit），包体积小，内存占用远低于 Electron，且提供原生 `js_api` 双向桥接。
- **`pystray` + `Pillow`**：接管系统托盘图标与右键菜单，拦截主窗口关闭事件实现「关闭最小化到托盘」，确保内嵌的异步 Worker 与 Cron 调度在后台持续运行。

### 2. 本地服务与进程模型：单进程内嵌 FastAPI + Worker
- 启动 `pk gui` 时，在后台守护线程绑定 `127.0.0.1:0`（自动分配空闲端口，避免与默认 `8765` 冲突）启动 FastAPI（复用 `pikpak_automation.web.app.mount_web` 与 `LocalOnlyMiddleware`）及内嵌 Worker/Cron。
- 主线程运行 `pywebview` 事件循环，通过 `/health` 就绪探测后加载本机页面；仅当用户从系统托盘选择「退出」时，才触发服务优雅停机与进程退出。

### 3. 前端技术栈：零 Node 构建（Jinja2 + HTMX + Alpine.js）
- 沿用现有 FastAPI 服务端渲染与 HTMX 局部刷新机制，避免引入 Vite/Node 构建步骤与双套路由。
- 在 `src/pikpak_automation/web/static/` 下离线内置单文件 `alpine.min.js`，用于管理纯前端交互状态（多选复选框、抽屉/模态框开关、主题切换、表单校验）。
- 静态资源继续通过 `pyproject.toml` 中的 `[tool.setuptools.package-data]` 随 wheel 打包。

---

## UI 风格与布局规范

**视觉风格：现代桌面工作台风（Win11 Fluent × 现代云盘客户端）**

### 1. 色彩与排版系统（`theme.css`）
- **浅/深双主题**：通过 CSS 变量定义语义化 Token（`--bg-sidebar`、`--bg-surface`、`--bg-hover`、`--border-subtle`、`--text-primary`、`--accent`），默认跟随系统 `prefers-color-scheme`，支持顶部状态栏手动切换并持久化至 `localStorage`。
- **字体与数据对齐**：正文使用系统无衬线字体栈（`Segoe UI` / `PingFang SC` / `Microsoft YaHei`）；文件大小、哈希、任务 ID、Cron 表达式使用等宽字体与 `font-variant-numeric: tabular-nums`。

### 2. 四区桌面布局（改造 `web/templates/base.html`）
1. **左侧固定导航栏（220px）**：
   - 文件浏览（`/`）
   - 作者库（`/library`）
   - 任务与定时（`/jobs`）
   - 云下载 / 批量导入（`/tasks`）
   - 本地 7z 压缩（`/compress`）
   - 账号与设置（`/settings`）
2. **顶部状态栏（48px）**：当前 `Profile` 快速切换、登录状态指示灯、内嵌 Worker 运行状态徽章、深浅主题开关。
3. **主工作区**：高密度表格（支持批量勾选、面包屑导航、工具栏筛选）与抽屉/模态表单。
4. **底部全局传输胶囊（36px）**：轮询展示当前运行中的上传/下载/压缩任务数与实时总进度，点击快速展开任务详情或跳转 `/jobs`。

---

## 桌面原生能力设计

### 1. JS ↔ Python 原生桥接（`gui/bridge.py`）
通过 `window.pywebview.api` 向前端暴露原生能力，前端检测 `window.pywebview?.api` 存在时自动启用桌面增强控件，普通浏览器访问 `pk server serve` 时优雅降级为文本路径输入：
- `pick_files(multiple: bool = True) -> list[str]`：弹出系统文件选择框，回填上传任务表单路径。
- `pick_folder() -> str | None`：弹出系统目录选择框，回填下载目标目录或 `7z` 压缩源目录。
- `open_local_path(path: str) -> None`：在系统文件管理器（Windows Explorer）中打开已下载或压缩输出目录。

### 2. 托盘与窗口生命周期（`gui/tray.py`）
- **窗口关闭拦截**：监听 `window.events.closing`，默认返回 `False` 并调用 `window.hide()` 隐藏到托盘（首次隐藏可提示后台仍在运行）。
- **托盘菜单**：「显示主窗口」「Worker 状态（只读/切换）」「退出应用」。
- **单实例保护（可选）**：避免重复双击启动多个争夺同一 SQLite 与端口的桌面实例（已有实例时唤醒主窗口）。

### 3. 入口与无控制台打包
- `pyproject.toml` 新增 `[project.optional-dependencies]` 的 `gui` 分组（`pywebview`、`pystray`、`pillow`）以及 `[project.gui-scripts]`（`pikpak-gui = "pikpak_automation.gui.app:main"`）。
- CLI 新增 `pk gui` 命令（支持 `--no-worker`、`--profile` 等透传参数）。
- 提供 PyInstaller `--noconsole --onedir` 打包配置，确保 `web/templates`、`web/static` 资源与托盘图标随包完整分发。

---

## 分阶段实施计划

### Phase 1：桌面壳骨架与原生桥接
- **目标**：在不改动现有业务逻辑的前提下，让 `pk gui` 在原生窗口中跑通现有 Web 控制台与后台 Worker。
- **涉及模块**：
  - `pyproject.toml`：补充 `gui` 可选依赖与 `pikpak-gui` 入口。
  - `src/pikpak_automation/gui/__init__.py`、`app.py`、`bridge.py`、`tray.py`。
  - `src/pikpak_automation/cli/`：注册 `pk gui` 子命令。
  - `src/pikpak_automation/web/`：复用服务启动装配逻辑，在上传/下载表单增加 `pywebview` 原生路径选择按钮（浏览器模式自动隐藏）。
- **验收标准**：
  - `pk gui` 启动无报错，能正常加载 `/`、`/jobs`、`/library`；
  - 点击「选择文件/文件夹」弹出系统原生对话框并正确回填路径；
  - 点击右上角关闭窗口后最小化到托盘，Worker 继续执行任务；从托盘点击「退出」后进程完全结束无残留线程。

### Phase 2：Fluent 工作台 UI 重塑
- **目标**：替换 `pico.min.css`，完成现代桌面工作台四区布局与深浅双主题。
- **涉及模块**：
  - `src/pikpak_automation/web/static/`：新增 `theme.css`、`alpine.min.js`，重构 `app.css`。
  - `src/pikpak_automation/web/templates/base.html` 及现有页面模板（文件浏览、任务中心、作者库）。
- **验收标准**：
  - 浅色/深色主题切换正常且刷新不丢失；
  - 侧边栏导航、顶部状态栏（Profile / 登录状态 / Worker 指示灯）、底部实时任务进度胶囊正常联动；
  - 在桌面端（1200×780 与 960×640 最小尺寸）无横向溢出或布局错位。

### Phase 3：高频自动化页面补全与打包分发
- **目标**：在 GUI 中补齐 CLI 高频自动化能力，完成 Windows 无黑框打包验证。
- **涉及模块**：
  - `web/` 新增路由与模板：`/tasks`（云下载添加与清单批量导入 `--dry-run` 预览）、`/compress`（`7z` 批量压缩与自动上传配置）、`/settings`（多 Profile 管理、`library_roots` 与 `pikpak`/`7z` 路径检查）。
  - 打包脚本与文档：PyInstaller spec 配置及 `README.md` 桌面端使用说明。
- **验收标准**：
  - GUI 内可完整完成「选本地目录 → 7z 压缩 → 自动上传」与「云下载归档到作者目录」全流程；
  - 打包后的 `.exe` 双击启动无黑框控制台，功能与 `pk gui` 一致；
  - 全量质量门禁通过：`pytest`、`ruff check .`、`ruff format --check .`、`mypy`。
