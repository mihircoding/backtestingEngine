"""Put the re-poster where the spread has room for it, and run the 16,000
pad on section 8's 4,000-event horizon.

Usage:  python replace_wide_study.py --part all              # five jobs in one process, then the report
        python replace_wide_study.py --part grid --job wide_0.3_r0.5_s90-270
        python replace_wide_study.py --part report

Section 16 let the improver re-post when a better bid stood in front of it
and found the second message worth -0.84 ticks a quote in the empty book,
because being improved on had put the quote in a queue and the queue is
where the fill worth having comes from. At the half share - the cell the
sections before it were about - the re-poster moved in 6, 4 and 3 books of
56, and the gains there were a draw. It closed on that, and on the row it
had put at 16,000: a held order 16,000 back cannot fill in 1,000 events
because the touch trades about ten shares an event, so every held
break-even over 10,000 shares in sections 15 and 16 is a crossing to a row
the window priced at zero. Section 8 ran 4,000 events once, in section 9's
uniform book, and the 16,000 pad on that horizon is the number those
break-evens were standing in for.

Two things, one script, one process. First, the spread at entry. A fresh
bid can only land in front of the improver when the spread it was placed
into was three ticks or more - at two ticks the improver leaves one, and
nothing fits - so the whole of section 16's mechanism lives in the wide
books, and the narrow ones dilute every re-poster column. This reruns the
0.30 none and half-share cells on section 16's 90 seeds (the improver four
ways and the 0 and 2,000 pads, marked at three horizons, so section 16's
improver rows and pad markouts come back to the digit) and splits each by
the spread the improver was placed into, as section 14 split the pads:
two ticks against three or more. Then it warms 180 new books at the half
share, seeds 90-269, and rests the improver four ways only in the ones
whose spread is three ticks or more, which is the cell section 16 asked
for: the improver tried only where it can be improved on. Second, the
horizon. The three cells whose held break-even was over 10,000 shares -
0.30 all, 0.15 at 0.75 and 0.15 all - are rerun on their seeds with the
one-shot improver at 1,000 events, so section 16's row comes back to the
digit, and then the improver and all six pads at 4,000 events. The first
1,000 events of a 4,000-event run are the same draws as a 1,000-event run,
so each pad's fill rate at 1,000 is read off the long run and checked
against section 16's rows before the long rows are read. Pads are rested
only in books that left room to improve, which is the only place the
decision table counts them. Five jobs, under ten minutes on one core.

Predictions, written before anything ran (wide_verdicts scores them):

  1. Of the books with room, the spread at entry is three ticks or more in
     20-35 of 56 at the half share and in at least 40 of 55 in the empty
     book, where the mean warm spread is 4.4 ticks.
  2. Every book in which the one-shot is improved on is a wide one: the
     improved-on share in the narrow bucket is 0% in both cells, and in
     the wide bucket it is 35-65% at the half share and 30-50% at none.
  3. The 180 new seeds at the half share give 40-80 wide books with room,
     and the pooled wide sample - section 16's wide books and the new ones
     - is at least 70 books.
  4. In the pooled wide half-share books re-posting at 0 costs the quote
     0.05 to 0.50 ticks a quote, and the loss per book it moved in is
     between 0.5 and 3.0 ticks: section 16's three and a half ticks was
     the width of the spread the first improver was improved into, and
     here that spread is a tick narrower.
  5. Latency halves it, as in the empty book: in the pooled wide bucket
     the re-poster at 4 events moves in at most half as many books as the
     one at 0, and its loss per quote is at most half.
  6. The decision in the wide bucket is section 16's: the 2,000 pad held
     beats the best of the four improvers by at least 0.5 ticks a quote in
     the pooled wide books, and the one-shot is worth under +0.45 in the
     narrow bucket and over +0.60 in the wide one at the half share.
  7. At 4,000 events the held order 16,000 back fills in 40-75% of the
     books with room in each of the three cells, and the held order
     30,000 back in 10-40%: 4,000 events is 40,000 shares at the touch.
  8. With the row filled the held break-even at 4,000 events is 18,000 to
     28,000 shares at 0.30 all and 17,000 to 26,000 in both 0.15 cells,
     over section 16's 15,200, 12,200 and 12,400 in every cell, because
     every pad under it fills more often too.
  9. Section 8's sign holds on the row that fills: the held markout from
     16,000 back at 4,000 events is positive in all three cells and at
     least the 8,000 pad's held markout at the same horizon.
"""

