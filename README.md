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
| 8 | 提交与 PR：G1 分支 + G3 提交消息 + G4 临时索引提交 + G6 九段式 `PR.md` + TraceID 三处注入 | ✅ |
| 9 | 界面：三栏工作台 + 12 节点时间线 + 节点详情四 Tab + 重试/跳过/应用补丁 + 交付页 + G7 交付报告 | ✅ |
| 10–11 | 指标与归因 / 一键演示 | ⬜ |

## 目录结构

```
gdc/
├─ apps/
│  ├─ api/               FastAPI 入口、路由（api.main:app）
│  ├─ cli/               `gdc` 命令行（cli.main:main）
│  └─ web/               单页工作台：index.html / app.js / style.css（/ui/）
├─ packages/
│  ├─ shared/            配置、日志、枚举（enums.py 是枚举单一来源）
│  ├─ core/              DB 模型、StateStore、ModelClient / ArtifactStore、diff 工具
│  │                     code_parser.py（tree-sitter C#）、indexer.py、retrieval.py
│  │                     review.py / review_rules.py（R1/R2）、gate.py（G2）
│  │                     branch.py / commit_message.py / commit.py / pr.py / git_repo.py
│  │                     nodeview.py（工作台读模型）、delivery.py（G7 交付报告）
│  └─ chain/             C-Code：N1/N2/N6；C-Review：R1/R2/R6 + G2 门禁
│                         C-Commit：G1/G3/G4/G6/G7（分支 / 消息 / 提交 / PR / 交付）
│                         ops.py（界面重试与跳过）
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

# 7. 打开工作台
# 浏览器访问 http://127.0.0.1:8080/ui/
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

## 提交与 PR（第八步）

目标：G2 放行后，任务在**本地裸仓库**里落一个真实提交与一个分支，并生成九段式
`PR.md`；commit footer、事件 facts、PR 三处都带同一个 Trace-ID。

链路位置：

```
gdc commit run ──► G1 分支（裸仓库 + 命名校验 + 基线 sha）
                    │
                    ├─► G3 提交消息（type/scope/subject + Refs + Trace-ID）
                    │
                    ├─► G4 临时索引提交（H1–H9 钩子）
                    │
                    ├─► G6 PR.md（九段式）+ pr.json
                    │
                    └─► G7 delivery_report.json（交付报告 + 效能快照）
                              │
                   ChainResultPromoted（stage=delivered）→ 任务 DELIVERED
```

### 跑一次提交

```bash
gdc commit run <task_id>
# 或：make commit ID=<task_id>
```

前置：已执行 `gdc task run` 与 `gdc review run`，且门禁结论不是 `block`。
输出示例：

```
✓ G1 分支创建与命名校验  11ms  attempt=1
    分支 fix/0.1.0/TASK-438329CD-skill-cooldown（基线 c166fdb，新建）
✓ G3 规范化提交内容  0ms  attempt=1
    fix(battle): 修复技能冷却负值导致的空引用（14 字符，scope 候选 3 路）
✓ G4 本地提交与前置钩子  207ms  attempt=1
    提交 71bf308 到 fix/0.1.0/TASK-438329CD-skill-cooldown，1 个文件（+2/-1），钩子 pass 5 / skipped 4
✓ G6 PR 描述生成  1ms  attempt=1
    PR pr_17379931a67d：九段描述，head 71bf308，回滚 git revert 71bf3088...
✓ G7 结果交付与效能沉淀  1ms  attempt=1
    交付报告 dr_...：1 个文件（+2/-1），门禁 pass
