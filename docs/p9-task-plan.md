# P9 平台唯一 ID 命名、自动重命名与存量去重计划

> 更新时间：2026-12-06
> 相关文档：[P8 计划](p8-task-plan.md)、[元数据追踪系统 v1](元数据追踪系统v1.md)、[CLI 使用指南](cli-guide.md)、[项目知识库](project-knowledge-base.md)
> 状态：待实施（已完成需求对齐与方案设计）

## 目标

解决 Pornhub 等支持 `yt-dlp` 元信息提取的平台在 PikPak 中默认以“视频标题”保存文件导致的**文件名重复、无法按平台唯一 ID 去重、难以按博主上传时间排序**的问题：

- **统一标准命名**：将支持 `yt-dlp` 的视频在 PikPak 中的保存文件名统一规范为 `<YYYYMMDD>_<HHMMSS>_<video_id>.<ext>`（例如 `20260501_143022_ph61234abcd.mp4`），兼顾按上传时间排序与唯一 ID 去重；
- **提交后自动重命名闭环**：由于 `pikpak task add` 不支持在创建离线任务时直接指定文件名，新增任务完成追踪与自动 `pikpak rename` 机制；
- **入库前 + 存量双重去重**：入库前同时基于 `source_url` 与 `video_id` 查重跳过；同时提供针对存量目录（如 `/Pornhub/comatozze`）的一键整理与去重命令（支持 `--dry-run` 预览与冲突报告，不自动删除文件）。

---

## 架构与核心设计

### 1. 文件命名规范与时间解析

- **目标格式**：`<YYYYMMDD>_<HHMMSS>_<video_id>.<ext>`
  - 示例：`20260501_143022_ph61234abcd.mp4`
  - 保留原始视频文件扩展名（如 `.mp4`、`.mkv`、`.webm`），确保 PikPak 在线播放与预览正常。
- **上传时间解析优先级**（`YtDlpVideoDetail` 新增 `upload_timestamp: int | None` 字段）：
  1. 若 `yt-dlp` 返回 Unix 秒级时间戳 `timestamp`：按系统本地时区（或统一配置的时区）格式化为 `YYYYMMDD_HHMMSS`。
  2. 若仅返回 `upload_date`（`YYYYMMDD`）：时间部分补 `000000`，格式化为 `YYYYMMDD_000000`。
  3. 若均缺失或抓取详情失败：兜底使用 `00000000_000000`，仍保证 `<video_id>` 唯一性。
- **`video_id` 清洗**：对极少数包含非法文件名字符的 ID 做安全字符替换（移除或替换 `/ \ : * ? " < > |`），确保符合 PikPak 命名规范。

### 2. 配置与适用范围

- **全局与站点级开关**（`core/config.py` 中 `Settings` 与 `SiteConfig`）：
  - `Settings` 新增：`ytdlp_rename_by_id: bool = True`（控制 `source fetch` / `source sync` 默认启用）。
  - `SiteConfig` 新增：`rename_by_id: bool | None = None`（未设置时继承全局 `ytdlp_rename_by_id`，支持按站点单独覆盖）。
- **入口覆盖**：
  - `source fetch` / `source sync`：默认启用，支持 `--no-rename-by-id` 临时关闭。
  - `library add`：默认保持原名，支持通过显式参数（如 `--rename-by-id`）对 `yt-dlp` 可解析的单条/批量链接开启。

### 3. 提交后自动追踪与重命名闭环

因为 `pikpak task add <url> -p <folder_id>` 仅返回 `task_id` 和初始 `file_name`，无法在创建时预设文件名，采用异步追踪 + 补漏机制：

1. **持久化待重命名记录**（`storage/models.py` 新增 `PendingRename` 表或等价任务记录）：
   - 字段：`task_id`（主键）、`profile`、`platform`、`video_id`、`target_stem`（即 `YYYYMMDD_HHMMSS_<video_id>`）、`status`（`pending` / `done` / `conflict` / `failed`）、`file_id`、`error`、`created_at`、`updated_at`。
   - 在 `SourceService.fetch_and_submit`（或开启了 `--rename-by-id` 的 `LibraryService.add`）成功提交离线任务并拿到 `task_id` 后写入记录；若尚未抓取 `YtDlpVideoDetail`，先从本地 `videos` 表查询或补抓一次详情以生成 `target_stem`。
