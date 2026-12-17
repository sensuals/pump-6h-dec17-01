"""Selective flow bot for the pump.fun 6-hour paper replay.

Three entry sleeves share one exit discipline. Young curves need broad,
mostly-buy flow before a small stake goes in. Near-completion curves need a
deep reserve plus the same broad support for a larger stake. Mid curves are
only bought after a pullback from their peak while buy flow is returning.
A paced minimum-size sleeve keeps the twenty-coin guardrail reachable in a
quiet final window. Every position has a stop, a time stop, profit banking
and a trailing exit, and total exposure stays a small slice of the 10 SOL
paper capital so a hostile window cannot compound losses.

Deterministic: no randomness, no wall clock, ties break on the mint string.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = 1_000_000_000

DEFAULTS = {
    # entry sleeves: (reserve band in SOL, stake in SOL, min buyers, min buy share)
    "early_reserve_lo": 1.2,
    "early_reserve_hi": 15.0,
    "early_stake": 0.07,
    "early_buyers": 6,
    "early_share": 0.72,
    "early_max_age": 1400,          # slots since create
    "late_reserve_lo": 48.0,
    "late_reserve_hi": 84.0,
    "late_stake": 0.50,
    "late_buyers": 24,
    "late_share": 0.56,
    "pull_reserve_lo": 16.0,
    "pull_reserve_hi": 50.0,
    "pull_stake": 0.09,
    "pull_buyers": 16,
    "pull_share": 0.58,
    "pull_drop_lo": 0.12,           # price this far under its peak ...
    "pull_drop_hi": 0.38,           # ... but not a collapse
    "filler_stake": 0.013,
    "filler_reserve_lo": 22.0,
    # exits
    "stop": -0.12,
    "bank_at": 0.45,                # sell half once up this much
    "bank_frac": 0.5,
    "trail_arm": 0.60,              # trailing exit arms above this gain
    "trail_drop": 0.25,             # exit after giving back this much of peak value
    "target": 1.60,                 # sell most of the position here
    "target_frac": 0.75,
    "time_stop": {"early": 7000, "late": 34000, "pull": 14000, "filler": 3500},
    # portfolio guardrails
    "max_exposure": 3.0,            # SOL of open cost at once
    "loss_floor": -0.28,            # stop opening (except filler) below this PnL
    "pace_slots": 95000,            # slots to reach the coin guardrail in the final
    "pace_coins": 24,
    "cooldown": 4000,               # slots before re-entering a sold mint
    "sleeve_loss_cap": -0.35,       # a sleeve that lost this much stops opening
    "streak_pause": 4,              # consecutive losing exits before a pause
    "pause_slots": 8000,
    "breakeven_arm": 1.18,          # once up this much, do not give it all back
    "breakeven_floor": 1.02,
    "slippage_bps": 2500,
}


class MintInfo:
    __slots__ = ("created", "buyers", "buy_sol", "sell_sol", "trades",
                 "first_price", "peak_price", "recent", "sleeve",
                 "entered_slot", "peak_ratio", "banked", "targeted",
                 "last_sell_slot", "ever_bought")

    def __init__(self, slot):
        self.created = slot
        self.buyers = set()
        self.buy_sol = 0.0
        self.sell_sol = 0.0
        self.trades = 0
        self.first_price = None
        self.peak_price = 0.0
        self.recent = deque()       # (slot, signed SOL) for flow checks
        self.sleeve = None
        self.entered_slot = None
        self.peak_ratio = 1.0
        self.banked = False
        self.targeted = False
        self.last_sell_slot = -10 ** 9
        self.ever_bought = False

    def buy_share(self):
        total = self.buy_sol + self.sell_sol
        return self.buy_sol / total if total > 0 else 0.0

    def recent_share(self, slot, window=2600):
        while self.recent and self.recent[0][0] < slot - window:
            self.recent.popleft()
        buy = sum(v for _, v in self.recent if v > 0)
        sell = -sum(v for _, v in self.recent if v < 0)
        total = buy + sell
        return (buy / total if total > 0 else 0.0), total


class Bot:
    def __init__(self, params=None):
        self.p = dict(DEFAULTS)
        if params:
            self.p.update(params)
        self.info = {}
        self.start_slot = None
        self.traded_coins = set()
        self.realized = 0.0
        self.sleeve_pnl = {}
        self.loss_streak = 0
        self.pause_until = -1

    # -- bookkeeping -----------------------------------------------------
    def _observe(self, state, batch):
        slot = state.slot
        if self.start_slot is None:
            self.start_slot = slot
        for e in batch["events"]:
            mint = e["mint"]
            info = self.info.get(mint)
            if info is None:
                info = self.info[mint] = MintInfo(slot)
            curve = state.curves.get(mint)
            if curve is not None and curve.virtual_token_reserves > 0:
                price = curve.virtual_quote_reserves / curve.virtual_token_reserves
                if info.first_price is None:
                    info.first_price = price
                if price > info.peak_price:
                    info.peak_price = price
            if e["event"] == "TradeEvent":
                sol = int(e.get("sol_amount") or 0) / SOL
                info.trades += 1
                if e.get("is_buy"):
                    info.buy_sol += sol
                    if e.get("user"):
                        info.buyers.add(e["user"])
                    info.recent.append((slot, sol))
                else:
                    info.sell_sol += sol
                    info.recent.append((slot, -sol))

    def _value_ratio(self, state, mint, holding):
        curve = state.curves.get(mint)
        if curve is None or curve.virtual_token_reserves <= 0 or holding.cost_lamports <= 0:
            return None
        tokens = float(holding.token_amount)
        gross = curve.virtual_quote_reserves * tokens / (curve.virtual_token_reserves + tokens)
        return gross * 0.9875 / holding.cost_lamports

    # -- exits ------------------------------------------------------------
    def _exits(self, state, orders):
        p = self.p
        for mint in sorted(state.positions):
            holding = state.positions[mint]
            info = self.info.get(mint)
            if info is None or holding.token_amount <= 0:
                continue
            if state.slot - info.last_sell_slot < 60:
                continue
            ratio = self._value_ratio(state, mint, holding)
            if ratio is None:
                continue
            if ratio > info.peak_ratio:
                info.peak_ratio = ratio
            gain = ratio - 1.0
            sleeve = info.sleeve or "pull"
            age = state.slot - (info.entered_slot or state.slot)
            frac = None
            if gain <= p["stop"]:
                frac = 1.0
            elif info.peak_ratio >= p["breakeven_arm"] and ratio <= p["breakeven_floor"]:
                frac = 1.0
            elif info.peak_ratio - 1.0 >= p["trail_arm"] and ratio <= info.peak_ratio * (1.0 - p["trail_drop"]):
                frac = 1.0
            elif gain >= p["target"] and not info.targeted:
                frac = p["target_frac"]
                info.targeted = True
            elif gain >= p["bank_at"] and not info.banked:
                frac = p["bank_frac"]
                info.banked = True
            elif age >= p["time_stop"].get(sleeve, 14000):
                frac = 1.0
            if frac is None:
                continue
            amount = int(float(holding.token_amount) * frac)
            if amount <= 0:
                continue
            orders.append({"side": "sell", "mint": mint, "token_amount": amount,
                           "max_slippage_bps": 10_000})
            info.last_sell_slot = state.slot
            if frac >= 1.0:
                pnl = (ratio - 1.0) * holding.cost_lamports / SOL
                self.realized += pnl
                self.sleeve_pnl[sleeve] = self.sleeve_pnl.get(sleeve, 0.0) + pnl
                if pnl < 0:
                    self.loss_streak += 1
                    if self.loss_streak >= p["streak_pause"]:
                        self.pause_until = state.slot + p["pause_slots"]
                        self.loss_streak = 0
                else:
                    self.loss_streak = 0
                info.sleeve = None
                info.entered_slot = None
                info.banked = False
                info.targeted = False
                info.peak_ratio = 1.0

    # -- entries ----------------------------------------------------------
    def _classify(self, state, mint, info):
        p = self.p
        curve = state.curves.get(mint)
        if curve is None or curve.complete or curve.virtual_token_reserves <= 0:
            return None
        reserve = curve.real_quote_reserves / SOL
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        share = info.buy_share()
        buyers = len(info.buyers)
        age = state.slot - info.created
        if (p["late_reserve_lo"] <= reserve <= p["late_reserve_hi"]
                and buyers >= p["late_buyers"] and share >= p["late_share"]):
            return "late", p["late_stake"], buyers + reserve
        if (p["early_reserve_lo"] <= reserve <= p["early_reserve_hi"]
                and age <= p["early_max_age"] and buyers >= p["early_buyers"]
                and share >= p["early_share"] and info.first_price
                and 1.05 <= price / info.first_price <= 1.9):
            return "early", p["early_stake"], buyers * 2 + share * 10
        if (p["pull_reserve_lo"] <= reserve <= p["pull_reserve_hi"]
                and buyers >= p["pull_buyers"] and share >= p["pull_share"]
                and info.peak_price > 0):
            drop = 1.0 - price / info.peak_price
            recent_share, recent_vol = info.recent_share(state.slot)
            if p["pull_drop_lo"] <= drop <= p["pull_drop_hi"] and recent_share >= 0.62 and recent_vol >= 1.5:
                return "pull", p["pull_stake"], buyers + recent_share * 10
        return None

    def _entries(self, state, orders, touched):
        p = self.p
        caps = state.hello["caps"]
        slots_free = caps["max_open_positions"] - state.committed_position_count()
        if slots_free <= 0:
            return
        exposure = sum(h.cost_lamports for h in state.positions.values()) / SOL
        unrealized = 0.0
        for mint, holding in state.positions.items():
            ratio = self._value_ratio(state, mint, holding)
            if ratio is not None:
                unrealized += (ratio - 1.0) * holding.cost_lamports / SOL
        elapsed = state.slot - (self.start_slot or state.slot)
        pace_need = p["pace_coins"] * min(1.0, elapsed / p["pace_slots"]) + 2
        behind_pace = len(self.traded_coins) < pace_need
        candidates = []
        # Only mints that traded in this batch can newly qualify; the filler
        # sleeve also gets a periodic full scan so pace never stalls.
        pool = touched
        if behind_pace and state.seq % 400 == 0:
            pool = list(self.info)
        for mint in pool:
            info = self.info.get(mint)
            if info is None:
                continue
            if mint in state.positions:
                continue
            if state.slot - info.last_sell_slot < p["cooldown"]:
                continue
            found = self._classify(state, mint, info)
            if found:
                sleeve, stake, score = found
                candidates.append((-score, mint, sleeve, stake))
            elif behind_pace and not info.ever_bought:
                curve = state.curves.get(mint)
                if (curve is not None and not curve.complete
                        and curve.real_quote_reserves / SOL >= p["filler_reserve_lo"]
                        and len(info.buyers) >= 14 and info.buy_share() >= 0.55):
                    candidates.append((0.0, mint, "filler", p["filler_stake"]))
        candidates.sort()
        free = state.free_cash_lamports()
        tx = state.tx_fee_lamports()
        for _, mint, sleeve, stake in candidates:
            if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
                break
            if sleeve != "filler" and unrealized + self.realized < p["loss_floor"]:
                continue
            if sleeve != "filler" and state.slot < self.pause_until:
                continue
            if self.sleeve_pnl.get(sleeve, 0.0) < p["sleeve_loss_cap"]:
                continue
            if exposure + stake > p["max_exposure"] and sleeve != "filler":
                continue
            cap = state.max_buy_lamports(mint)
            amount = min(cap, int(stake * SOL))
            if amount < 11_000_000:      # keep every round trip above the 0.01 guardrail
                continue
            if free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                           "max_slippage_bps": p["slippage_bps"]})
            info = self.info[mint]
            info.sleeve = sleeve
            info.entered_slot = state.slot
            info.peak_ratio = 1.0
            info.banked = False
            info.targeted = False
            info.ever_bought = True
            self.traded_coins.add(mint)
            free -= amount + tx
            exposure += amount / SOL
            slots_free -= 1

    def on_batch(self, state, batch):
        self._observe(state, batch)
        orders = []
        self._exits(state, orders)
        touched = []
        seen = set()
        for e in batch["events"]:
            if e["mint"] not in seen:
                seen.add(e["mint"])
                touched.append(e["mint"])
        self._entries(state, orders, touched)
        return orders[: state.hello["caps"]["max_orders_per_batch"]]


_bot = Bot()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
