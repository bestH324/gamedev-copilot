# 第 7 章 链路 C-Review（代码评审）

> 6 节点：R1 预处理 → R2 规则 → R3 LLM → R4 分级 → R5 补丁 → R6 报告

## 7.0 链路总览

```
R1 预处理与技术栈识别
   │  产出：逐文件范围 + 技术栈 + 可判定性
   ▼
R2 规则校验（六维 D1–D6）
   │  产出：确定性违规清单
   ▼
R3 LLM 深度评审（六维 + 七条禁止 + 三档模式）
   │  产出：语义问题清单
   ▼
R4 去重分级排序（三层去重 + 统一三级 + 四键排序）
   │  产出：合并后问题列表
   ▼
R5 修复建议与补丁（五类 fix_kind + apply_plan）
   │  产出：可应用补丁
   ▼
R6 报告与回写（verdict 确定性计算）
     产出：ReviewReport
```

| 节点 | 主要检索 | 主要记忆库 | 写回事件 |
|---|---|---|---|
| R1 | `review.r1` | M1 代码/资产 | `NodeCompleted:R1` |
| R2 | `review.r2` | M1 规范 · M2 流程 | `NodeCompleted:R2` |
| R3 | `review.r3` | M1 规范 · M2 实践 | `NodeCompleted:R3` |
| R4 | `review.r4` | M2 流程 | `NodeCompleted:R4` |
| R5 | `review.r5` | M1 案例 · M2 组件 | `NodeCompleted:R5` |
| R6 | `review.r6` | M1 规范 | `NodeCompleted:R6` |

---

## 7.1 R1 预处理与技术栈识别

### 7.1.1 职责

确定"评审什么、用什么标准、哪些判不了"。

| 输入 | 输出 |
|---|---|
| 待评审变更（patch / 文件清单） | `ReviewScope` + `TechStack` + 可判定性 |

### 7.1.2 逐文件识别

| 内容 | 说明 |
|---|---|
| 语言/框架 | csharp / cpp / shader / json / yaml |
| 文件性质 | 手写代码 / 生成代码 / 第三方 |
| 改动性质 | 新增 / 修改 / 删除 |
| 配套资源 | `.meta`、配置表、Prefab 引用 |

### 7.1.3 补全 S1–S5（上下文补全策略）

| 编号 | 补全内容 |
|---|---|
| S1 | 改动文件的完整定义（不只 diff 片段） |
| S2 | 直接依赖的接口/类型签名 |
| S3 | 调用方（谁在用这段代码） |
| S4 | 相关规范集（按语言/模块） |
| S5 | 相关配置表/资源引用 |

**为什么必须补全**：只看 diff 会产生大量"看似有问题其实上下文里已处理"的误报。

### 7.1.4 unverifiable 不误判

| 情况 | 处理 |
|---|---|
| 生成的/第三方的代码 | 标 `excluded`，不评审（或只做安全扫描） |
| 依赖缺失、无法解析 | 标 `unverifiable`，**不计入通过率分母** |
| 二进制/资源文件 | 走资产校验，不走代码评审 |

> **`unverifiable` 是显式结论，不是跳过。** 把它算作"通过"会虚高指标，算作"失败"会制造噪音。

---

## 7.2 R2 规则校验

### 7.2.1 六维规则（D1–D6）

| 编号 | 维度 | 判定方式 |
|---|---|---|
| D1 | 命名与结构 | 正则/AST 模式 |
| D2 | 复杂度与规模 | 圈复杂度、方法长度、嵌套深度 |
| D3 | 空值与边界 | 可空性分析、边界常量 |
| D4 | 资源与内存 | 资源释放、GC 分配、IDisposable |
| D5 | 引擎规范（游戏专属） | 生命周期、线程、API 弃用、`Update` 内查找 |
| D6 | 配置与资产一致性（游戏专属） | 魔数检测、`.meta` 完整性、GUID 引用 |

### 7.2.2 zero-tolerance 的三重含义

