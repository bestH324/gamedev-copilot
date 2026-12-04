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
| 5 | 接真实模型：OpenAI 兼容网关 + JSON Schema 校验 + 重试 + token/耗时 | ✅ |
| 6–11 | 检索 / 评审 / 提交 / 界面 / 指标 / 一键演示 | ⬜ |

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
├─ scripts/dev_openai_stub.py  本地 OpenAI 兼容网关（仅离线联调）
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
✓ N2 定向生成  118ms  attempt=1  tokens=1234/567
    生成 1 个文件（+2/-1），模型 gpt-4.1（1 次尝试，115ms）
✓ N6 交付封装  1ms  attempt=1  patch.diff 已落盘
状态 RUNNING（代码链路完成；提交与 PR 在第八步）
```

产物（`./data/artifacts/{task_id}/`）：

| 文件 | 来源 | 内容 |
|---|---|---|
| `context.json` | N1 | P0–P2 上下文片段 + 结构化指令（目标/约束/验收/引用编号） |
| `generation.json` | N2 | 模型输入输出、token、耗时、重试次数、回退标记、符号契约、补丁统计 |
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

## 接真实模型（第五步）

节点代码不变，只换 `ModelClient` 的实现。`MockModel` 保留为离线兜底开关。

### 配置

```bash
GDC_MODEL_MOCK=false
GDC_MODEL_GATEWAY_URL=https://api.openai.com/v1   # 填到 /v1 为止
GDC_MODEL_DEFAULT=gpt-4.1
GDC_MODEL_API_KEY=...                              # 只从环境注入，不写进 .env
GDC_MODEL_JSON_RETRIES=2                           # 首答 + 最多 2 次修正
GDC_MODEL_JSON_MODE=true                           # 网关不认 response_format 时设 false
GDC_MODEL_FALLBACK_MOCK=true                       # 不可达/限流/5xx 时回退 Mock
```

| 开关 | 默认 | 行为 |
|---|---|---|
| `GDC_MODEL_MOCK` | `true` | `true` 完全离线；`false` 走真实网关 |
| `GDC_MODEL_FALLBACK_MOCK` | `true` | 只兜网络类错误，不掩盖"模型输出质量差" |
| `GDC_MODEL_JSON_RETRIES` | `2` | 输出不合格时把校验错误回灌给模型再试 |

实现要点：

- 只依赖 `POST {gateway}/chat/completions`，OpenAI 兼容即可，不绑厂商；
- 输出用 `GenerationResult.model_json_schema()` 做 JSON Schema 校验，
  不是只判断"能不能 parse"；
- 校验失败时把错误路径与原因作为下一轮修复提示，最多修正两次；
- 4xx（如 401）立即失败，不重试也不回退，避免把配置错误伪装成成功；
- token / 耗时 / 重试次数写入 `NodeCompleted.metrics` 与 `generation.json`：
  `tokens_in`、`tokens_out`、`tokens_total`、`model_latency_ms`、
  `model_attempts`、`model_fallback`。

### 无外网验证：stub + 断网回退

仓库带一个 OpenAI 兼容的本地 stub，首次请求**故意**返回缺字段的 JSON，
第二次才返回合法结果，用来验证真实 HTTP 路径上的 Schema 校验与修正：

```powershell
# 终端 A
python scripts/dev_openai_stub.py          # 127.0.0.1:8099

# 终端 B
$env:GDC_MODEL_MOCK="false"
$env:GDC_MODEL_GATEWAY_URL="http://127.0.0.1:8099/v1"
$env:GDC_MODEL_API_KEY="local-stub"
gdc task run <task_id>
```

预期：N2 节点 `attempt=1`（执行器没有重跑），模型侧 `attempts=2`；
`generation.json` 的 `validation_errors` 能看到第一次失败原因。

断网回退（把网关指向一个关闭的端口）：

```powershell
$env:GDC_MODEL_GATEWAY_URL="http://127.0.0.1:1/v1"
$env:GDC_MODEL_TIMEOUT_S="2"
gdc task run <task_id>
```

预期：N2 摘要出现"网关不可用已回退 Mock"，CLI 额外打印回退提示，
链路仍产出可 `git apply` 的补丁，事件里 `model_fallback=true`。

> stub 只用于验证协议、校验、重试与回退，不代表真实模型的生成质量。
> 换成真实网关时只改 `GDC_MODEL_GATEWAY_URL / GDC_MODEL_DEFAULT / GDC_MODEL_API_KEY`。

## 抽象与开关

第 16.1 章要求四个抽象先定下来，当前已落两个：

| 抽象 | 位置 | Demo 实现 | 后续替换 |
|---|---|---|---|
| `ModelClient` | `packages/core/model_client.py` | `MockModel` / `OpenAICompatibleModel` + 回退包装 | 多模型网关 |
| `ArtifactStore` | `packages/core/artifacts.py` | `LocalArtifactStore`，落 `./data/artifacts` | MinIO / 对象存储 |
| `Indexer` | 第六步 | — | tree-sitter + 两路召回 |
| `Notifier` | 第九步 | — | SSE / 轮询 |

`GDC_MODEL_MOCK=true`（默认）走 Mock；设为 false 时必须配置网关。网关不可达
且 `GDC_MODEL_FALLBACK_MOCK=true` 时自动回退 Mock，并在事件与 CLI 摘要里标记，
不会静默切换。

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
| `make model-stub` | 起本地 OpenAI 兼容网关，离线联调真实 HTTP 路径 |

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