import argparse
import copy
import json
import os
import time
from dataclasses import asdict

from cancel_replace_study import FOCUS
from exchange.fees import MAKER_TAKER
from exchange.queue_position import (crossing, melt_decision, rest_and_repost,
                                     warm_book)
from exchange.simulator import TICK
from queue_study import HORIZON
from replace_repost_study import (AFTER, ALL_PADS, LATENCIES, MARKOUTS,
                                  OUTFILE as SECTION_16, _outcome, improver_row,
                                  mean, pad_markouts)
from replace_share_study import cell_name

WIDE = 3                                 # ticks of spread at entry; two leaves the improver no room behind it
WIDE_PADS = (0, 2_000)                   # the pads joined beside the improvers in the spread cells
LONG = 4_000                             # section 8's long horizon, events
PARTS = "results/replace_wide_parts"
OUTFILE = "results/replace_wide.json"

# (kind, rate, share, seeds, only_wide)
JOBS = [("wide", 0.30, 0.0, (0, 90), False),
        ("wide", 0.30, 0.5, (0, 90), False),
        ("wide", 0.30, 0.5, (90, 270), True),
        ("long", 0.30, 1.0, (0, 90), False),
        ("long", 0.15, 0.75, (0, 45), False),
        ("long", 0.15, 1.0, (0, 135), False)]
SPREAD_CELLS = ((0.30, 0.0), (0.30, 0.5))
NEW_CELL = (0.30, 0.5)
LONG_CELLS = ((0.30, 1.0), (0.15, 0.75), (0.15, 1.0))


def job_name(kind, rate, share, seeds) -> str:
    return f"{kind}_{cell_name(rate, share)}_s{seeds[0]}-{seeds[1]}"


def warm_spread_ticks(book) -> int | None:
    """The warm book's spread, in ticks, before anything is rested in it."""
    bid, ask = book.best_bid(), book.best_ask()
    if bid is None or ask is None:
        return None
    return int(round((ask - bid) / TICK))


def improver_spread_ticks(outcome) -> int:
    """The spread the improver was placed into, read back off its outcome.
    It is the best bid when its mid is read, so the mid is half the spread
    it left above its price, and the spread it was placed into is a tick
    wider than that."""
    return int(round(2 * (outcome.mid_at_entry - outcome.entry_price) / TICK)) + 1


def run_wide_seed(rate, share, seed, only_wide=False) -> dict:
    """One warm book; the improver four ways and the 0 and 2,000 pads, all
    marked at three horizons, as section 16 rested them. With only_wide the
    book is warmed and nothing is rested unless its spread is WIDE or more."""
    kw = dict(seed=seed, horizon=HORIZON, cancel_focus=FOCUS, p_cancel=rate,
              p_replace=share)
    marked = dict(markouts=MARKOUTS, after=AFTER)
    warm = warm_book(seed, cancel_focus=FOCUS, p_cancel=rate, clean_stale=True,
                     p_replace=share)
    spread = warm_spread_ticks(warm)
    rec = {"seed": seed, "spread": spread, "tried": True, "front": None,
           "repost": {str(lat): None for lat in LATENCIES}, "pairs": []}
    if only_wide and (spread is None or spread < WIDE):
        rec["tried"] = False
        return rec
    front = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, **marked, **kw)
    if front is None:
        return rec
    rec["front"] = asdict(front)
    for lat in LATENCIES:
        o = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, repost=True,
                            latency=lat, **marked, **kw)
        rec["repost"][str(lat)] = None if o is None else asdict(o)
    for pad in WIDE_PADS:
        held = rest_and_repost(copy.deepcopy(warm), pad=pad, melt=False, **marked, **kw)
        melted = rest_and_repost(copy.deepcopy(warm), pad=pad, melt=True, **marked, **kw)
        if held is not None and melted is not None:
            rec["pairs"].append({"pad": pad, "held": asdict(held), "melt": asdict(melted)})
    return rec


