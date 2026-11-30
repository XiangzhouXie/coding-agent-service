# 二 从原始缺陷到候选补丁

查询参数练习要求 `parse_query()` 保留每个键的全部值和空值。修复前，输入 `a=1` 得到 `{"a":"1"}`，预期是 `{"a":["1"]}`。这条差异贯穿从测试、规划、改代码到最终批准的过程。 [流程入口](../../src/coding_agent/workflow.py#L30) · [案例定义](../../cases/query_parser/case.json)

```text
START → prepare → plan → repair → verify → finalize → END
                           ↑         │
                           └ feedback ← 需要返修
```

## 1. LangGraph 的 state 怎么传

`run_workflow()` 把 `case` 和 `run_dir` 放进初始 `WorkflowState`。`prepare` 把原始源码复制到 `run/workspace/`，运行基线测试，将 `workspace`、`before` 和已解析的镜像 ID 交给后续节点。节点返回的是对状态的更新。例如 `plan` 返回 `{"plan": result}`，后面的 `repair` 就可以用 `state["plan"]` 读计划。决策函数根据状态字段选择下一条边。 [状态定义](../../src/coding_agent/state.py) · [基线准备](../../src/coding_agent/baseline.py#L56) · [节点与边](../../src/coding_agent/workflow.py#L204)

**基线为什么要有失败？** 先确认当前源码和执行环境能测到已知问题。有效报告、预期测试总数和验收脚本约定的失败退出码共同决定 `before.reproduces_failure`。环境异常会单独记录，流程可提前收尾。 [测试结果模型](../../src/coding_agent/schemas.py#L112)

## 2. 三个 Agent 怎么分工

| 角色 | 输入和权限 | 交接结果 |
| --- | --- | --- |
| Planner | 原始任务、允许文件、基线失败，按需只读原始源码 | `RepairPlan` 中的目标文件、步骤和建议检查 |
| Repair | 原始任务、计划、返修反馈，可通过终端修改候选工作区 | `RepairResult` 中的提交状态、补丁和范围检查 |
| Verifier | 独立的新消息，包含原始任务、补丁和验收证据，可只读候选源码 | `VerificationResult` 中的结论、问题和依据 |

Planner 和 Verifier 共用 `run_read_only_agent()`。Python 将工具说明交给模型，执行其 `list_files`、`search_file` 或 `read_file` 请求，再把工具结果放回消息历史。最终回复经过结构校验，分别转成计划和审查对象。 [Planner](../../src/coding_agent/planning.py) · [只读工具循环](../../src/coding_agent/read_only_agent.py#L172) · [Verifier](../../src/coding_agent/verification.py#L115)

**为什么三个角色可以共用同一个模型？** 分工来自各自的任务、输入和工具权限。Planner 读原代码，Repair 改候选，Verifier 根据实际补丁和测试独立判断。代价是额外的模型请求和交接成本。角色拆分的收益适合用同预算对照来量化。 [评测如何设计对照](03-evaluation.md)

## 3. 模型提出工具请求后谁执行

`BudgetedRepairAgent.run()` 直接用修复规则和任务原文组装 `system`、`user` 消息，然后循环调用继承来的 `step()`。子类的 `query()` 会在预算接近上限时追加提醒，再调用父类查询实现。模型回复的是工具名和参数，Python 通过 mini-SWE-agent 的执行逻辑把命令交给 Docker 环境，将 stdout 和退出码等结果塞回消息历史。 [修复 Agent](../../src/coding_agent/repair_agent.py#L12) · [模型和执行环境装配](../../src/coding_agent/repair.py#L203)

**这段循环怎么停？** 完成时模型请求运行约定好的提交命令。环境识别标记后检查补丁和修改范围，通过则由 SDK 产生 `Submitted` 退出消息。项目的 `run()` 保存轨迹，再返回这条消息的状态。每轮 Repair 最多 15 次模型决策，整个图最多 3 轮 Repair。 [提交检查](../../src/coding_agent/repair_environment.py#L18) · [轮次上限](../../src/coding_agent/workflow.py#L23)

## 4. 自测和独立验收各回答什么

Repair 可以在改代码时做自测，它会看到工具输出并继续修改。提交后，Python 再启动一个容器，用固定验收脚本读取候选源码，检查退出码和结构化报告。在查询参数案例里，修复用的容器读写挂载 `workspace`，验收容器分别只读挂载候选代码和脚本。 `verify` 节点将验收结果保存为 `after.json`。 [独立验收](../../src/coding_agent/execution.py#L62) · [验证节点](../../src/coding_agent/workflow.py#L88)

**自测输出能让任务自动通过吗？** `finalize` 要求固定验收通过且验证结论为 `approved`。校验结果由 Python 读取报告和退出码后计算。Docker 的断网、非 root、资源限制及挂载配置用于本地执行隔离。多租户安全需要独立设计。 [验收判定](../../src/coding_agent/schemas.py#L132) · [交付判定](../../src/coding_agent/workflow.py#L141) · [容器限制](../../src/coding_agent/execution.py#L25)

## 5. 固定验收只过 4 项时怎么返修

正常跑完只过 `4/5` 时，`after.reproduces_failure` 为真。还有返修机会时，`_diagnose_failure()` 可以用最多 3 次模型请求分析原因，把有效的 `issues` 和 `evidence` 附在测试失败项旁边。诊断内容无效时，可以依据固定测试的失败记录返修。遇到模型接口调用失败等场景，结论可转为 `inconclusive`，由流程收尾。 [失败诊断](../../src/coding_agent/verification.py#L49) · [失败分支](../../src/coding_agent/verification.py#L140)

例如固定测试已经报告输入 `a=` 时实际得到 `{}`。诊断可以进一步指出 `parse_qs()` 缺少 `keep_blank_values=True`。硬性测试结果始终由程序保留，`after_verify()` 在轮次和候选状态允许时返回 `feedback`。 [返修判断](../../src/coding_agent/workflow.py#L179)

## 6. 固定验收全过为什么还会返修

固定测试覆盖已登记的输入。一次受控实验特意放入会截断第三个重复值的候选，它仍过了全部 5 项。Verifier 对照“保留所有重复参数”的原始要求，指出了三个值时丢失第三个值的反例。审查给出具体问题和依据时，工作流允许有界返修。证据不足且固定测试已通过时，任务可保留为 `review_pending`。 [受控实验](../审查意见有界返修_20261113.md) · [审查结果处理](../../src/coding_agent/verification.py#L22)

**如何保留一次已通过测试的候选？** 在正式审查之前，程序把相对原始源码的总补丁、报告和哈希保存到 `run/test-passed-candidates/<轮次>/`。后续轮次共用 `workspace`，可以用原始源码和当时的补丁重建早先候选。最终交付还是根据当前轮的验收与审查判断。 [候选快照](../../src/coding_agent/checkpoints.py#L11)

## 7. 第二轮会收到哪些新信息

`feedback` 整理固定测试失败项、审查依据、执行限制和有限历史。它还能从日志中摘取断言，核对对应测试在候选工作区是否存在。下一轮的修复消息由原始任务、上一阶段的计划和这份反馈拼成，程序继续修改现有工作区，并为本轮建立新的 `run/attempts/02/`。随后固定验收重新运行，防止改好一个点时破坏已经通过的行为。 [反馈内容](../../src/coding_agent/feedback.py#L30) · [下一轮任务消息](../../src/coding_agent/repair.py#L98)

面试时可用三个路径回答“生成的东西放在哪里”。`run/workspace/` 存当前候选源码，`run/attempts/01/` 存第一轮记录，`run/` 根目录存最终汇总和可交付的补丁报告。 [写入最终文件](../../src/coding_agent/workflow.py#L155)
