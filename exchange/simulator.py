"""Zero-intelligence order flow through the book.

Verify with:  pytest tests/test_simulator.py

"Zero intelligence" (Gode & Sunder, 1993): agents submit random orders with no
strategy whatsoever. The remarkable result is how much realistic market behavior
— spreads, depth profiles, price impact, a random-walking mid — emerges from the
matching mechanics alone. If a book of coin-flipping traders looks like a real
one, the realism was in the exchange rules, not the traders.

That is a genuinely useful null hypothesis. Any "stylized fact" a zero-intelligence
book reproduces is not evidence of anything about trader behavior.
"""

import numpy as np

from .order import Side, to_tick
from .orderbook import LimitOrderBook

TICK = 0.01

# event mix — roughly the shape of real equity flow, where cancels are common
P_LIMIT, P_MARKET, P_CANCEL = 0.60, 0.25, 0.15
P_PASSIVE = 0.80          # share of limit orders placed inside their own side
OFFSET_TICKS = 3.0        # scale of |N(0, .)| price offset from the mid
MARKET_QTY = (10, 200)
LIMIT_QTY = (10, 200)


def seed_book(book: LimitOrderBook, mid: float = 100.0, levels: int = 5,
              qty: int = 100) -> None:
    """Pre-load `levels` price levels either side of `mid`.

    Without this the book starts empty, the mid is undefined, and there is
    nothing for the first market order to trade against.
    """
    for i in range(1, levels + 1):
        book.add_limit_order(Side.BUY, to_tick(mid - TICK * i), qty)
        book.add_limit_order(Side.SELL, to_tick(mid + TICK * i), qty)


def ticks_from_touch(book: LimitOrderBook, order) -> int:
    """How many ticks an order sits behind the best price on its own side."""
    best = book.best_bid() if order.side is Side.BUY else book.best_ask()
    if best is None:
        return 0
    return int(round(abs(order.price - best) / TICK))


def event_mix(p_cancel: float | None = None) -> tuple[float, float, float]:
    """The (limit, market, cancel) shares of events at a given cancel rate.

    None is the flow every section was measured on: 60/25/15. Any other
    cancel share takes its events from the limit and market shares in their
    original 60:25 proportion, so the book is the same market with more (or
    fewer) of its messages being cancels, rather than a market whose makers
    and takers have changed their relative weight too. At p_cancel = 0.45
    the mix is 39/16/45. The numbers are exact at the flow's own rate, so a
    caller passing P_CANCEL gets the same thresholds as a caller passing
    nothing.
    """
    if p_cancel is None or p_cancel == P_CANCEL:
        return P_LIMIT, P_MARKET, P_CANCEL
    if not 0.0 <= p_cancel < 1.0:
        raise ValueError(f"p_cancel must be in [0, 1), got {p_cancel}")
    scale = (1.0 - p_cancel) / (P_LIMIT + P_MARKET)
    return P_LIMIT * scale, P_MARKET * scale, p_cancel


def replace_price(book: LimitOrderBook, order) -> float:
    """Where a cancelled order is re-posted: one tick toward the touch.

    A buy at 99.97 comes back at 99.98. The re-post never crosses the spread
    - a buy already one tick under the best ask comes back at its own price,
    behind everyone who was queued there, which is what a cancel-replace at
    the touch costs in a one-tick market: the price is the same and the
    place in line is gone.
    """
    if order.side is Side.BUY:
        target = to_tick(order.price + TICK)
        ask = book.best_ask()
        if ask is not None and target >= ask:
            target = to_tick(ask - TICK)
    else:
        target = to_tick(order.price - TICK)
        bid = book.best_bid()
        if bid is not None and target <= bid:
            target = to_tick(bid + TICK)
    return target


