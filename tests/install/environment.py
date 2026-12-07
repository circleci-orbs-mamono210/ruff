"""Snapshot the caller's Python and non-Ruff executables in this Bash step."""

import importlib.metadata
import json
import os
import shutil
import site
import subprocess
import sys
from pathlib import Path


def snapshot(shell_path):
    suffix = f"{sys.version_info.major}.{sys.version_info.minor}"
    names = (
        "python",
        "python3",
        "pip",
        "pip3",
        f"python{suffix}",
        f"pip{suffix}",
        "bash",
        "git",
    )
    # A pyenv shim may change PATH in its Python child. Compare the Bash caller.
    paths = shell_path.split(os.pathsep)
    if "ORBSS_RUFF_ROOT" in os.environ:
        public = Path(os.environ["ORBSS_RUFF_ROOT"]) / "bin"
        assert set(public.iterdir()) == {public / "ruff"}
        assert paths.count(str(public)) == 1 and paths[0] == str(public)
        paths = paths[1:]
    try:
        original_ruff = importlib.metadata.version("ruff")
    except importlib.metadata.PackageNotFoundError:
        original_ruff = None
    return {
        "command_paths": {name: shutil.which(name, path=shell_path) for name in names},
        "path": paths,
        "virtual_env": os.environ.get("VIRTUAL_ENV"),
        "sys_executable": sys.executable,
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "site_packages": site.getsitepackages(),
        "user_site": site.getusersitepackages(),
        "pip": subprocess.check_output(
            [sys.executable, "-m", "pip", "--version"], text=True
        ).strip(),
        "original_ruff_package": original_ruff,
    }


if __name__ == "__main__":
    print(json.dumps(snapshot(sys.argv[1]), indent=2, sort_keys=True))
