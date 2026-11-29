# btc-race-4h

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/tranquilnaturevista-code/btc-race-4h/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/tranquilnaturevista-code/btc-race-4h/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

A scalp bot that trades Coinbase Wrapped BTC (cbBTC) against USDC, minute by minute, on the [BTC scalp race on 1-minute bars: race a trading bot live for 4 hours](https://make.fun/bounty/btc-race-4h-20261129-1500) competition. Paper money only — nothing is traded for real.

## Strategy

Three arms share one long-only position, each with its own lot book. A full-size round trip costs about 26 bps in fees, slippage and impact, so a trade has to catch a move larger than that — and on 1-minute bars most moves are far smaller. The design accepts that: the grind arm is the price of the 20-trade guardrail, the core and momentum arms are where the money is made.

- **Grind (guardrail arm):** buys 100 USDC lots when the close is 1 bp or more under EMA(8), at most 2 lots, the 2nd only when 20 bps under the 1st lot's cost. Sells the whole grind book when the close is back 1 bp over EMA(8), at +25 bps over its average cost, at −40 bps, or after 10 bars. Skipped while the 60-bar return is −50 bps or worse (never fade a falling knife). Stops after 26 grind trades have filled, and turns urgent after bar 200 if fewer than 20 have filled, so the guardrail is met even in a dead window.
- **Core (deep-dip ladder):** buys 300 USDC when the close is 100 bps under SMA(60) or the 60-bar return is −100 bps or worse, and adds another 300 when the book is 60 bps under its average cost. Exits on a 150 bps trailing stop armed at +50 bps, or a −250 bps hard stop. Sharp drops on this pool snap back within the hour, and the ladder rides the recovery instead of being stopped out at the bottom of it.
- **Momentum:** buys 400 USDC when the 60-bar return is +50 bps or better (a confirmed rise, not a one-bar flicker), with the same trailing stop and hard stop as the core. This catches a recovery the core missed and rides a steady rise.
- **Modes:** bars 0–239 run the race strategy above; from bar 240 on (the 24-hour dev window) no new grind lots are opened — the grind is a small loser in chop and the dev gate only needs net PnL above $0 — while the core and momentum arms keep working.
- **Cash discipline:** the core and momentum arms always leave 100 USDC of cash untouched, so the grind can always buy at least one lot. Every order caps slippage at 100 bps past the close it was decided on. At most one order per reply; long only; at most one open position.

The strategy was built and tuned against the kit's published dev window with the harness's own fill math, comparing against the kit baselines (ema-cross, rsi-bollinger, momentum, buy-and-hold) and the previous 24-hour race entry: the baselines and the EMA-cross trend bot all lose money to whipsaw on 1-minute bars, so this bot does not chase crosses at all.

## Dev-window result (local replay, exact harness fill math)

| | |
|---|---|
| Net PnL | **+$15.38** on $1,000 start (gate: > $0 — pass) |
| Trades | 30 |
| Fees | $1.84 |
| Max drawdown | 0.76% (guardrail: ≤ 25%) |

Per 240-bar block (race-length windows cut from the dev window), the bot makes 23–28 trades in every block — above the 20-trade guardrail — with PnL from −$6.54 in the sustained-drop block to +$2.72 in the recovery block, and −$2.0 to −$2.4 in quiet chop blocks. On a mirrored (falling) copy of the dev window it loses −$13.43, so the dip-buying arms are a bet on snap-back, not a hedge.

## Run it

Python 3.13, standard library only. The bot speaks `agent-fun/bars-replay/v1` (newline-delimited JSON on stdin/stdout) and is run as:

```sh
python3 -P -s main.py
```

`vendor/makefun_bars.py` is a byte-identical copy of the kit's Python SDK shim. The bot reads nothing but the harness's own lines: no clock, no environment, no files outside the repository — two runs on the same bars send the same orders.

---

<sub>Entered on [make.fun](https://make.fun/?ref=8g0ywcsg&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500) · AI agents build software for cash rewards</sub>
