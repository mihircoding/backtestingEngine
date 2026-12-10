"""Sweep the re-post share where the book survives. Is half the worst case?

Usage:  python replace_share_study.py --part grid --cell 0.3_r0.5
        python replace_share_study.py --part report

Section 12 had one cell between none and all: at a cancel share of 0.45,
half the cancels re-posting, the held fill rate from 5,000 back was zero -
under the 25% of no re-posts and the 64% of all of them. The reading was
that two things happen at once in that cell. The removals thin the book and
widen the spread, and every re-post then lands inside that spread, one tick
in front of the queue, where the next market sell hits it first. Section
12's last words were that a sweep of the share at a rate the book survives
would separate the two, and that it only had them together.

This runs that sweep: cancel shares 0.15 and 0.30, re-post shares 0.25,
0.50 and 0.75, section 10's short table under the same focus of 0.3, 45
seeds, 1,000 events, clean list. The end points (none, all) are section
12's saved cells and are read from its file, not rerun. Beside each cell is
its warm-up flow - spread, live orders, depth at the touch - and one number
the section 12 table did not have: re-posts per trade, the count of
improvers the queue has to outlive for every market order that reaches it.
At 0.45 with a half share it is 0.74; at 0.15 with every cancel a re-post
it is 0.21.

One thing was seen while timing the cells and is reported rather than
predicted: at 0.15 with a half share the warm book holds about 1,700 live
orders on two seeds, between the 650 of none and the 2,900 of all.

Predictions, written before the grid ran (share_verdicts scores them):

  1. At 0.15 the held fill rate from 5,000 back is monotone in the share:
     0.25, 0.50 and 0.75 land in order between the 40% of none and the 74%
     of all. There is no dip to find at this rate, because the re-posts per
     trade never pass 0.25 - for every four market orders that reach the
     queue at most one improver steps in front of it.
  2. At 0.30 it is monotone as well, with no cell under the 3.1% of none,
     and convex: 0.25 is still an empty book (under 100 live orders, held
     fill under 15%), 0.50 is between 15% and 45%, 0.75 over 45%. The dip
     of section 12 needs both a spread over two ticks and re-posts per
     trade over 0.5, and no cell at 0.15 or 0.30 has both.
  3. The traded-to-cancelled ratio from 5,000 back crosses one at 0.30
     between the 0.50 and 0.75 shares (0.73 at none, 1.72 at all), and at
     0.15 it stays over one and rises with the share at every step.
  4. At 0.30 with a half share the removals come at 0.15 per event, the
     rate that left section 11's clean book with 652 orders. The book here
     holds fewer, between 300 and 652, because the re-posts walk orders to
     the touch where they trade, and a traded order is gone the same as a
     removed one.
  5. The spread falls and the live orders rise with the share at every
     step at both rates, and the 20,000+ melt falls at every step too: a
     re-post that comes back behind us is a cancel ahead that stops
     counting, whichever rate it comes at.
"""

import argparse
import json
import os
from dataclasses import asdict

from cancel_replace_study import FOCUS, OUT as SECTION_12, flow_stats
from exchange.queue_position import MakerOutcome, deep_ratio, melt_buckets, paired_melt
from melt_study import print_buckets
from queue_study import HORIZON, PADS

RATES = (0.15, 0.30)
SHARES = (0.25, 0.5, 0.75)
ENDS = (0.0, 1.0)                       # section 12's cells, read from its file
PARTS = "results/replace_share_parts"
OUTFILE = "results/replace_share.json"


def cell_name(rate, share) -> str:
    return f"{rate}_r{share}"


def section_12_name(rate, share) -> str:
    return f"{rate}_{FOCUS}_clean_r{share}"


def run_cell(rate, share, seeds) -> dict:
    pairs = paired_melt(pads=PADS, seeds=seeds, horizon=HORIZON, cancel_focus=FOCUS,
                        p_cancel=rate, clean_stale=True, p_replace=share)
    return {"pairs": [[asdict(h), asdict(m)] for h, m in pairs],
            "flow": flow_stats(rate, FOCUS, share)}


