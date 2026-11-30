"""Explain the difference between acceptance logs and editable workspace files."""

import ast
import json
import re
from pathlib import Path, PurePosixPath

from coding_agent.schemas import TestResult
from coding_agent.test_evidence import test_diagnostics

TEST_ENVIRONMENT_CONTEXT = (
    "验收测试由程序在独立环境执行，可能额外加入测试；当前工作区不一定有同名测试。"
    "日志中的绝对路径和行号属于验收副本，不能直接当作当前文件的位置。"
    "程序会提供对应测试在工作区的核对结果。若文件缺失或没有同名静态定义，"
    "不要反复全仓库搜索该测试，也不要创建或修改验收测试；"
    "依据原始需求、实际断言和业务源码定位问题，选择工作区已有的小测试或临时内存复现。"
    "静态核对未找到定义不排除动态生成或导入的测试。"
)


def acceptance_context(result: TestResult, workspace: Path) -> str:
    """Check only test frames in the bounded log excerpt, without executing test code."""
    frames = re.findall(
        r'''(?m)^\s*File ["']([^"'\n]+)["'], line \d+, in (test_\w+)\s*$''',
        test_diagnostics(result),
    )
    root = workspace.resolve(strict=True)
    locations = []
    seen = set()
    for logged_path, function in frames:
        if (logged_path, function) in seen:
            continue
        seen.add((logged_path, function))
        relative = PurePosixPath(logged_path)
        for prefix in ("/testbed/", "/workspace/", root.as_posix() + "/"):
            if logged_path.startswith(prefix):
                relative = PurePosixPath(logged_path.removeprefix(prefix))
                break
        if relative.is_absolute() or ".." in relative.parts or "\\" in logged_path:
            locations.append({"function": function, "status": "path_not_mapped"})
            continue
        target = root / relative
        if not target.resolve().is_relative_to(root):
            locations.append({"function": function, "status": "path_not_mapped"})
            continue
        location = {"path": relative.as_posix(), "function": function}
        if not target.is_file():
            location["status"] = "file_missing"
        else:
            try:
                tree = ast.parse(target.read_text(encoding="utf-8"))
                defined = any(
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == function for node in ast.walk(tree)
                )
                location["status"] = "statically_defined" if defined else "not_statically_defined"
            except (OSError, UnicodeError, SyntaxError):
                location["status"] = "unable_to_inspect"
        locations.append(location)
    return TEST_ENVIRONMENT_CONTEXT + "\n工作区核对结果：" + json.dumps(
        locations, ensure_ascii=False,
    )
