"""Server-managed case IDs; HTTP clients cannot provide local paths or check scripts."""

from coding_agent.baseline import ROOT, load_case

CASE_FILES = {
    "synthetic-query-parser": ROOT / "cases/query_parser/case.json",
    "boltons-lru-348": ROOT / "cases/boltons_lru_348/case.json",
}


def registered_case(case_id: str):
    path = CASE_FILES.get(case_id)
    if path is None:
        raise KeyError(case_id)
    case = load_case(path)
    if case.case_id != case_id:
        raise RuntimeError("Registered case ID does not match its configuration")
    return case


def case_catalog(allow_model: bool) -> list[dict]:
    cases = []
    for case_id in CASE_FILES:
        case = registered_case(case_id)
        modes = ["smoke"] if case_id == "synthetic-query-parser" else []
        if allow_model:
            modes.append("model")
        cases.append({"case_id": case_id, "task": case.task, "synthetic": case.synthetic,
                      "allowed_files": list(case.allowed_files), "available_modes": modes})
    return cases
