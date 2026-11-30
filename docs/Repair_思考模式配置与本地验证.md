# Repair 思考模式：配置与本地验证

2026-11-12。本次只增加可选配置并验证本地调用链，DeepSeek 请求为 0，没有开始新评测。

## 为什么改

此前 Repair 对 DeepSeek 显式关闭 thinking，每次响应最多 2048 tokens。现在允许选择推理配置，供后续有预算上限的能力对照使用。尚无证据证明旧配置是失败的唯一原因，也不能保证开启 thinking 就能修好代码。

## 配置怎么用

配置读取位于 `src/coding_agent/model_profile.py`，由 `run_repair()` 在创建模型时使用。只影响 Repair，Planner 和 Reviewer 仍沿用原配置。

| 环境变量 | 默认值 | 含义 |
|---|---|---|
| `REPAIR_THINKING` | `disabled` | `disabled` 关闭，`enabled` 开启 |
| `REPAIR_REASONING_EFFORT` | `high` | 开启时传递，可选 `low/high/max` |
| `REPAIR_MAX_TOKENS` | 关闭时 2048，开启时 8192 | 可显式覆盖，本项目限制为 1～32768 |

开启示例，仅供后续实验使用：

```ini
REPAIR_THINKING=enabled
REPAIR_REASONING_EFFORT=high
REPAIR_MAX_TOKENS=8192
```

本次仅更新 `.env.example`，没有修改实际 `.env`。不填写新变量时，原来的 disabled/2048 请求配置保持一致。当前思考配置只适配项目使用的 `openai/deepseek...` 路由，其他路由开启时明确报错。

两种模式默认 token 上限不同，未来应称为“配置组合对照”，不能将结果全部归因于 thinking 开关。若要严格控制变量，应预先约定相同上限，同时说明推理也消耗响应预算。每次请求超时仍为 60 秒，每轮 15 次决策、300 秒和最多 3 轮的限制不变；尚未验证它们是否足够支撑真实 thinking 任务。

每轮修复目录新增 `repair-model-profile.json`，记录模型名、思考开关、effort、token 上限和超时，不记录 API Key。固定脚本自检标记为 `scripted-no-model`，不能算真实模型修复。

## 本地发现并修复的问题

固定依赖 LiteLLM 1.81.0 不识别该 OpenAI 兼容路由的 reasoning_effort 能力，会在发请求前抛出 UnsupportedParamsError。现使用该版本支持的 `allowed_openai_params=["reasoning_effort"]` 明确放行这个参数，没有全局忽略参数，也没有升级依赖。

