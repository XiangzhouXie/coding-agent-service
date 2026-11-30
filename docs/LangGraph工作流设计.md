# LangGraph 代码修复工作流设计

2026-11-13 当前实现：固定验收通过后先保存补丁快照；最终审查返回 `revise` 且有非空 `issues/evidence` 时，进入已有 feedback → repair，最多三轮。仅不确定或不完整意见保留为待复核，具体规则见 [审查意见有界返修](审查意见有界返修_20261113.md)。固定测试失败仍可有界返修。源码工作区与镜像编译依赖也已分离，先前策略与回归结果见 [运行环境与审查修正](运行环境与审查修正_20261113.md)。下文未完成的补充测试执行、共享预算与服务端能力仍属于设计。

设计日期为 2026-11-06。2026-11-10 已实现六节点 CLI 工作流，入口为 `uv run coding-agent workflow`，节点定义在 [workflow.py](../src/coding_agent/workflow.py)。当前实现覆盖固定验收、独立审查、最多三轮修复与每轮产物保存。后续 V8 已增加前两轮测试失败后的有限只读诊断；模型生成并执行补充测试、任务共享总预算与后端服务仍是后续设计。2026-11-12 的完整现状见 [项目盘点与交付清单](项目盘点与交付清单.md)。

## 目标

输入已登记 Python 仓库的固定版本、已知缺陷描述、允许修改范围与程序管理的验收配置；输出候选补丁、计划、测试证据、审查意见和明确结果。

本轮复核后，首版采用 Planner、Repair、Verifier 三类模型角色、六个主节点。将上一版十节点中的紧密操作合并，固定验收、只读定位等能力保留；独立验证子图、自动重新规划、完整的模型生成测试机制延后。三个角色可以共用 DeepSeek，分别使用上下文、权限和运行轨迹。首版顺序执行，共享整个任务的调用、时间与轮次预算。

## 参考来源与取舍

以下为实际查阅的上游代码/官方资料；main 分支会变化，进入实现时应再固定引用版本。