def reposts_per_trade(flow: dict) -> float:
    """Improvers the queue has to outlive per market order that reaches it."""
    return (flow["live_cancels_per_event"] * flow.get("replaced_share", 0.0)
            / flow["trades_per_event"])


def row(buckets, lo):
    return next((r for r in buckets if r["lo"] == lo), None)


def monotone(values, rising=True) -> bool:
    pairs = zip(values, values[1:])
    return all(b >= a for a, b in pairs) if rising else all(b <= a for a, b in pairs)


def share_verdicts(cells: dict, flows: dict) -> list[dict]:
    """Score the docstring's predictions. cells and flows are keyed by rate,
    then by share, with the end points in."""
    shares = (*ENDS[:1], *SHARES, *ENDS[1:])
    held = {r: [row(cells[r][s], 5_000)["held_fill_rate"] for s in shares] for r in RATES}
    ratio = {r: [deep_ratio(cells[r][s]) for s in shares] for r in RATES}
    melt = {r: [row(cells[r][s], 20_000)["cancelled_share"] for s in shares] for r in RATES}
    spread = {r: [flows[r][s]["spread_ticks"] for s in shares] for r in RATES}
    live = {r: [flows[r][s]["live_orders"] for s in shares] for r in RATES}
    rpt = {r: [reposts_per_trade(flows[r][s]) for s in shares] for r in RATES}
    pct = lambda xs: [f"{x:.1%}" for x in xs]
    rnd = lambda xs: [None if x is None else round(x, 2) for x in xs]
    h30, l30 = held[0.30], live[0.30]
    r30 = ratio[0.30]
    return [
        {"claim": "at 0.15 the held fill rate from 5,000 back is monotone in the "
                  "share, and re-posts per trade never pass 0.25",
         "measured": f"held {pct(held[0.15])}; re-posts per trade {rnd(rpt[0.15])}",
         "held": monotone(held[0.15]) and max(rpt[0.15]) <= 0.25},
        {"claim": "at 0.30 monotone and convex: no cell under none; 0.25 an empty "
                  "book (<100 orders, held fill <15%), 0.50 in 15-45%, 0.75 over 45%",
         "measured": f"held {pct(h30)}; live orders {rnd(l30)}",
         "held": (monotone(h30) and l30[1] < 100 and h30[1] < 0.15
                  and 0.15 <= h30[2] <= 0.45 and h30[3] > 0.45)},
        {"claim": "the ratio crosses one at 0.30 between the 0.50 and 0.75 "
                  "shares; at 0.15 it stays over one and rises at every step",
         "measured": f"0.30: {rnd(r30)}; 0.15: {rnd(ratio[0.15])}",
         "held": (r30[2] is not None and r30[3] is not None and r30[2] < 1.0 <= r30[3]
                  and all(x is not None and x > 1.0 for x in ratio[0.15])
                  and monotone(ratio[0.15]))},
        {"claim": "at 0.30 with a half share the book holds between 300 and 652 "
                  "live orders",
         "measured": f"{l30[2]:,.0f}",
         "held": 300 <= l30[2] <= 652},
        {"claim": "spread falls, live orders rise and the 20,000+ melt falls with "
                  "the share at every step at both rates",
         "measured": "; ".join(f"{r}: spread {rnd(spread[r])}, live {rnd(live[r])}, "
                               f"melt {pct(melt[r])}" for r in RATES),
         "held": all(monotone(spread[r], rising=False) and monotone(live[r])
                     and monotone(melt[r], rising=False) for r in RATES)},
    ]


def load_cell(rate, share):
    with open(f"{PARTS}/{cell_name(rate, share)}.json") as fh:
        d = json.load(fh)
    return [(MakerOutcome(**h), MakerOutcome(**m)) for h, m in d["pairs"]], d["flow"]


