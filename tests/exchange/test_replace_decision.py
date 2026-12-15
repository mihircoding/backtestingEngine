"""Section 15: join or improve in the books that re-post, and the 0.15
all-re-post cell on 135 seeds.

The cells take minutes, so what is tested is the arithmetic around them: the
decision only counts the books that left room, the improved quote's own
columns are what the outcomes say, the scorer reads a table both ways, and
the saved file is what the scorer says about it and reproduces the saved
sections on its first 45 seeds.
"""

import json

import pytest

from exchange.queue_position import MakerOutcome
from replace_decision_study import (CELLS, CHUNK, JOBS, OUTFILE, decision,
                                    decision_verdicts, deep_held, part_name,
                                    run_seed, unpack)
from replace_share_study import cell_name


def _outcome(price=99.96, ahead=8_000, filled=100, fill_event=10, mid_fill=99.98,
             mid_after=99.99, traded=0, cancelled=0):
    return MakerOutcome(price=price, ahead=ahead, natural_ahead=0, size=100,
                        filled=filled, fill_event=fill_event if filled else None,
                        mid_at_entry=99.965, mid_at_fill=mid_fill if filled else None,
                        mid_after=mid_after if filled else None,
                        ahead_at_exit=0, traded_ahead=traded, cancelled_ahead=cancelled)


def test_jobs_are_six_cells_in_chunks_of_the_saved_sections_seeds():
    assert len(JOBS) == 12
    assert [(r, s) for r, s, _ in CELLS] == [(0.30, 0.0), (0.30, 0.5), (0.30, 0.75),
                                             (0.30, 1.0), (0.15, 0.75), (0.15, 1.0)]
    assert CHUNK == 45
    assert sum(n for _, _, n in CELLS) == 4 * 90 + 45 + 135
    assert all(b - a == CHUNK for _, _, (a, b) in JOBS)
    assert part_name(0.15, 1.0, (90, 135)) == "0.15_r1.0_s90-135"


def test_decision_counts_only_the_books_with_room():
    """Two books with room, one without: the pairs of the third are not in
    the table, the room is two of three, and the improved quote's columns
    are its own outcomes'."""
    front_a = _outcome(price=99.97, ahead=0, fill_event=20, mid_fill=99.985, mid_after=99.995)
    front_b = _outcome(price=99.97, ahead=0, filled=0)
    pair = lambda pad: (pad, _outcome(ahead=pad + 300), _outcome(ahead=pad + 300))
    seeds_out = [(0, front_a, [pair(0), pair(500)]),
                 (1, front_b, [pair(0), pair(500)]),
                 (2, None, [pair(0), pair(500), pair(2_000)])]
    d = decision(seeds_out)
    assert d["room"] == 2 and d["books"] == 3
    assert d["front_n"] == 2
    assert [r["n"] for r in d["rows"]] == [2, 2]
    assert [r["median_ahead"] for r in d["rows"]] == [300, 800]
    assert d["front_fill_rate"] == 0.5
    assert d["front_events"] == 20
    assert d["front_edge"] == pytest.approx(1.5)
    assert d["front_markout"] == pytest.approx(2.5)
    # one of the two quotes filled whole at a 2.5-tick markout plus the 0.2-tick rebate
    assert d["front_value"] == pytest.approx(0.5 * (2.5 + 0.2))
    assert decision([(0, None, [pair(0)])]) == {"room": 0, "books": 1}


def test_unpack_round_trips_a_record():
    rec = {"seed": 4, "front": None,
           "pairs": [{"pad": 500, "held": _outcome().__dict__, "melt": _outcome(traded=50).__dict__}]}
    (seed, front, pairs), = unpack([rec])
    assert seed == 4 and front is None
    assert pairs[0][0] == 500 and pairs[0][2].traded_ahead == 50


def test_deep_held_reads_the_bucket_and_puts_an_error_beside_it():
    buckets = [{"lo": 1_000, "hi": 5_000, "n": 10, "held_fill_rate": 0.9, "held_markout": 1.0,
                "melt_fill_rate": 0.9},
               {"lo": 5_000, "hi": 20_000, "n": 100, "held_fill_rate": 0.64, "held_markout": 1.7,
                "melt_fill_rate": 0.66}]
    r = deep_held(buckets)
    assert r["n"] == 100 and r["held_fill_rate"] == 0.64
    assert r["se"] == pytest.approx(0.048)
    assert r["held_markout"] == 1.7 and r["melt_fill_rate"] == 0.66


def _table(room, books, fill, value, be_h, be_m, markout=0.5):
    return {"room": room, "books": books, "front_fill_rate": fill, "front_value": value,
            "breakeven_held": be_h, "breakeven_melt": be_m, "front_markout": markout}


