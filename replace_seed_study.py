"""Three times the seeds on the 0.15 column's dip, and the 0.30 cells split by the spread they were placed into.

Usage:  python replace_seed_study.py --part all              # 9 jobs on 2 cores, then the report
        python replace_seed_study.py --part grid --cell 0.15_r0.75 --seeds 45:90
        python replace_seed_study.py --part report

Section 13 closed by naming two things it had not run. The first is a
cell it could not read: the held fill rate from 5,000-20,000 back at a
cancel share of 0.15 went 40%, 52%, 65%, 55%, 74% with the re-post share,
and the ten-point drop at 0.75 was on 54 and 62 pairs from 45 seeds, where
one binomial standard error on a rate near 60% is six points. This reruns
the two 0.15 cells at re-post shares of 0.50 and 0.75 with 135 seeds -
section 13's 45 and 90 new ones - everything else as in its grid: five
pads, 1,000 events, focus 0.3, clean list, held against melting. The first
45 seeds are section 13's cells and must come out to the digit; the 90 new
seeds are a sample section 13 never saw, and are reported on their own.

The second is a sweep that holds the spread fixed across the re-post dial,
so the spread's effect on the held column and the pads' effect on the
ratio come apart. simulate() has no knob for that: the spread is whatever
the flow makes of the arrival, market and cancel rates, and there is no
rate of passive arrivals to turn up against the removals. The honest
version is to condition. Every pair in section 13's grid was placed at the
best bid of a warm book, and MakerOutcome keeps that price and the mid at
entry, so the spread the order was placed into is 2 * (mid - price), in
ticks, without a change to the simulator. This reruns the three 0.30 cells
at shares of 0.25, 0.50 and 0.75 with section 13's 45 seeds (its per-pair
outcomes were not kept), checks the buckets against its file, and splits
each cell's pairs by the entry spread: two ticks or under against over
two. Within a spread bucket only the re-post share varies. One caveat is
built in: the spread at entry is the warm book's, so the five pads of one
seed share a bucket, and the bucket's seeds are the sample, not its pairs.
Nothing about simulate() changes, and no saved section's numbers move.

Predictions, written before anything ran (seed_verdicts scores them):

  1. The dip is noise. On all 135 seeds the held fill rate from 5,000-
     20,000 back at a share of 0.75 is no more than three points under the
     0.50 cell's, and on the 90 new seeds alone the 0.75 cell is at 60% or
     over.
  2. Both cells land between 55% and 72% held on 135 seeds, and in each
     the melting side is within eight points of the held side: at 0.15 the
     re-posts close the spread and the melt is worth little to the order
     behind it (section 13 had the gap at +5.6 and +1.6 points).
  3. The 5,000-20,000 bucket holds 150 to 190 pairs in each cell, the
     binomial standard error on each fill rate is under four points, the
     difference's under 5.5, and the measured difference is under 1.5 of
     its standard errors in size.
  4. The conditioning is possible: every (share, spread bucket) cell at
     0.30 holds at least eight seeds. The share of seeds placed into a
     spread of two ticks or under rises with the re-post share, under 40%
     at 0.25 and over 60% at 0.75, since the mean warm spread goes 4.0,
     2.5, 1.7 ticks.
  5. The spread is the held column. Within each bucket the held fill rate
     from 1,000-20,000 back still rises from 0.25 to 0.75, but by under
     half the unconditioned rise over the same pairs; and at every share
     the narrow bucket's held fill rate is at least 15 points over the
     wide bucket's.
  6. The pads are the ratio. Within each bucket the traded-to-cancelled
     ratio over the 1,000-20,000 pairs is lowest at the half share, and at
     every share the wide bucket's ratio is under the narrow bucket's,
     because a re-posted pad can only step in front of the queue when the
     spread has room.
"""

import argparse
import json
import math
import os
from dataclasses import asdict

from cancel_replace_study import FOCUS
from exchange.queue_position import MakerOutcome, paired_melt, melt_buckets
from exchange.simulator import TICK
from queue_study import HORIZON, PADS
from replace_share_study import OUTFILE as SECTION_13, cell_name, row

