"""Let the improver re-post, mark the fills out at three horizons, and put a
pad at 16,000 under the break-evens that were interpolated.

Usage:  python replace_repost_study.py --part all              # 12 jobs on 2 cores, then the report
        python replace_repost_study.py --part grid --cell 0.3_r0.5 --seeds 0:45
        python replace_repost_study.py --part report

Section 15 rested one improved quote a tick in front of the touch in the
books that re-post and found it worth +0.57 ticks a quote at the half share
against +1.39 to +2.11 for joining 2,000 shares behind, because the tick
buys the first print and the first print is the worst price. It closed on
three things it had not run. The improver never re-posted: a maker who
improved and was then improved on would improve again, and section 6's
latency is the cost of that second message. The markout horizon was 250
events everywhere, and nothing said how much of the 2,000 pad's +2.30 in
the empty book was the horizon. And every break-even over 10,000 shares was
an interpolation between the 8,000 pad and the 30,000 pad that never fills.

This runs section 15's twelve jobs again - the same six cells, the same
seeds, the same warm books - with three things added per seed. The improver
is rested four times: once as section 15 rested it, and three times as a
re-poster that, when a better bid stands in front of it and the spread has
room, sends a cancel-and-replace that lands 0, 1 or 4 events later a tick in
front of whatever the best bid is then (rest_and_repost in
exchange/queue_position.py). Section 6 priced latency in microseconds
against a taker at 50; this book has no clock, so the latency is in events,
and 0 is section 12's free and instant re-post. A sixth pad, 16,000 shares,
is joined held and melting beside section 10's five. And every order whose
fill could be marked out past the horizon - the improvers and the 0, 500 and
2,000 pads - has the flow run 1,000 events past it and its fill marked at
50, 250 and 1,000 events. The flow draws nothing for any of this, so the
one-shot improver and the five pads are section 15's runs event for event,
and the report rebuilds all six of its decision tables and all six of its
bucket tables and checks them against the saved file to the digit before it
reads anything new.

Predictions, written before anything ran (repost_verdicts scores them):

  1. The one-shot improver is improved on before it fills - a better bid
     stands in front of it at some event before its fill - in 20-50% of the
     books with room at 0.30 none, 10-40% at the half, and under 15% at
     all, where the spread is 1.3 ticks and nothing can land in front.
  2. Re-posting at latency 0 lowers the improver's value, by 0.05 to 0.50
     ticks a quote at 0.30 none and at the half, and leaves it within 0.05
     at all: the re-post gives up the deeper fill that section 8's sign
     pays for and buys the first print again, at a worse price.
  3. Latency closes the gap: in every 0.30 cell with re-posts the
     re-poster at 4 events is nearer the one-shot than the re-poster at 0,
     and within 0.10 of it, because the quote fills in four to seven events
     and a message four events out mostly lands after the fill.
  4. The re-poster at 0 sends under 0.6 messages a quote in every cell, and
     at 4 events fewer than half of the messages sent land.
  5. The decision does not move: with the best re-poster in the one-shot's
     place, the held break-even at the half share stays between 4,000 and
     8,000 shares and the 2,000 pad held beats it by at least 0.5 ticks.
  6. The horizon is the reversion and the reversion is done by 250: at the
     2,000 pad held in the empty book the markout at 50 events is at least
     0.8 ticks under the 250, and the 1,000 is within 0.5 of the 250; at the
     half share the 50 is at least 0.4 under the 250.
  7. The improver's markout is flat across horizons: the one-shot's 1,000
     and 50 are within 0.3 ticks of each other in every cell with room.
  8. The 16,000 pad fills 10-30% held at 0.30 all and moves that break-even
     by under 5,000 shares from 25,400; in the two 0.15 cells the held
     break-evens land between 14,000 and 24,000.
"""

import argparse
import copy
import json
import os
from dataclasses import asdict

