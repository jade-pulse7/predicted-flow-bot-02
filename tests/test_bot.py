#!/usr/bin/env python3
"""Offline tests for python/bot.py pure helpers. Stdlib only, no network."""
from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_bot():
    spec = importlib.util.spec_from_file_location(
        "predicted_bot", ROOT / "python" / "bot.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bot = load_bot()
TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


@test
def test_sizing_target():
    assert bot.target_notional(Decimal("100000"), Decimal("0.20")) == Decimal("20000")
    assert bot.target_notional(Decimal("250.50"), Decimal("0.20")) == Decimal("50.100")
    assert bot.target_notional(0) == Decimal("0")
    # default fraction: 3-symbol basket is 60% of equity
    assert bot.target_notional(Decimal("100000")) == Decimal("20000.00")
    assert bot.target_notional(Decimal("100000")) * 3 == Decimal("60000.00")


@test
def test_volume_cap_clamp():
    assert bot.volume_cap_retry_qty(Decimal("1")) == Decimal("0.95")
    assert bot.volume_cap_retry_qty(Decimal("0.202174592")) == Decimal("0.1920658624")
    # clamp only when qty exceeds the 0.95 * max_qty retry size
    assert bot.volume_cap_clamp(Decimal("2.5"), Decimal("1")) == Decimal("0.95")
    assert bot.volume_cap_clamp(Decimal("0.4"), Decimal("1")) == Decimal("0.4")
    assert bot.volume_cap_clamp(Decimal("0.95"), Decimal("1")) == Decimal("0.95")


@test
def test_qty_increment_floor():
    inc = Decimal("0.00000001")
    assert bot.floor_to_increment(Decimal("0.202174592"), inc) == Decimal("0.20217459")
    assert bot.floor_to_increment(Decimal("0.202174599"), inc) == Decimal("0.20217459")
    assert bot.floor_to_increment(Decimal("0.000000004"), inc) == Decimal("0")
    assert bot.floor_to_increment(Decimal("0.000000019"), inc) == Decimal("0.00000001")
    assert bot.floor_to_increment(Decimal("0.999999999"), inc) == Decimal("0.99999999")
    # never rounds up
    assert bot.floor_to_increment(Decimal("1.999999999"), inc) == Decimal("1.99999999")
    assert bot.floor_to_increment(Decimal("1.999999999"), inc) < Decimal("2")
    # default increment is 1e-8
    assert bot.floor_to_increment(Decimal("0.202174592")) == Decimal("0.20217459")
    # non power-of-ten increment still floors down
    assert bot.floor_to_increment(Decimal("0.202174592"), Decimal("0.005")) == Decimal("0.200")


@test
def test_rebalance_band():
    target = Decimal("20000")
    assert bot.should_rebalance(target, Decimal("9000")) is True
    assert bot.should_rebalance(target, Decimal("12000")) is False
    # exactly 50% away is within band => skip (no fee churn)
    assert bot.should_rebalance(target, Decimal("10000")) is False
    assert bot.should_rebalance(target, Decimal("30000")) is False
    assert bot.should_rebalance(target, Decimal("31000")) is True


@test
def test_tp_below_threshold_keeps_trading():
    state = {}
    assert bot.tp_decision(state, Decimal("100000"), Decimal("100000")) == "trade"
    assert not state.get("tp_pending")
    assert bot.tp_decision(state, Decimal("100149.99"), Decimal("100000")) == "trade"
    assert not state.get("tp_pending")
    assert not state.get("tp_done")


@test
def test_tp_at_threshold_flattens_and_latches():
    state = {}
    assert bot.tp_decision(state, Decimal("100150"), Decimal("100000")) == "flatten"
    assert state["tp_pending"] is True
    # persisted latch: next run above trigger stays flatten
    persisted = dict(state)
    assert bot.tp_decision(persisted, Decimal("100150"), Decimal("100000")) == "flatten"
    # split-exit case: after a partial flatten, equity below trigger must still
    # flatten and never buy back
    split = {"tp_pending": True, "tp_done": False}
    assert bot.tp_decision(split, Decimal("99850"), Decimal("100000")) == "flatten"
    assert bot.tp_decision(split, Decimal("99000"), Decimal("100000")) == "flatten"
    # once all positions are flat, latch tp_done and place no orders at all
    assert bot.tp_finish_if_flat(split, {}) is True
    assert split["tp_done"] is True and split["tp_pending"] is False
    assert bot.tp_decision(split, Decimal("100500"), Decimal("100000")) == "latched"
    # with a remaining position, tp_pending stays pending
    still_open = {"tp_pending": True}
    assert bot.tp_finish_if_flat(still_open, {"BTC-USD": Decimal("0.01")}) is False
    assert still_open.get("tp_done") is not True


@test
def test_tp_latched_places_no_orders():
    state = {"tp_done": True, "tp_pending": False}
    assert bot.tp_decision(state, Decimal("120000"), Decimal("100000")) == "latched"
    assert state.get("tp_pending") is False
    # tp_done wins even when equity is far above the trigger
    state2 = {"tp_done": True}
    assert bot.tp_decision(state2, Decimal("200000"), Decimal("100000")) == "latched"
    assert not state2.get("tp_pending")
    # decision helper only ever returns the three allowed strings
    for eq in (Decimal("99000"), Decimal("100100"), Decimal("100150"), Decimal("110000")):
        decision = bot.tp_decision({}, eq, Decimal("100000"))
        assert decision in ("latched", "flatten", "trade")


def main() -> int:
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
        except Exception as exc:
            print(f"FAIL {fn.__name__}: {type(exc).__name__}: {exc}")
            failed += 1
        else:
            print(f"PASS {fn.__name__}")
            passed += 1
    print(f"{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
