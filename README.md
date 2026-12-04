# GameDev Copilot（GDC）

需求 → 上下文装配 → 代码生成 → 评审 → 提交 → PR 描述的本地 Demo。

设计文档见仓库外 [`../whole design/`](../whole%20design/)，本仓库按
《第 16 章 本地 Demo 落地路线》逐步实现，每一步都能独立跑起来。

## 当前进度

| 步骤 | 内容 | 状态 |
|---|---|---|
| 1 | 起骨架：目录 / pyproject / compose / `.env.example` / `/health` | ✅ |
| 2 | 建三张表：`projects`、`tasks`、`task_events` + 首个迁移 + 枚举 | ✅ |
| 3 | 事件与状态回放：StateStore / 创建与详情接口 / 幂等 / 乐观锁 | ✅ |
| 4 | 跑通一个节点：ModelClient/MockModel + N1/N2/N6 + 执行器 + CLI | ✅ |
| 5–11 | 真实模型 / 检索 / 评审 / 提交 / 界面 / 指标 / 一键演示 | ⬜ |

## 目录结构

```
gdc/
├─ apps/
│  ├─ api/               FastAPI 入口、路由（api.main:app）
│  └─ cli/               `gdc` 命令行（cli.main:main）
├─ packages/
│  ├─ shared/            配置、日志、枚举（enums.py 是枚举单一来源）
│  ├─ core/              DB 模型、StateStore、ModelClient / ArtifactStore、diff 工具
│  └─ chain/             C-Code 链路：N1/N2/N6 + 节点执行器
├─ migrations/           Alembic；versions/ 下有首个迁移
├─ scripts/seed.py       种子：demo 项目 + data/demo-repo
├─ tests/unit/           不需要数据库的单元测试
├─ tests/integration/    需要本地 PG 的迁移、约束、StateStore 与链路测试
├─ alembic.ini
├─ docker-compose.yml    只起 PG16
├─ pyproject.toml
└─ .env.example
```

依赖方向（第 15.1 章）：`shared ← core ← chain ← api` / `cli`，不允许反向或循环依赖。

## 数据模型（第 15.2.3 章）

| 表 | 用途 | 关键约束 |
|---|---|---|
| `projects` | 项目（= 记忆 M1 作用域） | `key` 唯一；`engine` CHECK |
| `tasks` | 任务主表 | `state` / `level` CHECK（值来自枚举）；`trace_id` 唯一；`rev` 乐观锁 |
| `task_events` | 事件日志（唯一事实源） | `(task_id, rev)` 唯一；`idempotency_key` 唯一；`base_rev` 乐观锁 |

Demo 单用户，`teams` 表不建：`projects.team_id` 先留字段、不建外键（ADR-88）。
枚举值在 `packages/shared/enums.py`，DB 侧是 `text + CHECK`，不建 PG enum 类型。

## 快速开始

前置：Python 3.12、Docker（含 compose）、git。

```bash
# 1. 配置
cp .env.example .env

# 2. 起数据库（PG16）
docker compose up -d postgres

# 3. 装依赖（建议先建虚拟环境）
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 4. 建表 + 种子（同时创建 data/demo-repo 目标仓库）
alembic upgrade head
python scripts/seed.py             # 打印 project_id 与 demo-repo 路径

# 5. 起 API
python -m uvicorn api.main:app --reload \
  --loop shared.eventloop:selector_loop_factory --port 8080

# 6. 验证
curl http://127.0.0.1:8080/health
```

> `--loop` 是 Windows 兼容项：默认的 ProactorEventLoop 不支持 psycopg 异步，
> 换 SelectorEventLoop 才能在 Windows 上连库。Linux/macOS 带上也无副作用。
> 只想看存活探针时不带这个参数也能起。

Windows PowerShell 没有 `make` 时，直接用上面的原生命令；有 make 时可用
`make up / install / migrate / seed / api / test / lint`。

## 跑通一个节点（第四步）

目标：一条命令顺序跑 N1 → N2 → N6，产出可被 `git apply` 的 `patch.diff`。

```bash
# 1. 先通过 API 建任务（project_id 来自 seed）
curl -X POST http://127.0.0.1:8080/v1/tasks \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-4' \
  -d '{"project_id":"<seed 打印的 id>","title":"修复技能冷却负值导致的空引用","requirement":"技能冷却为负时读取剩余时间会空引用"}'

# 2. 顺序执行代码链路
gdc task run <task_id>
# 或：make run-task ID=<task_id>
```

输出示例：

```
✓ N1 上下文装配与指令化  1ms  attempt=1
✓ N2 定向生成  114ms  attempt=1  生成 1 个文件（+2/-1）
✓ N6 交付封装  1ms  attempt=1  patch.diff 已落盘
状态 RUNNING（代码链路完成；提交与 PR 在第八步）
```

产物（`./data/artifacts/{task_id}/`）：

