"""Section 16: the improver re-posts, the fills are marked out at three
horizons, and a pad at 16,000 sits under the interpolated break-evens.

The cells take minutes, so what is tested is the mechanism and the
arithmetic around it: rest_and_repost() is rest_one_order() to the digit when
it is told not to re-post, a re-poster in a hand-built book moves when and
only when the rules say, a message in flight lands late or not at all, the
improver's columns are what the outcomes say, the scorer reads a table both
ways, and the saved file reproduces section 15 on its seeds and is what the
scorer says about it.
"""

import copy
import json

import pytest

from exchange.order import Side
from exchange.orderbook import LimitOrderBook
from exchange.queue_position import (MakerOutcome, RepostOutcome, rest_and_repost,
                                     rest_one_order, warm_book)
from exchange.simulator import seed_book
from queue_study import PADS
from replace_decision_study import CELLS, decision
from replace_repost_study import (ALL_PADS, JOBS, LATENCIES, MARKOUTS, NEW_PAD,
                                  OUTFILE, improver_row, repost_decision,
                                  repost_verdicts, run_seed, section_15_view,
                                  unpack)
from replace_share_study import cell_name


def _outcome(price=99.96, entry=None, filled=100, fill_event=10, mid_fill=99.98,
             mid_after=99.99, marks=None, improved_on=0, sent=0, reposts=0, ahead=0):
    hit = bool(filled)
    return RepostOutcome(price=price, ahead=ahead, natural_ahead=0, size=100,
                         filled=filled, fill_event=fill_event if hit else None,
                         mid_at_entry=99.965, mid_at_fill=mid_fill if hit else None,
                         mid_after=mid_after if hit else None, ahead_at_exit=0,
                         entry_price=price if entry is None else entry,
                         improved_on=improved_on, sent=sent, reposts=reposts,
                         marks=(tuple(marks) if marks else
                                (mid_after,) * 3 if hit else (None,) * 3))


def test_jobs_and_pads_are_section_15s_plus_one():
    assert len(JOBS) == 12 and sum(n for _, _, n in CELLS) == 540
    assert ALL_PADS == (0, 500, 2_000, 8_000, 16_000, 30_000)
    assert NEW_PAD not in PADS and set(PADS) < set(ALL_PADS)
    assert LATENCIES == (0, 1, 4) and MARKOUTS == (50, 250, 1_000)


def test_rest_and_repost_without_reposting_is_rest_one_order_to_the_digit():
    """Same warm book, same seed, with the flow run 300 events past the
    horizon: every MakerOutcome field is rest_one_order's, the improver and
    a pad alike, and the extra marks are read where they should be."""
    warm = warm_book(3, n_events=3_000, cancel_focus=0.3, p_cancel=0.30,
                     clean_stale=True, p_replace=0.5)
    kw = dict(seed=3, horizon=300, cancel_focus=0.3, p_cancel=0.30, p_replace=0.5)
    for imp, pad, melt in ((1, 0, False), (0, 500, False), (0, 500, True), (0, 2_000, True)):
        a = rest_one_order(copy.deepcopy(warm), improve_ticks=imp, pad=pad, melt=melt, **kw)
        b = rest_and_repost(copy.deepcopy(warm), improve_ticks=imp, pad=pad, melt=melt,
                            markouts=(50, 250), after=300, **kw)
        assert (a is None) == (b is None)
        if a is not None:
            assert b.as_maker() == a
            assert b.entry_price == a.price and b.sent == 0 and b.reposts == 0
            if a.filled:
                assert b.marks[1] == pytest.approx(a.mid_after) or a.fill_event + 250 >= 300
            else:
                assert b.marks == (None, None)


def _book(bid=99.98, ask=100.02, qty=100):
    book = LimitOrderBook()
    seed_book(book, mid=100.0, levels=3, qty=qty)       # bids 99.99..99.97, asks 100.01..100.03
    for p in (99.99, 100.01):                            # open the spread to 99.98 / 100.02
        for o in list(book.bids.get(p, [])) + list(book.asks.get(p, [])):
            book.cancel(o.order_id)
    assert (book.best_bid(), book.best_ask()) == (bid, ask)
    return book


def test_repost_moves_in_front_of_a_better_bid_and_only_with_room(monkeypatch):
    """A scripted flow instead of the random one: a better bid lands at
    event 1, the re-poster steps in front of it at event 1 (latency 0) and
    fills at event 3; the one-shot stays where it was. At latency 2 the
    message lands at event 3, after the fill, and is dropped."""
    import exchange.queue_position as qp

    def scripted(book, n_events, seed, hook, protected_ids, **_):
        for i in range(n_events):
            trades = []
            if i == 1:
                book.add_limit_order(Side.BUY, 100.00, 50)      # a tick in front of the 99.99 improver
            if i == 3:
                trades = book.market_order(Side.SELL, 50)       # takes the front of the book
            hook(i, book, trades)
        return {}

    monkeypatch.setattr(qp, "simulate", scripted)
    one = rest_and_repost(_book(), improve_ticks=1, horizon=6, markouts=(1,), after=0)
    zero = rest_and_repost(_book(), improve_ticks=1, horizon=6, repost=True, latency=0)
    late = rest_and_repost(_book(), improve_ticks=1, horizon=6, repost=True, latency=2)
    assert one.price == one.entry_price == 99.99 and one.filled == 0
    assert one.improved_on == 2 and one.sent == 0               # behind at events 1 and 2
    assert zero.entry_price == 99.99 and zero.price == 100.01
    assert zero.sent == 1 and zero.reposts == 1 and zero.filled == 50 and zero.fill_event == 3
    assert zero.improved_on == 1                                 # only the hook it moved at
    assert late.sent == 1 and late.reposts == 0 and late.price == 99.99 and late.filled == 0


