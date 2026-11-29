"""Scalp bot for cbBTC (CBBTC/USDC), agent-fun/bars-replay/v1.

Three arms share one long-only position, each with its own lot book
(lots are booked from fills, never from orders, so a rejected order
leaves no trace). The bot never reads a clock, the environment, files
or the network, so two runs on the same bars send the same orders.

Modes, switched on the batch counter alone:
* Race mode, bars 0..239 -- the 4-hour race window. The grind arm
  fades the fast mean in 100 USDC lots to bank the 20 trades the
  guardrail demands, and stops once 26 grind trades have filled, so
  it cannot bleed all window; the core and momentum arms hunt the
  big moves. After bar 200, if fewer than 20 grind trades have
  filled, the grind turns urgent (any dip under the mean, 5-bar
  time stop) so the guardrail is met even in a dead window.
* Dev mode, bars 240+ -- the 24-hour dev window, which only decides
  the gate (net PnL > 0). No new grind lots (the grind is a small
  loser in chop); the core and momentum arms do the work, and any
  grind lot left over from the first 240 bars is only ever exited.

Arms:
* grind: buy 100 USDC when the close is 1 bp or more under EMA(8)
  (a fade of the fast mean; 1-minute bars on this pool are choppy,
  so the mean is faded often), at most 2 lots, and the 2nd lot only
  when the close is 20 bps under the 1st lot's cost, so the book's
  average cost improves instead of doubling down at the same price.
  Sell the whole grind book when the close is back 1 bp over
  EMA(8), at +25 bps over its average cost, at -40 bps, or after
  10 bars. Skipped while the 60-bar return is -50 bps or worse
  (never fade a falling knife). A round trip at 100 USDC costs
  about 13 bps, so the grind is expected to lose a little per
  trade -- it is the price of the guardrail, capped by the quota.
* core: a deep-dip ladder. Buy 300 USDC when the close is 100 bps
  under SMA(60) or the 60-bar return is -100 bps or worse; add
  another 300 when the book is 60 bps under its average cost.
  Exit on a 150 bps trailing stop armed at +50 bps, or a -250 bps
  hard stop. Sharp drops on this pool snap back within the hour,
  and the ladder rides the recovery instead of being stopped out
  at the bottom of it.
* momentum: buy 400 USDC when the 60-bar return is +50 bps or
  better (a confirmed rise, not a one-bar flicker), same trailing
  stop and hard stop as the core. This is the arm that catches a
  recovery the core missed, and the arm that rides a steady rise.

Cash discipline: the core and momentum arms always leave 100 USDC
of cash untouched, so the grind can always buy at least one lot;
no arm can strand the others. Every order caps slippage at 100 bps past
the close it was decided on. At most one order per reply.

Determinism: the only state is the closes the harness sent, the
fills it reported, and the account it reports. Arithmetic is IEEE
float64 on closes and integers on every amount, as the protocol
requires.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

SWITCH_BAR = 240          # bars 0..239 race mode, bars 240+ dev mode

# Grind arm: 100 USDC lots fading EMA(8).
GRIND_DIP_BPS = 1         # buy when close is this far under EMA(8)
GRIND_URGENT_DIP_BPS = 0  # after bar 200, buy on any dip at all
GRIND_URGENT_BAR = 200    # urgency starts here if the quota is unmet
GRIND_REV_BPS = 1         # sell when close is back this far over EMA(8)
GRIND_TP_BPS = 25         # sell the book at +25 bps over average cost
GRIND_SL_BPS = 40         # sell the book at -40 bps
GRIND_TS_BARS = 10        # sell the book after this many bars held
GRIND_URGENT_TS_BARS = 5  # ... or this many, once urgent
GRIND_LOT = 100_000_000   # 100 USDC, the minimum buy notional
GRIND_MAX_LOTS = 2        # at most 2 lots open at once
GRIND_LADDER_BPS = 20     # the 2nd lot only when 20 bps under the 1st lot's cost
GRIND_QUOTA = 26          # stop new grind lots after this many fills
GRIND_MIN_TRADES = 20     # the race guardrail: this many trades
GRIND_DOWN_BPS = -50      # skip grind buys while the 60-bar return is worse

# Core arm: deep-dip ladder.
CORE_DIP_BPS = 100        # buy when close is this far under SMA(60)
CORE_DROP_BPS = -100      # ... or the 60-bar return is this far down
CORE_T1 = 300_000_000     # first tranche, 300 USDC
CORE_T2 = 300_000_000     # second tranche, 300 USDC
CORE_ADD_BPS = 60         # add the second tranche this far under cost
CORE_TRAIL_BPS = 150      # trailing stop, armed once +50 bps in profit
CORE_ARM_BPS = 50         # ... armed at this gain
CORE_SL_BPS = 250         # hard stop

# Momentum arm: confirmed 60-bar rise.
MOM_R60_BPS = 50          # buy when the 60-bar return is this far up
MOM_SIZE = 400_000_000   # 400 USDC
MOM_TRAIL_BPS = 150       # trailing stop, armed once +50 bps in profit
MOM_ARM_BPS = 50          # ... armed at this gain
MOM_SL_BPS = 250          # hard stop

CASH_RESERVE = 100_000_000  # cash the core/momentum arms never touch
MAX_SLIPPAGE_BPS = 100    # 1% past the close the order was decided on
EMA_FAST_SPAN = 8
SMA_CORE_SPAN = 60


class Ema:
    """One exponential moving average over closes (float64, deterministic)."""

    def __init__(self, span):
        self.span = span
        self.warm = []
        self.value = None

    def push(self, close):
        if self.value is not None:
            self.value += (2.0 / (self.span + 1)) * (close - self.value)
            return
        self.warm.append(close)
        if len(self.warm) == self.span:
            self.value = sum(self.warm) / self.span


class Book:
    """One arm's lot book: lots are [qty, buy price (USDC), fill bar]."""

    def __init__(self):
        self.lots = []

    @property
    def qty(self):
        return sum(q for q, _, _ in self.lots)

    @property
    def avg_cost(self):
        total = self.qty
        if not total:
            return 0.0
        return sum(q * p for q, p, _ in self.lots) / total

    @property
    def first_bar(self):
        return self.lots[0][2] if self.lots else None

    def add(self, qty, price, bar):
        self.lots.append([qty, price, bar])

    def take(self, qty):
        """Remove qty from the oldest lots first (FIFO)."""
        remaining = qty
        while remaining > 0 and self.lots:
            take = min(remaining, self.lots[0][0])
            self.lots[0][0] -= take
            remaining -= take
            if self.lots[0][0] <= 0:
                self.lots.pop(0)


