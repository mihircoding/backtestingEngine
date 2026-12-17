"""What the assumed fill was worth, measured against the book that prints it.

Usage:  python fill_realism.py [--quick] [--section N ...]
Verify with:  pytest tests/test_fill_realism.py

Section 11 of notes/backtester.md put a capacity number on this strategy by
charging square-root market impact on every slice. The number is only as good
as the impact law behind it, and that law has a constant nobody publishes -
`impact_coef`, defaulting to 1.0 because 1.0 is a round number.

This repo contains a matching engine. So rather than defend the constant, send
the orders to the engine and read the fills off it: src/book_execution.py
builds a book from the bar's volume, walks it, and reports the volume-weighted
price of the resting orders the order actually consumed. Cost becomes a
consequence of depth rather than a parameter.

Three questions, in the order they have to be asked.

1. WHERE DO THE MODELS DISAGREE? Not "is the formula wrong" - the formula is
   wrong in both directions and the sizes at which it is wrong each way are
   the useful output. A flat 2 bps on a $450 stock is 18 ticks. An order the
   touch absorbs pays 1. So the flat model overcharges small orders by more
   than an order of magnitude, and the crossover - the order size at which the
   book starts costing more than the formula charges - is a share of daily
   volume that can be quoted.

2. DOES IT CHANGE THE CAPACITY ANSWER? The honest form of this question is
   not "which Sharpe is right" but "does the conclusion move". Section 11 said
   the strategy dies somewhere between $5bn and $20bn. If a different fill
   model moves that by a factor of two the capacity number was never worth
   quoting to one significant figure.

3. HOW MUCH OF THE ANSWER IS THE FREE PARAMETER? `depth_frac` is swept across
   two orders of magnitude rather than defended, because the claim being made
   is that depth is a better place to put an assumption than basis points
   are - not that this particular depth is right.

Fees are charged separately at the end. Every order the book handler sends is
a taker, so a maker-taker venue bills 3 mils a share on all of it, and a
strategy that trades its whole book twice a year pays that twice. The fee
study in notes/exchange.md has the general version; this is just the bill for
this strategy.
"""

from __future__ import annotations

import argparse
import json
import os

import numpy as np
import pandas as pd

from exchange.fees import MAKER_TAKER
from exchange.order import TICK
from src.book_execution import (PERSISTENCE, RECOVERY, SHAPE, VOL_ELASTICITY,
                                VOL_WINDOW, BookExecutionHandler)
from src.data_handler import HistoricalDataHandler
from src.events import OrderEvent
from src.execution import (NextBarOpenExecutionHandler,
                           ParticipationLimitedExecutionHandler)
from src.strategy import (MovingAverageCrossLongShortStrategy,
                          MovingAverageCrossStrategy)
from run_backtest import (TRADING_DAYS, fetch_opens, fetch_prices, fetch_volumes, run,
                          stats)

SYMBOL = "SPY"
START, END = "2015-01-01", "2024-12-31"
AUMS = (1e8, 1e9, 5e9, 2e10, 1e11)
DEPTH_FRACS = (0.0002, 0.0005, 0.002, 0.005, 0.02)
# 0 is the flat book this handler shipped with first. 2.0 is harder than any
# real book; it is in the sweep to show the effect saturating rather than as a
# candidate setting.
SHAPES = (0.0, 0.25, 0.5, 1.0, 2.0)
SIZE_FRACS = (0.0001, 0.001, 0.003, 0.01, 0.03, 0.10, 0.30)
# Where the depth profile turns over, in levels. None is the ramp the handler
# ships with; 20 puts the peak ten levels out and empties the far book. The
# sweep exists to show how much the crossover depends on a parameter nothing
# in this repository can observe, not to pick one.
DECAYS = (None, 80.0, 40.0, 20.0)
# How much of a slice's displacement the next bar's book still carries. 0 is
# the memoryless book every section before 5 used; 1 carries all of it, which
# is past any published estimate and is in the sweep as the ceiling.
PERSISTENCES = (0.0, 0.33, 0.67, 1.0)
# Half-life of the carried displacement, in bars. None is Almgren's permanent
# impact, which the round trip gets back; 5 bars is a book that heals in a
# week, which it does not; 20 is a month, in between.
RECOVERIES = (None, 5.0, 20.0)
# 0 is the constant-depth book. 1.0 is the shipped default and the textbook
# relationship; 2.0 is past anything measured and is there to show the effect
# growing smoothly rather than as a candidate setting.
ELASTICITIES = (0.0, 0.5, 1.0, 2.0)
# Whole orders as multiples of a day's volume, for section 6. Up to 0.1 fits
# in one bar at 10% participation; 3.0 is thirty slices, which is the $5bn
# position from section 2 being built.
METAORDER_FRACS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 3.0)
OUT = "results/fill_realism.json"


# ---------- 1. where the two cost models disagree ----------

def _level_sizes(depth_frac: float, volume: float, levels: int,
                 shape: float, decay: float | None = None) -> np.ndarray:
    """Resting shares at each level, nearest the touch first.

    The weights come from BookExecutionHandler rather than being written out
    again here. Two copies of the profile is exactly the kind of duplication
    that lets a study agree with a handler while both drift from what was
    intended, and the profile is the thing under test.
    """
    flat = depth_frac * volume
    w = BookExecutionHandler._depth_weights(levels, shape, decay)
    return np.maximum((flat * w).astype(int), 1)


def cost_curves(price: float, volume: float, depth_frac: float = 0.002,
                levels: int = 200, slippage_bps: float = 2.0,
                size_fracs=SIZE_FRACS, shape: float = SHAPE,
                decay: float | None = None) -> list[dict]:
    """Cost per share of one order, under each model, at rising order sizes.

    The book cost is computed by actually walking the levels rather than by a
    closed form, because a closed form would be a second implementation of the
    thing under test and the two could agree while both being wrong. That
    matters more now than it did with a flat book: with a profile there is no
    tidy closed form to be tempted by.

    Returns one row per size, with cost in basis points of the price so the
    models are in the same units as the slippage parameter they replace.
    """
    rows = []
    sizes = _level_sizes(depth_frac, volume, levels, shape, decay)
    capacity = int(sizes.sum())

    for frac in size_fracs:
        shares = max(int(frac * volume), 1)
        filled = min(shares, capacity)
        if filled == 0:
            continue

        # Walk out from the touch, taking what each level holds.
        left, cost, walked = filled, 0.0, 0
        for i, available in enumerate(sizes, start=1):
            take = min(left, int(available))
            if take <= 0:
                break
            cost += TICK * i * take
            left -= take
            walked = i
            if left == 0:
                break
        book_bps = (cost / filled) / price * 10_000

        # Square-root impact, as execution.py charges it, at this rate.
        rate = shares / volume
        sqrt_bps = slippage_bps + _daily_vol_bps() * np.sqrt(rate)

        rows.append({
            "size_frac": frac, "shares": shares,
            "levels_walked": walked,
            "filled_frac": filled / shares,
            "flat_bps": slippage_bps,
            "book_bps": book_bps,
            "sqrt_bps": sqrt_bps,
        })
    return rows


def crossover_by_shape(price: float, volume: float, depth_frac: float = 0.002,
                       levels: int = 200, shapes=SHAPES) -> list[dict]:
    """How far the crossover moves when the book is shaped rather than flat.

    The crossover is the order size at which walking the book costs more than
    the flat 2 bps the engine charges by default, so it is the size above
    which the old assumption flatters the strategy. Shaping the book can only
    move it one way - down - because every positive shape lowers cumulative
    depth. The question this answers is how far down, which is the difference
    between a correction worth quoting and one worth a footnote.

    A finer size grid than SIZE_FRACS is used, because interpolating a
    crossover between 1% and 3% of a day's volume reports the grid as much as
    the book.
    """
    grid = tuple(float(x) for x in np.geomspace(1e-5, 0.5, 120))
    rows = []
    for shape in shapes:
        curve = cost_curves(price, volume, depth_frac=depth_frac, levels=levels,
                            size_fracs=grid, shape=shape)
        cross = crossover(curve)
        sizes = _level_sizes(depth_frac, volume, levels, shape)
        rows.append({
            "shape": shape,
            "crossover_frac": cross,
            "crossover_shares": None if cross is None else int(cross * volume),
            "crossover_notional": None if cross is None else cross * volume * price,
            "touch_shares": int(sizes[0]),
            "capacity_shares": int(sizes.sum()),
        })
    return rows


def crossover_by_decay(price: float, volume: float, depth_frac: float = 0.002,
                       levels: int = 200, shape: float = SHAPE,
                       decays=DECAYS, size_fracs=SIZE_FRACS) -> list[dict]:
    """How far the crossover moves when the far book is allowed to thin out.

    The ramp profile has its heaviest level at the far edge of the book, which
    is the right shape at the touch and the wrong one everywhere behind it -
    nobody rests size two dollars from a one-cent market. Letting the profile
    decay past a peak fixes that, and this measures what fixing it does to
    the number the first section quotes.

    It does a lot, and in the direction `shape` was expected to go and could
    not. Holding the total fixed, moving size out of the tail and into the
    middle raises cumulative depth at every level a mid-sized order reaches,
    so large orders get cheaper - cheaper than the flat book, past a point.
    The crossover climbs with it. Which means the crossover is a function of
    a parameter this repository has no data to pin, and the sweep is here as
    the error bar on it rather than as a search for the right value.
    """
    rows = []
    for decay in decays:
        grid = tuple(float(x) for x in np.geomspace(1e-5, 0.5, 120))
        curve = cost_curves(price, volume, depth_frac=depth_frac, levels=levels,
                            size_fracs=grid, shape=shape, decay=decay)
        coarse = cost_curves(price, volume, depth_frac=depth_frac,
                             levels=levels, size_fracs=size_fracs, shape=shape,
                             decay=decay)
        cross = crossover(curve)
        w = BookExecutionHandler._depth_weights(levels, shape, decay)
        cumulative = np.cumsum(w) / w.sum()
        rows.append({
            "decay": decay,
            "peak_level": int(np.argmax(w)) + 1,
            "touch_multiple": float(w[0]),
            "half_depth_level": int(np.searchsorted(cumulative, 0.5)) + 1,
            "far_level_multiple": float(w[-1]),
            "crossover_frac": cross,
            "crossover_notional": None if cross is None else cross * volume * price,
            "cost_bps": {f"{r['size_frac']:g}": r["book_bps"] for r in coarse},
        })
    return rows


def _daily_vol_bps(sigma: float = 0.011) -> float:
    """SPY's daily volatility over this window, in basis points.

    Hard-coded rather than estimated because this function exists only to put
    the square-root law on the same axes as the other two, and re-deriving it
    per call would make the comparison depend on which slice of history the
    caller happened to pass. 110 bps a day is SPY 2015-2024; cost_curves()
    reports the number it used.
    """
    return sigma * 10_000


def crossover(rows: list[dict]) -> float | None:
    """The order size, as a share of daily volume, where the book overtakes
    the flat charge. Linear interpolation between the bracketing rows.

    None when the book is cheaper at every size tested, which happens for a
    deep enough book and is a real answer rather than a missing one.
    """
    for lo, hi in zip(rows, rows[1:]):
        if lo["book_bps"] <= lo["flat_bps"] < hi["book_bps"]:
            span = hi["book_bps"] - lo["book_bps"]
            if span <= 0:
                return lo["size_frac"]
            w = (lo["flat_bps"] - lo["book_bps"]) / span
            return lo["size_frac"] + w * (hi["size_frac"] - lo["size_frac"])
    return None


# ---------- 1c. the book is not the same depth every day ----------

def depth_multipliers(prices, symbol: str = SYMBOL,
                      vol_elasticity: float = VOL_ELASTICITY,
                      vol_window: int = VOL_WINDOW) -> np.ndarray:
    """The depth multiplier the handler would apply on every bar in the sample.

    Built by stepping a data handler through the series and asking the
    execution handler the same question it asks itself, rather than
    recomputing the formula here. A second implementation of the thing under
    test is how a study ends up agreeing with a handler while both drift from
    what was meant - the same reason _level_sizes() borrows the depth profile.

    Bars before the estimator has enough history return 1.0, which is what the
    handler does with them too.
    """
    data = HistoricalDataHandler(prices)
    handler = BookExecutionHandler(data, vol_elasticity=vol_elasticity,
                                   vol_window=vol_window)
    out = []
    while data.has_more():
        data.next_bar()
        out.append(handler._trailing_vol(symbol)[0])
    return np.array(out, dtype=float)


def _weighted(values: list[float], weights: list[int]) -> float:
    """Share-weighted mean, ignoring entries the estimator could not score.

    Share-weighted rather than slice-weighted throughout, because a cost is a
    cost per share and a hundred-share slice should not count as much as a
    hundred-thousand-share one.
    """
    v = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    ok = ~np.isnan(v)
    if not ok.any() or w[ok].sum() == 0:
        return float("nan")
    return float((v[ok] * w[ok]).sum() / w[ok].sum())


def _execution_summary(equity) -> dict:
    """Cost and conditions of the fills one run printed."""
    ex = equity.attrs["execution"]
    return {
        **stats(equity),
        "slices": ex.slices,
        "cost_bps": _weighted(ex.slice_cost_bps, ex.slice_shares),
        "vol_percentile": _weighted(ex.slice_vol_pct, ex.slice_shares),
        "multiplier": _weighted(ex.slice_multiplier, ex.slice_shares),
        "mean_levels_walked": (float(np.mean(ex.levels_walked))
                               if ex.levels_walked else 0.0),
        "deployed": ex.unfilled_shares,
    }


def vol_elasticity_study(prices, opens, volumes, aum: float = 1e9,
                         elasticities=ELASTICITIES, participation: float = 0.10,
                         depth_frac: float = 0.002, **kwargs) -> dict:
    """What it costs this strategy that depth is not the same every day.

    Sections 1 and 1b fixed WHERE the liquidity sits. This one fixes WHEN it is
    there. Depth and volatility move against each other - a maker quoting a
    fixed amount of risk rather than a fixed number of shares shows less size
    when the price is moving around more - so the constant-depth book quotes an
    average day's liquidity on every day, including the ones nobody wanted to
    quote into.

    Unlike `shape`, this knob is not one-sided: a quiet bar now gets a DEEPER
    book than before and an order placed on one fills cheaper. So whether it
    helps or hurts depends entirely on when the strategy trades, and that is a
    measurement rather than a property of the model. Hence the three numbers
    this returns together:

      - `unconditional_multiplier`: the average multiplier across every bar in
        the sample. Near 1 means the sample as a whole has not been quietly
        made thinner, so any cost difference is about timing.
      - `multiplier` in each row: the SHARE-WEIGHTED average on the bars this
        strategy actually traded. The gap between the two is the finding.
      - `level_matched`: a constant-depth book scaled down to that same
        share-weighted average. It separates trading on thinner days (which
        this run reproduces) from the dispersion around it (which it does not),
        because cost is convex in depth and the two are easy to conflate.
    """
    first_price = float(prices.iloc[0, 0])
    shares = max(int(aum / first_price), 1)

    def go(**execution_kwargs) -> dict:
        equity = run(prices, MovingAverageCrossStrategy, trade_size=shares,
                     initial_cash=aum, opens=opens, volumes=volumes,
                     execution_cls=BookExecutionHandler,
                     execution_kwargs={"participation": participation,
                                       "depth_frac": depth_frac,
                                       **execution_kwargs}, **kwargs)
        return _execution_summary(equity)

    rows = [{"elasticity": e, **go(vol_elasticity=e)} for e in elasticities]

    shipped = next((r for r in rows if r["elasticity"] == VOL_ELASTICITY), None)
    level_matched = None
    if shipped is not None and not np.isnan(shipped["multiplier"]):
        level_matched = {
            **go(vol_elasticity=0.0,
                 depth_frac=depth_frac * shipped["multiplier"]),
            # After the spread, not before: the run's own summary carries a
            # `multiplier` of 1.0 (it is a constant-depth run) and would
            # otherwise overwrite the level it was matched to.
            "matched_to": shipped["multiplier"],
        }

    all_bars = depth_multipliers(prices)
    return {
        "aum": aum,
        "vol_window": VOL_WINDOW,
        "rows": rows,
        "level_matched": level_matched,
        "unconditional_multiplier": float(all_bars.mean()),
        "unconditional_median": float(np.median(all_bars)),
    }


# ---------- 2. does the capacity answer move ----------

def capacity_under_both(prices, opens, volumes, aums=AUMS,
                        participation: float = 0.10,
                        depth_frac: float = 0.002, **kwargs) -> list[dict]:
    """The same strategy, the same AUM ladder, two fill models.

    The configuration is section 11's, deliberately: fully invested when long,
    10% participation, same windows. Only the handler changes, so a difference
    between the columns is a difference between fill models and nothing else.
    """
    first_price = float(prices.iloc[0, 0])
    median_notional = float((volumes.iloc[:, 0] * prices.iloc[:, 0]).median())

    def shares_for(aum: float) -> int:
        return max(int(aum / first_price), 1)

    base = run(prices, MovingAverageCrossStrategy, trade_size=shares_for(1e6),
               initial_cash=1e6, opens=opens,
               execution_cls=NextBarOpenExecutionHandler, **kwargs)
    rows = [{"aum": None, **stats(base), "model": "no liquidity limit"}]

    for aum in aums:
        sqrt_eq = run(prices, MovingAverageCrossStrategy,
                      trade_size=shares_for(aum), initial_cash=aum,
                      opens=opens, volumes=volumes,
                      execution_cls=ParticipationLimitedExecutionHandler,
                      execution_kwargs={"participation": participation},
                      **kwargs)
        book_eq = run(prices, MovingAverageCrossStrategy,
                      trade_size=shares_for(aum), initial_cash=aum,
                      opens=opens, volumes=volumes,
                      execution_cls=BookExecutionHandler,
                      execution_kwargs={"participation": participation,
                                        "depth_frac": depth_frac},
                      **kwargs)
        sqrt_ex, book_ex = sqrt_eq.attrs["execution"], book_eq.attrs["execution"]
        rows.append({
            "aum": aum,
            "position_in_days": aum / median_notional,
            "sqrt": stats(sqrt_eq),
            "book": stats(book_eq),
            "sqrt_stranded": sqrt_ex.unfilled_shares * first_price,
            "book_stranded": book_ex.unfilled_shares * first_price,
            "sqrt_slices": sqrt_ex.slices,
            "book_slices": book_ex.slices,
            "book_exhausted": book_ex.exhausted_slices,
            "mean_levels_walked": (float(np.mean(book_ex.levels_walked))
                                   if book_ex.levels_walked else 0.0),
            # The share of the intended book that ever got into the market.
            # Without this column the two Sharpe columns are uninterpretable
            # above a few billion - see dies_between() for why.
            "sqrt_deployed": 1.0 - sqrt_ex.unfilled_shares * first_price / aum,
            "book_deployed": 1.0 - book_ex.unfilled_shares * first_price / aum,
        })
    return rows


def interpretable_to(rows: list[dict], key: str,
                     floor: float = 0.90) -> float | None:
    """The largest AUM at which most of the book actually reached the market.

    This exists because of a flaw in how section 11 asked the capacity
    question, which only shows up once two fill models are run side by side.

    The obvious reading of a capacity ladder is "find where Sharpe falls over".
    On this ladder Sharpe does not fall over - it falls to 0.44 at $5bn and
    then RISES, to 0.68 and 0.78, under both fill models. That is not capacity
    improving with size. It is the participation cap refusing to fill the
    order: at $100bn, 98% of the intended book never gets into the market, so
    the equity curve is 98% idle cash, the denominator of the Sharpe ratio
    collapses, and the statistic starts describing a cash pile instead of a
    strategy.

    So the ladder is only readable up to the point where the book is actually
    deployed, and `floor` is where that line gets drawn. Past it the honest
    answer is not a Sharpe at all - it is the deployed fraction, which is the
    capacity number the study was reaching for in the first place.
    """
    best = None
    for row in rows:
        if row["aum"] is None:
            continue
        if row[f"{key}_deployed"] >= floor:
            best = row["aum"]
    return best


# ---------- 3. the free parameter ----------

def depth_sweep(prices, opens, volumes, aum: float = 5e9,
                depth_fracs=DEPTH_FRACS, participation: float = 0.10,
                **kwargs) -> list[dict]:
    """One AUM level, the book's depth swept over two orders of magnitude.

    If the capacity conclusion only survives at one depth it is a conclusion
    about the depth. The point of the sweep is to say which it is.
    """
    first_price = float(prices.iloc[0, 0])
    shares = max(int(aum / first_price), 1)
    rows = []
    for frac in depth_fracs:
        equity = run(prices, MovingAverageCrossStrategy, trade_size=shares,
                     initial_cash=aum, opens=opens, volumes=volumes,
                     execution_cls=BookExecutionHandler,
                     execution_kwargs={"participation": participation,
                                       "depth_frac": frac}, **kwargs)
        ex = equity.attrs["execution"]
        rows.append({
            "depth_frac": frac,
            "shares_at_touch": int(frac * float(volumes.iloc[:, 0].median())),
            **stats(equity),
            "mean_levels_walked": (float(np.mean(ex.levels_walked))
                                   if ex.levels_walked else 0.0),
            "stranded": ex.unfilled_shares * first_price,
        })
    return rows


# ---------- 4. the venue's cut ----------

def fee_bill(prices, opens, volumes, aum: float = 1e9,
             participation: float = 0.10, **kwargs) -> dict:
    """What a maker-taker venue charges this strategy for crossing every time.

    Every order the book handler sends is a market order, so there is no
    rebate to net against the charge - which is the part of the fee study that
    applies to a trend follower and the reason it is worth a line here.
    """
    first_price = float(prices.iloc[0, 0])
    shares = max(int(aum / first_price), 1)
    out = {}
    for name, schedule in (("no fees", None), ("maker-taker", MAKER_TAKER)):
        kw = {"participation": participation, "depth_frac": 0.002}
        if schedule is not None:
            kw["fees"] = schedule
        equity = run(prices, MovingAverageCrossStrategy, trade_size=shares,
                     initial_cash=aum, opens=opens, volumes=volumes,
                     execution_cls=BookExecutionHandler,
                     execution_kwargs=kw, **kwargs)
        ex = equity.attrs["execution"]
        out[name] = {**stats(equity), "fee_paid": ex.fee_paid}
    return out


# ---------- 5. what the book remembers ----------

def memory_sweep(prices, opens, volumes, aums=(1e9, 5e9),
                 persistences=PERSISTENCES, recoveries=RECOVERIES,
                 participation: float = 0.10, depth_frac: float = 0.002,
                 **kwargs) -> list[dict]:
    """The sliced order, charged for its own earlier slices.

    Every section above rebuilds the book from scratch each bar, so a slice
    that walked twenty levels on Monday finds them all refilled at Monday's
    prices on Tuesday. That is a model with no permanent impact, and it is
    the one thing the square-root formula in execution.py has that the book
    did not - which makes it the obvious candidate for why section 2 found
    the book Sharpe ABOVE the formula's at every AUM.

    `persistence` is the share of each slice's displacement still in the mid
    at the next bar. Swept from 0 (the memoryless book every earlier table
    used) to 1 (the whole displacement carried, which is more than any
    empirical estimate), at the two AUM levels where slicing happens: $1bn
    is a few slices an order, $5bn is a position that takes weeks to build.
    `recovery` is the half-life of the carried displacement in bars; None is
    Almgren's permanent impact, which never decays.

    Each row reports the Sharpe, the share-weighted cost per slice, how much
    of that cost was the handler's own doing (the carried offset the slice
    started from), and the square-root model's Sharpe at the same AUM for
    reference. The question is whether some setting of this knob lands the
    book on the formula, and the answer is read off the table rather than
    fitted.
    """
    first_price = float(prices.iloc[0, 0])
    rows = []
    for aum in aums:
        shares = max(int(aum / first_price), 1)
        sqrt_eq = run(prices, MovingAverageCrossStrategy, trade_size=shares,
                      initial_cash=aum, opens=opens, volumes=volumes,
                      execution_cls=ParticipationLimitedExecutionHandler,
                      execution_kwargs={"participation": participation},
                      **kwargs)
        sqrt_sharpe = stats(sqrt_eq)["sharpe"]
        for recovery in recoveries:
            for persistence in persistences:
                if persistence == 0.0 and recovery is not None:
                    continue    # identical to the memoryless row
                equity = run(prices, MovingAverageCrossStrategy,
                             trade_size=shares, initial_cash=aum, opens=opens,
                             volumes=volumes, execution_cls=BookExecutionHandler,
                             execution_kwargs={"participation": participation,
                                               "depth_frac": depth_frac,
                                               "persistence": persistence,
                                               "recovery": recovery},
                             **kwargs)
                ex = equity.attrs["execution"]
                carried = _weighted(ex.slice_carried_bps, ex.slice_shares)
                rows.append({
                    "aum": aum,
                    "persistence": persistence,
                    "recovery": recovery,
                    **stats(equity),
                    "sqrt_sharpe": sqrt_sharpe,
                    "slices": ex.slices,
                    "cost_bps": _weighted(ex.slice_cost_bps, ex.slice_shares),
                    "carried_bps": carried,
                    "max_carried_bps": (float(np.max(np.abs(ex.slice_carried_bps)))
                                        if ex.slice_carried_bps else 0.0),
                    "max_delay_bars": ex.max_delay_bars,
                    "deployed": 1.0 - ex.unfilled_shares * first_price / aum,
                })
    return rows


def memory_closes_the_gap(rows: list[dict]) -> dict:
    """At each AUM and recovery, the smallest persistence whose Sharpe is at
    or below the square-root model's. None where even full persistence leaves
    the book above the formula. Keyed "<aum>/<recovery>" with the recovery
    spelled "never" for permanent impact."""
    out = {}
    for aum in sorted({r["aum"] for r in rows}):
        for recovery in sorted({r["recovery"] for r in rows},
                               key=lambda x: (x is not None, x or 0.0)):
            group = [r for r in rows if r["aum"] == aum and r["recovery"] == recovery]
            hit = [r for r in group if r["sharpe"] <= r["sqrt_sharpe"]]
            label = "never" if recovery is None else f"{recovery:g}"
            out[f"{aum:.0e}/{label}"] = (
                min(hit, key=lambda r: r["persistence"])["persistence"]
                if hit else None)
    return out


# ---------- 6. the square root was in the slice, not the order ----------

def metaorder_cost(price: float, volume: float, total_frac: float,
                   persistence: float = PERSISTENCE,
                   recovery: float | None = RECOVERY,
                   participation: float = 0.10, depth_frac: float = 0.002,
                   shape: float = SHAPE, levels: int = 200,
                   slippage_bps: float = 2.0) -> dict:
    """One order, worked to completion into a book that does not otherwise move.

    `total_frac` is the whole order as a multiple of a day's volume; at 10%
    participation an order of 0.3 days takes three bars and an order of three
    days takes thirty. The book is the handler's own, driven on a flat tape -
    the same open and the same volume every bar, no volatility - so that the
    only thing moving the price between slices is what the handler remembers
    of its own earlier slices. The number that comes out is implementation
    shortfall: the share-weighted fill against the mid the order arrived at,
    in basis points, which is the quantity the square-root law is a law
    about.

    Beside it, two formulas. `sqrt_slice_bps` is what execution.py charges for
    the same order: slippage plus sigma times the root of each SLICE's share
    of the bar, share-weighted across the slices. `sqrt_order_bps` is the law
    the handler is named after, sigma times the root of the whole ORDER's
    share of a day's volume (Almgren et al. 2005, Toth et al. 2011), with the
    same unit coefficient. The two agree only while the order fits in one
    slice; the point of the section is what happens after that.
    """
    shares = max(int(total_frac * volume), 1)
    cap = max(int(participation * volume), 1)
    bars = -(-shares // cap) + 4
    idx = pd.bdate_range("2023-01-02", periods=bars)
    flat = pd.DataFrame({SYMBOL: [price] * bars}, index=idx)
    data = HistoricalDataHandler(flat, opens=flat.copy(),
                                 volumes=pd.DataFrame({SYMBOL: [volume] * bars},
                                                      index=idx))
    ex = BookExecutionHandler(data, depth_frac=depth_frac, levels=levels,
                              participation=participation, shape=shape,
                              vol_elasticity=0.0, persistence=persistence,
                              recovery=recovery)
    data.next_bar()
    ex.execute(OrderEvent(time=data.current_time(), symbol=SYMBOL,
                          quantity=shares))
    fills = []
    while ex.working_quantity(SYMBOL) and data.has_more():
        data.next_bar()
        fills.extend(ex.pop_settled_fills(data.current_time()))
    ex.finalize()

    filled = sum(f.quantity for f in fills)
    avg = sum(f.fill_price * f.quantity for f in fills) / filled if filled else price
    sigma = _daily_vol_bps()
    slices = [cap] * (shares // cap) + ([shares % cap] if shares % cap else [])
    sqrt_slice = sum(q * (slippage_bps + sigma * np.sqrt(q / volume))
                     for q in slices) / shares
    return {
        "total_frac": total_frac, "shares": shares,
        "slices": len(fills), "filled_frac": filled / shares,
        "book_bps": (avg - price) / price * 10_000,
        "sqrt_slice_bps": sqrt_slice,
        "sqrt_order_bps": sigma * np.sqrt(total_frac),
    }


def metaorder_curves(price: float, volume: float,
                     persistences=PERSISTENCES, recoveries=RECOVERIES,
                     total_fracs=METAORDER_FRACS, **kwargs) -> list[dict]:
    """metaorder_cost at every size, for every memory setting in the sweep."""
    rows = []
    for recovery in recoveries:
        for persistence in persistences:
            if persistence == 0.0 and recovery is not None:
                continue
            for frac in total_fracs:
                rows.append({"persistence": persistence, "recovery": recovery,
                             **metaorder_cost(price, volume, frac,
                                              persistence=persistence,
                                              recovery=recovery, **kwargs)})
    return rows


def impact_exponent(sizes, costs) -> float:
    """Slope of log cost against log size: 0 is flat, 0.5 is the square-root
    law, 1 is linear. Least squares on the logs, so every point counts once
    whatever the spacing of the grid."""
    x = np.log(np.asarray(sizes, dtype=float))
    y = np.log(np.asarray(costs, dtype=float))
    x = x - x.mean()
    return float((x @ (y - y.mean())) / (x @ x))


def exponents_by_setting(rows: list[dict], participation: float = 0.10) -> list[dict]:
    """The impact exponent of each cost model, inside one slice and across many.

    Fitted separately on the orders that fit in a single bar and on the ones
    that have to be sliced, because the two regimes have different causes.
    Inside a bar the exponent is set by the depth profile - how fast
    cumulative depth grows as the order walks out. Across bars it is set by
    memory alone: a book that refills completely between slices charges
    every slice the same, so the exponent is zero whatever the profile.
    """
    out = []
    settings = []
    for r in rows:
        key = (r["persistence"], r["recovery"])
        if key not in settings:
            settings.append(key)
    for persistence, recovery in settings:
        group = [r for r in rows if (r["persistence"], r["recovery"])
                 == (persistence, recovery)]
        single = [r for r in group if r["total_frac"] <= participation]
        sliced = [r for r in group if r["total_frac"] >= participation]
        row = {"persistence": persistence, "recovery": recovery}
        for name in ("book_bps", "sqrt_slice_bps", "sqrt_order_bps"):
            row[f"{name}_single"] = impact_exponent(
                [r["total_frac"] for r in single], [r[name] for r in single])
            row[f"{name}_sliced"] = impact_exponent(
                [r["total_frac"] for r in sliced], [r[name] for r in sliced])
        # The law's coefficient this book implies: the geometric mean of
        # book cost over sigma * sqrt(size) across the sliced orders. The
        # literature puts it between a half and one.
        row["y_sliced"] = float(np.exp(np.mean(
            [np.log(r["book_bps"] / r["sqrt_order_bps"]) for r in sliced])))
        out.append(row)
    return out


def closest_to_square_root(exponents: list[dict]) -> dict:
    """The memory setting whose sliced-order exponent is nearest one half."""
    return min(exponents, key=lambda e: abs(e["book_bps_sliced"] - 0.5))


def print_metaorders(rows: list[dict], exponents: list[dict],
                     best: dict, participation: float = 0.10) -> None:
    print("\n6. THE SQUARE ROOT WAS IN THE SLICE, NOT THE ORDER   one order, "
          "worked to completion on a flat tape")
    print("   Cost is implementation shortfall in bps against the arrival "
          f"mid. '{'formula':>7}' is what execution.py charges")
    print("   for the same order; 'sqrt law' is sigma * sqrt(order / day's "
          "volume), which is what the formula is named after.")
    settings = [(e["persistence"], e["recovery"]) for e in exponents]
    fracs = sorted({r["total_frac"] for r in rows})
    head = " ".join(f"{f:>7.2f}" for f in fracs)
    print(f"\n{'persist':>8} {'recovery':>9} | {'days of volume:':>15} {head}")
    for persistence, recovery in settings:
        group = {r["total_frac"]: r for r in rows
                 if (r["persistence"], r["recovery"]) == (persistence, recovery)}
        rec = "never" if recovery is None else f"{recovery:.0f} bars"
        cells = " ".join(f"{group[f]['book_bps']:>7.1f}" for f in fracs)
        print(f"{persistence:>8.2f} {rec:>9} | {'book':>15} {cells}")
    first = {r["total_frac"]: r for r in rows
             if (r["persistence"], r["recovery"]) == settings[0]}
    print(f"{'':>8} {'':>9} | {'formula':>15} "
          + " ".join(f"{first[f]['sqrt_slice_bps']:>7.1f}" for f in fracs))
    print(f"{'':>8} {'':>9} | {'sqrt law':>15} "
          + " ".join(f"{first[f]['sqrt_order_bps']:>7.1f}" for f in fracs))

    print("\n   Impact exponent (slope of log cost on log size), orders that "
          "fit in one bar | orders that are sliced:")
    print(f"{'persist':>8} {'recovery':>9} {'book':>14} {'formula':>14} "
          f"{'sqrt law':>14} {'implied Y':>10}")
    for e in exponents:
        rec = "never" if e["recovery"] is None else f"{e['recovery']:.0f} bars"
        print(f"{e['persistence']:>8.2f} {rec:>9} "
              f"{e['book_bps_single']:>6.2f} | {e['book_bps_sliced']:>5.2f} "
              f"{e['sqrt_slice_bps_single']:>6.2f} | {e['sqrt_slice_bps_sliced']:>5.2f} "
              f"{e['sqrt_order_bps_single']:>6.2f} | {e['sqrt_order_bps_sliced']:>5.2f} "
              f"{e['y_sliced']:>10.2f}")
    rec = "never" if best["recovery"] is None else f"{best['recovery']:.0f} bars"
    print("\n   Nearest to the square-root law across sliced orders: "
          f"persistence {best['persistence']:.2f}, recovery {rec}, "
          f"exponent {best['book_bps_sliced']:.2f}, implied Y "
          f"{best['y_sliced']:.2f}.")


# ---------- 7. charge the order, not the slice ----------

LAW_COEF = 0.5          # Toth et al. (2011) put Y between a half and one
LAW_PERSISTENCE = 0.33  # the book setting section 6 found nearest the law
LAW_RECOVERY = None     # ... with permanent memory


def formula_metaorder_cost(price: float, volume: float, total_frac: float,
                           impact_on: str = "slice", impact_coef: float = 1.0,
                           participation: float = 0.10,
                           slippage_bps: float = 2.0,
                           sigma_bps: float | None = None) -> dict:
    """One order worked to completion by the formula handler on a flat tape.

    The same loop as metaorder_cost, with ParticipationLimitedExecutionHandler
    in place of the book, so the formula row of section 6 comes from the
    handler itself rather than from the arithmetic replica that section wrote
    beside it - which is the "two copies of the mechanism" objection the
    section ends on, now closed. The tape has no volatility, so the handler
    is given its sigma rather than estimating zero from the tape.
    """
    sigma = _daily_vol_bps() if sigma_bps is None else sigma_bps
    shares = max(int(total_frac * volume), 1)
    cap = max(int(participation * volume), 1)
    bars = -(-shares // cap) + 4
    idx = pd.bdate_range("2023-01-02", periods=bars)
    flat = pd.DataFrame({SYMBOL: [price] * bars}, index=idx)
    data = HistoricalDataHandler(flat, opens=flat.copy(),
                                 volumes=pd.DataFrame({SYMBOL: [volume] * bars},
                                                      index=idx))
    ex = ParticipationLimitedExecutionHandler(
        data, participation=participation, slippage_bps=slippage_bps,
        commission_per_share=0.0, impact_coef=impact_coef,
        impact_on=impact_on, sigma_bps=sigma)
    data.next_bar()
    ex.execute(OrderEvent(time=data.current_time(), symbol=SYMBOL,
                          quantity=shares))
    fills = []
    while ex.working_quantity(SYMBOL) and data.has_more():
        data.next_bar()
        fills.extend(ex.pop_settled_fills(data.current_time()))
    ex.finalize()
    filled = sum(f.quantity for f in fills)
    avg = sum(f.fill_price * f.quantity for f in fills) / filled if filled else price
    return {"impact_on": impact_on, "impact_coef": impact_coef,
            "total_frac": total_frac, "shares": shares, "slices": len(fills),
            "filled_frac": filled / shares,
            "bps": (avg - price) / price * 10_000}


def formula_curves(price: float, volume: float, total_fracs=METAORDER_FRACS,
                   law_coef: float = LAW_COEF, **kwargs) -> list[dict]:
    """The formula handler at every size, as coded and as the law."""
    rows = []
    for impact_on, coef in (("slice", 1.0), ("order", law_coef)):
        for frac in total_fracs:
            rows.append(formula_metaorder_cost(price, volume, frac,
                                               impact_on=impact_on,
                                               impact_coef=coef, **kwargs))
    return rows


def formula_exponents(rows: list[dict], participation: float = 0.10) -> list[dict]:
    """The impact exponent of each form of the formula, one bar | sliced."""
    out = []
    for impact_on in ("slice", "order"):
        group = [r for r in rows if r["impact_on"] == impact_on]
        single = [r for r in group if r["total_frac"] <= participation]
        sliced = [r for r in group if r["total_frac"] >= participation]
        out.append({
            "impact_on": impact_on,
            "impact_coef": group[0]["impact_coef"],
            "single": impact_exponent([r["total_frac"] for r in single],
                                      [r["bps"] for r in single]),
            "sliced": impact_exponent([r["total_frac"] for r in sliced],
                                      [r["bps"] for r in sliced]),
        })
    return out


def law_ladder(prices, opens, volumes, aums=AUMS, participation: float = 0.10,
               depth_frac: float = 0.002, law_coef: float = LAW_COEF,
               persistence: float = LAW_PERSISTENCE,
               recovery: float | None = LAW_RECOVERY, **kwargs) -> list[dict]:
    """Section 2's capacity ladder with three handlers that are now distinct.

    Section 6 ended on a prediction: once the formula charges the order
    rather than the slice, the book with a third of its displacement kept
    permanently - the setting whose exponent and coefficient matched the
    law - should land on it at every AUM, not at the one AUM where two
    curves with different exponents happened to cross. This runs the three
    side by side: the formula as coded (Y = 1 on the slice), the formula as
    the law (Y = law_coef on the order), and that book. Cost is the
    share-weighted charge per slice in bps against the bar's open.
    """
    first_price = float(prices.iloc[0, 0])
    rows = []
    for aum in aums:
        shares = max(int(aum / first_price), 1)
        common = dict(trade_size=shares, initial_cash=aum, opens=opens,
                      volumes=volumes, **kwargs)
        slice_eq = run(prices, MovingAverageCrossStrategy,
                       execution_cls=ParticipationLimitedExecutionHandler,
                       execution_kwargs={"participation": participation},
                       **common)
        order_eq = run(prices, MovingAverageCrossStrategy,
                       execution_cls=ParticipationLimitedExecutionHandler,
                       execution_kwargs={"participation": participation,
                                         "impact_on": "order",
                                         "impact_coef": law_coef},
                       **common)
        book_eq = run(prices, MovingAverageCrossStrategy,
                      execution_cls=BookExecutionHandler,
                      execution_kwargs={"participation": participation,
                                        "depth_frac": depth_frac,
                                        "persistence": persistence,
                                        "recovery": recovery},
                      **common)
        row = {"aum": aum}
        for name, eq in (("slice", slice_eq), ("order", order_eq), ("book", book_eq)):
            ex = eq.attrs["execution"]
            row[name] = {**stats(eq), "slices": ex.slices,
                         "cost_bps": _weighted(ex.slice_cost_bps, ex.slice_shares),
                         "max_delay_bars": ex.max_delay_bars,
                         "deployed": 1.0 - ex.unfilled_shares * first_price / aum,
                         "invested": invested(eq)}
        rows.append(row)
    return rows


def invested(equity) -> float:
    """How much of the book was in the market, averaged over every bar.

    Gross position notional over equity, from the portfolio's own record.
    This is the number the `deployed` column was reaching for and is not:
    `deployed` is one minus the shares still working when the data ran out,
    over the AUM - which is a statement about the LAST order, and how many
    bars it had been working when the run stopped. Section 8 has the
    correction.
    """
    history = equity.attrs["portfolio"].exposure_history
    return float(np.mean([x for _, x in history])) if history else 0.0


# ---------- 8. send what you can get done ----------

FILL_DAYS = 5                       # a position must be buildable inside a week
FILL_DAYS_SWEEP = (1, 2, 5, 10, 20, None)   # None is no cap: section 7's row


def _ladder_handlers(participation: float, depth_frac: float, law_coef: float,
                     persistence: float, recovery: float | None) -> dict:
    """The three handlers of section 7, so the two ladders cannot drift."""
    return {
        "slice": (ParticipationLimitedExecutionHandler,
                  {"participation": participation}),
        "order": (ParticipationLimitedExecutionHandler,
                  {"participation": participation, "impact_on": "order",
                   "impact_coef": law_coef}),
        "book": (BookExecutionHandler,
                 {"participation": participation, "depth_frac": depth_frac,
                  "persistence": persistence, "recovery": recovery}),
    }


def _sized_row(prices, opens, volumes, aum: float, fill_days: float | None,
               participation: float, handlers: dict,
               strategy=MovingAverageCrossStrategy, trim: bool = False,
               borrow_bps: float = 0.0, **kwargs) -> dict:
    first_price = float(prices.iloc[0, 0])
    shares = max(int(aum / first_price), 1)
    portfolio_kwargs = ({"max_fill_days": fill_days, "participation": participation,
                         "trim_to_budget": trim}
                        if fill_days is not None else {})
    if borrow_bps:
        portfolio_kwargs["short_borrow_bps"] = borrow_bps
    row = {"aum": aum, "fill_days": fill_days}
    for name, (cls, execution_kwargs) in handlers.items():
        eq = run(prices, strategy, trade_size=shares,
                 initial_cash=aum, opens=opens, volumes=volumes,
                 execution_cls=cls, execution_kwargs=execution_kwargs,
                 portfolio_kwargs=portfolio_kwargs, **kwargs)
        ex = eq.attrs["execution"]
        pf = eq.attrs["portfolio"]
        row[name] = {**stats(eq), "slices": ex.slices,
                     "cost_bps": _weighted(ex.slice_cost_bps, ex.slice_shares),
                     "max_delay_bars": ex.max_delay_bars,
                     "deployed": 1.0 - ex.unfilled_shares * first_price / aum,
                     "invested": invested(eq),
                     "sizings_capped": pf.liquidity_capped,
                     "trims": pf.liquidity_trims,
                     "fills": pf.n_fills,
                     "borrow_paid_bps": pf.borrow_paid / aum * 1e4,
                     "year_ends": year_end_equity(eq)}
    # What the budget let the desk hold, as a share of the AUM: the median
    # liquidity budget over the run against the shares the AUM asked for.
    # Reported from the data rather than from inside a run so that the same
    # number stands beside all three handlers.
    if fill_days is None:
        row["position_share"] = 1.0
    else:
        adv = volumes.iloc[:, 0].rolling(20, min_periods=1).mean()
        budget = (fill_days * participation * adv).median()
        row["position_share"] = min(1.0, float(budget) / shares)
    return row


def time_in_market(prices, opens, strategy=MovingAverageCrossStrategy, **kwargs) -> float:
    """The unconstrained rule's average exposure: what 'fully invested when
    long' comes to over the sample once the flat stretches are counted. The
    invested column of the ladders is read against this, not against 100%."""
    eq = run(prices, strategy, trade_size=int(1e6 / float(prices.iloc[0, 0])),
             initial_cash=1e6, opens=opens, execution_cls=NextBarOpenExecutionHandler,
             **kwargs)
    return invested(eq)


def sized_ladder(prices, opens, volumes, aums=AUMS, fill_days: float = FILL_DAYS,
                 participation: float = 0.10, depth_frac: float = 0.002,
                 law_coef: float = LAW_COEF, persistence: float = LAW_PERSISTENCE,
                 recovery: float | None = LAW_RECOVERY, **kwargs) -> list[dict]:
    """Section 7's ladder again, with the strategy sending what it can fill.

    Section 7 ended on the observation that above $1bn no handler describes a
    trade, because the order sent is a position that takes forty bars to
    build and the next signal cancels most of it. That is a sizing question,
    and this answers it the way a desk does: the position is capped at what
    `participation` of ADV fills inside `fill_days` bars, so every order
    completes and the deployed column reads 100% by construction. What is
    left to measure is what the strategy earns on the AUM once it is only
    allowed to hold the part of it that fits - which is the capacity number
    section 2 was reaching for, with the cash pile removed from the Sharpe.
    """
    handlers = _ladder_handlers(participation, depth_frac, law_coef,
                                persistence, recovery)
    return [_sized_row(prices, opens, volumes, aum, fill_days, participation,
                       handlers, **kwargs) for aum in aums]


def fill_days_sweep(prices, opens, volumes, aum: float = 2e10,
                    days=FILL_DAYS_SWEEP, participation: float = 0.10,
                    depth_frac: float = 0.002, law_coef: float = LAW_COEF,
                    persistence: float = LAW_PERSISTENCE,
                    recovery: float | None = LAW_RECOVERY, **kwargs) -> list[dict]:
    """One AUM, every patience. A desk that will wait a month holds more of
    the book than one that wants it done by Friday; this says what the extra
    position earns and what it costs, at the AUM where section 7 said 90% of
    the order was never sent."""
    handlers = _ladder_handlers(participation, depth_frac, law_coef,
                                persistence, recovery)
    return [_sized_row(prices, opens, volumes, aum, d, participation,
                       handlers, **kwargs) for d in days]


# ---------- 9. the budget on the way out, and the rule that flips ----------

# General collateral on SPY, from long_short.py: the pessimistic end of the
# range on purpose, so the long/short rows are not flattered by free borrow.
LS_BORROW_BPS = 75.0


def trimmed_ladder(prices, opens, volumes, aums=AUMS, fill_days: float = FILL_DAYS,
                   participation: float = 0.10, depth_frac: float = 0.002,
                   law_coef: float = LAW_COEF, persistence: float = LAW_PERSISTENCE,
                   recovery: float | None = LAW_RECOVERY, **kwargs) -> list[dict]:
    """Section 8's ladder with the budget binding on the way out too.

    Section 8 capped the position at entry and then sold it at whatever pace
    the tape allowed, which is how a five-day budget produced a sixteen-bar
    fill: the ADV the position was sized against is not the ADV it is sold
    into. With trim_to_budget the portfolio re-checks the budget every bar
    and sells down anything over it, so what the book holds is always what
    it could get out of in `fill_days`. The trim is itself an order into the
    same volume, so this is a measurement of what that discipline costs and
    whether it shortens the exits, not a promise that it does.
    """
    handlers = _ladder_handlers(participation, depth_frac, law_coef,
                                persistence, recovery)
    return [_sized_row(prices, opens, volumes, aum, fill_days, participation,
                       handlers, trim=True, **kwargs) for aum in aums]


def long_short_ladder(prices, opens, volumes, aums=AUMS, fill_days: float | None = FILL_DAYS,
                      participation: float = 0.10, depth_frac: float = 0.002,
                      law_coef: float = LAW_COEF, persistence: float = LAW_PERSISTENCE,
                      recovery: float | None = LAW_RECOVERY,
                      borrow_bps: float = LS_BORROW_BPS, **kwargs) -> list[dict]:
    """The capacity curve for the rule that flips.

    The long-only rule's worst order is a position's worth. The long/short
    version's down-cross is a flip from long to short, which is two
    positions' worth of shares in one order, so the budget - which caps the
    POSITION - should bite twice as hard on it: the same days of participation
    buy half the position, and the order that reverses it takes twice as
    long. This runs the same ladder on that rule, with the budget and
    without, borrow charged at long_short.py's rate. fill_days=None is the
    unconstrained rule, which is the row section 7's ladder would have had
    if it had been long/short.
    """
    handlers = _ladder_handlers(participation, depth_frac, law_coef,
                                persistence, recovery)
    return [_sized_row(prices, opens, volumes, aum, fill_days, participation,
                       handlers, strategy=MovingAverageCrossLongShortStrategy,
                       borrow_bps=borrow_bps, **kwargs) for aum in aums]


def print_exit_and_flip(trimmed: list[dict], sized: list[dict], ls_free: list[dict],
                        ls_capped: list[dict], baseline: float, ls_baseline: float,
                        fill_days: float) -> None:
    print("\n9. THE BUDGET ON THE WAY OUT, AND THE RULE THAT FLIPS")
    print("\n   Section 8's ladder, the book handler, with the position sold down "
          f"whenever it is over\n   what {fill_days:g} days of participation could "
          "get out of. 'entry only' is section 8's row.")
    print(f"\n{'AUM':>8} {'Sharpe entry':>13} {'trimmed':>8} {'return entry':>13} "
          f"{'trimmed':>8} {'invested':>9} {'trimmed':>8} {'longest':>8} {'trimmed':>8} "
          f"{'trims':>6} {'fills':>6} {'trimmed':>8} {'cost':>6} {'trimmed':>8}")
    for a, b in zip(sized, trimmed):
        print(f"{a['aum'] / 1e9:>7.1f}bn {a['book']['sharpe']:>13.2f} {b['book']['sharpe']:>8.2f} "
              f"{a['book']['total_return']:>13.1%} {b['book']['total_return']:>8.1%} "
              f"{a['book']['invested'] / baseline:>9.0%} {b['book']['invested'] / baseline:>8.0%} "
              f"{a['book']['max_delay_bars']:>8d} {b['book']['max_delay_bars']:>8d} "
              f"{b['book']['trims']:>6d} {a['book']['fills']:>6d} {b['book']['fills']:>8d} "
              f"{a['book']['cost_bps']:>6.1f} {b['book']['cost_bps']:>8.1f}")
    print(f"\n   Then the long/short rule, borrow at {LS_BORROW_BPS:.0f}bp, unconstrained "
          f"against the {fill_days:g}-day budget.\n   'invested' is against the long/short "
          f"rule's own {ls_baseline:.0%}; the budget caps the position, and a flip is two of them.")
    print(f"\n{'AUM':>8} {'position':>9} {'Sharpe free':>12} {'slice':>7} {'order':>7} {'book':>7} "
          f"{'return free':>12} {'book':>7} {'invested free':>14} {'book':>7} "
          f"{'longest free':>13} {'book':>7} {'cost book':>10} {'borrow':>7}")
    for f, c in zip(ls_free, ls_capped):
        print(f"{f['aum'] / 1e9:>7.1f}bn {c['position_share']:>9.0%} {f['book']['sharpe']:>12.2f} "
              f"{c['slice']['sharpe']:>7.2f} {c['order']['sharpe']:>7.2f} {c['book']['sharpe']:>7.2f} "
              f"{f['book']['total_return']:>12.1%} {c['book']['total_return']:>7.1%} "
              f"{f['book']['invested'] / ls_baseline:>14.0%} {c['book']['invested'] / ls_baseline:>7.0%} "
              f"{f['book']['max_delay_bars']:>13d} {c['book']['max_delay_bars']:>7d} "
              f"{c['book']['cost_bps']:>10.1f} {c['book']['borrow_paid_bps']:>7.0f}")


# ---------- 10. the one free parameter, and the result that was noise ----------

PARTICIPATION_SWEEP = (0.02, 0.05, 0.10, 0.20, 0.30, 0.50)
BOOTSTRAP_AUMS = (5e9, 2e10)   # the two trim rows section 9 read a sign off


def participation_sweep(prices, opens, volumes, aum: float = 2e10,
                        rates=PARTICIPATION_SWEEP, fill_days: float = FILL_DAYS,
                        depth_frac: float = 0.002, law_coef: float = LAW_COEF,
                        persistence: float = LAW_PERSISTENCE,
                        recovery: float | None = LAW_RECOVERY, **kwargs) -> list[dict]:
    """Section 9's trimmed $20bn row at every participation rate.

    The budget is days x participation x ADV and the fill is participation x
    the bar's actual volume, so participation is in both: a desk that is
    willing to be 20% of the tape is allowed twice the position of one at
    10%, and gets out of it at twice the pace. The ratio of the two - the
    bars the worst exit takes - does not depend on it at all. What does is
    the impact: the slice handler charges the root of the slice's share of
    the bar, the order handler the root of the whole order's, and the book
    walks whatever depth the bar has. All three see the participation; what
    the sweep says is what being a bigger share of the tape costs under each,
    and whether that is the same knob as the patience section 8 swept.
    """
    rows = []
    for rate in rates:
        handlers = _ladder_handlers(rate, depth_frac, law_coef, persistence, recovery)
        row = _sized_row(prices, opens, volumes, aum, fill_days, rate, handlers,
                         trim=True, **kwargs)
        row["participation"] = rate
        rows.append(row)
    return rows


def trim_bootstrap(prices, opens, volumes, aums=BOOTSTRAP_AUMS, fill_days: float = FILL_DAYS,
                   participation: float = 0.10, depth_frac: float = 0.002,
                   law_coef: float = LAW_COEF, persistence: float = LAW_PERSISTENCE,
                   recovery: float | None = LAW_RECOVERY, n_boot: int = 2000,
                   **kwargs) -> list[dict]:
    """Section 9's trim rows, with an interval on the Sharpe difference.

    Section 9 read +0.03 at $5bn and -0.02 at $20bn off the trimmed column
    and called the first noise with a sign. This is the check: the two
    equity curves saw the same tape on the same days, so the stationary
    bootstrap of significance.py resamples them together and the interval
    on the difference is the interval that matters. A difference whose
    interval straddles zero is not a result, and a sign on it is not a
    direction.
    """
    import significance as sig

    cls, execution_kwargs = _ladder_handlers(participation, depth_frac, law_coef,
                                             persistence, recovery)["book"]
    first_price = float(prices.iloc[0, 0])
    rows = []
    for aum in aums:
        shares = max(int(aum / first_price), 1)
        curves = {}
        for trim in (False, True):
            eq = run(prices, MovingAverageCrossStrategy, trade_size=shares,
                     initial_cash=aum, opens=opens, volumes=volumes,
                     execution_cls=cls, execution_kwargs=execution_kwargs,
                     portfolio_kwargs={"max_fill_days": fill_days,
                                       "participation": participation,
                                       "trim_to_budget": trim}, **kwargs)
            curves[trim] = eq.pct_change().dropna().to_numpy()
        gap = sig.paired_difference(curves[True], curves[False], n_boot=n_boot)
        rows.append({"aum": aum, "sharpe_entry_only": sig.sharpe(curves[False]),
                     "sharpe_trimmed": sig.sharpe(curves[True]), **gap,
                     "days_that_differ": int(np.sum(curves[True] != curves[False]))})
    return rows


def print_participation(rows: list[dict], boot: list[dict], aum: float,
                        fill_days: float) -> None:
    print("\n10. THE ONE FREE PARAMETER, AND THE RESULT THAT WAS NOISE")
    print(f"\n   Section 9's trimmed ${aum / 1e9:.0f}bn row at every participation rate, "
          f"{fill_days:g}-day budget, all three handlers.")
    print(f"\n{'rate':>5} {'position':>9} {'Sharpe slice':>13} {'order':>7} {'book':>7} "
          f"{'return book':>12} {'longest':>8} {'trims':>6} {'cost slice':>11} {'order':>7} {'book':>7}")
    for r in rows:
        print(f"{r['participation']:>5.0%} {r['position_share']:>9.0%} "
              f"{r['slice']['sharpe']:>13.2f} {r['order']['sharpe']:>7.2f} {r['book']['sharpe']:>7.2f} "
              f"{r['book']['total_return']:>12.1%} {r['book']['max_delay_bars']:>8d} "
              f"{r['book']['trims']:>6d} {r['slice']['cost_bps']:>11.1f} "
              f"{r['order']['cost_bps']:>7.1f} {r['book']['cost_bps']:>7.1f}")
    print("\n   The trim rows' Sharpe difference, trimmed minus entry-only, book handler, "
          "bootstrapped on the same days:")
    print(f"\n{'AUM':>8} {'entry only':>11} {'trimmed':>8} {'diff':>7} {'95% interval':>17} "
          f"{'P(diff<=0)':>11} {'days that differ':>17}")
    for b in boot:
        print(f"{b['aum'] / 1e9:>7.1f}bn {b['sharpe_entry_only']:>11.2f} {b['sharpe_trimmed']:>8.2f} "
              f"{b['diff']:>+7.2f} [{b['lo']:>+6.2f}, {b['hi']:>+6.2f}] "
              f"{b['p_le_zero']:>11.0%} {b['days_that_differ']:>17d}")


def print_sized_ladder(rows: list[dict], sweep: list[dict], ladder: list[dict],
                       baseline: float, fill_days: float) -> None:
    print("\n8. SEND WHAT YOU CAN GET DONE   the position capped at what "
          f"participation fills inside {fill_days:g} bars")
    print("\n   First, section 7's ladder read by how much of the book was in the "
          "market, averaged over the run,\n   against the unconstrained rule's "
          f"{baseline:.0%}. The 'deployed' column was the last order's fill.")
    print(f"\n{'AUM':>8} {'deployed':>9} {'invested':>9} {'of baseline':>12} {'longest':>8}")
    for r in ladder:
        print(f"{r['aum'] / 1e9:>7.1f}bn {r['book']['deployed']:>9.0%} "
              f"{r['book']['invested']:>9.0%} {r['book']['invested'] / baseline:>12.0%} "
              f"{r['book']['max_delay_bars']:>8d}")
    print(f"\n   Then the same ladder with the position capped at {fill_days:g} days "
          "of participation:")
    print(f"\n{'AUM':>8} {'position':>9} {'invested':>9} {'Sharpe slice':>13} {'order':>7} "
          f"{'book':>7} {'return slice':>13} {'order':>7} {'book':>7} "
          f"{'cost slice':>11} {'order':>7} {'book':>7} {'longest':>8}")
    for r in rows:
        print(f"{r['aum'] / 1e9:>7.1f}bn {r['position_share']:>9.0%} "
              f"{r['book']['invested'] / baseline:>9.0%} "
              f"{r['slice']['sharpe']:>13.2f} {r['order']['sharpe']:>7.2f} "
              f"{r['book']['sharpe']:>7.2f} "
              f"{r['slice']['total_return']:>13.1%} {r['order']['total_return']:>7.1%} "
              f"{r['book']['total_return']:>7.1%} "
              f"{r['slice']['cost_bps']:>10.1f} {r['order']['cost_bps']:>7.1f} "
              f"{r['book']['cost_bps']:>7.1f} {r['book']['max_delay_bars']:>8d}")
    aum = sweep[0]["aum"]
    print(f"\n   At ${aum / 1e9:.0f}bn, how long the desk is willing to take:")
    print(f"\n{'days':>6} {'position':>9} {'invested':>9} {'Sharpe slice':>13} {'order':>7} "
          f"{'book':>7} {'return book':>12} {'cost book':>10} {'longest':>8}")
    for r in sweep:
        label = "none" if r["fill_days"] is None else f"{r['fill_days']:g}"
        print(f"{label:>6} {r['position_share']:>9.0%} "
              f"{r['book']['invested'] / baseline:>9.0%} "
              f"{r['slice']['sharpe']:>13.2f} {r['order']['sharpe']:>7.2f} "
              f"{r['book']['sharpe']:>7.2f} {r['book']['total_return']:>12.1%} "
              f"{r['book']['cost_bps']:>10.1f} {r['book']['max_delay_bars']:>8d}")


def print_law_ladder(rows: list[dict], exponents: list[dict],
                     curves: list[dict]) -> None:
    print("\n7. CHARGE THE ORDER, NOT THE SLICE   the formula handler on the "
          "flat tape, from the handler itself")
    fracs = sorted({r["total_frac"] for r in curves})
    print(f"\n{'':>24} | {'days of volume:':>15} "
          + " ".join(f"{f:>7.2f}" for f in fracs))
    for impact_on, label in (("slice", "as coded, Y=1"), ("order", "on the order")):
        group = {r["total_frac"]: r for r in curves if r["impact_on"] == impact_on}
        coef = group[fracs[0]]["impact_coef"]
        tag = f"{label}, Y={coef:g}" if impact_on == "order" else label
        print(f"{tag:>24} | {'':>15} "
              + " ".join(f"{group[f]['bps']:>7.1f}" for f in fracs))
    for e in exponents:
        print(f"   exponent, impact on the {e['impact_on']}: "
              f"{e['single']:.2f} inside one bar | {e['sliced']:.2f} sliced")

    print("\n   The capacity ladder under three handlers: formula on the slice "
          "(ships), formula on the order (the law), book with memory.")
    print(f"\n{'AUM':>8} {'Sharpe slice':>13} {'order':>7} {'book':>7} "
          f"{'cost slice':>11} {'order':>7} {'book':>7} {'deployed':>9}")
    for r in rows:
        print(f"{r['aum'] / 1e9:>7.1f}bn {r['slice']['sharpe']:>13.2f} "
              f"{r['order']['sharpe']:>7.2f} {r['book']['sharpe']:>7.2f} "
              f"{r['slice']['cost_bps']:>10.1f} {r['order']['cost_bps']:>7.1f} "
              f"{r['book']['cost_bps']:>7.1f} {r['book']['deployed']:>9.0%}")


# ---------- 11. the capacity surface ----------

# Denser than AUMS between $1bn and $20bn, because that is where the budget
# starts to bind at the lower participation rates and the knee has to be
# somewhere in the grid to be read off it.
SURFACE_AUMS = (1e8, 1e9, 2e9, 5e9, 1e10, 2e10, 1e11)


def capacity_surface(prices, opens, volumes, aums=SURFACE_AUMS, rates=PARTICIPATION_SWEEP,
                     fill_days: float = FILL_DAYS, depth_frac: float = 0.002,
                     persistence: float = LAW_PERSISTENCE,
                     recovery: float | None = LAW_RECOVERY, **kwargs) -> list[dict]:
    """Section 9's trimmed book at every AUM and every participation rate.

    Section 10 ended by saying that the capacity ladder's Sharpe is the
    participation it was run at, which makes a one-axis ladder the wrong
    shape for the claim. This is the two-axis version, book handler only,
    so that "capacity" can be read as a position at a rate and a patience
    rather than as a dollar figure with the rate hidden inside it.

    The prediction, written before it ran: at each rate the Sharpe falls
    with AUM only until the budget binds, and is flat beyond. Past that
    point the dollar position is days x rate x ADV whatever the AUM says,
    so the slices, the fills and the exits are the same run, and the extra
    AUM is cash that the Sharpe does not see. If that holds, every column
    is a staircase with one step, and the surface collapses to the rate.
    """
    rows = []
    for rate in rates:
        handlers = {"book": _ladder_handlers(rate, depth_frac, LAW_COEF,
                                             persistence, recovery)["book"]}
        for aum in aums:
            row = _sized_row(prices, opens, volumes, aum, fill_days, rate, handlers,
                             trim=True, **kwargs)
            book = row.pop("book")
            rows.append({**row, "participation": rate, **book})
    return rows


def surface_knees(rows: list[dict], fits: float = 0.999) -> list[dict]:
    """Per rate: where the budget first binds, and what the Sharpe does past it.

    The knee is the smallest AUM whose position_share is below one - the
    first rung where the desk is holding less than the AUM asked for. The
    cells from the knee up are the "flat" part if the prediction holds, so
    the spread of their Sharpes is the number that says whether it did.
    """
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        bound = [r for r in col if r["position_share"] < fits]
        whole = [r for r in col if r["position_share"] >= fits]
        knee = bound[0] if bound else None
        past = [r["sharpe"] for r in bound]
        out.append({
            "participation": rate,
            "knee_aum": knee["aum"] if knee else None,
            "position_at_knee": knee["position_share"] if knee else 1.0,
            "sharpe_whole": whole[-1]["sharpe"] if whole else None,
            "sharpe_past_knee_low": min(past) if past else None,
            "sharpe_past_knee_high": max(past) if past else None,
            "sharpe_spread_past_knee": (max(past) - min(past)) if past else 0.0,
            "cost_bps_past_knee": {"low": min(r["cost_bps"] for r in bound),
                                   "high": max(r["cost_bps"] for r in bound)} if bound else None,
        })
    return out


def print_surface(rows: list[dict], knees: list[dict], fill_days: float) -> None:
    aums = sorted({r["aum"] for r in rows})
    rates = sorted({r["participation"] for r in rows})
    cell = {(r["aum"], r["participation"]): r for r in rows}
    print(f"\n11. THE CAPACITY SURFACE   book handler, trimmed, {fill_days:g}-day budget: "
          "Sharpe at every AUM and every participation rate")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>8.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(f"{cell[(aum, p)]['sharpe']:>8.2f}" for p in rates))
    print("\n   and the share of the AUM the budget let the desk hold:")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>8.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(f"{cell[(aum, p)]['position_share']:>8.0%}" for p in rates))
    print("\n   Where the budget first binds, and what the Sharpe does from there up:")
    print(f"\n{'rate':>5} {'knee AUM':>9} {'holds':>6} {'Sharpe, last whole':>19} "
          f"{'past the knee':>15} {'spread':>7} {'cost bps past knee':>19}")
    for k in knees:
        if k["knee_aum"] is None:
            print(f"{k['participation']:>5.0%} {'never binds':>9}")
            continue
        print(f"{k['participation']:>5.0%} {k['knee_aum'] / 1e9:>7.1f}bn {k['position_at_knee']:>6.0%} "
              f"{k['sharpe_whole'] if k['sharpe_whole'] is not None else float('nan'):>19.2f} "
              f"{k['sharpe_past_knee_low']:>6.2f}-{k['sharpe_past_knee_high']:.2f} "
              f"{k['sharpe_spread_past_knee']:>7.2f} "
              f"{k['cost_bps_past_knee']['low']:>8.1f}-{k['cost_bps_past_knee']['high']:.1f}")


# ---------- 12. put a fee on the surface ----------

MGMT_FEE = 0.02        # a year, on whatever the fee is charged on
PERF_FEE = 0.20        # of the profit after the management fee
BASES = ("on_aum", "on_deployed")


def fee_economics(rows: list[dict], bars: int, mgmt: float = MGMT_FEE,
                  perf: float = PERF_FEE, trading_days: int = TRADING_DAYS) -> list[dict]:
    """Two-and-twenty, charged two ways, on every cell of the surface.

    Section 11 found that past the knee every cell at a rate makes the same
    dollars whatever the AUM says, because the rest is cash. A management
    fee does not know that: it is charged on the AUM. So each cell gets the
    fee worked out twice - on the AUM the investor committed, and on the
    position the budget actually let the desk hold (`position_share` of it)
    - with the incentive fee taken as a fifth of whatever profit is left
    after the management fee. That is the ten years as one lump: no yearly
    crystallization and no high-water mark, which would charge more, since
    an incentive fee is paid in the up years and not handed back in the
    down ones. The lump is the floor on what the manager takes.

    No runs. Every number is arithmetic on what section 11 wrote.
    """
    years = bars / trading_days
    out = []
    for r in rows:
        gross = r["final"] - r["aum"]
        cell = {"aum": r["aum"], "participation": r["participation"], "years": years,
                "gross_pl": gross, "sharpe": r["sharpe"],
                "position_share": r["position_share"]}
        for basis, capital in (("on_aum", r["aum"]),
                               ("on_deployed", r["aum"] * r["position_share"])):
            fee = mgmt * capital * years
            incentive = perf * max(gross - fee, 0.0)
            take = fee + incentive
            cell[basis] = {"management": fee, "incentive": incentive, "manager_take": take,
                           "investor_net": gross - take,
                           "investor_net_return": (gross - take) / r["aum"],
                           "fee_share_of_gross": take / gross if gross > 0 else None}
        out.append(cell)
    return out


def fee_alignment(cells: list[dict], knees: list[dict], mgmt: float = MGMT_FEE) -> list[dict]:
    """Per rate: the AUM each side of the fee would choose, and where they part.

    On the AUM basis the manager's take only rises with AUM - a fifth of a
    flat profit plus two percent of a growing pile - so the manager's best
    AUM is the top of the surface at every rate. The investor's best is the
    rung where the net is largest, and past the knee the net falls a
    straight 2% of AUM a year, so there is an AUM at which the fee has eaten
    the whole profit: gross / (mgmt x years), which is exact when the knee
    is below it because the gross is flat from the knee up. On the deployed
    basis the fee stops growing where the position does, and both sides'
    best AUM is the same rung.
    """
    knee_at = {k["participation"]: k["knee_aum"] for k in knees}
    out = []
    for rate in sorted({c["participation"] for c in cells}):
        col = sorted((c for c in cells if c["participation"] == rate), key=lambda c: c["aum"])
        years = col[0]["years"]
        top = col[-1]
        best = {basis: max(col, key=lambda c: c[basis]["investor_net"]) for basis in BASES}
        manager = {basis: max(col, key=lambda c: c[basis]["manager_take"]) for basis in BASES}
        knee = knee_at.get(rate)
        flat_gross = top["gross_pl"]
        break_even = flat_gross / (mgmt * years) if flat_gross > 0 else None
        # past the knee, how much either side's number still moves with the
        # AUM, as a share of its level: zero is "the fee stopped growing where
        # the position did", which is the claim for the deployed basis
        past = [c for c in col if knee is not None and c["aum"] > knee] or [top]
        spread = {b: {side: (max(c[b][side] for c in past) - min(c[b][side] for c in past))
                            / max(abs(np.mean([c[b][side] for c in past])), 1.0)
                      for side in ("manager_take", "investor_net")} for b in BASES}
        out.append({
            "participation": rate,
            "knee_aum": knee,
            "flat_gross_pl": flat_gross,
            "break_even_aum": break_even,
            "break_even_over_knee": (break_even / knee) if (break_even and knee) else None,
            "investor_best_aum": {b: best[b]["aum"] for b in best},
            "investor_best_net": {b: best[b][b]["investor_net"] for b in best},
            "manager_best_aum": {b: manager[b]["aum"] for b in manager},
            "manager_take_at_top": {b: top[b]["manager_take"] for b in BASES},
            "investor_net_at_top": {b: top[b]["investor_net"] for b in BASES},
            "spread_past_knee": spread,
        })
    return out


def rate_alignment(cells: list[dict], basis: str = "on_aum") -> list[dict]:
    """Per AUM: the rate each side of the fee would choose, against the Sharpe.

    The other axis. At a fixed AUM the gross rises with the rate until the
    budget stops binding and then stops rising, because a more aggressive
    desk past that point is paying more impact for the same position; the
    fee is a share of the gross, so the manager's best rate and the
    investor's are the same rung. The Sharpe is highest at the most patient
    rate in every row, and nobody's dollars are.
    """
    out = []
    for aum in sorted({c["aum"] for c in cells}):
        row = sorted((c for c in cells if c["aum"] == aum), key=lambda c: c["participation"])
        investor = max(row, key=lambda c: c[basis]["investor_net"])
        manager = max(row, key=lambda c: c[basis]["manager_take"])
        patient = max(row, key=lambda c: c["sharpe"])
        out.append({
            "aum": aum,
            "investor_best_rate": investor["participation"],
            "manager_best_rate": manager["participation"],
            "sharpe_best_rate": patient["participation"],
            "sharpe_at_investor_best": investor["sharpe"],
            "sharpe_best": patient["sharpe"],
            "investor_net_at_best": investor[basis]["investor_net"],
            "investor_net_at_sharpe_best": patient[basis]["investor_net"],
        })
    return out


def print_fee_surface(cells: list[dict], alignment: list[dict], by_aum: list[dict],
                      mgmt: float = MGMT_FEE, perf: float = PERF_FEE) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    cell = {(c["aum"], c["participation"]): c for c in cells}
    years = cells[0]["years"]
    print(f"\n12. PUT A FEE ON THE SURFACE   {mgmt:.0%} and {perf:.0%}, {years:.1f} years as one lump, "
          "no high-water mark")
    print("\n   the investor's net, $m, fee charged on the AUM:")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>9.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{cell[(aum, p)]['on_aum']['investor_net'] / 1e6:>9,.0f}" for p in rates))
    print("\n   and the manager's take, $m, same basis:")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>9.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{cell[(aum, p)]['on_aum']['manager_take'] / 1e6:>9,.0f}" for p in rates))
    print("\n   Where each side would stop, per rate:")
    print(f"\n{'rate':>5} {'knee':>8} {'gross past knee':>16} {'fee eats it at':>15} {'x knee':>7} "
          f"{'investor best':>14} {'manager best':>13} {'take at top':>12} {'on deployed':>12}")
    for a in alignment:
        knee = f"{a['knee_aum'] / 1e9:.0f}bn" if a["knee_aum"] else "never"
        be = f"{a['break_even_aum'] / 1e9:.1f}bn" if a["break_even_aum"] else "-"
        mult = f"{a['break_even_over_knee']:.1f}" if a["break_even_over_knee"] else "-"
        print(f"{a['participation']:>5.0%} {knee:>8} {a['flat_gross_pl'] / 1e9:>15.2f}bn {be:>15} {mult:>7} "
              f"{a['investor_best_aum']['on_aum'] / 1e9:>12.0f}bn {a['manager_best_aum']['on_aum'] / 1e9:>11.0f}bn "
              f"{a['manager_take_at_top']['on_aum'] / 1e9:>10.1f}bn {a['manager_take_at_top']['on_deployed'] / 1e9:>10.2f}bn")
    print("\n   And along the other axis, at each AUM, the rate each side would pick "
          "(fee on the AUM):")
    print(f"\n{'AUM':>9} {'investor':>9} {'manager':>8} {'best Sharpe at':>15} {'Sharpe there':>13} "
          f"{'Sharpe at the pick':>19} {'net at the pick':>16} {'net at best Sharpe':>19}")
    for r in by_aum:
        print(f"{r['aum'] / 1e9:>7.1f}bn {r['investor_best_rate']:>9.0%} {r['manager_best_rate']:>8.0%} "
              f"{r['sharpe_best_rate']:>15.0%} {r['sharpe_best']:>13.2f} {r['sharpe_at_investor_best']:>19.2f} "
              f"{r['investor_net_at_best'] / 1e6:>14,.0f}m {r['investor_net_at_sharpe_best'] / 1e6:>17,.0f}m")


# ---------- 13. crystallize the fee on the curve ----------

def year_end_equity(equity: pd.Series) -> list[list]:
    """The equity curve at the last bar of each calendar year, as
    [date, equity, bars in the year].

    Section 12 charged ten years as one lump because the surface's rows
    kept nothing of the curve but its ends. This is the curve at yearly
    resolution, which is what a fee that crystallizes once a year needs
    and all it needs; kept on every sized row so a fee study is arithmetic
    on the results file rather than a 45-second re-run. The bar count is
    there so a year's management fee can be prorated the way section 12's
    lump was (bars over 252), and the two agree to the dollar on it.
    """
    by_year = equity.groupby(equity.index.year)
    return [[f"{group.index[-1]:%Y-%m-%d}", float(group.iloc[-1]), int(len(group))]
            for _, group in by_year]


def crystallized_fee(year_ends: list[list], aum: float, capital: float,
                     mgmt: float = MGMT_FEE, perf: float = PERF_FEE,
                     bars_per_year: int = TRADING_DAYS) -> dict:
    """Two-and-twenty as a fund actually charges it, year by year on the curve.

    At each year-end: the management fee for the year comes off, then the
    incentive fee is a fifth of whatever the net asset value is above its
    high-water mark, and the mark moves up to the new net. In a down year
    nothing is paid and nothing is refunded, and the mark stays where it
    was until the fund earns back through it. The investor's net is the
    gross P&L less every fee paid; it is also what the final NAV says, which
    the test checks.

    `capital` is what the management fee is charged on - the AUM, or the
    position the budget let the desk hold - and `aum` is the starting NAV.
    The gross P&L each year is taken off the curve, which is the strategy's
    dollars on a fixed position: fees come out of the investor's pocket, not
    the desk's book, so paying them does not change what the desk trades.
    Each year's management fee is prorated by its bars over `bars_per_year`,
    which is how section 12 counted the lump's ten years, so the two
    management totals match to the dollar and whatever is left between the
    two takes is the incentive fee and nothing else.
    """
    nav = aum
    mark = aum
    prev = aum
    paid = {"management": 0.0, "incentive": 0.0}
    years_paid, years_under = 0, 0
    schedule = []
    for date, gross_equity, bars_in_year in year_ends:
        gain = gross_equity - prev
        prev = gross_equity
        fee = mgmt * capital * bars_in_year / bars_per_year
        pre = nav + gain - fee
        incentive = perf * max(pre - mark, 0.0)
        nav = pre - incentive
        paid["management"] += fee
        paid["incentive"] += incentive
        if incentive > 0:
            years_paid += 1
        if nav < mark:
            years_under += 1
        mark = max(mark, nav)
        schedule.append({"year": date[:4], "gross_gain": gain, "management": fee,
                         "incentive": incentive, "nav": nav, "high_water_mark": mark})
    take = paid["management"] + paid["incentive"]
    gross = prev - aum
    # How far under its mark the fund finishes. The yearly incentive is the
    # lump's plus a fifth of this, exactly, whenever the lump paid anything:
    # every dollar the fund ever stood above its mark was charged once and
    # the ones it later gave back were not refunded (tested).
    return {**paid, "manager_take": take, "investor_net": gross - take,
            "investor_net_return": (gross - take) / aum,
            "years": len(year_ends), "years_incentive_paid": years_paid,
            "years_ending_under_the_mark": years_under,
            "final_nav": nav, "high_water_mark": mark,
            "mark_shortfall": mark - nav, "schedule": schedule}


def crystallized_surface(rows: list[dict], lump: list[dict], mgmt: float = MGMT_FEE,
                         perf: float = PERF_FEE) -> list[dict]:
    """Section 12's lump beside the yearly fee, on every cell, both bases.

    The lump was the floor on the incentive fee, and the gap between the
    two is the price of the high-water mark being a floor and not a refund:
    the up years' fifth, paid, minus the down years' fifth, which is never
    handed back. On the management fee the two agree to the dollar, since
    2% a year for ten years is 20% whether it is paid once or ten times.
    """
    floor = {(c["aum"], c["participation"]): c for c in lump}
    out = []
    for r in rows:
        key = (r["aum"], r["participation"])
        cell = {"aum": r["aum"], "participation": r["participation"],
                "gross_pl": r["final"] - r["aum"], "position_share": r["position_share"]}
        for basis, capital in (("on_aum", r["aum"]),
                               ("on_deployed", r["aum"] * r["position_share"])):
            yearly = crystallized_fee(r["year_ends"], r["aum"], capital, mgmt, perf)
            one = floor[key][basis] if key in floor else None
            cell[basis] = {
                **{k: v for k, v in yearly.items() if k != "schedule"},
                "lump_take": one["manager_take"] if one else None,
                "lump_incentive": one["incentive"] if one else None,
                "over_the_lump": (yearly["manager_take"] - one["manager_take"]) if one else None,
                "over_the_lump_share": ((yearly["manager_take"] - one["manager_take"]) / one["manager_take"]
                                        if one and one["manager_take"] > 0 else None),
            }
        cell["schedule_on_aum"] = crystallized_fee(r["year_ends"], r["aum"], r["aum"],
                                                   mgmt, perf)["schedule"]
        out.append(cell)
    return out


def crystallized_alignment(cells: list[dict], knees: list[dict]) -> list[dict]:
    """Per rate: whether the yearly fee moves where either side would stop.

    Section 12's alignment was on the lump. The incentive fee is the part
    that changes, and it is a share of the P&L, which is flat past the
    knee; so the prediction is that the investor's best AUM does not move,
    the manager's does not move, and the whole of the extra take is the
    same dollars in every cell past the knee at a rate.
    """
    knee_at = {k["participation"]: k["knee_aum"] for k in knees}
    out = []
    for rate in sorted({c["participation"] for c in cells}):
        col = sorted((c for c in cells if c["participation"] == rate), key=lambda c: c["aum"])
        knee = knee_at.get(rate)
        past = [c for c in col if knee is not None and c["aum"] >= knee] or [col[-1]]
        extra = [c["on_aum"]["over_the_lump"] for c in past]
        out.append({
            "participation": rate,
            "knee_aum": knee,
            "investor_best_aum": {b: max(col, key=lambda c: c[b]["investor_net"])["aum"] for b in BASES},
            "manager_best_aum": {b: max(col, key=lambda c: c[b]["manager_take"])["aum"] for b in BASES},
            "incentive_at_top": {b: col[-1][b]["incentive"] for b in BASES},
            "lump_incentive_at_top": {b: col[-1][b]["lump_incentive"] for b in BASES},
            "extra_take_past_knee": {"low": min(extra), "high": max(extra)},
            "years_paid_at_top": col[-1]["on_aum"]["years_incentive_paid"],
            "years_under_at_top": col[-1]["on_aum"]["years_ending_under_the_mark"],
        })
    return out


def print_crystallized(cells: list[dict], alignment: list[dict], mgmt: float = MGMT_FEE,
                       perf: float = PERF_FEE) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    cell = {(c["aum"], c["participation"]): c for c in cells}
    print(f"\n13. CRYSTALLIZE THE FEE ON THE CURVE   {mgmt:.0%} and {perf:.0%} paid yearly, "
          "high-water mark, fee on the AUM")
    print("\n   the manager's take, $m, and in brackets what it is over section 12's lump:")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>16.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{cell[(aum, p)]['on_aum']['manager_take'] / 1e6:>8,.0f} "
            f"({cell[(aum, p)]['on_aum']['over_the_lump'] / 1e6:>+5,.0f})" for p in rates))
    print("\n   incentive fee alone, $m, yearly against the lump, with the years it was paid in:")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>18.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{cell[(aum, p)]['on_aum']['incentive'] / 1e6:>6,.0f} vs "
            f"{cell[(aum, p)]['on_aum']['lump_incentive'] / 1e6:>5,.0f} "
            f"{cell[(aum, p)]['on_aum']['years_incentive_paid']:>2}y" for p in rates))
    print("\n   Per rate, whether the yearly fee moves anybody:")
    print(f"\n{'rate':>5} {'knee':>8} {'investor best':>14} {'manager best':>13} "
          f"{'extra past knee':>17} {'incentive at top':>17} {'lump':>8} {'paid in':>8} {'under':>6}")
    for a in alignment:
        knee = f"{a['knee_aum'] / 1e9:.0f}bn" if a["knee_aum"] else "never"
        lo, hi = a["extra_take_past_knee"]["low"] / 1e6, a["extra_take_past_knee"]["high"] / 1e6
        print(f"{a['participation']:>5.0%} {knee:>8} {a['investor_best_aum']['on_aum'] / 1e9:>12.0f}bn "
              f"{a['manager_best_aum']['on_aum'] / 1e9:>11.0f}bn {lo:>7,.0f}-{hi:<8,.0f} "
              f"{a['incentive_at_top']['on_aum'] / 1e6:>15,.0f}m {a['lump_incentive_at_top']['on_aum'] / 1e6:>7,.0f}m "
              f"{a['years_paid_at_top']:>5}/{len(cells[0]['schedule_on_aum'])} {a['years_under_at_top']:>6}")
    top = cell[(aums[-1], rates[0])]
    print(f"\n   The year by year at ${aums[-1] / 1e9:.0f}bn and {rates[0]:.0%}, fee on the AUM, $m:")
    print(f"\n{'year':>6} {'gross gain':>11} {'mgmt':>8} {'incentive':>10} {'NAV':>10} {'mark':>10}")
    for y in top["schedule_on_aum"]:
        print(f"{y['year']:>6} {y['gross_gain'] / 1e6:>+11,.0f} {y['management'] / 1e6:>8,.0f} "
              f"{y['incentive'] / 1e6:>10,.0f} {y['nav'] / 1e6:>10,.0f} {y['high_water_mark'] / 1e6:>10,.0f}")


# ---------- 14. pay the fee out of the fund ----------

def yearly_gains(cell: dict) -> list[float]:
    """The gross dollars a cell's fixed position made in each calendar year,
    read off its `year_ends`."""
    ends = [cell["aum"]] + [y[1] for y in cell["year_ends"]]
    return [b - a for a, b in zip(ends, ends[1:])]


def gain_at(column: list[dict], nav: float, year: int) -> float:
    """What the column says a fund of `nav` made in `year`, between the rungs.

    Linear in the AUM between the two surface cells either side of the NAV,
    through the origin below the smallest rung, flat above the largest.
    Below the knee the position is the AUM, so the dollars scale with it and
    the line between rungs is the cost curve's bend; from the knee up every
    cell at a rate is the same run (section 11), so the line is flat and the
    NAV does not matter. Capacity enters only through which side of the
    knee the NAV sits on, which is the whole point of walking it this way
    rather than re-running the engine at every NAV the fund passes through.
    """
    aums = [0.0] + [c["aum"] for c in column]
    gains = [0.0] + [yearly_gains(c)[year] for c in column]
    return float(np.interp(nav, aums, gains))


def hurdle_incentive(pre: float, mark: float, perf: float, hurdle: float,
                     form: str = "hard", catch: float = 1.0) -> float:
    """The incentive fee for one year, with a hurdle in the clause.

    `pre` is the NAV after the gross and the management fee, `mark` the
    high-water mark going in, `hurdle` the year's return on the mark the
    fund has to make first. Three forms of clause are in use:

    hard      the fee is perf of what stands above the hurdle. The first
              `hurdle` of the return is the investor's whatever happens.
    soft      the fee is perf of everything above the MARK, but only in a
              year the hurdle is cleared. One dollar over the hurdle is
              the whole year's fee; one dollar under it is none.
    catch_up  the manager takes all of what stands above the hurdle until
              that equals perf of what stands above the mark, then perf
              of the rest - the private-equity waterfall. In a year big
              enough to finish the catch-up this is the plain fee; in one
              that is not, the manager has everything above the hurdle,
              which is more than the hard hurdle's perf of it and less
              than the plain fee's perf of the excess.

    `catch` is the catch-up rate: the manager's share of each dollar above
    the hurdle while catching up. 1.0 is the full waterfall above. At 0.8
    the investor keeps a fifth of every catch-up dollar, so the manager
    needs more of them to reach perf of the excess - the catch-up finishes
    at perf x (hurdle dollars) / (catch - perf) above the hurdle, against
    perf / (1 - perf) of them at the full rate - and until it does the take
    is catch x over, between the hard hurdle's perf x over and the full
    waterfall's over. A rate at or under perf never catches up, and is the
    hard hurdle at a different perf.

    With no hurdle all three are the fifth above the mark.
    """
    excess = pre - mark
    over = pre - mark * (1.0 + hurdle)
    if excess <= 0.0 or over <= 0.0:
        return 0.0
    if form == "hard":
        return perf * over
    if form == "soft":
        return perf * excess
    if form == "catch_up":
        if catch <= perf:
            return catch * over
        finish = perf * (excess - over) / (catch - perf)
        return catch * min(over, finish) + perf * max(over - finish, 0.0)
    raise ValueError(f"no hurdle form {form!r}; one of hard, soft, catch_up")


def fund_walk(column: list[dict], start: float, knee: float | None,
              mgmt: float = MGMT_FEE, perf: float = PERF_FEE,
              bars_per_year: int = TRADING_DAYS, hurdle: float = 0.0,
              form: str = "hard", cumulative: bool = False,
              catch: float = 1.0, clawback: bool | str = False,
              escrow: str = "cash", escrow_rate: float = 0.0) -> dict:
    """Run the fund on its own NAV: gains stay in, fees come out, and the
    position each year is whatever the NAV can hold.

    Section 13 charged the fee on a fixed position and took it out of the
    investor's pocket, so the desk traded the same shares whether or not
    anyone was paid. This is the other arrangement, and the usual one: the
    fund is the only pot. Each year the desk sizes on the NAV, the year's
    gross comes off the surface at that NAV, the management fee comes out
    of the NAV, a fifth of what stands above the mark follows it, and next
    year's position is sized on what is left. A fund that pays itself out
    of its own book trades a smaller book for it, and a fund that keeps its
    winnings trades a bigger one - so past the knee the gross is still
    section 11's flat dollars, but the fee basis moves every year, and
    under the knee the gross moves with it.

    `hurdle` is a yearly return on the high-water mark the fund has to
    make before the incentive is charged, prorated by bars like the
    management fee, and `form` is what happens when it does - see
    hurdle_incentive(). At 0 all three forms are the plain fifth above the
    mark that sections 13-15 charged. The hurdle is the year's, not a
    running one: a year that does not clear it is not owed it later. Like
    `escrow_rate`, it can also be a table by calendar year ({"2015":
    0.0013, ...}): the line is then that year's rate in that year, which is
    what a document that floats the hurdle to the treasury rate does, and
    the lifetime line compounds through the table the same way. A year the
    table does not name is an error, for the reason given under `escrow`.

    `cumulative` makes it a running one. The hurdle then compounds from the
    NAV the last fee was charged on (or the start) for every year since,
    so a year that misses it leaves next year's higher, and the clause is
    not cleared until the NAV stands above the whole compounded hurdle.
    The high-water mark still moves on every up year, as before; what
    compounds is the hurdle line, not the mark. `catch` is passed through
    to hurdle_incentive() for the catch-up form.

    `clawback` is the other half of the private-equity waterfall, in its
    usual terminal form: when the fund winds up, the manager's incentive
    over its whole life may not exceed what the clause would have charged
    on the whole life as one year - the final NAV with the paid incentive
    put back, against the starting capital, at the hurdle compounded over
    every year - and any excess is returned to the investor. The paid
    dollars are treated as escrowed, earning nothing, which is the usual
    assumption and the one that keeps the test arithmetic on the walk
    rather than another walk. The returned dollars go back into the final
    NAV and the investor's net, and are reported as `clawback`;
    `incentive` is what the manager keeps, `incentive_paid` what was
    charged along the way.

    `clawback="interim"` runs the same test at the end of every year, on
    the life so far: the carry paid to date against what the clause would
    charge on the years so far as one, at the hurdle compounded through
    them. What stands over the cap comes back then, into the NAV the next
    year is sized on - the fund is the only pot - and the mark rises to
    meet it, so a returned dollar is not charged as excess twice. The
    terminal test still runs at the end on what is left in escrow. True
    and "terminal" are the same thing.

    `escrow` is what the paid carry earns while it waits for the test:
    "cash" nothing, the assumption above; "fund" the fund's own net NAV
    return in every year after the one it was charged in, so the escrow
    rises and falls with the book it came out of. The test is then on the
    escrow's value, not the nominal charge: the manager keeps the cap and
    the rest of the value comes back, so `incentive` is what the manager
    keeps including the escrow's earnings, `incentive_paid` the nominal
    charges, and `escrow_value` what the escrow was worth at the test.
    "treasury" is the third place the document puts it: the escrow earns
    `escrow_rate` a year, prorated by bars like the hurdle, in every year
    after the one it was charged in, whatever the fund did. The test is
    the same test on the same value; the only difference from "fund" is
    that the growth is a number the document fixes rather than one the
    book earns. At a rate of zero it is "cash". The rate can also be a
    table by calendar year ({"2015": 0.0013, ...}): the escrow then earns
    that year's rate in that year, which is what a treasury escrow does
    over a decade that had 0.1% and 5% in it. A year the table does not
    name is an error rather than zero, because a silent zero would be the
    cash escrow wearing a different label.
    """
    if clawback not in (False, True, "terminal", "interim"):
        raise ValueError(f"no clawback {clawback!r}; one of False, True, 'terminal', 'interim'")
    if escrow not in ("cash", "fund", "treasury"):
        raise ValueError(f"no escrow {escrow!r}; one of cash, fund, treasury")
    by_year = escrow_rate if isinstance(escrow_rate, dict) else None
    hurdle_by_year = hurdle if isinstance(hurdle, dict) else None
    interim = clawback == "interim"
    nav = mark = start
    hurdle_line = start          # the cumulative hurdle's level, compounding until charged
    paid = {"management": 0.0, "incentive": 0.0, "exempt": 0.0}
    gross = 0.0
    years = {"up": 0, "charged": 0, "caught_up": 0}
    schedule = []
    crossed_down = crossed_up = None
    escrowed = 0.0               # the paid carry, at what it is worth
    returned = 0.0
    life = 1.0                   # the hurdle compounded through the years so far
    for i, (date, _, bars) in enumerate(column[0]["year_ends"]):
        sized_on = nav
        gain = gain_at(column, nav, i)
        fee = mgmt * nav * bars / bars_per_year
        pre = nav + gain - fee
        excess = max(pre - mark, 0.0)
        if hurdle_by_year is not None:
            if date[:4] not in hurdle_by_year:
                raise ValueError(f"no hurdle for {date[:4]}; the table has {sorted(hurdle_by_year)}")
            this_hurdle = hurdle_by_year[date[:4]]
        else:
            this_hurdle = hurdle
        rate = this_hurdle * bars / bars_per_year
        if cumulative and rate > 0.0:
            # the hurdle line compounds every year from the NAV the last fee
            # was charged on, this year's rate included. Written as a rate
            # on the mark so hurdle_incentive() can stay as it is; the line
            # is never under the mark, because a NAV over it would have
            # been charged and reset the line.
            hurdle_line *= 1.0 + rate
            effective = max(hurdle_line / mark - 1.0, 0.0)
        else:
            effective = rate
        incentive = hurdle_incentive(pre, mark, perf, effective, form, catch)
        # what the plain fifth would have taken and the hurdle let through
        exempt = perf * excess - incentive
        caught_up = excess > 0.0 and rate > 0.0 and abs(exempt) < 1e-6 * max(perf * excess, 1.0)
        nav = pre - incentive
        mark = max(mark, nav)
        if incentive > 0.0:
            hurdle_line = nav
        gross += gain
        paid["management"] += fee
        paid["incentive"] += incentive
        paid["exempt"] += exempt
        years["up"] += excess > 0.0
        years["charged"] += incentive > 0.0
        years["caught_up"] += caught_up
        # the escrow: last year's carry earns this year's return, then this
        # year's charge joins it
        if escrow == "fund" and sized_on > 0.0:
            escrowed *= nav / sized_on
        elif escrow == "treasury":
            if by_year is not None and date[:4] not in by_year:
                raise ValueError(f"no escrow rate for {date[:4]}; the table has {sorted(by_year)}")
            this_year = by_year[date[:4]] if by_year is not None else escrow_rate
            escrowed *= 1.0 + this_year * bars / bars_per_year
        escrowed += incentive
        life *= 1.0 + this_hurdle * bars / bars_per_year
        back = 0.0
        if interim and escrowed > 0.0:
            cap = hurdle_incentive(nav + escrowed, start, perf, life - 1.0, form, catch)
            back = max(escrowed - cap, 0.0)
            nav += back
            escrowed -= back
            returned += back
            mark = max(mark, nav)
            if incentive > 0.0:
                hurdle_line = nav
        if knee is not None:
            # Only a fund that STARTED on one side counts as crossing to the
            # other: a cell sitting on the knee rung dips under it in any
            # losing year and climbs back, which is the rung, not a crossing.
            if start > knee > nav and crossed_down is None:
                crossed_down = date[:4]
            if start < knee <= nav and crossed_up is None:
                crossed_up = date[:4]
        schedule.append({"year": date[:4], "sized_on": sized_on, "gross_gain": gain,
                         "management": fee, "incentive": incentive, "exempt": exempt,
                         "excess_over_mark": excess, "caught_up": caught_up, "nav": nav,
                         "high_water_mark": mark, "hurdle_rate_charged": effective,
                         "under_the_knee": (knee is not None and sized_on < knee),
                         "clawback": back, "lifetime_line": start * life})
    charged = paid["incentive"]
    value = escrowed + returned
    if clawback and escrowed > 0.0:
        # the whole life as one year: the hurdle compounded through every
        # year, charged or not, on the capital that came in
        cap = hurdle_incentive(nav + escrowed, start, perf, life - 1.0, form, catch)
        back = max(escrowed - cap, 0.0)
        nav += back
        escrowed -= back
        returned += back
    if clawback:
        paid["incentive"] = escrowed
    take = paid["management"] + paid["incentive"]
    return {**paid, "incentive_paid": charged, "clawback": returned, "escrow_value": value,
            "manager_take": take, "gross_pl": gross, "investor_net": gross - take,
            "investor_net_return": (gross - take) / start, "start": start, "final_nav": nav,
            "nav_change": nav / start - 1.0, "high_water_mark": mark,
            "crossed_knee_down": crossed_down, "crossed_knee_up": crossed_up,
            "years_up": years["up"], "years_charged": years["charged"],
            "years_caught_up": years["caught_up"], "schedule": schedule}


def fee_capacity(column: list[dict], knee: float | None, mgmt: float = MGMT_FEE,
                 perf: float = PERF_FEE, position_at_knee: float = 1.0) -> dict:
    """The AUM a self-paying fund drifts toward, and how fast.

    Past the knee the gross is a fixed G a year. The NAV moves by the gross
    less the fees, which is (1 - perf) x (G - mgmt x NAV) in a year the mark
    is cleared and G - mgmt x NAV in one it is not; either way it is zero at
    NAV = G / mgmt, positive under it and negative over it. So a fund past
    its knee is pulled toward G / mgmt from both sides - that is the AUM at
    which the management fee alone is the whole gross and the investor's
    net is nothing - and the incentive fee does not move the point, only
    the speed, because at the point there is nothing above the mark to take
    a fifth of. The pull is proportional, at a rate of (1 - perf) x mgmt a
    year, so the half-life of the distance is ln 2 over that: 43 years at
    two-and-twenty. G is the mean yearly gross of the cells from the knee
    up, which section 11 showed are one run.

    The knee is a rung of the grid, not the point the budget binds at; the
    dollars the budget lets the desk hold are the knee times the position
    share there (`budget_aum`), and the fee capacity over THAT is the gross
    return on the deployed position over the management fee - a ratio with
    no AUM in it, which is why it is the number to quote.
    """
    past = [c for c in column if knee is not None and c["aum"] >= knee] or [column[-1]]
    flat = float(np.mean([sum(yearly_gains(c)) / len(c["year_ends"]) for c in past]))
    rate = (1.0 - perf) * mgmt
    budget = knee * position_at_knee if knee else None
    return {"flat_gross_per_year": flat, "fee_capacity": flat / mgmt if mgmt else None,
            "knee_aum": knee, "budget_aum": budget,
            "return_on_budget": (flat / budget) if budget else None,
            "capacity_over_budget": (flat / mgmt / budget) if budget and mgmt else None,
            "drift_rate": rate, "half_life_years": float(np.log(2) / rate) if rate else None}


def self_financed_surface(rows: list[dict], knees: list[dict], crystallized: list[dict],
                          mgmt: float = MGMT_FEE, perf: float = PERF_FEE) -> list[dict]:
    """Section 13's fee beside the self-paid one, on every cell of the surface.

    The prediction, written first. Past the knee the desk's position is the
    budget, not the NAV, so the gross is the same flat dollars whichever pot
    pays, and the only thing that moves is the management-fee basis: up
    where the fund starts under its fee capacity, because the winnings it
    keeps outgrow the fee it pays, and down where it starts over it. So the
    manager's take should be above section 13's in the cells between the
    knee and G / mgmt and below it in the cells past G / mgmt - and no cell
    on the surface should be pushed back under its knee inside a decade,
    because the pull is 1.6% a year and the nearest cell above a knee is a
    factor of two away. Under the knee the gross is not flat, and a fund
    that keeps a doubling decade's winnings should grow through the knee
    before the decade is out.
    """
    knee_at = {k["participation"]: k for k in knees}
    fixed = {(c["aum"], c["participation"]): c["on_aum"] for c in crystallized}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        k = knee_at.get(rate, {})
        knee = k.get("knee_aum")
        cap = fee_capacity(col, knee, mgmt, perf, k.get("position_at_knee", 1.0))
        for r in col:
            walk = fund_walk(col, r["aum"], knee, mgmt, perf)
            pocket = fixed.get((r["aum"], rate))
            out.append({"aum": r["aum"], "participation": rate, "knee_aum": knee,
                        **{key: cap[key] for key in ("fee_capacity", "budget_aum", "flat_gross_per_year",
                                                     "return_on_budget", "capacity_over_budget",
                                                     "half_life_years")},
                        "over_fee_capacity": cap["fee_capacity"] is not None and r["aum"] > cap["fee_capacity"],
                        "fixed_gross": r["final"] - r["aum"],
                        "fixed_take": pocket["manager_take"] if pocket else None,
                        "fixed_investor_net": pocket["investor_net"] if pocket else None,
                        **{key: v for key, v in walk.items() if key != "schedule"},
                        "gross_given_up": (r["final"] - r["aum"]) - walk["gross_pl"],
                        "take_over_fixed": (walk["manager_take"] - pocket["manager_take"]) if pocket else None,
                        "schedule": walk["schedule"]})
    return out


def print_self_financed(cells: list[dict], mgmt: float = MGMT_FEE, perf: float = PERF_FEE) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    cell = {(c["aum"], c["participation"]): c for c in cells}
    print(f"\n14. PAY THE FEE OUT OF THE FUND   {mgmt:.0%} and {perf:.0%} out of the NAV, "
          "the position sized on what is left")
    print("\n   where the NAV finishes the decade, as a share of where it started "
          "(* = started past its fee capacity):")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>10.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{1 + cell[(aum, p)]['nav_change']:>8.2f}x{'*' if cell[(aum, p)]['over_fee_capacity'] else ' '}"
            for p in rates))
    print("\n   the manager's take, $m, and in brackets what it is over section 13's "
          "fee from the investor's pocket:")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>17.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{cell[(aum, p)]['manager_take'] / 1e6:>8,.0f} "
            f"({cell[(aum, p)]['take_over_fixed'] / 1e6:>+6,.0f})" for p in rates))
    print("\n   gross P&L the self-paid fund gave up against the fixed position, $m "
          "(a smaller book in the years after a loss):")
    print(f"\n{'AUM':>9} " + " ".join(f"{p:>10.0%}" for p in rates))
    for aum in aums:
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(
            f"{cell[(aum, p)]['gross_given_up'] / 1e6:>10,.0f}" for p in rates))
    print("\n   Per rate: the knee rung, the position the budget lets the desk hold, the flat gross "
          f"past the knee, and the AUM at which {mgmt:.0%} of it is that gross:")
    print(f"\n{'rate':>5} {'knee':>6} {'budget':>8} {'gross/yr':>9} {'on budget':>10} "
          f"{'fee capacity':>13} {'x budget':>9} {'crossed up':>14} {'crossed down':>14}")
    for p in rates:
        first = cell[(aums[0], p)]
        col = [cell[(a, p)] for a in aums]
        up = [f"{c['aum'] / 1e9:g}bn in {c['crossed_knee_up']}" for c in col if c["crossed_knee_up"]]
        down = [f"{c['aum'] / 1e9:g}bn in {c['crossed_knee_down']}" for c in col if c["crossed_knee_down"]]
        knee = f"{first['knee_aum'] / 1e9:.0f}bn" if first["knee_aum"] else "never"
        budget = f"{first['budget_aum'] / 1e9:.1f}bn" if first["budget_aum"] else "-"
        print(f"{p:>5.0%} {knee:>6} {budget:>8} {first['flat_gross_per_year'] / 1e6:>8,.0f}m "
              f"{first['return_on_budget'] or float('nan'):>9.1%} {first['fee_capacity'] / 1e9:>11.1f}bn "
              f"{first['capacity_over_budget'] or float('nan'):>9.1f} "
              f"{', '.join(up) or '-':>14} {', '.join(down) or '-':>14}")
    print(f"\n   The pull toward the fee capacity is {(1 - perf) * mgmt:.1%} of the distance a year, "
          f"a half-life of {cells[0]['half_life_years']:.0f} years.")
    one = cell[(aums[-1], rates[0])]
    print(f"\n   The year by year at ${aums[-1] / 1e9:.0f}bn and {rates[0]:.0%}, $m:")
    print(f"\n{'year':>6} {'sized on':>10} {'gross gain':>11} {'mgmt':>8} {'incentive':>10} {'NAV':>10}")
    for y in one["schedule"]:
        print(f"{y['year']:>6} {y['sized_on'] / 1e6:>10,.0f} {y['gross_gain'] / 1e6:>+11,.0f} "
              f"{y['management'] / 1e6:>8,.0f} {y['incentive'] / 1e6:>10,.0f} {y['nav'] / 1e6:>10,.0f}")


# Section 15: the same walk at other fee schedules. The point of attraction
# has only the management fee in it, so this is where that claim gets its
# test - and the investor's side, which section 14 did not look at.
FEE_SCHEDULES = ((0.02, 0.20), (0.01, 0.10), (0.00, 0.30), (0.02, 0.00))


def indifference_return(a: tuple, b: tuple) -> float | None:
    """The gross return on the NAV at which an investor is paid the same under
    schedule `a` as under `b`, each a (mgmt, perf) pair or a (mgmt, perf,
    hurdle) triple with a hard hurdle in it.

    In a year the mark is cleared the investor keeps (1 - perf) of the gross
    less the management fee, so with g the gross as a share of the NAV the
    two schedules pay the same at (1 - p_a)(g - m_a) = (1 - p_b)(g - m_b),
    which is g* = ((1 - p_a) m_a - (1 - p_b) m_b) / (p_b - p_a). Above g*
    the schedule with the higher incentive fee costs the investor more;
    below it the one with the higher management fee does. Two schedules
    with the same incentive fee never cross - the lower management fee is
    cheaper at every return - and that is the None.

    A hard hurdle h hands the investor perf x h of the NAV back in a year
    it is cleared, so it enters as a rebate: g* picks up (p_b h_b - p_a h_a)
    on top. Against zero-and-thirty, two-and-twenty's 16% falls by twice
    the hurdle - 6% at a 5% hurdle, and nothing at an 8% one.
    """
    (ma, pa, ha), (mb, pb, hb) = _schedule(a), _schedule(b)
    if pa == pb:
        return None
    return ((1.0 - pa) * ma - (1.0 - pb) * mb + pb * hb - pa * ha) / (pb - pa)


def _schedule(s: tuple) -> tuple:
    """(mgmt, perf) or (mgmt, perf, hurdle), as (mgmt, perf, hurdle)."""
    return (s[0], s[1], s[2] if len(s) > 2 else 0.0)


def fee_schedule_sweep(rows: list[dict], knees: list[dict],
                       schedules=FEE_SCHEDULES) -> list[dict]:
    """Section 14's walk on every cell of the surface at each fee schedule.

    The prediction, written first. The fee capacity is G / mgmt, so halving
    the management fee doubles it and dropping it removes it: at 1-and-10
    the "four to six times the position" becomes eight to twelve, and at
    0-and-30 there is no size at which the manager is the only investor,
    because an incentive fee is only ever a share of a profit. The pull is
    (1 - perf) x mgmt, so 1-and-10 drifts at 0.9% a year and 0-and-30 does
    not drift at all; 2-and-0 drifts fastest, at the full 2%. On the
    investor's side the algebra in `indifference_return` says 0-and-30 is
    the cheaper schedule below a 16% gross return on the NAV and 1-and-10
    below 7%, and no cell on the surface grosses 16% on its NAV, so the
    investor should prefer 0-and-30 in every cell and 1-and-10 in every
    cell past the AUM at which the flat gross is 7% of it. The high-water
    mark is the thing the algebra leaves out: in a cell that loses first,
    the incentive fee is not taken until the loss is made back, which is
    cheaper for the investor than the formula's share, and should bend the
    realized split toward the schedules that lean on the incentive fee.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        k = knee_at.get(rate, {})
        knee = k.get("knee_aum")
        for mgmt, perf in schedules:
            cap = fee_capacity(col, knee, mgmt, perf, k.get("position_at_knee", 1.0))
            for r in col:
                walk = fund_walk(col, r["aum"], knee, mgmt, perf)
                out.append({"mgmt": mgmt, "perf": perf, "aum": r["aum"], "participation": rate,
                            "knee_aum": knee, "fee_capacity": cap["fee_capacity"],
                            "capacity_over_budget": cap["capacity_over_budget"],
                            "half_life_years": cap["half_life_years"],
                            "flat_gross_per_year": cap["flat_gross_per_year"],
                            "over_fee_capacity": (cap["fee_capacity"] is not None
                                                  and r["aum"] > cap["fee_capacity"]),
                            **{key: walk[key] for key in ("management", "incentive", "manager_take",
                                                          "gross_pl", "investor_net", "final_nav",
                                                          "nav_change", "high_water_mark",
                                                          "crossed_knee_down", "crossed_knee_up")},
                            "ends_at_the_mark": walk["final_nav"] >= walk["high_water_mark"] * (1 - 1e-12),
                            "gross_on_nav_per_year": walk["gross_pl"] / r["aum"] / len(walk["schedule"]),
                            "investor_share": (walk["investor_net"] / walk["gross_pl"]
                                               if walk["gross_pl"] > 0 else None)})
    return out


def schedule_comparison(cells: list[dict], base: tuple = (MGMT_FEE, PERF_FEE)) -> list[dict]:
    """Each schedule against the base, cell by cell: who is paid more, and
    whether the sign is the one the indifference return says.

    The algebra's call for a cell is made on the decade's mean gross as a
    share of the starting NAV; the realized call is the walk's investor net.
    They differ where the high-water mark or a moving NAV got between the
    formula and the fund, and `agrees` counts how often that mattered.
    """
    by = {(c["mgmt"], c["perf"], c["aum"], c["participation"]): c for c in cells}
    out = []
    for c in cells:
        if (c["mgmt"], c["perf"]) == base:
            continue
        ref = by[(base[0], base[1], c["aum"], c["participation"])]
        g_star = indifference_return(base, (c["mgmt"], c["perf"]))
        if g_star is None:
            # same incentive fee: the lower management fee is cheaper, full stop
            predicted = c["mgmt"] < base[0]
        else:
            # above g* the higher incentive fee costs more, below it the
            # higher management fee does; which schedule that favours
            # depends on which side of the base this one sits
            higher_perf = c["perf"] > base[1]
            predicted = (ref["gross_on_nav_per_year"] < g_star) == higher_perf
        gap = c["investor_net"] - ref["investor_net"]
        # to the dollar: a cell no year's gross clears the fee in is charged
        # no incentive under either schedule, and the two are the same fee
        tie = abs(gap) < 1.0
        realized = gap > 0
        out.append({"mgmt": c["mgmt"], "perf": c["perf"], "aum": c["aum"],
                    "participation": c["participation"],
                    "indifference_return": g_star,
                    "indifference_aum": (c["flat_gross_per_year"] / g_star
                                         if g_star and g_star > 0 else None),
                    "gross_on_nav_per_year": ref["gross_on_nav_per_year"],
                    "investor_net_over_base": gap,
                    "take_over_base": c["manager_take"] - ref["manager_take"],
                    "investor_prefers_this": realized, "tie": tie,
                    "algebra_prefers_this": predicted,
                    "agrees": tie or realized == predicted})
    return out


def print_fee_schedules(cells: list[dict], comparison: list[dict],
                        base: tuple = (MGMT_FEE, PERF_FEE)) -> None:
    schedules = sorted({(c["mgmt"], c["perf"]) for c in cells}, key=lambda s: (-s[0], s[1]))
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    cell = {(c["mgmt"], c["perf"], c["aum"], c["participation"]): c for c in cells}
    label = {s: f"{s[0] * 100:g}-and-{s[1] * 100:g}" for s in schedules}
    print("\n15. THE SAME WALK AT OTHER FEE SCHEDULES   "
          f"{', '.join(label[s] for s in schedules)}, out of the NAV")
    print("\n   Per schedule and rate: the fee capacity as a multiple of the position, "
          "and the half-life of the pull toward it:")
    print(f"\n{'rate':>5} " + " ".join(f"{label[s]:>19}" for s in schedules))
    for p in rates:
        parts = []
        for s in schedules:
            c = cell[(s[0], s[1], aums[0], p)]
            if c["fee_capacity"] is None:
                parts.append(f"{'none':>12} {'-':>6}")
            elif c["capacity_over_budget"] is None:
                # no knee on this column, so no position to quote it against
                parts.append(f"{c['fee_capacity'] / 1e9:>10.1f}bn {c['half_life_years']:>6.0f}y")
            else:
                parts.append(f"{c['capacity_over_budget']:>9.1f}x {c['half_life_years']:>6.0f}y")
        print(f"{p:>5.0%} " + " ".join(f"{x:>19}" for x in parts))
    print("\n   The investor's decade, net of fees, $m, at each schedule "
          "(* = started past the schedule's fee capacity):")
    for s in schedules:
        print(f"\n   {label[s]}")
        print(f"{'AUM':>9} " + " ".join(f"{p:>10.0%}" for p in rates))
        for aum in aums:
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(
                f"{cell[(s[0], s[1], aum, p)]['investor_net'] / 1e6:>9,.0f}"
                f"{'*' if cell[(s[0], s[1], aum, p)]['over_fee_capacity'] else ' '}" for p in rates))
    print(f"\n   The investor's share of the gross, where there was one, at {label[base]} "
          "against the others (same cells, same gross):")
    print(f"\n{'AUM':>9} " + " ".join(f"{label[s]:>12}" for s in schedules))
    for aum in aums:
        mid = rates[len(rates) // 2]
        row = []
        for s in schedules:
            share = cell[(s[0], s[1], aum, mid)]["investor_share"]
            row.append(f"{share:>11.0%} " if share is not None else f"{'-':>12}")
        print(f"{aum / 1e9:>7.1f}bn " + " ".join(row) + f"   (at {mid:.0%})")
    print(f"\n   Against {label[base]}: the indifference gross return on the NAV, the AUM at "
          "which the flat gross is that return, and how often the walk agreed with the algebra:")
    print(f"\n{'schedule':>12} {'g*':>6} {'rate':>5} {'indiff. AUM':>12} {'investor better':>16} "
          f"{'ties':>5} {'agrees':>7} {'of':>3}")
    for s in schedules:
        if s == base:
            continue
        for p in rates:
            rows = [c for c in comparison if (c["mgmt"], c["perf"]) == s and c["participation"] == p]
            g = rows[0]["indifference_return"]
            ind = rows[0]["indifference_aum"]
            better = sum(c["investor_prefers_this"] for c in rows)
            ties = sum(c["tie"] for c in rows)
            agree = sum(c["agrees"] for c in rows)
            # a g* at or under zero is a schedule the investor prefers at any profit
            g_text = "never" if g is None else ("any" if g <= 0 else f"{g:.0%}")
            print(f"{label[s]:>12} {g_text:>6} {p:>5.0%} "
                  f"{f'{ind / 1e9:.1f}bn' if ind else '-':>12} {better:>7} of {len(rows):<5} "
                  f"{ties:>5} {agree:>7} {len(rows):>3}")
    worst = max(cells, key=lambda c: c["manager_take"])
    print(f"\n   The largest take on the surface is {label[(worst['mgmt'], worst['perf'])]} at "
          f"${worst['aum'] / 1e9:.0f}bn and {worst['participation']:.0%}: "
          f"${worst['manager_take'] / 1e6:,.0f}m on ${worst['gross_pl'] / 1e6:,.0f}m gross.")


# Section 16: a hurdle in the clause. Section 15's identity says the mark
# decides when the investor pays and not how much; a hurdle is the other
# thing an incentive clause usually has in it, and the question is which
# of the two it moves. 2% is a cash rate, 5% and 8% are the preferred
# returns private funds quote.
HURDLES = (0.0, 0.02, 0.05, 0.08)
HURDLE_FORMS = ("hard", "soft", "catch_up")
HURDLE_SCHEDULES = ((0.0, 0.30), (0.02, 0.20))


def hurdle_sweep(rows: list[dict], knees: list[dict], hurdles=HURDLES,
                 forms=HURDLE_FORMS, schedules=HURDLE_SCHEDULES) -> list[dict]:
    """Section 14's walk on every cell with a hurdle in the incentive clause,
    at zero-and-thirty, where section 15 found the split is a constant, and
    at two-and-twenty.

    The prediction, written first, and the first half of it is the one the
    Nov 10 note made: by section 15's identity a hurdle cannot change how
    much the investor pays if the fund ends on its mark, only when. That
    is wrong, and it is wrong for a reason worth having: the identity rests
    on the mark moving by (1 - perf) of what was charged, so that every
    dollar above the mark is charged once. A hurdle lets some of those
    dollars through uncharged, and the mark moves up by them all the same -
    so they are never charged later. The hurdle is an exemption, not a
    delay. Precisely: with no management fee, in every cell that ends on
    its mark, the investor's share is (1 - perf) plus the exempt dollars
    over the gross, whatever the form of the clause.

    How much is exempt depends on the form. HARD exempts perf x hurdle x
    mark in every charged year, so the share rises in every cell with a
    charged year, by more the smaller the gross on the NAV - and past the
    AUM where the flat gross is the hurdle on the NAV (G / h, the mirror
    of the fee capacity G / mgmt) nothing is charged at all and the
    investor keeps everything. SOFT exempts whole years: the ones that
    cleared the mark but not the hurdle. On a tape with 2021 and 2024 in
    it, most years either clear a 5% hurdle by a distance or miss it by
    one, so the soft share should be either 70% or well above it, with
    little between. CATCH_UP restores the plain fee in a year whose excess
    over the mark is at least hurdle / (1 - perf) of the mark - 7.1% at a
    5% hurdle and 30% - and is the hard hurdle in any other year; so it
    should put the share back on (1 - perf) in the cells near the knee,
    where the gross on the NAV is 10-12%, and leave the hard hurdle's
    share standing past the hurdle capacity.

    At two-and-twenty the hurdle does not move the fee capacity, which is
    where the management fee is the whole gross and nothing is ever above
    the mark to hurdle. It does change the investor's answer to section 15:
    a hard hurdle is a rebate of perf x hurdle of the NAV, so the
    indifference return against zero-and-thirty falls by twice the hurdle,
    from 16% to 6% at a 5% hurdle, and the cells near the knee gross more
    than 6% on the NAV. With a 5% hurdle the investor should prefer
    two-and-twenty in those cells and zero-and-thirty everywhere else; with
    an 8% hurdle g* is zero and two-and-twenty should win every cell with
    a profit in it - in the years it is charged. In the years it is not,
    the 2% is still paid, which is where the algebra on the mean and the
    walk should part.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        k = knee_at.get(rate, {})
        knee = k.get("knee_aum")
        for mgmt, perf in schedules:
            cap = fee_capacity(col, knee, mgmt, perf, k.get("position_at_knee", 1.0))
            flat = cap["flat_gross_per_year"]
            for form in forms:
                for h in hurdles:
                    for r in col:
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h, form=form)
                        gross = w["gross_pl"]
                        share = w["investor_net"] / gross if gross > 0 else None
                        out.append({"mgmt": mgmt, "perf": perf, "hurdle": h, "form": form,
                                    "aum": r["aum"], "participation": rate, "knee_aum": knee,
                                    "fee_capacity": cap["fee_capacity"],
                                    "hurdle_capacity": flat / h if h else None,
                                    "over_hurdle_capacity": bool(h) and r["aum"] > flat / h,
                                    **{key: w[key] for key in ("management", "incentive", "exempt",
                                                               "manager_take", "gross_pl",
                                                               "investor_net", "final_nav",
                                                               "nav_change", "years_up",
                                                               "years_charged", "years_caught_up")},
                                    "ends_at_the_mark": w["final_nav"] >= w["high_water_mark"] * (1 - 1e-12),
                                    "gross_on_nav_per_year": gross / r["aum"] / len(w["schedule"]),
                                    "investor_share": share,
                                    "share_over_plain": (share - (1.0 - perf)) if share is not None else None,
                                    "exempt_share": (w["exempt"] / gross) if gross > 0 else None})
    return out


def hurdle_verdicts(cells: list[dict]) -> dict:
    """The predictions in hurdle_sweep's docstring, scored on the cells.

    Only the no-management-fee cells with a hurdle and a profit are read,
    because the identity is about the incentive fee alone; the
    two-and-twenty side is scored by hurdle_comparison().
    """
    free = [c for c in cells if c["mgmt"] == 0.0 and c["hurdle"] > 0 and c["gross_pl"] > 0]
    on_mark = [c for c in free if c["ends_at_the_mark"]]
    identity = sum(abs(c["investor_share"] - (1.0 - c["perf"]) - c["exempt_share"]) < 1e-9
                   for c in on_mark)
    hard = [c for c in free if c["form"] == "hard"]
    charged = [c for c in hard if c["years_charged"] > 0]
    past = [c for c in hard if c["over_hurdle_capacity"]]
    soft = [c for c in free if c["form"] == "soft"]
    cu = [c for c in free if c["form"] == "catch_up"]
    by_hard = {(c["hurdle"], c["aum"], c["participation"]): c for c in hard}
    every_year = [c for c in cu if c["years_caught_up"] == c["years_up"]]
    no_year = [c for c in cu if c["years_caught_up"] == 0]
    return {
        "cells_read": len(free),
        # 1. the exempt sum is the whole of the hurdle's effect on the amount
        "on_the_mark": len(on_mark),
        "share_is_plain_plus_exempt": identity,
        "exempt_somewhere": sum(c["exempt"] > 0 for c in on_mark),
        # 2. hard: above the plain share wherever a year was charged, all of
        #    it wherever none was, and nothing charged past G / h
        "hard_charged": len(charged),
        "hard_share_above_plain": sum(c["share_over_plain"] > 1e-9 for c in charged),
        "hard_uncharged_keep_everything": sum(c["investor_share"] == 1.0
                                              for c in hard if c["years_charged"] == 0),
        "hard_past_hurdle_capacity": len(past),
        "hard_past_capacity_uncharged": sum(c["years_charged"] == 0 for c in past),
        # 3. soft: whole years, so the share is the plain one or well above it
        "soft_on_plain": sum(abs(c["share_over_plain"]) < 1e-9 for c in soft),
        "soft_above_plain": sum(c["share_over_plain"] > 1e-9 for c in soft),
        "soft_within_five_points": sum(1e-9 < c["share_over_plain"] < 0.05 for c in soft),
        # 4. catch-up: the plain fee where every up year caught up, the hard
        #    hurdle where none did
        "catch_up_every_year": len(every_year),
        "catch_up_restores_plain": sum(abs(c["share_over_plain"]) < 1e-9 for c in every_year),
        "catch_up_no_year": len(no_year),
        "catch_up_is_hard": sum(abs(c["investor_net"]
                                    - by_hard[(c["hurdle"], c["aum"], c["participation"])]["investor_net"]) < 1.0
                                for c in no_year),
        "catch_up_no_year_charged": sum(c["years_charged"] > 0 for c in no_year),
        "catch_up_take_above_hard": sum(c["incentive"]
                                        > by_hard[(c["hurdle"], c["aum"], c["participation"])]["incentive"] + 1.0
                                        for c in no_year if c["years_charged"] > 0),
    }


def hurdle_comparison(cells: list[dict], base: tuple = (0.0, 0.30),
                      against: tuple = (MGMT_FEE, PERF_FEE), form: str = "hard") -> list[dict]:
    """Two-and-twenty with a hurdle against plain zero-and-thirty, cell by
    cell, scored the way section 15 scored the schedules: the algebra's call
    is made on the decade's mean gross on the starting NAV, the realized
    call on the walk's investor net."""
    ref = {(c["aum"], c["participation"]): c for c in cells
           if (c["mgmt"], c["perf"], c["hurdle"]) == (*base, 0.0) and c["form"] == form}
    out = []
    for c in cells:
        if (c["mgmt"], c["perf"]) != against or c["form"] != form or c["hurdle"] == 0.0:
            continue
        r = ref[(c["aum"], c["participation"])]
        g_star = indifference_return(base, (*against, c["hurdle"]))
        gap = c["investor_net"] - r["investor_net"]
        # the gap is a bill and a book: what the hurdled schedule charged
        # over the base, and what the fund grossed over it on the NAV the
        # fees left it. The algebra is a statement about the bill on one
        # gross, so it is scored on the bill as well as on the net.
        bill = c["manager_take"] - r["manager_take"]
        book = c["gross_pl"] - r["gross_pl"]
        predicted = r["gross_on_nav_per_year"] > g_star
        out.append({"hurdle": c["hurdle"], "aum": c["aum"], "participation": c["participation"],
                    "indifference_return": g_star,
                    "gross_on_nav_per_year": r["gross_on_nav_per_year"],
                    "investor_net_over_base": gap, "take_over_base": bill,
                    "gross_over_base": book, "investor_prefers_hurdled": gap > 0,
                    "bill_is_cheaper": bill < 0, "algebra_prefers_hurdled": predicted,
                    "years_charged": c["years_charged"], "years_up": c["years_up"],
                    "agrees": (gap > 0) == predicted, "agrees_on_the_bill": (bill < 0) == predicted})
    return out


def print_hurdles(cells: list[dict], verdicts: dict, comparison: list[dict]) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    forms = [f for f in HURDLE_FORMS if any(c["form"] == f for c in cells)]
    cell = {(c["mgmt"], c["perf"], c["form"], c["hurdle"], c["aum"], c["participation"]): c
            for c in cells}
    mid = rates[len(rates) // 2]
    free = next(((m, p) for m, p, *_ in cell if m == 0.0), None)
    print(f"\n16. A HURDLE IN THE CLAUSE   {', '.join(f'{h:.0%}' for h in hurdles)} on the mark, "
          f"{', '.join(forms)}, at {mid:.0%} participation")
    if free:
        m, p = free
        print(f"\n   The investor's share of the gross at {m * 100:g}-and-{p * 100:g}, "
              f"which is {1 - p:.0%} with no hurdle in every cell (section 15):")
        print(f"\n{'AUM':>9} " + " ".join(f"{f'{f} {h:.0%}':>14}" for f in forms for h in hurdles if h > 0))
        for aum in aums:
            row = []
            for f in forms:
                for h in hurdles:
                    if h == 0:
                        continue
                    c = cell[(m, p, f, h, aum, mid)]
                    s = c["investor_share"]
                    row.append(f"{s:>12.1%}{'*' if c['over_hurdle_capacity'] else ' '} " if s is not None else f"{'-':>14}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
        print("\n   (* = past the AUM at which the flat gross is the hurdle on the NAV)")
        print(f"\n   Exempt from the incentive fee across all {len(aums) * len(rates)} cells, $m, "
              f"and years charged of years up, at {mid:.0%}:")
        print(f"\n{'form':>9} " + " ".join(f"{h:>18.0%}" for h in hurdles if h > 0))
        for f in forms:
            parts = []
            for h in hurdles:
                if h == 0:
                    continue
                these = [c for c in cells if (c["mgmt"], c["perf"], c["form"], c["hurdle"]) == (m, p, f, h)]
                ex = sum(c["exempt"] for c in these) / 1e6
                at_mid = [c for c in these if c["participation"] == mid]
                yrs = f"{sum(c['years_charged'] for c in at_mid)}/{sum(c['years_up'] for c in at_mid)}"
                parts.append(f"{ex:>10,.0f} {yrs:>7}")
            print(f"{f:>9} " + " ".join(parts))
    v = verdicts
    print(f"\n   The identity, read on the {v['on_the_mark']} cells that end on their mark: "
          f"share = (1 - perf) + exempt / gross in {v['share_is_plain_plus_exempt']}, "
          f"exempt > 0 in {v['exempt_somewhere']}.")
    print(f"   Hard: above the plain share in {v['hard_share_above_plain']} of {v['hard_charged']} "
          f"charged cells; past the hurdle capacity {v['hard_past_capacity_uncharged']} of "
          f"{v['hard_past_hurdle_capacity']} cells were never charged.")
    print(f"   Soft: on the plain share in {v['soft_on_plain']}, above it in {v['soft_above_plain']}, "
          f"within five points of it in {v['soft_within_five_points']}.")
    print(f"   Catch-up: every up year caught up in {v['catch_up_every_year']} cells, and the plain "
          f"share is back in {v['catch_up_restores_plain']}; no year caught up in "
          f"{v['catch_up_no_year']}, {v['catch_up_is_hard']} of those are the hard hurdle to the dollar, "
          f"and in the {v['catch_up_no_year_charged']} that charged anything the take is above "
          f"the hard hurdle's in {v['catch_up_take_above_hard']}.")
    if comparison:
        print("\n   Two-and-twenty with a hard hurdle against plain zero-and-thirty: g*, how many "
              "cells the investor prefers the hurdled two-and-twenty in on the net and on the "
              "bill alone, and the algebra's score on each:")
        print(f"\n{'hurdle':>7} {'g*':>6} {'algebra':>8} {'net':>5} {'agrees':>7} {'bill':>5} {'agrees':>7} {'of':>3}")
        for h in sorted({c["hurdle"] for c in comparison}):
            rows = [c for c in comparison if c["hurdle"] == h]
            print(f"{h:>7.0%} {rows[0]['indifference_return']:>6.1%} "
                  f"{sum(c['algebra_prefers_hurdled'] for c in rows):>8} "
                  f"{sum(c['investor_prefers_hurdled'] for c in rows):>5} "
                  f"{sum(c['agrees'] for c in rows):>7} "
                  f"{sum(c['bill_is_cheaper'] for c in rows):>5} "
                  f"{sum(c['agrees_on_the_bill'] for c in rows):>7} {len(rows):>3}")
        cheaper = [c for c in comparison if c["bill_is_cheaper"]]
        if cheaper:
            worst = min(cheaper, key=lambda c: c["gross_over_base"])
            print(f"\n   Where the bill is cheaper the book is smaller: at ${worst['aum'] / 1e9:g}bn, "
                  f"{worst['participation']:.0%} and a {worst['hurdle']:.0%} hurdle the hurdled fund "
                  f"paid ${-worst['take_over_base'] / 1e6:,.0f}m less and grossed "
                  f"${-worst['gross_over_base'] / 1e6:,.0f}m less, on the NAV the 2% left it.")


# ---------- 17. the hurdle that compounds, and the catch-up that does not finish ----------

CATCH_RATES = (1.0, 0.8, 0.5)
HURDLE_VARIANTS = ("hard", "cumulative", "catch_up 100%", "catch_up 80%", "catch_up 50%")


def _variant(name: str) -> dict:
    """fund_walk() keywords for one named clause."""
    if name == "hard":
        return {"form": "hard"}
    if name == "cumulative":
        return {"form": "hard", "cumulative": True}
    if name.startswith("catch_up "):
        return {"form": "catch_up", "catch": float(name.split()[1].rstrip("%")) / 100.0}
    if name.startswith("cumulative catch_up "):
        # section 18: the two clauses of section 17 in one document
        return {**_variant(name[len("cumulative "):]), "cumulative": True}
    raise ValueError(f"no hurdle variant {name!r}")


def hurdle_variant_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                         variants=HURDLE_VARIANTS, schedule=(0.0, 0.30)) -> list[dict]:
    """Section 16's walk at zero-and-thirty with the two clauses the Nov 12
    note left on the list: a hurdle that compounds until it is cleared, and
    a catch-up that gives the manager less than every dollar.

    Predictions, written first.

    CUMULATIVE charges no more than the yearly hurdle in any cell, and
    strictly less in every cell the yearly clause charged anything: the
    line only ever stands above the yearly hurdle, because it compounds
    through the down years and through the up years that missed, while
    the yearly hurdle restarts from the mark each January. The identity of
    section 16 survives it - share = (1 - perf) + exempt / gross wherever
    the fund ends on its mark - because the mark's mechanics are untouched.
    The gap should open with the hurdle and with the AUM: a decade with
    three down years in it compounds an 8% line by a quarter before the
    first charge, and past the knee the flat gross on a big NAV cannot
    climb a line that grows faster than it does. So at 8% the cumulative
    clause should pay the manager nothing in most cells, where the yearly
    one still charged 2021 and 2024.

    A PARTIAL CATCH-UP sits between the hard hurdle and the full waterfall
    in every cell, in both regimes: while catching up it takes catch x over
    (0.8 of it against 1.0 and 0.3), and it needs more dollars over the
    hurdle to finish - perf x H / (catch - perf), which is 0.6 H at 80% and
    1.5 H at 50% against 0.43 H at the full rate. So the cells that are
    back on the plain 70.0% share - 16 of 42 at 5% with the full waterfall -
    should fall at 80% and fall again at 50%, and never rise.
    """
    knee_at = {k["participation"]: k for k in knees}
    mgmt, perf = schedule
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for name in variants:
                for r in col:
                    w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h, **_variant(name))
                    gross = w["gross_pl"]
                    share = w["investor_net"] / gross if gross > 0 else None
                    out.append({"variant": name, "hurdle": h, "aum": r["aum"], "participation": rate,
                                "mgmt": mgmt, "perf": perf,
                                **{key: w[key] for key in ("incentive", "exempt", "manager_take",
                                                           "gross_pl", "investor_net", "final_nav",
                                                           "years_up", "years_charged",
                                                           "years_caught_up")},
                                "ends_at_the_mark": w["final_nav"] >= w["high_water_mark"] * (1 - 1e-12),
                                "investor_share": share,
                                "exempt_share": (w["exempt"] / gross) if gross > 0 else None,
                                "highest_line": max(y["hurdle_rate_charged"] for y in w["schedule"])})
    return out


def hurdle_variant_verdicts(cells: list[dict]) -> dict:
    """The predictions in hurdle_variant_sweep's docstring, scored."""
    key = lambda c: (c["hurdle"], c["aum"], c["participation"])
    by = {}
    for c in cells:
        by.setdefault(c["variant"], {})[key(c)] = c
    hard, cum = by.get("hard", {}), by.get("cumulative", {})
    pairs = [(hard[k], cum[k]) for k in hard if k in cum]
    charged = [(y, c) for y, c in pairs if y["incentive"] > 0]
    tol = lambda c: 1e-6 * max(c["gross_pl"], 1.0)
    profit = [c for c in cells if c["gross_pl"] > 0]
    on_mark = [c for c in profit if c["ends_at_the_mark"]]
    hurdles = sorted({c["hurdle"] for c in cells})
    top = max(hurdles)
    cum_top = [c for c in cum.values() if c["hurdle"] == top]
    hard_top = [c for c in hard.values() if c["hurdle"] == top]

    catch = {name: by.get(name, {}) for name in HURDLE_VARIANTS if name.startswith("catch_up")}
    full = catch.get("catch_up 100%", {})
    between = 0
    between_of = 0
    restores = {}
    for name, cells_of in catch.items():
        restores[name] = {h: sum(1 for c in cells_of.values() if c["hurdle"] == h and c["years_up"] > 0
                                 and c["years_caught_up"] == c["years_up"]) for h in hurdles}
        if name == "catch_up 100%":
            continue
        for k, c in cells_of.items():
            if k in hard and k in full:
                between_of += 1
                lo, hi = sorted((hard[k]["incentive"], full[k]["incentive"]))
                between += lo - tol(c) <= c["incentive"] <= hi + tol(c)
    order = [restores[n] for n in ("catch_up 100%", "catch_up 80%", "catch_up 50%") if n in restores]
    falls = all(a[h] >= b[h] for a, b in zip(order, order[1:]) for h in hurdles)
    return {
        "cells_paired": len(pairs),
        "cumulative_no_more_than_yearly": sum(c["incentive"] <= y["incentive"] + tol(y) for y, c in pairs),
        "yearly_charged": len(charged),
        "cumulative_strictly_less_where_charged": sum(c["incentive"] < y["incentive"] - tol(y)
                                                      for y, c in charged),
        "on_the_mark": len(on_mark),
        "share_is_plain_plus_exempt": sum(abs(c["investor_share"] - (1.0 - c["perf"]) - c["exempt_share"]) < 1e-9
                                          for c in on_mark),
        "cells_read": len(profit),
        "top_hurdle": top,
        "cumulative_uncharged_at_top": sum(c["incentive"] == 0.0 for c in cum_top),
        "yearly_uncharged_at_top": sum(c["incentive"] == 0.0 for c in hard_top),
        "cells_at_top": len(cum_top),
        "partial_between_hard_and_full": between,
        "partial_cells": between_of,
        "restores_plain": {name: {f"{h:.0%}": n for h, n in r.items()} for name, r in restores.items()},
        "restores_fall_with_the_rate": falls,
    }


def print_hurdle_variants(cells: list[dict], verdicts: dict) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    mid = rates[len(rates) // 2]
    cell = {(c["variant"], c["hurdle"], c["aum"], c["participation"]): c for c in cells}
    mgmt, perf = cells[0]["mgmt"], cells[0]["perf"]
    print(f"\n17. THE HURDLE THAT COMPOUNDS, AND THE CATCH-UP THAT DOES NOT FINISH   "
          f"{mgmt * 100:g}-and-{perf * 100:g}, at {mid:.0%} participation")
    for h in hurdles:
        print(f"\n   {h:.0%} hurdle - the investor's share of the gross, and the years charged of years up:")
        print(f"\n{'AUM':>9} " + " ".join(f"{v:>16}" for v in HURDLE_VARIANTS))
        for aum in aums:
            row = []
            for v in HURDLE_VARIANTS:
                c = cell.get((v, h, aum, mid))
                if c is None or c["investor_share"] is None:
                    row.append(f"{'-':>16}")
                else:
                    row.append(f"{c['investor_share']:>9.1%} {c['years_charged']:>2}/{c['years_up']:<2} ")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
        take = {v: sum(c["incentive"] for c in cells if c["variant"] == v and c["hurdle"] == h) / 1e9
                for v in HURDLE_VARIANTS}
        print(f"\n   manager's incentive across all {len(aums) * len(rates)} cells, $bn: "
              + ", ".join(f"{v} {t:,.1f}" for v, t in take.items()))
    v = verdicts
    print(f"\n   Cumulative against yearly: no more in {v['cumulative_no_more_than_yearly']} of "
          f"{v['cells_paired']} cells, strictly less in {v['cumulative_strictly_less_where_charged']} "
          f"of the {v['yearly_charged']} the yearly clause charged. At {v['top_hurdle']:.0%} the "
          f"cumulative clause charged nothing in {v['cumulative_uncharged_at_top']} of "
          f"{v['cells_at_top']} cells, the yearly one in {v['yearly_uncharged_at_top']}.")
    print(f"   The identity: share = (1 - perf) + exempt / gross in {v['share_is_plain_plus_exempt']} "
          f"of the {v['on_the_mark']} cells that end on their mark.")
    print(f"   Partial catch-up between the hard hurdle and the full waterfall in "
          f"{v['partial_between_hard_and_full']} of {v['partial_cells']} cells. Cells back on the "
          f"plain share, by rate and hurdle: {v['restores_plain']}"
          f"{' - falling with the rate' if v['restores_fall_with_the_rate'] else ' - NOT falling with the rate'}.")


# ---------- 18. the clauses stacked, and the clawback ----------

STACKED_VARIANTS = ("hard", "cumulative", "catch_up 100%", "cumulative catch_up 100%",
                    "cumulative catch_up 80%", "cumulative catch_up 50%")


def stacked_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                  variants=STACKED_VARIANTS, schedule=(0.0, 0.30)) -> list[dict]:
    """Section 17's two clauses in one document, and the clawback under all
    of them, at zero-and-thirty on every cell.

    Section 17 ran the compounding hurdle and the partial catch-up as
    alternatives. The private-equity document has both: the preferred
    return compounds until it is cleared, and when it is the manager takes
    the catch-up. fund_walk() could already do that - cumulative=True with
    form="catch_up" - and nobody had run it. And the other half of that
    document is the clawback: at wind-up the manager's carry over the
    fund's life may not exceed what the clause would charge on the life as
    one year, and the excess comes back. Every variant here runs with and
    without it.

    Predictions, written first.

    STACKING. The catch-up changes the size of a charge and never whether
    there is one, because it only acts above the line and the line is the
    cumulative hurdle's whatever the form. So the stacked clause charges
    exactly the years the cumulative hurdle charges, in every cell at every
    rate, and takes more in every cell the cumulative hurdle charged
    anything, because a catch-up above the line is at least perf of what
    stands over it. The years it does charge on this tape are 2021 and
    2024, which clear the catch-up at any rate section 17 could hold, so
    in those years it takes the plain fee on the whole excess over the
    mark; what it cannot touch are the years the line was not cleared,
    whose dollars section 17 found are the bulk. So across the surface the
    stacked clause should land under half-way from the cumulative hurdle
    toward the yearly catch-up - under $20bn at 5%, against $10.6bn and
    $47.2bn - and the cells back on exactly 70.0% should be fewer than
    section 17's 10, 5 and 1 at every rate, because the line is higher.

    THE IDENTITY. Share = (1 - perf) + exempt / gross in every cell on its
    mark, as in sections 16 and 17, and with the clawback the returned
    dollars are exempt dollars by another name: share = (1 - perf) +
    (exempt + clawback) / gross.

    THE CLAWBACK ON THE YEARLY HURDLE bites in most cells, and that is the
    finding to expect. A yearly hard hurdle exempts perf x h x mark in a
    charged year and nothing in any other, while the lifetime test
    compounds the hurdle through all ten years; four charged years of ten
    exempt less than a decade of preferred return, so the paid carry stands
    over the cap. It should bite in more than half the cells the yearly
    clause charged at 5%, in every charged cell at 8%, and at 8% return
    everything in the cells whose decade's gross is under the lifetime
    hurdle - 1.08 to the tenth less one, 116% of the capital - which is
    the top of the surface, where the gross on the NAV is lowest. A yearly
    hurdle with a terminal clawback is a lifetime hurdle collected late.

    THE CLAWBACK ON THE CUMULATIVE HURDLE bites nowhere, hard or stacked:
    the compounding line exempts every missed year's dollars whole, which
    is more than the lifetime test exempts, so the paid carry is under the
    cap in all 126 cells of each. On the yearly catch-up it bites only
    where the decade's profit does not finish the lifetime catch-up, which
    is the same top-of-surface cells and none near the knee: every cell it
    bites should sit in the bottom half of the surface by gross on the NAV.
    """
    knee_at = {k["participation"]: k for k in knees}
    mgmt, perf = schedule
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for name in variants:
                for claw in (False, True):
                    for r in col:
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h, clawback=claw,
                                      **_variant(name))
                        gross = w["gross_pl"]
                        share = w["investor_net"] / gross if gross > 0 else None
                        out.append({"variant": name, "clawback_clause": claw, "hurdle": h,
                                    "aum": r["aum"], "participation": rate, "mgmt": mgmt, "perf": perf,
                                    **{key: w[key] for key in ("incentive", "incentive_paid", "clawback",
                                                               "exempt", "manager_take", "gross_pl",
                                                               "investor_net", "final_nav", "years_up",
                                                               "years_charged", "years_caught_up")},
                                    "ends_at_the_mark": w["final_nav"] >= w["high_water_mark"] * (1 - 1e-12),
                                    "investor_share": share,
                                    "gross_on_nav_per_year": gross / r["aum"] / len(w["schedule"]),
                                    "exempt_share": (w["exempt"] / gross) if gross > 0 else None,
                                    "returned_share": (w["clawback"] / gross) if gross > 0 else None})
    return out


def stacked_verdicts(cells: list[dict]) -> dict:
    """The predictions in stacked_sweep's docstring, scored."""
    key = lambda c: (c["hurdle"], c["aum"], c["participation"])
    by = {}
    for c in cells:
        by.setdefault((c["variant"], c["clawback_clause"]), {})[key(c)] = c
    plain = lambda name: by.get((name, False), {})
    clawed = lambda name: by.get((name, True), {})
    tol = lambda c: 1e-6 * max(c["gross_pl"], 1.0)
    hurdles = sorted({c["hurdle"] for c in cells})
    top = max(hurdles)
    cum = plain("cumulative")
    stacked = {name: plain(name) for name in STACKED_VARIANTS if name.startswith("cumulative catch_up")}
    full = stacked.get("cumulative catch_up 100%", {})

    # stacking: the same years, more dollars, and under half-way
    same_years = sum(c["years_charged"] == cum[k]["years_charged"]
                     for cells_of in stacked.values() for k, c in cells_of.items() if k in cum)
    same_years_of = sum(1 for cells_of in stacked.values() for k in cells_of if k in cum)
    cum_charged = [k for k, c in cum.items() if c["incentive"] > 0]
    more = sum(full[k]["incentive"] > cum[k]["incentive"] + tol(cum[k]) for k in cum_charged if k in full)
    yearly_catch = plain("catch_up 100%")
    take = lambda cells_of, h: sum(c["incentive"] for k, c in cells_of.items() if k[0] == h)
    toward = {}
    for h in hurdles:
        lo, hi, mid = take(cum, h), take(yearly_catch, h), take(full, h)
        toward[f"{h:.0%}"] = (mid - lo) / (hi - lo) if hi > lo else None
    restores = {name: {f"{h:.0%}": sum(1 for c in cells_of.values() if c["hurdle"] == h and c["years_up"] > 0
                                       and c["years_caught_up"] == c["years_up"]) for h in hurdles}
                for name, cells_of in stacked.items()}
    yearly_restores = {f"{h:.0%}": sum(1 for c in yearly_catch.values() if c["hurdle"] == h
                                       and c["years_up"] > 0 and c["years_caught_up"] == c["years_up"])
                       for h in hurdles}
    fewer = all(restores[n][h] <= yearly_restores[h] for n in restores for h in yearly_restores)

    # the identity, clawback included
    on_mark = [c for c in cells if c["gross_pl"] > 0 and c["ends_at_the_mark"]]
    identity = sum(abs(c["investor_share"] - (1.0 - c["perf"]) - c["exempt_share"] - c["returned_share"]) < 1e-9
                   for c in on_mark)

    # the clawback on the yearly hurdle
    hard = clawed("hard")
    hard_charged = {h: [c for c in hard.values() if c["hurdle"] == h and c["incentive_paid"] > 0] for h in hurdles}
    bites = {f"{h:.0%}": sum(c["clawback"] > 0 for c in cs) for h, cs in hard_charged.items()}
    charged = {f"{h:.0%}": len(cs) for h, cs in hard_charged.items()}
    everything = [c for c in hard_charged[top] if c["incentive"] == 0.0]
    gross_of = lambda c: c["gross_pl"] / c["aum"]
    lifetime = (1.0 + top) ** 10 - 1.0
    under_line = [c for c in hard_charged[top] if gross_of(c) < lifetime]

    # never on a cumulative clause; on the yearly catch-up only at the top of the surface
    cum_bites = sum(c["clawback"] > 0 for name in ("cumulative", "cumulative catch_up 100%",
                                                     "cumulative catch_up 80%", "cumulative catch_up 50%")
                    for c in clawed(name).values())
    cum_cells = sum(len(clawed(name)) for name in ("cumulative", "cumulative catch_up 100%",
                                                    "cumulative catch_up 80%", "cumulative catch_up 50%"))
    catch_bites = {}
    catch_bottom = {}
    for h in hurdles:
        cs = [c for c in clawed("catch_up 100%").values() if c["hurdle"] == h]
        median = float(np.median([c["gross_on_nav_per_year"] for c in cs]))
        bitten = [c for c in cs if c["clawback"] > 0]
        catch_bites[f"{h:.0%}"] = len(bitten)
        catch_bottom[f"{h:.0%}"] = sum(c["gross_on_nav_per_year"] <= median for c in bitten)
    return {
        "stacked_cells": same_years_of,
        "stacked_charges_the_same_years": same_years,
        "cumulative_charged": len(cum_charged),
        "stacked_takes_more_where_charged": more,
        "stacked_fraction_of_the_way_to_the_yearly_catch_up": toward,
        "stacked_take_bn": {f"{h:.0%}": take(full, h) / 1e9 for h in hurdles},
        "cumulative_take_bn": {f"{h:.0%}": take(cum, h) / 1e9 for h in hurdles},
        "yearly_catch_up_take_bn": {f"{h:.0%}": take(yearly_catch, h) / 1e9 for h in hurdles},
        "restores_plain": restores,
        "yearly_catch_up_restores_plain": yearly_restores,
        "stacked_restores_fewer": fewer,
        "on_the_mark": len(on_mark),
        "share_is_plain_plus_exempt_plus_returned": identity,
        "yearly_hard_charged": charged,
        "yearly_hard_clawed": bites,
        "top_hurdle": top,
        "yearly_hard_returns_everything_at_top": len(everything),
        "yearly_hard_under_the_lifetime_line_at_top": len(under_line),
        "returns_everything_exactly_under_the_line": sorted(key(c) for c in everything) == sorted(key(c) for c in under_line),
        "cumulative_cells_clawed": cum_bites,
        "cumulative_cells": cum_cells,
        "yearly_catch_up_clawed": catch_bites,
        "yearly_catch_up_clawed_in_the_bottom_half_by_gross": catch_bottom,
    }


def print_stacked(cells: list[dict], verdicts: dict) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    mid = rates[len(rates) // 2]
    cell = {(c["variant"], c["clawback_clause"], c["hurdle"], c["aum"], c["participation"]): c for c in cells}
    mgmt, perf = cells[0]["mgmt"], cells[0]["perf"]
    shown = ("cumulative", "cumulative catch_up 100%", "cumulative catch_up 50%", "hard")
    print(f"\n18. THE CLAUSES STACKED, AND THE CLAWBACK   "
          f"{mgmt * 100:g}-and-{perf * 100:g}, at {mid:.0%} participation")
    for h in hurdles:
        print(f"\n   {h:.0%} hurdle - the investor's share of the gross and the years charged of years "
              f"up; the last column is the yearly hurdle after the clawback, with what came back:")
        print(f"\n{'AUM':>9} " + " ".join(f"{v:>24}" for v in shown[:3]) + f"{'hard, clawed back':>28}")
        for aum in aums:
            row = []
            for v in shown[:3]:
                c = cell.get((v, False, h, aum, mid))
                if c is None or c["investor_share"] is None:
                    row.append(f"{'-':>24}")
                else:
                    row.append(f"{c['investor_share']:>17.1%} {c['years_charged']:>2}/{c['years_up']:<2} ")
            c = cell.get(("hard", True, h, aum, mid))
            if c is None or c["investor_share"] is None:
                row.append(f"{'-':>28}")
            else:
                row.append(f"{c['investor_share']:>14.1%}  ${c['clawback'] / 1e6:>7,.0f}m back")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
        take = {v: sum(c["incentive"] for c in cells if c["variant"] == v and c["hurdle"] == h
                       and not c["clawback_clause"]) / 1e9 for v in STACKED_VARIANTS}
        back = {v: sum(c["clawback"] for c in cells if c["variant"] == v and c["hurdle"] == h
                       and c["clawback_clause"]) / 1e9 for v in STACKED_VARIANTS}
        print(f"\n   manager's incentive across all {len(aums) * len(rates)} cells, $bn: "
              + ", ".join(f"{v} {t:,.1f}" for v, t in take.items()))
        print("   returned by the clawback, $bn: "
              + ", ".join(f"{v} {t:,.1f}" for v, t in back.items()))
    v = verdicts
    print(f"\n   Stacked against cumulative: the same years charged in {v['stacked_charges_the_same_years']} "
          f"of {v['stacked_cells']} cells, more dollars in {v['stacked_takes_more_where_charged']} of the "
          f"{v['cumulative_charged']} the cumulative clause charged; the way from cumulative to the "
          f"yearly catch-up: {v['stacked_fraction_of_the_way_to_the_yearly_catch_up']}. Cells back on "
          f"the plain share {v['restores_plain']} against the yearly catch-up's "
          f"{v['yearly_catch_up_restores_plain']}{' - fewer' if v['stacked_restores_fewer'] else ' - NOT fewer'}.")
    print(f"   The identity: share = (1 - perf) + (exempt + returned) / gross in "
          f"{v['share_is_plain_plus_exempt_plus_returned']} of the {v['on_the_mark']} cells on their mark.")
    print(f"   The clawback on the yearly hurdle: bites in {v['yearly_hard_clawed']} of the "
          f"{v['yearly_hard_charged']} cells it charged; at {v['top_hurdle']:.0%} it returns everything in "
          f"{v['yearly_hard_returns_everything_at_top']} cells, "
          f"{v['yearly_hard_under_the_lifetime_line_at_top']} of which gross less than the lifetime line"
          f"{' - the same cells' if v['returns_everything_exactly_under_the_line'] else ' - NOT the same cells'}.")
    print(f"   On a cumulative clause it bites in {v['cumulative_cells_clawed']} of {v['cumulative_cells']} "
          f"cells; on the yearly catch-up in {v['yearly_catch_up_clawed']}, of which "
          f"{v['yearly_catch_up_clawed_in_the_bottom_half_by_gross']} sit in the bottom half by gross on the NAV.")


# ---------- 19. the clawback tested early, the escrow that earns, and two-and-twenty ----------

WATERFALL_CLAUSES = ("hard", "cumulative", "catch_up 100%", "cumulative catch_up 100%")
WATERFALL_ARMS = {
    # name: (management fee, incentive fee, clawback, escrow)
    "terminal, cash": (0.0, 0.30, "terminal", "cash"),
    "interim, cash": (0.0, 0.30, "interim", "cash"),
    "terminal, fund": (0.0, 0.30, "terminal", "fund"),
    "interim, fund": (0.0, 0.30, "interim", "fund"),
    "2-and-20, none": (0.02, 0.20, False, "cash"),
    "2-and-20, terminal": (0.02, 0.20, "terminal", "cash"),
}


def waterfall_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                    clauses=WATERFALL_CLAUSES, arms=WATERFALL_ARMS) -> list[dict]:
    """Section 18's clawback with its two assumptions taken away, and the
    stacked clause at the schedule section 18 did not run.

    Section 18's clawback was terminal and its escrow earned nothing. Both
    are the simplest form and neither is the usual one: a document tests
    the carry at every distribution, and the escrow sits in the fund or in
    treasuries. So three arms on the same 42 cells, at 2%, 5% and 8%, under
    the four clauses that matter (the yearly hard hurdle, the compounding
    one, the yearly catch-up and the stacked clause): the test run every
    year on the life so far, with what stands over the cap returned into
    the NAV; the escrow earning the fund's own net return; and the stacked
    clause at two-and-twenty, where the management fee lowers the NAV the
    line is read on every year, by the mechanism the nine cells of section
    18 found.

    Predictions, written first.

    THE INTERIM TEST BITES EARLIER. On the yearly hurdle, in every cell the
    terminal clawback bit, the interim one returns something before the
    last year, and in more than half of them the first return is 2022, the
    year the surface loses.

    AND RETURNS LESS, AND THE MANAGER KEEPS MORE. A dollar returned in
    2022 goes back into the fund, which stands under its mark; when the
    fund re-clears the mark in 2023 or 2024 that dollar is part of the
    excess and is charged again. So on the yearly hurdle the interim test
    returns fewer dollars across the surface than the terminal one at every
    hurdle, and the manager keeps more in every cell where the interim test
    returned anything before the end. Section 18's identity - the yearly
    hurdle within 3% of the compounding one once both are clawed - does not
    survive it: under the interim test the yearly clause keeps more than 3%
    over the compounding one at 2% and 5%.

    THE ESCROW THAT EARNS. With the escrow at the fund's return and the
    terminal test, the cap is read on the escrow's value, so the manager
    keeps a fifth of the escrow's own growth and the investor seven
    tenths. This tape ends on its high, so across the surface the manager
    keeps more than with a cash escrow at 2% and 5%, and the dollars
    returned are more too. At 8% the 22 cells where everything came back
    stay exactly 22: under the lifetime line the cap is zero whatever the
    escrow earned.

    TWO-AND-TWENTY. The 2% comes out of the NAV the line is read on and the
    line compounds without it, so the stacked clause at two-and-twenty
    charges fewer years across the surface than at zero-and-thirty, at
    every hurdle. The cells where the stacked clause charges one year more
    than the compounding hurdle are still there - between 2 and 6 of the
    126 at the full catch-up, against 3 at zero-and-thirty - and the
    yearly hurdle after its clawback is still within 3% of the compounding
    one at 2% and 5%, because the 2% is in both.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for clause in clauses:
                for arm, (mgmt, perf, claw, escrow) in arms.items():
                    for r in col:
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h, clawback=claw,
                                      escrow=escrow, **_variant(clause))
                        gross = w["gross_pl"]
                        back_years = [y["year"] for y in w["schedule"] if y["clawback"] > 0]
                        out.append({"arm": arm, "clause": clause, "hurdle": h, "aum": r["aum"],
                                    "participation": rate, "mgmt": mgmt, "perf": perf,
                                    **{key: w[key] for key in ("incentive", "incentive_paid", "clawback",
                                                               "escrow_value", "exempt", "manager_take",
                                                               "gross_pl", "investor_net", "final_nav",
                                                               "years_up", "years_charged")},
                                    "charged_years": [y["year"] for y in w["schedule"] if y["incentive"] > 0],
                                    "first_return": back_years[0] if back_years else None,
                                    "returned_before_the_end": sum(y["clawback"] for y in w["schedule"]),
                                    "years": [y["year"] for y in w["schedule"]],
                                    "kept_by_year": [y["incentive"] - y["clawback"] for y in w["schedule"]],
                                    "first_charge_returned_whole": any(
                                        y["incentive"] > 0 and abs(y["clawback"] - y["incentive"]) < 1e-6 * y["incentive"]
                                        for y in w["schedule"][:1 + next((i for i, y in enumerate(w["schedule"])
                                                                           if y["incentive"] > 0), 0)]),
                                    "under_the_knee": knee is not None and r["aum"] < knee,
                                    # a charge partly returned in its own year: is what came
                                    # back perf of the lifetime line over the mark plus the
                                    # year's hurdle, whatever the year made?
                                    "partial_returns": sum(1 for y in w["schedule"]
                                                           if 0.0 < y["clawback"] < y["incentive"]),
                                    "partial_returns_are_the_hurdle_gap": sum(
                                        1 for before, y in zip([None] + w["schedule"], w["schedule"])
                                        if 0.0 < y["clawback"] < y["incentive"] and not y["caught_up"]
                                        and abs(y["clawback"] - perf * (y["lifetime_line"]
                                                                        - (before["high_water_mark"] if before else r["aum"])
                                                                        * (1.0 + y["hurdle_rate_charged"])))
                                        < 1e-6 * y["incentive"]),
                                    "investor_share": (w["investor_net"] / gross) if gross > 0 else None,
                                    "gross_on_nav_per_year": gross / r["aum"] / len(w["schedule"])})
    return out


def waterfall_verdicts(cells: list[dict], stacked: list[dict] | None = None) -> dict:
    """The predictions in waterfall_sweep's docstring, scored. `stacked` is
    section 18's sweep, for the zero-and-thirty stacked clause's charged
    years and its nine cells."""
    key = lambda c: (c["hurdle"], c["aum"], c["participation"])
    by = {}
    for c in cells:
        by.setdefault((c["arm"], c["clause"]), {})[key(c)] = c
    arm = lambda a, clause: by.get((a, clause), {})
    hurdles = sorted({c["hurdle"] for c in cells})
    top = max(hurdles)
    last_year = max(y for c in cells for y in c["charged_years"]) if any(c["charged_years"] for c in cells) else None
    final = max((y["year"] for c in cells for y in []), default=None)
    pct = lambda h: f"{h:.0%}"
    total = lambda cells_of, field, h: sum(c[field] for k, c in cells_of.items() if k[0] == h)
    tol = lambda c: 1e-6 * max(c["gross_pl"], 1.0)

    # the interim test on the yearly hurdle
    term, inter = arm("terminal, cash", "hard"), arm("interim, cash", "hard")
    bitten = [k for k, c in term.items() if c["clawback"] > 0]
    early = [k for k in bitten if inter[k]["returned_before_the_end"] > 0]
    first = {}
    for k in early:
        first[inter[k]["first_return"]] = first.get(inter[k]["first_return"], 0) + 1
    returned_less = {pct(h): total(inter, "clawback", h) < total(term, "clawback", h) for h in hurdles}
    keeps_more = [k for k in early if inter[k]["incentive"] > term[k]["incentive"] + tol(term[k])]
    keeps_less = [k for k in early if inter[k]["incentive"] < term[k]["incentive"] - tol(term[k])]
    # a charge that came back whole in the year it was made, and the yearly
    # clause under the interim test against the compounding clause under
    # it, year by year up to the compounding clause's first charge
    whole = sum(inter[k]["first_charge_returned_whole"] for k in early)
    cum_inter = arm("interim, cash", "cumulative")
    matches = 0
    for k in early:
        if k not in cum_inter or not cum_inter[k]["charged_years"]:
            continue
        upto = inter[k]["years"].index(cum_inter[k]["charged_years"][0]) + 1
        if all(abs(a - b) <= tol(inter[k]) for a, b in zip(inter[k]["kept_by_year"][:upto],
                                                           cum_inter[k]["kept_by_year"][:upto])):
            matches += 1
    cum_term = arm("terminal, cash", "cumulative")
    gap = lambda a, b, h: (total(a, "incentive", h) / total(b, "incentive", h) - 1.0) if total(b, "incentive", h) else None
    interim_gap = {pct(h): gap(inter, cum_inter, h) for h in hurdles}
    terminal_gap = {pct(h): gap(term, cum_term, h) for h in hurdles}

    # the escrow that earns
    fund = arm("terminal, fund", "hard")
    escrow_keeps = {pct(h): total(fund, "incentive", h) / 1e9 for h in hurdles}
    cash_keeps = {pct(h): total(term, "incentive", h) / 1e9 for h in hurdles}
    escrow_returns = {pct(h): total(fund, "clawback", h) / 1e9 for h in hurdles}
    cash_returns = {pct(h): total(term, "clawback", h) / 1e9 for h in hurdles}
    everything = lambda cells_of: sorted(k for k, c in cells_of.items()
                                         if k[0] == top and c["incentive_paid"] > 0 and c["incentive"] == 0.0)
    kept_growth = sum(abs(fund[k]["incentive"] - term[k]["incentive"]
                          - fund[k]["perf"] * (fund[k]["escrow_value"] - fund[k]["incentive_paid"])) < tol(fund[k])
                      for k in fund if fund[k]["clawback"] > 0 and fund[k]["incentive"] > 0
                      and term[k]["clawback"] > 0 and term[k]["incentive"] > 0)
    kept_growth_of = sum(1 for k in fund if fund[k]["clawback"] > 0 and fund[k]["incentive"] > 0
                         and term[k]["clawback"] > 0 and term[k]["incentive"] > 0)
    escrow_up = sum(fund[k]["escrow_value"] > fund[k]["incentive_paid"] + tol(fund[k]) for k in fund if fund[k]["incentive_paid"] > 0)
    escrow_down = sum(fund[k]["escrow_value"] < fund[k]["incentive_paid"] - tol(fund[k]) for k in fund if fund[k]["incentive_paid"] > 0)

    # two-and-twenty
    plain = arm("2-and-20, none", "cumulative catch_up 100%")
    plain_cum = arm("2-and-20, none", "cumulative")
    charged_2_20 = {pct(h): sum(c["years_charged"] for k, c in plain.items() if k[0] == h) for h in hurdles}
    charged_0_30 = {}
    nine_0_30 = None
    if stacked:
        s18 = {}
        for c in stacked:
            s18.setdefault((c["variant"], c["clawback_clause"]), {})[key(c)] = c
        s_stacked, s_cum = s18.get(("cumulative catch_up 100%", False), {}), s18.get(("cumulative", False), {})
        charged_0_30 = {pct(h): sum(c["years_charged"] for k, c in s_stacked.items() if k[0] == h) for h in hurdles}
        nine_0_30 = sorted(k for k in s_stacked if k in s_cum and s_stacked[k]["years_charged"] > s_cum[k]["years_charged"])
    more_years = sorted(k for k in plain if k in plain_cum and plain[k]["years_charged"] > plain_cum[k]["years_charged"])
    fewer_years = sorted(k for k in plain if k in plain_cum and plain[k]["years_charged"] < plain_cum[k]["years_charged"])
    t_hard, t_cum = arm("2-and-20, terminal", "hard"), arm("2-and-20, terminal", "cumulative")
    gap_2_20 = {pct(h): gap(t_hard, t_cum, h) for h in hurdles}
    return {
        "yearly_hard_clawed_terminal": len(bitten),
        "yearly_hard_returned_before_the_end": len(early),
        "first_return_year": dict(sorted(first.items())),
        "interim_returns_less_than_terminal": returned_less,
        "interim_returned_bn": {pct(h): total(inter, "clawback", h) / 1e9 for h in hurdles},
        "terminal_returned_bn": {pct(h): total(term, "clawback", h) / 1e9 for h in hurdles},
        "interim_kept_bn": {pct(h): total(inter, "incentive", h) / 1e9 for h in hurdles},
        "terminal_kept_bn": {pct(h): total(term, "incentive", h) / 1e9 for h in hurdles},
        "interim_manager_keeps_more": len(keeps_more),
        "interim_manager_keeps_more_under_the_knee": sum(inter[k]["under_the_knee"] for k in keeps_more),
        "interim_manager_keeps_less": len(keeps_less),
        "interim_manager_keeps_less_under_the_knee": sum(inter[k]["under_the_knee"] for k in keeps_less),
        "first_charge_returned_whole_the_same_year": whole,
        "yearly_partial_returns": sum(inter[k]["partial_returns"] for k in early),
        "yearly_partial_returns_are_the_hurdle_gap": sum(inter[k]["partial_returns_are_the_hurdle_gap"] for k in early),
        "yearly_matches_compounding_through_its_first_charge": matches,
        "yearly_over_compounding_interim": interim_gap,
        "yearly_over_compounding_terminal": terminal_gap,
        "escrow_fund_kept_bn": escrow_keeps,
        "escrow_cash_kept_bn": cash_keeps,
        "escrow_fund_returned_bn": escrow_returns,
        "escrow_cash_returned_bn": cash_returns,
        "escrow_grew_in": escrow_up,
        "escrow_shrank_in": escrow_down,
        "escrow_growth_median": float(np.median([fund[k]["escrow_value"] / fund[k]["incentive_paid"] - 1.0
                                                 for k in fund if fund[k]["incentive_paid"] > 0] or [0.0])),
        "escrow_charged_cells": escrow_up + escrow_down,
        "manager_keeps_perf_of_the_escrows_growth": kept_growth,
        "manager_keeps_perf_of_the_escrows_growth_of": kept_growth_of,
        "returns_everything_at_top_cash": everything(term),
        "returns_everything_at_top_fund": everything(fund),
        "same_cells_return_everything": everything(term) == everything(fund),
        "stacked_charged_years_2_and_20": charged_2_20,
        "stacked_charged_years_0_and_30": charged_0_30,
        "stacked_one_year_more_2_and_20": more_years,
        "stacked_one_year_fewer_2_and_20": fewer_years,
        "stacked_one_year_more_0_and_30": nine_0_30,
        "yearly_over_compounding_2_and_20": gap_2_20,
    }


def print_waterfall(cells: list[dict], verdicts: dict) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    mid = rates[len(rates) // 2]
    cell = {(c["arm"], c["clause"], c["hurdle"], c["aum"], c["participation"]): c for c in cells}
    print(f"\n19. THE CLAWBACK TESTED EARLY, THE ESCROW THAT EARNS, AND TWO-AND-TWENTY   "
          f"at {mid:.0%} participation")
    for h in hurdles:
        print(f"\n   {h:.0%} hurdle, the yearly hard hurdle - what the manager keeps, $m, and what came "
              f"back, under each clawback; then the stacked clause's years charged at the two schedules:")
        print(f"\n{'AUM':>9} {'terminal, cash':>22} {'interim, cash':>22} {'terminal, fund':>22}"
              f" {'stacked 0-30':>13} {'stacked 2-20':>13}")
        for aum in aums:
            row = []
            for a in ("terminal, cash", "interim, cash", "terminal, fund"):
                c = cell.get((a, "hard", h, aum, mid))
                row.append(f"{'-':>22}" if c is None else
                           f"{c['incentive'] / 1e6:>9,.0f} {c['clawback'] / 1e6:>7,.0f} back"
                           + (f" {c['first_return'][2:]}" if c["first_return"] else "   "))
            s = cell.get(("terminal, cash", "cumulative catch_up 100%", h, aum, mid))
            t = cell.get(("2-and-20, none", "cumulative catch_up 100%", h, aum, mid))
            row.append(f"{'-':>13}" if s is None else f"{s['years_charged']:>6}/{s['years_up']:<6}")
            row.append(f"{'-':>13}" if t is None else f"{t['years_charged']:>6}/{t['years_up']:<6}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    v = verdicts
    print(f"\n   Interim test on the yearly hurdle: of the {v['yearly_hard_clawed_terminal']} cells the "
          f"terminal clawback bit, {v['yearly_hard_returned_before_the_end']} returned something before the "
          f"end, first in {v['first_return_year']}. Returned across the surface, $bn: terminal "
          f"{ {k: round(x, 2) for k, x in v['terminal_returned_bn'].items()} }, interim "
          f"{ {k: round(x, 2) for k, x in v['interim_returned_bn'].items()} }; the manager keeps more in "
          f"{v['interim_manager_keeps_more']} of those cells ({v['interim_manager_keeps_more_under_the_knee']} "
          f"under the knee) and less in {v['interim_manager_keeps_less']} "
          f"({v['interim_manager_keeps_less_under_the_knee']} under it). The first charge came back whole in "
          f"the year it was made in {v['first_charge_returned_whole_the_same_year']} cells, and the yearly "
          f"clause kept the compounding clause's dollars year for year up to the compounding clause's first "
          f"charge in {v['yearly_matches_compounding_through_its_first_charge']}. A charge partly returned in its "
          f"own year came back as perf of the lifetime line over the mark plus the year's hurdle in "
          f"{v['yearly_partial_returns_are_the_hurdle_gap']} of {v['yearly_partial_returns']}.")
    print(f"   Yearly over compounding, both clawed: terminal "
          f"{ {k: (None if x is None else round(x, 3)) for k, x in v['yearly_over_compounding_terminal'].items()} }, interim "
          f"{ {k: (None if x is None else round(x, 3)) for k, x in v['yearly_over_compounding_interim'].items()} }.")
    print(f"   Escrow at the fund's return: kept $bn {v['escrow_cash_kept_bn']} -> {v['escrow_fund_kept_bn']}, "
          f"returned {v['escrow_cash_returned_bn']} -> {v['escrow_fund_returned_bn']}; the escrow grew in "
          f"{v['escrow_grew_in']} charged cells and shrank in {v['escrow_shrank_in']}; the manager keeps perf of "
          f"its growth in {v['manager_keeps_perf_of_the_escrows_growth']} of "
          f"{v['manager_keeps_perf_of_the_escrows_growth_of']}; everything returned at the top hurdle in "
          f"{len(v['returns_everything_at_top_cash'])} cells cash, {len(v['returns_everything_at_top_fund'])} fund"
          f"{' - the same cells' if v['same_cells_return_everything'] else ' - NOT the same cells'}.")
    print(f"   Two-and-twenty: the stacked clause's charged years {v['stacked_charged_years_0_and_30']} -> "
          f"{v['stacked_charged_years_2_and_20']}; one year more than the compounding hurdle in "
          f"{len(v['stacked_one_year_more_2_and_20'])} cells (one fewer in "
          f"{len(v['stacked_one_year_fewer_2_and_20'])}), against "
          f"{None if v['stacked_one_year_more_0_and_30'] is None else len(v['stacked_one_year_more_0_and_30'])} at "
          f"zero-and-thirty; yearly over compounding, clawed: "
          f"{ {k: (None if x is None else round(x, 3)) for k, x in v['yearly_over_compounding_2_and_20'].items()} }.")


# ---------- 20. which schedule to sign once the document has both halves, and the escrow in treasuries ----------

SIGNING_ARMS = {
    # name: (management fee, incentive fee, clawback, hurdled) - the yearly
    # hard hurdle where hurdled; "plain" is section 16's base, no hurdle
    # and no clawback
    "0-and-30, plain": (0.0, 0.30, False, False),
    "0-and-30, none": (0.0, 0.30, False, True),
    "0-and-30, terminal": (0.0, 0.30, "terminal", True),
    "0-and-30, interim": (0.0, 0.30, "interim", True),
    "2-and-20, none": (0.02, 0.20, False, True),
    "2-and-20, terminal": (0.02, 0.20, "terminal", True),
    "2-and-20, interim": (0.02, 0.20, "interim", True),
}
ESCROW_ARMS = {
    # name: (escrow, rate) - zero-and-thirty, yearly hard hurdle, terminal clawback
    "cash": ("cash", 0.0),
    "fund": ("fund", 0.0),
    "treasury 2%": ("treasury", 0.02),
    "treasury 4%": ("treasury", 0.04),
}


def effective_hurdle(life: float, years: int) -> float:
    """The yearly hurdle a lifetime test amounts to: the hurdle compounded
    through every year of the life, spread flat over them. A hard hurdle
    of h on a yearly mark exempts perf x h of the mark in a charged year;
    the lifetime test exempts perf x ((1 + h)^T - 1) of the capital once,
    whatever years were charged, which is ((1 + h)^T - 1) / T a year. At
    5% over ten years that is 6.29%, not 5%."""
    return (life - 1.0) / years


def signing_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                  arms=SIGNING_ARMS) -> list[dict]:
    """Section 15's question - which schedule should the investor have
    signed - asked of the document section 19 finished: a yearly hard
    hurdle with a clawback, terminal or interim, at two-and-twenty and at
    zero-and-thirty. Section 16 ran the hurdle without the clawback and
    scored the algebra on the bill and on the net; this runs the same
    cells with it.

    Predictions, written first.

    THE CLAWBACK IS A BIGGER HURDLE. In every cell the terminal test bites
    and leaves the manager something, the carry kept is perf of the final
    NAV plus the carry over the capital at the hurdle compounded through
    the decade, so the rebate against the plain fifth of the lifetime
    profit is perf x capital x ((1 + h)^T - 1), to the dollar, whatever
    years were charged. That is a yearly hurdle of ((1 + h)^T - 1) / T on
    the capital: 2.19%, 6.29% and 11.59% at 2%, 5% and 8%.

    SO g* FALLS FURTHER. Against plain zero-and-thirty, section 16's
    16% - 2h becomes 16% - 2 x that: 11.6%, 3.4% and any profit at an 8%
    hurdle. On the bill alone the clawed two-and-twenty is cheaper than
    plain zero-and-thirty in more cells than the unclawed one was in
    section 16 (6, 15 and 17 of 42): 8, 20 and 18. On the decade's net it
    is still 0 of 42 at every hurdle, because the clawback gives back
    carry and the 2% is what sets the book.

    BOTH HALVES ON BOTH SCHEDULES. With the same hurdle and clawback in
    both documents the rebate is perf x h_eff on each side and the bigger
    perf gets the bigger rebate, so g* against clawed zero-and-thirty is
    16% + h_eff: 18%, 22% and 28%. No cell grosses that, so the investor
    prefers zero-and-thirty in 42 of 42 at every hurdle on the net, and
    on the bill in 42 of 42 at 2% and 5%; at 8% the clawback leaves
    zero-and-thirty almost no carry (section 18: under $0.8bn across the
    surface) and the bills are the 2% against nearly nothing, 42 of 42.

    THE INTERIM TEST AT TWO-AND-TWENTY. Section 19 found the interim test
    on zero-and-thirty kept a third less than the terminal at 2% and about
    the same at 5% and 8%. The 2% comes out of both, so the same at
    two-and-twenty: the interim arm keeps less carry across the surface at
    a 2% hurdle, and within 10% of the terminal arm at 5% and 8%.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for arm, (mgmt, perf, claw, hurdled) in arms.items():
                for r in col:
                    out.append(_signing_cell(col, r, knee, rate, h if hurdled else 0.0, arm,
                                             mgmt, perf, claw, grid_hurdle=h))
    return out


def _signing_cell(col, r, knee, rate, h, arm, mgmt, perf, claw, escrow="cash", escrow_rate=0.0,
                  grid_hurdle=None, clause="hard") -> dict:
    """One cell of the two sweeps. `h` is the hurdle the walk runs at,
    `grid_hurdle` the row of the grid it is filed under (the plain arm runs
    at no hurdle on every row), `clause` the form of the hurdle by the
    names section 17 gave them (section 20 ran "hard" only)."""
    w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h, clawback=claw,
                  escrow=escrow, escrow_rate=escrow_rate, **_variant(clause))
    return _signing_row(w, r, knee, rate, h, arm, mgmt, perf, claw, escrow, escrow_rate,
                        grid_hurdle, clause)


def _signing_row(w, r, knee, rate, h, arm, mgmt, perf, claw, escrow, escrow_rate,
                 grid_hurdle, clause) -> dict:
    """The cell read off a finished walk, so a sweep that needs the walk's
    schedule as well can run the walk itself and still file the same row."""
    years = len(w["schedule"])
    life = w["schedule"][-1]["lifetime_line"] / r["aum"]
    gross = w["gross_pl"]
    # the rebate: what the plain fifth of the lifetime profit would have
    # charged, less what the manager kept. Under the lifetime test, in a
    # cell that ends over its line with something kept, this should be perf
    # of the compounded hurdle on the capital whatever years were charged.
    # The cap is what the lifetime test allows on the NAV the fund ended
    # with, in the clause's own form - the catch-up's cap is everything
    # over the line until the catch-up finishes; the terminal test leaves
    # the manager exactly the cap when it bites, and the interim test can
    # leave less
    rebate = perf * (w["final_nav"] + w["incentive"] - r["aum"]) - w["incentive"]
    kw = _variant(clause)
    if kw["form"] == "hard":
        cap = perf * max(w["final_nav"] + w["incentive"] - r["aum"] * life, 0.0)
    else:
        cap = hurdle_incentive(w["final_nav"] + w["incentive"], r["aum"], perf, life - 1.0,
                               kw["form"], kw.get("catch", 1.0))
    return {"arm": arm, "hurdle": h if grid_hurdle is None else grid_hurdle, "hurdle_run": h,
            "aum": r["aum"], "participation": rate,
            "mgmt": mgmt, "perf": perf, "clawback_clause": claw,
            "escrow": escrow, "escrow_rate": escrow_rate,
            **{key: w[key] for key in ("incentive", "incentive_paid", "clawback", "escrow_value",
                                       "management", "manager_take", "gross_pl", "investor_net",
                                       "final_nav", "years_up", "years_charged")},
            "charged_years": [y["year"] for y in w["schedule"] if y["incentive"] > 0],
            "charges_by_year": [y["incentive"] for y in w["schedule"]],
            "bars_by_year": [y_bars for _, _, y_bars in r["year_ends"]],
            "years": years, "lifetime_line": w["schedule"][-1]["lifetime_line"],
            "effective_hurdle": effective_hurdle(life, years),
            "rebate": rebate, "lifetime_cap": cap,
            "kept_under_the_cap": cap - w["incentive"],
            "rebate_is_the_compounded_hurdle": (w["clawback"] > 0 and w["incentive"] > 0
                                                and abs(rebate - perf * r["aum"] * (life - 1.0))
                                                < 1e-6 * max(w["incentive_paid"], 1.0)),
            "returned_everything": w["incentive_paid"] > 0 and w["incentive"] == 0.0,
            "under_the_knee": knee is not None and r["aum"] < knee,
            "gross_on_nav_per_year": gross / r["aum"] / years}


def escrow_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                 arms=ESCROW_ARMS) -> list[dict]:
    """Section 19's escrow question with the third answer in it: the paid
    carry in cash, in the fund, or in treasuries at 2% and 4%, on the
    yearly hard hurdle at zero-and-thirty under the terminal test.

    Predictions, written first.

    THE MANAGER KEEPS PERF OF THE GROWTH, AGAIN. In every cell where the
    cash escrow and a treasury escrow both keep something, the treasury
    arm keeps 30% of the escrow's growth more, to the dollar, as the fund
    arm did in section 19. The growth is Sum charge x ((1 + r)^wait - 1)
    over the charges, an identity, and the treasury escrow never shrinks.

    TREASURIES AT 2% LOSE TO THE BOOK, AT 4% ABOUT HALF. The fund arm's
    escrow grew a median 16.6% over a wait that is mostly the three years
    after 2021, which is 5% a year. So the 2% escrow is worth less than
    the fund's in at least 80 of the 112 charged cells, and the 4% one in
    at least 56 - more than half - with the cells treasuries win in being
    the big ones, where the flat gross is a small return on the NAV: at 4%
    every charged cell at $100bn has a treasury escrow worth more than
    the fund's.

    THE TWO $2bn CELLS. The fund escrow lifted $2bn at 5% and 10%
    participation over an 8% line their decade was 3% of capital under,
    so the 22 cells that return everything at 8% became 20. A 2% escrow
    does not grow the $398m of charges by the $60m that takes, so at 2%
    the 22 stay 22; at 4% over three years it is 12.5%, close, and with
    the earlier charges waiting longer it is enough: 20.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for arm, (escrow, er) in arms.items():
                for r in col:
                    out.append(_signing_cell(col, r, knee, rate, h, arm, 0.0, 0.30, "terminal",
                                             escrow, er))
    return out


def signing_comparison(cells: list[dict], against: str = "0-and-30, none") -> list[dict]:
    """Each two-and-twenty arm against a zero-and-thirty arm, cell by cell,
    scored the way sections 15 and 16 scored it: the algebra's call on the
    decade's mean gross on the starting NAV, the realized call on the net
    and on the bill. The hurdle the algebra uses is the effective one -
    the yearly hurdle on an unclawed arm, the compounded-and-spread one on
    a clawed arm - on each side."""
    by = {}
    for c in cells:
        by.setdefault(c["arm"], {})[(c["hurdle"], c["aum"], c["participation"])] = c
    ref = by.get(against, {})
    out = []
    for c in cells:
        if not c["arm"].startswith("2-and-20"):
            continue
        k = (c["hurdle"], c["aum"], c["participation"])
        r = ref[k]
        h_this = c["effective_hurdle"] if c["clawback_clause"] else c["hurdle_run"]
        h_ref = r["effective_hurdle"] if r["clawback_clause"] else r["hurdle_run"]
        g_star = indifference_return((r["mgmt"], r["perf"], h_ref), (c["mgmt"], c["perf"], h_this))
        gap = c["investor_net"] - r["investor_net"]
        bill = c["manager_take"] - r["manager_take"]
        predicted = r["gross_on_nav_per_year"] > g_star
        out.append({"arm": c["arm"], "against": against, "hurdle": c["hurdle"], "aum": c["aum"],
                    "participation": c["participation"], "indifference_return": g_star,
                    "hurdle_in_the_algebra": h_this, "gross_on_nav_per_year": r["gross_on_nav_per_year"],
                    "investor_net_over_base": gap, "take_over_base": bill,
                    "gross_over_base": c["gross_pl"] - r["gross_pl"],
                    "investor_prefers_2_and_20": gap > 0, "bill_is_cheaper": bill < 0,
                    "algebra_prefers_2_and_20": predicted,
                    "agrees": (gap > 0) == predicted, "agrees_on_the_bill": (bill < 0) == predicted})
    return out


def signing_verdicts(cells: list[dict], plain: list[dict], matched: list[dict],
                     escrows: list[dict]) -> dict:
    """The predictions in signing_sweep's and escrow_sweep's docstrings, scored."""
    pct = lambda h: f"{h:.0%}"
    hurdles = sorted({c["hurdle"] for c in cells})
    top = max(hurdles)
    by = {}
    for c in cells:
        by.setdefault(c["arm"], {})[(c["hurdle"], c["aum"], c["participation"])] = c
    arm = lambda a: by.get(a, {})
    total = lambda cells_of, field, h: sum(c[field] for k, c in cells_of.items() if k[0] == h)
    count = lambda rows, field, a, h: sum(c[field] for c in rows if c["arm"] == a and c["hurdle"] == h)

    # the rebate identity, on the terminal arms; the interim arms' kept
    # carry can sit under the cap
    clawed = [c for c in cells if c["clawback_clause"] == "terminal" and c["clawback"] > 0 and c["incentive"] > 0]
    interim = [c for c in cells if c["clawback_clause"] == "interim" and c["clawback"] > 0 and c["incentive"] > 0]
    tol_c = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    under_cap = [c for c in interim if c["kept_under_the_cap"] > tol_c(c)]
    score = lambda rows, a: {pct(h): {"g_star": next((c["indifference_return"] for c in rows
                                                       if c["arm"] == a and c["hurdle"] == h), None),
                                       "algebra_yes": count(rows, "algebra_prefers_2_and_20", a, h),
                                       "net_yes": count(rows, "investor_prefers_2_and_20", a, h),
                                       "agrees_net": count(rows, "agrees", a, h),
                                       "bill_cheaper": count(rows, "bill_is_cheaper", a, h),
                                       "agrees_bill": count(rows, "agrees_on_the_bill", a, h),
                                       "of": sum(1 for c in rows if c["arm"] == a and c["hurdle"] == h)}
                             for h in hurdles}
    two_arms = [a for a in SIGNING_ARMS if a.startswith("2-and-20")]
    t_kept = {pct(h): total(arm("2-and-20, terminal"), "incentive", h) / 1e9 for h in hurdles}
    i_kept = {pct(h): total(arm("2-and-20, interim"), "incentive", h) / 1e9 for h in hurdles}

    # the escrow
    eby = {}
    for c in escrows:
        eby.setdefault(c["arm"], {})[(c["hurdle"], c["aum"], c["participation"])] = c
    cash, fund = eby.get("cash", {}), eby.get("fund", {})
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    charged = [k for k, c in cash.items() if c["incentive_paid"] > 0]
    growth_kept, growth_of, smaller_than_fund, bigger_at_top, top_charged, shrank = {}, {}, {}, {}, {}, {}
    kept_bn, returned_bn, everything = {}, {}, {}
    top_aum = max(k[1] for k in cash) if cash else None
    for a, these in eby.items():
        kept_bn[a] = {pct(h): total(these, "incentive", h) / 1e9 for h in hurdles}
        returned_bn[a] = {pct(h): total(these, "clawback", h) / 1e9 for h in hurdles}
        everything[a] = sorted(k for k, c in these.items() if k[0] == top and c["returned_everything"])
        both = [k for k in charged if these[k]["incentive"] > 0 and cash[k]["incentive"] > 0
                and these[k]["clawback"] > 0 and cash[k]["clawback"] > 0]
        growth_of[a] = len(both)
        growth_kept[a] = sum(abs(these[k]["incentive"] - cash[k]["incentive"]
                                 - 0.30 * (these[k]["escrow_value"] - these[k]["incentive_paid"])) < tol(these[k])
                             for k in both)
        smaller_than_fund[a] = sum(these[k]["escrow_value"] < fund[k]["escrow_value"] - tol(these[k])
                                   for k in charged) if fund else None
        at_top = [k for k in charged if k[1] == top_aum]
        top_charged[a] = len(at_top)
        bigger_at_top[a] = sum(these[k]["escrow_value"] > fund[k]["escrow_value"] + tol(these[k])
                               for k in at_top) if fund else None
        shrank[a] = sum(these[k]["escrow_value"] < these[k]["incentive_paid"] - tol(these[k]) for k in charged)
    return {
        "rebate_is_the_compounded_hurdle": sum(c["rebate_is_the_compounded_hurdle"] for c in clawed),
        "rebate_is_the_compounded_hurdle_of": len(clawed),
        "interim_kept_under_the_cap": len(under_cap),
        "interim_kept_under_the_cap_of": len(interim),
        "interim_kept_under_the_cap_bn": sum(c["kept_under_the_cap"] for c in under_cap) / 1e9,
        "interim_kept_under_the_cap_by_arm": {a: sum(1 for c in under_cap if c["arm"] == a)
                                              for a in sorted({c["arm"] for c in interim})},
        "effective_hurdle": {pct(h): next(c["effective_hurdle"] for c in cells
                                          if c["hurdle"] == h and c["hurdle_run"] == h)
                             for h in hurdles},
        "against_plain_0_and_30": {a: score(plain, a) for a in two_arms},
        "against_the_same_document": {a: score(matched, a) for a in two_arms},
        "two_and_20_terminal_kept_bn": t_kept,
        "two_and_20_interim_kept_bn": i_kept,
        "two_and_20_interim_over_terminal": {pct(h): (i_kept[pct(h)] / t_kept[pct(h)] - 1.0)
                                             if t_kept[pct(h)] else None for h in hurdles},
        "escrow_kept_bn": kept_bn,
        "escrow_returned_bn": returned_bn,
        "escrow_charged_cells": len(charged),
        "manager_keeps_perf_of_the_escrows_growth": growth_kept,
        "manager_keeps_perf_of_the_escrows_growth_of": growth_of,
        "escrow_smaller_than_the_funds": smaller_than_fund,
        "escrow_bigger_than_the_funds_at_the_top_aum": bigger_at_top,
        "charged_cells_at_the_top_aum": top_charged,
        "escrow_shrank_in": shrank,
        "returns_everything_at_top": {a: len(v) for a, v in everything.items()},
        "returns_everything_at_top_cells": everything,
    }


def print_signing(cells: list[dict], plain: list[dict], matched: list[dict],
                  escrows: list[dict], verdicts: dict) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    mid = rates[len(rates) // 2]
    cell = {(c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in cells}
    ecell = {(c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in escrows}
    v = verdicts
    print(f"\n20. WHICH SCHEDULE TO SIGN WITH BOTH HALVES IN THE DOCUMENT, AND THE ESCROW IN TREASURIES   "
          f"at {mid:.0%} participation")
    print(f"\n   The hurdle the lifetime test amounts to, a year: "
          + ", ".join(f"{h} -> {e:.2%}" for h, e in v["effective_hurdle"].items())
          + f". The rebate is perf of it on the capital in {v['rebate_is_the_compounded_hurdle']} of "
          f"{v['rebate_is_the_compounded_hurdle_of']} terminal cells that kept something; the interim "
          f"test leaves the manager under the cap in {v['interim_kept_under_the_cap']} of "
          f"{v['interim_kept_under_the_cap_of']}, ${v['interim_kept_under_the_cap_bn']:.1f}bn in all.")
    for h in hurdles:
        print(f"\n   {h:.0%} hurdle - the investor's decade net of fees, $m, and the manager's take, "
              f"under each arm:")
        print(f"\n{'AUM':>9} " + " ".join(f"{a:>20}" for a in SIGNING_ARMS))
        for aum in aums:
            row = []
            for a in SIGNING_ARMS:
                c = cell.get((a, h, aum, mid))
                row.append(f"{'-':>20}" if c is None else
                           f"{c['investor_net'] / 1e6:>10,.0f} {c['manager_take'] / 1e6:>8,.0f}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    print("\n   Two-and-twenty against plain zero-and-thirty, and against zero-and-thirty with the same "
          "document: g*, the algebra's call, and how many cells the investor prefers two-and-twenty "
          "in on the net and on the bill:")
    print(f"\n{'arm':>20} {'against':>8} {'hurdle':>7} {'g*':>6} {'algebra':>8} {'net':>5} {'agrees':>7} "
          f"{'bill':>5} {'agrees':>7} {'of':>3}")
    for label, table in (("plain", v["against_plain_0_and_30"]), ("same", v["against_the_same_document"])):
        for a, rows in table.items():
            for hh, s in rows.items():
                g = s["g_star"]
                g_text = "never" if g is None else ("any" if g <= 0 else f"{g:.1%}")
                print(f"{a:>20} {label:>8} {hh:>7} {g_text:>6} {s['algebra_yes']:>8} {s['net_yes']:>5} "
                      f"{s['agrees_net']:>7} {s['bill_cheaper']:>5} {s['agrees_bill']:>7} {s['of']:>3}")
    print(f"\n   Two-and-twenty's carry kept across the surface, $bn: terminal "
          f"{ {k: round(x, 2) for k, x in v['two_and_20_terminal_kept_bn'].items()} }, interim "
          f"{ {k: round(x, 2) for k, x in v['two_and_20_interim_kept_bn'].items()} }.")
    print(f"\n   The escrow, zero-and-thirty, yearly hard hurdle, terminal test - what the manager keeps, "
          f"$m, and the escrow's value over the charges, per arm:")
    for h in hurdles:
        print(f"\n   {h:.0%} hurdle")
        print(f"{'AUM':>9} " + " ".join(f"{a:>18}" for a in ESCROW_ARMS))
        for aum in aums:
            row = []
            for a in ESCROW_ARMS:
                c = ecell.get((a, h, aum, mid))
                if c is None or c["incentive_paid"] == 0.0:
                    row.append(f"{'-':>18}")
                else:
                    row.append(f"{c['incentive'] / 1e6:>9,.0f} {c['escrow_value'] / c['incentive_paid'] - 1:>+7.1%}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    print(f"\n   Kept, $bn: { {a: {k: round(x, 1) for k, x in d.items()} for a, d in v['escrow_kept_bn'].items()} }")
    print(f"   The manager keeps perf of the escrow's growth in "
          + ", ".join(f"{a} {v['manager_keeps_perf_of_the_escrows_growth'][a]} of "
                      f"{v['manager_keeps_perf_of_the_escrows_growth_of'][a]}" for a in ESCROW_ARMS)
          + f"; the escrow is worth less than the fund's in {v['escrow_smaller_than_the_funds']} of "
          f"{v['escrow_charged_cells']} charged cells, and more at the top AUM in "
          f"{v['escrow_bigger_than_the_funds_at_the_top_aum']} of {v['charged_cells_at_the_top_aum']}; "
          f"shrank in {v['escrow_shrank_in']}; everything returned at the top hurdle in "
          f"{v['returns_everything_at_top']}.")


# ---------- 21. the other two clauses under the clawback at two-and-twenty, and the escrow on the decade's rates ----------

SIGNING_CLAUSES = ("cumulative", "catch_up 100%")
# Effective federal funds rate, calendar-year means of the monthly series
# (FRED FEDFUNDS, decimal), for the backtest decade. Hard-coded so the
# study runs without the CSV it was read from; the two years the decade is
# known for are both in it, 0.08% and 5.14%.
FED_FUNDS_BY_YEAR = {
    "2015": 0.00132, "2016": 0.00395, "2017": 0.01002, "2018": 0.01832, "2019": 0.02158,
    "2020": 0.00376, "2021": 0.00080, "2022": 0.01683, "2023": 0.05024, "2024": 0.05143,
}
ESCROW_PATH_ARMS = {
    # name: (escrow, rate) - section 20's escrow sweep with the decade's
    # own rates in place of a flat one
    "treasury path": ("treasury", FED_FUNDS_BY_YEAR),
}


def clause_signing_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                         clauses=SIGNING_CLAUSES, arms=SIGNING_ARMS) -> list[dict]:
    """Section 20's seven arms run again under the two clauses it did not
    run: the compounding hurdle and the yearly catch-up, each alone, with
    the terminal clawback and with the interim one, at zero-and-thirty and
    at two-and-twenty, scored the same two ways.

    Section 20 found that at two-and-twenty a yearly hard hurdle with a
    clawback is two-and-nothing: the lifetime line compounds from the
    capital, the NAV it is read on has paid 2% for ten years, and the carry
    comes back whole in 33 cells of 42 at 8%. It closed by saying the other
    two clauses had only been run at zero-and-thirty. Section 19's sweep
    did in fact walk both at two-and-twenty under the terminal test, and
    nobody read the numbers against this question: the compounding hurdle
    charged $1.7bn at 5% and kept $0.9bn, the catch-up charged $19.1bn and
    kept $3.6bn, and at 8% both kept under $2m. What has not been run is
    the interim test on either clause at two-and-twenty, and the signing
    scores - the indifference return, the net and the bill against plain
    zero-and-thirty and against the same document - for any clause but
    the yearly hard hurdle.

    Predictions, written first.

    THE COMPOUNDING HURDLE ALONE TURNS SECTION 16 ROUND. Section 16 found
    the yearly hurdle with no clawback never beat plain zero-and-thirty on
    the net; section 20 found the clawback did, in 19 and 22 cells at 5%
    and 8%, because the lifetime test exempts the hurdle compounded through
    the decade. The compounding hurdle exempts every missed year whole,
    which is more, along the way, with no test at all. So with no clawback
    the compounding hurdle at two-and-twenty beats plain zero-and-thirty
    on the net in at least 15 cells of 42 at 5% and at 8%.

    AGAINST THE SAME DOCUMENT NOTHING MOVES. Whatever a clause exempts,
    zero-and-thirty's 30% gets more of it than two-and-twenty's 20%, and
    the 2% is $158bn across the surface. The investor prefers
    zero-and-thirty in 42 cells of 42 on the net under both clauses, all
    three clawbacks and all three hurdles: 756 of 756.

    THE COMPOUNDING HURDLE'S FIRST CHARGE IS NEVER REFUNDED. Section 19
    found the interim test gives the yearly hurdle's first charge back in
    the December it is made, in 76 cells of 112, because the yearly line
    is one year of hurdle and the lifetime line is every year's. The
    compounding line compounds from the capital exactly as the lifetime
    line does until the first charge, so that charge is the cap to the
    dollar and the interim test returns none of it: 0 cells of the charged
    ones, at either schedule, at every hurdle.

    AND THE INTERIM TEST KEEPS LESS THAN THE TERMINAL ON BOTH CLAUSES. At
    zero-and-thirty the interim test kept 53% and 44% of the terminal's
    carry on the compounding hurdle at 2% and 5%, and 60% and 56% on the
    catch-up. At two-and-twenty the life so far sits under its line in
    more Decembers, so the interim arms keep under three quarters of the
    terminal arms' carry on both clauses at 2% and 5%.

    THE CATCH-UP'S LIFETIME TEST FINISHES A QUARTER OF THE HURDLE DOLLARS
    OVER THE LINE. The lifetime catch-up at perf takes everything over the
    line until that is perf / (1 - perf) of the hurdle dollars - a quarter
    of them at 20% - and the plain fee after. A fund that far over its
    line has charged the plain fee on the decade and the test returns
    nothing; one under it gives back everything over the cap. So under the
    terminal test at two-and-twenty the catch-up returns nothing in every
    charged cell whose NAV plus escrow stands over the line by more than
    ((1 + h)^T - 1) / 4 of the capital - 5.5%, 15.7% and 29% - and
    something in every charged cell under that. The cells over it are 30
    or more of 42 at 2%, fewer than 21 at 5%, and none at 8%.

    TWO-AND-NOTHING SURVIVES AT 8%. Every two-and-twenty arm at 8% -
    compounding or catching up, terminal or interim - keeps under $100m of
    carry across the surface, against $158bn of management fee: the
    lifetime line is 116% of the capital whatever clause sits above it,
    and the NAV it is tested on has paid 2% for ten years.

    THE TREASURY PATH LANDS BETWEEN THE FLAT ROWS, NEARER 4%. The decade's
    calendar-year means run 0.13%, 0.40%, 1.0%, 1.8%, 2.2%, 0.38%, 0.08%,
    1.7%, 5.0%, 5.1%. The escrow's wait is mostly 2022-2024, whose mean is
    3.95%, so the path's escrow is worth more than the 2% escrow and less
    than the 4% one in every charged cell (112 of 112), the manager keeps
    30% of its growth to the dollar, the kept dollars across the surface
    sit nearer the 4% row than the 2% row at every hurdle, and the two
    $2bn cells the 4% escrow lifted over their 8% line are lifted by the
    path too: 20 cells return everything at 8%, not 22. A cell charged
    only in 2023 would sit over the 4% row, 5.1% against 4%; I do not
    expect one, because 2023 is the recovery year and the mark is 2021's.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for clause in clauses:
                for arm, (mgmt, perf, claw, hurdled) in arms.items():
                    for r in col:
                        form = clause if hurdled else "hard"
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h if hurdled else 0.0,
                                      clawback=claw, **_variant(form))
                        c = _signing_row(w, r, knee, rate, h if hurdled else 0.0, arm, mgmt, perf,
                                         claw, "cash", 0.0, h, form)
                        life = w["schedule"][-1]["lifetime_line"] / r["aum"]
                        first = next((y for y in w["schedule"] if y["incentive"] > 0), None)
                        c.update({
                            "clause": clause,
                            # how far over the lifetime line the fund wound up, with
                            # the paid carry put back, and where the catch-up's
                            # lifetime test stops taking everything over it
                            "over_the_line": w["final_nav"] + w["incentive"] - r["aum"] * life,
                            "lifetime_catch_up_finish": r["aum"] * (life - 1.0) * perf / (1.0 - perf),
                            "first_charge_year": first["year"] if first else None,
                            "first_charge_returned_in_its_year": bool(
                                first is not None and first["clawback"] > 1e-6 * first["incentive"]),
                            "charges_returned_in_their_year": sum(
                                1 for y in w["schedule"] if y["incentive"] > 0
                                and y["clawback"] > 1e-6 * y["incentive"]),
                        })
                        out.append(c)
    return out


def clause_signing_verdicts(cells: list[dict], plain: list[dict], matched: list[dict],
                            path: list[dict], flat: list[dict]) -> dict:
    """The predictions in clause_signing_sweep's docstring, scored, with
    the escrow path read against section 20's flat escrows (`flat` is its
    escrow sweep)."""
    pct = lambda h: f"{h:.0%}"
    hurdles = sorted({c["hurdle"] for c in cells})
    top = max(hurdles)
    clauses = sorted({c["clause"] for c in cells})
    arms = [a for a in SIGNING_ARMS if a != "0-and-30, plain"]
    two_arms = [a for a in arms if a.startswith("2-and-20")]
    by = {}
    for c in cells:
        by.setdefault((c["clause"], c["arm"]), {})[(c["hurdle"], c["aum"], c["participation"])] = c
    of = lambda clause, a: by.get((clause, a), {})
    total = lambda these, field, h: sum(c[field] for k, c in these.items() if k[0] == h)
    count = lambda rows, field, clause, a, h: sum(c[field] for c in rows if c["clause"] == clause
                                                   and c["arm"] == a and c["hurdle"] == h)
    score = lambda rows, clause, a: {
        pct(h): {"g_star": next((c["indifference_return"] for c in rows if c["clause"] == clause
                                 and c["arm"] == a and c["hurdle"] == h), None),
                 "algebra_yes": count(rows, "algebra_prefers_2_and_20", clause, a, h),
                 "net_yes": count(rows, "investor_prefers_2_and_20", clause, a, h),
                 "agrees_net": count(rows, "agrees", clause, a, h),
                 "bill_cheaper": count(rows, "bill_is_cheaper", clause, a, h),
                 "agrees_bill": count(rows, "agrees_on_the_bill", clause, a, h),
                 "of": sum(1 for c in rows if c["clause"] == clause and c["arm"] == a and c["hurdle"] == h)}
        for h in hurdles}
    kept = {clause: {a: {pct(h): total(of(clause, a), "incentive", h) / 1e9 for h in hurdles}
                     for a in arms} for clause in clauses}
    charged = {clause: {a: {pct(h): total(of(clause, a), "incentive_paid", h) / 1e9 for h in hurdles}
                        for a in arms} for clause in clauses}
    everything = {clause: {a: {pct(h): sum(c["returned_everything"] for k, c in of(clause, a).items()
                                           if k[0] == h) for h in hurdles}
                           for a in arms if "none" not in a} for clause in clauses}
    first_back = {clause: {a: {pct(h): sum(c["first_charge_returned_in_its_year"]
                                           for k, c in of(clause, a).items() if k[0] == h)
                               for h in hurdles}
                           for a in arms if a.endswith("interim")} for clause in clauses}
    first_of = {clause: {a: {pct(h): sum(c["incentive_paid"] > 0 for k, c in of(clause, a).items()
                                         if k[0] == h) for h in hurdles}
                         for a in arms if a.endswith("interim")} for clause in clauses}
    ratio = {clause: {pct(h): (kept[clause]["2-and-20, interim"][pct(h)]
                               / kept[clause]["2-and-20, terminal"][pct(h)])
                      if kept[clause]["2-and-20, terminal"][pct(h)] else None for h in hurdles}
             for clause in clauses}
    # the catch-up's lifetime test, on the terminal arm at two-and-twenty
    catch = of("catch_up 100%", "2-and-20, terminal")
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    finish = {}
    for h in hurdles:
        these = [c for k, c in catch.items() if k[0] == h and c["incentive_paid"] > 0]
        over = [c for c in these if c["over_the_line"] > c["lifetime_catch_up_finish"]]
        under = [c for c in these if c["over_the_line"] <= c["lifetime_catch_up_finish"]]
        finish[pct(h)] = {"charged": len(these), "over_the_finish": len(over),
                          "returned_nothing_over_it": sum(c["clawback"] <= tol(c) for c in over),
                          "returned_something_under_it": sum(c["clawback"] > tol(c) for c in under),
                          "finish_over_capital": next((c["lifetime_catch_up_finish"] / c["aum"]
                                                       for c in these), None)}
    at_top = {clause: {a: kept[clause][a][pct(top)] * 1e3 for a in two_arms if "none" not in a}
              for clause in clauses}
    mgmt_bn = {pct(h): total(of(clauses[0], "2-and-20, none"), "management", h) / 1e9 for h in hurdles}

    # the escrow path against the flat rows
    fby = {}
    for c in flat:
        fby.setdefault(c["arm"], {})[(c["hurdle"], c["aum"], c["participation"])] = c
    pby = {(c["hurdle"], c["aum"], c["participation"]): c for c in path}
    cash, low, high = fby.get("cash", {}), fby.get("treasury 2%", {}), fby.get("treasury 4%", {})
    charged_cells = [k for k, c in pby.items() if c["incentive_paid"] > 0]
    between = [k for k in charged_cells if low and high
               and low[k]["escrow_value"] - tol(pby[k]) <= pby[k]["escrow_value"]
               <= high[k]["escrow_value"] + tol(pby[k])]
    over_high = [k for k in charged_cells if high and pby[k]["escrow_value"] > high[k]["escrow_value"] + tol(pby[k])]
    both = [k for k in charged_cells if cash and pby[k]["incentive"] > 0 and cash[k]["incentive"] > 0
            and pby[k]["clawback"] > 0 and cash[k]["clawback"] > 0]
    growth_kept = sum(abs(pby[k]["incentive"] - cash[k]["incentive"]
                          - 0.30 * (pby[k]["escrow_value"] - pby[k]["incentive_paid"])) < tol(pby[k])
                      for k in both)
    path_kept = {pct(h): sum(c["incentive"] for k, c in pby.items() if k[0] == h) / 1e9 for h in hurdles}
    flat_kept = {a: {pct(h): sum(c["incentive"] for k, c in these.items() if k[0] == h) / 1e9
                     for h in hurdles} for a, these in fby.items()}
    nearer_4 = {pct(h): (abs(path_kept[pct(h)] - flat_kept["treasury 4%"][pct(h)])
                         < abs(path_kept[pct(h)] - flat_kept["treasury 2%"][pct(h)]))
                if "treasury 4%" in flat_kept and "treasury 2%" in flat_kept else None for h in hurdles}
    growth = sorted(c["escrow_value"] / c["incentive_paid"] - 1.0 for k, c in pby.items()
                    if c["incentive_paid"] > 0)
    all_back = sorted(k for k, c in pby.items() if k[0] == top and c["returned_everything"])
    v = {
        "against_plain_0_and_30": {clause: {a: score(plain, clause, a) for a in two_arms} for clause in clauses},
        "against_the_same_document": {clause: {a: score(matched, clause, a) for a in two_arms}
                                      for clause in clauses},
        "kept_bn": kept, "charged_bn": charged, "management_bn": mgmt_bn,
        "returned_everything": everything,
        "first_charge_returned_in_its_year": first_back,
        "first_charge_returned_in_its_year_of": first_of,
        "interim_over_terminal_2_and_20": ratio,
        "catch_up_finish": finish,
        "kept_at_top_hurdle_2_and_20_m": at_top,
        "path_charged_cells": len(charged_cells),
        "path_between_the_flat_rows": len(between),
        "path_over_the_4pct_row": len(over_high),
        "path_over_the_4pct_row_cells": sorted(over_high),
        "path_charged_years_over_the_4pct_row": sorted({y for k in over_high for y in pby[k]["charged_years"]}),
        "manager_keeps_perf_of_the_paths_growth": growth_kept,
        "manager_keeps_perf_of_the_paths_growth_of": len(both),
        "path_kept_bn": path_kept, "flat_kept_bn": flat_kept, "path_nearer_the_4pct_row": nearer_4,
        "path_growth_median": float(np.median(growth)) if growth else None,
        "path_growth_range": [growth[0], growth[-1]] if growth else None,
        "path_returns_everything_at_top": len(all_back),
        "path_returns_everything_at_top_cells": all_back,
        "fed_funds_by_year": dict(FED_FUNDS_BY_YEAR),
        "fed_funds_decade_mean": float(np.mean(list(FED_FUNDS_BY_YEAR.values()))),
    }
    v["predictions"] = _clause_signing_predictions(v, hurdles)
    return v


def _clause_signing_predictions(v: dict, hurdles) -> list[dict]:
    """Each prediction of clause_signing_sweep's docstring against the
    numbers, held or failed, with what was measured."""
    pct = lambda h: f"{h:.0%}"
    mid, top = pct(sorted(hurdles)[1]), pct(max(hurdles))
    low = pct(min(hurdles))
    out = []
    net = {h: v["against_plain_0_and_30"]["cumulative"]["2-and-20, none"][h]["net_yes"] for h in (mid, top)}
    out.append({"prediction": "the compounding hurdle alone beats plain 0-and-30 on the net in 15+ cells at "
                              f"{mid} and {top}",
                "held": all(n >= 15 for n in net.values()), "measured": f"{net}"})
    same = sum(s["net_yes"] for clause in v["against_the_same_document"].values()
               for arm in clause.values() for s in arm.values())
    same_of = sum(s["of"] for clause in v["against_the_same_document"].values()
                  for arm in clause.values() for s in arm.values())
    out.append({"prediction": "against the same document the investor prefers 0-and-30 everywhere",
                "held": same == 0, "measured": f"2-and-20 preferred in {same} of {same_of}"})
    first = {a: sum(d.values()) for a, d in v["first_charge_returned_in_its_year"]["cumulative"].items()}
    first_of = {a: sum(d.values()) for a, d in v["first_charge_returned_in_its_year_of"]["cumulative"].items()}
    out.append({"prediction": "the interim test never refunds the compounding hurdle's first charge in its year",
                "held": all(n == 0 for n in first.values()),
                "measured": ", ".join(f"{a} {first[a]} of {first_of[a]}" for a in first)})
    ratios = {clause: {h: v["interim_over_terminal_2_and_20"][clause][h] for h in (low, mid)}
              for clause in v["interim_over_terminal_2_and_20"]}
    out.append({"prediction": f"at 2-and-20 the interim test keeps under three quarters of the terminal's at {low} and {mid}, both clauses",
                "held": all(r is not None and r < 0.75 for d in ratios.values() for r in d.values()),
                "measured": str({c: {h: None if r is None else round(r, 2) for h, r in d.items()}
                                 for c, d in ratios.items()})})
    f = v["catch_up_finish"]
    identity = all(d["returned_nothing_over_it"] == d["over_the_finish"]
                   and d["returned_something_under_it"] == d["charged"] - d["over_the_finish"] for d in f.values())
    counts = f[low]["over_the_finish"] >= 30 and f[mid]["over_the_finish"] < 21 and f[top]["over_the_finish"] == 0
    out.append({"prediction": "the catch-up's terminal test returns nothing over a quarter of the hurdle dollars "
                              f"past the line and something under it; {low} 30+, {mid} under 21, {top} none",
                "held": identity and counts,
                "measured": str({h: (d["over_the_finish"], d["returned_nothing_over_it"],
                                     d["charged"] - d["over_the_finish"], d["returned_something_under_it"])
                                 for h, d in f.items()}) + " (over, of which returned nothing; under, of which returned something)"})
    at_top = v["kept_at_top_hurdle_2_and_20_m"]
    out.append({"prediction": f"every clawed 2-and-20 arm at {top} keeps under $100m across the surface",
                "held": all(m < 100.0 for d in at_top.values() for m in d.values()),
                "measured": str({c: {a: round(m, 1) for a, m in d.items()} for c, d in at_top.items()}) + " $m"})
    path_ok = (v["path_between_the_flat_rows"] == v["path_charged_cells"]
               and all(v["path_nearer_the_4pct_row"].values())
               and v["manager_keeps_perf_of_the_paths_growth"] == v["manager_keeps_perf_of_the_paths_growth_of"]
               and v["path_returns_everything_at_top"] == 20)
    out.append({"prediction": "the treasury path sits between the flat 2% and 4% escrows in every charged cell, "
                              "nearer 4%, and leaves 20 cells returning everything at the top hurdle",
                "held": path_ok,
                "measured": f"between in {v['path_between_the_flat_rows']} of {v['path_charged_cells']}, "
                            f"over the 4% row in {v['path_over_the_4pct_row']} (charged in "
                            f"{v['path_charged_years_over_the_4pct_row']}); nearer 4% {v['path_nearer_the_4pct_row']}; "
                            f"perf of growth {v['manager_keeps_perf_of_the_paths_growth']} of "
                            f"{v['manager_keeps_perf_of_the_paths_growth_of']}; everything back at {top} in "
                            f"{v['path_returns_everything_at_top']}"})
    return out


def print_clause_signing(cells: list[dict], path: list[dict], flat: list[dict], verdicts: dict) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    mid = rates[len(rates) // 2]
    cell = {(c["clause"], c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in cells}
    v = verdicts
    print(f"\n21. THE COMPOUNDING HURDLE AND THE CATCH-UP UNDER THE CLAWBACK AT TWO-AND-TWENTY, AND THE "
          f"ESCROW ON THE DECADE'S RATES   at {mid:.0%} participation")
    for clause in SIGNING_CLAUSES:
        for h in hurdles:
            print(f"\n   {clause}, {h:.0%} hurdle - the investor's decade net of fees, $m, and the manager's "
                  f"take, under each arm:")
            print(f"\n{'AUM':>9} " + " ".join(f"{a:>20}" for a in SIGNING_ARMS))
            for aum in aums:
                row = []
                for a in SIGNING_ARMS:
                    c = cell.get((clause, a, h, aum, mid))
                    row.append(f"{'-':>20}" if c is None else
                               f"{c['investor_net'] / 1e6:>10,.0f} {c['manager_take'] / 1e6:>8,.0f}")
                print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    print("\n   Two-and-twenty against plain zero-and-thirty, and against zero-and-thirty with the same "
          "document, per clause: g*, the algebra's call, and how many cells the investor prefers "
          "two-and-twenty in on the net and on the bill:")
    print(f"\n{'clause':>14} {'arm':>20} {'against':>8} {'hurdle':>7} {'g*':>6} {'algebra':>8} {'net':>5} "
          f"{'agrees':>7} {'bill':>5} {'agrees':>7} {'of':>3}")
    for clause in SIGNING_CLAUSES:
        for label, table in (("plain", v["against_plain_0_and_30"][clause]),
                             ("same", v["against_the_same_document"][clause])):
            for a, rows in table.items():
                for hh, s in rows.items():
                    g = s["g_star"]
                    g_text = "never" if g is None else ("any" if g <= 0 else f"{g:.1%}")
                    print(f"{clause:>14} {a:>20} {label:>8} {hh:>7} {g_text:>6} {s['algebra_yes']:>8} "
                          f"{s['net_yes']:>5} {s['agrees_net']:>7} {s['bill_cheaper']:>5} {s['agrees_bill']:>7} "
                          f"{s['of']:>3}")
    print("\n   Carry charged and kept across the surface, $bn, and the cells where everything came back:")
    print(f"\n{'clause':>14} {'arm':>20} " + " ".join(f"{h:>22}" for h in v["kept_bn"][SIGNING_CLAUSES[0]]["0-and-30, none"]))
    for clause in SIGNING_CLAUSES:
        for a, d in v["kept_bn"][clause].items():
            row = []
            for h, k in d.items():
                back = v["returned_everything"][clause].get(a, {}).get(h)
                row.append(f"{v['charged_bn'][clause][a][h]:>7.2f} {k:>7.2f} {'-' if back is None else back:>6}")
            print(f"{clause:>14} {a:>20} " + " ".join(row))
    print(f"\n   Interim over terminal at two-and-twenty: "
          f"{ {c: {h: None if r is None else round(r, 2) for h, r in d.items()} for c, d in v['interim_over_terminal_2_and_20'].items()} }. "
          f"The compounding hurdle's first charge refunded in its year: "
          f"{v['first_charge_returned_in_its_year']['cumulative']} of {v['first_charge_returned_in_its_year_of']['cumulative']}; "
          f"the catch-up's: {v['first_charge_returned_in_its_year']['catch_up 100%']}.")
    print(f"   The catch-up's lifetime test at two-and-twenty, terminal: "
          + "; ".join(f"{h} finishes {d['finish_over_capital'] or 0.0:.1%} of capital over the line, "
                      f"{d['over_the_finish']} of {d['charged']} charged cells past it "
                      f"({d['returned_nothing_over_it']} returned nothing), "
                      f"{d['returned_something_under_it']} of {d['charged'] - d['over_the_finish']} under it returned something"
                      for h, d in v["catch_up_finish"].items()) + ".")
    print(f"\n   The escrow on the decade's rates (FRED FEDFUNDS, calendar-year means, decade mean "
          f"{v['fed_funds_decade_mean']:.2%}) - what the manager keeps, $m, and the escrow's growth, "
          f"beside section 20's flat rows:")
    pcell = {(c["hurdle"], c["aum"], c["participation"]): c for c in path}
    fcell = {(c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in flat}
    cols = ("treasury 2%", "treasury path", "treasury 4%", "fund")
    for h in hurdles:
        print(f"\n   {h:.0%} hurdle")
        print(f"{'AUM':>9} " + " ".join(f"{a:>18}" for a in cols))
        for aum in aums:
            row = []
            for a in cols:
                c = pcell.get((h, aum, mid)) if a == "treasury path" else fcell.get((a, h, aum, mid))
                if c is None or c["incentive_paid"] == 0.0:
                    row.append(f"{'-':>18}")
                else:
                    row.append(f"{c['incentive'] / 1e6:>9,.0f} {c['escrow_value'] / c['incentive_paid'] - 1:>+7.1%}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    span = v["path_growth_range"] or [0.0, 0.0]
    print(f"\n   Kept, $bn: path { {h: round(x, 2) for h, x in v['path_kept_bn'].items()} }, flat "
          f"{ {a: {h: round(x, 2) for h, x in d.items()} for a, d in v['flat_kept_bn'].items()} }. "
          f"Growth median {v['path_growth_median'] or 0.0:.1%}, range {span[0]:.1%} to "
          f"{span[1]:.1%}; between the flat rows in {v['path_between_the_flat_rows']} of "
          f"{v['path_charged_cells']} charged cells, over the 4% row in {v['path_over_the_4pct_row']} "
          f"(charged in {v['path_charged_years_over_the_4pct_row']}); the manager keeps 30% of the growth in "
          f"{v['manager_keeps_perf_of_the_paths_growth']} of {v['manager_keeps_perf_of_the_paths_growth_of']}; "
          f"everything returned at the top hurdle in {v['path_returns_everything_at_top']}.")
    print("\n   Predictions:")
    for p in v["predictions"]:
        print(f"   {'held' if p['held'] else 'FAILED':>6}  {p['prediction']}: {p['measured']}")


# ---------- 22. the catch-up short of the full rate under the clawback, and the escrow path on the other two clauses ----------

CATCH_UP_RATE_CLAUSES = ("catch_up 80%", "catch_up 50%")
ESCROW_CLAUSES = ("cumulative", "catch_up 100%")
CLAUSE_ESCROW_ARMS = {
    # name: (escrow, rate) - zero-and-thirty, terminal clawback, on each of
    # ESCROW_CLAUSES; section 20's flat rows and section 21's path on the
    # clauses neither ran them on
    "cash": ("cash", 0.0),
    "treasury 2%": ("treasury", 0.02),
    "treasury path": ("treasury", FED_FUNDS_BY_YEAR),
    "treasury 4%": ("treasury", 0.04),
    "fund": ("fund", 0.0),
}
# what a cell of either sweep keeps in the results file: the walk's totals
# and where it ended against its line, not its path
CELL_KEYS = ("clause", "arm", "hurdle", "aum", "participation", "incentive", "incentive_paid",
             "clawback", "escrow_value", "manager_take", "gross_pl", "investor_net",
             "over_the_line", "lifetime_catch_up_finish", "lifetime_cap", "charged_in")
COMPARISON_KEYS = ("clause", "arm", "against", "hurdle", "aum", "participation",
                   "investor_net_over_base", "take_over_base", "tie_to_the_dollar")


def lifetime_catch_up_finish(capital: float, life: float, perf: float, catch: float = 1.0) -> float:
    """Where the lifetime catch-up stops taking `catch` of every dollar over
    the line: perf x (hurdle dollars) / (catch - perf) over it, the same
    algebra as hurdle_incentive()'s yearly finish on the decade's hurdle
    dollars, capital x ((1 + h)^T - 1). A quarter of them at 20% and the
    full rate; a third at 80%; two thirds at 50%. A rate at or under perf
    never finishes."""
    if catch <= perf:
        return float("inf")
    return capital * (life - 1.0) * perf / (catch - perf)


def _slim(c: dict, keys=CELL_KEYS) -> dict:
    """A cell as the results file keeps it: the walk's totals and where it
    ended against its line, with the charged years as one string."""
    out = {k: c[k] for k in keys if k in c}
    if "charged_years" in c and "charged_in" in keys:
        out["charged_in"] = " ".join(c["charged_years"])
    return out


def catch_up_rate_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                        clauses=CATCH_UP_RATE_CLAUSES, arms=SIGNING_ARMS) -> list[dict]:
    """Section 21's seven arms under the catch-up at 80% and at 50% of
    every dollar over the hurdle, instead of the full waterfall.

    Section 21 found that an unfinished lifetime catch-up pays the investor
    the line under either schedule - the cap short of the finish is
    everything over the line, so the schedule only decides which manager
    keeps the slice - and the two documents tied on the net to the dollar
    in two cells. It closed by saying the finish moves out at 80% and 50%,
    to perf x hurdle dollars / (catch - perf), and the tie window with it.
    Section 17 ran those rates on the yearly clause with no clawback and
    found they barely moved, because the years that get charged finish the
    catch-up at any rate. This runs them under the clawback, where the
    finish is the decade's and the cells short of it are a third of the
    surface at 5%.

    Predictions, written first.

    THE FINISH MOVES OUT AND THE 2% ROW DOES NOT NOTICE. At two-and-twenty
    the lifetime finish is a third of the hurdle dollars at 80% and two
    thirds at 50%: 7.3%, 20.9% and 38.5% of the capital at 2%, 5% and 8%,
    and 14.6%, 41.8% and 77%. Section 21's 2% row had 30 cells past 5.5%
    and 5 under it, and the nearest cell over stood 16% of capital over
    its line, so 30 stay past the finish at both rates. At 5% the 14 past
    15.7% become 8 to 12 past 20.9% and 3 to 8 past 41.8%; at 8% none at
    either rate. And section 21's identity holds at both rates: the
    terminal test returns nothing in every charged cell past the finish
    and something in every charged cell short of it.

    THE TIE DOES NOT SURVIVE THE RATE. Short of the finish the cap at a
    rate c is c x (what stands over the line), so the investor is paid
    the line plus (1 - c) of the slice, and the slice is bigger under the
    document with no 2% in it. So the two ties to the dollar in section
    21's 378 catch-up comparisons against the same document are 0 at 80%
    and 0 at 50%, and the investor prefers zero-and-thirty in 378 of 378
    at each rate, 756 of 756 in all, on the net.

    THE WINDOW WIDENS AND THE GAP INSIDE IT IS (1 - c) OF THE SLICE. In
    every cell where both schedules end over the line and short of the
    finish under the terminal test, the net gap between them is (1 - c) x
    the difference in what stands over the line, to the dollar. Section
    21 had two such cells at the full rate; the finish moves out, so there
    are at least 8 at 80% and at least 12 at 50%.

    THE CHARGES BARELY MOVE, THE KEPT CARRY DOES. Section 17's finding
    carries over to the charges: the carry charged along the way across
    the surface falls by under 5% at 80% and under 20% at 50%, at every
    hurdle under both schedules. The lifetime test is where the rate
    bites: the two-and-twenty terminal arm keeps at least 10% less at the
    5% hurdle at 80% and at least 25% less at 50%.
    """
    cells = clause_signing_sweep(rows, knees, hurdles, clauses, arms)
    for c in cells:
        kw = _variant(c["clause"])
        catch = kw.get("catch", 1.0) if c["hurdle_run"] > 0.0 else 1.0
        life = c["lifetime_line"] / c["aum"]
        c["catch"] = catch
        c["lifetime_catch_up_finish"] = lifetime_catch_up_finish(c["aum"], life, c["perf"], catch)
    return cells


def clause_escrow_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                        clauses=ESCROW_CLAUSES, arms=CLAUSE_ESCROW_ARMS) -> list[dict]:
    """Section 20's escrow rows and section 21's path on the compounding
    hurdle and the catch-up, which both sections ran on the yearly hard
    hurdle only: zero-and-thirty, terminal test, the paid carry in cash,
    in treasuries at 2%, on the decade's fed funds path, at 4%, and in the
    fund.

    Predictions, written first.

    THE PATH IS BETWEEN THE FLAT ROWS ON BOTH CLAUSES. Neither clause
    charges in 2022 or 2023 - the catch-up charges in the yearly hurdle's
    years and the compounding line stands above the yearly mark - so every
    charge waits through the same 2022-2024 the yearly hurdle's did, and
    the path's escrow is worth more than the 2% one and less than the 4%
    one in every charged cell of both clauses, with the kept dollars
    across the surface nearer the 4% row at every hurdle.

    THE ESCROW TURNS THE COMPOUNDING HURDLE'S CLAWBACK ON. Section 21
    found the compounding hurdle's charges are never refunded because each
    is read over a line above the lifetime one; the same arithmetic puts
    them just under the lifetime cap, 3% to 10% of the charges under it in
    the cells the terminal test did not bite in cash (5, 7 and 6 cells of
    35, 30 and 15 at 2%, 5% and 8%). An escrow that grows g raises its
    value by g and the cap by 30% of g, so 70% of the path's median 9%
    growth is more than the room at 2% and about the room at 5%: under
    the path the test bites in at least 20 cells at 2% and at least 12 at
    5%, under the fund escrow in at least 30 and at least 20, and in
    every cell it newly bites the manager still keeps more than he kept
    in cash - the cap, which is 30% of the growth over his cash carry.

    THE TREASURY RATE IS WORTH NOTHING TO THE INVESTOR UNDER AN UNFINISHED
    CATCH-UP. Short of the finish the cap is everything over the line with
    the escrow's value put back, so a dollar of growth is a dollar of cap:
    in every charged cell that ends over the line and short of the finish
    under both the cash escrow and the path, the manager keeps 100% of the
    escrow's growth to the dollar and the investor's returned dollars are
    the cash arm's to the dollar. And the growth lifts cells over the
    line: the catch-up charged a third of the capital in the cells that
    returned everything at 8%, four of which stand under 3% of capital
    under their line, so the path lifts 2 to 4 of the 25 over it, where
    it lifted none of the yearly hurdle's 22.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for h in hurdles:
            for clause in clauses:
                kw = _variant(clause)
                for arm, (escrow, er) in arms.items():
                    for r in col:
                        c = _signing_cell(col, r, knee, rate, h, arm, 0.0, 0.30, "terminal",
                                          escrow, er, clause=clause)
                        life = c["lifetime_line"] / r["aum"]
                        c.update({
                            "clause": clause,
                            "over_the_line": c["final_nav"] + c["incentive"] - r["aum"] * life,
                            "lifetime_catch_up_finish": lifetime_catch_up_finish(
                                r["aum"], life, 0.30, kw.get("catch", 1.0)) if kw["form"] == "catch_up" else None,
                        })
                        out.append(c)
    return out


def catch_up_rate_verdicts(cells: list[dict], plain: list[dict], matched: list[dict],
                           escrows: list[dict], full: list[dict] | None = None,
                           full_matched: list[dict] | None = None) -> dict:
    """The predictions in catch_up_rate_sweep's and clause_escrow_sweep's
    docstrings, scored. `full` and `full_matched` are section 21's cells
    and same-document comparison, the catch-up at the full rate, for the
    counts the predictions start from."""
    pct = lambda h: f"{h:.0%}"
    hurdles = sorted({c["hurdle"] for c in cells})
    top = max(hurdles)
    clauses = [c for c in CATCH_UP_RATE_CLAUSES if any(x["clause"] == c for x in cells)]
    arms = [a for a in SIGNING_ARMS if a != "0-and-30, plain"]
    two_arms = [a for a in arms if a.startswith("2-and-20")]
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    by = {}
    for c in cells:
        by.setdefault((c["clause"], c["arm"]), {})[(c["hurdle"], c["aum"], c["participation"])] = c
    if full:
        for c in full:
            if c["clause"] == "catch_up 100%":
                by.setdefault(("catch_up 100%", c["arm"]), {})[(c["hurdle"], c["aum"], c["participation"])] = c
    of = lambda clause, a: by.get((clause, a), {})
    total = lambda these, field, h: sum(c[field] for k, c in these.items() if k[0] == h)
    count = lambda rows, field, clause, a, h: sum(c[field] for c in rows if c["clause"] == clause
                                                   and c["arm"] == a and c["hurdle"] == h)
    score = lambda rows, clause, a: {
        pct(h): {"g_star": next((c["indifference_return"] for c in rows if c["clause"] == clause
                                 and c["arm"] == a and c["hurdle"] == h), None),
                 "algebra_yes": count(rows, "algebra_prefers_2_and_20", clause, a, h),
                 "net_yes": count(rows, "investor_prefers_2_and_20", clause, a, h),
                 "ties": sum(abs(c["investor_net_over_base"]) < 1.0 for c in rows if c["clause"] == clause
                             and c["arm"] == a and c["hurdle"] == h),
                 "bill_cheaper": count(rows, "bill_is_cheaper", clause, a, h),
                 "of": sum(1 for c in rows if c["clause"] == clause and c["arm"] == a and c["hurdle"] == h)}
        for h in hurdles}
    all_clauses = (["catch_up 100%"] if full else []) + clauses
    kept = {clause: {a: {pct(h): total(of(clause, a), "incentive", h) / 1e9 for h in hurdles}
                     for a in arms} for clause in all_clauses}
    charged = {clause: {a: {pct(h): total(of(clause, a), "incentive_paid", h) / 1e9 for h in hurdles}
                        for a in arms} for clause in all_clauses}
    # the lifetime finish and the cells past it, on the terminal arms
    finish = {}
    for clause in all_clauses:
        for a in ("0-and-30, terminal", "2-and-20, terminal"):
            for h in hurdles:
                these = [c for k, c in of(clause, a).items() if k[0] == h and c["incentive_paid"] > 0]
                over = [c for c in these if c["over_the_line"] > c["lifetime_catch_up_finish"]]
                under = [c for c in these if c["over_the_line"] <= c["lifetime_catch_up_finish"]]
                finish.setdefault(clause, {}).setdefault(a, {})[pct(h)] = {
                    "charged": len(these), "over_the_finish": len(over),
                    "returned_nothing_over_it": sum(c["clawback"] <= tol(c) for c in over),
                    "returned_something_under_it": sum(c["clawback"] > tol(c) for c in under),
                    "finish_over_capital": next((c["lifetime_catch_up_finish"] / c["aum"] for c in these), None)}
    # the window: both schedules over the line and short of the finish
    # under the terminal test, where the gap is (1 - c) of the slice
    window = {}
    for clause in all_clauses:
        lo, hi = of(clause, "0-and-30, terminal"), of(clause, "2-and-20, terminal")
        catch = _variant(clause)["catch"]
        rows = []
        for k, c in hi.items():
            r = lo.get(k)
            if r is None:
                continue
            if (0.0 < c["over_the_line"] <= c["lifetime_catch_up_finish"]
                    and 0.0 < r["over_the_line"] <= r["lifetime_catch_up_finish"]):
                gap = c["investor_net"] - r["investor_net"]
                slice_gap = (1.0 - catch) * (c["over_the_line"] - r["over_the_line"])
                rows.append({"hurdle": k[0], "aum": k[1], "participation": k[2],
                             "over_the_line_0_and_30": r["over_the_line"], "over_the_line_2_and_20": c["over_the_line"],
                             "investor_net_over_base": gap, "one_minus_catch_of_the_slice": slice_gap,
                             "holds": abs(gap - slice_gap) < 1e-6 * max(abs(slice_gap), 1.0) + 1e-3,
                             "both_bite": c["clawback"] > tol(c) and r["clawback"] > tol(r),
                             "charges_under_the_cap_0_and_30": r["lifetime_cap"] - r["incentive"]})
        window[clause] = {"cells": sorted(rows, key=lambda x: (x["hurdle"], x["aum"], x["participation"])),
                          "count": len(rows), "holds": sum(x["holds"] for x in rows),
                          "both_bite": sum(x["both_bite"] for x in rows),
                          "holds_where_both_bite": sum(x["holds"] for x in rows if x["both_bite"])}
    ties = {clause: {a: score(matched, clause, a) for a in two_arms} for clause in clauses}
    if full_matched:
        ties["catch_up 100%"] = {a: score(full_matched, "catch_up 100%", a) for a in two_arms}
    same_pref = {clause: sum(s["net_yes"] for a in d.values() for s in a.values()) for clause, d in ties.items()}
    same_ties = {clause: sum(s["ties"] for a in d.values() for s in a.values()) for clause, d in ties.items()}
    same_of = {clause: sum(s["of"] for a in d.values() for s in a.values()) for clause, d in ties.items()}
    charged_move = {clause: {a: {h: (charged[clause][a][h] / charged["catch_up 100%"][a][h] - 1.0)
                                 if full and charged["catch_up 100%"][a][h] else None for h in charged[clause][a]}
                             for a in arms} for clause in clauses}
    kept_move = {clause: {a: {h: (kept[clause][a][h] / kept["catch_up 100%"][a][h] - 1.0)
                              if full and kept["catch_up 100%"][a][h] else None for h in kept[clause][a]}
                          for a in arms if "none" not in a} for clause in clauses}

    # the escrow on the two clauses
    eby = {}
    for c in escrows:
        eby.setdefault((c["clause"], c["arm"]), {})[(c["hurdle"], c["aum"], c["participation"])] = c
    e_clauses = sorted({c["clause"] for c in escrows})
    e_arms = [a for a in CLAUSE_ESCROW_ARMS if any(x["arm"] == a for x in escrows)]
    eof = lambda clause, a: eby.get((clause, a), {})
    escrow = {}
    for clause in e_clauses:
        cash, low, path, high = (eof(clause, a) for a in ("cash", "treasury 2%", "treasury path", "treasury 4%"))
        charged_cells = [k for k, c in cash.items() if c["incentive_paid"] > 0]
        d = {"charged_cells": len(charged_cells),
             "kept_bn": {a: {pct(h): total(eof(clause, a), "incentive", h) / 1e9 for h in hurdles} for a in e_arms},
             "returned_bn": {a: {pct(h): total(eof(clause, a), "clawback", h) / 1e9 for h in hurdles} for a in e_arms},
             "bites": {a: {pct(h): sum(1 for k, c in eof(clause, a).items() if k[0] == h and c["clawback"] > tol(c))
                           for h in hurdles} for a in e_arms},
             "returns_everything_at_top": {a: sum(1 for k, c in eof(clause, a).items()
                                                  if k[0] == top and c["returned_everything"]) for a in e_arms}}
        if path and low and high:
            between = [k for k in charged_cells if low[k]["escrow_value"] - tol(path[k]) <= path[k]["escrow_value"]
                       <= high[k]["escrow_value"] + tol(path[k])]
            d["path_between_the_flat_rows"] = len(between)
            d["path_over_the_4pct_row"] = sum(1 for k in charged_cells
                                              if path[k]["escrow_value"] > high[k]["escrow_value"] + tol(path[k]))
            d["path_nearer_the_4pct_row"] = {pct(h): abs(d["kept_bn"]["treasury path"][pct(h)] - d["kept_bn"]["treasury 4%"][pct(h)])
                                             < abs(d["kept_bn"]["treasury path"][pct(h)] - d["kept_bn"]["treasury 2%"][pct(h)])
                                             for h in hurdles}
            d["charged_years"] = sorted({y for k in charged_cells for y in path[k]["charged_years"]})
            growth = sorted(path[k]["escrow_value"] / path[k]["incentive_paid"] - 1.0 for k in charged_cells)
            d["path_growth_median"] = float(np.median(growth)) if growth else None
            d["path_growth_range"] = [growth[0], growth[-1]] if growth else None
        for a in e_arms:
            if a == "cash":
                continue
            these = eof(clause, a)
            keeps_all, keeps_all_of, keeps_perf, keeps_perf_of, more_than_cash, more_of = 0, 0, 0, 0, 0, 0
            same_back, same_back_of, newly, newly_more, lifted = 0, 0, 0, 0, 0
            for k in charged_cells:
                mine, theirs = these[k], cash[k]
                growth = mine["escrow_value"] - mine["incentive_paid"]
                extra = mine["incentive"] - theirs["incentive"]
                bit_cash, bit_mine = theirs["clawback"] > tol(theirs), mine["clawback"] > tol(mine)
                if clause.startswith("catch_up"):
                    short = lambda c: 0.0 < c["over_the_line"] <= c["lifetime_catch_up_finish"]
                    if short(mine) and short(theirs) and bit_cash and bit_mine:
                        keeps_all_of += 1
                        keeps_all += abs(extra - growth) < tol(mine)
                        same_back_of += 1
                        same_back += abs(mine["clawback"] - theirs["clawback"]) < tol(mine)
                else:
                    # section 20's count: where both escrows keep something
                    # and both tests bit
                    if bit_cash and bit_mine and mine["incentive"] > 0 and theirs["incentive"] > 0:
                        keeps_perf_of += 1
                        keeps_perf += abs(extra - 0.30 * growth) < tol(mine)
                    if bit_mine and not bit_cash:
                        newly += 1
                        newly_more += extra > tol(mine)
                if mine["incentive"] > 0 and theirs["incentive"] > 0:
                    more_of += 1
                    more_than_cash += extra > tol(mine)
                if theirs["returned_everything"] and not mine["returned_everything"]:
                    lifted += 1
            d.setdefault("manager_keeps_more_than_cash", {})[a] = [more_than_cash, more_of]
            d.setdefault("lifted_over_the_line", {})[a] = lifted
            if clause.startswith("catch_up"):
                d.setdefault("manager_keeps_all_the_growth_short_of_the_finish", {})[a] = [keeps_all, keeps_all_of]
                d.setdefault("investor_returned_the_cash_arms_dollars_short_of_the_finish", {})[a] = [same_back, same_back_of]
            else:
                d.setdefault("manager_keeps_perf_of_the_growth_where_both_bite", {})[a] = [keeps_perf, keeps_perf_of]
                d.setdefault("newly_bites", {})[a] = [newly_more, newly]
        escrow[clause] = d

    v = {"catch_up_rates": {clause: _variant(clause)["catch"] for clause in clauses},
         "against_plain_0_and_30": {clause: {a: score(plain, clause, a) for a in two_arms} for clause in clauses},
         "against_the_same_document": ties,
         "same_document_prefers_2_and_20": same_pref, "same_document_ties": same_ties,
         "same_document_of": same_of,
         "kept_bn": kept, "charged_bn": charged,
         "charged_over_the_full_rate": charged_move, "kept_over_the_full_rate": kept_move,
         "catch_up_finish": finish, "window": window,
         "escrow": escrow}
    v["predictions"] = _catch_up_rate_predictions(v, hurdles, bool(full))
    return v


def _catch_up_rate_predictions(v: dict, hurdles, with_full: bool) -> list[dict]:
    """Each prediction of the two docstrings against the numbers, held or
    failed, with what was measured."""
    pct = lambda h: f"{h:.0%}"
    hs = sorted(hurdles)
    low, mid, top = pct(hs[0]), pct(hs[len(hs) // 2]), pct(hs[-1])
    out = []
    f80 = v["catch_up_finish"].get("catch_up 80%", {}).get("2-and-20, terminal", {})
    f50 = v["catch_up_finish"].get("catch_up 50%", {}).get("2-and-20, terminal", {})
    identity = all(d["returned_nothing_over_it"] == d["over_the_finish"]
                   and d["returned_something_under_it"] == d["charged"] - d["over_the_finish"]
                   for clause in v["catch_up_finish"].values() for arm in clause.values() for d in arm.values())
    counts = (f80 and f50 and f80[low]["over_the_finish"] == 30 and f50[low]["over_the_finish"] == 30
              and 8 <= f80[mid]["over_the_finish"] <= 12 and 3 <= f50[mid]["over_the_finish"] <= 8
              and f80[top]["over_the_finish"] == 0 and f50[top]["over_the_finish"] == 0)
    out.append({"prediction": f"2-and-20 terminal cells past the finish: {low} 30 at both rates, {mid} 8-12 at 80% and "
                              f"3-8 at 50%, {top} none; nothing returned past it, something short of it",
                "held": bool(identity and counts),
                "measured": str({clause: {h: (d["over_the_finish"], d["charged"]) for h, d in arm.items()}
                                 for clause, c in v["catch_up_finish"].items()
                                 for a, arm in c.items() if a == "2-and-20, terminal"})
                            + f" (past the finish, of charged); identity {'holds' if identity else 'fails'}"})
    pref = {c: (v["same_document_prefers_2_and_20"][c], v["same_document_ties"][c], v["same_document_of"][c])
            for c in CATCH_UP_RATE_CLAUSES if c in v["same_document_prefers_2_and_20"]}
    out.append({"prediction": "against the same document the investor prefers 0-and-30 in 378 of 378 at 80% and at 50%, "
                              "with no ties to the dollar",
                "held": all(p == 0 and t == 0 for p, t, _ in pref.values()),
                "measured": ", ".join(f"{c}: 2-and-20 preferred in {p} of {n}, {t} ties" for c, (p, t, n) in pref.items())})
    w = v["window"]
    out.append({"prediction": "the window (both schedules over the line, short of the finish) is 8+ cells at 80% and "
                              "12+ at 50%, and the net gap in every one is (1 - c) of the slice to the dollar",
                "held": (w.get("catch_up 80%", {}).get("count", 0) >= 8 and w.get("catch_up 50%", {}).get("count", 0) >= 12
                         and all(d["holds"] == d["count"] for d in w.values())),
                "measured": ", ".join(f"{c}: {d['count']} cells, identity in {d['holds']}" for c, d in w.items())})
    cm, km = v["charged_over_the_full_rate"], v["kept_over_the_full_rate"]
    if with_full:
        charges_ok = (all(abs(x) < 0.05 for a in cm["catch_up 80%"].values() for x in a.values() if x is not None)
                      and all(abs(x) < 0.20 for a in cm["catch_up 50%"].values() for x in a.values() if x is not None))
        k80, k50 = km["catch_up 80%"]["2-and-20, terminal"][mid], km["catch_up 50%"]["2-and-20, terminal"][mid]
        kept_ok = k80 is not None and k50 is not None and k80 <= -0.10 and k50 <= -0.25
        worst = {c: max((abs(x) for a in cm[c].values() for x in a.values() if x is not None), default=0.0) for c in cm}
        kept_text = (f"{k80:+.1%} and {k50:+.1%}" if kept_ok or (k80 is not None and k50 is not None)
                     else "nothing at the full rate")
        measured = (f"charges move at most {worst['catch_up 80%']:.1%} at 80% and {worst['catch_up 50%']:.1%} at 50%; "
                    f"2-and-20 terminal keeps {kept_text} at {mid}")
    else:
        charges_ok = kept_ok = False
        measured = "section 21's full-rate cells not given"
    out.append({"prediction": f"the charges move under 5% at 80% and under 20% at 50% everywhere; the 2-and-20 terminal "
                              f"arm keeps 10%+ less at {mid} at 80% and 25%+ less at 50%",
                "held": bool(charges_ok and kept_ok), "measured": measured})
    e = v["escrow"]
    between_ok = all(d.get("path_between_the_flat_rows") == d["charged_cells"]
                     and all(d.get("path_nearer_the_4pct_row", {"": False}).values()) for d in e.values())
    out.append({"prediction": "the path is between the flat 2% and 4% rows in every charged cell of both clauses, nearer 4%",
                "held": bool(e) and between_ok,
                "measured": "; ".join(f"{c}: between in {d.get('path_between_the_flat_rows')} of {d['charged_cells']}, "
                                      f"nearer 4% {d.get('path_nearer_the_4pct_row')}" for c, d in e.items())})
    cu = e.get("cumulative", {})
    bites = cu.get("bites", {})
    newly = cu.get("newly_bites", {})
    bites_ok = ("treasury path" in bites and "fund" in bites
                and bites["treasury path"][low] >= 20 and bites["treasury path"][mid] >= 12
                and bites["fund"][low] >= 30 and bites["fund"][mid] >= 20
                and all(n[0] == n[1] for n in newly.values()))
    out.append({"prediction": f"the escrow turns the compounding hurdle's clawback on: the path bites in 20+ cells at {low} "
                              f"and 12+ at {mid}, the fund in 30+ and 20+, and every newly bitten cell still keeps more than cash",
                "held": bool(bites_ok),
                "measured": f"bites {bites}; newly bitten keeping more {newly}"})
    ca = e.get("catch_up 100%", {})
    keeps = ca.get("manager_keeps_all_the_growth_short_of_the_finish", {}).get("treasury path", [0, 0])
    same = ca.get("investor_returned_the_cash_arms_dollars_short_of_the_finish", {}).get("treasury path", [0, 0])
    lifted = ca.get("lifted_over_the_line", {}).get("treasury path")
    out.append({"prediction": "under an unfinished catch-up the manager keeps 100% of the path's growth and the investor "
                              f"gets the cash arm's dollars back, to the dollar, in every such cell; the path lifts 2-4 of the 25 at {top}",
                "held": bool(ca) and keeps[0] == keeps[1] and same[0] == same[1] and keeps[1] > 0 and lifted is not None and 2 <= lifted <= 4,
                "measured": f"keeps all the growth in {keeps[0]} of {keeps[1]}, cash arm's dollars back in {same[0]} of {same[1]}, "
                            f"lifted {lifted}; everything returned at {top}: {ca.get('returns_everything_at_top')}"})
    return out


def print_catch_up_rates(cells: list[dict], escrows: list[dict], verdicts: dict) -> None:
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    hurdles = sorted({c["hurdle"] for c in cells})
    mid = rates[len(rates) // 2]
    v = verdicts
    cell = {(c["clause"], c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in cells}
    print(f"\n22. THE CATCH-UP AT 80% AND 50% UNDER THE CLAWBACK, AND THE ESCROW PATH ON THE OTHER TWO CLAUSES   "
          f"at {mid:.0%} participation")
    for clause in CATCH_UP_RATE_CLAUSES:
        print(f"\n   {clause}, {hurdles[len(hurdles) // 2]:.0%} hurdle - the investor's decade net of fees, $m, and the "
              f"manager's take, under each arm:")
        print(f"\n{'AUM':>9} " + " ".join(f"{a:>20}" for a in SIGNING_ARMS))
        h = hurdles[len(hurdles) // 2]
        for aum in aums:
            row = []
            for a in SIGNING_ARMS:
                c = cell.get((clause, a, h, aum, mid))
                row.append(f"{'-':>20}" if c is None else
                           f"{c['investor_net'] / 1e6:>10,.0f} {c['manager_take'] / 1e6:>8,.0f}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    print("\n   The lifetime finish, as a share of the capital, and the charged cells past it on the terminal arms "
          "(returned nothing past it / returned something short of it):")
    print(f"\n{'clause':>14} {'arm':>20} " + " ".join(f"{h:>26}" for h in next(iter(v['catch_up_finish'].values()))['2-and-20, terminal']))
    for clause, arms in v["catch_up_finish"].items():
        for a, d in arms.items():
            print(f"{clause:>14} {a:>20} " + " ".join(
                f"{s['finish_over_capital'] or 0.0:>6.1%} {s['over_the_finish']:>3}/{s['charged']:<3} "
                f"{s['returned_nothing_over_it']:>3}/{s['returned_something_under_it']:<3}" for s in d.values()))
    print("\n   Two-and-twenty against plain zero-and-thirty and against the same document: g*, the algebra's "
          "call, the cells of 42 the investor prefers two-and-twenty in on the net, the ties to the dollar, and the bill:")
    print(f"\n{'clause':>14} {'arm':>20} {'against':>8} {'hurdle':>7} {'g*':>6} {'algebra':>8} {'net':>5} {'ties':>5} {'bill':>5} {'of':>3}")
    for clause in v["against_the_same_document"]:
        for label, table in (("plain", v["against_plain_0_and_30"].get(clause, {})),
                             ("same", v["against_the_same_document"][clause])):
            for a, rows in table.items():
                for hh, s in rows.items():
                    g = s["g_star"]
                    g_text = "never" if g is None else ("any" if g <= 0 else f"{g:.1%}")
                    print(f"{clause:>14} {a:>20} {label:>8} {hh:>7} {g_text:>6} {s['algebra_yes']:>8} "
                          f"{s['net_yes']:>5} {s['ties']:>5} {s['bill_cheaper']:>5} {s['of']:>3}")
    print("\n   Carry charged and kept across the surface, $bn, per rate:")
    first = next(iter(v["kept_bn"].values()))
    print(f"\n{'clause':>14} {'arm':>20} " + " ".join(f"{h:>15}" for h in first["0-and-30, none"]))
    for clause, arms in v["kept_bn"].items():
        for a, d in arms.items():
            print(f"{clause:>14} {a:>20} " + " ".join(f"{v['charged_bn'][clause][a][h]:>7.2f} {k:>7.2f}" for h, k in d.items()))
    print("\n   The window - both schedules over the line and short of the finish under the terminal test - and "
          "the net gap against (1 - c) of the slice, $m:")
    for clause, w in v["window"].items():
        print(f"\n   {clause}: {w['count']} cells, the identity holds in {w['holds']}; the test bit on both sides in "
              f"{w['both_bite']}, where it holds in {w['holds_where_both_bite']}")
        for x in w["cells"]:
            print(f"   {x['hurdle']:>4.0%} {x['aum'] / 1e9:>6.1f}bn {x['participation']:>4.0%}  over 0-30 "
                  f"{x['over_the_line_0_and_30'] / 1e6:>9,.1f}  over 2-20 {x['over_the_line_2_and_20'] / 1e6:>9,.1f}  "
                  f"gap {x['investor_net_over_base'] / 1e6:>9,.1f}  (1-c) x slice {x['one_minus_catch_of_the_slice'] / 1e6:>9,.1f}")
    ecell = {(c["clause"], c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in escrows}
    print("\n   The escrow on the compounding hurdle and the catch-up, zero-and-thirty, terminal test - what the "
          "manager keeps, $m, and the escrow's growth, per arm:")
    for clause, d in v["escrow"].items():
        for h in hurdles:
            print(f"\n   {clause}, {h:.0%} hurdle")
            print(f"{'AUM':>9} " + " ".join(f"{a:>18}" for a in CLAUSE_ESCROW_ARMS))
            for aum in aums:
                row = []
                for a in CLAUSE_ESCROW_ARMS:
                    c = ecell.get((clause, a, h, aum, mid))
                    if c is None or c["incentive_paid"] == 0.0:
                        row.append(f"{'-':>18}")
                    else:
                        row.append(f"{c['incentive'] / 1e6:>9,.0f} {c['escrow_value'] / c['incentive_paid'] - 1:>+7.1%}")
                print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
        print(f"\n   {clause}: kept $bn { {a: {h: round(x, 2) for h, x in k.items()} for a, k in d['kept_bn'].items()} }")
        print(f"   bites {d['bites']}; everything returned at the top hurdle {d['returns_everything_at_top']}; "
              f"charged in {d.get('charged_years')}; path growth median {d.get('path_growth_median') or 0.0:.1%}, "
              f"between the flat rows in {d.get('path_between_the_flat_rows')} of {d['charged_cells']}, "
              f"over the 4% row in {d.get('path_over_the_4pct_row')}")
        for key in ("manager_keeps_perf_of_the_growth_where_both_bite", "newly_bites",
                    "manager_keeps_all_the_growth_short_of_the_finish",
                    "investor_returned_the_cash_arms_dollars_short_of_the_finish",
                    "manager_keeps_more_than_cash", "lifted_over_the_line"):
            if key in d:
                print(f"   {key}: {d[key]}")
    print("\n   Predictions:")
    for p in v["predictions"]:
        print(f"   {'held' if p['held'] else 'FAILED':>6}  {p['prediction']}: {p['measured']}")


STACKED_RATE_CLAUSES = ("cumulative catch_up 100%", "cumulative catch_up 80%", "cumulative catch_up 50%")
FLOATING_CLAUSES = ("hard", "cumulative", "catch_up 100%")
FED_FUNDS_DECADE_MEAN = float(np.mean(list(FED_FUNDS_BY_YEAR.values())))
HURDLE_LINES = {
    # name: the hurdle the walk runs at - the decade's fed funds by year,
    # the same decade spread flat, and the flat 2% of sections 16-22, which
    # is in the file already and is rerun here so the harness is checked
    # against it before anything new is read
    "path": FED_FUNDS_BY_YEAR,
    "flat mean": FED_FUNDS_DECADE_MEAN,
    "flat 2%": 0.02,
}
FLOATING_KEYS = CELL_KEYS + ("line",)


def stacked_rate_sweep(rows: list[dict], knees: list[dict], hurdles=(0.02, 0.05, 0.08),
                       clauses=STACKED_RATE_CLAUSES, arms=SIGNING_ARMS) -> list[dict]:
    """Section 21's seven arms under the stacked clause of section 18 - the
    compounding hurdle with the catch-up on top of it - at the full rate,
    80% and 50%.

    Section 18 ran the stacked clause at all three rates, at zero-and-thirty
    with and without the terminal clawback, and section 19 ran it at
    two-and-twenty at the full rate. What has not been run is the stacked
    clause under the signing arms - the interim test, both schedules, the
    scores against plain zero-and-thirty and against the same document -
    at any rate, and section 22's question, what a rate under the full one
    does to the tie, at the one clause whose line compounds. The
    zero-and-thirty arms with no clawback and with the terminal one are
    section 18's rows and are checked against its file to the dollar before
    anything else is read.

    Predictions, written first.

    THE RATE CHANGES THE SIZE OF A CHARGE AND NOT WHETHER THERE IS ONE.
    Section 18's stacking argument: the catch-up acts above the line and
    the line is the compounding hurdle's whatever the rate, so a lower rate
    takes less in a year that does not finish and leaves a higher NAV, and
    the mark with it, but on this tape the years that charge are years the
    fund stands far over its line. So the stacked clause at 80% and at 50%
    charges exactly the years it charges at the full rate in all but ten
    of the 756 hurdled cells at each rate (six arms, three hurdles, 42
    cells), on both schedules.

    THE TIE IS THE FULL RATE'S HERE TOO. Short of the lifetime finish the
    cap at the full rate is everything over the line under either
    schedule, so in every window cell - both schedules over the line and
    short of the finish under the terminal test - where the test bites on
    both sides, the two documents tie on the net to the dollar at the full
    rate, and there are at least two such cells; at 80% and 50% there are
    no ties, the investor prefers zero-and-thirty against the same document
    in 378 of 378 at each rate, and in every window cell the gap is (1 - c)
    of the slice to the dollar.

    THE CHARGES FALL MORE THAN THE YEARLY CATCH-UP'S DID, AND MORE AT
    TWO-AND-TWENTY. Section 22 found the yearly catch-up's charges along
    the way move under 3.4% at 80% and 15.8% at 50%, because the charged
    years finish the catch-up at any rate. Over a compounded line the
    catch-up has further to go: section 18's zero-and-thirty rows fall
    0.7%, 5.6% and 14% at 80% and 4.7%, 24% and 41% at 50% across the 2%,
    5% and 8% surfaces. At two-and-twenty the line stands further over the
    mark in every year - 32% against 17% in 2021, section 19 - so fewer
    years finish and the fall is larger at every hurdle: at the 5% hurdle
    the two-and-twenty arm with no clawback charges more than 6% less at
    80% and more than 24% less at 50%, and its terminal arm keeps at least
    11% less at 80% and 39% less at 50%, the yearly catch-up's falls.

    THE FINISH IS THE SAME AND THE IDENTITY IS NOT. The lifetime line
    compounds the same way under either clause, and the charges differ by
    a few percent, so the cells past the finish on the two-and-twenty
    terminal arm are section 22's yearly counts within two at every rate
    and hurdle - 30, 30, 30 at 2%; 14, 10, 6 at 5%; none at 8% - and on
    that arm nothing is returned past the finish and something short of it
    in every charged cell. On the zero-and-thirty terminal arm the
    compounding line exempts along the way what the lifetime cap also
    exempts, so the charges sit under the cap short of the finish more
    often than the yearly clause's did: the "something short of it" clause
    fails in at least 8 cells across the three rates, against section 22's
    8 across its three.
    """
    cells = clause_signing_sweep(rows, knees, hurdles, clauses, arms)
    for c in cells:
        kw = _variant(c["clause"])
        catch = kw.get("catch", 1.0) if c["hurdle_run"] > 0.0 else 1.0
        life = c["lifetime_line"] / c["aum"]
        c["catch"] = catch
        c["lifetime_catch_up_finish"] = lifetime_catch_up_finish(c["aum"], life, c["perf"], catch)
    return cells


def floating_hurdle_sweep(rows: list[dict], knees: list[dict], clauses=FLOATING_CLAUSES,
                          arms=SIGNING_ARMS, lines=HURDLE_LINES) -> list[dict]:
    """A document that floats the hurdle to the treasury rate, instead of
    fixing it at 2%, 5% or 8%: section 21's seven arms under the yearly
    hard hurdle, the compounding hurdle and the catch-up, with the line at
    the decade's own fed funds by calendar year, at the same decade spread
    flat (1.78%), and at the flat 2% every section since 16 has run.

    Section 21 said the fixed line is the wrong one for a document that
    floats it, and ran the path on the escrow only. fund_walk() now takes
    the hurdle as a table by year the way it takes the escrow rate, and
    this runs it. The flat 2% rows reproduce sections 20 and 21 to the
    dollar and are read as the check on the harness; the flat-mean rows
    are the comparison the path should be read against, since they
    compound to the same place.

    Predictions, written first.

    THE LIFETIME LINE IS THE FLAT MEAN'S, A QUARTER OF A POINT UNDER. The
    path compounds to 119.05% of the capital over the decade's bars and
    the flat mean to 119.28%, so every lifetime cap on the path is under
    the flat mean's by 30% of 0.23% of the capital on the hard hurdle -
    $7m on a $10bn fund - and by the same hurdle dollars on the other two
    clauses, and never by more.

    THE PATH IS LOWEST IN THE YEARS THE FUND EARNED. The clauses charge in
    2016, 2017, 2019, 2020, 2021 and 2024, whose rates are 0.40%, 1.0%,
    2.2%, 0.38%, 0.08% and 5.1% - 9.2 points against 12 at a flat 2% and
    10.7 at the flat mean. So on the yearly hard hurdle the path charges
    more along the way than the flat 2% and than the flat mean in every
    cell that charges the same years; and it charges 2016 in cells the 2%
    line did not, because a line at 0.40% is under the $100m fund's 1.9%
    over its mark that year. Under the terminal test the path keeps within
    1% of the flat mean's carry in every cell where both tests bite - the
    cap is the cap - and keeps more wherever the flat mean's test does not
    bite.

    THE CATCH-UP DOES NOT KNOW WHICH LINE IT CLEARED. Every charged year
    finishes its catch-up on the path - at 5.1% in a year 34% over the
    mark, and at under 2.2% in the others - so the charge is the plain fee
    on the whole excess, as it is at 2%: in every cell where the path and
    the flat 2% charge the same years their charges along the way are the
    same to the dollar, and the cells that differ are the ones the path
    charges in 2016. On the compounding hurdle the path charges 2016 or
    2017 in more cells than the 2% line, because after 2015 and 2016 the
    line stands 0.5% over the capital against 4%, and 2024's exemption is
    12.3% of the 2021 mark against 6.1%, so across the surface at
    zero-and-thirty with no clawback its charges sit between section 18's
    flat 2% row ($30.9bn) and flat 5% row ($10.6bn), nearer the 2%.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for line, h in lines.items():
            label = FED_FUNDS_DECADE_MEAN if isinstance(h, dict) else h
            for clause in clauses:
                for arm, (mgmt, perf, claw, hurdled) in arms.items():
                    for r in col:
                        form = clause if hurdled else "hard"
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h if hurdled else 0.0,
                                      clawback=claw, **_variant(form))
                        c = _signing_row(w, r, knee, rate, h if hurdled else 0.0, arm, mgmt, perf,
                                         claw, "cash", 0.0, label, form)
                        life = w["schedule"][-1]["lifetime_line"] / r["aum"]
                        kw = _variant(form)
                        if isinstance(c["hurdle_run"], dict):
                            # the algebra wants one number for the line: the
                            # decade's, spread flat, which is what the clawed
                            # arms already use
                            c["hurdle_run"] = c["effective_hurdle"]
                        c.update({
                            "clause": clause, "line": line,
                            "over_the_line": w["final_nav"] + w["incentive"] - r["aum"] * life,
                            "lifetime_catch_up_finish": lifetime_catch_up_finish(
                                r["aum"], life, perf, kw.get("catch", 1.0)) if kw["form"] == "catch_up" else None,
                        })
                        out.append(c)
    return out


def stacked_floating_verdicts(stacked: list[dict], s_plain: list[dict], s_matched: list[dict],
                              floating: list[dict], f_matched: list[dict],
                              yearly_verdicts: dict | None = None,
                              section_18: list[dict] | None = None,
                              flat_rows: list[dict] | None = None) -> dict:
    """The predictions in stacked_rate_sweep's and floating_hurdle_sweep's
    docstrings, scored. `yearly_verdicts` are section 22's (the yearly
    catch-up at each rate), `section_18` its stacked rows at zero-and-thirty
    and `flat_rows` sections 20's and 21's cells at the 2% hurdle, for the
    counts the predictions start from and the reproduction checks."""
    pct = lambda h: f"{h:.0%}"
    hurdles = sorted({c["hurdle"] for c in stacked})
    arms = [a for a in SIGNING_ARMS if a != "0-and-30, plain"]
    two_arms = [a for a in arms if a.startswith("2-and-20")]
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    key = lambda c: (c["hurdle"], c["aum"], c["participation"])
    by = {}
    for c in stacked:
        by.setdefault((c["clause"], c["arm"]), {})[key(c)] = c
    of = lambda clause, a: by.get((clause, a), {})
    total = lambda these, field, h: sum(c[field] for k, c in these.items() if k[0] == h)
    clauses = [c for c in STACKED_RATE_CLAUSES if any(x["clause"] == c for x in stacked)]
    full = clauses[0]

    # section 18's rows reproduced: zero-and-thirty, none and terminal
    repro = {"checked": 0, "same_to_the_dollar": 0}
    if section_18:
        s18 = {(c["variant"], c["clawback_clause"], c["hurdle"], c["aum"], c["participation"]): c
               for c in section_18}
        for clause in clauses:
            for a, claw in (("0-and-30, none", False), ("0-and-30, terminal", True)):
                for k, c in of(clause, a).items():
                    t = s18.get((clause, claw, *k))
                    if t is None:
                        continue
                    repro["checked"] += 1
                    repro["same_to_the_dollar"] += (abs(t["incentive"] - c["incentive"]) < 1e-6
                                                    and abs(t["investor_net"] - c["investor_net"]) < 1e-6)

    # the years charged, against the full rate
    years = {}
    for clause in clauses[1:]:
        same = of_cells = 0
        for a in arms:
            for k, c in of(clause, a).items():
                f = of(full, a).get(k)
                if f is None:
                    continue
                of_cells += 1
                same += c["charged_years"] == f["charged_years"]
        years[clause] = {"same_as_full_rate": same, "of": of_cells}

    # kept and charged, and the moves against the full rate
    kept = {clause: {a: {pct(h): total(of(clause, a), "incentive", h) / 1e9 for h in hurdles}
                     for a in arms} for clause in clauses}
    charged = {clause: {a: {pct(h): total(of(clause, a), "incentive_paid", h) / 1e9 for h in hurdles}
                        for a in arms} for clause in clauses}
    move = lambda table, clause, a, h: (table[clause][a][h] / table[full][a][h] - 1.0) if table[full][a][h] else None
    charged_move = {clause: {a: {h: move(charged, clause, a, h) for h in charged[clause][a]} for a in arms}
                    for clause in clauses[1:]}
    kept_move = {clause: {a: {h: move(kept, clause, a, h) for h in kept[clause][a]} for a in arms if "none" not in a}
                 for clause in clauses[1:]}

    # the finish and the identity, on the terminal arms
    finish = {}
    for clause in clauses:
        for a in ("0-and-30, terminal", "2-and-20, terminal"):
            for h in hurdles:
                these = [c for k, c in of(clause, a).items() if k[0] == h and c["incentive_paid"] > 0]
                over = [c for c in these if c["over_the_line"] > c["lifetime_catch_up_finish"]]
                under = [c for c in these if c["over_the_line"] <= c["lifetime_catch_up_finish"]]
                finish.setdefault(clause, {}).setdefault(a, {})[pct(h)] = {
                    "charged": len(these), "over_the_finish": len(over),
                    "returned_nothing_over_it": sum(c["clawback"] <= tol(c) for c in over),
                    "returned_something_under_it": sum(c["clawback"] > tol(c) for c in under),
                    "under_the_cap_short_of_it": sum(c["clawback"] <= tol(c) for c in under),
                    "finish_over_capital": next((c["lifetime_catch_up_finish"] / c["aum"] for c in these), None)}

    # the window and the ties inside it
    window = {}
    for clause in clauses:
        lo, hi = of(clause, "0-and-30, terminal"), of(clause, "2-and-20, terminal")
        catch = _variant(clause)["catch"]
        rows = []
        for k, c in hi.items():
            r = lo.get(k)
            if r is None:
                continue
            if (0.0 < c["over_the_line"] <= c["lifetime_catch_up_finish"]
                    and 0.0 < r["over_the_line"] <= r["lifetime_catch_up_finish"]):
                gap = c["investor_net"] - r["investor_net"]
                slice_gap = (1.0 - catch) * (c["over_the_line"] - r["over_the_line"])
                both = c["clawback"] > tol(c) and r["clawback"] > tol(r)
                rows.append({"hurdle": k[0], "aum": k[1], "participation": k[2],
                             "over_the_line_0_and_30": r["over_the_line"], "over_the_line_2_and_20": c["over_the_line"],
                             "investor_net_over_base": gap, "one_minus_catch_of_the_slice": slice_gap,
                             "holds": abs(gap - slice_gap) < 1e-6 * max(abs(slice_gap), 1.0) + 1e-3,
                             "both_bite": both, "tie": abs(gap) < 1.0})
        window[clause] = {"cells": sorted(rows, key=lambda x: (x["hurdle"], x["aum"], x["participation"])),
                          "count": len(rows), "holds": sum(x["holds"] for x in rows),
                          "both_bite": sum(x["both_bite"] for x in rows),
                          "ties_where_both_bite": sum(x["tie"] for x in rows if x["both_bite"]),
                          "holds_where_both_bite": sum(x["holds"] for x in rows if x["both_bite"])}

    count = lambda rows, field, clause, a, h: sum(c[field] for c in rows if c["clause"] == clause
                                                   and c["arm"] == a and c["hurdle"] == h)
    score = lambda rows, clause, a: {
        pct(h): {"g_star": next((c["indifference_return"] for c in rows if c["clause"] == clause
                                 and c["arm"] == a and c["hurdle"] == h), None),
                 "algebra_yes": count(rows, "algebra_prefers_2_and_20", clause, a, h),
                 "net_yes": count(rows, "investor_prefers_2_and_20", clause, a, h),
                 "ties": sum(abs(c["investor_net_over_base"]) < 1.0 for c in rows if c["clause"] == clause
                             and c["arm"] == a and c["hurdle"] == h),
                 "bill_cheaper": count(rows, "bill_is_cheaper", clause, a, h),
                 "of": sum(1 for c in rows if c["clause"] == clause and c["arm"] == a and c["hurdle"] == h)}
        for h in hurdles}
    ties = {clause: {a: score(s_matched, clause, a) for a in two_arms} for clause in clauses}
    same_pref = {clause: sum(s["net_yes"] for a in d.values() for s in a.values()) for clause, d in ties.items()}
    same_ties = {clause: sum(s["ties"] for a in d.values() for s in a.values()) for clause, d in ties.items()}
    same_of = {clause: sum(s["of"] for a in d.values() for s in a.values()) for clause, d in ties.items()}

    # section 22's yearly counts, for the finish prediction
    yearly_finish = {}
    if yearly_verdicts:
        for clause, d in yearly_verdicts.get("catch_up_finish", {}).items():
            yearly_finish[clause] = {h: s["over_the_finish"] for h, s in d.get("2-and-20, terminal", {}).items()}

    # ---- the floating hurdle ----
    fby = {}
    for c in floating:
        fby.setdefault((c["line"], c["clause"], c["arm"]), {})[(c["aum"], c["participation"])] = c
    fof = lambda line, clause, a: fby.get((line, clause, a), {})
    f_clauses = [c for c in FLOATING_CLAUSES if any(x["clause"] == c for x in floating)]
    lines = [l for l in HURDLE_LINES if any(x["line"] == l for x in floating)]
    f_kept = {line: {clause: {a: sum(c["incentive"] for c in fof(line, clause, a).values()) / 1e9 for a in arms}
                     for clause in f_clauses} for line in lines}
    f_charged = {line: {clause: {a: sum(c["incentive_paid"] for c in fof(line, clause, a).values()) / 1e9 for a in arms}
                        for clause in f_clauses} for line in lines}
    # the flat 2% rows against sections 20 and 21
    flat_repro = {"checked": 0, "same_to_the_dollar": 0}
    if flat_rows and "flat 2%" in lines:
        theirs = {(c.get("clause", "hard"), c["arm"], c["aum"], c["participation"]): c
                  for c in flat_rows if c["hurdle"] == 0.02}
        for clause in f_clauses:
            for a in SIGNING_ARMS:
                for k, c in fof("flat 2%", clause, a).items():
                    t = theirs.get((clause, a, *k))
                    if t is None:
                        continue
                    flat_repro["checked"] += 1
                    flat_repro["same_to_the_dollar"] += (abs(t["incentive"] - c["incentive"]) < 1e-6
                                                         and abs(t["investor_net"] - c["investor_net"]) < 1e-6)
    # the lifetime line
    line_of = {}
    for line in lines:
        c = next(iter(fof(line, "hard", "0-and-30, terminal").values()), None)
        line_of[line] = c["lifetime_line"] / c["aum"] if c else None
    cap_under = {"checked": 0, "within_the_line": 0, "never_more": True, "max_gap_over_capital": 0.0}
    if "path" in lines and "flat mean" in lines:
        for clause in f_clauses:
            for a in ("0-and-30, terminal", "2-and-20, terminal", "0-and-30, interim", "2-and-20, interim"):
                for k, c in fof("path", clause, a).items():
                    m = fof("flat mean", clause, a).get(k)
                    if m is None:
                        continue
                    gap = (m["lifetime_cap"] - c["lifetime_cap"]) / c["aum"]
                    bound = c["perf"] * (line_of["flat mean"] - line_of["path"])
                    cap_under["checked"] += 1
                    cap_under["within_the_line"] += 0.0 <= gap <= bound + 1e-9
                    cap_under["max_gap_over_capital"] = max(cap_under["max_gap_over_capital"], gap)
                    if gap > bound + 1e-9 or gap < -1e-9:
                        cap_under["never_more"] = False
    # the years and the charges, line against line
    def against(line, other, clause, arm_filter=lambda a: True):
        d = {"cells": 0, "same_years": 0, "charges_more": 0, "charges_more_of_same_years": 0,
             "charges_same_to_the_dollar_of_same_years": 0, "adds_2016": 0, "adds_a_year": 0,
             "differ": 0, "differ_only_by_2016": 0}
        for a in arms:
            if not arm_filter(a):
                continue
            for k, c in fof(line, clause, a).items():
                o = fof(other, clause, a).get(k)
                if o is None or (c["incentive_paid"] == 0 and o["incentive_paid"] == 0):
                    continue
                d["cells"] += 1
                same = c["charged_years"] == o["charged_years"]
                d["same_years"] += same
                d["charges_more"] += c["incentive_paid"] > o["incentive_paid"] + tol(c)
                if same:
                    d["charges_more_of_same_years"] += c["incentive_paid"] > o["incentive_paid"] + tol(c)
                    d["charges_same_to_the_dollar_of_same_years"] += abs(c["incentive_paid"] - o["incentive_paid"]) < 1e-6
                else:
                    d["differ"] += 1
                    extra = sorted(set(c["charged_years"]) - set(o["charged_years"]))
                    d["adds_2016"] += "2016" in extra
                    d["adds_a_year"] += len(extra) > 0
                    d["differ_only_by_2016"] += extra == ["2016"] and set(o["charged_years"]) <= set(c["charged_years"])
        return d
    unclawed = lambda a: a.endswith("none")
    years_v = {clause: {"path_vs_2pct": against("path", "flat 2%", clause, unclawed),
                        "path_vs_mean": against("path", "flat mean", clause, unclawed)}
               for clause in f_clauses if "path" in lines and "flat 2%" in lines and "flat mean" in lines}
    # the terminal test: the path against the flat mean where both bite
    terminal = {}
    for clause in f_clauses:
        d = {"both_bite": 0, "within_1pct": 0, "mean_does_not_bite": 0, "path_keeps_more_there": 0}
        for a in ("0-and-30, terminal", "2-and-20, terminal"):
            for k, c in fof("path", clause, a).items():
                m = fof("flat mean", clause, a).get(k)
                if m is None or m["incentive_paid"] == 0:
                    continue
                if m["clawback"] > tol(m) and c["clawback"] > tol(c):
                    d["both_bite"] += 1
                    d["within_1pct"] += (abs(c["incentive"] - m["incentive"]) <= 0.01 * max(m["incentive"], 1.0))
                elif m["clawback"] <= tol(m):
                    d["mean_does_not_bite"] += 1
                    d["path_keeps_more_there"] += c["incentive"] > m["incentive"] + tol(c)
        terminal[clause] = d
    # early charges on the compounding hurdle
    early = {}
    for line in lines:
        early[line] = sum(1 for a in arms if a.endswith("none") for c in fof(line, "cumulative", a).values()
                          if any(y in ("2016", "2017") for y in c["charged_years"]))
    # the same-document scores on each line: one hurdle per line, so the
    # counts are per arm and not per grid row
    f_ties = {}
    for line in lines:
        rows = [c for c in f_matched if c["line"] == line]
        for clause in f_clauses:
            for a in two_arms:
                these = [c for c in rows if c["clause"] == clause and c["arm"] == a]
                f_ties.setdefault(line, {}).setdefault(clause, {})[a] = {
                    "net_yes": sum(c["investor_prefers_2_and_20"] for c in these),
                    "ties": sum(abs(c["investor_net_over_base"]) < 1.0 for c in these),
                    "bill_cheaper": sum(c["bill_is_cheaper"] for c in these), "of": len(these)}

    v = {"stacked_clauses": list(clauses), "catch_up_rates": {c: _variant(c)["catch"] for c in clauses},
         "section_18_reproduced": repro,
         "charged_years_against_the_full_rate": years,
         "against_plain_0_and_30": {clause: {a: score(s_plain, clause, a) for a in two_arms} for clause in clauses},
         "against_the_same_document": ties,
         "same_document_prefers_2_and_20": same_pref, "same_document_ties": same_ties,
         "same_document_of": same_of,
         "kept_bn": kept, "charged_bn": charged,
         "charged_over_the_full_rate": charged_move, "kept_over_the_full_rate": kept_move,
         "catch_up_finish": finish, "yearly_catch_up_finish": yearly_finish, "window": window,
         "floating": {"lines": lines, "decade_mean": FED_FUNDS_DECADE_MEAN, "lifetime_line": line_of,
                      "flat_2pct_reproduced": flat_repro,
                      "kept_bn": f_kept, "charged_bn": f_charged, "cap_under_the_flat_mean": cap_under,
                      "years": years_v, "terminal": terminal,
                      "cumulative_charges_2016_or_2017": early,
                      "against_the_same_document": f_ties}}
    v["predictions"] = _stacked_floating_predictions(v, hurdles)
    return v


def _stacked_floating_predictions(v: dict, hurdles) -> list[dict]:
    """Each prediction of the two docstrings against the numbers."""
    pct = lambda h: f"{h:.0%}"
    hs = sorted(hurdles)
    low, mid, top = pct(hs[0]), pct(hs[len(hs) // 2]), pct(hs[-1])
    clauses = v["stacked_clauses"]
    full, c80, c50 = clauses[0], clauses[1], clauses[2]
    out = []
    y = v["charged_years_against_the_full_rate"]
    out.append({"prediction": "the stacked clause at 80% and 50% charges the years it charges at the full rate "
                              "in all but ten of the 756 hurdled cells at each rate",
                "held": all(d["of"] - d["same_as_full_rate"] <= 10 for d in y.values()),
                "measured": ", ".join(f"{c}: {d['same_as_full_rate']} of {d['of']}" for c, d in y.items())})
    w = v["window"]
    full_w = w.get(full, {})
    out.append({"prediction": "at the full rate every window cell where the test bites on both sides is a tie to the "
                              "dollar, and there are at least two; at 80% and 50% no ties, 0-and-30 preferred in 378 "
                              "of 378 against the same document, and the gap in every window cell is (1 - c) of the slice",
                "held": (full_w.get("both_bite", 0) >= 2 and full_w.get("ties_where_both_bite") == full_w.get("both_bite")
                         and all(v["same_document_ties"][c] == 0 and v["same_document_prefers_2_and_20"][c] == 0
                                 for c in (c80, c50))
                         and all(w[c]["holds"] == w[c]["count"] for c in (c80, c50))),
                "measured": (f"{full}: {full_w.get('count')} window cells, {full_w.get('both_bite')} with both biting, "
                             f"{full_w.get('ties_where_both_bite')} ties there; " +
                             ", ".join(f"{c}: {v['same_document_ties'][c]} ties, 2-and-20 preferred in "
                                       f"{v['same_document_prefers_2_and_20'][c]} of {v['same_document_of'][c]}, "
                                       f"window {w[c]['count']} cells, identity in {w[c]['holds']}" for c in (c80, c50)))})
    cm, km = v["charged_over_the_full_rate"], v["kept_over_the_full_rate"]
    n80, n50 = cm[c80]["2-and-20, none"][mid], cm[c50]["2-and-20, none"][mid]
    t80, t50 = km[c80]["2-and-20, terminal"][mid], km[c50]["2-and-20, terminal"][mid]
    ok = (n80 is not None and n50 is not None and t80 is not None and t50 is not None
          and n80 <= -0.06 and n50 <= -0.24 and t80 <= -0.114 and t50 <= -0.391)
    out.append({"prediction": f"at {mid} the 2-and-20 arm with no clawback charges 6%+ less at 80% and 24%+ less at 50%, "
                              f"and its terminal arm keeps 11.4%+ less and 39.1%+ less, the yearly catch-up's falls",
                "held": bool(ok),
                "measured": f"no clawback charges {n80:+.1%} and {n50:+.1%}; terminal keeps {t80:+.1%} and {t50:+.1%}"
                            if None not in (n80, n50, t80, t50) else "nothing charged at the full rate"})
    f = v["catch_up_finish"]
    yf = v["yearly_catch_up_finish"]
    pairs = {full: "catch_up 100%", c80: "catch_up 80%", c50: "catch_up 50%"}
    within = all(abs(f[c]["2-and-20, terminal"][h]["over_the_finish"] - yf[pairs[c]][h]) <= 2
                 for c in clauses for h in f[c]["2-and-20, terminal"] if pairs[c] in yf and h in yf[pairs[c]])
    two_identity = all(d["returned_nothing_over_it"] == d["over_the_finish"]
                       and d["returned_something_under_it"] == d["charged"] - d["over_the_finish"]
                       for c in clauses for d in f[c]["2-and-20, terminal"].values())
    zero_fails = sum(d["under_the_cap_short_of_it"] for c in clauses for d in f[c]["0-and-30, terminal"].values())
    out.append({"prediction": "the 2-and-20 terminal cells past the finish are section 22's yearly counts within two, "
                              "the identity holds on that arm in every cell, and on the 0-and-30 terminal arm the "
                              "charges sit under the cap short of the finish in 8+ cells across the three rates",
                "held": bool(yf) and within and two_identity and zero_fails >= 8,
                "measured": (str({c: {h: (d["over_the_finish"], yf.get(pairs[c], {}).get(h)) for h, d in f[c]["2-and-20, terminal"].items()}
                                  for c in clauses}) + f" (stacked, yearly); 2-and-20 identity {'holds' if two_identity else 'fails'}; "
                             f"0-and-30 under the cap short of the finish in {zero_fails}")})
    fl = v["floating"]
    lo = fl["lifetime_line"]
    cu = fl["cap_under_the_flat_mean"]
    line_ok = (lo.get("path") is not None and lo.get("flat mean") is not None
               and 0.002 <= lo["flat mean"] - lo["path"] <= 0.003)
    out.append({"prediction": "the path's lifetime line is the flat mean's, 0.2 to 0.3 points of capital under, so every "
                              "cap on the path is under the flat mean's by at most perf of that and never over it",
                "held": bool(line_ok and cu["checked"] > 0 and cu["within_the_line"] == cu["checked"] and cu["never_more"]),
                "measured": f"lines {lo}; caps within the line in {cu['within_the_line']} of {cu['checked']}, "
                            f"largest gap {cu['max_gap_over_capital']:.4%} of capital"})
    yv = fl["years"].get("hard", {})
    t = fl["terminal"].get("hard", {})
    p2, pm = yv.get("path_vs_2pct", {}), yv.get("path_vs_mean", {})
    hard_ok = (p2 and pm and p2["charges_more_of_same_years"] == p2["same_years"] and p2["same_years"] > 0
               and pm["charges_more_of_same_years"] == pm["same_years"]
               and p2["adds_2016"] > 0 and p2["adds_2016"] == p2["differ"]
               and t["within_1pct"] == t["both_bite"] and t["both_bite"] > 0
               and t["path_keeps_more_there"] == t["mean_does_not_bite"])
    out.append({"prediction": "hard hurdle: the path charges more along the way than the flat 2% and the flat mean in every "
                              "cell with the same years, adds 2016 where they differ, keeps within 1% of the flat mean "
                              "where both terminal tests bite and more where the mean's does not",
                "held": bool(hard_ok),
                "measured": f"vs 2%: more in {p2.get('charges_more_of_same_years')} of {p2.get('same_years')} same-year cells, "
                            f"{p2.get('differ')} differ of which {p2.get('adds_2016')} add 2016; vs mean: more in "
                            f"{pm.get('charges_more_of_same_years')} of {pm.get('same_years')}; terminal within 1% in "
                            f"{t.get('within_1pct')} of {t.get('both_bite')}, keeps more in {t.get('path_keeps_more_there')} "
                            f"of {t.get('mean_does_not_bite')} where the mean's test does not bite"})
    cv = fl["years"].get("catch_up 100%", {}).get("path_vs_2pct", {})
    early = fl["cumulative_charges_2016_or_2017"]
    cum = fl["charged_bn"].get("path", {}).get("cumulative", {}).get("0-and-30, none")
    catch_ok = (cv and cv["charges_same_to_the_dollar_of_same_years"] == cv["same_years"] and cv["same_years"] > 0
                and cv["differ_only_by_2016"] == cv["differ"])
    cum_ok = (early.get("path", 0) > early.get("flat 2%", 0) and cum is not None
              and 10.6 < cum < 30.9 and abs(cum - 30.9) < abs(cum - 10.6))
    out.append({"prediction": "catch-up: the path's charges are the flat 2%'s to the dollar in every cell with the same "
                              "years and the rest differ by 2016 only; compounding hurdle: the path charges 2016 or 2017 "
                              "in more cells than the 2% line and its 0-and-30 charges sit between $30.9bn and $10.6bn, nearer the 2%",
                "held": bool(catch_ok and cum_ok),
                "measured": f"catch-up same to the dollar in {cv.get('charges_same_to_the_dollar_of_same_years')} of "
                            f"{cv.get('same_years')}, {cv.get('differ')} differ of which {cv.get('differ_only_by_2016')} by 2016 "
                            f"only; compounding charges 2016/2017 in {early} cells; path 0-and-30 charges "
                            f"${cum if cum is None else round(cum, 2)}bn"})
    return out


def print_stacked_floating(stacked: list[dict], floating: list[dict], verdicts: dict) -> None:
    v = verdicts
    aums = sorted({c["aum"] for c in stacked})
    rates = sorted({c["participation"] for c in stacked})
    hurdles = sorted({c["hurdle"] for c in stacked})
    mid, h_mid = rates[len(rates) // 2], hurdles[len(hurdles) // 2]
    cell = {(c["clause"], c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in stacked}
    print(f"\n23. THE STACKED CLAUSE AT 80% AND 50% UNDER THE SIGNING ARMS, AND A HURDLE THAT FLOATS TO THE "
          f"TREASURY RATE   at {mid:.0%} participation")
    r, f2 = v["section_18_reproduced"], v["floating"]["flat_2pct_reproduced"]
    print(f"\n   section 18's zero-and-thirty rows reproduced to the dollar: {r['same_to_the_dollar']} of {r['checked']}; "
          f"sections 20's and 21's 2% rows: {f2['same_to_the_dollar']} of {f2['checked']}")
    for clause in v["stacked_clauses"]:
        print(f"\n   {clause}, {h_mid:.0%} hurdle - the investor's decade net of fees, $m, and the manager's take, under each arm:")
        print(f"\n{'AUM':>9} " + " ".join(f"{a:>20}" for a in SIGNING_ARMS))
        for aum in aums:
            row = []
            for a in SIGNING_ARMS:
                c = cell.get((clause, a, h_mid, aum, mid))
                row.append(f"{'-':>20}" if c is None else
                           f"{c['investor_net'] / 1e6:>10,.0f} {c['manager_take'] / 1e6:>8,.0f}")
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row))
    print("\n   Years charged against the full rate: " + ", ".join(
        f"{c}: {d['same_as_full_rate']} of {d['of']}" for c, d in v["charged_years_against_the_full_rate"].items()))
    print("\n   The lifetime finish, as a share of the capital, and the charged cells past it on the terminal arms "
          "(returned nothing past it / returned something short of it / under the cap short of it):")
    first = next(iter(v["catch_up_finish"].values()))["2-and-20, terminal"]
    print(f"\n{'clause':>26} {'arm':>20} " + " ".join(f"{h:>30}" for h in first))
    for clause, arms in v["catch_up_finish"].items():
        for a, d in arms.items():
            print(f"{clause:>26} {a:>20} " + " ".join(
                f"{s['finish_over_capital'] or 0.0:>6.1%} {s['over_the_finish']:>3}/{s['charged']:<3} "
                f"{s['returned_nothing_over_it']:>3}/{s['returned_something_under_it']:<3}/{s['under_the_cap_short_of_it']:<3}"
                for s in d.values()))
    print("\n   Two-and-twenty against plain zero-and-thirty and against the same document:")
    print(f"\n{'clause':>26} {'arm':>20} {'against':>8} {'hurdle':>7} {'g*':>6} {'algebra':>8} {'net':>5} {'ties':>5} {'bill':>5} {'of':>3}")
    for clause in v["against_the_same_document"]:
        for label, table in (("plain", v["against_plain_0_and_30"].get(clause, {})),
                             ("same", v["against_the_same_document"][clause])):
            for a, rows in table.items():
                for hh, s in rows.items():
                    g = s["g_star"]
                    g_text = "never" if g is None else ("any" if g <= 0 else f"{g:.1%}")
                    print(f"{clause:>26} {a:>20} {label:>8} {hh:>7} {g_text:>6} {s['algebra_yes']:>8} "
                          f"{s['net_yes']:>5} {s['ties']:>5} {s['bill_cheaper']:>5} {s['of']:>3}")
    print("\n   Carry charged and kept across the surface, $bn, per rate:")
    first = next(iter(v["kept_bn"].values()))
    print(f"\n{'clause':>26} {'arm':>20} " + " ".join(f"{h:>15}" for h in first["0-and-30, none"]))
    for clause, arms in v["kept_bn"].items():
        for a, d in arms.items():
            print(f"{clause:>26} {a:>20} " + " ".join(f"{v['charged_bn'][clause][a][h]:>7.2f} {k:>7.2f}" for h, k in d.items()))
    print("\n   The window - both schedules over the line and short of the finish under the terminal test - the "
          "net gap against (1 - c) of the slice, $m, and the ties:")
    for clause, w in v["window"].items():
        print(f"\n   {clause}: {w['count']} cells, the identity holds in {w['holds']}; the test bit on both sides in "
              f"{w['both_bite']}, ties there {w['ties_where_both_bite']}")
        for x in w["cells"]:
            print(f"   {x['hurdle']:>4.0%} {x['aum'] / 1e9:>6.1f}bn {x['participation']:>4.0%}  over 0-30 "
                  f"{x['over_the_line_0_and_30'] / 1e6:>9,.1f}  over 2-20 {x['over_the_line_2_and_20'] / 1e6:>9,.1f}  "
                  f"gap {x['investor_net_over_base'] / 1e6:>9,.1f}  (1-c) x slice {x['one_minus_catch_of_the_slice'] / 1e6:>9,.1f}"
                  f"{'  both bite' if x['both_bite'] else ''}")
    fl = v["floating"]
    print(f"\n   A hurdle that floats: the line at the decade's fed funds by year (mean {fl['decade_mean']:.2%}), "
          f"the same spread flat, and the flat 2%. Lifetime line over the capital: "
          + ", ".join(f"{l} {x:.2%}" for l, x in fl["lifetime_line"].items() if x is not None))
    fcell = {(c["line"], c["clause"], c["arm"], c["aum"], c["participation"]): c for c in floating}
    for clause in fl["kept_bn"].get("path", {}):
        print(f"\n   {clause} - the manager's carry charged along the way and kept, $m, per line, at {mid:.0%}; "
              f"0-and-30 terminal and 2-and-20 terminal, with the years charged on the path:")
        print(f"{'AUM':>9} " + " ".join(f"{l:>26}" for l in fl["lines"]) + "   charged in")
        for aum in aums:
            row = []
            for line in fl["lines"]:
                a0 = fcell.get((line, clause, "0-and-30, terminal", aum, mid))
                a2 = fcell.get((line, clause, "2-and-20, terminal", aum, mid))
                row.append(f"{'-':>26}" if a0 is None else
                           f"{a0['incentive_paid'] / 1e6:>6,.0f}/{a0['incentive'] / 1e6:<6,.0f}{a2['incentive_paid'] / 1e6:>6,.0f}/{a2['incentive'] / 1e6:<6,.0f}")
            p = fcell.get(("path", clause, "0-and-30, terminal", aum, mid))
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row) + "   " + (" ".join(p["charged_years"]) if p else ""))
        print(f"   across the surface, charged / kept $bn: " + "; ".join(
            f"{line} " + ", ".join(f"{a} {fl['charged_bn'][line][clause][a]:.2f}/{fl['kept_bn'][line][clause][a]:.2f}"
                                   for a in ("0-and-30, none", "0-and-30, terminal", "2-and-20, none", "2-and-20, terminal"))
            for line in fl["lines"]))
    print(f"\n   caps on the path against the flat mean: {fl['cap_under_the_flat_mean']}")
    for clause, d in fl["years"].items():
        print(f"   {clause} years and charges, path against 2%: {d['path_vs_2pct']}")
        print(f"   {clause} years and charges, path against the mean: {d['path_vs_mean']}")
    print(f"   terminal test, path against the flat mean: {fl['terminal']}")
    print(f"   compounding hurdle charges 2016 or 2017 (0-and-30 and 2-and-20, no clawback): {fl['cumulative_charges_2016_or_2017']}")
    print("\n   Predictions:")
    for p in v["predictions"]:
        print(f"   {'held' if p['held'] else 'FAILED':>6}  {p['prediction']}: {p['measured']}")


FLOATING_DOCUMENTS = {
    # name: (hurdle, escrow, escrow rate). The first is sections 20's and
    # 21's document, the second section 22's escrow path on their line, the
    # third section 23's line with the escrow in cash; all three are in the
    # file and are rerun here so the harness is checked against them before
    # the fourth, which floats both, is read
    "flat 2%, cash": (0.02, "cash", 0.0),
    "flat 2%, escrow path": (0.02, "treasury", FED_FUNDS_BY_YEAR),
    "path, cash": (FED_FUNDS_BY_YEAR, "cash", 0.0),
    "path, escrow path": (FED_FUNDS_BY_YEAR, "treasury", FED_FUNDS_BY_YEAR),
}
DOCUMENT_KEYS = CELL_KEYS + ("document",)
# the years section 23 found the clauses charge on this tape, in the order
# of the mark they were read on, biggest first: 2024 is read on the 2021
# mark and stands over it, 2021 is the decade's biggest charged year
CHARGED_YEARS_BY_MARK = ("2024", "2021", "2020", "2019", "2017", "2016")
PERMUTATION_SEEDS = (1, 2, 3)
PERMUTATION_ARMS = ("0-and-30, none", "0-and-30, terminal", "2-and-20, none", "2-and-20, terminal")
PERMUTATION_KEYS = ("line", "escrow", "clause", "arm", "aum", "participation", "incentive",
                    "incentive_paid", "clawback", "escrow_value", "over_the_line", "charged_in")


def permuted_paths(path: dict = FED_FUNDS_BY_YEAR, seeds=PERMUTATION_SEEDS,
                   by_mark=CHARGED_YEARS_BY_MARK) -> dict:
    """The decade's rates handed to other years: the same ten numbers, so
    every line compounds to the same lifetime line to within the bars a
    year has, and a different number in each year.

    reversed      2024's rate in 2015, 2015's in 2024
    ascending     lowest first, so the decade ends at 5%
    descending    highest first
    earned high   the six charged years get the six highest rates, the
                  biggest mark the highest: section 23's "a decade whose
                  rates were high in the years the fund earned"
    earned low    the mirror: the charged years get the six lowest, the
                  biggest mark the lowest, which is nearly the real path
                  but for 2024
    seed N        numpy's permutation at that seed
    """
    years = sorted(path)
    rates = [path[y] for y in years]
    out = {"reversed": dict(zip(years, rates[::-1])),
           "ascending": dict(zip(years, sorted(rates))),
           "descending": dict(zip(years, sorted(rates, reverse=True)))}
    rest = [y for y in years if y not in by_mark]
    high, low = sorted(rates, reverse=True), sorted(rates)
    out["earned high"] = {**dict(zip(by_mark, high[:len(by_mark)])), **dict(zip(rest, high[len(by_mark):]))}
    out["earned low"] = {**dict(zip(by_mark, low[:len(by_mark)])), **dict(zip(rest, low[len(by_mark):]))}
    for seed in seeds:
        perm = np.random.default_rng(seed).permutation(len(rates))
        out[f"seed {seed}"] = dict(zip(years, [rates[i] for i in perm]))
    return {k: {y: v[y] for y in years} for k, v in out.items()}


def floating_escrow_sweep(rows: list[dict], knees: list[dict], clauses=FLOATING_CLAUSES,
                          arms=SIGNING_ARMS, documents=FLOATING_DOCUMENTS) -> list[dict]:
    """The path on the line and the path on the escrow together: section
    21's seven arms under the yearly hard hurdle, the compounding hurdle
    and the catch-up, with the hurdle at the decade's fed funds by calendar
    year AND the paid carry earning the same rates while it waits for the
    test - which is what a document that floats the hurdle to the treasury
    rate does with the escrow - against the three documents the file has:
    the flat 2% line with the escrow in cash (sections 20 and 21), the flat
    2% line with the escrow on the path (sections 21 and 22, at
    zero-and-thirty under the terminal test; the other arms are new), and
    the path on the line with the escrow in cash (section 23).

    Section 22 ran the escrow path on the clauses at a flat 2% line and
    section 23 ran the floating line with the escrow in cash, and section
    23 closed saying the two had not been run together. The three
    documents in the file are rerun and checked to the dollar before the
    fourth is read.

    Predictions, written first.

    THE ESCROW GROWS MORE UNDER THE PATH LINE, AND THE MANAGER KEEPS 30%
    OF IT. The escrow's growth is each charge times the rates of the years
    after it, and section 23 found the path line charges 2016 in 12 cells
    the 2% line did not and drops 2024, which waits for nothing, in 5. So
    on the hard hurdle at zero-and-thirty under the terminal test the
    escrow's growth over the charges is a median between 9% and 13% of
    them, above the 9.0% section 21 found under the 2% line; and since the
    cash test bites in 42 of 42 there and 37 of 37 at two-and-twenty, the
    manager keeps 30% of the growth more than in cash, to the dollar, in
    42 of 42 and 37 of 37.

    THE ESCROW TURNS THE PATH'S COMPOUNDING CLAWBACK ON. Section 23 found
    the path line's compounding charges stand over their cap in 14 cells of
    40 at zero-and-thirty and 11 of 34 at two-and-twenty; section 22 found
    the escrow path turned the 2% line's test on in 35 of 35 at a 2%
    hurdle, because the room under the cap is a few percent of the charges
    and 70% of a 9% growth is more. So with both floating the terminal test
    bites in at least 35 of 40 at zero-and-thirty and 28 of 34 at
    two-and-twenty, the manager keeps more than in cash in every charged
    cell on both schedules, and across the surface at zero-and-thirty he
    keeps between $31.5bn and $34bn against the $30.6bn of section 23.

    THE TWO PATHS TOGETHER KEEP THE MOST, AND THE ESCROW'S PATH IS WORTH
    MORE THAN THE LINE'S ON THE CATCH-UP. At zero-and-thirty under the
    terminal test the kept carry across the surface orders both > line
    alone > escrow alone > flat 2% on the hard hurdle and on the
    compounding hurdle, and both > escrow alone > line alone > flat on the
    catch-up, where section 23 found the line alone added $1.4bn and
    section 22 found the escrow alone added $2.5bn; at two-and-twenty both
    keeps more than flat on all three clauses. On the hard hurdle the two
    moves add: (both - flat) is within 20% of (line alone - flat) +
    (escrow alone - flat) at both schedules.

    THE INTERIM TEST WITH THE ESCROW EARNING. Section 22 said the interim
    arm with an earning escrow was in no table. Every December's test is on
    the escrow's value and the cap rises 30% of it on the hard hurdle and
    all of it under an unfinished catch-up, so the manager keeps more than
    in cash in every charged cell of the interim arms on all three clauses
    at both schedules, and the interim arm still keeps less than the
    terminal arm on every clause at both schedules.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for document, (h, escrow, er) in documents.items():
            label = FED_FUNDS_DECADE_MEAN if isinstance(h, dict) else h
            for clause in clauses:
                for arm, (mgmt, perf, claw, hurdled) in arms.items():
                    for r in col:
                        form = clause if hurdled else "hard"
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h if hurdled else 0.0,
                                      clawback=claw, escrow=escrow, escrow_rate=er, **_variant(form))
                        c = _signing_row(w, r, knee, rate, h if hurdled else 0.0, arm, mgmt, perf,
                                         claw, escrow, "path" if isinstance(er, dict) else er, label, form)
                        life = w["schedule"][-1]["lifetime_line"] / r["aum"]
                        kw = _variant(form)
                        if isinstance(c["hurdle_run"], dict):
                            c["hurdle_run"] = c["effective_hurdle"]
                        c.update({
                            "clause": clause, "document": document,
                            "end_under_the_compounding_line": end_under_the_compounding_line(w)
                            if kw.get("cumulative") and claw == "terminal" else None,
                            "over_the_line": w["final_nav"] + w["incentive"] - r["aum"] * life,
                            "lifetime_catch_up_finish": lifetime_catch_up_finish(
                                r["aum"], life, perf, kw.get("catch", 1.0)) if kw["form"] == "catch_up" else None,
                        })
                        out.append(c)
    return out


def permuted_line_sweep(rows: list[dict], knees: list[dict], paths: dict | None = None,
                        clauses=FLOATING_CLAUSES, arms=PERMUTATION_ARMS,
                        escrows=("cash", "path")) -> list[dict]:
    """Section 23's floating line with the decade's rates handed to other
    years: each permutation in `paths` (permuted_paths() by default) on the
    three clauses, at zero-and-thirty and two-and-twenty with no clawback
    and with the terminal one, the escrow in cash as section 23 had it and
    - on the terminal arms - on the same permuted path, as the document
    that floats both would.

    Section 23 closed saying every sentence it wrote about the floating
    line was about one path, lowest in the years this fund earned, and a
    decade whose rates were high in those years would turn every sentence
    round. This asks which of them.

    Predictions, written first.

    THE HARD HURDLE'S EXEMPTION IS THE RATE TIMES THE MARK, AND THE MARKS
    RISE. A yearly hard hurdle exempts perf x h x mark in each charged
    year, and the marks rise through the decade, so the permutations with
    the high rates early exempt least: the reversed and descending paths
    charge more than the real path's $51.5bn at zero-and-thirty with no
    clawback, and the earned-high path, with 5.1% and 5.0% on 2024 and
    2021, charges at least 10% less than the flat mean's $46.9bn. The
    clauses keep their order under every permutation: catch-up over hard
    over compounding in the charges across the surface at zero-and-thirty
    with no clawback, 8 of 8, because the catch-up's charge is never under
    the hard hurdle's in any year and the compounding line is never under
    the yearly one.

    THE COMPOUNDING HURDLE IS THE CLAUSE THE ORDER MOVES. On the hard
    hurdle and the catch-up every year is its own test and the exemption
    is a rate on a mark, so the charges across the nine lines (the real
    path and eight permutations) span under 30% from the lowest to the
    highest; on the compounding hurdle the line compounds through every
    missed year and whether 2024 is charged at all depends on which three
    rates land on 2022-2024, so the span is over 50%.

    THE LIFETIME LINE IS THE SAME AND THE KEPT CARRY ON THE HARD HURDLE
    NEARLY SO. Every permutation compounds to within 0.1 points of capital
    of the real path's 119.05%, the hard hurdle's terminal test bites in 42
    of 42 under every one of them, and what it leaves is the cap read on a
    fund the charges changed, which section 23 found moves by up to 1.3% of
    capital under the knee: the kept carry across the surface on the hard
    hurdle at zero-and-thirty is within 5% of the real path's $32.0bn
    under 8 of 8 permutations, and on the compounding hurdle it spans more
    than 20% from the lowest to the highest.

    THE ESCROW'S PATH IS WORTH MOST WHEN THE HIGH RATES COME LAST. The
    charges wait through the years after them, which is mostly 2022-2024,
    so under the ascending path the escrow's growth on the hard hurdle at
    zero-and-thirty is a median over 10% of the charges and under the
    descending path under 3%, with the real path's between; and under
    every permutation the manager keeps 30% of the growth more than in
    cash in every hard-hurdle cell under the terminal test, to the dollar.
    """
    if paths is None:
        paths = permuted_paths()
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for line, path in paths.items():
            label = float(np.mean(list(path.values())))
            for escrow in escrows:
                for clause in clauses:
                    for arm in arms:
                        mgmt, perf, claw, hurdled = SIGNING_ARMS[arm]
                        if escrow == "path" and not claw:
                            continue    # the escrow is nothing to an arm with no test
                        kind, er = ("treasury", path) if escrow == "path" else ("cash", 0.0)
                        for r in col:
                            w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=path, clawback=claw,
                                          escrow=kind, escrow_rate=er, **_variant(clause))
                            c = _signing_row(w, r, knee, rate, path, arm, mgmt, perf, claw, kind,
                                             escrow, label, clause)
                            life = w["schedule"][-1]["lifetime_line"] / r["aum"]
                            c["hurdle_run"] = c["effective_hurdle"]
                            c.update({"clause": clause, "line": line, "escrow": escrow,
                                      "end_under_the_compounding_line": end_under_the_compounding_line(w)
                                      if _variant(clause).get("cumulative") and claw == "terminal" else None,
                                      "over_the_line": w["final_nav"] + w["incentive"] - r["aum"] * life})
                            out.append(c)
    return out


def interim_window(cells: list[dict], clause: str, test: str = "interim") -> dict:
    """Section 22's window - both schedules over the lifetime line and short
    of the catch-up's finish - read on the interim arms instead of the
    terminal ones, from a sweep's saved rows. The gap is scored against
    (1 - c) of the slice as before; under the interim test the refunds went
    into the fund along the way, so the identity is not expected to hold.
    `test="terminal"` reads the terminal arms instead, which is section 23's
    window on any sweep that files the arms.

    Prediction, written first. THE INTERIM WINDOW IS THE TERMINAL'S WITHIN
    THREE CELLS, AND NOTHING IN IT TIES OR HOLDS. With the escrow in cash
    the NAV with the escrow put back is the same under either test except
    where a refund resized a book under its knee, so each clause's window
    under the interim test has the terminal's count within three at every
    rate (section 22's 2, 4, 15 on the yearly clause, section 23's 7, 7, 19
    on the stacked one); the identity holds in under half of the cells on
    every clause and rate, and there are no ties to the dollar, because the
    refunds compound in two books of different size.
    """
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    catch = _variant(clause)["catch"] if "catch_up" in clause else 1.0
    lo = {(c["hurdle"], c["aum"], c["participation"]): c for c in cells
          if c.get("clause", "hard") == clause and c["arm"] == f"0-and-30, {test}"}
    hi = {(c["hurdle"], c["aum"], c["participation"]): c for c in cells
          if c.get("clause", "hard") == clause and c["arm"] == f"2-and-20, {test}"}
    rows = []
    for k, c in hi.items():
        r = lo.get(k)
        if r is None or c["lifetime_catch_up_finish"] is None:
            continue
        if (0.0 < c["over_the_line"] <= c["lifetime_catch_up_finish"]
                and 0.0 < r["over_the_line"] <= r["lifetime_catch_up_finish"]):
            gap = c["investor_net"] - r["investor_net"]
            slice_gap = (1.0 - catch) * (c["over_the_line"] - r["over_the_line"])
            rows.append({"hurdle": k[0], "aum": k[1], "participation": k[2],
                         "over_the_line_0_and_30": r["over_the_line"], "over_the_line_2_and_20": c["over_the_line"],
                         "investor_net_over_base": gap, "one_minus_catch_of_the_slice": slice_gap,
                         "holds": abs(gap - slice_gap) < 1e-6 * max(abs(slice_gap), 1.0) + 1e-3,
                         "both_bite": c["clawback"] > tol(c) and r["clawback"] > tol(r),
                         "tie": abs(gap) < 1.0})
    return {"cells": sorted(rows, key=lambda x: (x["hurdle"], x["aum"], x["participation"])),
            "count": len(rows), "holds": sum(x["holds"] for x in rows),
            "both_bite": sum(x["both_bite"] for x in rows), "ties": sum(x["tie"] for x in rows)}


def end_under_the_compounding_line(w: dict) -> float:
    """How far the fund ended under its own compounding hurdle line, before
    the terminal test: zero in a year that was charged, since the line
    resets to the NAV the charge left, and the line compounded from the
    last charged NAV less the final NAV otherwise. Read off the walk's
    schedule for a terminal arm, where nothing but the test moved the NAV
    after the last year."""
    last = w["schedule"][-1]
    if last["incentive"] > 0.0 or len(w["schedule"]) < 2:
        return 0.0
    line = w["schedule"][-2]["high_water_mark"] * (1.0 + last["hurdle_rate_charged"])
    return max(line - (w["final_nav"] - w["clawback"]), 0.0)


def floating_escrow_verdicts(documents: list[dict], permuted: list[dict],
                             section_23: list[dict] | None = None,
                             escrow_path_rows: list[dict] | None = None,
                             flat_rows: list[dict] | None = None,
                             interim: dict | None = None,
                             terminal_windows: dict | None = None) -> dict:
    """The predictions in floating_escrow_sweep's, permuted_line_sweep's and
    interim_window's docstrings, scored. `section_23` is its floating sweep
    (the path line in cash), `escrow_path_rows` sections 21's and 22's
    escrow path at the 2% line, `flat_rows` sections 20's and 21's cells,
    for the reproduction checks; `interim` the interim windows by clause
    and `terminal_windows` the terminal ones sections 22 and 23 filed."""
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    arms = [a for a in SIGNING_ARMS if a != "0-and-30, plain"]
    dby = {}
    for c in documents:
        dby.setdefault((c["document"], c["clause"], c["arm"]), {})[(c["aum"], c["participation"])] = c
    dof = lambda doc, clause, a: dby.get((doc, clause, a), {})
    docs = [d for d in FLOATING_DOCUMENTS if any(x["document"] == d for x in documents)]
    clauses = [c for c in FLOATING_CLAUSES if any(x["clause"] == c for x in documents)]
    both, line_only, escrow_only, flat = "path, escrow path", "path, cash", "flat 2%, escrow path", "flat 2%, cash"

    # ---- reproductions ----
    same = lambda a, b, keys: all(abs(a[k] - b[k]) < 1e-6 for k in keys)
    repro = {"section_23_path_line": {"checked": 0, "same_to_the_dollar": 0},
             "sections_21_22_escrow_path": {"checked": 0, "same_to_the_dollar": 0},
             "sections_20_21_flat": {"checked": 0, "same_to_the_dollar": 0}}
    if section_23:
        theirs = {(c["clause"], c["arm"], c["aum"], c["participation"]): c for c in section_23 if c["line"] == "path"}
        for clause in clauses:
            for a in arms:
                for k, c in dof(line_only, clause, a).items():
                    t = theirs.get((clause, a, *k))
                    if t is not None:
                        repro["section_23_path_line"]["checked"] += 1
                        repro["section_23_path_line"]["same_to_the_dollar"] += same(
                            t, c, ("incentive", "incentive_paid", "clawback", "investor_net"))
    if escrow_path_rows:
        theirs = {(c.get("clause", "hard"), c["aum"], c["participation"]): c
                  for c in escrow_path_rows if c["hurdle"] == 0.02 and c["arm"] == "treasury path"}
        for clause in clauses:
            for k, c in dof(escrow_only, clause, "0-and-30, terminal").items():
                t = theirs.get((clause, *k))
                if t is not None:
                    repro["sections_21_22_escrow_path"]["checked"] += 1
                    repro["sections_21_22_escrow_path"]["same_to_the_dollar"] += same(
                        t, c, ("incentive", "incentive_paid", "clawback", "escrow_value"))
    if flat_rows:
        theirs = {(c.get("clause", "hard"), c["arm"], c["aum"], c["participation"]): c
                  for c in flat_rows if c["hurdle"] == 0.02}
        for clause in clauses:
            for a in SIGNING_ARMS:
                for k, c in dof(flat, clause, a).items():
                    t = theirs.get((clause, a, *k))
                    if t is not None:
                        repro["sections_20_21_flat"]["checked"] += 1
                        repro["sections_20_21_flat"]["same_to_the_dollar"] += same(
                            t, c, ("incentive", "investor_net"))
    # the arms with no test do not see the escrow: a check, not a prediction
    no_test = {"checked": 0, "same": 0}
    for clause in clauses:
        for a in ("0-and-30, none", "2-and-20, none"):
            for k, c in dof(both, clause, a).items():
                t = dof(line_only, clause, a).get(k)
                if t is not None:
                    no_test["checked"] += 1
                    no_test["same"] += same(t, c, ("incentive", "investor_net"))

    # ---- the four documents ----
    kept = {doc: {clause: {a: sum(c["incentive"] for c in dof(doc, clause, a).values()) / 1e9 for a in arms}
                  for clause in clauses} for doc in docs}
    charged = {doc: {clause: {a: sum(c["incentive_paid"] for c in dof(doc, clause, a).values()) / 1e9 for a in arms}
                     for clause in clauses} for doc in docs}
    returned = {doc: {clause: {a: sum(c["clawback"] for c in dof(doc, clause, a).values()) / 1e9 for a in arms}
                      for clause in clauses} for doc in docs}
    bites = {doc: {clause: {a: [sum(1 for c in dof(doc, clause, a).values() if c["clawback"] > tol(c)),
                                sum(1 for c in dof(doc, clause, a).values() if c["incentive_paid"] > 0)]
                            for a in arms if "none" not in a} for clause in clauses} for doc in docs}
    # growth and the 30% identity, document against its cash twin
    growth = {}
    for clause in clauses:
        for doc, twin in ((both, line_only), (escrow_only, flat)):
            for a in ("0-and-30, terminal", "2-and-20, terminal", "0-and-30, interim", "2-and-20, interim"):
                mine, cash = dof(doc, clause, a), dof(twin, clause, a)
                g = sorted(c["escrow_value"] / c["incentive_paid"] - 1.0 for c in mine.values() if c["incentive_paid"] > 0)
                d = {"charged": len(g), "growth_median": float(np.median(g)) if g else None,
                     "growth_range": [g[0], g[-1]] if g else None,
                     "keeps_perf_of_growth_where_both_bite": 0, "both_bite": 0,
                     "keeps_perf_of_growth_where_both_keep": 0, "both_keep": 0,
                     "keeps_all_the_growth_short_of_the_finish": 0, "short_of_the_finish": 0,
                     "keeps_all_the_growth": 0,
                     "keeps_more_than_cash": 0, "cash_keeps": 0, "returned_more_than_cash": 0,
                     "returned_same_as_cash": 0, "newly_bites": 0, "lifted_over_the_line": 0}
                for k, c in mine.items():
                    t = cash.get(k)
                    if t is None or c["incentive_paid"] <= 0:
                        continue
                    gr = c["escrow_value"] - c["incentive_paid"]
                    extra = c["incentive"] - t["incentive"]
                    bit_c, bit_t = c["clawback"] > tol(c), t["clawback"] > tol(t)
                    d["keeps_more_than_cash"] += extra > tol(c)
                    d["cash_keeps"] += t["incentive"] > 0
                    d["keeps_all_the_growth"] += abs(extra - gr) < tol(c) and gr > 0
                    d["returned_more_than_cash"] += c["clawback"] > t["clawback"] + tol(c)
                    d["returned_same_as_cash"] += abs(c["clawback"] - t["clawback"]) < tol(c)
                    d["newly_bites"] += bit_c and not bit_t
                    d["lifted_over_the_line"] += t["returned_everything"] and not c["returned_everything"]
                    if bit_c and bit_t:
                        d["both_bite"] += 1
                        d["keeps_perf_of_growth_where_both_bite"] += abs(extra - c["perf"] * gr) < tol(c)
                        if c["incentive"] > 0 and t["incentive"] > 0:
                            d["both_keep"] += 1
                            d["keeps_perf_of_growth_where_both_keep"] += abs(extra - c["perf"] * gr) < tol(c)
                    if clause.startswith("catch_up"):
                        short = lambda x: 0.0 < x["over_the_line"] <= x["lifetime_catch_up_finish"]
                        if short(c) and short(t) and bit_c and bit_t:
                            d["short_of_the_finish"] += 1
                            d["keeps_all_the_growth_short_of_the_finish"] += abs(extra - gr) < tol(c)
                growth.setdefault(doc, {}).setdefault(clause, {})[a] = d
    # the ordering of the four and the additivity, terminal arms
    order = {}
    for clause in clauses:
        for a in ("0-and-30, terminal", "2-and-20, terminal"):
            k = {doc: kept[doc][clause][a] for doc in docs}
            ranked = sorted(k, key=lambda d: -k[d])
            add = (k[line_only] - k[flat]) + (k[escrow_only] - k[flat]) if all(d in k for d in (line_only, escrow_only, flat)) else None
            order.setdefault(clause, {})[a] = {
                "kept_bn": k, "ranked": ranked,
                "both_over_flat": k[both] - k[flat] if both in k and flat in k else None,
                "sum_of_each_alone_over_flat": add,
                "within_20pct": (add is not None and add != 0.0 and abs((k[both] - k[flat]) / add - 1.0) <= 0.2)}
    interim_v = {}
    for clause in clauses:
        for s in ("0-and-30", "2-and-20"):
            interim_v.setdefault(clause, {})[s] = {
                "interim_kept_bn": kept[both][clause][f"{s}, interim"],
                "terminal_kept_bn": kept[both][clause][f"{s}, terminal"],
                "interim_under_terminal": kept[both][clause][f"{s}, interim"] < kept[both][clause][f"{s}, terminal"],
                "keeps_more_than_cash": [growth[both][clause][f"{s}, interim"]["keeps_more_than_cash"],
                                         growth[both][clause][f"{s}, interim"]["charged"]]}

    # ---- the permutations ----
    pby = {}
    for c in permuted:
        pby.setdefault((c["line"], c["escrow"], c["clause"], c["arm"]), {})[(c["aum"], c["participation"])] = c
    pof = lambda line, escrow, clause, a: pby.get((line, escrow, clause, a), {})
    lines = []
    for c in permuted:
        if c["line"] not in lines:
            lines.append(c["line"])
    p_arms = [a for a in PERMUTATION_ARMS if any(x["arm"] == a for x in permuted)]
    # the real path's column is the document sweep's "path, cash" rows
    for clause in clauses:
        for a in p_arms:
            pby[("path", "cash", clause, a)] = dof(line_only, clause, a)
        for a in ("0-and-30, terminal", "2-and-20, terminal"):
            pby[("path", "path", clause, a)] = dof(both, clause, a)
    all_lines = ["path"] + lines
    p_charged = {line: {clause: {a: sum(c["incentive_paid"] for c in pof(line, "cash", clause, a).values()) / 1e9
                                 for a in p_arms} for clause in clauses} for line in all_lines}
    p_kept = {line: {clause: {a: sum(c["incentive"] for c in pof(line, "cash", clause, a).values()) / 1e9
                              for a in p_arms} for clause in clauses} for line in all_lines}
    p_kept_escrow = {line: {clause: {a: sum(c["incentive"] for c in pof(line, "path", clause, a).values()) / 1e9
                                     for a in ("0-and-30, terminal", "2-and-20, terminal")}
                            for clause in clauses} for line in all_lines}
    p_bites = {line: {clause: {a: [sum(1 for c in pof(line, "cash", clause, a).values() if c["clawback"] > tol(c)),
                                   sum(1 for c in pof(line, "cash", clause, a).values() if c["incentive_paid"] > 0)]
                               for a in ("0-and-30, terminal", "2-and-20, terminal")}
                      for clause in clauses} for line in all_lines}
    p_line = {}
    for line in all_lines:
        c = next(iter(pof(line, "cash", "hard", "0-and-30, terminal").values()), None)
        p_line[line] = c["lifetime_line"] / c["aum"] if c else None
    p_years = {line: {clause: sorted({y for c in pof(line, "cash", clause, "0-and-30, none").values()
                                      for y in c["charged_years"]}) for clause in clauses} for line in all_lines}
    charges_2024 = {line: {clause: sum(1 for c in pof(line, "cash", clause, "0-and-30, none").values()
                                       if "2024" in c["charged_years"]) for clause in clauses} for line in all_lines}
    a0 = "0-and-30, none"
    span = {clause: {"low": min(p_charged[l][clause][a0] for l in all_lines),
                     "high": max(p_charged[l][clause][a0] for l in all_lines),
                     "lowest": min(all_lines, key=lambda l: p_charged[l][clause][a0]),
                     "highest": max(all_lines, key=lambda l: p_charged[l][clause][a0])} for clause in clauses}
    for clause, d in span.items():
        d["span"] = d["high"] / d["low"] - 1.0 if d["low"] else None
    clause_order = {line: (p_charged[line].get("catch_up 100%", {}).get(a0, 0) >= p_charged[line].get("hard", {}).get(a0, 0)
                           >= p_charged[line].get("cumulative", {}).get(a0, 0)) for line in all_lines}
    kept_span = {clause: {a: {"low": min(p_kept[l][clause][a] for l in all_lines),
                              "high": max(p_kept[l][clause][a] for l in all_lines)}
                          for a in ("0-and-30, terminal", "2-and-20, terminal")} for clause in clauses}
    within_5 = {line: abs(p_kept[line]["hard"]["0-and-30, terminal"] / p_kept["path"]["hard"]["0-and-30, terminal"] - 1.0) <= 0.05
                for line in lines} if "hard" in clauses and p_kept["path"]["hard"]["0-and-30, terminal"] else {}
    # the escrow on the permuted path, terminal arms: growth and the identity
    p_growth = {}
    for line in all_lines:
        for clause in clauses:
            for a in ("0-and-30, terminal", "2-and-20, terminal"):
                mine, cash = pof(line, "path", clause, a), pof(line, "cash", clause, a)
                g = sorted(c["escrow_value"] / c["incentive_paid"] - 1.0 for c in mine.values() if c["incentive_paid"] > 0)
                d = {"charged": len(g), "growth_median": float(np.median(g)) if g else None,
                     "keeps_perf_of_growth_where_both_bite": 0, "both_bite": 0,
                     "keeps_perf_of_growth_where_both_keep": 0, "both_keep": 0, "keeps_more_than_cash": 0}
                for k, c in mine.items():
                    t = cash.get(k)
                    if t is None or c["incentive_paid"] <= 0:
                        continue
                    gr = c["escrow_value"] - c["incentive_paid"]
                    extra = c["incentive"] - t["incentive"]
                    d["keeps_more_than_cash"] += extra > tol(c)
                    if c["clawback"] > tol(c) and t["clawback"] > tol(t):
                        d["both_bite"] += 1
                        d["keeps_perf_of_growth_where_both_bite"] += abs(extra - c["perf"] * gr) < tol(c)
                        if c["incentive"] > 0 and t["incentive"] > 0:
                            d["both_keep"] += 1
                            d["keeps_perf_of_growth_where_both_keep"] += abs(extra - c["perf"] * gr) < tol(c)
                p_growth.setdefault(line, {}).setdefault(clause, {})[a] = d

    # the identity found after the run: with the escrow on the line's own
    # path, the compounding hurdle's escrow stands over the lifetime cap by
    # perf of how far the fund ended under its compounding line, and never
    # under it - so the test returns exactly that, and nothing where the
    # fund ended on its line
    def shortfall_identity(cells):
        d = {"charged": 0, "clawback_is_perf_of_the_shortfall": 0, "ended_on_the_line": 0,
             "at_the_cap_to_the_dollar_there": 0, "ended_under_it": 0, "bites_there": 0}
        for c in cells:
            if c["incentive_paid"] <= 0 or c.get("end_under_the_compounding_line") is None:
                continue
            d["charged"] += 1
            short = c["end_under_the_compounding_line"]
            d["clawback_is_perf_of_the_shortfall"] += abs(c["clawback"] - c["perf"] * short) < tol(c)
            if short <= 0.0:
                d["ended_on_the_line"] += 1
                d["at_the_cap_to_the_dollar_there"] += abs(c["escrow_value"] - c["lifetime_cap"]) < tol(c)
            else:
                d["ended_under_it"] += 1
                d["bites_there"] += c["clawback"] > tol(c)
        return d
    shortfall = {}
    if "cumulative" in clauses:
        for doc in (both, escrow_only, line_only):
            for a in ("0-and-30, terminal", "2-and-20, terminal"):
                shortfall.setdefault(doc, {})[a] = shortfall_identity(dof(doc, "cumulative", a).values())
    # the room under the lifetime cap on the cash arms, where the test did
    # not bite: what an escrow's growth has to fill before the test sees it
    room = {}
    for doc in (flat, line_only):
        for clause in clauses:
            for a in ("0-and-30, terminal", "2-and-20, terminal"):
                cells = [c for c in dof(doc, clause, a).values() if c["incentive_paid"] > 0 and c["clawback"] <= tol(c)]
                rr = sorted((c["lifetime_cap"] - c["incentive"]) / c["incentive_paid"] for c in cells)
                room.setdefault(doc, {}).setdefault(clause, {})[a] = {
                    "cells": len(rr), "median_over_charges": float(np.median(rr)) if rr else None,
                    "range": [rr[0], rr[-1]] if rr else None}
    against_path = {}
    for line in lines:
        for clause in clauses:
            mine, theirs = pof(line, "cash", clause, a0), pof("path", "cash", clause, a0)
            against_path.setdefault(line, {})[clause] = {
                "charges_more": sum(1 for k, c in mine.items() if k in theirs and c["incentive_paid"] > theirs[k]["incentive_paid"] + tol(c)),
                "charges_less": sum(1 for k, c in mine.items() if k in theirs and c["incentive_paid"] < theirs[k]["incentive_paid"] - tol(c)),
                "same_years": sum(1 for k, c in mine.items() if k in theirs and c["charged_years"] == theirs[k]["charged_years"]),
                "of": sum(1 for k in mine if k in theirs)}
    p_shortfall = {line: {a: shortfall_identity(pof(line, "path", "cumulative", a).values())
                          for a in ("0-and-30, terminal", "2-and-20, terminal")}
                   for line in lines} if "cumulative" in clauses else {}
    v = {"documents": docs, "clauses": clauses, "reproduced": repro, "no_test_arms_do_not_see_the_escrow": no_test,
         "room_under_the_cap": room, "compounding_shortfall_identity": shortfall,
         "kept_bn": kept, "charged_bn": charged, "returned_bn": returned, "bites": bites,
         "growth": growth, "order": order, "interim": interim_v,
         "permutations": {"lines": all_lines, "lifetime_line": p_line, "charged_bn": p_charged, "kept_bn": p_kept,
                          "kept_bn_escrow_on_the_path": p_kept_escrow, "bites": p_bites,
                          "charged_years": p_years, "cells_charging_2024": charges_2024,
                          "span_of_charges_0_and_30_none": span, "clause_order_holds": clause_order,
                          "against_the_path_0_and_30_none": against_path,
                          "compounding_shortfall_identity": p_shortfall,
                          "kept_span_terminal": kept_span, "hard_kept_within_5pct_of_the_path": within_5,
                          "growth": p_growth},
         "interim_window": interim or {}, "terminal_window_counts": terminal_windows or {}}
    v["predictions"] = _floating_escrow_predictions(v)
    return v


def _floating_escrow_predictions(v: dict) -> list[dict]:
    """Each prediction of the three docstrings against the numbers."""
    both, line_only, escrow_only, flat = "path, escrow path", "path, cash", "flat 2%, escrow path", "flat 2%, cash"
    g = v["growth"]
    out = []
    # 1. the escrow grows more under the path line, and the 30% identity
    h0 = g.get(both, {}).get("hard", {}).get("0-and-30, terminal", {})
    h2 = g.get(both, {}).get("hard", {}).get("2-and-20, terminal", {})
    med = h0.get("growth_median")
    ok = (med is not None and 0.09 <= med <= 0.13
          and h0.get("both_bite") == 42 and h0.get("keeps_perf_of_growth_where_both_bite") == 42
          and h2.get("both_bite") == 37 and h2.get("keeps_perf_of_growth_where_both_bite") == 37)
    out.append({"prediction": "hard hurdle, both floating: the escrow's growth is a median 9-13% of the charges, above "
                              "the 2% line's 9.0%, and the manager keeps 30% of it over cash to the dollar in 42 of 42 "
                              "at 0-and-30 and 37 of 37 at 2-and-20",
                "held": bool(ok),
                "measured": f"median growth {med if med is None else round(med, 4)}, range {h0.get('growth_range')}; "
                            f"30% identity in {h0.get('keeps_perf_of_growth_where_both_bite')} of {h0.get('both_bite')} and "
                            f"{h2.get('keeps_perf_of_growth_where_both_bite')} of {h2.get('both_bite')}"})
    # 2. the compounding clawback turns on
    b0 = v["bites"].get(both, {}).get("cumulative", {}).get("0-and-30, terminal", [0, 0])
    b2 = v["bites"].get(both, {}).get("cumulative", {}).get("2-and-20, terminal", [0, 0])
    c0 = g.get(both, {}).get("cumulative", {}).get("0-and-30, terminal", {})
    c2 = g.get(both, {}).get("cumulative", {}).get("2-and-20, terminal", {})
    k0 = v["kept_bn"].get(both, {}).get("cumulative", {}).get("0-and-30, terminal")
    ok = (b0[0] >= 35 and b2[0] >= 28 and c0.get("keeps_more_than_cash") == c0.get("charged") and c0.get("charged", 0) > 0
          and c2.get("keeps_more_than_cash") == c2.get("charged") and k0 is not None and 31.5 <= k0 <= 34.0)
    out.append({"prediction": "compounding hurdle, both floating: the terminal test bites in 35+ of 40 at 0-and-30 and "
                              "28+ of 34 at 2-and-20, the manager keeps more than in cash in every charged cell, and "
                              "$31.5-34bn across the surface at 0-and-30 against section 23's $30.6bn",
                "held": bool(ok),
                "measured": f"bites {b0[0]} of {b0[1]} and {b2[0]} of {b2[1]}; keeps more than cash in "
                            f"{c0.get('keeps_more_than_cash')} of {c0.get('charged')} and {c2.get('keeps_more_than_cash')} of "
                            f"{c2.get('charged')}; keeps ${k0 if k0 is None else round(k0, 2)}bn"})
    # 3. the ordering of the four and the additivity
    o = v["order"]
    want = {"hard": [both, line_only, escrow_only, flat], "cumulative": [both, line_only, escrow_only, flat],
            "catch_up 100%": [both, escrow_only, line_only, flat]}
    ranked_ok = all(o.get(cl, {}).get("0-and-30, terminal", {}).get("ranked") == want[cl] for cl in want if cl in o)
    two_ok = all(o[cl]["2-and-20, terminal"]["kept_bn"].get(both, 0) > o[cl]["2-and-20, terminal"]["kept_bn"].get(flat, 0)
                 for cl in o)
    add_ok = all(o.get("hard", {}).get(a, {}).get("within_20pct") for a in ("0-and-30, terminal", "2-and-20, terminal"))
    out.append({"prediction": "0-and-30 terminal kept carry orders both > line > escrow > flat on the hard and compounding "
                              "hurdles and both > escrow > line > flat on the catch-up; both > flat at 2-and-20 on all "
                              "three; on the hard hurdle (both - flat) is within 20% of the two moves summed",
                "held": bool(ranked_ok and two_ok and add_ok and o),
                "measured": "; ".join(f"{cl}: " + " > ".join(d['0-and-30, terminal']['ranked']) +
                                      f" ({', '.join(f'{x:.2f}' for x in d['0-and-30, terminal']['kept_bn'].values())})"
                                      for cl, d in o.items()) +
                            "; hard additivity " + ", ".join(
                                f"{a}: both-flat {d['both_over_flat']:.2f} vs sum {d['sum_of_each_alone_over_flat']:.2f}"
                                for a, d in o.get("hard", {}).items())})
    # 4. the interim test with the escrow earning
    i = v["interim"]
    ok = (i and all(d["keeps_more_than_cash"][0] == d["keeps_more_than_cash"][1] and d["keeps_more_than_cash"][1] > 0
                    and d["interim_under_terminal"] for cl in i.values() for d in cl.values()))
    out.append({"prediction": "interim arms, both floating: the manager keeps more than in cash in every charged cell on "
                              "all three clauses at both schedules, and the interim arm keeps less than the terminal arm "
                              "on every clause at both schedules",
                "held": bool(ok),
                "measured": "; ".join(f"{cl} {s}: more than cash in {d['keeps_more_than_cash'][0]} of "
                                      f"{d['keeps_more_than_cash'][1]}, interim {d['interim_kept_bn']:.2f} vs terminal "
                                      f"{d['terminal_kept_bn']:.2f}" for cl, ss in i.items() for s, d in ss.items())})
    # 5. the hard hurdle's exemption is the rate times the mark
    p = v["permutations"]
    pc = p["charged_bn"]
    a0 = "0-and-30, none"
    path_h = pc.get("path", {}).get("hard", {}).get(a0)
    rev, desc, eh = (pc.get(l, {}).get("hard", {}).get(a0) for l in ("reversed", "descending", "earned high"))
    flat_mean = 46.86
    ok = (None not in (path_h, rev, desc, eh) and rev > path_h and desc > path_h and eh <= 0.9 * flat_mean
          and all(p["clause_order_holds"].get(l) for l in p["lines"] if l != "path") and len(p["lines"]) > 1)
    out.append({"prediction": "hard hurdle at 0-and-30, no clawback: reversed and descending charge more than the path's "
                              "$51.5bn, earned-high charges 10%+ less than the flat mean's $46.9bn, and catch-up >= hard >= "
                              "compounding in 8 of 8 permutations",
                "held": bool(ok),
                "measured": f"path {path_h}, reversed {rev}, descending {desc}, earned high {eh} (flat mean 46.86); "
                            f"clause order holds in {sum(bool(x) for l, x in p['clause_order_holds'].items() if l != 'path')} "
                            f"of {len(p['lines']) - 1}"})
    # 6. the compounding hurdle is the clause the order moves
    sp = p["span_of_charges_0_and_30_none"]
    ok = (sp and sp.get("hard", {}).get("span", 1) < 0.30 and sp.get("catch_up 100%", {}).get("span", 1) < 0.30
          and sp.get("cumulative", {}).get("span", 0) > 0.50)
    out.append({"prediction": "across the nine lines the charges at 0-and-30 with no clawback span under 30% on the hard "
                              "hurdle and the catch-up and over 50% on the compounding hurdle",
                "held": bool(ok),
                "measured": "; ".join(f"{cl}: {d['low']:.2f} ({d['lowest']}) to {d['high']:.2f} ({d['highest']}), "
                                      f"span {d['span']:.1%}" for cl, d in sp.items())})
    # 7. the lifetime line is the same and the hard kept carry nearly so
    ll = p["lifetime_line"]
    line_ok = (ll.get("path") is not None and all(abs(x - ll["path"]) <= 0.001 for l, x in ll.items() if x is not None))
    hb = {l: p["bites"][l]["hard"]["0-and-30, terminal"] for l in p["lines"] if "hard" in p["bites"].get(l, {})}
    bites_ok = all(b[0] == 42 for b in hb.values()) and hb
    w5 = p["hard_kept_within_5pct_of_the_path"]
    ks = p["kept_span_terminal"].get("cumulative", {}).get("0-and-30, terminal", {})
    cum_ok = ks and ks["low"] > 0 and ks["high"] / ks["low"] - 1.0 > 0.20
    ok = line_ok and bites_ok and w5 and all(w5.values()) and cum_ok
    out.append({"prediction": "every permutation compounds to within 0.1 points of 119.05%, the hard hurdle's terminal test "
                              "bites 42 of 42 under each, the hard kept carry at 0-and-30 is within 5% of the path's "
                              "$32.0bn in 8 of 8, and the compounding hurdle's spans over 20%",
                "held": bool(ok),
                "measured": f"lines {', '.join(f'{l} {x:.4f}' for l, x in ll.items() if x is not None)}; hard bites "
                            f"{ {l: b[0] for l, b in hb.items()} }; within 5% in {sum(w5.values())} of {len(w5)}; "
                            f"compounding kept spans {ks.get('low', 0):.2f} to {ks.get('high', 0):.2f}"})
    # 8. the escrow's path is worth most when the high rates come last
    pg = p["growth"]
    asc = pg.get("ascending", {}).get("hard", {}).get("0-and-30, terminal", {}).get("growth_median")
    des = pg.get("descending", {}).get("hard", {}).get("0-and-30, terminal", {}).get("growth_median")
    real = pg.get("path", {}).get("hard", {}).get("0-and-30, terminal", {}).get("growth_median")
    ident = all(d["keeps_perf_of_growth_where_both_bite"] == d["both_bite"] and d["both_bite"] > 0
                for l in p["lines"] for d in [pg.get(l, {}).get("hard", {}).get("0-and-30, terminal", {"both_bite": 0})]
                if l != "path")
    ok = (None not in (asc, des, real) and asc > 0.10 and des < 0.03 and des < real < asc and ident)
    out.append({"prediction": "hard hurdle at 0-and-30 terminal: the escrow's median growth is over 10% under ascending, "
                              "under 3% under descending, the path's between, and the 30% identity holds in every cell "
                              "where both tests bite under every permutation",
                "held": bool(ok),
                "measured": f"median growth ascending {asc}, descending {des}, path {real}; identity "
                            f"{'holds' if ident else 'fails'}"})
    # 9. the interim window
    iw, tw = v["interim_window"], v["terminal_window_counts"]
    ok = (iw and all(abs(d["count"] - tw.get(cl, d["count"])) <= 3 and d["ties"] == 0
                     and d["holds"] * 2 < max(d["count"], 1) for cl, d in iw.items()))
    out.append({"prediction": "the interim window has the terminal's count within three cells on every clause and rate, "
                              "the identity holds in under half of its cells, and nothing in it ties",
                "held": bool(ok),
                "measured": "; ".join(f"{cl}: {d['count']} cells (terminal {tw.get(cl)}), identity {d['holds']}, both bite "
                                      f"{d['both_bite']}, ties {d['ties']}" for cl, d in iw.items())})
    return out


def print_floating_escrow(documents: list[dict], permuted: list[dict], verdicts: dict) -> None:
    v = verdicts
    both, line_only, escrow_only, flat = "path, escrow path", "path, cash", "flat 2%, escrow path", "flat 2%, cash"
    aums = sorted({c["aum"] for c in documents})
    rates = sorted({c["participation"] for c in documents})
    mid = rates[len(rates) // 2]
    cell = {(c["document"], c["clause"], c["arm"], c["aum"], c["participation"]): c for c in documents}
    print(f"\n24. THE PATH ON THE LINE AND THE PATH ON THE ESCROW TOGETHER, AND THE DECADE'S RATES HANDED TO "
          f"OTHER YEARS   at {mid:.0%} participation")
    r = v["reproduced"]
    print("\n   reproduced to the dollar: " + "; ".join(f"{k} {d['same_to_the_dollar']} of {d['checked']}" for k, d in r.items())
          + f"; the arms with no test see no escrow in {v['no_test_arms_do_not_see_the_escrow']['same']} of "
            f"{v['no_test_arms_do_not_see_the_escrow']['checked']}")
    for clause in v["clauses"]:
        print(f"\n   {clause} - charged / kept / returned, $m, 0-and-30 terminal, per document, at {mid:.0%}:")
        print(f"{'AUM':>9} " + " ".join(f"{d:>26}" for d in v["documents"]) + "   charged in (both)")
        for aum in aums:
            row = []
            for doc in v["documents"]:
                c = cell.get((doc, clause, "0-and-30, terminal", aum, mid))
                row.append(f"{'-':>26}" if c is None else
                           f"{c['incentive_paid'] / 1e6:>8,.0f}/{c['incentive'] / 1e6:<8,.0f}/{c['clawback'] / 1e6:<8,.0f}")
            p = cell.get((both, clause, "0-and-30, terminal", aum, mid))
            print(f"{aum / 1e9:>7.1f}bn " + " ".join(row) + "   " + (" ".join(p["charged_years"]) if p else ""))
        print("   across the surface, kept $bn (bites/charged): " + "; ".join(
            f"{doc} " + ", ".join(f"{a} {v['kept_bn'][doc][clause][a]:.2f} ({v['bites'][doc][clause][a][0]}/{v['bites'][doc][clause][a][1]})"
                                  for a in ("0-and-30, terminal", "0-and-30, interim", "2-and-20, terminal", "2-and-20, interim"))
            for doc in v["documents"]))
        for doc in (escrow_only, both):
            for a, d in v["growth"].get(doc, {}).get(clause, {}).items():
                print(f"   growth, {doc}, {a}: {d}")
    print("\n   The ordering of the four documents, kept carry across the surface, $bn:")
    for clause, d in v["order"].items():
        for a, o in d.items():
            print(f"   {clause:>14} {a:>20}  " + " > ".join(f"{doc} {o['kept_bn'][doc]:.2f}" for doc in o["ranked"])
                  + f"   both-flat {o['both_over_flat']:.2f} vs sum of each alone {o['sum_of_each_alone_over_flat']:.2f}")
    p = v["permutations"]
    print("\n   The decade's rates handed to other years - the lifetime line, the charges across the surface at 0-and-30 "
          "and 2-and-20 with no clawback, the kept carry under the terminal test with the escrow in cash and on the "
          "same path, $bn, and the cells that charge 2024:")
    print(f"\n{'line':>12} {'lifetime':>9} " + " ".join(f"{cl:>32}" for cl in v["clauses"]))
    print(f"{'':>12} {'':>9} " + " ".join(f"{'chg 0-30':>8}{'chg 2-20':>8}{'kept':>8}{'escrow':>8}{'2024':>5}" for _ in v["clauses"]))
    for line in p["lines"]:
        print(f"{line:>12} {p['lifetime_line'][line]:>9.4f} " + " ".join(
            f"{p['charged_bn'][line][cl]['0-and-30, none']:>8.2f}{p['charged_bn'][line][cl]['2-and-20, none']:>8.2f}"
            f"{p['kept_bn'][line][cl]['0-and-30, terminal']:>8.2f}{p['kept_bn_escrow_on_the_path'][line][cl]['0-and-30, terminal']:>8.2f}"
            f"{p['cells_charging_2024'][line][cl]:>5}" for cl in v["clauses"]))
    print(f"   span of the charges at 0-and-30, no clawback: {p['span_of_charges_0_and_30_none']}")
    print(f"   clause order holds: {p['clause_order_holds']}")
    print(f"   cells against the path at 0-and-30, no clawback: {p['against_the_path_0_and_30_none']}")
    print(f"   room under the cap on the cash arms where the test did not bite: {v['room_under_the_cap']}")
    print(f"   compounding hurdle, the escrow against the cap by how the fund ended against its line: "
          f"{v['compounding_shortfall_identity']}")
    print(f"   ... under each permutation with the escrow on the same path: {p['compounding_shortfall_identity']}")
    print(f"   hard kept within 5% of the path: {p['hard_kept_within_5pct_of_the_path']}")
    print("   escrow growth on the hard hurdle, 0-and-30 terminal, by line: " + ", ".join(
        f"{l} {d['hard']['0-and-30, terminal']['growth_median']:.3f}" for l, d in p["growth"].items()
        if d.get("hard", {}).get("0-and-30, terminal", {}).get("growth_median") is not None))
    print("\n   The window under the interim test, by clause: count (terminal's), identity, both bite, ties")
    for cl, d in v["interim_window"].items():
        print(f"   {cl:>26}: {d['count']:>3} ({v['terminal_window_counts'].get(cl)}), {d['holds']}, {d['both_bite']}, {d['ties']}")
    print("\n   Predictions:")
    for pr in v["predictions"]:
        print(f"   {'held' if pr['held'] else 'FAILED':>6}  {pr['prediction']}: {pr['measured']}")


STACKED_DOCUMENT_CLAUSES = ("cumulative",) + STACKED_RATE_CLAUSES
STACKED_DOCUMENTS = {
    # name: (hurdle, escrow, escrow rate). Section 24's four documents, and
    # the flat 5% and 8% lines with the escrow in cash (section 23's stacked
    # rows) and on the path, because that is where section 23's window is:
    # at the 2% line and on the path every cell is past the lifetime finish
    "flat 2%, cash": (0.02, "cash", 0.0),
    "flat 2%, escrow path": (0.02, "treasury", FED_FUNDS_BY_YEAR),
    "flat 5%, cash": (0.05, "cash", 0.0),
    "flat 5%, escrow path": (0.05, "treasury", FED_FUNDS_BY_YEAR),
    "flat 8%, cash": (0.08, "cash", 0.0),
    "flat 8%, escrow path": (0.08, "treasury", FED_FUNDS_BY_YEAR),
    "path, cash": (FED_FUNDS_BY_YEAR, "cash", 0.0),
    "path, escrow path": (FED_FUNDS_BY_YEAR, "treasury", FED_FUNDS_BY_YEAR),
}
# the file keeps, beside the totals, where the escrow stood against the cap
# and what the interim test did December by December
STACKED_ESCROW_KEYS = DOCUMENT_KEYS + ("escrow_over_the_cap", "end_under_the_compounding_line",
                                       "kept_under_the_cap", "refunds", "refunds_at_the_line",
                                       "decembers_after_the_first_charge", "refund_identity_holds",
                                       "uncharged_decembers", "uncharged_decembers_holding",
                                       "decembers_returning_everything", "charged_decembers",
                                       "charged_decembers_returning_nothing", "terminal_refund",
                                       "kept_under_the_cap_predicted")


def _cash_twin(document: str) -> str:
    """The same line with the escrow in cash."""
    return document.replace("escrow path", "cash")


def stacked_escrow_sweep(rows: list[dict], knees: list[dict], clauses=STACKED_DOCUMENT_CLAUSES,
                         arms=SIGNING_ARMS, documents=STACKED_DOCUMENTS) -> list[dict]:
    """Section 24's four documents - the flat 2% line in cash, the flat line
    with the escrow on the path, the path on the line in cash, and the path
    on both - and the flat 5% and 8% lines in cash and with the escrow on
    the path, under the stacked clause of section 18, the compounding
    hurdle with the catch-up on top, at the full rate, 80% and 50%, with
    the plain compounding hurdle run beside them on the same documents so
    that section 24's rows are rebuilt and checked before anything new is
    read.

    Section 24 found that under the plain compounding hurdle an escrow
    earning the line's own rates is the lifetime cap to the dollar in every
    fund that ends on its line, because the charges deflated by the line
    telescope to the cap, and closed saying the stacked clause's deflated
    charges do not telescope - a finished catch-up charges perf of what
    stands over the MARK and an unfinished one c of what stands over the
    line - so whether its escrow stands over or under its cap had not been
    run, and by how much is the number. Section 23's stacked rows at the
    flat lines in cash are the only stacked rows the file has; the other
    documents are new.

    Predictions, written first.

    THE TEST BITES ON THE STACKED CLAUSE WHERE IT DID NOT ON THE
    COMPOUNDING ONE. Section 23's stacked rows at the flat 2% line sat
    under their cap by a fraction of a percent of the charges where the
    catch-up finished - the $10bn fund at 20% by $0.5m on $2,632m -
    because a finished catch-up charges the plain fifth over the mark, and
    the plain fifth's charges are the cap in a fund that ends on its mark
    (section 18). Section 24's escrow grew a median 11% of the charges on
    the path line. So with the escrow on the path the stacked clause's
    terminal test bites in at least 36 of the charged cells at
    zero-and-thirty and at least 24 of them at two-and-twenty at the full
    rate, against the compounding hurdle's 16 of 40 and 11 of 34, and the
    escrow is the cap to the dollar in 0 cells that end on their line,
    against 24 of 24.

    THE GAP IS THE CASH GAP PLUS (1 - PERF) OF THE GROWTH, OR (1 - c) OF
    IT. The lifetime cap is linear in the escrow with slope perf past the
    lifetime finish and slope c short of it, and the cash twin ends on the
    same NAV, so in every cell where the escrow and its cash twin are on
    the same side of the finish, escrow - cap = (charges - the cash cap) +
    (1 - perf) x growth past the finish and (1 - c) x growth short of it,
    to the dollar, at every rate and both schedules - and on the
    compounding hurdle too, where the cash gap is perf of the shortfall
    less (1 - perf) of the growth and this is section 24's identity in
    other clothes. The cells on different sides of the finish are under 6
    of 42 at every rate and schedule.

    BY HOW MUCH. At the full rate and zero-and-thirty the escrow stands
    over the stacked cap by a median between 6% and 9% of the charges
    across the charged cells - 70% of an 11% growth, less a median room
    under 2% - and the $10bn fund at 20% has between $150m and $250m
    returned, where the compounding hurdle returned nothing.

    THE RATE IS PAID IN THE GROWTH TOO. Where both tests bite and both
    twins are short of the finish the manager keeps c of the growth over
    cash - all of it at the full rate, 80% and 50% of it - and perf of it
    past the finish, to the dollar, in every such cell. Across the surface
    at zero-and-thirty under the terminal test the stacked clause with
    both floating keeps between $43bn and $48bn at the full rate, between
    $1.0bn and $1.8bn more than in cash, and 80% and 50% keep within 3
    points of section 23's -0.6% and -7.8% of the full rate's.

    THE WINDOW WITH AN EARNING ESCROW. The lifetime over-the-line has the
    growth in it on both sides, so the terminal window on the path with
    the escrow on it is the cash path's within 3 cells at each rate and
    never bigger; the interim window with an earning escrow is section
    24's 2, 8 and 18 within 2 at each rate; the (1 - c) identity holds in
    0 cells of either, nothing ties, and the test bites on both sides in
    every interim-window cell.

    The two below were written after the first run of the four documents
    above, which found the window empty on the path and on the 2% line -
    section 23's window cells are at 5% and 8%, and the 2, 8 and 18 above
    are those lines' counts - and before the 5% and 8% documents ran.

    THE TERMINAL WINDOW AT 5% AND 8% WITH THE ESCROW EARNING. Short of the
    finish the cap's slope in the escrow is c, so at the full rate the
    escrow stands over the cap by exactly what the cash charges did and the
    terminal window with the escrow on the path is section 23's within one
    cell at each line, the same cells with the same refunds to the dollar
    on both sides where the cell is in both; at 80% and 50% the escrow
    stands over the cap by (1 - c) of the growth more than cash, so the
    zero-and-thirty side bites in more window cells than in cash, the
    count is within 3 of cash at every rate, and the (1 - c) identity holds
    in 0 cells.

    THE INTERIM WINDOW AT 5% AND 8% WITH THE ESCROW EARNING. At the full
    rate a December refund short of the finish is the lifetime line less
    the NAV whatever the escrow is worth, so the refunds are the cash
    document's to the dollar, the NAV is the cash NAV, and the investor's
    net is the cash net less the escrow's growth, to the dollar, in every
    window cell on both schedules - the manager keeps the cash carry plus
    the whole growth. At 80% and 50% each refund is bigger by (1 - c) of
    the growth to date, so the investor's net is over the cash net less the
    growth and under the cash net in every window cell on both schedules,
    the window is the cash window within 2 cells at each rate, and the
    test bites on both sides in every one.
    """
    knee_at = {k["participation"]: k for k in knees}
    out = []
    for rate in sorted({r["participation"] for r in rows}):
        col = sorted((r for r in rows if r["participation"] == rate), key=lambda r: r["aum"])
        knee = knee_at.get(rate, {}).get("knee_aum")
        for document, (h, escrow, er) in documents.items():
            label = FED_FUNDS_DECADE_MEAN if isinstance(h, dict) else h
            for clause in clauses:
                kw = _variant(clause)
                for arm, (mgmt, perf, claw, hurdled) in arms.items():
                    form = clause if hurdled else "hard"
                    for r in col:
                        w = fund_walk(col, r["aum"], knee, mgmt, perf, hurdle=h if hurdled else 0.0,
                                      clawback=claw, escrow=escrow, escrow_rate=er, **_variant(form))
                        c = _signing_row(w, r, knee, rate, h if hurdled else 0.0, arm, mgmt, perf,
                                         claw, escrow, "path" if isinstance(er, dict) else er, label, form)
                        life = w["schedule"][-1]["lifetime_line"] / r["aum"]
                        if isinstance(c["hurdle_run"], dict):
                            c["hurdle_run"] = c["effective_hurdle"]
                        catch = kw.get("catch", 1.0) if hurdled else 1.0
                        c.update({
                            "clause": clause, "document": document, "catch": catch,
                            "escrow_over_the_cap": c["escrow_value"] - c["lifetime_cap"] if claw else None,
                            "end_under_the_compounding_line": end_under_the_compounding_line(w)
                            if kw.get("cumulative") and claw == "terminal" else None,
                            "over_the_line": w["final_nav"] + w["incentive"] - r["aum"] * life,
                            "lifetime_catch_up_finish": lifetime_catch_up_finish(
                                r["aum"], life, perf, catch) if kw["form"] == "catch_up" else None,
                        })
                        if claw == "interim" and hurdled and kw.get("cumulative"):
                            factors = [1.0 + (er[y[0][:4]] if isinstance(er, dict) else er) * bars / TRADING_DAYS
                                       for y, bars in zip(r["year_ends"], c["bars_by_year"])] if escrow == "treasury" \
                                else [1.0] * len(c["bars_by_year"])
                            c.update(interim_refund_identity(w, perf, r["aum"], factors))
                        out.append(c)
    return out


def interim_refund_identity(w: dict, perf: float, start: float, escrow_factors: list) -> dict:
    """The interim test December by December, read off a finished walk on
    the compounding hurdle, against the identity section 24's telescoping
    gives it when the escrow earns the line's own rates.

    Deflate everything by the line. The escrow stands over the cap by
    nothing after the first charge; in an uncharged year the gap rises by
    perf of the deflated NAV's fall, in a charged year it falls by perf of
    last year's shortfall under the compounding line, and a December that
    bites refunds the gap. The increments telescope, so a December's refund
    is perf of that year's shortfall under the compounding line less
    (1 - perf) of every earlier refund inflated at the line's rates,
    floored at zero and capped at the escrow; a charged December returns
    nothing; the terminal test returns nothing; and the manager ends under
    the cap by (1 - perf) of the refunds inflated, less perf of a
    final-year shortfall, floored at zero. A December that returns the
    whole escrow does not break it: the next charge starts under the cap by
    (1 - perf) of everything refunded, which is what the formula says. With
    the escrow at other rates none of this is expected to hold.

    `escrow_factors` are the walk's yearly growth factors on the escrow,
    used to rebuild the escrow for the cap on the refund.
    """
    s = w["schedule"]
    tol = 1e-6 * max(w["incentive_paid"], 1.0)
    out = {"refunds": 0.0, "refunds_at_the_line": 0.0, "decembers_after_the_first_charge": 0,
           "refund_identity_holds": 0, "uncharged_decembers": 0, "uncharged_decembers_holding": 0,
           "decembers_returning_everything": 0, "charged_decembers": 0,
           "charged_decembers_returning_nothing": 0,
           "terminal_refund": w["clawback"] - sum(y["clawback"] for y in s),
           "kept_under_the_cap_predicted": None}
    first = next((i for i, y in enumerate(s) if y["incentive"] > 0), None)
    if first is None:
        return out
    line = [y["lifetime_line"] / start for y in s]
    inflated = 0.0            # the refunds so far, at the line's rates to this year
    escrowed = 0.0
    shortfall = 0.0
    for i, y in enumerate(s):
        escrowed *= escrow_factors[i]
        escrowed += y["incentive"]
        if i < first:
            continue
        if i > first:
            inflated *= line[i] / line[i - 1]
        charged = y["incentive"] > 0
        if charged:
            shortfall = 0.0
        else:
            hurdle_line = s[i - 1]["high_water_mark"] * (1.0 + y["hurdle_rate_charged"])
            shortfall = max(hurdle_line - (y["nav"] - y["clawback"]), 0.0)
        predicted = min(escrowed, max(perf * shortfall - (1.0 - perf) * inflated, 0.0))
        back = y["clawback"]
        holds = abs(back - predicted) < tol
        out["decembers_after_the_first_charge"] += 1
        out["refund_identity_holds"] += holds
        out["decembers_returning_everything"] += back > tol and abs(back - escrowed) < tol
        if charged:
            out["charged_decembers"] += 1
            out["charged_decembers_returning_nothing"] += back < tol
        else:
            out["uncharged_decembers"] += 1
            out["uncharged_decembers_holding"] += holds
        if i == len(s) - 1:
            out["kept_under_the_cap_predicted"] = max((1.0 - perf) * inflated - perf * shortfall, 0.0)
        inflated += back
        escrowed -= back
        out["refunds"] += back
    out["refunds_at_the_line"] = inflated
    return out


def stacked_escrow_gap(c: dict, twin: dict) -> dict:
    """One escrow cell against its cash twin: where the escrow stood against
    the lifetime cap, and what the cap's slope in the escrow says it should
    have. The cap is perf of the escrow past the lifetime finish and c of
    it short of the finish, and the twins end on the same NAV, so on the
    same side of the finish escrow - cap is the cash gap plus (1 - slope)
    of the growth. On different sides there is no one slope, and where a
    cap is floored at nothing - the fund under its lifetime line with the
    escrow put back - there is no slope at all."""
    tol = 1e-6 * max(c["incentive_paid"], 1.0)
    growth = c["escrow_value"] - c["incentive_paid"]
    cash_gap = twin["incentive_paid"] - twin["lifetime_cap"]
    finished = lambda x: x["lifetime_catch_up_finish"] is None or x["over_the_line"] > x["lifetime_catch_up_finish"]
    if c["lifetime_cap"] <= 0.0 or twin["lifetime_cap"] <= 0.0:
        regime, slope = "floored", None
    elif finished(c) != finished(twin):
        regime, slope = "mixed", None
    else:
        regime = "finished" if finished(c) else "short"
        slope = c["perf"] if regime == "finished" else c["catch"]
    predicted = None if slope is None else cash_gap + (1.0 - slope) * growth
    both_keep = c["incentive"] > 0 and twin["incentive"] > 0
    return {"regime": regime, "slope": slope, "growth": growth, "cash_gap": cash_gap,
            "escrow_over_the_cap": c["escrow_over_the_cap"], "predicted": predicted,
            "same_charges": abs(c["incentive_paid"] - twin["incentive_paid"]) < tol,
            "holds": predicted is not None and abs(c["escrow_over_the_cap"] - predicted) < tol,
            "both_bite": c["clawback"] > tol and twin["clawback"] > tol,
            "both_bite_and_keep": c["clawback"] > tol and twin["clawback"] > tol and both_keep and slope is not None,
            "keeps_slope_of_growth": (slope is not None and c["clawback"] > tol and twin["clawback"] > tol and both_keep
                                      and abs((c["incentive"] - twin["incentive"]) - slope * growth) < tol)}


def stacked_escrow_verdicts(cells: list[dict], section_23: list[dict] | None = None,
                            section_24: list[dict] | None = None, section_23_path: list[dict] | None = None,
                            flat_rows: list[dict] | None = None,
                            terminal_windows: dict | None = None, interim_windows: dict | None = None) -> dict:
    """The predictions in stacked_escrow_sweep's and interim_refund_identity's
    docstrings, scored. `section_23` is its stacked sweep (the flat lines in
    cash), `section_24` its document sweep (the compounding hurdle on the
    two escrow-path documents), `section_23_path` its floating sweep (the
    path line in cash), `flat_rows` sections 20's and 21's cells, all for
    the reproduction checks; `terminal_windows` section 23's window counts
    and `interim_windows` section 24's, both with the escrow in cash, for
    the window predictions."""
    tol = lambda c: 1e-6 * max(c["incentive_paid"], 1.0)
    both, line_only, escrow_only, flat = "path, escrow path", "path, cash", "flat 2%, escrow path", "flat 2%, cash"
    by = {}
    for c in cells:
        by.setdefault((c["document"], c["clause"], c["arm"]), {})[(c["aum"], c["participation"])] = c
    of = lambda doc, clause, a: by.get((doc, clause, a), {})
    docs = [d for d in STACKED_DOCUMENTS if any(x["document"] == d for x in cells)]
    escrow_docs = [d for d in docs if d.endswith("escrow path") and _cash_twin(d) in docs]
    clauses = [c for c in STACKED_DOCUMENT_CLAUSES if any(x["clause"] == c for x in cells)]
    stacked = [c for c in clauses if c != "cumulative"]
    arms = [a for a in SIGNING_ARMS if a != "0-and-30, plain"]
    terminal = ("0-and-30, terminal", "2-and-20, terminal")
    same = lambda a, b, keys: all(abs(a[k] - b[k]) < 1e-6 for k in keys)
    flat_hurdle = lambda doc: float(doc.split("%")[0].split()[-1]) / 100.0 if doc.startswith("flat") else None

    # ---- reproductions ----
    repro = {k: {"checked": 0, "same_to_the_dollar": 0} for k in
             ("section_23_stacked_flat", "section_24_compounding_escrow_path", "section_23_compounding_path",
              "sections_20_21_compounding_flat")}
    if section_23:
        theirs = {(c["clause"], c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in section_23}
        for doc in docs:
            h = flat_hurdle(doc)
            if h is None or not doc.endswith("cash"):
                continue
            for clause in stacked:
                for a in arms:
                    for k, c in of(doc, clause, a).items():
                        t = theirs.get((clause, a, h, *k))
                        if t is not None:
                            repro["section_23_stacked_flat"]["checked"] += 1
                            repro["section_23_stacked_flat"]["same_to_the_dollar"] += same(
                                t, c, ("incentive", "incentive_paid", "clawback", "investor_net"))
    if section_24:
        theirs = {(c["document"], c["arm"], c["aum"], c["participation"]): c for c in section_24 if c["clause"] == "cumulative"}
        for doc in (both, escrow_only):
            for a in arms:
                for k, c in of(doc, "cumulative", a).items():
                    t = theirs.get((doc, a, *k))
                    if t is not None:
                        repro["section_24_compounding_escrow_path"]["checked"] += 1
                        repro["section_24_compounding_escrow_path"]["same_to_the_dollar"] += same(
                            t, c, ("incentive", "incentive_paid", "clawback", "escrow_value", "lifetime_cap"))
    if section_23_path:
        theirs = {(c["arm"], c["aum"], c["participation"]): c for c in section_23_path
                  if c["line"] == "path" and c["clause"] == "cumulative"}
        for a in arms:
            for k, c in of(line_only, "cumulative", a).items():
                t = theirs.get((a, *k))
                if t is not None:
                    repro["section_23_compounding_path"]["checked"] += 1
                    repro["section_23_compounding_path"]["same_to_the_dollar"] += same(
                        t, c, ("incentive", "incentive_paid", "clawback", "investor_net"))
    if flat_rows:
        theirs = {(c["arm"], c["hurdle"], c["aum"], c["participation"]): c for c in flat_rows
                  if c.get("clause", "hard") == "cumulative"}
        for doc in docs:
            h = flat_hurdle(doc)
            if h is None or not doc.endswith("cash"):
                continue
            for a in SIGNING_ARMS:
                for k, c in of(doc, "cumulative", a).items():
                    t = theirs.get((a, h, *k))
                    if t is not None:
                        repro["sections_20_21_compounding_flat"]["checked"] += 1
                        repro["sections_20_21_compounding_flat"]["same_to_the_dollar"] += same(
                            t, c, ("incentive", "investor_net"))

    # ---- the documents, totals ----
    kept = {doc: {clause: {a: sum(c["incentive"] for c in of(doc, clause, a).values()) / 1e9 for a in arms}
                  for clause in clauses} for doc in docs}
    charged = {doc: {clause: {a: sum(c["incentive_paid"] for c in of(doc, clause, a).values()) / 1e9 for a in arms}
                     for clause in clauses} for doc in docs}
    returned = {doc: {clause: {a: sum(c["clawback"] for c in of(doc, clause, a).values()) / 1e9 for a in arms}
                      for clause in clauses} for doc in docs}
    bites = {doc: {clause: {a: [sum(1 for c in of(doc, clause, a).values() if c["clawback"] > tol(c)),
                                sum(1 for c in of(doc, clause, a).values() if c["incentive_paid"] > 0)]
                            for a in arms if "none" not in a} for clause in clauses} for doc in docs}
    over_cash = {doc: {clause: {a: kept[doc][clause][a] - kept[_cash_twin(doc)][clause][a] for a in arms if "none" not in a}
                       for clause in clauses} for doc in escrow_docs}
    rate_move = {doc: {a: {clause: (kept[doc][clause][a] / kept[doc][stacked[0]][a] - 1.0) if kept[doc][stacked[0]][a] else None
                           for clause in stacked[1:]} for a in terminal} for doc in docs} if stacked else {}

    # ---- the escrow against the cap, cell by cell ----
    gap = {}
    for doc in escrow_docs:
        twin = _cash_twin(doc)
        for clause in clauses:
            for a in terminal:
                mine, cash = of(doc, clause, a), of(twin, clause, a)
                d = {"charged": 0, "same_charges": 0, "finished": 0, "short": 0, "mixed": 0, "floored": 0, "holds": 0,
                     "both_bite": 0, "both_bite_and_keep": 0, "keeps_slope_of_growth_where_both_bite_and_keep": 0,
                     "bites": 0, "ended_on_the_line": 0, "at_the_cap_to_the_dollar_there": 0,
                     "over_the_cap_over_charges": [], "cash_room_over_charges": [], "growth_over_charges": []}
                for k, c in mine.items():
                    t = cash.get(k)
                    if t is None or c["incentive_paid"] <= 0:
                        continue
                    g = stacked_escrow_gap(c, t)
                    d["charged"] += 1
                    d["same_charges"] += g["same_charges"]
                    d[g["regime"]] += 1
                    d["holds"] += g["holds"]
                    d["both_bite"] += g["both_bite"]
                    d["both_bite_and_keep"] += g["both_bite_and_keep"]
                    d["keeps_slope_of_growth_where_both_bite_and_keep"] += g["keeps_slope_of_growth"]
                    d["bites"] += c["clawback"] > tol(c)
                    if c.get("end_under_the_compounding_line") is not None and c["end_under_the_compounding_line"] <= 0.0:
                        d["ended_on_the_line"] += 1
                        d["at_the_cap_to_the_dollar_there"] += abs(c["escrow_over_the_cap"]) < tol(c)
                    d["over_the_cap_over_charges"].append(c["escrow_over_the_cap"] / c["incentive_paid"])
                    d["cash_room_over_charges"].append(-g["cash_gap"] / c["incentive_paid"])
                    d["growth_over_charges"].append(g["growth"] / c["incentive_paid"])
                for key in ("over_the_cap_over_charges", "cash_room_over_charges", "growth_over_charges"):
                    xs = sorted(d.pop(key))
                    d[key] = {"median": float(np.median(xs)) if xs else None, "range": [xs[0], xs[-1]] if xs else None}
                gap.setdefault(doc, {}).setdefault(clause, {})[a] = d
    # the $10bn fund at 20% on the path with the escrow on it, per clause
    example = {}
    for clause in clauses:
        c = of(both, clause, "0-and-30, terminal").get((1e10, 0.2))
        t = of(line_only, clause, "0-and-30, terminal").get((1e10, 0.2))
        if c is not None and t is not None:
            example[clause] = {"charged": c["incentive_paid"], "escrow": c["escrow_value"], "cap": c["lifetime_cap"],
                               "over_the_cap": c["escrow_over_the_cap"], "returned": c["clawback"],
                               "cash_cap": t["lifetime_cap"], "cash_returned": t["clawback"],
                               "charged_in": c["charged_years"]}

    # ---- the windows, and the escrow document against its cash twin inside them ----
    windows = {}
    for doc in docs:
        twin = _cash_twin(doc)
        for clause in stacked:
            for test in ("terminal", "interim"):
                w = interim_window([c for c in cells if c["document"] == doc], clause, test)
                d = {k: w[k] for k in ("count", "holds", "both_bite", "ties")}
                d["bites_0_and_30"] = sum(1 for x in w["cells"]
                                          if of(doc, clause, f"0-and-30, {test}")[(x["aum"], x["participation"])]["clawback"] > 1e-3)
                if doc != twin and twin in docs:
                    wc = interim_window([c for c in cells if c["document"] == twin], clause, test)
                    cash_cells = {(x["aum"], x["participation"]) for x in wc["cells"]}
                    d.update({"cash_count": wc["count"], "in_both": 0, "same_refunds_in_both": 0,
                              "net_is_cash_net_less_growth": 0, "net_between_cash_less_growth_and_cash": 0,
                              "net_under_cash": 0})
                    for x in w["cells"]:
                        k = (x["aum"], x["participation"])
                        if k not in cash_cells:
                            continue
                        d["in_both"] += 1
                        checks = []
                        for s in ("0-and-30", "2-and-20"):
                            c, t = of(doc, clause, f"{s}, {test}")[k], of(twin, clause, f"{s}, {test}")[k]
                            growth = c["escrow_value"] - c["incentive_paid"]
                            checks.append((abs(c["clawback"] - t["clawback"]) < tol(c),
                                           abs(c["investor_net"] + growth - t["investor_net"]) < tol(c),
                                           t["investor_net"] - growth - tol(c) < c["investor_net"] < t["investor_net"] - tol(c),
                                           c["investor_net"] < t["investor_net"] - tol(c)))
                        d["same_refunds_in_both"] += all(x[0] for x in checks)
                        d["net_is_cash_net_less_growth"] += all(x[1] for x in checks)
                        d["net_between_cash_less_growth_and_cash"] += all(x[2] for x in checks)
                        d["net_under_cash"] += all(x[3] for x in checks)
                windows.setdefault(doc, {}).setdefault(clause, {})[test] = d

    # ---- the interim test, December by December ----
    interim = {}
    for doc in escrow_docs:
        for clause in clauses:
            for a in ("0-and-30, interim", "2-and-20, interim"):
                these = [c for c in of(doc, clause, a).values() if c["incentive_paid"] > 0 and "refunds" in c]
                if not these:
                    continue
                d = {"charged_cells": len(these),
                     "decembers": sum(c["decembers_after_the_first_charge"] for c in these),
                     "refund_identity_holds": sum(c["refund_identity_holds"] for c in these),
                     "uncharged_decembers": sum(c["uncharged_decembers"] for c in these),
                     "uncharged_decembers_holding": sum(c["uncharged_decembers_holding"] for c in these),
                     "decembers_returning_everything": sum(c["decembers_returning_everything"] for c in these),
                     "cells_emptied_once": sum(c["decembers_returning_everything"] > 0 for c in these),
                     "charged_decembers": sum(c["charged_decembers"] for c in these),
                     "charged_decembers_returning_nothing": sum(c["charged_decembers_returning_nothing"] for c in these),
                     "terminal_returns_nothing": sum(abs(c["terminal_refund"]) < tol(c) for c in these),
                     "kept_under_the_cap_holds": sum(abs(c["kept_under_the_cap"] - c["kept_under_the_cap_predicted"]) < tol(c)
                                                     for c in these),
                     "refunds_bn": sum(c["refunds"] for c in these) / 1e9,
                     "kept_under_the_cap_bn": sum(c["kept_under_the_cap"] for c in these) / 1e9}
                interim.setdefault(doc, {}).setdefault(clause, {})[a] = d

    v = {"documents": docs, "clauses": clauses, "reproduced": repro,
         "kept_bn": kept, "charged_bn": charged, "returned_bn": returned, "bites": bites,
         "kept_over_cash_bn": over_cash, "kept_over_the_full_rate": rate_move,
         "escrow_against_the_cap": gap, "the_10bn_fund_at_20pct": example,
         "windows": windows, "flat_cash_window_counts": {"terminal": terminal_windows or {}, "interim": interim_windows or {}},
         "interim_identity": interim}
    v["predictions"] = _stacked_escrow_predictions(v)
    return v


def _stacked_escrow_predictions(v: dict) -> list[dict]:
    """Each prediction of the two docstrings against the numbers."""
    both, line_only, escrow_only, flat = "path, escrow path", "path, cash", "flat 2%, escrow path", "flat 2%, cash"
    full = "cumulative catch_up 100%"
    g = v["escrow_against_the_cap"]
    gof = lambda doc, clause, a: g.get(doc, {}).get(clause, {}).get(a, {})
    short = lambda cl: cl[-4:] if cl != "cumulative" else "cum"
    out = []
    # 1. the test bites where it did not on the compounding hurdle
    s0, s2 = gof(both, full, "0-and-30, terminal"), gof(both, full, "2-and-20, terminal")
    c0, c2 = gof(both, "cumulative", "0-and-30, terminal"), gof(both, "cumulative", "2-and-20, terminal")
    ok = (s0.get("bites", 0) >= 36 and s2.get("bites", 0) >= 24 and s0.get("ended_on_the_line", 1) > 0
          and s0.get("at_the_cap_to_the_dollar_there", 1) == 0 and s2.get("at_the_cap_to_the_dollar_there", 1) == 0)
    out.append({"prediction": "stacked clause at the full rate, both floating: the terminal test bites in 36+ charged cells "
                              "at 0-and-30 and 24+ at 2-and-20 (compounding: 16 of 40, 11 of 34), and the escrow is the cap "
                              "to the dollar in 0 cells that end on their line (compounding: 24 of 24)",
                "held": bool(ok),
                "measured": f"bites {s0.get('bites')} of {s0.get('charged')} and {s2.get('bites')} of {s2.get('charged')} "
                            f"(compounding {c0.get('bites')} of {c0.get('charged')}, {c2.get('bites')} of {c2.get('charged')}); "
                            f"at the cap where on the line {s0.get('at_the_cap_to_the_dollar_there')} of {s0.get('ended_on_the_line')} "
                            f"and {s2.get('at_the_cap_to_the_dollar_there')} of {s2.get('ended_on_the_line')} "
                            f"(compounding {c0.get('at_the_cap_to_the_dollar_there')} of {c0.get('ended_on_the_line')})"})
    # 2. the gap is the cash gap plus (1 - slope) of the growth
    rows = [(doc, cl, a, d) for doc in (both, escrow_only) for cl, dd in g.get(doc, {}).items() for a, d in dd.items()]
    ident_ok = bool(rows) and all(d["holds"] == d["charged"] - d["mixed"] and d["same_charges"] == d["charged"] for _, _, _, d in rows)
    mixed_ok = bool(rows) and all(d["mixed"] < 6 for _, _, _, d in rows)
    out.append({"prediction": "escrow - cap = (charges - cash cap) + (1 - perf) x growth past the lifetime finish and "
                              "(1 - c) x growth short of it, to the dollar, in every same-side cell on every clause, rate "
                              "and schedule, on both escrow documents; the cells on different sides are under 6 of 42",
                "held": ident_ok and mixed_ok,
                "measured": "; ".join(f"{doc[:4]}/{short(cl)}/{a[:6]}: holds {d['holds']} of {d['charged'] - d['mixed']}, "
                                      f"{d['floored']} with a cap of nothing, mixed {d['mixed']}" for doc, cl, a, d in rows)})
    # 3. by how much
    med = s0.get("over_the_cap_over_charges", {}).get("median")
    room = s0.get("cash_room_over_charges", {}).get("median")
    ex = v["the_10bn_fund_at_20pct"].get(full, {})
    ok = (med is not None and 0.06 <= med <= 0.09 and ex and 150e6 <= ex["returned"] <= 250e6)
    out.append({"prediction": "full rate, 0-and-30, both floating: the escrow stands over the stacked cap by a median 6-9% "
                              "of the charges, and the $10bn fund at 20% has $150-250m returned where the compounding hurdle "
                              "returned nothing",
                "held": bool(ok),
                "measured": f"median over the cap {med if med is None else round(med, 4)} of the charges, range "
                            f"{s0.get('over_the_cap_over_charges', {}).get('range')}; cash room median "
                            f"{room if room is None else round(room, 4)}; growth median "
                            f"{s0.get('growth_over_charges', {}).get('median')}; $10bn at 20%: charged "
                            f"{ex.get('charged', 0) / 1e6:,.1f}m, escrow {ex.get('escrow', 0) / 1e6:,.1f}m, cap "
                            f"{ex.get('cap', 0) / 1e6:,.1f}m, returned {ex.get('returned', 0) / 1e6:,.1f}m"})
    # 4. the rate is paid in the growth too
    k = v["kept_bn"].get(both, {}).get(full, {}).get("0-and-30, terminal")
    oc = v["kept_over_cash_bn"].get(both, {}).get(full, {}).get("0-and-30, terminal")
    mv = v["kept_over_the_full_rate"].get(both, {}).get("0-and-30, terminal", {})
    slope_ok = bool(rows) and all(d["keeps_slope_of_growth_where_both_bite_and_keep"] == d["both_bite_and_keep"]
                                  for _, _, _, d in rows)
    ok = (k is not None and 43.0 <= k <= 48.0 and oc is not None and 1.0 <= oc <= 1.8 and slope_ok
          and mv.get("cumulative catch_up 80%") is not None and abs(mv["cumulative catch_up 80%"] + 0.006) <= 0.03
          and mv.get("cumulative catch_up 50%") is not None and abs(mv["cumulative catch_up 50%"] + 0.078) <= 0.03)
    out.append({"prediction": "where both bite the manager keeps c of the growth over cash short of the finish and perf of "
                              "it past it, to the dollar; both floating at 0-and-30 terminal keeps $43-48bn at the full rate, "
                              "$1.0-1.8bn over cash, and 80% and 50% within 3 points of -0.6% and -7.8% of it",
                "held": bool(ok),
                "measured": f"kept {k if k is None else round(k, 2)}bn, over cash {oc if oc is None else round(oc, 2)}bn, "
                            f"80% {mv.get('cumulative catch_up 80%')}, 50% {mv.get('cumulative catch_up 50%')}; keeps the slope "
                            + "; ".join(f"{short(cl)}/{a[:6]} {d['keeps_slope_of_growth_where_both_bite_and_keep']} of "
                                        f"{d['both_bite_and_keep']} (both bite {d['both_bite']})" for doc, cl, a, d in rows if doc == both)})
    # 5. the windows on the path and the 2% line
    w = v["windows"]
    tw, iw = v["flat_cash_window_counts"]["terminal"], v["flat_cash_window_counts"]["interim"]
    rows_w = [(cl, w.get(both, {}).get(cl, {}), w.get(line_only, {}).get(cl, {})) for cl in w.get(both, {})]
    term_ok = bool(rows_w) and all(0 <= c["terminal"]["count"] - b["terminal"]["count"] <= 3 for _, b, c in rows_w)
    int_ok = bool(rows_w) and all(cl in iw and abs(b["interim"]["count"] - iw[cl]) <= 2 for cl, b, _ in rows_w)
    clean = bool(rows_w) and all(b[t]["holds"] == 0 and b[t]["ties"] == 0 for _, b, _ in rows_w for t in ("terminal", "interim")) \
        and all(b["interim"]["both_bite"] == b["interim"]["count"] and b["interim"]["count"] > 0 for _, b, _ in rows_w)
    out.append({"prediction": "both floating: the terminal window is the cash path's within 3 cells and never bigger, the "
                              "interim window is section 24's 2, 8, 18 within 2, the identity holds in 0 cells of either, "
                              "nothing ties, and the interim test bites on both sides in every window cell",
                "held": bool(term_ok and int_ok and clean),
                "measured": "; ".join(f"{cl[-4:]}: terminal {b['terminal']['count']} (cash path {c['terminal']['count']}, flat 2% "
                                      f"and the rest {tw.get(cl)}), interim {b['interim']['count']} ({iw.get(cl)}), identity "
                                      f"{b['terminal']['holds']}/{b['interim']['holds']}, ties {b['terminal']['ties']}/"
                                      f"{b['interim']['ties']}, both bite {b['interim']['both_bite']}" for cl, b, c in rows_w)})
    # 6. the identity under the interim test on the compounding hurdle
    i = v["interim_identity"]
    mine = i.get(both, {}).get("cumulative", {})
    ctrl = i.get(escrow_only, {}).get("cumulative", {})
    ok = (mine and all(d["refund_identity_holds"] == d["decembers"]
                       and d["charged_decembers_returning_nothing"] == d["charged_decembers"]
                       and d["terminal_returns_nothing"] == d["charged_cells"]
                       and d["kept_under_the_cap_holds"] == d["charged_cells"] for d in mine.values())
          and ctrl and all(d["kept_under_the_cap_holds"] == 0 for d in ctrl.values()))
    out.append({"prediction": "compounding hurdle, both floating, interim test: a charged December returns nothing, each "
                              "refund is perf of the shortfall less (1 - perf) of the earlier refunds at the line, the "
                              "terminal test returns nothing, and the manager ends under the cap by (1 - perf) of the "
                              "refunds at the line less perf of a final shortfall - to the dollar in every charged cell "
                              "on both schedules; and 0 cells with the escrow on the path under the 2% line",
                "held": bool(ok),
                "measured": "; ".join(f"{a[:6]}: refunds {d['refund_identity_holds']} of {d['decembers']} Decembers "
                                      f"({d['uncharged_decembers_holding']} of {d['uncharged_decembers']} uncharged, "
                                      f"{d['decembers_returning_everything']} returning everything), charged Decembers "
                                      f"{d['charged_decembers_returning_nothing']} of {d['charged_decembers']}, terminal nothing "
                                      f"{d['terminal_returns_nothing']} of {d['charged_cells']}, under the cap "
                                      f"{d['kept_under_the_cap_holds']} of {d['charged_cells']}" for a, d in mine.items())
                            + "; control " + ", ".join(f"{a[:6]} refunds {d['refund_identity_holds']} of {d['decembers']}, "
                                                       f"under the cap {d['kept_under_the_cap_holds']} of {d['charged_cells']}"
                                                       for a, d in ctrl.items())})
    # 7. the stacked clause has no such identity
    st = {cl: dd for cl, dd in i.get(both, {}).items() if cl != "cumulative"}
    ok = (st and all(d["refund_identity_holds"] * 5 < d["decembers"] and d["kept_under_the_cap_holds"] == 0
                     for dd in st.values() for d in dd.values()))
    out.append({"prediction": "stacked clause, both floating, interim test: the December identity holds in under 20% of the "
                              "Decembers and the under-the-cap identity in 0 cells at every rate",
                "held": bool(ok),
                "measured": "; ".join(f"{cl[-4:]}/{a[:6]}: Decembers {d['refund_identity_holds']} of {d['decembers']} "
                                      f"({d['uncharged_decembers_holding']} of {d['uncharged_decembers']} uncharged), charged "
                                      f"Decembers returning nothing {d['charged_decembers_returning_nothing']} of "
                                      f"{d['charged_decembers']}, terminal nothing {d['terminal_returns_nothing']} of "
                                      f"{d['charged_cells']}, under the cap {d['kept_under_the_cap_holds']} of {d['charged_cells']}"
                                      for cl, dd in st.items() for a, d in dd.items())})
    # 8. the terminal window at 5% and 8% with the escrow earning
    lines = [d for d in ("flat 5%, escrow path", "flat 8%, escrow path") if d in w]
    rows_t = [(doc, cl, w[doc][cl]["terminal"], w[_cash_twin(doc)][cl]["terminal"]) for doc in lines for cl in w[doc]]
    full_ok = bool(rows_t) and all(abs(d["count"] - c["count"]) <= 1 and d["same_refunds_in_both"] == d["in_both"]
                                   for doc, cl, d, c in rows_t if cl == full)
    rate_ok = bool(rows_t) and all(abs(d["count"] - c["count"]) <= 3 and d["bites_0_and_30"] > c["bites_0_and_30"]
                                   and d["holds"] == 0 for doc, cl, d, c in rows_t if cl != full)
    out.append({"prediction": "terminal window at 5% and 8% with the escrow on the path: at the full rate it is section 23's "
                              "within one cell with the same refunds to the dollar in the cells in both; at 80% and 50% the "
                              "0-and-30 side bites in more cells than in cash, the count is within 3, and the (1 - c) "
                              "identity holds in 0",
                "held": bool(full_ok and rate_ok),
                "measured": "; ".join(f"{doc[5:7]}/{cl[-4:]}: {d['count']} cells (cash {c['count']}), in both {d['in_both']}, "
                                      f"same refunds {d['same_refunds_in_both']}, 0-and-30 bites {d['bites_0_and_30']} "
                                      f"(cash {c['bites_0_and_30']}), identity {d['holds']}, ties {d['ties']}"
                                      for doc, cl, d, c in rows_t)})
    # 9. the interim window at 5% and 8% with the escrow earning
    rows_i = [(doc, cl, w[doc][cl]["interim"], w[_cash_twin(doc)][cl]["interim"]) for doc in lines for cl in w[doc]]
    full_ok = bool(rows_i) and all(d["net_is_cash_net_less_growth"] == d["in_both"] and d["same_refunds_in_both"] == d["in_both"]
                                   for doc, cl, d, c in rows_i if cl == full)
    rate_ok = bool(rows_i) and all(d["net_between_cash_less_growth_and_cash"] == d["in_both"]
                                   for doc, cl, d, c in rows_i if cl != full)
    count_ok = bool(rows_i) and all(abs(d["count"] - c["count"]) <= 2 and d["both_bite"] == d["count"] for doc, cl, d, c in rows_i)
    out.append({"prediction": "interim window at 5% and 8% with the escrow on the path: at the full rate the refunds are "
                              "cash's and the investor's net is the cash net less the growth, to the dollar, in every window "
                              "cell on both schedules; at 80% and 50% the net is between the cash net less the growth and the "
                              "cash net in every one; the window is cash's within 2 and the test bites on both sides in all",
                "held": bool(full_ok and rate_ok and count_ok),
                "measured": "; ".join(f"{doc[5:7]}/{cl[-4:]}: {d['count']} cells (cash {c['count']}), in both {d['in_both']}, "
                                      f"same refunds {d['same_refunds_in_both']}, net = cash - growth {d['net_is_cash_net_less_growth']}, "
                                      f"between {d['net_between_cash_less_growth_and_cash']}, under cash {d['net_under_cash']}, "
                                      f"both bite {d['both_bite']}, identity {d['holds']}, ties {d['ties']}"
                                      for doc, cl, d, c in rows_i)})
    return out


def print_stacked_escrow(cells: list[dict], verdicts: dict) -> None:
    v = verdicts
    both, line_only, escrow_only, flat = "path, escrow path", "path, cash", "flat 2%, escrow path", "flat 2%, cash"
    aums = sorted({c["aum"] for c in cells})
    rates = sorted({c["participation"] for c in cells})
    mid = rates[len(rates) // 2]
    cell = {(c["document"], c["clause"], c["arm"], c["aum"], c["participation"]): c for c in cells}
    print(f"\n25. THE STACKED CLAUSE WITH THE ESCROW ON ITS OWN PATH, AND THE IDENTITY UNDER THE INTERIM TEST"
          f"   at {mid:.0%} participation")
    print("\n   reproduced to the dollar: " + "; ".join(f"{k} {d['same_to_the_dollar']} of {d['checked']}"
                                                       for k, d in v["reproduced"].items()))
    for clause in v["clauses"]:
        print(f"\n   {clause} - charged / escrow / cap / returned, $m, 0-and-30 terminal, at {mid:.0%}, path with the "
              "escrow on it beside the path in cash:")
        print(f"{'AUM':>9} {'path, cash: chg/cap/back':>30} {'path, escrow path: chg/escrow/cap/back':>42}   charged in   ended under the line")
        for aum in aums:
            t = cell.get((line_only, clause, "0-and-30, terminal", aum, mid))
            c = cell.get((both, clause, "0-and-30, terminal", aum, mid))
            if t is None or c is None:
                continue
            short = c.get("end_under_the_compounding_line")
            print(f"{aum / 1e9:>7.1f}bn {t['incentive_paid'] / 1e6:>10,.1f}/{t['lifetime_cap'] / 1e6:<9,.1f}/{t['clawback'] / 1e6:<8,.1f} "
                  f"{c['incentive_paid'] / 1e6:>10,.1f}/{c['escrow_value'] / 1e6:<9,.1f}/{c['lifetime_cap'] / 1e6:<9,.1f}/{c['clawback'] / 1e6:<8,.1f}"
                  f"   {' '.join(c['charged_years']):<24} {'' if short is None else f'{short / 1e6:,.1f}m'}")
        print("   across the surface, charged / kept / returned $bn (bites/charged):")
        for doc in v["documents"]:
            print(f"   {doc:>22} " + "  ".join(
                f"{a[:6]} {v['charged_bn'][doc][clause][a]:.2f}/{v['kept_bn'][doc][clause][a]:.2f}/"
                f"{v['returned_bn'][doc][clause][a]:.2f} ({v['bites'][doc][clause][a][0]}/{v['bites'][doc][clause][a][1]})"
                for a in ("0-and-30, terminal", "2-and-20, terminal", "0-and-30, interim", "2-and-20, interim")))
        for doc, dd in v["escrow_against_the_cap"].items():
            for a, d in dd.get(clause, {}).items():
                print(f"   escrow against the cap, {doc}, {a}: {d}")
    print(f"\n   the $10bn fund at 20%, path with the escrow on it, 0-and-30 terminal: {v['the_10bn_fund_at_20pct']}")
    print(f"   kept over cash, $bn: {v['kept_over_cash_bn']}")
    print(f"   kept at 80% and 50% over the full rate: {v['kept_over_the_full_rate']}")
    print("\n   The windows - both schedules over the line and short of the finish - count (cash twin's), identity, both "
          "bite, ties, 0-and-30 bites; the escrow document against its twin in the cells in both; flat-cash counts from "
          "sections 23 and 24 in brackets:")
    for doc, dd in v["windows"].items():
        for cl, tt in dd.items():
            print(f"   {doc:>22} {cl:>26}: " + "; ".join(
                f"{t} {w['count']} ({w.get('cash_count', '-')}) [{v['flat_cash_window_counts'][t].get(cl)}], {w['holds']}, "
                f"{w['both_bite']}, {w['ties']}, {w['bites_0_and_30']}"
                + (f", in both {w['in_both']}: same refunds {w['same_refunds_in_both']}, net = cash - growth "
                   f"{w['net_is_cash_net_less_growth']}, between {w['net_between_cash_less_growth_and_cash']}"
                   if "in_both" in w else "") for t, w in tt.items()))
    print("\n   The interim test December by December, compounding hurdle and stacked clause, the escrow on the path:")
    for doc, dd in v["interim_identity"].items():
        for cl, aa in dd.items():
            for a, d in aa.items():
                print(f"   {doc:>22} {cl:>26} {a:>18}: {d}")
    print("\n   Predictions:")
    for pr in v["predictions"]:
        print(f"   {'held' if pr['held'] else 'FAILED':>6}  {pr['prediction']}: {pr['measured']}")


# ---------- reporting ----------

def print_cost_curves(rows: list[dict], cross: float | None, price: float,
                      volume: float, depth_frac: float) -> None:
    print(f"\n1. COST PER SHARE, THREE MODELS   {SYMBOL} at ${price:,.0f}, "
          f"{volume / 1e6:.0f}M shares a day")
    print(f"   book: {int(depth_frac * volume):,} shares resting at every "
          f"penny ({depth_frac:.2%} of the day)")
    print(f"\n{'order (% of day)':>17} {'shares':>12} {'flat 2bp':>9} "
          f"{'sqrt law':>9} {'the book':>9} {'levels':>7} {'filled':>8}")
    for r in rows:
        print(f"{r['size_frac']:>16.2%} {r['shares']:>12,} "
              f"{r['flat_bps']:>8.2f}  {r['sqrt_bps']:>8.2f}  "
              f"{r['book_bps']:>8.2f}  {r['levels_walked']:>7,} "
              f"{r['filled_frac']:>7.0%}")
    if cross is None:
        print("\n   The book is cheaper at every size tested.")
    else:
        print("\n   Crossover: the book starts costing more than a flat 2 bps "
              f"at {cross:.2%} of a day's volume")
        print(f"   ({int(cross * volume):,} shares, about "
              f"${cross * volume * price / 1e6:,.0f}M of {SYMBOL}).")


def print_crossover_by_shape(rows: list[dict], price: float,
                             volume: float) -> None:
    """The correction the depth profile makes to section 1's headline number."""
    print("\n1b. WHAT SHAPING THE BOOK DOES TO THAT CROSSOVER")
    print("    shape 0 is the flat book this handler shipped with. Total "
          "resting size is")
    print("    identical down the column - only its distribution changes.")
    print(f"\n{'shape':>7} {'at the touch':>14} {'crossover':>11} "
          f"{'shares':>12} {'notional':>11}")
    for r in rows:
        if r["crossover_frac"] is None:
            print(f"{r['shape']:>7.2f} {r['touch_shares']:>14,} "
                  f"{'never':>11} {'-':>12} {'-':>11}")
            continue
        print(f"{r['shape']:>7.2f} {r['touch_shares']:>14,} "
              f"{r['crossover_frac']:>10.2%} {r['crossover_shares']:>12,} "
              f"{r['crossover_notional'] / 1e6:>10,.0f}M")

    flat = next((r for r in rows if r["shape"] == 0.0), None)
    shaped = next((r for r in rows if r["shape"] == SHAPE), None)
    if flat and shaped and flat["crossover_frac"] and shaped["crossover_frac"]:
        ratio = flat["crossover_frac"] / shaped["crossover_frac"]
        print(f"\n    At the shipped default of {SHAPE}, the crossover arrives "
              f"{ratio:.1f}x sooner than")
        print("    the flat book said it would. Capacity is untouched - the "
              "book holds the same")
        print(f"    {shaped['capacity_shares']:,} shares either way - so this "
              "is purely the cost of")
        print("    reaching past a thinner touch.")


def print_crossover_by_decay(rows: list[dict], price: float,
                             volume: float) -> None:
    print(f"\n1d. AND WHERE THE FAR BOOK EMPTIES OUT   (shape {SHAPE}, "
          "total size held fixed)")
    print("    The ramp's heaviest level is its furthest. Letting the profile "
          "decay past a peak:")
    fracs = list(rows[0]["cost_bps"])
    print(f"\n{'decay':>7} {'peak lvl':>9} {'touch':>7} {'half depth':>11} "
          f"{'lvl 200':>8}" + "".join(f"{f'{float(x):.2%}':>9}" for x in fracs)
          + f" {'crossover':>11}")
    for r in rows:
        label = "none" if r["decay"] is None else f"{r['decay']:.0f}"
        cross = ("never" if r["crossover_frac"] is None
                 else f"{r['crossover_frac']:.2%}")
        print(f"{label:>7} {r['peak_level']:>9} {r['touch_multiple']:>6.2f}x "
              f"{r['half_depth_level']:>11} {r['far_level_multiple']:>7.3f}x"
              + "".join(f"{r['cost_bps'][x]:>9.2f}" for x in fracs)
              + f" {cross:>11}")
    print("    (cost in bps per share by order size as a share of the day; "
          "touch and lvl 200 as multiples of the flat per-level size)")
    lo = min(r["crossover_frac"] for r in rows if r["crossover_frac"])
    hi = max(r["crossover_frac"] for r in rows if r["crossover_frac"])
    print(f"\n    The crossover runs from {lo:.2%} to {hi:.2%} of a day's "
          f"volume - ${lo * volume * price / 1e6:,.0f}M to "
          f"${hi * volume * price / 1e6:,.0f}M of SPY -")
    print(f"    on a parameter nothing here observes. That {hi / lo:.0f}x "
          "range is the error bar on the headline,")
    print("    and the reason the handler ships the ramp: it is the dearest "
          "book of the family, so")
    print("    the one number it cannot do is flatter the strategy.")


def print_vol_elasticity(study: dict) -> None:
    """Section 1b was about where the depth sits. This is about when."""
    rows = study["rows"]
    flat = next((r for r in rows if r["elasticity"] == 0.0), None)
    shipped = next((r for r in rows if r["elasticity"] == VOL_ELASTICITY), None)

    print("\n1c. AND IT IS NOT THE SAME DEPTH EVERY DAY   "
          f"(at ${study['aum'] / 1e9:.0f}bn)")
    print("    Resting size scales as (typical vol / current vol) ** "
          "elasticity, measured on a")
    print(f"    {study['vol_window']}-bar window against an expanding median "
          "of itself. 0 is the constant book.")
    print(f"\n{'elasticity':>11} {'depth met':>10} {'cost/share':>11} "
          f"{'sharpe':>8} {'return':>9} {'levels':>8}")
    for r in rows:
        met = "-" if np.isnan(r["multiplier"]) else f"{r['multiplier']:.2f}x"
        print(f"{r['elasticity']:>11.2f} {met:>10} {r['cost_bps']:>10.2f}  "
              f"{r['sharpe']:>8.2f} {r['total_return']:>9.2%} "
              f"{r['mean_levels_walked']:>8.1f}")

    if shipped is None or np.isnan(shipped["multiplier"]):
        return

    print("\n    Across every bar in the sample the multiplier averages "
          f"{study['unconditional_multiplier']:.2f}, so")
    print("    the book has not been made thinner overall. On the bars this "
          "strategy chose to")
    print(f"    trade it averages {shipped['multiplier']:.2f}. Its fills land "
          f"at the {shipped['vol_percentile'] * 100:.0f}th percentile of")
    print("    realized volatility, not the 50th, because a moving-average "
          "crossover fires after")
    print("    a trend breaks and a trend breaking IS a volatility event. "
          "The signal is")
    print("    correlated with illiquidity by construction.")

    matched = study.get("level_matched")
    if matched and flat:
        total = shipped["cost_bps"] - flat["cost_bps"]
        level = matched["cost_bps"] - flat["cost_bps"]
        if total > 0:
            print(f"\n    Splitting that {total:+.2f} bps a share. A constant "
                  "book held at the same")
            print(f"    {matched['matched_to']:.2f}x - thinner every day, but "
                  "never thinner on the days that")
            print(f"    matter - costs {level:+.2f} bps. So {level / total:.0%} "
                  "of the extra cost is nothing")
            print("    but WHEN this strategy trades, and the remaining "
                  f"{1 - level / total:.0%} is the convexity")
            print("    of cost in depth: the level of the co-movement matters "
                  f"{level / (total - level):.0f}x more than")
            print("    the spread around it.")


def print_capacity(rows: list[dict]) -> None:
    base = rows[0]
    print("\n2. THE SAME CAPACITY LADDER UNDER BOTH MODELS")
    print(f"   baseline, no liquidity limit: Sharpe {base['sharpe']:.2f}")
    print(f"\n{'AUM':>8} {'days of vol':>12} {'deployed':>9} "
          f"{'sqrt sharpe':>12} {'book sharpe':>12} {'gap':>7} {'levels':>7}")
    for r in rows[1:]:
        gap = r["book"]["sharpe"] - r["sqrt"]["sharpe"]
        flag = "" if r["book_deployed"] >= 0.90 else "   <- mostly cash"
        print(f"{r['aum'] / 1e9:>7.1f}B {r['position_in_days']:>12.2f} "
              f"{r['book_deployed']:>9.0%} "
              f"{r['sqrt']['sharpe']:>12.2f} {r['book']['sharpe']:>12.2f} "
              f"{gap:>+7.2f} {r['mean_levels_walked']:>7.1f}{flag}")


def print_depth_sweep(rows: list[dict], aum: float) -> None:
    print(f"\n3. HOW MUCH OF THAT IS THE FREE PARAMETER   (at ${aum / 1e9:.0f}bn)")
    print(f"\n{'depth_frac':>11} {'shares a penny':>15} {'sharpe':>8} "
          f"{'return':>9} {'levels walked':>14} {'stranded':>11}")
    for r in rows:
        print(f"{r['depth_frac']:>11.4f} {r['shares_at_touch']:>15,} "
              f"{r['sharpe']:>8.2f} {r['total_return']:>9.2%} "
              f"{r['mean_levels_walked']:>14.1f} {r['stranded'] / 1e9:>10.2f}B")


def print_fees(bill: dict) -> None:
    free, paid = bill["no fees"], bill["maker-taker"]
    print("\n4. THE VENUE'S CUT   every order is a taker, so 30 mils on all of it")
    print(f"   Sharpe {free['sharpe']:.2f} with no fees, "
          f"{paid['sharpe']:.2f} on maker-taker "
          f"({paid['sharpe'] - free['sharpe']:+.2f})")
    print(f"   Total taker fees paid: ${-paid['fee_paid'] / 1e6:,.1f}M")


def print_memory_sweep(rows: list[dict], closes: dict) -> None:
    print("\n5. WHAT THE BOOK REMEMBERS   the sliced order, charged for its "
          "own earlier slices")
    print(f"\n{'aum':>6} {'persist':>8} {'recovery':>9} {'sharpe':>7} "
          f"{'sqrt':>6} {'return':>8} {'cost':>7} {'carried':>8} "
          f"{'max carried':>12} {'slices':>7} {'deployed':>9}")
    for r in rows:
        rec = "never" if r["recovery"] is None else f"{r['recovery']:.0f} bars"
        print(f"{r['aum'] / 1e9:>5.0f}B {r['persistence']:>8.2f} {rec:>9} "
              f"{r['sharpe']:>7.2f} {r['sqrt_sharpe']:>6.2f} "
              f"{r['total_return']:>8.1%} {r['cost_bps']:>6.1f}bp "
              f"{r['carried_bps']:>7.1f}bp {r['max_carried_bps']:>11.1f}bp "
              f"{r['slices']:>7} {r['deployed']:>9.0%}")
    for key, p in closes.items():
        aum, recovery = key.split("/")
        where = ("with permanent impact" if recovery == "never"
                 else f"with a {recovery}-bar half-life")
        if p is None:
            print(f"   ${float(aum) / 1e9:.0f}bn {where}: no persistence "
                  "brings the book down to the square-root model.")
        else:
            print(f"   ${float(aum) / 1e9:.0f}bn {where}: at or below the "
                  f"square-root model from persistence {p:.2f}.")


def _load_previous(path: str = OUT) -> dict:
    """What the last run wrote, so that one section can be re-run on its own."""
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return {}


def _same_tape(previous: dict, header: dict) -> bool:
    """Whether a --section run is adding to results computed on the same bars.

    Symbol, dates and bar count have to match exactly. The medians only have
    to match to a basis point: yfinance's adjusted closes move at the fifth
    decimal between downloads as it re-rounds the dividend adjustment, and
    that is not a different tape, it is the same one printed again.
    """
    for key in ("symbol", "start", "end", "bars"):
        if previous.get(key) != header[key]:
            return False
    for key in ("median_price", "median_volume"):
        old = previous.get(key)
        if old is None or abs(old - header[key]) > 1e-4 * abs(header[key]):
            return False
    return True


def _sections(prices, opens, volumes, quick: bool) -> dict:
    """The study as a numbered table of sections.

    Each is a function from `have` - everything this run has computed so
    far, falling back to what the last run wrote to results/fill_realism.json
    - to the keys it adds. The numbers match the printout and RESULTS.md.
    Sections 8 and 9 print their rows beside section 7's and 8's, which is
    why they read those from `have` rather than recomputing them: run on its
    own, section 9 is printed against the section 8 that is on disk, and
    says so if there is none.
    """
    aums = AUMS[:3] if quick else AUMS
    depths = DEPTH_FRACS[:3] if quick else DEPTH_FRACS
    price = float(prices.iloc[:, 0].median())
    volume = float(volumes.iloc[:, 0].median())

    def need(have, key, section):
        if key not in have:
            raise SystemExit(f"section {section} must be in {OUT} first: "
                             f"run `python fill_realism.py --section {section}`")
        return have[key]

    def s1(have):
        curves = cost_curves(price, volume)
        cross = crossover(curves)
        print_cost_curves(curves, cross, price, volume, 0.002)
        by_shape = crossover_by_shape(price, volume)
        print_crossover_by_shape(by_shape, price, volume)
        by_decay = crossover_by_decay(price, volume)
        print_crossover_by_decay(by_decay, price, volume)
        vol_study = vol_elasticity_study(prices, opens, volumes)
        print_vol_elasticity(vol_study)
        return {"cost_curves": curves, "crossover": cross, "shape": SHAPE,
                "crossover_by_shape": by_shape, "crossover_by_decay": by_decay,
                "vol_elasticity": VOL_ELASTICITY, "vol_elasticity_study": vol_study}

    def s2(have):
        cap = capacity_under_both(prices, opens, volumes, aums=aums)
        print_capacity(cap)
        readable = interpretable_to(cap, "book")
        print("\n   Both Sharpe columns are only readable up to "
              f"${readable / 1e9:.1f}bn, where 90% of the book still reaches the "
              "market.\n   Above that the rising Sharpe is idle cash, not "
              "capacity - see interpretable_to().")
        return {"capacity": cap}

    def s3(have):
        sweep = depth_sweep(prices, opens, volumes, aum=5e9, depth_fracs=depths)
        print_depth_sweep(sweep, 5e9)
        return {"depth_sweep": sweep}

    def s4(have):
        bill = fee_bill(prices, opens, volumes)
        print_fees(bill)
        return {"fees": bill}

    def s5(have):
        memory = memory_sweep(prices, opens, volumes,
                              aums=(1e9, 5e9) if not quick else (5e9,))
        closes = memory_closes_the_gap(memory)
        print_memory_sweep(memory, closes)
        return {"persistence": PERSISTENCE, "recovery": RECOVERY,
                "memory_sweep": memory, "memory_closes_the_gap": closes}

    def s6(have):
        metaorders = metaorder_curves(price, volume)
        exponents = exponents_by_setting(metaorders)
        nearest = closest_to_square_root(exponents)
        print_metaorders(metaorders, exponents, nearest)
        return {"metaorders": metaorders, "impact_exponents": exponents,
                "closest_to_square_root": nearest}

    def s7(have):
        formula = formula_curves(price, volume)
        formula_exp = formula_exponents(formula)
        ladder = law_ladder(prices, opens, volumes, aums=aums)
        print_law_ladder(ladder, formula_exp, formula)
        return {"law_coef": LAW_COEF, "formula_curves": formula,
                "formula_exponents": formula_exp, "law_ladder": ladder}

    def s8(have):
        sized = sized_ladder(prices, opens, volumes, aums=aums)
        patience = fill_days_sweep(prices, opens, volumes,
                                   days=FILL_DAYS_SWEEP if not quick else (1, 5, None))
        baseline = time_in_market(prices, opens)
        print_sized_ladder(sized, patience, need(have, "law_ladder", 7), baseline, FILL_DAYS)
        return {"fill_days": FILL_DAYS, "time_in_market": baseline,
                "sized_ladder": sized, "fill_days_sweep": patience}

    def s9(have):
        trimmed = trimmed_ladder(prices, opens, volumes, aums=aums)
        ls_free = long_short_ladder(prices, opens, volumes, aums=aums, fill_days=None)
        ls_capped = long_short_ladder(prices, opens, volumes, aums=aums)
        ls_baseline = time_in_market(prices, opens, strategy=MovingAverageCrossLongShortStrategy)
        print_exit_and_flip(trimmed, need(have, "sized_ladder", 8), ls_free, ls_capped,
                            need(have, "time_in_market", 8), ls_baseline, FILL_DAYS)
        return {"trimmed_ladder": trimmed, "ls_borrow_bps": LS_BORROW_BPS,
                "long_short_free": ls_free, "long_short_capped": ls_capped,
                "long_short_time_in_market": ls_baseline}

    def s10(have):
        rates = participation_sweep(prices, opens, volumes,
                                    rates=PARTICIPATION_SWEEP if not quick else (0.05, 0.10, 0.20))
        boot = trim_bootstrap(prices, opens, volumes)
        print_participation(rates, boot, 2e10, FILL_DAYS)
        return {"participation_sweep": rates, "trim_bootstrap": boot}

    def s11(have):
        surface = capacity_surface(prices, opens, volumes,
                                   aums=SURFACE_AUMS if not quick else SURFACE_AUMS[::2],
                                   rates=PARTICIPATION_SWEEP if not quick else (0.05, 0.10, 0.20))
        knees = surface_knees(surface)
        print_surface(surface, knees, FILL_DAYS)
        return {"surface_aums": list(SURFACE_AUMS), "capacity_surface": surface,
                "surface_knees": knees}

    def s12(have):
        cells = fee_economics(need(have, "capacity_surface", 11), have["bars"])
        alignment = fee_alignment(cells, need(have, "surface_knees", 11))
        by_aum = rate_alignment(cells)
        print_fee_surface(cells, alignment, by_aum)
        return {"mgmt_fee": MGMT_FEE, "perf_fee": PERF_FEE, "fee_surface": cells,
                "fee_alignment": alignment, "rate_alignment": by_aum}

    def s13(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 13`")
        cells = crystallized_surface(surface, need(have, "fee_surface", 12))
        alignment = crystallized_alignment(cells, need(have, "surface_knees", 11))
        print_crystallized(cells, alignment)
        return {"crystallized_surface": cells, "crystallized_alignment": alignment}

    def s14(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 13 --section 14`")
        cells = self_financed_surface(surface, need(have, "surface_knees", 11),
                                      need(have, "crystallized_surface", 13))
        print_self_financed(cells)
        return {"self_financed_surface": cells}

    def s15(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 15`")
        cells = fee_schedule_sweep(surface, need(have, "surface_knees", 11))
        comparison = schedule_comparison(cells)
        print_fee_schedules(cells, comparison)
        return {"fee_schedules": [list(s) for s in FEE_SCHEDULES],
                "fee_schedule_sweep": cells, "fee_schedule_comparison": comparison}

    def s16(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 16`")
        cells = hurdle_sweep(surface, need(have, "surface_knees", 11))
        verdicts = hurdle_verdicts(cells)
        comparison = hurdle_comparison(cells)
        print_hurdles(cells, verdicts, comparison)
        return {"hurdles": list(HURDLES), "hurdle_forms": list(HURDLE_FORMS),
                "hurdle_sweep": cells, "hurdle_verdicts": verdicts,
                "hurdle_comparison": comparison}

    def s17(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 17`")
        cells = hurdle_variant_sweep(surface, need(have, "surface_knees", 11))
        verdicts = hurdle_variant_verdicts(cells)
        print_hurdle_variants(cells, verdicts)
        return {"hurdle_variants": list(HURDLE_VARIANTS), "hurdle_variant_sweep": cells,
                "hurdle_variant_verdicts": verdicts}

    def s18(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 18`")
        cells = stacked_sweep(surface, need(have, "surface_knees", 11))
        verdicts = stacked_verdicts(cells)
        print_stacked(cells, verdicts)
        return {"stacked_variants": list(STACKED_VARIANTS), "stacked_sweep": cells,
                "stacked_verdicts": verdicts}

    def s19(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 19`")
        cells = waterfall_sweep(surface, need(have, "surface_knees", 11))
        verdicts = waterfall_verdicts(cells, have.get("stacked_sweep"))
        print_waterfall(cells, verdicts)
        return {"waterfall_arms": {k: list(v) for k, v in WATERFALL_ARMS.items()},
                "waterfall_sweep": cells, "waterfall_verdicts": verdicts}

    def s20(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 20`")
        knees = need(have, "surface_knees", 11)
        cells = signing_sweep(surface, knees)
        plain = signing_comparison(cells, "0-and-30, plain")
        # each clawed two-and-twenty arm against zero-and-thirty with the
        # same clawback in its document
        matched = [c for a in ("none", "terminal", "interim")
                   for c in signing_comparison(cells, f"0-and-30, {a}") if c["arm"].endswith(a)]
        escrows = escrow_sweep(surface, knees)
        verdicts = signing_verdicts(cells, plain, matched, escrows)
        print_signing(cells, plain, matched, escrows, verdicts)
        return {"signing_arms": {k: list(v) for k, v in SIGNING_ARMS.items()},
                "signing_sweep": cells, "signing_comparison": plain + matched,
                "escrow_arms": {k: list(v) for k, v in ESCROW_ARMS.items()},
                "escrow_sweep": escrows, "signing_verdicts": verdicts}

    def s21(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 21`")
        knees = need(have, "surface_knees", 11)
        flat = need(have, "escrow_sweep", 20)
        cells = clause_signing_sweep(surface, knees)
        # each clause is its own grid of seven arms, scored the way section
        # 20 scored its one
        plain, matched = [], []
        for clause in SIGNING_CLAUSES:
            these = [c for c in cells if c["clause"] == clause]
            plain += [{**c, "clause": clause} for c in signing_comparison(these, "0-and-30, plain")]
            matched += [{**c, "clause": clause} for a in ("none", "terminal", "interim")
                        for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
        path = escrow_sweep(surface, knees, arms=ESCROW_PATH_ARMS)
        verdicts = clause_signing_verdicts(cells, plain, matched, path, flat)
        print_clause_signing(cells, path, flat, verdicts)
        return {"signing_clauses": list(SIGNING_CLAUSES), "clause_signing_sweep": cells,
                "clause_signing_comparison": plain + matched,
                "fed_funds_by_year": dict(FED_FUNDS_BY_YEAR), "escrow_path_sweep": path,
                "clause_signing_verdicts": verdicts}

    def s22(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 22`")
        knees = need(have, "surface_knees", 11)
        full = need(have, "clause_signing_sweep", 21)
        full_matched = [c for c in need(have, "clause_signing_comparison", 21) if c["against"] != "0-and-30, plain"]
        cells = catch_up_rate_sweep(surface, knees)
        plain, matched = [], []
        for clause in CATCH_UP_RATE_CLAUSES:
            these = [c for c in cells if c["clause"] == clause]
            plain += [{**c, "clause": clause} for c in signing_comparison(these, "0-and-30, plain")]
            matched += [{**c, "clause": clause} for a in ("none", "terminal", "interim")
                        for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
        for c in plain + matched:
            c["tie_to_the_dollar"] = abs(c["investor_net_over_base"]) < 1.0
        escrows = clause_escrow_sweep(surface, knees)
        verdicts = catch_up_rate_verdicts(cells, plain, matched, escrows, full, full_matched)
        print_catch_up_rates(cells, escrows, verdicts)
        # the file keeps each cell's totals, not its path, and not the rows
        # section 21 already has (the plain arm, the cash escrow); the
        # comparison against plain zero-and-thirty is in the verdicts as
        # counts. The sweeps are arithmetic on section 11 and re-run in
        # seconds
        return {"catch_up_rate_clauses": list(CATCH_UP_RATE_CLAUSES),
                "catch_up_rate_sweep": [_slim(c) for c in cells if c["arm"] != "0-and-30, plain"],
                "catch_up_rate_comparison": [_slim(c, COMPARISON_KEYS) for c in matched],
                "clause_escrow_arms": {k: [v[0], "path" if isinstance(v[1], dict) else v[1]]
                                       for k, v in CLAUSE_ESCROW_ARMS.items()},
                "clause_escrow_sweep": [_slim(c) for c in escrows if c["arm"] != "cash"],
                "catch_up_rate_verdicts": verdicts}

    def s23(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 23`")
        knees = need(have, "surface_knees", 11)
        yearly_verdicts = need(have, "catch_up_rate_verdicts", 22)
        section_18 = need(have, "stacked_sweep", 18)
        flat_rows = need(have, "signing_sweep", 20) + need(have, "clause_signing_sweep", 21)
        stacked = stacked_rate_sweep(surface, knees)
        plain, matched = [], []
        for clause in STACKED_RATE_CLAUSES:
            these = [c for c in stacked if c["clause"] == clause]
            plain += [{**c, "clause": clause} for c in signing_comparison(these, "0-and-30, plain")]
            matched += [{**c, "clause": clause} for a in ("none", "terminal", "interim")
                        for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
        floating = floating_hurdle_sweep(surface, knees)
        f_matched = []
        for line in HURDLE_LINES:
            for clause in FLOATING_CLAUSES:
                these = [c for c in floating if c["line"] == line and c["clause"] == clause]
                f_matched += [{**c, "clause": clause, "line": line} for a in ("none", "terminal", "interim")
                              for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
        for c in plain + matched + f_matched:
            c["tie_to_the_dollar"] = abs(c["investor_net_over_base"]) < 1.0
        verdicts = stacked_floating_verdicts(stacked, plain, matched, floating, f_matched,
                                             yearly_verdicts, section_18, flat_rows)
        print_stacked_floating(stacked, floating, verdicts)
        # totals per cell, as section 22 files them; the flat 2% rows are
        # sections 20's and 21's and are not filed twice, and the plain
        # arm is section 20's
        return {"stacked_rate_clauses": list(STACKED_RATE_CLAUSES),
                "stacked_rate_sweep": [_slim(c) for c in stacked if c["arm"] != "0-and-30, plain"],
                "stacked_rate_comparison": [_slim(c, COMPARISON_KEYS) for c in matched],
                "hurdle_lines": {k: ("path" if isinstance(v, dict) else v) for k, v in HURDLE_LINES.items()},
                "floating_clauses": list(FLOATING_CLAUSES),
                "floating_hurdle_sweep": [_slim(c, FLOATING_KEYS) for c in floating
                                          if c["arm"] != "0-and-30, plain" and c["line"] != "flat 2%"],
                "floating_hurdle_comparison": [_slim(c, COMPARISON_KEYS + ("line",)) for c in f_matched
                                               if c["line"] != "flat 2%"],
                "stacked_floating_verdicts": verdicts}

    def s24(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 24`")
        knees = need(have, "surface_knees", 11)
        flat_rows = need(have, "signing_sweep", 20) + need(have, "clause_signing_sweep", 21)
        escrow_path_rows = need(have, "escrow_path_sweep", 21) + need(have, "clause_escrow_sweep", 22)
        section_23 = need(have, "floating_hurdle_sweep", 23)
        documents = floating_escrow_sweep(surface, knees)
        permuted = permuted_line_sweep(surface, knees)
        # the window under the interim test, from the rows sections 21-23
        # filed: the yearly catch-up at each rate and the stacked clause at
        # each rate
        yearly = need(have, "clause_signing_sweep", 21) + need(have, "catch_up_rate_sweep", 22)
        stacked = need(have, "stacked_rate_sweep", 23)
        interim = {clause: interim_window(yearly, clause) for clause in ("catch_up 100%", "catch_up 80%", "catch_up 50%")}
        interim.update({clause: interim_window(stacked, clause) for clause in STACKED_RATE_CLAUSES})
        terminal = {clause: d["count"] for clause, d in need(have, "catch_up_rate_verdicts", 22)["window"].items()}
        terminal.update({clause: d["count"] for clause, d in need(have, "stacked_floating_verdicts", 23)["window"].items()})
        verdicts = floating_escrow_verdicts(documents, permuted, section_23, escrow_path_rows, flat_rows,
                                            interim, terminal)
        print_floating_escrow(documents, permuted, verdicts)
        # the file keeps the arms the escrow touches on the two documents it
        # does not have (the no-test arms are section 23's rows to the
        # dollar, checked above), the permutations with the escrow in cash,
        # and the escrow-on-the-path arms as totals in the verdicts
        return {"floating_documents": {k: ["path" if isinstance(h, dict) else h, e, "path" if isinstance(r, dict) else r]
                                       for k, (h, e, r) in FLOATING_DOCUMENTS.items()},
                "floating_escrow_sweep": [_slim(c, DOCUMENT_KEYS) for c in documents
                                          if c["document"] in ("path, escrow path", "flat 2%, escrow path")
                                          and c["clawback_clause"]],
                "permuted_paths": permuted_paths(),
                "permuted_line_sweep": [_slim(c, PERMUTATION_KEYS) for c in permuted if c["escrow"] == "cash"],
                "floating_escrow_verdicts": verdicts}

    def s25(have):
        surface = need(have, "capacity_surface", 11)
        if not all("year_ends" in r for r in surface):
            raise SystemExit("section 11 in the results file predates the yearly curve: "
                             "run `python fill_realism.py --section 11 --section 25`")
        knees = need(have, "surface_knees", 11)
        flat_rows = need(have, "signing_sweep", 20) + need(have, "clause_signing_sweep", 21)
        section_23 = need(have, "stacked_rate_sweep", 23)
        section_23_path = need(have, "floating_hurdle_sweep", 23)
        section_24 = need(have, "floating_escrow_sweep", 24)
        terminal_windows = {clause: d["count"] for clause, d in need(have, "stacked_floating_verdicts", 23)["window"].items()}
        interim_windows = {clause: d["count"] for clause, d in need(have, "floating_escrow_verdicts", 24)["interim_window"].items()
                           if clause in STACKED_RATE_CLAUSES}
        cells = stacked_escrow_sweep(surface, knees)
        verdicts = stacked_escrow_verdicts(cells, section_23, section_24, section_23_path, flat_rows,
                                           terminal_windows, interim_windows)
        print_stacked_escrow(cells, verdicts)
        # the file keeps the stacked clause on the five documents it did not
        # have - the flat lines in cash are section 23's, checked above, and
        # the no-test arms of the escrow documents are their cash twins' -
        # and the compounding hurdle's interim arms on the escrow documents
        # with the December-by-December reading, which section 24's rows do
        # not carry; the plain arm is section 20's
        return {"stacked_document_clauses": list(STACKED_DOCUMENT_CLAUSES),
                "stacked_documents": {k: ["path" if isinstance(h, dict) else h, e, "path" if isinstance(r, dict) else r]
                                      for k, (h, e, r) in STACKED_DOCUMENTS.items()},
                "stacked_escrow_sweep": [_slim(c, STACKED_ESCROW_KEYS) for c in cells
                                         if c["arm"] != "0-and-30, plain" and (
                                             (c["clause"] != "cumulative" and c["document"] == "path, cash")
                                             or (c["clause"] != "cumulative" and c["document"].endswith("escrow path")
                                                 and c["clawback_clause"])
                                             or (c["clause"] == "cumulative" and "refunds" in c))],
                "stacked_escrow_verdicts": verdicts}

    return {1: s1, 2: s2, 3: s3, 4: s4, 5: s5, 6: s6, 7: s7, 8: s8, 9: s9, 10: s10, 11: s11,
            12: s12, 13: s13, 14: s14, 15: s15, 16: s16, 17: s17, 18: s18, 19: s19, 20: s20,
            21: s21, 22: s22, 23: s23, 24: s24, 25: s25}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true",
                        help="three AUM levels and three depths instead of five")
    parser.add_argument("--section", type=int, action="append", metavar="N",
                        help="run only section N (repeatable) and merge it into the "
                             "results file, which keeps every other section as it was")
    args = parser.parse_args()

    prices = fetch_prices(SYMBOL, START, END)
    opens = fetch_opens(SYMBOL, START, END)
    volumes = fetch_volumes(SYMBOL, START, END)
    prices, opens, volumes = _align(prices, opens, volumes)
    print(f"{SYMBOL}  {prices.index[0].date()} to {prices.index[-1].date()}  "
          f"{len(prices)} bars")

    sections = _sections(prices, opens, volumes, args.quick)
    chosen = sorted(set(args.section)) if args.section else list(sections)
    unknown = [n for n in chosen if n not in sections]
    if unknown:
        raise SystemExit(f"no section {unknown}; the study has sections {min(sections)}-{max(sections)}")

    # A full run starts from nothing. A --section run starts from the file,
    # so the sections it does not touch stay exactly as the last run left them.
    results = _load_previous() if args.section else {}
    header = {"symbol": SYMBOL, "start": START, "end": END, "bars": len(prices),
              "median_price": float(prices.iloc[:, 0].median()),
              "median_volume": float(volumes.iloc[:, 0].median())}
    if args.section and results and not _same_tape(results, header):
        raise SystemExit(f"{OUT} was written for a different tape ({results.get('symbol')} "
                         f"{results.get('start')} to {results.get('end')}, "
                         f"{results.get('bars')} bars); run without --section")
    results.update(header)
    for n in chosen:
        results.update(sections[n](results))

    os.makedirs("results", exist_ok=True)
    with open(OUT, "w") as fh:
        json.dump(results, fh, indent=1, default=float)
    print(f"\nwrote {OUT}" + (f" (section{'s' if len(chosen) > 1 else ''} "
                              f"{', '.join(map(str, chosen))} replaced, the rest kept)"
                              if args.section else ""))


def _align(*frames: pd.DataFrame) -> tuple:
    """Intersect the indices so every frame covers the same bars.

    yfinance can return a different number of rows per field; a capacity study
    on misaligned volume would charge the wrong day's liquidity.
    """
    idx = frames[0].index
    for frame in frames[1:]:
        idx = idx.intersection(frame.index)
    return tuple(frame.loc[idx] for frame in frames)


if __name__ == "__main__":
    main()