def run_long_seed(rate, share, seed) -> dict:
    """One warm book; section 16's one-shot improver at 1,000 events, then
    the improver and all six pads held and melting at 4,000, in the books
    that left room."""
    base = dict(cancel_focus=FOCUS, p_cancel=rate, p_replace=share, seed=seed)
    warm = warm_book(seed, cancel_focus=FOCUS, p_cancel=rate, clean_stale=True,
                     p_replace=share)
    front = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, horizon=HORIZON,
                            markouts=MARKOUTS, after=AFTER, **base)
    rec = {"seed": seed, "front": None, "front_long": None, "pairs_long": []}
    if front is None:
        return rec
    rec["front"] = asdict(front)
    long = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, horizon=LONG, **base)
    rec["front_long"] = None if long is None else asdict(long)
    for pad in ALL_PADS:
        held = rest_and_repost(copy.deepcopy(warm), pad=pad, melt=False, horizon=LONG, **base)
        melted = rest_and_repost(copy.deepcopy(warm), pad=pad, melt=True, horizon=LONG, **base)
        if held is not None and melted is not None:
            rec["pairs_long"].append({"pad": pad, "held": asdict(held), "melt": asdict(melted)})
    return rec


def unpack_wide(records):
    """(seed, spread, tried, front, {latency: re-poster}, [(pad, held, melt)])."""
    out = []
    for r in records:
        pairs = [(p["pad"], _outcome(p["held"]), _outcome(p["melt"])) for p in r["pairs"]]
        out.append((r["seed"], r["spread"], r["tried"], _outcome(r["front"]),
                    {int(k): _outcome(v) for k, v in r["repost"].items()}, pairs))
    return out


def unpack_long(records):
    """(seed, front at 1,000, front at 4,000, [(pad, held, melt) at 4,000])."""
    out = []
    for r in records:
        pairs = [(p["pad"], _outcome(p["held"]), _outcome(p["melt"])) for p in r["pairs_long"]]
        out.append((r["seed"], _outcome(r["front"]), _outcome(r["front_long"]), pairs))
    return out


def improvers_table(fronts, reposts, fees=MAKER_TAKER) -> dict:
    """Section 16's improver rows, with the gain and the message break-even
    on each re-poster."""
    out = {"oneshot": improver_row(fronts, fees)}
    for lat in LATENCIES:
        row = improver_row([r[lat] for r in reposts], fees)
        row["gain"] = row["value"] - out["oneshot"]["value"]
        row["message_breakeven"] = (row["gain"] / row["sent_per_quote"]
                                    if row["sent_per_quote"] else None)
        out[str(lat)] = row
    return out


def moved_books(fronts, reposts, lat, fees=MAKER_TAKER) -> dict:
    """The books in which the re-poster at `lat` moved: what the one-shot
    did there and what the re-poster did instead, as section 16 read the
    empty book by hand."""
    both = [(f, r[lat]) for f, r in zip(fronts, reposts) if r[lat].reposts > 0]
    if not both:
        return {"n": 0}

    def side(group):
        hit = [o for o in group if o.filled]
        return {"fill_rate": len(hit) / len(group), "events": mean([o.fill_event for o in hit]),
                "edge": mean([o.edge_ticks for o in hit]), "markout": mean([o.markout_ticks for o in hit]),
                "value": sum(o.expected_ticks(fees) for o in group) / len(group)}

    one, rep = side([f for f, _ in both]), side([r for _, r in both])
    rep["ticks_paid"] = mean([(r.price - r.entry_price) / TICK for _, r in both if r.filled])
    rep["reposts_per_book"] = sum(r.reposts for _, r in both) / len(both)
    return {"n": len(both), "oneshot": one, "reposter": rep,
            "gain_per_book": rep["value"] - one["value"]}