2. **后台自动追踪与重命名**：
   - 在提交离线任务后，派发轻量异步追踪任务（或复用任务调度器 `JobKind` / 定时轮询）：
     - 调用 `CloudTaskService.get(task_id)` 查询状态；
     - 当 `status == "Complete"` 且存在 `file_id` 时，从 `file_name` 提取原扩展名（无扩展名时结合 `FileService.get_file` 或默认不追加），拼接 `<target_stem><ext>`；
     - 检查同目录下是否已存在同名文件或同 `video_id` 文件：若存在冲突则标记为 `conflict` 并跳过，否则调用 `PikPakClient.rename(file_id, new_name)` 完成改名，并同步更新本地索引表（`CloudNode` / `CloudFile`）中的 `name` 与 `path`。
   - 若离线任务尚未完成，保留 `pending` 状态，由后续轮询、`pk source sync` 结束前或手动 `pk source reconcile` 统一补漏处理。

### 4. 去重策略增强

- **入库前防重复提交（`LibraryService` / `CatalogRepository`）**：
  - 除现有的 `find_by_source_url(url)` 外，新增基于 `video_id` 的查重方法：
    1. 检查本地 `cloud_files` / `cloud_file_details` 中 `source_url` 归属同一 `(platform, video_id)` 的未回收站文件；
    2. 检查本地目录索引中文件名已符合 `*_<video_id>.*` 模式（或包含该 `video_id` 标记）的未回收站文件。
  - 命中任一条件即判定为 `skipped`，避免因 URL 参数变化、域名变动或手动改名导致重复下载。
- **存量冲突保护**：
  - 无论是自动追踪重命名还是存量目录整理，若发现同一目录下已存在目标文件或存在多个匹配同一 `video_id` 的文件，**一律跳过重命名并在结果报告中列出冲突文件路径**，绝不自动删除云盘文件。

### 5. 存量目录一键整理（迁移已有文件）

针对 `/Pornhub/comatozze` 等历史已保存目录，提供独立的整理命令与服务方法：

- **命令设计**（如 `pk source organize <云端目录> [--site pornhub] [--author comatozze] [--dry-run] [--profile ...]`）：
  1. 列出目标云端目录下所有未进回收站的视频文件（分页全量拉取 `FileService.iter_files`）。
  2. 跳过文件名已符合 `^\d{8}_\d{6}_<id>\.` 格式的文件，同时将其 `video_id` 计入“已占用集合”。
  3. 对其余按原标题保存的老文件，按以下优先级反查 `video_id` 与上传时间：
     - **第一优先级（精确）**：读取文件元数据中的 `source_url`（若本地 `catalog` 缺失则调用 `FileService.get_file` 补充），解析出 `(platform, video_id)` 并结合本地 `videos` 表 / `yt-dlp` 获取精确上传时间；
     - **第二优先级（标题反查）**：若缺失 `source_url`，将去除扩展名后的文件名做空白与特殊字符归一化，与对应博主 `yt-dlp` 列表（或本地 `videos` 表）中的视频 `title` 做精确匹配；仅在唯一命中时采用，匹配不到或存在多条重名候选时跳过并记入“未匹配/待确认”报告。
  4. 聚合统计每个 `video_id` 对应的文件列表：
     - 若某个 `video_id` 对应 **≥ 2** 份文件（或目标目录中已存在该 `video_id` 的标准命名文件）：全部标记为 `conflict` 跳过并输出清单，供人工清理；
     - 若唯一对应且非 `--dry-run`：调用 `PikPakClient.rename` 重命名为 `<YYYYMMDD>_<HHMMSS>_<video_id><ext>` 并更新本地索引。
  5. 输出清晰的结构化汇总：已重命名、已规范跳过、重复冲突（含全部重复文件路径）、未匹配（缺失 `source_url` 且标题未命中）、失败列表。

---

## 分阶段实施计划