RERUN_RATE = 0.15
RERUN_SHARES = (0.5, 0.75)
N_SEEDS = 135
CHUNK = 45                               # section 13's seeds are the first chunk
COND_RATE = 0.30
COND_SHARES = (0.25, 0.5, 0.75)
COND_SEEDS = 45
SPREAD_CUT = 2                           # ticks; at or under is "narrow"
DEEP = (5_000, 20_000)                   # section 10's ratio bucket
COND_RANGE = (1_000, 20_000)             # where the queue is a queue and most of it fills
PARTS = "results/replace_seed_parts"
OUTFILE = "results/replace_seed.json"

JOBS = ([(RERUN_RATE, s, (a, a + CHUNK)) for s in RERUN_SHARES
         for a in range(0, N_SEEDS, CHUNK)]
        + [(COND_RATE, s, (0, COND_SEEDS)) for s in COND_SHARES])


def part_name(rate, share, seeds) -> str:
    return f"{cell_name(rate, share)}_s{seeds[0]}-{seeds[1]}"


def run_cell(rate, share, seeds) -> list[dict]:
    """One seed at a time, so each pair carries the seed that made it; the
    warm book is built once per seed inside paired_melt either way."""
    out = []
    for seed in range(*seeds):
        for h, m in paired_melt(pads=PADS, seeds=[seed], horizon=HORIZON,
                                cancel_focus=FOCUS, p_cancel=rate,
                                clean_stale=True, p_replace=share):
            out.append({"seed": seed, "held": asdict(h), "melt": asdict(m)})
    return out


def entry_spread_ticks(outcome: MakerOutcome) -> int:
    """The spread the order was placed into. It joined the best bid, so the
    mid at entry is half a spread above its price."""
    return int(round(2 * (outcome.mid_at_entry - outcome.price) / TICK))


def binomial_se(p: float, n: int) -> float:
    return math.sqrt(p * (1 - p) / n) if n else float("nan")


def summarize(pairs, lo=DEEP[0], hi=DEEP[1]) -> dict:
    """Fill rates with their standard errors, and the melting queue's split,
    over the pairs whose shares ahead were in [lo, hi)."""
    group = [(h, m) for h, m in pairs if lo <= h.ahead < hi]
    n = len(group)
    if n == 0:
        return {"lo": lo, "hi": hi, "n": 0}
    held = sum(1 for h, _ in group if h.filled) / n
    melt = sum(1 for _, m in group if m.filled) / n
    ahead = sum(m.ahead for _, m in group)
    traded = sum(m.traded_ahead for _, m in group) / ahead
    cancelled = sum(m.cancelled_ahead for _, m in group) / ahead
    return {"lo": lo, "hi": hi, "n": n,
            "held_fill_rate": held, "held_se": binomial_se(held, n),
            "melt_fill_rate": melt, "melt_se": binomial_se(melt, n),
            "traded_share": traded, "cancelled_share": cancelled,
            "ratio": traded / cancelled if cancelled else None}


def difference(a: dict, b: dict, key="held_fill_rate") -> dict:
    """a minus b, with the two cells taken as independent samples."""
    se_key = key.replace("_fill_rate", "_se")
    se = math.sqrt(a[se_key] ** 2 + b[se_key] ** 2)
    d = a[key] - b[key]
    return {"diff": d, "se": se, "z": d / se if se else float("nan")}


def condition_by_spread(tagged, cut=SPREAD_CUT, lo=COND_RANGE[0],
                        hi=COND_RANGE[1]) -> dict:
    """Split (seed, held, melt) triples by the spread at entry and summarize
    each side. The spread is the warm book's, so it is a property of the
    seed, and the seed counts are reported beside the pair counts."""
    out = {}
    for name, keep in (("narrow", lambda s: s <= cut), ("wide", lambda s: s > cut)):
        side = [(seed, h, m) for seed, h, m in tagged if keep(entry_spread_ticks(h))]
        summary = summarize([(h, m) for _, h, m in side], lo, hi)
        summary["seeds"] = len({seed for seed, _, _ in side})
        summary["pairs_all_depths"] = len(side)
        out[name] = summary
    out["all"] = summarize([(h, m) for _, h, m in tagged], lo, hi)
    out["all"]["seeds"] = len({seed for seed, _, _ in tagged})
    return out


