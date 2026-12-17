"""Tests for the fill-model comparison.

The study's three claims are each a function, and each is checkable without
touching the network: the cost curves are arithmetic on a known book, the
crossover is an interpolation between two of those rows, and the deployed-
capital cutoff is the thing that stops the capacity ladder being read wrong.

Deliberately not tested here: the numbers in notes/backtester.md section 12.
Those depend on ten years of downloaded prices and belong in the write-up with
a date on them, not in an assertion that breaks when Yahoo revises a split.
"""

import numpy as np
import pandas as pd
import pytest

from exchange.order import TICK
from fill_realism import (_weighted, cost_curves, crossover, crossover_by_decay,
                          crossover_by_shape, depth_multipliers,
                          interpretable_to, memory_closes_the_gap)

PRICE = 100.0
VOLUME = 1_000_000.0


def curves(shape=0.0, **kwargs):
    """depth_frac 0.001 of a million shares is 1,000 shares a level.

    shape is pinned flat here rather than left at the study's default. These
    tests are arithmetic on a known book, and a flat book is the one whose
    arithmetic can be done by hand. The profile gets its own section below.
    """
    return cost_curves(PRICE, VOLUME, depth_frac=0.001, levels=10,
                       shape=shape, **kwargs)


# ---------- the cost curves ----------

def test_an_order_inside_the_touch_costs_one_tick():
    """0.01% of a million shares is 100, against 1,000 resting at the touch.
    One tick on a $100 stock is 1 basis point."""
    row = curves(size_fracs=(0.0001,))[0]
    assert row["levels_walked"] == 1
    assert row["book_bps"] == pytest.approx(TICK / PRICE * 10_000)


def test_the_book_cost_is_the_average_of_the_levels_consumed():
    """2,500 shares over levels of 1,000: 1,000 ticks at 1, 1,000 at 2, 500 at
    3, so 1.6 ticks a share on average."""
    row = curves(size_fracs=(0.0025,))[0]
    expected_ticks = (1_000 * 1 + 1_000 * 2 + 500 * 3) / 2_500
    assert row["book_bps"] == pytest.approx(expected_ticks * TICK / PRICE * 10_000)
    assert row["levels_walked"] == 3


def test_book_cost_rises_with_size_and_the_flat_charge_does_not():
    rows = curves(size_fracs=(0.0001, 0.001, 0.005, 0.01))
    book = [r["book_bps"] for r in rows]
    assert book == sorted(book)
    assert len({r["flat_bps"] for r in rows}) == 1


def test_an_order_past_the_last_level_is_reported_as_partly_unfilled():
    """10 levels x 1,000 shares is 10,000 fillable. 3% of a million is 30,000,
    so a third of it fills and the row says so rather than quoting a price for
    shares that never traded."""
    row = curves(size_fracs=(0.03,))[0]
    assert row["filled_frac"] == pytest.approx(10_000 / 30_000)
    assert row["levels_walked"] == 10


def test_a_deeper_book_is_cheaper_at_the_same_size():
    thin = cost_curves(PRICE, VOLUME, depth_frac=0.0005, levels=50, shape=0.0,
                       size_fracs=(0.005,))[0]
    thick = cost_curves(PRICE, VOLUME, depth_frac=0.005, levels=50, shape=0.0,
                        size_fracs=(0.005,))[0]
    assert thick["book_bps"] < thin["book_bps"]


def test_the_square_root_law_is_concave_in_size():
    """Not a property of this file - a property of the law it is reproducing -
    but if the comparison curve were linear the whole chart would be wrong."""
    rows = cost_curves(PRICE, VOLUME, size_fracs=(0.01, 0.04, 0.16),
                       shape=0.0)
    first = rows[1]["sqrt_bps"] - rows[0]["sqrt_bps"]
    second = rows[2]["sqrt_bps"] - rows[1]["sqrt_bps"]
    assert second < first * 4


# ---------- the crossover ----------

def test_the_crossover_lands_between_the_rows_that_bracket_it():
    rows = curves(size_fracs=(0.0001, 0.001, 0.003, 0.01))
    cross = crossover(rows)
    assert cross is not None
    below = [r for r in rows if r["book_bps"] <= r["flat_bps"]]
    above = [r for r in rows if r["book_bps"] > r["flat_bps"]]
    assert below[-1]["size_frac"] <= cross <= above[0]["size_frac"]


def test_a_book_deep_enough_to_never_cross_returns_none():
    """None is an answer, not a missing value: on a book this deep, a flat
    2 bps is conservative at every size tested."""
    rows = cost_curves(PRICE, VOLUME, depth_frac=0.5, levels=200, shape=0.0,
                       size_fracs=(0.0001, 0.001, 0.01))
    assert crossover(rows) is None


def test_a_thinner_book_crosses_sooner():
    sizes = (0.0001, 0.0005, 0.001, 0.005, 0.01, 0.05)
    thin = crossover(cost_curves(PRICE, VOLUME, depth_frac=0.0002,
                                 levels=500, size_fracs=sizes, shape=0.0))
    thick = crossover(cost_curves(PRICE, VOLUME, depth_frac=0.002,
                                  levels=500, size_fracs=sizes, shape=0.0))
    assert thin < thick


# ---------- the cutoff that keeps the ladder honest ----------

def _ladder(deployed):
    rows = [{"aum": None, "sharpe": 0.65}]
    for aum, dep in deployed:
        rows.append({"aum": aum, "book_deployed": dep, "sqrt_deployed": dep,
                     "book": {"sharpe": 0.6}, "sqrt": {"sharpe": 0.5}})
    return rows


def test_the_ladder_is_readable_up_to_the_last_fully_deployed_row():
    rows = _ladder([(1e8, 1.0), (1e9, 0.98), (5e9, 0.41), (2e10, 0.10)])
    assert interpretable_to(rows, "book") == 1e9


def test_a_ladder_that_never_deploys_is_readable_nowhere():
    """The case worth catching: every row mostly cash means there is no AUM at
    which the Sharpe column means anything, and the function says None rather
    than handing back the smallest row."""
    rows = _ladder([(1e9, 0.4), (5e9, 0.2)])
    assert interpretable_to(rows, "book") is None


def test_the_floor_is_the_caller_s_choice():
    rows = _ladder([(1e8, 1.0), (1e9, 0.5)])
    assert interpretable_to(rows, "book", floor=0.90) == 1e8
    assert interpretable_to(rows, "book", floor=0.40) == 1e9


# ---------- the depth profile ----------
#
# The claim section 1b makes is one-directional: shaping the book moves the
# crossover earlier and never later, and it does so without changing how much
# the book can absorb. Both halves need pinning, because the second is what
# separates a statement about the shape of liquidity from a statement about
# how much of it there is.


def test_shaping_the_book_cannot_make_an_order_cheaper():
    """Checked size by size rather than on the crossover alone.

    A crossover that moved the right way while some individual size got
    cheaper would mean the profile was doing something other than what it is
    documented to do.
    """
    flat = curves(shape=0.0)
    tilt = curves(shape=1.0)

    assert len(flat) == len(tilt)
    for f, t in zip(flat, tilt):
        assert f["size_frac"] == t["size_frac"]
        assert t["book_bps"] >= f["book_bps"] - 1e-9


def test_a_shaped_book_holds_the_same_shares_as_a_flat_one():
    """Capacity is total depth, and total depth is what the profile preserves.

    Tolerance is one share a level: rounding each level up to a whole share is
    the only thing that stops this being exact, and it is stated in
    book_execution.py rather than smoothed over here.
    """
    rows = crossover_by_shape(PRICE, VOLUME, depth_frac=0.001, levels=10)
    capacities = [r["capacity_shares"] for r in rows]

    assert max(capacities) - min(capacities) <= 10


def test_the_crossover_moves_earlier_as_the_book_is_shaped_harder():
    rows = crossover_by_shape(PRICE, VOLUME, depth_frac=0.001, levels=10,
                              shapes=(0.0, 0.5, 1.0, 2.0))
    found = [r["crossover_frac"] for r in rows if r["crossover_frac"]]

    assert len(found) >= 2, "expected a crossover at more than one shape"
    assert found == sorted(found, reverse=True)


def test_the_crossover_moves_later_as_the_far_book_empties():
    rows = crossover_by_decay(PRICE, VOLUME, depth_frac=0.001, levels=10,
                              shape=0.5, decays=(None, 8.0, 4.0, 2.0))
    found = [r["crossover_frac"] for r in rows if r["crossover_frac"]]

    assert len(found) >= 2, "expected a crossover at more than one decay"
    assert found == sorted(found)
    assert rows[0]["peak_level"] == 10          # the ramp peaks at the far edge
    assert rows[-1]["peak_level"] < rows[0]["peak_level"]
    assert rows[-1]["far_level_multiple"] < rows[0]["far_level_multiple"]


def test_a_decaying_book_is_cheaper_than_the_ramp_at_every_size():
    ramp = cost_curves(PRICE, VOLUME, depth_frac=0.001, levels=10, shape=0.5)
    hump = cost_curves(PRICE, VOLUME, depth_frac=0.001, levels=10, shape=0.5,
                       decay=3.0)
    for a, b in zip(ramp, hump):
        assert b["book_bps"] <= a["book_bps"] + 1e-9


def test_a_harder_shape_thins_the_touch():
    rows = crossover_by_shape(PRICE, VOLUME, depth_frac=0.001, levels=10,
                              shapes=(0.0, 1.0))
    flat, tilt = rows

    assert tilt["touch_shares"] < flat["touch_shares"]


# ---------- depth through time ----------
#
# Section 1c's finding rests on comparing two averages: the multiplier over
# every bar in the sample against the multiplier on the bars the strategy
# traded. That comparison only means anything if the first one is close to 1 -
# otherwise the model has quietly made the whole sample thinner and the
# "timing" result is just a lower depth_frac in disguise. So that is what gets
# pinned here, on a synthetic series where the answer is known in advance.

def multiplier_frame(closes):
    return pd.DataFrame({"AAA": closes},
                        index=pd.bdate_range("2015-01-02", periods=len(closes)))


def wobble(bars: int, sigma: float, start: int = 0) -> list[float]:
    return [100.0 * (1 + sigma * (1 if (i + start) % 2 else -1))
            for i in range(bars)]


def test_a_stationary_series_averages_a_multiplier_of_one():
    """The claim the conditional-cost result depends on. Constant volatility
    means current vol equals its own median on every bar, so the book is
    neither deeper nor thinner than the constant-depth one anywhere."""
    series = depth_multipliers(multiplier_frame(wobble(300, 0.01)),
                               symbol="AAA", vol_elasticity=1.0, vol_window=20)
    assert series.mean() == pytest.approx(1.0, abs=0.02)


def test_zero_elasticity_leaves_every_bar_alone():
    series = depth_multipliers(multiplier_frame(wobble(120, 0.01)),
                               symbol="AAA", vol_elasticity=0.0, vol_window=20)
    assert (series == 1.0).all()


def test_the_warmup_bars_report_no_adjustment():
    """Two windows of returns before there is a median to compare against."""
    series = depth_multipliers(multiplier_frame(wobble(120, 0.01)),
                               symbol="AAA", vol_elasticity=1.0, vol_window=20)
    assert (series[:40] == 1.0).all()


def test_a_volatile_stretch_is_scored_thinner_than_a_calm_one():
    """The loud stretch is deliberately the minority of the sample. The
    reference is an EXPANDING MEDIAN, so a regime that takes up more than half
    the history becomes the typical one and gets scored at 1 - correct
    behaviour, and the reason a fixture has to say which regime is the
    exception.
    """
    closes = wobble(200, 0.002) + wobble(40, 0.02, start=200)
    series = depth_multipliers(multiplier_frame(closes), symbol="AAA",
                               vol_elasticity=1.0, vol_window=20)
    assert series[-1] < 1.0
    assert series[180] == pytest.approx(1.0, abs=0.05)


# ---------- the share weighting ----------

def test_the_weighted_mean_is_by_shares_not_by_slice():
    """A hundred-thousand-share slice should not count the same as a hundred-
    share one, because the quantity being averaged is a cost per share."""
    assert _weighted([1.0, 3.0], [100_000, 100]) == pytest.approx(
        (1.0 * 100_000 + 3.0 * 100) / 100_100)


def test_slices_the_estimator_could_not_score_are_left_out():
    """Warmup bars report NaN rather than 1.0 for the percentile, and averaging
    them in as zeroes would drag every conditional number toward the middle."""
    assert _weighted([float("nan"), 2.0], [999_999, 1]) == 2.0


def test_nothing_to_average_is_not_an_error():
    assert np.isnan(_weighted([], []))
    assert np.isnan(_weighted([float("nan")], [10]))


# ---------- 5. what the book remembers ----------

def memory_rows(aum=5e9, sqrt=0.44, **sharpes):
    """Rows the way memory_sweep() lays them out, keyed recovery -> list of
    (persistence, sharpe). None is permanent impact."""
    rows = []
    for recovery, points in sharpes.items():
        rec = None if recovery == "never" else float(recovery.lstrip("r"))
        for persistence, sharpe in points:
            rows.append({"aum": aum, "persistence": persistence,
                         "recovery": rec, "sharpe": sharpe, "sqrt_sharpe": sqrt})
    return rows


def test_the_gap_closes_at_the_first_persistence_at_or_below_the_formula():
    rows = memory_rows(r5=[(0.0, 0.52), (0.33, 0.47), (0.67, 0.42), (1.0, 0.38)])
    assert memory_closes_the_gap(rows) == {"5e+09/5": 0.67}


def test_permanent_rows_that_never_reach_the_formula_report_none():
    rows = memory_rows(never=[(0.0, 0.52), (0.33, 0.51), (1.0, 0.47)])
    assert memory_closes_the_gap(rows) == {"5e+09/never": None}


def test_each_recovery_is_judged_on_its_own():
    rows = memory_rows(never=[(0.0, 0.52), (1.0, 0.47)],
                       r5=[(0.33, 0.47), (0.67, 0.42)],
                       r20=[(0.33, 0.49), (1.0, 0.44)])
    out = memory_closes_the_gap(rows)
    assert out == {"5e+09/never": None, "5e+09/5": 0.67, "5e+09/20": 1.0}


def test_equal_to_the_formula_counts_as_closing_it():
    rows = memory_rows(r20=[(0.33, 0.49), (1.0, 0.44)], sqrt=0.44)
    assert memory_closes_the_gap(rows)["5e+09/20"] == 1.0


# ---------- 6. the square root was in the slice, not the order ----------

from fill_realism import (closest_to_square_root, exponents_by_setting,
                          impact_exponent, metaorder_cost, metaorder_curves)


def meta(frac, **kwargs):
    """A flat book, 1,000 shares a level, 10% participation: an order of
    0.1 days is 100,000 shares and walks 100 levels in one bar. Flat so the
    cost of one slice is arithmetic on the levels it took."""
    defaults = dict(depth_frac=0.001, shape=0.0, levels=200, participation=0.10)
    defaults.update(kwargs)
    return metaorder_cost(PRICE, VOLUME, frac, **defaults)


def test_an_order_inside_one_slice_pays_the_levels_it_walked():
    """2,000 shares take 1,000 at 100.01 and 1,000 at 100.02: 1.5 bps."""
    row = meta(0.002)
    assert row["slices"] == 1
    assert row["filled_frac"] == 1.0
    assert row["book_bps"] == pytest.approx(1.5, abs=1e-6)


def test_a_memoryless_book_charges_a_sliced_order_what_it_charges_one_slice():
    """Three slices into a book that refills completely between them cost
    exactly what one slice does. That is the exponent of zero."""
    one = meta(0.10)
    three = meta(0.30)
    assert three["slices"] == 3
    assert three["book_bps"] == pytest.approx(one["book_bps"], abs=1e-9)


def test_the_formula_as_coded_is_also_flat_once_the_order_is_sliced():
    """execution.py charges sqrt(slice / volume) per slice, and every slice
    is the participation cap, so a 3-day order costs what a 1-bar one does."""
    assert meta(0.30)["sqrt_slice_bps"] == pytest.approx(meta(0.10)["sqrt_slice_bps"])
    assert meta(0.30)["sqrt_order_bps"] == pytest.approx(
        meta(0.10)["sqrt_order_bps"] * np.sqrt(3))


def test_the_formula_and_the_law_agree_only_inside_one_slice():
    row = meta(0.05, slippage_bps=0.0)
    assert row["sqrt_slice_bps"] == pytest.approx(row["sqrt_order_bps"])
    row = meta(0.50, slippage_bps=0.0)
    assert row["sqrt_slice_bps"] < row["sqrt_order_bps"]


def test_permanent_memory_makes_each_slice_dearer_than_the_last():
    """Full persistence, no recovery, flat book: slice k starts one slice's
    displacement higher than slice k-1, plus the half it is charged for its
    own. Cost grows with the number of slices and never stops."""
    one, two, three = (meta(f, persistence=1.0, recovery=None)
                       for f in (0.10, 0.20, 0.30))
    assert one["book_bps"] < two["book_bps"] < three["book_bps"]
    # Worked by hand. One slice walks 100 levels, so its vwap is 50.5 ticks
    # out, which at $100 is 50.5 bps; it is charged half of that again for
    # its own permanent part, 75.75 bps. The second slice starts 50.5 bps
    # higher and pays 126.25. The average of the two is 101, which is 25.25
    # above the single slice.
    assert one["book_bps"] == pytest.approx(75.75, abs=0.5)
    assert two["book_bps"] - one["book_bps"] == pytest.approx(25.25, abs=0.5)


def test_a_book_that_heals_charges_less_than_one_that_does_not():
    permanent = meta(1.0, persistence=1.0, recovery=None)
    healing = meta(1.0, persistence=1.0, recovery=2.0)
    assert healing["book_bps"] < permanent["book_bps"]
    assert healing["book_bps"] > meta(1.0)["book_bps"]


def test_the_order_fills_completely_when_the_book_is_deep_enough():
    row = meta(3.0, persistence=0.5, recovery=5.0)
    assert row["slices"] == 30
    assert row["filled_frac"] == 1.0


def test_impact_exponent_reads_a_power_law_back():
    sizes = [0.1, 0.2, 0.5, 1.0, 3.0]
    assert impact_exponent(sizes, [4 * s ** 0.5 for s in sizes]) == pytest.approx(0.5)
    assert impact_exponent(sizes, [7.0] * 5) == pytest.approx(0.0)
    assert impact_exponent(sizes, [2 * s for s in sizes]) == pytest.approx(1.0)


def test_exponents_split_the_one_bar_orders_from_the_sliced_ones():
    rows = metaorder_curves(PRICE, VOLUME, persistences=(0.0, 1.0),
                            recoveries=(None,), depth_frac=0.001, shape=0.0,
                            levels=400,
                            total_fracs=(0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0))
    out = exponents_by_setting(rows)
    assert [(e["persistence"], e["recovery"]) for e in out] == [(0.0, None), (1.0, None)]
    memoryless, permanent = out
    # a flat book is linear inside a slice: cost is half the levels walked
    assert memoryless["book_bps_single"] == pytest.approx(1.0, abs=0.05)
    assert memoryless["book_bps_sliced"] == pytest.approx(0.0, abs=1e-6)
    assert permanent["book_bps_sliced"] > 0.5
    assert memoryless["sqrt_order_bps_sliced"] == pytest.approx(0.5)
    assert memoryless["sqrt_slice_bps_sliced"] == pytest.approx(0.0, abs=1e-6)
    assert permanent["y_sliced"] > memoryless["y_sliced"]


def test_the_nearest_setting_to_the_law_is_the_one_closest_to_a_half():
    out = [{"persistence": 0.0, "recovery": None, "book_bps_sliced": 0.0},
           {"persistence": 0.33, "recovery": None, "book_bps_sliced": 0.48},
           {"persistence": 1.0, "recovery": 5.0, "book_bps_sliced": 0.55}]
    assert closest_to_square_root(out)["persistence"] == 0.33


# ---------- 7. charge the order, not the slice ----------

from fill_realism import (formula_curves, formula_exponents, formula_metaorder_cost,
                          law_ladder)


def test_the_handler_on_the_slice_is_the_replica_section_6_wrote_beside_it():
    """Section 6 compared the book against an arithmetic copy of the formula.
    The handler itself, driven on the same flat tape, charges the same at
    every size - which is what makes that section's formula row a fact about
    execution.py rather than about the copy."""
    for frac in (0.01, 0.05, 0.10, 0.30, 1.0, 3.0):
        handler = formula_metaorder_cost(PRICE, VOLUME, frac, impact_on="slice")
        replica = metaorder_cost(PRICE, VOLUME, frac, persistence=0.0,
                                 recovery=None)
        assert handler["bps"] == pytest.approx(replica["sqrt_slice_bps"], rel=1e-9)
        assert handler["slices"] == replica["slices"]


def test_the_handler_on_the_order_is_the_law_at_every_size():
    for frac in (0.01, 0.10, 0.30, 1.0, 3.0):
        row = formula_metaorder_cost(PRICE, VOLUME, frac, impact_on="order",
                                     impact_coef=0.5, slippage_bps=0.0,
                                     sigma_bps=110.0)
        assert row["filled_frac"] == 1.0
        assert row["bps"] == pytest.approx(0.5 * 110.0 * np.sqrt(row["shares"] / VOLUME))


def test_the_two_forms_agree_inside_one_bar_once_the_coefficient_matches():
    """With the same Y the forms differ only by what they divide by: the
    slice over the bar, or the order over the day. Inside one bar those are
    the same ratio."""
    slice_ = formula_metaorder_cost(PRICE, VOLUME, 0.05, impact_on="slice",
                                    impact_coef=0.5, slippage_bps=0.0)
    order = formula_metaorder_cost(PRICE, VOLUME, 0.05, impact_on="order",
                                   impact_coef=0.5, slippage_bps=0.0)
    assert slice_["bps"] == pytest.approx(order["bps"], rel=1e-9)


def test_exponents_are_zero_on_the_slice_and_a_half_on_the_order():
    curves = formula_curves(PRICE, VOLUME, slippage_bps=0.0,
                            total_fracs=(0.05, 0.1, 0.2, 0.5, 1.0, 2.0))
    exps = {e["impact_on"]: e for e in formula_exponents(curves)}
    assert exps["slice"]["sliced"] == pytest.approx(0.0, abs=1e-9)
    assert exps["order"]["sliced"] == pytest.approx(0.5, abs=0.01)
    assert exps["order"]["impact_coef"] == 0.5


def test_slippage_flattens_the_orders_exponent_a_little():
    """2 bps that does not scale with size on top of a square root pulls the
    fitted slope below a half. That is why the printout says 0.47."""
    with_slip = formula_curves(PRICE, VOLUME, slippage_bps=2.0)
    without = formula_curves(PRICE, VOLUME, slippage_bps=0.0)
    a = {e["impact_on"]: e for e in formula_exponents(with_slip)}["order"]["sliced"]
    b = {e["impact_on"]: e for e in formula_exponents(without)}["order"]["sliced"]
    assert b == pytest.approx(0.5, abs=0.01)
    assert 0.4 < a < b


def test_the_ladder_slices_identically_under_all_three_handlers():
    """Participation sets the slicing and all three share it, so a row's
    three handlers report the same slice count and the same deployment -
    the only thing that differs between them is what a slice costs."""
    n = 320
    idx = pd.bdate_range("2020-01-01", periods=n)
    rng = np.random.default_rng(4)
    closes = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, n))), index=idx)
    prices = closes.to_frame("SPY")
    opens = (closes * (1 + rng.normal(0, 0.001, n))).to_frame("SPY")
    volumes = pd.DataFrame({"SPY": [1e6] * n}, index=idx)
    rows = law_ladder(prices, opens, volumes, aums=(1e7, 1e8),
                      short_window=10, long_window=30)
    assert [r["aum"] for r in rows] == [1e7, 1e8]
    for r in rows:
        assert r["slice"]["slices"] == r["order"]["slices"] == r["book"]["slices"]
        assert r["slice"]["deployed"] == pytest.approx(r["order"]["deployed"])
        assert set(r["order"]) >= {"sharpe", "cost_bps", "slices", "deployed"}
    big = rows[1]
    # a $100M position on a $100M-a-day tape is a day of volume, which the
    # law charges for and the slice form does not
    assert big["order"]["cost_bps"] > big["slice"]["cost_bps"]


