# PikPak 网盘文件信息知识库与本地存储方案

> 更新时间：2026-11-28
> 适用项目：`pikpak-automation`
> 数据来源：本机 PikPak 账户真实抽样（`ls --raw` / `get --raw`）

---

## 一、实测样本：不同来源的文件信息长什么样？

通过低速率抽样当前账户根目录与典型子目录，PikPak 的条目在 `--raw` 原始接口下统一返回 `drive#folder`（文件夹）与 `drive#file`（文件）两种形态，但 **`params` 字段会随文件来源不同而显著变化**：

| 来源类型 | 典型样本 | `params.platform` | `params.url` | 其他特征字段 |
| --- | --- | --- | --- | --- |
| **URL 云端下载** | `/Pornhub/.../AI Allowed Us to FUCK, StepBro!.mp4` | `"Pornhub"`（对应站点名） | 原始网页链接（如 `http://www.pornhub.com/...`） | `duration`、`width`、`height`、`platform_icon: platform_offline` |
| **磁力链接下载** | `/pc_4060备份/rarbg_db.zip` | 无（省略） | `magnet:?xt=urn:btih:...` | `global_file_kind`、`global_file_root`、`platform_icon: platform_offline` |
| **他人分享转存（文件）** | `/202601/raikun325/モデルスタイルのドM美女さんに膣内.mp4` | `"Share"` | PikPak 原分享链接 `https://mypikpak.com/s/...` | `original_share_id`、`task_id`、`platform_icon: platform_restore` |
| **他人分享转存（文件夹）** | `/My Pack/pandor_a` | `"Share"` | 无 | `original_share_id`、`kind: drive#folder` |
| **本地直接上传 / 新建目录** | `/pc_4060备份/upload_20241119` | 无 | 无 | `original_share_id: ""`，仅基础时间戳与 `db_modify_time` |

### 关键观察结论

1. **文件夹也有来源**：别人分享转存的文件夹会携带 `original_share_id` 和 `platform: "Share"`；文件夹固定 `size="0"`、`hash=""`、`medias=[]`。
2. **精简 `ls` vs 原始 `--raw`**：
   - 普通 `ls` 只返回 `id`、`name`、`parent_id`、`kind`、`size`（展示字符串）、`hash`、`modified`，**丢失了 `params`、`created_time`、`audit`、`medias`**。
   - `ls --raw` 一次翻页（如 `-l 500`）就能拿回整页条目的完整 `params` 与原始字节数 `size`，**无需对每个文件单独调用 `get --raw`**。
3. **`get --raw` 的额外价值**：主要在于按需获取/刷新带过期时间的 `links` 直链和 `medias` 多清晰度播放链接（`Original` / `720P` / `480P`），这些临时链接会过期，**不适合作为静态索引主字段**。

---

## 二、由浅入深的本地存储方案

### 第一层（入门级）：单表存储 + 索引投影（当前项目已实现）

适合 **几千 ~ 十几万条** 文件的本机个人网盘，使用单文件 **SQLite（WAL 模式）**：

- **核心表 `cloud_files`**：
  - **联合主键**：`(profile, id)`，支持多账号隔离。
  - **树形关系**：`parent_id`（邻接表）+ `path`（物化路径，如 `/202601/raikun325/xxx.mp4`）。
  - **来源与媒体热字段**：`source_url`（`params.url`）、`source_task_id`、`hash`、`size_bytes`、`duration_sec`、`width`/`height`。
  - **完整兜底**：`raw_data`（JSON 列）原封不动保存整条原始响应。
- **查询解耦**：
  - **查树形结构**：只投影查询 `id, parent_id, path, name, kind, size_bytes`（跳过 `raw_data`），在内存里 $O(N)$ 组装嵌套树（`pk catalog tree`）。
  - **查文件明细**：拿到 `id` 后按主键点查完整行与 `raw_data`（`pk catalog show <id> --raw`）。

### 第二层（进阶级）：冷热分离双表 + 来源分类字段

当文件规模达到 **数十万级** 或需要更细粒度的来源分析时，可演进为 1:1 关联的两张表：

1. **`cloud_nodes`（窄表，高频遍历）**：只存 `(profile, id)`、`parent_id`、`path`、`name`、`kind`、`size_bytes`、`trashed`、`last_seen_at`。页面小、SQLite 缓存命中率极高。
2. **`cloud_file_details`（宽表，按 ID 点查）**：存 `hash`、`mime_type`、`source_type`（归一化枚举：`url` / `magnet` / `share` / `upload`）、`source_platform`（`Pornhub` / `Share` 等）、`source_url`、`original_share_id`、`duration_sec`、`width`/`height`、`raw_data`、`detail_synced_at`。

### 第三层（专家级）：FTS5 全文检索 + 增量同步

- 为 `name`、`path`、`source_url` 建立 SQLite **FTS5 虚拟表**，把 `LIKE '%关键词%'` 的全表扫描优化为毫秒级倒排索引检索。
- 配合 `pk job cron` 定时刷新，实现本地索引与云端目录的准实时同步。

---

## 三、限流与采集最佳实践

1. **优先 `ls --raw -l 500`**：一次请求拉取 500 条原始元数据，比逐个文件调 `get --raw` 减少 99% 的请求次数。
2. **控制请求速率**：全盘同步时可在翻页/切目录之间加入短间隔（或由单 Worker 顺序拉取），遇到限流错误采用指数退避重试，避免并发轰炸 API。
3. **局部同步优先**：日常高频更新的目录（如 `/Pornhub`、`/202601`）可单独执行 `pk catalog sync "/202601"`，不必每次全盘扫描。
4. **安全防误删（批次时间戳标记法）**：遍历过程中用 `last_seen_at` 标记存活文件，**仅当整轮遍历无异常完成后**，才把同路径前缀下 `last_seen_at < 本轮开始时间` 的旧记录标记为 `trashed = True`。中途断网或限流失败时，保留历史有效索引。