def simulate(book: LimitOrderBook, n_events: int = 5000, seed: int = 0,
             hook=None, protected_ids=(), cancel_focus: float = 1.0,
             max_tries: int = 200, p_cancel: float | None = None,
             clean_stale: bool = False, p_replace: float = 0.0) -> dict:
    """Push random events through the book and record what happens.

    Returns {'mids', 'spreads', 'n_trades', 'volume', 'impacts'} where `impacts`
    holds (market order size, absolute mid move) pairs — enough to measure price
    impact against order size afterwards.

    hook, if given, is called as hook(event_index, book, trades) after every
    event, trades being whatever that event printed. It exists so an experiment
    can watch one specific order's fate without a second copy of the event
    generator living somewhere else in the repo — the flow these numbers
    describe has to be the same flow, or the comparison is to a different
    market. queue_position.py is the caller.

    protected_ids are order ids the random cancel stream will not touch. A
    participant studying its own resting order does not want that order pulled
    out from under it by an agent that picked an id at random; real cancels come
    from the order's own owner. Note what this does NOT model: a real queue also
    shrinks because people ahead of you cancel, and holding those in place makes
    every fill probability measured this way a lower bound.

    cancel_focus decides where a cancel lands. At 1.0 (the flow every section
    before 10 was measured on) the cancelled order is drawn uniformly from
    everything live, so a hundred orders at the touch get a hundred orders'
    share of the cancels. Below 1.0 the odds of being the one cancelled fall
    by that factor with every tick an order sits behind its own side's best:
    at 0.5 an order one tick back is half as likely to be pulled as one at the
    touch, two ticks back a quarter. That is the shape of real cancel flow,
    where most cancels are quotes being repositioned rather than changed
    minds, and section 9 found its absence was the whole reason the queue in
    front of an order never melted.

    The focused draw is by rejection: the uniform candidate is drawn from the
    main stream exactly as before, then kept with probability focus**ticks,
    and every retry comes from a second generator. So the main stream is
    consumed identically whatever the focus, and two runs with the same seed
    see the same arrivals, the same market orders and the same cancels-as-
    events, differing only in which resting order each cancel lands on. That
    is what lets section 10 pair a held queue against a melting one under the
    focused flow the way section 9 did under the uniform one. max_tries caps
    the retries, so an order twenty ticks back is still cancelled now and then
    rather than never.

    p_cancel changes how many events are cancels (see event_mix()). It is
    the dial section 10 said was missing: the focus is a shape, and a real
    busy touch has the shape *and* ten cancels per trade. None keeps the
    flow every earlier section was measured on.

    clean_stale keeps the pool a cancel draws from to orders that are still
    live. Left False, an order that trades away stays in the list until a
    cancel happens to draw it, so over a long run most cancel events land
    on a filled order and do nothing - about two thirds of them by the end
    of a 20,000-event warm-up, which puts the live cancel rate near 5% of
    events against the nominal 15%. That is the flow sections 1-10 were run
    on, and it is what the default reproduces. With True, a filled order
    leaves the list the moment it fills, so every cancel event reaches a
    live order and the nominal rate is the live rate. The two share their
    random stream event for event; only the pool a cancel draws from
    differs. Section 11 measures what the stylized facts do under it.

    p_replace is the share of live cancels that are re-posts rather than
    removals. A real cancel is mostly a quote being moved, and section 11
    found that without that this flow can have a busy touch or a deep book
    but not both: every cancel takes an order out for good. With p_replace
    above zero, a cancelled order comes straight back one tick nearer the
    touch (replace_price()) with its remaining size, at the back of that
    level's queue, never crossing the spread. It is a new order to the book
    and to the cancel pool, so it can be moved again later. The draw that
    decides whether a cancel is a re-post comes from its own generator, as
    the focus's retries do, so the main stream is consumed identically and
    a run with and one without replacement see the same events in the same
    order. At 0.0, the default, nothing is re-posted and sections 1-11
    reproduce. Section 12 measures what the re-posts do.

    The result also counts cancel_events and live_cancels, the latter being
    the cancels that reached an order still in the book, and replaced, the
    live cancels that were re-posted.
    """
    rng = np.random.default_rng(seed)
    p_limit, p_market, _ = event_mix(p_cancel)
    p_market_cum = p_limit + p_market
    picker = np.random.default_rng(seed + 104_729) if cancel_focus < 1.0 else None
    if not 0.0 <= p_replace <= 1.0:
        raise ValueError(f"p_replace must be in [0, 1], got {p_replace}")
    replacer = np.random.default_rng(seed + 1_299_709) if p_replace > 0.0 else None
    protected = set(protected_ids)

    mids: list[float] = []
    spreads: list[float] = []
    impacts: list[tuple[int, float]] = []
    n_trades = 0
    volume = 0

    live_ids: list[int] = [i for i in book._by_id if i not in protected]
    # id -> slot in live_ids, kept only when the list is being cleaned, so the
    # default path is the same code it always was
    slot: dict[int, int] = ({i: k for k, i in enumerate(live_ids)}
                            if clean_stale else {})
    last_mid = book.mid_price() or 100.0
    cancel_events = 0
    live_cancels = 0
    replaced = 0

    def drop(idx: int) -> None:
        """Swap-remove live_ids[idx], keeping the slot map in step."""
        last = live_ids[-1]
        gone = live_ids[idx]
        live_ids[idx] = last
        live_ids.pop()
        if clean_stale:
            slot.pop(gone, None)
            if idx < len(live_ids):
                slot[last] = idx

    for _i in range(n_events):
        roll = rng.random()
        mid = book.mid_price() or last_mid

        if roll < p_limit:
            side = Side.BUY if rng.random() < 0.5 else Side.SELL
            offset = abs(rng.normal(0, OFFSET_TICKS)) * TICK
            passive = rng.random() < P_PASSIVE

            # Passive orders sit behind the mid; aggressive ones reach across it.
            # The aggressive minority is what makes limit orders trade at all,
            # and it is why the spread does not simply widen forever.
            if side is Side.BUY:
                price = mid - offset if passive else mid + offset
            else:
                price = mid + offset if passive else mid - offset

            qty = int(rng.integers(*LIMIT_QTY))
            oid, trades = book.add_limit_order(side, to_tick(price), qty)
            if oid in book._by_id:
                if clean_stale:
                    slot[oid] = len(live_ids)
                live_ids.append(oid)

        elif roll < p_market_cum:
            side = Side.BUY if rng.random() < 0.5 else Side.SELL
            qty = int(rng.integers(*MARKET_QTY))
            before = book.mid_price()
            trades = book.market_order(side, qty)
            after = book.mid_price()
            if before is not None and after is not None:
                impacts.append((qty, abs(after - before)))

        else:
            trades = []
            cancel_events += 1
            if live_ids:
                idx = int(rng.integers(0, len(live_ids)))
                if picker is not None and live_ids[idx] in book._by_id:
                    # The first draw decides whether this cancel reaches a
                    # live order or races a fill that already happened, as it
                    # does in the uniform stream (over a long run most do:
                    # the list is only cleaned when a stale id is drawn).
                    # Only a live cancel is moved, and only to another live
                    # order. The retries leave the list alone, so stale ids
                    # keep leaving it at the uniform rate and the focus
                    # reshapes where the live cancels land, not how many
                    # there are.
                    for _try in range(max_tries):
                        order = book._by_id.get(live_ids[idx])
                        if (order is not None and picker.random()
                                < cancel_focus ** ticks_from_touch(book, order)):
                            break
                        idx = int(picker.integers(0, len(live_ids)))
                # Stale ids are left in the list on purpose: cancel() returning
                # False for an already-filled order is exactly what a real
                # gateway sees when a cancel races a fill.
                gone = book._by_id.get(live_ids[idx])
                if book.cancel(live_ids[idx]):
                    live_cancels += 1
                drop(idx)
                if gone is not None and replacer is not None \
                        and replacer.random() < p_replace:
                    # the same shares, one tick nearer the touch, at the
                    # back of the line; it rests, so it prints nothing
                    new_id, _ = book.add_limit_order(
                        gone.side, replace_price(book, gone), gone.quantity,
                        participant_id=gone.participant_id)
                    replaced += 1
                    if clean_stale:
                        slot[new_id] = len(live_ids)
                    live_ids.append(new_id)

        if clean_stale:
            for t in trades:
                k = slot.get(t.maker_id)
                if k is not None and t.maker_id not in book._by_id:
                    drop(k)

        n_trades += len(trades)
        volume += sum(t.quantity for t in trades)

        current_mid, current_spread = book.mid_price(), book.spread()
        if current_mid is not None:
            mids.append(current_mid)
            spreads.append(current_spread)
            last_mid = current_mid

        if hook is not None:
            hook(_i, book, trades)

    return {"mids": mids, "spreads": spreads, "n_trades": n_trades,
            "volume": volume, "impacts": impacts,
            "cancel_events": cancel_events, "live_cancels": live_cancels,
            "replaced": replaced}