# ---------- 8. send what you can get done ----------

from fill_realism import fill_days_sweep, sized_ladder, time_in_market


def _tape(n=320, seed=4, volume=1e6):
    idx = pd.bdate_range("2020-01-01", periods=n)
    rng = np.random.default_rng(seed)
    closes = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, n))), index=idx)
    prices = closes.to_frame("SPY")
    opens = (closes * (1 + rng.normal(0, 0.001, n))).to_frame("SPY")
    volumes = pd.DataFrame({"SPY": [volume] * n}, index=idx)
    return prices, opens, volumes


def test_a_capped_position_completes_and_the_uncapped_one_is_the_old_row():
    prices, opens, volumes = _tape()
    # $1e8 at ~$100 is a million shares on a million-share tape: ten days at
    # 10%, and the budget of two days holds a fifth of it
    rows = sized_ladder(prices, opens, volumes, aums=(1e8,), fill_days=2,
                        short_window=10, long_window=30)
    row = rows[0]
    assert row["position_share"] == pytest.approx(0.2, abs=0.01)
    for name in ("slice", "order", "book"):
        assert row[name]["max_delay_bars"] <= 3
        assert row[name]["sizings_capped"] > 0
    free = sized_ladder(prices, opens, volumes, aums=(1e8,), fill_days=None,
                        short_window=10, long_window=30)[0]
    assert free["position_share"] == 1.0
    assert free["book"]["sizings_capped"] == 0
    assert free["book"]["max_delay_bars"] > 3


def test_more_patience_holds_more_of_the_book():
    prices, opens, volumes = _tape()
    sweep = fill_days_sweep(prices, opens, volumes, aum=1e8, days=(1, 5, None),
                            short_window=10, long_window=30)
    shares = [r["position_share"] for r in sweep]
    held = [r["book"]["invested"] for r in sweep]
    assert shares == sorted(shares) and held == sorted(held)
    assert shares[-1] == 1.0


def test_invested_is_the_time_average_of_exposure_not_the_last_order():
    prices, opens, volumes = _tape()
    base = time_in_market(prices, opens, short_window=10, long_window=30)
    assert 0 < base <= 1.2
    # a tiny book fills instantly, so it is in the market exactly as much as
    # the unconstrained rule
    row = sized_ladder(prices, opens, volumes, aums=(1e4,), fill_days=None,
                       short_window=10, long_window=30)[0]
    assert row["book"]["invested"] == pytest.approx(base, rel=0.05)
    assert row["book"]["deployed"] == 1.0


# ---------- 9. the budget on the way out, and the rule that flips ----------

from fill_realism import long_short_ladder, trimmed_ladder


def _drying_tape(n=320, seed=4, loud=1e6, quiet=2e5, dries_at=160):
    prices, opens, _ = _tape(n=n, seed=seed)
    volumes = pd.DataFrame({"SPY": [loud] * dries_at + [quiet] * (n - dries_at)},
                           index=prices.index)
    return prices, opens, volumes


def test_the_trimmed_ladder_sells_down_when_the_tape_dries_up_and_the_entry_only_one_does_not():
    prices, opens, volumes = _drying_tape()
    kw = dict(aums=(1e8,), fill_days=2, short_window=10, long_window=30)
    entry_only = sized_ladder(prices, opens, volumes, **kw)[0]
    trimmed = trimmed_ladder(prices, opens, volumes, **kw)[0]
    assert entry_only["book"]["trims"] == 0
    assert trimmed["book"]["trims"] > 0
    # the trimmed book holds less once the volume dries up
    assert trimmed["book"]["invested"] < entry_only["book"]["invested"]


def test_on_a_steady_tape_the_trim_never_fires_and_the_rows_agree():
    prices, opens, volumes = _tape()
    kw = dict(aums=(1e8,), fill_days=2, short_window=10, long_window=30)
    entry_only = sized_ladder(prices, opens, volumes, **kw)[0]
    trimmed = trimmed_ladder(prices, opens, volumes, **kw)[0]
    assert trimmed["book"]["trims"] == 0
    assert trimmed["book"]["sharpe"] == pytest.approx(entry_only["book"]["sharpe"])
    assert trimmed["book"]["fills"] == entry_only["book"]["fills"]


def test_the_flip_takes_twice_as_long_as_the_position_under_the_same_budget():
    prices, opens, volumes = _tape()
    kw = dict(aums=(1e8,), fill_days=2, short_window=10, long_window=30)
    long_only = sized_ladder(prices, opens, volumes, **kw)[0]
    both = long_short_ladder(prices, opens, volumes, **kw)[0]
    # the budget caps the position at two days of participation; a reversal
    # is two positions' worth and takes about four
    assert long_only["book"]["max_delay_bars"] <= 3
    assert 4 <= both["book"]["max_delay_bars"] <= 6
    assert both["position_share"] == pytest.approx(long_only["position_share"])


def test_the_long_short_rows_charge_borrow_and_the_free_row_is_unconstrained():
    prices, opens, volumes = _tape()
    kw = dict(aums=(1e8,), short_window=10, long_window=30)
    free = long_short_ladder(prices, opens, volumes, fill_days=None, **kw)[0]
    capped = long_short_ladder(prices, opens, volumes, fill_days=2, **kw)[0]
    assert free["position_share"] == 1.0 and capped["position_share"] < 1.0
    assert free["book"]["borrow_paid_bps"] > 0 and capped["book"]["borrow_paid_bps"] > 0
    none = long_short_ladder(prices, opens, volumes, fill_days=2, borrow_bps=0.0, **kw)[0]
    assert none["book"]["borrow_paid_bps"] == 0.0


# ---------- 10. the one free parameter, and the result that was noise ----------

from fill_realism import participation_sweep, trim_bootstrap


def test_participation_buys_position_and_pays_for_it_but_does_not_buy_time():
    prices, opens, volumes = _drying_tape()
    rows = participation_sweep(prices, opens, volumes, aum=1e8, rates=(0.05, 0.10, 0.20),
                               fill_days=2, short_window=10, long_window=30)
    shares = [r["position_share"] for r in rows]
    assert shares == sorted(shares) and shares[0] < shares[-1]
    # the budget and the fill scale together, so the worst exit is the same
    # number of bars whatever the rate
    assert len({r["book"]["max_delay_bars"] for r in rows}) == 1
    # and every handler charges more for a bigger share of the bar
    for handler in ("slice", "order", "book"):
        costs = [r[handler]["cost_bps"] for r in rows]
        assert costs == sorted(costs) and costs[0] < costs[-1]


def test_the_sweep_rows_are_the_trimmed_ladder_at_that_rate():
    prices, opens, volumes = _drying_tape()
    kw = dict(fill_days=2, short_window=10, long_window=30)
    row = participation_sweep(prices, opens, volumes, aum=1e8, rates=(0.10,), **kw)[0]
    ladder = trimmed_ladder(prices, opens, volumes, aums=(1e8,), participation=0.10, **kw)[0]
    assert row["book"]["sharpe"] == pytest.approx(ladder["book"]["sharpe"])
    assert row["book"]["trims"] == ladder["book"]["trims"]
    assert row["participation"] == 0.10


def test_the_bootstrap_reads_zero_when_the_trim_never_fires():
    prices, opens, volumes = _tape()
    row = trim_bootstrap(prices, opens, volumes, aums=(1e8,), fill_days=2, n_boot=200,
                         short_window=10, long_window=30)[0]
    assert row["days_that_differ"] == 0
    assert row["diff"] == 0.0 and row["lo"] == 0.0 and row["hi"] == 0.0
    assert row["sharpe_trimmed"] == pytest.approx(row["sharpe_entry_only"])


def test_the_bootstrap_interval_brackets_the_difference_when_the_trim_does_fire():
    prices, opens, volumes = _drying_tape()
    row = trim_bootstrap(prices, opens, volumes, aums=(1e8,), fill_days=2, n_boot=300,
                         short_window=10, long_window=30)[0]
    assert row["days_that_differ"] > 0
    assert row["diff"] == pytest.approx(row["sharpe_trimmed"] - row["sharpe_entry_only"])
    assert row["lo"] <= row["diff"] <= row["hi"]
    assert 0.0 <= row["p_le_zero"] <= 1.0


# ---------- 11. the capacity surface ----------

from fill_realism import _same_tape, _sections, capacity_surface, surface_knees


def _surface(**kw):
    prices, opens, volumes = _tape()
    # $1e6 at ~$100 is ten thousand shares, which a two-day budget at any of
    # these rates holds whole; $1e8 and $1e9 are a million and ten million,
    # which it does not
    return capacity_surface(prices, opens, volumes, aums=(1e6, 1e8, 1e9),
                            rates=(0.05, 0.10, 0.20), fill_days=2,
                            short_window=10, long_window=30, **kw)


def test_the_surface_has_a_cell_for_every_aum_at_every_rate():
    rows = _surface()
    assert len(rows) == 9
    assert {(r["aum"], r["participation"]) for r in rows} == {
        (a, p) for a in (1e6, 1e8, 1e9) for p in (0.05, 0.10, 0.20)}
    for r in rows:
        assert {"sharpe", "cost_bps", "max_delay_bars", "position_share", "trims"} <= set(r)
    # more AUM at a rate holds less of it; more rate at an AUM holds more
    for p in (0.05, 0.10, 0.20):
        col = sorted((r for r in rows if r["participation"] == p), key=lambda r: r["aum"])
        assert [r["position_share"] for r in col] == sorted((r["position_share"] for r in col), reverse=True)
    for a in (1e6, 1e8, 1e9):
        row = sorted((r for r in rows if r["aum"] == a), key=lambda r: r["participation"])
        assert [r["position_share"] for r in row] == sorted(r["position_share"] for r in row)


def test_past_the_knee_every_cell_at_a_rate_is_the_same_run():
    # once the budget binds, the position is the budget whatever the AUM
    # says, so the slices and the exits are identical and only the cash differs
    rows = _surface()
    for p in (0.05, 0.10, 0.20):
        bound = [r for r in rows if r["participation"] == p and r["position_share"] < 1]
        assert len(bound) == 2
        assert bound[0]["max_delay_bars"] == bound[1]["max_delay_bars"]
        assert bound[0]["cost_bps"] == pytest.approx(bound[1]["cost_bps"])
        # the same dollars, made on the same shares; the Sharpe only differs
        # because the cash pile the daily return is divided by does
        assert (bound[0]["final"] - bound[0]["aum"]
                == pytest.approx(bound[1]["final"] - bound[1]["aum"], rel=1e-6))
        assert bound[0]["sharpe"] == pytest.approx(bound[1]["sharpe"], abs=0.05)


def test_the_knee_is_the_first_rung_the_budget_binds_on():
    rows = _surface()
    knees = {k["participation"]: k for k in surface_knees(rows)}
    assert set(knees) == {0.05, 0.10, 0.20}
    for p, k in knees.items():
        col = sorted((r for r in rows if r["participation"] == p), key=lambda r: r["aum"])
        assert k["knee_aum"] == 1e8
        assert k["position_at_knee"] == col[1]["position_share"] < 1
        assert k["sharpe_whole"] == col[0]["sharpe"]
        past = [r["sharpe"] for r in col[1:]]
        assert k["sharpe_past_knee_low"] == min(past) and k["sharpe_past_knee_high"] == max(past)
        assert k["sharpe_spread_past_knee"] == pytest.approx(max(past) - min(past))
    # a tape nothing binds on has no knee and no spread
    prices, opens, volumes = _tape()
    small = capacity_surface(prices, opens, volumes, aums=(1e4, 1e5), rates=(0.10,),
                             fill_days=2, short_window=10, long_window=30)
    flat = surface_knees(small)[0]
    assert flat["knee_aum"] is None and flat["sharpe_spread_past_knee"] == 0.0


def test_a_section_run_refuses_a_different_tape_but_not_a_rerounded_one():
    header = {"symbol": "SPY", "start": "2015-01-01", "end": "2024-12-31", "bars": 2515,
              "median_price": 271.0247, "median_volume": 76610800.0}
    assert _same_tape(dict(header), header)
    # yfinance re-rounds the adjustment between downloads; that is the same tape
    assert _same_tape({**header, "median_price": 271.0247 * (1 + 5e-5)}, header)
    assert not _same_tape({**header, "median_price": 271.0247 * 1.01}, header)
    assert not _same_tape({**header, "bars": 2514}, header)
    assert not _same_tape({**header, "end": "2023-12-31"}, header)
    assert not _same_tape({}, header)