def seed_verdicts(rerun: dict, cond: dict) -> list[dict]:
    """Score the docstring's predictions.

    rerun[share] has 'all', 'first' and 'new' summaries of the 5,000-20,000
    bucket; cond[share] has 'narrow', 'wide' and 'all' summaries of the
    1,000-20,000 pairs at 0.30.
    """
    a, b = rerun[0.75]["all"], rerun[0.5]["all"]
    d = difference(a, b)
    new75 = rerun[0.75]["new"]["held_fill_rate"]
    gaps = {s: rerun[s]["all"]["melt_fill_rate"] - rerun[s]["all"]["held_fill_rate"]
            for s in RERUN_SHARES}
    ses = [rerun[s]["all"][k] for s in RERUN_SHARES for k in ("held_se", "melt_se")]
    ns = [rerun[s]["all"]["n"] for s in RERUN_SHARES]

    seeds = {s: {k: cond[s][k]["seeds"] for k in ("narrow", "wide")} for s in COND_SHARES}
    narrow_share = {s: seeds[s]["narrow"] / max(cond[s]["all"]["seeds"], 1)
                    for s in COND_SHARES}
    held = {k: [cond[s][k].get("held_fill_rate") for s in COND_SHARES]
            for k in ("narrow", "wide", "all")}
    ratio = {k: [cond[s][k].get("ratio") for s in COND_SHARES]
             for k in ("narrow", "wide")}
    rise = {k: (held[k][-1] - held[k][0]) if None not in held[k] else None
            for k in held}
    bucket_gap = [(held["narrow"][i] - held["wide"][i])
                  if held["narrow"][i] is not None and held["wide"][i] is not None
                  else None for i in range(len(COND_SHARES))]
    pct = lambda xs: [None if x is None else f"{x:.1%}" for x in xs]
    rnd = lambda xs: [None if x is None else round(x, 2) for x in xs]
    return [
        {"claim": "the dip is noise: on 135 seeds the 0.75 held fill rate from "
                  "5,000 back is within three points under the 0.50 cell's, and "
                  "the 90 new seeds put 0.75 at 60% or over",
         "measured": f"0.50 {b['held_fill_rate']:.1%}, 0.75 {a['held_fill_rate']:.1%}, "
                     f"difference {d['diff']:+.1%}; new seeds at 0.75: {new75:.1%}",
         "held": d["diff"] >= -0.03 and new75 >= 0.60},
        {"claim": "both cells between 55% and 72% held, and the melting side "
                  "within eight points of the held side in each",
         "measured": f"held {pct([b['held_fill_rate'], a['held_fill_rate']])}; "
                     f"melt minus held {pct([gaps[s] for s in RERUN_SHARES])}",
         "held": (all(0.55 <= rerun[s]["all"]["held_fill_rate"] <= 0.72 for s in RERUN_SHARES)
                  and all(abs(g) <= 0.08 for g in gaps.values()))},
        {"claim": "150-190 pairs per cell, fill-rate SE under four points, "
                  "difference SE under 5.5, and the difference under 1.5 SE",
         "measured": f"n {ns}; SEs {pct(ses)}; difference SE {d['se']:.1%}, "
                     f"z {d['z']:+.2f}",
         "held": (all(150 <= n <= 190 for n in ns) and max(ses) < 0.04
                  and d["se"] < 0.055 and abs(d["z"]) < 1.5)},
        {"claim": "every (share, bucket) cell at 0.30 holds at least eight seeds; "
                  "the narrow share of seeds rises with the re-post share, under "
                  "40% at 0.25 and over 60% at 0.75",
         "measured": f"seeds {seeds}; narrow share {pct([narrow_share[s] for s in COND_SHARES])}",
         "held": (all(v >= 8 for s in COND_SHARES for v in seeds[s].values())
                  and narrow_share[0.25] < 0.40 < 0.60 < narrow_share[0.75]
                  and narrow_share[0.25] <= narrow_share[0.5] <= narrow_share[0.75])},
        {"claim": "within each bucket the held fill rate from 1,000-20,000 back "
                  "rises from 0.25 to 0.75 by under half the unconditioned rise, "
                  "and the narrow bucket is at least 15 points over the wide one "
                  "at every share",
         "measured": f"held narrow {pct(held['narrow'])}, wide {pct(held['wide'])}, "
                     f"all {pct(held['all'])}; rises {pct([rise['narrow'], rise['wide'], rise['all']])}",
         "held": (None not in rise.values()
                  and 0 < rise["narrow"] < 0.5 * rise["all"]
                  and 0 < rise["wide"] < 0.5 * rise["all"]
                  and all(g is not None and g >= 0.15 for g in bucket_gap))},
        {"claim": "within each bucket the ratio over 1,000-20,000 is lowest at "
                  "the half share, and the wide bucket's is under the narrow "
                  "bucket's at every share",
         "measured": f"ratio narrow {rnd(ratio['narrow'])}, wide {rnd(ratio['wide'])}",
         "held": (all(None not in ratio[k] for k in ratio)
                  and all(ratio[k][1] < min(ratio[k][0], ratio[k][2]) for k in ratio)
                  and all(w < n for n, w in zip(ratio["narrow"], ratio["wide"])))},
    ]


