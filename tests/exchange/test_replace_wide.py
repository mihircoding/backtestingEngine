"""Section 17: the re-poster conditioned on the spread it was placed into,
and the 16,000 pad on the 4,000-event horizon.

The jobs take minutes, so what is tested is the arithmetic around them: the
spread read back off an improver's outcome is the warm book's, the split
puts each book on one side of the cut, a long run's first 1,000 events are
the short run's, the moved-book summary and the long decision read
hand-built outcomes, the scorer reads a result both ways, and the saved
file reproduces section 16's rows on its seeds and is what the scorer says
about it.
"""

import copy
import json

import pytest

from exchange.fees import MAKER_TAKER
from exchange.queue_position import RepostOutcome, rest_and_repost, warm_book
from exchange.simulator import TICK
from replace_repost_study import LATENCIES, OUTFILE as SECTION_16
from replace_share_study import cell_name
from replace_wide_study import (ALL_PADS, JOBS, LONG, LONG_CELLS, NEW_CELL, OUTFILE,
                                SPREAD_CELLS, WIDE, WIDE_PADS, improver_spread_ticks,
                                job_name, long_decision, moved_books, run_wide_seed,
                                short_rows, split_by_spread, spread_table,
                                unpack_wide, warm_spread_ticks, wide_verdicts)


def _outcome(price=99.96, entry=None, filled=100, fill_event=10, mid_fill=99.98,
             mid_after=99.99, mid_entry=99.965, reposts=0, improved_on=0, ahead=0):
    hit = bool(filled)
    return RepostOutcome(price=price, ahead=ahead, natural_ahead=0, size=100,
                         filled=filled, fill_event=fill_event if hit else None,
                         mid_at_entry=mid_entry, mid_at_fill=mid_fill if hit else None,
                         mid_after=mid_after if hit else None, ahead_at_exit=0,
                         entry_price=price if entry is None else entry,
                         improved_on=improved_on, sent=reposts, reposts=reposts,
                         marks=(mid_after,) * 3 if hit else (None,) * 3)


def test_jobs_are_two_spread_cells_a_wide_only_cell_and_three_long_cells():
    assert len(JOBS) == 6 and WIDE == 3 and LONG == 4_000
    assert [(r, s) for k, r, s, _, _ in JOBS if k == "wide"][:2] == list(SPREAD_CELLS)
    only = [j for j in JOBS if j[4]]
    assert len(only) == 1 and only[0][1:4] == (*NEW_CELL, (90, 270))
    assert [(r, s) for k, r, s, _, _ in JOBS if k == "long"] == list(LONG_CELLS)
    assert WIDE_PADS == (0, 2_000) and 16_000 in ALL_PADS
    assert job_name("wide", 0.30, 0.5, (90, 270)) == "wide_0.3_r0.5_s90-270"


def test_spread_read_back_off_the_improver_is_the_warm_books():
    """A warm book's spread, then the improver rested a tick in front of its
    bid: the mid it records is half the spread it left, and a tick wider is
    the spread it was placed into."""
    warm = warm_book(2, n_events=3_000, cancel_focus=0.3, p_cancel=0.30,
                     clean_stale=True, p_replace=0.5)
    spread = warm_spread_ticks(warm)
    o = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, horizon=50, seed=2,
                        cancel_focus=0.3, p_cancel=0.30, p_replace=0.5)
    assert spread is not None and spread >= 1
    if o is None:
        assert spread == 1
    else:
        assert improver_spread_ticks(o) == spread
    assert improver_spread_ticks(_outcome(price=99.97, mid_entry=99.985)) == 4


