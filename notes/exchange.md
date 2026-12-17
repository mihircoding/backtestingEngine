# Results

All 80 tests pass (`python -m pytest -q`). Numbers below are `python run_simulation.py`
(section 6 is `python latency_study.py`):
50,000 events, seed 7, book seeded with 5 levels of 100 shares either side of 100.00.

```
Trades executed : 35,128
Volume traded   : 1,850,207
Mid             : 100.00 -> 100.08  (range 99.94 - 100.15)
```

**Nothing below was programmed in.** The simulator specifies an event mix (60% limit, 25%
market, 15% cancel), a random side, and a random price offset. It never specifies a spread, a
depth profile, an impact function, or a price process. Everything that follows is a consequence
of price-time priority matching.

---

## 1. Spread

| | |
|---|---|
| mean | 0.0198 |
| median | 0.0200 |
| min | 0.0100 (one tick) |
| max | 0.1300 |
| share of time at the 1-tick minimum | **37.9%** |

The spread is an emergent equilibrium between two forces the simulator *does* specify: market
orders eat depth at the touch, and passive limit orders replace it. When consumption outruns
replacement the touch empties and the spread widens; when replacement wins, someone posts inside
and it collapses back to one tick.

This is worth sitting with, because it's the whole argument for building the null model. If you
had only ever seen the output you might reach for an explanation involving market makers
managing inventory risk and adverse selection. There are no market makers here. There is no
inventory. There is no information. A distribution of spreads with a hard floor at the tick and
a long right tail is what a matching engine does when you feed it noise.

## 2. Depth profile (final book)

| Level | Bid px | Bid qty | Ask px | Ask qty |
|---|---|---|---|---|
| 1 | 100.07 | 940 | 100.10 | 739 |
| 2 | 100.06 | 5,867 | 100.11 | 6,772 |
| 3 | 100.05 | 43,400 | 100.12 | 102,217 |
| 4 | 100.04 | 76,773 | 100.13 | 74,866 |
| 5 | 100.03 | 64,406 | 100.14 | 47,915 |
| 6 | 100.02 | 35,342 | 100.15 | 20,416 |
| 7 | 100.01 | 19,458 | 100.16 | 12,214 |
| 8 | 100.00 | 11,387 | 100.17 | 6,875 |

Depth is thin at the touch and hump-shaped a few ticks out. Real books have this shape too.

**But this is the least realistic output here, and the reason is instructive.** Zero-intelligence
agents never reprice. A real trader who posts three ticks away and watches the market leave
pulls the order and reposts; here it sits forever until a random cancel happens to select it.
So liquidity accumulates far from the mid at levels that would never survive in a real book —
100,000 shares three ticks out is not a market, it's an artifact of agents with no memory.

The honest summary: the *shape* is emergent, the *magnitude* is an artifact. Distinguishing
those two is the entire skill in reading a simulation.

*Section 11 found where most of the magnitude came from: the cancel stream was drawing two
thirds of its cancels on orders that had already traded. With the list kept clean the same
agents build the same shape at a thirtieth of the size.*

## 3. Price impact

| Market order size | Mean \|mid move\| | n |
|---|---|---|
| 1–50 | 0.000407 | 2,640 |
| 51–100 | 0.001099 | 3,321 |
| 101–150 | 0.001840 | 3,346 |
| 151–200 | 0.002573 | 3,284 |

Power-law fit: **impact ∝ size^0.95**.

Bigger orders move the price more — obviously — but **sublinearly**. Doubling the order size
costs less than double the impact. That concavity is one of the most robust empirical facts in
market microstructure, and it emerges here from nothing but walking a book with a hump-shaped
depth profile: the deeper you go, the more size sits at each successive level.

Real markets sit closer to **square-root impact** (exponent ≈ 0.5), which is much more concave
than 0.95. The gap is the depth profile again: real liquidity replenishes strategically after a
large trade, and real large orders are worked in slices rather than fired at once. The mechanism
producing concavity is the same; the strength of it depends on behavior this model doesn't have.

## 4. Is the mid a random walk?

Lag-1 autocorrelation of mid changes: **−0.0440**.

| Horizon k | var(mid₍t+k₎ − mid₍t₎) | Ratio to k=1 | Random walk would be |
|---|---|---|---|
| 1 | 0.000010 | 1.00 | 1.00 |
| 2 | 0.000019 | 1.91 | 2.00 |
| 4 | 0.000034 | 3.45 | 4.00 |
| 8 | 0.000057 | 5.77 | 8.00 |
| 16 | 0.000087 | 8.89 | 16.00 |
| 32 | 0.000128 | 13.00 | 32.00 |
| 64 | 0.000172 | 17.57 | 64.00 |
| 128 | 0.000220 | 22.46 | 128.00 |

Fitted scaling: **var ∝ k^0.64**, i.e. **Hurst exponent H = 0.32** against 0.50 for a true
random walk.

A random walk's variance grows linearly in the horizon — double the time, double the variance.
This doesn't. At k = 128 the variance is 22× the one-step variance, not 128×. Combined with the
negative lag-1 autocorrelation, the mid is **sub-diffusive: it mean-reverts at short horizons.**

Two mechanisms, both mechanical:

1. **Bid-ask bounce.** The mid ticks up when the best ask is consumed and down when the best bid
   is, and those events alternate roughly at random. That alternation is negative
   autocorrelation by construction.
2. **The restoring force of resting depth.** A market buy that lifts the touch leaves a *thinner*
   ask and a *fatter* bid behind it. The book is now asymmetric in a way that makes the next move
   more likely to go back down. Depth pushes back.

**This is the most useful result in the project, and it is a warning.** Real tick data shows the
same signature, and a naive reading says "the mid mean-reverts, therefore buy dips at the tick
level." But you cannot trade the mid — you buy at the ask and sell at the bid. The mean reversion
here is 0.001-ish per event against a mean spread of 0.0198. **The signal is roughly twenty
times smaller than the cost of acting on it.** Predictability and profitability are different
things, and short-horizon microstructure is where people most reliably confuse them.

It also means: if your alpha model finds mean reversion at the tick level, you have probably
rediscovered bid-ask bounce. Test against a zero-intelligence null before believing otherwise.

---

## Correctness

The matching rules are tested as scenarios rather than as functions — `tests/test_orderbook.py`
reads as the specification:

- Marketable limit orders fill at the **maker's** price, not the taker's limit.
- FIFO within a price level: two 100-share sells at 101.00, a 150-share buy arrives, and the
  fills are 100 from the first and 50 from the second, in that order.
- Price priority beats time priority across levels: a better ask that arrives *later* still
  fills first.
- Partial fill remainder rests as the new best on the opposite side.
- Matching stops when the price no longer crosses — a 300-share buy at 100.00 against asks at
  100.00 and 102.00 fills 100 and rests 200.
- Cancels preserve the queue position of everything else at the level.
- A filled order cannot be cancelled.

## 5. What it costs to run

Everything above is about what the book *produces*. This is about what it costs, which is the
other half of the reason exchanges are interesting: a matching engine is a latency-sensitive
piece of infrastructure before it is a source of stylized facts.

`benchmark.py` sweeps book depth and times two implementations in the same process — the
current one, and `ScanBook`, which overrides exactly one method to restore the previous
`max(bids)` / `min(asks)` lookup. Everything else is shared, so any difference is attributable
to best-price lookup alone.

| levels | scan (ev/s) | heap (ev/s) |
|---|---|---|
| 10 | 73,727 | 80,720 |
| 50 | 68,411 | 81,856 |
| 100 | 62,227 | 79,588 |
| 500 | 30,576 | 82,596 |
| 1,000 | 17,492 | 79,948 |

Scanning the price dict costs 4.2x throughput going from 10 to 1,000 levels. The current book
costs nothing measurable over the same range — 80,720 against 79,948, which is inside the noise.
In isolation the lookup itself is 29x faster at 1,000 levels (8,669ns → 302ns).

That right-hand column used to fall off too, by 2.2x across the same sweep. What was left after
the heaps fixed best-price lookup was cancellation, and this is the section where it got found.

### The cancel tail, and what fixed it

Per-operation latency at 500 levels, microseconds, as it stood before:

| operation | n | p50 | p99 | max |
|---|---|---|---|---|
| add | 12,063 | 4.22 | 15.49 | 157.15 |
| cancel | 4,946 | 1.94 | **170.38** | 469.48 |
| market | 2,991 | 13.44 | 43.92 | 704.00 |

Cancel was the fastest median operation in the book and had by far the worst tail — an 88x
p50-to-p99 gap. The cause is one line: `cancel()` found the order in O(1) through `_by_id` and
then called `deque.remove()`, which is O(orders resting at that price level). Cancelling at the
front of a queue was instant; cancelling at the back of a deep one walked the whole queue. The
caller neither chose their queue position nor can see it, so the same API call cost 2μs or 170μs
depending on something invisible — and in real equity flow, well over 90% of orders are cancelled
rather than filled, so this was the hot path wearing the worst distribution.

The fix is the same idea the heaps already used: **don't delete, tombstone**. `cancel()` flags
the order inactive, drops its id, decrements the level's live-order count, and returns. The
order stays physically in its deque until the matching loop reaches it and throws it away, which
is the one moment the work was unavoidable anyway. Per-level live counts (`_bid_live` /
`_ask_live`) are what keep this honest: when the last live order at a price goes, the price key
is deleted in O(1) — so `best_bid()`, `depth()` and the heaps never see a level that nobody is
quoting, and the dropped deque takes its tombstones with it.

Same flow, both implementations timed in the same process (`EagerCancelBook` restores the old
`deque.remove()` and overrides nothing else):

| cancel() | p50 | p99 | max | p99/p50 |
|---|---|---|---|---|
| eager (splice the deque) | 2.09 | 79.62 | 131.81 | 38x |
| lazy (tombstone) | **0.89** | **3.21** | **43.62** | **4x** |

The median halves, which was not the point. The 99th percentile falls by 25x and the ratio
between them goes from 38x to 4x, which was. A matching engine is judged on its tail: a venue
whose cancels are usually fast and occasionally 80μs is a venue that occasionally fails to pull
a quote in time, and the times it fails are exactly the busy ones.

The cost is memory, and rather than assert it stays bounded the benchmark counts it: after
20,000 events at 500 levels the book is holding **1,787 tombstones against 4,065 live orders**,
worst single level 368. They are freed two ways — the matching loop discards them as it passes,
and an emptied level drops its whole deque at once.

`tests/test_lazy_cancel.py` runs the lazy book and the eager one through identical random flow
and compares every trade and both quotes after every event, because an optimization that changes
an answer is not an optimization.

These are single-run numbers from CPython on a shared VM and they wobble 10-20% between runs.
The shape of the curves is the result; the absolute figures are not.

## 6. What being slow costs, in ticks

The list of things this project doesn't model has always started with latency, with the note
that its absence means nothing here touches the actual subject of low-latency trading. That is
now `src/latency.py` and `python latency_study.py`.

The model rests on one fact about a matching engine: **it does not know when you decided.** It
knows when your packet arrived, and it serves arrivals in order. `MessageBus` is a priority queue
keyed by (arrival, sequence), where arrival is submission time plus a per-participant latency
draw — a hard floor plus an exponential tail, because a symmetric distribution would imply
messages arriving faster than physics allows. The sequence number breaks ties, which is not a
detail: ordering a tie by submission time would hand it to whoever decided first, which is
exactly the advantage latency is supposed to take away.

The experiment is the smallest one containing the real effect. Two market makers quote 100
shares one tick either side of fair value. Identical logic, identical information, identical
size — the only difference between them is how long their messages take to reach the book. Fair
value jumps three ticks 25% of the time; informed flow reacts to the jump in 50µs; uninformed
flow arrives at random. Every fill is marked against fair value immediately afterwards, so one
tick per share means the full quoted edge was captured and nothing was lost to information.

The fast maker is fixed at 10µs. Only the slow one moves.

```
fast maker (10us)
 slow maker | quoted vol  toxic%  passive  took vol  taking     net      total
       10us |    362,766   34.0%    0.779    24,906   1.966   0.855    331,455
       25us |    456,710   21.1%    1.000    72,835   1.991   1.136    601,827
       50us |    451,833   21.3%    1.000    77,671   1.990   1.145    606,482
      100us |    445,532   21.6%    0.999    78,221   1.990   1.147    600,977
      250us |    423,473   22.7%    0.997    79,828   1.993   1.155    581,085
     1000us |    311,305   31.1%    0.983    89,023   1.993   1.207    483,365

slow maker
 slow maker | quoted vol  toxic%  passive  took vol  taking     net      total
       10us |    359,007   33.8%    0.793    26,799   2.005   0.878    338,578
       25us |    283,433   59.7%    0.234         0   0.000   0.234     66,427
       50us |    251,190   30.9%    0.082         0   0.000   0.082     20,579
      100us |    256,869   30.5%    0.102         0   0.000   0.102     26,171
      250us |    276,415   28.9%    0.186         0   0.000   0.186     51,281
     1000us |    373,766   23.8%    0.475       491  -0.754   0.473    176,982
```

`passive` is P&L per share on the maker's own resting quotes; `taking` is P&L per share where it
was the aggressor; `total` is the run's whole P&L in ticks.

**Fifteen microseconds is worth 80% of the business.** The first row is the control: identical
latency, and the two makers split the run almost exactly, 331,455 ticks against 338,578. Move one
of them from 10µs to 25µs and the split becomes 601,827 against 66,427. Nothing else changed —
same flow, same seed, same quoting logic, same size. At 50µs the slow maker keeps 20,579 ticks,
6% of what it earned at parity.

**And the total barely moves.** 670,033 ticks at parity, 668,254 at a 15µs gap. Latency does not
create value here; it decides who collects value that the flow was going to pay either way. That
is the cleanest statement this project can make about why firms spend money on microwave towers,
and it comes out of the accounting rather than from an argument.

**The slow maker does not trade less. It trades worse.** At 25µs it still fills 283,433 shares on
its own quotes — 79% of what it filled on them at parity — and earns 0.234 ticks on each instead of 0.793.
Look at the `toxic%` column on that row: 59.7% of what it traded came from informed flow, against
21.1% for the fast maker on the same run. It is not being excluded from the market. It is being
selected into the half of the market that costs money. A maker looking only at fill rates would
see a healthy business.

**The fast maker's second income stream is the interesting one.** Its `passive` number is 1.000 —
a perfect score, never adversely selected at all, because its cancel always beats the informed
order. But look at `took vol`: 72,835 shares where it was the aggressor, at 1.991 ticks each. Its
own requote is what takes them. After a three-tick jump down, the new ask it posts sits *below*
where the competition's stale bid still is, so posting it crosses. That is latency arbitrage, and
it was not written into the maker's logic — the maker only knows how to cancel and re-post around
fair value. It falls out of being first.

**Why the slow maker's curve flattens and then turns up, and why that isn't good news.** From
25µs onward it is already slower than the pick-off, and being slower still does not make the
pick-off worse: the loss per jump is capped at the size it quoted. Past that point the variation
in the column is not about toxicity at all, it is about queue position for ordinary flow — and at
1000µs the maker is quoting around a fair value a full round stale, which is a different problem
(uncompetitive rather than picked off) that this model's once-per-round value updates do not
represent well. The monotone part of the story is 10µs to 50µs. The tail of the sweep is in the
table because leaving it out would be a nicer chart and a worse result.

### 6b. The venue's fees, which are a fifth of the edge

Everything above trades for free. No exchange does. On US equity venues the maker-taker schedule
pays for a resting fill and charges for taking, and at a top tier that is roughly +$0.0020 and
−$0.0030 a share. The makers here quote one tick — one cent — either side of fair value, so the
rebate is **a fifth of the entire edge they are working with**, and the study is not describing
the business until it is charged. `src/fees.py` charges it, at three schedules: no fees, maker-taker,
and an inverted venue (−$0.0010 maker, +$0.0002 taker) of the kind that pays for aggressive flow.

Whole-run P&L in ticks, trading plus fees:

```
 slow maker |                no fees            maker-taker               inverted
            |       fast        slow       fast        slow       fast        slow
       10us |    331,455     338,578    396,536     402,340    295,676     303,213
       25us |    601,827      66,427    671,318     123,113    557,613      38,083
       50us |    606,482      20,579    673,547      70,817    562,852      -4,540
      100us |    600,977      26,171    666,617      77,545    557,988         484
      250us |    581,085      51,281    641,831     106,564    540,334      23,639
     1000us |    483,365     176,982    518,919     251,588    454,015     139,615
```

**The rebate does not change who wins, and it changes whether the loser has a business.** The fast
maker's advantage at 50µs is the same 30x with fees as without — fees are per share, and both
makers do similar volume, so the subsidy lands on both of them. But the slow maker at 50µs earns
20,579 ticks of trading P&L on 251,190 shares quoted, which is **$0.0008 a share**. A maker-taker
venue paying $0.0020 nearly quadruples that. An inverted venue charging $0.0010 takes more than the
strategy makes, and the run goes negative — the single negative cell in the table.

That number has a name here: `breakeven_maker_rate()` solves for the maker rate at which a run nets
to exactly zero.

```
 slow maker |                         fast |                         slow
            |   trading P&L     break-even |   trading P&L     break-even
       10us |       331,455       -0.0089$ |       338,578       -0.0092$
       25us |       601,827       -0.0127$ |        66,427       -0.0023$
       50us |       606,482       -0.0129$ |        20,579       -0.0008$
      100us |       600,977       -0.0130$ |        26,171       -0.0010$
      250us |       581,085       -0.0132$ |        51,281       -0.0019$
     1000us |       483,365       -0.0147$ |       176,982       -0.0047$
```

Negative means it can afford to *pay* the venue that much per share. The fast maker can pay well
over a cent; the 50µs maker can pay eight hundredths of a cent, which is less than an inverted
venue charges. **Latency and venue choice are the same decision.** A slow maker belongs where
quoting is subsidised; the fast one is indifferent, which is why it can afford to quote where the
aggressive flow is.

