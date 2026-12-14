"""Section 14: the 0.15 dip at three times the seeds, and the 0.30 cells split
by the spread they were placed into.

The cells take minutes, so what is tested is the arithmetic around them: the
entry spread is read back from the outcome the right way, the standard
errors are the binomial ones, the split is by seed, the scorer reads a
table both ways, and the saved file is what the scorer says about it.
"""

import json
import math

import pytest

from exchange.queue_position import MakerOutcome
from replace_seed_study import (CHUNK, COND_RATE, COND_SEEDS, COND_SHARES, JOBS,
                                N_SEEDS, OUTFILE, RERUN_RATE, RERUN_SHARES,
                                SECTION_13, binomial_se, condition_by_spread,
                                difference, entry_spread_ticks, part_name,
                                run_cell, seed_verdicts, summarize)
from replace_share_study import cell_name


def _outcome(price=99.96, mid=99.965, ahead=8_000, filled=100, traded=0, cancelled=0):
    return MakerOutcome(price=price, ahead=ahead, natural_ahead=0, size=100,
                        filled=filled, fill_event=10 if filled else None,
                        mid_at_entry=mid, mid_at_fill=None, mid_after=None,
                        ahead_at_exit=0, traded_ahead=traded, cancelled_ahead=cancelled)


def test_jobs_are_two_cells_in_three_chunks_and_three_cells_in_one():
    assert len(JOBS) == 9
    rerun = [(s, seeds) for r, s, seeds in JOBS if r == RERUN_RATE]
    assert rerun == [(s, (a, a + CHUNK)) for s in RERUN_SHARES for a in range(0, N_SEEDS, CHUNK)]
    assert N_SEEDS == 3 * CHUNK == 135
    cond = [(s, seeds) for r, s, seeds in JOBS if r == COND_RATE]
    assert cond == [(s, (0, COND_SEEDS)) for s in COND_SHARES]
    assert part_name(0.15, 0.75, (45, 90)) == "0.15_r0.75_s45-90"


def test_entry_spread_is_twice_the_half_spread_in_ticks():
    # joined the best bid at 99.96; the mid is half a spread above it
    assert entry_spread_ticks(_outcome(99.96, 99.965)) == 1
    assert entry_spread_ticks(_outcome(99.96, 99.975)) == 3
    assert entry_spread_ticks(_outcome(99.50, 99.52)) == 4


def test_standard_errors_are_binomial_and_add_in_quadrature():
    assert binomial_se(0.5, 100) == pytest.approx(0.05)
    assert binomial_se(0.0, 20) == 0.0
    assert math.isnan(binomial_se(0.5, 0))
    a = {"held_fill_rate": 0.60, "held_se": 0.03, "melt_fill_rate": 0.7, "melt_se": 0.04}
    b = {"held_fill_rate": 0.50, "held_se": 0.04, "melt_fill_rate": 0.6, "melt_se": 0.03}
    d = difference(a, b)
    assert d["diff"] == pytest.approx(0.10)
    assert d["se"] == pytest.approx(0.05)
    assert d["z"] == pytest.approx(2.0)
    assert difference(a, b, key="melt_fill_rate")["diff"] == pytest.approx(0.10)


def test_summarize_a_hand_built_bucket():
    """Four pairs in range, one out: held fills half, melt fills three in
    four, and the ratio is the summed traded over the summed cancelled."""
    pairs = [(_outcome(filled=100), _outcome(filled=100, ahead=8_000, traded=4_000, cancelled=2_000)),
             (_outcome(filled=0), _outcome(filled=100, traded=2_000, cancelled=2_000)),
             (_outcome(filled=100), _outcome(filled=100, traded=6_000, cancelled=1_000)),
             (_outcome(filled=0), _outcome(filled=0, traded=0, cancelled=3_000)),
             (_outcome(filled=0, ahead=30_000), _outcome(filled=0, ahead=30_000, cancelled=30_000))]
    s = summarize(pairs, 5_000, 20_000)
    assert s["n"] == 4
    assert s["held_fill_rate"] == 0.5 and s["held_se"] == pytest.approx(0.25)
    assert s["melt_fill_rate"] == 0.75
    assert s["traded_share"] == pytest.approx(12_000 / 32_000)
    assert s["cancelled_share"] == pytest.approx(8_000 / 32_000)
    assert s["ratio"] == pytest.approx(1.5)
    assert summarize(pairs, 40_000, 50_000) == {"lo": 40_000, "hi": 50_000, "n": 0}


def test_condition_by_spread_splits_by_seed():
    tagged = [(1, _outcome(99.96, 99.965), _outcome(99.96, 99.965, traded=100, cancelled=100)),
              (1, _outcome(99.96, 99.965, ahead=2_000), _outcome(99.96, 99.965, ahead=2_000)),
              (2, _outcome(99.96, 99.97, filled=0), _outcome(99.96, 99.97, traded=100, cancelled=200)),
              (3, _outcome(99.96, 99.975, filled=0), _outcome(99.96, 99.975, cancelled=300))]
    out = condition_by_spread(tagged, cut=2, lo=1_000, hi=20_000)
    assert out["narrow"]["seeds"] == 2 and out["narrow"]["n"] == 3
    assert out["wide"]["seeds"] == 1 and out["wide"]["n"] == 1
    assert out["all"]["seeds"] == 3 and out["all"]["n"] == 4
    assert out["narrow"]["held_fill_rate"] == pytest.approx(2 / 3)
    assert out["wide"]["held_fill_rate"] == 0.0
    assert out["narrow"]["pairs_all_depths"] == 3