状态    DELIVERED
分支    fix/0.1.0/TASK-438329CD-skill-cooldown
提交    71bf3088ebdc6e1119248f46cf2e1ede8889356e（base c166fdb）
钩子    pass 5 / skipped 4 / failed 0（H1–H9，失败不产生提交）
PR 文件 F:\mi\project\gdc\data\artifacts\<task_id>\PR.md
验证    git --git-dir=data/demo-repo.git log --all --grep=GDC-TASK-438329CD-1779ed4
```

### 两个仓库、一个临时索引

| 路径 | 角色 | 谁写 |
|---|---|---|
| `./data/demo-repo` | 目标仓库工作区，只作为基线来源 | `scripts/seed.py` / 人工 |
| `./data/demo-repo.git` | 本地裸仓库，分支与提交落在这里 | G1 / G4 |
| 系统临时目录 `gdc-index-*` | 临时索引 + patch + 消息文件 | G4，结束后整体删除 |

G4 不 `git add`、不切分支、不 checkout 工作区：

```
read-tree <base_sha>                          # 临时索引从基线开始
git apply --cached --whitespace=nowarn patch  # 只写索引，不落工作区
git write-tree                                # 内容树
git commit-tree <tree> -p <base_sha> -F msg   # 提交对象
git update-ref refs/heads/<branch> <sha> <old>  # 带旧值校验，防并发覆盖
```

任一钩子 failed → 不执行 `update-ref`：分支不前进、工作区不改、临时目录丢弃，
不会留下半提交状态（第 9.4.4 章）。

### 分支与提交消息

分支名是可执行正则（第 9.1.1 章）：

```
{type}/{version}/{task_no}-{slug}
例：fix/0.1.0/TASK-438329CD-skill-cooldown
```

| 段 | 来源 | 校验 |
|---|---|---|
| `type` | 需求关键词（修复→fix / 新增→feat / 优化→perf / 重构→refactor …） | `CommitType` 枚举，可用 `--type` 覆盖 |
| `version` | `GDC_COMMIT_DEFAULT_VERSION`（默认 `0.1.0`；真实系统取 `projects.current_version`） | `\d+\.\d+\.\d+` |
| `task_no` | 任务号 `TASK-{8 位}`（ADR-90：主键是 uuid，任务号只进名字） | `TASK-[0-9A-Z]{4,12}` |
| `slug` | 英文标题词 → 目标符号 `Battle.Skill.CoolDown` → `skill-cooldown`；都没有则 `task-{8 位}` | 小写字母数字连字符，≤40 |

提交消息（第 9.3.1 章）：

```
fix(battle): 修复技能冷却负值导致的空引用

背景：技能冷却为负时读取剩余时间会空引用
改动：1 个文件（+2/-1），涉及 Battle.Skill.CoolDown
质量：评审 approve（severe 0 / warning 0）；门禁 pass