Two caveats worth stating. Rate cards are tiered by monthly volume and run to several pages —
these are top-line numbers, not a quote. And a real maker facing an inverted venue's fee would
widen its quote rather than keep paying, which this study's fixed one-tick edge does not let it do.

### What this does not model

- **One-way latency, applied once.** No gateway queueing, no serialization delay that grows with
  message size, no matching-engine processing time, and no separate market-data latency — the
  makers here see the jump instantly and only their *outbound* messages are delayed. Real
  co-location is bought mostly to see faster, and that half is missing.
- **The makers are stationary.** No inventory skew, no spread widening when toxicity rises, no
  pulling out of the market entirely. A real slow maker's response to this table would be to
  quote wider, and quoting wider is how it survives — which means the 50µs row, where it keeps 6%
  of its parity P&L, is what happens to a maker that refuses to adapt, not a law.
- **Fair value is exogenous and public.** Both makers see the same jump at the same instant, which
  is deliberate: it isolates latency from information. In a real market the fast participant
  usually has both.

## 7. The auction, where the rules are different

Sections 1-6 all happen in the continuous book: orders arrive one at a time, every trade has its
own price, priority is price then time. The opening and closing crosses run on none of that, and
they are where a large share of real volume trades. `src/auction.py` is the mechanism;
`auction_study.py` is what it costs.

In an auction nothing trades while orders accumulate, then the book is crossed once. Every
execution prints at the **same** price, and that price is chosen by maximising executable volume
rather than by anyone's quote. Volume ties — frequent, because a tick grid makes a whole range of
prices trade the same number of shares — are broken by the smaller imbalance, then by the side of
the imbalance, then by a reference price. Time priority never decides the price; it only decides
who is unlucky at the margin.

### Uniform pricing costs the taker money

Give both mechanisms the same resting offers and send the same buy order into each. Order sizes
are expressed as a share of the liquidity on the offer so the table is about the mechanism rather
than about how many shares this simulator happened to leave lying around.

```
   order  % depth  sweep vwap    bps    cross    bps  buyer pays  breakeven
   6,318      5%    100.0295    2.4   100.03    2.5          $3      27.0x
  12,637     10%    100.0347    3.0   100.04    3.5         $68       2.0x
  31,594     25%    100.0391    3.4   100.05    4.5        $344       4.9x
  63,188     50%    100.0467    4.2   100.06    5.5        $842       2.3x
  94,782     75%    100.0534    4.8   100.07    6.5      $1,576       1.9x
 120,058     95%    100.0596    5.5   100.10    9.5      $4,855       2.4x
```

**The cross is more expensive for the aggressor every single time, and it has to be.** Sweeping
the book pays the *average* of every price walked through; the cross pays the *last* one. The
average of a rising ladder is below its last rung, so the gap is arithmetic, not a market
condition. What the buyer loses is not burned — it goes to the sellers who were resting at the
better prices and now print at the clearing price instead of at their own. A uniform-price
clearing pays inframarginal suppliers the marginal price, which is the textbook reason passive
size shows up for it.

**So why does anyone send size to the close?** Because the comparison above holds liquidity
fixed, and that is exactly what an auction does not do. The `breakeven` column prices the real
trade-off: how many times deeper the auction book has to be before one clearing price beats the
walk. Past about 10% of visible depth the answer is **roughly two times**, and a real closing
cross is far past two — the whole day's participants arrive in the same instant instead of
leaving a few hundred shares on the screen at a time. The 27x in the first row is a tick-grid
artefact and worth reading correctly: at that size the cross is only 0.1bps worse, and it takes
an enormous amount of extra depth to win a whole tick.

The one-line version for an interview: *the auction is not cheaper per share of displayed
liquidity, it is cheaper because it concentrates the liquidity, and it needs roughly a 2x
concentration to break even.*

### What the pre-open feed publishes

```
 market buy  indicative  move bps  imbalance  side  reason
          0           -         -          -   BUY  no overlap
     18,956      100.04      +3.5      8,733  SELL  smallest imbalance
     37,913      100.05      +4.5     11,892  SELL  smallest imbalance
     56,869      100.06      +5.5     16,473  SELL  smallest imbalance
     75,826      100.07      +6.5     22,354  SELL  smallest imbalance
     94,782      100.07      +6.5      3,398  SELL  smallest imbalance
    113,739      100.09      +8.5      4,910  SELL  smallest imbalance
```

The first row is the useful one. With no market order the two limit books do not overlap — there
is a spread, which is what a spread means — and the auction has nothing to cross. **An auction
still needs someone willing to pay the other side's price.** What it changes is what that person
pays, not whether they are required.

Note also that "smallest imbalance" decides almost every row. The maximum-volume rule, which is
the one everybody quotes, is ambiguous most of the time on a real tick grid; the tie-breaks are
not footnotes, they are what actually sets the print.

### What this does not model

- **No auction order types.** Real crosses have market-on-open, limit-on-close, imbalance-only
  and on-close-only orders, each with its own eligibility window and its own priority tier. The
  allocation here is one tier, filled in arrival order.
- **Nobody responds to the imbalance.** Publishing it is the whole point of publishing it — a
  large buy imbalance is a standing invitation, and on a real venue the imbalance usually shrinks
  before the cross. Nothing here reacts, so the indicative path above is the number a responder
  would be reading, not what would happen after they read it.
- **The depth is the zero-intelligence simulator's.** The relative story — the sign of the gap,
  the shape of the breakeven — is the mechanism. The magnitudes in basis points inherit the same
  caveat as everywhere else in this file: ZI agents build a book that is far too deep near the
  mid, so all of these impacts are too small.

## 8. Time priority, priced

The book has enforced price-then-time priority since the first commit and nothing measured what
that priority is worth to the person holding it. `src/queue_position.py` is the experiment,
`queue_study.py` runs it: warm the book with the same zero-intelligence flow as sections 1-5, rest
one 100-share bid with a chosen number of shares in front of it, give it 1,000 events to fill, and
record what happened to that one order. 225 orders across 45 books.

`LimitOrderBook.queue_ahead(order_id)` is the new primitive — live shares resting in front of one
order at its own level, skipping the tombstones the lazy cancel leaves behind. It is O(orders at
the level) and the matching loop does not call it; measurement does.

| shares ahead   |   n | fills | events |  edge | markout | adverse |
|----------------|-----|-------|--------|-------|---------|---------|
| 0-200          |  18 |  100% |     10 | +0.56 |   +0.44 |   -0.11 |
| 200-1,000      |  52 |   94% |     52 | +1.01 |   +0.76 |   -0.26 |
| 1,000-5,000    |  51 |   92% |    204 | +1.13 |   +1.03 |   -0.10 |
| 5,000-20,000   |  57 |   60% |    610 | +1.13 |   +1.71 |   +0.57 |
| 20,000+        |  47 |    0% |  never |     - |       - |       - |

`edge` is the mid minus our price at the instant we filled, in ticks — the half-spread a maker is
nominally paid. `markout` is the same quantity 250 events later, which is what the position was
actually worth. `adverse` is the difference.

Two of the three columns say what anyone would expect. Time to fill rises roughly in proportion to
the queue: 10 events from the front, 610 from 5,000 shares back, and from 20,000 back the order
never traded at all inside the window. Fill rate follows it down.

### The markout came out backwards, and that is the finding

The standard account of why queue position is valuable has three parts, and the third is that
back-of-queue fills are *worse* fills: you only trade when something large comes through, and
something large moves the price against you. In this book that is false. The markout from 5,000 to
20,000 shares back is the best in the table, and the adverse-selection column is **positive** there
— the mid kept moving in the buyer's favour after the fill.

The mechanism is in section 4. This book's mid is sub-diffusive, H below 0.5, because there is no
information in it to make a price move permanent. So the large sell that had to arrive to reach
5,000 shares down the queue pushes the mid down, fills us, and then the mid comes back. Deep-queue
fills are selected for large trades, and in a book of coin-flippers a large trade is a large
*uninformed* trade.

That settles something rather than measuring it. Adverse selection is not a mechanical consequence
of queueing — the mechanics alone produce the opposite sign. It requires the flow to know
something, and the real market's version of this table is two effects pointing opposite ways with
the informed one large enough to flip the sign. That is a considerably stronger claim than "the
back of the queue is worse", and it is the one the numbers support.

### The decision this turns into

A maker facing a long queue at the touch has a choice: join the back of it, or pay a tick and stand
alone at the front of a new level. Improving costs a full tick with certainty and buys first place.
So there is one number to find — how long does the queue have to be before the tick is worth
paying?

| shares ahead | fills |  value |
|--------------|-------|--------|
|          303 |  86% |  +1.14 |
|          803 |  86% |  +1.22 |
|        2,303 |  83% |  +1.23 |
|        8,303 |  59% |  +1.15 |
|       30,303 |   0% |  +0.00 |
| 0 (improved) | 100% |  +0.67 |

`value` is expected ticks per quote: markout plus the maker rebate from `src/fees.py`, weighted by
how much of the order filled. Per *quote* rather than per fill, because an order that never trades
is worth zero and the two choices do not fill equally often — which is the entire subject. Paired
by seed: the improved quote only exists where the spread was wider than one tick, so only the
29 books that left room to improve are counted, or the comparison would be measuring
the spread instead of the decision.

**Break-even queue: about 17,600 shares.** Behind more than that, paying the tick to be
first is the better quote; in front of it, the tick costs more than the priority is worth. For
scale, the touch in this book holds anywhere from tens of shares to eight thousand, so the honest
reading is that queue position is worth *less than a tick* almost all of the time here — and the
reason is the one above. Without informed flow, being late in the queue is not being adversely
selected, it is just being late.

### What this does not model

- ~~**The queue is held still.**~~ Section 9 lets it melt. The shares in front were protected
  from the random cancel stream (`protected_ids` in `simulate()`), and the claim was that this
  made every fill probability a lower bound. It did, and the bound was tight: letting the queue
  melt moves the break-even by about 1,100 shares and the deep fill rate by two points at 1,000
  events, because in this flow a share in front of you is twenty-four times more likely to be
  traded than cancelled.
- **The padding is liquidity that was not there.** Building a long queue means adding depth at the
  touch, which feeds back into the flow. The natural queue length is reported alongside the padding
  so the two are never confused.
- **One order, no inventory, no requoting.** A real maker facing a 610-event wait would cancel and
  re-post. This measures what happens to an order left alone, which is the cleaner experiment and
  not the strategy.

## 9. Let the queue melt

Section 8 held the queue still. The padding in front of the order under study was one protected
order the cancel stream could not touch, and the write-up called every fill probability a lower
bound for that reason, adding that the people in front of you cancelling is "a large part of why
front-of-queue is worth having". That was a claim about real markets, made from a book that had not
been asked. `melt_study.py` asks it: the same 225 orders in the same 45 books, with the padding
rested as 100-share orders the cancel stream can pick off like anyone else's.

The design is paired. Every (pad, seed) runs twice on the same warm book, and the event generator
draws the same random numbers either way — same arrivals, same market orders, same cancels-as-
events — so the only thing that differs is which resting order a cancel lands on. Whatever
separates the two outcomes is the melting and nothing else. The held side of every table below
reproduces section 8 to the digit, which is the check that the pairing works.

Four predictions were written before the run and `melt_verdicts()` scores them. One failed, and
it is the one that says what the queue is actually made of.

| shares ahead  |  n | held: fills | events | markout | melting: fills | events | markout | left by trade | by cancel |
|---------------|----|-------------|--------|---------|----------------|--------|---------|---------------|-----------|
| 0-200         | 18 |        100% |     10 |   +0.44 |           100% |     10 |   +0.44 |          100% |      0.0% |
| 200-1,000     | 52 |         94% |     52 |   +0.76 |            94% |     52 |   +0.76 |         96.7% |      0.5% |
| 1,000-5,000   | 51 |         92% |    204 |   +1.03 |            92% |    205 |   +1.05 |         93.8% |      1.3% |
| 5,000-20,000  | 57 |         60% |    610 |   +1.71 |            61% |    612 |   +1.87 |         77.2% |      3.2% |
| 20,000+       | 47 |          0% |  never |       - |             0% |  never |       - |         33.4% |      4.9% |

1,000 events to fill, as in section 8. The last two columns are new: of the shares that were in
front of us when we joined, the share that left the queue by trading and the share that left by
being cancelled, counted up to our own fill. They do not sum to 100% because the rest was still
there when the clock ran out.

### The queue does not melt. It gets eaten.

The prediction was arithmetic on the cancel stream: 15% of events are cancels, each lands on one
of ~2,300 live orders, so a queue of any length should lose about 0.15 × H / 2,300 of itself in H
events — 6-7% at 1,000 events and a quarter at 4,000. Measured: 3.9% at 1,000 and 6.4% at 4,000,
in the buckets deep enough for melting to matter. Two things the arithmetic left out, both
visible in the table.

The first is the race. From 5,000 shares back, 77% of the queue in front of us was *traded*
inside the 1,000 events and 3% was cancelled: twenty-four shares eaten for every one that melted.
The clock stops at our fill, and the fill comes at 610 events on average, so the cancel stream
only had 610 events to work on a queue that trading was clearing at ten shares an event.

The second is that the cancel stream here does not know where the touch is. It picks an order
uniformly from everything live — twenty levels a side, plus the tail of resting orders the flow
has accumulated, and the pool grows by about one order every two events as new limit orders
rest. A hundred orders at the best bid are 4% of that pool and get 4% of the cancels. In a real
book the opposite holds: most cancels *are* at the touch, because, as the project page puts it,
most cancels in real markets are not changes of mind but repositioning. That is
the mechanism section 8's sentence was about, and this flow does not have it. The zero-
intelligence cancel is the one kind of cancel that is not a decision about the queue.

### What the caveat was worth

| shares ahead | held: fills | value | melting: fills | value |
|--------------|-------------|-------|----------------|-------|
|          303 |        86% | +1.14 |           86% | +1.14 |
|          803 |        86% | +1.22 |           86% | +1.29 |
|        2,303 |        83% | +1.23 |           83% | +1.27 |
|        8,303 |        59% | +1.15 |           62% | +1.26 |
|       30,303 |         0% | +0.00 |            0% | +0.00 |
| 0 (improved) |       100% | +0.67 |          100% | +0.67 |

Section 8's decision table, same 29 books where the spread left room to improve, with the joined
queue allowed to melt. The improved quote has nobody in front of it and so nothing to melt.

**Break-even queue: 17,600 shares held, 18,700 melting.** Joining the back of a queue that shrinks
on its own is worth a little more, so the tick is worth paying a little later — by about 1,100
shares, which is 6% of the number and inside the grid's resolution. At 4,000 events, where an
order from 20,000 shares back does eventually trade, melting takes that bucket's fill rate from
57% to 68% and its wait from 2,970 events to 2,880: eleven points, where the order had to wait
longest and the cancel stream had the longest run at the queue. Everywhere else the two columns
are within two points of each other.

The markout column moved in the direction section 8 would predict and for section 8's reason. The
melting fills from the deep queue mark out at +1.87 against +1.71 held, with the adverse-selection
column at +0.80 against +0.57 — still positive, still the wrong sign for the textbook, and a shade
more so. Melting changes *when* the order fills, not what the mid does afterwards; the fills that
came a few events earlier caught a little more of the mid coming back. The mean-reverting mid is
the mechanism, and the cancel stream never touched it.

So the sentence in section 8 was right about real markets and wrong about this one. Fill
probabilities here were a lower bound, and the bound was tight to within two points, because the
thing that makes real queues melt — cancels concentrated at the touch — is precisely what a
uniform cancel stream cannot produce. The number to carry is the ratio, not the melt: in this
flow a share ahead of you is twenty-four times more likely to be traded than pulled. A real book
at a busy touch would show that ratio inverted, and that inversion is where "a large part of why
front-of-queue is worth having" actually lives.

### What this does not model

- ~~**Cancels are uniform over the book.**~~ Section 10 gives the cancel stream a `cancel_focus`
  and points it at the touch. The melt goes from 5% to 20% of the queue and the ratio from
  twenty-four to three, and it stops there for a reason section 9 did not see: the queue is only
  the touch half the time, and the cancels follow the touch.
- **The melting padding is still padding.** It is liquidity that was not there, now in 100-share
  lots instead of one, and `natural_ahead` is reported beside it for the same reason as before.
- **Fills are still counted to the fill.** The traded/cancelled split stops at our own fill, which
  is the right window for the question asked (what happened in front of us while we waited) and
  the wrong one for "how fast does a queue melt in general". The 20,000+ row at 1,000 events, which
  never fills, is the clean reading of the raw rate: 4.9% by cancel against 33% by trade.

## 10. Cancels that know where the touch is

Section 9 ended on a ratio. A share in front of you was twenty-four times more likely to be traded
than cancelled, because the cancel stream picks uniformly from everything live and so gives a
hundred orders at the touch a hundred orders' share of the cancels, and the write-up said the
missing mechanism — cancels concentrated at the touch, which is where real cancels go because most
of them are quotes being repositioned — needed a cancel model rather than a flag. `simulate()` has
one now. `cancel_focus` below 1.0 makes the odds of an order being the one pulled fall by that
factor with every tick it sits behind its own side's best: at 0.5 an order one tick back is half as
likely to be cancelled as one at the touch, two ticks back a quarter. `focus_study.py` runs
section 9's paired design under it at two strengths, 0.5 and 0.3, warm-up included, and reads the
uniform column from `results/queue_melt.json`.

The draw is by rejection, and the detail matters for the pairing. The uniform candidate is drawn
from the main random stream exactly as before, kept with probability focus^ticks, and every retry
comes from a second generator. The main stream is consumed identically whatever the focus, so two
runs with the same seed see the same arrivals, the same market orders and the same cancels-as-
events, and differ only in which resting order each cancel lands on. That is what keeps held and
melting paired under the focused flow, and it also means the uniform and focused books share their
arrivals seed for seed. The first draw still decides whether a cancel reaches a live order or
races a fill that already happened; the retries only move the live ones.