from cancel_replace_study import FOCUS
from exchange.fees import MAKER_TAKER
from exchange.queue_position import (RepostOutcome, crossing, melt_buckets,
                                     melt_decision, rest_and_repost, warm_book)
from exchange.simulator import TICK
from queue_study import HORIZON, PADS
from replace_decision_study import CELLS, CHUNK, OUTFILE as SECTION_15, decision
from replace_share_study import cell_name

LATENCIES = (0, 1, 4)                    # events from seeing the better bid to landing in front of it
MARKOUTS = (50, 250, 1_000)              # events after the fill
AFTER = 1_000                            # events run past the horizon so the 1,000 can be read
NEW_PAD = 16_000
ALL_PADS = tuple(sorted(PADS + (NEW_PAD,)))
MARKED_PADS = (0, 500, 2_000)            # pads whose fills are marked at the three horizons
PARTS = "results/replace_repost_parts"
OUTFILE = "results/replace_repost.json"

JOBS = [(rate, share, (a, a + CHUNK)) for rate, share, n in CELLS
        for a in range(0, n, CHUNK)]


def part_name(rate, share, seeds) -> str:
    return f"{cell_name(rate, share)}_s{seeds[0]}-{seeds[1]}"


def run_seed(rate, share, seed) -> dict:
    """One warm book; the improver four ways, then six pads held and melting."""
    kw = dict(seed=seed, horizon=HORIZON, cancel_focus=FOCUS, p_cancel=rate,
              p_replace=share)
    marked = dict(markouts=MARKOUTS, after=AFTER)
    warm = warm_book(seed, cancel_focus=FOCUS, p_cancel=rate, clean_stale=True,
                     p_replace=share)
    front = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, **marked, **kw)
    reposts = {}
    for lat in LATENCIES:
        o = rest_and_repost(copy.deepcopy(warm), improve_ticks=1, repost=True,
                            latency=lat, **marked, **kw)
        reposts[str(lat)] = None if o is None else asdict(o)
    pairs = []
    for pad in ALL_PADS:
        extra = marked if pad in MARKED_PADS else {}
        held = rest_and_repost(copy.deepcopy(warm), pad=pad, melt=False, **extra, **kw)
        melted = rest_and_repost(copy.deepcopy(warm), pad=pad, melt=True, **extra, **kw)
        if held is not None and melted is not None:
            pairs.append({"pad": pad, "held": asdict(held), "melt": asdict(melted)})
    return {"seed": seed, "front": None if front is None else asdict(front),
            "repost": reposts, "pairs": pairs}


def run_cell(rate, share, seeds) -> list[dict]:
    return [run_seed(rate, share, seed) for seed in range(*seeds)]


def _outcome(d):
    return None if d is None else RepostOutcome(**{**d, "marks": tuple(d["marks"])})


def unpack(records):
    """Records back into outcomes: (seed, front, {latency: re-poster}, [(pad, held, melt)])."""
    out = []
    for r in records:
        pairs = [(p["pad"], _outcome(p["held"]), _outcome(p["melt"])) for p in r["pairs"]]
        out.append((r["seed"], _outcome(r["front"]),
                    {int(k): _outcome(v) for k, v in r["repost"].items()}, pairs))
    return out


