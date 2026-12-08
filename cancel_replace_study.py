"""Let a cancel be a re-post. Does the book keep its depth at a busy touch?

Usage:  python cancel_replace_study.py --part grid --cell 0.45_0.3_clean_r1.0
        python cancel_replace_study.py --part facts
        python cancel_replace_study.py --part report

Section 11 turned the cancel rate up and found the trade-to-cancel ratio in
front of a resting order inverts at a cancel share of 0.30 - and that by
then the rate had thinned the warm book to a third, and by 0.45 to nothing.
Its closing line was that a real busy touch has ten cancels per trade and a
deep book, because a real cancel is a re-post a tick away, and this flow
could only give you one of the two. simulate() has the re-post now:
p_replace is the share of live cancels whose order comes straight back one
tick nearer the touch, with its remaining size, at the back of that level,
never crossing the spread (replace_price()). At the touch of a one-tick
market the re-post lands at the same price, behind everyone who was there,
which is what a cancel-replace costs in a real one-tick book. The draw has
its own generator, so a run with and one without replacement see the same
events in the same order, and the default of 0.0 reproduces sections 1-11.

Every cell here runs on a clean cancel list (clean_stale=True), the flow
section 11 said to use from here on. The grid is section 10's short table -
five pads, 45 seeds, 1,000 events, held against melting - under a focus of
0.3 at cancel shares 0.15, 0.30 and 0.45, each with and without re-posts,
and 0.45 at a re-post share of 0.5 as well. paired_melt() now warms each
seed's book once and deep-copies it, and the first thing the report does is
check that section 11's clean cell comes out identical to the saved file.

Part (b) of what section 11 left open is a short table: section 9's uniform
cell rerun clean, next to section 10's focused cell rerun clean (section 11
ran that one), against the stale-list rows they were first measured on.

A few things were seen while timing the warm-up on one seed and are
reported rather than predicted: with every cancel a re-post the warm book at
0.45 holds about 1,500 live orders instead of three, with a one-tick spread,
and at 0.15 about 3,000 instead of 650; at a re-post share of 0.5 the book
at 0.45 still empties.

Predictions, written before the grid ran (replace_verdicts scores them):

  1. At 0.15 the traded-to-cancelled ratio from 5,000 back rises with the
     re-posts, from the clean cell's 1.78 to between that and section 10's
     3.19: the book is four times deeper, so the queue's share of the
     focused cancel weight falls, but the re-posts pile at the touch, which
     is where the focus points.
  2. The rate that inverted the empty market does not invert the deep one:
     at 0.30 with every cancel a re-post the ratio is back over one (0.9 to
     1.8, from 3.19 scaled by the trades and the cancels). At 0.45 it stays
     under one at every re-post share, 0.3 to 0.8 with re-posts, because
     trades per event are a quarter of the flow's and cancels three times.
  3. The 20,000+ melt at 0.45 falls with the re-posts: the pads that are
     cancelled come back at the touch behind us and keep taking cancels
     that used to land on pads still ahead, so the queue ahead decays
     instead of draining. Between 50% and 70% with every cancel a re-post,
     at least five points under the no-re-post cell.
  4. For the same reason the melting side's fill rate in the 20,000+ row at
     0.45 falls from section 11's 100% to under 70% with re-posts, and the
     held fill rate from 5,000 to 20,000 back sits between 40% and 65%: a
     one-tick spread leaves no room for an improver, so the queue is the
     touch the whole time and the market sells reach it.
  5. The stylized facts at 0.15 on a clean list (50,000 events, seed 7, as
     sections 1-4) with every cancel a re-post: the spread narrows, mean
     under 0.0198 and the share of time at one tick over 45% (from 35%),
     because the touch is now replenished from behind as well as by new
     arrivals. The impact exponent stays under 1 and within 0.05 of 0.944;
     H stays under 0.5 and within 0.05 of 0.339.
  6. Nothing leaves the book by cancel any more, so the hump comes back:
     the largest level in the top eight is over 20,000 shares again (from
     3,258) and the book holds over 5,000 live orders at the end (from
     319). The largest level sits nearer the touch than section 11's, at one
     to three ticks, because the orders walk toward it.
  7. Section 9's uniform cell rerun clean: the ratio falls from 24.3 to
     between 2 and 6 and stays over one, since a 652-order book gives the
     queue 2.6 times its old share of a uniform draw and the live cancels
     per event triple; the 20,000+ melt rises from 4.9% to between 10% and
     20%.
"""