Two things were measured while building it, so they are reported rather than predicted. Under a
normal touch the share of live cancels landing at the best price goes from 3-5% uniform to 21% at
0.5 and 36% at 0.3, with the spread (1.9 ticks), the trade count and the number of live cancels
unchanged — the same book with its cancels moved. And in the 20,000-event warm-up, two thirds of
the cancel events land on an id that has already traded. The flow's `live_ids` list is cleaned
only when a stale id is drawn, so over a long run it fills with the ids of filled orders and the
nominal 15% cancel share is about 5% of events reaching a live order. Sections 1-5 were run on
that flow. The 1,000-event horizon these tables are measured over starts from a fresh list, and
there 148 of every 150 cancel events reach a live order, which is why the arithmetic in section 9
("each lands on one of ~2,300 live orders") was right for the horizon and would have been wrong
for the warm-up.

Six predictions were written before the run and `focus_verdicts()` scores them. Three failed, and
the first failure is the finding.

| shares ahead  |  n | held: fills | events | markout | melting: fills | events | markout | left by trade | by cancel |
|---------------|----|-------------|--------|---------|----------------|--------|---------|---------------|-----------|
| *cancel_focus = 0.5* | | | | | | | | | |
| 0-200         | 19 |        100% |     11 |   +0.66 |           100% |     11 |   +0.66 |          100% |      0.0% |
| 200-1,000     | 48 |        100% |     50 |   +0.93 |           100% |     49 |   +0.84 |         99.2% |      0.8% |
| 1,000-5,000   | 50 |         92% |    195 |   +1.16 |            92% |    189 |   +1.05 |         90.5% |      4.8% |
| 5,000-20,000  | 59 |         59% |    589 |   +1.53 |            66% |    588 |   +1.53 |         69.5% |     12.2% |
| 20,000+       | 49 |          0% |  never |       - |             0% |  never |       - |         33.5% |     15.1% |
| *cancel_focus = 0.3* | | | | | | | | | |
| 0-200         | 20 |        100% |     10 |   +0.90 |           100% |     10 |   +0.90 |          100% |      0.0% |
| 200-1,000     | 47 |        100% |     49 |   +0.79 |           100% |     47 |   +0.78 |         95.8% |      4.2% |
| 1,000-5,000   | 49 |         94% |    191 |   +1.09 |            94% |    166 |   +0.99 |         83.0% |      9.7% |
| 5,000-20,000  | 55 |         55% |    642 |   +1.82 |            65% |    594 |   +1.60 |         64.9% |     20.4% |
| 20,000+       | 54 |          0% |  never |       - |             0% |  never |       - |         32.0% |     19.7% |

1,000 events to fill, section 9's layout. The held side is no longer section 8 — the book was
warmed under the focused flow too — and it comes out within six points of section 8's fill rates
in every bucket, which is what a flow with the same spread, the same trades and the same number of
live cancels should do. Prediction 6 asked for five points and failed by the letter, on the
200-1,000 bucket at 100% against 94%, with fifty orders in a bucket.

### The queue melts now, and it is only the touch half the time

The melt in the 20,000+ row, which never fills and so sees the whole horizon, goes from 4.9% to
15.1% at 0.5 and 19.7% at 0.3; at 4,000 events from 9.0% to 23.7% and 30.2%. The ratio from 5,000
shares back goes from twenty-four shares traded per share cancelled to 5.7 and 3.2. So the
mechanism section 9 named is the mechanism: point the cancels at the touch and the queue in front
of you melts, four times as fast at a focus of 0.3. The prediction was 20% and 30% at 1,000
events, from the touch's share of the cancel weight — 300 padded orders against a rest-of-book
weight the warm books put at 293 order-equivalents at 0.5 and 124 at 0.3, so 51% and 71% of about
148 live cancels, which is 7,500 and 10,500 shares. Measured: 4,600 and 6,000. The queue got
about 40% of the cancels at 0.3, not 71%.

The reason is in a column no table here has: **where the touch was**. A 30,000-share bid at the
best price is the best price only until a passive buy lands inside the spread, and with a spread
of 1.9 ticks and offsets drawn from |N(0, 3)| ticks, one lands there often. Over the 1,000 events
after joining, our level is the best bid 47-54% of the time at every focus; the
rest of the time somebody is a tick or so in front, and a cancel stream that knows where the touch
is follows the touch, not us. The order that stepped in front is the one at the touch now, so at a
focus of 0.3 it is the one most likely to be pulled — and then the queue is the touch again. The
improvers melt fastest, which is exactly what makes the long queue durable. Averaged over the
horizon the queue's weight is a little over half of what a queue that was always the touch would
carry, and that is the 40%.

The ratio did not invert, as predicted, and not for the reason predicted. The docstring arithmetic
said only a third of the cancel events reach a live order; in the horizon nearly all of them do.
What keeps the ratio above one is the flow's cancel budget — 15% of events against 25% market
orders, which trade ten shares an event at the touch — and the half of the time the queue is not
the touch. If every one of the 148 live cancels in 1,000 events landed on a 30,000-share queue it
would melt 14,800 shares, against the 10,000 that trade: a ratio of 0.7, inverted. A real busy
touch inverts it with an order of magnitude more cancels per trade than this flow sends, and
section 9's "a real book at a busy touch would show that ratio inverted" is still the right
sentence; what this run adds is that the cancel *placement* on its own gets the ratio from
twenty-four to three, and the cancel *rate* has to do the rest.

### What melting is worth, and why the break-even went the other way

At 1,000 events the 5,000-20,000 bucket's fill rate gains 6.8 points at 0.5 and 10.9 at 0.3,
against section 9's two. At 4,000 events the 20,000+ bucket, the one order that waits long enough
for the cancel stream to matter, goes from 57% to 78% filled at 0.5 and from 43% to 78% at 0.3,
and its wait from 2,900 events to 2,440 and 2,270. That is the number section 8's sentence was
about: with the cancels where real cancels go, the people in front of you leaving is worth twenty
to thirty-five points of fill rate from the back of a long queue, against section 9's eleven.

| shares ahead | held: fills | value | melting: fills | value |
|--------------|-------------|-------|----------------|-------|
| *cancel_focus = 0.5, 28 books* | | | | |
|          340 |        82% | +1.07 |           82% | +1.07 |
|          840 |        82% | +1.43 |           82% | +1.13 |
|        2,340 |        79% | +1.28 |           79% | +1.25 |
|        8,340 |        57% | +1.13 |           64% | +1.22 |
|       30,340 |         0% | +0.00 |            0% | +0.00 |
| 0 (improved) |       100% | +0.77 |          100% | +0.77 |
| *cancel_focus = 0.3, 29 books* | | | | |
|          303 |        83% | +1.17 |           83% | +1.17 |
|          803 |        79% | +1.00 |           83% | +1.04 |
|        2,303 |        76% | +1.26 |           79% | +1.12 |
|        8,303 |        55% | +1.08 |           66% | +1.06 |
|       30,303 |         0% | +0.00 |            0% | +0.00 |
| 0 (improved) |       100% | +0.70 |          100% | +0.70 |

**Break-even queue: 15,300 held and 16,400 melting at 0.5; 16,100 and 15,800 at 0.3.** The
prediction was that it would rise with the focus and pass 20,000 at 0.3, because joining a queue
that melts is worth more. It fell. Two things, and the second is the finding. The first is that
these numbers sit on an interpolation between the 8,300 and 30,300 rows of a 28-book table and
move by a thousand shares when a value moves by a few hundredths: the *held* break-even, which
has nothing melting in it, went from 17,600 to 15,300 to 16,100 across the three flows, and that
spread is the resolution of the grid. The second is in the 8,303 row at 0.3: eleven more points
of fill, 55% to 66%, and the value went *down*, 1.08 to 1.06. The fills that melting adds are
worth less each. The markout from that bucket is +1.60 melting against +1.82 held, with the
adverse-selection column identical at +0.67, so the whole gap is in the edge at the moment of
the fill: 1.15 ticks held, 0.93 melting. Section 8 found the deep-queue fill was selected for a
large trade — something big had to come through to reach you — and the mid's recovery from that
trade was the positive markout. Melting takes you to the front without the large trade. You fill
sooner, on something ordinary, with the mid closer to your price, and the bounce you were being
paid for is smaller. Melting changes when you fill, as section 9 said; it also changes *what*
fills you, and the section 8 bonus lived in the what. The markout stayed positive at every focus
(prediction 5 held: +1.53, +1.60), so the sign of the finding is untouched; its size is what the
queue-jumper's cancels take away.

### What this does not model

- ~~**The focus is a shape, not a rate.** Real cancel flow is both: most cancels are at the touch
  *and* there are ten or more of them per trade. This run changed the shape with the rate held at
  the flow's 15% of events, and the ratio stopped at three. A cancel rate that rises with the
  focus, or a `P_CANCEL` sweep under it, is the direct test of the inversion the arithmetic above
  says is available at 0.7.~~ Section 11 sweeps the rate: the ratio inverts at 0.30, and by 0.45
  it inverts without the focus, because there is no book left to point the cancels at.
- **Cancels still vanish.** A real repositioning cancel is followed by a re-post a tick away, so
  the liquidity moves rather than leaving. Here the cancelled order is gone and the flow's next
  passive limit order is its only replacement.
- **The queue was built once and melted once.** Nothing re-joins, nothing re-pads. The improver
  that steps in front of the queue and is then pulled is the flow's own order, not a strategy, and
  the half-the-time number is a property of this spread and this offset distribution.
- ~~**The warm-up list is two thirds stale.** Sections 1-5 and every warm book here ran on a cancel
  stream whose live share decays over the run. The stylized facts in those sections were measured
  on a 5% live cancel rate, not 15%, and nothing has yet asked whether they move when the list is
  kept clean.~~ Section 11 asked: the spread, the impact and the Hurst exponent do not move, and
  the depth hump falls thirty-fold.

## 11. Turn the cancel rate up

Section 10 ended on arithmetic. With the cancels pointed at the touch a share in front of you was
still traded three times for every time it was cancelled, and if every one of the 148 live
cancels in 1,000 events had landed on the 30,000-share queue it would have melted 14,800 shares
against the 10,000 that traded — a ratio of 0.7, inverted. The placement had taken the ratio from
twenty-four to three, the write-up said, and the *rate* had to do the rest. `simulate()` has the
dial now: `p_cancel` sets the share of events that are cancels, and the limit and market shares
scale down in their original 60:25 proportion, so the makers and takers keep their relative
weight and the book is the same market with more of its messages being cancels. The flow's own
rate reproduces the old thresholds exactly (`event_mix()`), which is what keeps sections 1-10
where they were. `cancel_rate_study.py` runs section 10's short table — five pads, 45 seeds,
1,000 events, held against melting — at 0.25, 0.35 and 0.45 under a focus of 0.3, with 0.30 and
0.40 added afterwards for the crossing's resolution, and at 0.45 under uniform cancels as the
control. The 0.15 columns are read from sections 9 and 10.

The same section found the warm-up's cancel list two thirds stale. An order that trades stays in
the pool a cancel draws from until a cancel happens to draw it, so over a long run the nominal
15% cancel share is nearer 5% of events reaching a live order, and sections 1-5 were measured on
that flow. `simulate(clean_stale=True)` removes a filled order the moment it fills; the two share
their random stream event for event and differ only in what a cancel reaches. One thing was
measured while building it and is reported rather than predicted: after a 20,000-event warm-up
the clean book holds about 330 live orders against 2,200. The study reruns sections 1-4 (50,000
events, seed 7) both ways, and runs section 10's (0.15, 0.3) cell once more on clean warm books.

Eight predictions were written before the run and `rate_verdicts()` scores them. Seven failed,
and the first two failures are the finding. The arithmetic was 3.2 × (0.15 / 0.85) × (1 − p) / p,
from trades per event falling with the market share and cancels per event rising with p, which is
1.7 at 0.25, 1.1 at 0.35, 0.7 at 0.45, and crosses one at 0.36.

| cancel share, focus | warm spread | live orders, warm | trades / event | live cancels | 20,000+ melt | 5,000-20,000 held / melt | traded : cancelled |
|---------------------|------------:|------------------:|---------------:|-------------:|-------------:|-------------------------:|-------------------:|
| 0.15, uniform (s.9) |   1.97 ticks |            2,161 |           0.69 |    31% |  4.9% |   60% / 61% | 24.3 |
| 0.15, 0.3 (s.10)    |   2.01       |            2,235 |           0.69 |    31% | 19.7% |   55% / 65% |  3.19 |
| 0.25, 0.3           |   2.12       |            1,316 |           0.60 |    32% | 39.2% |   55% / 80% |  1.42 |
| 0.30, 0.3           |   2.27       |              842 |           0.56 |    34% | 49.0% |   49% / 89% |  0.96 |
| 0.35, 0.3           |   2.71       |              379 |           0.50 |    38% | 58.0% |   11% / 84% |  0.54 |
| 0.40, 0.3           |   4.49       |               17 |           0.34 |    57% | 64.9% |   11% / 97% |  0.40 |
| 0.45, 0.3           |   4.62       |                3 |           0.18 |    63% | 76.7% |  48% / 100% |  0.33 |
| 0.45, uniform       |   3.46       |                1 |           0.18 |    61% | 77.9% |  46% / 100% |  0.26 |
| 0.15, 0.3, clean warm-up | 2.40    |              652 |           0.67 |   100% | 23.8% |   40% / 64% |  1.78 |

1,000 events to fill. "Live cancels" is the share of cancel events that reached an order still
in the book during the warm-up; "live orders" is what the warm book held at the end of it. The
ratio is section 10's, from 5,000 shares back.

### The ratio inverts at 0.30, and by 0.45 the focus does not matter

The ratio crosses one at a cancel share of 0.295, not 0.36, and the whole curve sits under the
arithmetic: 1.42 at 0.25 against 1.7, 0.54 at 0.35 against 1.1, 0.33 at 0.45 against 0.7. The
20,000+ row's melt went 39%, 58%, 77% against a prediction of 30%, 40%, 50% — more than in
proportion to the rate, where the prediction said less. Both failures have the same cause, and it
is in the third column. **The arithmetic held the book fixed, and the rate thins the book.** The
flow's resting orders arrive at 0.6 × 0.8 × (1 − p) / 0.85 of events and leave by trade or by
cancel; at 0.15 the cancels that reach a live order are 5% of events and the book grows by an
order every two events, at 0.30 the warm book is 842 orders, at 0.35 it is 379, and at 0.40 it is
seventeen. The queue's share of the cancel weight — 300 padded orders against a rest-of-book that
section 10 put at 124 order-equivalents — climbs toward one as the rest of the book goes away,
and so does the share of cancel events that reach a live order at all (31% to 63%), because the
pool they draw from stops filling with the dead. The cancels per trade that land on the queue
rise faster than (1 − p) / p on both counts.

The control is the second failure. Under uniform cancels at 0.45 the ratio is 0.26, inverted
harder than under the focus, where the prediction was five and the sentence behind it was that
the rate alone is not enough and the placement is necessary. At 0.45 the warm book holds one
live order. The padded queue *is* the book, a uniform draw from the book is a draw from the
queue, and the focus has nothing left to point at. So the placement is necessary at the flow's
rate, where there are 2,200 other orders for a uniform cancel to land on, and unnecessary at a
rate that has emptied the book — which is to say the inversion this sweep found is the
inversion of an empty market. The spread at 0.45 is 4.6 ticks, trades per event are a quarter of
the flow's, and the 20,000+ row fills 38% of the time at 1,000 events (prediction 4 failed) not
because the queue melted to nothing but because with no other depth every market sell that
arrives hits our level. A real busy touch has ten cancels per trade *and* a deep book, because a
real cancel is a re-post a tick away; ~~this flow cannot have both, because a cancelled order here
is gone and the flow's next passive limit order is its only replacement~~ (section 12 gives the
flow a re-post, and at 0.45 it has both: 1,588 live orders, a one-tick spread, and a ratio of
0.85). Section 10's "a real
busy touch inverts it" is still the right sentence, and what this run adds is that between the
rate and the depth this flow can only give you one.

The held side is where the sweep is strangest, and it says what the other columns mean. The held
fill rate from 5,000-20,000 back goes 55%, 55%, 49%, 11%, 11%, 48% — not monotone (prediction 5
failed). The held queue is one protected order with nothing melting in front of it, so what
decides whether it fills is the race between the market orders and the improvers: passive limit
orders landing inside the spread, which take the flow before it reaches the queue. At 0.35 the
spread is 2.7 ticks, which is room for an improver on most events, and the cancel stream — 38%
live, over 379 orders — is slow to pull it, so 89% of the time the queue waits behind something.
At 0.45 the spread is wider still, but 63% of the cancels are live and there are three orders in
the book, so an improver lasts a handful of events, and the queue is the touch again. Section 10
measured the queue as the touch half the time at one spread; the spread is what sets that
fraction, and the rate sets the spread (prediction 6 held: 2.0, 2.1, 2.7, 4.6 ticks).

### The warm book was never the background

Section 10's cell rerun on clean warm books moved by more than "little": the melt in the 20,000+
row rose 19.7% to 23.8% (inside the five points allowed) but the ratio fell 3.19 to 1.78, and the
held fill rate from 5,000-20,000 back fell from 55% to 40% (prediction 7 failed). The warm book
has 652 live orders instead of 2,235 and a spread of 2.4 ticks instead of 2.0, and both act the
way the sweep says they act: a thinner rest-of-book gives the queue more of the cancels, and a
wider spread gives the improvers more of the trades. Nothing about the horizon changed — it starts
from a fresh list either way — but the book the horizon runs in is a different book, and the
queue-position numbers in sections 8-10 belong to the stale-list book as much as the stylized
facts in sections 1-5 do. They are not wrong; they are measured in a market with 2,200 resting
orders and a two-tick spread, and that market was made by a cancel stream that drew from the
dead.

### The hump was the stale list

| | default list | clean list |
|---|---:|---:|
| trades | 35,128 | 34,615 |
| cancels reaching a live order | 29% | 100% |
| spread, mean | 0.0198 | 0.0211 |
| share of time at one tick | 37.9% | 35.2% |
| depth at the touch (mean of both sides) | 840 | 566 |
| largest level in the top eight | 102,217 | 3,258 |
| impact exponent | 0.945 | 0.944 |
| Hurst exponent | 0.320 | 0.339 |
| live orders at the end | 5,149 | 319 |