Refs: task://<task_id>
Trace-ID: GDC-TASK-438329CD-1779ed4
```

- subject ≤ 50 字符；首行 `type(scope): subject`、空行、body、空行、footer；
- scope 三路信号：路径（权重 3）> 依赖（2）> 变更内容（1），冲突时路径优先，
  三路候选都写进 `commit_message.json`，PR 第 ③ 段展示依据；
- `Trace-ID` 锁定：G3 只注入不生成，H5 校验它还在；改存档文件时附
  `BREAKING CHANGE: ...`（第 9.3.3 章）。

### 提交前钩子（H1–H9 的 Demo 子集）

| 钩子 | 检查 | Demo 行为 | 失败 |
|---|---|---|---|
| H1 格式化 | 自动修 | skipped：新增行由 G2 兜底 | 不阻断 |
| H2 lint | 全量 lint | skipped：G2 只查改动行 | 不阻断 |
| H3 增量编译 | 编译 | skipped：Demo 未接 Unity 编译 | 不阻断 |
| H4 单测 | 相关子集 | skipped：Demo 未收集单测 | 不阻断 |
| H5 提交消息 | type/scope/subject + Trace-ID | 与 G3 同一把尺子 | **阻断** |
| H6 Shader | 预编译 | 无 shader 则 pass；有则 skipped 提示人工 | 不阻断 |
| H7 配置表 | 格式校验 | 无配表则 pass；有则 skipped 提示人工 | 不阻断 |
| H8 大文件 | 补丁字节数 | 超过 `GDC_COMMIT_MAX_PATCH_BYTES`（默认 2MB） | **阻断** |
| H9 敏感信息 | 新增行扫描 | 私钥 / AKIA / `api_key = "..."` / Bearer / 连接串 | **阻断** |

钩子结论写进 `commit.json` 与 `NodeCompleted:G4` 的 facts，`skipped` 不算通过，
PR 第 ⑥ 段如实写"未执行"。

### 九段式 `PR.md`

`./data/artifacts/{task_id}/PR.md`，第 9.6.1 章精简版：

| 段 | 内容 |
|---|---|
| ① 变更概述 | 一句话 + 需求 + 任务链接 |
| ② 改动清单 | 文件 / 变更性质 / 增删行 |
| ③ 关键实现 | 目标符号、签名、生成摘要、假设、评审/门禁、scope 依据 |
| ④ 视觉证据 | 不适用（Demo 无 UI 改动，**不编造截图**） |
| ⑤ 性能证据 | 不适用（Demo 未接 Profiler，**不编造数字**） |
| ⑥ 测试说明 | 补丁可应用、增量静态检查、规则命中、编译/单测未执行 |
| ⑦ 风险与回滚 | 风险点 + `git revert <sha>` + 回滚后验证 |
| ⑧ 热更标记 | 不可热更：C# 代码需重新打包 |
| ⑨ 追溯 | Trace-ID、任务、分支/基线、提交、评审报告、门禁、证据文件 |

### TraceID 三处注入

格式 `GDC-{task_no}-{short_hash}`；`short_hash` 在任务创建时由需求摘要生成，
之后不再变化（`core/tasks.py`），因此可以稳定反查任务。

| 位置 | 形式 | 谁写 |
|---|---|---|
| commit footer | `Trace-ID: GDC-TASK-...-...` | G4 |
| 事件 facts | `NodeCompleted:G4/G6` 的 `trace_id` + `ChainResultPromoted` payload | 执行器 / 链路 |
| `PR.md` | 标题下显式一行 + 第 ⑨ 段 | G6 |

设计文档第 9.7.4 章列了六处；Demo 只做第 16.2 章要求的三处，审计记录、效能记录、
可观测 span 留到第九、十步（字段位已留在事件与产物里）。

> **为什么不是 commit sha**：第 16.2 章写的是 `GDC-{task}-{sha短}`，但一个提交
> 无法把"自己的 sha"写进自己的消息（sha 由消息算出）。Demo 沿用第 5.2 / 15.2.3
> 章的 `GDC-{task}-{hash}`：`short_hash` 取需求摘要、任务创建时确定，提交阶段只
> 注入不重算，保证 commit / 事件 / PR 三处是同一个值，且能按 `tasks.trace_id`
> 直接反查任务。提交本身的 sha 完整写在 `commit.json`、`PR.md` 第 ⑨ 段与事件
> facts 里。

### 验证提交

```bash
git --git-dir=data/demo-repo.git branch -a
git --git-dir=data/demo-repo.git log --all --oneline --grep=GDC-TASK-438329CD-1779ed4
git --git-dir=data/demo-repo.git show <sha>:Assets/Scripts/Battle/Skill.cs
```

工作区 `data/demo-repo` 不会被改动：提交只发生在裸仓库，补丁是否应用到工作区由
界面/人工决定（第十六章"不碰真实仓库"）。

### 门禁、失败与幂等

| 场景 | 行为 |
|---|---|
| G2 `block` | 直接拒绝，返回 409 / 退出码 1，**不建分支**，任务停在 `RUNNING` |
| 评审后补丁变了 | hash 不匹配 → 409「请重新执行 gdc review run」 |
| 钩子 failed | 不产生提交，分支停在基线，返回 422 / 退出码 1，任务 `FAILED`（可重试） |
| 同一补丁重复提交 | `commit.json` 的 `patch_hash` 一致 → 跳过，不重复写事件 |
| 补充/返工后补丁变化 | 旧产物失效，重跑 G1/G3/G4/G6/G7；分支用 `update-ref` 前进 |

### `POST/GET /v1/tasks/{id}/commit` 与 `GET .../pr`

```bash
curl -X POST http://127.0.0.1:8080/v1/tasks/<task_id>/commit
curl http://127.0.0.1:8080/v1/tasks/<task_id>/commit
curl http://127.0.0.1:8080/v1/tasks/<task_id>/pr     # 返回 PR.md 原文
```

- POST 跑 G1/G3/G4/G6/G7，返回 `state`（`DELIVERED`）、`branch`、`commit`、`pr`；
- GET `/commit` 只读 `commit.json` / `pr.json`，界面轮询不会触发提交；
- GET `/pr` 直接返回 Markdown 文本，方便页面展示与复制。

### 实现与事件

| 文件 | 内容 |
|---|---|
| `packages/core/branch.py` | 分支命名正则、type 推断、slug 三路来源、分段校验 |
| `packages/core/commit_message.py` | 三路 scope、subject 截断、消息格式化与校验、BREAKING 检测 |
| `packages/core/commit.py` | H1–H9 钩子、提交编排、`CommitResult` |
| `packages/core/git_repo.py` | 裸仓库准备、`read-tree/apply --cached/commit-tree/update-ref`、日志查询 |
| `packages/core/pr.py` | 九段式 PR、回滚命令、幂等键 |
| `packages/chain/commit.py` | G1/G3/G4/G6/G7 节点与 `run_commit_chain`（按补丁 hash 幂等/续跑） |
| `packages/chain/patches.py` | 评审与提交共用的 patch 读取口径 |
| `apps/api/routers/commits.py` | `POST/GET /v1/tasks/{id}/commit`、`GET .../pr` |

```
gdc commit run ──► PlanGenerated(chain.commit)
                   ├─ NodeStarted:G1 → NodeCompleted:G1（分支 + base_sha）
                   ├─ NodeStarted:G3 → NodeCompleted:G3（消息 + Trace-ID）
                   ├─ NodeStarted:G4 → NodeCompleted:G4（commit sha + 钩子）
                   ├─ NodeStarted:G6 → NodeCompleted:G6（PR + 九段）
                   ├─ NodeStarted:G7 → NodeCompleted:G7（交付报告 + 效能快照）
                   └─ ChainResultPromoted（stage=delivered）→ 任务 DELIVERED