def load_part(rate, share, seeds):
    with open(f"{PARTS}/{part_name(rate, share, seeds)}.json") as fh:
        d = json.load(fh)
    return [(p["seed"], MakerOutcome(**p["held"]), MakerOutcome(**p["melt"])) for p in d]


def run_job(job) -> str:
    rate, share, seeds = job
    out = run_cell(rate, share, seeds)
    os.makedirs(PARTS, exist_ok=True)
    name = part_name(rate, share, seeds)
    json.dump(out, open(f"{PARTS}/{name}.json", "w"))
    return f"{name}: {len(out)} pairs"


def report() -> None:
    s13 = json.load(open(SECTION_13))

    # (a) the two 0.15 cells at 135 seeds
    rerun, checks = {}, {}
    for s in RERUN_SHARES:
        chunks = [load_part(RERUN_RATE, s, (a, a + CHUNK)) for a in range(0, N_SEEDS, CHUNK)]
        first = [(h, m) for _, h, m in chunks[0]]
        new = [(h, m) for c in chunks[1:] for _, h, m in c]
        saved = s13["cells"][cell_name(RERUN_RATE, s)]
        checks[cell_name(RERUN_RATE, s)] = melt_buckets(first) == saved
        rerun[s] = {"all": summarize(first + new), "first": summarize(first),
                    "new": summarize(new), "buckets": melt_buckets(first + new)}
    diff = difference(rerun[0.75]["all"], rerun[0.5]["all"])
    diff_melt = difference(rerun[0.75]["all"], rerun[0.5]["all"], key="melt_fill_rate")

    # (b) the 0.30 cells split by the spread at entry
    cond, spreads = {}, {}
    for s in COND_SHARES:
        tagged = load_part(COND_RATE, s, (0, COND_SEEDS))
        saved = s13["cells"][cell_name(COND_RATE, s)]
        checks[cell_name(COND_RATE, s)] = melt_buckets([(h, m) for _, h, m in tagged]) == saved
        cond[s] = condition_by_spread(tagged)
        cond[s]["deep"] = condition_by_spread(tagged, lo=DEEP[0], hi=DEEP[1])
        by_seed = {seed: entry_spread_ticks(h) for seed, h, _ in tagged}
        spreads[s] = sorted(by_seed.values())

    print("reproduction of section 13's cells, to the digit:")
    for k, ok in checks.items():
        print(f"  {k:>10}  {'identical' if ok else 'DIFFERS'}")

    print(f"\n(a) cancel share {RERUN_RATE}, {DEEP[0]:,}-{DEEP[1]:,} shares back")
    print(f"{'':>14}{'n':>6}{'held':>10}{'se':>7}{'melt':>10}{'se':>7}{'ratio':>8}")
    for s in RERUN_SHARES:
        for k, label in (("first", "s.13 seeds"), ("new", "90 new"), ("all", "135")):
            r = rerun[s][k]
            print(f"{f'{s} {label}':>14}{r['n']:>6}{r['held_fill_rate']:>10.1%}{r['held_se']:>7.1%}"
                  f"{r['melt_fill_rate']:>10.1%}{r['melt_se']:>7.1%}{(r['ratio'] or float('nan')):>8.2f}")
    print(f"0.75 minus 0.50, held: {diff['diff']:+.1%} (se {diff['se']:.1%}, z {diff['z']:+.2f}); "
          f"melt: {diff_melt['diff']:+.1%} (se {diff_melt['se']:.1%}, z {diff_melt['z']:+.2f})")

    print(f"\n(b) cancel share {COND_RATE}, pairs {COND_RANGE[0]:,}-{COND_RANGE[1]:,} back, "
          f"split by the spread at entry (narrow is <= {SPREAD_CUT} ticks)")
    print(f"{'':>14}{'seeds':>6}{'n':>5}{'held':>10}{'se':>7}{'melt':>10}{'se':>7}{'traded':>8}{'cancel':>8}{'ratio':>7}")
    for s in COND_SHARES:
        for k in ("narrow", "wide", "all"):
            r = cond[s][k]
            if r["n"] == 0:
                print(f"{f'{s} {k}':>14}{r['seeds']:>6}{0:>5}")
                continue
            print(f"{f'{s} {k}':>14}{r['seeds']:>6}{r['n']:>5}{r['held_fill_rate']:>10.1%}{r['held_se']:>7.1%}"
                  f"{r['melt_fill_rate']:>10.1%}{r['melt_se']:>7.1%}{r['traded_share']:>8.1%}"
                  f"{r['cancelled_share']:>8.1%}{(r['ratio'] or float('nan')):>7.2f}")
        print(f"{'spreads at entry':>14}: {spreads[s]}")

    verdicts = seed_verdicts(rerun, cond)
    print("\nPredictions, scored:")
    for v in verdicts:
        print(f"  [{'held' if v['held'] else 'FAILED'}] {v['claim']}\n"
              f"         measured: {v['measured']}")

    with open(OUTFILE, "w") as fh:
        json.dump({"focus": FOCUS, "horizon": HORIZON, "clean_stale": True,
                   "section_13": SECTION_13, "reproduced": checks,
                   "rerun": {"rate": RERUN_RATE, "shares": list(RERUN_SHARES),
                             "seeds": N_SEEDS, "first_chunk": CHUNK, "bucket": list(DEEP),
                             "cells": {str(s): rerun[s] for s in RERUN_SHARES},
                             "diff_0.75_minus_0.5": {"held": diff, "melt": diff_melt}},
                   "conditioned": {"rate": COND_RATE, "shares": list(COND_SHARES),
                                   "seeds": COND_SEEDS, "spread_cut": SPREAD_CUT,
                                   "range": list(COND_RANGE), "deep_range": list(DEEP),
                                   "cells": {str(s): cond[s] for s in COND_SHARES},
                                   "entry_spreads_by_seed": {str(s): spreads[s] for s in COND_SHARES}},
                   "verdicts": verdicts}, fh, indent=2)
    print(f"\nwrote {OUTFILE}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", required=True, choices=["all", "grid", "report"])
    parser.add_argument("--cell", help="one of " + ", ".join(sorted({cell_name(r, s) for r, s, _ in JOBS})))
    parser.add_argument("--seeds", default="0:45", help="a:b, seeds a to b-1")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    if args.part == "grid":
        a, b = (int(x) for x in args.seeds.split(":"))
        rate, share = next((r, s) for r, s, _ in JOBS if cell_name(r, s) == args.cell)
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
