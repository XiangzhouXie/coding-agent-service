# 练习任务：保留 URL 查询参数

这是人为构造的环境验收题，不是真实 GitHub Issue，也不属于最终评测成绩。

修复 `querykit.py` 中的 `parse_query`：

- 输入是 URL query string，不含开头的 `?`。
- 返回 `dict[str, list[str]]`，每个键的值始终是列表。
- 保留重复参数的所有值及其顺序。
- 保留空值，例如 `flag=` 的值为 `[""]`。
- 按标准 URL 规则处理百分号编码和加号。
- 空输入返回 `{}`。

只修改 `querykit.py`，不删除或修改验收规则。