50,000 events, seed 7, as in sections 1-4. The clean book's depth profile:

| Level | Bid px | Bid qty | Ask px | Ask qty |
|---|---|---|---|---|
| 1 | 100.13 |   393 | 100.16 |   739 |
| 2 | 100.12 | 1,716 | 100.17 | 2,700 |
| 3 | 100.11 | 3,046 | 100.18 | 3,003 |
| 4 | 100.10 | 2,164 | 100.19 | 2,775 |
| 5 | 100.09 | 3,258 | 100.20 | 1,259 |
| 6 | 100.08 | 2,259 | 100.21 | 1,176 |
| 7 | 100.07 | 2,396 | 100.22 |   517 |
| 8 | 100.06 | 1,126 | 100.23 |    95 |

Prediction 8 failed on one clause of five — the impact exponent did not rise, 0.945 to 0.944 —
and the other four are the result. The spread's mean moved 7% and its time at the floor 2.7
points; the impact exponent did not move; H went 0.32 to 0.34 (0.31-0.36 to 0.33-0.47 across
seeds 1-5 at 8,000 events, still under a half everywhere). Sections 1, 3 and 4 are made at the
touch, by replenishment and consumption, and the cleaning does not reach the touch. Section 2 is
made away from it, and the largest level in the top eight went from 102,217 shares to 3,258 — a
thirty-fold fall, where the prediction said five — with the book holding 319 orders at the end
instead of 5,149. Section 2 called its magnitude an artifact of agents who never reprice, and that
is true, but it is not the mechanism: an order three ticks out survives here because the cancel
stream that was meant to remove it was spending two thirds of its draws on orders that had
already traded. Keep the list clean and the same agents, who still never reprice, build a hump of
three thousand shares that is thin at the touch and fat two to five ticks out — the shape section
2 claimed as emergent, at a tenth of the size it claimed was wrong. The depth artifact was mostly
a bookkeeping artifact, and the stylized facts that mattered were never standing on it.

The default stays the stale list, because sections 1-10 reproduce on it; `clean_stale=True` is
the flow to use from here on, and the table above is what changes when you do.

### What this does not model

- **Cancels still vanish, and now it costs something.** The one thing a higher cancel rate
  cannot do here is what it does in a real market, which is move liquidity rather than remove
  it. A cancel-replace model — the pulled order re-posted a tick toward the touch — is what would
  let the rate rise without the book collapsing, and it is the only way this flow gets to ask
  the question section 10 meant: a busy touch with depth behind it.
- **The rate sweep changes three things at once.** The cancel share, the spread and the depth
  move together, and the held column shows they do not move monotonically with each other. A
  sweep that holds the spread fixed (more passive arrivals as the rate rises) would separate the
  improver effect from the melt.
- **Markouts in a four-tick spread are a different unit.** The melting markouts at 0.40 and 0.45
  (+2 to +7 ticks) are measured against a mid that moves two ticks when one side empties; they
  are reported in the tables and read for sign only.
- **Sections 8-10 were not rerun clean.** The clean cell above is one cell. The break-even
  queue, the adverse-selection sign and the join-or-improve table all belong to the 2,200-order
  book, and the one cell says the ratio and the held fill rate would both move.

## 12. Let a cancel be a re-post

Section 11 ended on a market with nothing in it. Turning the cancel rate up inverted the
trade-to-cancel ratio in front of a resting order, and by the time it had, the rate had emptied the
book: at a cancel share of 0.45 the warm book held three live orders and the spread was four and a
half ticks, because a cancelled order here was gone and the flow's next passive limit order was its
only replacement. A real busy touch has ten cancels per trade *and* a deep book, and the reason is
that most real cancels are a quote being moved. `simulate()` can move one now: `p_replace` is the
share of live cancels whose order comes straight back one tick nearer the touch, with its remaining
size, at the back of that level's queue, never crossing the spread (`replace_price()`). At the touch
of a one-tick market there is nowhere nearer to go and the re-post lands at the same price behind
everyone who was already there, which is what a cancel-replace costs in a real one-tick book. The
re-post draw has its own generator, so a run with and one without replacement see the same events
in the same order, and the default of zero reproduces sections 1-11.

Every cell in this section runs on a clean cancel list, which section 11 said was the flow to use
from here on. `cancel_replace_study.py` runs section 10's short table — five pads, 45 seeds, 1,000
events, held against melting — under a focus of 0.3 at cancel shares of 0.15, 0.30 and 0.45, each
with every cancel a re-post and with none, and 0.45 at a half share as well. For the second thing
section 11 left open it reruns section 9's uniform cell clean, and reads section 11's rerun of
section 10's cell. `paired_melt()` now warms each seed's book once and deep-copies it for the ten
runs that rest an order in it, which is the same book to the order, and the first thing the report
does is rebuild section 11's clean cell that way and check it against the saved file; it is
identical. Three things were seen while timing the warm-up on one seed and are reported rather
than predicted: with every cancel a re-post the warm book at 0.45 holds about 1,500 live orders
instead of three, with a one-tick spread; at 0.15 it holds about 3,000 instead of 650; and at a
re-post share of 0.5 the book at 0.45 still empties.

Seven predictions were written before the grid ran and `replace_verdicts()` scores them. Four
failed, two of them by the width of a bound, and the one that failed outright is the finding.

| cancel share, focus, re-post share | warm spread | live orders | touch depth / orders at it | trades / event | 20,000+ melt | 5,000-20,000 held / melt | traded : cancelled |
|---|---:|---:|---:|---:|---:|---:|---:|
| 0.15, 0.3, stale list (s.10) | 2.01 ticks | 2,235 | — | 0.69 | 19.7% | 55% / 65% | 3.19 |
| 0.15, 0.3, none (s.11)       | 2.40 |   652 | —            | 0.67 | 23.8% | 40% / 64% | 1.78 |
| 0.15, 0.3, every cancel      | 1.74 | 2,915 | 4,344 / 83   | 0.70 | 15.3% | 74% / 72% | 4.51 |
| 0.30, 0.3, none              | 4.38 |     9 |    89 / 1.8  | 0.36 | 40.2% |  3% / 72% | 0.73 |
| 0.30, 0.3, every cancel      | 1.34 | 2,188 | 1,769 / 35   | 0.59 | 32.2% | 74% / 75% | 1.72 |
| 0.45, 0.3, stale list (s.11) | 4.62 |     3 | —            | 0.18 | 76.7% | 48% / 100% | 0.33 |
| 0.45, 0.3, none              | 4.48 |     2 |    46 / 0.9  | 0.13 | 73.9% | 25% / 100% | 0.31 |
| 0.45, 0.3, half              | 3.77 |     8 |    83 / 1.9  | 0.29 | 48.5% |  0% / 23% | 0.07 |
| 0.45, 0.3, every cancel      | 1.09 | 1,588 | 2,040 / 39   | 0.47 | 47.4% | 64% / 69% | 0.85 |

1,000 events to fill; every row but the first and sixth is on a clean list. "Touch depth" is the
mean of the two best levels' shares at the end of the warm-up and "orders at it" how many live
orders made them up, both sides together. The ratio is section 10's, from 5,000 shares back. The
0.45 rows without re-posts are thin: most seeds end the warm-up with one side of the book empty,
so there is no touch to join, and the cell with none has eight pairs in the 5,000-20,000 bucket
against 61 with every cancel a re-post. The 20,000+ row fills 25% of the time in that cell and
never in any other.

### The book keeps its depth, and the rate that inverted the empty market does not invert the deep one

With every cancel a re-post the warm book at 0.45 holds 1,588 orders, 2,040 shares at the touch
across 39 of them, a 1.1-tick spread, and 0.45 live cancels per event — the busy touch with depth
behind it that section 10 meant and section 11 could not build. The trade-to-cancel ratio from
5,000 shares back in that book is 0.85, inverted and barely, against 0.31 in the empty one; at
0.30 it is 1.72, back over one, against 0.73 in the empty one (prediction 2 held on both of those
and failed on its bounds: 0.85 is over the 0.8 it allowed, and the half-share cell is at 0.07 for
a reason that gets its own paragraph). At 0.15 it is 4.51, over section 10's 3.19 on the stale
list, where the prediction had it between 1.78 and 3.19 (prediction 1 failed). The mechanism is
the one section 11 named, run the other way. The ratio is set by the queue's share of the cancels
that reach the touch, and that share is the 300 padded orders against everything else the focus
can land on. In section 11's 0.45 book there was nothing else, so the queue took every cancel. Here
the touch holds 39 to 83 orders that are not ours, and the levels just behind it, which the
re-posts have made the thickest in the book, hold hundreds more at a weight of 0.3 each; the queue's share
is near a half, where section 10's stale book gave it seven tenths, and 3.19 × 0.7 / 0.5 is 4.5.
The rate still does what section 11 said it does — three times the cancels, and prints that fall
from 0.70 per event to 0.47 — but the book no longer thins underneath it, and 0.45 is where the
two meet. The trades-per-event column needs a word: at 0.45 with re-posts it is 0.47 against a
market-order share of 0.16, because a market order that hits a touch made of 39 small orders prints
against several of them, so "trades" there are prints and the market orders are a third of them.

The 20,000+ row's melt at 0.45 fell from 74% with no re-posts to 47% with every cancel one, and
the prediction said 50-70% (prediction 3 failed by three points, in the direction it gave). A pad
that is cancelled from our level in a one-tick market comes back at our price behind us, where it
goes on taking cancels that used to land on pads still ahead, and the deep book takes its share
too; the queue ahead decays instead of draining, and 30,000 shares is a long way to decay in 1,000
events. The melting side's fill rate in that row went from 25% to zero and the held fill rate from
5,000-20,000 back from 25% to 64% (prediction 4 held): with a one-tick spread there is no room for
an improver, the queue is the touch for the whole horizon, and the market sells reach it.

### A re-post into a wide spread is an improver

The half-share cell at 0.45 is the one the predictions did not see coming. Half the live cancels
are removals, which on a clean list is 0.22 removals per event against 0.31 passive arrivals, and
the book empties the way it did with no re-posts at all: eight live orders, a 3.8-tick spread. The
other half are re-posts into that spread, and a re-post from the touch into a wide spread is not a
re-post behind us — it is an order one tick in front of us at a better price. Every other cancel
at our level makes an improver, the market sells hit the improver first, and the held fill rate
from 5,000-20,000 back goes from 25% to zero while the traded share of the queue ahead goes to
0.7% and the ratio to 0.07. So the same message is two different things to the order behind it:
in a one-tick book a cancel-replace loses its place and the queue in front of us shortens; in a
wide book it steps in front of us and the queue in front of us lengthens by one at a better price.
~~Which one it is depends on the spread, not on the message~~ (section 13: on the spread and on
how many of the re-posts are the queue's own pads — at 0.30 a 1.7-tick spread with 0.39 re-posts
per trade leaves the ratio under the no-re-post cell, and at 0.15 a 2.1-tick spread with 0.05
leaves it over), and the held column at 0.30 with no
re-posts (3% from 5,000-20,000 back, in a 4.4-tick spread) is the same thing done by the flow's
own improvers. Section 11 read its non-monotone held column as the improvers racing the market
orders; this cell is that race with the improvers made to order.

### The stylized facts, and the hump that came back bigger

| | none | half | every cancel |
|---|---:|---:|---:|
| trades (prints) | 34,615 | 35,086 | 35,248 |
| spread, mean | 0.0211 | 0.0195 | 0.0188 |
| share of time at one tick | 35.2% | 38.8% | 40.9% |
| depth at the touch (mean of both sides) | 566 | 1,067 | 5,320 |
| largest level in the top eight | 3,258 (5th) | 71,371 (3rd) | 139,790 (3rd) |
| impact exponent | 0.944 | 0.930 | 0.933 |
| Hurst exponent | 0.339 | 0.322 | 0.311 |
| live orders at the end | 319 | 3,646 | 7,152 |

50,000 events, seed 7, uniform cancels, clean list, as in sections 1-4 and section 11's table.
Prediction 5 failed on one clause of four: the spread narrowed (0.0211 to 0.0188, under the 0.0198
it asked for) but its time at one tick went 35% to 41%, not past 45%; the impact exponent moved
0.011 and H 0.028, inside the 0.05 each was allowed, and both are still under their lines. The
touch is replenished from behind as well as by new arrivals now, and that is worth six points of
time at the floor, not ten. Prediction 6 held: with nothing leaving the book but by trading, the
largest level in the top eight is 139,790 shares, a third bigger than the 102,217 on the stale
list, three ticks out instead of five, and the book holds 7,152 orders. Section 2 called the hump's
magnitude an artifact of agents who never reprice, and section 11 said the mechanism was the
stale list instead. This table settles it: these agents reprice, toward the touch, on every
cancel, and they build the biggest hump in the notes. The hump is made by orders that are never
removed, and whether they move is beside the point. H went down, not up, across every seed (0.38,
0.37, 0.33, 0.47, 0.34 to 0.37, 0.30, 0.31, 0.35, 0.30 at 8,000 events): a touch five thousand
shares deep takes more market orders to move, and when it moves there is a level behind it that
is thicker still.

### Sections 9 and 10, clean

| | spread | live orders | 20,000+ melt | 5,000-20,000 held / melt | traded : cancelled |
|---|---:|---:|---:|---:|---:|
| uniform, stale list (s.9)  | 1.97 ticks | 2,161 |  4.9% | 60% / 61% | 24.3 |
| uniform, clean             | 2.09       |   268 | 16.1% | 54% / 65% |  4.67 |
| focus 0.3, stale list (s.10) | 2.01     | 2,235 | 19.7% | 55% / 65% |  3.19 |
| focus 0.3, clean (s.11)    | 2.40       |   652 | 23.8% | 40% / 64% |  1.78 |

Prediction 7 held, for the wrong reason. The ratio under uniform cancels fell from 24.3 to 4.67
(2 to 6 allowed) and the 20,000+ melt rose from 4.9% to 16.1% (10 to 20%). The arithmetic behind
it took the clean book to be section 11's 652 orders and the queue's share of a uniform draw to
rise 2.6 times; the clean book under uniform cancels is 268 orders, because a uniform stream
removes the deep orders a focused one leaves alone, and the queue's share rose five times. The
live cancels per event tripled as the arithmetic said, and the two factors together are fifteen,
not eight; the ratio landed inside the range because the range was wide. What the table says is
plainer than the arithmetic: on a clean list the uniform ratio is 4.7 and the focused one 1.8, so
section 9's twenty-four to one was mostly the stale list, and section 10's "the placement takes
it from twenty-four to three" was mostly the stale list too. Clean, the placement takes it from
4.7 to 1.8, which is the same direction at a third of the size. Section 8's break-even queue and
markout sign were not rerun; the held column here is section 8's measurement, and it moved six
points under uniform cancels and fifteen under the focus.

### What this does not model

- **A re-post is always one tick, always toward the touch, always the whole remaining size.** A
  real cancel-replace can go either way, by any amount, and is often a size change at the same
  price. The one-tick walk is the smallest model that lets liquidity move instead of vanish, and
  the hump it builds says it is not small enough: with every cancel a re-post nothing ever leaves
  the book but by trading, and a share of re-posts that walk *away* from the touch, or are
  removals, is the dial between this table and section 11's.
- **The half-share cell is one point on that dial, and it is the worst point.** Removals thin
  the book and re-posts into the spread it leaves step in front of the queue. A sweep of the
  share at a rate the book survives, say 0.15 and 0.30, would separate the two effects; this
  section only has them together.
- **Re-posts are free and instant.** A real one is a cancel and a new order, two messages with a
  gateway between them, and section 6's latency sits in that gap. The order under study is still
  protected from the cancel stream, so it never re-posts, and whether it should — give up the
  queue to improve — is section 8's join-or-improve question with the melt and the re-posts both
  on, which has not been run.
- **The uniform-cancel facts table and the focused grid are different cancel streams.** The hump
  in the facts table is built by uniform re-posts at 0.15; the grid's books are built by focused
  ones. The two are each the convention of the sections they rerun, and neither is the other.

## 13. Sweep the re-post share where the book survives, and find the dip never needed an empty book

Section 12 had one cell between none and all. At a cancel share of 0.45 with half the cancels
re-posting, the held fill rate from 5,000-20,000 back was zero — under the 25% with no re-posts
and the 64% with all of them — and the reading was that two things happen at once there: the
removals keep the book empty and the spread wide, and every re-post then lands inside that
spread, one tick in front of the queue, where the next market sell hits it first. Its last words
were that a sweep of the share at a rate the book survives would separate the two, and that it
only had them together. This is that sweep. `replace_share_study.py` runs section 10's short
table — five pads, 45 seeds, 1,000 events, held against melting, focus 0.3, clean list — at
cancel shares of 0.15 and 0.30 with re-post shares of 0.25, 0.50 and 0.75. The end points, none
and all, are section 12's saved cells, read from its file and not rerun; the test file checks
the two files agree on them to the digit. There is no new library code: `simulate()` had the
dial, and what is new is one number beside each cell that section 12's table did not have,
re-posts per trade — live cancels per event times the re-post share, over prints per event —
which is how many improvers the queue has to outlive for every market order that reaches it.
One thing was seen while timing the cells and is reported rather than predicted: at 0.15 with a
half share the warm book holds about 1,700 live orders on two seeds, between the 650 of none and
the 2,900 of all.

Five predictions were written before the grid ran and `share_verdicts()` scores them. All five
failed. Two failed by the width of a bound, one on a cell that 45 seeds cannot tell from noise,
and the other two are the finding: the held fill rate rises with the share at both rates, and
the trade-to-cancel ratio at 0.30 dips at the half share, under the cell with no re-posts at
all, in a book that holds 254 orders.