def test_repost_sends_nothing_when_the_spread_has_no_room(monkeypatch):
    import exchange.queue_position as qp

    def scripted(book, n_events, seed, hook, protected_ids, **_):
        for i in range(n_events):
            if i == 0:
                book.add_limit_order(Side.BUY, 100.01, 50)      # right under the 100.02 ask
            hook(i, book, [])
        return {}

    monkeypatch.setattr(qp, "simulate", scripted)
    o = rest_and_repost(_book(), improve_ticks=1, horizon=4, repost=True, latency=0)
    assert o.improved_on == 4 and o.sent == 0 and o.reposts == 0 and o.price == 99.99


def test_improver_row_reads_the_outcomes():
    rows = [_outcome(price=99.98, entry=99.97, sent=1, reposts=1, improved_on=2,
                     mid_fill=99.985, mid_after=99.995, marks=(99.975, 99.995, 100.005)),
            _outcome(filled=0, sent=1, reposts=0, improved_on=3)]
    r = improver_row(rows)
    assert r["n"] == 2 and r["fill_rate"] == 0.5 and r["events"] == 10
    assert r["improved_on_share"] == 1.0 and r["sent_per_quote"] == 1.0
    assert r["reposts_per_quote"] == 0.5 and r["moved_share"] == 0.5
    assert r["ticks_paid"] == pytest.approx(1.0)
    assert r["edge"] == pytest.approx(0.5) and r["markout"] == pytest.approx(1.5)
    assert r["markout_at"] == {"50": pytest.approx(-0.5), "250": pytest.approx(1.5),
                               "1000": pytest.approx(2.5)}
    assert r["value"] == pytest.approx(0.5 * (1.5 + 0.2))
    assert r["value_at"]["1000"] == pytest.approx(0.5 * (2.5 + 0.2))


def test_repost_decision_counts_the_books_with_room_and_the_new_pad():
    pair = lambda pad: (pad, _outcome(ahead=pad + 100), _outcome(ahead=pad + 100))
    front = _outcome(price=99.97, mid_fill=99.985, mid_after=99.995)
    rep = {lat: _outcome(price=99.98, entry=99.97, sent=1, reposts=1, mid_fill=99.985,
                         mid_after=99.995) for lat in LATENCIES}
    seeds_out = [(0, front, rep, [pair(p) for p in ALL_PADS]),
                 (1, None, {lat: None for lat in LATENCIES}, [pair(p) for p in ALL_PADS])]
    d = repost_decision(seeds_out)
    assert d["room"] == 1 and d["books"] == 2 and d["front_n"] == 1
    assert [r["pad"] for r in d["rows"]] == list(ALL_PADS)
    assert set(d["improvers"]) == {"oneshot", "0", "1", "4"}
    assert d["improvers"]["0"]["gain"] == pytest.approx(-1.0)        # a tick paid, same fill
    assert d["improvers"]["0"]["message_breakeven"] == pytest.approx(-1.0)
    assert d["improvers"]["oneshot"]["value"] == pytest.approx(2.5 + 0.2)
    assert set(d["markouts"]) == {"0", "500", "2000"}
    assert d["markouts"]["2000"]["held"]["n"] == 1
    assert repost_decision([(0, None, {}, [pair(0)])]) == {"room": 0, "books": 1}


def _cell(improved, gains, sent, be_half=6_000, lead=0.8, mk_empty=(1.9, 2.8, 2.6),
          mk_half=(1.2, 1.7, 1.6), flat=0.1, r16=0.2, be16=24_000):
    imps = {"oneshot": {"value": 0.6, "improved_on_share": improved, "sent_per_quote": 0.0,
                        "reposts_per_quote": 0.0, "markout_at": {"50": 0.3, "250": 0.4, "1000": 0.3 + flat}}}
    for lat, g in zip(("0", "1", "4"), gains):
        imps[lat] = {"value": 0.6 + g, "gain": g, "improved_on_share": improved,
                     "sent_per_quote": sent[lat], "reposts_per_quote": sent[lat] * (0.9 if lat == "0" else 0.3),
                     "markout_at": {"50": 0.3, "250": 0.4, "1000": 0.4}}
    mk = lambda v: {"markout_at": {"50": v[0], "250": v[1], "1000": v[2]}}
    return {"room": 50, "books": 90, "improvers": imps,
            "rows": [{"pad": 2_000, "held_value": 0.6 + gains[0] + lead, "held_fill_rate": 0.75},
                     {"pad": 16_000, "held_value": 0.1, "held_fill_rate": r16}],
            "breakeven": {k: {"held": be_half if k == "0" else be16, "melt": None} for k in imps},
            "markouts": {"2000": {"held": mk(mk_empty if improved > 0.2 else mk_half), "melt": mk(mk_half)}}}