def test_split_puts_each_book_on_one_side_of_the_cut():
    rep = lambda **kw: {lat: _outcome(**kw) for lat in LATENCIES}
    pair = (0, _outcome(ahead=100), _outcome(ahead=100))
    seeds_out = [(0, 2, True, _outcome(price=99.97, mid_entry=99.975), rep(price=99.97), [pair]),
                 (1, 3, True, _outcome(price=99.97, mid_entry=99.98, improved_on=2),
                  rep(price=99.98, entry=99.97, reposts=1), [pair]),
                 (2, 5, True, _outcome(price=99.97, mid_entry=99.99), rep(price=99.97), [pair]),
                 (3, 1, True, None, {lat: None for lat in LATENCIES}, [])]
    t = split_by_spread(seeds_out)
    assert t["books"] == 4 and t["room"] == 3 and t["spreads"] == [2, 3, 5]
    assert t["narrow"]["n"] == 1 and t["wide"]["n"] == 2 and t["all"]["n"] == 3
    assert t["narrow"]["improvers"]["oneshot"]["improved_on_share"] == 0.0
    assert t["wide"]["improvers"]["oneshot"]["improved_on_share"] == 0.5
    assert t["wide"]["moved"]["0"]["n"] == 1 and t["narrow"]["moved"]["0"]["n"] == 0
    assert t["wide"]["pads"]["0"]["n"] == 2 and "2000" not in t["wide"]["pads"]
    assert split_by_spread([seeds_out[3]])["wide"] == {"n": 0}


def test_moved_books_read_the_one_shot_against_the_re_poster():
    fronts = [_outcome(price=99.97, fill_event=13, mid_fill=99.99, mid_after=100.0),
              _outcome(price=99.97, fill_event=4)]
    reposts = [{0: _outcome(price=99.98, entry=99.97, fill_event=7, mid_fill=99.985,
                            mid_after=99.98, reposts=2)},
               {0: _outcome(price=99.97, fill_event=4)}]
    m = moved_books(fronts, reposts, 0)
    assert m["n"] == 1
    assert m["oneshot"]["events"] == 13 and m["oneshot"]["markout"] == pytest.approx(3.0)
    assert m["reposter"]["events"] == 7 and m["reposter"]["ticks_paid"] == pytest.approx(1.0)
    assert m["reposter"]["reposts_per_book"] == 2
    assert m["gain_per_book"] == pytest.approx((0.0 + 0.2) - (3.0 + 0.2))
    assert moved_books(fronts, reposts, 0)["n"] == 1 and moved_books([], [], 0) == {"n": 0}


def test_long_runs_first_thousand_events_are_the_short_run_to_the_digit():
    """The same warm book and seed at 1,000 and 4,000 events: a fill before
    1,000 is the same event at the same mid, and short_rows reads it."""
    warm = warm_book(5, n_events=3_000, cancel_focus=0.3, p_cancel=0.15,
                     clean_stale=True, p_replace=1.0)
    kw = dict(seed=5, cancel_focus=0.3, p_cancel=0.15, p_replace=1.0)
    front = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, horizon=300, **kw)
    a = rest_and_repost(copy.deepcopy(warm), pad=500, melt=True, horizon=300, **kw)
    b = rest_and_repost(copy.deepcopy(warm), pad=500, melt=True, horizon=1_200, **kw)
    assert (a is None) == (b is None)
    if a is not None:
        assert a.ahead == b.ahead
        if a.filled:
            assert b.fill_event == a.fill_event and b.mid_at_fill == a.mid_at_fill
        else:
            assert b.fill_event is None or b.fill_event >= 300
        rows = short_rows([(5, front, b, [(500, b, b)])], horizon=300)
        if front is not None:
            assert rows == [{"pad": 500, "n": 1, "median_ahead": a.ahead,
                             "held_fill_rate": float(bool(a.filled)),
                             "melt_fill_rate": float(bool(a.filled))}]
        else:
            assert rows == []