| 含义 | 说明 |
|---|---|
| **不降级** | 命中即 severe，不因"改动小"降级 |
| **不豁免** | 不接受 `// nolint` 类豁免（除非白名单显式登记） |
| **不合并** | 不与建议类问题合并统计，单独计数 |

**典型零容忍项**：主线程 API 违规、存档格式破坏、硬编码密钥、`.meta` 缺失。

### 7.2.3 输出

```json
{
  "rule_result_id": "rr_01HX",
  "violations": [
    { "rule_id": "spec.csharp.naming-04", "file": "Skill.cs", "line": 42,
      "severity": "warning", "message": "public 方法应使用 PascalCase" },
    { "rule_id": "pitfall.unity.update_getcomponent", "file": "Skill.cs", "line": 88,
      "severity": "severe", "message": "Update 内调用 GetComponent" }
  ],
  "zero_tolerance_hits": 1
}
```

---

## 7.3 R3 LLM 深度评审

### 7.3.1 与 R2 的分工

| R2 规则 | R3 LLM |
|---|---|
| 可机检的确定性规则 | 需要语义理解的问题 |
| 命名、复杂度、API 误用 | 逻辑错误、设计缺陷、需求偏离 |
| 零误报设计 | 必然有误报，需 R4 去重 |

### 7.3.2 六维评审

| 维度 | 关注 |
|---|---|
| 逻辑正确性 | 是否实现了声称的功能 |
| 边界与异常 | 空、负、极值、并发 |
| 契约一致性 | 是否破坏 `symbol_contract` |
| 需求一致性 | 是否偏离需求（对照策划/配置） |
| 可维护性 | 可读性、重复、耦合 |
| 性能影响 | 热路径、分配、复杂度 |

### 7.3.3 七条禁止

| # | 禁止 | 理由 |
|---|---|---|
| 1 | 禁止评审未变更的代码 | 噪音，且不是本次交付责任 |
| 2 | 禁止无证据的结论 | 必须给文件行号/片段 |
| 3 | 禁止把风格偏好当问题 | 风格归规则（R2），不归 LLM |
| 4 | 禁止给完整重写补丁 | R3 只出问题，补丁归 R5 |
| 5 | 禁止解释性长文 | 结论 + 证据 + 一句原因 |
| 6 | 禁止重复报同一问题 | 同一根因合并 |
| 7 | 禁止在 `unverifiable` 区域下结论 | 判不了就说判不了 |

### 7.3.4 三档评审模式

| 模式 | 触发 | 深度 | 成本 |
|---|---|---|---|
| **轻量** | L1 任务、改动 <50 行 | 只查高危模式 | 低 |
| **标准** | 默认 | 六维全查 | 中 |
| **深度** | L3 任务、核心模块 | 六维 + 跨文件影响 + 需求对照 | 高 |

**模式由 R1 的任务级别与改动规模决定，不由 LLM 自选。**

---

## 7.4 R4 去重分级排序

### 7.4.1 三层去重

| 层 | 规则 |
|---|---|
| 字面去重 | 同文件同行同 rule_id |
| 语义去重 | 同一根因的不同表述（同方法、同模式） |
| 跨源去重 | R2 与 R3 报同一问题 → 合并，保留最严 severity |

### 7.4.2 统一三级

| 级别 | 定义 | 处置 |
|---|---|---|
| **severe** | 阻断合入 | 必须修复 |
| **warning** | 应修但不阻断 | 可记录 |
| **suggestion** | 建议 | 不阻断 |

**统一含义**：R2 的 severe 与 R3 的 severe 必须同权重，否则统计口径失真。

### 7.4.3 四键排序

```
severity ↓ → 文件路径 → 行号 ↑ → rule_id
```

| 为什么四键 | 说明 |
|---|---|
| 确定性 | 同输入两次评审顺序一致（可复现） |
| 可读 | 按文件聚合，便于逐文件修复 |
| 去随机 | 不依赖 LLM 输出顺序 |

---

## 7.5 R5 修复建议与补丁

### 7.5.1 五类 fix_kind