def section_15_view(seeds_out, pads=PADS):
    """What section 15 saw of these seeds: the one-shot improver and its five
    pads, as MakerOutcomes."""
    return [(seed, None if f is None else f.as_maker(),
             [(pad, h.as_maker(), m.as_maker()) for pad, h, m in ps if pad in pads])
            for seed, f, _, ps in seeds_out]


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def improver_row(outcomes, fees=MAKER_TAKER) -> dict:
    """One improver's columns over the books with room: section 15's five,
    then what it was stepped in front of, what it sent, where it ended up,
    and its markout at each horizon."""
    filled = [o for o in outcomes if o.filled]
    return {
        "n": len(outcomes),
        "value": sum(o.expected_ticks(fees) for o in outcomes) / len(outcomes),
        "fill_rate": len(filled) / len(outcomes),
        "events": mean([o.fill_event for o in filled]),
        "edge": mean([o.edge_ticks for o in filled]),
        "markout": mean([o.markout_ticks for o in filled]),
        "improved_on_share": sum(1 for o in outcomes if o.improved_on > 0) / len(outcomes),
        "sent_per_quote": sum(o.sent for o in outcomes) / len(outcomes),
        "reposts_per_quote": sum(o.reposts for o in outcomes) / len(outcomes),
        "moved_share": sum(1 for o in outcomes if o.reposts > 0) / len(outcomes),
        "ticks_paid": mean([(o.price - o.entry_price) / TICK for o in filled]),
        "markout_at": {str(k): mean([o.markout_at(i) for o in filled])
                       for i, k in enumerate(MARKOUTS)},
        "value_at": {str(k): sum(o.fill_ratio * ((o.markout_at(i) or 0.0) + fees.maker / TICK)
                                 for o in outcomes if o.filled) / len(outcomes)
                     for i, k in enumerate(MARKOUTS)},
    }


def pad_markouts(seeds_out, pad, fees=MAKER_TAKER) -> dict:
    """The held and melting order at one pad, over the books with room, marked
    out at each horizon, with the value it would have been scored at."""
    out = {}
    for side, pick in (("held", 1), ("melt", 2)):
        group = [ps[pick] for _, f, _, pairs in seeds_out if f is not None
                 for ps in pairs if ps[0] == pad]
        filled = [o for o in group if o.filled]
        out[side] = {
            "n": len(group), "fill_rate": len(filled) / len(group) if group else None,
            "events": mean([o.fill_event for o in filled]),
            "markout_at": {str(k): mean([o.markout_at(i) for o in filled])
                           for i, k in enumerate(MARKOUTS)},
            "value_at": {str(k): (sum(o.fill_ratio * ((o.markout_at(i) or 0.0) + fees.maker / TICK)
                                      for o in filled) / len(group)) if group else None
                         for i, k in enumerate(MARKOUTS)},
        }
    return out


def repost_decision(seeds_out, fees=MAKER_TAKER) -> dict:
    """Section 15's table with the 16,000 pad in it, the improver four ways,
    and the break-even each improver implies."""
    fronts = [f for _, f, _, _ in seeds_out if f is not None]
    if not fronts:
        return {"room": 0, "books": len(seeds_out)}
    pairs = [(pad, h, m) for _, f, _, ps in seeds_out if f is not None for pad, h, m in ps]
    table = melt_decision(pairs, fronts, fees)
    improvers = {"oneshot": improver_row(fronts)}
    for lat in LATENCIES:
        improvers[str(lat)] = improver_row([r[lat] for _, f, r, _ in seeds_out if f is not None])
    base = improvers["oneshot"]["value"]
    for lat in LATENCIES:
        row = improvers[str(lat)]
        row["gain"] = row["value"] - base
        # the most a message could cost, in ticks a quote, for the re-poster
        # to be worth as much as the one-shot
        row["message_breakeven"] = (row["gain"] / row["sent_per_quote"]
                                    if row["sent_per_quote"] else None)
    table.update({
        "room": len(fronts), "books": len(seeds_out),
        "improvers": improvers,
        "breakeven": {k: {"held": crossing(table["rows"], "held_value", v["value"]),
                          "melt": crossing(table["rows"], "melt_value", v["value"])}
                      for k, v in improvers.items()},
        "markouts": {str(pad): pad_markouts(seeds_out, pad) for pad in MARKED_PADS},
    })
    return table