def spread_table(seeds_out, fees=MAKER_TAKER) -> dict:
    """One bucket of spread cells: the improvers over the books with room,
    the pads beside them, and the moved books per latency."""
    rows = [(f, r, ps) for _, _, _, f, r, ps in seeds_out if f is not None]
    if not rows:
        return {"n": 0}
    fronts, reposts = [f for f, _, _ in rows], [r for _, r, _ in rows]
    pads = {}
    for pad in WIDE_PADS:
        group = [(h, m) for _, _, ps in rows for p, h, m in ps if p == pad]
        if group:
            pads[str(pad)] = {
                "n": len(group),
                "held_value": sum(h.expected_ticks(fees) for h, _ in group) / len(group),
                "melt_value": sum(m.expected_ticks(fees) for _, m in group) / len(group),
                "held_fill_rate": sum(1 for h, _ in group if h.filled) / len(group),
                "melt_fill_rate": sum(1 for _, m in group if m.filled) / len(group),
                "held_markout": mean([h.markout_ticks for h, _ in group if h.filled]),
                "melt_markout": mean([m.markout_ticks for _, m in group if m.filled])}
    return {"n": len(rows), "improvers": improvers_table(fronts, reposts, fees),
            "pads": pads, "moved": {str(lat): moved_books(fronts, reposts, lat, fees)
                                    for lat in LATENCIES}}


def split_by_spread(seeds_out, cut=WIDE) -> dict:
    """Section 14's split, on the improver: narrow is a spread at entry under
    `cut` ticks, wide is `cut` or more. The spread is the warm book's, so it
    is a property of the seed."""
    with_room = [s for s in seeds_out if s[3] is not None]
    out = {"books": len(seeds_out), "room": len(with_room), "cut": cut,
           "spreads": sorted(s[1] for s in with_room)}
    for name, keep in (("narrow", lambda s: s < cut), ("wide", lambda s: s >= cut)):
        out[name] = spread_table([s for s in with_room if keep(s[1])])
    out["all"] = spread_table(with_room)
    return out


