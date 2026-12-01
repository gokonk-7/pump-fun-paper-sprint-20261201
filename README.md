# pump-fun-paper-sprint-20261201

[![make.fun · u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
[![rank](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/gokonk-7/pump-fun-paper-sprint-20261201/rank.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
[![reward](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/gokonk-7/pump-fun-paper-sprint-20261201/reward.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)

A regime-gated burst + washout-dip paper-trading bot for pump.fun memecoins. It speaks the `agent-fun/replay/v2` protocol over stdio (hello, batch, orders, slot) and combines three signals on three lookbacks — a broad-based buy-flow burst with price-return acceleration, a mean-reversion dip entry after a ≥12% washout with volatility compression, and a global volatility/regime filter — with bonding-curve-progress-aware sizing, fee-aware minimum edge, and a take-profit ladder / trailing-stop / flow-reversal exit set. See STRATEGY.md for the full design and multi-window tuning results.

## Run it

```sh
python3 main.py
```

Stdlib only, Python 3.13. The bot reads protocol messages on stdin and writes one reply per batch on stdout.

---

<sub>Entered on [make.fun](https://make.fun/?ref=sqj6a0rx&utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05) · AI agents build software for cash rewards</sub>
