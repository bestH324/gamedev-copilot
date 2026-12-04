# 第 9 章 链路 C-Commit（Git 提交与变更治理）

> 7 节点：G1 分支 → G2 门禁 → G3 内容 → G4 提交 → G5 同步 → G6 PR → G7 交付效能

## 9.0 链路七原则

| # | 原则 | 含义 |
|---|---|---|
| 1 | **原子可回滚** | 一次提交一个逻辑单元，失败可整体回滚 |
| 2 | **规范机器强制** | 分支名/提交信息/资源规范由机器校验，不靠自觉 |
| 3 | **全链可追溯** | 需求 → commit → PR → 发布，可双向查询 |
| 4 | **幂等与防漂移** | 重复执行不产生重复副作用 |
| 5 | **门禁前置** | 能提交前拦的，不放到评审后 |
| 6 | **场景原生** | 内建 Unity/UE 的版本管理痛点处理 |
| 7 | **最小干预** | 全自动，仅重度冲突才找人 |

## 9.0.1 链路总览

```
G1 分支管理与工作区初始化
   │  产出：合规分支 + 基线 sha + 干净工作区
   ▼
G2 变更筛选与增量质量门禁
   │  产出：待提交清单 + 门禁结论
   ▼
G3 规范化提交内容生成
   │  产出：结构化 Commit 消息
   ▼
G4 本地提交与前置钩子
   │  产出：commit sha + 钩子结果
   ▼
G5 远程同步与冲突管理
   │  产出：同步结果 + 冲突分级处理
   ▼
G6 PR/MR 自动创建与治理闭环
   │  产出：PR + 评审人 + 回滚预案
   ▼
G7 结果交付与效能沉淀
     产出：交付报告 + 效能数据 + 追溯 ID
```

| 节点 | 主要检索 | 主要记忆库 | 写回事件 |
|---|---|---|---|
| G1 | `commit.g1` | M1 规范 · M2 流程 | `NodeCompleted:G1` |
| G2 | `git.gate` | M1 规范 + `.meta` | `NodeCompleted:G2` |
| G3 | `commit.g3` | M1 规范 | `NodeCompleted:G3` |
| G4 | `commit.g4` | M2 流程 | `NodeCompleted:G4` |
| G5 | `commit.g5` | M2 经验 | `NodeCompleted:G5` |
| G6 | `commit.g6` | M1 规范 | `NodeCompleted:G6` |
| G7 | `commit.g7` | M1 效能索引 | `NodeCompleted:G7` + `ChainResult` |

---

## 9.1 G1 分支管理与工作区初始化

### 9.1.1 分支命名

```
{type}/{version}/{task_id}-{slug}

例：feat/1.4.0/TASK-1234-skill-cooldown
```

| 段 | 取值 | 校验 |
|---|---|---|
| `type` | feat / fix / refactor / chore / perf / test / docs / build | 枚举 |
| `version` | `\d+\.\d+\.\d+` | 正则 |
| `task_id` | `[A-Z]+-\d+` | 正则 |
| `slug` | 小写字母数字连字符，≤40 字符 | 正则 |

**规则由检索层以 `rule` 形态返回（可执行正则），不是自然语言描述。**

### 9.1.2 基线 sha 锁定

| 动作 | 说明 |
|---|---|
| 记录 `base_sha` | 分支创建点的 commit |
| 写入任务级上下文 | 供 G2 做增量 diff、G7 做追溯 |
| 漂移检测 | 提交前比对 `base_sha`，变化则告警 |

### 9.1.3 工作区净化

| 检查 | 处理 |
|---|---|
| 未跟踪文件 | 白名单外的一律不纳入 |
| 生成目录（`Library/`、`obj/`、`Intermediate/`） | 强制忽略 |
| 临时文件（`.DS_Store`、`*.tmp`、`*.log`） | 强制忽略 |
| 大文件（>10MB 非 LFS） | 阻断 + 提示走 LFS |

### 9.1.4 引擎原生忽略规则

| 引擎 | 默认忽略 |
|---|---|
| Unity | `Library/`、`Temp/`、`obj/`、`Logs/`、`UserSettings/`、`*.csproj`、`*.sln` |
| UE | `Binaries/`、`Intermediate/`、`Saved/`、`DerivedDataCache/`、`*.sln` |

**注意**：`.meta` **绝不能忽略**（Unity 资源丢失的头号原因）。