import argparse
import copy
import json
import os
from dataclasses import asdict

import numpy as np

from exchange.order import Side
from exchange.orderbook import LimitOrderBook
from exchange.queue_position import (MakerOutcome, deep_ratio, melt_buckets,
                                     paired_melt)
from exchange.simulator import (TICK, hurst_exponent, impact_exponent,
                                seed_book, simulate)
from melt_study import print_buckets
from queue_study import HORIZON, PADS

FOCUS = 0.3
# (rate, focus, replace); every cell is on a clean list
CELLS = [(0.15, FOCUS, 1.0), (0.30, FOCUS, 0.0), (0.30, FOCUS, 1.0),
         (0.45, FOCUS, 0.0), (0.45, FOCUS, 0.5), (0.45, FOCUS, 1.0),
         (0.15, 1.0, 0.0)]
RATE_FILE = "results/cancel_rate.json"     # section 11: 0.15_0.3_clean, the stale rows, facts
MELT_FILE = "results/queue_melt.json"      # section 9: uniform, stale
FOCUS_FILE = "results/queue_focus.json"    # section 10: focus 0.3, stale
PARTS = "results/cancel_replace_parts"
OUT = "results/cancel_replace.json"
FACTS_EVENTS, FACTS_SEED = 50_000, 7
REPLACES = (0.0, 0.5, 1.0)


def cell_name(rate, focus, replace) -> str:
    return f"{rate}_{focus}_clean_r{replace}"


def run_cell(rate, focus, replace, seeds) -> dict:
    pairs = paired_melt(pads=PADS, seeds=seeds, horizon=HORIZON,
                        cancel_focus=focus, p_cancel=rate, clean_stale=True,
                        p_replace=replace)
    return {"pairs": [[asdict(h), asdict(m)] for h, m in pairs],
            "flow": flow_stats(rate, focus, replace)}


def flow_stats(rate, focus, replace, seeds=range(12)) -> dict:
    """The warm-up flow at this cell: spread, trades, live cancels, re-posts,
    and what the book holds at the end of it, at the touch and in all."""
    rows = []
    for seed in seeds:
        book = LimitOrderBook()
        seed_book(book, mid=100.0, levels=20, qty=200)
        res = simulate(book, n_events=20_000, seed=seed, cancel_focus=focus,
                       p_cancel=rate, clean_stale=True, p_replace=replace)
        bid, ask = book.depth(Side.BUY, 1), book.depth(Side.SELL, 1)
        touch = ((bid[0][1] if bid else 0) + (ask[0][1] if ask else 0)) / 2
        at_touch = sum(1 for o in book._by_id.values()
                       if (bid and o.side is Side.BUY and o.price == bid[0][0])
                       or (ask and o.side is Side.SELL and o.price == ask[0][0]))
        rows.append((np.mean(res["spreads"]) / TICK, res["n_trades"] / 20_000,
                     res["live_cancels"] / 20_000,
                     res["replaced"] / max(res["live_cancels"], 1),
                     len(book._by_id), touch, at_touch))
    m = np.mean(rows, axis=0)
    return {"spread_ticks": float(m[0]), "trades_per_event": float(m[1]),
            "live_cancels_per_event": float(m[2]), "replaced_share": float(m[3]),
            "live_orders": float(m[4]), "touch_depth": float(m[5]),
            "orders_at_touch": float(m[6])}


def seeded():
    book = LimitOrderBook()
    seed_book(book, mid=100.0, levels=5, qty=100)
    return book