def repost_verdicts(cells: dict, saved15: dict) -> list[dict]:
    """Score the docstring's predictions. cells[(rate, share)] is a
    repost_decision table; saved15 is section 15's decision dict by cell name."""
    with_room = {k: v for k, v in cells.items() if v["room"] > 0}
    imp = lambda k, who: with_room[k]["improvers"][who]
    improved = {s: imp((0.30, s), "oneshot")["improved_on_share"] for s in (0.0, 0.5, 1.0)}
    gain0 = {s: imp((0.30, s), "0")["gain"] for s in (0.0, 0.5, 1.0)}
    gaps = {s: (abs(imp((0.30, s), "0")["gain"]), abs(imp((0.30, s), "4")["gain"]))
            for s in (0.5, 0.75, 1.0)}
    sent0 = {k: imp(k, "0")["sent_per_quote"] for k in with_room}
    sent4 = sum(imp(k, "4")["sent_per_quote"] * v["room"] for k, v in with_room.items())
    land4 = sum(imp(k, "4")["reposts_per_quote"] * v["room"] for k, v in with_room.items())
    half = with_room[(0.30, 0.5)]
    best = max((k for k in ("0", "1", "4")), key=lambda k: half["improvers"][k]["value"])
    be_half = half["breakeven"][best]["held"]
    pad2 = next(r for r in half["rows"] if r["pad"] == 2_000)
    lead = pad2["held_value"] - half["improvers"][best]["value"]
    mk = lambda k, pad, side: with_room[k]["markouts"][str(pad)][side]["markout_at"]
    empty, halfm = mk((0.30, 0.0), 2_000, "held"), mk((0.30, 0.5), 2_000, "held")
    flat = {k: imp(k, "oneshot")["markout_at"]["1000"] - imp(k, "oneshot")["markout_at"]["50"]
            for k in with_room}
    r16 = {k: next(r for r in v["rows"] if r["pad"] == NEW_PAD) for k, v in with_room.items()}
    be_all = with_room[(0.30, 1.0)]["breakeven"]["oneshot"]["held"]
    be_all_15 = saved15[cell_name(0.30, 1.0)]["breakeven_held"]
    be15 = {k: with_room[k]["breakeven"]["oneshot"]["held"] for k in ((0.15, 0.75), (0.15, 1.0))}
    fmt = lambda v: "none" if v is None else f"{v:,.0f}"
    rnd = lambda d, p=2: {str(k): (None if v is None else round(v, p)) for k, v in d.items()}
    return [
        {"claim": "the one-shot improver is improved on before it fills in 20-50% of "
                  "the books with room at 0.30 none, 10-40% at the half, under 15% at all",
         "measured": f"{rnd(improved, 3)}",
         "held": (0.20 <= improved[0.0] <= 0.50 and 0.10 <= improved[0.5] <= 0.40
                  and improved[1.0] < 0.15)},
        {"claim": "re-posting at latency 0 lowers the value by 0.05 to 0.50 ticks at "
                  "0.30 none and at the half, and moves it under 0.05 at all",
         "measured": f"gain at 0: {rnd(gain0, 3)}",
         "held": (-0.50 <= gain0[0.0] <= -0.05 and -0.50 <= gain0[0.5] <= -0.05
                  and abs(gain0[1.0]) < 0.05)},
        {"claim": "at 4 events the re-poster is nearer the one-shot than at 0 in every "
                  "0.30 cell with re-posts, and within 0.10 of it",
         "measured": "|gain| at 0 and 4: " + "; ".join(f"{s}: {a:.3f}, {b:.3f}" for s, (a, b) in gaps.items()),
         "held": all(b < a and b < 0.10 for a, b in gaps.values())},
        {"claim": "the re-poster at 0 sends under 0.6 messages a quote in every cell, "
                  "and at 4 events fewer than half the messages sent land",
         "measured": f"sent at 0: {rnd(sent0)}; at 4: {land4:.0f} of {sent4:.0f} landed",
         "held": max(sent0.values()) < 0.6 and (sent4 == 0 or land4 / sent4 < 0.5)},
        {"claim": "with the best re-poster in the one-shot's place the held break-even at "
                  "the half share stays between 4,000 and 8,000 and the 2,000 pad held "
                  "beats it by at least 0.5 ticks",
         "measured": f"best re-poster at the half: latency {best}, break-even {fmt(be_half)}, "
                     f"2,000 pad held leads by {lead:+.2f}",
         "held": be_half is not None and 4_000 <= be_half <= 8_000 and lead >= 0.5},
        {"claim": "2,000 pad held: in the empty book the 50-event markout is at least 0.8 "
                  "under the 250 and the 1,000 within 0.5 of it; at the half the 50 is at "
                  "least 0.4 under the 250",
         "measured": f"empty {rnd(empty)}; half {rnd(halfm)}",
         "held": (empty["250"] - empty["50"] >= 0.8 and abs(empty["1000"] - empty["250"]) <= 0.5
                  and halfm["250"] - halfm["50"] >= 0.4)},
        {"claim": "the one-shot improver's 1,000 and 50 markouts are within 0.3 ticks "
                  "of each other in every cell with room",
         "measured": f"1,000 less 50: {rnd(flat)}",
         "held": all(abs(v) <= 0.3 for v in flat.values())},
        {"claim": "the 16,000 pad fills 10-30% held at 0.30 all and moves that break-even "
                  "under 5,000 from 25,400; the 0.15 held break-evens land in 14,000-24,000",
         "measured": f"16,000 held fill at all {r16[(0.30, 1.0)]['held_fill_rate']:.1%}, "
                     f"break-even {fmt(be_all)} from {fmt(be_all_15)}; 0.15 at 0.75 and all: "
                     f"{fmt(be15[(0.15, 0.75)])}, {fmt(be15[(0.15, 1.0)])}",
         "held": (0.10 <= r16[(0.30, 1.0)]["held_fill_rate"] <= 0.30
                  and be_all is not None and abs(be_all - be_all_15) < 5_000
                  and all(v is not None and 14_000 <= v <= 24_000 for v in be15.values()))},
    ]