| cancel share, re-post share | warm spread | live orders | touch depth / orders at it | trades / event | re-posts / trade | 20,000+ melt | 5,000-20,000 melt | 5,000-20,000 held / melt | traded : cancelled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.15, none (s.11) | 2.40 ticks |   652 | —          | 0.67 | —    | 23.8% | 30.3% | 40% / 64% | 1.78 |
| 0.15, 0.25        | 2.13       | 1,101 |   892 / 16 | 0.68 | 0.05 | 23.1% | 28.8% | 52% / 63% | 2.07 |
| 0.15, 0.50        | 1.95       | 1,665 | 1,508 / 29 | 0.69 | 0.11 | 20.3% | 23.2% | 65% / 70% | 2.81 |
| 0.15, 0.75        | 1.83       | 2,275 | 2,773 / 51 | 0.70 | 0.16 | 17.6% | 18.4% | 55% / 56% | 2.96 |
| 0.15, all (s.12)  | 1.74       | 2,915 | 4,344 / 83 | 0.70 | 0.21 | 15.3% | 14.7% | 74% / 72% | 4.51 |
| 0.30, none (s.12) | 4.38       |     9 |    89 / 1.8 | 0.36 | —   | 40.2% | 48.7% |  3% / 72% | 0.73 |
| 0.30, 0.25        | 3.99       |    30 |   162 / 3.6 | 0.46 | 0.16 | 38.9% | 49.4% |  8% / 46% | 0.51 |
| 0.30, 0.50        | 2.45       |   254 |   219 / 4.3 | 0.54 | 0.28 | 40.1% | 59.9% | 16% / 44% | 0.35 |
| 0.30, 0.75        | 1.71       | 1,034 |   651 / 12  | 0.57 | 0.39 | 39.9% | 57.5% | 42% / 42% | 0.50 |
| 0.30, all (s.12)  | 1.34       | 2,188 | 1,769 / 35  | 0.59 | 0.51 | 32.2% | 34.2% | 74% / 75% | 1.72 |

1,000 events to fill, every row on a clean list under a focus of 0.3. The two melt columns are
the share of the queue ahead that left by cancel on the melting side; the ratio is section 10's,
from 5,000 shares back, traded over cancelled in that bucket. The 5,000-20,000 bucket holds 45
to 62 pairs at 0.15 and 32 to 61 at 0.30; the thin end is the 0.30 book with nine orders in it,
where many seeds end the warm-up with one side empty and nothing to join. The 20,000+ row never
fills in any of these cells.

### The held column sees the spread, and the ratio sees the queue's own pads

At 0.30 the held fill rate from 5,000-20,000 back goes 3%, 8%, 16%, 42%, 74% with the share,
monotone and convex as prediction 2 said, and the live orders go 9, 30, 254, 1,034, 2,188: the
book survives from a half share up. The 0.75 cell is at 42% where the prediction asked for over
45%, which is the width of a bound (it failed on that clause and no other), and the shape is the
one the spread sets. The held queue is protected from the cancel stream, so nothing in it ever
re-posts; what decides whether the market sells reach it is how often the spread has room for an
improver from the flow, and the spread goes 4.4, 4.0, 2.5, 1.7, 1.3 ticks. Section 11 read its
non-monotone held column as the improvers racing the market orders, and section 12 built one
improver to order; this column is the race with the spread closing, and the held order wins more
of it at every step. The 1,000-5,000 bucket goes 72%, 61%, 84%, 97%, 100%, the same climb from
the half share up.

The trade-to-cancel ratio from 5,000 back at 0.30 goes 0.73, 0.51, 0.35, 0.50, 1.72. It does not
cross one between the 0.50 and 0.75 shares, where prediction 3 put it; it crosses between 0.75
and all, and before that it falls under the no-re-post cell at every share short of all of them,
lowest at the half (prediction 3 failed). That is section 12's half-share dip, at a rate where the
book is not empty: 254 live orders where the 0.45 cell had eight, a 2.5-tick spread where it had
3.8. The dip is in the ratio and not in the held column because the ratio is measured on the
melting side, and on the melting side the pads in front of us are what the cancel stream draws
from. A pad that is cancelled from our level and re-posted lands one tick in front of us when the
spread has room, as a new order with a new id, and the accounting counts it as cancelled from the
queue ahead — which it is — and then it takes the market sells that would have reached what is
left. In the 5,000-20,000 bucket the queue ahead lost 60% of itself to cancels and 21% to trades
at the half share, against 49% and 36% with none; the fills on the melting side fell from 72% to
44%, and a queue that fills at event 480 stops being cancelled at 480, so the longer waits are
also where more of the queue is drawn. At 0.75 the melting queue fills 42% of the time and the
held one 42%: the melt is worth nothing to the order behind it, because what leaves by cancel
comes back in front. At all of them the spread is 1.3 ticks, the re-posts land behind us at our
price, and the ratio is 1.72. So section 12's "the two effects together" was half right. The
removals are what keep the spread open, and a wide spread is what zeroes the held column — at
0.30 the half share closes the spread to 2.5 ticks and the held fill rises, not falls. The ratio
dips on its own, wherever the spread has room and the cancels are the queue's own, and it needs
no empty book to do it.

At 0.15 the ratio rises at every step, 1.78, 2.07, 2.81, 2.96, 4.51, and stays over one, which
is the half of prediction 3 that held. The re-posts per trade there top out at 0.21, and the
book is 1,100 to 2,900 orders, so the queue of 300 pads is a fifth of what the focus can land on
and its pads are a small share of the improvers. At 0.30 with a share of 0.75 the book is 1,034
orders — the same size as the 0.15 book at a quarter share — and the spread is narrower, 1.7
ticks against 2.1, and the ratio is under its no-re-post cell where the 0.15 one is over. The
difference is 0.39 re-posts per trade against 0.05. Section 12 said which of the two things a
re-post is depends on the spread, not on the message; it depends on the spread and on how many
of the re-posts are the queue's own pads, and the prediction's thresholds for both (a spread over
two ticks and re-posts per trade over 0.5) were the wrong numbers, since the dip is there at 1.7
ticks and 0.39.

### Two cells the prediction got wrong by less than it looks, and one it may not have

Prediction 1 said the held fill rate at 0.15 would be monotone in the share, and it goes 40%,
52%, 65%, 55%, 74%: a ten-point drop at 0.75 on buckets of 54 and 62 pairs, where one binomial
standard error on a fill rate near 60% is six points, with the melting side moving the same way
on the same seeds (70% to 56%). The bucket's composition moves with the touch — the median
shares ahead is 8,418 at 0.75 against 8,156 at the half, because a pad of 8,000 sits behind a
touch that is 2,800 shares deep instead of 1,500 — and the traded share of the queue ahead dips
with it, 65% to 55%. I cannot tell a dip from noise on 45 seeds, and the other clause of the
prediction held: the re-posts per trade at 0.15 are 0.05, 0.11, 0.16, 0.21, under 0.25 at every
share. The honest reading is that the 0.15 column rises with the share and one cell is ten
points low for a reason the next run should settle with three times the seeds.

Prediction 4 put the book at 0.30 with a half share between 300 and 652 orders, from the
removal rate: half of 0.30 live cancels per event is 0.15 removals, which is the rate that left
section 11's clean book at 0.15 with 652. It holds 254 (prediction 4 failed). The removals are
0.15 per event as the arithmetic said, but the arithmetic forgot the other side of the event
mix: at a cancel share of 0.30 the limit orders are 49% of events against 60% at 0.15, so the
passive arrivals are 0.40 per event against 0.48, and the re-posts walk orders to a touch that
prints 0.54 times an event, where a traded order is gone the same as a removed one. The fewer
arrivals on their own would take 652 to about 535; the walk takes it the rest of the way to 254.

Prediction 5 said the 20,000+ melt would fall with the share at both rates. At 0.15 it does,
23.8% to 15.3%, in step with the book going 652 to 2,915 orders; at 0.30 it is 40.2%, 38.9%,
40.1%, 39.9%, 32.2% — flat from none to 0.75 while the book goes from nine orders to 1,034
(prediction 5 failed on that clause; the spread fell and the live orders rose at every step at
both rates). The prediction's mechanism was wrong on its face: a pad that comes back behind us is
still a share that left the queue ahead, and the accounting counts it. What the flat row says is
that the queue's share of the live cancels at 0.30 is 42%, 39%, 40%, 40%, 33% across the dial. In
the nine-order book the queue is nearly everything there is, but it sits behind the flow's
improvers in a 4.4-tick spread, one or two ticks from the touch at a focus weight of 0.3 or
0.09; as the share closes the spread the queue becomes the touch and takes weight one, and the
levels around it fill with the orders the re-posts have been walking in. The two move together
and cancel until the book is 2,000 orders deep. The melting that section 11 called the rate's
work is, at this rate, the rate's: it is 300 live cancels per 1,000 events, and 40% of them land
on us whatever the book around us looks like.

### What this does not model

- **One cell may be noise, and the whole grid is 45 seeds.** The 0.15 column's drop at 0.75 is
  within the error of a fill rate on 60 pairs. The two 0.15 cells at 0.50 and 0.75 at three times
  the seeds is a ten-minute run and would say whether there is a dip to explain.
- **The spread and the share still move together.** Every cell here changes the spread, and the
  held column tracks it. A sweep that holds the spread at two ticks across the dial — more
  passive arrivals as the removals rise — would say how much of the ratio's dip is the spread
  having room and how much is the queue's share of the cancels.
- **The order under study never re-posts.** At 0.30 with a share of 0.75 it fills 42% of the
  time whether the queue melts or not, ~~and the thing a real maker does in that book is improve~~
  (section 15: behind 7,500 shares, by 0.13 of a tick; in front of that the joined queue is worth
  two to three times the improved quote, because the tick buys the first print and the worst
  price). Section 8's join-or-improve table with the melt and the re-posts both on is the run
  that prices that, and it has still not been done.
- **Every re-post is one tick toward the touch.** The dial has one direction. A share that walks
  away, or changes size at the same price, is a different message to the order behind it and the
  accounting here would count it the same way.

## 14. Rerun the 0.15 dip on three times the seeds and split the 0.30 cells by the spread they were placed into, and find the dip was the other cell

Section 13 closed by naming two things it had not run. The first was a cell it could not read: the
held fill rate from 5,000-20,000 back at a cancel share of 0.15 went 40%, 52%, 65%, 55%, 74% with
the re-post share, and the ten-point drop at 0.75 sat on 54 and 62 pairs from 45 seeds, where one
binomial standard error on a rate near 60% is six points. `replace_seed_study.py` reruns the two
0.15 cells at re-post shares of 0.50 and 0.75 with 135 seeds — section 13's 45 and 90 new ones —
and everything else as in its grid: five pads, 1,000 events, focus 0.3, clean list, held against
melting. The first 45 seeds rebuild section 13's cells and the report checks them against its file
before anything else; both are identical to the digit, as are the three 0.30 cells below. The 90
new seeds are a sample section 13 never saw and are reported on their own.

The second was a sweep that holds the spread fixed across the re-post dial, so that what the
spread does to the held column and what the queue's own pads do to the ratio come apart.
`simulate()` has no knob for that. The spread is whatever the flow makes of the arrival, market and
cancel shares, and there is no rate of passive arrivals to turn up against the removals; adding one
would be a new flow, and every number in sections 1-13 is on this one. What there is instead is a
conditioning: every pair in the grid joined the best bid of a warm book, and `MakerOutcome` keeps
that price and the mid at entry, so the spread the order was placed into is twice the mid less the
price, in ticks (`entry_spread_ticks()`), read back from the outcome with no change to the
simulator. The three 0.30 cells at shares of 0.25, 0.50 and 0.75 are rerun with section 13's 45
seeds (it kept bucket tables, not pairs), and each cell's pairs are split by that spread: two ticks
or under against over two. Within a bucket only the re-post share varies. The caveat is built in
and reported beside every number: the spread at entry is the warm book's, so the five pads of one
seed share a bucket and share the horizon's event stream, and a bucket's seeds are its sample, not
its pairs. The standard errors are the binomial ones on pairs and are lower bounds for that
reason; in the 5,000-20,000 bucket it hardly matters, since 166 pairs come from 135 seeds, but in
the 1,000-20,000 range of the split it does. Nine jobs, three minutes on two cores.

Six predictions were written before anything ran and `seed_verdicts()` scores them. Three held
and three failed, one of them by nine tenths of a point on the clause that was the point of the
run, and the number it was written to settle is settled: on 135 seeds the 0.75 cell is 2.7 points
under the 0.50 cell with a standard error of 5.4 on the difference, and on the 90 seeds section 13
never saw the sign goes the other way.

### There was no dip; the half-share cell was five points high

| cancel share 0.15, re-post share | seeds | pairs | held fill | melt fill | traded share | cancelled share | traded : cancelled |
|---|---:|---:|---:|---:|---:|---:|---:|
| 0.50, section 13's seeds | 45  |  54 | 64.8% ± 6.5 | 70.4% ± 6.2 | 65.1% | 23.2% | 2.81 |
| 0.50, 90 new seeds       | 90  | 112 | 58.0% ± 4.7 | 57.1% ± 4.7 | 54.6% | 23.4% | 2.34 |
| 0.50, all                | 135 | 166 | 60.2% ± 3.8 | 61.4% ± 3.8 | 57.9% | 23.3% | 2.49 |
| 0.75, section 13's seeds | 45  |  62 | 54.8% ± 6.3 | 56.5% ± 6.3 | 54.5% | 18.4% | 2.96 |
| 0.75, 90 new seeds       | 90  | 110 | 59.1% ± 4.7 | 60.9% ± 4.7 | 59.6% | 18.6% | 3.21 |
| 0.75, all                | 135 | 172 | 57.6% ± 3.8 | 59.3% ± 3.7 | 57.7% | 18.5% | 3.12 |

5,000-20,000 shares back, 1,000 events, the ± a binomial standard error in points. The difference,
0.75 less 0.50, is −2.7 points on the held side with a standard error of 5.4 (the two cells taken
as independent; they share the main random stream and differ in the re-post draw, so the true
error is if anything smaller), and −2.1 ± 5.3 on the melting side. Half a standard error. The 90
new seeds put the 0.50 cell at 58.0% and the 0.75 cell at 59.1%, so the sample section 13 never
saw has the two cells one point apart in the other order. What section 13's 45 seeds had was not a
low cell at 0.75 but a high one at 0.50: 64.8% against 58.0% on the new seeds, a seven-point draw
on 54 pairs, with the 0.75 cell at 54.8% four points under its own new seeds. The melting side's
"same way on the same seeds" was the same draw — 70.4% on the old seeds, 57.1% on the new.
Prediction 1 asked for the difference within three points under and the new seeds at 0.75 at 60%
or over; the difference is −2.7 and the new seeds are 59.1%, and it failed on the second clause by
nine tenths of a point. Prediction 2 held: both cells between 55% and 72%, the melting side within
eight points of the held side (1.2 and 1.7 points, where section 13 had 5.6 and 1.6 on the old
seeds — the melt at 0.15 is worth about a point to the order behind it at either share).
Prediction 3 held on every clause: 166 and 172 pairs, standard errors of 3.8 points on every fill
rate, 5.4 on the difference, and the difference at half of it.

So the 0.15 held column from 5,000-20,000 back is now 40%, 52%, 60%, 58%, 74%, with the middle
two on 135 seeds and the other three still on 45. It rises from none to the half share and is
flat from the half to 0.75, which is what the warm spread says it should be — 1.95 to 1.83 ticks
is a tenth of a tick, where none to the half is 2.40 to 1.95 — and then jumps 16 points to the
all-re-post cell, which is section 12's, on 61 pairs. The traded share of the queue ahead, which
section 13 read as dipping 65% to 55% with the fill rate, is 57.9% and 57.7% on 135 seeds: the
same number. The ratio from 5,000 back is 2.49 at the half share and 3.12 at 0.75, against 2.81 and
2.96 on 45 seeds, and the column 1.78, 2.07, 2.49, 3.12, 4.51 still rises at every step, which was
the half of section 13's prediction 3 that held and still does. The 20,000+ melt is 20.5% and
17.4% against 20.3% and 17.6%: that row was never in doubt, because it is a sum over 135 and 139
queues of 30,000 shares and not a count of fills.

### The entry spread takes a third of the held column's rise, and the half-share dip survives in both buckets

| cancel share 0.30, re-post share | spread at entry | seeds | pairs | held fill | melt fill | traded share | cancelled share | traded : cancelled |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 0.25 | ≤ 2 ticks | 16 |  32 | 46.9% ± 8.8 | 68.8% ± 8.2 | 35.0% | 51.4% | 0.68 |
| 0.25 | > 2 ticks | 21 |  43 | 25.6% ± 6.7 | 53.5% ± 7.6 | 23.3% | 48.2% | 0.48 |
| 0.25 | all       | 37 |  75 | 34.7% ± 5.5 | 60.0% ± 5.7 | 28.3% | 49.6% | 0.57 |
| 0.50 | ≤ 2 ticks | 28 |  59 | 61.0% ± 6.3 | 71.2% ± 5.9 | 28.0% | 59.4% | 0.47 |
| 0.50 | > 2 ticks | 17 |  36 | 36.1% ± 8.0 | 55.6% ± 8.3 | 22.6% | 53.5% | 0.42 |
| 0.50 | all       | 45 |  95 | 51.6% ± 5.1 | 65.3% ± 4.9 | 26.0% | 57.1% | 0.45 |
| 0.75 | ≤ 2 ticks | 38 |  87 | 71.3% ± 4.9 | 73.6% ± 4.7 | 38.3% | 51.7% | 0.74 |
| 0.75 | > 2 ticks |  7 |  19 | 73.7% ± 10.1 | 73.7% ± 10.1 | 34.2% | 52.3% | 0.65 |
| 0.75 | all       | 45 | 106 | 71.7% ± 4.4 | 73.6% ± 4.3 | 37.6% | 51.8% | 0.73 |

