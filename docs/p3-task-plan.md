# P3 体验与功能增强计划

> 更新时间：2026-11-28
> 对应路线图：[README 后续计划](../README.md#roadmap)
> 相关文档：[P2 任务计划](p2-task-plan.md)、[项目知识库](project-knowledge-base.md)、[架构设计](../ARCHITECTURE.md)
> 状态：第一批（`/` 路径解析、`pk find`、`pk trash ls/restore`）已实现并完成单测；第二、三批待按需推进

## 目标

围绕“降低对云端 ID 的强依赖”和“补齐高频自动化与命令行体验”两条主线，在现有分层架构（`cli` -> `services` -> `adapters`）上平滑扩展，不破坏既有基于 ID 的命令与脚本兼容性。

---

## 一、解决“传 ID 不友好”问题

### 1. 支持 `/` 开头的云端路径自动解析（高优先级）

- **使用方式**：
  - `pk ls "/Pack From Shared/小屁大王"`
  - `pk upload ./video.mp4 -p "/Pack From Shared/小屁大王"`
  - `pk download "/Pack From Shared/小屁大王/demo.mp4"`
  - `pk mv "/临时/a.mp4" "/归档"`
  - 同步覆盖 `mkdir -p`、`cp`、`rm`、`jobs upload/download`、`cron add`。
- **兼容与解析规则**：
  - `/` 表示根目录 `""`；**以 `/` 开头**的输入视为云端路径，由 `FileService` 沿目录层级调用 `iter_files` 逐级解析为对应 `id`。
  - **不以 `/` 开头**的输入默认仍按原生 `id` 处理，保证老脚本与既有自动化任务 100% 向后兼容。
  - 若同一目录下存在同名条目，明确报错并列出候选 `id` 供用户确认，避免误操作。
- **扩展能力**：
  - 配合路径支持 `pk mkdir "/备份/2026/11" --parents`（自动逐级创建缺失的父目录）。

### 2. 增加搜索命令 `pk find`（高优先级）

- 官方 `pikpak` CLI 未内置搜索命令，需要在 `FileService` 基于 `iter_files` 实现递归或限深遍历搜索：
  - `pk find "关键词"`（支持 `--in "/Pack From Shared"` 限定起始目录）
  - 支持 `--type file|folder`、`--max-depth`、关键字/通配符匹配与 `--json` 输出
  - 文本输出直接展示 **`完整路径 + ID + 大小`**，便于快速定位资源。

### 3. 优化 `pk ls` 输出可读性

- 对齐列宽、突出文件名与大小；按需支持 `--id-only` / `--short`（便于脚本管道拼接）并保留 `--json`。

---

## 二、实用功能扩展计划

### 1. 暴露回收站 CLI：`pk trash ls` / `pk trash restore`（高优先级）

- `FileService` 已实现 `list_trash` 与 `restore_trash`，只需在 CLI 层补齐子命令组 `trash` 并接入单测，即可支持命令行查看与恢复误删文件。

### 2. 增量目录同步：`pk sync <本地目录> <云端路径>`

- 对比本地目录与云端目标目录的文件名与大小（或哈希），跳过已存在且一致的文件，只上传新增或变更文件。
- 支持 `--dry-run` 预览变更，并可接入 `pk jobs` 与 `pk cron` 实现定时增量备份。

### 3. 目录树与占用统计：`pk tree` / `pk du`

- `pk tree [路径或ID] --depth 2`：树状展示云端目录层级结构。
- `pk du [路径或ID]`：递归统计目标目录下的文件总数与总占用空间。

### 4. 批量通配符操作

- 基于路径解析能力，支持对匹配文件执行批量下载或移入回收站，例如 `pk download "/Pack From Shared/小屁大王/*.mp4"`、`pk rm "/临时/*.tmp"`。

### 5. 本地传输任务可视化增强

- 基于已打通的 ConPTY / `pty` 真机细粒度进度，优化 `pk jobs watch` 的终端渲染（如单行进度条刷新），替代逐行刷屏输出。

---

## 建议实施顺序

1. **第一批（投入产出比最高）**：云端路径解析（`/` 开头） + `pk find` 搜索 + `pk trash ls/restore`
2. **第二批（自动化进阶）**：`pk sync` 增量同步 + 通配符批量操作
3. **第三批（体验打磨）**：`pk tree` / `pk du` + `pk ls` / `pk jobs watch` 终端展示优化
