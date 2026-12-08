"""Validate checkout paths and the optional config before installing Ruff."""

import os
import re
import sys
from pathlib import Path


def check_targets(checkout, raw):
    # Use the same three separators as the commands. The commands still build
    # their own argv from the original input, including literal '-' and '@'.
    words = re.findall(r"[^ \t\n]+", raw) or ["."]
    visited = set()

    def confined(path):
        resolved = path.resolve()
        if not resolved.is_relative_to(checkout):
            raise ValueError(f"target resolves outside the checkout: {path}")
        return resolved

    # Ruff can read a symlinked file while recursively scanning a directory.
    # Visit each physical directory once, including internal links and cycles.
    pending = [confined(checkout / word) for word in words]
    while pending:
        path = pending.pop()
        if path in visited or not path.is_dir():
            continue
        visited.add(path)
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.is_symlink():
                    pending.append(confined(Path(entry.path)))
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))


def main(job, targets, config):
    try:
        check_targets(Path.cwd(), targets)
        if config and (not Path(config).is_file() or not os.access(config, os.R_OK)):
            raise ValueError(f"unreadable configuration file: {config}")
    except (OSError, ValueError, RuntimeError) as error:
        print(f"ruff/{job} prepare: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(
        main(sys.argv[1], os.environ["JOB_TARGETS"], os.environ["JOB_CONFIG_FILE"])
    )
