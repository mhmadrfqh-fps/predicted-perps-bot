"""Perps Quality Momentum: live paper bot for predicted-perps-week-01.

Objective: annualized MPPM at gamma=10 over the seven-day race window.
Gamma 10 punishes variance and left tails far more than it rewards raw
return, so this bot trades small, diversified, and rarely:

- Universe: BTC, ETH, SOL perpetuals on predicted.gg (paper only).
- Signal per symbol from Hyperliquid hourly candles (public, no key):
  a blend of 24h and 72h log momentum plus an EMA(12)/EMA(48) trend gap,
  scaled by realized hourly volatility. Long and short are symmetric.
- Sizing: target notional per symbol is capped at 6% of equity, gross
  exposure at 15%. A weak-but-nonzero signal still takes a 2.5% starter
  position so the book is never idle-flat for the whole window.
- Hysteresis: rebalance only when the target moves at least 1.2% of
  equity, so noise does not churn fills or funding.
- Fill floor: the race needs >= 10 fills. Until 14 fills are recorded,
  one small (0.8% of equity) step toward target per symbol per UTC day
  is allowed even inside the hysteresis band.
- Drawdown guard: if equity falls 3% below its recorded peak, flatten
  everything and cool down for 12 hours. One liquidation scores -100,
  so leverage stays far below the venue cap at all times.
- End of window: flatten in the last 45 minutes before the deadline so
  the final split is cash, not an open mark.

Every race order carries client_order_id "mf1.<commit8>.<n>" with a
monotonically increasing n persisted in the state file. Credentials and
state live outside the repository; nothing secret is committed.

Environment:
  CT_API_KEY            predicted.gg agent API key (or PREDICTED_CRED_FILE)
  PREDICTED_CRED_FILE   JSON file with {"api_key": ...} (local only)
  RACE_COMMIT8          first 8 hex chars of the submitted commit
                        (or COMMIT8_FILE pointing at a file holding it)
  BOT_STATE             state JSON path (default ~/.perps-quality-momentum.json)
  DRY_RUN=1             print intended orders, send nothing
"""

import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HYPERLIQUID = "https://api.hyperliquid.xyz/info"
SYMBOLS = ["BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID", "SOL-PERP.HYPERLIQUID"]
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
FLATTEN_FROM = datetime(2027, 1, 2, 23, 0, tzinfo=timezone.utc)

MAX_SYMBOL_FRAC = 0.06      # per-symbol target cap, fraction of equity
MAX_GROSS_FRAC = 0.15       # gross exposure cap across the book
STARTER_FRAC = 0.025        # minimum position when the signal is nonzero
REBALANCE_BAND = 0.012      # ignore target moves smaller than this
FILL_STEP_FRAC = 0.008      # daily step toward target while fills < target
FILL_TARGET = 14            # comfortably above the 10-fill hard gate
DRAWDOWN_LIMIT = 0.03       # flatten + cool down past this peak drawdown
COOLDOWN_SEC = 12 * 3600
MAX_ORDER_FRAC = 0.10       # hard per-order cap (venue allows 25%)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, payload=None, key: str | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": "perps-quality-momentum"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = Request(url, data=data, headers=headers,
                  method="POST" if payload is not None else "GET")
    with urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    cred_file = os.environ.get("PREDICTED_CRED_FILE", "").strip()
    if cred_file:
        return json.loads(Path(cred_file).expanduser().read_text())["api_key"]
    raise SystemExit("set CT_API_KEY or PREDICTED_CRED_FILE")


