#!/usr/bin/env python3
"""Render the course report with the configured Zsh pandoc alias."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path, default=Path("docs/report.md"))
    args = parser.parse_args()
    source = args.report.resolve(strict=True)
    command = ["zsh", "-ic", 'pandoc "$1"', "zsh", str(source)]
    windows_temp = Path("/mnt/c/Users/Admin/AppData/Local/Temp")
    if windows_temp.is_dir():
        # The alias's LaTeX image filter emits relative paths. Windows XeLaTeX
        # needs a Windows-visible working directory to find those figures.
        with tempfile.TemporaryDirectory(prefix="pj-report.", dir=windows_temp) as stage:
            shutil.copytree(source.parent / "figures", Path(stage) / "figures")
            subprocess.run(command, cwd=stage, check=True)
    else:
        subprocess.run(command, cwd=source.parent, check=True)


if __name__ == "__main__":
    main()
