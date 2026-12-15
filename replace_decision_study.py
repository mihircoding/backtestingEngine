"""Join or improve in the books that re-post, and the 0.15 all-re-post cell on 135 seeds.

Usage:  python replace_decision_study.py --part all              # 12 jobs on 2 cores, then the report
        python replace_decision_study.py --part grid --cell 0.3_r0.75 --seeds 0:45
        python replace_decision_study.py --part report

Every order rested since section 8 has been protected from the cancel
stream, so it never re-posts, and sections 12-14 each closed by saying the
thing a real maker does in the 0.30 book is improve. Section 8's second
table is the price of that: join the back of the queue at the touch, or pay
a tick and stand alone at the front of a new level, scored in expected ticks
per quote with the rebate in. Section 9 ran it with the queue melting, in the
uniform 0.15 book on a stale list, and the break-even moved from 17,600 to
18,700 shares. Nobody has run it in a book where cancels re-post. This does,
in section 13's grid: cancel share 0.30 at re-post shares of none, half,
0.75 and all, cancel share 0.15 at 0.75 and all, focus 0.3, clean list,
1,000 events, five pads, held against melting. Per seed the warm book is
built once and deep-copied eleven times: one improved quote a tick in front
of the best bid with nothing ahead of it, and section 10's five pads joined
behind, held and melting. As in section 8, only the books whose spread left
room to improve are counted in the decision, and the count is reported,
because at a re-post share of all the spread is 1.3 ticks and room is the
exception.

The 0.30 cells run 90 seeds and the 0.15 all cell 135, since section 14 left
one more cell on 45: the 0.15 column from 5,000-20,000 back is 40%, 52%,
60%, 58%, 74%, with the middle two on 135 seeds and the all cell on 54
pairs, and a 16-point step after a flat one is nearly three of that cell's
standard errors. The first 45 seeds of every cell are section 12's or
section 13's and the report checks their buckets against the saved files
to the digit before it reads anything.

Predictions, written before anything ran (decision_verdicts scores them):

  1. Room to improve falls with the re-post share at 0.30: at least 80 of
     90 books with no re-posts, 50 to 75 at the half, 25 to 55 at 0.75, and
     under 25 at all. At 0.15 with every cancel a re-post, under 60 of 135.
  2. The improved quote fills in at least 85% of the books that had room,
     in every cell, and its value is between +0.5 and +1.5 ticks per quote
     in every cell: nothing is ahead of it at entry and the sells have to
     go through it, whatever steps in front of it later.
  3. The break-even queue at 0.30 is short where section 8's was long. With
     the queue held it is under 5,000 shares at none, half and 0.75,
     because the held fill rate from 5,000 back is 3%, 16% and 42% and a
     quote that fills a third of the time is worth a third of a quote that
     fills; and it is lowest at none, where the spread is widest and the
     flow's own improvers take the sells first.
  4. The melt moves the break-even where section 13 said the melt was
     worth something and not where it said it was worth nothing: at none
     and at the half the melting break-even is at least 2,000 shares over
     the held one, and at 0.75 the two are within 1,000 shares, because at
     0.75 the melting queue filled 42% and the held one 42%.
  5. At all at 0.30, where the re-posts land behind the queue and the
     spread is 1.3 ticks, joining is section 8 again: the held break-even
     is over 10,000 shares and under 25,000.
  6. The 0.15 all cell on 135 seeds lands between 62% and 70% held from
     5,000-20,000 back - the 74% was a high draw like the 65% was - and the
     step from the 0.75 cell's 57.6% is between four and twelve points, a
     step and not sixteen; the 90 new seeds alone are under 72%.
  7. Section 8's sign survives the re-posts: the improved quote's markout
     is positive in every cell, and so is the held markout of the
     5,000-20,000 bucket in every cell where it fills at all.
"""

import argparse
import copy
import json
import math
import os
from dataclasses import asdict

from cancel_replace_study import FOCUS, OUT as SECTION_12
from cancel_replace_study import cell_name as section_12_name
from exchange.fees import MAKER_TAKER
from exchange.queue_position import (MakerOutcome, crossing, melt_buckets,
                                     melt_decision, rest_one_order, warm_book)
from queue_study import HORIZON, PADS
from replace_share_study import OUTFILE as SECTION_13, cell_name, row
from replace_seed_study import binomial_se

CELLS = ((0.30, 0.0, 90), (0.30, 0.5, 90), (0.30, 0.75, 90), (0.30, 1.0, 90),
         (0.15, 0.75, 45), (0.15, 1.0, 135))