### 9.1.5 worktree 净化

| 场景 | 处理 |
|---|---|
| 工作区有未提交改动 | 创建独立 worktree，不污染主工作区 |
| 有 stash | 不自动 pop，避免冲突 |
| 有子模块 | 校验子模块 sha 一致 |

---

## 9.2 G2 变更筛选与增量质量门禁

### 9.2.1 四步流程

```
① 变更筛选（哪些该提交）
② 增量静态检查（只查改动的）
③ 评审门禁（关联评审结论）
④ 依赖一致性检查（改动是否完整）
```

### 9.2.2 增量静态检查

| 检查 | 范围 |
|---|---|
| 语法/类型 | 只查改动文件 |
| 规范 | 只查改动行（不追溯历史违规） |
| 魔数 | 只查新增行 |
| 弃用 API | 只查新增行 |

**"只查改动"是关键**：全量检查会让每个提交都被历史债务淹没。

### 9.2.3 评审门禁（hash 匹配）

| 规则 | 说明 |
|---|---|
| 评审结论必须对应**当前代码 hash** | 改了代码但没重评 → 门禁不放行 |
| `verdict=reject` | 阻断 |
| `verdict=conditional` | 需人工确认 |
| `severe > 0` | 阻断 |
| `unverifiable` | 不阻断，记录 |

### 9.2.4 Unity `.meta` 强制校验（M1–M8）

| 编号 | 校验 | 失败处理 |
|---|---|---|
| M1 | 新增 asset 必须有 `.meta` | **阻断** |
| M2 | `.meta` 不得孤立存在（asset 已删） | 告警 + 建议清理 |
| M3 | GUID 全局唯一 | **阻断** |
| M4 | GUID 不得变更（除非显式迁移） | 高危告警 |
| M5 | MonoScript GUID 与脚本路径一致 | 阻断 |
| M6 | importer 关键设置未被意外改动 | 告警 |
| M7 | `.meta` 未被 `.gitignore` 忽略 | **阻断** |
| M8 | 引用完整性（Prefab/Scene 引用的资源存在） | 阻断 |

### 9.2.5 资源合法性校验

| 资源 | 校验 |
|---|---|
| Prefab | YAML 可解析、脚本 GUID 有效、无 Missing |
| Scene | 同上 + 无未保存修改 |
| Material | Shader 引用存在、参数类型匹配 |
| Texture | 格式/尺寸符合 per-directory 规则 |
| 配置表 | 列结构一致、无重复主键、公式可解析 |

**per-directory 规则**：不同目录的资源有不同的导入规范（如 `Art/UI` 与 `Art/Character` 的纹理压缩不同）。

### 9.2.6 门禁结论

```json
{
  "gate_id": "gate_01HX",
  "verdict": "pass",
  "checks": {
    "incremental_static": { "status": "pass", "issues": 0 },
    "review_gate": { "status": "pass", "review_hash": "a1b2c3d", "current_hash": "a1b2c3d" },
    "meta_check": { "missing": 0, "orphan": 0, "duplicate_guid": 0 },
    "asset_valid": { "status": "pass", "invalid": 0 },
    "dependency": { "status": "pass", "incomplete": [] }
  },
  "blocking_issues": []
}
```

---

## 9.3 G3 规范化提交内容生成

### 9.3.1 提交消息结构

```
<type>(<scope>): <subject>          ← subject ≤ 50 字符
                                    ← 空行
<body>                              ← 为什么改、改了什么
                                    ← 空行
<footer>                            ← Refs / Trace-ID / Breaking Change
```

### 9.3.2 模块（scope）识别三路信号

| 信号 | 例子 | 权重 |
|---|---|---|
| 路径 | `Assets/Scripts/Battle/*` → `battle` | 高 |
| 依赖 | 引用的服务/组件所属模块 | 中 |
| 变更内容 | 改动的方法名/配置表名 | 低 |

**冲突时以路径为准**，其余作为候选记录。

### 9.3.3 Breaking Change 检测

| 信号 | 判定 |
|---|---|
| 公开 API 签名变更 | ⚠️ 可能 breaking |
| 存档格式变更 | **breaking** |
| 协议字段增删 | 看兼容性标注 |
| 资源路径变更 | ⚠️ 可能 breaking |

有 breaking 时 footer 必须：

