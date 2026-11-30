"""Configure optional pytest self-tests outside the editable candidate tree."""

import json
from pathlib import Path

TOOLS_MOUNT = "/opt/coding-agent-tools"
RESULTS_MOUNT = "/self-tests"
SELF_TEST_COMMAND = f"python {TOOLS_MOUNT}/self_test.py"


def configure_self_tests(output: Path, *, workspace: str) -> tuple[dict[str, str], list[str]]:
    results = output / "self-tests"
    results.mkdir()
    results.chmod(0o777)  # Disposable output; the repair container runs as nobody.
    environment = {
        "CODING_AGENT_WORKSPACE": workspace,
        "CODING_AGENT_SELF_TEST_ROOT": RESULTS_MOUNT,
    }
    (output / "self-test-environment.json").write_text(json.dumps({
        **environment, "command": SELF_TEST_COMMAND,
        "purpose": "Untrusted repair self-tests only; independent acceptance is unchanged.",
        "timeout_seconds": 15, "scope_policy": "No candidate files ignored or deleted.",
    }, indent=2), encoding="utf-8")
    return environment, [
        "--volume", f"{Path(__file__).parent / 'runtime'}:{TOOLS_MOUNT}:ro",
        "--volume", f"{results}:{RESULTS_MOUNT}:rw",
    ]