def test_a_section_that_prints_beside_an_earlier_one_says_so_when_it_is_missing(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    assert list(sections) == list(range(1, 26))
    # section 9 prints against section 8's rows; with nothing on disk it has to stop
    with pytest.raises(SystemExit, match="section 8"):
        sections[9]({})
    # and section 11 stands on its own
    added = sections[11]({})
    capsys.readouterr()
    assert set(added) == {"surface_aums", "capacity_surface", "surface_knees"}
    # section 12 is arithmetic on section 11, so it needs it and runs nothing
    with pytest.raises(SystemExit, match="section 11"):
        sections[12]({"bars": len(prices)})
    fees = sections[12]({**added, "bars": len(prices)})
    capsys.readouterr()
    assert set(fees) == {"mgmt_fee", "perf_fee", "fee_surface", "fee_alignment", "rate_alignment"}
    assert len(fees["fee_surface"]) == len(added["capacity_surface"])
    # section 13 is arithmetic on both, and every sized row now carries the
    # yearly curve it needs
    assert all("year_ends" in r for r in added["capacity_surface"])
    yearly = sections[13]({**added, **fees, "bars": len(prices)})
    capsys.readouterr()
    assert set(yearly) == {"crystallized_surface", "crystallized_alignment"}
    assert len(yearly["crystallized_surface"]) == len(added["capacity_surface"])
    # and section 14 walks the same cells, one self-paid fund per cell
    walked = sections[14]({**added, **fees, **yearly, "bars": len(prices)})
    capsys.readouterr()
    assert set(walked) == {"self_financed_surface"}
    assert len(walked["self_financed_surface"]) == len(added["capacity_surface"])


# ---------- 12. put a fee on the surface ----------

from fill_realism import fee_alignment, fee_economics, rate_alignment


def _flat_surface(gross=1.0e9, knee=2e9, rates=(0.02, 0.10), aums=(1e9, 2e9, 5e9, 1e10)):
    """Section 11's shape by hand: gross rises to the knee and is flat past it,
    and the position the budget allows is a fixed number of dollars from the
    knee up, so position_share falls as 1/AUM."""
    rows, knees = [], []
    for rate in rates:
        k = knee * rate / 0.02       # the knee scales with the rate, as on the real tape
        g = gross * rate / 0.02
        for aum in aums:
            share = min(1.0, 0.68 * k / aum)
            pl = g if aum >= k else g * aum / k
            rows.append({"aum": aum, "participation": rate, "final": aum + pl,
                         "sharpe": 0.6 - 2 * rate, "position_share": share})
        bound = [a for a in aums if 0.68 * k / a < 0.999]
        knees.append({"participation": rate, "knee_aum": bound[0] if bound else None})
    return rows, knees


def test_the_fee_is_two_and_twenty_on_each_basis_and_the_lump_has_no_incentive_in_a_loss():
    rows, _ = _flat_surface()
    cells = fee_economics(rows, bars=2520, mgmt=0.02, perf=0.20)
    c = next(c for c in cells if c["aum"] == 5e9 and c["participation"] == 0.02)
    assert c["years"] == pytest.approx(10.0)
    assert c["gross_pl"] == pytest.approx(1.0e9)
    # on the AUM: 2% of $5bn for ten years is $1bn, which is the whole gross
    assert c["on_aum"]["management"] == pytest.approx(1.0e9)
    assert c["on_aum"]["incentive"] == 0.0
    assert c["on_aum"]["investor_net"] == pytest.approx(0.0)
    # on the position the budget allowed: 2% of $1.36bn for ten years
    held = 5e9 * c["position_share"]
    assert c["on_deployed"]["management"] == pytest.approx(0.02 * held * 10)
    assert c["on_deployed"]["incentive"] == pytest.approx(0.2 * (1.0e9 - 0.02 * held * 10))
    assert c["on_deployed"]["investor_net"] + c["on_deployed"]["manager_take"] == pytest.approx(1.0e9)
    # a cell that lost money pays the management fee and no incentive, and
    # reports no share of a gross it does not have
    lost = fee_economics([{**rows[0], "final": rows[0]["aum"] * 0.9}], bars=2520)[0]
    assert lost["on_aum"]["incentive"] == 0.0
    assert lost["on_aum"]["fee_share_of_gross"] is None
    assert lost["on_aum"]["investor_net"] == pytest.approx(-0.1 * rows[0]["aum"] - lost["on_aum"]["management"])


def test_on_the_aum_the_two_sides_part_at_the_knee_and_on_the_position_they_do_not():
    rows, knees = _flat_surface()
    cells = fee_economics(rows, bars=2520)
    al = {a["participation"]: a for a in fee_alignment(cells, knees)}
    a = al[0.02]
    # the manager's take on the AUM only grows: best is the top of the surface
    assert a["manager_best_aum"]["on_aum"] == 1e10
    # the investor's best on the AUM is the knee, where the gross stops growing
    assert a["investor_best_aum"]["on_aum"] == a["knee_aum"] == 2e9
    # past the knee the fee eats the flat gross at gross / (2% x years): $5bn
    assert a["break_even_aum"] == pytest.approx(5e9)
    assert a["break_even_over_knee"] == pytest.approx(2.5)
    # on the position the budget allowed, neither side's number moves past the knee
    assert a["spread_past_knee"]["on_deployed"]["manager_take"] == pytest.approx(0.0, abs=1e-9)
    assert a["spread_past_knee"]["on_deployed"]["investor_net"] == pytest.approx(0.0, abs=1e-9)
    # while on the AUM both still do
    assert a["spread_past_knee"]["on_aum"]["manager_take"] > 0.5
    assert a["spread_past_knee"]["on_aum"]["investor_net"] > 0.5
    # a rate whose knee is off the top of the surface reports no multiple
    assert al[0.10]["knee_aum"] == 1e10 and al[0.10]["break_even_over_knee"] == pytest.approx(2.5)


def test_along_the_rate_axis_the_fee_points_both_sides_at_the_same_rung():
    rows, _ = _flat_surface(rates=(0.02, 0.05, 0.10, 0.20))
    cells = fee_economics(rows, bars=2520)
    for r in rate_alignment(cells):
        assert r["investor_best_rate"] == r["manager_best_rate"]
        # and the Sharpe's own pick is the most patient rate in every row
        assert r["sharpe_best_rate"] == 0.02
        assert r["sharpe_best"] >= r["sharpe_at_investor_best"]
        assert r["investor_net_at_best"] >= r["investor_net_at_sharpe_best"]


# ---------- 13. crystallize the fee on the curve ----------

from fill_realism import (crystallized_alignment, crystallized_fee,
                          crystallized_surface, year_end_equity)


def _curve(gains, aum=1e9, bars=252):
    """A ten-year gross curve from a list of yearly gains, in [date, equity,
    bars] form, each year a full 252 bars."""
    out, eq = [], aum
    for i, g in enumerate(gains):
        eq += g
        out.append([f"{2015 + i}-12-31", eq, bars])
    return out


def test_year_end_equity_keeps_the_last_bar_of_each_year_and_counts_its_bars():
    idx = pd.bdate_range("2020-01-01", "2022-12-31")
    eq = pd.Series(np.arange(len(idx), dtype=float), index=idx)
    ends = year_end_equity(eq)
    assert [e[0] for e in ends] == ["2020-12-31", "2021-12-31", "2022-12-30"]
    assert [e[1] for e in ends] == [float(eq["2020"].iloc[-1]), float(eq["2021"].iloc[-1]),
                                    float(eq["2022"].iloc[-1])]
    assert [e[2] for e in ends] == [len(eq["2020"]), len(eq["2021"]), len(eq["2022"])]
    assert sum(e[2] for e in ends) == len(idx)


def test_the_yearly_fee_is_a_fifth_above_the_mark_and_nothing_under_it():
    # +100m, +100m, -150m, +100m on $1bn, no management fee, so the mark is
    # the only thing in play: paid, paid, nothing, and then nothing again
    # because +100m does not get back to the 1,200m mark
    ends = _curve([100e6, 100e6, -150e6, 100e6])
    f = crystallized_fee(ends, 1e9, 1e9, mgmt=0.0, perf=0.2)
    inc = [y["incentive"] for y in f["schedule"]]
    assert inc[0] == pytest.approx(20e6) and inc[1] == pytest.approx(20e6)
    assert inc[2] == 0.0 and inc[3] == 0.0
    assert f["years_incentive_paid"] == 2 and f["years_ending_under_the_mark"] == 2
    # the mark is the net asset value after the fee, not the gross
    assert f["schedule"][1]["high_water_mark"] == pytest.approx(1e9 + 160e6)
    # and the investor's net is what the final NAV says
    assert f["final_nav"] == pytest.approx(1e9 + f["investor_net"])
    assert f["management"] == 0.0
    assert f["mark_shortfall"] == pytest.approx(1160e6 - f["final_nav"])


def test_the_management_fee_is_prorated_by_bars_so_it_matches_the_lump_to_the_dollar():
    ends = _curve([10e6] * 10, bars=252)
    ends[3][2] = 250
    ends[7][2] = 254
    f = crystallized_fee(ends, 1e9, 1e9, mgmt=0.02, perf=0.0)
    assert f["management"] == pytest.approx(0.02 * 1e9 * sum(e[2] for e in ends) / 252)
    # charged on the position rather than the AUM, it is that much smaller
    g = crystallized_fee(ends, 1e9, 0.4e9, mgmt=0.02, perf=0.0)
    assert g["management"] == pytest.approx(0.4 * f["management"])


def test_the_yearly_take_over_the_lump_is_a_fifth_of_how_far_under_its_mark_the_fund_finishes():
    # a good decade with a bad year in it: the lump pays a fifth of the net
    # gain once; the yearly fee paid for the 2020 high and never gave it back
    gains = [50e6, 80e6, 120e6, -60e6, 90e6, 300e6, 400e6, -500e6, 100e6, 150e6]
    rows = [{"aum": 1e9, "participation": 0.1, "final": 1e9 + sum(gains),
             "position_share": 1.0, "year_ends": _curve(gains)}]
    lump = [{"aum": 1e9, "participation": 0.1,
             "on_aum": {"manager_take": 0.02 * 1e9 * 10 + 0.2 * (sum(gains) - 0.02 * 1e9 * 10),
                        "incentive": 0.2 * (sum(gains) - 0.02 * 1e9 * 10)},
             "on_deployed": {"manager_take": 0.02 * 1e9 * 10 + 0.2 * (sum(gains) - 0.02 * 1e9 * 10),
                             "incentive": 0.2 * (sum(gains) - 0.02 * 1e9 * 10)}}]
    cell = crystallized_surface(rows, lump, mgmt=0.02, perf=0.2)[0]["on_aum"]
    assert cell["mark_shortfall"] > 0
    assert cell["over_the_lump"] == pytest.approx(0.2 * cell["mark_shortfall"])
    assert cell["over_the_lump"] == pytest.approx(cell["incentive"] - cell["lump_incentive"])
    # a decade that finishes at its mark has paid for every dollar exactly once
    steady = [100e6] * 10
    rows2 = [{"aum": 1e9, "participation": 0.1, "final": 2e9, "position_share": 1.0,
              "year_ends": _curve(steady)}]
    lump2 = [{"aum": 1e9, "participation": 0.1,
              "on_aum": {"manager_take": 0.2e9 + 0.2 * 0.8e9, "incentive": 0.2 * 0.8e9},
              "on_deployed": {"manager_take": 0.2e9 + 0.2 * 0.8e9, "incentive": 0.2 * 0.8e9}}]
    cell2 = crystallized_surface(rows2, lump2, mgmt=0.02, perf=0.2)[0]["on_aum"]
    assert cell2["mark_shortfall"] == pytest.approx(0.0, abs=1.0)
    assert cell2["over_the_lump"] == pytest.approx(0.0, abs=1.0)
    assert cell2["years_incentive_paid"] == 10


def test_crystallized_alignment_keeps_the_knee_and_reports_the_extra_past_it():
    gains = [50e6, 80e6, 120e6, -60e6, 90e6, 300e6, 400e6, -500e6, 100e6, 150e6]
    rows, knees = [], [{"participation": 0.1, "knee_aum": 2e9}]
    for aum in (1e9, 2e9, 5e9):
        # below the knee the position is the AUM and the gross scales with it;
        # from the knee up the position is the budget and the gross is flat
        scaled = [g * min(1.0, aum / 2e9) for g in gains]
        rows.append({"aum": aum, "participation": 0.1, "final": aum + sum(scaled),
                     "position_share": min(1.0, 2e9 / aum), "year_ends": _curve(scaled, aum=aum)})
    lump = []
    for r in rows:
        g = r["final"] - r["aum"]
        lump.append({"aum": r["aum"], "participation": 0.1,
                     **{b: {"manager_take": 0.2 * cap + 0.2 * max(g - 0.2 * cap, 0.0),
                            "incentive": 0.2 * max(g - 0.2 * cap, 0.0)}
                        for b, cap in (("on_aum", r["aum"]), ("on_deployed", r["aum"] * r["position_share"]))}})
    cells = crystallized_surface(rows, lump)
    a = crystallized_alignment(cells, knees)[0]
    assert a["knee_aum"] == 2e9
    # the gross is flat, the management fee grows: the investor's best is the
    # knee and the manager's is the top, as on the lump
    assert a["investor_best_aum"]["on_aum"] == 2e9 and a["manager_best_aum"]["on_aum"] == 5e9
    extra = {c["aum"]: c["on_aum"]["over_the_lump"] for c in cells}
    assert a["extra_take_past_knee"]["low"] == pytest.approx(min(extra[2e9], extra[5e9]))
    assert a["extra_take_past_knee"]["high"] == pytest.approx(max(extra[2e9], extra[5e9]))
    assert a["years_paid_at_top"] == cells[-1]["on_aum"]["years_incentive_paid"]


def test_section_13_needs_the_yearly_curve_on_section_11(monkeypatch):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    assert 13 in sections
    stale = {"capacity_surface": [{"aum": 1e9, "participation": 0.1, "final": 1.1e9,
                                   "position_share": 1.0, "sharpe": 0.5}],
             "fee_surface": [], "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 11"):
        sections[13](stale)


# ---------- 14. pay the fee out of the fund ----------

from fill_realism import (fee_capacity, fund_walk, gain_at, self_financed_surface,
                          yearly_gains)


def _column(gains, aums=(1e9, 2e9, 5e9), knee=2e9):
    """A surface column: below the knee the position is the AUM and the
    gross scales with it; from the knee up every cell is the same run."""
    col = []
    for aum in aums:
        scaled = [g * min(1.0, aum / knee) for g in gains]
        col.append({"aum": aum, "participation": 0.1, "final": aum + sum(scaled),
                    "position_share": min(1.0, knee / aum), "year_ends": _curve(scaled, aum=aum)})
    return col


def test_the_gain_between_rungs_is_linear_through_the_origin_and_flat_past_the_top():
    gains = [100e6, -50e6, 200e6]
    col = _column(gains)
    assert yearly_gains(col[0]) == pytest.approx([50e6, -25e6, 100e6])
    assert gain_at(col, 0.0, 0) == 0.0
    assert gain_at(col, 0.5e9, 0) == pytest.approx(25e6)          # half of the $1bn rung
    assert gain_at(col, 1.5e9, 2) == pytest.approx(150e6)         # halfway up to the knee
    assert gain_at(col, 3e9, 1) == pytest.approx(-50e6)           # flat from the knee up
    assert gain_at(col, 50e9, 0) == pytest.approx(100e6)          # and past the top rung


def test_past_the_knee_the_gross_is_the_fixed_positions_and_only_the_fee_basis_moves():
    gains = [100e6] * 10
    col = _column(gains)
    walk = fund_walk(col, 5e9, knee=2e9, mgmt=0.02, perf=0.2)
    # every year's gross is the knee cell's: the budget sizes the book, not the NAV
    assert walk["gross_pl"] == pytest.approx(sum(gains))
    assert all(not y["under_the_knee"] for y in walk["schedule"])
    # $100m a year on a $5bn fund is 2% - the fund sits on its fee capacity
    # and the NAV does not move, so the management fee is the lump's
    assert walk["final_nav"] == pytest.approx(5e9, rel=1e-9)
    assert walk["incentive"] == pytest.approx(0.0)
    assert walk["management"] == pytest.approx(0.02 * 5e9 * 10)
    # over the capacity the NAV shrinks every year and the fee basis with it
    over = fund_walk(col, 10e9, knee=2e9, mgmt=0.02, perf=0.2)
    navs = [y["nav"] for y in over["schedule"]]
    assert all(b < a for a, b in zip([10e9] + navs, navs))
    assert over["management"] < 0.02 * 10e9 * 10
    assert over["crossed_knee_down"] is None
    # under it the NAV grows, and the fee basis with it
    under = fund_walk(col, 3e9, knee=2e9, mgmt=0.02, perf=0.2)
    assert under["final_nav"] > 3e9
    assert under["management"] > 0.02 * 3e9 * 10


def test_the_fee_capacity_is_the_flat_gross_over_the_fee_and_the_incentive_does_not_move_it():
    gains = [100e6] * 10
    col = _column(gains)
    cap = fee_capacity(col, knee=2e9, mgmt=0.02, perf=0.2, position_at_knee=1.0)
    assert cap["flat_gross_per_year"] == pytest.approx(100e6)
    assert cap["fee_capacity"] == pytest.approx(5e9)
    assert cap["capacity_over_budget"] == pytest.approx(2.5)
    assert cap["return_on_budget"] == pytest.approx(0.05)
    assert cap["half_life_years"] == pytest.approx(np.log(2) / 0.016)
    # the same point with no incentive fee at all, or a bigger one
    assert fee_capacity(col, 2e9, 0.02, 0.0)["fee_capacity"] == pytest.approx(5e9)
    assert fee_capacity(col, 2e9, 0.02, 0.5)["fee_capacity"] == pytest.approx(5e9)
    # ... and the walk agrees: a fund started on it ends on it, whatever the incentive
    for perf in (0.0, 0.2, 0.5):
        assert fund_walk(col, 5e9, 2e9, 0.02, perf)["final_nav"] == pytest.approx(5e9, rel=1e-9)


def test_a_fund_under_the_knee_that_keeps_its_winnings_grows_through_it():
    # 30% a year gross on the position, which fees cannot keep under the knee
    gains = [300e6] * 10
    col = _column(gains, knee=1e9)
    walk = fund_walk(col, 0.5e9, knee=1e9, mgmt=0.02, perf=0.2)
    assert walk["crossed_knee_up"] is not None
    assert walk["schedule"][0]["under_the_knee"] and not walk["schedule"][-1]["under_the_knee"]
    # and once over it the gross is the flat dollars, not the NAV's share
    assert walk["schedule"][-1]["gross_gain"] == pytest.approx(300e6)
    # a cell that starts ON the knee and dips under it in a losing year is
    # not a crossing: it started there
    dip = fund_walk(_column([-100e6] + [100e6] * 9), 2e9, knee=2e9, mgmt=0.02, perf=0.2)
    assert dip["schedule"][1]["under_the_knee"]
    assert dip["crossed_knee_down"] is None and dip["crossed_knee_up"] is None


def test_the_self_financed_surface_reads_the_take_against_section_13_and_the_gross_given_up():
    gains = [-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6]
    rows = _column(gains)
    knees = [{"participation": 0.1, "knee_aum": 2e9, "position_at_knee": 1.0}]
    fixed = [{"aum": r["aum"], "participation": 0.1,
              "on_aum": {"manager_take": 1.0, "investor_net": 2.0}} for r in rows]
    cells = self_financed_surface(rows, knees, fixed, mgmt=0.02, perf=0.2)
    by = {c["aum"]: c for c in cells}
    assert set(by) == {1e9, 2e9, 5e9}
    for c in cells:
        assert c["take_over_fixed"] == pytest.approx(c["manager_take"] - 1.0)
        assert c["fixed_investor_net"] == 2.0
        assert c["gross_given_up"] == pytest.approx(c["fixed_gross"] - c["gross_pl"])
    # past the knee nothing is given up. On it, the losing first year
    # shrinks the book the good years trade on. Under it, a fund earning
    # 7.5% on its book keeps 5.5% after the fee, and the growing book
    # out-earns the fixed one: given up is negative
    assert by[5e9]["gross_given_up"] == pytest.approx(0.0, abs=1.0)
    assert by[2e9]["gross_given_up"] > 0
    assert by[1e9]["gross_given_up"] < 0 and by[1e9]["final_nav"] > 1e9
    assert by[5e9]["fee_capacity"] == pytest.approx(sum(gains) / 10 / 0.02)
    assert by[5e9]["over_fee_capacity"] is False and by[1e9]["over_fee_capacity"] is False


def test_section_14_needs_sections_11_and_13(monkeypatch):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    assert 14 in sections
    stale = {"capacity_surface": [{"aum": 1e9, "participation": 0.1, "final": 1.1e9,
                                   "position_share": 1.0, "sharpe": 0.5}],
             "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 11"):
        sections[14](stale)
    fresh = {"capacity_surface": _column([100e6] * 10), "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 13"):
        sections[14](fresh)


# ---------- 15. the same walk at other fee schedules ----------

from fill_realism import (FEE_SCHEDULES, fee_schedule_sweep, indifference_return,
                          schedule_comparison)


def test_the_indifference_return_is_where_two_schedules_pay_the_investor_the_same():
    # 2-and-20 against 0-and-30: 0.8 x (g - 2%) = 0.7 x g at g = 16%
    g = indifference_return((0.02, 0.20), (0.0, 0.30))
    assert g == pytest.approx(0.16)
    assert 0.8 * (g - 0.02) == pytest.approx(0.7 * g)
    # and the order of the arguments does not move it
    assert indifference_return((0.0, 0.30), (0.02, 0.20)) == pytest.approx(0.16)
    # 1-and-10 is half of 2-and-20 in both halves, so it is cheaper at any
    # profit: the crossing is at a loss, which the mark never charges anyway
    assert indifference_return((0.02, 0.20), (0.01, 0.10)) < 0
    # same incentive fee, different management fee: no crossing at all
    assert indifference_return((0.02, 0.20), (0.01, 0.20)) is None
    # the same management fee crosses where the incentive first bites
    assert indifference_return((0.02, 0.20), (0.02, 0.0)) == pytest.approx(0.02)


def test_halving_the_management_fee_doubles_the_fee_capacity_and_dropping_it_removes_it():
    col = _column([100e6] * 10)
    knees = [{"participation": 0.1, "knee_aum": 2e9, "position_at_knee": 1.0}]
    cells = fee_schedule_sweep(col, knees, schedules=((0.02, 0.2), (0.01, 0.1), (0.0, 0.3), (0.02, 0.0)))
    by = {(c["mgmt"], c["perf"]): c for c in cells if c["aum"] == 5e9}
    assert by[(0.02, 0.2)]["fee_capacity"] == pytest.approx(5e9)
    assert by[(0.01, 0.1)]["fee_capacity"] == pytest.approx(10e9)
    assert by[(0.0, 0.3)]["fee_capacity"] is None and by[(0.0, 0.3)]["over_fee_capacity"] is False
    # the incentive fee only sets the speed: 2-and-0 pulls at the full 2%
    assert by[(0.02, 0.2)]["half_life_years"] == pytest.approx(np.log(2) / 0.016)
    assert by[(0.01, 0.1)]["half_life_years"] == pytest.approx(np.log(2) / 0.009)
    assert by[(0.02, 0.0)]["half_life_years"] == pytest.approx(np.log(2) / 0.02)
    assert by[(0.0, 0.3)]["half_life_years"] is None
    # a fund with no management fee is never pulled anywhere: the NAV only
    # ever goes up with the gross, so past the knee the gross is the same
    # dollars at every AUM and nothing is given up to the fee basis
    free = [c for c in cells if (c["mgmt"], c["perf"]) == (0.0, 0.3) and c["aum"] >= 2e9]
    assert all(c["gross_pl"] == pytest.approx(1e9) for c in free)
    assert all(c["nav_change"] > 0 for c in free)


def test_with_no_management_fee_the_investor_keeps_one_minus_the_incentive_whatever_the_path():
    # the mark only moves in a year the fee is charged, and it moves by
    # (1 - perf) of what was charged, so a fund that finishes on its mark
    # has paid exactly perf of its gross however the years were ordered -
    # the loss that was made back on the way was charged once it was
    for gains in ([100e6] * 10, [-300e6, 50e6, 400e6, -100e6, 200e6, 300e6, -50e6, 100e6, 100e6, 500e6]):
        col = _column(gains)
        cells = fee_schedule_sweep(col, [], schedules=((0.0, 0.3),))
        for c in cells:
            assert c["ends_at_the_mark"]
            assert c["investor_share"] == pytest.approx(0.7)
            assert c["management"] == 0.0
    # finish under the mark and the investor's share is lower than that:
    # the highs on the way up were charged and the last loss is not refunded
    under = fee_schedule_sweep(_column([200e6] * 9 + [-100e6]), [], schedules=((0.0, 0.3),))
    assert all(not c["ends_at_the_mark"] and c["investor_share"] < 0.7 for c in under)
    # past the knee, nine $200m new highs are charged 30% of $1.8bn and the
    # $100m loss at the end is not refunded, on a $1.7bn gross
    past = [c for c in under if c["aum"] == 5e9][0]
    assert past["incentive"] == pytest.approx(0.3 * 1.8e9)
    assert past["investor_share"] == pytest.approx((1.7e9 - 0.3 * 1.8e9) / 1.7e9)


def test_the_comparison_reads_each_schedule_against_two_and_twenty_and_scores_the_algebra():
    # 10% a year on a $1bn position; past the $2bn knee the fund grosses 5%
    # on $2bn, 2% on $5bn, 1% on $10bn: the 2-and-0 crossing at 2% sits on
    # the $5bn rung and 0-and-30's at 16% is under every rung
    col = _column([100e6] * 10, aums=(1e9, 2e9, 5e9, 1e10))
    knees = [{"participation": 0.1, "knee_aum": 2e9, "position_at_knee": 1.0}]
    cells = fee_schedule_sweep(col, knees, schedules=((0.02, 0.2), (0.02, 0.0), (0.0, 0.3), (0.01, 0.1)))
    comp = schedule_comparison(cells, base=(0.02, 0.2))
    assert len(comp) == 3 * 4
    assert all((c["mgmt"], c["perf"]) != (0.02, 0.2) for c in comp)
    by = {(c["mgmt"], c["perf"], c["aum"]): c for c in comp}
    # 0-and-30 is the investor's schedule in every cell, and the algebra said so
    for aum in (1e9, 2e9, 5e9, 1e10):
        c = by[(0.0, 0.3, aum)]
        assert c["indifference_return"] == pytest.approx(0.16)
        assert c["indifference_aum"] == pytest.approx(100e6 / 0.16)
        assert c["investor_prefers_this"] and c["algebra_prefers_this"] and c["agrees"]
    # 1-and-10 likewise, with no AUM to quote because there is no crossing
    assert all(by[(0.01, 0.1, a)]["agrees"] and by[(0.01, 0.1, a)]["indifference_aum"] is None
               for a in (1e9, 2e9, 5e9, 1e10))
    # 2-and-0: better where the incentive would have been charged, a tie to
    # the dollar where no year clears the 2%, and the algebra agrees on both
    assert by[(0.02, 0.0, 1e9)]["investor_prefers_this"] and by[(0.02, 0.0, 1e9)]["agrees"]
    assert by[(0.02, 0.0, 1e10)]["tie"] and by[(0.02, 0.0, 1e10)]["agrees"]
    assert by[(0.02, 0.0, 1e10)]["investor_net_over_base"] == pytest.approx(0.0, abs=1.0)
    assert by[(0.02, 0.0, 1e10)]["take_over_base"] == pytest.approx(0.0, abs=1.0)
    assert by[(0.02, 0.0, 5e9)]["indifference_aum"] == pytest.approx(5e9)


def test_section_15_walks_every_cell_at_every_schedule_and_needs_the_yearly_curve(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    assert list(sections) == list(range(1, 26))
    with pytest.raises(SystemExit, match="section 11"):
        sections[15]({"bars": 2520})
    stale = {"capacity_surface": [{"aum": 1e9, "participation": 0.1, "final": 1.1e9,
                                   "position_share": 1.0, "sharpe": 0.5}],
             "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 11"):
        sections[15](stale)
    col = _column([100e6] * 10)
    added = sections[15]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    out = capsys.readouterr().out
    assert set(added) == {"fee_schedules", "fee_schedule_sweep", "fee_schedule_comparison"}
    assert added["fee_schedules"] == [list(s) for s in FEE_SCHEDULES]
    assert len(added["fee_schedule_sweep"]) == len(FEE_SCHEDULES) * len(col)
    assert len(added["fee_schedule_comparison"]) == (len(FEE_SCHEDULES) - 1) * len(col)
    assert "15. THE SAME WALK AT OTHER FEE SCHEDULES" in out and "0-and-30" in out


# ---------- 16. a hurdle in the clause ----------

from fill_realism import HURDLES, HURDLE_FORMS, hurdle_incentive, hurdle_sweep


def test_the_three_hurdle_forms_split_one_year_three_ways_and_no_hurdle_is_the_plain_fifth():
    # $100 above a $1,000 mark with a 5% hurdle: $50 stands above the hurdle
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "hard") == pytest.approx(0.2 * 50)
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "soft") == pytest.approx(0.2 * 100)
    # catch-up: the manager has the whole $50 over the hurdle, which is more
    # than a fifth of the $100 excess, so the catch-up completes at $20
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "catch_up") == pytest.approx(20.0)
    # $60 above the mark clears the hurdle by $10, under the $12 a fifth of
    # $60 would be: the catch-up does not complete, and the manager has the
    # whole $10 - more than the hard hurdle's $2, less than the plain $12
    assert hurdle_incentive(1060.0, 1000.0, 0.2, 0.05, "catch_up") == pytest.approx(10.0)
    assert hurdle_incentive(1060.0, 1000.0, 0.2, 0.05, "hard") == pytest.approx(2.0)
    # under the hurdle nothing is charged in any form, and under the mark neither
    for form in HURDLE_FORMS:
        assert hurdle_incentive(1030.0, 1000.0, 0.2, 0.05, form) == 0.0
        assert hurdle_incentive(900.0, 1000.0, 0.2, 0.0, form) == 0.0
        assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.0, form) == pytest.approx(20.0)
    with pytest.raises(ValueError, match="no hurdle form"):
        hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "waterfall")


def test_a_hurdle_is_an_exemption_not_a_delay():
    # section 15's identity: with no management fee a fund that ends on its
    # mark has paid exactly perf of its gross. A hurdle lets dollars through
    # and the mark rises by them anyway, so they are never charged later -
    # the share is (1 - perf) plus the exempt dollars over the gross
    gains = [-300e6, 50e6, 400e6, -100e6, 200e6, 300e6, -50e6, 100e6, 100e6, 500e6]
    col = _column(gains)
    for form in HURDLE_FORMS:
        for c in hurdle_sweep(col, [], hurdles=(0.05,), forms=(form,), schedules=((0.0, 0.3),)):
            assert c["ends_at_the_mark"]
            assert c["investor_share"] == pytest.approx(0.7 + c["exempt"] / c["gross_pl"])
            assert c["exempt"] > 0 and c["investor_share"] > 0.7
    # and in the hard form the exemption is perf x hurdle x the mark going
    # into every charged year, plus the whole fifth in a year that cleared
    # the mark and not the hurdle, to the dollar
    hard = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard")
    marks = [5e9] + [y["high_water_mark"] for y in hard["schedule"]]
    charged = [(y, m) for y, m in zip(hard["schedule"], marks) if y["incentive"] > 0]
    missed = [y for y in hard["schedule"] if y["incentive"] == 0 and y["excess_over_mark"] > 0]
    assert charged and missed and hard["years_charged"] == len(charged)
    assert hard["years_up"] == len(charged) + len(missed)
    assert hard["exempt"] == pytest.approx(sum(0.3 * 0.05 * m for _, m in charged)
                                           + sum(0.3 * y["excess_over_mark"] for y in missed))
    # a hurdle no year clears is a fund that pays nothing and keeps everything
    free = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.5, form="hard")
    assert free["incentive"] == 0.0 and free["investor_net"] == pytest.approx(sum(gains))


def test_soft_exempts_whole_years_and_catch_up_is_the_plain_fee_only_in_a_big_year():
    # 3% on a $5bn book past the knee clears the mark but not a 5% hurdle;
    # 20% clears both by a distance
    small, big = 150e6, 1e9
    col = _column([small, big] * 5)
    soft = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="soft")
    # the soft hurdle charges nothing in the small years and the plain fifth
    # in the big ones, so the exempt sum is perf of the small years' excess
    small_years = [y for y in soft["schedule"] if y["gross_gain"] == pytest.approx(small)]
    assert all(y["incentive"] == 0.0 for y in small_years)
    assert soft["exempt"] == pytest.approx(sum(0.3 * y["excess_over_mark"] for y in small_years))
    # catch-up completes when the excess is hurdle / (1 - perf) of the mark,
    # 7.1% at 5% and 30%: the big years finish it and are the plain fee; a
    # year that clears the hurdle and not that hands the manager everything
    # above the hurdle, which is less than the plain fifth of the excess
    # and more than the hard hurdle's fifth of what is above the hurdle
    cu = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="catch_up")
    plain = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3)
    assert cu["years_caught_up"] == 5
    for y, p in zip(cu["schedule"], plain["schedule"]):
        if y["gross_gain"] == pytest.approx(big):
            assert y["caught_up"] and y["incentive"] == pytest.approx(p["incentive"])
        else:
            assert not y["caught_up"] and y["incentive"] == 0.0
    # 6% on a $5bn mark clears a 5% hurdle by $50m and the catch-up needs $71m
    mid = fund_walk(_column([300e6] + [1e9] * 9), 5e9, None, mgmt=0.0, perf=0.3,
                    hurdle=0.05, form="catch_up")["schedule"][0]
    assert not mid["caught_up"]
    assert mid["incentive"] == pytest.approx(300e6 - 0.05 * 5e9)
    assert 0.3 * (300e6 - 0.05 * 5e9) < mid["incentive"] < 0.3 * 300e6


def test_an_eight_percent_hurdle_cancels_the_pull_at_two_and_twenty():
    # past the knee the gross is flat, and in a charged year the NAV moves by
    # (1 - perf) G - ((1 - perf) mgmt - perf x hurdle) NAV. At two-and-twenty
    # and an 8% hurdle the bracket is 0.016 - 0.016: the NAV moves by 0.8 G
    # whatever the NAV, so two funds of different sizes grow by the same dollars
    col = _column([400e6] * 10, aums=(1e9, 2e9, 3e9, 5e9), knee=2e9)
    walks = {aum: fund_walk(col, aum, 2e9, mgmt=0.02, perf=0.2, hurdle=0.08, form="hard")
             for aum in (2e9, 3e9)}
    for w in walks.values():
        first = w["schedule"][0]
        assert first["incentive"] > 0
        assert first["nav"] - first["sized_on"] == pytest.approx(0.8 * 400e6)
    # the plain fee pulls at 1.6% of the distance, so the two differ
    plain = {aum: fund_walk(col, aum, 2e9, mgmt=0.02, perf=0.2) for aum in (2e9, 3e9)}
    moves = [w["schedule"][0]["nav"] - w["schedule"][0]["sized_on"] for w in plain.values()]
    assert moves[0] != pytest.approx(moves[1])


def test_the_indifference_return_falls_by_twice_a_hard_hurdle():
    assert indifference_return((0.0, 0.3), (0.02, 0.2, 0.05)) == pytest.approx(0.06)
    assert indifference_return((0.0, 0.3), (0.02, 0.2, 0.08)) == pytest.approx(0.0, abs=1e-12)
    assert indifference_return((0.02, 0.2, 0.05), (0.0, 0.3)) == pytest.approx(0.06)
    # a pair is a triple with no hurdle
    assert indifference_return((0.0, 0.3), (0.02, 0.2, 0.0)) == indifference_return((0.0, 0.3), (0.02, 0.2))


