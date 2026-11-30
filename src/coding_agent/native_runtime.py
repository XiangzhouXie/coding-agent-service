"""Keep editable source separate from the image's compiled dependencies."""

import json
from pathlib import Path

HOOK_MOUNT = "/opt/coding-agent-runtime"
CONFIG_MOUNT = "/opt/coding-agent-runtime-config"


def configure_native_runtime(
    original: dict[str, bytes], output: Path, *, workspace: str, image_source: str, image: str,
) -> tuple[dict[str, str], list[str]]:
    if (not workspace.startswith("/") or not image_source.startswith("/")
            or workspace == image_source):
        raise ValueError("Editable workspace and immutable image source must be separate paths")
    metadata = {}
    for module, relative in [
        ("matplotlib._version", "lib/matplotlib/_version.py"),
        ("_pytest._version", "src/_pytest/_version.py"),
        ("_pytest._version", "_pytest/_version.py"),
    ]:
        package_init = str(Path(relative).parent / "__init__.py")
        if package_init in original and relative not in original:
            metadata[module] = relative
    config = {"workspace": workspace, "image_source": image_source, "metadata_modules": metadata}
    directory = output / "runtime"
    directory.mkdir()
    directory.chmod(0o755)
    config_file = directory / "config.json"
    config_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
    config_file.chmod(0o644)
    hidden_git = directory / "hidden-git"
    hidden_git.mkdir(mode=0o755)
    (output / "runtime-environment.json").write_text(json.dumps({
        **config, "image": image,
        "image_git_hidden": True,
        "scope_policy": "No build files ignored or removed; every candidate change stays audited.",
        "purpose": "Repair imports only; independent acceptance is unchanged.",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    environment = {
        "CODING_AGENT_RUNTIME_CONFIG": f"{CONFIG_MOUNT}/config.json",
        "PYTHONPATH": ":".join([HOOK_MOUNT, workspace, f"{workspace}/src", f"{workspace}/lib"]),
        "TMPDIR": "/tmp",
    }
    mounts = ["--volume", f"{Path(__file__).parent / 'runtime'}:{HOOK_MOUNT}:ro",
              "--volume", f"{directory}:{CONFIG_MOUNT}:ro",
              "--volume", f"{hidden_git}:{image_source}/.git:ro"]
    return environment, mounts