```

## 界面（第九步）

目标：不开命令行，5 分钟内从头点到尾。前端是**单页无构建**（第 16.1 章：
React + 画布 + Monaco → 单页 + 节点列表 + `<pre>`），FastAPI 直接托管
`apps/web/`，地址：

```
http://127.0.0.1:8080/ui/
```

### 三栏骨架

| 区域 | 内容 | 数据来源 |
|---|---|---|
| 左栏 | 新建任务、搜索（标题 / TraceID / 任务号）、状态筛选、最近 50 条 | `GET /v1/tasks` |
| 中栏 | 任务头（标题/级别/状态/TraceID/rev）+ 12 节点时间线 + 交付页 | `GET /v1/tasks/{id}`、`.../nodes`、`.../delivery` |
| 右栏 | 节点详情：概览 / 输入 / 输出 / 日志 + 底部操作 | `GET /v1/tasks/{id}/nodes/{node}` |

- 节点卡按链路分组（代码生成 / 评审与门禁 / 提交与 PR），显示**状态、耗时、token、
  证据数**与执行次数（`第 2 次执行`）；
- 状态四通道编码：颜色 + 形状（实心 / 空心 / 方块 / 菱形 / 虚线）+ 文案，不靠
  颜色单独区分（第 12.10 章）；
- 任务详情每 **2 秒轮询**；`rev` 没变就不重渲染，避免闪烁；
- 深链：`?task=<uuid>&node=N2&tab=output`、`?task=<uuid>&view=delivery`。

### 节点详情四 Tab

| Tab | 内容 |
|---|---|
| 概览 | 结论摘要、facts 决策依据、指标、产物引用、失败原因 |
| 输入 | N1 的 P0–P3 上下文清单（来源 / 分数 / token / 通道）、裁剪记录；其他节点显示上游产物 |
| 输出 | diff 与产物原文（`generation.json` / `review.json` / `commit.json` / `PR.md` …） |
| 日志 | 该节点的 `NodeStarted` / `NodeCompleted` / `NodeFailed` / 跳过决策事件与 payload |

### 四个操作

| 操作 | 行为 | 约束 |
|---|---|---|
| 重试 | 从该节点起重跑所在链路（下游一起失效），attempt 从历史值继续编号 | 成功 / 失败 / 跳过可重试；执行中不可 |
| 跳过 | 写 `DecisionRecorded(decision=skip_node)`；C-Code 停在该节点、下游不执行 | **必填理由**；成功节点不可跳过 |
| 应用补丁 | `git apply` 到 `data/demo-repo`，成功后写 `DecisionRecorded` 留痕 | 工作区必须干净；反向 check 通过时报"已应用" |
| 复制 TraceID | 写剪贴板 | — |

`actions[].enabled` 由后端算（第 12.15.7 章），前端只做禁用与原因提示，不重复
实现状态机。跳过之后点该节点的「重试」即可恢复；被跳过的下游不会假装成功。

### 交付页与 G7

交付页是时间线旁的第二个 Tab，数据来自 `GET /v1/tasks/{id}/delivery`：

| 区块 | 内容 |
|---|---|
| 三个效能数 | 总耗时、模型 token、评审问题（附门禁结论与上下文 token） |
| 交付报告 | G7 产出的 `delivery_report.json`：改动、质量证据、治理、追溯、回滚命令 |
| 元信息 | 状态、分支、提交 sha、TraceID、节点完成数、重试节点数 |
| PR.md | 九段式原文（`<pre>`，不做 Markdown 渲染） |

G7「结果交付与效能沉淀」是第 12 个节点（第 9.7 章精简版）：G6 之后单独跑一轮，
先读最新事件算效能快照，再落 `delivery_report.json`，最后发 `ChainResultPromoted`
把任务转 `DELIVERED`。

> 快照口径：节点数包含 G7 自己；耗时与 token 只统计 G7 之前的节点（G7 只有几
> 毫秒，不重复计入）。真实指标表、窗口查询与四层归因在第 10 步做。

### 一次完整点击（5 分钟）

1. 打开 `http://127.0.0.1:8080/ui/`，左栏输入需求 → 创建任务；
2. 任务头点「运行代码链路」→ N1/N2/N6 变绿，节点卡出现耗时、token、证据数；
3. 点 N1 → 输入 Tab 看 P0–P3 与裁剪记录；点 N6 → 输出 Tab 看 diff；
4. 点「评审与门禁」→ R1/R2/R6/G2 出结论；点 G2 → 概览看五项检查；
5. 点「提交与 PR」→ G1/G3/G4/G6/G7 完成，任务变「已交付」；
6. 切「交付报告」→ 三个效能数 + 交付报告 + PR.md；
7. 点 N6 → 「应用补丁」把补丁落到 `data/demo-repo`；「复制 TraceID」演示反查。

