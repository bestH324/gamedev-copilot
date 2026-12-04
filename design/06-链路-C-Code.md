# 第 6 章 链路 C-Code（代码生成）

> 6 节点：N1 装配 → N2 生成 → N3 自检 → N4 评审 → N5 修复 → N6 交付

## 6.0 链路总览

```
N1 上下文装配与指令化
   │  产出：ContextSpec 装配结果 + 结构化指令
   ▼
N2 定向生成（骨架优先 + 实现填充）
   │  产出：patch + symbol_contract
   ▼
N3 工具自检（C0–C3 + 双速编译）
   │  产出：自检报告 + 修复清单
   ▼
N4 专业评审（五维评分 A–D）
   │  产出：评审结论 + 问题清单
   ├─ 不通过 ──┐
   ▼           │
N5 循环修复 ◄──┘（≤3 轮，策略升级）
   │
   ▼
N6 交付封装
     产出：CodeDeliveryPackage
```

| 节点 | 主要检索 | 主要记忆库 | 写回事件 |
|---|---|---|---|
| N1 | `codegen.n1` | M1 代码/规范 · M2 实践 | `NodeCompleted:N1` |
| N2 | `codegen.n2` | M1 代码 · M3 API | `NodeCompleted:N2` |
| N3 | `codegen.n3` | M1 规范 · M2 流程 | `NodeCompleted:N3` |
| N4 | `codegen.n4` | M1 规范 · M2 实践 | `NodeCompleted:N4` |
| N5 | `codegen.n5` | M1 案例 · M2 经验 | `NodeCompleted:N5` |
| N6 | `codegen.n6` | M1 规范 · M3 模式 | `NodeCompleted:N6` |

---

## 6.1 N1 上下文装配与指令化

### 6.1.1 职责

把"任务 + 依赖 + 参考 + 规范"装配成节点级上下文，并转成**可执行的结构化指令**。

| 输入 | 输出 |
|---|---|
| 任务级上下文投影 + ChainSeed | `ContextBundle` + `StructuredInstruction` |

### 6.1.2 装配内容

| 内容 | 优先级 | 来源 |
|---|---|---|
| 任务元信息、需求原文 | P0 | 任务级投影 |
| 目标符号骨架 | P0 | 符号检索 |
| 直接依赖（接口/类型） | P1 | 结构检索 |
| 参考实现 | P2 | 语义检索 |
| 项目规范 | P2 | 模板检索 |
| 配置列/公式（若涉及数值） | P0 | 配置表检索 |

### 6.1.3 指令化

需求文本不能直接当指令。必须转成：

```json
{
  "goal": "修复 Skill.CoolDown 负值导致的空引用",
  "target": { "symbol": "Battle.Skill.CoolDown", "file": "Skill.cs" },
  "constraints": [
    "冷却值必须 ≥ 0（来源：doc://design/combat_v3#cooldown）",
    "禁止硬编码数值，必须引用配置列 HeroAttr.dodgeRate",
    "public 方法使用 PascalCase（来源：spec.csharp.v4#naming）"
  ],
  "acceptance": [
    "编译通过",
    "单测覆盖负值场景",
    "不引入弃用 API"
  ],
  "refs": ["C1", "C2", "C4"]
}
```

| 要求 | 说明 |
|---|---|
| 约束可验证 | 每条约束对应可机检的规则或来源 |
| 来源必带 | 约束来自规范/配置/策划文档，必须标明出处 |
| 引用编号 | 上下文片段编号，供 N2 输出引用（grounding） |

---

## 6.2 N2 定向生成

### 6.2.1 核心机制：骨架优先 + 实现填充

**为什么分两步**：

| 一步生成的问题 | 分两步的好处 |
|---|---|
| 长文件/多方法时结构先崩 | 先定结构，再填细节 |
| 上下文装不下（第 10 章窗口管控） | 骨架上下文小，填充上下文可精确取 |
| 出错难定位（是结构错还是实现错） | 分层定位 |

```
第一轮（骨架）
  输入：目标符号骨架 + 依赖签名 + 约束
  输出：新增/修改的符号清单 + 签名 + 结构（不含实现）
  校验：符号契约（symbol_contract）自洽

第二轮（填充）
  输入：骨架 + 精确依赖实现 + 参考实现
  输出：方法体 patch
  校验：契约未被破坏
```

### 6.2.2 symbol_contract（符号契约）