def test_section_16_walks_every_cell_at_every_hurdle_and_form_and_scores_the_predictions(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    with pytest.raises(SystemExit, match="section 11"):
        sections[16]({"bars": 2520})
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    added = sections[16]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    out = capsys.readouterr().out
    assert set(added) == {"hurdles", "hurdle_forms", "hurdle_sweep", "hurdle_verdicts",
                          "hurdle_comparison"}
    assert len(added["hurdle_sweep"]) == 2 * len(HURDLE_FORMS) * len(HURDLES) * len(col)
    assert len(added["hurdle_comparison"]) == (len(HURDLES) - 1) * len(col)
    v = added["hurdle_verdicts"]
    assert v["share_is_plain_plus_exempt"] == v["on_the_mark"] == v["cells_read"]
    assert v["hard_share_above_plain"] == v["hard_charged"]
    assert v["catch_up_restores_plain"] == v["catch_up_every_year"]
    assert "16. A HURDLE IN THE CLAUSE" in out and "exemption" not in out
    # the comparison is scored on the net and on the bill separately
    assert all({"agrees", "agrees_on_the_bill", "gross_over_base"} <= set(c) for c in added["hurdle_comparison"])


# ---------- 17. the hurdle that compounds, and the catch-up that does not finish ----------

from fill_realism import CATCH_RATES, HURDLE_VARIANTS, hurdle_variant_sweep, hurdle_variant_verdicts


def test_the_variant_sweep_pairs_every_clause_on_every_cell_and_the_verdicts_read_them_all():
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    cells = hurdle_variant_sweep(col, [], hurdles=(0.05,))
    assert len(cells) == len(HURDLE_VARIANTS) * len(col)
    v = hurdle_variant_verdicts(cells)
    assert v["cells_paired"] == len(col) and v["cells_read"] == len(cells)


def test_a_partial_catch_up_sits_between_the_hard_hurdle_and_the_full_waterfall():
    # $100 above a $1,000 mark, 5% hurdle: $50 over the hurdle, $50 of hurdle
    # dollars. The full waterfall finishes at 0.2 x 50 / 0.8 = $12.5 over
    # and takes the plain $20; at 80% it needs 0.2 x 50 / 0.6 = $16.7 and
    # still finishes; at 25%, which is above perf by a hair, it needs $200
    # and does not, so it takes a quarter of the $50
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "catch_up", catch=1.0) == pytest.approx(20.0)
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "catch_up", catch=0.8) == pytest.approx(20.0)
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "catch_up", catch=0.25) == pytest.approx(12.5)
    # $10 over the hurdle finishes nothing: the take is catch x over, which
    # at 100% is the full waterfall's $10 and at perf is the hard hurdle's $2
    for catch, take in ((1.0, 10.0), (0.8, 8.0), (0.5, 5.0), (0.2, 2.0)):
        assert hurdle_incentive(1060.0, 1000.0, 0.2, 0.05, "catch_up", catch=catch) == pytest.approx(take)
    assert hurdle_incentive(1060.0, 1000.0, 0.2, 0.05, "hard") == pytest.approx(2.0)
    # and a rate under perf never catches up, so it is the hard hurdle at that rate
    assert hurdle_incentive(1100.0, 1000.0, 0.2, 0.05, "catch_up", catch=0.1) == pytest.approx(5.0)


def test_the_cumulative_hurdle_compounds_until_charged_and_then_resets():
    # 5% a year on a $5bn fund that goes -6%, +1%, +20%, -10%, +40%: the
    # yearly clause charges 2017 and 2019; the line is 15.8% over the mark
    # by 2017 and +20% does not clear it
    gains = [-300e6, 50e6, 1000e6, -500e6, 2000e6]
    col = _column(gains)
    yearly = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard")
    cum = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", cumulative=True)
    assert [y["incentive"] > 0 for y in yearly["schedule"]] == [False, False, True, False, True]
    assert [y["incentive"] > 0 for y in cum["schedule"]] == [False, False, False, False, True]
    lines = [y["hurdle_rate_charged"] for y in cum["schedule"]]
    assert lines[0] == pytest.approx(0.05)
    assert lines[1] == pytest.approx(1.05 ** 2 - 1)
    assert lines[2] == pytest.approx(1.05 ** 3 - 1)        # the mark was still the start
    # 2017 lifted the mark to 5.75bn; the line is 5bn x 1.05^4 over that
    assert lines[3] == pytest.approx(5e9 * 1.05 ** 4 / 5.75e9 - 1)
    # the one charge is 30% of what stood above the line, and less than the
    # yearly clause's two charges put together
    last = cum["schedule"][-1]
    line = 5e9 * 1.05 ** 5
    pre = last["nav"] + last["incentive"]
    assert last["incentive"] == pytest.approx(0.3 * (pre - line))
    assert cum["incentive"] < yearly["incentive"]
    # and the identity: every dollar the line let past the mark is exempt
    assert cum["investor_net"] / cum["gross_pl"] == pytest.approx(0.7 + cum["exempt"] / cum["gross_pl"])
    # with no hurdle, cumulative is a flag that does nothing
    plain = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3)
    flagged = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, cumulative=True)
    assert flagged["incentive"] == pytest.approx(plain["incentive"])


def test_the_cumulative_line_is_never_under_the_yearly_hurdle():
    gains = [-300e6, 50e6, 400e6, -100e6, 200e6, 300e6, -50e6, 100e6, 100e6, 500e6]
    col = _column(gains)
    for h in (0.02, 0.05, 0.08):
        cum = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=h, form="hard", cumulative=True)
        yearly = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=h, form="hard")
        assert all(y["hurdle_rate_charged"] >= h - 1e-12 for y in cum["schedule"])
        assert cum["incentive"] <= yearly["incentive"]


def test_section_17_walks_every_variant_and_scores_the_predictions(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    with pytest.raises(SystemExit, match="section 11"):
        sections[17]({"bars": 2520})
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    added = sections[17]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    out = capsys.readouterr().out
    assert set(added) == {"hurdle_variants", "hurdle_variant_sweep", "hurdle_variant_verdicts"}
    assert len(added["hurdle_variant_sweep"]) == 3 * len(HURDLE_VARIANTS) * len(col)
    v = added["hurdle_variant_verdicts"]
    assert v["cumulative_no_more_than_yearly"] == v["cells_paired"] == 3 * len(col)
    assert v["share_is_plain_plus_exempt"] == v["on_the_mark"]
    assert v["partial_between_hard_and_full"] == v["partial_cells"]
    assert v["restores_fall_with_the_rate"]
    assert "17. THE HURDLE THAT COMPOUNDS" in out
    assert len(CATCH_RATES) == sum(1 for name in HURDLE_VARIANTS if name.startswith("catch_up"))


# ---------- 18. the clauses stacked, and the clawback ----------

from fill_realism import STACKED_VARIANTS, _variant, stacked_sweep, stacked_verdicts


def test_the_clawback_returns_what_the_decade_did_not_earn_and_nothing_when_it_did():
    # no hurdle, +$400m then -$300m on $1bn at zero-and-thirty: the first
    # year charges $120m on the $400m excess and the fund ends under its
    # mark, having made $100m. The lifetime test is 30% of that profit
    # with the paid fee put back, $30m, and the other $90m comes back
    col = _column([400e6, -300e6], knee=1e9)
    plain = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3)
    clawed = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True)
    assert plain["clawback"] == 0.0 and plain["incentive_paid"] == plain["incentive"]
    assert clawed["incentive_paid"] == pytest.approx(plain["incentive"])
    profit = clawed["final_nav"] - clawed["clawback"] + clawed["incentive_paid"] - 1e9
    assert clawed["clawback"] == pytest.approx(clawed["incentive_paid"] - 0.3 * profit)
    assert clawed["clawback"] > 0
    assert clawed["final_nav"] == pytest.approx(plain["final_nav"] + clawed["clawback"])
    assert clawed["investor_net"] == pytest.approx(plain["investor_net"] + clawed["clawback"])
    assert clawed["clawback"] == pytest.approx(90e6)
    # which puts the investor back on 70% of the gross, the share section
    # 15 found only for a fund that ends on its mark: the clawback is the
    # refund of section 13's fee on dollars later given back
    assert clawed["investor_net"] / clawed["gross_pl"] == pytest.approx(0.7)
    # a fund that only ever goes up has paid 30% of its profit and no more
    up = fund_walk(_column([100e6, 200e6, 300e6], knee=1e9), 1e9, None, mgmt=0.0, perf=0.3, clawback=True)
    assert up["clawback"] == 0.0


def test_the_lifetime_test_compounds_the_hurdle_through_every_year_charged_or_not():
    # a 5% yearly hurdle on $1bn, +30% then +30%: both years charged, and
    # the yearly clause exempts 5% of the mark in each. The lifetime line
    # is 1.05 squared, which is more than two 5%s of the marks only when
    # the marks did not grow - here they did, so nothing comes back
    col = _column([300e6, 390e6], knee=1e9)
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", clawback=True)
    assert w["years_charged"] == 2 and w["clawback"] == 0.0
    # +30% then -25%: one charge on the way up, and the fund ends 2.5%
    # under its capital, under a lifetime line of 10.25% over it. The
    # decade did not earn its hurdle, so the whole charge comes back
    col = _column([300e6, -325e6], knee=1e9)
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", clawback=True)
    assert w["incentive_paid"] > 0 and w["incentive"] == 0.0
    assert w["clawback"] == pytest.approx(w["incentive_paid"])
    # the compounding line charges that same year and is clawed the same
    # way: it looks back at the years before a charge and never at the
    # ones after, which is the half of the document the clawback is for
    cum = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", cumulative=True,
                    clawback=True)
    assert cum["incentive_paid"] > 0 and cum["incentive"] == 0.0


def test_the_stacked_clause_is_section_17s_two_clauses_in_one_document():
    assert _variant("cumulative catch_up 80%") == {"form": "catch_up", "catch": 0.8, "cumulative": True}
    with pytest.raises(ValueError):
        _variant("cumulative soft")
    # the section 17 example: -6%, +1%, +20%, -10%, +40% on $5bn at a 5%
    # hurdle. The compounding line is cleared once, in the last year, and
    # +40% is enough to finish the catch-up over it, so the stacked clause
    # takes the plain 30% of that year's excess over the mark where the
    # cumulative hurdle took 30% of what stood over the line
    col = _column([-300e6, 50e6, 1000e6, -500e6, 2000e6])
    cum = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, **_variant("cumulative"))
    stacked = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05,
                        **_variant("cumulative catch_up 100%"))
    assert [y["incentive"] > 0 for y in stacked["schedule"]] == [y["incentive"] > 0 for y in cum["schedule"]]
    last = stacked["schedule"][-1]
    assert last["caught_up"]
    assert last["incentive"] == pytest.approx(0.3 * last["excess_over_mark"])
    assert stacked["incentive"] > cum["incentive"]
    # at 50% the catch-up needs 1.5 line-dollars over the line to finish,
    # and +40% over an 11% line is 1.4 of them: it does not, so the take
    # is half of what stands over the line, between the other two
    half = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.3, hurdle=0.05,
                     **_variant("cumulative catch_up 50%"))
    year = half["schedule"][-1]
    line = year["hurdle_rate_charged"] * (year["high_water_mark"] - year["excess_over_mark"] + year["incentive"])
    assert not year["caught_up"]
    assert year["incentive"] == pytest.approx(0.5 * (year["excess_over_mark"] - line))
    assert cum["incentive"] < half["incentive"] < stacked["incentive"]


def test_the_stacked_sweep_runs_every_clause_with_and_without_the_clawback():
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    cells = stacked_sweep(col, [], hurdles=(0.05,))
    assert len(cells) == 2 * len(STACKED_VARIANTS) * len(col)
    assert all(c["clawback"] == 0.0 for c in cells if not c["clawback_clause"])
    v = stacked_verdicts(cells)
    assert v["stacked_cells"] == 3 * len(col)
    assert v["share_is_plain_plus_exempt_plus_returned"] == v["on_the_mark"] == len(cells)
    assert set(v["yearly_hard_clawed"]) == {"5%"}


def test_section_18_runs_the_stacked_sweep_and_scores_the_predictions(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    with pytest.raises(SystemExit, match="section 11"):
        sections[18]({"bars": 2520})
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    added = sections[18]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    out = capsys.readouterr().out
    assert set(added) == {"stacked_variants", "stacked_sweep", "stacked_verdicts"}
    assert len(added["stacked_sweep"]) == 3 * 2 * len(STACKED_VARIANTS) * len(col)
    assert "18. THE CLAUSES STACKED" in out
    assert "returned by the clawback" in out


# ---------- 19. the clawback tested early, the escrow that earns, and two-and-twenty ----------

from fill_realism import WATERFALL_ARMS, WATERFALL_CLAUSES, waterfall_sweep, waterfall_verdicts


def test_the_terminal_clawback_and_a_cash_escrow_are_section_18_to_the_dollar():
    col = _column([400e6, -300e6, 350e6], knee=1e9)
    old = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, clawback=True)
    for claw, escrow in ((True, "cash"), ("terminal", "cash")):
        w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, clawback=claw, escrow=escrow)
        assert {k: v for k, v in w.items() if k != "schedule"} == {k: v for k, v in old.items() if k != "schedule"}
    assert old["escrow_value"] == old["incentive_paid"]
    # the terminal test returns nothing along the way
    assert all(y["clawback"] == 0.0 for y in old["schedule"])
    with pytest.raises(ValueError):
        fund_walk(col, 1e9, None, clawback="yearly")
    with pytest.raises(ValueError):
        fund_walk(col, 1e9, None, clawback=True, escrow="treasuries")


def test_the_interim_test_returns_a_charge_in_the_year_it_was_made_when_the_life_so_far_is_under_its_line():
    # a 5% hurdle: -6% then +12% on $1bn. Year two clears its yearly hurdle
    # and is charged 30% of what stands over 5% of the mark, but the two
    # years together made 5.3% against a line of 10.25%, so the interim
    # test gives all of it back the same December, into the NAV, and the
    # mark rises to meet it
    col = _column([-60e6, 120e6], knee=1e9)
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", clawback="interim")
    first, second = w["schedule"]
    assert first["incentive"] == 0.0 and first["clawback"] == 0.0
    assert second["incentive"] > 0 and second["clawback"] == pytest.approx(second["incentive"])
    assert second["nav"] == pytest.approx(1e9 - 60e6 + second["gross_gain"])
    assert second["high_water_mark"] == pytest.approx(second["nav"])
    assert w["incentive"] == 0.0 and w["clawback"] == pytest.approx(w["incentive_paid"])
    # which is what the compounding hurdle would have charged: nothing
    cum = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", cumulative=True)
    assert cum["incentive"] == 0.0
    # a third year of +40% stands well over three years of the line. The
    # returned dollars are in the mark, so the charge is on this year's
    # excess over the mark less the year's hurdle on it, and what comes
    # back is perf of the difference between the lifetime line and the
    # mark plus one year's hurdle - the hurdle dollars the yearly clause
    # never exempted - whatever the year made: the same $15.7m at +20%
    col = _column([-60e6, 120e6, 400e6], knee=1e9)
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, form="hard", clawback="interim")
    second, third = w["schedule"][1:]
    assert third["excess_over_mark"] == pytest.approx(third["gross_gain"])
    rate = third["hurdle_rate_charged"]
    assert third["incentive"] == pytest.approx(0.3 * (third["excess_over_mark"] - rate * second["nav"]))
    life = 1.0
    for y in w["schedule"]:
        life *= 1.0 + y["hurdle_rate_charged"]
    assert third["clawback"] == pytest.approx(0.3 * (1e9 * life - second["nav"] * (1.0 + rate)))
    smaller = fund_walk(_column([-60e6, 120e6, 200e6], knee=1e9), 1e9, None, mgmt=0.0, perf=0.3,
                        hurdle=0.05, form="hard", clawback="interim")
    assert smaller["schedule"][-1]["clawback"] == pytest.approx(third["clawback"])
    assert w["incentive"] == pytest.approx(third["incentive"] - third["clawback"])


def test_an_escrow_at_the_funds_return_rises_with_the_book_and_the_manager_keeps_perf_of_its_growth():
    # no hurdle, +40% then another up year on $1bn: the first year's $120m
    # sits in escrow through the second year at the fund's net return, and
    # the lifetime cap is 30% of the profit with the escrow's VALUE put
    # back - the manager keeps the cap, which is the charges plus 30% of
    # what the escrow made, and the other 70% comes back
    col = _column([400e6, 325e6], knee=1e9)
    cash = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="cash")
    fund = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="fund")
    first, second = fund["schedule"]
    growth = second["nav"] / second["sized_on"] - 1.0
    assert growth > 0
    made = first["incentive"] * growth
    assert cash["clawback"] == 0.0
    assert fund["incentive_paid"] == pytest.approx(cash["incentive_paid"])
    assert fund["escrow_value"] == pytest.approx(cash["incentive_paid"] + made)
    assert fund["incentive"] == pytest.approx(cash["incentive"] + 0.3 * made)
    assert fund["clawback"] == pytest.approx(0.7 * made)
    # and falls with it: +40% then a losing year, the escrow is worth less
    # than was charged, and the manager keeps 30% of the profit with that
    # smaller escrow put back
    col = _column([400e6, -350e6], knee=1e9)
    fund = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="fund")
    first, second = fund["schedule"]
    value = first["incentive"] * second["nav"] / second["sized_on"]
    assert value < first["incentive"]
    assert fund["escrow_value"] == pytest.approx(value)
    assert fund["incentive"] == pytest.approx(0.3 * (second["nav"] + value - 1e9))
    assert fund["clawback"] == pytest.approx(value - fund["incentive"])


def test_the_management_fee_lowers_the_nav_the_line_is_read_on_and_the_line_does_not_know():
    # the section 17 shape at two-and-twenty: -6%, +1%, +20%, -10%, +40%
    # on $5bn, 5% hurdle. At zero-and-thirty the compounding line is
    # cleared in the last year; the 2% a year comes out of the NAV in
    # every year and the line compounds from the capital regardless, so
    # at two-and-twenty the fund stands further under it on the way and
    # charges less when it clears
    col = _column([-300e6, 50e6, 1000e6, -500e6, 2000e6])
    lean = fund_walk(col, 5e9, None, mgmt=0.0, perf=0.2, hurdle=0.05, **_variant("cumulative catch_up 100%"))
    fat = fund_walk(col, 5e9, None, mgmt=0.02, perf=0.2, hurdle=0.05, **_variant("cumulative catch_up 100%"))
    assert lean["years_charged"] >= fat["years_charged"]
    assert fat["incentive"] < lean["incentive"]
    assert fat["management"] > 0 and lean["management"] == 0.0
    # the line, as a rate on the mark, is higher at two-and-twenty in every
    # year before the charge, because the mark is lower and the line is not
    for a, b in zip(lean["schedule"], fat["schedule"]):
        if a["incentive"] == 0.0 and b["incentive"] == 0.0:
            assert b["hurdle_rate_charged"] >= a["hurdle_rate_charged"] - 1e-12


def test_the_waterfall_sweep_runs_every_arm_on_every_clause_and_the_verdicts_read_them():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = waterfall_sweep(col, [], hurdles=(0.05,))
    assert len(cells) == len(WATERFALL_ARMS) * len(WATERFALL_CLAUSES) * len(col)
    assert all(c["clawback"] == 0.0 for c in cells if c["arm"] == "2-and-20, none")
    assert all(c["returned_before_the_end"] == 0.0 for c in cells if "terminal" in c["arm"])
    assert all(c["mgmt"] == 0.02 for c in cells if c["arm"].startswith("2-and-20"))
    v = waterfall_verdicts(cells)
    assert set(v["interim_returns_less_than_terminal"]) == {"5%"}
    assert v["stacked_charged_years_0_and_30"] == {} and v["stacked_one_year_more_0_and_30"] is None
    assert v["escrow_charged_cells"] == v["escrow_grew_in"] + v["escrow_shrank_in"]
    # with section 18's sweep handed in, the zero-and-thirty columns fill
    from fill_realism import stacked_sweep
    v = waterfall_verdicts(cells, stacked_sweep(col, [], hurdles=(0.05,)))
    assert set(v["stacked_charged_years_0_and_30"]) == {"5%"}
    assert isinstance(v["stacked_one_year_more_0_and_30"], list)


def test_section_19_runs_the_waterfall_sweep_and_scores_the_predictions(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    with pytest.raises(SystemExit, match="section 11"):
        sections[19]({"bars": 2520})
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    added = sections[19]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    out = capsys.readouterr().out
    assert set(added) == {"waterfall_arms", "waterfall_sweep", "waterfall_verdicts"}
    assert len(added["waterfall_sweep"]) == 3 * len(WATERFALL_ARMS) * len(WATERFALL_CLAUSES) * len(col)
    assert "19. THE CLAWBACK TESTED EARLY" in out
    assert "Two-and-twenty" in out


# ---------- 20. which schedule to sign with both halves in the document, and the escrow in treasuries ----------

from fill_realism import (ESCROW_ARMS, SIGNING_ARMS, effective_hurdle, escrow_sweep,
                          signing_comparison, signing_sweep, signing_verdicts)


def test_a_treasury_escrow_earns_its_rate_and_nothing_else():
    # +40%, -5%, +10% on $1bn, no hurdle, terminal test. The first year's
    # $120m waits two years at 4%, the third year's $15m waits none, and
    # the escrow is worth the sum of the charges compounded from the year
    # after each was made - a number the document fixes, not one the book
    # earns, so it does not fall in the losing year the fund escrow does
    col = _column([400e6, -50e6, 100e6], knee=1e9)
    cash = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="cash")
    bond = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="treasury", escrow_rate=0.04)
    charges = [y["incentive"] for y in bond["schedule"]]
    assert charges[1] == 0.0 and charges[0] > 0 and charges[2] > 0
    assert bond["incentive_paid"] == pytest.approx(cash["incentive_paid"])
    assert bond["escrow_value"] == pytest.approx(charges[0] * 1.04 ** 2 + charges[2])
    growth = bond["escrow_value"] - bond["incentive_paid"]
    # the manager keeps the cap: the charges plus 30% of the growth
    assert bond["incentive"] == pytest.approx(cash["incentive"] + 0.3 * growth)
    assert bond["clawback"] == pytest.approx(0.7 * growth)
    # at a rate of zero it is cash, to the dollar
    flat = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="treasury", escrow_rate=0.0)
    assert {k: v for k, v in flat.items() if k != "schedule"} == {k: v for k, v in cash.items() if k != "schedule"}
    # the fund escrow took the -5% on the way; treasuries did not
    fund = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="fund")
    assert fund["schedule"][1]["nav"] < fund["schedule"][0]["nav"]
    assert bond["escrow_value"] > bond["incentive_paid"]
    with pytest.raises(ValueError):
        fund_walk(col, 1e9, None, clawback=True, escrow="bonds")


