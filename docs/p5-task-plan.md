# P5 云盘文件本地索引库（Catalog）计划

> 更新时间：2026-11-28
> 相关文档：[P4 计划](p4-task-plan.md)、[P3 计划](p3-task-plan.md)、[项目知识库](project-knowledge-base.md)、[官方 CLI 手册](pikpak-cli-reference.md)
> 状态：四批已全部实现并完成单元测试

## 目标

将 PikPak 云盘中的文件与目录元数据高效持久化到本地 SQLite 数据库（`data/pikpak.db`），沉淀完整原始信息（含路径、大小、哈希、来源链接 `params.url`、视频时长/分辨率等），实现：

- **本地秒级检索**：无需联网即可按文件名、路径、来源链接搜索与统计；
- **云端查重**：按资源链接（`source_url`）或文件哈希（`hash`）快速判断是否已保存或存在重复文件；
- **自动化衔接**：可作为异步 Job 与 Cron 定时任务定期刷新本地索引。

---

## 核心知识点摘要（复习用）

### 1. 数据库选型与 SQLite 工程特性

- **为什么继续选 SQLite**：本机 CLI/Worker 工具场景下，几万到几十万条文件元数据属于轻量数据集；SQLite 零外部依赖、单文件易备份，且项目已在 `storage/database.py` 配好 `aiosqlite` 与 **WAL（Write-Ahead Logging）模式** + `busy_timeout=5000`，支持并发读与有序写。
- **何时升级 PostgreSQL**：仅当需要多台机器同时写入、或数据量达到百万级以上需要复杂分析服务时才考虑；因统一使用 SQLAlchemy 异步 ORM，后续切换成本较低。

### 2. 表结构设计：热字段提取 + 原始 JSON 兜底

- **多账号隔离**：使用 `(profile, id)` 作为 `cloud_files` 的联合主键，避免多账号下数据混淆。
- **热字段独立建列 + 索引**：把高频查询/排序/过滤字段（`parent_id`、`path`、`name`、`kind`、`size_bytes`、`hash`、`source_url`、`trashed`、`last_seen_at`）抽成独立列并建索引。
- **原始 JSON 兜底**：保留 `raw_data`（`JSON` 列）存储官方 `--raw` 返回的完整对象（含 `medias`、`audit`、`thumbnail_link` 等）。未来需要新字段时，直接从本地 `raw_data` 解析即可，不必重新全盘扫描。
- **大小存原始字节**：`size_bytes` 使用 `BigInteger` 存储原始字节数（注意 `--raw` 输出中的 `size` 是字节数字字符串，而非人类可读的 `"1.2 GB"`），便于精准排序与统计。

### 3. 幂等批量写入：`INSERT ... ON CONFLICT DO UPDATE`（Upsert）

- 若先 `SELECT` 判断是否存在再 `INSERT/UPDATE`，会产生大量 N+1 查询且容易并发冲突。
- 使用 SQLAlchemy SQLite 方言的 `sqlite.insert(CloudFile).on_conflict_do_update(...)`，按联合主键 `(profile, id)` 批量写入，天然幂等、写入速度快。

### 4. 高效采集策略：`ls --raw` vs `get --raw`

- 逐个文件调用 `pikpak get <id> --raw` 会触发 N 次网络请求，既慢又容易触发风控限流。
- 官方 `pikpak ls --raw -l 500` **一次 API 调用即可返回整页条目的完整原始字段**（已包含 `params.url`、`params.duration`、`size`、`created_time`、`modified_time`）。
- 配合 **BFS（广度优先）队列** 遍历目录树，在内存中同步拼接每个条目的完整 `path`，可将请求次数降低两个数量级。

### 5. 删除检测与数据一致性：批次时间戳标记法

- 全盘同步可能耗时数分钟，若在开始时直接清空表，中途断网会导致本地数据丢失。
- **正确做法**：记录本次同步开始时间 `started_at`，遍历过程中将扫描到的文件 `last_seen_at` 更新为当前时间并置 `trashed = False`；**仅当全量遍历完整成功后**，才把同一 `profile`（及对应起始路径前缀）下 `last_seen_at < started_at` 的记录标记为 `trashed = True`（软删除）。

### 6. 全文检索加速（FTS5）

- 普通 SQL `LIKE '%keyword%'` 在数据量增大时无法走 B-Tree 索引（会全表扫描）。
- SQLite 内置 **FTS5（Full-Text Search 5）** 虚拟表，可对 `name`、`path`、`source_url` 建倒排索引，实现毫秒级关键字检索（放在第四批按需接入）。

---

## 表结构草案

### `cloud_files`（云端文件元数据）