```json
{
  "symbol": "Battle.Skill.CoolDown",
  "kind": "property",
  "signature": "public float CoolDown { get; private set; }",
  "visibility": "public",
  "depends_on": ["Battle.SkillConfig.coolDown"],
  "invariants": ["value >= 0"],
  "callers": ["Battle.Skill.UpdateCooldown"],
  "changed": true
}
```

| 用途 | 说明 |
|---|---|
| 约束生成 | 签名与不变量不可被实现悄悄改掉 |
| 供下游 | N3 校验、N4 评审、N5 修复都以契约为基准 |
| 供检索 | 二次精确检索的种子（`codegen.n2`） |

### 6.2.3 输出

```json
{
  "patch_id": "pt_01HX",
  "files": [{ "path": "Assets/Scripts/Battle/Skill.cs", "additions": 56, "deletions": 8 }],
  "symbol_contract": { },
  "refs_used": ["C1", "C2"],
  "assumptions": ["配置表中 coolDown 允许为负值（待确认）"]
}
```

**`assumptions` 是必需字段**：生成时无法确认的假设必须显式列出，供 N3/N4 校验。

---

## 6.3 N3 工具自检

### 6.3.1 四道自检（C0–C3）

| 级别 | 检查 | 工具 | 失败处理 |
|---|---|---|---|
| **C0** | 语法/解析 | tree-sitter 解析 | 直接重生成 |
| **C1** | 静态检查 | 编译器/lint | 进入修复清单 |
| **C2** | 契约校验 | `symbol_contract` 比对 | 严重，回 N2 |
| **C3** | 定向测试 | 单测/场景用例 | 进入修复清单 |

### 6.3.2 双速编译

| 模式 | 内容 | 目标耗时 | 用途 |
|---|---|---|---|
| **快编** | 增量、单文件、跳过链接 | <10s | 每次生成后立即跑 |
| **全编** | 完整构建 | 分钟级 | 自检通过后跑一次 |

**为什么双速**：全编太慢，每次生成都跑会让循环成本不可接受；快编能拦住 80% 的低级错误。

### 6.3.3 FixCatalog（可自动修复目录）

| 类别 | 例子 | 处理 |
|---|---|---|
| 格式化 | 缩进、换行、using 排序 | 自动修 |
| 命名 | 局部变量命名不符规范 | 自动修 |
| 空实现 | `TODO` / 空方法体 | **不自动修**，报给 N5 |
| 魔数 | 硬编码数值 | 报给 N5（需查配置来源） |
| 弃用 API | 使用 `WWW` 等 | 自动替换 + 提示 |

### 6.3.4 输出

```json
{
  "selfcheck_id": "sc_01HX",
  "c0": "pass", "c1": "fail", "c2": "pass", "c3": "skip",
  "fast_compile": { "ok": false, "errors": 2 },
  "fixes_applied": [{ "kind": "format", "files": 2 }],
  "issues": [
    { "kind": "magic_number", "file": "Skill.cs", "line": 88, "value": -1,
      "hint": "应引用配置列 HeroAttr.dodgeRate" }
  ],
  "verdict": "needs_fix"
}
```

---

## 6.4 N4 专业评审

### 6.4.1 五维评分（A–D 四档）

| 维度 | 关注 |
|---|---|
| 正确性 | 是否满足需求 / 契约 / 边界条件 |
| 一致性 | 与项目架构、命名、模式是否一致 |
| 健壮性 | 异常、边界、空值、并发 |
| 性能 | 引擎规范、GC、热路径 |
| 可维护性 | 可读性、复杂度、注释 |

| 等级 | 含义 | 处置 |
|---|---|---|
| **A** | 优秀 | 通过 |
| **B** | 良好，有建议 | 通过 |
| **C** | 可接受，有警告 | 通过但记录 |
| **D** | 不合格 | 回 N5 |

### 6.4.2 评审依据必须可追溯

每条问题必须带：

| 字段 | 说明 |
|---|---|
| `rule_id` | 命中的规则（来自检索 `codegen.n4`） |
| `severity` | severe / warning / suggestion |
| `evidence` | 文件行号、代码片段、配置引用 |
| `fix_hint` | 修复方向（不是完整补丁） |

**`severe` 项若无 `rule_id`，不得计入阻断**——否则评审变成"模型觉得有问题"，不可复核（同第 11 章）。