还原演示仓库（只动 `data/demo-repo`，不碰真实仓库）：

```bash
git -C data/demo-repo apply -R ../artifacts/<task_id>/patch.diff
# 或：git -C data/demo-repo checkout -- .
```

### 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/projects` | 项目列表（Demo 只有 `key=demo`） |
| GET | `/v1/tasks` | 任务列表：`state` / `q`（标题、TraceID、任务号）/ `limit` / `offset` |
| GET | `/v1/tasks/{id}/events` | 事件流（时间线与日志共用的原始事实） |
| GET | `/v1/tasks/{id}/nodes` | 12 个节点卡：状态 / 耗时 / token / 证据数 / 摘要 |
| GET | `/v1/tasks/{id}/nodes/{node}` | 节点详情四 Tab + 后端算好的可用操作 |
| POST | `/v1/tasks/{id}/run` | 跑 N1/N2/N6（等价 `gdc task run`） |
| POST | `/v1/tasks/{id}/commands` | `RetryNode` / `SkipNode`（保留 `UpdateTaskContext`） |
| POST | `/v1/tasks/{id}/patch/apply` | 把 `patch.diff` 应用到 `data/demo-repo` |
| GET | `/v1/tasks/{id}/delivery` | 交付报告 + 三个效能数 + `PR.md` 原文 |

