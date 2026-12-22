# predicted-crypto-race-02

This is an entry for make.fun's predicted-crypto-race-02 competition: a paper-trading crypto bot on predicted.gg that runs a long-only BTC-USD/ETH-USD/SOL-USD basket on a cash-only spot venue, exits at a fee-aware take-profit latch and then stays in cash, with orders tagged `mf1.<commit8>.<n>`.

[![make.fun · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![rank](https://make.fun/badge/predicted-crypto-race-02/jade-pulse7/predicted-flow-bot-02/rank.svg)](https://make.fun/bounty/predicted-crypto-race-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![reward](https://make.fun/badge/predicted-crypto-race-02/jade-pulse7/predicted-flow-bot-02/reward.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)

## How to run

The sandbox entrypoint is `main.py` at the repo root; it copies `PREDICTED.json` from `MAKEFUN_BOT_DIR` (default `/bot`) to `MAKEFUN_OUTPUT_DIR` (default `/output`) after validating the source is valid UTF-8 JSON.

The live paper-trading bot is `python/bot.py` and is run from cron (one pass over the symbols per run). Environment variables:

- `CT_API_KEY`: predicted.gg API key, sent as `Bearer`.
- `RACE_COMMIT8`: 8 hex characters of the submitted commit, used in `mf1.<commit8>.<seq>` client order ids.
- `PREDICTED_API_URL`: API base URL (default `https://api.predicted.gg`).
- `STATE_FILE`: path to the JSON state file (latch, start equity, order seq).
- `TRADE_SYMBOLS`: comma-separated symbols (default `BTC-USD,ETH-USD,SOL-USD`).
- `GUARD_AFTER_ISO`: optional UTC ISO timestamp; past it the bot exits 0 without trading.
- `TARGET_FRACTION`: optional per-symbol target fraction of equity (default `0.20`).

```sh
python3 main.py
python3 python/bot.py
```

## How to run the offline tests

The tests are stdlib-only, need no network, and cover the pure helpers (sizing target, volume_cap clamp, qty_increment floor, rebalance band, take-profit latch including the split-exit case):

```sh
python3 tests/test_bot.py
```

Paper trading only. No real money.