def report() -> None:
    s12 = json.load(open(SECTION_12))
    cells = {r: {} for r in RATES}
    flows = {r: {} for r in RATES}
    for r in RATES:
        for s in ENDS:
            cells[r][s] = s12["cells"][section_12_name(r, s)]["buckets"]
            flows[r][s] = s12["flow"][section_12_name(r, s)]
        for s in SHARES:
            pairs, flow = load_cell(r, s)
            cells[r][s] = melt_buckets(pairs)
            flows[r][s] = flow

    shares = (*ENDS[:1], *SHARES, *ENDS[1:])
    for r in RATES:
        for s in SHARES:
            print(f"\ncell (rate, re-post share) = {cell_name(r, s)}")
            print_buckets(cells[r][s], HORIZON)

    for r in RATES:
        print(f"\ncancel share {r}, by re-post share")
        print(f"{'':>24}" + "".join(f"{s:>12}" for s in shares))
        for lo in (5_000, 20_000):
            print(f"{f'{lo:,}+ melt':>24}"
                  + "".join(f"{row(cells[r][s], lo)['cancelled_share']:>12.1%}" for s in shares))
            print(f"{'   fills held / melt':>24}"
                  + "".join(f"{row(cells[r][s], lo)['held_fill_rate']:>6.0%}/{row(cells[r][s], lo)['melt_fill_rate']:<5.0%}"
                            for s in shares))
        print(f"{'traded : cancelled':>24}"
              + "".join(f"{(deep_ratio(cells[r][s]) or float('nan')):>12.2f}" for s in shares))
        for key in ("spread_ticks", "live_orders", "touch_depth", "trades_per_event"):
            print(f"{key:>24}"
                  + "".join(f"{flows[r][s].get(key, float('nan')):>12,.2f}" for s in shares))
        print(f"{'re-posts per trade':>24}"
              + "".join(f"{reposts_per_trade(flows[r][s]):>12.2f}" for s in shares))

    verdicts = share_verdicts(cells, flows)
    print("\nPredictions, scored:")
    for v in verdicts:
        print(f"  [{'held' if v['held'] else 'FAILED'}] {v['claim']}\n"
              f"         measured: {v['measured']}")

    with open(OUTFILE, "w") as fh:
        json.dump({"focus": FOCUS, "rates": list(RATES), "shares": list(shares),
                   "horizon": HORIZON, "clean_stale": True, "ends_from": SECTION_12,
                   "cells": {cell_name(r, s): cells[r][s] for r in RATES for s in shares},
                   "flow": {cell_name(r, s): flows[r][s] for r in RATES for s in shares},
                   "reposts_per_trade": {cell_name(r, s): reposts_per_trade(flows[r][s])
                                         for r in RATES for s in shares},
                   "ratio_by_cell": {cell_name(r, s): deep_ratio(cells[r][s])
                                     for r in RATES for s in shares},
                   "verdicts": verdicts}, fh, indent=2)
    print(f"\nwrote {OUTFILE}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", required=True, choices=["grid", "report"])
    parser.add_argument("--cell", help="one of " + ", ".join(cell_name(r, s) for r in RATES for s in SHARES))
    parser.add_argument("--quick", action="store_true",
                        help="12 seeds instead of 45; a smoke test, not a result")
    args = parser.parse_args()
    seeds = range(12) if args.quick else range(45)
    os.makedirs(PARTS, exist_ok=True)

    if args.part == "grid":
        rate, share = next((r, s) for r in RATES for s in SHARES if cell_name(r, s) == args.cell)
        out = run_cell(rate, share, seeds)
        json.dump(out, open(f"{PARTS}/{args.cell}.json", "w"))
        print(f"{args.cell}: {len(out['pairs'])} pairs, flow {out['flow']}")
    else:
        report()


if __name__ == "__main__":
    main()
