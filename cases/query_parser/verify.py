"""Trusted acceptance checks, kept outside the agent's editable repository."""

import importlib.util
import json
import sys
from pathlib import Path


def main() -> int:
    sys.dont_write_bytecode = True
    path = Path(sys.argv[1]) / "querykit.py"
    spec = importlib.util.spec_from_file_location("candidate_querykit", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = [
        ("", {}),
        ("a=1", {"a": ["1"]}),
        ("tag=python&tag=agent", {"tag": ["python", "agent"]}),
        ("flag=&name=x", {"flag": [""], "name": ["x"]}),
        ("q=hello+world&city=%E5%8C%97%E4%BA%AC", {"q": ["hello world"], "city": ["北京"]}),
    ]
    failures = []
    for query, expected in cases:
        actual = module.parse_query(query)
        if actual != expected:
            failures.append({"query": query, "expected": expected, "actual": actual})
    print(json.dumps({"passed": len(cases) - len(failures), "total": len(cases),
                      "failures": failures}, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
