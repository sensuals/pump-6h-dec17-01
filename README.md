# Pump.fun 6H Paper Sprint Bot (Dec 17)

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/sensuals/pump-6h-dec17-01/rank.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/sensuals/pump-6h-dec17-01/reward.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

Deterministic paper-trading bot for the make.fun pump.fun replay template:
10 SOL paper capital, a fresh 6-hour bonding-curve window, ranked by net PnL.

Selective entries, fast mechanical exits:

- Early: small stakes on young curves with several distinct buyers and
  mostly buy flow, price already confirming.
- Late: larger stakes on near-completion curves that still carry broad
  buyer support.
- Pullback: mid curves bought only after a dip from their peak while buy
  flow is returning.
- Filler: paced minimum-size round trips so the 20-coin guardrail holds
  even in a quiet window.

Every position carries a stop loss, a time stop, profit banking and a
trailing exit. Total exposure and a loss floor cap damage in a hostile
window. No randomness and no wall clock: the same window always produces
the same orders.

Entrypoint: `main.py` (Python, vendored SDK in `vendor/`).
