# P4 本地批量压缩（7-Zip）计划

> 更新时间：2026-11-28
> 相关文档：[P3 任务计划](p3-task-plan.md)、[项目知识库](project-knowledge-base.md)
> 状态：方案已确认，待实现

## 目标

上传到 PikPak 之前，调用本机 `7z` 对本地文件批量压缩，并可自动衔接上传。沿用现有分层（`cli -> services -> adapters`）和 Job 机制，不破坏现有命令。

## 已确认的决策

| 决策点 | 结论 |
|---|---|
| 场景 | 压缩 → 上传流水线 |
| 粒度 | 源目录**第一层**的每个子文件/子目录各压成一个独立压缩包 |
| 执行 | 新增 `compress` Job 类型，由 Worker 异步执行，支持进度、取消、重试、Cron |
| 流水线 | 压缩 Job 成功后派生 `upload` Job，每步独立重试和取消 |
| 参数 | 格式（7z/zip）、级别、分卷大小、密码、`delete_source`；默认值可在 `settings.yaml` 配置，命令行可覆盖 |
| 密码 | 不写入 payload（避免明文入库）。从环境变量或配置读取，CLI 交互输入，用 `-p` 传给 7z |
| 命名 | `<源名>.<格式>`；已存在则跳过，`--overwrite` 覆盖 |
| 失败 | 单项失败不影响其他项，最终汇总失败列表，Job 标记失败以便重试 |
| 删除源 | 默认不删。开启后须 `7z t` 校验通过，且（如启用上传）上传成功后才删 |

## 设计

### payload 草案

```json
{
  "source_dir": "D:/data/in",
  "output_dir": "D:/data/out",
  "format": "7z",
  "level": 5,
  "volume_size": "500m",
  "overwrite": false,
  "delete_source": false,
  "upload": {"parent_id": "...", "profile": null}
}
```

`password` 不出现在 payload 中。

### 模块

| 层 | 文件 | 职责 |
|---|---|---|
| adapters | `adapters/sevenzip/runner.py` | 定位 `7z`（`sevenzip_path` → PATH → 常见安装目录）；拼命令；用 `-bsp1` 解析进度；支持取消并终止子进程；`7z t` 校验 |
| services | `services/compress_service.py` | 扫描第一层子项；命名与跳过；逐项压缩、校验；汇总结果；删除源 |
| tasks | `tasks/models.py`、`tasks/handlers.py` | `JobKind.COMPRESS`；`compress` handler（复用 `_run_streaming`）；成功后派生 upload Job |
| cli | `cli/commands/compress.py` | `pk compress run`（同步）、`pk compress submit`（提交 Job）；支持 `pk cron add` |
| core | `core/config.py`、`config/settings.example.yaml` | `sevenzip_path`、`compress_format`、`compress_level` 等默认值 |

### 关键行为

- **进度**：整体进度 = (已完成项数 + 当前项百分比) / 总项数，映射到 0–1。
- **分卷**：一个压缩项可能产出多个文件（`.7z.001` …），派生 upload 时需全部纳入。
- **取消**：终止 7z 子进程并清理未完成的压缩包。
- **重试**：重试时已存在的压缩包按命名策略跳过，不会重复压缩。注意半成品需先清理（取消或失败时删除）。
- **删除源**：校验通过 → 上传成功 → 才删除。派生 upload Job 的成功回调或结果检查负责最终删除，需在实现时确定具体机制。

### 风险

- `-p` 传密码时，密码会出现在进程命令行，同机其他进程可见。7z 无 stdin 读密码选项，属已知取舍，需在文档中说明。
- 派生 Job 与“上传成功后删源”存在跨 Job 的依赖，需要设计好状态传递。
- Windows 路径含空格、中文、特殊字符时的参数转义。

## 实施步骤

1. **适配层**：实现 `sevenzip` runner，加配置项，并用 mock 子进程做单测。
2. **服务层**：`CompressService`（扫描、命名、跳过、校验、汇总、删源）及单测。
3. **任务层**：`JobKind.COMPRESS`、`compress` handler、派生 upload Job，补取消、重试和进度测试。
4. **CLI**：`pk compress run/submit`、密码交互输入，并确认 Cron 可用。
5. **文档与验收**：更新 README、知识库和配置示例，运行 ruff、mypy、pytest，用本机 `7z` 做一次真实验收。

## 验收标准

- 对含多个子文件/子目录的测试目录，生成对应数量的压缩包，`7z t` 校验通过。
- 已存在压缩包时默认跳过；加 `--overwrite` 时重新压缩。
- 单项失败时其余项继续执行，Job 失败并列出失败项。
- 取消后 7z 进程退出，且无残留半成品。
- 开启 `delete_source` 时，仅在校验（及上传）成功后才删除源。
- 密码不出现在数据库和日志中。
- ruff、mypy、pytest 全部通过。
