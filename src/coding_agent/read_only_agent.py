"""Model and read_file loop shared by planning and verification."""

import json
import os
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

TRACE_DIRECTORY: ContextVar[Path | None] = ContextVar("read_only_trace_directory", default=None)

READ_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "Read a bounded UTF-8 file page: at most 200 lines and 8000 content characters. "
            "Line numbers are inclusive (100..299 is 200 lines). Oversized ranges return "
            "the first page, with actual line numbers and next_start_line for continuation."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path relative to the workspace, such as querykit.py.",
                },
                "start_line": {"type": "integer", "minimum": 1, "description": "First line, starting at 1."},
                "end_line": {"type": "integer", "minimum": 1, "description": "Last line, inclusive."},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
}

LIST_FILES_TOOL = {
    "type": "function",
    "function": {
        "name": "list_files",
        "description": "List one workspace directory, at most 100 entries. A listing is not edit permission.",
        "parameters": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Relative directory, default '.'"},
                "offset": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
    },
}

SEARCH_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "search_file",
        "description": "Find a literal string in one file; returns up to 20 line numbers and short excerpts.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
            "required": ["path", "text"], "additionalProperties": False,
        },
    },
}


def workspace_path(workspace: Path, path: str) -> Path:
    relative_path = Path(path)
    if relative_path.is_absolute():
        raise ValueError("Path must be relative to the workspace")
    root = workspace.resolve(strict=True)
    target = (root / relative_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Path cannot access outside the workspace")
    return target


def read_file(
    workspace: Path, path: str, *, start_line: int = 1, end_line: int | None = None,
) -> str:
    """Read a file; direct callers retain full-file reads unless a range is supplied."""
    target = workspace_path(workspace, path)
    if not target.is_file():
        raise ValueError("read_file requires a regular file")

    if type(start_line) is not int or start_line < 1:
        raise ValueError("start_line must be a positive integer")
    if end_line is not None and (type(end_line) is not int or end_line < start_line):
        raise ValueError("end_line must be an integer at least start_line")
    text = target.read_text(encoding="utf-8")
    if start_line == 1 and end_line is None:
        return text
    return "".join(text.splitlines(keepends=True)[start_line - 1:end_line])


def list_files(workspace: Path, directory: str = ".", offset: int = 0) -> str:
    target = workspace_path(workspace, directory)
    if not target.is_dir():
        raise ValueError("directory must be a directory")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    entries = sorted(target.iterdir(), key=lambda item: item.name)
    names = [item.name + ("/" if not item.is_symlink() and item.is_dir() else "")
             for item in entries[offset:offset + 100]]
    return json.dumps({"entries": names, "next_offset": offset + 100 if offset + 100 < len(entries) else None})


def execute_read_only_tool(workspace: Path, name: str, arguments: str) -> str:
    args = json.loads(arguments)
    if not isinstance(args, dict):
        raise TypeError("Tool arguments must be a JSON object")
    if name == "list_files":
        return list_files(workspace, **args)
    if name == "search_file":
        return search_file(workspace, **args)
    if name != "read_file":
        raise ValueError("Unsupported read-only tool")
    start = args.get("start_line", 1)
    if type(start) is not int or start < 1:
        raise ValueError("start_line must be a positive integer")
    end = args.get("end_line", start + 199)
    if type(end) is not int or end < start:
        raise ValueError("end_line must be an integer at least start_line")
    page_end = min(end, start + 199)
    # Read one look-ahead line to report continuation without claiming to have
    # returned it. Direct read_file callers keep their existing behavior.
    args.update(start_line=start, end_line=page_end + 1)
    lines = read_file(workspace, **args).splitlines(keepends=True)
    window = lines[:page_end - start + 1]
    if not window:
        return f"{args['path']}: no content at or after line {start}; next_start_line=null"
    kept = []
    size = 0
    for line in window:
        if size + len(line) > 8000:
            break
        kept.append(line)
        size += len(line)
    if not kept:
        # Do not silently describe a partial long line as a complete source page.
        return (
            f"{args['path']} line {start} (partial)\n{window[0][:8000]}\n"
            f"[character limit reached within line {start}; remaining characters omitted. "
            f"Use search_file for a literal; following lines start at {start + 1}.]"
        )
    actual_end = start + len(kept) - 1
    more = len(lines) > len(kept)
    next_line = str(actual_end + 1) if more else "null"
    return (
        f"{args['path']} lines {start}-{actual_end}\n" + "".join(kept)
        + f"\n[page bounded to 200 lines/8000 characters; next_start_line={next_line}]"
    )


def search_file(workspace: Path, path: str, text: str) -> str:
    if not isinstance(text, str) or not text:
        raise ValueError("text must be a non-empty literal string")
    matches = []
    for line_number, line in enumerate(read_file(workspace, path).splitlines(), 1):
        if text in line:
            matches.append({"line": line_number, "text": line[:240]})
            if len(matches) == 20:
                break
    return json.dumps({"matches": matches}, ensure_ascii=False)


class ReadOnlyAgentError(RuntimeError):
    """The model loop stopped before returning a final reply."""


def run_read_only_agent(
    messages: list[dict], *, workspace: Path, model_name: str,
    result_model: type[BaseModel] | None = None,
    max_calls: int = 9,
) -> str:
    if type(max_calls) is not int or not 1 <= max_calls <= 9:
        raise ReadOnlyAgentError("max_calls必须为1到9之间的整数。")
    if not model_name or model_name == "provider/model-name":
        raise ReadOnlyAgentError("请在 .env 中配置 MODEL_NAME。")

    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm
    from openai import OpenAIError

    model_options = {"timeout": 60, "max_tokens": 4096, "max_retries": 0}
    if model_name.startswith("openai/deepseek"):
        model_options["extra_body"] = {"thinking": {"type": "disabled"}}

    trace_directory = TRACE_DIRECTORY.get()
    trace = []
    trace_path = trace_directory / f"{uuid4().hex}.json" if trace_directory else None
    last_error = None
    for call_index in range(max_calls):
        # Repository tasks may require several files. Reserve the last call for the result.
        options = {}
        if call_index >= max(0, max_calls - 2):
            messages.append({"role": "user", "content": "请根据已有证据返回约定结构的最终 JSON 对象。"})
            options = {"tool_choice": "none", "response_format": {"type": "json_object"}}
        try:
            response = litellm.completion(
                model=model_name, messages=messages,
                tools=[READ_FILE_TOOL, LIST_FILES_TOOL, SEARCH_FILE_TOOL],
                **model_options, **options,
            )
        except (OpenAIError, litellm.BudgetExceededError) as exc:
            if "insufficient balance" in str(exc).lower():
                raise ReadOnlyAgentError("模型接口余额不足。") from exc
            raise ReadOnlyAgentError(f"模型调用失败（{type(exc).__name__}）。") from exc

        if not response.choices:
            raise ReadOnlyAgentError("模型没有返回回复。")
        reply = response.choices[0].message
        if trace_path:
            trace.append({
                "messages": [*messages, reply.model_dump(exclude_none=True)],
                "usage": response.usage.model_dump() if response.usage else None,
                "finish_reason": response.choices[0].finish_reason,
            })
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
        if not reply.tool_calls:
            try:
                parsed = json.loads(reply.content or "")
                if not isinstance(parsed, dict):
                    raise TypeError("最终结果必须是 JSON 对象")
                if result_model is not None:
                    result_model.model_validate(parsed)
                return reply.content
            except (ValueError, TypeError) as exc:
                last_error = f"JSON 输出无效：{exc}"
                if trace_path:
                    trace[-1]["parse_error"] = last_error[:2000]
                    trace_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
            messages.append(reply.model_dump(exclude_none=True))
            messages.append({
                "role": "user", "content": f"{last_error[:2000]}\n请修正格式或缺失字段，直接返回规定的 JSON 对象。",
            })
            continue

        messages.append(reply.model_dump(exclude_none=True))
        for call in reply.tool_calls:
            try:
                content = execute_read_only_tool(workspace, call.function.name, call.function.arguments)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                content = f"工具调用失败：{type(exc).__name__}: {str(exc)[:400]}。请检查相对路径和分页参数。"
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})

    raise ReadOnlyAgentError(last_error[:2000] if last_error else "达到模型调用上限。")