CHUNK = 45                               # the first chunk is the saved sections' seeds
DEEP = (5_000, 20_000)
PARTS = "results/replace_decision_parts"
OUTFILE = "results/replace_decision.json"

JOBS = [(rate, share, (a, a + CHUNK)) for rate, share, n in CELLS
        for a in range(0, n, CHUNK)]


def part_name(rate, share, seeds) -> str:
    return f"{cell_name(rate, share)}_s{seeds[0]}-{seeds[1]}"


def run_seed(rate, share, seed) -> dict:
    """One warm book, eleven orders rested in copies of it: the improved
    quote, then each pad joined held and melting. The improved quote is
    None where the spread had no room, as in section 8."""
    kw = dict(seed=seed, horizon=HORIZON, cancel_focus=FOCUS, p_cancel=rate,
              p_replace=share)
    warm = warm_book(seed, cancel_focus=FOCUS, p_cancel=rate, clean_stale=True,
                     p_replace=share)
    front = rest_one_order(copy.deepcopy(warm), improve_ticks=1, pad=0, **kw)
    pairs = []
    for pad in PADS:
        held = rest_one_order(copy.deepcopy(warm), pad=pad, melt=False, **kw)
        melted = rest_one_order(copy.deepcopy(warm), pad=pad, melt=True, **kw)
        if held is not None and melted is not None:
            pairs.append({"pad": pad, "held": asdict(held), "melt": asdict(melted)})
    return {"seed": seed, "front": None if front is None else asdict(front),
            "pairs": pairs}


def run_cell(rate, share, seeds) -> list[dict]:
    return [run_seed(rate, share, seed) for seed in range(*seeds)]


def unpack(records):
    """Records back into outcomes: (seed, front | None, [(pad, held, melt)])."""
    out = []
    for r in records:
        front = None if r["front"] is None else MakerOutcome(**r["front"])
        pairs = [(p["pad"], MakerOutcome(**p["held"]), MakerOutcome(**p["melt"]))
                 for p in r["pairs"]]
        out.append((r["seed"], front, pairs))
    return out


def decision(seeds_out, fees=MAKER_TAKER) -> dict:
    """Section 8's table on the books that left room, with what the improved
    quote did beside it: how often it filled, how long it took, and its
    markout. The pairs counted are the ones from those same books."""
    fronts = [f for _, f, _ in seeds_out if f is not None]
    pairs = [(pad, h, m) for _, f, ps in seeds_out if f is not None for pad, h, m in ps]
    if not fronts:
        return {"room": 0, "books": len(seeds_out)}
    table = melt_decision(pairs, fronts, fees)
    filled = [f for f in fronts if f.filled]
    table.update({
        "room": len(fronts), "books": len(seeds_out),
        "front_fill_rate": len(filled) / len(fronts),
        "front_events": (sum(f.fill_event for f in filled) / len(filled)) if filled else None,
        "front_edge": (sum(f.edge_ticks for f in filled) / len(filled)) if filled else None,
        "front_markout": (sum(f.markout_ticks for f in filled) / len(filled)) if filled else None,
        "breakeven_held": crossing(table["rows"], "held_value", table["front_value"]),
        "breakeven_melt": crossing(table["rows"], "melt_value", table["front_value"]),
    })
    return table


def deep_held(buckets, lo=DEEP[0]) -> dict:
    r = row(buckets, lo)
    return {"n": r["n"], "held_fill_rate": r["held_fill_rate"],
            "se": binomial_se(r["held_fill_rate"], r["n"]),
            "held_markout": r["held_markout"], "melt_fill_rate": r["melt_fill_rate"]}


