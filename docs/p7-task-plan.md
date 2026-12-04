# P7 多平台创作者采集与云下载流水线（`pk source`）计划

> 更新时间：2026-12-04
> 相关文档：[元数据追踪系统v1.md](元数据追踪系统v1.md)、[P5 计划](p5-task-plan.md)、[P6 计划](p6-task-plan.md)、[架构说明](../ARCHITECTURE.md)、[项目知识库](project-knowledge-base.md)
> 状态：一期（Batch 1~4）已全部实现并完成真机端到端验收（295 passed）；二期规划中

## 目标

将原本手工执行的 `yt-dlp.exe` 博主主页链接提取流程，与 `pikpak-automation` 现有的目录归档、本地索引去重（`LibraryService`）、多账号隔离（`--profile`）和异步调度（`pk server worker` / `pk job cron`）打通，实现：

- **统一采集入口**：支持 Pornhub、XVideos 等多站点配置化扩展，按 `<root>/<author>` 自动归档到 PikPak 云盘；
- **零人工中转**：内存直传 JSONL 解析结果，复用 `CatalogRepository` / `LibraryService` 去重后直接提交云下载，同时支持可选本地 `.txt` 留档；
- **分阶段演进**：一期先打通 `yt-dlp.exe` 列表解析、订阅管理与 PikPak 自动下载；二期结合 [元数据追踪系统v1.md](元数据追踪系统v1.md) 补齐视频详情入库与热度时序快照。

---

## 关键决策（已确认）

| 决策项 | 结论 | 理由 |
| --- | --- | --- |
| 集成边界 | 内置集成到 `pikpak-automation` | 复用现有 SQLite、`LibraryService`、异步 Worker、Cron 与 `--profile` 隔离 |
| `yt-dlp` 调用方式 | `subprocess` 调用外部 `yt-dlp.exe` | 与 `pikpak` CLI / `7z` 适配模式一致；可独立 `yt-dlp -U` 升级，不污染项目依赖 |
| 多站点扩展 | 配置驱动的站点模板（`settings.yaml`） | 新增网站只需增加 `url_template`、`root`、`ytdlp_args` 等配置，也支持直接传完整 URL |
| 链接留档与去重 | 内存直传为主 + 可选落盘留档；以 SQLite 索引/提交记录去重 | 避免强依赖本地 `.txt` 差集，同时兼容 `<export_dir>/<Site>/<Author>/<Author>_urls_YYYY-MM-DD.txt` 审计需求 |
| 多账号（`profile`） | 沿用 `--profile` / `default_profile`，支持站点与订阅级覆盖 | 兼顾默认账号与 `myuyu` 等独立账号，不同站点/博主可按需隔离 |
| 解析与提交控制 | 默认 `--ignore-errors --flat-playlist --encoding utf-8` + JSONL `--print`；支持 `--limit` 与提交节流 | 规避 Windows GBK 编码问题；追更只取最新 N 条；防止高频提交触发风控 |
| CLI 命名空间 | 新增顶层命令组 `pk source` | 与 `pk task`、`pk file`、`pk compress`、`pk catalog` 并列，职责清晰 |
| 落地节奏 | **分两期落地** | 一期先交付可用的采集+下载闭环；二期扩展 `videos` / `video_metrics` 元数据追踪 |

---

## 一期（Phase 1）：`yt-dlp.exe` 采集 + 订阅管理 + 自动提交 PikPak

### 1. 配置扩展（`src/pikpak_automation/core/config.py`）

在 `Settings` 中新增：

