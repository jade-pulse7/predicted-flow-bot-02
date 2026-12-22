#!/usr/bin/env python3
"""predicted.gg paper-trading bot: long-only crypto basket with a sticky,
fee-aware take-profit latch.

Python 3.13, stdlib only. One run = one pass over TRADE_SYMBOLS, then exit.
The venue is cash-only spot (no shorts), caps each order at 10% of the
symbol's last-minute traded volume, enforces a qty increment, and charges
0.1% per side.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import Path

DEFAULT_API_URL = "https://api.predicted.gg"
DEFAULT_SYMBOLS = "BTC-USD,ETH-USD,SOL-USD"
TARGET_FRACTION = Decimal("0.20")
REBALANCE_BAND = Decimal("0.50")
TP_THRESHOLD = Decimal("1.0015")  # +0.15% clears the ~0.1% exit fee
DEFAULT_QTY_INCREMENT = Decimal("0.00000001")
VOLUME_CAP_RETRY_FACTOR = Decimal("0.95")
MAX_RETRY_AFTER = 30.0
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"{ts} {msg}", flush=True)


def to_decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable without network)
# ---------------------------------------------------------------------------

def target_notional(equity, fraction=TARGET_FRACTION) -> Decimal:
    """Notional target for one symbol: equity * TARGET_FRACTION."""
    return to_decimal(equity) * to_decimal(fraction)


def volume_cap_retry_qty(max_qty) -> Decimal:
    """Retry size after a volume_cap refusal: 0.95 * max_qty (base units)."""
    return to_decimal(max_qty) * VOLUME_CAP_RETRY_FACTOR


def volume_cap_clamp(qty, max_qty) -> Decimal:
    """Clamp a qty so it never exceeds 0.95 * max_qty."""
    qty = to_decimal(qty)
    allowed = volume_cap_retry_qty(max_qty)
    if qty <= 0:
        return Decimal("0")
    return qty if qty <= allowed else allowed


def floor_to_increment(qty, increment=DEFAULT_QTY_INCREMENT) -> Decimal:
    """Floor qty DOWN to a multiple of increment (ROUND_DOWN, never up)."""
    qty = to_decimal(qty)
    inc = to_decimal(increment)
    if inc <= 0:
        raise ValueError("increment must be positive")
    if qty <= 0:
        return Decimal("0")
    steps = (qty / inc).to_integral_value(rounding=ROUND_DOWN)
    if steps <= 0:
        return Decimal("0")
    return steps * inc


def should_rebalance(target, current) -> bool:
    """Skip small rebalances: only trade when |target-current| > 50% of target."""
    target = to_decimal(target)
    current = to_decimal(current)
    return abs(target - current) > target * REBALANCE_BAND


def tp_decision(state: dict, equity, start_equity, threshold=TP_THRESHOLD) -> str:
    """Return 'latched' | 'flatten' | 'trade'.

    Mutates state to latch tp_pending=True the moment the take-profit trigger
    is hit, so the latch is sticky even if the exit fee / split exit drops
    equity back below the trigger.
    """
    if state.get("tp_done"):
        return "latched"
    if state.get("tp_pending"):
        return "flatten"
    eq = to_decimal(equity)
    start = to_decimal(start_equity)
    if start > 0 and eq >= start * to_decimal(threshold):
        state["tp_pending"] = True
        return "flatten"
    return "trade"


def tp_finish_if_flat(state: dict, positions: dict) -> bool:
    """When tp_pending and all positions are zero, latch tp_done."""
    if state.get("tp_pending") and not any(to_decimal(q) > 0 for q in positions.values()):
        state["tp_pending"] = False
        state["tp_done"] = True
        return True
    return False


# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------

def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except FileNotFoundError:
        return {}
    except Exception as exc:  # corrupt/unreadable state: start clean but log
        log(f"state: ignoring unreadable state file ({exc})")
    return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# HTTP (stdlib urllib)
# ---------------------------------------------------------------------------

def http_json(method: str, url: str, headers: dict | None = None,
              payload: dict | None = None, timeout: float = 15.0):
    """Return (status, parsed_json_body, response_headers)."""
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = {"raw": raw}
            return resp.status, body, dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"raw": raw}
        return exc.code, body, (dict(exc.headers.items()) if exc.headers else {})


class PredictedClient:
    def __init__(self, base_url: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _headers(self) -> dict:
        h = {"Accept": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def get(self, path: str):
        try:
            return http_json("GET", self.base_url + path, headers=self._headers())
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return 0, {"error": str(exc)}, {}

    def post(self, path: str, payload: dict):
        try:
            return http_json("POST", self.base_url + path, headers=self._headers(), payload=payload)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return 0, {"error": str(exc)}, {}


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------

def extract_equity(body) -> Decimal | None:
    if isinstance(body, dict):
        for key in ("equity", "total_equity", "account_value"):
            if key in body and body[key] is not None:
                try:
                    return to_decimal(body[key])
                except (InvalidOperation, ValueError):
                    pass
        for key in ("account", "data"):
            if key in body:
                val = extract_equity(body[key])
                if val is not None:
                    return val
    return None


def extract_positions(body) -> dict[str, Decimal]:
    items = []
    if isinstance(body, list):
        items = body
    elif isinstance(body, dict):
        for key in ("positions", "data", "items"):
            val = body.get(key)
            if isinstance(val, list):
                items = val
                break
            if isinstance(val, dict):
                items = [
                    (dict(v, symbol=k) if isinstance(v, dict) else {"symbol": k, "qty": v})
                    for k, v in val.items()
                ]
                break
    out: dict[str, Decimal] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        sym = item.get("symbol") or item.get("product_id") or item.get("asset")
        qty = None
        for k in ("qty", "quantity", "size", "amount", "position"):
            if k in item and item[k] is not None:
                qty = item[k]
                break
        if sym and qty is not None:
            try:
                out[str(sym).upper()] = to_decimal(qty)
            except (InvalidOperation, ValueError):
                continue
    return out


def parse_refusal(body) -> tuple[str, dict]:
    if isinstance(body, dict):
        details = body.get("details")
        if isinstance(details, dict):
            return str(details.get("reason", "")), details
    return "", {}


# ---------------------------------------------------------------------------
# Market data (Coinbase 5-minute candles; context only for the MA signal)
# ---------------------------------------------------------------------------

def fetch_candles(symbol: str, limit: int = 60) -> list[dict]:
    url = (
        "https://api.exchange.coinbase.com/products/"
        + urllib.parse.quote(symbol)
        + f"/candles?granularity=300&limit={limit}"
    )
    try:
        status, body, _ = http_json("GET", url, headers={"User-Agent": USER_AGENT})
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        log(f"candles {symbol}: request failed ({exc})")
        return []
    if status != 200 or not isinstance(body, list):
        log(f"candles {symbol}: HTTP {status} unavailable")
        return []
    candles = []
    for row in body:
        if isinstance(row, list) and len(row) >= 6:
            try:
                candles.append({
                    "ts": int(row[0]),
                    "low": to_decimal(row[1]),
                    "high": to_decimal(row[2]),
                    "open": to_decimal(row[3]),
                    "close": to_decimal(row[4]),
                    "volume": to_decimal(row[5]),
                })
            except (InvalidOperation, ValueError, TypeError):
                continue
    candles.sort(key=lambda c: c["ts"])
    return candles


def moving_averages(candles: list[dict]):
    closes = [c["close"] for c in candles]
    if len(closes) < 48:
        return None, None
    ma12 = sum(closes[-12:], Decimal("0")) / Decimal(12)
    ma48 = sum(closes[-48:], Decimal("0")) / Decimal(48)
    return ma12, ma48


# ---------------------------------------------------------------------------
# Order execution
# ---------------------------------------------------------------------------

def next_client_order_id(state: dict, commit8: str) -> str:
    """Increment and return the next mf1.<commit8>.<seq> client order id."""
    seq = int(state.get("seq", 0)) + 1
    state["seq"] = seq
    return f"mf1.{commit8}.{seq}"


def place_order(client: PredictedClient, state: dict, state_path: Path, commit8: str,
                symbol: str, side: str, *, notional=None, qty=None, price=None) -> bool:
    """Submit one order. Persists seq before the call. Handles 429 once and
    422 volume_cap/qty_increment with a single retry. Returns True if accepted.
    """
    increment = to_decimal(state.get("qty_increment", str(DEFAULT_QTY_INCREMENT)))
    attempts = 0

    if qty is not None:
        qty = floor_to_increment(qty, increment)
        if qty <= 0:
            log(f"order {symbol} {side} skipped: qty floors to 0 at increment {increment}")
            return False

    while True:
        attempts += 1
        order_body = {
            "asset_class": "crypto",
            "symbol": symbol,
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
            "client_order_id": next_client_order_id(state, commit8),
        }
        if side == "buy":
            order_body["notional"] = str(notional)
        else:
            order_body["qty"] = str(qty)

        save_state(state_path, state)  # persist seq BEFORE calling the venue
        size_desc = f"notional={notional}" if side == "buy" else f"qty={qty}"
        log(f"order {order_body['client_order_id']} {side} {symbol} {size_desc}")

        status, resp_body, headers = client.post("/v1/orders", order_body)

        if status in (200, 201, 202):
            log(f"order {order_body['client_order_id']} accepted HTTP {status}")
            return True

        if status == 429:
            raw_retry = headers.get("Retry-After") or headers.get("retry-after") or "30"
            try:
                wait_s = float(raw_retry)
            except (TypeError, ValueError):
                wait_s = MAX_RETRY_AFTER
            wait_s = max(0.0, min(wait_s, MAX_RETRY_AFTER))
            log(f"order {symbol} HTTP 429 rate limited; waiting {wait_s:.1f}s, giving up on {symbol} this run")
            time.sleep(wait_s)
            return False

        if status == 422:
            reason, details = parse_refusal(resp_body)
            if "increment" in details:
                try:
                    new_inc = to_decimal(details["increment"])
                    if new_inc > 0:
                        state["qty_increment"] = str(new_inc)
                        increment = new_inc
                        save_state(state_path, state)
                except (InvalidOperation, ValueError):
                    pass

            if reason == "qty_increment" and attempts == 1:
                log(f"order {symbol} qty_increment refusal; flooring to increment {increment}")
                if qty is not None:
                    qty = floor_to_increment(qty, increment)
                    if qty <= 0:
                        log(f"order {symbol} {side} skipped: qty floors to 0 at increment {increment}")
                        return False
                else:
                    notional = floor_to_increment(notional, increment)
                    if notional <= 0:
                        return False
                continue

            if reason == "volume_cap" and attempts == 1:
                try:
                    max_qty = to_decimal(details.get("max_qty", "0"))
                except (InvalidOperation, ValueError):
                    max_qty = Decimal("0")
                log(f"order {symbol} volume_cap refusal (max_qty={max_qty}); retrying once at 0.95 * max_qty")
                if side == "buy":
                    if price is None or price <= 0:
                        log(f"order {symbol} buy retry skipped: no price for max_qty -> notional")
                        return False
                    retry_qty = floor_to_increment(volume_cap_retry_qty(max_qty), increment)
                    if retry_qty <= 0:
                        log(f"order {symbol} buy retry skipped: qty floors to 0")
                        return False
                    qty = retry_qty
                    notional = qty * price
                else:
                    retry_qty = floor_to_increment(
                        volume_cap_clamp(qty, max_qty), increment
                    )
                    if retry_qty <= 0:
                        log(f"order {symbol} sell retry skipped: qty floors to 0")
                        return False
                    qty = retry_qty
                continue

            log(f"order {symbol} refused HTTP 422 reason={reason or 'unknown'} "
                f"details={json.dumps(details, sort_keys=True)}")
            return False

        log(f"order {symbol} failed HTTP {status}: {json.dumps(resp_body, sort_keys=True)[:300]}")
        return False


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------

def parse_iso_utc(value: str) -> datetime | None:
    try:
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def deadline_guard(guard_after_iso: str | None) -> bool:
    """Return True when now UTC is past GUARD_AFTER_ISO (stop trading)."""
    if not guard_after_iso:
        return False
    deadline = parse_iso_utc(guard_after_iso)
    if deadline is None:
        log(f"guard: invalid GUARD_AFTER_ISO={guard_after_iso!r}; ignoring")
        return False
    now = datetime.now(timezone.utc)
    if now >= deadline:
        log(f"guard: now={now.isoformat(timespec='seconds')} past "
            f"GUARD_AFTER_ISO={deadline.isoformat(timespec='seconds')}; exiting without trading")
        return True
    return False


def main() -> int:
    if deadline_guard(os.environ.get("GUARD_AFTER_ISO")):
        return 0
    api_key = os.environ.get("CT_API_KEY", "")
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        log("config: RACE_COMMIT8 must be 8 hex characters; refusing to trade")
        return 2
    base_url = os.environ.get("PREDICTED_API_URL", DEFAULT_API_URL)
    symbols = [
        s.strip().upper()
        for s in os.environ.get("TRADE_SYMBOLS", DEFAULT_SYMBOLS).split(",")
        if s.strip()
    ]
    state_path = Path(os.environ.get("STATE_FILE", "state.json"))
    try:
        fraction = to_decimal(os.environ.get("TARGET_FRACTION", str(TARGET_FRACTION)))
    except (InvalidOperation, ValueError):
        log("config: invalid TARGET_FRACTION; refusing to trade")
        return 2

    state = load_state(state_path)
    client = PredictedClient(base_url, api_key)

    status, body, _ = client.get("/v1/account")
    if status != 200:
        log(f"account: HTTP {status} {json.dumps(body, sort_keys=True)[:300]}")
        return 1
    equity = extract_equity(body)
    if equity is None:
        log(f"account: could not read equity from {json.dumps(body, sort_keys=True)[:300]}")
        return 1
    log(f"account: equity={equity}")

    if state.get("start_equity") in (None, ""):
        state["start_equity"] = str(equity)
        save_state(state_path, state)
        log(f"tp: recorded start_equity={equity}")
    start_equity = to_decimal(state["start_equity"])

    decision = tp_decision(state, equity, start_equity)
    if state.get("tp_pending"):
        # Persist the latch BEFORE any sell so a split exit can never buy back.
        save_state(state_path, state)

    if decision == "latched":
        log("tp: latched (tp_done=true); placing no orders, staying in cash")
        return 0

    status, pos_body, _ = client.get("/v1/positions")
    if status != 200:
        log(f"positions: HTTP {status} {json.dumps(pos_body, sort_keys=True)[:300]}")
        return 1
    positions = extract_positions(pos_body)
    for sym in symbols:
        positions.setdefault(sym, Decimal("0"))
    log("positions: " + ", ".join(f"{s}={q}" for s, q in sorted(positions.items())))

    if decision == "flatten":
        log("tp: take-profit latched; flattening all open positions (no buys)")
        for sym in sorted(positions):
            qty = positions.get(sym, Decimal("0"))
            if qty <= 0:
                continue
            accepted = place_order(
                client, state, state_path, commit8, sym, "sell", qty=qty, price=None
            )
            if not accepted:
                log(f"tp: exit for {sym} not accepted this run; latch stays pending for next run")
        status, pos_body, _ = client.get("/v1/positions")
        if status == 200:
            positions = extract_positions(pos_body)
        if tp_finish_if_flat(state, positions):
            log("tp: all positions flat; tp_done=true tp_pending=false; staying in cash")
        else:
            log("tp: positions remain open; tp_pending stays true (exit-only until flat)")
        save_state(state_path, state)
        return 0

    # decision == "trade": always-long basket, no shorts ever.
    for sym in symbols:
        candles = fetch_candles(sym)
        price = None
        if candles:
            price = candles[-1]["close"]
            ma12, ma48 = moving_averages(candles)
            if ma12 is not None and ma48 is not None:
                trend = "up" if ma12 > ma48 else "down"
                log(f"signal {sym}: MA12={ma12:.2f} MA48={ma48:.2f} trend={trend} (context only)")
            else:
                log(f"signal {sym}: insufficient candles for MA12/MA48 (context only)")

        target = target_notional(equity, fraction)
        qty = positions.get(sym, Decimal("0"))
        if price is None or price <= 0:
            log(f"trade {sym}: no price available; skipping symbol")
            continue
        current = qty * price
        if not should_rebalance(target, current):
            log(f"trade {sym}: within band target={target:.2f} current={current:.2f} "
                f"qty={qty}; skip")
            continue

        if current < target:
            delta = (target - current).quantize(
                DEFAULT_QTY_INCREMENT, rounding=ROUND_DOWN
            )
            if delta <= 0:
                log(f"trade {sym}: buy delta floors to 0; skip")
                continue
            log(f"trade {sym}: buy target={target:.2f} current={current:.2f} delta={delta}")
            place_order(
                client, state, state_path, commit8, sym, "buy",
                notional=delta, price=price,
            )
        else:
            excess = current - target
            sell_qty = min(qty, excess / price)
            log(f"trade {sym}: sell target={target:.2f} current={current:.2f} "
                f"qty={qty} sell_qty={sell_qty}")
            place_order(
                client, state, state_path, commit8, sym, "sell",
                qty=sell_qty, price=price,
            )

    save_state(state_path, state)
    log("run complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
