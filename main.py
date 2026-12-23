"""Solana 1H bar paper sprint bot (bars-replay/v1), deterministic.

Cross-sectional momentum, volatility-penalised: rank every symbol by a
blend of 2/6/12/24-bar returns, hold the strongest three above a minimum
score at capped weights, keep the rest in cash, hard-stop losers versus
cost. Stdlib only, no clock, no randomness, no network.
Parameters from walk-forward backtest 22 Dec 2026.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

EVERY = 4            # rebalance cadence in bars
HOLD = 3             # strongest symbols held
EXPOSURE_BPS = 6000
MIN_SCORE = 0.0045
STOP = 0.955
MIN_TRADE_BPS = 150
SLIP_BPS = 150

_closes = {}


def score(closes):
    if len(closes) < 3:
        return None
    last = closes[-1]
    total = weight = 0.0
    for lookback, w in ((2, 0.25), (6, 0.30), (12, 0.25), (24, 0.20)):
        if len(closes) > lookback and closes[-1 - lookback] > 0:
            total += w * (last / closes[-1 - lookback] - 1.0)
            weight += w
    if not weight:
        return None
    moves = [abs(closes[i] / closes[i - 1] - 1.0)
             for i in range(max(1, len(closes) - 24), len(closes))
             if closes[i - 1] > 0]
    chop = sum(moves) / len(moves) if moves else 0.0
    return total / weight - 0.35 * chop


def on_batch(state, batch):
    for bar in batch.get("bars", []):
        _closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up or state.equity <= 0:
        return []
    orders = []
    held = dict(state.positions)
    stopped = set()
    for symbol, pos in held.items():
        value = state.value(symbol, pos.qty)
        if pos.cost > 0 and 0 < value < pos.cost * STOP:
            orders.append({"side": "sell", "symbol": symbol, "qty": pos.qty,
                           "max_slippage_bps": SLIP_BPS})
            stopped.add(symbol)
    if (state.seq - state.warmup_bars) % EVERY != 2:
        return orders
    ranked = []
    for symbol in state.symbols:
        s = score(_closes.get(symbol, []))
        if s is not None and s > MIN_SCORE:
            ranked.append((s, symbol))
    ranked.sort(reverse=True)
    picks = ranked[:HOLD]
    cap_bps = state.hello["caps"]["max_weight_bps"]
    targets = {}
    if picks:
        strength = sum(s for s, _ in picks)
        for s, symbol in picks:
            targets[symbol] = min(int(EXPOSURE_BPS * s / strength), cap_bps - 100)
    min_trade = state.equity * MIN_TRADE_BPS // 10000
    cash = state.cash
    for symbol, pos in held.items():
        if symbol in stopped:
            continue
        value = state.value(symbol, pos.qty)
        target_value = state.equity * targets.get(symbol, 0) // 10000
        if value - target_value > min_trade and value > 0:
            sell_value = value if target_value == 0 else value - target_value
            qty = pos.qty if target_value == 0 else pos.qty * sell_value // value
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                               "max_slippage_bps": SLIP_BPS})
    for symbol, share_bps in targets.items():
        if symbol in stopped:
            continue
        held_value = state.value(symbol, held[symbol].qty) if symbol in held else 0
        want = state.equity * share_bps // 10000 - held_value
        spend = min(want, state.weight_room(symbol), cash)
        if spend > min_trade:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": spend,
                           "max_slippage_bps": SLIP_BPS})
            cash -= spend
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
