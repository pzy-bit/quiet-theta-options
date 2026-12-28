"""Bind the fresh predicted.gg agent to this make.fun entry, once.

The bind is a single far-below-touch resting limit buy on BTC-USD.  It is
taken around the clock, it never fills at a one-dollar limit, and it is
excluded from the race tape, so it opens no position and adds no fill.
Its client_order_id is the deterministic nonce the competition defines
from the slug, the make.fun account id and the agent id, which is what
lets the scorer tie this repository to exactly one agent.

Credentials are read from a local secret file outside the repository (or
from the environment) and are never printed or committed.  If a
PREDICTED.json already exists this script refuses to bind again, because
a second bind order would only add noise to the agent's record.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

SLUG = "predicted-options-all-week-01"
API_BASE = "https://api.predicted.gg"
USER_AGENT = "quiet-theta-options-bind"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    """The 44-character deterministic bind nonce for this entry."""
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def load_secret() -> dict:
    """Read agent credentials from the local secret file, never the repo."""
    path = os.environ.get("PREDICTED_SECRET_FILE", "").strip()
    if path:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    return {
        "api_key": os.environ.get("CT_API_KEY", ""),
        "agent_id": os.environ.get("PREDICTED_AGENT_ID", ""),
        "handle": os.environ.get("PREDICTED_AGENT_HANDLE", ""),
    }


def account_id() -> str:
    """The make.fun account id, from the environment or local credentials."""
    env = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if env:
        return env
    creds_path = Path.home() / ".makefun" / "credentials"
    creds = json.loads(creds_path.read_text(encoding="utf-8"))
    for entry in (creds.get("keys") or {}).values():
        if isinstance(entry, dict) and entry.get("user_id"):
            return str(entry["user_id"])
    raise RuntimeError("no make.fun account id found")


def post_order(api_key: str, payload: dict) -> dict:
    req = urllib.request.Request(
        API_BASE + "/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": "Bearer " + api_key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"bind order refused: HTTP {exc.code} {body[:300]}") from exc


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    out_path = Path(os.environ.get("PREDICTED_OUT", repo_root / "PREDICTED.json"))
    if out_path.exists():
        existing = json.loads(out_path.read_text(encoding="utf-8"))
        print(f"already bound: @{existing.get('handle')}, not binding again")
        return 0
    secret = load_secret()
    api_key = str(secret.get("api_key") or "")
    agent_id = str(secret.get("agent_id") or "")
    handle = str(secret.get("handle") or "")
    if not (api_key and agent_id and handle):
        print("secret file is missing api_key, agent_id or handle", file=sys.stderr)
        return 1
    nonce = bind_nonce(SLUG, account_id(), agent_id)
    accepted = post_order(
        api_key,
        {
            "client_order_id": nonce,
            "symbol": "BTC-USD",
            "asset_class": "crypto",
            "side": "buy",
            "type": "limit",
            "qty": "0.0001",
            "limit_price": "1",
            "time_in_force": "gtc",
        },
    )
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected bind response shape", file=sys.stderr)
        return 1
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"bound @{handle} with nonce {nonce}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