def decision_verdicts(cells: dict, rerun: dict) -> list[dict]:
    """Score the docstring's predictions. cells[(rate, share)] is a decision
    table; rerun has the 0.15 all cell's 'all', 'first' and 'new' deep rows
    and the 0.15 at 0.75 deep row from section 14's file."""
    d30 = {s: cells[(0.30, s)] for s in (0.0, 0.5, 0.75, 1.0)}
    room = {s: d30[s]["room"] for s in d30}
    room15 = cells[(0.15, 1.0)]["room"]
    with_room = {k: v for k, v in cells.items() if v["room"] > 0}
    fills = {k: v["front_fill_rate"] for k, v in with_room.items()}
    values = {k: v["front_value"] for k, v in with_room.items()}
    be_h = {k: v.get("breakeven_held") for k, v in with_room.items()}
    be_m = {k: v.get("breakeven_melt") for k, v in with_room.items()}
    fmt = lambda v: "none" if v is None else f"{v:,.0f}"
    rnd = lambda d: {str(k): (None if v is None else round(v, 2)) for k, v in d.items()}
    short = [be_h.get((0.30, s)) for s in (0.0, 0.5, 0.75)]
    gap = {s: (be_m.get((0.30, s)), be_h.get((0.30, s))) for s in (0.0, 0.5, 0.75)}
    gap_ok = lambda s, lo, hi: (None not in gap[s] and lo <= gap[s][0] - gap[s][1] <= hi)
    new, all_, first = rerun["new"], rerun["all"], rerun["first"]
    step = all_["held_fill_rate"] - rerun["r0.75"]["held_fill_rate"]
    markouts = {k: v["front_markout"] for k, v in with_room.items()}
    deep_mk = {k: v["deep_markout"] for k, v in rerun["deep_by_cell"].items()
               if v["held_fill_rate"] > 0}
    return [
        {"claim": "room to improve falls with the share at 0.30: 80+ of 90 at none, "
                  "50-75 at the half, 25-55 at 0.75, under 25 at all; under 60 of "
                  "135 at 0.15 with every cancel a re-post",
         "measured": f"0.30: {room}; 0.15 all: {room15} of 135",
         "held": (room[0.0] >= 80 and 50 <= room[0.5] <= 75 and 25 <= room[0.75] <= 55
                  and room[1.0] < 25 and room15 < 60)},
        {"claim": "the improved quote fills in at least 85% of the books with room "
                  "in every cell, and is worth +0.5 to +1.5 ticks per quote in every cell",
         "measured": f"fill {rnd(fills)}; value {rnd(values)}",
         "held": (min(fills.values()) >= 0.85
                  and all(0.5 <= v <= 1.5 for v in values.values()))},
        {"claim": "held break-even under 5,000 shares at 0.30 none, half and 0.75, "
                  "lowest at none",
         "measured": f"held break-evens at none, half, 0.75: {[fmt(v) for v in short]}",
         "held": (None not in short and max(short) < 5_000
                  and short[0] == min(short))},
        {"claim": "melting break-even at least 2,000 shares over the held one at "
                  "none and at the half, and within 1,000 of it at 0.75",
         "measured": "; ".join(f"{s}: melt {fmt(m)}, held {fmt(h)}" for s, (m, h) in gap.items()),
         "held": (gap_ok(0.0, 2_000, math.inf) and gap_ok(0.5, 2_000, math.inf)
                  and gap_ok(0.75, -1_000, 1_000))},
        {"claim": "at 0.30 with every cancel a re-post the held break-even is "
                  "between 10,000 and 25,000 shares",
         "measured": f"{fmt(be_h.get((0.30, 1.0)))} on {room[1.0]} books",
         "held": be_h.get((0.30, 1.0)) is not None and 10_000 <= be_h[(0.30, 1.0)] <= 25_000},
        {"claim": "the 0.15 all cell on 135 seeds is 62-70% held from 5,000 back, "
                  "the step from the 0.75 cell is 4-12 points, and the 90 new seeds "
                  "are under 72%",
         "measured": f"all {all_['held_fill_rate']:.1%} ± {all_['se']:.1%} on {all_['n']} pairs "
                     f"(first 45 seeds {first['held_fill_rate']:.1%}, new {new['held_fill_rate']:.1%}); "
                     f"step from 0.75's {rerun['r0.75']['held_fill_rate']:.1%}: {step:+.1%}",
         "held": (0.62 <= all_["held_fill_rate"] <= 0.70 and 0.04 <= step <= 0.12
                  and new["held_fill_rate"] < 0.72)},
        {"claim": "the improved quote's markout is positive in every cell, and so "
                  "is the deep held markout wherever that bucket fills",
         "measured": f"front {rnd(markouts)}; deep held {rnd(deep_mk)}",
         "held": (all(v is not None and v > 0 for v in markouts.values())
                  and all(v is not None and v > 0 for v in deep_mk.values()))},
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
    return f"{name}: {sum(len(r['pairs']) for r in out)} pairs, {sum(r['front'] is not None for r in out)} with room"


def saved_buckets(rate, share):
    """Where the first 45 seeds of a cell were run before, and what they gave."""
    if share in (0.0, 1.0):
        return SECTION_12, json.load(open(SECTION_12))["cells"][section_12_name(rate, FOCUS, share)]["buckets"]
    return SECTION_13, json.load(open(SECTION_13))["cells"][cell_name(rate, share)]


def report() -> None:
    cells, checks, buckets, records = {}, {}, {}, {}
    for rate, share, n in CELLS:
        chunks = [load_part(rate, share, (a, a + CHUNK)) for a in range(0, n, CHUNK)]
        records[(rate, share)] = chunks
        first = unpack(chunks[0])
        source, saved = saved_buckets(rate, share)
        checks[cell_name(rate, share)] = {
            "against": source,
            "identical": melt_buckets([(h, m) for _, _, ps in first for _, h, m in ps]) == saved}
        everything = unpack([r for c in chunks for r in c])
        buckets[(rate, share)] = melt_buckets([(h, m) for _, _, ps in everything for _, h, m in ps])
        cells[(rate, share)] = decision(everything)

    # the 0.15 all cell, as section 14 read its two: first 45, 90 new, all 135
    chunks = records[(0.15, 1.0)]
    pairs_of = lambda cs: [(h, m) for c in cs for _, _, ps in unpack(c) for _, h, m in ps]
    rerun = {"first": deep_held(melt_buckets(pairs_of(chunks[:1]))),
             "new": deep_held(melt_buckets(pairs_of(chunks[1:]))),
             "all": deep_held(buckets[(0.15, 1.0)])}
    s14 = json.load(open("results/replace_seed.json"))
    rerun["r0.75"] = s14["rerun"]["cells"]["0.75"]["all"]
    rerun["step_se"] = math.sqrt(rerun["all"]["se"] ** 2 + rerun["r0.75"]["held_se"] ** 2)
    rerun["deep_by_cell"] = {cell_name(r, s): {"held_fill_rate": deep_held(buckets[(r, s)])["held_fill_rate"],
                                              "deep_markout": deep_held(buckets[(r, s)])["held_markout"]}
                             for r, s, _ in CELLS}

    print("reproduction of the saved cells on the first 45 seeds, to the digit:")
    for k, v in checks.items():
        print(f"  {k:>10}  {'identical' if v['identical'] else 'DIFFERS'}  ({v['against']})")

    for rate, share, n in CELLS:
        d = cells[(rate, share)]
        print(f"\ncell {cell_name(rate, share)}: {d['room']} of {d['books']} books left room to improve")
        if d["room"] == 0:
            continue
        print(f"  improved quote: fills {d['front_fill_rate']:.0%}, {d['front_events']:.0f} events, "
              f"edge {d['front_edge']:+.2f}, markout {d['front_markout']:+.2f}, value {d['front_value']:+.2f}")
        print(f"{'shares ahead':>13} | {'held':>6} {'value':>7} | {'melt':>6} {'value':>7}")
        for r in d["rows"]:
            print(f"{r['median_ahead']:>13,} | {r['held_fill_rate']:>6.0%} {r['held_value']:>+7.2f} | "
                  f"{r['melt_fill_rate']:>6.0%} {r['melt_value']:>+7.2f}")
        fmt = lambda v: f"about {round(v / 100) * 100:,} shares" if v else "no crossing"
        print(f"  break-even, held: {fmt(d['breakeven_held'])}; melting: {fmt(d['breakeven_melt'])}")

    print(f"\n0.15 with every cancel a re-post, {DEEP[0]:,}-{DEEP[1]:,} back:")
    for k in ("first", "new", "all"):
        r = rerun[k]
        print(f"  {k:>6}: n {r['n']}, held {r['held_fill_rate']:.1%} ± {r['se']:.1%}, melt {r['melt_fill_rate']:.1%}")
    print(f"  step from the 0.75 cell ({rerun['r0.75']['held_fill_rate']:.1%} on 135 seeds): "
          f"{rerun['all']['held_fill_rate'] - rerun['r0.75']['held_fill_rate']:+.1%} ± {rerun['step_se']:.1%}")

    verdicts = decision_verdicts(cells, rerun)
    print("\nPredictions, scored:")
    for v in verdicts:
        print(f"  [{'held' if v['held'] else 'FAILED'}] {v['claim']}\n"
              f"         measured: {v['measured']}")

    with open(OUTFILE, "w") as fh:
        json.dump({"focus": FOCUS, "horizon": HORIZON, "clean_stale": True, "pads": list(PADS),
                   "fees": "maker-taker", "deep": list(DEEP),
                   "cells": {cell_name(r, s): {"seeds": n} for r, s, n in CELLS},
                   "reproduced": checks,
                   "decision": {cell_name(r, s): cells[(r, s)] for r, s, _ in CELLS},
                   "buckets": {cell_name(r, s): buckets[(r, s)] for r, s, _ in CELLS},
                   "rerun_0.15_all": rerun,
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