### 实现

| 文件 | 内容 |
|---|---|
| `apps/web/index.html` / `app.js` / `style.css` | 三栏单页、节点卡、详情四 Tab、操作、2 秒轮询、交付页 |
| `packages/core/nodeview.py` | 节点目录、状态推导、节点卡/详情、效能快照（只读事件与产物） |
| `packages/core/delivery.py` | `DeliveryReport` 与 G7 报告组装 |
| `packages/chain/ops.py` | `retry_node`（按链路重跑）/ `skip_node`（写决策事件） |
| `apps/api/routers/workbench.py` | 节点时间线、节点详情、运行、应用补丁、交付页 |
| `apps/api/routers/projects.py` | 项目列表 |

`GET /v1/tasks/{id}/review|commit|delivery` 都是只读产物，界面轮询不会触发副作用；
写操作只有「运行 / 重试 / 跳过 / 应用补丁 / 评审 / 提交」六个明确按钮。

## 抽象与开关

第 16.1 章要求四个抽象先定下来，当前已落三个；`Notifier` 以界面轮询落地：

| 抽象 | 位置 | Demo 实现 | 后续替换 |
|---|---|---|---|
| `ModelClient` | `packages/core/model_client.py` | `MockModel` / `OpenAICompatibleModel` + 回退包装 | 多模型网关 |
| `ArtifactStore` | `packages/core/artifacts.py` | `LocalArtifactStore`，落 `./data/artifacts` | MinIO / 对象存储 |
| `Indexer` | `packages/core/indexer.py` | `DbCodeIndexer`：tree-sitter C# + `code_files` / `code_symbols` | 向量索引、多语言、增量 |
| `Notifier` | `apps/web/app.js` | 2 秒轮询任务详情 | SSE 推送 / `Last-Event-ID` 重连 |

`GDC_MODEL_MOCK=true`（默认）走 Mock；设为 false 时必须配置网关。网关不可达
且 `GDC_MODEL_FALLBACK_MOCK=true` 时自动回退 Mock，并在事件与 CLI 摘要里标记，
不会静默切换。

## 接口（本步）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活探针，不依赖数据库，恒 200 |
| GET | `/v1/health` | 健康检查，附数据库连通性；不通时 `status=degraded` |
| GET | `/v1/version` | 应用版本与 schema 版本（迁移接入后回填） |
| GET | `/v1/projects` | 项目列表（界面选工作空间） |
| POST | `/v1/tasks` | 建任务：写 `tasks` + `TaskCreated`；带 `Idempotency-Key` 可重放 |
| GET | `/v1/tasks` | 任务列表：状态筛选 + 标题 / TraceID / 任务号搜索 |
| GET | `/v1/tasks/{id}` | 任务详情：读事件流重放出 `state` / `rev` |
| GET | `/v1/tasks/{id}/events` | 事件流（`after_rev` 增量拉取） |
| POST | `/v1/tasks/{id}/commands` | `UpdateTaskContext` / `RetryNode` / `SkipNode`，带 `base_rev` 乐观锁 |
| GET | `/v1/tasks/{id}/nodes` | 12 个节点卡（状态 / 耗时 / token / 证据数） |
| GET | `/v1/tasks/{id}/nodes/{node}` | 节点详情四 Tab + 可用操作 |
| POST | `/v1/tasks/{id}/run` | 跑 N1/N2/N6（界面「运行代码链路」） |
| POST | `/v1/tasks/{id}/patch/apply` | 把 `patch.diff` 应用到 `data/demo-repo` |
| GET | `/v1/tasks/{id}/delivery` | 交付报告 + 三个效能数 + `PR.md` 原文 |
| POST | `/v1/retrieve` | 统一检索入口：两路召回 + RRF + P0–P3 裁剪，返回 `frag_id` / `score` / `sources` |
| POST | `/v1/tasks/{id}/review` | 跑 R1/R2/R6 + G2，返回报告与门禁结论 |
| GET | `/v1/tasks/{id}/review` | 读最近一次 `review.json` / `gate.json` |
| POST | `/v1/tasks/{id}/commit` | 跑 G1/G3/G4/G6/G7，返回分支、提交、PR、交付报告与任务状态 |
| GET | `/v1/tasks/{id}/commit` | 读最近一次 `commit.json` / `pr.json` |
| GET | `/v1/tasks/{id}/pr` | 返回 `PR.md` 原文（Markdown 文本） |

