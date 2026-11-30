# 一 从提交任务到查询结果

一次代码修复可能要多次请求模型并运行 Docker。FastAPI 把请求登记为任务，先给客户端一个可查询的编号。后台线程领取任务，子进程运行 LangGraph。两边都通过同一个 SQLite 文件读写执行状态。

```text
POST /tasks → SQLite 入队 → Worker 领取 → 子进程执行 LangGraph
GET 状态或结果 ← SQLite 读取进度和结果 ← 子进程写回
```

## 1. 提交的是案例还是任务

`CaseSpec` 描述的是可重复运行的案例，包括原始代码目录、要解决的问题、允许修改的文件和验收配置。`task` 是其中某一次运行。对同一个 `case_id` 提交两次，就会得到两个 `task_id`，各自有状态、工作区和结果。API 根据登记表校验案例，子进程也通过登记表由 ID 加载案例。 [案例登记](../../src/coding_agent/task_registry.py) · [提交入口](../../src/coding_agent/api.py#L122)

**为什么提交接口返回 `202`？** 任务已被接受并写入队列，修复在后台继续。响应带 `task_id`，`Location` 指向状态接口。`get_store()` 在请求处理时从 `request.app.state` 取出服务启动时创建的 `TaskStore`。 [API 实现](../../src/coding_agent/api.py#L76)

## 2. Worker 怎么知道有任务

`tasks` 表保存一行任务的最新状态。`task_events` 按顺序保留阶段事件。`store.create()` 在同一次数据库事务里写入 `queued` 任务及 `created` 事件。写完才调用 `notify()`，通过线程事件缩短 Worker 等待时间。Worker 被唤醒后调用 `claim()`，自己从数据库取任务。 [入队与领取](../../src/coding_agent/task_store.py#L57) · [Worker 循环](../../src/coding_agent/task_worker.py#L52)

**提醒错过了怎么办？** Worker 的等待有超时，醒来会重新查数据库。任务记录持久化在 SQLite 中。领取时用 `BEGIN IMMEDIATE` 把查找和更新放在同一事务里，有运行中的任务时暂缓领取。Worker 还会持有数据目录下的进程锁。当前每个队列同一时刻执行一个任务。 [领取事务](../../src/coding_agent/task_store.py#L85) · [进程锁](../../src/coding_agent/task_worker.py#L62)

## 3. 后台线程和子进程怎么分工

线程用 `Popen` 启动 Python 子进程，传给它 `--data-dir` 和 `--task-id`，并把输出和错误流写到任务目录的 `worker.log`。子进程创建自己的 `TaskStore`，通过相同的数据目录打开同一个 `tasks.sqlite3`，按编号读任务，最终执行 `run_workflow(..., on_event=progress)`。线程通过 `poll()` 看子进程是否仍在运行。 [启动及监控子进程](../../src/coding_agent/task_worker.py#L104) · [子进程入口](../../src/coding_agent/task_runner.py#L81)

**为什么用子进程？** 这个项目要为模型请求、命令执行和测试设置整个任务的时限。分成子进程后，Worker 能监控它，超过总时限或服务关闭时能终止它并清理该任务的容器。 [超时与清理](../../src/coding_agent/task_worker.py#L117)

## 4. 浏览器为什么能读到节点进度

构图时用 `observed()` 包装节点。节点开始或结束时，包装器调用 `on_event(...)`。API 子进程传进去的 `on_event` 就是 `progress()`，它调用 `store.progress()` 更新任务当前的 `stage` 和 `attempt`，并追加一条事件。浏览器用 `GET /tasks/{task_id}` 查这份进度。 [节点事件](../../src/coding_agent/workflow.py#L192) · [回调落库](../../src/coding_agent/task_runner.py#L97) · [状态接口](../../src/coding_agent/api.py#L142)

## 5. 补丁怎么从磁盘到了 HTTP 响应

`finalize` 将补丁和报告保存到 `run/`。子进程用 `build_result()` 读取这些文件并打包，`store.finish()` 再用 `json.dumps()` 把字典序列化为字符串，写到 `tasks.result_json`。客户端调用 `GET /tasks/{task_id}/result` 时，FastAPI 从路径取出编号，`store.get()` 用 `WHERE task_id=?` 查出数据库行，再用 `json.loads()` 解析其中的结果。 [打包结果](../../src/coding_agent/task_runner.py#L66) · [写入终态](../../src/coding_agent/task_store.py#L108) · [结果接口](../../src/coding_agent/api.py#L146)

**为什么状态和结果分成两个接口？** 状态接口支持执行中查询，响应侧重节点与时间。结果接口读的是终态的数据，包含可能较大的补丁和报告。任务还在执行时，请求结果会收到 `409`。 [状态与结果接口](../../src/coding_agent/api.py#L142)

## 6. 子进程崩溃或服务重启怎么处理

如果子进程退出时还没有写入终态，Worker 会尝试把任务标成 `failed`。这条写入只匹配 `status='running'` 的任务，因此已经保存的成功结果仍可查询。重启后，Worker 拿到队列锁才检查遗留的运行中任务，将它们标成 `interrupted`。排队任务继续等待领取，已中断任务保留日志和产物供排查。 [进程退出处理](../../src/coding_agent/task_worker.py#L117) · [遗留任务处理](../../src/coding_agent/task_store.py#L125)

**SQLite 能扩到什么规模？** 当前实现面向单机、单活跃任务，优先让队列和状态同库落盘，部署简单。多 Worker 或接收任意仓库任务，需要另外设计领取协议、执行资源归属和权限模型。现有客户端通过查询接口读取事件。 [任务服务使用边界](../FastAPI任务服务_20261113.md)