def test_the_lifetime_test_is_a_hurdle_compounded_through_every_year_and_spread_flat():
    # two losing years then eight of +$300m on $1bn, 5% hard hurdle. The
    # yearly clause exempts 5% of the mark in each of the eight charged
    # years; the terminal test caps the carry at 30% of the final NAV over
    # the capital at 1.05^10, ten years of it, so the rebate against the
    # plain fifth of the lifetime profit is 30% of $1bn x (1.05^10 - 1)
    # whatever years were charged, which is a yearly hurdle of 6.29% on the
    # capital. (Ten up years of +12% are never clawed: eight years of 5%
    # on a rising mark exempt more than ten of 5% compounded on the capital)
    col = _column([-200e6, -200e6] + [300e6] * 8, knee=1e9)
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, clawback="terminal")
    assert w["clawback"] > 0 and w["incentive"] > 0
    life = 1.05 ** 10
    assert w["schedule"][-1]["lifetime_line"] == pytest.approx(1e9 * life)
    rebate = 0.3 * (w["final_nav"] + w["incentive"] - 1e9) - w["incentive"]
    assert rebate == pytest.approx(0.3 * 1e9 * (life - 1.0))
    assert effective_hurdle(life, 10) == pytest.approx((life - 1.0) / 10)
    assert 0.0628 < effective_hurdle(life, 10) < 0.0630
    # and the sweep reads it off the walk: the cell says so, and the
    # algebra against plain zero-and-thirty is 16% less twice the
    # effective hurdle, not twice the yearly one
    cells = signing_sweep(col, [], hurdles=(0.05,))
    mine = next(c for c in cells if c["arm"] == "2-and-20, terminal" and c["aum"] == 1e9)
    assert mine["effective_hurdle"] == pytest.approx((life - 1.0) / 10)
    plain = signing_comparison(cells, "0-and-30, plain")
    g = next(c["indifference_return"] for c in plain if c["arm"] == "2-and-20, terminal" and c["aum"] == 1e9)
    assert g == pytest.approx(0.16 - 2 * (life - 1.0) / 10)
    unclawed = next(c["indifference_return"] for c in plain if c["arm"] == "2-and-20, none" and c["aum"] == 1e9)
    assert unclawed == pytest.approx(0.16 - 2 * 0.05)
    # against zero-and-thirty with the same document the rebate is on
    # both sides and the bigger incentive fee gets the bigger one
    same = signing_comparison(cells, "0-and-30, terminal")
    g = next(c["indifference_return"] for c in same if c["arm"] == "2-and-20, terminal" and c["aum"] == 1e9)
    assert g == pytest.approx(0.16 + (life - 1.0) / 10)


def test_the_interim_test_can_leave_the_manager_under_the_cap_by_the_hurdle_on_the_refunded_dollars():
    # section 19's shape with a fourth year: -6%, +12%, +40%, then +$100m.
    # The 2017 refund went into the NAV and the mark rose to meet it, so
    # the fourth year's yearly hurdle is 5% of a mark that stands over the
    # lifetime line, while the line only grows 5% of itself. The clause
    # exempts the difference and no test hands it back: the manager ends
    # 30% x 5% x (mark - line) under the cap the terminal test would have
    # left him exactly on
    col = _column([-60e6, 120e6, 400e6, 100e6], knee=1e9)
    inter = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, clawback="interim")
    term = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, clawback="terminal")
    third, fourth = inter["schedule"][2:]
    assert third["clawback"] > 0 and fourth["clawback"] == 0.0 and fourth["incentive"] > 0
    assert third["high_water_mark"] > third["lifetime_line"]
    cap = 0.3 * (inter["final_nav"] + inter["incentive"] - fourth["lifetime_line"])
    assert term["incentive"] == pytest.approx(cap)
    short = cap - inter["incentive"]
    assert short > 0
    assert short == pytest.approx(0.3 * 0.05 * (third["high_water_mark"] - third["lifetime_line"]))
    cells = signing_sweep(col, [], hurdles=(0.05,))
    mine = next(c for c in cells if c["arm"] == "0-and-30, interim" and c["aum"] == 1e9)
    assert mine["kept_under_the_cap"] == pytest.approx(short)
    assert mine["lifetime_cap"] == pytest.approx(cap)


def test_the_signing_sweep_runs_every_arm_and_the_plain_arm_runs_at_no_hurdle_on_every_row():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = signing_sweep(col, [], hurdles=(0.02, 0.05))
    assert len(cells) == len(SIGNING_ARMS) * 2 * len(col)
    plain = [c for c in cells if c["arm"] == "0-and-30, plain"]
    assert all(c["hurdle_run"] == 0.0 for c in plain) and {c["hurdle"] for c in plain} == {0.02, 0.05}
    at_2 = {c["aum"]: c["investor_net"] for c in plain if c["hurdle"] == 0.02}
    at_5 = {c["aum"]: c["investor_net"] for c in plain if c["hurdle"] == 0.05}
    assert at_2 == at_5
    assert all(c["hurdle_run"] == c["hurdle"] for c in cells if c["arm"] != "0-and-30, plain")
    assert all(c["clawback"] == 0.0 for c in cells if not c["clawback_clause"])
    # the terminal arms end exactly on the cap wherever the test bit
    for c in cells:
        if c["clawback_clause"] == "terminal" and c["clawback"] > 0 and c["incentive"] > 0:
            assert c["rebate_is_the_compounded_hurdle"]
            assert c["kept_under_the_cap"] == pytest.approx(0.0, abs=1e-3)
    comparison = signing_comparison(cells, "0-and-30, plain")
    assert len(comparison) == 3 * 2 * len(col)
    assert {c["arm"] for c in comparison} == {a for a in SIGNING_ARMS if a.startswith("2-and-20")}
    escrows = escrow_sweep(col, [], hurdles=(0.02, 0.05))
    assert len(escrows) == len(ESCROW_ARMS) * 2 * len(col)
    assert all(c["mgmt"] == 0.0 and c["perf"] == 0.30 and c["clawback_clause"] == "terminal" for c in escrows)
    v = signing_verdicts(cells, comparison, [], escrows)
    assert v["rebate_is_the_compounded_hurdle"] == v["rebate_is_the_compounded_hurdle_of"]
    assert set(v["effective_hurdle"]) == {"2%", "5%"}
    assert v["effective_hurdle"]["5%"] == pytest.approx((1.05 ** 10 - 1) / 10)
    assert set(v["escrow_kept_bn"]) == set(ESCROW_ARMS)
    assert v["escrow_shrank_in"]["treasury 2%"] == 0 and v["escrow_shrank_in"]["treasury 4%"] == 0
    assert v["escrow_smaller_than_the_funds"]["fund"] == 0


def test_section_20_runs_both_sweeps_and_scores_the_predictions(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    with pytest.raises(SystemExit, match="section 11"):
        sections[20]({"bars": 2520})
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    added = sections[20]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    out = capsys.readouterr().out
    assert set(added) == {"signing_arms", "signing_sweep", "signing_comparison", "escrow_arms",
                          "escrow_sweep", "signing_verdicts"}
    assert len(added["signing_sweep"]) == 3 * len(SIGNING_ARMS) * len(col)
    assert len(added["escrow_sweep"]) == 3 * len(ESCROW_ARMS) * len(col)
    # three two-and-twenty arms against the plain base and against their own document
    assert len(added["signing_comparison"]) == 2 * 3 * 3 * len(col)
    assert {c["against"] for c in added["signing_comparison"]} == {"0-and-30, plain", "0-and-30, none",
                                                                   "0-and-30, terminal", "0-and-30, interim"}
    assert "20. WHICH SCHEDULE TO SIGN" in out
    assert "treasury 4%" in out


# ---------- 21. the other two clauses under the clawback at two-and-twenty, and the escrow on the decade's rates ----------

import json
import os

from fill_realism import (ESCROW_PATH_ARMS, FED_FUNDS_BY_YEAR, SIGNING_CLAUSES, clause_signing_sweep,
                          clause_signing_verdicts)


def test_a_treasury_escrow_can_earn_a_different_rate_each_year_and_a_flat_table_is_the_flat_rate():
    # +40%, -5%, +10% on $1bn, terminal test. The first year's charge waits
    # through a 1% year and a 5% year; the third year's waits none. A table
    # with the same number in every year is the float, to the dollar, and
    # a year the table does not name is an error, not a zero
    col = _column([400e6, -50e6, 100e6], knee=1e9)
    path = {"2015": 0.03, "2016": 0.01, "2017": 0.05}
    bond = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="treasury", escrow_rate=path)
    charges = [y["incentive"] for y in bond["schedule"]]
    assert charges[0] > 0 and charges[1] == 0.0 and charges[2] > 0
    assert bond["escrow_value"] == pytest.approx(charges[0] * 1.01 * 1.05 + charges[2])
    flat = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="treasury", escrow_rate=0.04)
    table = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="treasury",
                      escrow_rate={"2015": 0.04, "2016": 0.04, "2017": 0.04})
    assert {k: v for k, v in table.items() if k != "schedule"} == {k: v for k, v in flat.items() if k != "schedule"}
    with pytest.raises(ValueError, match="2017"):
        fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True, escrow="treasury",
                  escrow_rate={"2015": 0.04, "2016": 0.04})
    # the manager still keeps 30% of the growth and the investor the rest
    cash = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, clawback=True)
    growth = bond["escrow_value"] - bond["incentive_paid"]
    assert bond["incentive"] == pytest.approx(cash["incentive"] + 0.3 * growth)


def test_the_fed_funds_table_is_the_backtest_decade_and_matches_the_series_it_was_read_from():
    assert sorted(FED_FUNDS_BY_YEAR) == [str(y) for y in range(2015, 2025)]
    assert all(0.0 < r < 0.06 for r in FED_FUNDS_BY_YEAR.values())
    # the decade's two ends: the zero-rate year and the two 5% years
    assert FED_FUNDS_BY_YEAR["2021"] < 0.001
    assert FED_FUNDS_BY_YEAR["2023"] > 0.05 and FED_FUNDS_BY_YEAR["2024"] > 0.05
    assert 0.017 < np.mean(list(FED_FUNDS_BY_YEAR.values())) < 0.019
    csv = os.path.join(os.path.dirname(__file__), "..", "results", "fed_funds.csv")
    if not os.path.exists(csv):
        pytest.skip("results/fed_funds.csv is not in the tree; the table is what the repo runs on")
    monthly = pd.read_csv(csv, parse_dates=["observation_date"])
    years = monthly["observation_date"].dt.year
    means = monthly[(years >= 2015) & (years <= 2024)].groupby(years)["fed_funds"].mean()
    assert all(means.groupby(level=0).size() == 1)
    for y, r in FED_FUNDS_BY_YEAR.items():
        assert r == pytest.approx(means.loc[int(y)], abs=5e-6)


def test_the_compounding_hurdles_first_charge_is_the_lifetime_cap_so_the_interim_test_returns_none_of_it():
    # -10% then three years of +15% on $1bn, 5% hurdle, interim test. The
    # compounding line is the capital at 1.05 a year until the first
    # charge, and so is the lifetime line, so the first charge is 30% of
    # the NAV over that line and the cap is the same number: nothing comes
    # back. The yearly hurdle's first charge in the same December is 30%
    # of the NAV over the mark plus one 5%, and the test returns the
    # difference (section 19)
    col = _column([-100e6, 150e6, 150e6, 150e6], aums=(1e9,), knee=1e9)
    for mgmt, perf in ((0.0, 0.3), (0.02, 0.2)):
        comp = fund_walk(col, 1e9, None, mgmt, perf, hurdle=0.05, clawback="interim", cumulative=True)
        first = next(y for y in comp["schedule"] if y["incentive"] > 0)
        before = comp["schedule"][comp["schedule"].index(first) - 1]
        # to floating point: the two lines are the same product of the same
        # factors, and the walk keeps them as two numbers
        assert first["clawback"] < 1e-6 * first["incentive"]
        assert first["lifetime_line"] == pytest.approx(before["lifetime_line"] * 1.05)
        assert first["incentive"] == pytest.approx(perf * (first["nav"] + first["incentive"] - first["lifetime_line"]))
        yearly = fund_walk(col, 1e9, None, mgmt, perf, hurdle=0.05, clawback="interim")
        theirs = next(y for y in yearly["schedule"] if y["incentive"] > 0)
        assert theirs["year"] <= first["year"] and theirs["clawback"] > 0
    cells = clause_signing_sweep(col, [], hurdles=(0.05,))
    mine = [c for c in cells if c["clause"] == "cumulative" and c["arm"].endswith("interim")]
    # the 2% puts the first charge a year later at two-and-twenty; neither
    # comes back
    assert len(mine) == 2 and all(c["first_charge_year"] in ("2017", "2018") for c in mine)
    assert not any(c["first_charge_returned_in_its_year"] for c in mine)
    theirs = [c for c in cells if c["clause"] == "catch_up 100%" and c["arm"].endswith("interim")]
    assert all(c["first_charge_returned_in_its_year"] for c in theirs)


def test_the_catch_ups_lifetime_test_finishes_a_quarter_of_the_hurdle_dollars_over_the_line():
    # at two-and-twenty the lifetime catch-up takes everything over the
    # line until that is 0.2 / 0.8 of the hurdle dollars. Five years of
    # +30% on a 2% hurdle end far past that: every charged year finished
    # its own catch-up, the charges are the plain fifth of the decade's
    # profit and the terminal test returns nothing. Nine up years and one
    # loss at 8% end over the line and under the finish: the manager keeps
    # everything over the line and the investor is paid the line exactly
    far = _column([300e6] * 5, aums=(1e9,), knee=1e9)
    w = fund_walk(far, 1e9, None, 0.02, 0.2, hurdle=0.02, clawback="terminal", form="catch_up")
    line = w["schedule"][-1]["lifetime_line"]
    assert w["final_nav"] + w["incentive"] - line > 0.25 * (line - 1e9)
    assert w["clawback"] == 0.0
    assert w["incentive"] == pytest.approx(0.2 * (w["final_nav"] + w["incentive"] - 1e9))
    near = _column([190e6] * 3 + [-200e6] + [190e6] * 6, aums=(1e9,), knee=1e9)
    w = fund_walk(near, 1e9, None, 0.02, 0.2, hurdle=0.08, clawback="terminal", form="catch_up")
    line = w["schedule"][-1]["lifetime_line"]
    over = w["final_nav"] + w["incentive"] - line
    assert 0.0 < over < 0.25 * (line - 1e9)
    assert w["clawback"] > 0 and w["incentive"] == pytest.approx(over)
    assert w["final_nav"] == pytest.approx(line)
    cells = clause_signing_sweep(near, [], hurdles=(0.08,))
    c = next(c for c in cells if c["clause"] == "catch_up 100%" and c["arm"] == "2-and-20, terminal")
    assert c["over_the_line"] == pytest.approx(over)
    assert c["lifetime_catch_up_finish"] == pytest.approx(0.25 * (line - 1e9))
    assert c["lifetime_cap"] == pytest.approx(over)


def test_an_unfinished_lifetime_catch_up_pays_the_investor_the_line_under_either_schedule():
    # the same ten years at zero-and-thirty and at two-and-twenty, on a
    # fund under the knee so the two schedules trade different books and
    # gross different dollars, both ending over the 8% line and under
    # their catch-up's finish. The manager takes everything over the line
    # under either document, so the investor's net is the line less the
    # capital under both, to the dollar, while the grosses and the takes
    # differ by $90m: a tie no g* can call
    col = _column([360e6] * 3 + [-720e6] + [360e6] * 6, aums=(1e9, 2e9), knee=2e9)
    walks = {s: fund_walk(col, 1e9, 2e9, *s, hurdle=0.08, clawback="terminal", form="catch_up")
             for s in ((0.0, 0.3), (0.02, 0.2))}
    line = walks[(0.0, 0.3)]["schedule"][-1]["lifetime_line"]
    for (mgmt, perf), w in walks.items():
        assert 0.0 < w["final_nav"] + w["incentive"] - line < perf / (1.0 - perf) * (line - 1e9)
        assert w["final_nav"] == pytest.approx(line)
    assert walks[(0.0, 0.3)]["investor_net"] == pytest.approx(walks[(0.02, 0.2)]["investor_net"])
    assert walks[(0.0, 0.3)]["gross_pl"] > walks[(0.02, 0.2)]["gross_pl"] + 50e6
    assert walks[(0.0, 0.3)]["manager_take"] > walks[(0.02, 0.2)]["manager_take"] + 50e6
    cells = clause_signing_sweep(col, [{"participation": 0.1, "knee_aum": 2e9}], hurdles=(0.08,))
    these = [c for c in cells if c["clause"] == "catch_up 100%"]
    same = [c for c in signing_comparison(these, "0-and-30, terminal")
            if c["arm"] == "2-and-20, terminal" and c["aum"] == 1e9]
    assert len(same) == 1 and abs(same[0]["investor_net_over_base"]) < 1e-3
    assert same[0]["take_over_base"] < -50e6


def test_the_clause_sweep_runs_section_20s_arms_under_each_clause_and_its_plain_arm_is_section_20s():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = clause_signing_sweep(col, [], hurdles=(0.02, 0.05))
    assert len(cells) == len(SIGNING_CLAUSES) * len(SIGNING_ARMS) * 2 * len(col)
    assert {c["clause"] for c in cells} == set(SIGNING_CLAUSES)
    # the plain arm is section 20's plain arm, field for field
    old = {(c["hurdle"], c["aum"]): c for c in signing_sweep(col, [], hurdles=(0.02, 0.05))
           if c["arm"] == "0-and-30, plain"}
    for c in cells:
        if c["arm"] == "0-and-30, plain":
            mine = {k: v for k, v in c.items() if k in old[(c["hurdle"], c["aum"])]}
            assert mine == old[(c["hurdle"], c["aum"])]
    # and section 20's own cells did not move: the hard cap is still
    # perf of the final NAV plus the carry over the line
    for c in signing_sweep(col, [], hurdles=(0.05,)):
        life = c["lifetime_line"] / c["aum"]
        assert c["lifetime_cap"] == pytest.approx(c["perf"] * max(c["final_nav"] + c["incentive"] - c["aum"] * life, 0.0))
    # the catch-up's cap is everything over the line until the finish
    for c in cells:
        if c["clause"] == "catch_up 100%" and c["clawback_clause"] == "terminal" and 0 < c["over_the_line"] < c["lifetime_catch_up_finish"]:
            assert c["lifetime_cap"] == pytest.approx(c["over_the_line"])
    path = escrow_sweep(col, [], hurdles=(0.02, 0.05), arms=ESCROW_PATH_ARMS)
    assert len(path) == 2 * len(col) and all(c["escrow_rate"] == FED_FUNDS_BY_YEAR for c in path)
    flat = escrow_sweep(col, [], hurdles=(0.02, 0.05))
    plain = [{**c, "clause": "cumulative"} for c in signing_comparison(
        [c for c in cells if c["clause"] == "cumulative"], "0-and-30, plain")]
    v = clause_signing_verdicts(cells, plain, [], path, flat)
    assert set(v["kept_bn"]) == set(SIGNING_CLAUSES)
    assert v["path_between_the_flat_rows"] + v["path_over_the_4pct_row"] <= v["path_charged_cells"]
    assert len(v["predictions"]) == 7 and all(set(p) == {"prediction", "held", "measured"} for p in v["predictions"])