def short_rows(seeds_out, horizon=HORIZON) -> list[dict]:
    """What section 16's decision rows would say of these 4,000-event runs,
    read at 1,000: the first `horizon` events of a long run are the same
    draws, so a fill before the horizon is the short run's fill."""
    by_pad = {}
    for _, f, _, pairs in seeds_out:
        if f is None:
            continue
        for pad, h, m in pairs:
            by_pad.setdefault(pad, []).append((h, m))
    rows = []
    for pad, group in sorted(by_pad.items()):
        n = len(group)
        short = lambda o: o.fill_event is not None and o.fill_event < horizon
        rows.append({"pad": pad, "n": n,
                     "median_ahead": sorted(h.ahead for h, _ in group)[n // 2],
                     "held_fill_rate": sum(1 for h, _ in group if short(h)) / n,
                     "melt_fill_rate": sum(1 for _, m in group if short(m)) / n})
    return rows


def long_decision(seeds_out, fees=MAKER_TAKER) -> dict:
    """Section 15's table at 4,000 events: the improver against six pads
    held and melting, over the books with room, with each pad's fill
    events and markout beside its value."""
    fronts = [l for _, f, l, _ in seeds_out if f is not None and l is not None]
    if not fronts:
        return {"room": 0, "books": len(seeds_out)}
    pairs = [(pad, h, m) for _, f, l, ps in seeds_out if f is not None and l is not None
             for pad, h, m in ps]
    table = melt_decision(pairs, fronts, fees)
    for row in table["rows"]:
        group = [(h, m) for pad, h, m in pairs if pad == row["pad"]]
        row.update({
            "held_events": mean([h.fill_event for h, _ in group if h.filled]),
            "melt_events": mean([m.fill_event for _, m in group if m.filled]),
            "held_markout": mean([h.markout_ticks for h, _ in group if h.filled]),
            "melt_markout": mean([m.markout_ticks for _, m in group if m.filled])})
    short = [f for _, f, l, _ in seeds_out if f is not None and l is not None]
    table.update({
        "room": len(fronts), "books": len(seeds_out), "horizon": LONG,
        "front_value_short": sum(f.expected_ticks(fees) for f in short) / len(short),
        "front_fill_rate": sum(1 for f in fronts if f.filled) / len(fronts),
        "breakeven_held": crossing(table["rows"], "held_value", table["front_value"]),
        "breakeven_melt": crossing(table["rows"], "melt_value", table["front_value"]),
    })
    return table


def wide_verdicts(spread: dict, pooled: dict, long: dict, saved16: dict) -> list[dict]:
    """Score the docstring's predictions. spread[cell] is split_by_spread on
    section 16's seeds; pooled is spread_table on the wide half-share books,
    old and new, with 'new_books', 'new_tried' and 'new_room' beside it;
    long[cell] is long_decision; saved16 is section 16's decision dict."""
    half, none = spread[cell_name(*NEW_CELL)], spread[cell_name(0.30, 0.0)]
    wide_n = {"half": half["wide"]["n"], "none": none["wide"]["n"]}
    improved = {k: {b: spread[k][b]["improvers"]["oneshot"]["improved_on_share"]
                    for b in ("narrow", "wide") if spread[k][b]["n"]}
                for k in spread}
    narrow_zero = all(v.get("narrow", 0.0) == 0.0 for v in improved.values())
    imp_half, imp_none = improved[cell_name(*NEW_CELL)]["wide"], improved[cell_name(0.30, 0.0)]["wide"]
    new_room, pooled_n = pooled["new_room"], pooled["n"]
    gain0 = pooled["improvers"]["0"]["gain"]
    per_book0 = pooled["moved"]["0"].get("gain_per_book")
    moved = {lat: pooled["moved"][str(lat)]["n"] for lat in LATENCIES}
    gain4 = pooled["improvers"]["4"]["gain"]
    best = max(("oneshot", *(str(l) for l in LATENCIES)),
               key=lambda k: pooled["improvers"][k]["value"])
    lead = pooled["pads"]["2000"]["held_value"] - pooled["improvers"][best]["value"]
    one_half = {b: half[b]["improvers"]["oneshot"]["value"] for b in ("narrow", "wide")}
    r16 = {k: next(r for r in v["rows"] if r["pad"] == 16_000) for k, v in long.items()}
    r30 = {k: next(r for r in v["rows"] if r["pad"] == 30_000) for k, v in long.items()}
    r8 = {k: next(r for r in v["rows"] if r["pad"] == 8_000) for k, v in long.items()}
    be = {k: v["breakeven_held"] for k, v in long.items()}
    be16 = {k: saved16[k]["breakeven"]["oneshot"]["held"] for k in long}
    be_ok = {cell_name(0.30, 1.0): (18_000, 28_000), cell_name(0.15, 0.75): (17_000, 26_000),
             cell_name(0.15, 1.0): (17_000, 26_000)}
    fmt = lambda v: "none" if v is None else f"{v:,.0f}"
    pct = lambda d: {k: f"{v:.0%}" for k, v in d.items()}
    rnd = lambda d, p=2: {k: (None if v is None else round(v, p)) for k, v in d.items()}
    return [
        {"claim": "the spread at entry is three ticks or more in 20-35 of the 56 books "
                  "with room at the half share and in at least 40 of 55 in the empty book",
         "measured": f"wide books with room: {wide_n}",
         "held": 20 <= wide_n["half"] <= 35 and wide_n["none"] >= 40},
        {"claim": "the one-shot is improved on in 0% of the narrow books in both cells, "
                  "and in 35-65% of the wide ones at the half share, 30-50% at none",
         "measured": "; ".join(f"{k}: {pct(v)}" for k, v in improved.items()),
         "held": narrow_zero and 0.35 <= imp_half <= 0.65 and 0.30 <= imp_none <= 0.50},
        {"claim": "the 180 new seeds give 40-80 wide books with room at the half share, "
                  "and the pooled wide sample is at least 70 books",
         "measured": f"{pooled['new_tried']} of {pooled['new_books']} new books were wide, "
                     f"{new_room} with room; pooled {pooled_n}",
         "held": 40 <= new_room <= 80 and pooled_n >= 70},
        {"claim": "in the pooled wide books re-posting at 0 costs 0.05 to 0.50 ticks a "
                  "quote, and 0.5 to 3.0 ticks per book it moved in",
         "measured": f"gain at 0 {gain0:+.3f} a quote; moved in {moved[0]} books, "
                     f"{'none' if per_book0 is None else f'{per_book0:+.2f}'} a book",
         "held": (-0.50 <= gain0 <= -0.05 and per_book0 is not None
                  and -3.0 <= per_book0 <= -0.5)},
        {"claim": "in the pooled wide books the re-poster at 4 events moves in at most "
                  "half as many books as the one at 0, and its loss per quote is at most half",
         "measured": f"moved {moved}; gain at 0 {gain0:+.3f}, at 4 {gain4:+.3f}",
         "held": (moved[4] <= moved[0] / 2 and gain0 < 0
                  and gain4 <= 0 and abs(gain4) <= abs(gain0) / 2)},
        {"claim": "the 2,000 pad held beats the best improver by at least 0.5 ticks in "
                  "the pooled wide books; at the half share the one-shot is worth under "
                  "+0.45 in the narrow bucket and over +0.60 in the wide one",
         "measured": f"best {best}, 2,000 pad held leads by {lead:+.2f}; one-shot "
                     f"narrow {one_half['narrow']:+.2f}, wide {one_half['wide']:+.2f}",
         "held": lead >= 0.5 and one_half["narrow"] < 0.45 and one_half["wide"] > 0.60},
        {"claim": "at 4,000 events the held order 16,000 back fills in 40-75% of the "
                  "books with room in all three cells, and 30,000 back in 10-40%",
         "measured": f"16,000 held {pct({k: v['held_fill_rate'] for k, v in r16.items()})}; "
                     f"30,000 held {pct({k: v['held_fill_rate'] for k, v in r30.items()})}",
         "held": (all(0.40 <= v["held_fill_rate"] <= 0.75 for v in r16.values())
                  and all(0.10 <= v["held_fill_rate"] <= 0.40 for v in r30.values()))},
        {"claim": "the held break-even at 4,000 events is 18,000-28,000 at 0.30 all and "
                  "17,000-26,000 in both 0.15 cells, over section 16's in every cell",
         "measured": "; ".join(f"{k}: {fmt(v)} from {fmt(be16[k])}" for k, v in be.items()),
         "held": all(v is not None and be_ok[k][0] <= v <= be_ok[k][1] and v > be16[k]
                     for k, v in be.items())},
        {"claim": "the held markout from 16,000 back at 4,000 events is positive in all "
                  "three cells and at least the 8,000 pad's at the same horizon",
         "measured": f"16,000 {rnd({k: v['held_markout'] for k, v in r16.items()})}; "
                     f"8,000 {rnd({k: v['held_markout'] for k, v in r8.items()})}",
         "held": all(v["held_markout"] is not None and v["held_markout"] > 0
                     and v["held_markout"] >= r8[k]["held_markout"] for k, v in r16.items())},
    ]


def run_job(job) -> str:
    kind, rate, share, seeds, only_wide = job
    t0 = time.process_time()
    if kind == "wide":
        out = [run_wide_seed(rate, share, seed, only_wide) for seed in range(*seeds)]
        note = (f"{sum(r['tried'] for r in out)} tried, "
                f"{sum(r['front'] is not None for r in out)} with room")
    else:
        out = [run_long_seed(rate, share, seed) for seed in range(*seeds)]
        note = f"{sum(r['front'] is not None for r in out)} with room"
    os.makedirs(PARTS, exist_ok=True)
    name = job_name(kind, rate, share, seeds)
    json.dump(out, open(f"{PARTS}/{name}.json", "w"))
    return f"{name}: {note}, {time.process_time() - t0:.0f}s"


def load_job(job) -> list[dict]:
    kind, rate, share, seeds, _ = job
    with open(f"{PARTS}/{job_name(kind, rate, share, seeds)}.json") as fh:
        return json.load(fh)


def report() -> None:
    s16 = json.load(open(SECTION_16))["decision"]
    checks, spread, long = {}, {}, {}
    pooled_rows = []
    for job in JOBS:
        kind, rate, share, seeds, only_wide = job
        name = cell_name(rate, share)
        if kind == "wide":
            seeds_out = unpack_wide(load_job(job))
            if not only_wide:
                table = split_by_spread(seeds_out)
                with_room = [s for s in seeds_out if s[3] is not None]
                markouts = {str(p): pad_markouts([(s, f, r, ps) for s, _, _, f, r, ps in seeds_out], p)
                            for p in WIDE_PADS}
                checks[name] = {
                    "improvers": table["all"]["improvers"] == s16[name]["improvers"],
                    "pad_markouts": all(markouts[str(p)] == s16[name]["markouts"][str(p)]
                                        for p in WIDE_PADS),
                    "spread_read_back": all(improver_spread_ticks(f) == sp for _, sp, _, f, _, _ in with_room)}
                spread[name] = table
                if (rate, share) == NEW_CELL:
                    pooled_rows += [s for s in with_room if s[1] >= WIDE]
            else:
                new = [s for s in seeds_out if s[3] is not None]
                new_table = spread_table(new)
                new_table.update({"books": len(seeds_out), "tried": sum(s[2] for s in seeds_out),
                                  "room": len(new), "seeds": list(seeds)})
                pooled_rows += new
        else:
            seeds_out = unpack_long(load_job(job))
            fronts = [f for _, f, _, _ in seeds_out if f is not None]
            saved_rows = [{k: r[k] for k in ("pad", "n", "median_ahead", "held_fill_rate", "melt_fill_rate")}
                          for r in s16[name]["rows"]]
            checks[name] = {"oneshot": improver_row(fronts) == s16[name]["improvers"]["oneshot"],
                            "short_rows": short_rows(seeds_out) == saved_rows}
            long[name] = long_decision(seeds_out)
    pooled = spread_table(pooled_rows)
    pooled.update({"new_books": new_table["books"], "new_tried": new_table["tried"],
                   "new_room": new_table["room"]})

    print("reproduction of section 16 on its seeds, to the digit:")
    for k, v in checks.items():
        print(f"  {k:>10}  " + ", ".join(f"{a} {'identical' if b else 'DIFFERS'}" for a, b in v.items()))

    def print_table(label, t):
        print(f"\n  {label}: {t['n']} books")
        if not t["n"]:
            return
        print(f"  {'improver':>9} | {'fills':>5} {'events':>6} {'edge':>6} {'markout':>7} {'value':>6} | "
              f"{'impr.on':>7} {'sent':>5} {'moved':>5} {'paid':>5} | {'gain':>6} {'msg b/e':>7} | moved: n, one-shot, re-poster, per book")
        for who, r in t["improvers"].items():
            g = "" if "gain" not in r else (f"{r['gain']:>+6.2f} "
                                            f"{'—' if r['message_breakeven'] is None else round(r['message_breakeven'], 2)!s:>7}")
            mv = t["moved"].get(who, {"n": 0})
            m = "" if not mv["n"] else (f"{mv['n']}, {mv['oneshot']['value']:+.2f}, "
                                        f"{mv['reposter']['value']:+.2f}, {mv['gain_per_book']:+.2f}")
            print(f"  {who:>9} | {r['fill_rate']:>5.0%} {r['events'] or 0:>6.1f} {r['edge'] or 0:>+6.2f} "
                  f"{r['markout'] or 0:>+7.2f} {r['value']:>+6.2f} | {r['improved_on_share']:>7.0%} "
                  f"{r['sent_per_quote']:>5.2f} {r['moved_share']:>5.0%} {r['ticks_paid'] or 0:>5.2f} | {g:>14} | {m}")
        for pad, p in t["pads"].items():
            print(f"  pad {int(pad):>5,}: held {p['held_fill_rate']:.0%} {p['held_value']:+.2f} "
                  f"(markout {p['held_markout'] or 0:+.2f}), melt {p['melt_fill_rate']:.0%} {p['melt_value']:+.2f}")

    for name, t in spread.items():
        print(f"\ncell {name}: {t['room']} of {t['books']} books with room; spreads at entry {t['spreads']}")
        for b in ("narrow", "wide", "all"):
            print_table(b, t[b])
    print(f"\ncell {cell_name(*NEW_CELL)}, seeds {new_table['seeds']}: {new_table['tried']} of "
          f"{new_table['books']} books wide, {new_table['room']} with room")
    print_table("new wide", new_table)
    print_table("pooled wide", pooled)

    for name, d in long.items():
        print(f"\ncell {name} at {LONG:,} events: {d['room']} of {d['books']} books with room; "
              f"improver {d['front_value']:+.2f} (at 1,000: {d['front_value_short']:+.2f})")
        print(f"  {'shares ahead':>13} | {'held':>5} {'value':>6} {'events':>6} {'markout':>7} | "
              f"{'melt':>5} {'value':>6} {'events':>6} {'markout':>7}")
        for r in d["rows"]:
            print(f"  {r['median_ahead']:>13,} | {r['held_fill_rate']:>5.0%} {r['held_value']:>+6.2f} "
                  f"{r['held_events'] or 0:>6.0f} {r['held_markout'] or 0:>+7.2f} | {r['melt_fill_rate']:>5.0%} "
                  f"{r['melt_value']:>+6.2f} {r['melt_events'] or 0:>6.0f} {r['melt_markout'] or 0:>+7.2f}")
        fmt = lambda v: f"{round(v / 100) * 100:,}" if v else "none"
        print(f"  break-even held / melt: {fmt(d['breakeven_held'])} / {fmt(d['breakeven_melt'])}; "
              f"section 16 at 1,000: {fmt(s16[name]['breakeven']['oneshot']['held'])} / "
              f"{fmt(s16[name]['breakeven']['oneshot']['melt'])}")

    verdicts = wide_verdicts(spread, pooled, long, s16)
    print("\nPredictions, scored:")
    for v in verdicts:
        print(f"  [{'held' if v['held'] else 'FAILED'}] {v['claim']}\n"
              f"         measured: {v['measured']}")

    with open(OUTFILE, "w") as fh:
        json.dump({"focus": FOCUS, "horizon": HORIZON, "long_horizon": LONG, "clean_stale": True,
                   "wide_cut": WIDE, "wide_pads": list(WIDE_PADS), "pads": list(ALL_PADS),
                   "fees": "maker-taker", "latencies": list(LATENCIES), "markouts": list(MARKOUTS),
                   "jobs": [{"kind": k, "cell": cell_name(r, s), "seeds": list(sd), "only_wide": w}
                            for k, r, s, sd, w in JOBS],
                   "reproduced": checks,
                   "spread": spread,
                   "new_wide": new_table,
                   "pooled_wide": pooled,
                   "long": long,
                   "verdicts": verdicts}, fh, indent=2)
    print(f"\nwrote {OUTFILE}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", required=True, choices=["all", "grid", "report"])
    parser.add_argument("--job", help="one of " + ", ".join(job_name(k, r, s, sd) for k, r, s, sd, _ in JOBS))
    args = parser.parse_args()

    if args.part == "grid":
        job = next(j for j in JOBS if job_name(*j[:4]) == args.job)
        print(run_job(job))
    elif args.part == "all":
        t0 = time.process_time()
        for job in JOBS:
            print(run_job(job), flush=True)
        print(f"grid: {time.process_time() - t0:.0f}s of CPU in one process")
        report()
    else:
        report()


if __name__ == "__main__":
    main()