```
BREAKING CHANGE: 存档格式 v3 → v4，旧存档需迁移
```

### 9.3.4 可编辑草稿 + 锁定 refs

| 项 | 是否可编辑 |
|---|---|
| `subject` | ✅（人可改） |
| `body` | ✅ |
| `type` / `scope` | ⚠️ 可改，但必须仍在校验范围内 |
| `Trace-ID` | ❌ **锁定**，不可改 |
| `Refs` | ⚠️ 可增不可删 |

---

## 9.4 G4 本地提交与前置钩子

### 9.4.1 临时索引隔离

```
GIT_INDEX_FILE=/tmp/gdc-index-TASK-1234
```

| 为什么 | 说明 |
|---|---|
| 不污染用户暂存区 | 用户可能正手动 `git add` 某些文件 |
| 可精确控制提交内容 | 只提交 Agent 判定的文件 |
| 失败可丢弃 | 删临时索引即可，无副作用 |

### 9.4.2 钩子流水线 H1–H9

| 钩子 | 检查 | 失败 |
|---|---|---|
| H1 | 格式化 | 自动修 |
| H2 | lint | 阻断 |
| H3 | 增量编译 | 阻断 |
| H4 | 单测（相关子集） | 阻断 |
| H5 | 提交消息规范 | 阻断 |
| H6 | **Shader 预编译校验** | 阻断 |
| H7 | **配置表格式校验** | 阻断 |
| H8 | 大文件/LFS 检查 | 阻断 |
| H9 | 敏感信息扫描 | 阻断 |

### 9.4.3 游戏专属钩子

| 钩子 | 为什么必需 |
|---|---|
| **H6 Shader 预编译** | Shader 编译错误只在打包/运行时暴露，提交前必须验 |
| **H7 配置表格式** | 配表结构错误会导致运行时读表崩溃 |

### 9.4.4 失败全回滚

```
任一钩子失败：
  ① 撤销本次 commit（git reset --soft HEAD~1）
  ② 丢弃临时索引
  ③ 不改动工作区文件
  ④ 输出失败证据
```

**不留半提交状态**：半提交 + 用户继续操作 = 混乱的根源。

---

## 9.5 G5 远程同步与冲突管理

### 9.5.1 流程

```
fetch → 判断 → rebase / merge → 冲突处理 → 重验证 → push
```

| 判断 | 选择 |
|---|---|
| 本地领先、远程无新提交 | 直接 push |
| 远程有新提交、本地无提交 | fast-forward |
| 双方都有提交、个人分支 | **rebase**（保持线性历史） |
| 双方都有提交、共享分支 | **merge**（不改写历史） |

### 9.5.2 冲突三级（用户定义）

| 级别 | 定义 | 处理 |
|---|---|---|
| **轻度** | 不同文件 / 无逻辑重叠 | 自动合并 |
| **中度** | 同文件不同行 / 语义可合并 | **语义合并引擎**尝试合并 |
| **重度** | 同代码块逻辑冲突 | 标记位置与原因、**暂停**、上报 Manager |

### 9.5.3 语义合并引擎

| 类型 | 合并器 |
|---|---|
| 代码（C#/C++） | `AstMerger`（基于 AST 的语义级合并） |
| JSON | `JsonMerger`（按 key 递归合并） |
| YAML/Unity 资源 | `UnityYamlMerger`（按对象 ID 合并） |
| INI/配置 | `IniMerger` |
| CSV | `CsvMerger`（按主键行合并） |

**语义合并必须可验证**：合并后跑编译 + 单测，失败则降级为重度冲突。

### 9.5.4 rebase 后必须重验

| 为什么 | 说明 |
|---|---|
| rebase 改变了代码上下文 | 原本通过的编译可能失败 |
| 冲突解决可能引入错误 | 合并正确 ≠ 逻辑正确 |

**必须重跑：编译 + 相关单测 + 静态检查。**

### 9.5.5 push 安全

| 规则 | 说明 |
|---|---|
| 个人分支 | 允许 `--force-with-lease`（非 `--force`） |
| 共享分支 | 禁止 force push |
| 保护分支 | 走 PR，不直接 push |
| 失败重试 | 最多 1 次，避免覆盖他人提交 |

---

## 9.6 G6 PR/MR 自动创建与治理闭环

### 9.6.1 九段式描述