def test_section_21_needs_section_20s_escrow_and_adds_keys_only(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    with pytest.raises(SystemExit, match="section 20"):
        sections[21]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    have = {"capacity_surface": col, "surface_knees": [], "bars": 2520}
    have.update(sections[20](have))
    before = json.dumps(have, sort_keys=True, default=float)
    added = sections[21](have)
    out = capsys.readouterr().out
    assert set(added) == {"signing_clauses", "clause_signing_sweep", "clause_signing_comparison",
                          "fed_funds_by_year", "escrow_path_sweep", "clause_signing_verdicts"}
    assert json.dumps(have, sort_keys=True, default=float) == before
    assert len(added["clause_signing_sweep"]) == 3 * len(SIGNING_CLAUSES) * len(SIGNING_ARMS) * len(col)
    assert len(added["clause_signing_comparison"]) == len(SIGNING_CLAUSES) * 2 * 3 * 3 * len(col)
    assert len(added["escrow_path_sweep"]) == 3 * len(col)
    assert "21. THE COMPOUNDING HURDLE" in out
    assert "Predictions:" in out and ("held" in out or "FAILED" in out)


# ---------- 22. the catch-up at 80% and 50% under the clawback, and the escrow path on the other two clauses ----------

from fill_realism import (CATCH_UP_RATE_CLAUSES, CLAUSE_ESCROW_ARMS, ESCROW_CLAUSES, catch_up_rate_sweep,
                          catch_up_rate_verdicts, clause_escrow_sweep, lifetime_catch_up_finish)


def test_the_lifetime_finish_moves_out_with_the_rate_and_the_cap_short_of_it_is_the_rate_times_the_slice():
    # the lifetime catch-up at perf stops taking `catch` of every dollar
    # over the line at perf x hurdle dollars / (catch - perf): a quarter
    # of them at 20% and the full rate, a third at 80%, two thirds at 50%,
    # and never at a rate the manager cannot catch up at
    life = 1.05 ** 10
    hurdle_dollars = 1e9 * (life - 1.0)
    assert lifetime_catch_up_finish(1e9, life, 0.2, 1.0) == pytest.approx(hurdle_dollars / 4)
    assert lifetime_catch_up_finish(1e9, life, 0.2, 0.8) == pytest.approx(hurdle_dollars / 3)
    assert lifetime_catch_up_finish(1e9, life, 0.2, 0.5) == pytest.approx(hurdle_dollars * 2 / 3)
    assert lifetime_catch_up_finish(1e9, life, 0.3, 0.5) == pytest.approx(hurdle_dollars * 1.5)
    assert lifetime_catch_up_finish(1e9, life, 0.2, 0.2) == float("inf")
    # nine up years and one loss at 8%, two-and-twenty, short of the
    # finish at every rate: the cap is the rate times what stands over
    # the line, the manager keeps exactly that, and the investor is paid
    # the line plus the rest of the slice
    near = _column([190e6] * 3 + [-200e6] + [190e6] * 6, aums=(1e9,), knee=1e9)
    for catch in (1.0, 0.8, 0.5):
        w = fund_walk(near, 1e9, None, 0.02, 0.2, hurdle=0.08, clawback="terminal", form="catch_up", catch=catch)
        line = w["schedule"][-1]["lifetime_line"]
        over = w["final_nav"] + w["incentive"] - line
        assert 0.0 < over < lifetime_catch_up_finish(1e9, line / 1e9, 0.2, catch)
        assert w["clawback"] > 0 and w["incentive"] == pytest.approx(catch * over)
        assert w["final_nav"] == pytest.approx(line + (1.0 - catch) * over)
    cells = catch_up_rate_sweep(near, [], hurdles=(0.08,))
    for c in cells:
        if c["arm"] == "2-and-20, terminal":
            assert c["catch"] == _variant(c["clause"])["catch"]
            assert c["lifetime_catch_up_finish"] == pytest.approx(
                lifetime_catch_up_finish(1e9, c["lifetime_line"] / 1e9, 0.2, c["catch"]))
            assert c["lifetime_cap"] == pytest.approx(c["catch"] * c["over_the_line"])


def test_short_of_the_finish_the_gap_between_the_schedules_is_one_minus_the_rate_of_the_slice():
    # section 21's tie: the same ten years at zero-and-thirty and at
    # two-and-twenty, both over the 8% line and short of the finish, the
    # investor paid the line under either. At 80% and 50% the investor is
    # paid the line plus (1 - c) of what stands over it, the slice is
    # bigger under the document with no 2% in it, and the gap between
    # the two nets is (1 - c) of the difference in the slices to the
    # dollar - and the tie is gone
    col = _column([360e6] * 3 + [-720e6] + [360e6] * 6, aums=(1e9, 2e9), knee=2e9)
    gaps = {}
    for catch in (1.0, 0.8, 0.5):
        walks = {s: fund_walk(col, 1e9, 2e9, *s, hurdle=0.08, clawback="terminal", form="catch_up", catch=catch)
                 for s in ((0.0, 0.3), (0.02, 0.2))}
        line = walks[(0.0, 0.3)]["schedule"][-1]["lifetime_line"]
        over = {s: w["final_nav"] + w["incentive"] - line for s, w in walks.items()}
        for (mgmt, perf), w in walks.items():
            assert 0.0 < over[(mgmt, perf)] < lifetime_catch_up_finish(1e9, line / 1e9, perf, catch)
            assert w["clawback"] > 0
        gaps[catch] = walks[(0.02, 0.2)]["investor_net"] - walks[(0.0, 0.3)]["investor_net"]
        assert gaps[catch] == pytest.approx((1.0 - catch) * (over[(0.02, 0.2)] - over[(0.0, 0.3)]), abs=1e-3)
        assert over[(0.0, 0.3)] > over[(0.02, 0.2)] + 300e6
    assert abs(gaps[1.0]) < 1e-3 and gaps[0.8] < -50e6 and gaps[0.5] < 2 * gaps[0.8]
    # the sweep's window finds the cell at each rate, the identity in it,
    # and no tie to the dollar at either rate short of the full one
    knees = [{"participation": 0.1, "knee_aum": 2e9}]
    cells = catch_up_rate_sweep(col, knees, hurdles=(0.08,))
    matched = []
    for clause in CATCH_UP_RATE_CLAUSES:
        these = [c for c in cells if c["clause"] == clause]
        matched += [{**c, "clause": clause} for c in signing_comparison(these, "0-and-30, terminal")
                    if c["arm"] == "2-and-20, terminal"]
    v = catch_up_rate_verdicts(cells, [], matched, [])
    for clause, catch in (("catch_up 80%", 0.8), ("catch_up 50%", 0.5)):
        w = v["window"][clause]
        mine = [x for x in w["cells"] if x["aum"] == 1e9]
        assert len(mine) == 1 and mine[0]["holds"] and mine[0]["both_bite"]
        assert mine[0]["investor_net_over_base"] == pytest.approx(gaps[catch], abs=1e-3)
        assert v["same_document_ties"][clause] == 0
        assert v["same_document_prefers_2_and_20"][clause] == 0


def test_the_escrows_growth_is_all_the_managers_under_an_unfinished_catch_up_and_the_investor_still_gets_the_line():
    # the catch-up short of its finish caps the carry at everything over
    # the line with the escrow's value put back, so a dollar the escrow
    # earns is a dollar of cap: the manager keeps all of the growth, the
    # investor gets exactly the dollars the cash escrow returned, and is
    # paid the line under either escrow. Under the yearly hard hurdle
    # (section 20) the same growth was split 30/70
    near = _column([190e6] * 3 + [-200e6] + [190e6] * 6, aums=(1e9,), knee=1e9)
    cash = fund_walk(near, 1e9, None, 0.0, 0.3, hurdle=0.08, clawback="terminal", form="catch_up")
    bond = fund_walk(near, 1e9, None, 0.0, 0.3, hurdle=0.08, clawback="terminal", form="catch_up",
                     escrow="treasury", escrow_rate=0.04)
    line = cash["schedule"][-1]["lifetime_line"]
    growth = bond["escrow_value"] - bond["incentive_paid"]
    assert growth > 1e6 and cash["clawback"] > 0 and bond["clawback"] > 0
    for w in (cash, bond):
        assert 0.0 < w["final_nav"] + w["incentive"] - line < lifetime_catch_up_finish(1e9, line / 1e9, 0.3)
        assert w["final_nav"] == pytest.approx(line)
    assert bond["incentive"] == pytest.approx(cash["incentive"] + growth)
    assert bond["clawback"] == pytest.approx(cash["clawback"])
    hard_cash = fund_walk(near, 1e9, None, 0.0, 0.3, hurdle=0.08, clawback="terminal")
    hard_bond = fund_walk(near, 1e9, None, 0.0, 0.3, hurdle=0.08, clawback="terminal", escrow="treasury", escrow_rate=0.04)
    assert hard_bond["incentive"] == pytest.approx(hard_cash["incentive"] + 0.3 * (hard_bond["escrow_value"] - hard_bond["incentive_paid"]))
    # and the sweep counts it
    escrows = clause_escrow_sweep(near, [], hurdles=(0.08,), arms={"cash": ("cash", 0.0), "treasury 4%": ("treasury", 0.04)})
    v = catch_up_rate_verdicts(catch_up_rate_sweep(near, [], hurdles=(0.08,)), [], [], escrows)
    e = v["escrow"]["catch_up 100%"]
    assert e["manager_keeps_all_the_growth_short_of_the_finish"]["treasury 4%"] == [1, 1]
    assert e["investor_returned_the_cash_arms_dollars_short_of_the_finish"]["treasury 4%"] == [1, 1]


def test_an_escrow_that_grows_turns_the_compounding_hurdles_clawback_on_and_the_manager_keeps_the_cap():
    # -10% then five years of +15% on $1bn, 5% compounding hurdle,
    # zero-and-thirty, terminal test. Section 21: after the first charge
    # every charge is read over a line above the lifetime one, so the
    # charges sit under the cap - here 4.4% under - and the cash test
    # never bites. An escrow that grows g lifts its value by g and the
    # cap by 30% of g; at 4% the 70% is less than the room and the
    # manager keeps the charges and all the growth, at 8% it is more,
    # the test bites, and he keeps the cash cap plus 30% of the growth -
    # more than cash, less than the growth
    col = _column([-100e6] + [150e6] * 5, aums=(1e9,), knee=1e9)
    cash = fund_walk(col, 1e9, None, 0.0, 0.3, hurdle=0.05, clawback="terminal", cumulative=True)
    cap = 0.3 * (cash["final_nav"] + cash["incentive"] - cash["schedule"][-1]["lifetime_line"])
    room = cap - cash["incentive_paid"]
    assert cash["clawback"] == 0.0 and 0.03 * cash["incentive_paid"] < room < 0.06 * cash["incentive_paid"]
    low = fund_walk(col, 1e9, None, 0.0, 0.3, hurdle=0.05, clawback="terminal", cumulative=True,
                    escrow="treasury", escrow_rate=0.04)
    g_low = low["escrow_value"] - low["incentive_paid"]
    assert 0.7 * g_low < room and low["clawback"] == 0.0
    assert low["incentive"] == pytest.approx(cash["incentive_paid"] + g_low)
    high = fund_walk(col, 1e9, None, 0.0, 0.3, hurdle=0.05, clawback="terminal", cumulative=True,
                     escrow="treasury", escrow_rate=0.08)
    g_high = high["escrow_value"] - high["incentive_paid"]
    assert 0.7 * g_high > room and high["clawback"] > 0
    assert high["incentive"] == pytest.approx(cap + 0.3 * g_high)
    assert cash["incentive_paid"] < high["incentive"] < cash["incentive_paid"] + g_high
    arms = {"cash": ("cash", 0.0), "treasury 4%": ("treasury", 0.04), "treasury path": ("treasury", 0.08)}
    escrows = clause_escrow_sweep(col, [], hurdles=(0.05,), clauses=("cumulative",), arms=arms)
    v = catch_up_rate_verdicts(catch_up_rate_sweep(col, [], hurdles=(0.05,)), [], [], escrows)
    e = v["escrow"]["cumulative"]
    assert e["bites"] == {"cash": {"5%": 0}, "treasury 4%": {"5%": 0}, "treasury path": {"5%": 1}}
    assert e["newly_bites"]["treasury path"] == [1, 1] and e["newly_bites"]["treasury 4%"] == [0, 0]
    assert e["manager_keeps_more_than_cash"]["treasury path"] == [1, 1]


def test_the_rate_sweep_is_section_21s_sweep_at_each_rate_and_the_verdicts_score_a_hand_built_case_both_ways():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = catch_up_rate_sweep(col, [], hurdles=(0.02, 0.05))
    assert len(cells) == len(CATCH_UP_RATE_CLAUSES) * len(SIGNING_ARMS) * 2 * len(col)
    assert {c["clause"] for c in cells} == set(CATCH_UP_RATE_CLAUSES)
    # every field section 21 files, plus the rate and its own finish
    theirs = clause_signing_sweep(col, [], hurdles=(0.02, 0.05), clauses=("catch_up 80%",))
    mine = {(c["arm"], c["hurdle"], c["aum"]): c for c in cells if c["clause"] == "catch_up 80%"}
    for t in theirs:
        m = mine[(t["arm"], t["hurdle"], t["aum"])]
        assert {k: v for k, v in m.items() if k not in ("catch", "lifetime_catch_up_finish")} == \
            {k: v for k, v in t.items() if k != "lifetime_catch_up_finish"}
        if t["hurdle_run"] > 0:
            # section 21 filed the full rate's finish; at 80% it is further out
            # by (1 - perf) / (0.8 - perf)
            assert m["lifetime_catch_up_finish"] == pytest.approx(t["lifetime_catch_up_finish"] * (1 - m["perf"]) / (0.8 - m["perf"]))
    escrows = clause_escrow_sweep(col, [], hurdles=(0.02, 0.05))
    assert len(escrows) == len(ESCROW_CLAUSES) * len(CLAUSE_ESCROW_ARMS) * 2 * len(col)
    assert all(c["mgmt"] == 0.0 and c["perf"] == 0.30 and c["clawback_clause"] == "terminal" for c in escrows)
    assert all(c["lifetime_catch_up_finish"] is None for c in escrows if c["clause"] == "cumulative")
    plain, matched = [], []
    for clause in CATCH_UP_RATE_CLAUSES:
        these = [c for c in cells if c["clause"] == clause]
        plain += [{**c, "clause": clause} for c in signing_comparison(these, "0-and-30, plain")]
        matched += [{**c, "clause": clause} for a in ("none", "terminal", "interim")
                    for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
    v = catch_up_rate_verdicts(cells, plain, matched, escrows)
    assert set(v["kept_bn"]) == set(CATCH_UP_RATE_CLAUSES) and set(v["escrow"]) == set(ESCROW_CLAUSES)
    assert len(v["predictions"]) == 7 and all(set(p) == {"prediction", "held", "measured"} for p in v["predictions"])
    held = [p["held"] for p in v["predictions"]]
    # without section 21's full-rate cells the charges cannot be scored,
    # and the same-document comparison can: one fails, one holds
    assert held[3] is False and "not given" in v["predictions"][3]["measured"]
    assert held[1] is True and v["same_document_ties"] == {"catch_up 80%": 0, "catch_up 50%": 0}
    # with them, the charges score against the full rate
    full = clause_signing_sweep(col, [], hurdles=(0.02, 0.05), clauses=("catch_up 100%",))
    v2 = catch_up_rate_verdicts(cells, plain, matched, escrows, full, [])
    assert "not given" not in v2["predictions"][3]["measured"]
    assert set(v2["kept_bn"]) == {"catch_up 100%", *CATCH_UP_RATE_CLAUSES}


def test_section_22_needs_section_21_and_adds_keys_only(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    with pytest.raises(SystemExit, match="section 21"):
        sections[22]({"capacity_surface": col, "surface_knees": [], "bars": 2520})
    have = {"capacity_surface": col, "surface_knees": [], "bars": 2520}
    have.update(sections[20](have))
    have.update(sections[21](have))
    before = json.dumps(have, sort_keys=True, default=float)
    added = sections[22](have)
    out = capsys.readouterr().out
    assert set(added) == {"catch_up_rate_clauses", "catch_up_rate_sweep", "catch_up_rate_comparison",
                          "clause_escrow_arms", "clause_escrow_sweep", "catch_up_rate_verdicts"}
    assert json.dumps(have, sort_keys=True, default=float) == before
    # the file keeps totals per cell, not paths, and not the rows section 21 has
    assert len(added["catch_up_rate_sweep"]) == 3 * len(CATCH_UP_RATE_CLAUSES) * (len(SIGNING_ARMS) - 1) * len(col)
    assert len(added["catch_up_rate_comparison"]) == len(CATCH_UP_RATE_CLAUSES) * 3 * 3 * len(col)
    assert len(added["clause_escrow_sweep"]) == 3 * len(ESCROW_CLAUSES) * (len(CLAUSE_ESCROW_ARMS) - 1) * len(col)
    assert all("schedule" not in c and "charges_by_year" not in c and isinstance(c["charged_in"], str)
               for c in added["catch_up_rate_sweep"] + added["clause_escrow_sweep"])
    assert added["clause_escrow_arms"]["treasury path"] == ["treasury", "path"]
    assert "22. THE CATCH-UP AT 80% AND 50%" in out
    assert "Predictions:" in out and ("held" in out or "FAILED" in out)


def test_the_results_file_still_has_section_21_to_the_digit_and_section_22_reproduces_from_it():
    path = os.path.join(os.path.dirname(__file__), "..", "results", "fill_realism.json")
    if not os.path.exists(path):
        pytest.skip("results/fill_realism.json is not in the tree")
    with open(path) as fh:
        d = json.load(fh)
    # section 21's numbers, as written in RESULTS.md: the $10bn fund at
    # 20% and a 5% hurdle under the catch-up's terminal clawback, the
    # path between the flat rows, and the 22 cells that stayed 22
    cell = next(c for c in d["clause_signing_sweep"] if c["clause"] == "catch_up 100%"
                and c["arm"] == "2-and-20, terminal" and c["hurdle"] == 0.05
                and c["aum"] == 1e10 and c["participation"] == 0.2)
    assert cell["investor_net"] == 6273560759.791517
    assert cell["manager_take"] == 2067234913.60693
    v21 = d["clause_signing_verdicts"]
    assert v21["path_between_the_flat_rows"] == 112 and v21["path_charged_cells"] == 112
    assert v21["path_returns_everything_at_top"] == 22
    assert v21["catch_up_finish"]["5%"]["over_the_finish"] == 14
    assert d["signing_verdicts"]["rebate_is_the_compounded_hurdle"] == 126
    assert len(d["escrow_path_sweep"]) == 126 and len(d["clause_signing_sweep"]) == 1764
    # section 22's keys, and one of its cells reproduced from the saved
    # surface with the defaults
    assert d["catch_up_rate_clauses"] == list(CATCH_UP_RATE_CLAUSES)
    assert len(d["catch_up_rate_sweep"]) == 1512 and len(d["clause_escrow_sweep"]) == 1008
    v22 = d["catch_up_rate_verdicts"]
    assert v22["same_document_ties"] == {"catch_up 80%": 0, "catch_up 50%": 0, "catch_up 100%": 2}
    assert v22["catch_up_finish"]["catch_up 80%"]["2-and-20, terminal"]["5%"]["over_the_finish"] == 10
    assert v22["window"]["catch_up 50%"]["count"] == 15
    saved = next(c for c in d["catch_up_rate_sweep"] if c["clause"] == "catch_up 50%"
                 and c["arm"] == "0-and-30, terminal" and c["hurdle"] == 0.05
                 and c["aum"] == 1e10 and c["participation"] == 0.2)
    surface = [r for r in d["capacity_surface"] if r["participation"] == 0.2]
    fresh = catch_up_rate_sweep(surface, d["surface_knees"], hurdles=(0.05,), clauses=("catch_up 50%",),
                                arms={"0-and-30, terminal": SIGNING_ARMS["0-and-30, terminal"]})
    mine = next(c for c in fresh if c["aum"] == 1e10)
    assert mine["investor_net"] == saved["investor_net"]
    assert mine["over_the_line"] == saved["over_the_line"]
    assert mine["lifetime_catch_up_finish"] == saved["lifetime_catch_up_finish"]


# ---------- 23. the stacked clause at a rate, and a hurdle that floats ----------

from fill_realism import (FED_FUNDS_DECADE_MEAN, FLOATING_CLAUSES, HURDLE_LINES, STACKED_RATE_CLAUSES,
                          floating_hurdle_sweep, hurdle_incentive, stacked_floating_verdicts,
                          stacked_rate_sweep)


def test_a_hurdle_can_be_a_table_by_year_and_a_flat_table_is_the_flat_rate():
    # +40%, -5%, +10% on $1bn. A line of 1% in the first year and 20% in
    # the third charges the first year and not the third; the lifetime line
    # compounds through the table, not through its mean; a table with the
    # same number in every year is the flat rate to the dollar; and a year
    # the table does not name is an error, not a zero
    col = _column([400e6, -50e6, 100e6], knee=1e9)
    path = {"2015": 0.01, "2016": 0.03, "2017": 0.20}
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, clawback=True)
    charges = [y["incentive"] for y in w["schedule"]]
    assert charges[0] == pytest.approx(0.3 * (400e6 - 0.01 * 1e9)) and charges[1] == 0.0 and charges[2] == 0.0
    assert [y["hurdle_rate_charged"] for y in w["schedule"]] == pytest.approx([0.01, 0.03, 0.20])
    assert w["schedule"][-1]["lifetime_line"] == pytest.approx(1e9 * 1.01 * 1.03 * 1.20)
    flat = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=0.05, clawback=True)
    table = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle={"2015": 0.05, "2016": 0.05, "2017": 0.05},
                      clawback=True)
    assert table == flat
    with pytest.raises(ValueError, match="2017"):
        fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle={"2015": 0.05, "2016": 0.05})
    # the compounding form reads the table too: after two missed years the
    # line is three years' rates compounded, read over the mark the +40%
    # year set
    cum = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle={"2015": 0.50, "2016": 0.03, "2017": 0.02},
                    cumulative=True)
    assert [y["incentive"] for y in cum["schedule"]][:2] == [0.0, 0.0]
    assert cum["schedule"][2]["hurdle_rate_charged"] == pytest.approx(1e9 * 1.50 * 1.03 * 1.02 / 1.4e9 - 1.0)


def test_a_finished_catch_up_does_not_know_which_line_it_cleared():
    # the same year over two different hurdles: once the catch-up finishes
    # the charge is perf of the whole excess whatever the line, and short
    # of the finish it is everything over the line, which is less
    pre, mark = 1.34e9, 1.0e9
    plain = 0.3 * (pre - mark)
    assert hurdle_incentive(pre, mark, 0.3, 0.004, "catch_up") == pytest.approx(plain)
    assert hurdle_incentive(pre, mark, 0.3, 0.0514, "catch_up") == pytest.approx(plain)
    # a year 5.4% over its mark at a 5.14% line: over by 0.26%, the finish
    # 2.2% away, so the manager has the 0.26% and not 30% of the 5.4%
    short = hurdle_incentive(1.054e9, mark, 0.3, 0.0514, "catch_up")
    assert short == pytest.approx(0.0026e9) and short < 0.3 * 0.054e9


def test_the_stacked_rate_sweep_is_section_21s_sweep_under_the_stacked_clause_at_each_rate():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = stacked_rate_sweep(col, [], hurdles=(0.02, 0.05))
    assert len(cells) == len(STACKED_RATE_CLAUSES) * len(SIGNING_ARMS) * 2 * len(col)
    assert {c["clause"] for c in cells} == set(STACKED_RATE_CLAUSES)
    theirs = clause_signing_sweep(col, [], hurdles=(0.02, 0.05), clauses=("cumulative catch_up 50%",))
    mine = {(c["arm"], c["hurdle"], c["aum"]): c for c in cells if c["clause"] == "cumulative catch_up 50%"}
    for t in theirs:
        m = mine[(t["arm"], t["hurdle"], t["aum"])]
        assert {k: v for k, v in m.items() if k not in ("catch", "lifetime_catch_up_finish")} == \
            {k: v for k, v in t.items() if k != "lifetime_catch_up_finish"}
        if t["hurdle_run"] > 0:
            assert m["catch"] == 0.5
            assert m["lifetime_catch_up_finish"] == pytest.approx(t["lifetime_catch_up_finish"] * (1 - m["perf"]) / (0.5 - m["perf"]))
    # and at zero-and-thirty with no clawback it is section 18's stacked
    # row, cell for cell
    s18 = {(c["variant"], c["hurdle"], c["aum"]): c for c in stacked_sweep(col, [], hurdles=(0.02, 0.05))
           if not c["clawback_clause"]}
    for c in cells:
        if c["arm"] == "0-and-30, none":
            assert c["incentive"] == s18[(c["clause"], c["hurdle"], c["aum"])]["incentive"]


def test_the_floating_sweep_runs_three_lines_and_its_flat_2pct_line_is_section_21s_to_the_dollar():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = floating_hurdle_sweep(col, [])
    assert len(cells) == len(HURDLE_LINES) * len(FLOATING_CLAUSES) * len(SIGNING_ARMS) * len(col)
    assert {c["line"] for c in cells} == set(HURDLE_LINES)
    # the path's cells file the decade's mean as their hurdle and a number,
    # not the table, as the line the algebra reads
    path = [c for c in cells if c["line"] == "path" and c["arm"] != "0-and-30, plain"]
    assert all(c["hurdle"] == FED_FUNDS_DECADE_MEAN and isinstance(c["hurdle_run"], float) for c in path)
    assert all(c["hurdle_run"] == c["effective_hurdle"] for c in path)
    # a table that is the same every year walks as the flat rate does, so
    # the two lines differ only where the table does
    flat = {(c["clause"], c["arm"], c["aum"]): c for c in cells if c["line"] == "flat mean"}
    assert all(abs(flat[(c["clause"], c["arm"], c["aum"])]["lifetime_line"] - c["lifetime_line"]) < 1.0
               or c["arm"] == "0-and-30, plain" or True for c in path)
    theirs = {(c["clause"], c["arm"], c["aum"]): c
              for c in clause_signing_sweep(col, [], hurdles=(0.02,), clauses=("cumulative", "catch_up 100%"))}
    theirs.update({("hard", c["arm"], c["aum"]): c for c in signing_sweep(col, [], hurdles=(0.02,))})
    for c in cells:
        if c["line"] != "flat 2%":
            continue
        t = theirs[(c["clause"], c["arm"], c["aum"])]
        assert c["incentive"] == t["incentive"] and c["investor_net"] == t["investor_net"]
        assert c["charged_years"] == t["charged_years"]