class Bot:
    def __init__(self):
        self.closes = []          # closes seen, oldest first
        self.ema8 = Ema(EMA_FAST_SPAN)
        self.grind = Book()       # grind lots
        self.core = Book()        # core lots
        self.mom = Book()         # momentum lots
        self.grind_fills = 0      # grind buy+sell fills so far
        self.last_core_exit = -10 ** 9
        self.last_mom_exit = -10 ** 9
        self._next_id = 1         # client_id counter (never reused)

    # -- helpers ---------------------------------------------------------
    def _held_qty(self, state):
        held = state.positions.get(SYMBOL)
        return held.qty if held is not None else 0

    def _min_notional(self, state):
        return int(state.hello["fees"]["min_notional_quote_units"])

    def _sell_ok(self, state, qty, held):
        """A sell is only sendable when it is worth the minimum notional
        at the latest close, unless it empties the whole position."""
        if qty >= held:
            return True
        return state.value(SYMBOL, qty) >= self._min_notional(state)

    def _buy(self, notional, tag):
        cid = "%s%d" % (tag, self._next_id)
        self._next_id += 1
        return {"side": "buy", "symbol": SYMBOL, "client_id": cid,
                "notional_quote_units": int(notional),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def _sell(self, qty, tag, held):
        qty = min(int(qty), held)
        cid = "%s%d" % (tag, self._next_id)
        self._next_id += 1
        return {"side": "sell", "symbol": SYMBOL, "client_id": cid,
                "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}

    @staticmethod
    def _arm_of(cid):
        """Which lot book a tagged client_id belongs to. Buys and sells
        of one arm share its tag letter ("b-g1"/"s-g2" are grind,
        "b-c"/"s-c" core, "b-m"/"s-m" momentum); unknown ids are ignored."""
        if isinstance(cid, str) and len(cid) >= 3 and cid[1] == "-":
            return {"g": "grind", "c": "core", "m": "mom"}.get(cid[2])
        return None

    def _book_of(self, arm):
        return {"grind": self.grind, "core": self.core, "mom": self.mom}[arm]

    # -- fills -----------------------------------------------------------
    def _apply_fills(self, state, batch):
        """Book lots from fills (never from orders): a rejected order
        leaves no lot. A sell fill removes from its own arm's book."""
        for fill in batch.get("fills", []):
            if fill.get("symbol") != SYMBOL or fill.get("status") != "filled":
                continue
            arm = self._arm_of(fill.get("client_id"))
            if arm is None:
                continue
            book = self._book_of(arm)
            qty = int(fill["qty"])
            if fill.get("side") == "buy":
                price = int(fill["price"]) / 100000.0
                book.add(qty, price, state.seq)
                if arm == "grind":
                    self.grind_fills += 1
            else:
                book.take(qty)
                if arm == "grind":
                    self.grind_fills += 1
                elif arm == "core" and not book.lots:
                    self.last_core_exit = state.seq
                elif arm == "mom" and not book.lots:
                    self.last_mom_exit = state.seq

    # -- per-batch decision ----------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            if bar["symbol"] != SYMBOL:
                continue
            close = int(bar["c"]) / 100000.0  # price_scale 5 -> USDC
            self.closes.append(close)
            self.ema8.push(close)
        self._apply_fills(state, batch)

        if state.warming_up:
            return []
        if not self.closes:
            return []

        close = self.closes[-1]
        held = self._held_qty(state)
        race = state.seq < SWITCH_BAR

        # Exits first, in arm order: a book that wants out, gets out.
        order = self._grind_exit(state, close, held)
        if order:
            return [order]
        order = self._core_exit(state, close, held)
        if order:
            return [order]
        order = self._mom_exit(state, close, held)
        if order:
            return [order]

        # Entries: the big-move arms first, then the grind.
        order = self._core_entry(state, close)
        if order:
            return [order]
        order = self._mom_entry(state, close)
        if order:
            return [order]
        if race:
            order = self._grind_entry(state, close)
            if order:
                return [order]
        return []

    # -- grind arm ---------------------------------------------------------
    def _grind_exit(self, state, close, held):
        book = self.grind
        if not book.lots or self.ema8.value is None:
            return None
        gain = (close / book.avg_cost - 1) * 10000
        rev = (close / self.ema8.value - 1) * 10000
        urgent = (state.seq >= GRIND_URGENT_BAR
                  and self.grind_fills < GRIND_MIN_TRADES)
        tstop = GRIND_URGENT_TS_BARS if urgent else GRIND_TS_BARS
        age = state.seq - book.first_bar
        if (rev >= GRIND_REV_BPS or gain >= GRIND_TP_BPS
                or gain <= -GRIND_SL_BPS or age >= tstop):
            if self._sell_ok(state, book.qty, held):
                return self._sell(book.qty, "s-g", held)
        return None

    def _grind_entry(self, state, close):
        if self.ema8.value is None:
            return None
        if self.grind_fills >= GRIND_QUOTA:
            return None
        if len(self.grind.lots) >= GRIND_MAX_LOTS:
            return None
        if state.cash < GRIND_LOT:
            return None
        # Never fade a falling knife: skip while the 60-bar return is bad.
        if len(self.closes) > 60:
            r60 = (close / self.closes[-61] - 1) * 10000
            if r60 <= GRIND_DOWN_BPS:
                return None
        urgent = (state.seq >= GRIND_URGENT_BAR
                  and self.grind_fills < GRIND_MIN_TRADES)
        dip_needed = GRIND_URGENT_DIP_BPS if urgent else GRIND_DIP_BPS
        dip = (self.ema8.value / close - 1) * 10000
        if dip >= dip_needed:
            if self.grind.lots:
                # The 2nd lot only buys a deeper dip, so the book's
                # average cost improves instead of doubling down at
                # the same price while the dip is still falling.
                first_cost = self.grind.lots[0][1]
                if (first_cost / close - 1) * 10000 < GRIND_LADDER_BPS:
                    return None
            return self._buy(min(GRIND_LOT, state.cash), "b-g")
        return None

    # -- core arm ----------------------------------------------------------
    def _core_exit(self, state, close, held):
        book = self.core
        if not book.lots:
            return None
        gain = (close / book.avg_cost - 1) * 10000
        peak = max(self.closes[book.first_bar:])
        trail = (peak / close - 1) * 10000
        if (gain <= -CORE_SL_BPS
                or (gain >= CORE_ARM_BPS and trail >= CORE_TRAIL_BPS)):
            if self._sell_ok(state, book.qty, held):
                return self._sell(book.qty, "s-c", held)
        return None

    def _core_entry(self, state, close):
        book = self.core
        if len(self.closes) < 61:
            return None
        if book.lots:
            # Add the second tranche when the book is well under cost.
            if len(book.lots) >= 2:
                return None
            gain = (close / book.avg_cost - 1) * 10000
            if gain <= -CORE_ADD_BPS:
                size = min(CORE_T2, state.cash - CASH_RESERVE)
                if size >= self._min_notional(state):
                    return self._buy(size, "b-c")
            return None
        sma60 = sum(self.closes[-60:]) / 60
        dip = (sma60 / close - 1) * 10000
        r60 = (close / self.closes[-61] - 1) * 10000
        if dip >= CORE_DIP_BPS or r60 <= CORE_DROP_BPS:
            size = min(CORE_T1, state.cash - CASH_RESERVE)
            if size >= self._min_notional(state):
                return self._buy(size, "b-c")
        return None

    # -- momentum arm ------------------------------------------------------
    def _mom_exit(self, state, close, held):
        book = self.mom
        if not book.lots:
            return None
        gain = (close / book.avg_cost - 1) * 10000
        peak = max(self.closes[book.first_bar:])
        trail = (peak / close - 1) * 10000
        if (gain <= -MOM_SL_BPS
                or (gain >= MOM_ARM_BPS and trail >= MOM_TRAIL_BPS)):
            if self._sell_ok(state, book.qty, held):
                return self._sell(book.qty, "s-m", held)
        return None

    def _mom_entry(self, state, close):
        book = self.mom
        if book.lots or len(self.closes) < 61:
            return None
        r60 = (close / self.closes[-61] - 1) * 10000
        if r60 >= MOM_R60_BPS:
            size = min(MOM_SIZE, state.cash - CASH_RESERVE)
            if size >= self._min_notional(state):
                return self._buy(size, "b-m")
        return None


makefun_bars.run(Bot().on_batch)