def load_part(rate, share, seeds):
    with open(f"{PARTS}/{part_name(rate, share, seeds)}.json") as fh:
        return json.load(fh)


def run_job(job) -> str:
    rate, share, seeds = job
    out = run_cell(rate, share, seeds)
    os.makedirs(PARTS, exist_ok=True)
    name = part_name(rate, share, seeds)
    json.dump(out, open(f"{PARTS}/{name}.json", "w"))
    return (f"{name}: {sum(r['front'] is not None for r in out)} with room, "
            f"{sum(r['repost']['0']['reposts'] for r in out if r['repost']['0'])} re-posts at 0")


def report() -> None:
    s15 = json.load(open(SECTION_15))
    cells, checks = {}, {}
    for rate, share, n in CELLS:
        name = cell_name(rate, share)
        records = [r for a in range(0, n, CHUNK) for r in load_part(rate, share, (a, a + CHUNK))]
        seeds_out = unpack(records)
        view = section_15_view(seeds_out)
        checks[name] = {
            "decision": decision(view) == s15["decision"][name],
            "buckets": melt_buckets([(h, m) for _, _, ps in view for _, h, m in ps]) == s15["buckets"][name]}
        cells[(rate, share)] = repost_decision(seeds_out)

    print("reproduction of section 15 on the same seeds, to the digit:")
    for k, v in checks.items():
        print(f"  {k:>10}  decision {'identical' if v['decision'] else 'DIFFERS'}, "
              f"buckets {'identical' if v['buckets'] else 'DIFFERS'}")

    for rate, share, n in CELLS:
        d = cells[(rate, share)]
        print(f"\ncell {cell_name(rate, share)}: {d['room']} of {d['books']} books left room to improve")
        if d["room"] == 0:
            continue
        print(f"{'improver':>9} | {'fills':>5} {'events':>6} {'edge':>6} {'markout':>7} {'value':>6} | "
              f"{'impr.on':>7} {'sent':>5} {'moved':>5} {'paid':>5} | {'mk50':>6} {'mk1000':>6} | {'gain':>6} {'msg b/e':>7}")
        for who, r in d["improvers"].items():
            g = "" if "gain" not in r else f"{r['gain']:>+6.2f} {r['message_breakeven'] if r['message_breakeven'] is None else round(r['message_breakeven'], 2)!s:>7}"
            print(f"{who:>9} | {r['fill_rate']:>5.0%} {r['events'] or 0:>6.1f} {r['edge'] or 0:>+6.2f} {r['markout'] or 0:>+7.2f} "
                  f"{r['value']:>+6.2f} | {r['improved_on_share']:>7.0%} {r['sent_per_quote']:>5.2f} {r['moved_share']:>5.0%} "
                  f"{r['ticks_paid'] or 0:>5.2f} | {r['markout_at']['50'] or 0:>+6.2f} {r['markout_at']['1000'] or 0:>+6.2f} | {g}")
        print(f"{'shares ahead':>13} | {'held':>6} {'value':>7} | {'melt':>6} {'value':>7}")
        for r in d["rows"]:
            print(f"{r['median_ahead']:>13,} | {r['held_fill_rate']:>6.0%} {r['held_value']:>+7.2f} | "
                  f"{r['melt_fill_rate']:>6.0%} {r['melt_value']:>+7.2f}")
        fmt = lambda v: f"{round(v / 100) * 100:,}" if v else "none"
        print("  break-even held / melt: " + "; ".join(
            f"{k} {fmt(v['held'])} / {fmt(v['melt'])}" for k, v in d["breakeven"].items())
              + f"; section 15 {fmt(s15['decision'][cell_name(rate, share)]['breakeven_held'])}")
        for pad, m in d["markouts"].items():
            print(f"  pad {int(pad):>5,} markout at {MARKOUTS}: held "
                  + " ".join(f"{m['held']['markout_at'][str(k)] or 0:+.2f}" for k in MARKOUTS)
                  + f" (value {m['held']['value_at']['250'] or 0:+.2f}), melt "
                  + " ".join(f"{m['melt']['markout_at'][str(k)] or 0:+.2f}" for k in MARKOUTS))

    verdicts = repost_verdicts(cells, s15["decision"])
    print("\nPredictions, scored:")
    for v in verdicts:
        print(f"  [{'held' if v['held'] else 'FAILED'}] {v['claim']}\n"
              f"         measured: {v['measured']}")

    with open(OUTFILE, "w") as fh:
        json.dump({"focus": FOCUS, "horizon": HORIZON, "clean_stale": True, "pads": list(ALL_PADS),
                   "fees": "maker-taker", "latencies": list(LATENCIES), "markouts": list(MARKOUTS),
                   "after": AFTER, "marked_pads": list(MARKED_PADS),
                   "cells": {cell_name(r, s): {"seeds": n} for r, s, n in CELLS},
                   "reproduced": checks,
                   "decision": {cell_name(r, s): cells[(r, s)] for r, s, _ in CELLS},
                   "verdicts": verdicts}, fh, indent=2)
    print(f"\nwrote {OUTFILE}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", required=True, choices=["all", "grid", "report"])
    parser.add_argument("--cell", help="one of " + ", ".join(cell_name(r, s) for r, s, _ in CELLS))
    parser.add_argument("--seeds", default="0:45", help="a:b, seeds a to b-1")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    if args.part == "grid":
        a, b = (int(x) for x in args.seeds.split(":"))
        rate, share = next((r, s) for r, s, _ in CELLS if cell_name(r, s) == args.cell)
        print(run_job((rate, share, (a, b))))
    elif args.part == "all":
        from multiprocessing import Pool
        with Pool(args.workers) as pool:
            for line in pool.imap_unordered(run_job, JOBS):
                print(line, flush=True)
        report()
    else:
        report()


if __name__ == "__main__":
    main()
