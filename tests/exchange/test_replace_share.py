"""Section 13: the re-post share swept where the book survives.

The cells take a minute each, so what is tested is the plumbing around them:
the end points really are section 12's cells, the improvers-per-trade number
is what it says it is, and the scorer reads a table the right way round.
"""

import json

import pytest

from exchange.queue_position import deep_ratio, melt_buckets, paired_melt
from replace_share_study import (ENDS, OUTFILE, RATES, SECTION_12, SHARES,
                                 cell_name, monotone, reposts_per_trade,
                                 section_12_name, share_verdicts)


def test_cell_names_line_up_with_section_12s():
    assert cell_name(0.3, 0.5) == "0.3_r0.5"
    assert section_12_name(0.3, 0.0) == "0.3_0.3_clean_r0.0"
    assert section_12_name(0.15, 1.0) == "0.15_0.3_clean_r1.0"
    assert RATES == (0.15, 0.30) and SHARES == (0.25, 0.5, 0.75) and ENDS == (0.0, 1.0)


def test_reposts_per_trade_is_improvers_per_market_order():
    flow = {"live_cancels_per_event": 0.30, "replaced_share": 0.5,
            "trades_per_event": 0.54}
    assert reposts_per_trade(flow) == pytest.approx(0.15 / 0.54)
    # section 12's no-re-post flow has no replaced_share key at all
    assert reposts_per_trade({"live_cancels_per_event": 0.15,
                              "trades_per_event": 0.67}) == 0.0


def test_monotone_reads_both_ways():
    assert monotone([1, 2, 2, 3])
    assert not monotone([1, 3, 2])
    assert monotone([3, 2, 2, 1], rising=False)
    assert not monotone([3, 1, 2], rising=False)


def _table(held, melt5, melt20, traded):
    rows = []
    for lo, hi in ((0, 200), (200, 1_000), (1_000, 5_000), (5_000, 20_000), (20_000, 10**9)):
        rows.append({"lo": lo, "hi": hi, "held_fill_rate": held, "melt_fill_rate": held,
                     "cancelled_share": melt5 if lo == 5_000 else melt20,
                     "traded_share": traded})
    return rows


def test_verdicts_score_a_made_up_sweep():
    """A sweep built to satisfy every claim holds all five; moving one number
    breaks exactly the claim that reads it."""
    shares = (0.0, 0.25, 0.5, 0.75, 1.0)
    cells = {0.15: {}, 0.30: {}}
    flows = {0.15: {}, 0.30: {}}
    held15 = [0.40, 0.50, 0.60, 0.70, 0.74]
    held30 = [0.03, 0.08, 0.30, 0.50, 0.74]
    ratio30 = [0.7, 0.8, 0.9, 1.2, 1.7]
    for i, s in enumerate(shares):
        cells[0.15][s] = _table(held15[i], 0.30 - 0.03 * i, 0.24 - 0.02 * i,
                                (0.30 - 0.03 * i) * (2 + i))
        cells[0.30][s] = _table(held30[i], 0.40, 0.40 - 0.02 * i, 0.40 * ratio30[i])
        flows[0.15][s] = {"spread_ticks": 2.4 - 0.1 * i, "live_orders": 650 + 500 * i,
                          "live_cancels_per_event": 0.15, "replaced_share": s,
                          "trades_per_event": 0.7}
        flows[0.30][s] = {"spread_ticks": 4.4 - 0.7 * i, "live_orders": [9, 30, 400, 1_000, 2_000][i],
                          "live_cancels_per_event": 0.30, "replaced_share": s,
                          "trades_per_event": 0.5}
    verdicts = share_verdicts(cells, flows)
    assert len(verdicts) == 5
    assert all(v["held"] for v in verdicts), [v["claim"] for v in verdicts if not v["held"]]

    cells[0.30][0.5] = _table(0.30, 0.40, 0.36, 0.40 * 0.9)
    flows[0.30][0.5]["live_orders"] = 200          # under the 300 floor
    verdicts = share_verdicts(cells, flows)
    assert [v["held"] for v in verdicts] == [True, True, True, False, True]


def test_saved_end_points_are_section_12s_to_the_digit():
    """The sweep's 0.0 and 1.0 columns were read from section 12's file, not
    rerun, so the two files must agree on them exactly - and the saved
    verdicts must be what the scorer says about the saved cells, so the
    write-up cannot drift from the numbers."""
    saved = json.load(open(OUTFILE))
    s12 = json.load(open(SECTION_12))
    cells = {r: {} for r in RATES}
    flows = {r: {} for r in RATES}
    for r in RATES:
        for s in ENDS:
            assert saved["cells"][cell_name(r, s)] == s12["cells"][section_12_name(r, s)]["buckets"]
            assert saved["flow"][cell_name(r, s)] == s12["flow"][section_12_name(r, s)]
        for s in saved["shares"]:
            cells[r][s] = saved["cells"][cell_name(r, s)]
            flows[r][s] = saved["flow"][cell_name(r, s)]
    assert share_verdicts(cells, flows) == saved["verdicts"]
    for name, r in saved["ratio_by_cell"].items():
        assert r == deep_ratio(saved["cells"][name])


def test_a_quick_cell_has_the_shape_the_report_reads():
    pairs = paired_melt(pads=(2_000, 8_000), seeds=[1, 2], horizon=300,
                        cancel_focus=0.3, p_cancel=0.30, clean_stale=True, p_replace=0.5)
    rows = melt_buckets(pairs)
    assert {r["lo"] for r in rows} <= {0, 200, 1_000, 5_000, 20_000}
    for r in rows:
        assert 0.0 <= r["cancelled_share"] <= 1.0
        assert 0.0 <= r["held_fill_rate"] <= 1.0
    assert deep_ratio(rows) is None or deep_ratio(rows) >= 0.0