def test_verdicts_score_a_made_up_study_both_ways():
    sent = {"0": 0.3, "1": 0.3, "4": 0.2}
    cells = {(0.30, 0.0): _cell(0.35, (-0.3, -0.2, -0.05), sent, be16=20_000),
             (0.30, 0.5): _cell(0.25, (-0.2, -0.1, -0.05), sent, be16=6_000),
             (0.30, 0.75): _cell(0.15, (-0.2, -0.1, -0.05), sent, be16=7_500),
             (0.30, 1.0): _cell(0.05, (-0.02, -0.01, 0.0), sent, be16=23_000),
             (0.15, 0.75): _cell(0.15, (-0.1, -0.1, -0.05), sent, be16=18_000),
             (0.15, 1.0): _cell(0.15, (-0.1, -0.1, -0.05), sent, be16=19_000)}
    saved15 = {cell_name(0.30, 1.0): {"breakeven_held": 25_400}}
    verdicts = repost_verdicts(cells, saved15)
    assert len(verdicts) == 8
    assert all(v["held"] for v in verdicts), [v["claim"] for v in verdicts if not v["held"]]

    cells[(0.30, 1.0)]["improvers"]["oneshot"]["improved_on_share"] = 0.3   # improved on at all
    cells[(0.30, 0.5)]["improvers"]["0"]["gain"] = +0.2                     # re-posting paid
    cells[(0.30, 0.5)]["improvers"]["0"]["sent_per_quote"] = 0.9            # and talked a lot
    cells[(0.30, 0.0)]["markouts"]["2000"]["held"]["markout_at"]["1000"] = 1.5   # the 250 was the peak
    cells[(0.15, 1.0)]["breakeven"]["oneshot"]["held"] = 26_000             # past the 16,000 row
    verdicts = repost_verdicts(cells, saved15)
    assert [v["held"] for v in verdicts] == [False, False, True, False, True, False, True, False]
    assert "0.9" in verdicts[3]["measured"] and "26,000" in verdicts[7]["measured"]


def test_saved_file_reproduces_section_15_and_scores_itself():
    """Every cell's one-shot improver and five pads rebuilt section 15's
    decision and bucket tables to the digit; the one-shot row is section
    15's front row; and the saved verdicts are what the scorer says."""
    saved = json.load(open(OUTFILE))
    s15 = json.load(open("results/replace_decision.json"))
    assert set(saved["reproduced"]) == {cell_name(r, s) for r, s, _ in CELLS}
    assert all(v["decision"] and v["buckets"] for v in saved["reproduced"].values())
    for name, d in saved["decision"].items():
        assert d["room"] == s15["decision"][name]["room"] and d["books"] == saved["cells"][name]["seeds"]
        one = d["improvers"]["oneshot"]
        assert one["value"] == s15["decision"][name]["front_value"]
        assert one["fill_rate"] == s15["decision"][name]["front_fill_rate"]
        assert one["sent_per_quote"] == 0.0 and one["markout_at"]["250"] == one["markout"]
        assert [r["pad"] for r in d["rows"]] == list(ALL_PADS)
        for r, r15 in zip((r for r in d["rows"] if r["pad"] in PADS), s15["decision"][name]["rows"]):
            assert r == r15
        assert d["breakeven"]["oneshot"]["held"] != s15["decision"][name]["breakeven_held"] \
            or s15["decision"][name]["breakeven_held"] < 8_000
    cells = {(r, s): saved["decision"][cell_name(r, s)] for r, s, _ in CELLS}
    assert repost_verdicts(cells, s15["decision"]) == saved["verdicts"]


def test_one_seed_rests_the_improver_four_ways_and_six_pads():
    rec = run_seed(0.30, 0.5, 2)
    assert rec["seed"] == 2 and set(rec["repost"]) == {"0", "1", "4"}
    assert 1 <= len(rec["pairs"]) <= 6
    assert all(p["held"]["price"] == p["melt"]["price"] for p in rec["pairs"])
    assert all(len(p["held"]["marks"]) == (3 if p["pad"] in (0, 500, 2_000) else 0) for p in rec["pairs"])
    (seed, front, reposts, pairs), = unpack([json.loads(json.dumps(rec))])
    if front is not None:
        assert front.entry_price == front.price and front.sent == 0
        assert reposts[0].entry_price == front.entry_price
        assert reposts[0].price >= front.price and reposts[4].reposts <= reposts[4].sent
        view = section_15_view([(seed, front, reposts, pairs)])
        assert isinstance(view[0][1], MakerOutcome) and len(view[0][2]) <= 5
        assert decision(view)["front_value"] == pytest.approx(front.expected_ticks(
            __import__("exchange.fees", fromlist=["MAKER_TAKER"]).MAKER_TAKER))