- `ytdlp_path: str | None = None`：`yt-dlp.exe` 路径（未配置时自动通过 `shutil.which("yt-dlp")` 查找）
- `ytdlp_timeout: float = 120.0`：单次列表抓取超时秒数
- `ytdlp_export_dir: Path | None = None`：可选本地 URL 清单留档根目录（例如 `D:\coding\apps\ytd-dlp`）
- `ytdlp_sites: dict[str, SiteConfig]`：多站点模板字典，每个 `SiteConfig` 包含：
  - `url_template: str`：如 `https://www.pornhub.com/model/{author}/videos`
  - `root: str`：云端根目录，如 `/Pornhub`、`/xvideos`
  - `ytdlp_args: list[str] = []`：站点额外参数（代理 `--proxy`、cookies `--cookies-from-browser`、`--sleep-requests` 等）
  - `profile: str | None = None`：可选账号覆盖（如 `"myuyu"`）
  - `default_limit: int | None = None`：默认抓取条数上限（如追更取前 20 条）
  - `submit_delay: float = 0.0`：向 PikPak 连续提交任务时的间隔秒数

### 2. 适配层（`src/pikpak_automation/adapters/ytdlp/`）

参考 [元数据追踪系统v1.md](元数据追踪系统v1.md) 第 3.1 节，新建 `YtDlpClient` 与结果模型 `YtDlpEntry`：

- **核心命令组装**：
  - `yt-dlp --ignore-errors --flat-playlist --skip-download --encoding utf-8`
  - 若指定 `limit`：附加 `--playlist-end <limit>`
  - 使用 `--print` 输出精简 JSONL 模板：
    `{"platform": %(extractor_key)j, "video_id": %(id)j, "title": %(title)j, "webpage_url": %(webpage_url)j}`
  - 追加站点配置 `ytdlp_args` 与目标 URL
- **执行与流式解析**：
  - 同步/异步子进程执行（支持 `asyncio.create_subprocess_exec` 以便 Worker 取消时终止子进程）
  - 逐行读取 `stdout`，过滤非 JSON 杂音，解析为 `list[YtDlpEntry]` 并按 `webpage_url` 去重保序
  - 非零退出码且无有效输出时抛出统一的适配层异常

### 3. 数据存储（`src/pikpak_automation/storage/`）

在 `storage/models.py` 新增订阅表 `creators`（兼容二期 `videos` / `video_metrics` 外键关联）：

| 字段 | 类型 | 约束/索引 | 说明 |
| --- | --- | --- | --- |
| `id` | `Integer` | PK, 自增 | 内部主键 |
| `site` | `String(64)` | `NOT NULL`, 联合唯一索引 | 站点配置名（如 `pornhub`、`xvideos`） |
| `creator_uid` | `String(128)` | `NOT NULL`, 联合唯一索引 | 博主标识 / Slug（如 `anastangel`） |
| `homepage_url` | `String(512)` | `NOT NULL` | 解析后的主页 URL（支持自定义覆盖） |
| `root` | `String(128)` | `NULLABLE` | 云端根目录覆盖（默认取站点配置 `root`） |
| `profile` | `String(64)` | `NULLABLE` | 账号覆盖（默认走命令 `--profile` 或 `default_profile`） |
| `fetch_limit` | `Integer` | `NULLABLE` | 默认抓取条数上限 |
| `enabled` | `Boolean` | `DEFAULT True` | 是否参与 `pk source sync` 批量追更 |
| `last_synced_at` | `DateTime(tz)` | `NULLABLE` | 最近一次同步时间 |
| `created_at` | `DateTime(tz)` | `NOT NULL` | 创建时间 |

新建 `storage/source_repository.py` 封装 `creators` 的增删改查与 `last_synced_at` 更新。

### 4. 服务层（`src/pikpak_automation/services/source_service.py`）

实现 `SourceService`，串联采集、可选留档与 PikPak 入库：