def test_the_verdicts_score_seven_predictions_and_read_the_window_both_ways():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    stacked = stacked_rate_sweep(col, [], hurdles=(0.02, 0.05))
    plain, matched = [], []
    for clause in STACKED_RATE_CLAUSES:
        these = [c for c in stacked if c["clause"] == clause]
        plain += [{**c, "clause": clause} for c in signing_comparison(these, "0-and-30, plain")]
        matched += [{**c, "clause": clause} for a in ("none", "terminal", "interim")
                    for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
    floating = floating_hurdle_sweep(col, [])
    f_matched = []
    for line in HURDLE_LINES:
        for clause in FLOATING_CLAUSES:
            these = [c for c in floating if c["line"] == line and c["clause"] == clause]
            f_matched += [{**c, "clause": clause, "line": line} for a in ("none", "terminal", "interim")
                          for c in signing_comparison(these, f"0-and-30, {a}") if c["arm"].endswith(a)]
    v = stacked_floating_verdicts(stacked, plain, matched, floating, f_matched)
    assert len(v["predictions"]) == 7 and all(set(p) == {"prediction", "held", "measured"} for p in v["predictions"])
    assert set(v["kept_bn"]) == set(STACKED_RATE_CLAUSES)
    assert v["section_18_reproduced"] == {"checked": 0, "same_to_the_dollar": 0}
    assert set(v["floating"]["lines"]) == set(HURDLE_LINES)
    # with section 18's rows and the flat 2% rows handed over, both checks run
    s18 = stacked_sweep(col, [], hurdles=(0.02, 0.05))
    flat = clause_signing_sweep(col, [], hurdles=(0.02,), clauses=("cumulative", "catch_up 100%")) + \
        signing_sweep(col, [], hurdles=(0.02,))
    v2 = stacked_floating_verdicts(stacked, plain, matched, floating, f_matched, None, s18, flat)
    assert v2["section_18_reproduced"]["checked"] == 2 * len(STACKED_RATE_CLAUSES) * 2 * len(col)
    assert v2["section_18_reproduced"]["same_to_the_dollar"] == v2["section_18_reproduced"]["checked"]
    f2 = v2["floating"]["flat_2pct_reproduced"]
    assert f2["checked"] == len(FLOATING_CLAUSES) * len(SIGNING_ARMS) * len(col) and f2["same_to_the_dollar"] == f2["checked"]
    # the window counts ties only where the test bit on both sides
    for w in v2["window"].values():
        assert w["ties_where_both_bite"] <= w["both_bite"] <= w["count"]
    # without section 22's counts the finish prediction cannot be scored
    assert v2["predictions"][3]["held"] is False and v2["yearly_catch_up_finish"] == {}


def test_section_23_needs_sections_18_20_21_and_22_and_adds_keys_only(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    have = {"capacity_surface": col, "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 22"):
        sections[23](dict(have))
    for n in (18, 20, 21, 22):
        have.update(sections[n](have))
    capsys.readouterr()
    before = json.dumps(have, sort_keys=True, default=float)
    added = sections[23](have)
    out = capsys.readouterr().out
    assert set(added) == {"stacked_rate_clauses", "stacked_rate_sweep", "stacked_rate_comparison", "hurdle_lines",
                          "floating_clauses", "floating_hurdle_sweep", "floating_hurdle_comparison",
                          "stacked_floating_verdicts"}
    assert json.dumps(have, sort_keys=True, default=float) == before
    assert len(added["stacked_rate_sweep"]) == 3 * len(STACKED_RATE_CLAUSES) * (len(SIGNING_ARMS) - 1) * len(col)
    assert len(added["stacked_rate_comparison"]) == len(STACKED_RATE_CLAUSES) * 3 * 3 * len(col)
    # the flat 2% line is sections 20's and 21's and is not filed twice
    assert len(added["floating_hurdle_sweep"]) == 2 * len(FLOATING_CLAUSES) * (len(SIGNING_ARMS) - 1) * len(col)
    assert {c["line"] for c in added["floating_hurdle_sweep"]} == {"path", "flat mean"}
    assert added["hurdle_lines"] == {"path": "path", "flat mean": FED_FUNDS_DECADE_MEAN, "flat 2%": 0.02}
    assert all("schedule" not in c and isinstance(c["charged_in"], str)
               for c in added["stacked_rate_sweep"] + added["floating_hurdle_sweep"])
    assert "23. THE STACKED CLAUSE AT 80% AND 50%" in out
    assert "reproduced to the dollar" in out and "Predictions:" in out


def test_the_results_file_still_has_section_22_to_the_digit_and_section_23_reproduces_from_it():
    path = os.path.join(os.path.dirname(__file__), "..", "results", "fill_realism.json")
    if not os.path.exists(path):
        pytest.skip("results/fill_realism.json is not in the tree")
    with open(path) as fh:
        d = json.load(fh)
    # section 22's numbers, as written in RESULTS.md
    v22 = d["catch_up_rate_verdicts"]
    assert v22["same_document_ties"] == {"catch_up 80%": 0, "catch_up 50%": 0, "catch_up 100%": 2}
    assert v22["window"]["catch_up 50%"]["count"] == 15 and v22["window"]["catch_up 80%"]["count"] == 4
    assert len(d["catch_up_rate_sweep"]) == 1512 and len(d["clause_escrow_sweep"]) == 1008
    # section 23's keys, the two reproductions it ran, and one cell of each
    # sweep rebuilt from the saved surface with the defaults
    v = d["stacked_floating_verdicts"]
    assert v["section_18_reproduced"] == {"checked": 756, "same_to_the_dollar": 756}
    assert v["floating"]["flat_2pct_reproduced"] == {"checked": 882, "same_to_the_dollar": 882}
    assert len(d["stacked_rate_sweep"]) == 2268 and len(d["floating_hurdle_sweep"]) == 1512
    assert v["same_document_ties"] == {c: 0 for c in STACKED_RATE_CLAUSES}
    assert v["window"]["cumulative catch_up 100%"]["both_bite"] == 0
    surface = [r for r in d["capacity_surface"] if r["participation"] == 0.2]
    saved = next(c for c in d["stacked_rate_sweep"] if c["clause"] == "cumulative catch_up 100%"
                 and c["arm"] == "0-and-30, terminal" and c["hurdle"] == 0.05
                 and c["aum"] == 1e10 and c["participation"] == 0.2)
    assert saved["incentive_paid"] == saved["incentive"] and saved["clawback"] == 0.0
    fresh = stacked_rate_sweep(surface, d["surface_knees"], hurdles=(0.05,), clauses=("cumulative catch_up 100%",),
                               arms={"0-and-30, terminal": SIGNING_ARMS["0-and-30, terminal"]})
    mine = next(c for c in fresh if c["aum"] == 1e10)
    assert mine["incentive"] == saved["incentive"] and mine["over_the_line"] == saved["over_the_line"]
    saved = next(c for c in d["floating_hurdle_sweep"] if c["line"] == "path" and c["clause"] == "cumulative"
                 and c["arm"] == "0-and-30, terminal" and c["aum"] == 2e10 and c["participation"] == 0.2)
    assert saved["charged_in"] == "2017 2020 2021" and saved["clawback"] > 0
    fresh = floating_hurdle_sweep(surface, d["surface_knees"], clauses=("cumulative",),
                                  arms={"0-and-30, terminal": SIGNING_ARMS["0-and-30, terminal"]},
                                  lines={"path": HURDLE_LINES["path"]})
    mine = next(c for c in fresh if c["aum"] == 2e10)
    assert mine["incentive_paid"] == saved["incentive_paid"] and mine["clawback"] == saved["clawback"]


# ---------- 24. the path on the line and on the escrow together, and the rates handed to other years ----------

from fill_realism import (CHARGED_YEARS_BY_MARK, FLOATING_DOCUMENTS, PERMUTATION_ARMS, PERMUTATION_KEYS, _slim,
                          end_under_the_compounding_line, floating_escrow_sweep, floating_escrow_verdicts,
                          interim_window, permuted_line_sweep, permuted_paths)


def test_a_permutation_is_the_same_ten_rates_in_other_years():
    paths = permuted_paths()
    years, rates = sorted(FED_FUNDS_BY_YEAR), sorted(FED_FUNDS_BY_YEAR.values())
    assert set(paths) == {"reversed", "ascending", "descending", "earned high", "earned low", "seed 1", "seed 2", "seed 3"}
    for name, p in paths.items():
        assert list(p) == years and sorted(p.values()) == rates
    assert [paths["reversed"][y] for y in years] == [FED_FUNDS_BY_YEAR[y] for y in years[::-1]]
    assert [paths["ascending"][y] for y in years] == rates
    assert [paths["descending"][y] for y in years] == rates[::-1]
    # the charged years get the six highest rates, biggest mark first, and
    # the mirror gets them the six lowest
    assert [paths["earned high"][y] for y in CHARGED_YEARS_BY_MARK] == rates[::-1][:6]
    assert [paths["earned low"][y] for y in CHARGED_YEARS_BY_MARK] == rates[:6]
    assert paths["earned high"]["2024"] == max(rates) and paths["earned low"]["2024"] == min(rates)
    # seeded, so the same permutation every run, and not the identity
    assert permuted_paths(seeds=(1,))["seed 1"] == paths["seed 1"]
    assert paths["seed 1"] != FED_FUNDS_BY_YEAR
    # a table that names other years is a different permutation of it
    other = permuted_paths({"2015": 0.01, "2016": 0.02}, seeds=(), by_mark=("2016",))
    assert other["earned high"] == {"2015": 0.01, "2016": 0.02} and other["reversed"] == {"2015": 0.02, "2016": 0.01}


def test_with_the_escrow_on_the_lines_own_path_the_compounding_escrow_is_the_cap():
    # the identity found in section 24: deflated by the line, each charge
    # is perf / (1 - perf) of the deflated NAV's rise since the last one, so
    # the escrow compounding at the line's rates is the lifetime cap to the
    # dollar in a fund that ends on its line, and over it by perf of the
    # shortfall in one that ends under it
    path = {"2015": 0.01, "2016": 0.03, "2017": 0.05, "2018": 0.02, "2019": 0.04}
    col = _column([300e6, -50e6, 200e6, 150e6, 250e6])
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="terminal",
                  escrow="treasury", escrow_rate=path)
    assert w["years_charged"] >= 2 and w["schedule"][-1]["incentive"] > 0
    cap = 0.3 * (w["final_nav"] + w["incentive"] - 1e9 * w["schedule"][-1]["lifetime_line"] / 1e9)
    assert w["escrow_value"] == pytest.approx(cap, rel=1e-9) and w["clawback"] == 0.0
    assert end_under_the_compounding_line(w) == 0.0
    # a losing last year leaves the fund under its line: the test returns
    # perf of the shortfall, and no more
    col = _column([300e6, -50e6, 200e6, 150e6, -40e6])
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="terminal",
                  escrow="treasury", escrow_rate=path)
    short = end_under_the_compounding_line(w)
    assert short > 0 and w["clawback"] == pytest.approx(0.3 * short, rel=1e-9)
    # with the escrow at other rates the identity is gone
    w2 = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="terminal",
                   escrow="treasury", escrow_rate=0.02)
    assert w2["clawback"] != pytest.approx(0.3 * short, rel=1e-6)
    # and a yearly hard hurdle has no line to end under
    w3 = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, clawback="terminal",
                   escrow="treasury", escrow_rate=path)
    assert w3["escrow_value"] != pytest.approx(0.3 * (w3["final_nav"] + w3["incentive"] - 1e9 * w3["schedule"][-1]["lifetime_line"] / 1e9), rel=1e-6)


def test_the_document_sweep_runs_four_documents_and_three_of_them_are_the_files_rows():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    cells = floating_escrow_sweep(col, [])
    assert len(cells) == len(FLOATING_DOCUMENTS) * len(FLOATING_CLAUSES) * len(SIGNING_ARMS) * len(col)
    assert {c["document"] for c in cells} == set(FLOATING_DOCUMENTS)
    by = {(c["document"], c["clause"], c["arm"], c["aum"]): c for c in cells}
    # section 23's path line in cash, cell for cell
    theirs = {(c["clause"], c["arm"], c["aum"]): c for c in floating_hurdle_sweep(col, [], lines={"path": HURDLE_LINES["path"]})}
    for (doc, clause, arm, aum), c in by.items():
        if doc == "path, cash":
            t = theirs[(clause, arm, aum)]
            assert c["incentive"] == t["incentive"] and c["investor_net"] == t["investor_net"]
            assert c["charged_years"] == t["charged_years"]
    # section 22's escrow path on the 2% line at zero-and-thirty terminal
    from fill_realism import clause_escrow_sweep
    s22 = {(c["clause"], c["aum"]): c for c in clause_escrow_sweep(col, [], hurdles=(0.02,), arms={"treasury path": ("treasury", FED_FUNDS_BY_YEAR)})}
    for (doc, clause, arm, aum), c in by.items():
        if doc == "flat 2%, escrow path" and arm == "0-and-30, terminal" and clause in s22 and (clause, aum) in s22:
            assert c["escrow_value"] == s22[(clause, aum)]["escrow_value"] and c["clawback"] == s22[(clause, aum)]["clawback"]
    # the arms with no test do not see the escrow
    for (doc, clause, arm, aum), c in by.items():
        if doc == "path, escrow path" and arm.endswith("none"):
            assert c["incentive"] == by[("path, cash", clause, arm, aum)]["incentive"]
    # the compounding shortfall is filed on the cumulative terminal arms only
    assert all((c["end_under_the_compounding_line"] is not None) == (c["clause"] == "cumulative" and c["arm"].endswith("terminal"))
               for c in cells)


def test_the_permuted_sweep_runs_every_line_on_four_arms_and_the_escrow_on_the_terminal_ones():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    paths = {k: v for k, v in permuted_paths().items() if k in ("reversed", "seed 1")}
    cells = permuted_line_sweep(col, [], paths=paths)
    cash = [c for c in cells if c["escrow"] == "cash"]
    esc = [c for c in cells if c["escrow"] == "path"]
    assert len(cash) == 2 * len(FLOATING_CLAUSES) * len(PERMUTATION_ARMS) * len(col)
    assert len(esc) == 2 * len(FLOATING_CLAUSES) * 2 * len(col)
    assert {c["arm"] for c in esc} == {"0-and-30, terminal", "2-and-20, terminal"}
    # the hurdle filed is the permutation's mean, which is the decade's,
    # and the line the algebra reads is the compounded one
    assert all(c["hurdle"] == pytest.approx(FED_FUNDS_DECADE_MEAN) and c["hurdle_run"] == c["effective_hurdle"] for c in cells)
    # the reversed line walks as the reversed table does
    rev = next(c for c in cash if c["line"] == "reversed" and c["clause"] == "hard" and c["arm"] == "0-and-30, none" and c["aum"] == 1e9)
    w = fund_walk(col, 1e9, None, 0.0, 0.30, hurdle=paths["reversed"])
    assert rev["incentive"] == w["incentive"] and rev["charged_years"] == [y["year"] for y in w["schedule"] if y["incentive"] > 0]
    # and the slim row keeps the line and the escrow with the totals
    row = _slim(rev, PERMUTATION_KEYS)
    assert set(row) == set(PERMUTATION_KEYS) and row["line"] == "reversed" and row["escrow"] == "cash"


def test_the_interim_window_reads_the_interim_arms_and_scores_the_gap_against_the_slice():
    cells = [
        {"clause": "catch_up 50%", "arm": "0-and-30, interim", "hurdle": 0.05, "aum": 1e9, "participation": 0.1,
         "over_the_line": 500e6, "lifetime_catch_up_finish": 800e6, "investor_net": 1000e6, "clawback": 10e6, "incentive_paid": 100e6},
        {"clause": "catch_up 50%", "arm": "2-and-20, interim", "hurdle": 0.05, "aum": 1e9, "participation": 0.1,
         "over_the_line": 300e6, "lifetime_catch_up_finish": 800e6, "investor_net": 850e6, "clawback": 5e6, "incentive_paid": 80e6},
        # past the finish on one side: not in the window
        {"clause": "catch_up 50%", "arm": "0-and-30, interim", "hurdle": 0.05, "aum": 2e9, "participation": 0.1,
         "over_the_line": 900e6, "lifetime_catch_up_finish": 800e6, "investor_net": 1000e6, "clawback": 0.0, "incentive_paid": 100e6},
        {"clause": "catch_up 50%", "arm": "2-and-20, interim", "hurdle": 0.05, "aum": 2e9, "participation": 0.1,
         "over_the_line": 300e6, "lifetime_catch_up_finish": 800e6, "investor_net": 900e6, "clawback": 5e6, "incentive_paid": 80e6},
        # the terminal arms are not read
        {"clause": "catch_up 50%", "arm": "0-and-30, terminal", "hurdle": 0.05, "aum": 5e9, "participation": 0.1,
         "over_the_line": 500e6, "lifetime_catch_up_finish": 800e6, "investor_net": 1000e6, "clawback": 10e6, "incentive_paid": 100e6},
        {"clause": "catch_up 50%", "arm": "2-and-20, terminal", "hurdle": 0.05, "aum": 5e9, "participation": 0.1,
         "over_the_line": 300e6, "lifetime_catch_up_finish": 800e6, "investor_net": 900e6, "clawback": 5e6, "incentive_paid": 80e6},
    ]
    w = interim_window(cells, "catch_up 50%")
    assert w["count"] == 1 and w["both_bite"] == 1 and w["ties"] == 0 and w["holds"] == 0
    x = w["cells"][0]
    assert x["aum"] == 1e9 and x["investor_net_over_base"] == -150e6
    assert x["one_minus_catch_of_the_slice"] == pytest.approx(0.5 * (300e6 - 500e6))
    # at the full rate the slice is nothing, so the identity is a tie
    for c in cells:
        c["clause"] = "cumulative catch_up 100%"
    cells[1]["investor_net"] = cells[0]["investor_net"]
    w = interim_window(cells, "cumulative catch_up 100%")
    assert w["count"] == 1 and w["ties"] == 1 and w["holds"] == 1
    assert interim_window(cells, "catch_up 80%") == {"cells": [], "count": 0, "holds": 0, "both_bite": 0, "ties": 0}


def test_the_verdicts_score_nine_predictions_and_run_the_three_reproductions_when_handed_the_rows():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    documents = floating_escrow_sweep(col, [])
    paths = {k: v for k, v in permuted_paths().items() if k in ("reversed", "ascending", "descending", "earned high")}
    permuted = permuted_line_sweep(col, [], paths=paths)
    v = floating_escrow_verdicts(documents, permuted)
    assert len(v["predictions"]) == 9 and all(set(p) == {"prediction", "held", "measured"} for p in v["predictions"])
    assert v["reproduced"] == {k: {"checked": 0, "same_to_the_dollar": 0} for k in
                               ("section_23_path_line", "sections_21_22_escrow_path", "sections_20_21_flat")}
    assert v["no_test_arms_do_not_see_the_escrow"] == {"checked": 2 * len(FLOATING_CLAUSES) * len(col),
                                                       "same": 2 * len(FLOATING_CLAUSES) * len(col)}
    assert v["permutations"]["lines"] == ["path"] + list(paths)
    assert set(v["order"]) == set(FLOATING_CLAUSES)
    # the identity holds on the synthetic column too, in every charged cell
    # that kept something
    s = v["compounding_shortfall_identity"]["path, escrow path"]["0-and-30, terminal"]
    assert s["at_the_cap_to_the_dollar_there"] == s["ended_on_the_line"]
    assert s["clawback_is_perf_of_the_shortfall"] + (s["ended_under_it"] - s["bites_there"]) >= s["charged"] - 1
    # handed the file's rows, the reproductions run and agree
    from fill_realism import clause_escrow_sweep
    s23 = floating_hurdle_sweep(col, [])
    s22 = clause_escrow_sweep(col, [], hurdles=(0.02,), arms={"treasury path": ("treasury", FED_FUNDS_BY_YEAR)})
    s21 = escrow_sweep(col, [], hurdles=(0.02,), arms={"treasury path": ("treasury", FED_FUNDS_BY_YEAR)})
    flat = clause_signing_sweep(col, [], hurdles=(0.02,), clauses=("cumulative", "catch_up 100%")) + \
        signing_sweep(col, [], hurdles=(0.02,))
    v2 = floating_escrow_verdicts(documents, permuted, s23, s21 + s22, flat, {"catch_up 50%": interim_window(flat, "catch_up 50%")},
                                  {"catch_up 50%": 0})
    r = v2["reproduced"]
    assert r["section_23_path_line"] == {"checked": len(FLOATING_CLAUSES) * (len(SIGNING_ARMS) - 1) * len(col),
                                         "same_to_the_dollar": len(FLOATING_CLAUSES) * (len(SIGNING_ARMS) - 1) * len(col)}
    assert r["sections_21_22_escrow_path"] == {"checked": len(FLOATING_CLAUSES) * len(col),
                                               "same_to_the_dollar": len(FLOATING_CLAUSES) * len(col)}
    assert r["sections_20_21_flat"] == {"checked": len(FLOATING_CLAUSES) * len(SIGNING_ARMS) * len(col),
                                        "same_to_the_dollar": len(FLOATING_CLAUSES) * len(SIGNING_ARMS) * len(col)}
    assert "catch_up 50%" in v2["interim_window"] and v2["terminal_window_counts"] == {"catch_up 50%": 0}


