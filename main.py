"""Entrypoint for the predicted-predictions-week-01 make.fun entry.

The grader runs this in a network-isolated sandbox. It copies the
bind-by-receipt file PREDICTED.json from the repository root to
/output/PREDICTED.json (MAKEFUN_OUTPUT_DIR stands in outside the grader).
The live trading bot itself is bot.py; it never runs in the sandbox.
"""

import os
import shutil
from pathlib import Path


def main() -> None:
    here = Path(__file__).resolve().parent
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(here / "PREDICTED.json", out_dir / "PREDICTED.json")


if __name__ == "__main__":
    main()
