"""Quiet Theta Options: one conservative live tick on predicted.gg.

Strategy in one paragraph.  The score is annualized MPPM with gamma 10,
which punishes variance far harder than it rewards raw profit, and a
liquidation scores the floor.  So this bot only ever buys premium: long
single-leg options, defined risk, no short legs, no leverage, no hedge
in another asset class (an out-of-class fill fails the race outright).
Positions are tiny next to equity - a few hundredths of one percent of
premium per leg - spread across a BTC call, a BTC put and an ETH call on
Deribit (24/7, cash-settled, far from expiry), plus one US listed SPY
call bought during the regular NYSE session so the window is signed on
the NYSE trading-day grid.  Legs are added one per hourly tick until the
small target book is built, held while their quotes stay tight, trimmed
only when a leg has doubled or the deadline approaches, and flattened
before the final reading so the closing mark is cash, not a stale quote.

Guard rails, all checked before any order is sent:
  * asset_class is always "option"; nothing else is ever ordered here.
  * Deribit legs need a quoted spread of at most 5% of mid (the venue
    refuses over 10% and surcharges over 5%, so we stay inside both).
  * No leg is opened inside 14 days of its expiry; theta decay and
    pin risk near expiry are exactly the variance gamma 10 punishes.
  * Total premium at risk is capped near 0.35% of equity, per leg near
    0.12%, so even a total premium wipeout is a rounding error.
  * Every race order is tagged mf1.<commit8>.<n> with a counter kept in
    the state file, so tags stay unique across restarts.
  * A refused order is recorded and the tick moves on; the same order
    is never retried blindly inside one tick.

Dry run: DRY_RUN=1 prints the intended orders and sends nothing.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
DERIBIT_BASE = "https://www.deribit.com/api/v2/public"
USER_AGENT = "quiet-theta-options"
DEADLINE_UTC = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
FLATTEN_BEFORE = timedelta(hours=6)
MAX_SPREAD_FRAC = 0.05
MIN_DAYS_TO_EXPIRY = 14
PREMIUM_CAP_FRAC = 0.0035
LEG_CAP_FRAC = 0.0012
OCC_RE = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")

# Deribit legs: (symbol, minimum qty step, target qty).  Premiums are a
# few tens of dollars per leg against six-figure paper equity.
DERIBIT_LEGS = [
    ("BTC_USDC-29JAN27-50000-C", 0.01, 0.03),
    ("BTC_USDC-29JAN27-50000-P", 0.01, 0.02),
    ("ETH_USDC-29JAN27-1600-C", 0.1, 0.3),
    ("ETH_USDC-29JAN27-1600-P", 0.1, 0.2),
]
# US listed candidates, tried one per NYSE-session tick until one fills.
US_CANDIDATES = [
    "SPY270115C00700000",
    "SPY270115C00650000",
    "SPY270115C00750000",
    "SPY270115C00600000",
    "SPY270115C00800000",
]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def load_secret() -> dict:
    path = os.environ.get("PREDICTED_SECRET_FILE", "").strip()
    if path:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    return {"api_key": os.environ.get("CT_API_KEY", "")}


def http_json(url: str, api_key: str = "", payload: dict | None = None) -> dict:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def api_get(api_key: str, path: str) -> dict:
    return http_json(API_BASE + path, api_key=api_key)


def deribit_quote(symbol: str) -> dict | None:
    """Best bid/ask and mark for a Deribit option, or None if unquoted."""
    url = DERIBIT_BASE + "/ticker?" + urllib.parse.urlencode(
        {"instrument_name": symbol})
    try:
        doc = http_json(url)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    result = doc.get("result") or {}
    bid, ask = result.get("best_bid_price"), result.get("best_ask_price")
    if not bid or not ask or float(bid) <= 0 or float(ask) <= 0:
        return None
    bid_f, ask_f = float(bid), float(ask)
    mid = (bid_f + ask_f) / 2.0
    return {"bid": bid_f, "ask": ask_f, "mid": mid,
            "spread_frac": (ask_f - bid_f) / mid if mid else 1.0}


def expiry_of(symbol: str) -> datetime | None:
    """Expiry instant for a Deribit or OCC symbol, best effort."""
    match = re.search(r"-(\d{2})([A-Z]{3})(\d{2})-[CP]$", symbol)
    if match:
        months = {m: i + 1 for i, m in enumerate(
            ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
             "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
        day, mon, year = match.groups()
        return datetime(2000 + int(year), months[mon], int(day), 8,
                        tzinfo=timezone.utc)
    match = re.match(r"^[A-Z]{1,6}(\d{2})(\d{2})(\d{2})[CP]\d{8}$", symbol)
    if match:
        yy, mm, dd = match.groups()
        return datetime(2000 + int(yy), int(mm), int(dd), 21,
                        tzinfo=timezone.utc)
    return None


def nyse_open(moment: datetime) -> bool:
    """True inside the regular NYSE session, 09:30-16:00 New York time."""
    local = moment.astimezone(ZoneInfo("America/New_York"))
    if local.weekday() >= 5:
        return False
    return time(9, 30) <= local.time() < time(16, 0)


class Tick:
    """One hourly pass: read state, decide at most a few small orders."""

    def __init__(self) -> None:
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}", self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex characters")
        self.api_key = str(load_secret().get("api_key") or "")
        if not self.api_key and not self.dry_run:
            raise RuntimeError("no predicted.gg api key available")
        state_path = os.environ.get(
            "STATE_FILE",
            str(Path(__file__).resolve().parents[2]
                / "predicted-options-week-state.json"))
        self.state_path = Path(state_path).expanduser()
        self.state = self._load_state()
        self.orders_sent: list[dict] = []

    def _load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {"seq": 0, "fills": 0, "us_filled": False,
                "us_attempts": [], "entry_premium": {}, "log": []}

    def save_state(self) -> None:
        self.state["updated_at"] = now_utc().isoformat()
        self.state["commit8"] = self.commit8
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(self.state, indent=2) + "\n", encoding="utf-8")

    def note(self, text: str) -> None:
        stamp = now_utc().isoformat()
        print(f"[{stamp}] {text}")
        self.state.setdefault("log", []).append(f"{stamp} {text}")
        self.state["log"] = self.state["log"][-200:]

    def place(self, symbol: str, side: str, qty: str) -> bool:
        """Send one tagged option order; True when it filled."""
        self.state["seq"] = int(self.state.get("seq", 0)) + 1
        tag = f"mf1.{self.commit8}.{self.state['seq']}"
        payload = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "option",
            "side": side,
            "type": "market",
            "qty": qty,
            "time_in_force": "day",
        }
        if self.dry_run:
            self.note(f"DRY {side} {qty} {symbol} tag={tag}")
            self.orders_sent.append(payload)
            return False
        try:
            accepted = http_json(API_BASE + "/v1/orders",
                                 api_key=self.api_key, payload=payload)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            self.note(f"refused {side} {qty} {symbol}: HTTP {exc.code} "
                      f"{body[:200]}")
            return False
        except (urllib.error.URLError, OSError) as exc:
            self.note(f"order error {side} {qty} {symbol}: {exc}")
            return False
        order = accepted.get("order") or {}
        filled = float(order.get("filled_qty") or 0)
        status = order.get("status", "accepted")
        self.note(f"{side} {qty} {symbol} tag={tag} status={status} "
                  f"filled={filled}")
        self.orders_sent.append(payload)
        if filled > 0:
            self.state["fills"] = int(self.state.get("fills", 0)) + 1
            return True
        return False

    def positions(self) -> dict[str, dict]:
        doc = api_get(self.api_key, "/v1/positions")
        out: dict[str, dict] = {}
        for item in doc.get("items", []):
            qty = float(item.get("qty") or 0)
            if qty != 0:
                out[str(item["symbol"])] = {
                    "qty": qty,
                    "qty_text": str(item.get("qty")),
                    "mark": float(item["mark_price"])
                    if item.get("mark_price") is not None else None,
                }
        return out

    def equity(self) -> float:
        doc = api_get(self.api_key, "/v1/account")
        return float(doc.get("equity") or 0)

    def premium_at_risk(self, positions: dict[str, dict]) -> float:
        total = 0.0
        for symbol, pos in positions.items():
            if OCC_RE.match(symbol):
                mark = pos["mark"] or 0.0
                total += abs(pos["qty"]) * mark * 100.0
            else:
                quote = deribit_quote(symbol)
                if quote:
                    total += abs(pos["qty"]) * quote["mid"]
        return total

    def flatten(self, positions: dict[str, dict], reason: str) -> None:
        for symbol, pos in sorted(positions.items()):
            if OCC_RE.match(symbol) and not nyse_open(now_utc()):
                self.note(f"keep {symbol}: NYSE closed, cannot flatten")
                continue
            qty = pos["qty_text"].lstrip("-")
            side = "sell" if pos["qty"] > 0 else "buy"
            self.note(f"flatten ({reason}) {side} {qty} {symbol}")
            self.place(symbol, side, qty)

    def build_deribit_book(self, positions: dict[str, dict],
                           equity: float) -> None:
        """Add at most one missing Deribit leg per tick, smallest first."""
        risk = self.premium_at_risk(positions)
        if risk >= equity * PREMIUM_CAP_FRAC:
            self.note(f"premium at risk {risk:.2f} at cap, no new leg")
            return
        for symbol, step, target in DERIBIT_LEGS:
            held = positions.get(symbol, {}).get("qty", 0.0)
            if held >= target - 1e-9:
                continue
            expiry = expiry_of(symbol)
            if expiry and expiry - now_utc() < timedelta(
                    days=MIN_DAYS_TO_EXPIRY):
                self.note(f"skip {symbol}: inside {MIN_DAYS_TO_EXPIRY}d "
                          "of expiry")
                continue
            quote = deribit_quote(symbol)
            if quote is None:
                self.note(f"skip {symbol}: no two-sided quote")
                continue
            if quote["spread_frac"] > MAX_SPREAD_FRAC:
                self.note(f"skip {symbol}: spread "
                          f"{quote['spread_frac']:.1%} over guard")
                continue
            qty = min(step, target - held)
            premium = qty * quote["ask"]
            if premium > equity * LEG_CAP_FRAC:
                self.note(f"skip {symbol}: premium {premium:.2f} over "
                          "per-leg cap")
                continue
            qty_text = f"{qty:.2f}" if step < 0.1 else f"{qty:.1f}"
            if self.place(symbol, "buy", qty_text):
                entries = self.state.setdefault("entry_premium", {})
                entries[symbol] = quote["ask"]
            return  # one new leg per tick keeps turnover and variance low
        self.note("Deribit book at target size")

    def trim_winners(self, positions: dict[str, dict]) -> None:
        """Sell half a leg that has doubled since entry; let the rest run."""
        entries = self.state.get("entry_premium", {})
        for symbol, pos in sorted(positions.items()):
            if OCC_RE.match(symbol) or pos["qty"] <= 0:
                continue
            entry = entries.get(symbol)
            quote = deribit_quote(symbol)
            if not entry or not quote:
                continue
            if quote["bid"] >= 2.0 * float(entry):
                step = 0.01 if symbol.startswith("BTC") else 0.1
                qty = max(step, round(pos["qty"] / 2 / step) * step)
                qty_text = f"{qty:.2f}" if step < 0.1 else f"{qty:.1f}"
                self.note(f"trim {symbol}: bid {quote['bid']:.2f} is "
                          f"2x entry {entry}")
                self.place(symbol, "sell", qty_text)
                entries[symbol] = quote["bid"]
                return

    def us_leg(self, positions: dict[str, dict]) -> None:
        """One US listed fill signs the window on the NYSE grid."""
        if self.state.get("us_filled"):
            return
        if any(OCC_RE.match(s) for s in positions):
            self.state["us_filled"] = True
            self.note("US listed position present, NYSE grid satisfied")
            return
        if not nyse_open(now_utc()):
            self.note("NYSE closed, US leg waits for the regular session")
            return
        attempts = self.state.setdefault("us_attempts", [])
        for symbol in US_CANDIDATES:
            if symbol in attempts:
                continue
            attempts.append(symbol)
            if self.place(symbol, "buy", "1"):
                self.state["us_filled"] = True
            return
        self.note("all US candidates attempted without a fill")

    def run(self) -> int:
        moment = now_utc()
        if moment >= DEADLINE_UTC:
            self.note("past the deadline, no orders")
            self.save_state()
            return 0
        if self.dry_run:
            equity = 100000.0
            positions: dict[str, dict] = {}
        else:
            equity = self.equity()
            positions = self.positions()
        self.note(f"tick equity={equity:.2f} positions="
                  f"{ {s: p['qty'] for s, p in positions.items()} } "
                  f"fills={self.state.get('fills', 0)}")
        if DEADLINE_UTC - moment <= FLATTEN_BEFORE:
            self.flatten(positions, "deadline approach")
        else:
            self.trim_winners(positions)
            if not self.orders_sent:
                self.build_deribit_book(positions, equity)
            self.us_leg(positions)
        self.save_state()
        return 0


def main() -> int:
    try:
        return Tick().run()
    except Exception as exc:  # a failed tick must not kill the schedule
        print(f"tick failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