| 来源 | 查阅位置 | 借用的设计 |
|---|---|---|
| GPT-Pilot | [tech_lead.py](https://github.com/Pythagora-io/gpt-pilot/blob/main/core/agents/tech_lead.py)、[developer.py](https://github.com/Pythagora-io/gpt-pilot/blob/main/core/agents/developer.py)、[code_monkey.py](https://github.com/Pythagora-io/gpt-pilot/blob/main/core/agents/code_monkey.py) | 分离规划和实现，使用包含相关任务与测试要求的结构化计划，以及修改审查反馈 |
| AgentCoder | [test_designer_humaneval.py](https://github.com/huangd1999/AgentCoder/blob/main/src/test_designer_humaneval.py)、[test_executor_humaneval.py](https://github.com/huangd1999/AgentCoder/blob/main/src/test_executor_humaneval.py) | 将独立补充测试设计与实际执行分开，并用执行结果反馈修复 |
| LangGraph 官方 | [Workflows and agents](https://docs.langchain.com/oss/python/langgraph/workflows-agents) 的 orchestrator-worker、evaluator-optimizer | 结构化计划、共享状态、条件边，以及有限反馈循环 |

这是基于现有 mini-SWE-agent 执行基础的项目设计，不是上述仓库的原样复刻。GPT-Pilot 面向更完整的软件开发，AgentCoder 偏函数级题目；不整体迁移其依赖或直接执行其测试方案。上游的无限制执行、重试耗尽后仍接受修改等策略不作为本项目验收规则。

## 首版主图

```mermaid
flowchart TD
    S([START]) --> A[prepare：准备代码副本并复现缺陷]
    A -->|基线符合案例要求| B[plan：只读定位并制定计划]
    A -->|环境异常或未复现| J[finalize：保存结果与报告]
    B --> E[repair：修改代码并按需自测]
    E --> V[verify：固定验收与独立审查]
    V --> R{按程序规则决定下一步}
    R -->|通过| J
    R -->|有可验证的问题且仍可返修| I[feedback：整理可执行的返修反馈]
    R -->|不确定或不可恢复错误| J
    R -->|达到轮数或预算限制| J
    I --> E
    J --> T([END])
```

路由菱形是条件边函数，不单独调用管理模型。所有节点启动前检查取消/截止/共享预算；基础设施故障走失败收尾，不计为代码缺陷，不无条件交回修复。finalize 收尾之外，Worker 还必须有异常清理逻辑，不能只依靠正常图边删除容器。

## 六个节点分别做什么

| 节点 | 执行者 | 主要输入 | 主要输出 |
|---|---|---|---|
| prepare | 程序 | CaseSpec、运行配置 | 本次工作目录、基础版本/镜像记录、基线结果与诊断 |
| plan | Planner | 缺陷描述、基线诊断、只读仓库 | 带文件/函数位置的定位证据、修改步骤、约束与验证要求 |
| repair | Repair Agent | 原始任务、当前计划、必要的返修反馈 | 修改后的候选、patch、实际调用记录 |
| verify | 程序验收 + Verifier Agent | 候选快照、验收配置、原始任务、计划、实际 diff | 固定测试结果、独立审查、必要的工具检查证据 |
| feedback | 程序 | 测试失败/已验证的审查问题、已有轮次 | 文件位置、失败输入、预期/实际差异、下一轮修复约束 |
| finalize | 程序 | 最终状态、本次全部产物和统计 | summary/report、patch 索引、失败原因、清理记录 |

prepare 内部顺序完成目录准备与基线复现；plan 内部只读定位后输出结构化计划；verify 内部先运行固定验收，通过后再做独立审查与必要的工具检查。内部步骤仍有日志和结果文件，但首版不拆成独立图节点或子图。Planner 只针对用户提供的已知缺陷工作。

## 三种测试如何衔接

1. Repair 自测：模型通过 bash 自己选择运行哪些命令，没有固定项数，属于修复过程。
2. 固定验收：verify 节点调用现有执行器。当前 query_parser 练习为 5 项，未来按案例登记 pytest 等命令，不把所有任务写死为 5 项。
3. 按需工具检查：Verifier 根据任务和代码寻找遗漏，必要时使用工具复现具体场景，程序保存真实执行结果。首版先支持少量明确检查，不搭建通用的测试生成、修复与管理系统。

固定验收是 verify 内部的程序调用，不额外计为一个 Agent。V8 起，合法候选在前两轮固定验收失败后，可请求最多 3 次的只读独立诊断；意见与原始失败一起返修，不能覆盖失败结论。最后一轮失败跳过诊断，测试通过仍须最终独立审查。Verifier 的补充测试执行工具尚未实现。

生成的测试可能写错：语法错误、导入问题、超时或不符合需求的预期，记录为 invalid/inconclusive，不能直接宣称候选代码有 bug。审查意见须引用需求和可检查的代码/执行证据；有争议的问题不能仅凭模型断言无限返修。

## 条件与上限

- 正常提交、候选补丁有效、未越过允许范围、固定验收通过，是成功的硬条件。
- 成功还要求审查输出有效、无未解决的关键问题；要求执行的补充检查已产生有效结果。空报告、无法解析、未执行的“通过”不能放行。
- 一共最多 3 次 repair 执行，首次修复计第 1 次；首版不增加自动重新规划回路。
- feedback 只整理已有证据，程序校验允许文件和计数；模型建议不能扩大可修改范围或提高预算。
- 模型不可用、固定测试运行环境损坏、预算/截止耗尽等明确记录失败或中断。没有补丁不能因循环结束而计成功。
- “未发现可验证的问题”只代表本次验收范围内通过，不代表证明任意输入都正确。

## State 与产物

State 保存结构化数据或文件引用，不把三个角色的长聊天历史拼成一个 messages。

```text
task_id / case_id / case_config_ref
workspace / artifacts_dir / image_id / base_revision
baseline_result_ref
plan_ref
repair_attempt
candidate_hash / patch_ref / repair_result_ref
acceptance_ref / review_ref
feedback_ref
deadline / usage_totals / remaining_limits
status / failure_kind / final_report_ref
```

当前按尝试编号将补丁、测试、审查和返修反馈保存在 `attempts/01`、`02`、`03` 中。每轮使用相对原始代码的完整补丁，验证前会核对候选内容与补丁，`finalize` 生成最终汇总。显式候选哈希与检查点恢复留到后续。

每轮测试使用新的受限容器，以只读方式挂载当前候选工作目录。返修沿用当前工作目录。从基础版本和累计补丁重建独立候选目录属于后续扩展。

## 权限与验证边界

- Planner：代码只读，输出定位和计划，不改源码或验收配置。
- Repair：只在本次候选副本的允许路径内修改，保留原始任务；看不到私有验收脚本、官方修复或留出标签。
- Verifier：源码只读；补充检查写入独立目录，不能覆盖候选与固定验收。
- 测试执行器：由应用管理命令、镜像、挂载与超时，保留真实结果；不是接受仓库文本给出的任意“判分命令”。
- 补充检查与代码仍需按不可信执行内容隔离；仅写“请勿修改”不构成文件权限限制。
- 最终评测留出验收在工作流结束后运行，不把留出失败样例送回返修，避免把评测结果变成修复提示。

## 如何接入当前代码

`cli.py` 和 `baseline.py` 保留单 Agent 基线入口。`workflow` 使用锁定的 LangGraph 1.2.20，并复用基线中的仓库准备和测试能力。

| 当前模块 | 后续复用方式 |
|---|---|
| schemas.py | 保留 CaseSpec/RepairResult/TestResult，增补 Plan、Feedback 和图状态结构 |
| repair.py | 复用 mini-SWE-agent 模型/终端循环；增加计划、返修反馈与共享剩余预算输入 |
| execution.py | 复用固定验收与限制，扩展干净候选重建和受控补充检查 |
| baseline.py | 保留单 Agent 对照；不把它的整个流程当作 repair 节点，否则会重复验收 |
| workflow.py / state.py | 六节点主图、条件边、状态与运行上限 |
| planning.py / verification.py | 规划角色、验证角色及各自的输入输出约定 |

这些是模块职责建议，实际实现时逐步新增。先不把所有节点拆成独立文件，避免一次产生大量空壳。

## 分步开发与评测

1. 学习先收尾当前 run_repair：collect_patch → RepairResult → 外层 run_tests → summary，确认提交的代码怎样变成可验收的结果；此步不新增功能或调用模型。
2. 开发先在当前案例上实现一次 Verifier：接收任务、实际 diff、候选只读代码和 TestResult，产生带真实工具证据的 VerificationResult；不先做返修图或通用测试生成。
3. 增加 Planner 的只读定位和结构化计划，确认 Repair 实际接收并使用计划。
4. 用 LangGraph 接入六节点主图和限次反馈，覆盖直接成功、一次返修成功、耗尽失败、不可确定、基础设施错误五类路径。
5. 用固定桩验证路由和累计计数，再进行少量真实 DeepSeek 调用。计划状态不能与已经实现混淆。
6. 接入多文件真实案例后，比较修复单 Agent、修复+验证、规划+修复+验证三种模式。模型、任务输入和总预算一致，累计全部角色开销；不预设 Planner 或额外节点必然提高成功率。
7. 闭环稳定后接 FastAPI、Worker、数据库、SSE；图负责工作流，队列负责后台执行，SSE 负责传输事件。

后续只有出现实际需求时再拆分子图、支持重新规划、通用补充测试管理或并行只读分析。小练习中的额外角色收益有限，真实多文件任务与可复算评测仍是必要工作。

首版已通过真实 DeepSeek 和 Docker 的单轮修复与验证。返修成功和耗尽上限的路径已使用固定候选与实际练习验收脚本测试。
