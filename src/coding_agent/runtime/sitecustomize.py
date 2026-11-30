"""Read missing native modules from the immutable image, never missing source code.

This file runs inside old SWE-bench interpreters too; keep Python 3.6 compatibility.
It affects Repair self-tests only. Independent acceptance never loads this hook.
"""

import importlib.machinery
import json
import os
import sys


class NativeDependencyFinder:
    def __init__(self, workspace, image_source, metadata):
        self.workspace = os.path.realpath(workspace)
        self.image_source = os.path.realpath(image_source)
        self.metadata = metadata

    def find_spec(self, fullname, path=None, target=None):
        for entry in path or []:
            entry = os.path.realpath(entry)
            if os.path.commonpath([entry, self.workspace]) != self.workspace:
                continue
            relative = os.path.relpath(entry, self.workspace)
            original_parent = os.path.join(self.image_source, relative)
            spec = importlib.machinery.PathFinder.find_spec(fullname, [original_parent])
            if spec is None:
                continue
            if isinstance(spec.loader, importlib.machinery.ExtensionFileLoader):
                return spec
            # Only controller-registered, originally absent version metadata may fall back.
            registered = self.metadata.get(fullname)
            if (registered and isinstance(spec.loader, importlib.machinery.SourceFileLoader)
                    and os.path.realpath(spec.origin)
                    == os.path.realpath(os.path.join(self.image_source, registered))):
                return spec
        return None


def install():
    config_path = os.environ.get("CODING_AGENT_RUNTIME_CONFIG")
    if not config_path:
        return
    with open(config_path) as stream:
        config = json.load(stream)
    # Append after ordinary finders: edited Python code in /workspace always wins.
    sys.meta_path.append(NativeDependencyFinder(
        config["workspace"], config["image_source"], config["metadata_modules"],
    ))


install()