| 类型 | 说明 | 是否可自动应用 |
|---|---|---|
| `auto_safe` | 格式化、命名、import 排序 | ✅ |
| `auto_verified` | 有明确替换规则的（弃用 API → 新 API） | ✅（需编译验证） |
| `guided` | 给方向 + 示例，需人/Agent 实现 | ❌ |
| `manual` | 只描述问题 | ❌ |
| `blocked` | 需先解决前置依赖 | ❌ |

### 7.5.2 apply_plan

```json
{
  "apply_plan_id": "ap_01HX",
  "items": [
    { "issue_id": "i_01", "fix_kind": "auto_verified",
      "patch": { "file": "Skill.cs", "hunk": "@@ -88,3 +88,6 @@" },
      "verify": ["compile", "test"] },
    { "issue_id": "i_02", "fix_kind": "guided",
      "hint": "对冷却值做下界校验，参考 C3 的实现" }
  ],
  "apply_order": ["i_01", "i_02"],
  "rollback_on_fail": true
}
```

| 规则 | 说明 |
|---|---|
| 顺序 | 有依赖的补丁按 `apply_order`，不并行 |
| 验证 | 每个 `auto_*` 应用后必须编译验证 |
| 失败 | 任一失败则回滚整批（避免半应用状态） |

---

## 7.6 R6 报告与回写

### 7.6.1 执行状态 ≠ 评审结论

| 概念 | 含义 | 取值 |
|---|---|---|
| **执行状态** | 评审流程有没有跑完 | `completed` / `failed` / `partial` |
| **评审结论** | 代码过不过 | `approve` / `reject` / `conditional` |

**二者正交**：评审流程失败（`failed`）不代表代码有问题（`reject`）；`partial` 也不等于 `approve`。

### 7.6.2 verdict 确定性计算

```
verdict =
  reject        if severe_count > 0
  conditional   if warning_count > threshold (默认 5)
  approve       if severe_count == 0 且 warning_count <= threshold
```

**不允许 LLM 决定 verdict**。verdict 是规则的函数，不是模型的判断——否则同一份代码两次评审可能结论不同。

### 7.6.3 ReviewReport

```json
{
  "report_id": "rv_01HX",
  "task_id": "TASK-1234",
  "execution": { "status": "completed", "duration_s": 180, "tokens": 9800 },
  "verdict": "approve",
  "stats": { "severe": 0, "warning": 2, "suggestion": 4, "unverifiable": 1 },
  "issues": [
    { "id": "i_01", "severity": "warning", "file": "Skill.cs", "line": 42,
      "rule_id": "spec.csharp.naming-04", "message": "…", "fix_kind": "auto_safe" }
  ],
  "zero_tolerance_hits": 0,
  "coverage": { "files": 2, "reviewed": 2, "excluded": 0 },
  "trace_id": "GDC-TASK-1234-a1b2c3d"
}
```

### 7.6.4 回写

| 内容 | 去向 |
|---|---|
| `verdict` + stats | 任务级上下文（P1 产物摘要） |
| issues 全文 | 产物引用 `art://` |
| 高危问题 | 沉淀为案例（M1/M2，过闸门） |

---

## 7.7 指标

| 指标 | 目标 |
|---|---|
| 严重问题检出率 | ≥90% |
| 误报率 | ≤15% |
| 阻断项可追溯率（有 rule_id） | 100% |
| 评审耗时 P95 | <5min（标准模式） |
| `unverifiable` 误判率 | 0 |

---

## 7.8 边界情况

| 情况 | 处理 |
|---|---|
| 只改了资源文件 | 跳过 R2/R3，走资产校验（`.meta`/GUID） |
| 只改了配置表 | 走配置一致性校验（魔数/公式） |
| 生成代码 | `excluded`，不评审 |
| 依赖缺失 | `unverifiable`，不计入分母 |
| R2 与 R3 严重度不一致 | 取更严，记录冲突 |
| 评审超时 | `partial`，已出结果照常，标 `degraded` |