1. **目标解析**：根据 `(site, author)` 从 `ytdlp_sites` 拼出 `homepage_url` 与云端目录 `join_target(root, author)`（或直接使用传入的完整 URL + `--root` / `--author`）。
2. **Profile 决策优先级**：命令显式 `--profile` > 订阅记录 `creator.profile` > 站点配置 `site.profile` > `Settings.default_profile` > `"default"`。
3. **调用 `YtDlpClient`** 拉取 `YtDlpEntry` 列表。
4. **可选本地留档**：若开启 `--export` 或配置了 `ytdlp_export_dir`，将 URL 列表写入 `<export_dir>/<Site>/<Author>/<Author>_urls_YYYY-MM-DD.txt`。
5. **去重与提交**：
   - 构造 `items = [(entry.webpage_url, target_folder) for entry in entries]`
   - 调用 `LibraryService(client, catalog_repo, profile=effective_profile).add_many(items, skip_existing=True)`
   - 若设置了 `submit_delay > 0`，在提交间隔执行节流等待，支持取消检查回调。

### 5. CLI 与异步任务（`cli/commands/source.py` & `tasks/`）

- 在 `src/pikpak_automation/cli/main.py` 注册 `source_app`（`pk source`）：
  - `pk source fetch <site_or_url> [author]`：单次抓取并提交
    - 常用选项：`--root`、`--author`、`--limit`、`--delay`、`--export / --no-export`、`--skip-existing / --no-skip-existing`、`--dry-run`、`--job`、`--json`
  - `pk source add <site> <author>`：添加订阅博主（支持 `--url`、`--root`、`--profile`、`--limit`）
  - `pk source ls`：列出已订阅博主（支持 `--all` 含已停用、`--json`）
  - `pk source rm <site> <author>`（或按 ID 删除）/ `enable` / `disable`
  - `pk source sync`：批量同步所有已启用订阅（支持 `--site` 过滤、`--limit`、`--job`、`--json`）
- 在 `src/pikpak_automation/tasks/models.py` 的 `JobKind` 新增：
  - `SOURCE_FETCH = "source_fetch"`
  - `SOURCE_SYNC = "source_sync"`
- 在 `src/pikpak_automation/tasks/handlers.py` 注册对应处理器，透传 `payload.profile` 到 `PikPakClient` 与 `CatalogRepository`，即可直接配合 `pk server worker` 和 `pk job cron` 定时追更。

### 6. 一期分批实施顺序

1. **Batch 1（配置与适配层）**：`Settings` 扩展 + `adapters/ytdlp/` + `test_ytdlp_client.py`
2. **Batch 2（存储与服务层）**：`Creator` ORM 模型 + `SourceRepository` + `SourceService` + 对应单元测试
3. **Batch 3（CLI 与异步任务）**：`pk source` 子命令 + `JobKind.SOURCE_FETCH` / `SOURCE_SYNC` + CLI/Handler 测试
4. **Batch 4（质量门禁与真机验收）**：运行 `pytest`、`ruff check .`、`ruff format --check .`、`mypy`，并使用 `--dry-run` 与真实 `yt-dlp.exe`（如 `pornhub` `anastangel`）完成端到端验收。

---

## 二期（Phase 2）：元数据追踪与热度时序快照（规划）

在一期稳定运行后，按 [元数据追踪系统v1.md](元数据追踪系统v1.md) 扩展以下能力：

1. **新增数据表**：
   - `videos`（联合主键 `(platform, video_id)`，关联 `creators.id`，含 `title`、`webpage_url`、`upload_date`、`duration`、`tags`、`thumbnail`、`extra_data`、`first_seen_at`）
   - `video_metrics`（外键 `(platform, video_id)`，追加写入 `scraped_at`、`view_count`、`like_count`、`comment_count`）
2. **两阶段详情抓取**：
   - 第一阶段继续用 `--flat-playlist` 快速扫描列表；
   - 第二阶段仅对 `videos` 中不存在的新视频，或满足刷新衰减策略（如发布 7 天内每日刷新、30 天以上每月刷新）的老视频，去掉 `--flat-playlist` 拉取完整 JSON 元数据与互动指标。
3. **运维增强**：
   - 支持可配置的 `yt-dlp.exe -U` 前置热更新（独立命令或同步前钩子）；
   - 提供 `pk source stats` / 查询接口，输出播放增量（`LAG` 窗口函数）与跨平台互动率排行。