Pairs from 1,000-20,000 shares back, which is wider than section 10's ratio bucket because the
split halves the cells; the 5,000-20,000 version is in the file and is quoted where it differs.
The "all" rows are section 13's cells rerun and pooled, and their 5,000-20,000 rows are its table
to the digit (8.1%, 15.6%, 41.7% held; 0.51, 0.35, 0.50 ratio). The eight seeds missing at 0.25
are the ones whose warm book ended with a side empty, where there was no touch to join. The spread
at entry went where the warm spread said it would, and further: 16 of 37 seeds at or under two
ticks at 0.25 (43%), 28 of 45 at the half (62%), 38 of 45 at 0.75 (84%), where the mean warm
spreads are 4.0, 2.5 and 1.7 ticks. Prediction 4 asked for under 40% at 0.25 and at least eight
seeds in every cell, and it failed on both: 43%, and the wide bucket at 0.75 holds seven seeds, 19
pairs, and a standard error of ten points. That row is in the table and in no sentence below.

The spread bucket is worth what section 13 said the spread was worth. At the two shares where both
buckets have seeds, an order placed into a spread of two ticks or under fills 21 and 25 points
more often than one placed into a wider one from 1,000-20,000 back (46.9% against 25.6% at 0.25,
61.0% against 36.1% at the half), and from 5,000-20,000 back the wide bucket never fills at all —
0 of 21 pairs at 0.25 and 0 of 17 at the half — while the narrow one fills 18.8% and 25.0%. A
queue 5,000 deep placed behind a three-tick gap does not get reached in 1,000 events at this rate,
at any share short of 0.75, because the flow's improvers land in the gap first. Within the narrow
bucket the held column still rises with the share: 46.9%, 61.0%, 71.3% from 1,000-20,000 back, a
rise of 24 points where the pooled rise is 37, and 18.8%, 25.0%, 43.9% from 5,000-20,000, 25
points where the pooled rise is 34. Prediction 5 said under half; it is two thirds and three
quarters, and the prediction failed on that clause, on the wide bucket's rise (48 points, with
seven seeds at its top) and on the 15-point gap at 0.75, where the wide bucket is two points over
the narrow one on those seven seeds. The reading is not that the spread is a third of the held
column. It is that the spread at entry is one instant of it. The horizon is 1,000 events of the
share's own flow, whose mean spread is 4.0 ticks at 0.25 and 1.7 at 0.75, and a one-tick spread
at entry at the 0.25 share is a spread about to reopen: the book there holds 30 live orders, and
the first removal at the touch opens it. Conditioning on the entry spread holds the spread fixed
for the first event and lets the share set it for the next 999, so the two thirds that survive are
the spread over the horizon as much as they are anything else. Section 13's sentence stands — the held queue is protected, nothing in it
re-posts, and what decides whether the sells reach it is the room in front of it — but this run
cannot say how much of that room is the share's and how much is the pads', because the only
spread it can condition on is the one at the door.

The ratio can. Within each bucket the traded-to-cancelled ratio is lowest at the half share:
0.68, 0.47, 0.74 in the narrow bucket and 0.48, 0.42, 0.65 in the wide one from 1,000-20,000
back, and 0.61, 0.36, 0.52 against 0.42, 0.32, 0.37 from 5,000-20,000 (prediction 6 held on every
clause). The dip does not need the spread bucket, so it is not the spread: at a fixed entry spread
the half share still turns the most of the queue's own pads into improvers per market order, 0.28
re-posts per trade against 0.16 at 0.25, and at 0.75 the 0.39 re-posts per trade land behind the
queue more often than in front because the horizon's spread is 1.7 ticks. The wide bucket's ratio
is under the narrow bucket's at every share, by 0.20, 0.05 and 0.09, and that is the spread's
part: a re-posted pad can only step in front of the queue when the spread has room, and an order
placed into room sees more of its pads come back in front. Section 13 said the dip is there
"wherever the spread has room and the cancels are the queue's own", and the two buckets are that
sentence taken one word at a time. The cancelled share of the queue ahead is 59% at the half
share in the narrow bucket against 51% and 52% at the shares either side, which is the same peak
the melting fill rate has (71%, between 69% and 74%): the pads leave fastest at the share where
the most of them come back in front, and the order behind them is not helped by it.

### What this does not model

- **The end points at 0.15 are still 45 seeds.** The column is 40%, 52%, 60%, 58%, 74% with the
  middle two on 135 seeds and the all-re-post cell on 61 pairs. A 16-point step from 0.75 to all,
  after a flat step from the half to 0.75, is nearly three of that cell's own standard errors (5.6
  points on 61 pairs); the same rerun of section 12's 0.15 cell with every cancel a re-post would
  say whether it is a step or another high draw.
- **The entry spread is a snapshot.** `rest_one_order()` keeps the mids over the horizon and not
  the spreads; one more list in its hook would give the mean spread each order actually lived
  under, and conditioning on that is the version of this split that holds the spread fixed for
  1,000 events instead of one. The two thirds of the held column's rise that survived here is
  the first number that run would move.
- **The wide bucket at 0.75 is seven seeds.** A split that needs the wide spread at the high
  share needs more seeds at that cell, not more pads: the five pads of a seed share its book and
  its event stream, and the standard errors on pairs are lower bounds there.
- **The order under study never re-posts.** Section 8's join-or-improve table with the melt and
  the re-posts both on is still the run that prices what a maker does in the 0.30 book, and it
  has not been done.

## 15. Let the order under study improve in the books that re-post, and find the tick buys the first print and the worst price

Every order rested since section 8 has been protected from the cancel stream, so it never re-posts,
and sections 12, 13 and 14 each closed by saying that what a real maker does in the 0.30 book is
improve. Section 8's second table is the price of that choice — join the back of the queue at the
touch, or pay a tick and stand alone at the front of a new level, scored in expected ticks per quote
with the maker rebate in and the fill probability multiplied through — and section 9 ran it with the
queue melting, in the uniform 0.15 book on a stale list, where the break-even moved from 17,600
shares to 18,700. Nobody had run it in a book where cancels re-post. `replace_decision_study.py`
runs it in section 13's grid: cancel share 0.30 at re-post shares of none, half, 0.75 and all, and
0.15 at 0.75 and all, focus 0.3, clean list, 1,000 events to fill. Per seed the warm book is built
once and deep-copied eleven times: one improved quote a tick in front of the best bid with nothing
ahead of it, then section 10's five pads joined behind, held and melting. As in section 8, only the
books whose spread left room for an improver count in the decision, and the count is in the table,
because at a re-post share of all the spread is 1.3 ticks and room is the exception. The 0.30 cells
run 90 seeds and the 0.15 all cell 135; the first 45 seeds of every cell are section 12's or section
13's and the report rebuilds their bucket tables and checks them against the saved files before it
reads anything. All six are identical to the digit. The 135 seeds at 0.15 are there because section
14 left one more cell on 45: its 0.15 column from 5,000-20,000 back was 40%, 52%, 60%, 58%, 74% with
the middle two on 135 seeds and the all cell on 54 pairs, a 16-point step after a flat one. Twelve
jobs, about six minutes on two cores.

Seven predictions were written before anything ran and `decision_verdicts()` scores them. All seven
failed. Two failed by the width of a bound — the step at 0.15 is 12.3 points where the prediction
allowed 12, the break-even at all is 25,400 where it allowed 25,000 — and the other five are the
section: the improved quote is worth +2.03 ticks a quote in the empty book and +0.17 in the deep
one, the half-share book pays it a third of what it pays a queue of 2,000, and its markout is under
its edge in every book that re-posts.

### Join or improve, in six books

| cancel share, re-post share | books with room | improved quote: fills / events / edge / markout / **value** | joined ~2,000 ahead, held / melt | joined ~8,000 ahead, held / melt | break-even, held / melt |
|---|---:|---|---|---|---:|
| 0.30, none | 55 of 90  | 98% / 7 / +1.68 / +1.87 / **+2.03** | 76% +2.30 / 87% +1.25 |  5% +0.06 / 69% +1.72 |    155 /    156 |
| 0.30, half | 56 of 90  | 98% / 6 / +0.84 / +0.38 / **+0.57** | 75% +1.39 / 84% +2.11 | 11% +0.09 / 29% +0.64 |  5,900 / 10,500 |
| 0.30, 0.75 | 41 of 90  | 100% / 7 / +0.43 / +0.39 / **+0.59** | 88% +1.38 / 93% +1.62 | 29% +0.46 / 27% +0.47 |  7,500 /  7,700 |
| 0.30, all  | 19 of 90  | 100% / 6 / +0.21 / −0.03 / **+0.17** | 89% +0.94 / 89% +0.97 | 47% +0.63 / 47% +0.54 | 25,400 / 24,300 |
| 0.15, 0.75 | 29 of 45  | 100% / 4 / +0.52 / +0.33 / **+0.53** | 79% +0.64 / 79% +0.95 | 59% +1.03 / 59% +1.12 | 19,100 / 19,900 |
| 0.15, all  | 76 of 135 | 100% / 5 / +0.47 / +0.29 / **+0.49** | 87% +1.14 / 86% +1.02 | 66% +0.91 / 63% +1.02 | 18,500 / 19,800 |
| 0.15, uniform, stale list (s.9) | 29 of 45 | 100% / — / — / — / **+0.67** | 83% +1.23 / 83% +1.27 | 59% +1.15 / 59% +1.26 | 17,600 / 18,700 |

Values are expected ticks per quote, markout plus the 0.2-tick maker rebate times the fill ratio, as
in section 8. "Edge" and "markout" are the improved quote's, over the books where it filled: the mid
less its price at the fill and 250 events later. The joined columns are the 2,000 and 8,000 pads;
the median shares ahead at those pads run from 2,124 to 3,383 and 8,124 to 9,383 across the cells,
because the touch under the pad is 89 shares in the empty book and 1,769 in the deep one, and the
first row of the all cell — "pad 0" — is a queue of 1,383. Break-evens are section 8's first
crossing of the joined value through the improved one, and every one over 10,000 is an interpolation
between the 8,000 pad and the 30,000 pad that never fills, as section 8's and 9's were.

The improved quote fills in 98% to 100% of the books that gave it room, in four to seven events, in
every cell — that half of prediction 2 held, and nothing in the table is about whether the tick buys
a fill. It is about what the fill is worth. In the empty book it is worth +2.03: the spread is 4.4
ticks, so a quote one tick in front of the best bid still sits 1.7 ticks under the mid, the first
sell that comes through pays that, and the mid then rises another fifth of a tick over the next 250
events, which is section 8's sign — the markout over the edge. In the three books that re-post it is
worth +0.57, +0.59 and +0.17, and the edge goes 0.84, 0.43, 0.21 ticks with the spread, 2.5, 1.7 and
1.3, while the markout gives back 0.46, 0.04 and 0.24 of it. Half a tick of that is arithmetic: the
improver is the best bid while it rests, so its own price is in the mid it is scored against, and
when it fills its level is gone and the bid is the old touch again. The rest is the book's.
Prediction 7 said the improver's markout would be positive everywhere and it is −0.03 at all, where
the quote is filled in six events at an edge of a fifth of a tick and the mid is where it was when
the dust settles; the value there is the rebate and nothing else. The joined queue in that cell is
worth +0.85 to +0.98 from 1,400 to 3,400 ahead and +0.63 from 9,400, on fills of 95%, 95%, 89% and
47%, ~~so the break-even is 25,400 shares — past the 25,000 the prediction allowed by the width of its
bound, and past section 8's 17,600 by nearly half~~ (section 16: with a measured row at 16,000, where
the held order never fills, the crossing is 15,200; the 25,400 was a line through a bucket that is at
zero by 17,400). With every cancel a re-post the re-posts land
behind the queue at its own price (section 12) and the queue is the touch for the whole horizon; the
order behind 9,000 shares fills 47% of the time at a markout of 0.95, the order in front of all of
them fills at once at a markout of nothing, and the one is worth nearly four times the other.

The half-share book is the one the sections before this were about, and it is the clearest case. The
improver is worth +0.57. Joining 2,158 shares behind is worth +1.39 with the queue held and +2.11
with it melting — three to four times the improved quote — and joining 158 or 658 behind is worth
+1.50 and +1.56. The improver fills in six events at an edge of 0.84 and keeps 0.38 of it; the order
2,000 back fills 75% of the time, around event 300, and its markout is +1.71, because what reaches
it is the sell that cleared 2,000 shares, and in this book that sell's mid comes back (section 8's
finding, in a book that re-posts: the 1,000-5,000 bucket's held markout is +1.71 at the half share,
+1.15 at 0.75, +0.78 at all, +3.13 with none). The tick buys the first print and the first print is
the worst price. Prediction 3 put the break-even under 5,000 shares at none, half and 0.75, lowest
at none, and it is 155, 5,946 and 7,472: right in shape and wrong in level at the two shares with
re-posts, because the prediction priced the queue by its fill rate (16% and 42% from 5,000 back) and
not by what a fill from there is worth, and a fill from 2,000 back at a markout of 1.7 is worth more
than a certain fill at 0.4. The break-even at the half is where the 2,000 pad's +1.39 falls to the
8,000 pad's +0.09, which is to say it is where the queue stops filling, as section 13 said it would
at 2.5 ticks of spread; at 0.75 the 8,000 pad fills 29% and is worth +0.46, thirteen hundredths
under the improver, and section 13's last sentence — that the thing a maker does in that book is
improve — is true from 7,500 shares back by that much, and false in front of it by a tick. The melt
at the half share is worth 4,500 shares of break-even (the clause of prediction 4 that held) and
nothing at 0.75 (that clause held too, 7,700 against 7,500, section 13's 42% against 42% read a
third way), and at none it is worth one share, because at none the crossing is between the 124 pad
and the 624 pad, where nothing has had time to melt; the prediction wanted 2,000 shares there and
that clause failed.

The empty book needs its own paragraph, because its break-even of 155 shares is the first crossing
of a column that crosses back. Joined values with the queue held are +2.08, +1.31, +2.30, +0.06 at
124, 624, 2,124 and 8,124 ahead: the quote 2,000 back is worth more than the quote in front of
everything, on a 76% fill and a markout of +2.8, which is section 8's sign at the loudest it has
been in these notes. In a book of nine live orders every queue over a hundred shares is padding —
the natural touch is 89 shares — and 250 events after a sell has cleared 2,000 of it the mid sits
2.8 ticks over the price the order paid, half a tick over where it was when the order joined: the
sell moved the mid and the mid came back past it. So the honest reading of the first row is not
"improve"; it is that the join-or-improve question is about a queue, and that book does not have
one. Of the 90 books, 25 ended the warm-up with one side empty and nothing to join or improve, as
section 13 said of the same cell, and ten more had a touch at a one-tick spread; the 55 with room
are the rest. Prediction 1 had room falling with the share from 80 of 90 at none, and it is 55, 56,
41, 19: flat from none to the half, where the spread goes 4.4 to 2.5 ticks and both leave room, then
down as the spread reaches 1.7 and 1.3. At 0.15 with every cancel a re-post, 76 of 135 books had
room where the prediction said under 60; the mean warm spread there is 1.74 ticks, and a book whose
mean spread is 1.74 ticks ends its warm-up at two ticks or more in 56 books of a hundred.

~~At 0.15 the re-posts do not move the decision. The break-even is 19,100 shares at 0.75 and 18,500 at
all with the queue held, 19,900 and 19,800 melting, against section 8's 17,600 and section 9's
18,700 in the uniform book on a stale list~~ (section 16: with the 16,000 row the held break-evens are
12,200 and 12,400, melting 12,700 and 13,100, and the 17,600 and 18,700 are crossings of the same
kind between the same two pads, in a book that has not been given the row); the improved quote is worth +0.53 and +0.49 against
section 8's +0.67, and the order 8,300 back is worth +1.03 and +0.91 against +1.15. Every number in
sections 8 and 9 was on a different cancel stream from these, and the decision they priced is inside
2,000 shares of the one in a book that re-posts every cancel. The melt is worth 800 to 1,300 shares
of break-even here, as it was worth 1,100 in section 9.

### The 0.15 column's last cell was a step, four points shorter than it looked

| cancel share 0.15, every cancel a re-post | seeds | pairs | held fill | melt fill | held markout |
|---|---:|---:|---:|---:|---:|
| section 12's seeds | 45  |  54 | 74.1% ± 6.0 | 72.2% | +1.11 |
| 90 new seeds       | 90  | 125 | 68.0% ± 4.2 | 65.6% | +1.22 |
| all                | 135 | 179 | 69.8% ± 3.4 | 67.6% | +1.18 |

5,000-20,000 shares back, 1,000 events, the ± a binomial standard error in points. The 0.15 held
column from 5,000-20,000 back is now 40%, 52%, 60%, 58%, 70%, with the last three on 135 seeds and
the first two still on 45. The step from the 0.75 cell's 57.6% is +12.3 points with a standard error
of 5.1 on the difference, 2.4 standard errors: a step, where section 14 could not tell a step from a
draw, and four points shorter than the 16 it was reading. The 90 new seeds are at 68.0%, so section
12's 74.1% on 54 pairs was a high draw of the same kind as section 13's 64.8% at the half share, and
section 14's sentence about it was right as written. Prediction 6 asked for 62-70% on all 135 seeds,
a step of four to twelve points and the new seeds under 72%, and failed by three tenths of a point
on the middle clause. What the column says is what section 13 said of the held order: it is
protected, nothing in it re-posts, and what reaches it is the spread's doing — 2.40, 2.13, 1.95,
1.83, 1.74 ticks — and the last step of the spread, a tenth of a tick, is worth twelve points of
fill where the step before it, also a tenth, was worth none. At all the re-posts land behind the
queue at its own price, and the queue is never improved on by its own pads again; at 0.75 a quarter
of the cancels are removals, the spread is 1.7 ticks, and a pad that comes back lands in front
whenever it has room. The melt column, 72%, 66%, 68%, is under the held one at every row, as it was in section
12's table (72% against 74%) and was not at 0.75 in section 13's (56% against 55%); on 179 pairs the
melt at 0.15 with every cancel a re-post is worth −2 points to the order behind it.

### What this does not model