def _cell(n, held, melt, traded, cancelled, seeds=None):
    d = {"lo": 1_000, "hi": 20_000, "n": n, "held_fill_rate": held,
         "held_se": binomial_se(held, n), "melt_fill_rate": melt,
         "melt_se": binomial_se(melt, n), "traded_share": traded,
         "cancelled_share": cancelled, "ratio": traded / cancelled}
    if seeds is not None:
        d["seeds"] = seeds
    return d


def test_verdicts_score_a_made_up_study_both_ways():
    rerun = {0.5: {"all": _cell(166, 0.60, 0.62, 0.58, 0.23), "first": _cell(54, 0.65, 0.70, 0.65, 0.23),
                   "new": _cell(112, 0.58, 0.58, 0.55, 0.23)},
             0.75: {"all": _cell(172, 0.62, 0.60, 0.58, 0.19), "first": _cell(62, 0.55, 0.56, 0.55, 0.18),
                    "new": _cell(110, 0.65, 0.62, 0.60, 0.19)}}
    cond = {0.25: {"narrow": _cell(30, 0.40, 0.60, 0.35, 0.50, seeds=12), "wide": _cell(45, 0.20, 0.50, 0.23, 0.48, seeds=25),
                   "all": _cell(75, 0.28, 0.54, 0.28, 0.49, seeds=37)},
            0.5: {"narrow": _cell(60, 0.50, 0.70, 0.28, 0.60, seeds=28), "wide": _cell(35, 0.30, 0.55, 0.22, 0.55, seeds=17),
                  "all": _cell(95, 0.43, 0.64, 0.26, 0.58, seeds=45)},
            0.75: {"narrow": _cell(70, 0.55, 0.72, 0.38, 0.50, seeds=30), "wide": _cell(36, 0.38, 0.70, 0.34, 0.52, seeds=15),
                   "all": _cell(106, 0.70, 0.72, 0.37, 0.51, seeds=45)}}
    verdicts = seed_verdicts(rerun, cond)
    assert len(verdicts) == 6
    assert all(v["held"] for v in verdicts), [v["claim"] for v in verdicts if not v["held"]]

    rerun[0.75]["new"] = _cell(110, 0.55, 0.62, 0.60, 0.19)        # new seeds under 60%
    cond[0.5]["wide"]["ratio"] = 0.9                                # the dip gone in one bucket
    verdicts = seed_verdicts(rerun, cond)
    assert [v["held"] for v in verdicts] == [False, True, True, True, True, False]
    assert "55.0%" in verdicts[0]["measured"]


def test_saved_file_reproduces_section_13_and_scores_itself():
    """The first 45 seeds of each rerun cell are section 13's cell, so the
    5,000-20,000 row must match its file to the digit; and the saved
    verdicts must be what the scorer says about the saved cells."""
    saved = json.load(open(OUTFILE))
    s13 = json.load(open(SECTION_13))
    assert all(saved["reproduced"].values())
    assert set(saved["reproduced"]) == {cell_name(RERUN_RATE, s) for s in RERUN_SHARES} \
        | {cell_name(COND_RATE, s) for s in COND_SHARES}
    for s in RERUN_SHARES:
        first = saved["rerun"]["cells"][str(s)]["first"]
        s13_row = next(r for r in s13["cells"][cell_name(RERUN_RATE, s)] if r["lo"] == 5_000)
        assert first["n"] == s13_row["n"]
        assert first["held_fill_rate"] == s13_row["held_fill_rate"]
        assert first["melt_fill_rate"] == s13_row["melt_fill_rate"]
        assert first["cancelled_share"] == s13_row["cancelled_share"]
    assert saved["rerun"]["cells"]["0.5"]["first"]["held_fill_rate"] == 0.6481481481481481
    assert saved["rerun"]["cells"]["0.5"]["all"]["n"] == 166
    rerun = {float(s): c for s, c in saved["rerun"]["cells"].items()}
    cond = {float(s): c for s, c in saved["conditioned"]["cells"].items()}
    assert seed_verdicts(rerun, cond) == saved["verdicts"]
    d = saved["rerun"]["diff_0.75_minus_0.5"]["held"]
    assert d["diff"] == pytest.approx(rerun[0.75]["all"]["held_fill_rate"] - rerun[0.5]["all"]["held_fill_rate"])


def test_a_quick_cell_carries_its_seed_and_a_readable_spread():
    tagged = [(p["seed"], MakerOutcome(**p["held"]), MakerOutcome(**p["melt"]))
              for p in run_cell(0.30, 0.5, (1, 3))]
    assert {seed for seed, _, _ in tagged} == {1, 2}
    assert all(entry_spread_ticks(h) >= 1 for _, h, _ in tagged)
    assert all(h.price == m.price and h.ahead == m.ahead for _, h, m in tagged)
