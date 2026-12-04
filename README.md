# GameDev Copilot（GDC）

需求 → 上下文装配 → 代码生成 → 评审 → 提交 → PR 描述的本地 Demo。

设计文档见仓库外 [`../whole design/`](../whole%20design/)，本仓库按
《第 16 章 本地 Demo 落地路线》逐步实现，每一步都能独立跑起来。

## 当前进度

| 步骤 | 内容 | 状态 |
|---|---|---|
| 1 | 起骨架：目录 / pyproject / compose / `.env.example` / `/health` | ✅ |
| 2 | 建三张表：`projects`、`tasks`、`task_events` + 首个迁移 | ⬜ |
| 3 | 事件与状态回放 | ⬜ |
| 4 | 跑通一个节点（MockModel + N1/N2/N6） | ⬜ |
| 5–11 | 真实模型 / 检索 / 评审 / 提交 / 界面 / 指标 / 一键演示 | ⬜ |

## 目录结构

```
gdc/
├─ apps/api/            FastAPI 入口、路由（api.main:app）
├─ packages/
│  ├─ shared/           配置、日志、枚举（本步只有配置与日志）
│  └─ core/             数据库基座、任务模型、状态机（本步只有 db 基座）
├─ migrations/          Alembic（环境已接好，暂无迁移）
├─ tests/unit/          单元测试
├─ alembic.ini
├─ docker-compose.yml   只起 PG16
├─ pyproject.toml
└─ .env.example
```

依赖方向（第 15.1 章）：`shared ← core ← api`，不允许反向或循环依赖。

## 快速开始

前置：Python 3.12、Docker（含 compose）。

```bash
# 1. 配置
cp .env.example .env

# 2. 起数据库（PG16）
docker compose up -d postgres

# 3. 装依赖（建议先建虚拟环境）
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 4. 起 API
python -m uvicorn api.main:app --reload \
  --loop shared.eventloop:selector_loop_factory --port 8080

# 5. 验证
curl http://127.0.0.1:8080/health
```

> `--loop` 是 Windows 兼容项：默认的 ProactorEventLoop 不支持 psycopg 异步，
> 换 SelectorEventLoop 才能在 Windows 上连库。Linux/macOS 带上也无副作用。
> 只想看存活探针时不带这个参数也能起。

Windows PowerShell 没有 `make` 时，直接用上面的原生命令；有 make 时可用
`make up / install / api / test / lint`。

## 接口（本步）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活探针，不依赖数据库，恒 200 |
| GET | `/v1/health` | 健康检查，附数据库连通性；不通时 `status=degraded` |
| GET | `/v1/version` | 应用版本与 schema 版本（迁移接入后回填） |

`/docs` 是自动生成的 OpenAPI 页面，契约与实现同源。

## 测试

```bash
pytest          # 单元测试，无需数据库
ruff check .    # 静态检查
mypy apps packages
```

## 约定

- 事件先行：新能力先定义"写什么事件"，再写逻辑（第 16.3 章）。
- Mock 常驻：`GDC_MODEL_MOCK=true` 是演示兜底，不删。
- 不碰真实仓库：Git 操作只在本仓库内的 bare repo 演示。
- 配置只走环境变量（前缀 `GDC_`），密钥不落库、不落代码。