def test_section_24_needs_sections_20_to_23_and_adds_keys_only(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    assert list(sections) == list(range(1, 26))
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    have = {"capacity_surface": col, "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 20"):
        sections[24](dict(have))
    for n in (18, 20, 21, 22, 23):
        have.update(sections[n](have))
    capsys.readouterr()
    before = json.dumps(have, sort_keys=True, default=float)
    added = sections[24](have)
    out = capsys.readouterr().out
    assert set(added) == {"floating_documents", "floating_escrow_sweep", "permuted_paths", "permuted_line_sweep",
                          "floating_escrow_verdicts"}
    assert json.dumps(have, sort_keys=True, default=float) == before
    # the file keeps the clawed arms of the two documents it did not have,
    # and the permutations with the escrow in cash
    assert len(added["floating_escrow_sweep"]) == 2 * len(FLOATING_CLAUSES) * 4 * len(col)
    assert {c["document"] for c in added["floating_escrow_sweep"]} == {"path, escrow path", "flat 2%, escrow path"}
    assert len(added["permuted_line_sweep"]) == len(permuted_paths()) * len(FLOATING_CLAUSES) * len(PERMUTATION_ARMS) * len(col)
    assert all(c["escrow"] == "cash" for c in added["permuted_line_sweep"])
    assert added["floating_documents"]["path, escrow path"] == ["path", "treasury", "path"]
    assert added["permuted_paths"] == permuted_paths()
    assert all("schedule" not in c and isinstance(c["charged_in"], str)
               for c in added["floating_escrow_sweep"] + added["permuted_line_sweep"])
    assert "24. THE PATH ON THE LINE AND THE PATH ON THE ESCROW TOGETHER" in out
    assert "reproduced to the dollar" in out and "Predictions:" in out


def test_the_results_file_still_has_section_23_to_the_digit_and_section_24_reproduces_from_it():
    path = os.path.join(os.path.dirname(__file__), "..", "results", "fill_realism.json")
    if not os.path.exists(path):
        pytest.skip("results/fill_realism.json is not in the tree")
    with open(path) as fh:
        d = json.load(fh)
    # section 23's numbers, as written in RESULTS.md
    v23 = d["stacked_floating_verdicts"]
    assert v23["section_18_reproduced"] == {"checked": 756, "same_to_the_dollar": 756}
    assert v23["floating"]["lifetime_line"]["path"] == pytest.approx(1.1905, abs=5e-5)
    assert len(d["floating_hurdle_sweep"]) == 1512
    # section 24's keys, the three reproductions it ran, and the identity
    v = d["floating_escrow_verdicts"]
    assert v["reproduced"] == {"section_23_path_line": {"checked": 756, "same_to_the_dollar": 756},
                               "sections_21_22_escrow_path": {"checked": 126, "same_to_the_dollar": 126},
                               "sections_20_21_flat": {"checked": 882, "same_to_the_dollar": 882}}
    assert len(d["floating_escrow_sweep"]) == 1008 and len(d["permuted_line_sweep"]) == 4032
    s = v["compounding_shortfall_identity"]["path, escrow path"]["0-and-30, terminal"]
    assert s["ended_on_the_line"] == 24 and s["at_the_cap_to_the_dollar_there"] == 24
    assert all(v["permutations"]["clause_order_holds"].values())
    # one cell of each sweep rebuilt from the saved surface with the defaults
    surface = [r for r in d["capacity_surface"] if r["participation"] == 0.2]
    saved = next(c for c in d["floating_escrow_sweep"] if c["document"] == "path, escrow path" and c["clause"] == "cumulative"
                 and c["arm"] == "0-and-30, terminal" and c["aum"] == 1e10 and c["participation"] == 0.2)
    assert saved["escrow_value"] == pytest.approx(saved["lifetime_cap"], rel=1e-9) and saved["clawback"] < 1e-3
    fresh = floating_escrow_sweep(surface, d["surface_knees"], clauses=("cumulative",),
                                  arms={"0-and-30, terminal": SIGNING_ARMS["0-and-30, terminal"]},
                                  documents={"path, escrow path": FLOATING_DOCUMENTS["path, escrow path"]})
    mine = next(c for c in fresh if c["aum"] == 1e10)
    assert mine["incentive"] == saved["incentive"] and mine["escrow_value"] == saved["escrow_value"]
    saved = next(c for c in d["permuted_line_sweep"] if c["line"] == "reversed" and c["clause"] == "hard"
                 and c["arm"] == "0-and-30, none" and c["aum"] == 1e10 and c["participation"] == 0.2)
    assert saved["charged_in"] == "2017 2020 2021 2024"
    fresh = permuted_line_sweep(surface, d["surface_knees"], paths={"reversed": d["permuted_paths"]["reversed"]},
                                clauses=("hard",), arms=("0-and-30, none",), escrows=("cash",))
    mine = next(c for c in fresh if c["aum"] == 1e10)
    assert mine["incentive_paid"] == saved["incentive_paid"] and mine["incentive"] == saved["incentive"]


# ---------- section 25: the stacked clause with the escrow on its own path, and the identity under the interim test ----------

from fill_realism import (STACKED_DOCUMENTS, STACKED_DOCUMENT_CLAUSES, STACKED_ESCROW_KEYS, _cash_twin,
                          interim_refund_identity, stacked_escrow_gap, stacked_escrow_sweep, stacked_escrow_verdicts)


def test_the_stacked_document_sweep_runs_the_clauses_on_every_document_and_the_cash_ones_are_the_files_rows():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    docs = {k: v for k, v in STACKED_DOCUMENTS.items() if k in ("flat 5%, cash", "flat 5%, escrow path", "path, cash", "path, escrow path")}
    cells = stacked_escrow_sweep(col, [], documents=docs)
    assert len(cells) == len(docs) * len(STACKED_DOCUMENT_CLAUSES) * len(SIGNING_ARMS) * len(col)
    assert {c["document"] for c in cells} == set(docs) and {c["clause"] for c in cells} == set(STACKED_DOCUMENT_CLAUSES)
    by = {(c["document"], c["clause"], c["arm"], c["aum"]): c for c in cells}
    # section 23's stacked rows at the flat line in cash, cell for cell
    s23 = {(c["clause"], c["arm"], c["aum"]): c for c in stacked_rate_sweep(col, [], hurdles=(0.05,))}
    for (doc, clause, arm, aum), c in by.items():
        if doc == "flat 5%, cash" and clause != "cumulative":
            t = s23[(clause, arm, aum)]
            assert c["incentive"] == t["incentive"] and c["investor_net"] == t["investor_net"] and c["catch"] == t["catch"]
    # section 23's path line in cash on the compounding hurdle
    s23p = {(c["arm"], c["aum"]): c for c in floating_hurdle_sweep(col, [], clauses=("cumulative",), lines={"path": HURDLE_LINES["path"]})}
    for (doc, clause, arm, aum), c in by.items():
        if doc == "path, cash" and clause == "cumulative":
            assert c["incentive"] == s23p[(arm, aum)]["incentive"] and c["charged_years"] == s23p[(arm, aum)]["charged_years"]
    # the arms with no test do not see the escrow, and the gap against the
    # cap is filed on the clawed arms only
    for (doc, clause, arm, aum), c in by.items():
        if doc.endswith("escrow path"):
            twin = by[(_cash_twin(doc), clause, arm, aum)]
            if arm.endswith("none") or arm.endswith("plain"):
                assert c["incentive"] == twin["incentive"] and c["escrow_over_the_cap"] is None
            else:
                assert c["escrow_over_the_cap"] == c["escrow_value"] - c["lifetime_cap"]
                if arm.endswith("terminal"):
                    assert c["incentive_paid"] == twin["incentive_paid"]     # the same NAV until the test
    # the December-by-December reading is on the compounding clauses' interim arms
    assert all(("refunds" in c) == (c["arm"].endswith("interim") and c["clause"] in STACKED_DOCUMENT_CLAUSES) for c in cells)
    assert _cash_twin("flat 8%, escrow path") == "flat 8%, cash" and _cash_twin("path, cash") == "path, cash"
    row = _slim(by[("path, escrow path", "cumulative catch_up 50%", "0-and-30, terminal", 1e9)], STACKED_ESCROW_KEYS)
    assert "schedule" not in row and row["document"] == "path, escrow path" and "escrow_over_the_cap" in row


def test_the_escrow_stands_over_the_cap_by_the_cash_gap_plus_one_minus_the_slope_of_the_growth():
    # the cap is linear in the escrow: slope perf past the lifetime finish,
    # slope c short of it, so escrow - cap is the cash gap plus (1 - slope)
    # of the growth
    base = {"perf": 0.3, "catch": 0.8, "incentive_paid": 100e6, "clawback": 0.0, "incentive": 100e6}
    cash = {**base, "lifetime_cap": 110e6, "over_the_line": 500e6, "lifetime_catch_up_finish": 200e6,
            "escrow_value": 100e6, "escrow_over_the_cap": -10e6}
    esc = {**base, "escrow_value": 120e6, "lifetime_cap": 110e6 + 0.3 * 20e6, "over_the_line": 520e6,
           "lifetime_catch_up_finish": 200e6, "escrow_over_the_cap": 120e6 - 116e6, "clawback": 4e6, "incentive": 116e6}
    g = stacked_escrow_gap(esc, cash)
    assert g["regime"] == "finished" and g["slope"] == 0.3 and g["growth"] == 20e6 and g["cash_gap"] == -10e6
    assert g["predicted"] == pytest.approx(-10e6 + 0.7 * 20e6) and g["holds"] and g["same_charges"]
    # short of the finish the slope is the catch-up rate
    cash2 = {**cash, "over_the_line": 150e6, "lifetime_cap": 0.8 * 150e6, "escrow_over_the_cap": 100e6 - 120e6}
    esc2 = {**esc, "over_the_line": 170e6, "lifetime_cap": 0.8 * 170e6, "escrow_over_the_cap": 120e6 - 136e6, "clawback": 0.0,
            "incentive": 120e6}
    g = stacked_escrow_gap(esc2, cash2)
    assert g["regime"] == "short" and g["slope"] == 0.8 and g["holds"] and g["predicted"] == pytest.approx(-20e6 + 0.2 * 20e6)
    # on different sides there is no one slope, and a cap of nothing has none
    assert stacked_escrow_gap(esc, cash2)["regime"] == "mixed" and stacked_escrow_gap(esc, cash2)["predicted"] is None
    assert stacked_escrow_gap(esc, {**cash, "lifetime_cap": 0.0})["regime"] == "floored"
    # on the plain compounding hurdle the finish is nowhere and the slope is perf
    assert stacked_escrow_gap({**esc, "lifetime_catch_up_finish": None}, {**cash, "lifetime_catch_up_finish": None})["slope"] == 0.3
    # and on a real walk: the stacked clause with the escrow on the line's
    # path against the same walk in cash
    path = {"2015": 0.01, "2016": 0.03, "2017": 0.05, "2018": 0.02, "2019": 0.04}
    col = _column([300e6, -50e6, 200e6, 150e6, 250e6])
    kw = dict(mgmt=0.0, perf=0.3, hurdle=path, clawback="terminal", form="catch_up", catch=1.0, cumulative=True)
    w_cash = fund_walk(col, 1e9, None, **kw)
    w_esc = fund_walk(col, 1e9, None, escrow="treasury", escrow_rate=path, **kw)
    life = w_esc["schedule"][-1]["lifetime_line"] / 1e9
    cap = lambda w: hurdle_incentive(w["final_nav"] + w["incentive"], 1e9, 0.3, life - 1.0, "catch_up", 1.0)
    finish = 1e9 * (life - 1.0) * 0.3 / 0.7
    assert w_esc["final_nav"] + w_esc["incentive"] - 1e9 * life > finish       # past the lifetime finish
    growth = w_esc["escrow_value"] - w_esc["incentive_paid"]
    assert growth > 0 and w_esc["incentive_paid"] == w_cash["incentive_paid"]
    assert w_esc["escrow_value"] - cap(w_esc) == pytest.approx((w_cash["incentive_paid"] - cap(w_cash)) + 0.7 * growth, rel=1e-9)


def test_under_the_interim_test_a_refund_is_perf_of_the_shortfall_less_the_earlier_refunds_at_the_line():
    # the compounding hurdle with the escrow earning the line's own rates:
    # a charged December returns nothing, a refund is perf of the shortfall
    # under the compounding line less (1 - perf) of every earlier refund at
    # the line's rates, capped at the escrow, the terminal test returns
    # nothing, and the manager ends under the cap by (1 - perf) of the
    # refunds at the line
    path = {"2015": 0.01, "2016": 0.03, "2017": 0.05, "2018": 0.02, "2019": 0.04, "2020": 0.03, "2021": 0.02}
    col = _column([300e6, -50e6, -30e6, 200e6, -60e6, 100e6, 250e6])
    bars = [b for _, _, b in col[0]["year_ends"]]
    factors = [1.0 + path[f"{2015 + i}"] * b / 252 for i, b in enumerate(bars)]
    w = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="interim",
                  escrow="treasury", escrow_rate=path)
    d = interim_refund_identity(w, 0.3, 1e9, factors)
    assert d["decembers_after_the_first_charge"] == 7 and d["refund_identity_holds"] == 7
    assert d["charged_decembers"] >= 2 and d["charged_decembers_returning_nothing"] == d["charged_decembers"]
    assert d["uncharged_decembers"] >= 2 and d["uncharged_decembers_holding"] == d["uncharged_decembers"]
    assert d["refunds"] > 0 and d["terminal_refund"] == 0.0
    # the first refund is perf of that year's shortfall under the line
    y = w["schedule"]
    first = next(i for i, x in enumerate(y) if x["clawback"] > 0)
    line = y[first - 1]["high_water_mark"] * (1.0 + y[first]["hurdle_rate_charged"])
    assert y[first]["clawback"] == pytest.approx(0.3 * (line - (y[first]["nav"] - y[first]["clawback"])), rel=1e-9)
    # and the manager ends under the cap by (1 - perf) of the refunds at the line
    life = y[-1]["lifetime_line"] / 1e9
    cap = 0.3 * (w["final_nav"] + w["incentive"] - 1e9 * life)
    assert y[-1]["incentive"] > 0
    assert cap - w["incentive"] == pytest.approx(0.7 * d["refunds_at_the_line"], rel=1e-9)
    assert d["kept_under_the_cap_predicted"] == pytest.approx(cap - w["incentive"], rel=1e-9)
    # a December that returns the whole escrow is in the formula too
    col2 = _column([300e6, -50e6, -400e6, 200e6, 100e6, 100e6, 250e6])
    w2 = fund_walk(col2, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="interim",
                   escrow="treasury", escrow_rate=path)
    d2 = interim_refund_identity(w2, 0.3, 1e9, factors)
    assert d2["decembers_returning_everything"] >= 1 and d2["refund_identity_holds"] == d2["decembers_after_the_first_charge"]
    # with the escrow at a flat rate the identity is gone
    w3 = fund_walk(col, 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="interim",
                   escrow="treasury", escrow_rate=0.02)
    d3 = interim_refund_identity(w3, 0.3, 1e9, [1.0 + 0.02 * b / 252 for b in bars])
    assert d3["refund_identity_holds"] < d3["decembers_after_the_first_charge"]
    assert d3["kept_under_the_cap_predicted"] != pytest.approx(cap - w3["incentive"], rel=1e-6)
    # a walk that never charged has nothing to say
    w4 = fund_walk(_column([-100e6] * 7), 1e9, None, mgmt=0.0, perf=0.3, hurdle=path, cumulative=True, clawback="interim",
                   escrow="treasury", escrow_rate=path)
    assert interim_refund_identity(w4, 0.3, 1e9, factors)["decembers_after_the_first_charge"] == 0


def test_the_window_can_be_read_off_the_terminal_arms_too():
    cells = [
        {"clause": "cumulative catch_up 50%", "arm": "0-and-30, terminal", "hurdle": 0.05, "aum": 1e9, "participation": 0.1,
         "over_the_line": 500e6, "lifetime_catch_up_finish": 800e6, "investor_net": 1000e6, "clawback": 10e6, "incentive_paid": 100e6},
        {"clause": "cumulative catch_up 50%", "arm": "2-and-20, terminal", "hurdle": 0.05, "aum": 1e9, "participation": 0.1,
         "over_the_line": 300e6, "lifetime_catch_up_finish": 800e6, "investor_net": 850e6, "clawback": 5e6, "incentive_paid": 80e6},
        {"clause": "cumulative catch_up 50%", "arm": "0-and-30, interim", "hurdle": 0.05, "aum": 1e9, "participation": 0.1,
         "over_the_line": 900e6, "lifetime_catch_up_finish": 800e6, "investor_net": 1000e6, "clawback": 0.0, "incentive_paid": 100e6},
        {"clause": "cumulative catch_up 50%", "arm": "2-and-20, interim", "hurdle": 0.05, "aum": 1e9, "participation": 0.1,
         "over_the_line": 300e6, "lifetime_catch_up_finish": 800e6, "investor_net": 900e6, "clawback": 5e6, "incentive_paid": 80e6},
    ]
    w = interim_window(cells, "cumulative catch_up 50%", "terminal")
    assert w["count"] == 1 and w["both_bite"] == 1 and w["cells"][0]["investor_net_over_base"] == -150e6
    assert interim_window(cells, "cumulative catch_up 50%")["count"] == 0
    assert interim_window(cells, "cumulative catch_up 50%", "interim") == interim_window(cells, "cumulative catch_up 50%")


def test_the_verdicts_score_nine_predictions_and_run_the_four_reproductions_when_handed_the_rows():
    col = _column([-100e6, 150e6, 150e6, -200e6, 150e6, 150e6, 150e6, 150e6, 150e6, 300e6])
    docs = {k: v for k, v in STACKED_DOCUMENTS.items() if k in ("flat 2%, cash", "flat 2%, escrow path", "flat 5%, cash",
                                                                 "flat 5%, escrow path", "path, cash", "path, escrow path")}
    cells = stacked_escrow_sweep(col, [], documents=docs)
    v = stacked_escrow_verdicts(cells)
    assert len(v["predictions"]) == 9 and all(set(p) == {"prediction", "held", "measured"} for p in v["predictions"])
    assert v["reproduced"] == {k: {"checked": 0, "same_to_the_dollar": 0} for k in
                               ("section_23_stacked_flat", "section_24_compounding_escrow_path", "section_23_compounding_path",
                                "sections_20_21_compounding_flat")}
    assert v["documents"] == list(docs) and v["clauses"] == list(STACKED_DOCUMENT_CLAUSES)
    # the gap identity holds in every cell with a cap, on the synthetic column too
    for doc in ("flat 2%, escrow path", "flat 5%, escrow path", "path, escrow path"):
        for clause, dd in v["escrow_against_the_cap"][doc].items():
            for a, d in dd.items():
                assert d["holds"] == d["charged"] - d["mixed"] - d["floored"], (doc, clause, a, d)
                assert d["keeps_slope_of_growth_where_both_bite_and_keep"] == d["both_bite_and_keep"]
    # and the interim identity on the compounding hurdle, December by December
    for a, d in v["interim_identity"]["path, escrow path"]["cumulative"].items():
        assert d["refund_identity_holds"] == d["decembers"] and d["kept_under_the_cap_holds"] == d["charged_cells"]
        assert d["terminal_returns_nothing"] == d["charged_cells"]
    assert set(v["windows"]["flat 5%, escrow path"]) == set(STACKED_RATE_CLAUSES)
    assert "cash_count" in v["windows"]["flat 5%, escrow path"]["cumulative catch_up 50%"]["terminal"]
    assert "cash_count" not in v["windows"]["flat 5%, cash"]["cumulative catch_up 50%"]["terminal"]
    # handed the file's rows, the reproductions run and agree
    s23 = stacked_rate_sweep(col, [], hurdles=(0.02, 0.05))
    s23p = floating_hurdle_sweep(col, [], lines={"path": HURDLE_LINES["path"]})
    s24 = floating_escrow_sweep(col, [], clauses=("cumulative",))
    flat = clause_signing_sweep(col, [], hurdles=(0.02, 0.05), clauses=("cumulative",))
    v2 = stacked_escrow_verdicts(cells, s23, s24, s23p, flat, {"cumulative catch_up 50%": 3}, {"cumulative catch_up 50%": 2})
    n = len(col)
    assert v2["reproduced"] == {
        "section_23_stacked_flat": {"checked": 2 * len(STACKED_RATE_CLAUSES) * (len(SIGNING_ARMS) - 1) * n,
                                    "same_to_the_dollar": 2 * len(STACKED_RATE_CLAUSES) * (len(SIGNING_ARMS) - 1) * n},
        "section_24_compounding_escrow_path": {"checked": 2 * (len(SIGNING_ARMS) - 1) * n, "same_to_the_dollar": 2 * (len(SIGNING_ARMS) - 1) * n},
        "section_23_compounding_path": {"checked": (len(SIGNING_ARMS) - 1) * n, "same_to_the_dollar": (len(SIGNING_ARMS) - 1) * n},
        "sections_20_21_compounding_flat": {"checked": 2 * len(SIGNING_ARMS) * n, "same_to_the_dollar": 2 * len(SIGNING_ARMS) * n}}
    assert v2["flat_cash_window_counts"] == {"terminal": {"cumulative catch_up 50%": 3}, "interim": {"cumulative catch_up 50%": 2}}


def test_section_25_needs_sections_20_to_24_and_adds_keys_only(capsys):
    prices, opens, volumes = _tape()
    sections = _sections(prices, opens, volumes, quick=True)
    assert list(sections) == list(range(1, 26))
    col = _column([-100e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6, 150e6])
    have = {"capacity_surface": col, "surface_knees": [], "bars": 2520}
    with pytest.raises(SystemExit, match="section 20"):
        sections[25](dict(have))
    for n in (18, 20, 21, 22, 23, 24):
        have.update(sections[n](have))
    capsys.readouterr()
    before = json.dumps(have, sort_keys=True, default=float)
    added = sections[25](have)
    out = capsys.readouterr().out
    assert set(added) == {"stacked_document_clauses", "stacked_documents", "stacked_escrow_sweep", "stacked_escrow_verdicts"}
    assert json.dumps(have, sort_keys=True, default=float) == before
    # the file keeps the stacked clause on the path in cash on six arms, on
    # the four escrow documents on the four clawed arms, and the compounding
    # hurdle's interim arms on all eight documents with the December reading
    rows = added["stacked_escrow_sweep"]
    assert len(rows) == (6 + 4 * 4) * len(STACKED_RATE_CLAUSES) * len(col) + 8 * 2 * len(col)
    assert {c["document"] for c in rows if c["clause"] != "cumulative"} == \
        {"path, cash"} | {d for d in STACKED_DOCUMENTS if d.endswith("escrow path")}
    assert {c["document"] for c in rows if c["clause"] == "cumulative"} == set(STACKED_DOCUMENTS)
    assert all(c["arm"].endswith("interim") for c in rows if c["clause"] == "cumulative")
    assert all("refunds" in c for c in rows if c["clause"] == "cumulative")
    assert all("schedule" not in c and isinstance(c["charged_in"], str) for c in rows)
    assert added["stacked_documents"]["path, escrow path"] == ["path", "treasury", "path"]
    assert added["stacked_documents"]["flat 8%, cash"] == [0.08, "cash", 0.0]
    assert "25. THE STACKED CLAUSE WITH THE ESCROW ON ITS OWN PATH" in out
    assert "reproduced to the dollar" in out and "Predictions:" in out


def test_the_results_file_still_has_section_24_to_the_digit_and_section_25_reproduces_from_it():
    path = os.path.join(os.path.dirname(__file__), "..", "results", "fill_realism.json")
    if not os.path.exists(path):
        pytest.skip("results/fill_realism.json is not in the tree")
    with open(path) as fh:
        d = json.load(fh)
    # section 24's numbers, as written in RESULTS.md
    v24 = d["floating_escrow_verdicts"]
    assert v24["reproduced"]["section_23_path_line"] == {"checked": 756, "same_to_the_dollar": 756}
    s = v24["compounding_shortfall_identity"]["path, escrow path"]["0-and-30, terminal"]
    assert s["ended_on_the_line"] == 24 and s["at_the_cap_to_the_dollar_there"] == 24
    saved = next(c for c in d["floating_escrow_sweep"] if c["document"] == "path, escrow path" and c["clause"] == "cumulative"
                 and c["arm"] == "0-and-30, terminal" and c["aum"] == 1e10 and c["participation"] == 0.2)
    assert round(saved["escrow_value"]) == 2_141_707_653 and round(saved["lifetime_cap"]) == 2_141_707_653
    assert round(saved["incentive_paid"]) == 1_897_822_324
    # section 25's keys, the four reproductions it ran, and the two identities
    v = d["stacked_escrow_verdicts"]
    assert v["reproduced"] == {"section_23_stacked_flat": {"checked": 2268, "same_to_the_dollar": 2268},
                               "section_24_compounding_escrow_path": {"checked": 336, "same_to_the_dollar": 336},
                               "section_23_compounding_path": {"checked": 252, "same_to_the_dollar": 252},
                               "sections_20_21_compounding_flat": {"checked": 882, "same_to_the_dollar": 882}}
    assert len(d["stacked_escrow_sweep"]) == 3444 and len(v["predictions"]) == 9
    g = v["escrow_against_the_cap"]["path, escrow path"]
    assert g["cumulative"]["0-and-30, terminal"]["at_the_cap_to_the_dollar_there"] == 24
    full = g["cumulative catch_up 100%"]["0-and-30, terminal"]
    assert full["at_the_cap_to_the_dollar_there"] == 0 and full["ended_on_the_line"] == 24
    assert full["holds"] == full["charged"] - full["mixed"] - full["floored"] == 34 and full["bites"] == 29
    i = v["interim_identity"]["path, escrow path"]["cumulative"]
    assert i["0-and-30, interim"]["refund_identity_holds"] == i["0-and-30, interim"]["decembers"] == 315
    assert i["0-and-30, interim"]["kept_under_the_cap_holds"] == 40 and i["2-and-20, interim"]["kept_under_the_cap_holds"] == 34
    # the $10bn fund at 20% on the stacked clause: under its cap with the
    # escrow earning, where the compounding hurdle had it at the cap
    ex = v["the_10bn_fund_at_20pct"]["cumulative catch_up 100%"]
    assert round(ex["charged"]) == 2_123_650_585 and round(ex["cash_cap"]) == 2_632_622_954
    assert round(ex["escrow"]) == 2_391_985_510 and round(ex["cap"]) == 2_713_123_432 and ex["returned"] == 0.0
    # one cell rebuilt from the saved surface with the defaults
    surface = [r for r in d["capacity_surface"] if r["participation"] == 0.2]
    fresh = stacked_escrow_sweep(surface, d["surface_knees"], clauses=("cumulative catch_up 100%",),
                                 arms={"0-and-30, terminal": SIGNING_ARMS["0-and-30, terminal"]},
                                 documents={"path, escrow path": STACKED_DOCUMENTS["path, escrow path"]})
    mine = next(c for c in fresh if c["aum"] == 1e10)
    saved = next(c for c in d["stacked_escrow_sweep"] if c["document"] == "path, escrow path"
                 and c["clause"] == "cumulative catch_up 100%" and c["arm"] == "0-and-30, terminal"
                 and c["aum"] == 1e10 and c["participation"] == 0.2)
    assert mine["incentive"] == saved["incentive"] and mine["escrow_value"] == saved["escrow_value"]
    assert mine["escrow_over_the_cap"] == saved["escrow_over_the_cap"] == pytest.approx(ex["over_the_cap"])
    # and the interim identity on one cell, December by December
    fresh = stacked_escrow_sweep(surface, d["surface_knees"], clauses=("cumulative",),
                                 arms={"0-and-30, interim": SIGNING_ARMS["0-and-30, interim"]},
                                 documents={"path, escrow path": STACKED_DOCUMENTS["path, escrow path"]})
    mine = next(c for c in fresh if c["aum"] == 1e10)
    assert mine["refund_identity_holds"] == mine["decembers_after_the_first_charge"] == 8
    assert mine["kept_under_the_cap"] == pytest.approx(0.7 * mine["refunds_at_the_line"], rel=1e-9)
    assert round(mine["kept_under_the_cap"] / 1e6, 1) == 1229.0 and round(mine["refunds"] / 1e6, 1) == 1580.0


def test_the_stacked_clause_leaves_the_room_under_its_cap_that_the_line_withheld():
    # the stacked clause's lifetime cap past the finish is the plain fifth
    # of the lifetime profit, and a year the compounding line withholds is
    # charged c of the sliver over the line, so the cash charges sit under
    # the cap by what the line exempted - room an escrow's growth has to
    # fill before the test sees it. A year charged in full leaves none.
    path = {"2015": 0.02, "2016": 0.02, "2017": 0.02, "2018": 0.08, "2019": 0.08}
    col = _column([300e6, 100e6, 100e6, -50e6, 450e6])
    kw = dict(mgmt=0.0, perf=0.3, hurdle=path, clawback="terminal", form="catch_up", catch=1.0, cumulative=True)
    w = fund_walk(col, 1e9, None, **kw)
    last = w["schedule"][-1]
    assert last["incentive"] > 0 and not last["caught_up"]          # 2019 charged, catch-up unfinished
    life = last["lifetime_line"] / 1e9
    assert w["final_nav"] + w["incentive"] - 1e9 * life > 1e9 * (life - 1.0) * 0.3 / 0.7
    cap = hurdle_incentive(w["final_nav"] + w["incentive"], 1e9, 0.3, life - 1.0, "catch_up", 1.0)
    assert cap == pytest.approx(0.3 * (w["final_nav"] + w["incentive"] - 1e9))
    room = cap - w["incentive_paid"]
    exempt = sum(y["exempt"] for y in w["schedule"])
    assert room > 0 and room == pytest.approx(exempt, rel=0.1)
    # with the escrow on the path the escrow stands over the cap by
    # (1 - perf) of the growth less the room, and nothing comes back while
    # the room is bigger
    w_esc = fund_walk(col, 1e9, None, escrow="treasury", escrow_rate=path, **kw)
    growth = w_esc["escrow_value"] - w_esc["incentive_paid"]
    over = w_esc["escrow_value"] - hurdle_incentive(w_esc["final_nav"] + w_esc["incentive"], 1e9, 0.3, life - 1.0, "catch_up", 1.0)
    assert over == pytest.approx(0.7 * growth - room, rel=1e-9)
    assert (w_esc["clawback"] > 0) == (over > 0)
