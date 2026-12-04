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
| 6 | 检索与上下文装配：tree-sitter 索引 + 符号/关键词两路 + RRF + P0–P3 预算裁剪 | ✅ |
| 7 | 评审与门禁：R1 解析 diff + R2 三条规则 + R6 报告 + G2 增量静态检查与 hash 匹配 | ✅ |
| 8–11 | 提交 / 界面 / 指标 / 一键演示 | ⬜ |

## 目录结构

```
gdc/
├─ apps/
│  ├─ api/               FastAPI 入口、路由（api.main:app）
│  └─ cli/               `gdc` 命令行（cli.main:main）
├─ packages/
│  ├─ shared/            配置、日志、枚举（enums.py 是枚举单一来源）
│  ├─ core/              DB 模型、StateStore、ModelClient / ArtifactStore、diff 工具
│  │                     code_parser.py（tree-sitter C#）、indexer.py、retrieval.py
│  │                     review.py / review_rules.py（R1/R2）、gate.py（G2）
│  └─ chain/             C-Code：N1/N2/N6；C-Review：R1/R2/R6 + G2 门禁
├─ migrations/           Alembic；versions/ 下有表结构迁移
├─ scripts/seed.py       种子：demo 项目 + data/demo-repo + 代码索引
├─ scripts/dev_openai_stub.py  本地 OpenAI 兼容网关（仅离线联调）
├─ tests/unit/           不需要数据库的单元测试
├─ tests/integration/    需要本地 PG 的迁移、约束、StateStore、链路与检索测试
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
| `code_files` | 代码索引：文件与 sha | `(project_id, path)` 唯一；项目删除级联 |
| `code_symbols` | 代码索引：符号表 | `fqn` 前缀索引；文件删除级联 |

Demo 单用户，`teams` 表不建：`projects.team_id` 先留字段、不建外键（ADR-88）。
枚举值在 `packages/shared/enums.py`，DB 侧是 `text + CHECK`，不建 PG enum 类型。
`code_*` 表对应第 15.2.3 章的代码索引；Demo 只建两路召回用得到的 `code_files` /
`code_symbols`，向量表与 `code_edges` 留到接 R2/R3 时再加。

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

# 4. 建表 + 种子（创建 data/demo-repo 目标仓库，并建一份代码索引）
alembic upgrade head
python scripts/seed.py             # 打印 project_id、demo-repo 路径与索引版本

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
✓ N1 上下文装配与指令化  13ms  attempt=1
    装配 4 段上下文（P0 3 / P1 1 / P2 0），裁剪 1 段
    预算 129 tok，裁剪 1 段，检索 12ms
✓ N2 定向生成  110ms  attempt=1  tokens=332/355
    生成 1 个文件（+2/-1），模型 gdc-mock-codegen-v1（1 次尝试，0ms）
✓ N6 交付封装  1ms  attempt=1
    交付 1 个文件（+2/-1），patch.diff 已落盘
状态    RUNNING（代码链路完成；提交与 PR 在第八步）
上下文  F:\mi\project\gdc\data\artifacts\<task_id>\context.json
patch   F:\mi\project\gdc\data\artifacts\<task_id>\patch.diff
验证    cd data/demo-repo && git apply --check ..\artifacts\<task_id>\patch.diff
```