def _deep(n, held, markout=1.0, melt=None):
    return {"n": n, "held_fill_rate": held, "se": 0.04, "held_markout": markout,
            "melt_fill_rate": held if melt is None else melt}


def test_verdicts_score_a_made_up_study_both_ways():
    cells = {(0.30, 0.0): _table(85, 90, 0.95, 0.8, 1_500, 4_000),
             (0.30, 0.5): _table(60, 90, 0.9, 0.9, 2_500, 5_000),
             (0.30, 0.75): _table(40, 90, 0.9, 1.0, 4_000, 4_500),
             (0.30, 1.0): _table(10, 90, 1.0, 0.7, 15_000, 16_000),
             (0.15, 0.75): _table(30, 45, 0.9, 0.9, 12_000, 13_000),
             (0.15, 1.0): _table(40, 135, 0.9, 0.8, 14_000, 15_000)}
    rerun = {"first": _deep(54, 0.741), "new": _deep(110, 0.62), "all": _deep(164, 0.66),
             "r0.75": {"held_fill_rate": 0.576, "held_se": 0.038},
             "deep_by_cell": {"0.3_r0.0": {"held_fill_rate": 0.0, "deep_markout": None},
                              "0.3_r0.5": {"held_fill_rate": 0.16, "deep_markout": 1.2},
                              "0.15_r1.0": {"held_fill_rate": 0.66, "deep_markout": 1.5}}}
    verdicts = decision_verdicts(cells, rerun)
    assert len(verdicts) == 7
    assert all(v["held"] for v in verdicts), [v["claim"] for v in verdicts if not v["held"]]

    cells[(0.30, 0.0)]["room"] = 55                      # no room where the book is empty
    cells[(0.30, 0.75)]["breakeven_melt"] = 7_000        # the melt worth 3,000 shares at 0.75
    rerun["all"] = _deep(164, 0.74)                      # the step was a step
    verdicts = decision_verdicts(cells, rerun)
    assert [v["held"] for v in verdicts] == [False, True, True, False, True, False, True]
    assert "55" in verdicts[0]["measured"]
    assert "+16.4%" in verdicts[5]["measured"]


def test_saved_file_reproduces_the_saved_sections_and_scores_itself():
    """The first 45 seeds of every cell are section 12's or 13's, so every
    bucket table must match the saved files to the digit; the 0.15 all cell's
    first chunk is section 12's 74.1% on 54 pairs; and the saved verdicts
    are what the scorer says about the saved tables."""
    saved = json.load(open(OUTFILE))
    assert set(saved["reproduced"]) == {cell_name(r, s) for r, s, _ in CELLS}
    assert all(v["identical"] for v in saved["reproduced"].values())
    assert saved["reproduced"]["0.3_r0.75"]["against"].endswith("replace_share.json")
    assert saved["reproduced"]["0.15_r1.0"]["against"].endswith("cancel_replace.json")
    first = saved["rerun_0.15_all"]["first"]
    assert first["n"] == 54 and first["held_fill_rate"] == 0.7407407407407407
    assert saved["rerun_0.15_all"]["all"]["n"] == first["n"] + saved["rerun_0.15_all"]["new"]["n"]
    s13 = json.load(open("results/replace_share.json"))
    deep = next(r for r in saved["buckets"]["0.3_r0.75"] if r["lo"] == 5_000)
    s13_deep = next(r for r in s13["cells"]["0.3_r0.75"] if r["lo"] == 5_000)
    assert deep["n"] > s13_deep["n"]                     # 90 seeds, not 45
    cells = {(r, s): saved["decision"][cell_name(r, s)] for r, s, _ in CELLS}
    assert decision_verdicts(cells, saved["rerun_0.15_all"]) == saved["verdicts"]
    for name, d in saved["decision"].items():
        assert d["room"] <= d["books"] == saved["cells"][name]["seeds"]
        if d["room"]:
            assert d["front_n"] == d["room"]
            assert all(r["n"] <= d["room"] for r in d["rows"])


def test_one_seed_rests_the_improved_quote_in_front_and_the_pads_behind():
    rec = run_seed(0.30, 0.5, 2)
    assert rec["seed"] == 2
    pairs = rec["pairs"]
    assert 1 <= len(pairs) <= 5
    assert all(p["held"]["price"] == p["melt"]["price"] and p["held"]["ahead"] == p["melt"]["ahead"]
               for p in pairs)
    if rec["front"] is not None:
        assert rec["front"]["ahead"] == 0
        assert rec["front"]["price"] == pytest.approx(pairs[0]["held"]["price"] + 0.01)
