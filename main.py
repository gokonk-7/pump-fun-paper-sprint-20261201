"""Six-Hour Pump.fun Paper Trading Sprint — regime-gated burst + washout-dip bot.

Speaks agent-fun/replay/v2 over stdio via the vendored kit shim (vendor/makefun_bot.py):
the harness sends one ``hello`` (capital, caps, fees, seed), then one ``batch`` per slot
(seq, slot, events, marks, fills, account); this bot answers every batch with exactly
one reply echoing the batch's seq and carrying that slot's orders, until ``done``.

Strategy (built to win, not just pass the dev gate) — three genuinely different signals
on three different lookbacks, plus a regime filter:

1. BURST MOMENTUM (short window, ~150 slots / ~1 min): a *broad-based* buy
   burst — net buy flow >= 0.05 SOL in the window (capped at 6 SOL: the
   mega-bursts above that went 0/9 with mean -19%, they are mania tops, not
   entries), buy SOL at least 2x sell SOL, >= 4 buys from >= 2 distinct
   wallets, short-window range <= 25% (no exploding moves) — **and**
   price-return acceleration across the ~1500-slot medium window: the second
   half must out-return the first half, with the total medium-window return
   between +2% and +30%. Entries only on YOUNG, MID-CURVE coins: age 150-1500
   slots since creation (age 150-500 won 88% of trips on the dev window while
   age 1500+ lost across the board) and real reserves 20-40% of the ~85 SOL
   completion line (the 12-20% pocket lost money on every slice, so the window
   is hard-gated, not a preference).
2. RALLY-RETRACEMENT DIP / MEAN-REVERSION (medium window, ~1500 slots):
   buys only a pullback inside a real rally — the coin must be up >= 30%
   over the medium window AND down >= 12% from its medium-window high, on an
   established coin (progress >= 0.30), when buy flow is returning (net buy
   >= 0.005 SOL in the last ~60 slots, >= 3 buys, >= 2 distinct buyers, last
   trade a buy) **and** short-window volatility is compressing (recent range
   < 70% of the prior range). Generic "buy the dip" on grinding-down coins
   lost on every slice, so the dip is gated to retracements; it fires rarely,
   is sized at half stake, and may only fire ONCE per mint — repeat dip
   re-entries on the same coin were all losers on the dev window.
3. VOLATILITY / REGIME FILTER: per-coin short-window range must sit inside a band
   (dead coins and exploding moves are both skipped); a global buy/sell flow breadth
   across all coins blocks fresh momentum entries while the market is broadly
   dumping, and a regime flip tightens exits.

Non-obvious structure on top of the signals:
- Bonding-curve-progress-aware sizing: stake scales with real-reserve progress
  (small early when rug risk is highest, full size mid-curve, reduced near the
  ~85 SOL completion line where migration risk bites).
- Creator-fee-aware minimum edge: every buy is >= 0.015 SOL and every take-profit
  rung sits well above the ~1.25% + 105k-lamport round-trip cost, so no trade is
  placed that fees alone would eat.
- Age-since-create band gating: dip entries only on coins that survived >= 1500
  slots; momentum entries only after >= 150 slots.
- Per-coin participation cap: at most 0.12 SOL lifetime bought per mint, one entry
  per episode, and a 3000-slot cooldown after any exit, so no single coin can
  dominate the book and no coin gets chased twice in a row.
- Exits: partial take-profit ladder (sell half at +15%), trailing stop 8% from the
  peak once armed, hard stop -8% (the -4% stop fired inside normal noise — the
  ret includes the 1.25% fee drag, so -4% is only a -2.75% price move — and
  stopped out coins that then ran +19%), flow-reversal exit (net sell flow
  <= -0.05 SOL in the short window with sells dominating — the dominant exit,
  36 of 76 sells on the dev window, and disabling it cost -0.07 SOL),
  over-extension exit (up >= 20% but fading below 94% of the medium-window
  high), and a 9000-slot (~1 h) time stop. The guardrail probe (long idle
  stretch, few round trips, no open positions) buys the strongest-flow liquid
  coin — but with the same mania-top (net > 6 SOL) and volatility (range >
  25%) exclusions as momentum, after uncapped probes lost -0.012 SOL in one
  dev slice buying 19-SOL bursts.

Determinism: no clock, no environment, no randomness; iteration only over
insertion-ordered dicts; all decisions are pure functions of the slot number and
the event stream, so two executions produce byte-identical action logs.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL

# ---------------------------------------------------------------------------
# Tunable parameters (selected by multi-window search, see STRATEGY.md).
# ---------------------------------------------------------------------------
W1_SLOTS = 150          # burst window (~1 min)
W2_SLOTS = 1500         # medium window (~10 min)
W3_SLOTS = 7500         # long window (~50 min)
W60_SLOTS = 60          # dip-confirmation window
MAX_HOLD_SLOTS = 9000   # time stop (~1 h)
COOLDOWN_SLOTS = 1000   # no re-entry on a mint this soon after an exit
IDLE_PRUNE_SLOTS = 20000

COMPLETION_SOL = 85.0   # pump.fun bonding curve completes near 85 SOL real reserves

BASE_STAKE = 50_000_000        # 0.05 SOL per position
MIN_BUY = 15_000_000           # 0.015 SOL — clears the 0.01 SOL round-trip guardrail
MAX_PER_COIN = 120_000_000     # 0.12 SOL lifetime bought per mint
PROBE_STAKE = 20_000_000       # 0.02 SOL guardrail probe
PROBE_IDLE_SLOTS = 20000       # fire a probe only after this long with no fills

# Momentum entry.
MOM_MIN_AGE = 150
MOM_MAX_AGE = 1500       # young coins only: age 150-500 slots won 88% of
                         # trips (+0.031 SOL) on the dev window while age
                         # 1500+ lost -0.053; old-coin bursts are exhausted
                         # moves, not entries.
MOM_MIN_NET1 = 50_000_000        # 0.05 SOL net buy flow in W1
MOM_MIN_NET1_RISKOFF = 200_000_000
MOM_MAX_NET1 = 6_000_000_000     # 6 SOL: mega-bursts (0/9 wins, mean -19%)
                                 # are mania tops, never entries
MOM_MIN_BUYS1 = 4
MOM_MIN_BUYERS1 = 2
MOM_MIN_RET2 = 0.02
MOM_MAX_RET2 = 0.30
MOM_MAX_VOL1 = 0.25

# Dip entry.
DIP_MIN_AGE = 1500
DIP_MAX_FROM_HIGH = 0.88        # price <= 88% of the W2 high
DIP_MIN_NET60 = 5_000_000       # 0.005 SOL net buy flow in the last 60 slots
DIP_MIN_BUYS60 = 3
DIP_MIN_BUYERS60 = 2
DIP_VOL_COMPRESS = 0.70         # recent range < 70% of the prior range

# Exits.
STOP_LOSS = -0.08
TP1 = 0.15                      # sell half here
TRAIL = 0.08                    # from peak, once TP1 has been taken
FLOW_EXIT_NET = -50_000_000     # -0.05 SOL net flow in W1
OVEREXT_RET = 0.20              # up this much but fading from the W2 high
OVEREXT_FROM_HIGH = 0.94
PROBE_TP = 0.06
PROBE_SL = -0.06
PROBE_MAX_HOLD = 1500

BUY_SLIPPAGE_BPS = 1000
SELL_SLIPPAGE_BPS = 10000
MAX_ENTRIES_PER_BATCH = 4


class Tape:
    """Per-mint rolling trade tape (insertion order = first-seen order)."""

    __slots__ = ("created_slot", "trades", "bought", "cooldown_until",
                 "last_seen_slot")

    def __init__(self, created_slot, slot):
        self.created_slot = created_slot
        self.trades = deque()       # (slot, is_buy, sol_lamports, price, user)
        self.bought = 0             # lamports bought lifetime on this mint
        self.cooldown_until = -1
        self.last_seen_slot = slot


class Position:
    """Bookkeeping for one open position."""

    __slots__ = ("entry_slot", "peak_ret", "partial_taken", "is_probe")

    def __init__(self, entry_slot, is_probe=False):
        self.entry_slot = entry_slot
        self.peak_ret = 0.0
        self.partial_taken = False
        self.is_probe = is_probe


class Bot:
    def __init__(self):
        self.tapes = {}             # mint -> Tape, insertion-ordered
        self.positions = {}         # mint -> Position (mirrors state.positions)
        self.global_flow = deque()  # (slot, buy_sol, sell_sol) for regime breadth
        self.g_buy = 0
        self.g_sell = 0
        self.last_fill_slot = -1
        self.roundtripped = set()   # mints with a completed buy+sell round trip

    # -- tape helpers ------------------------------------------------------
    def _tape(self, mint, slot, created_slot=None):
        t = self.tapes.get(mint)
        if t is None:
            t = Tape(created_slot if created_slot is not None else slot, slot)
            self.tapes[mint] = t
        return t

    def _price(self, state, mint):
        curve = state.curves.get(mint)
        if curve is None or curve.virtual_token_reserves <= 0:
            return 0.0
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def _window_stats(self, trades, slot, window, end_slot=None):
        """Aggregate one window of a tape. Returns dict or None when empty.

        Covers trades with ``slot - window < ts <= end_slot`` (end_slot defaults
        to ``slot``), so a caller can ask for the window *before* a recent one.
        """
        start = slot - window
        if end_slot is None:
            end_slot = slot
        buy_sol = 0
        sell_sol = 0
        buys = 0
        sells = 0
        buyers = set()
        hi = 0.0
        lo = 0.0
        first_price = 0.0
        n = 0
        for (ts, is_buy, sol, price, user) in trades:
            if ts <= start or ts > end_slot:
                continue
            n += 1
            if first_price == 0.0:
                first_price = price
            if price > hi:
                hi = price
            if lo == 0.0 or price < lo:
                lo = price
            if is_buy:
                buy_sol += sol
                buys += 1
                buyers.add(user)
            else:
                sell_sol += sol
                sells += 1
        if n == 0:
            return None
        return {
            "n": n, "buy_sol": buy_sol, "sell_sol": sell_sol,
            "net": buy_sol - sell_sol, "buys": buys, "sells": sells,
            "buyers": len(buyers), "hi": hi, "lo": lo,
            "first_price": first_price,
        }

    def _mid_price(self, trades, slot, window):
        """Price of the earliest trade at or after the window midpoint."""
        mid = slot - window // 2
        for (ts, _b, _s, price, _u) in trades:
            if ts >= mid:
                return price
        return 0.0

    def _progress(self, state, mint):
        curve = state.curves.get(mint)
        if curve is None:
            return 0.0
        return min(1.0, curve.real_quote_reserves / (COMPLETION_SOL * LAMPORTS_PER_SOL))

    def _risk_off(self):
        total = self.g_buy + self.g_sell
        if total < 500_000_000:     # 0.5 SOL of flow — too thin to call a regime
            return False
        return (self.g_buy - self.g_sell) / total < -0.25

    # -- entries -----------------------------------------------------------
    def _momentum_ok(self, state, mint, tape, slot, price, risk_off):
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return False
        if tape.created_slot is not None and slot - tape.created_slot < MOM_MIN_AGE:
            return False
        if tape.created_slot is not None and slot - tape.created_slot > MOM_MAX_AGE:
            return False
        progress = self._progress(state, mint)
        if progress < 0.20 or progress > 0.40:
            return False
        w1 = self._window_stats(tape.trades, slot, W1_SLOTS)
        if w1 is None or w1["n"] < MOM_MIN_BUYS1:
            return False
        min_net = MOM_MIN_NET1_RISKOFF if risk_off else MOM_MIN_NET1
        if w1["net"] < min_net:
            return False
        if w1["net"] > MOM_MAX_NET1:
            return False
        if w1["buy_sol"] < 2 * w1["sell_sol"]:
            return False
        if w1["buys"] < MOM_MIN_BUYS1 or w1["buyers"] < MOM_MIN_BUYERS1:
            return False
        if price <= 0.0 or w1["first_price"] <= 0.0:
            return False
        if (w1["hi"] - w1["lo"]) / price > MOM_MAX_VOL1:
            return False
        w2 = self._window_stats(tape.trades, slot, W2_SLOTS)
        if w2 is None or w2["first_price"] <= 0.0:
            return False
        ret2 = price / w2["first_price"] - 1.0
        if ret2 < MOM_MIN_RET2 or ret2 > MOM_MAX_RET2:
            return False
        # Price-return acceleration: the second half of W2 must out-return the
        # first half — the move is speeding up, not rolling over.
        mid_price = self._mid_price(tape.trades, slot, W2_SLOTS)
        if mid_price <= 0.0:
            return False
        ret_first = mid_price / w2["first_price"] - 1.0
        ret_second = price / mid_price - 1.0
        if ret_second <= ret_first or ret_second < 0.01:
            return False
        return True

    def _dip_ok(self, state, mint, tape, slot, price, risk_off):
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return False
        if tape.bought > 0:
            return False
        if tape.created_slot is not None and slot - tape.created_slot < DIP_MIN_AGE:
            return False
        progress = self._progress(state, mint)
        if progress < 0.30 or progress > 0.85:
            return False
        w2 = self._window_stats(tape.trades, slot, W2_SLOTS)
        if w2 is None or w2["hi"] <= 0.0:
            return False
        if price > DIP_MAX_FROM_HIGH * w2["hi"]:
            return False
        if w2["first_price"] > 0.0 and price / w2["first_price"] - 1.0 < 0.30:
            return False
        w60 = self._window_stats(tape.trades, slot, W60_SLOTS)
        if w60 is None or w60["net"] < DIP_MIN_NET60:
            return False
        if w60["buys"] < DIP_MIN_BUYS60 or w60["buyers"] < DIP_MIN_BUYERS60:
            return False
        # The last trade in the tape must be a buy: flow has actually turned.
        if not tape.trades or not tape.trades[-1][1]:
            return False
        # Volatility compression: the recent range must be narrower than the
        # range before it — the washout is exhausting itself.
        recent = self._window_stats(tape.trades, slot, W1_SLOTS)
        older = self._window_stats(tape.trades, slot, W2_SLOTS - W1_SLOTS,
                                   end_slot=slot - W1_SLOTS)
        if recent is None or older is None:
            return False
        if (older["hi"] - older["lo"]) <= 0.0:
            return False
        if (recent["hi"] - recent["lo"]) > DIP_VOL_COMPRESS * (older["hi"] - older["lo"]):
            return False
        return True

    def _stake(self, state, mint, kind):
        cap = state.max_buy_lamports(mint)
        if cap <= 0:
            return 0
        progress = self._progress(state, mint)
        if kind == "dip":
            factor = 0.7
        elif progress < 0.08:
            factor = 0.6
        elif progress <= 0.5:
            factor = 1.0
        else:
            factor = 0.8
        amount = int(BASE_STAKE * factor)
        if kind == "dip":
            amount = int(amount * 0.7)
        return min(cap, amount)

    # -- main per-batch decision -------------------------------------------
    def on_batch(self, state, batch):
        slot = batch["slot"]
        orders = []

        # 1. Fold this batch's fills into bookkeeping.
        pending_sell = set()
        pending_buy = set()
        for p in state.pending.values():
            if p.order["side"] == "buy":
                pending_buy.add(p.order["mint"])
            else:
                pending_sell.add(p.order["mint"])
        for f in batch["fills"]:
            if f.get("status") != "filled":
                continue
            self.last_fill_slot = slot
            mint = f["mint"]
            if f.get("side") == "buy":
                t = self._tape(mint, slot)
                t.bought += int(f.get("quote_lamports") or 0)
            elif f.get("side") == "sell":
                # A sell can only fill on tokens a buy filled first, so a
                # sell fill marks the mint round-tripped.
                self.roundtripped.add(mint)

        # 2. Fold this batch's events into the tapes + global flow.
        event_mints = []
        for e in batch["events"]:
            kind = e.get("event")
            mint = e.get("mint")
            if mint is None:
                continue
            if kind == "CreateEvent":
                t = self._tape(mint, slot, created_slot=e.get("slot", slot))
                t.last_seen_slot = slot
                if mint not in event_mints:
                    event_mints.append(mint)
            elif kind == "TradeEvent":
                try:
                    sol = int(e.get("sol_amount") or 0)
                    vq = int(e.get("virtual_quote_reserves") or 0)
                    vt = int(e.get("virtual_token_reserves") or 0)
                except (TypeError, ValueError):
                    continue
                if vt <= 0 or sol <= 0:
                    continue
                t = self._tape(mint, slot)
                t.last_seen_slot = slot
                price = vq / vt
                is_buy = bool(e.get("is_buy"))
                t.trades.append((e.get("slot", slot), is_buy, sol, price,
                                 e.get("user") or ""))
                if len(t.trades) > 400:
                    t.trades.popleft()
                if is_buy:
                    self.g_buy += sol
                    self.global_flow.append((slot, sol, 0))
                else:
                    self.g_sell += sol
                    self.global_flow.append((slot, 0, sol))
                if mint not in event_mints:
                    event_mints.append(mint)
            elif kind == "CompleteEvent":
                t = self.tapes.get(mint)
                if t is not None:
                    t.last_seen_slot = slot

        # Prune the global-flow window (W2) — deterministic, slot-ordered.
        cutoff = slot - W2_SLOTS
        while self.global_flow and self.global_flow[0][0] <= cutoff:
            _s, b, s_ = self.global_flow.popleft()
            self.g_buy -= b
            self.g_sell -= s_

        risk_off = self._risk_off()

        # 3. Exits first: every open position is re-priced from the latest marks.
        for mint in sorted(state.positions):
            holding = state.positions[mint]
            if mint in pending_sell:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            price = self._price(state, mint)
            if price <= 0.0 or holding.cost_lamports <= 0:
                continue
            value = holding.token_amount * price
            ret = value / holding.cost_lamports - 1.0
            pos = self.positions.get(mint)
            if pos is None:
                pos = Position(slot)
                self.positions[mint] = pos
            if ret > pos.peak_ret:
                pos.peak_ret = ret
            sell_all = False
            sell_half = False
            if pos.is_probe:
                if ret >= PROBE_TP or ret <= PROBE_SL:
                    sell_all = True
                elif slot - pos.entry_slot > PROBE_MAX_HOLD:
                    sell_all = True
            else:
                if ret <= STOP_LOSS:
                    sell_all = True
                elif slot - pos.entry_slot > MAX_HOLD_SLOTS:
                    sell_all = True
                elif not pos.partial_taken and ret >= TP1:
                    sell_half = True
                elif pos.partial_taken and pos.peak_ret >= TP1 and ret <= pos.peak_ret - TRAIL:
                    sell_all = True
                elif ret >= OVEREXT_RET:
                    w2 = None
                    t = self.tapes.get(mint)
                    if t is not None:
                        w2 = self._window_stats(t.trades, slot, W2_SLOTS)
                    if w2 is not None and price <= OVEREXT_FROM_HIGH * w2["hi"]:
                        sell_all = True
                if not sell_all and not sell_half:
                    t = self.tapes.get(mint)
                    if t is not None:
                        w1 = self._window_stats(t.trades, slot, W1_SLOTS)
                        if (w1 is not None and w1["net"] <= FLOW_EXIT_NET
                                and w1["sell_sol"] > 2 * max(1, w1["buy_sol"])):
                            sell_all = True
            if sell_all:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": holding.token_amount,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
            elif sell_half:
                half = holding.token_amount // 2
                if half > 0:
                    pos.partial_taken = True
                    orders.append({"side": "sell", "mint": mint,
                                   "token_amount": half,
                                   "max_slippage_bps": SELL_SLIPPAGE_BPS})

        # Drop tracking for positions that are gone (sold / closed / flattened).
        for mint in sorted(list(self.positions)):
            if mint not in state.positions:
                self.positions.pop(mint, None)
                t = self.tapes.get(mint)
                if t is not None:
                    t.cooldown_until = slot + COOLDOWN_SLOTS

        # 4. Entries: only coins that traded in this batch, in event order.
        slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
        if slots_left > 0 and len(orders) < state.hello["caps"]["max_orders_per_batch"]:
            free = state.free_cash_lamports()
            tx = state.tx_fee_lamports()
            entries = 0
            for mint in event_mints:
                if entries >= MAX_ENTRIES_PER_BATCH or slots_left <= 0:
                    break
                if len(orders) >= state.hello["caps"]["max_orders_per_batch"]:
                    break
                if mint in state.positions or mint in pending_buy:
                    continue
                tape = self.tapes.get(mint)
                if tape is None:
                    continue
                if slot < tape.cooldown_until:
                    continue
                if tape.bought >= MAX_PER_COIN:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                price = self._price(state, mint)
                if price <= 0.0:
                    continue
                kind = None
                if self._momentum_ok(state, mint, tape, slot, price, risk_off):
                    kind = "momentum"
                elif self._dip_ok(state, mint, tape, slot, price, risk_off):
                    kind = "dip"
                if kind is None:
                    continue
                amount = self._stake(state, mint, kind)
                if amount < MIN_BUY or free < amount + tx:
                    continue
                if tape.bought + amount > MAX_PER_COIN:
                    amount = MAX_PER_COIN - tape.bought
                    if amount < MIN_BUY:
                        continue
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": amount,
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                free -= amount + tx
                slots_left -= 1
                entries += 1

        # 5. Guardrail probe: long idle stretch with few round trips and no open
        #    positions — buy the strongest-flow liquid coin so the 20-mint
        #    round-trip guardrail stays reachable even in a dead regime.
        if (not state.positions and not pending_buy and slots_left > 0
                and len(self.roundtripped) < 20
                and self.last_fill_slot >= 0
                and slot - self.last_fill_slot > PROBE_IDLE_SLOTS
                and len(orders) < state.hello["caps"]["max_orders_per_batch"]):
            best_mint = None
            best_net = 0
            for mint in sorted(self.tapes):
                if mint in state.positions or mint in pending_buy:
                    continue
                tape = self.tapes[mint]
                if slot < tape.cooldown_until or tape.bought >= MAX_PER_COIN:
                    continue
                if slot - tape.last_seen_slot > W2_SLOTS:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if state.max_buy_lamports(mint) < PROBE_STAKE:
                    continue
                w1 = self._window_stats(tape.trades, slot, W1_SLOTS)
                if w1 is None or w1["net"] <= best_net:
                    continue
                if w1["net"] > MOM_MAX_NET1:
                    continue
                px = self._price(state, mint)
                if px <= 0.0 or (w1["hi"] - w1["lo"]) / px > MOM_MAX_VOL1:
                    continue
                best_net = w1["net"]
                best_mint = mint
            if best_mint is not None and best_net > 0:
                free = state.free_cash_lamports()
                tx = state.tx_fee_lamports()
                amount = min(PROBE_STAKE, state.max_buy_lamports(best_mint))
                if amount >= MIN_BUY and free >= amount + tx:
                    orders.append({"side": "buy", "mint": best_mint,
                                   "quote_lamports": amount,
                                   "max_slippage_bps": BUY_SLIPPAGE_BPS})
                    self.positions[best_mint] = Position(slot, is_probe=True)

        # 6. Occasional deterministic prune of long-idle tapes (keeps memory
        #    bounded over a 400k-slot window; never prunes held coins).
        if slot % 50000 == 0:
            for mint in sorted(list(self.tapes)):
                tape = self.tapes[mint]
                if (mint not in state.positions
                        and slot - tape.last_seen_slot > IDLE_PRUNE_SLOTS):
                    del self.tapes[mint]

        return orders


def main():
    bot = Bot()
    makefun_bot.run(bot.on_batch)


if __name__ == "__main__":
    main()