> N1 的"裁剪 1 段"来自第六步的 P0–P3 预算（默认 140 tok）：候选
> `UpdateCooldown` 优先级 P1、放不下，被记录进 `dropped`；细节见
> [检索与上下文装配（第六步）](#检索与上下文装配第六步)。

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

## 检索与上下文装配（第六步）

目标：给定一句需求，N1 能从目标仓库召回目标符号，按 P0–P3 装进预算；
节点事件与 `context.json` 能回答"用了哪几段、裁了哪几段、为什么"。

链路位置：

```
gdc index build ──► code_files / code_symbols（tree-sitter 解析 C#）
POST /v1/retrieve ─┐
gdc task run       ├─► R1 符号精确 + R5 关键词 → RRF 融合 → P0–P3 裁剪
N1 装配            ┘        └─► context.json + NodeCompleted.facts
```

### 建索引

`python scripts/seed.py` 会顺手建一次索引；也可以显式重建：

```bash
gdc index build                      # 文件 sha 没变就跳过
gdc index build --force              # 强制重建
gdc index build --root ../my-repo --project-id <uuid>   # 换仓库（Demo 不推荐）
# 或：make index
```

输出示例：

```
项目    7e0aa343-cb30-4f41-a799-43c33f00d9d2
仓库    F:\mi\project\gdc\data\demo-repo
结果    未变化（sha 一致，跳过）  文件=1 符号=4  索引版本=iv_02fc732c  耗时=6ms
```

索引口径（第 15.2.3 章）：`fqn = 命名空间.类型.成员`，`start_line` / `end_line`
为 1-based 闭区间；Demo 只索引 `.cs`，跳过 `.git` / `bin` / `obj` / `Library` 等目录。
索引只读目标仓库，不写用户代码。

### 两路召回与融合

- **R1 符号精确**：显式标识符（`Battle.Skill.CoolDown`）与中文术语映射后的
  符号查询，按 `fqn` / 名称 / 前缀分级打分；
- **R5 关键词**：在符号名、签名、docstring 与符号正文里做词项覆盖 + 词频；
- 两路各自排名后用 RRF 融合：`score = Σ w × 1/(60 + rank)`，R1 权重 1.0、
  R5 权重 0.6，归一化到 0–1；不直接相加（第 10.5.5 章）。
- 中文 → 检索词走内置术语表（`term_map:project` 的 Demo 兜底）：
  `技能 → skill`、`冷却 → cooldown`、`剩余时间 → remaining` 等。

### N1 装配与预算裁剪

```bash
gdc task run <task_id>
```

```
✓ N1 上下文装配与指令化  13ms  attempt=1
    装配 4 段上下文（P0 3 / P1 1 / P2 0），裁剪 1 段
    预算 129 tok，裁剪 1 段，检索 12ms
```

- **P0 永不裁**：需求原文、目标类型骨架、目标符号本体；
- **P1 只引用化**：装不下时保留一行引用，不硬删；
- **P2 / P3 可丢**：先丢低优先级、再丢低分；
- 每次装配把 `used` / `dropped` / `degraded` 写进 `NodeCompleted.facts`，
  同时落 `context.json`。裁剪记录包含 `frag_id`、`priority`、`source`、
  `score`、`tokens_est` 与 `reason`（`budget` / `top_k`）。

想稳定看到裁剪，把预算调小：

```powershell
$env:GDC_CONTEXT_BUDGET_TOKENS="120"
gdc task run <task_id>      # P1 方法/属性会被引用化或丢弃，事件里能看到原因
```

| 配置 | 默认 | 说明 |
|---|---|---|
| `GDC_RETRIEVAL_ENABLED` | `true` | 关掉后 N1 回退第四步的写死上下文 |
| `GDC_RETRIEVAL_TOP_K` | `8` | 融合后最多带几个候选片段 |
| `GDC_CONTEXT_BUDGET_TOKENS` | `140` | 片段预算（不含模型输出预留） |
| `GDC_INDEX_MAX_FILE_BYTES` | `512000` | 单文件索引上限 |

检索不可用（仓库没起、索引为空、没有命中目标符号）时 **N1 不阻断链路**：
回退写死上下文，并在事件 `retrieval.fallback` / `fallback_reason` 里明确标记。

### `POST /v1/retrieve`

```bash
curl -X POST http://127.0.0.1:8080/v1/retrieve \
  -H 'Content-Type: application/json' \
  -d '{
    "task_id": "<task_id>",
    "node": "N1",
    "overrides": { "query": "技能冷却负值导致的空引用" },
    "budget": { "tokens": 140 }
  }'
```

> Windows PowerShell 直接传中文容易按控制台编码发送；用 Python `httpx` /
> `requests` 的 `json=`，或先把 JSON 存成 UTF-8 文件再用 `curl --data-binary @file`。

返回（节选）：

```json
{
  "req_id": "rq_51428c8c1d",
  "frag_set_id": "fs_63c0967958",
  "index_ver": "iv_02fc732c",
  "fragments": [
    { "frag_id": "fr_req", "consume_kind": "requirement",
      "payload": { "priority": "P0", "symbol": null },
      "sources": ["task"], "score": 1.0, "scope": "task", "trust": "code" },
    { "frag_id": "fr_7b45a177", "consume_kind": "code_snippet",
      "payload": { "priority": "P0", "symbol": "Battle.Skill",
                   "path": "Assets/Scripts/Battle/Skill.cs", "start_line": 5, "end_line": 15 },
      "sources": ["R1", "R5"], "score": 0.9836, "scope": "project", "trust": "code" }
  ],
  "dropped": [
    { "frag_id": "fr_cb42d772", "reason": "budget", "priority": "P1",
      "symbol": "Battle.Skill.UpdateCooldown", "tokens_est": 41 }
  ],
  "stats": { "routes": { "R1": 4, "R5": 4 }, "candidates": 4,
             "budget_tokens": 140, "used_tokens": 129 },
  "degraded": true,
  "elapsed_ms": 8
}
```

`stats.routes` 是两路各自候选数；`degraded` 为真表示发生过预算裁剪/引用化
（`dropped` 里能看到具体是谁）。`frag_id` 由 `项目 + 路径 + fqn + 行号` 生成，
同一份代码重复检索稳定不变。

### 实现与版本

| 文件 | 内容 |
|---|---|
| `packages/core/code_parser.py` | tree-sitter C# 解析：文件 → 符号（fqn / 行号 / docstring） |
| `packages/core/indexer.py` | `Indexer` 抽象 + `DbCodeIndexer`（整项目重建，sha 未变则跳过） |
| `packages/core/retrieval.py` | QueryBundle、R1/R5、RRF、P0–P3 预算、`Retriever` |
| `apps/api/routers/retrieve.py` | `POST /v1/retrieve` |
| `packages/chain/codegen.py` | N1 注入 `Retriever`，记录 used / dropped |

版本说明：设计文档第 2.8 章要求 tree-sitter 锁 0.23.x，但
`tree-sitter-c-sharp 0.23.5` 的语言 ABI 是 15，必须配 `tree-sitter >= 0.25`。
因此 `pyproject.toml` 锁的是 **tree-sitter 0.25.2 + grammar 0.23.5** 这一对，
升级仍按 O3（影子 + 全量回归）走，不能随手 `-U`。

## 评审与门禁（第七步）

目标：N6 交付的 `patch.diff` 先过 R1/R2/R6 出确定性报告，再由 G2 做增量检查与
hash 匹配；**含空实现的 patch 必须被门禁挡住**，含魔数的 patch 至少出 warning。

链路位置：

```
gdc task run ──► patch.diff
                    │
gdc review run ──► R1 解析 diff ──► R2 三条规则 ──► R6 报告（verdict）
                                                       │
                                                       ▼
                                                   G2 门禁（五项检查）
                                                       │
                                      review.json / gate.json / NodeCompleted
```

### 跑一次评审

```bash
gdc review run <task_id>
# 或：make review ID=<task_id>
```

输出示例：

```
✓ R1 评审预处理与技术栈识别  0ms  attempt=1
    解析 1 个文件（csharp×1），可评审 1 个，排除 0 个
✓ R2 规则校验  0ms  attempt=1
    3 条规则命中 0 个问题（severe 0 / warning 0）
✓ R6 评审报告  0ms  attempt=1
    评审结论 approve：severe 0 / warning 0 / suggestion 0
✓ G2 增量质量门禁  0ms  attempt=1
    门禁 pass：五项检查（pass 5 / warn 0 / block 0），阻断项 0
评审    approve  severe=0 warning=0 suggestion=0
hash    8471660cb438
门禁    pass  review_hash=8471660cb438 current_hash=8471660cb438
  incremental_static   pass   {"files": 1, "added_lines": 2, ...}
  ...
```

评审与门禁产物都落在 `./data/artifacts/{task_id}/`：

| 文件 | 节点 | 内容 |
|---|---|---|
| `review_scope.json` | R1 | 逐文件语言/改动性质/可判定性 + 新增行 |
| `rule_result.json` | R2 | 三条规则的违规清单与 zero-tolerance 计数 |
| `review.json` | R6 | `ReviewReport`：execution / verdict / stats / issues / coverage / hash |
| `gate.json` | G2 | `GateResult`：五项检查、阻断项、review/current hash |

### R2 三条规则

只查**新增行**（第 9.2.2 章"只查改动"），避免历史债务淹没本次提交。

| 规则 | 判定 | 级别 | fix_kind |
|---|---|---|---|
| `rule.review.naming-01` | public 类型/成员/字段不是 PascalCase | warning | `auto_safe` |
| `rule.review.magic-number-01` | 裸数字（`0/1/-1` 与 `const` 声明除外） | warning | `guided` |
| `rule.review.empty-impl-01` | 空方法体、只返回 null/default、`NotImplementedException` | **severe** | `manual` |

`empty-impl` 是 zero-tolerance：命中即 severe，不降级、不豁免、不与其他问题合并。
R1 会排除生成代码（`Generated/`、`*.g.cs`）与非 C# 文件；排除项计入
`coverage.excluded`，不进入通过率分母。

### verdict 确定性

```
verdict =
  reject        if severe > 0
  conditional   if warning > threshold（默认 5，GDC_REVIEW_WARNING_THRESHOLD）
  approve       if severe == 0 且 warning <= threshold
```

verdict 是规则的函数，不由模型或调用方决定；R4 的四键排序
（severity ↓ → 文件 → 行号 ↑ → rule_id）保证同输入报告顺序一致。
warning 阈值可用 `GDC_REVIEW_WARNING_THRESHOLD`（默认 5）调整。

### G2 五项检查

| 检查 | 内容 | 阻断条件 |
|---|---|---|
| `incremental_static` | 对当前 patch 新增行重跑 R2 | 有 severe |
| `review_gate` | 评审 hash == 当前 hash，且 verdict 可放行 | hash 不匹配 / reject / severe>0 |
| `meta_check` | 新增 Unity 资产必须有 `.meta`（M1） | 缺 `.meta` |
| `asset_valid` | 资源合法性；Demo 未接解析器时无资源即 pass | Demo 不阻断 |
| `dependency` | 改动完整性占位 | Demo 不阻断 |

门禁结论：任一项 `block` 则整体 `block`；否则有 `warn` 则 `warn`；否则 `pass`。
`review_gate` 的 hash 匹配是"改了代码没重评就不放行"的机器保证。

### 离线验证规则（不写事件）

`gdc review check` 直接评审一个 patch 文件，用于规则回归和演示：

```bash
gdc review check --patch examples/review/magic.patch
# 评审 approve（warning=1），门禁 warn：incremental_static 报魔数

gdc review check --patch examples/review/empty.patch
# 评审 reject（severe=1），门禁 block：incremental_static / review_gate 都阻断
# 退出码 1，可直接用于 CI 式校验
```

| 示例 | 预期 |
|---|---|
| `examples/review/magic.patch` | warning + 门禁 `warn`（不阻断） |
| `examples/review/empty.patch` | severe + 门禁 `block`（退出码 1） |

### `POST/GET /v1/tasks/{id}/review`

```bash
curl -X POST http://127.0.0.1:8080/v1/tasks/<task_id>/review
curl http://127.0.0.1:8080/v1/tasks/<task_id>/review
```

- POST 跑 R1/R2/R6 + G2，写 `NodeCompleted` 事件与四个产物；
- GET 只读最近一次 `review.json` / `gate.json`，界面轮询不会重复触发；
- 还没跑 N6 时 POST 返回 409 `STATE_CONFLICT`；没有报告时 GET 返回 404 `NOT_FOUND`；
- G2 阻断时 `NodeCompleted:G2` 的 `status=blocked`，任务状态仍是 `RUNNING`
  ——门禁只拦提交，不把任务判死（第八步提交链路再消费该结论）。

### 实现与事件

| 文件 | 内容 |
|---|---|
| `packages/core/review.py` | diff 解析（含新增行行号）、R1 scope、hash、四键排序、verdict、ReviewReport |
| `packages/core/review_rules.py` | R2 三条规则，只扫 `reviewable` 文件的新增行 |
| `packages/core/gate.py` | G2 五项检查、review/current hash 匹配、阻断项 |
| `packages/chain/review.py` | R1/R2/R6/G2 节点与 `run_review_chain`（同 hash 幂等） |
| `apps/api/routers/reviews.py` | `POST/GET /v1/tasks/{id}/review` |

```
gdc review run ──► PlanGenerated(chain.review)
                   ├─ NodeStarted:R1 → NodeCompleted:R1
                   ├─ NodeStarted:R2 → NodeCompleted:R2
                   ├─ NodeStarted:R6 → NodeCompleted:R6
                   └─ NodeStarted:G2 → NodeCompleted:G2（status=pass/warn/blocked）
```

同一 `review_hash` 重复执行直接跳过；补丁变了 hash 不同，会自动重评并重跑门禁。

## 抽象与开关

第 16.1 章要求四个抽象先定下来，当前已落三个：

| 抽象 | 位置 | Demo 实现 | 后续替换 |
|---|---|---|---|
| `ModelClient` | `packages/core/model_client.py` | `MockModel` / `OpenAICompatibleModel` + 回退包装 | 多模型网关 |
| `ArtifactStore` | `packages/core/artifacts.py` | `LocalArtifactStore`，落 `./data/artifacts` | MinIO / 对象存储 |
| `Indexer` | `packages/core/indexer.py` | `DbCodeIndexer`：tree-sitter C# + `code_files` / `code_symbols` | 向量索引、多语言、增量 |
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
| POST | `/v1/retrieve` | 统一检索入口：两路召回 + RRF + P0–P3 裁剪，返回 `frag_id` / `score` / `sources` |
| POST | `/v1/tasks/{id}/review` | 跑 R1/R2/R6 + G2，返回报告与门禁结论 |
| GET | `/v1/tasks/{id}/review` | 读最近一次 `review.json` / `gate.json` |

CLI：

| 命令 | 说明 |
|---|---|
| `gdc task run <task_id>` | 顺序执行 N1/N2/N6，写事件与产物（N1 走检索） |
| `gdc index build [--force] [--root PATH]` | tree-sitter 重建项目索引；sha 未变自动跳过 |
| `gdc review run <task_id>` | 跑 R1/R2/R6 + G2，写评审与门禁事件/产物 |
| `gdc review check --patch PATH` | 离线评审一个 patch，不写事件；门禁 block 时退出码 1 |
| `make run-task ID=<task_id>` | 同上（需要 make） |
| `make review ID=<task_id>` | 同上（需要 make） |
| `make review-check PATCH=<path>` | 同上（需要 make） |
| `make index` | 同上（需要 make） |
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
alembic downgrade -1     # 回退一步（每个迁移都支持 downgrade）
alembic current          # 当前版本
```

当前两个迁移：`projects / tasks / task_events`，以及第六步的
`code_files / code_symbols`。第七步没有新增表：评审报告与门禁结论是节点产物
（`review.json` / `gate.json`）+ `NodeCompleted` 事件，符合事件溯源口径。

## 测试

```bash
pytest                 # 单元测试，不需要数据库
pytest -m integration  # 集成测试：重建 gdc_test、跑迁移、StateStore、链路、索引与检索
ruff check .           # 静态检查
mypy apps packages
```

单元测试覆盖：解析器符号口径、Query 改写、RRF/预算裁剪、`POST /v1/retrieve` 契约、
R1 diff 解析、R2 命名/魔数/空实现、R6 verdict 与 hash、G2 五项检查与阻断。
集成测试覆盖：索引幂等与重建、N1 真实检索装配（used / dropped 落事件）、
检索不可用时的回退、评审链路 R1/R2/R6/G2 落事件与幂等。

集成测试默认不跑（`addopts` 里排除了 `integration` 标记）；
可用 `GDC_TEST_PG_DSN` 指向别的测试库，测试会先 drop 再 create。

## 约定

- 事件先行：新能力先定义"写什么事件"，再写逻辑（第 16.3 章）。
- 每个 PR 垂直：表 + 写入 + 接口 + 测试一起进。
- Mock 常驻：`GDC_MODEL_MOCK=true` 是演示兜底，不删。
- 不碰真实仓库：Git 操作只在 `data/demo-repo` 与临时目录里做。
- 配置只走环境变量（前缀 `GDC_`），密钥不落库、不落代码。