| 文件 | 来源 | 内容 |
|---|---|---|
| `context.json` | N1 | P0–P2 上下文片段 + 结构化指令（目标/约束/验收/引用编号） |
| `generation.json` | N2 | 模型输入输出、token、符号契约、补丁统计 |
| `patch.diff` | N6 | 统一 diff，可直接 `git apply` |
| `delivery.json` | N6 | CodeDeliveryPackage 精简版：补丁引用、假设、复用提示 |

验证补丁（在 demo 目标仓库里，只 check 不应用）：

```bash
cd data/demo-repo
git apply --check ../artifacts/<task_id>/patch.diff
```

### 节点与事件

```
POST /v1/tasks ──► TaskCreated(rev=1)
gdc task run   ──► PlanGenerated（PENDING → PLANNED）
                   ├─ NodeStarted:N1 → NodeCompleted:N1（RUNNING）
                   ├─ NodeStarted:N2 → NodeCompleted:N2
                   └─ NodeStarted:N6 → NodeCompleted:N6
```

- 节点失败写 `NodeFailed`（任务 FAILED），同一节点自动重试一次；
  两次都失败则停止，不再执行下游节点。
- 三个节点都完成后再执行 `gdc task run` 会直接跳过，不重复写事件。
- 任务停在 `RUNNING` 是正确的：N6 只完成代码交付，任务级 `DELIVERED`
  要等第 8 步提交与 PR 链路跑完。

## 抽象与开关

第 16.1 章要求四个抽象先定下来，当前已落两个：

| 抽象 | 位置 | Demo 实现 | 后续替换 |
|---|---|---|---|
| `ModelClient` | `packages/core/model_client.py` | `MockModel`，固定返回可应用的补丁 | 第五步接 OpenAI 兼容模型，Mock 保留 |
| `ArtifactStore` | `packages/core/artifacts.py` | `LocalArtifactStore`，落 `./data/artifacts` | MinIO / 对象存储 |
| `Indexer` | 第六步 | — | tree-sitter + 两路召回 |
| `Notifier` | 第九步 | — | SSE / 轮询 |

`GDC_MODEL_MOCK=true`（默认）走 Mock；设为 false 时第五步之前会明确报错，
不会静默退回 Mock。

## 接口（本步）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活探针，不依赖数据库，恒 200 |
| GET | `/v1/health` | 健康检查，附数据库连通性；不通时 `status=degraded` |
| GET | `/v1/version` | 应用版本与 schema 版本（迁移接入后回填） |
| POST | `/v1/tasks` | 建任务：写 `tasks` + `TaskCreated`；带 `Idempotency-Key` 可重放 |
| GET | `/v1/tasks/{id}` | 任务详情：读事件流重放出 `state` / `rev` |
| POST | `/v1/tasks/{id}/commands` | 通用命令；当前只开 `UpdateTaskContext`，带 `base_rev` 乐观锁 |

CLI：

| 命令 | 说明 |
|---|---|
| `gdc task run <task_id>` | 顺序执行 N1/N2/N6，写事件与产物 |
| `make run-task ID=<task_id>` | 同上（需要 make） |

`/docs` 是自动生成的 OpenAPI 页面，契约与实现同源。

### 事件与状态

```
POST /v1/tasks ──► tasks 行（投影） + TaskCreated(rev=1) 事件
POST commands  ──► 追加事件（rev+1，base_rev 校验） + 更新投影
GET  /v1/tasks ──► 按 rev 折叠事件流 → state / context / rev / event_count
```

- 事件是唯一事实源；`tasks.state` 只是投影，详情页以重放结果为准。
- 幂等：`idempotency_key` 唯一，重复提交返回首次结果（POST 创建重放返回 200）。
- 乐观锁：`base_rev` 与当前 `rev` 不一致返回 409（`STATE_CONFLICT`），不覆盖写入。
- 错误统一信封：`{"error": {"code", "message", "details", "trace_id"}}`（第 15.5.1 章）。

## 迁移

```bash
alembic upgrade head     # 建/升级表
alembic downgrade -1     # 回退一步（首个迁移支持 downgrade base）
alembic current          # 当前版本
```

## 测试

```bash
pytest                 # 单元测试，不需要数据库
pytest -m integration  # 集成测试：重建 gdc_test、跑迁移、StateStore 与 N1/N2/N6 全链路
ruff check .           # 静态检查
mypy apps packages
```

集成测试默认不跑（`addopts` 里排除了 `integration` 标记）；
可用 `GDC_TEST_PG_DSN` 指向别的测试库，测试会先 drop 再 create。

## 约定

- 事件先行：新能力先定义"写什么事件"，再写逻辑（第 16.3 章）。
- 每个 PR 垂直：表 + 写入 + 接口 + 测试一起进。
- Mock 常驻：`GDC_MODEL_MOCK=true` 是演示兜底，不删。
- 不碰真实仓库：Git 操作只在 `data/demo-repo` 与临时目录里做。
- 配置只走环境变量（前缀 `GDC_`），密钥不落库、不落代码。