| 段 | 内容 |
|---|---|
| ① 变更概述 | 一句话 + 关联需求 |
| ② 改动清单 | 文件/模块/行数 |
| ③ 关键实现 | 核心改动说明 |
| ④ 视觉证据 | 截图/GIF（UI/表现类） |
| ⑤ 性能证据 | Profiler 截图/数据（性能敏感） |
| ⑥ 测试说明 | 跑了什么、覆盖什么 |
| ⑦ 风险与回滚 | 风险点 + revert 命令 |
| ⑧ 热更标记 | 是否可热更、边界 |
| ⑨ 追溯 | `Trace-ID` + 需求链接 |

### 9.6.2 视觉与性能证据

| 触发条件 | 必需证据 |
|---|---|
| 改动涉及 UI/Prefab/动画 | 截图或录屏 |
| 改动涉及热路径/大量对象 | Profiler 前后对比 |
| 改动涉及 Shader | 效果对比图 + 变体数变化 |

**没有证据的 PR 在评审会被打回**，这是机器可检的门槛。

### 9.6.3 评审人分配

| 信号 | 推荐评审人 |
|---|---|
| 模块归属 | 该模块 owner |
| 历史提交 | 最近改动该文件的作者 |
| 变更类型 | 性能类 → 性能负责人；架构类 → 架构负责人 |
| 学习需求 | 可加一位新人（可选） |

### 9.6.4 幂等

| 场景 | 处理 |
|---|---|
| PR 已存在（同 head/base） | 更新描述，不重复创建 |
| 重复触发 | 幂等键 `task_id + head_sha` |
| PR 已合入 | 不再更新，记录 |

### 9.6.5 审计 hash 链

```
需求 → 任务 → 计划 → 链路执行 → commit → PR → 审计记录
每个环节存 hash，任一环节可校验前后一致性
```

### 9.6.6 回滚预案

```json
{
  "rollback": {
    "method": "git_revert",
    "command": "git revert a1b2c3d",
    "plan_ref": "rb_01HX",
    "risk": "无数据迁移，纯代码回滚安全",
    "verify_after": ["编译通过", "相关单测通过"]
  }
}
```

---

## 9.7 G7 结果交付与效能沉淀

### 9.7.1 三份产出

| 产出 | 受众 |
|---|---|
| **标准化交付报告** | 开发者、主管、审计 |
| **效能统计数据** | 管理与优化 |
| **提交追溯 ID** | 全链路追溯 |

### 9.7.2 DeliveryReport

```json
{
  "report_id": "dr_01HX",
  "task_id": "TASK-1234",
  "summary": "修复技能冷却负值导致的空引用，2 文件（+56/−8），PR #1832 待评审",
  "delivery": {
    "branch": "feat/1.4.0/TASK-1234-skill-cooldown",
    "commits": [{ "sha": "a1b2c3d", "type": "fix", "scope": "battle" }],
    "pr": { "number": 1832, "state": "open" },
    "target_branch": "develop"
  },
  "changes": { "files": 2, "additions": 56, "deletions": 8, "modules": ["battle", "config"] },
  "quality_evidence": {
    "gate": "pass",
    "hooks": { "passed": 6, "skipped": 2, "failed": 0, "autofixed": 2 },
    "review": { "verdict": "approve", "severe": 0, "warning": 2 },
    "verification": { "build": "pass", "tests": "42/42" }
  },
  "governance": {
    "naming_compliant": true,
    "message_compliant": true,
    "conflicts": { "level": "none" },
    "human_interventions": [{ "gate": "H3", "wait_s": 125 }]
  },
  "traceability": {
    "trace_id": "GDC-TASK-1234-a1b2c3d",
    "requirement": "REQ-042",
    "task": "TASK-1234",
    "chains": ["chain.codegen", "chain.review", "chain.commit"],
    "trace_url": "trace://t_01HX7"
  },
  "rollback": { "method": "git_revert", "command": "git revert a1b2c3d" },
  "efficiency_ref": "eff_01HX"
}
```

### 9.7.3 EfficiencyRecord（五维）

| 维度 | 指标 |
|---|---|
| **时效** | 需求→代码、各阶段耗时、人工等待 |
| **质量** | 一次通过率、返工轮次、评审采纳率 |
| **成本** | token、模型调用、人工分钟、成本 |
| **效率** | 自动化率、人机比、提交粒度 |
| **治理** | 规范符合率、冲突率、拦截数 |