def test_long_decision_crosses_a_hand_built_column():
    """Two books with room: the 16,000 pad fills in one, the 30,000 in
    neither, so the crossing is between them and the row carries its
    events and markout."""
    front = _outcome(price=99.97, mid_fill=99.98, mid_after=99.98)        # worth 1.0 + 0.2
    pads = {0: (100, 99.99), 2_000: (100, 100.0), 8_000: (100, 100.01),
            16_000: (0, None), 30_000: (0, None)}
    def pair(pad, filled, mid):
        o = _outcome(ahead=pad + 50, filled=filled, fill_event=pad // 10 + 1, mid_after=mid)
        return (pad, o, o)
    book_a = [pair(p, *pads[p]) for p in pads]
    book_b = [pair(p, 100, 99.99) if p != 30_000 else pair(p, 0, None) for p in pads]
    d = long_decision([(0, front, front, book_a), (1, front, front, book_b), (2, None, None, [])])
    assert d["room"] == 2 and d["books"] == 3 and d["horizon"] == LONG
    assert d["front_value"] == pytest.approx(1.2) and d["front_value_short"] == d["front_value"]
    r16 = next(r for r in d["rows"] if r["pad"] == 16_000)
    assert r16["held_fill_rate"] == 0.5 and r16["held_events"] == 1_601
    assert r16["held_markout"] == pytest.approx(3.0) and r16["held_value"] == pytest.approx(1.6)
    r30 = next(r for r in d["rows"] if r["pad"] == 30_000)
    assert r30["held_value"] == 0.0 and r30["held_markout"] is None
    assert 16_050 < d["breakeven_held"] < 30_050
    assert long_decision([(2, None, None, [])]) == {"room": 0, "books": 1}


def _table(n, improved, gains, moved, per_book, one=0.6, pad=1.4):
    imps = {"oneshot": {"value": one, "gain": 0.0, "improved_on_share": improved}}
    for lat, g in zip(("0", "1", "4"), gains):
        imps[lat] = {"value": one + g, "gain": g, "improved_on_share": improved}
    mv = {lat: ({"n": m, "gain_per_book": per_book} if m else {"n": 0})
          for lat, m in zip(("0", "1", "4"), moved)}
    return {"n": n, "improvers": imps, "moved": mv,
            "pads": {"0": {"held_value": 1.0}, "2000": {"held_value": pad}}}


def _long(fill16, fill30, be, mk16=1.5, mk8=1.2):
    rows = [{"pad": 8_000, "held_fill_rate": 0.9, "held_markout": mk8},
            {"pad": 16_000, "held_fill_rate": fill16, "held_markout": mk16},
            {"pad": 30_000, "held_fill_rate": fill30, "held_markout": 1.0 if fill30 else None}]
    return {"rows": rows, "breakeven_held": be}


def test_verdicts_score_a_made_up_study_both_ways():
    half = {"narrow": _table(30, 0.0, (0.0, 0.0, 0.0), (0, 0, 0), None, one=0.3),
            "wide": _table(26, 0.5, (-0.3, -0.2, -0.1), (6, 4, 3), -1.5, one=0.9)}
    none = {"narrow": _table(10, 0.0, (0.0, 0.0, 0.0), (0, 0, 0), None),
            "wide": _table(45, 0.4, (-0.9, -0.8, -0.4), (16, 12, 8), -2.9)}
    spread = {cell_name(0.30, 0.5): half, cell_name(0.30, 0.0): none}
    pooled = _table(80, 0.5, (-0.3, -0.2, -0.1), (20, 12, 8), -1.5)
    pooled.update({"new_books": 180, "new_tried": 70, "new_room": 54})
    long = {cell_name(0.30, 1.0): _long(0.6, 0.2, 22_000),
            cell_name(0.15, 0.75): _long(0.5, 0.3, 20_000),
            cell_name(0.15, 1.0): _long(0.55, 0.25, 21_000)}
    s16 = {k: {"breakeven": {"oneshot": {"held": v}}}
           for k, v in ((cell_name(0.30, 1.0), 15_200), (cell_name(0.15, 0.75), 12_200),
                        (cell_name(0.15, 1.0), 12_400))}
    verdicts = wide_verdicts(spread, pooled, long, s16)
    assert len(verdicts) == 9
    assert all(v["held"] for v in verdicts), [v["claim"] for v in verdicts if not v["held"]]

    half["narrow"]["improvers"]["oneshot"]["improved_on_share"] = 0.1   # improved on at two ticks
    pooled["moved"]["0"]["gain_per_book"] = +0.5                         # the move paid
    pooled["moved"]["4"]["n"] = 15                                       # and latency did not stop it
    long[cell_name(0.15, 1.0)]["rows"][1]["held_fill_rate"] = 0.1        # 16,000 never fills
    long[cell_name(0.30, 1.0)]["breakeven_held"] = 15_000                # under section 16's
    long[cell_name(0.15, 0.75)]["rows"][1]["held_markout"] = -0.2        # the sign flipped
    verdicts = wide_verdicts(spread, pooled, long, s16)
    assert [v["held"] for v in verdicts] == [True, False, True, False, False, True, False, False, False]
    assert "15,000" in verdicts[7]["measured"] and "+0.50" in verdicts[3]["measured"]


def test_saved_file_reproduces_section_16_and_scores_itself():
    """Section 16's four improver rows and two pad markout tables in the two
    spread cells, and its one-shot row and six pads' fill rates at 1,000 in
    the three long cells, rebuilt to the digit; every book is on one side
    of the cut; the long rows fill where the short ones could not; and the
    saved verdicts are what the scorer says."""
    saved = json.load(open(OUTFILE))
    s16 = json.load(open(SECTION_16))["decision"]
    assert saved["wide_cut"] == WIDE and saved["long_horizon"] == LONG
    assert all(all(v.values()) for v in saved["reproduced"].values()), saved["reproduced"]
    for rate, share in SPREAD_CELLS:
        t = saved["spread"][cell_name(rate, share)]
        assert t["room"] == s16[cell_name(rate, share)]["room"] and len(t["spreads"]) == t["room"]
        assert t["narrow"]["n"] + t["wide"]["n"] == t["all"]["n"] == t["room"]
        assert t["narrow"]["n"] == sum(1 for s in t["spreads"] if s < WIDE)
        assert t["all"]["improvers"] == s16[cell_name(rate, share)]["improvers"]
        # a two-tick instant leaves the improver one tick; what lands in front
        # of it after the ask lifts is rarer than in a book that had room
        assert (t["narrow"]["improvers"]["oneshot"]["improved_on_share"]
                < t["wide"]["improvers"]["oneshot"]["improved_on_share"])
    new = saved["new_wide"]
    assert new["seeds"] == [90, 270] and new["books"] == 180 and new["room"] <= new["tried"]
    assert saved["pooled_wide"]["n"] == new["room"] + saved["spread"][cell_name(*NEW_CELL)]["wide"]["n"]
    for rate, share in LONG_CELLS:
        name = cell_name(rate, share)
        d = saved["long"][name]
        assert d["room"] == s16[name]["room"] and d["horizon"] == LONG
        assert d["front_value_short"] == s16[name]["front_value"]
        for r, r16 in zip(d["rows"], s16[name]["rows"]):
            assert r["pad"] == r16["pad"] and r["n"] == r16["n"]
            assert r["held_fill_rate"] >= r16["held_fill_rate"]
            assert r["melt_fill_rate"] >= r16["melt_fill_rate"]
    assert wide_verdicts(saved["spread"], saved["pooled_wide"], saved["long"], s16) == saved["verdicts"]


def test_one_seed_warms_the_book_and_rests_nothing_when_it_is_narrow():
    """Seed 2 at the half share warms to a spread of three ticks and seed 4
    to two (replace_wide_study's smoke run); with only_wide the narrow one
    is warmed, read and left alone."""
    wide = run_wide_seed(0.30, 0.5, 2, only_wide=True)
    narrow = run_wide_seed(0.30, 0.5, 4, only_wide=True)
    assert wide["spread"] >= WIDE and wide["tried"] and wide["front"] is not None
    assert set(wide["repost"]) == {"0", "1", "4"} and [p["pad"] for p in wide["pairs"]] == list(WIDE_PADS)
    assert narrow["spread"] < WIDE and not narrow["tried"] and narrow["front"] is None
    assert narrow["pairs"] == [] and all(v is None for v in narrow["repost"].values())
    (seed, spread, tried, front, reposts, pairs), = unpack_wide([json.loads(json.dumps(wide))])
    assert improver_spread_ticks(front) == spread and reposts[0].entry_price == front.entry_price
    t = spread_table([(seed, spread, tried, front, reposts, pairs)])
    assert t["n"] == 1 and t["improvers"]["oneshot"]["value"] == pytest.approx(
        front.expected_ticks(MAKER_TAKER))
    assert t["pads"]["2000"]["n"] == 1 and (pairs[1][1].price - front.entry_price) == pytest.approx(-TICK)
