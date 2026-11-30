# 多 Agent 代码修复与验证服务

沿用 mini-SWE-agent 的模型调用和命令执行能力，已实现 Planner、Repair、Verifier 三类角色与 LangGraph 六节点工作流，并提供 FastAPI 任务提交、状态和结果接口。后台子进程执行已登记案例，SQLite 保存单机队列、节点事件和结果。默认固定动作演示不调用模型，真实模型模式需显式开启。

[面试手册](docs/interview/README.md)包含项目自述、简历表述、源码追问和评测口径。

运行 `uv run coding-agent serve`，打开 [本地接口文档](http://127.0.0.1:8001/docs)，以 `{"case_id":"synthetic-query-parser","mode":"smoke"}` 提交任务。三个核心接口为 `POST /tasks`、`GET /tasks/{id}`、`GET /tasks/{id}/result`。启动、状态与代码阅读顺序见 [FastAPI 任务服务](docs/FastAPI任务服务_20261113.md)。

2026-11-13 当前修正：分离可编辑源码与镜像编译依赖，保存固定验收通过的补丁快照。最终审查给出具体问题和依据时进入有界返修，意见不确定或不完整时待复核；最多仍为三轮，每轮重新测试。见 [审查返修规则](docs/审查意见有界返修_20261113.md)。此前三个已知开发回归固定测试全过，最终两题批准、一题待复核，99 次请求、523884 tokens，使用的是当时的待复核策略，见 [原修正与验证](docs/运行环境与审查修正_20261113.md)。这些历史结果和原 19/35 不改写。

后续零 API 复核已处理 pytest 待复核事项：旧路径断言已由官方测试更新移除；另复现了异常自身字符串转换失败时的真实回归，在独立候选副本修正并重新通过 93/93。该助手复核修正版单独保存，原模型状态与历史评分保持不变。见 [复核结论与补丁](docs/审查意见有界返修_20261113.md)。

有界返修规则更新后，单独从原始代码真实回归 Django-17087：首轮 54/54、审查批准，21 次请求、96,755 tokens。首轮直接通过，未触发新增审查返修分支，不作为其真实效果证明。见 [单题开发回归](docs/审查意见有界返修_20261113.md)。

随后固定五个已知案例真实回归：3 题批准、pytest-5413 测试 93/93 但待复核、Matplotlib-25498 因自测产生 46 个 PNG 被范围检查拒绝；共 121 次请求、742,221 tokens。应用代码未变，本批仍未触发审查返修分支，不能视为该分支效果证明或通用成功率。见 [五题开发回归与失败原因](docs/审查意见有界返修_20261113.md)。

自测产物隔离已实现：专用 pytest 命令从单独目录执行并保存日志、图片与缓存，原范围检查保留。174 项本地测试和 Ruff 通过；用保存的 Matplotlib 候选进行零模型调用重放，图片隔离、提交检查与独立 70/70 验收通过。旧五题成绩保持不变；真实模型是否遵循新工具提示尚未验证。见 [实现与验证](docs/自测产物隔离_20261113.md)。

五题中 pytest-5413 的待复核项已单独人工核对：当前候选与参考采用相同摘要语义，实际报告包含新增 str/repr 用例的通过记录，7 项表示方法检查一致，按登记契约无需返修。模型调用为 0；原模型不确定意见与五题 3/5 成绩保持不变。见 [复核结论](docs/审查意见有界返修_20261113.md)。

审查返修分支已完成一次真实模型受控验证：程序预置一个固定测试 5/5 但截断重复值的候选，真实 Reviewer 指出问题，feedback 进入真实 Repair 请求，修复后固定验收 5/5、额外检查 8/8、最终审查批准。共 9 次请求、19,295 tokens。初始候选与计划为程序预置，这不计入真实仓库修复率；见 [受控分支验证](docs/审查意见有界返修_20261113.md)。

2026-11-12 冻结版本基线：同一版本累计登记 35 题，**19/35 端到端通过**，其中 16 题首轮、3 题返修后通过。实际调用模型 34 题，1 题基线报告不可用。新增 25 题为 10/25，含零模型调用镜像超时后的原预算补测；累计 1251 次请求、8401999 tokens。运行期间没有修改应用代码或手工修改候选。固定验收失败、构建文件范围拦截、未提交和基线问题分开记录；结果不代表任意仓库通用准确率。见 [最终 35 题报告](docs/interview/03-evaluation.md) 和 [最终数据](docs/interview/evidence.json)。

此前十题记录：冻结已通过 152 项本地测试的版本，按原顺序累计运行 10 题，**9/10 通过官方验收和独立审查**：7 题首轮、2 题返修后通过，1 题三轮后仍失败。保留原三题，新增七题为 6/7；累计 305 次模型请求、1570362 tokens。原记录保持不变，后续 25 题结果见上方。见 [累计 10 题完整记录](docs/10题开发评测复盘与改进计划.md)。这是十道 Django 任务的实际结果，不能当作通用成功率或多 Agent 优于单 Agent 的证明。原 [三题报告](docs/10题开发评测复盘与改进计划.md) 保持不变。

历史 V2 的 8/10 是已调试开发集，V5 后续五道新任务为 1/5，各版本结果分开保留。普通 CLI 的统一三角色轨迹/用量报告仍需补齐。实现现状、证据与后续顺序见 [项目盘点与交付清单](docs/项目盘点与交付清单.md)。

后续需求核对改动已有 143 项本地测试，但 13033 的限定续修仍为 26/27，未证明准确率提升。当前建议先聚焦已登记 Python 仓库的局部缺陷；这是待验证的范围建议，不是自动分类功能或高成功率承诺。15 个历史任务的逐项依据及 Boltons 开发目标见 [任务范围与证据复核](docs/任务范围与证据复核.md)。

Boltons 真实开发验证：候选从 10/18 到 18/18，原 Verifier 因分页受阻返回 inconclusive。工具修正后，152 项本地测试通过；对同一候选额外重审得到 approved，复用了已有 18/18，未重新规划、修复或测试。原单轮失败记录保留，累计 26 次请求、98961 tokens。这是保存候选的补充批准，不是原始一轮直接成功或通用准确率证明。见 [开发与重审记录摘要](docs/项目盘点与交付清单.md)。

`uv run coding-agent workflow` 从已登记的查询参数案例开始，自动执行 prepare、plan、repair、verify、feedback、finalize 六个节点。固定验收失败或可恢复的执行问题可以返修，总共最多三轮修复。测试通过但最终审查疑问未独立复现时保留候选，状态为 `review_pending`，不自动批准或继续改写。每轮材料在 `attempts/`，通过快照在 `test-passed-candidates/`，最终结果在 `summary.json`。详见 [LangGraph 工作流设计](docs/LangGraph工作流设计.md)。

### 选择案例

`run` 和 `workflow` 支持 `--case <案例配置.json>`。省略时继续使用原来的查询参数练习。已有配置示例见 [case.json](cases/query_parser/case.json)。

```bash
uv run coding-agent workflow --case cases/query_parser/case.json
uv run coding-agent run --case cases/query_parser/case.json
```

案例配置使用 `CaseSpec` 的字段。`task` 直接填写任务描述，`source_dir` 指向原始代码目录，`acceptance_script` 指向独立验收脚本。这两个路径可以是绝对路径，相对路径按案例配置文件所在目录解析。示例中的 `repo` 因而指向 `cases/query_parser/repo`，`verify.py` 指向同级验收脚本。运行时将解析后的案例保存为本次 `case.json`。

`allowed_files` 填源码目录内允许修改的相对文件路径，`expected_checks` 必须与验收脚本实际报告的总项数一致。脚本沿用当前 JSON 报告格式 `passed`、`total`、`failures`，全部通过退出码为 0，有测试失败为 1。验收脚本放在源码目录外。案例所需依赖须提前装入 `--image` 指定的本地镜像，`synthetic` 标注是否为人工练习题。当前示例仍是一道人工作业。

另一个案例是 [Boltons 缓存更新缺陷 #348](https://github.com/mahmoud/boltons/issues/348)。[案例配置](cases/boltons_lru_348/case.json) 指向固定 commit 的完整源码快照，只允许修改 `boltons/cacheutils.py`。来源版本和归档校验值见 [source.json](cases/boltons_lru_348/source.json)。上游源码保持原样并保留许可证，Ruff 跳过该快照目录。18 项本地开发验收覆盖 LRI/LRU 的更新一致性及基本回归，现有 Python 镜像即可运行。这是已知、可反复调试的开发案例，尚无留出测试或批量评测成绩。

```bash
uv run coding-agent workflow --case cases/boltons_lru_348/case.json
```

按步骤推进见 [开发流程](docs/开发流程.md)，已有运行证据见 [阶段 1 验收记录](docs/阶段1-验收记录.md)。

### SWE-bench Lite 批量运行

已准备的固定清单位于 `runs/evaluations/swebench-lite-50/manifest.json`，任务数据来源、版本和校验值位于同目录的 `dataset-source.json`。清单从排序后的 300 个 test 实例中以随机种子 42 抽取 50 个，执行时优先处理其中的 Flask/Requests 项目。源码路径来自固定版本的完整代码清单，允许修改非测试 Python 文件，不使用官方补丁定位修改文件。

以下仅为批量入口的用法，示例将任务上限限制为 1；执行可能调用付费模型，当前没有启动新批次。

```bash
uv run --extra eval python -m coding_agent.swebench_batch \
  --root runs/evaluations/swebench-lite-50 --limit 1
```

每题使用官方 x86 镜像，在 ARM 主机上模拟运行，默认逐题执行。程序复用 Planner、Repair、Verifier 和六节点工作流，将官方评测脚本输出交给固定版本的 `swebench==5.0.2` 解析和评分。为使用镜像已有依赖，脚本中的 editable pip 安装增加 `--no-build-isolation --no-deps`。验收默认断网，模型密钥留在宿主机。

`psf__requests-1963` 的旧测试依赖外部 HTTPBIN。该实例的独立验收配置为 bridge 网络、HTTPS HTTPBIN 和镜像系统 CA，同时更新验收副本的旧内置证书包，保持 TLS 验证启用。官方修复补丁已在该配置下通过119项登记验收。这个环境配置只匹配该实例；修复 Agent 的执行容器采用断网配置，并提示使用离线或mock自测。验证证据及旧候选固定对照见 `runs/evaluations/requests-network-controls/`。

运行结果逐题落盘到 `tasks/<instance_id>/result.json`，汇总为 `report.json` 和 `results.csv`。再次运行同一命令会跳过已保存结果，每题失败也会保留在统计中。为控制磁盘占用，本次任务新拉取的实例镜像在该题完成后移除，原来已有的镜像保留。源代码、补丁、验收日志和各轮运行记录保留在任务目录中。

遇到模型接口余额不足时，程序保存进度并停止后续任务。补充余额后，在相同命令后添加 `--retry-errors`，可以保留旧结果并重跑模型接口错误任务。内部普通文件符号链接在供 Agent 使用的源码视图中物化为副本，映射记录在 `source-links.json`；官方评分仍使用原始镜像。仓库自测关闭 pytest 缓存，避免其生成文件被算作源码越界。

10题开发基线及改进记录见 [复盘文档](docs/10题开发评测复盘与改进计划.md)。改进版在模型调用前先用官方修复补丁验证验收环境；对照失败记录为环境未验证，并停止该题的模型调用。参考补丁只交给独立验收容器，不提供给 Agent。省略 `--limit` 时，程序优先使用 `run-control.json` 中的 `requested_limit`，当前开发运行设置为10题。

任务正文默认仅使用 Issue 的 problem_statement。批入口可在独立实验目录显式传入 `--include-hints`，加入数据集 hints_text，并记录实际输入字段和哈希；同一目录不能切换输入协议或混算成绩。Planner、Repair、Verifier 已增加对自测预期来源的通用约束，但尚未验证真实准确率改善。本轮 143 项离线测试通过、模型调用为 0，详见 [需求输入与自测预期修正](docs/需求输入与自测预期修正.md)。

规划与审查支持 `list_files` 分页目录、`search_file` 定位行号、`read_file` 按段读取。每次工具读文件最多200行、8000字符；大型权限列表只在提示中摘要，程序继续使用完整列表校验修改。只读 Agent 总调用上限保持9次，末尾两次用于最终JSON及格式修正，语法或字段错误会反馈具体原因。修复 Agent 仍为每轮15次决策，提交要求使用独立终端命令。

这批运行用于开发验证。第一题参与了规划循环的调试，测试失败信息会提供给 Planner，并在限次返修中继续反馈，因此报告需明确这一设置。`accepted` 表示固定验收和模型审查都通过；官方是否 resolved 可回溯到每次 `official-report.json`。当前不将它作为标准无额外测试反馈的排行榜成绩，也没有完成同预算的单 Agent 对照。Repair 用量保存在 `repair.json`，Planner 和 Verifier 的消息与用量另保存在 `traces/`。

本次确定的功能范围见 [首版功能规划](docs/首版功能规划.md)：已有缺陷修复、独立验证、限次返修、后台任务与结果交付，MCP Issue 接入作为后续扩展。[评测功能规划](docs/评测功能规划.md) 定义修复、回归、验证误判及开销指标，先用程序校验评分规则。[运行可靠性规划](docs/运行可靠性规划.md) 明确分层超时和失败处理；不做面向用户的离线修复。

理解早期单 Agent 基线可读 [第一课：一次修复的输入与输出](docs/01-先看一次修复的输入与输出.md)。这是历史阶段教材；当前三角色、工作流和评测已经实现，最新状态以盘点清单为准。

已完成第一步模块拆分：新增任务/结果结构、可复用修复阶段和独立验收模块。阅读 [第二课：任务与结果结构](docs/02-任务与结果结构.md)，运行记录见 [阶段 2 验收记录](docs/阶段2-结构与验收记录.md)。

`uv run coding-agent plan --run-dir <已有运行目录>` 根据原始代码、任务和 `before.json` 生成修复计划，保存为 `plan.json`。`uv run coding-agent run --plan <计划文件>` 从原始代码准备新的工作目录，把计划和原始任务一起发给修复 Agent。`uv run coding-agent verify --run-dir <已有运行目录>` 根据候选代码、补丁和 `after.json` 审查修复，保存为 `verification.json`。这些独立入口可用来单独检查各阶段。`workflow` 通过 `WorkflowState` 自动交接各阶段的数据。模型调用使用当前 `.env` 的配置。

## 当前学习范围

1. 准备一个缺陷任务和客观验收条件。
2. 使用 Docker 隔离候选代码，运行失败基线。
3. 运行 mini-SWE-agent，保存动作、补丁和结果。
4. 在新容器中执行独立验收。

第一题是人为构造的 URL 参数解析缺陷，只有一个可修改文件和五项验收。它用于检查环境，不是真实 GitHub Issue，不计入最终项目成绩。

## 安装与检查

电脑上运行 Agent 使用 Python 3.12；容器内运行候选代码使用 Python 3.11.14，两者独立。已固定 mini-SWE-agent 2.4.6、LiteLLM 1.81.0，完整依赖见 `uv.lock`。LiteLLM 新版解析出的可选 MCP 依赖不兼容，此处使用已实测的固定组合。

```bash
uv sync --extra dev
uv run coding-agent check
```

需要正在运行的 Docker。先构建本项目独立的执行镜像：

```bash
docker build -t coding-agent-python:3.11.14 - < Dockerfile.runner
```

此命令只发送 Dockerfile，不发送项目目录、`.env` 或旧项目代码。镜像基于 Docker 官方 Python 3.11.14 slim，由 ECR Public 提供，基础版本固定为摘要。它包含 Python、Bash 和系统运行文件，不安装 mini-SWE-agent，不复制 Agent 项目代码，也不额外安装业务依赖。当前练习只用 Python 标准库；以后 pytest 等依赖按真实案例另外准备。

CLI 默认使用 `coding-agent-python:3.11.14`，也可通过 `--image` 指定其他本地已有镜像。入口不会自动拉取镜像。每次运行开始解析镜像内容 ID 并写入摘要。早期记录中使用的 `research-agent:dev` 仍保留，但当前不再依赖其旧代码和库。

## 第一步：不调用模型的链路检查

```bash
uv run coding-agent smoke
```

`smoke` 使用固定动作替代模型，但调用真实的 mini-SWE-agent 循环和 Docker 执行环境：读取文件、写入预先知道的修复、提交，然后在新容器里独立验收。它不使用 API Key、不访问模型、不证明 Agent 能独立解决任务。

修复时仅将本轮工作目录挂载到镜像创建的容器中。Agent 本身运行在电脑的项目虚拟环境里。

输出保存在 `runs/<run_id>/`：

- `task.md`：任务说明。
- `case.json`：本轮案例与验收配置，仅程序读取。
- `repair.json`：修复提交、补丁、范围检查和用量，不代表测试通过。
- `before.json`：修复前验收结果。
- `trajectory.json`：mini-SWE-agent 动作与反馈。
- `patch.diff`：候选代码与原始代码的差异。
- `after.json`：在新容器中运行的验收结果。
- `summary.json`：运行类型、固定镜像 ID、最终状态、调用数。
- `workspace/`：仅本轮使用的候选文件副本。

容器不联网，以非 root 用户运行，限制 CPU、内存和进程数；修复容器只挂载候选目录，验收脚本不会提供给修复 Agent。验证容器只读挂载代码和验收脚本，超时后清理容器。它是本地学习隔离方案，不宣称提供多租户恶意代码平台的完整隔离保证。

## 第二步：真实模型基线

```bash
cp .env.example .env
# 填写 MODEL_NAME 与所选 provider 的密钥、地址
uv run coding-agent run
```

`run`、`plan`、`verify`、`workflow` 和批评测均可能调用付费模型；`check`、`smoke` 不调用模型。模型配置读取本项目 .env 或当前进程环境变量，不主动读取其他项目的 .env。所选模型需要支持当前 mini-SWE-agent 的终端工具格式。

配置限制：每轮 15 次模型决策、5 分钟阶段时间、20 秒命令超时；模型请求设置 60 秒超时，默认每次 query 最多尝试 2 次，禁用 LiteLLM 内层重试。上游阶段时间在动作之间检查，不是外部强制终止器。Repair 默认关闭 thinking，输出上限 2048；可通过 REPAIR_THINKING、REPAIR_REASONING_EFFORT、REPAIR_MAX_TOKENS 配置，开启时默认上限 8192。Planner/Verifier 保持非思考配置。真实兼容探测和单轮修复对照见 [配置记录](docs/Repair_思考模式配置与本地验证.md)，不将兼容通过视为修复能力提升。估算模型成本阈值为 2 美元，未知价格不是零账单，也不是严格费用上限。模型密钥留在宿主进程，不传入执行容器。

## 阅读顺序

先看 `cases/query_parser/task.md` 与 `schemas.py` 的 `CaseSpec`，再看 `cli.py` 和 `baseline.py` 如何传递对象。`repair.py` 负责模型修复，`execution.py` 负责程序验收。各文件的位置和职责见第二课，不用同时通读。

先理解四样东西：任务描述、候选工作目录、Agent 动作反馈、独立验收结果。暂时不用深入全部模型 provider 和远程执行环境。

## 后续阶段

- 补齐普通 CLI 的三角色轨迹、统一用量和失败报告。
- 接入 FastAPI、Postgres、Redis/RQ 的最小后台任务链，再提供 SSE、产物下载和部署。
- 用已有真实成功与失败产物演示；新评测须另行固定样本和预算，不继续围绕同一失败题加轮。

## 项目自身检查

```bash
uv run pytest
uv run ruff check .
```

上游：https://github.com/SWE-agent/mini-swe-agent ，MIT License。当前依赖原包，没有将其源码复制为个人实现。
