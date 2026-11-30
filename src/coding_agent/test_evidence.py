"""Extract bounded failure evidence without forwarding entire build/test logs."""

import re

from coding_agent.schemas import TestResult

MAX_DIAGNOSTIC_CHARS = 6000


def test_diagnostics(result: TestResult) -> str:
    """Prefer unittest/pytest failure sections; keep raw logs in the run artifacts."""
    if not result.reproduces_failure:
        return ""
    log = result.stdout + "\n" + result.stderr
    starts = list(re.finditer(r"(?m)^(?:FAIL|ERROR): .+", log))
    if not starts:
        starts = list(re.finditer(r"(?m)^=+ (?:FAILURES|ERRORS) =+.*$", log))
    if not starts:
        starts = list(re.finditer(r"(?m)^Traceback \(most recent call last\):", log))
    excerpts = []
    for match in starts[:4]:
        section = log[match.start():match.start() + 3000]
        # A unittest failure ends before the next case separator or run summary.
        section = re.split(r"\n(?:={10,}|Ran \d+ tests?\b)", section, maxsplit=1)[0]
        excerpts.append(section.rstrip())
    return "\n\n".join(excerpts)[:MAX_DIAGNOSTIC_CHARS]