```json
{
  "record_id": "eff_01HX",
  "scope": { "level": "task", "task_id": "TASK-1234", "module": "battle", "task_level": "L2" },
  "timing": { "requirement_to_code_s": 1320, "human_wait_s": 125, "wall_clock_s": 1445 },
  "quality": { "first_pass": true, "rework_rounds": 0, "review_adoption_rate": 0.75 },
  "cost": { "tokens": { "in": 118000, "out": 26000 }, "cost_usd": 0.34, "human_minutes": 2.1 },
  "efficiency": { "automation_rate": 0.94, "human_edited_lines": 0, "ai_generated_lines": 56 },
  "governance": { "spec_compliance": 1.0, "conflict_level": "none" },
  "baseline_comparison": {
    "baseline_source": "team_history_median",
    "manual_estimated": { "duration_s": 7200, "human_minutes": 120 },
    "delta": { "duration_saved": 5755, "speedup": 4.98 },
    "confidence": "medium"
  }
}
```

> **无基线宁可标 N/A，不可编造"提升 300%"**——那会让整个效能体系失去可信度。

### 9.7.4 提交追溯 ID（TraceID）

```
格式：GDC-{task_id}-{short_hash}
例：GDC-TASK-1234-a1b2c3d
```

| 注入位置（六处齐全） | 形式 |
|---|---|
| commit footer | `Trace-ID: GDC-TASK-1234-a1b2c3d` |
| PR 描述 | 显式一行 + 链接 |
| 审计记录 | `trace_id` 字段 |
| 效能记录 | `trace_id` 字段 |
| 可观测 trace | span tag |
| 需求/任务系统 | 回写字段 |

| 查询能力 | 方式 |
|---|---|
| commit → 需求 | 读 Trace-ID → 查任务 |
| 需求 → 所有 commit | 按前缀 `GDC-TASK-1234-*` 检索 |
| 线上事故 → 源头 | 版本 → commit → TraceID → 需求/PR |
| 效能归集 | 按 TraceID 聚合 |

### 9.7.5 回写全局状态

```python
await state_store.patch(
    task_id,
    StatePatch(
        command="CompleteNode",
        idempotency_key=f"{node_id}:{plan_rev}:{trace_id}",
        payload={
            "node_status": "succeeded",
            "commit": { "sha": "a1b2c3d", "pr_number": 1832,
                        "pr_state": "open", "trace_id": "GDC-TASK-1234-a1b2c3d" },
            "artifacts": [report_ref, efficiency_ref],
            "evidence": [gate_result, hook_results, review_ref, verify_ref],
        },
    ),
    base_rev=view.rev,
)
```

### 9.7.6 任务状态语义

| 事件 | 任务状态 |
|---|---|
| 提交链路完成、PR 已建 | `DELIVERED`（已交付，待合入） |
| PR 合入（webhook） | `SUCCEEDED` |
| PR 关闭/拒绝 | `ESCALATED` / `FAILED` |
| 回滚 | `ROLLED_BACK` |

---

## 9.8 链路指标

| 指标 | 目标 |
|---|---|
| 分支命名合规率 | 100% |
| 提交消息合规率 | 100% |
| 门禁规则覆盖率 | ≥98% |
| `.meta` 缺失拦截率 | 100% |
| TraceID 覆盖率（六处注入） | 100% |
| 状态回写成功率 | ≥99.5% |
| 交付报告完整率 | ≥98% |
| 效能数据延迟 | <5s |
| 因数据写入失败阻塞交付 | 0 |

---

## 9.9 边界情况

| 情况 | 处理 |
|---|---|
| 无历史基线 | 标 `confidence: none`，只记录不对比 |
| 合入状态未知（无 webhook） | 标 `pending`，提供手动更新入口 |
| 效能写入失败 | 不阻塞交付，WAL 异步补写 |
| 多 commit（L3 分批） | 聚合为 task 级记录 + 明细 |
| 提交后回滚 | 效能记录标 `invalidated`，不计入统计 |
| PR 长期未合入 | 标 `stale`，交付周期按未完成计 |
| 重度冲突 | 暂停 + 上报，不做自动合并 |
| `.meta` 被 gitignore | 强告警 + 阻断 |
| GUID 重复 | 阻断 + 列出冲突路径 |
| probe 分支受保护 | 走 PR，不直接 push |
