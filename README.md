# Perps Quality Momentum

![predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)
![rank](https://make.fun/badge/predicted-perps-week-01/mhmadrfqh-fps/predicted-perps-bot/rank.svg)
![reward](https://make.fun/badge/predicted-perps-week-01/mhmadrfqh-fps/predicted-perps-bot/reward.svg)

A live paper-trading bot for the [make.fun](https://make.fun) competition
**predicted-perps-week-01**: crypto perpetuals (BTC, ETH, SOL) on
predicted.gg over a seven-day race window, scored by annualized
MPPM at gamma = 10.

## Strategy

Gamma 10 punishes variance and left tails far more than it rewards raw
return, so the bot trades small, diversified, and rarely:

- **Signal** per symbol from Hyperliquid hourly candles (public, no key):
  a blend of 24h and 72h log momentum plus an EMA(12)/EMA(48) trend gap,
  scaled by realized volatility. Long and short are symmetric.
- **Sizing**: at most 6% of equity per symbol, 15% gross across the book,
  with a 2.5% starter position whenever the signal is nonzero.
- **Hysteresis**: rebalance only when the target moves at least 1.2% of
  equity, so noise does not churn fills or funding.
- **Fill floor**: until 14 fills are recorded, one small daily step toward
  target per symbol keeps the book above the 10-fill hard gate.
- **Drawdown guard**: 3% below peak equity flattens the book and cools
  down for 12 hours. Leverage stays far below the venue cap, so a
  liquidation (which scores the floor) is structurally unlikely.
- **Window end**: the book flattens in the last 45 minutes so the final
  daily split is cash rather than an open mark.

Every race order carries `client_order_id` of the form
`mf1.<commit8>.<n>` for repo-to-tape attribution.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt proof tying the predicted.gg agent
  to this entry (resting $1 BTC-USD limit order, never fills).
- `bind.py` — computes the bind nonce and places that resting order.
- `bot.py` — the live paper bot; runs on the entrant's own machine with
  credentials and state kept outside this repository.

Paper trading only. No real money is traded by this code.