- **The improver never re-posts either.** It is a tick in front of the touch and it stays there;
  a maker who improved and was then improved on would improve again, ~~and the re-posts in these
  books do exactly that to it~~ (section 16: a re-post from the old touch lands at the improver's
  price, behind it; what steps in front is a fresh limit order inside the spread, in 23% of the
  half-share books with room, and improving again is worth −0.84 a quote in the empty book) — at
  the half share the spread is 2.5 ticks and often has room for a second improver. Section 6's
  latency is the cost of that second message, and it is not charged here.
- **The markout horizon is 250 events in every book.** In the empty book the held markout from
  1,000-5,000 back is +3.13 and in the deep one +0.78, and nothing here says how much of either is
  the 250. A markout at the fill, at 50 events and at 1,000 would say
  how much of the +2.30 is the horizon.
- **The break-evens over 10,000 shares are interpolations across a bucket that never fills.** At
  all and in both 0.15 cells the crossing is between the 8,000 pad and the 30,000 pad, as
  section 8's was; a pad at 16,000 would put a measured row on either side of it.
- **The empty book's column is not monotone and its first crossing is at 155 shares.** That
  number is in the table and in no sentence above that calls it a break-even; a book with nine
  orders in it has no queue to price.

## 16. Let the improver re-post, mark the fills out at three horizons, and find the second message buys the fill six events sooner and three ticks worse

Section 15's improved quote stood a tick in front of the touch and stayed there: when a better bid
landed in front of it, it was in a queue again, and nothing in the project let it do what every
re-posting cancel in sections 12-15 did, which is move. Section 15 closed on that, on a markout
horizon of 250 events that nothing had varied, and on break-evens over 10,000 shares that were
all interpolations between the 8,000 pad and the 30,000 pad that never fills.
`replace_repost_study.py` runs section 15's twelve jobs again — the same six cells, the same
seeds, the same warm books — with three things added per seed. The improver is rested four times:
once as section 15 rested it, and three times as a re-poster that, whenever a better bid stands in
front of it and the spread still has room, sends a cancel-and-replace that lands 0, 1 or 4 events
later a tick in front of whatever the best bid is then (`rest_and_repost()` in
`exchange/queue_position.py`; one message in flight at a time, and a message that lands after the
fill, after the bid in front has gone, or into a spread with no room is dropped). Section 6 priced
latency in microseconds against a taker at 50; this book has no clock, so latency is in events,
and 0 is section 12's free and instant re-post. A sixth pad, 16,000 shares, is joined held and
melting beside section 10's five. And the improvers and the 0, 500 and 2,000 pads have the flow
run 1,000 events past the horizon and their fills marked at 50, 250 and 1,000 events. None of this
draws a random number, so the one-shot improver and the five pads are section 15's runs event for
event, and the report rebuilds all six of section 15's decision tables and all six of its bucket
tables from them and checks them against the saved file to the digit before it reads anything new.
All twelve are identical. Twelve jobs, about seven and a half minutes on two cores.

Eight predictions were written before anything ran and `repost_verdicts()` scores them. Four
held: the one-shot improver is improved on before it fills in 31%, 23%, 15% and 0% of the books
with room across the 0.30 shares; the re-poster at 0 sends 0.35 messages a quote at most and at 4
events 13 of its 34 messages land; the decision at the half share does not move; and the
improver's own markout is flat across horizons. Four failed, and three of the four are the section.

### The improver four ways

| cell, books with room | improver | fills / events / edge / markout / **value** | improved on / moved / ticks paid | gain / per message |
|---|---|---|---|---:|
| 0.30, none, 55 | one-shot | 98% / 7.0 / +1.68 / +1.87 / **+2.03** | 31% / — / — | — |
| | re-post at 0 | 100% / 5.5 / +1.31 / +0.99 / **+1.19** | 31% / 29% / 1.00 | −0.84 / −2.44 |
| | re-post at 1 | 100% / 5.9 / +1.47 / +0.86 / **+1.06** | 31% / 22% / 0.71 | −0.97 / −2.42 |
| | re-post at 4 | 100% / 6.2 / +1.49 / +1.42 / **+1.62** | 31% / 16% / 0.56 | −0.41 / −1.14 |
| 0.30, half, 56 | one-shot | 98% / 6.0 / +0.84 / +0.38 / **+0.57** | 23% / — / — | — |
| | re-post at 0 | 100% / 5.7 / +0.69 / +0.35 / **+0.55** | 23% / 11% / 0.45 | −0.02 / −0.16 |
| | re-post at 1 | 100% / 5.9 / +0.79 / +0.61 / **+0.81** | 23% / 7% / 0.34 | +0.24 / +1.89 |
| | re-post at 4 | 100% / 6.0 / +0.78 / +0.51 / **+0.71** | 23% / 5% / 0.30 | +0.14 / +0.96 |
| 0.30, 0.75, 41 | one-shot | 100% / 6.5 / +0.43 / +0.39 / **+0.59** | 15% / — / — | — |
| | re-post at 0 | 100% / 6.5 / +0.38 / +0.26 / **+0.46** | 15% / 5% / 0.10 | −0.13 / −2.75 |
| | re-post at 4 | 100% / 6.5 / +0.43 / +0.39 / **+0.59** | 15% / 0% / 0.00 | 0.00 / — |
| 0.30, all, 19 | one-shot | 100% / 5.5 / +0.21 / −0.03 / **+0.17** | 0% / — / — | — |
| 0.15, all, 76 | one-shot | 100% / 5.3 / +0.47 / +0.29 / **+0.49** | 9% / — / — | — |
| | re-post at 0 | 100% / 5.2 / +0.43 / +0.25 / **+0.45** | 9% / 3% / 0.05 | −0.04 / −1.50 |

Values are expected ticks per quote with the rebate in, as in section 15, over the books with
room; the one-shot rows are section 15's to the digit. "Improved on" is the share of books in
which a better bid stood in front of the quote at some event before its fill; "moved" the share
in which a re-post landed; "ticks paid" the mean of the final price less the entry price over
the filled quotes; the gain is the re-poster's value less the one-shot's, and "per message" is
the gain divided by the messages sent per quote — the most a maker could pay for the message and
be no worse off than not sending it. At all nothing stands in front of the improver in any of 19
books, since the spread it leaves is 1.05 ticks, and no message is ever sent; at 0.15 the
re-poster moves in one, two and one books, and the rows are in the table because the
reproduction is, not because they say anything.

Prediction 1 held, and the number under it is the one to keep: at the half share the improver is
improved on in 13 of 56 books, and what improves on it is mostly not a re-post. A re-post moves a
tick toward the touch and the improver is the touch, so a re-post from the old touch lands at the
improver's price, behind it, and only an order already there and moved again goes past it;
section 15's closing bullet had the re-posts doing it. What lands in front is a fresh passive
limit order placed inside the spread the improver left, 3.6 ticks wide at none, 2.2 at the half,
1.4 at 0.75, ~~and the 31%, 23%, 15%, 0% is that spread~~ (section 17: it is whether the spread
left room at all — the books placed into three ticks or more are improved on 33% and 34% of the
time at none and at the half, with mean spreads of 5.2 and 4.0, and the two-tick ones 20% and 8%,
when the ask lifts). Prediction 2 then said re-posting would cost
the quote 0.05 to 0.50 ticks at none and at the half, and it failed on both sides: −0.84 at none,
−0.02 at the half. The empty book is the clean reading. In the 16 books of 55 where the
re-poster at 0 moved, the one-shot filled 15 times, at event 13, at an edge of +2.17 and a markout
of +2.97, worth +2.97 a quote; the re-poster filled all 16, at event 7, at an edge of +0.88 and a
markout of −0.12, worth +0.08, having paid 3.44 ticks over 1.19 re-posts per book. The fresh bid
that landed in front of it sat about two ticks over it, the re-post went a tick past that, and the sell that then came through paid the improver's edge and nothing after it — the
same sell that, with the one-shot still a tick off the old touch, cleared the fresh order first,
reached the improver behind it, and left a mid that came back three ticks over its price. The
second message buys the fill six events sooner and three and a half ticks worse. Section 15 said
the tick buys the first print and the worst price; the second tick buys the first print again,
and the price is worse by the width of the spread the first one had been improved into.

That is also why the one-shot was worth what it was. Split the one-shot's +0.57 at the half share
by whether anything stepped in front of it: the 43 books where it filled first, at event 4, are
worth +0.22 a quote, and the 13 where it was improved on and filled behind the improver, at event
13, are worth +1.72. At 0.75 the split is +0.44 against +1.45 on 35 and 6, at 0.15 with every
cancel a re-post +0.45 against +0.84 on 69 and 7. Being improved on is what the improved quote
had going for it: it put the quote in a queue, and in this book a fill from a queue is the fill
worth having. Nothing in the re-poster's columns at the half share says otherwise, and nothing in
them says anything: it moves in 6, 4 and 3 books of 56 at the three latencies, and its gain
there is −0.22, +3.29 and +2.56 a book on samples of that size, which is where predictions 2 and 3
went — the half-share gains are +0.24 at 1 event and +0.14 at 4 against −0.02 at 0, not the
monotone closing the prediction asked for, and they are three and four books. Where the sample is
there, at none, latency does one thing: the message lands in 29%, 22% and 16% of the books as
the fill beats it more often, the loss per landing is the same 3.3 to 3.4 ticks, and the loss
per quote is 0.84, 0.97 and 0.41. A message is worth −2.44 ticks a quote at 0 events and −1.14
at 4. Section 6 had fifteen microseconds worth 80% of the business; here being four events slow
on the second message saves half of what the message costs, because the thing the message does
is take the quote out of the queue the first improver had put it in.

### Three horizons

| cell | order | filled | edge at fill | markout at 50 | at 250 | at 1,000 |
|---|---|---:|---:|---:|---:|---:|
| 0.30, none | improver, one-shot | 54 | +1.68 ± 0.20 | +2.17 ± 0.55 | +1.87 ± 1.19 | +1.98 ± 1.76 |
|            | 2,000 pad, held    | 42 | +1.71 ± 0.19 | +3.06 ± 0.64 | +3.00 ± 0.88 | +3.24 ± 1.49 |
|            | 2,000 pad, melting | 48 | +1.40 ± 0.12 | +2.23 ± 0.40 | +1.46 ± 0.91 | +1.28 ± 1.62 |
| 0.30, half | improver, one-shot | 55 | +0.84 ± 0.10 | +0.33 ± 0.29 | +0.38 ± 0.45 | +0.11 ± 0.66 |
|            | 2,000 pad, held    | 42 | +1.62 ± 0.13 | +2.02 ± 0.26 | +1.65 ± 0.42 | +2.13 ± 0.60 |
|            | 2,000 pad, melting | 47 | +1.32 ± 0.10 | +1.60 ± 0.17 | +2.35 ± 0.47 | +1.85 ± 0.59 |
| 0.30, all  | improver, one-shot | 19 | +0.21 ± 0.06 | +0.03 ± 0.11 | −0.03 ± 0.12 | −0.08 ± 0.14 |
|            | 2,000 pad, held    | 17 | +0.82 ± 0.06 | +1.03 ± 0.12 | +0.85 ± 0.10 | +1.00 ± 0.13 |
| 0.15, all  | improver, one-shot | 76 | +0.47 ± 0.05 | +0.32 ± 0.10 | +0.29 ± 0.13 | +0.11 ± 0.12 |
|            | 2,000 pad, held    | 66 | +1.02 ± 0.05 | +1.39 ± 0.09 | +1.16 ± 0.12 | +1.02 ± 0.11 |

Ticks over the filled quotes, the ± a standard error of the mean, the 250 column section 15's
markout. Prediction 6 said the empty book's +2.30 was a reversion still under way at 50 events
and done by 250 — the 50 at least 0.8 under the 250 — and it failed the other way: +3.06, +3.00,
+3.24. None of the +2.30 is the horizon. The order 2,000 back filled at an edge of +1.71, and
within 50 events the mid was 1.3 ticks further over its price than it was at the fill, and it was
there at 250 and at 1,000; what the horizon adds is the standard error, 0.64 to 0.88 to 1.49,
which is a mean-reverting mid wandering. The same holds at the half share, +2.02, +1.65, +2.13
on an edge of +1.62, and the held order in the deep 0.30 book is within 0.2 of its edge at all three.
The one 2,000-pad column that moves is the 0.15 one: +1.39, +1.16, +1.02 on an edge of +1.02,
which is a bounce of 0.4 ticks at 50 events that is gone by 1,000, so in that book section 15's
+1.16 is 0.14 of a tick of horizon and the honest markout is the edge. Prediction 7 held: the
improver's 1,000 and 50 are within 0.22 of each other in every cell. It fills in four to seven
events on a sell that reaches the front of the book, and there is nothing for the mid to come
back from; the pad's markout over its edge is the sell that cleared 2,000 shares, and that sell's
mid is back inside 50 events.

### A row at 16,000

| cell | 8,000 pad, held / melt | 16,000 pad, held / melt | break-even held, s.15 → now | melt, s.15 → now |
|---|---|---|---:|---:|
| 0.30, none | 5% +0.06 / 69% +1.72 | 0% 0.00 / 45% +0.88 | 155 → 155 | 156 → 156 |
| 0.30, half | 11% +0.09 / 29% +0.64 | 0% 0.00 / 2% +0.02 | 5,900 → 5,900 | 10,500 → 9,000 |
| 0.30, 0.75 | 29% +0.46 / 27% +0.47 | 0% 0.00 / 0% 0.00 | 7,500 → 7,500 | 7,700 → 7,700 |
| 0.30, all  | 47% +0.63 / 47% +0.54 | 0% 0.00 / 0% 0.00 | 25,400 → 15,200 | 24,300 → 14,800 |
| 0.15, 0.75 | 59% +1.03 / 59% +1.12 | 0% 0.00 / 3% +0.04 | 19,100 → 12,200 | 19,900 → 12,700 |
| 0.15, all  | 66% +0.91 / 63% +1.02 | 8% +0.08 / 9% +0.11 | 18,500 → 12,400 | 19,800 → 13,100 |

Fill rate and value at each pad over the books with room; the 8,000 column is section 15's. The
held order 16,000 back never fills in five cells of six and fills 8% of the time in the sixth,
because the touch trades about ten shares an event (section 10) and 1,000 events is 10,000
shares: a queue of 16,000 cannot be cleared inside the horizon, and the held fill rate from 8,000
to 16,000 goes from 47-66% to nothing. Prediction 8 asked for 10-30% at all and failed on its
first clause. So section 15's 25,400 at all was a line drawn from +0.63 at 9,400 to zero at
31,400 through a bucket that is already at zero by 17,400, and with the row there the crossing is
15,200 — ten thousand shares nearer, and under the 17,600 section 15 had it past by nearly half.
The two 0.15 cells go from 19,100 and 18,500 to 12,200 and 12,400, under the 14,000 the
prediction allowed, and section 15's sentence that the re-posts do not move the decision at 0.15
was comparing one interpolation to another: section 8's 17,600 and section 9's 18,700 are
crossings between the same 8,000 and 30,000 pads, and a 16,000 pad has not been run in those
books. The melting order 16,000 back in the empty book fills 45% of the time and is worth +0.88,
half the queue in front of it gone by cancel, which is section 9's melt at its loudest; the cells
with re-posts melt it 16-52% and it fills in at most seven books of 76. Nothing under 10,000
shares moved: the three break-evens there are between the 2,000 and 8,000 pads, where the rows
were measured, and they are the same to the share. Prediction 5 held on the same ground: with the
best of the three re-posters in the one-shot's place at the half share, the held break-even is
4,900 and the 2,000 pad held beats it by 0.58.

### What this does not model

- **The re-poster moves in 6 books of 56 at the half share and 16 of 55 in the empty book.**
  The empty-book numbers are the finding and the half-share ones are a draw. A re-poster that
  improves on entry only when the spread is three ticks or more, or a cell with the spread
  conditioned at entry as section 14 did, would put the mechanism where the sample is (section
  17: they were a draw; on 93 half-share books with three ticks or more of spread the message
  at 0 is worth −0.56 a quote and −2.25 a book it moved in).
- **The message is priced at what it did to the quote, not at a fee.** No venue here charges per
  message and section 6 has no message count; the −2.44 ticks a quote is a break-even, and a
  maker with a cancel-to-fill ratio to keep under would charge it differently.
- **Section 8's and 9's 17,600 and 18,700 are interpolations across the same bucket.** The 0.15
  cells here say the row at 16,000 takes 6,000 to 7,000 shares off that kind of crossing; the
  uniform book on a stale list has not been given the row, so the comparison in section 15 and
  in this section's table is still to an interpolation.
- **1,000 events is 10,000 shares at the touch.** Every held break-even over 10,000 is now a
  crossing to a row that cannot fill inside the horizon, which prices the queue by the window
  and not by the queue. Section 8 ran 4,000 events once; ~~the 16,000 pad on that horizon is the
  number these break-evens are standing in for~~ (section 17: on that horizon there is no number —
  the held order 16,000 back fills 79% to 88% of the time and the joined order is worth more than
  the improver at every pad to 30,000, in all three cells).

## 17. Split the improver by the spread it was placed into and run six pads at 4,000 events, and find the second message costs two ticks a book at the half share too and no queue is too long to join

Section 16 closed on two things it had not run. The re-poster at the half share — the cell
sections 12-15 were about — moved in 6, 4 and 3 books of 56, and its gains there were a draw on
samples of that size; a fresh bid can only step in front of the improver when the spread it was
placed into left room for one, and the section's first closing bullet asked for the improver
tried only where that is so. And the row it had put at 16,000 never filled, because the touch
trades about ten shares an event and 1,000 events is 10,000 shares, so every held break-even over
10,000 in sections 15 and 16 is a crossing to a row the window priced at zero; section 8 ran
4,000 events once, in section 9's uniform book, and nothing re-posting had been given that
horizon. `replace_wide_study.py` does both in one process. It reruns the 0.30 none and
half-share cells on section 16's 90 seeds — the improver four ways and the 0 and 2,000 pads,
marked at three horizons — and splits each by the spread the improver was placed into, two ticks
against three or more, as section 14 split the pads. The spread is read off the improver's own
outcome, since its mid at entry is half the spread it left, and checked against the warm book's
in every book. Then it warms 180 new books at the half share, seeds 90-269, and rests the
improver four ways only in the 61 whose spread was three ticks or more, which is the cell section
16 asked for. And it reruns the three cells whose held break-even was over 10,000 — 0.30 all,
0.15 at 0.75, 0.15 all — on their seeds with the improver and all six pads at 4,000 events, in
the books with room. The first 1,000 events of a 4,000-event run are the same draws as a
1,000-event run, so each pad's fill rate at 1,000 is read off the long run. Before anything new
is read the report rebuilds section 16's four improver rows and two pad markout tables in each
spread cell, and its one-shot row and six rows of fill rates in each long cell, and checks them
against the saved file. All are identical to the digit. Six jobs, 7.1 minutes of CPU on one
core.