### 6.4.3 游戏专属检查

| 检查 | 规则示例 |
|---|---|
| 引擎 API 误用 | `Update` 内调用 `GetComponent` |
| 生命周期 | `Awake` 中访问尚未初始化的依赖 |
| 线程模型 | 非主线程调用 Unity API |
| 配置一致性 | 硬编码数值 vs 配置列 |
| 资源引用 | 脚本 GUID / AssetReference 用法 |

---

## 6.5 N5 循环修复

### 6.5.1 循环约束

| 约束 | 值 |
|---|---|
| 最大轮次 | 3 |
| 每轮输入 | 上一轮失败证据（完整错误链） |
| 早停 | 连续两轮同类问题未解决 → 升级 |
| 超限 | 输出 `EscalationReport` 交仲裁 |

### 6.5.2 完整错误链 + 七类归因

每轮失败必须归因，不允许"再试一次"：

| 归因类 | 含义 |
|---|---|
| 需求理解偏差 | 目标错了 |
| 上下文缺失 | 该给的没给 |
| 契约不符 | 签名/不变量被破坏 |
| 实现错误 | 逻辑写错 |
| 依赖误用 | 用错 API / 接口 |
| 规范违反 | 不符合项目规范 |
| 环境问题 | 编译环境/工具故障 |

### 6.5.3 策略升级阶梯

```
第 1 轮：局部修补（改一行/一个方法）
第 2 轮：局部重写（重写整个方法/类）
第 3 轮：重新规划（回 N1/N2，换方案）
超限：升级仲裁（回退 / 提级 / 人工）
```

**每轮必须升级策略**。同一策略重试三次，只是把同一个错误犯三遍。

### 6.5.4 EscalationReport

```json
{
  "escalation_id": "esc_01HX",
  "rounds": 3,
  "error_chain": [
    { "round": 1, "class": "实现错误", "detail": "未处理负值" },
    { "round": 2, "class": "实现错误", "detail": "处理了负值但未处理溢出" },
    { "round": 3, "class": "需求理解偏差", "detail": "需求本身未明确溢出行为" }
  ],
  "diagnosis": "根因在需求歧义，非实现能力问题",
  "recommendation": "block_human",
  "evidence": ["ev_compile_03", "trace://t_01HX7/s21"]
}
```

---

## 6.6 N6 交付封装

### 6.6.1 CodeDeliveryPackage

```json
{
  "package_id": "cdp_01HX",
  "task_id": "TASK-1234",
  "patch": { "ref": "art://pkg/TASK-1234/patch", "files": 2, "additions": 56, "deletions": 8 },
  "symbol_contract": { },
  "selfcheck": { "ref": "art://pkg/TASK-1234/selfcheck" },
  "review": { "verdict": "approve", "score": "B", "severe": 0, "warning": 2 },
  "evidence": ["ev_compile_01", "ev_test_42", "ev_rule_07"],
  "assumptions": ["配置表允许负值（已确认）"],
  "reuse_hint": "patch 可直接应用；测试结果仅对本快照有效",
  "trace_id": "GDC-TASK-1234-a1b2c3d"
}
```

### 6.6.2 交付前检查清单

| 检查 | 必须 |
|---|---|
| 编译通过（全编） | ✅ |
| 单测通过 | ✅ |
| 无 `severe` 评审项 | ✅ |
| 无未确认假设 | ✅ |
| 契约未被破坏 | ✅ |
| 引用可追溯（grounding） | ✅ |

---

## 6.7 链路指标

| 指标 | 目标 |
|---|---|
| 首轮评审通过率 | ≥70% |
| 编译通过率（N3 首轮） | ≥85% |
| 平均修复轮次 | ≤1.8 |
| 因依赖缺失失败率 | <3% |
| grounding 率 | ≥70% |

---

## 6.8 边界情况

| 情况 | 处理 |
|---|---|
| 目标符号在索引中不存在（新文件） | 骨架由模型生成，标记 `new_symbol` |
| 上下文装不下 | 分片多轮（骨架 → 填充），不硬截断 |
| 依赖是第三方库 | 只给签名，不给实现 |
| 循环超限 | 输出 EscalationReport，不强行产出 |
| 评审与自检结论冲突 | 以证据更强者为准，记录冲突 |
| 需求含歧义 | N1 阶段就发起 H1，不带着歧义生成 |
