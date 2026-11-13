# pikpak-automation

PikPak 网盘自动化工具，基于分层架构与端口适配器模式实现，支持批量上传下载、异步任务调度、CLI 命令行与 HTTP API 双入口。

## ✨ 功能特性
- 🔹 PikPak 网盘文件上传、下载、目录管理
- 🔹 异步任务队列 + 多 Worker 并发执行，支持任务重试
- 🔹 内置定时调度器，支持 Cron 表达式配置周期任务
- 🔹 CLI 命令行工具与 RESTful API 双入口，适配不同场景
- 🔹 结构化日志、统一异常体系、SQLite 持久化任务记录
- 🔹 配置与代码分离，支持 YAML 配置 + 环境变量覆盖

## 🏗️ 架构总览
项目采用**分层架构 + 端口适配器模式**，核心业务逻辑与第三方 API 完全解耦，自上而下依赖方向严格单向。

简化调用链路：
入口层 (cli/api) → 任务调度层 (tasks) → 业务服务层 (services) → 适配层 (adapters)/ 存储层 (storage) → 核心基础层 (core)

```markdown
pikpak-automation/
├── config/                # YAML 配置文件
├── src/pikpak_automation/ # 项目源码（src 布局）
│   ├── cli/               # 命令行入口（Typer）
│   ├── api/               # HTTP API 层（FastAPI）
│   ├── services/          # 业务服务层
│   ├── tasks/             # 任务调度层（队列+Worker+定时）
│   ├── adapters/pikpak/   # PikPak 网盘适配层
│   ├── storage/           # 数据持久层（SQLAlchemy）
│   └── core/              # 核心基础组件（配置、日志、异常）
├── tests/                 # 单元测试
├── data/                  # 运行时数据（日志、数据库）
├── pyproject.toml         # 项目元数据与依赖管理
├── .env.example           # 环境变量模板
├── README.md              # 本文档
└── ARCHITECTURE.md        # 完整架构设计文档
```