CLI：

| 命令 | 说明 |
|---|---|
| `gdc task run <task_id>` | 顺序执行 N1/N2/N6，写事件与产物（N1 走检索） |
| `gdc index build [--force] [--root PATH]` | tree-sitter 重建项目索引；sha 未变自动跳过 |
| `gdc review run <task_id>` | 跑 R1/R2/R6 + G2，写评审与门禁事件/产物 |
| `gdc review check --patch PATH` | 离线评审一个 patch，不写事件；门禁 block 时退出码 1 |
| `gdc commit run <task_id> [--type T] [--version V] [--patch PATH]` | 跑 G1/G3/G4/G6/G7；门禁 block 退出码 1，钩子失败退出码 1 |
| `make run-task ID=<task_id>` | 同上（需要 make） |
| `make review ID=<task_id>` | 同上（需要 make） |
| `make review-check PATCH=<path>` | 同上（需要 make） |
| `make commit ID=<task_id>` | 同上（需要 make） |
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
`code_files / code_symbols`。第七、八、九步没有新增表：评审报告、门禁结论、分支、提交、
PR 与交付报告都是节点产物（`review.json` / `gate.json` / `branch.json` /
`commit.json` / `PR.md` / `delivery_report.json`）+ 事件，符合事件溯源口径。

## 测试

```bash
pytest                 # 单元测试，不需要数据库（含临时 git 仓库的提交测试）
pytest -m integration  # 集成测试：重建 gdc_test、跑迁移、StateStore、链路、索引与检索
ruff check .           # 静态检查
mypy apps packages
```

单元测试覆盖：解析器符号口径、Query 改写、RRF/预算裁剪、`POST /v1/retrieve` 契约、
R1 diff 解析、R2 命名/魔数/空实现、R6 verdict 与 hash、G2 五项检查与阻断、
G1 分支命名、G3 消息与 scope 三路信号、G4 临时索引提交/钩子回滚/工作区隔离、
G6 九段式 PR、`POST/GET /v1/tasks/{id}/commit` 契约与幂等。
第九步另有工作台接口测试：任务列表与 TraceID 搜索、12 节点卡、节点详情四块、
重试 attempt 编号与下游重跑、跳过必填理由并停在 N1、应用补丁与重复应用、
交付页与 G7 重试后仍保持 `DELIVERED`。
集成测试覆盖：索引幂等与重建、N1 真实检索装配（used / dropped 落事件）、
检索不可用时的回退、评审链路 R1/R2/R6/G2 落事件与幂等、提交链路在真实
StateStore 上转 `DELIVERED` 且重复执行不写事件。

集成测试默认不跑（`addopts` 里排除了 `integration` 标记）；
可用 `GDC_TEST_PG_DSN` 指向别的测试库，测试会先 drop 再 create。

## 约定

- 事件先行：新能力先定义"写什么事件"，再写逻辑（第 16.3 章）。
- 每个 PR 垂直：表 + 写入 + 接口 + 测试一起进。
- Mock 常驻：`GDC_MODEL_MOCK=true` 是演示兜底，不删。
- 不碰真实仓库：Git 操作只在 `data/demo-repo`、`data/demo-repo.git` 与临时索引里做。
- 提交不污染工作区：G4 只写裸仓库对象与临时索引，不 `git add`、不 checkout。
- 配置只走环境变量（前缀 `GDC_`），密钥不落库、不落代码。