### Phase 1：yt-dlp 时间戳解析与命名辅助模块
- **目标**：支持精确 `timestamp` 解析与标准文件名生成/识别。
- **涉及模块**：
  - `src/pikpak_automation/adapters/ytdlp/models.py`：`YtDlpVideoDetail` 增加 `upload_timestamp: int | None = None`。
  - `src/pikpak_automation/adapters/ytdlp/client.py`：`parse_detail_lines` 提取 `payload.get("timestamp")`；新增从 `webpage_url` / 文本提取 `video_id` 或校验已规范文件名的纯函数工具。
  - `src/pikpak_automation/storage/models.py` / `source_repository.py`：`Video` 表（`extra_data` 或新增列 `upload_timestamp`）持久化精确时间戳，避免重复抓取。
  - `src/pikpak_automation/core/config.py`：`Settings` 与 `SiteConfig` 增加 `ytdlp_rename_by_id` / `rename_by_id` 配置项。

### Phase 2：待重命名队列与自动追踪重命名闭环
- **目标**：新提交的云下载任务在完成后自动改名为 `<YYYYMMDD>_<HHMMSS>_<video_id>.<ext>`。
- **涉及模块**：
  - `src/pikpak_automation/storage/models.py` & `database.py`：新增 `PendingRename` ORM 模型及建表逻辑。
  - `src/pikpak_automation/services/rename_service.py`（新增）：封装入队、轮询 `CloudTaskService.get`、冲突检查、`PikPakClient.rename` 与本地 `CatalogRepository` 同步更新。
  - `src/pikpak_automation/services/source_service.py` & `library_service.py`：在开启 `rename_by_id` 时将成功提交的 `task_id` 入队并触发追踪；增强入库前 `video_id` 查重。
  - `src/pikpak_automation/tasks/handlers.py`：新增/扩展后台异步追踪 handler，支持异步等待或定期补漏 `PendingRename`。

### Phase 3：存量目录整理与 CLI 入口
- **目标**：支持对 `/Pornhub/comatozze` 等历史目录执行 `--dry-run` 预览与批量规范重命名。
- **涉及模块**：
  - `src/pikpak_automation/services/rename_service.py`：实现 `organize_folder`（`source_url` 优先 + 标题归一化精确匹配 + 重复冲突检测）。
  - `src/pikpak_automation/cli/commands/source.py`：新增 `pk source organize` 子命令，为 `fetch` / `sync` 增加 `--rename-by-id` / `--no-rename-by-id` 参数。
  - `src/pikpak_automation/cli/commands/task.py` 或 `library` 入口：支持手动触发 `reconcile` 补漏未完成的待重命名任务及 `library add --rename-by-id`。

### Phase 4：单元测试与文档更新
- **目标**：完整覆盖命名生成、时间戳兜底、自动重命名闭环、重复冲突保护与存量反查场景。
- **涉及模块**：
  - `tests/test_ytdlp_client.py`：验证 `timestamp` 解析与缺失兜底。
  - `tests/test_rename_service.py`（新增）：覆盖自动追踪重命名、任务未完成重试、重复 `video_id` 冲突跳过、`source_url` 与标题反查整理、`--dry-run` 模式。
  - `tests/test_source_service.py` & `tests/test_source_cli.py`：覆盖 `video_id` 去重跳过、配置继承与 `pk source organize` CLI 输出。
  - `docs/cli-guide.md` & `config/settings.example.yaml`：补充配置说明与新命令用法。

---

## 验收标准

1. **新视频自动规范命名**：执行 `pk source fetch pornhub comatozze` 后，离线下载完成的文件在 PikPak `/Pornhub/comatozze` 中自动重命名为 `YYYYMMDD_HHMMSS_<video_id>.<ext>`，缺失时分秒时补 `000000`，且本地索引库同步更新。
2. **基于 ID 的可靠去重**：已入库（无论是通过 `source_url` 记录还是文件名已含 `_<video_id>.`）的视频在后续同步时被准确跳过，不再重复提交云下载任务。
3. **存量目录安全整理**：执行 `pk source organize "/Pornhub/comatozze" --site pornhub --author comatozze --dry-run` 可准确列出待重命名清单、重复冲突文件与未匹配文件；正式执行后仅对无冲突且唯一匹配的文件改名，不自动删除任何云盘文件。
4. **质量检查通过**：`pytest`、`ruff check` 与 `mypy` 全部通过。