def facts(replace: float, n_events=FACTS_EVENTS, seed=FACTS_SEED) -> dict:
    """Sections 1-4 of the notes on a clean list, with this share of re-posts.
    Same keys as cancel_rate_study.facts(), plus where the largest level is."""
    book = seeded()
    res = simulate(book, n_events=n_events, seed=seed, clean_stale=True,
                   p_replace=replace)
    spreads = np.array(res["spreads"])
    depth = {side.name.lower(): book.depth(side, 8) for side in (Side.BUY, Side.SELL)}
    hump_level = max(((q, k + 1) for side in depth.values()
                      for k, (_, q) in enumerate(side)))
    hs = [hurst_exponent(simulate(seeded(), 8_000, seed=s, clean_stale=True,
                                  p_replace=replace)["mids"])
          for s in range(1, 6)]
    return {"n_trades": res["n_trades"], "volume": res["volume"],
            "live_share_of_cancels": res["live_cancels"] / res["cancel_events"],
            "replaced_share": res["replaced"] / max(res["live_cancels"], 1),
            "spread_mean": float(spreads.mean()),
            "spread_at_floor": float((spreads <= 0.0100001).mean()),
            "depth": depth, "touch_depth": (depth["buy"][0][1] + depth["sell"][0][1]) / 2,
            "hump": hump_level[0], "hump_level": hump_level[1],
            "impact_exponent": impact_exponent(res["impacts"]),
            "hurst": hurst_exponent(res["mids"]),
            "hurst_seeds_1_5": hs, "live_orders": len(book._by_id)}


def row(buckets, lo):
    return next((r for r in buckets if r["lo"] == lo), None)


def replace_verdicts(cells: dict, base: dict, fact: dict) -> list[dict]:
    """Score the docstring's predictions. cells maps cell names to short
    tables (section 11's clean cell included under its name here); base holds
    the stale-list rows of sections 9 and 10; fact the stylized facts by
    re-post share."""
    r15 = {r: deep_ratio(cells[cell_name(0.15, FOCUS, r)]) for r in (0.0, 1.0)}
    r30 = {r: deep_ratio(cells[cell_name(0.30, FOCUS, r)]) for r in (0.0, 1.0)}
    r45 = {r: deep_ratio(cells[cell_name(0.45, FOCUS, r)]) for r in REPLACES}
    melt45 = {r: row(cells[cell_name(0.45, FOCUS, r)], 20_000)["cancelled_share"]
              for r in REPLACES}
    fill45 = {r: row(cells[cell_name(0.45, FOCUS, r)], 20_000)["melt_fill_rate"]
              for r in REPLACES}
    held45 = {r: row(cells[cell_name(0.45, FOCUS, r)], 5_000)["held_fill_rate"]
              for r in REPLACES}
    uni = cells[cell_name(0.15, 1.0, 0.0)]
    uni_ratio, uni_melt = deep_ratio(uni), row(uni, 20_000)["cancelled_share"]
    f0, f1 = fact["0.0"], fact["1.0"]
    pct = lambda d: {k: f"{v:.1%}" for k, v in d.items()}
    rnd = lambda d: {k: (None if v is None else round(v, 2)) for k, v in d.items()}
    under = lambda v: v is not None and v < 1.0
    return [
        {"claim": "at 0.15 the ratio from 5,000 back rises with the re-posts, "
                  "from 1.78 to between that and 3.19",
         "measured": f"re-post 0 -> 1: {rnd(r15)}",
         "held": r15[1.0] is not None and 1.78 < r15[1.0] < 3.19},
        {"claim": "at 0.30 with re-posts the ratio is back over one (0.9-1.8); "
                  "at 0.45 it stays under one at every re-post share, 0.3-0.8 "
                  "with re-posts",
         "measured": f"0.30: {rnd(r30)}; 0.45: {rnd(r45)}",
         "held": (r30[1.0] is not None and 0.9 <= r30[1.0] <= 1.8
                  and all(under(v) for v in r45.values())
                  and all(0.3 <= r45[r] <= 0.8 for r in (0.5, 1.0)))},
        {"claim": "the 20,000+ melt at 0.45 falls with the re-posts: 50-70% "
                  "with every cancel a re-post, five points under none",
         "measured": f"{pct(melt45)}",
         "held": (0.50 <= melt45[1.0] <= 0.70
                  and melt45[1.0] <= melt45[0.0] - 0.05)},
        {"claim": "at 0.45 the melting side's 20,000+ fill rate falls from 100% "
                  "to under 70% with re-posts, and the held fill rate from "
                  "5,000-20,000 back is 40-65%",
         "measured": f"melt fill {pct(fill45)}; held fill {pct(held45)}",
         "held": fill45[1.0] < 0.70 and 0.40 <= held45[1.0] <= 0.65},
        {"claim": "facts with re-posts: spread mean under 0.0198 and time at "
                  "one tick over 45%; impact exponent under 1 and within 0.05 "
                  "of 0.944; H under 0.5 and within 0.05 of 0.339",
         "measured": f"spread {f0['spread_mean']:.4f} -> {f1['spread_mean']:.4f}, "
                     f"floor {f0['spread_at_floor']:.1%} -> {f1['spread_at_floor']:.1%}, "
                     f"impact {f0['impact_exponent']:.3f} -> {f1['impact_exponent']:.3f}, "
                     f"H {f0['hurst']:.3f} -> {f1['hurst']:.3f}",
         "held": (f1["spread_mean"] < 0.0198 and f1["spread_at_floor"] > 0.45
                  and abs(f1["impact_exponent"] - 0.944) < 0.05
                  and f1["impact_exponent"] < 1.0
                  and abs(f1["hurst"] - 0.339) < 0.05 and f1["hurst"] < 0.5)},
        {"claim": "the hump comes back: largest level over 20,000 shares, over "
                  "5,000 live orders, and the largest level one to three ticks out",
         "measured": f"hump {f0['hump']:,} (level {f0['hump_level']}) -> "
                     f"{f1['hump']:,} (level {f1['hump_level']}), live orders "
                     f"{f0['live_orders']:,} -> {f1['live_orders']:,}",
         "held": (f1["hump"] > 20_000 and f1["live_orders"] > 5_000
                  and 1 <= f1["hump_level"] <= 3)},
        {"claim": "section 9's uniform cell rerun clean: ratio 2-6 (from 24.3), "
                  "20,000+ melt 10-20% (from 4.9%)",
         "measured": f"ratio {uni_ratio if uni_ratio is None else round(uni_ratio, 2)}, "
                     f"melt {uni_melt:.1%}",
         "held": (uni_ratio is not None and 2.0 <= uni_ratio <= 6.0
                  and 0.10 <= uni_melt <= 0.20)},
    ]


