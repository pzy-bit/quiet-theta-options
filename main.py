"""Sandbox entrypoint for Quiet Theta Options.

The make.fun sandbox runs offline with no environment secrets.  Its only
job is to hand the signed predicted.gg bind file to the scorer, so this
module copies PREDICTED.json from the repository root to the output
directory and does nothing else: no network, no credentials, no trading.

Live trading happens outside the sandbox, on the entrant's own machine,
through python/bot.py, one small hourly tick at a time.  Keeping the
sandbox surface this small is a
deliberate safety property of the entry: the file that grading executes
cannot place an order, read a key, or reach a price feed even by accident.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys


def source_path() -> Path:
    """Where the committed bind file lives inside the sandbox."""
    return Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot")) / "PREDICTED.json"


def output_path() -> Path:
    """Where the scorer expects the bind file to be delivered."""
    return Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")) / "PREDICTED.json"


def check_bind_shape(doc: object) -> str | None:
    """Return a short problem string, or None when the bind file looks sane.

    This is a shape check only.  Signature verification belongs to the
    scorer, which holds the predicted.gg receipt keys; duplicating that
    logic here would add risk without adding assurance.
    """
    if not isinstance(doc, dict):
        return "PREDICTED.json is not a JSON object"
    handle = doc.get("handle")
    if not isinstance(handle, str) or not handle.strip():
        return "PREDICTED.json has no agent handle"
    order = doc.get("order")
    if not isinstance(order, dict):
        return "PREDICTED.json has no order object"
    nonce = order.get("client_order_id")
    if not isinstance(nonce, str) or not nonce.startswith("mf1:"):
        return "bind order carries no mf1: nonce"
    receipt = doc.get("receipt")
    if not isinstance(receipt, dict) or not receipt.get("signature"):
        return "PREDICTED.json has no signed receipt"
    return None


def main() -> int:
    src = source_path()
    dst = output_path()
    try:
        raw = src.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"cannot read {src}: {exc}", file=sys.stderr)
        return 1
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"PREDICTED.json is not valid JSON: {exc}", file=sys.stderr)
        return 1
    problem = check_bind_shape(doc)
    if problem is not None:
        print(problem, file=sys.stderr)
        return 1
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"cannot write {dst}: {exc}", file=sys.stderr)
        return 1
    print(f"bind file for @{doc['handle']} copied to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