def impact_exponent(impacts: list[tuple[int, float]],
                    buckets=(0, 50, 100, 150, 200)) -> float:
    """Power-law fit impact ~ size^b from (order size, |mid move|) pairs.

    b < 1 is concave (sublinear) impact - the stylized fact in RESULTS.md
    section 3. Bucketing before the log-log fit matches what run_simulation.py
    reports, so this is the same number, just made reusable for a test.
    """
    import numpy as np
    import pandas as pd

    df = pd.DataFrame(impacts, columns=["qty", "impact"])
    df["bucket"] = pd.cut(df["qty"], buckets)
    table = df.groupby("bucket", observed=True)["impact"].mean()
    x = np.log(np.array([b.mid for b in table.index], dtype=float))
    y = np.log(table.values)
    slope, _ = np.polyfit(x, y, 1)
    return float(slope)


def hurst_exponent(mids: list[float],
                   horizons=(1, 2, 4, 8, 16, 32, 64, 128)) -> float:
    """Fit var(mid[t+k] - mid[t]) ~ k^(2H) across horizons k.

    H = 0.5 is a pure random walk, H < 0.5 is mean-reverting (sub-diffusive)
    - the stylized fact in RESULTS.md section 4.
    """
    import numpy as np

    m = np.asarray(mids, dtype=float)
    var1 = np.var(m[1:] - m[:-1])
    ratios = [np.var(m[k:] - m[:-k]) / var1 for k in horizons]
    slope, _ = np.polyfit(np.log(horizons), np.log(ratios), 1)
    return float(slope / 2)