| 字段 | 类型 | 约束/索引 | 说明 |
| --- | --- | --- | --- |
| `profile` | `String(64)` | PK | 账号 profile（默认 `"default"`） |
| `id` | `String(64)` | PK | 云端文件/目录 ID |
| `parent_id` | `String(64)` | Index | 父目录 ID（根目录为 `""`） |
| `path` | `Text` | Index | 完整云端路径（如 `/Bilibili/.../a.mp4`） |
| `name` | `String(512)` | Index | 文件/目录名称 |
| `kind` | `String(16)` | Index | `file` 或 `folder` |
| `size_bytes` | `BigInteger` | Index | 原始字节大小（目录为 0） |
| `mime_type` | `String(128)` | - | MIME 类型 |
| `hash` | `String(128)` | Index | 文件哈希（用于查重） |
| `source_url` | `Text` | Index | 添加来源链接（`params.url`） |
| `source_task_id` | `String(64)` | - | 离线任务 ID（`params.task_id`） |
| `duration_sec` | `Integer` | - | 视频时长（秒） |
| `width` / `height` | `Integer` | - | 视频宽高分辨率 |
| `starred` | `Boolean` | - | 是否星标 |
| `trashed` | `Boolean` | Index | 是否已从云端目录移除/进回收站 |
| `cloud_created_at` | `DateTime(tz)` | - | 云端创建时间 |
| `cloud_modified_at` | `DateTime(tz)` | - | 云端修改时间 |
| `raw_data` | `JSON` | - | `--raw` 原始完整 JSON |
| `last_seen_at` | `DateTime(tz)` | Index | 最近一次同步确认存在的时间 |

### `sync_runs`（同步执行记录）

| 字段 | 类型 | 约束/索引 | 说明 |
| --- | --- | --- | --- |
| `id` | `String(36)` | PK | 同步批次 UUID |
| `profile` | `String(64)` | Index | 账号 profile |
| `root_path` | `Text` | - | 同步起始路径（全盘为 `/`） |
| `status` | `String(20)` | Index | `running` / `succeeded` / `failed` |
| `scanned_files` | `Integer` | - | 扫描文件数 |
| `scanned_folders` | `Integer` | - | 扫描目录数 |
| `marked_trashed` | `Integer` | - | 本轮标记移除的过期记录数 |
| `error` | `Text` | - | 失败错误信息 |
| `started_at` | `DateTime(tz)` | - | 开始时间 |
| `finished_at` | `DateTime(tz)` | - | 结束时间 |

---

## 分批次实现路线

### 第一批：适配层与数据存储基座（Adapter + Storage）

1. **适配层扩展**：在 `PikPakClient.list_files` 新增 `raw: bool = False`（支持 `pikpak ls --raw` 一次获取整页原始字段）。
2. **ORM 模型**：在 `storage/models.py` 定义 `CloudFile` 与 `SyncRun`。
3. **仓储层**：新建 `storage/catalog_repository.py`，实现：
   - 批量 Upsert（`on_conflict_do_update`）；
   - 按路径前缀与 `last_seen_at` 软删除过期记录；
   - 基础本地查询（按关键词、hash、source_url、统计聚合）；
   - `SyncRun` 创建与状态更新。
4. **单元测试**：补齐 `test_client.py`（`list_files(..., raw=True)`）与 `test_catalog_repository.py`。

### 第二批：采集与本地查询服务（Service）

1. **新建 `services/catalog_service.py`**：
   - 使用 BFS 遍历目标云端目录（支持全盘 `/` 或指定子目录），通过 `ls --raw` 翻页拉取；
   - 将原始响应字段映射清洗为结构化记录（解析 `size_bytes`、`params.url`、`params.duration`、`width`/`height`、RFC3339 时间等）；
   - 分页批量落库并记录 `SyncRun`，支持进度回调与取消检查；
   - 提供本地搜索、按 URL 查重、按 Hash 查重复文件、目录占用统计等服务方法。
2. **单元测试**：新建 `tests/test_catalog_service.py`（mock `PikPakClient` 验证遍历、路径拼接、清洗、断点异常不误删等）。

### 第三批：CLI 命令暴露（`pk catalog`）

1. **新建 `cli/commands/catalog.py` 并注册到 `pk`**：
   - `pk catalog sync [目录ID或/路径]`：执行同步，支持 `--json`；
   - `pk catalog search <关键词>`：本地模糊检索文件名、路径或来源链接，支持 `--type`、`--limit`、`--json`；
   - `pk catalog check-url <URL>`：检查指定资源链接是否已存在于网盘；
   - `pk catalog dupes`：按 `hash` 或 `source_url` 列出云端重复文件；
   - `pk catalog stats`：展示本地索引库文件数、总大小、最近一次同步时间。
2. **单元测试**：新建 `tests/test_catalog_cli.py`。

### 第四批：异步任务、定时调度与检索增强（Job + Cron + FTS5 + 文档）

1. **异步 Job 与 Cron**：新增 `JobKind.CATALOG_SYNC` 与处理器，支持 `pk jobs submit` / `pk worker` 后台同步及 `pk cron add` 定时刷新索引。
2. **检索增强（按需）**：为 `cloud_files` 接入 SQLite FTS5 全文检索或优化复杂查询。
3. **文档与全量验收**：更新 `README.md` 与 `docs/project-knowledge-base.md`，运行 `ruff`、`mypy`、`pytest` 全量验证。

---

## 验收标准

- 每批次完成后均补齐对应单元测试，且 `ruff check`、`ruff format --check`、`mypy`、`pytest` 全量通过。
- 全盘或指定目录同步后，`cloud_files` 正确记录 `path`、`size_bytes`、`hash`、`source_url`（来源链接）及 `raw_data`。
- 重复执行 `pk catalog sync` 幂等，不会产生重复记录；云端删除的文件在全量同步后能被正确标记 `trashed=True`。
- 同步中途失败时，不触发过期清理，保留历史有效索引。