def load_commit8() -> str:
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not commit8 and os.environ.get("COMMIT8_FILE"):
        commit8 = Path(os.environ["COMMIT8_FILE"]).expanduser().read_text().strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        raise SystemExit("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
    return commit8


def load_state(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            pass
    return {"seq": 0, "fills": 0, "peak_equity": 0.0, "cooldown_until": 0,
            "last_fill_step_day": ""}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(path)


def hourly_closes(coin: str, hours: int = 120) -> list[float]:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - hours * 3600 * 1000
    candles = http_json(HYPERLIQUID, {
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": "1h",
                "startTime": start_ms, "endTime": end_ms},
    })
    closes = [float(c["c"]) for c in candles if float(c.get("c", 0)) > 0]
    return closes


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1 - alpha) * out
    return out


def signal_strength(closes: list[float]) -> float:
    """Volatility-scaled momentum in roughly [-1, 1]; sign is direction."""
    if len(closes) < 73:
        return 0.0
    price = closes[-1]
    mom_24 = math.log(price / closes[-25])
    mom_72 = math.log(price / closes[-73])
    trend_gap = (ema(closes, 12) - ema(closes, 48)) / price
    returns = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / len(returns)
    hourly_vol = math.sqrt(var) or 0.005
    daily_vol = hourly_vol * math.sqrt(24)
    raw = 0.45 * mom_24 + 0.35 * mom_72 + 0.20 * trend_gap * 4
    scaled = raw / max(daily_vol, 0.01)
    return math.tanh(scaled)


def target_frac(strength: float) -> float:
    """Map signal strength to a signed target fraction of equity."""
    if abs(strength) < 0.08:
        # Noise-level signal: stay effectively flat on this symbol rather
        # than forcing a starter position against a coin flip.
        return math.copysign(MAX_SYMBOL_FRAC * abs(strength), strength)
    frac = max(MAX_SYMBOL_FRAC * abs(strength), STARTER_FRAC)
    return math.copysign(min(frac, MAX_SYMBOL_FRAC), strength)


# Venue quantity increments per symbol; orders off-step are refused.
QTY_STEP = {
    "BTC-PERP.HYPERLIQUID": 0.00001,
    "ETH-PERP.HYPERLIQUID": 0.0001,
    "SOL-PERP.HYPERLIQUID": 0.01,
}


def fmt_qty(symbol: str, qty: float) -> str:
    step = QTY_STEP.get(symbol, 0.0001)
    floored = math.floor(abs(qty) / step + 1e-9) * step
    decimals = max(0, -int(math.floor(math.log10(step))))
    text = f"{floored:.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