def load_cell(rate, focus, replace):
    with open(f"{PARTS}/{cell_name(rate, focus, replace)}.json") as fh:
        d = json.load(fh)
    return [(MakerOutcome(**h), MakerOutcome(**m)) for h, m in d["pairs"]], d["flow"]


def report(seeds) -> None:
    rate = json.load(open(RATE_FILE))
    base = {"0.15_1.0 (s.9)": json.load(open(MELT_FILE))["short"]["buckets"],
            "0.15_0.3 (s.10)": json.load(open(FOCUS_FILE))["focused"]["0.3"]["short"]["buckets"],
            "0.45_0.3 (s.11)": rate["cells"]["0.45_0.3"]["buckets"]}
    base_flow = {k: rate["flow"][k.split()[0]] for k in base}

    # section 11's clean cell, once more through the cached warm-up: it has
    # to be the saved table to the digit before anything else is read
    check = melt_buckets(paired_melt(pads=PADS, seeds=seeds, horizon=HORIZON,
                                     cancel_focus=FOCUS, p_cancel=0.15,
                                     clean_stale=True))
    saved = rate["cells"]["0.15_0.3_clean"]["buckets"]
    print(f"section 11's clean cell reproduces: {check == saved}")
    assert check == saved

    cells = {cell_name(0.15, FOCUS, 0.0): saved}
    flows = {cell_name(0.15, FOCUS, 0.0): rate["flow"]["0.15_0.3_clean"]}
    for c in CELLS:
        pairs, flow = load_cell(*c)
        cells[cell_name(*c)] = melt_buckets(pairs)
        flows[cell_name(*c)] = flow
    fact = json.load(open(f"{PARTS}/facts.json"))

    for name, rows in cells.items():
        print(f"\ncell (rate, focus, re-post share) = {name}")
        print_buckets(rows, HORIZON)

    names = [*base, *cells]
    tables = [*base.values(), *cells.values()]
    fl = {**base_flow, **flows}
    print(f"\n{'':>22}" + "".join(f"{n:>22}" for n in names))
    for lo in (5_000, 20_000):
        print(f"{f'{lo:,}+ melt':>22}"
              + "".join(f"{row(t, lo)['cancelled_share']:>22.1%}" for t in tables))
        print(f"{'   fills held / melt':>22}"
              + "".join(f"{row(t, lo)['held_fill_rate']:>13.0%}/{row(t, lo)['melt_fill_rate']:<8.0%}"
                        for t in tables))
    print(f"{'traded : cancelled':>22}"
          + "".join(f"{(deep_ratio(t) or float('nan')):>22.2f}" for t in tables))
    for key in ("spread_ticks", "live_orders", "touch_depth", "orders_at_touch",
                "replaced_share"):
        print(f"{key:>22}" + "".join(f"{fl[n].get(key, float('nan')):>22,.2f}" for n in names))

    print("\nStylized facts, 50,000 events, seed 7, clean list, by re-post share")
    for key in ("n_trades", "replaced_share", "spread_mean", "spread_at_floor",
                "touch_depth", "hump", "hump_level", "impact_exponent", "hurst",
                "live_orders"):
        print(f"{key:>22}" + "".join(f"{fact[str(r)][key]:>14,.4f}" for r in REPLACES))
    for r in REPLACES:
        print(f"{f'H seeds 1-5, r={r}':>22} {[round(h, 2) for h in fact[str(r)]['hurst_seeds_1_5']]}")
    print("\ndepth, every cancel a re-post:")
    for k in range(8):
        b, a = fact["1.0"]["depth"]["buy"][k], fact["1.0"]["depth"]["sell"][k]
        print(f"  {k + 1}  {b[0]:.2f} {b[1]:>7,}   {a[0]:.2f} {a[1]:>7,}")

    verdicts = replace_verdicts(cells, base, fact)
    print("\nPredictions, scored:")
    for v in verdicts:
        print(f"  [{'held' if v['held'] else 'FAILED'}] {v['claim']}\n"
              f"         measured: {v['measured']}")

    with open(OUT, "w") as fh:
        json.dump({"focus": FOCUS, "replaces": list(REPLACES), "n_seeds": len(seeds),
                   "horizon": HORIZON, "clean_stale": True,
                   "base_from": [MELT_FILE, FOCUS_FILE, RATE_FILE],
                   "section_11_clean_cell_reproduced": check == saved,
                   "cells": {n: {"horizon": HORIZON, "buckets": t} for n, t in cells.items()},
                   "flow": flows, "facts": fact,
                   "ratio_by_cell": {n: deep_ratio(t) for n, t in cells.items()},
                   "verdicts": verdicts}, fh, indent=2)
    print(f"\nwrote {OUT}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", required=True, choices=["grid", "facts", "report"])
    parser.add_argument("--cell", help="one of " + ", ".join(cell_name(*c) for c in CELLS))
    parser.add_argument("--quick", action="store_true",
                        help="12 seeds instead of 45; a smoke test, not a result")
    args = parser.parse_args()
    seeds = range(12) if args.quick else range(45)
    os.makedirs(PARTS, exist_ok=True)

    if args.part == "grid":
        cell = next(c for c in CELLS if cell_name(*c) == args.cell)
        out = run_cell(*cell, seeds)
        json.dump(out, open(f"{PARTS}/{args.cell}.json", "w"))
        print(f"{args.cell}: {len(out['pairs'])} pairs, flow {out['flow']}")
    elif args.part == "facts":
        out = {str(r): facts(r) for r in REPLACES}
        json.dump(out, open(f"{PARTS}/facts.json", "w"), indent=2)
        for k in ("spread_mean", "spread_at_floor", "hump", "hump_level",
                  "impact_exponent", "hurst", "live_orders"):
            print(k, [out[str(r)][k] for r in REPLACES])
    else:
        report(seeds)


if __name__ == "__main__":
    main()
