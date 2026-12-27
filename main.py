"""Sandbox entrypoint: hand the bind receipt to the grader.

The make.fun sandbox is network-isolated and takes no secrets, so this
program does exactly one thing: copy PREDICTED.json from the repository
root (/bot in the sandbox) into /output, byte for byte. The live paper
trading bot is bot.py and runs on the entrant's own machine.
"""

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    source_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    receipt = source_dir / "PREDICTED.json"
    if not receipt.is_file():
        print(f"missing bind receipt: {receipt}", file=sys.stderr)
        return 1
    output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(receipt, output_dir / "PREDICTED.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