[DeepSeek 官方说明](https://api-docs.deepseek.com/guides/thinking_mode/)要求工具调用时保留先前的 reasoning_content。本地测试走真实 mini-swe-agent → LiteLLM → OpenAI SDK 序列化链路，在 HTTP 发送入口拦截请求，用虚构地址、虚构密钥和固定响应替代服务端，连续检查三轮工具调用。先前普通 assistant 消息以及工具调用消息里的 reasoning_content 均保留在后续 HTTP 请求中，thinking、reasoning_effort 和 token 上限也实际进入请求体。测试没有执行模型生成的 shell 命令。

另用固定脚本运行真实 Repair 配置分支，确认配置传入模型构造器并保存到每轮文件；验证 Planner/Reviewer 不受新变量影响，错误配置会被拒绝。

## 验证结果与边界

130 项本地测试、Ruff 通过。测试有 4 条来自依赖的事件循环弃用/序列化警告；断言检查了实际生成的消息和请求体。日志和源码哈希位于 `runs/evaluations/repair-thinking-local/`。

本地假响应不能证明 DeepSeek 服务端接受请求，也没有观察真实推理耗时、费用或修复能力。旧成绩和失败记录均保留，剩余 35 题未启动。

后续先预先约定一次小范围、有限请求数的真实工具兼容检查；如通过，再决定是否做 Repair 单独配置对照。先固定任务输入、验收方式和停止条件，再运行，不继续无上限重试已知失败题。

## 首次真实接口检查：首轮工具可用，多轮推理未确认

真实探测使用 enabled/high/2048，小于修复配置的默认 8192，仅验证传输。最多 3 次请求，首个不满足条件即停止。第一次 SDK 正常返回预期 bash 工具调用，但 reasoning_content 为空字符串，记录的 reasoning_tokens 为 0，未达到预定非空推理条件，因此只请求 1 次就停止。用量 441 tokens（prompt 388、completion 53），耗时 1.08 秒。

实际请求体已核对包含 thinking 和 reasoning_effort。可确认首轮工具调用与参数传输可用，尚未确认有思考内容的多轮调用。不能仅据这个简单任务的空推理输出判定服务端或适配器存在故障；没有原始 HTTP 响应可作进一步区分。本次未改生产代码、实际 .env、历史分数，也未执行工具命令、启动修复评测或剩余 35 题。

预先约定的停止条件已执行，结果未被改为通过。完整记录见 `runs/evaluations/repair-thinking-provider-probe/README.md`。后续如继续定位，先另行限定小任务和请求上限，并保存原始 HTTP 响应，不直接进行整题修复。

## 原始响应定位：思考生效，本次 2048 输出上限耗尽

另行约定最多 3 次请求、首次异常即停，用需要推理的作业排序小任务保存原始 HTTP 响应。本次 enabled/high/2048 实际只请求 1 次：HTTP 200，prompt 544、completion 2048、合计 2592 tokens，耗时 12.83 秒。

服务端原始 reasoning_content 非空，6080 字符，reported reasoning_tokens 为 2048；finish_reason=length，没有 content 或 tool_calls。mini-swe-agent 因缺少工具调用抛出 FormatError，故没有继续请求。它说明本次推理已用尽响应预算，不能当作适配器丢推理字段。使用同一原始响应离线回放真实 SDK，确认推理内容逐字保留并复现格式异常；该回放新增 DeepSeek 调用为 0。

已确认这个配置能获得服务端推理，但有推理内容的多轮工具往返仍未验证。enabled 的项目默认值仍为 8192，本次 2048 是显式小预算探测；没有自动增加预算重试，也不能保证 8192 足够或提高修复成功率。生产代码、实际 .env 和评测成绩未改，不运行剩余 35 题。完整记录见 `runs/evaluations/repair-thinking-raw-probe/README.md`。

## 8192 预算下的真实多轮检查：通过

另行约定最多 3 次请求，采用项目已有 enabled/high/8192 配置，相同小任务、提示及超时设置。调用前明确允许结束等后续轮不新增推理，但必须保留先前推理。实际三轮均产生非空推理，旧的每轮非空条件也满足，判定修订没有改变本次结论。

三次请求全部正常返回工具调用，原始响应与 SDK 的 reasoning_content 逐字一致，先前推理完整出现在下一轮请求中，最终发出约定结束命令。两次排序答案与本地穷举结果一致，仅作为小任务观测，不计代码修复通过数。命令未实际执行。

耗时 31.84 秒，prompt 11,050、completion 5,737、合计 16,787 tokens；逐轮 completion 为 3,638、1,971、128。首轮已超过旧 2048 上限，8192 下本次没有截断。前三轮传输探测合计 5 次请求、19,820 tokens，未核对实际账单金额。

当前模型与适配器在此小任务中的真实多轮工具兼容性已确认，但修复能力和评测成功率尚未复测。没有改生产代码或实际 .env，不追加付费运行、不扩跑剩余 35 题。完整记录见 `runs/evaluations/repair-thinking-8192-probe/README.md` 和 audit.json。

## 后续单轮真实 Repair 对照：两组均 1/5

另行固定 django-13220 开发诊断：两份原始工作区、同样初始提示、同为 8192 输出上限、15 次决策和 300 秒；关闭与开启各跑一轮，没有 Planner/Reviewer、旧反馈或人工提示。参考修复先通过 5/5，两份原始代码均为 1/5。实际初始消息哈希相同、代码未改。

关闭组 7 次请求、19,446 tokens、16.90 秒；开启组 9 次请求、77,372 tokens、62.39 秒。两组正常提交且范围合法，官方检查均 1/5，没有截断。总计 16 次请求、96,818 tokens，未核对账单。

两份补丁都仍在比较展示文本，丢失 code/params 信息；开启组自测还将不同 code 的对象设为应相等，且缺少可用 hash，官方验收发现 TypeError。真实推理传递正常，但没有改善本题修复。该单次开发对照不支持默认开启思考或扩大评测，也不能证明思考普遍无效。实际 .env 保持原样，旧分数不改写，不追加轮次或运行剩余 35 题。

详见 `runs/evaluations/repair-profile-pair-13220/README.md`、comparison.json 与 observations.json。这是单轮 Repair 配置比较，不是完整多 Agent 成绩；生产源码核对与此前 130 项测试通过时一致，本轮未重跑全套测试。
