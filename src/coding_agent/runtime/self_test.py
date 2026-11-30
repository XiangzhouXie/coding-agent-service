"""Run pytest targets from a fresh output directory (Python 3.6 compatible).

Usage: python /opt/coding-agent-tools/self_test.py path::test [path ...] -- -q -x
This is a convenience runner, not a security boundary or trusted acceptance.
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path


def run(argv):
    separator = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("targets", nargs="+")
    args = parser.parse_args(argv[:separator])
    if not 0 < args.timeout <= 15:
        parser.error("--timeout must be greater than zero and at most 15 seconds")
    workspace = Path(os.environ["CODING_AGENT_WORKSPACE"]).resolve(strict=True)
    root = Path(os.environ["CODING_AGENT_SELF_TEST_ROOT"]).resolve(strict=True)
    if os.path.commonpath([str(root), str(workspace)]) == str(workspace):
        parser.error("self-test outputs must be outside the workspace")
    targets = []
    for value in args.targets:
        path, marker, selectors = value.partition("::")
        target = (workspace / path).resolve(strict=True)
        if os.path.commonpath([str(target), str(workspace)]) != str(workspace):
            parser.error("test targets must be inside the workspace")
        targets.append(str(target) + (marker + selectors if marker else ""))
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=str(root)))
    directory.chmod(0o755)  # Let the host inspect outputs created by the non-root container.
    temporary = directory / "tmp"
    temporary.mkdir()
    command = [sys.executable, "-m", "pytest"] + targets + argv[separator + 1:] + [
        "-o", "cache_dir=" + str(directory / "pytest-cache"),
        "--basetemp=" + str(temporary / "pytest"),
    ]
    environment = dict(os.environ)
    environment.update({
        "TMPDIR": str(temporary), "PYTHONDONTWRITEBYTECODE": "1",
        "MPLCONFIGDIR": str(directory / "mpl-config"),
        "XDG_CACHE_HOME": str(directory / "cache"),
    })
    record = {"kind": "repair-self-test", "trusted_acceptance": False,
              "cwd": str(directory), "command": command,
              "timeout_seconds": args.timeout, "timed_out": False}
    with (directory / "stdout.txt").open("w") as stdout, (directory / "stderr.txt").open("w") as stderr:
        process = subprocess.Popen(command, cwd=str(directory), env=environment,
                                   stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                   start_new_session=True)
        try:
            process.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            record["timed_out"] = True
        finally:
            # Terminate any children left by a test, also when its pytest parent exits.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    record["process_returncode"] = process.returncode
    record["returncode"] = 124 if record["timed_out"] else process.returncode
    (directory / "result.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    for name in ("stdout.txt", "stderr.txt"):
        content = (directory / name).read_text(encoding="utf-8", errors="replace")
        if len(content) > 32000:
            content = content[:16000] + "\n[output truncated; full log saved]\n" + content[-16000:]
        print(content, end="")
    print("\nSelf-test record: " + str(directory / "result.json"), flush=True)
    return record["returncode"]


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