Nine predictions were written before anything ran and `wide_verdicts()` scores them. Two held —
the split puts 32 of 56 half-share books and 45 of 55 empty-book ones in the wide bucket, and the
new seeds give 61 — and seven failed. Three of the seven are the section, and one failed by two
hundredths of a tick.

### The improver, split by the spread it was placed into

| cell | spread at entry | books | one-shot: fills / events / edge / markout / **value** | improved on / moved at 0 | re-post gain at 0 / 1 / 4 | joined at the touch, held | joined 2,000 behind, held / melt |
|---|---|---:|---|---|---|---:|---|
| 0.30, none | 2 ticks    | 10 | 100% / 6.9 / +0.70 / +6.25 / **+6.45** | 20% / 20% | −0.65 / −2.15 / −1.40 | +5.65 | +1.11 / +3.63 |
|            | 3 or more  | 45 |  98% / 7.1 / +1.90 / +0.88 / **+1.05** | 33% / 31% | −0.88 / −0.71 / −0.20 | +1.29 | +2.56 / +0.72 |
|            | all (s.16) | 55 |  98% / 7.0 / +1.68 / +1.87 / **+2.03** | 31% / 29% | −0.84 / −0.97 / −0.41 | +2.08 | +2.30 / +1.25 |
| 0.30, half | 2 ticks    | 24 | 100% / 5.5 / +0.40 / −0.69 / **−0.49** |  8% /  0% |  0.00 /  0.00 /  0.00 | +0.97 | +1.03 / +1.47 |
|            | 3 or more  | 32 |  97% / 6.4 / +1.18 / +1.21 / **+1.37** | 34% / 19% | −0.04 / +0.41 / +0.24 | +1.89 | +1.66 / +2.60 |
|            | all (s.16) | 56 |  98% / 6.0 / +0.84 / +0.38 / **+0.57** | 23% / 11% | −0.02 / +0.24 / +0.14 | +1.50 | +1.39 / +2.11 |

Values are expected ticks per quote with the rebate in, as in sections 15 and 16, and the all
rows are section 16's to the digit. The spread is the warm book's at the instant the improver was
placed, so a bucket is a set of seeds and not of pairs, and the joined columns are the same seeds'
pads. At the half share 24 of the 56 books with room were placed into a two-tick spread and 32
into three or more, mean 4.0; in the empty book 10 and 45, mean 5.2.

Section 15's +0.57 at the half share is −0.49 in the 24 two-tick books and +1.37 in the 32 wide
ones. In a two-tick book the improver sits a tick under the ask: its edge is +0.40, it fills in
5.5 events, and the mid is then 0.23 ticks under its price at 50 events, 0.69 at 250 and 1.12 at
1,000. Nothing re-posts in those books, because the tick it left has no room, so the three
re-poster rows are the one-shot's. The order that joined the touch in the same 24 books, a tick
lower and behind the touch's own queue, is worth +0.97. The number under this is the mid: after a two-tick
instant at the half share the mid is 1.1 ticks lower 1,000 events on, and after a wide one it is
where it was, +0.08. The warm book's mean spread in that cell is 2.5 ticks, so a two-tick instant
is a narrow one, and the next thousand events take it back; the improver pays the tick to buy at
the mid of that instant. Prediction 6 had the narrow one-shot under +0.45 and the wide one over
+0.60, and both clauses held with room, −0.49 and +1.37; the clause that failed is further down.
The empty book's ten two-tick books are worth +6.45 to the improver and +5.65 to the joined order,
a mid that rose six ticks in 250 events in ten books of nine orders; the row is in the table
because the split is, and it says what section 15 said of that cell, that there is no queue in it
to price.

Prediction 2 said no two-tick book is improved on, since the improver leaves one tick and
nothing fits in it, and 2 of 24 at the half share and 2 of 10 in the empty book were. The spread
at entry is one instant of the spread the quote lives under — section 14's sentence about the
held fill rate, read on the improver — and the ask lifts. In the empty book the two were
re-posted into and the re-poster paid 3.25 a book for it. Section 16 read the 31%, 23%, 15%, 0%
as the width of the spread the improver left, and the wide buckets say it is not: 33% at none
with a mean spread of 5.2 ticks and 34% at the half with 4.0. Once there is room the share is
the same, and what the 31% and 23% were measuring is how many books had any.

### The re-poster in 93 wide books

| half share, three ticks or more at entry | books | one-shot | at 0: moved / paid / **value** / gain / per message | at 1: moved / **value** / gain | at 4: moved / **value** / gain | moved at 0: n / one-shot / re-poster / per book |
|---|---:|---:|---|---|---|---|
| section 16's seeds          | 32 | +1.37 | 19% / 0.78 / **+1.32** / −0.04 / −0.16 | 12% / **+1.78** / +0.41 |  9% / **+1.61** / +0.24 |  6 / −0.33 / −0.55 / −0.22 |
| 180 new seeds, the 61 wide  | 61 | +1.40 | 28% / 0.79 / **+0.58** / −0.83 / −2.81 | 28% / **+0.49** / −0.92 | 18% / **+0.74** / −0.66 | 17 / +3.35 / +0.38 / −2.97 |
| pooled                      | 93 | +1.39 | 25% / 0.78 / **+0.83** / −0.56 / −1.99 | 23% / **+0.93** / −0.46 | 15% / **+1.04** / −0.35 | 23 / +2.39 / +0.13 / −2.25 |
| empty book, wide, s.16's seeds | 45 | +1.05 | 31% / 1.07 / **+0.17** / −0.88 / −2.49 | 22% / **+0.34** / −0.71 | 16% / **+0.86** / −0.20 | 14 / +2.29 / −0.55 / −2.84 |

"Paid" is the ticks between the entry price and the price at the fill, "per message" the gain
divided by the messages sent per quote, and the last column is the books in which the re-poster
at 0 landed: how many, what the one-shot was worth in them, what the re-poster was, and the
difference. The 61 new books are the cell section 16 asked for. Of 180 warm books at the half
share, 61 had a spread of three ticks or more, and every one of them had room, so the improver
was tried in a third of what was warmed. On those 61 the one-shot is worth +1.40, the old wide
bucket's +1.37 again, and re-posting at 0 is worth +0.58: a gain of −0.83 a quote, which is the
empty book's −0.84 to the hundredth, and −2.97 a book moved in against the empty book's −2.89.
In the 17 books where it moved, the one-shot filled at event 25 at an edge of +2.03 and a
markout of +3.15, worth +3.35, and the re-poster filled at event 13 at an edge of +0.50 and a
markout of +0.18, worth +0.38, having paid 2.82 ticks. Section 16's six books — −0.33 for the
one-shot, −0.55 for the re-poster, −0.22 a book — were a draw, and the draw was in the one-shot's
column: those six are the only sample in the table where being improved on was worth nothing to
the quote that stayed. Pooled over the 93 wide books a message at 0 costs 0.56 a quote and 2.25
a book it moved in, and the most it could be worth paying for is −1.99 ticks. Prediction 4 asked
for 0.05 to 0.50 a quote and 0.5 to 3.0 a book, and failed on the first, −0.56 against the
0.50 it allowed, while the second held at −2.25. Section 16's finding was written about a book of nine orders; it is the
half-share book's too, at the same size, once the sample is where the mechanism is.

Prediction 5 said latency would halve it, as it did in the empty book, and it did not: the
re-poster moves in 23, 21 and 14 books at 0, 1 and 4 events, and the loss per quote is 0.56,
0.46 and 0.35, so four events of delay take 37% off the loss where the empty book's took 51%.
The loss per book moved in is the same at every latency, 2.25, 2.04 and 2.34, and the message
at 4 events still lands 15% of the time, against 16% in the empty book — the half-share quote
fills in 6.5 events, the empty book's in 7.1, and the difference is that the fresh bid in front
of it arrives later here (the one-shot it beat filled at event 23 against 13). Being slow buys
fewer landings and nothing per landing, in both books.

The clause of prediction 6 that failed is the lead. The 2,000 pad held is worth +1.81 in the 93
wide books and the best improver, the one-shot, +1.39, so the lead is 0.42 against the 0.5 the
prediction asked for; melting it is +2.20, a lead of 0.81, and the order that joined the touch
with nothing added, +2.28, leads by 0.89, filling 96% of the time at a markout of +2.22. Where
the improver has room it is worth +1.39, and every way of not paying the tick in the same books
is worth more. Section 15's sentence stands in the bucket it was written about: the tick buys
the first print and the first print is the worst price, and the second tick buys it again.

### Six pads at 4,000 events

| cell, books with room | improver | joined at the touch | 500 behind | 2,000 | 8,000 | 16,000 | 30,000 | held break-even, s.16 at 1,000 → 4,000 |
|---|---:|---|---|---|---|---|---|---:|
| 0.30, all, 19   | +0.17 | 100% +0.94 | 100% +1.04 | 100% +1.12 | 95% +1.51 | 79% +1.24 | 21% +0.36 | 15,200 → none |
| 0.15, 0.75, 29  | +0.53 |  97% +1.28 |  93% +1.10 |  93% +0.91 | 86% +1.45 | 79% +1.68 | 48% +1.11 | 12,200 → none |
| 0.15, all, 76   | +0.49 | 100% +1.34 | 100% +1.44 |  99% +1.41 | 93% +1.47 | 88% +1.43 | 62% +1.14 | 12,400 → none |

| cell | 16,000 held: events / markout | 16,000 melting | 30,000 held: events / markout | 30,000 melting | 8,000 held markout |
|---|---|---|---|---|---:|
| 0.30, all  | 2,234 / +1.37 | 2,059 / +1.47 | 3,378 / +1.50 | 3,209 / +1.67 | +1.39 |
| 0.15, 0.75 | 1,835 / +1.91 | 1,803 / +1.80 | 3,214 / +2.11 | 3,127 / +2.20 | +1.48 |
| 0.15, all  | 1,741 / +1.43 | 1,775 / +1.59 | 2,928 / +1.68 | 2,990 / +1.62 | +1.37 |

Held fill rate and value at each pad over the books with room, at 4,000 events; the melting
column is within five points of the held one at every pad and is in the file. The improver at
4,000 events is the improver at 1,000 to the digit in all three cells, +0.17, +0.53, +0.49: it
fills in five events and the horizon has nothing to add. The pads are another matter. The held
order 16,000 back fills 79%, 79% and 88% of the time, at event 2,234, 1,835 and 1,741, over the
40-75% prediction 7 allowed, and the order 30,000 back fills 21%, 48% and 62% against the 10-40%
asked — 1,000 events was 10,000 shares at the touch, and a queue of 16,000 clears in 1,700 to
2,200 events, which is eight to nine shares an event through it. The 8,000 pad, which filled
47% and was worth +0.63 at all in section 16's table, fills 95% and is worth +1.51. And the
column does not cross. The joined order is worth more than the improver at every pad in every
cell, 30,000 back included: +0.36 against +0.17 at all, +1.11 against +0.53, +1.14 against
+0.49. Prediction 8 asked for break-evens of 18,000 to 28,000 and 17,000 to 26,000, over
section 16's, and there are none to be over them. So the number section 16's closing bullet said
the held break-evens over 10,000 were standing in for does not exist: section 15's 25,400,
section 16's 15,200, section 8's 17,600 and section 9's 18,700 are all crossings of a column
that reaches zero because the window closes on it, and in a window the queue can clear it stays
over the improver out to the longest queue that was padded. What a maker in the deep 0.30 book
gives up by joining a queue of 30,000 is the fill in four books of five, not the tick, and the
quote that waits for the fifth is worth twice the improver. Prediction 9, section 8's sign on the row that fills,
failed by two hundredths: the held markout from 16,000 back is +1.37 against the 8,000 pad's
+1.39 at all, and +1.91 against +1.48 and +1.43 against +1.37 in the 0.15 cells; the 30,000 row
is the highest markout in every column, +1.50, +2.11, +1.68, which is the sign at 4,000 events
as it was at 1,000, and the 0.02 is where it stops being monotone in one cell of 19 books.

### What this does not model

- **The drift after a two-tick instant is measured, not explained.** The mid is 1.1 ticks lower
  1,000 events after a two-tick instant at the half share and six ticks higher after ten of them
  in the empty book. The reading — that a narrow instant in a 2.5-tick book is the bid side
  having re-posted up to the ask, and the touch-focused cancels taking it back — is a reading. A
  split of the narrow books by which side closed the spread over the last of the warm-up would
  settle it.
- **The half-share cell has not been run at 4,000 events.** Its held break-even of 5,900 is
  between the 2,000 and 8,000 pads, where the rows were measured, and the 8,000 pad's +0.09 there
  is an 11% fill in a window; the three cells here say the window is most of what a fill rate
  from 8,000 back is, and the 5,900 may go the way of the 15,200.
- **The message is still priced at what it did to the quote.** −1.99 ticks a message at the half
  share, −2.49 in the empty book; no fee, no cancel-to-fill ratio.
- **23 moved books is the pooled sample at 0, 14 at 4 events.** The per-book loss, 2.25, 2.04
  and 2.34 at the three latencies, is one number inside samples of that size, and the sentence
  that latency buys nothing per landing is that number read three times.

## What isn't modeled

- One symbol, one venue. No routing, no NBBO, no Reg NMS.
- Limit, market, IOC and FOK orders — no stops, icebergs, pegged, or auction orders.
- ~~No opening/closing auction~~ — `src/auction.py` crosses a book at a single price under the
  maximum-volume rule and its tie-break ladder, and section 7 measures what that costs an
  aggressive order against sweeping the same liquidity. It is a separate mechanism, not wired
  into the continuous simulator: sections 1-6 still run a book that never opens or closes.
- ~~No latency~~ — `src/latency.py` puts messages on the wire and the book serves them in
  arrival order; section 6 measures what a 15µs disadvantage does to a market maker. The
  simulator in sections 1-5 still runs with no latency at all, so every number in those sections
  describes a market where everyone is infinitely fast.
- ~~No fees or rebates~~ — `src/fees.py` charges maker-taker and inverted schedules, and
  section 6b shows the rebate is a fifth of the quoted edge and decides whether the slow maker has
  a business at all. Sections 1-5 still trade for free. Self-trade prevention exists now (`participant_id` + `StpPolicy` on every
  order type - see README's Design notes and `tests/test_stp.py`), but no other risk checks
  (position limits, fat-finger checks). The zero-intelligence simulator in sections 1-5 still doesn't
  assign participant identities to its agents, so none of the numbers above exercise it.
- ~~No queue position study~~ — `src/queue_position.py` rests one order at a chosen place in the
  queue and follows it, and section 8 prices time priority at about a tick per 17,600 shares
  ahead. It also finds the adverse-selection sign REVERSED against the textbook account, for a
  reason that is a property of this null model rather than of queueing. Section 9 lets the queue
  in front melt and finds it barely does — 18,700 shares — because a uniform cancel stream eats
  the touch twenty-four times slower than trading does. Section 10 points the cancels at the touch and the ratio falls to
  three; section 11 turns the cancel rate up and it inverts at 0.30 — by which point the rate
  has thinned the book to a third, and by 0.45 to nothing, so the inversion is of an empty
  market. Section 11 also finds the depth hump was mostly the stale cancel list. Section 12 lets
  a cancel be a re-post a tick nearer the touch, and the book keeps its depth at 0.45 with the
  ratio at 0.85; the rate that inverted the empty market does not invert the deep one at 0.30.
  Section 13 sweeps the re-post share at 0.15 and 0.30 and finds the held fill rate rises with
  it at both rates while the ratio at 0.30 dips at the half share, to 0.35 against 0.73 with no
  re-posts, in a book of 254 orders: the dip is the queue's own pads coming back in front of it,
  and it never needed the book empty. Section 15 lets the order under study improve in those
  books and finds the tick is worth the rebate where the re-posts land: +0.57 a quote at the
  half share against +1.4 to +2.1 for joining 2,000 behind, +0.17 with every cancel a re-post,
  and a break-even that goes from 155 shares in the empty book to 25,400 in the deep one.
  Section 16 lets the improver re-post when it is improved on and finds the second message buys
  the fill six events sooner and three and a half ticks worse, −0.84 a quote in the empty book,
  because being improved on had put the quote in a queue and the queue is where the fill worth
  having comes from; the 2,000 pad's markout is at the fill and not the horizon, +3.06, +3.00,
  +3.24 at 50, 250 and 1,000 events; and a measured row at 16,000, where a held order cannot
  fill in 1,000 events, takes the deep book's break-even from 25,400 to 15,200 and the 0.15
  cells' from 19,000 to 12,000. Section 17 splits the improver by the spread it was placed
  into and finds the half share's +0.57 is −0.49 in the two-tick books and +1.37 where there was
  room; puts the re-poster in 93 books with room and finds the second message is the empty
  book's there too, −0.56 a quote and −2.25 a book it moved in; and runs six pads at 4,000
  events in the three cells whose break-even was over 10,000 and finds there is none — the held
  order 16,000 back fills 79% to 88% of the time and the joined order beats the improver at
  every pad to 30,000.
- Agents have no memory, no inventory, and no information — which is exactly what makes it a
  valid null model, exactly what makes the depth magnitudes wrong, and, per section 8, exactly
  why adverse selection comes out with the wrong sign here.