def main() -> int:
    dry_run = os.environ.get("DRY_RUN") == "1"
    key = load_key()
    commit8 = load_commit8()
    state_path = Path(os.environ.get(
        "BOT_STATE", "~/.perps-quality-momentum.json")).expanduser()
    state = load_state(state_path)
    now = datetime.now(timezone.utc)

    if now >= DEADLINE:
        log("race window closed; no orders")
        return 0

    account = http_json(API + "/v1/account", key=key)
    equity = float(account.get("equity") or 0.0)
    if equity <= 0:
        log(f"equity unavailable: {account}")
        return 1
    state["peak_equity"] = max(state.get("peak_equity", 0.0), equity)
    drawdown = 1.0 - equity / state["peak_equity"] if state["peak_equity"] else 0.0

    positions = {}
    pos_doc = http_json(API + "/v1/positions", key=key)
    for item in pos_doc.get("items", []):
        positions[str(item["symbol"])] = (float(item.get("qty") or 0.0),
                                          str(item.get("qty") or "0"))

    flatten = now >= FLATTEN_FROM
    if drawdown >= DRAWDOWN_LIMIT and not flatten:
        if time.time() >= state.get("cooldown_until", 0):
            state["cooldown_until"] = time.time() + COOLDOWN_SEC
            log(f"drawdown {drawdown:.2%} >= {DRAWDOWN_LIMIT:.0%}: flatten + 12h cooldown")
        flatten = True
    cooling = time.time() < state.get("cooldown_until", 0)
    if cooling and not flatten:
        log("in drawdown cooldown; holding flat")
        save_state(state_path, state)
        return 0

    # Signals and prices first, so a price-feed failure sends no orders.
    targets: dict[str, float] = {}
    prices: dict[str, float] = {}
    for symbol in SYMBOLS:
        coin = symbol.split("-PERP.")[0]
        try:
            closes = hourly_closes(coin)
        except Exception as exc:  # public feed hiccup: skip this cycle
            log(f"{symbol} price feed failed ({exc}); cycle skipped")
            save_state(state_path, state)
            return 0
        if len(closes) < 73:
            log(f"{symbol} only {len(closes)} candles; cycle skipped")
            save_state(state_path, state)
            return 0
        prices[symbol] = closes[-1]
        strength = 0.0 if flatten else signal_strength(closes)
        targets[symbol] = target_frac(strength) * equity
        log(f"{symbol} price={prices[symbol]:.4f} strength={strength:+.3f} "
            f"target=${targets[symbol]:+.2f}")

    gross = sum(abs(v) for v in targets.values())
    if gross > MAX_GROSS_FRAC * equity:
        scale = MAX_GROSS_FRAC * equity / gross
        targets = {s: v * scale for s, v in targets.items()}
        log(f"gross cap applied, scale={scale:.3f}")

    today = now.date().isoformat()
    fill_step_due = (state.get("fills", 0) < FILL_TARGET
                     and state.get("last_fill_step_day") != today
                     and not flatten)
    orders_sent = 0
    for symbol in SYMBOLS:
        qty, qty_text = positions.get(symbol, (0.0, "0"))
        current = qty * prices[symbol]
        delta = targets[symbol] - current
        if abs(delta) < REBALANCE_BAND * equity:
            if not (fill_step_due and abs(delta) > 0.001 * equity
                    and abs(targets[symbol]) >= 0.01 * equity):
                continue
            step = math.copysign(min(abs(delta), FILL_STEP_FRAC * equity), delta)
            delta = step
            log(f"{symbol} fill-floor step ${delta:+.2f} "
                f"(fills={state.get('fills', 0)}/{FILL_TARGET})")
        delta = math.copysign(min(abs(delta), MAX_ORDER_FRAC * equity), delta)
        side = "buy" if delta > 0 else "sell"
        closing = targets[symbol] == 0.0 and qty != 0.0 and (
            (qty > 0 and side == "sell") or (qty < 0 and side == "buy"))
        order_qty = abs(qty) if closing else abs(delta) / prices[symbol]
        if order_qty <= 0:
            continue
        state["seq"] = max(state.get("seq", 0) + 1, int(time.time()))
        client_order_id = f"mf1.{commit8}.{state['seq']}"
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": qty_text.lstrip("-") if closing else fmt_qty(symbol, order_qty),
            "time_in_force": "gtc",
        }
        if float(payload["qty"]) <= 0:
            continue
        if dry_run:
            log(f"DRY {side} {payload['qty']} {symbol} id={client_order_id} "
                f"(~${abs(delta):.2f})")
            continue
        try:
            accepted = http_json(API + "/v1/orders", payload, key=key)
        except HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            log(f"{symbol} order refused HTTP {exc.code}: {body}")
            continue
        except Exception as exc:
            log(f"{symbol} order failed: {exc}")
            continue
        order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        receipt = accepted.get("receipt", {}) if isinstance(accepted, dict) else {}
        status = str(order.get("status", "accepted"))
        log(f"{side} {payload['qty']} {symbol} id={client_order_id} "
            f"order={receipt.get('order_id') or order.get('id')} status={status}")
        orders_sent += 1
        if status.lower() in ("filled", "accepted", "open", "partially_filled"):
            state["fills"] = state.get("fills", 0) + 1

    if fill_step_due and orders_sent:
        state["last_fill_step_day"] = today
    log(f"equity=${equity:.2f} drawdown={drawdown:.2%} fills_recorded="
        f"{state.get('fills', 0)} orders_sent={orders_sent}")
    save_state(state_path, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
