"""Import a real compiled extension without overlaying old image Python source."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from pydantic_core import _pydantic_core

from coding_agent.native_runtime import configure_native_runtime
from coding_agent.repair import snapshot_files
from coding_agent.runtime.sitecustomize import NativeDependencyFinder


def setup_runtime(tmp_path, *, tracked_version=False):
    workspace = tmp_path / "workspace"
    image = tmp_path / "image"
    package = workspace / "lib/matplotlib"
    native = image / "lib/matplotlib"
    package.mkdir(parents=True)
    native.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "logic.py").write_text("VALUE = 'edited'\n")
    (native / "logic.py").write_text("VALUE = 'old image source'\n")
    (native / "_version.py").write_text("VERSION = 'from-image'\n")
    (native / "hidden.py").write_text("VALUE = 'unregistered Python'\n")
    shutil.copyfile(_pydantic_core.__file__, native / Path(_pydantic_core.__file__).name)
    original, _ = snapshot_files(workspace)
    if tracked_version:
        original["lib/matplotlib/_version.py"] = b"VERSION = 'tracked'\n"
    output = tmp_path / "output"
    output.mkdir()
    _, mounts = configure_native_runtime(
        original, output, workspace=str(workspace), image_source=str(image), image="image-id",
    )
    hook = Path(__file__).parents[1] / "src/coding_agent/runtime"
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": f"{hook}:{workspace / 'lib'}",
           "CODING_AGENT_RUNTIME_CONFIG": str(output / "runtime/config.json")}
    return workspace, image, env, mounts


def test_real_native_import_retains_edited_python_and_leaves_no_workspace_artifacts(tmp_path):
    workspace, image, env, mounts = setup_runtime(tmp_path)
    before, _ = snapshot_files(workspace)
    code = (
        "import json; from matplotlib import _pydantic_core, logic, _version; "
        "print(json.dumps([_pydantic_core.from_json(b'{\"x\":1}'), logic.VALUE, "
        "_version.VERSION, _pydantic_core.__file__]))"
    )
    result = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                            capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr
    quoted, value, version, origin = json.loads(result.stdout)
    assert (quoted, value, version) == ({"x": 1}, "edited", "from-image")
    assert Path(origin).is_relative_to(image)
    assert snapshot_files(workspace) == (before, [])
    assert len(mounts) == 6 and all(mount.endswith(":ro") for mount in mounts[1::2])
    assert mounts[-1].endswith(f"{image}/.git:ro")


def test_deleted_tracked_python_does_not_fall_back_to_unchanged_image(tmp_path):
    workspace, _, env, _ = setup_runtime(tmp_path)
    (workspace / "lib/matplotlib/logic.py").unlink()
    result = subprocess.run([sys.executable, "-B", "-c", "import matplotlib.logic"], env=env,
                            capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode != 0
    assert "No module named 'matplotlib.logic'" in result.stderr


def test_tracked_or_unregistered_python_metadata_is_not_hidden_by_fallback(tmp_path):
    _, _, env, _ = setup_runtime(tmp_path, tracked_version=True)
    for name in ("_version", "hidden"):
        result = subprocess.run([sys.executable, "-B", "-c", f"import matplotlib.{name}"],
                                env=env, capture_output=True, text=True, timeout=15, check=False)
        assert result.returncode != 0


def test_packages_outside_workspace_do_not_use_image_native_fallback(tmp_path):
    finder = NativeDependencyFinder(str(tmp_path / "editable"), str(tmp_path / "image"), {})
    assert finder.find_spec("_json", [str(tmp_path / "other")]) is None


def test_swebench_runner_preserves_image_repo_and_edits_workspace(monkeypatch):
    from coding_agent import swebench_batch

    captured = {}
    monkeypatch.setattr(swebench_batch, "run_repair", lambda *args, **kw: captured.update(kw))
    swebench_batch.repair_in_testbed("case", "workspace", "image", "output")
    assert captured["repository_path"] == "/workspace"
    assert captured["image_source_path"] == "/testbed"
