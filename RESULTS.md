# Results

Three write-ups live in this repo, and they are in two different files because
they answer two different kinds of question.

- **[notes/backtester.md](notes/backtester.md)** — does this strategy make
  money, and how much of the answer is the testing procedure rather than the
  strategy. Twelve sections: costs, significance, walk-forward, position
  sizing, capacity, a 24-asset cross-section and a long/short leg.
- **[notes/exchange.md](notes/exchange.md)** — what a matching engine does to
  order flow. Eight sections: emergent spread and impact, mean reversion,
  venue fees, latency, the opening auction, and what a place in the queue is
  worth.
- **This file** — the one question that needs both halves, and could not be
  asked while they were separate repositories.

Interview notes: [notes/interview-backtester.md](notes/interview-backtester.md),
[notes/interview-exchange.md](notes/interview-exchange.md).

---

## The fill was always a guess. Now it isn't.

Reproduce with: `python fill_realism.py`

Every execution handler in `src/execution.py` prices its own fills. The first
two apply a flat `slippage_bps`. The third replaces that with the square-root
impact law, which is the right functional form and comes with a constant —
`impact_coef`, defaulting to 1.0 — that every firm calibrates on its own fills
and nobody publishes. Section 11 of notes/backtester.md quoted a capacity
number out of that handler, so it quoted a number in units the reader cannot
check.

This repository contains a price-time priority matching engine. So instead of
defending the constant, `src/book_execution.py` sends the orders to the engine:
build a book from the bar's volume, walk it, and take the volume-weighted price
of the resting orders the order actually consumed. Cost stops being a parameter
and becomes a consequence of depth.

SPY, 2015-2024, 2,515 bars, median price $271 and median volume 77M shares. The
book rests 0.2% of a day's volume — about 153,000 shares — at every penny.

### 1. The flat charge is wrong in both directions

| order, % of a day | shares | flat 2bp | square-root law | the book | levels walked |
|---|---|---|---|---|---|
| 0.01% | 7,661 | 2.00 | 3.10 | **0.37** | 1 |
| 0.10% | 76,610 | 2.00 | 5.48 | **0.37** | 1 |
| 0.30% | 229,832 | 2.00 | 8.02 | **0.49** | 2 |
| 1.00% | 766,108 | 2.00 | 13.00 | **1.11** | 6 |
| 3.00% | 2,298,324 | 2.00 | 21.05 | **2.95** | 16 |
| 10.0% | 7,661,080 | 2.00 | 36.79 | **9.41** | 51 |
| 30.0% | 22,983,240 | 2.00 | 62.25 | **27.86** | 151 |

Cost per share, in basis points.

A flat 2 bps on a $271 stock is 5.4 cents, or roughly five ticks. An order the
touch absorbs pays one. So the default slippage assumption **overcharges small
orders by a factor of five**, and keeps charging the same 2 bps for an order
that walks 151 price levels and should cost fourteen times that.

The crossover is the number worth quoting: **a flat book starts costing more
than a flat 2 bps at 1.97% of a day's volume** — 1.5M shares, about $409M of
SPY. Section 1b shapes the book and moves that to 0.39%, so read this one as
the flat-book figure rather than the final answer.
Below that, every cost figure in notes/backtester.md is pessimistic. Above it,
optimistic. The repo's own trade size of 200 shares sits six orders of
magnitude below the crossover, which means the costs charged throughout that
file are conservative, and that is worth knowing in the direction it points.

The square-root law sits above the book at every size tested, by a factor of
eight at the small end and two at the large end. That is not evidence the law
is wrong — its shape is clearly right, the three columns converge in the way a
concave cost curve should — it is evidence that `impact_coef = 1.0` is
aggressive for a name as liquid as SPY. Which is exactly what a constant
nobody publishes is expected to be: a guess, and in this case a conservative
one.

### 1b. The book was not flat either, and that moved the crossover 5x

Reproduce with: `python fill_realism.py` (section 1b)

Section 1 replaced a cost assumption with a depth assumption and called that
progress. It is, but the depth assumption had a second half hiding in it that
I did not notice writing the first version: the book was seeded with the
**same size at every price level**. That says resting at the touch is as
attractive as resting ten ticks behind it, which is backwards. The touch is
where you get filled by whoever knows something, so it is the least attractive
place to leave size, and real books lean the other way — thin in front,
thicker behind.

`shape` sets how hard. Size at the i-th level is proportional to `i ** shape`,
renormalised so the **total** resting size does not change. `shape = 0` is the
old flat book; the handler now ships at 0.5.

I expected that to tilt the cost curve — small orders dearer because the touch
is thinner, large orders cheaper because the back is fatter. **It does not
tilt. It raises cost at every size.**

| order, % of a day | shares | flat 2bp | sqrt law | flat book | shaped book |
|---|---|---|---|---|---|
| 0.01% | 7,661 | 2.00 | 3.10 | 0.37 | **0.37** |
| 0.10% | 76,610 | 2.00 | 5.48 | 0.37 | **0.89** |
| 0.30% | 229,832 | 2.00 | 8.02 | 0.49 | **1.75** |
| 1.00% | 766,108 | 2.00 | 13.00 | 1.11 | **3.82** |
| 3.00% | 2,298,324 | 2.00 | 21.05 | 2.95 | **7.91** |
| 10.0% | 7,661,080 | 2.00 | 36.79 | 9.41 | **17.63** |
| 30.0% | 22,983,240 | 2.00 | 62.25 | 27.86 | **36.65** |

Cost per share in basis points. Both books hold 30,644,200 shares a side — the
same liquidity, differently arranged.

The reason the tilt does not happen is worth being able to say in one line: a
fill price comes off **cumulative** depth, how much is available within n
ticks, and not off the total. Moving size backwards lowers the cumulative at
every level except the last, where the two books are equal by construction. So
the shaped book is reached into further at any size, and the two curves meet
only on an order that sweeps the entire side. There is a test on each half of
that.

**The crossover moves from 1.96% of a day's volume to 0.37%** — $408M of SPY
down to $77M, 5.3x sooner — while the touch thins from 153,221 shares to
16,192 and total capacity does not move at all.

Which means the honest description of `shape` is not the one I first wrote
down. Normalising the total makes the parameter **size**-neutral, not
**cost**-neutral; it still moves cost, and only ever upward. What that buys is
narrower than cost-neutrality but real: the knob is a shape a market-data feed
can show you, and it cannot be turned to make a backtest look cheaper — only
dearer. A parameter that can only hurt the result is a safer thing to leave in
a repository than one that can flatter it.

Two things I would not claim from this:

- **The profile is monotone, and a real book is not.** Depth rises away from
  the touch and then decays further out; `i ** shape` only has the rising half.
  I first wrote here that the rising half is the half that matters short of a
  full sweep. Section 1d measured that and it is wrong: the far half decides
  where the crossover sits, by a factor of twenty.
- **5x on the crossover did not change the conclusion the crossover was for.**
  The capacity ladder barely moves: Sharpe 0.62 → 0.58 at $1bn, and the
  deployed-capital column is identical to the share. Section 1c then takes it
  to 0.57 for the same reason and with the same non-effect on deployment. That is not an
  anticlimax, it is the answer — what strands the capital at $5bn and above is
  the 10% participation cap, not the cost of the fill, so a cost correction
  cannot move it. The 200-share default trade size still sits four orders of
  magnitude below even the shaped crossover.

So the number that was worth quoting changed by a factor of five, and the
number it was quoted in support of did not change at all. Finding that out
cost one parameter and about thirty lines.

### 1c. And it was not the same book every day, which is where the money was

Reproduce with: `python fill_realism.py` (section 1c)

Sections 1 and 1b both fixed **where** the liquidity sits. Neither touched
**when** it is there. The book was rebuilt every bar out of that bar's volume
and otherwise identical: an average day's depth quoted on every day in the
sample, including the ones nobody wanted to quote into.

That is the wrong way round, and the mechanism is a sentence. A market maker
quotes a budget of risk, not a number of shares. When the price is moving
around more, the same number of shares is more risk, so it shows fewer of
them. Depth and volatility move against each other, which is the same fact as
the better known one that spreads widen when vol rises — one relationship seen
from two sides.

`vol_elasticity` puts that in. Resting size at every level is multiplied by
`(typical vol / current vol) ** vol_elasticity`, where current vol is the
trailing 20-bar realized volatility and typical vol is the **expanding median**
of that same series — what a desk sitting at that date would call a normal day,
given only the history it had. The handler reads both out of `get_latest()`, so
a bar that has not been released cannot change a fill that has already printed.
There is a test that truncates the future and checks the price is identical.

Elasticity 1.0 ships, because it is the textbook statement rather than a fitted
number and because the risk-budget argument above predicts exactly that
exponent.

| elasticity | depth it met | cost per share | Sharpe | total return | levels walked |
|---|---|---|---|---|---|
| 0.00 (constant) | 1.00x | 13.76 bps | 0.58 | 121.8% | 57.4 |
| 0.50 | 0.88x | 14.95 bps | 0.58 | 120.1% | 63.0 |
| **1.00 (ships)** | **0.80x** | **16.44 bps** | **0.57** | **118.0%** | **70.0** |
| 2.00 | 0.74x | 19.66 bps | 0.55 | 113.5% | 85.1 |

$1bn, 10% participation, share-weighted. "Depth it met" is the multiplier
averaged over the bars the strategy actually traded, weighted by shares.

**This knob is not like `shape`.** `shape` can only make a fill dearer, so
leaving it switched on cannot flatter a backtest. This one cuts both ways: a
quiet bar now gets a **deeper** book than the constant model gave it, and an
order placed on one fills cheaper than before. Whether it helps or hurts is
therefore not a property of the model at all. It is a property of **when the
strategy trades**, and that has to be measured rather than argued.

Measured, it is one-sided for this strategy, and this is the result:

- Across every bar in the sample the multiplier averages **0.99**. The book has
  not been quietly made thinner; a run that never traded would see no change.
- On the bars this strategy chose to trade it averages **0.80**. The book it
  actually met is a fifth thinner than the one it was being charged for.
- Its fills land at the **64th percentile** of realized volatility, not the
  50th — stable at 0.62 to 0.64 at every AUM level on the ladder, so it is a
  property of the signal and not of the size.

The reason is not subtle once stated, which is what makes it worth stating: a
moving-average crossover fires when a trend breaks, and a trend breaking **is**
a volatility event. The signal is correlated with illiquidity by construction.
Every strategy that trades on price movement has some version of this, and the
constant-depth book cannot see any of it.

**Splitting the 2.68 bps.** It would be easy to over-claim here, because cost
is convex in depth and two different things are being conflated. Running a
**constant** book scaled to that same 0.80x — thinner every single day, but
never thinner on the days that matter — costs 15.93 bps, which is +2.16 of the
+2.68. So **81% of the extra cost is nothing but when this strategy trades**,
and the remaining 19% is the convexity around it. The co-movement is the
effect; the dispersion is a rounding error on it.

Both columns below run at the shipped `shape` of 0.5, so they differ from the
flat-book ladder in section 2 and from each other only in `vol_elasticity`.

| AUM | deployed | Sharpe, constant | Sharpe, elastic | cost, constant | cost, elastic |
|---|---|---|---|---|---|
| $0.1bn | 100% | 0.65 | 0.64 | 3.17 bps | 3.77 bps |
| $1bn | 100% | 0.58 | 0.57 | 13.76 bps | 16.44 bps |
| $5bn | 41% | 0.54 | 0.52 | 17.23 bps | 21.07 bps |
| $20bn | 10% | 0.64 | 0.62 | 18.15 bps | 22.00 bps |
| $100bn | 2% | 0.76 | 0.75 | 19.18 bps | 23.84 bps |

Two things to notice in that table, and the second one matters more.

The cost column rises by 19% to 24% at every rung, which is the point of the
section. The **deployed** column does not move by a single share. That is the
third time in this file that a cost correction has failed to move the capacity
answer, and by now it is not a coincidence but a structural fact worth saying
plainly: what strands capital above $5bn here is the 10% participation cap, and
a participation cap is not a cost. Correcting a cost model cannot move a limit
that was never about cost. Knowing which of your numbers are load-bearing is
most of what a cost study is for.

What I would not claim from this:

- **The elasticity is not estimated from depth data.** It is the exponent the
  risk-budget argument predicts and the one the spread literature reports,
  checked for sensitivity by sweeping it, not fitted to an order book. Fitting
  it needs a depth history this project does not have.
- **The multiplier is clipped to [0.25x, 4.0x].** Twenty days of unusual calm
  inside ten years can put current vol a factor of four below the median, and
  an unclipped elasticity of 1 would then quote four times the real depth on
  the strength of twenty observations. The clip is an admission that the
  relationship was only ever measured in the middle of the distribution.
- **One bar is still one book.** Depth now varies across days and remains a
  single pooled snapshot within one. The intraday version of this effect — the
  book thinning for minutes around a print — needs intraday data.
- **Volume is not adjusted alongside depth.** Real volume *rises* with
  volatility while depth at the touch falls, and only the second half is
  modeled here, so the participation cap is slightly tighter on loud days than
  it should be. It moves nothing in the table above, because the cap only
  binds above $5bn where the deployed column is the answer anyway.

### 1d. The other half of the profile, and what it does to the headline

Reproduce with: `python fill_realism.py` (section 1d)

Section 1b's first caveat was that the profile only has the rising half. It
is worse than a caveat. `i ** 0.5` over 200 levels has its *heaviest* level at
the far edge of the book — level 200 holds 1.5x the flat size, level 1 holds
0.1x — so the ramp was the right shape at the touch and the wrong one
everywhere behind it. Nobody rests size two dollars from a one-cent market.

`decay` is the other half: size at level *i* is `i ** shape * exp(-i / decay)`,
which rises to a peak at `shape * decay` levels and thins out past it. That is
the hump every empirical average book has. `None` is the ramp, exactly, so
every number above is still reachable. The sweep holds `shape` at 0.5 and the
total resting size fixed, as before:

| decay | peak at level | touch | half the size within | level 200 | 0.1% | 1% | 3% | 10% | 30% | crossover |
|---|---|---|---|---|---|---|---|---|---|---|
| none (ships) | 200 | 0.11x | 126 levels | 1.495x | 0.89 | 3.82 | 7.91 | 17.63 | 36.65 | **0.37%** |
| 80 | 40 | 0.38x | 78 | 0.442x | 0.46 | 1.70 | 3.59 | 8.64 | 22.35 | 1.27% |
| 40 | 20 | 0.89x | 46 | 0.087x | 0.37 | 0.99 | 2.05 | 4.95 | 13.48 | 2.90% |
| 20 | 10 | 2.41x | 24 | 0.002x | 0.37 | 0.56 | 1.08 | 2.54 | 6.91 | **7.31%** |

Cost in bps per share by order size as a share of the day's volume, SPY at
$271 and 76.6M shares; touch and level 200 as multiples of the flat per-level
size.

**This is the tilt `shape` was expected to produce and could not.** Section 1b
worked out why shaping the book raises the cost of every order: moving size
backwards lowers cumulative depth at every level but the last. The decay moves
size the other way — out of the tail and into the middle — and that *raises*
cumulative depth at every level a mid-sized order reaches. So large orders get
cheaper. Cheaper than the flat book, past a point: at 30% of the day a decay of
40 pays 13.5 bps against the flat book's 27.9. Small orders are untouched
because the touch is the touch.

And so the crossover — the size above which a flat 2 bps was flattering the
strategy, the number section 1b quoted at 0.39% and $80M — runs from **0.37%
to 7.31%** of a day's volume, $77M to $1.5bn of SPY, as one parameter moves
across a range every value of which is a plausible book. **A twentyfold range
on the headline figure, set by a number nothing in this repository can
observe.** That is the finding, and it is a less comfortable one than 1b's:
the crossover is not a measurement, it is a function of the depth profile, and
the profile is an assumption with two free parameters rather than one.

Which is why `decay` ships off, for the opposite reason `shape` ships on. A
shape can only make the book dearer than flat, so leaving it on is safe. A
decay can make it cheaper, by an amount set by a parameter this repository
cannot pin, and shipping a value from the middle of that range would quote a
crossover that looked measured and was chosen. The ramp is the dearest book of
the family. The one thing it cannot do is flatter the strategy, and the sweep
sits in the results as the error bar on the number.

What does not move, again: the capacity ladder. Deployed capital is a function
of the participation cap and the cap does not know what the book looks like.
Three cost corrections in a row have failed to move it (1b, 1c, and now a
sweep that moves the crossover twenty times over), and that is the sentence
worth taking from the whole of section 1 — **the number that is robust to the
cost model is the one that was never about cost.**

### 2. The capacity number was measuring a cash pile

Same strategy, same AUM ladder, same 10% participation cap as section 11. Only
the fill model changes.

| AUM | days of volume | deployed | square-root Sharpe | book Sharpe | gap |
|---|---|---|---|---|---|
| $0.1bn | 0.00 | 100% | 0.60 | 0.64 | +0.04 |
| $1bn | 0.04 | 100% | 0.49 | 0.57 | +0.08 |
| $5bn | 0.22 | 41% | 0.44 | 0.52 | +0.08 |
| $20bn | 0.89 | 10% | 0.55 | 0.62 | +0.07 |
| $100bn | 4.43 | 2% | 0.73 | 0.75 | +0.03 |

Baseline with no liquidity limit: 0.65. The book column runs at the handler's
shipped settings, which now include both the depth profile of section 1b and
the volatility response of section 1c; it was 0.66 / 0.62 / 0.59 / 0.68 / 0.78
on the flat, constant-depth book this section was first written against.

The fill model moves the Sharpe by +0.03 to +0.08 and never changes a sign, so
the capacity conclusion survives the swap. The interesting result is the one I
was not looking for, and it is in the third column.

**Sharpe falls to 0.44 at $5bn and then rises, to 0.62 and 0.75.** Capacity
does not improve with size. What happens is that the participation cap stops
the orders from filling: at $100bn, 98% of the intended book never reaches the
market. The equity curve is 98% idle cash, the denominator of the Sharpe ratio
collapses, and the statistic starts describing the cash rather than the
strategy. A fill model is being *rewarded* for failing to trade.

So section 11's ladder was only readable up to $1bn, where the book still
deploys. Past that the honest output is not a Sharpe at all — it is the
deployed fraction, which is the capacity number the study was reaching for in
the first place. `interpretable_to()` draws that line and `print_capacity()`
flags every row below it. Both columns of the old table were quietly affected;
running two fill models side by side is what made it visible, because a flaw
that moves both columns the same way looks like a result until something else
is standing next to it.

*Correction, section 8.* The deployed column is right about the direction
and wrong about what it measures. It is one minus the shares still working
when the data ran out, and the order still working on December 30, 2024 was
a sell that was two bars old. So 41%, 10% and 2% are how much of the *last
order* got done, not how much of the book was ever in the market. Averaged
over every bar, the $100bn book was in the market as much as the $100m one
— it was not idle, it was stuck — and the Sharpe rises for a different
reason than the one given here. Section 8 has the right column and the
mechanism. The conclusion that the rows above $1bn are not Sharpe ratios of
this strategy stands.

### 3. How much of this is the one free parameter

`depth_frac` is an assumption, same as `slippage_bps` was. The difference is
what kind: depth is published by venues and carried on every market data
feed, and anyone can look up what rests at the touch in the name they care
about. Cost in basis points is published by nobody. That is the whole claim —
not that this depth is correct, so it gets swept across two orders of
magnitude at $5bn.

| depth_frac | shares a penny | Sharpe | return | levels walked | deployed |
|---|---|---|---|---|---|
| 0.0002 | 15,322 | 0.49 | 90.9% | 189.9 | 16% |
| 0.0005 | 38,305 | 0.44 | 84.0% | 174.2 | 41% |
| 0.0020 | 153,221 | 0.59 | 114.8% | 44.3 | 41% |
| 0.0050 | 383,054 | 0.62 | 121.0% | 18.0 | 41% |
| 0.0200 | 1,532,216 | 0.63 | 124.0% | 4.5 | 41% |

A hundredfold change in depth moves the Sharpe by 0.19, from 0.44 to 0.63. So
the answer is parameter-dependent and the sweep is not decoration — but the
dependence is one-directional and bounded, where `slippage_bps` could be set
to anything.

The row that does not fit is the first one, which posts a *higher* Sharpe than
the thinner-book row below it. That is the same artifact as section 2, showing
up a second time: at the thinnest depth the order walks 190 of the available
200 levels, exhausts the book, and strands 84% of the capital instead of 59%.
More cash, less volatility, better Sharpe. One mechanism explains both
non-monotonicities in this study, which is the main reason I believe the
explanation.

### 4. The venue's cut, which turns out not to matter here

Every order the book handler sends is a market order, so a maker-taker venue
bills 3 mils a share on all of it with no rebate to net against. At $1bn that
is **$1.3M of taker fees over ten years and no change in the Sharpe to two
decimal places.**

A trend follower holding positions for months does not trade enough for fee
tier to matter. Section 5 of notes/exchange.md found fees were a fifth of the
quoted edge for a market maker turning over constantly. Same fee schedule,
same code, two conclusions three orders of magnitude apart — because the fee
is per share and the edge is per holding period, and nothing about the venue
tells you which one you are. That contrast is only available because both
strategies now live in the same repository.

### 5. What the book remembers, and why the formula was dearer

Reproduce with: `python fill_realism.py` (section 5 of the printout)

Every table above rebuilds the book from scratch each bar. A slice that walked
twenty levels on Monday finds all twenty refilled at Monday's prices on
Tuesday, and nothing the strategy does ever moves the price it trades at next.
That is the "remembers nothing" line in the list below, and it is also the
one thing the square-root formula in `execution.py` has that the book did not:
the permanent half of impact. Almgren's split is that part of what an order
pays is temporary (the levels it ate, which refill) and part is permanent (the
price is higher afterwards because the order happened). A fresh book every bar
is a model with no permanent part at all, which made it the obvious suspect
for why section 2 found the book Sharpe *above* the formula's at every AUM.

`persistence` is the share of each slice's displacement — its fill price
against the mid it was sent at — still in the mid when the next bar's book is
built. The second slice of a large order then pays for the first. `recovery`
is the half-life of that carried displacement in bars; `None` never decays,
which is Almgren's permanent impact. One mechanical point that the tests pin:
a slice is charged half of its own permanent displacement on top of what the
book printed, because the permanent part accrues while the slice trades. That
is the trapezoid rule, the half in Almgren's ½γX², and without it a round trip
nets the permanent impact to a *gain* of one slice — a discretisation artifact
that the first version of this section had and that showed up as a 10-year
backtest getting cheaper the more it remembered.

Sweep at the two AUM levels where slicing happens, book at its shipped
settings otherwise:

| AUM | persistence | recovery | Sharpe | sqrt Sharpe | return | cost/slice | own carry | max carried | slices |
|---|---|---|---|---|---|---|---|---|---|
| $1bn | 0 | — | 0.57 | 0.49 | 118% | 16.4 bp | 0.0 | 0 bp | 89 |
| $1bn | 0.33 | never | 0.57 | 0.49 | 119% | 16.3 | −2.9 | 53 | 89 |
| $1bn | 1.00 | never | 0.56 | 0.49 | 120% | 15.9 | −8.8 | 164 | 89 |
| $1bn | 0.33 | 5 bars | 0.55 | 0.49 | 115% | 18.8 | −0.4 | 11 | 89 |
| $1bn | 1.00 | 5 bars | 0.53 | 0.49 | 109% | 23.6 | −1.1 | 32 | 89 |
| $5bn | 0 | — | 0.52 | 0.44 | 100% | 21.1 | 0.0 | 0 | 301 |
| $5bn | 0.33 | never | 0.51 | 0.44 | 100% | 21.3 | −3.2 | 206 | 301 |
| $5bn | 1.00 | never | 0.47 | 0.44 | 99% | 21.9 | −9.7 | 623 | 301 |
| $5bn | 0.33 | 5 bars | 0.47 | 0.44 | 90% | 29.3 | +4.8 | 28 | 301 |
| $5bn | 0.67 | 5 bars | **0.42** | 0.44 | 80% | 37.8 | +9.7 | 56 | 301 |
| $5bn | 1.00 | 5 bars | 0.38 | 0.44 | 70% | 46.1 | +14.5 | 84 | 301 |
| $5bn | 1.00 | 20 bars | 0.44 | 0.44 | 83% | 35.3 | +3.6 | 92 | 301 |

"Own carry" is the share-weighted offset each slice started from, signed
against the order, so a negative number means the handler's own past trading
had on average pushed the price *toward* the slice. Deployed capital is
unchanged on every row.

**Permanent impact is not a cost to a round trip, so it cannot be what the
formula has that the book does not.** With `recovery=None` the cost per slice
barely moves — 16.4 to 15.9 bps at $1bn, 21.1 to 21.9 at $5bn — and own carry
is *negative*: the strategy buys a position over weeks, pushing the mid up
through every slice, then sells it over weeks starting from the mid it pushed
up to. What the entry paid the exit gets back. That is the textbook result
(Huberman and Stanzl 2004: with linear permanent impact, round trips are
free of it) and it is the thing a formula that charges impact per slice,
both ways, gets wrong. The square-root model charges the full
displacement on the way in and the full displacement on the way out. The
book with permanent memory charges it once. **So the gap in section 2 — book
above formula by 0.03 to 0.08 — is not the book being generous. It is the
formula charging the permanent half of impact twice.**

**What the formula is actually modelling is a book that heals in about a
week and keeps half of what you moved.** The transient rows are the ones that
raise cost, because a mid that has recovered by the time the exit arrives does
not give the entry's impact back. At $5bn with a 5-bar half-life the book
crosses the formula between persistence 0.33 and 0.67 (0.47, 0.42 against
0.44), and at a 20-bar half-life it lands on it exactly at persistence 1.0.
The formula's one constant, `impact_coef=1.0`, is therefore equivalent to a
specific pair of book parameters, and that pair is in the plausible range —
the propagator literature puts the surviving fraction at a day's horizon
between a third and two thirds (Bouchaud et al. 2004), with a decay that is
slow but not zero. A constant nobody publishes turns out to be a statement
about resilience that someone has.

**The permanent rows have a number in them that should not be believed, and
it is the reason the knob ships off.** Max carried is 164 bps at $1bn and 623
bps at $5bn — the handler's private mid drifting six percent away from the
tape over a decade, because buys and sells happen into different depth and
the displacements do not cancel. That is not a market; it is what a
never-decaying offset on top of *observed* prices does, and the observed
prices already contain the permanent impact of everything that actually
traded. What a backtest can honestly add is the strategy's own displacement
over the horizon the tape could not have seen it, which is days, not years.
So the transient model is the right one and the permanent one is a limiting
case — but the transient model's two parameters are exactly as unobservable
as `decay` was in 1d, and for the same reason `persistence` ships at 0: the
memoryless book is the one setting that cannot be accused of a chosen
number, and the sweep is the error bar. The direction is at least
one-sided, like `shape` — a positive persistence can only make a one-way
order dearer, and `tests/test_book_execution.py` pins that.

**And, for the fourth time, deployed capital did not move.** Shape, vol
elasticity, decay, now memory: four corrections to the cost of a fill, and
the capacity cap is the same 41% at $5bn on every row of every table. The
participation cap does not know what the book looks like. The number that is
robust to the cost model is the one that was never about cost, and it is the
number to lead with.

### 6. The square root was in the slice, not the order

Reproduce with: `python fill_realism.py` (section 6 of the printout)

Section 5 ended with a sentence I wanted to be able to say: that the formula's
constant is equivalent to a pair of book parameters, so the two execution
handlers are one model in two parametrisations. It was true at one AUM. This
section is what happened when I tried to make it true across sizes, and the
reason it cannot be is a flaw in the formula handler that has been there since
the first commit.

**What `execution.py` actually charges.** The participation handler's docstring
says cost follows a square-root law and cites Almgren. The law in the
literature is a statement about a whole order: an order of Q shares worked
over a day or a week costs about σ√(Q/V) per share, where V is a day's volume
(Almgren et al. 2005, Tóth et al. 2011). What the handler charges is
σ√(q/V) per *slice*, where q is one bar's slice. Those are the same number
only while the order fits in one bar. Past that, every slice is the
participation cap, every slice costs the same, and the cost per share of the
whole order stops depending on how big the whole order is. A position that
takes a day to build and one that takes a month cost the same per share.
That is not the square-root law. It is a flat charge with a square root in
its name.

**The test.** One order of Q shares, from a hundredth of a day's volume up to
three days of it, worked to completion at 10% participation into a book on a
flat tape — same open and same volume every bar, no volatility — so the only
thing that can move the price between slices is what the book remembers of
its own earlier slices. The number reported is implementation shortfall: the
share-weighted fill against the mid the order arrived at. Next to it, what the
formula handler charges the same order, and what the law it is named after
says. Cost in basis points per share, SPY at $271 and 77M shares a day:

| days of volume | 0.01 | 0.02 | 0.05 | 0.10 | 0.20 | 0.50 | 1.0 | 2.0 | 3.0 |
|---|---|---|---|---|---|---|---|---|---|
| book, memoryless (ships) | 3.6 | 5.9 | 10.9 | 17.5 | 17.5 | 17.5 | 17.5 | 17.5 | 17.5 |
| book, persistence 0.33, permanent | 4.3 | 6.8 | 12.7 | 20.3 | 23.3 | 32.2 | 46.7 | 75.9 | 105.0 |
| book, persistence 1.00, permanent | 5.5 | 8.8 | 16.4 | 26.2 | 35.1 | 61.7 | 106.0 | 194.5 | 283.1 |
| book, persistence 0.33, 5-bar half-life | 4.3 | 6.8 | 12.7 | 20.3 | 22.9 | 29.3 | 36.8 | 45.4 | 49.7 |
| book, persistence 1.00, 5-bar half-life | 5.5 | 8.8 | 16.4 | 26.2 | 34.0 | 53.3 | 76.3 | 102.1 | 114.9 |
| book, persistence 1.00, 20-bar half-life | 5.5 | 8.8 | 16.4 | 26.2 | 34.7 | 59.3 | 96.4 | 159.4 | 210.0 |
| **formula, as coded** | 13.0 | 17.6 | 26.6 | 36.8 | **36.8** | **36.8** | **36.8** | **36.8** | **36.8** |
| square-root law, Y = 1 | 11.0 | 15.6 | 24.6 | 34.8 | 49.2 | 77.8 | 110.0 | 155.6 | 190.5 |

Orders up to 0.10 of a day fit in one slice; everything to the right is
sliced. Read across the formula row: 36.8 bps from a tenth of a day to three
days of volume, while the law it cites goes from 35 to 190. The memoryless
book, which is what ships, does the same thing at 17.5. Neither of the two
handlers this repository compares has a cost that grows with the size of a
sliced order, and section 2's capacity ladder was built with both of them.

**The exponent.** Slope of log cost on log size, fitted separately on the
orders that fit in one bar and on the ones that are sliced, because the two
regimes have different causes:

| memory | book, one bar | book, sliced | formula, sliced | law, sliced | implied Y |
|---|---|---|---|---|---|
| none (ships) | 0.68 | **0.00** | **0.00** | 0.50 | 0.20 |
| 0.33, permanent | 0.68 | **0.48** | 0.00 | 0.50 | **0.49** |
| 0.67, permanent | 0.68 | 0.63 | 0.00 | 0.50 | 0.73 |
| 1.00, permanent | 0.68 | 0.71 | 0.00 | 0.50 | 0.96 |
| 0.33, 5-bar half-life | 0.68 | 0.27 | 0.00 | 0.50 | 0.37 |
| 0.67, 5-bar | 0.68 | 0.39 | 0.00 | 0.50 | 0.53 |
| 1.00, 5-bar | 0.68 | 0.45 | 0.00 | 0.50 | 0.68 |
| 0.33, 20-bar | 0.68 | 0.41 | 0.00 | 0.50 | 0.44 |
| 0.67, 20-bar | 0.68 | 0.55 | 0.00 | 0.50 | 0.66 |
| 1.00, 20-bar | 0.68 | 0.63 | 0.00 | 0.50 | 0.86 |

Inside one bar the exponent is 0.68 whatever the memory setting, and it is set
by the depth profile: with `shape=0.5` cumulative depth grows like the
levels walked to the 1.5, so cost grows like size to the 1/1.5. The flat book
would give 1.0 (the test pins that) and the law gives 0.5; the shipped
profile sits between them, a little steeper than the law. Across bars the
profile drops out entirely and memory is the only thing left. A book that
refills completely has an exponent of exactly zero, and so does the formula.

**Persistence 0.33 with no recovery is the square-root law.** Exponent 0.48
against the law's 0.50, and the implied coefficient — book cost over
σ√(Q/V), geometric mean across the sliced orders — is 0.49. The literature
puts Y between a half and one, with Tóth et al.'s estimate near the bottom
of that range. So a book that keeps a third of each slice's displacement and
never gives it back reproduces the empirical impact law in both exponent and
level, on a parameter grid that was chosen in section 5 for a different
purpose. The other permanent rows are too steep (0.63, 0.71: a book that
keeps everything is on its way to linear, which is Almgren's permanent term
on its own) and the 5-bar rows are too shallow (0.27 to 0.45: a book that has
forgotten the first slice by the sixth cannot charge the thirtieth for it).
The 20-bar rows bracket the law, which is what a half-life comparable to the
order's own duration should do.

**So the section 5 sentence has to be weakened, and here is the right
version.** Section 5 found that the formula's Sharpe at $5bn is matched by a
book with a 5-bar half-life and persistence between 0.33 and 0.67. That
equivalence held at one AUM because it had to: the formula is flat in order
size and the book is not, so two curves with different exponents cross once
and are not the same curve. The pair of parameters that reproduces the
*shape* of the law is a different pair — permanent, and a third — and it
charges a three-day order 105 bps where the formula charges 37. The two
handlers are not one model in two parametrisations. One of them is a model
of impact and the other is a constant with a square root in it, and the
5-bar book "matched" it by being wrong in the same amount at one size.

This also reopens section 5's verdict on the permanent rows. They were set
aside there because of the 623-bps drift of the handler's private mid over a
decade, and that argument stands for a *backtest*, where the tape already
contains the permanent impact of everything that actually traded. It does
not stand for a single order over its own execution horizon, which is what
the square-root law describes and what this section measures. The honest
position is that the law is a statement about days and the drift is a
statement about years, and a book whose memory decays on a scale between
the two — the 20-bar rows — is the one that is defensible for both. Its
exponent is 0.55 to 0.63 at the shipped and full persistence, which is a
little above the law, and its Y of 0.66 to 0.86 is in the published range.

**What this changes in the earlier sections.** The capacity ladder in
section 2 compared the square-root handler against a memoryless book. Both
charge a $5bn position the same per share as a $100M one, once sliced, which
means the "book Sharpe" column and the "sqrt Sharpe" column agree about the
one thing that the square-root law says matters most — that a big order is
dearer per share than a small one — by both leaving it out. The deployed-
capital cap is unaffected, for the fifth time: it is set by participation,
not cost. But the Sharpe at $5bn under a book that obeys the law is the
section 5 row with persistence 0.33 and permanent memory, 0.51, not the
memoryless 0.52 — a difference of 0.01, because the strategy's orders at
$5bn are 301 slices spread across a decade and the law bites per order, not
per decade. Which is the right place to end: the fill model that was wrong
about the law was wrong by a basis point of Sharpe for this strategy, and
would be wrong by much more for a strategy that built a position fast.

`metaorder_cost` drives the handler's own book on the flat tape rather than
re-implementing the arithmetic, for the reason every other section gives:
two copies of the mechanism would agree while both drifting. Ten tests, one
of which works the two-slice permanent case by hand to the quarter of a
basis point.

### 7. Charge the order, and the formula lands on the book — at the one AUM where either describes a trade

Reproduce with: `python fill_realism.py` (section 7 of the printout)

Section 6 found the flaw and ended on a prediction. Fix the formula so it
charges the root of the whole order rather than the slice, and the book
whose exponent and coefficient matched the law — persistence 0.33, permanent
memory — should land on it at every AUM, not at the one where two curves with
different exponents happened to cross. This section does the fix and runs
the prediction. The prediction was half right, and the half that was wrong
is the more useful half.

**The fix.** `ParticipationLimitedExecutionHandler` takes `impact_on`.
`"slice"` is what shipped: σ√(q/V) on each bar's slice against that bar's
volume. `"order"` is the law as published: σ√(Q/ADV), where Q is the whole
working order and ADV the trailing 20-day volume, both read once when the
order arrives, charged on every slice until it is done. The coefficient is
left to the caller and the studies use Y = 0.5, which is where Tóth et al.
put it; the shipped default of 1.0 on the slice is unchanged, because every
earlier table was run on it and this section is about what changes. A
handler that estimates σ from a tape with no volatility would charge nothing,
so `sigma_bps` can now be fixed, and the flat-tape test of section 6 is
rerun from the handler itself rather than from the arithmetic replica that
section wrote beside the book. The replica and the handler agree to nine
figures at every size, which is the "two copies of the mechanism" objection
that section ended on, closed.

| days of volume | 0.01 | 0.02 | 0.05 | 0.10 | 0.20 | 0.50 | 1.0 | 2.0 | 3.0 |
|---|---|---|---|---|---|---|---|---|---|
| formula on the slice, Y = 1 (ships) | 13.0 | 17.6 | 26.6 | 36.8 | 36.8 | 36.8 | 36.8 | 36.8 | 36.8 |
| formula on the order, Y = 0.5 | 7.5 | 9.8 | 14.3 | 19.4 | 26.6 | 40.9 | 57.0 | 79.8 | 97.3 |
| book, persistence 0.33, permanent (section 6) | 4.3 | 6.8 | 12.7 | 20.3 | 23.3 | 32.2 | 46.7 | 75.9 | 105.0 |

Exponent across sliced orders: 0.00 on the slice, 0.47 on the order. Not
0.50, because the 2 bps of slippage does not scale with size and pulls the
fitted slope down; with slippage off it is 0.50 to two decimals and a test
pins it. The order form and the book now run within 15% of each other from a
fifth of a day to three days, which they should, since the book's exponent
and implied Y were fitted to be this line. Inside one bar the book is
cheaper — 4.3 bps against 7.5 at a hundredth of a day — because the touch
is deep for a small order and the formula has no touch.

**The ladder.** Section 2 again, under three handlers that are now distinct:
the formula as coded, the formula as the law, and the book that matched it.
Cost is the share-weighted charge per slice in basis points.

| AUM | deployed | Sharpe: slice | order | book | cost: slice | order | book |
|---|---|---|---|---|---|---|---|
| $0.1bn | 100% | 0.60 | 0.63 | 0.64 | 10.6 | 6.2 | 3.7 |
| $1bn | 100% | 0.49 | **0.57** | **0.57** | 28.2 | **15.1** | **16.3** |
| $5bn | 41% | 0.44 | 0.45 | 0.51 | 33.4 | 31.3 | 21.3 |
| $20bn | 10% | 0.55 | 0.41 | 0.59 | 34.0 | 59.5 | 24.6 |
| $100bn | 2% | 0.73 | 0.57 | 0.70 | 37.4 | 119.4 | 47.6 |

At $1bn the law and the book land on each other: 0.57 and 0.57, 15 bps and
16. That is the prediction holding — and it holds for a reason section 6
did not expect. At $1bn the longest order in the run took two bars and most
took one, so the slice and the order are the same quantity and the two
forms of the formula differ only in Y. **The gap section 2 found between
the formula and the book at the readable AUMs was never the slicing. It was
the coefficient.** Y = 1 is twice the empirical value, and at Y = 0.5 the
formula charges a $1bn book 15 bps a slice where the shipped version charged
28, which is 0.08 of Sharpe — the whole of section 2's gap at that AUM.
Section 5 looked for that gap in the book's memory and found a 5-bar
half-life that reproduced it; section 6 showed that match was two different
curves crossing; this is what they were crossing *at*. The book with a third
of persistence and permanent memory, which section 6 chose for its exponent,
also has the law's coefficient, so it agrees with the law at the one AUM
where the law and the book are both describing an order that completes.

Above $1bn they come apart, and the way they come apart is the finding.
At $5bn the law charges 31 bps and the book 21; at $20bn, 60 against 25; at
$100bn, 119 against 48, with the law's Sharpe falling while the book's rises.
The law form charges every slice for the root of the *arrival* size, and at
$20bn the arrival size is a position that takes 41 bars to build and is 90%
never built — the deployed column. A square-root law is an empirical fact
about metaorders that were executed, over a day or a few; applied to an
order of which a tenth ever reaches the market, it charges the tenth that
filled for the nine tenths that did not. The book charges the slices that
happened, and remembers them. Neither is right about an order that does not
complete, because nothing measured on completed orders can be, and section 2
already said those rows are not Sharpe ratios. Which leaves a choice the
handler had to make and the docstring states: the law is applied to the size
the desk committed to when it sent the order, re-based if the order changes
while working. A desk that knew in advance it would get a tenth done would
have sent a tenth, and that is a strategy-sizing question, not a fill-model
one.

*Correction, section 8.* "90% never built" is the deployed column, and the
deployed column is the last order's fill — see the note under section 2.
Over the run the $20bn position was built, every time, in up to 41 bars,
and the book was in the market as much as an unconstrained one. The orders
did complete; they completed late. What the law form charges above $1bn is
still the root of a size that took a month to trade, and the sizing fix is
still the honest one, so the rest of this paragraph stands with "never
built" read as "built over a month".

**What this changes in the earlier sections.** Section 2's "square-root
Sharpe" column at the readable AUMs was a coefficient of 1 on a slice, and
the right number for $1bn is 0.57, not 0.49: the shipped formula overcharged
a billion-dollar book by 13 bps a trade. The deployed-capital cap is
unaffected, for the sixth time. Section 5's "why the formula was dearer" has
its answer in one word, and the word is Y. And the sentence section 5 wanted
to say — that the two handlers are one model in two parametrisations — is
true at exactly one AUM and for one reason, and the reason is not the one
that section proposed. Nothing ships differently: `impact_on` defaults to
`"slice"` and `impact_coef` to 1.0, because changing a default changes every
table above it, and the gap is now measured rather than hidden.

### 8. Send what you can get done — and find the book was never idle, it was stuck

Reproduce with: `python fill_realism.py` (section 8 of the printout)

Section 7 ended on a sizing question. Above $1bn the order sent is a
position that takes a month or more to build, and a desk that knows it will
get a tenth done sends a tenth. So `Portfolio` now takes a liquidity budget:
`max_fill_days` and `participation`, and the position from either sizing
scheme is clipped to days × participation × trailing ADV, the most that the
participation handler can fill inside that many bars. Every order completes
by construction and the question becomes what the strategy earns on the AUM
once it is only allowed to hold the part of it that fits.

Before running that, the column it was going to be read against had to be
checked, and it was wrong. **`deployed` is one minus the shares still
working when the data ran out, over the AUM.** On December 30, 2024 the
order still working was a sell, two bars old, at every AUM above $1bn. So 41% at $5bn,
10% at $20bn and 2% at $100bn are the fraction of *one order* — the last
one — that got done in two days. They are not how much of the book was in
the market. `Portfolio` now records its gross exposure every bar and
`invested()` averages it, against the unconstrained rule's own time in the
market (89%: a crossover rule on a tape that mostly went up is mostly long).

| AUM | deployed, as reported | in the market, time-averaged | longest fill, bars |
|---|---|---|---|
| $0.1bn | 100% | 101% | 1 |
| $1bn | 100% | 107% | 2 |
| $5bn | 41% | 107% | 10 |
| $20bn | 10% | 100% | 41 |
| $100bn | 2% | 101% | 161 |

The $100bn book was in the market exactly as much as the $100m one. It was
never idle. It was *stuck*: a position that takes 161 bars to build takes
161 bars to sell, the next crossover arrives before either is done, and the
book spends the run ramping toward a target it never reaches and then
ramping away from it. Sections 2 and 7 read the Sharpe rising with AUM as
cash in the denominator, and it is not that — at a zero rate a constant
cash fraction does not move a Sharpe at all. What it is: a seven-month
moving average of a crossover signal on a tape that went up is a lagged
buy-and-hold, and buy-and-hold's Sharpe over these ten years is 0.79. The
$100bn row's 0.73–0.75 is that, with the costs taken out. Every ladder
above this one has the right conclusion — those rows are not Sharpe ratios
of this strategy — attached to the wrong mechanism, and the correction is
noted under each.

**Now the sizing rule.** Same ladder, three handlers, the position capped at
five days of 10% participation. `position` is what the budget allowed as a
share of the AUM, on the median bar; `in the market` is relative to the
unconstrained rule.

| AUM | position | in the market | Sharpe: slice | order | book | return: slice | order | book | cost: slice | order | book | longest fill |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| $0.1bn | 100% | 101% | 0.60 | 0.63 | 0.64 | 124% | 130% | 134% | 10.6 | 6.2 | 3.7 | 1 |
| $1bn | 100% | 107% | 0.49 | 0.57 | 0.57 | 99% | 117% | 119% | 28.2 | 15.1 | 16.3 | 2 |
| $5bn | 100% | 107% | 0.44 | 0.45 | 0.51 | 81% | 83% | 100% | 33.4 | 31.3 | 21.3 | 10 |
| $20bn | **34%** | 48% | 0.47 | 0.43 | 0.54 | 44% | 40% | 52% | 35.5 | 43.1 | 23.0 | 16 |
| $100bn | **7%** | 11% | 0.44 | 0.40 | 0.51 | 9% | 8% | 10% | 35.5 | 43.1 | 23.0 | 16 |

Three things in that table.

*The Sharpe stops rising.* Once the book holds only what it can trade, the
$20bn and $100bn rows read 0.54 and 0.51 on the book handler, which is the
$5bn row's 0.51 — the Sharpe of the strategy at a size where it is a
strategy. The costs in the last three columns are identical at $20bn and
$100bn because the position is identical: 5 days × 10% × ADV is the same
share count whatever the AUM, so above the budget every row is the same
trade with more cash beside it. The return column is where the AUM shows
up: 52% on $20bn, 10% on $100bn, against 112% for the stuck book at $20bn
that was "fully invested" because it could not get out.

*Capacity has a number now, and it is a patience.* The budget binds where
the position the AUM asks for exceeds 5 days of participation, which on
this tape is **$12bn** at the median ($10bn in 2015, $14bn in 2024, as SPY's
share volume fell and its price tripled). A day's patience is $2.4bn; a
month's is $48bn. Below the line the strategy earns its full return at its
full-size Sharpe; above it the Sharpe holds and the return on AUM falls as
1/AUM. That is what a capacity curve looks like, and the deployed column was
never going to draw it.

*The law form is the one that pays for patience.* At $20bn the formula on
the order charges 43 bps a slice where the book charges 23, and its Sharpe
is the lowest of the three, because the order is now a five-day metaorder
that completes and the law charges every slice for the root of all five
days. Section 7 said the two agree where an order completes in a bar or
two; a five-day order is where they are supposed to differ, and they do,
with the book cheaper. Which one is right is the question section 6 could
not settle without intraday data, and still cannot.

**How much patience is worth, at $20bn.** The same book, the desk willing
to take longer.

| days to fill | position | in the market | Sharpe: slice | order | book | return, book | cost, book | longest fill |
|---|---|---|---|---|---|---|---|---|
| 1 | 7% | 11% | 0.48 | 0.54 | 0.55 | 12% | 20.3 | 3 |
| 2 | 14% | 21% | 0.46 | 0.49 | 0.53 | 22% | 21.6 | 6 |
| 5 | 34% | 48% | 0.47 | 0.43 | 0.54 | 52% | 23.0 | 16 |
| 10 | 68% | 81% | 0.45 | 0.34 | 0.52 | 76% | 23.0 | 23 |
| 20 | 100% | 100% | 0.55 | 0.41 | 0.59 | 112% | 24.6 | 41 |
| no cap | 100% | 100% | 0.55 | 0.41 | 0.59 | 112% | 24.6 | 41 |

From a day to ten the book's Sharpe sits between 0.52 and 0.55 and the
return climbs with the position, which is the budget doing exactly what it
should: the Sharpe is a property of the strategy and the return is a
property of how much of it you can hold. The order form's Sharpe falls from
0.54 to 0.34 along the same rows, because the longer the metaorder the more
the root of it costs; whether a ten-day metaorder in SPY really costs 43 bps
a slice is the thing the literature disagrees about by a factor of two. The
20-day row is the uncapped row, because at 20 days the budget is $48bn and
nothing at $20bn ever hits it — and its 0.59 is the stuck book's number, a
lagged buy-and-hold with the strategy's costs, which is higher than any
capped row and is not a number to want.

One thing the budget does not do, stated: the longest fill is 16 bars on a
five-day budget, not five. The budget is set against the trailing ADV at the
signal and the fill is capped at 10% of each bar's actual volume, so an
order sent into a quiet fortnight — or a holiday week — takes longer than
the average said it would. A desk would know that too. Nothing ships
differently: both parameters default to None, and every number above this
section was run without a budget. Section 9 makes the budget bind on the
exit as well, and finds out what that is worth.

### 9. Make the budget bind on the way out, and run the rule that flips — the exit shortens by three bars, and the reversal has no capacity to measure

Reproduce with: `python fill_realism.py` (section 9 of the printout)

Section 8 left two things open. The budget bound on the way in only: the
position was capped at what five days of participation could *build*, then
sold at whatever pace the tape allowed, which is how a five-day budget
produced a sixteen-bar fill. And the ladder was long-only, where the worst
order is a position's worth; the long/short version of the rule reverses,
and a reversal is two positions in one order.

**The budget on the way out.** `Portfolio` takes `trim_to_budget`: every
bar, every open position is checked against the budget as it stands — the
same days × participation × trailing ADV, with today's ADV — and anything
over it is sold down, inside the same rebalance band vol targeting uses.
A desk that cannot get out in five days does not own the position. Off by
default; section 8's rows were run with it off. Same ladder, the book
handler, entry-only against trimmed:

| AUM | Sharpe, entry only | trimmed | return, entry only | trimmed | in the market, entry only | trimmed | longest fill, entry only | trimmed | trims | cost, entry only | trimmed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| $0.1bn | 0.64 | 0.64 | 134% | 134% | 101% | 101% | 1 | 1 | 0 | 3.7 | 3.7 |
| $1bn | 0.57 | 0.57 | 119% | 119% | 107% | 107% | 2 | 2 | 0 | 16.3 | 16.3 |
| $5bn | 0.51 | 0.54 | 100% | 104% | 107% | 103% | 10 | 10 | 6 | 21.3 | 20.6 |
| $20bn | 0.54 | 0.52 | 52% | **36%** | 48% | 38% | 16 | **13** | 48 | 23.0 | 21.6 |
| $100bn | 0.51 | 0.50 | 10% | 7% | 11% | 9% | 16 | 13 | 48 | 23.0 | 21.6 |

Below the budget nothing happens, which is the first check. At $20bn the
trim fires 48 times in ten years — about once every seven weeks — and the
reason is not a quiet fortnight here and there. SPY's share volume fell
through the decade as its price tripled, so a position sized to the ADV at
the signal is over the line a few weeks later more often than not, and the
book sells down a little, again and again, into the same falling volume.
That costs a third of the return — 52% to 36% on the AUM — for a Sharpe
that does not move (0.54 to 0.52), and it holds a fifth less of the book.
The longest fill goes from 16 bars to 13, not to 5. The budget is a
statement about the trailing average and the fill is 10% of each bar's
*actual* volume; a trim is an order into the same thin tape as the exit it
is meant to shorten, so it shortens it by what it sold before the signal
and no more. "Hold only what you can get out of" is a discipline that costs
return and buys three bars, on this tape. A desk would still run it,
because the sixteen-bar exit is the one that happens in the week it
matters, and the Sharpe says the return it gives up was the return of
being stuck.

The $5bn row is the one to be suspicious of: six trims, Sharpe up 0.03.
That is noise with a sign, not a result.

**The rule that flips.** `long_short_ladder` runs
`MovingAverageCrossLongShortStrategy` — short where the long-only rule went
flat — on the same ladder, borrow charged at 75bp (the rate `long_short.py`
uses, chosen pessimistically), unconstrained and under the five-day budget.
`position` is what the budget allows, which is the same share count as
section 8's, because the budget caps the position and does not know the
rule reverses.

| AUM | position | Sharpe, free | budgeted: slice | order | book | return, free | book, budgeted | longest fill, free | budgeted | long-only, budgeted | cost, book | borrow paid |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| $0.1bn | 100% | 0.25 | 0.24 | 0.24 | 0.25 | 20% | 20% | 1 | 1 | 1 | 5.9 | 40bp/yr |
| $1bn | 100% | 0.27 | **−0.57** | 0.25 | 0.27 | −9% | −9% | 4 | 4 | 2 | 19.0 | 39 |
| $5bn | 100% | 0.11 | −0.12 | **−0.32** | 0.12 | −40% | −37% | 18 | 18 | 10 | 22.6 | 34 |
| $20bn | 34% | 0.22 | 0.02 | −0.12 | 0.11 | 27% | 7% | 74 | **24** | 16 | 27.0 | 11 |
| $100bn | 7% | 0.35 | −0.03 | −0.18 | 0.06 | 63% | 1% | 531 | 24 | 16 | 40.4 | 2 |

Three things, and the first is the one the section was run for.

*The flip takes twice as long, until the budget binds, and then half again.*
Longest fill, long/short against long-only under the same budget: 4 against
2 at $1bn, 18 against 10 at $5bn, 24 against 16 at $20bn and above. Below
the budget a reversal is two positions' worth of shares into the same
participation, so it takes twice the bars, as it should. At the budget both
rules hold the same capped position and the reversal is two of those: ten
days nominal, 24 actual against the long-only's 16, because both are
stretched by the same quiet weeks and the reversal spends longer in them.
Unconstrained, the reversal at $100bn takes **531 bars** — two years — and
never completes before the next signal, which is section 8's stuck book
twice over: a rule that is always meant to be long or short and is, in
practice, slowly becoming one of them.

*The rule has no capacity, because it has no edge to scale.* Long/short
on SPY over 2015–2024 is Sharpe 0.25 at $100m with a one-bar fill, which is
`long_short.py`'s finding on 24 ETFs read on one: the short leg of a trend
rule on an equity index loses money, and borrow at 75bp is 40bp a year on
top. Capacity is the AUM at which the Sharpe of a strategy stops being the
Sharpe of the strategy, and this one's never was anything to protect. Under
the budget the $20bn book earns 7% on the AUM in ten years and the $100bn
book 1%, at a Sharpe of a tenth: the budget does its job — the return on
AUM falls as 1/AUM above the line, exactly as in section 8 — and the thing
it is scaling is worth nothing. The free rows' rising Sharpe (0.22, 0.35)
is the stuck book again, and this time with a 531-bar fill it is not even
a lagged buy-and-hold, it is a lagged nothing.

*The formula on the order is the law's verdict on reversals, and it is
severe.* The `order` column charges a reversal as one metaorder of two
positions, root of the whole size on every slice, and at $5bn that is
43 bps a slice over 345 slices: a −96% return, the strategy's capital gone.
The slice form at $1bn (−0.57, −52%) is the same thing at a smaller size.
The book handler, which charges each bar's slice against that bar's depth
and lets the book heal, reads 0.12 at $5bn. Section 7 said the two forms
disagree by 2× on a five-day order and the literature does not settle it;
on a ten-day reversal they disagree by the whole strategy, and the same
intraday data would settle both.

What this leaves. The trim sells down and never tops up, so a fixed-size
book that drifted *under* its budget on a loud week is not rebuilt — the
signal did not ask for more, and a budget is a ceiling. The long/short rows
share section 8's one free parameter, the 10% participation, and the flip's
24 bars is at that rate. And the borrow is the only carry charged: the
short's rebate on the proceeds, which at 2023 rates would have paid for the
borrow several times over, is not credited, which flatters nothing here
because the short leg loses before carry.

### 10. Sweep the one free parameter, and bootstrap the sign — aggression is paid in impact, patience in time, and the +0.03 was noise

Reproduce with: `python fill_realism.py` (section 10 of the printout)

Section 9 left two loose ends and named them. The trim ran at 10%
participation, which is section 8's one free parameter and has been 10%
since section 2 because 10% is a round number; and the $5bn row read
+0.03 of Sharpe off six trims, which the text called noise with a sign
without checking. Both are a sweep and a bootstrap away, so here they are.

**The participation sweep.** `participation_sweep` reruns the trimmed
$20bn row — the one where the trim fires 48 times — at every rate from 2%
to 50%, under all three handlers. Participation sits on both sides of the
budget: the position allowed is days × participation × ADV, and the fill
is participation × the bar's actual volume, so a desk willing to be 20%
of the tape holds twice the position of one at 10% and gets out of it at
twice the pace. The prediction going in, from the Oct 22 note, was that
the 20% desk "gets out in half the time and pays for it in impact".

| participation | position allowed | Sharpe: slice | order | book | return, book | longest fill | trims | cost, slice | order | book |
|---|---|---|---|---|---|---|---|---|---|---|
| 2% | 7% | 0.53 | 0.52 | **0.60** | 8% | 13 | 48 | 16.4 | 17.6 | **7.4** |
| 5% | 17% | 0.48 | 0.46 | 0.57 | 20% | 13 | 48 | 24.7 | 26.7 | 13.6 |
| 10% | 34% | 0.42 | 0.40 | 0.52 | 36% | 13 | 48 | 34.1 | 36.9 | 21.6 |
| 20% | 68% | 0.32 | 0.30 | 0.43 | 60% | 13 | 40 | 46.6 | 50.1 | 32.1 |
| 30% | 100% | 0.33 | 0.32 | 0.48 | 90% | 13 | 18 | 56.3 | 57.0 | 38.4 |
| 50% | 100% | 0.25 | 0.30 | 0.43 | 87% | 13 | 1 | 71.7 | 60.5 | 44.1 |

Half of the prediction held. *The longest fill is 13 bars at every rate.*
Not approximately — exactly, because the budget and the fill scale
together and the ratio is what the exit takes: five days of ADV at the
signal, sold at the same share of the actual tape, is thirteen bars when
the tape is thin, whether the share is 2% or 50%. Aggression does not buy
time. It buys position — 7% of the AUM at 2%, all of it at 30% — and the
whole bill for that position is impact. The book handler charges 7 bps a
slice at 2% and 44 at 50%, and the Sharpe goes from 0.60 to 0.43 under it,
0.53 to 0.25 under the formula on the slice. At 30% the budget stops
binding, the trim all but stops firing, and the row is section 7's
unconstrained $20bn book with the costs of being 30% of the tape.

That makes the comparison with section 8 the point of the section. Here
are the two ways of doubling the $20bn book from 34% to 68% of the AUM,
both on the book handler:

| the knob | position | Sharpe | return | cost, bps a slice | longest fill |
|---|---|---|---|---|---|
| patience: 5 days → 10, at 10% (section 8) | 34% → 68% | 0.54 → 0.52 | 52% → 76% | 23.0 → 23.0 | 16 → 23 |
| aggression: 10% → 20%, at 5 days | 34% → 68% | 0.52 → **0.43** | 36% → 60% | 21.6 → **32.1** | 13 → 13 |

**Patience is paid in time and aggression in impact, and they are not the
same bill.** Doubling the book by waiting costs nothing a slice and seven
bars on the worst exit; doubling it by taking more of each bar costs ten
basis points a slice, a tenth of Sharpe, and no bars at all. Section 8
found that capacity is a patience; this finds that the Sharpe of that
capacity is a participation, and that the one free parameter the whole
capacity ladder has run on since section 2 is the one that sets the
Sharpe, not the one that sets the size. A desk that reads 0.52 at $20bn
and 10% is reading a number that would be 0.60 at 2% and 0.43 at 20% on
the same tape with the same rule, and none of the three is more right
than the others. It is a choice, and the ladder should say so.

All three handlers agree on the direction and disagree on the level, by
about a tenth: the book is dearest to a small order and cheapest to a
large one relative to the formula (7 against 16 bps at 2%, 44 against 72
at 50%), which is section 1's finding — the flat charge is wrong in both
directions — showing up as a Sharpe gap instead of a cost gap. The
formula on the order is within two bps of the formula on the slice at
every rate here, because at $20bn under a five-day budget every order is
the same five-day order and the two forms differ only in how they slice
it.

**The bootstrap.** `trim_bootstrap` runs section 9's entry-only and
trimmed books at $5bn and $20bn, takes the two daily return series, and
hands them to `significance.paired_difference` — the stationary bootstrap
from the parameter-grid study, both series resampled on the same days, so
the interval is on the difference and not on two Sharpes that happen to
share a market.

| AUM, book handler | Sharpe, entry only | trimmed | difference | 95% interval | P(diff ≤ 0) | days the two books differ |
|---|---|---|---|---|---|---|
| $5bn | 0.51 | 0.54 | +0.03 | [−0.02, +0.09] | 13% | 1,037 |
| $20bn | 0.54 | 0.52 | −0.02 | [−0.22, +0.18] | 55% | 1,893 |

*The +0.03 was noise, and so was the −0.02.* Section 9's instinct was
right at $5bn: six trims, a difference whose interval straddles zero,
and a sign that 13% of resamples flip. It was also right at $20bn without
saying so — the trimmed book holds a fifth less and the two curves differ
on three quarters of the days, so the interval is four times wider and
the sign is a coin flip at 55%. The thing section 9 could say about the
trim, and still can, is what it does to the return (a third of it) and the
exit (three bars); what it does to the Sharpe is not distinguishable from
nothing at either AUM, on ten years of one tape.

What this leaves. The participation sweep is one AUM, and the rate at
which the budget stops binding (30% here) is a function of the AUM and
the tape, not a constant. Impact at 30% or 50% of the tape is outside
anything the depth profile of section 1c was fitted on; those rows are
the handler extrapolating, reported because the sweep should run until
the budget stops binding and not because a desk would trade there. And
the bootstrap's block length is the parameter grid's 20 days; the trim
fires every seven weeks, so a longer block would widen both intervals,
which moves neither conclusion.

### 11. Run the whole surface, and find capacity was never an AUM — past the knee every cell at a rate is the same dollars

Reproduce with: `python fill_realism.py --section 11` (section 11 of the
printout; the flag re-runs one section and merges it into the results file,
leaving the others as they were)

Section 10 ended on the sentence that the capacity ladder's Sharpe is the
participation it was run at, which makes a ladder — one axis, AUM, with
the rate hidden inside the handler — the wrong shape for the claim. This
runs the two-axis version: section 9's trimmed book, book handler, five-day
budget, at seven AUMs from $100m to $100bn and the six rates of section
10, 42 cells. The prediction written down before it ran: at each rate, the
Sharpe falls with AUM only until the budget binds, and is flat beyond,
because past that point the position is days × rate × ADV whatever the
AUM says, so the slices, the fills and the exits are the same run and the
extra AUM is cash, which a Sharpe does not see. If that holds, every
column is a staircase with one step and the surface collapses to the rate.

`capacity_surface` runs the grid. `surface_knees` reads off, per rate,
the first rung the budget binds on — the smallest AUM holding less than
the whole — and the spread of the Sharpes from there up, which is the
number that says whether the prediction held.

**The surface.** Sharpe, then the share of the AUM the budget let the
desk hold:

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $100m | 0.64 | 0.64 | 0.64 | 0.64 | 0.64 | 0.64 |
| $1bn | 0.63 | 0.60 | 0.57 | 0.56 | 0.56 | 0.56 |
| $2bn | **0.60** | 0.58 | 0.56 | 0.51 | 0.51 | 0.51 |
| $5bn | 0.62 | **0.56** | 0.54 | 0.48 | 0.46 | 0.44 |
| $10bn | 0.61 | 0.58 | **0.50** | 0.47 | 0.43 | 0.41 |
| $20bn | 0.60 | 0.57 | 0.52 | **0.43** | 0.48 | 0.43 |
| $100bn | 0.60 | 0.56 | 0.50 | 0.42 | **0.42** | **0.40** |

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $100m | 100% | 100% | 100% | 100% | 100% | 100% |
| $1bn | 100% | 100% | 100% | 100% | 100% | 100% |
| $2bn | **68%** | 100% | 100% | 100% | 100% | 100% |
| $5bn | 27% | **68%** | 100% | 100% | 100% | 100% |
| $10bn | 14% | 34% | **68%** | 100% | 100% | 100% |
| $20bn | 7% | 17% | 34% | **68%** | 100% | 100% |
| $100bn | 1% | 3% | 7% | 14% | **20%** | **34%** |

Bold is the knee: the first rung at which the desk holds less than it
asked for. And from the knee up, per rate:

| rate | knee AUM | holds | Sharpe, last rung that fits | Sharpe past the knee | spread | ten-year P&L past the knee, every rung |
|---|---|---|---|---|---|---|
| 2% | $2bn | 68% | 0.63 | 0.60–0.62 | 0.02 | **$1.68bn** |
| 5% | $5bn | 68% | 0.58 | 0.56–0.58 | 0.02 | **$3.94bn** |
| 10% | $10bn | 68% | 0.54 | 0.50–0.52 | 0.02 | **$7.18bn** |
| 20% | $20bn | 68% | 0.47 | 0.42–0.43 | 0.01 | $11.95bn → $12.25bn |
| 30% | $100bn | 20% | 0.48 | 0.42 | — | $18.21bn |
| 50% | $100bn | 34% | 0.43 | 0.40 | — | $27.24bn |

**It held, and more exactly than a Sharpe can show.** The spread past the
knee is two hundredths at most. The dollars are tighter than that: at 2%
the book makes $1,684.6m over the ten years at $5bn, at $10bn, at $20bn
and at $100bn — the same number to the dollar — and at 5% it is
$3,939.6m at every rung from $10bn up, at 10% $7,178.8m. The knee rung
itself is not quite there yet (40 trims against 48, the budget binding on
most orders rather than all), and the rung after it is, and from there up
the AUM is a number on the account statement. The two hundredths the
Sharpe moves is the cash: the daily return divides the same P&L by an
equity that drifts with it, and a $100bn book drifts less. So the surface
is not a surface. Past the knee it is six numbers, one per rate.

**Where the knee is.** It lands at the same rung in every column: the AUM,
in billions, equal to the rate in points — $2bn at 2%, $5bn at 5%, $10bn
at 10%, $20bn at 20% — and at the same 68% each time, because the budget
is five days of the rate's share of ADV and nothing else. On this tape a
point of participation and a week buys five days of 1% of 80 million
shares at the $169 they cost in January 2015: $0.68bn of position per
point, which is the 68% of a billion the knee sits at. That is the
capacity statement, and it has no Sharpe in it.

**And on the near side of the knee, the other axis stops mattering.** At
$1bn the Sharpe reads 0.56 at 20%, 30% and 50% alike: a $1bn order fills
inside one bar at a fifth of SPY's volume, and a desk that is willing to be
half the tape gets the same fill as one that is willing to be a fifth,
because the order is gone before the difference arises. Below the knee the
participation is slack; above it the AUM is. Each axis bites on one side,
and the knee is where they hand over.

**So the honest capacity claim.** Not "$12bn at a week" (section 8) and
not "$12bn at 10% and a week" (what section 10 asked for) but: at 10% of
the tape and a five-day budget, this rule takes $7.2bn off ten years of
SPY at a Sharpe of 0.50, from any AUM above $10bn; at 2% it takes $1.7bn
at 0.60; at 50% it takes $27bn at 0.40. The rate you choose is the trade
between the two columns. The patient desk has the best Sharpe and the
smallest P&L, which is the thing a Sharpe never says about capacity: it
is a ratio, and the desk is paid in the numerator.

The one cell that wobbles is $20bn at 30%, 0.48 against 0.43 either side
of it — a book that fits whole but only just, 34 of its orders capped and
18 trimmed, the knee's own neighbour. The sweep ran to 50% for the reason
section 10 gave, that the budget should stop binding somewhere in the
grid, and the depth profile was not fitted at those rates, so the 30% and
50% columns are the handler extrapolating.

### 12. Put a fee on the surface, and find the manager is paid on the denominator

Reproduce with: `python fill_realism.py --section 12` (section 12 of the
printout; arithmetic on section 11's cells, no new runs)

Section 11 ended on the sentence that the desk is paid in the numerator.
This asks what the *manager* is paid in, because the fee is the one number
that turns the Sharpe-versus-P&L trade into something a desk recognizes.
Two-and-twenty on every one of the 42 cells: 2% a year of the capital for
the ten years, and 20% of whatever gross is left after that. The ten years
are taken as one lump — no yearly crystallization, no high-water mark —
which is the floor on the incentive fee, since a real one is paid in the up
years and not refunded in the down ones. And it is charged twice: once on
the AUM the investor committed, which is what the fee actually says, and
once on the position the budget let the desk hold (`position_share` of
the AUM), which is what section 11 found the P&L comes from.

**On the AUM, the two sides part at the knee.** The investor's net, $m:

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $1bn | 794 | 843 | 789 | 781 | 781 | 781 |
| $2bn | **949** | 1,547 | 1,552 | 1,396 | 1,382 | 1,378 |
| $5bn | 549 | **2,164** | 3,347 | 3,201 | 3,066 | 2,941 |
| $10bn | −311 | 1,555 | **3,796** | 5,682 | 5,426 | 5,215 |
| $20bn | −2,307 | −52 | 2,550 | **6,367** | 11,163 | 10,795 |
| $100bn | −18,276 | −16,021 | −12,781 | −7,711 | −1,753 | 5,822 |

and the manager's take, same cells:

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $2bn | 636 | 786 | 787 | 748 | 745 | 744 |
| $10bn | 1,996 | 2,385 | 2,945 | 3,416 | 3,352 | 3,300 |
| $20bn | 3,992 | 3,992 | 4,630 | 5,584 | 6,783 | 6,691 |
| $100bn | 19,960 | 19,960 | 19,960 | 19,960 | 19,960 | 21,416 |

Bold is the knee from section 11, and in every column where the knee is on
the surface it is also the investor's best AUM: past it the gross is flat
to the dollar and the management fee keeps growing at 2% of AUM a year, so
the net falls in a straight line, and reaches zero at gross ÷ (2% × ten
years) — $8.4bn at 2%, $19.7bn at 5%, $36bn at 10%, $61bn at 20%,
three to four times the knee at every rate (4.2× at 2%, 3.1× at 20%). The manager's best
AUM is the top of the surface in every column, because a fifth of a flat
profit plus two percent of a growing pile only grows. At $100bn the 2%
desk has made $1.68bn gross over ten years, the manager has taken $19.96bn,
all of it management fee and none of it incentive, and the investor is
down $18.3bn on a strategy that made money. The take at $100bn is the
same $19.96bn in five columns out of six: the desk's gross differs by $16bn
across those columns and the fee does not see it, because the fee is on
the denominator and the gross is in the numerator.

**On the position, they do not.** Charge the 2% on what the budget let the
desk hold and the fee stops growing where the position does — the spread
of the manager's take past the knee is zero to the dollar, as is the
investor's net — so neither side has a reason to raise the AUM past the
knee and neither has a reason not to. The manager's take at $100bn drops
from $19.96bn to $0.55bn at 2%, $2.52bn at 10%, $10.85bn at 50%: the
numbers a desk earning the P&L column would actually be paid. Which is
the proposal, and it is not a novel one — it is what "fee on deployed
capital" means in a managed-account agreement, and section 11 is the
reason it exists.

**Along the other axis the fee aligns them.** At each AUM, the rate the
investor's net is largest at and the rate the manager's take is largest at
are the same rung — 5% at $1bn, 10% at $2bn and $5bn, 20% at $10bn, 30%
at $20bn, 50% at $100bn — and it is the first rate at which the budget
holds the position whole, or the rung past it when the two are within a
few million ($2bn's 5% and 10% are $5m apart), because a more aggressive
desk past that point pays more impact for the same position (section 10)
and the fee is a share of the gross. The Sharpe's pick is 2% in every row. At $10bn the Sharpe's
rate leaves the investor $311m *down* net of fees and the fee's rate
leaves them $5.7bn up; the Sharpe is 0.61 at the first and 0.47 at the
second. So the Sharpe column is the investor's only argument for patience,
and it is not an argument the investor's own money makes at any AUM on
the surface. A ratio is the right number for choosing between two desks
of the same size; it is the wrong number for choosing how big one desk
should be, and both fees know it.

So: the capacity claim of section 11 — one P&L per rate — has a fee
attached, and the fee says who is paid for what. On the AUM, the manager
is paid for the account statement and the investor's best move is to
stop at the knee, four times below where the fee would take them. On the
position, both are paid for the P&L column, and the one free choice left
is the rate, on which the two sides already agree. The patient desk has
the best Sharpe and the smallest P&L, and now also the smallest fee.

### 13. Crystallize the fee on the curve, and find the floor was the number — except where one year set the mark

Reproduce with: `python fill_realism.py --section 11 --section 13` (section
13 of the printout; section 11 has to be re-run once, because its rows now
keep the equity curve at year-ends, and after that 13 is arithmetic)

Section 12 charged the ten years as one lump and called it the floor on the
incentive fee: a real one is paid in the up years and not refunded in the
down ones, so it can only be more. This pays it the real way. Every sized
row now carries `year_ends`, the curve at the last bar of each calendar
year, and `crystallized_fee` walks it: the year's management fee comes off,
a fifth of whatever the net asset value stands above its high-water mark is
paid, and the mark moves up to the new net. In a down year nothing is paid
and the mark stays where it was until the fund earns back through it. The
management fee is prorated by bars the way the lump was, so the two
management totals match to the dollar and whatever is left between the two
takes is the mark and nothing else. The prediction, written first: the
yearly take is above the lump in every cell, by the same dollars in every
cell past the knee at a rate, because the incentive is a share of a P&L that
is flat there.

**The floor was the number.** The manager's take, $m, fee on the AUM, and in
brackets what it is over section 12's lump:

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $1bn | 398 (0) | 410 (0) | 397 (0) | 395 (0) | 395 (0) | 395 (0) |
| $2bn | 636 (0) | 786 (0) | 787 (0) | 748 (0) | 745 (0) | 744 (0) |
| $5bn | 1,153 (**+18**) | 1,539 (0) | 1,835 (0) | 1,798 (0) | 1,765 (0) | 1,733 (0) |
| $10bn | 2,011 (**+15**) | 2,406 (**+21**) | 2,945 (0) | 3,416 (0) | 3,352 (0) | 3,300 (0) |
| $20bn | 3,992 (0) | 4,122 (**+130**) | 4,689 (**+59**) | 5,584 (0) | 6,783 (0) | 6,691 (0) |
| $100bn | 19,960 (0) | 19,960 (0) | 19,960 (0) | 19,960 (0) | 19,960 (0) | 22,190 (**+775**) |

In 36 of the 42 cells the yearly fee with a high-water mark is the lump to
the million, and on the deployed basis it is in all 42. The first half of
the prediction — "above in every cell" — is wrong, and the reason is an
identity worth having: the yearly incentive is the lump's plus a fifth of
*how far under its mark the fund finishes*, exactly, whenever the lump paid
anything (tested). Every dollar the fund ever stood above its mark was
charged once; the ones it later gave back were not refunded; so the two
differ by a fifth of the give-back that was never earned back. On this
tape 2024 was an up year, 30 of the 42 curves finish at a new high, and in
those cells the mark cost the investor nothing — not because the fee was
kind but because the decade ended at its best. The lump was never a floor
on this sample. It was the answer, in every cell that finishes on a high
and in every cell so deep under its mark that neither fee pays anything.

**And the six cells where it is not are the cells where one year set the
mark.** At $100bn and 50%, the year by year, $m:

| year | gross gain | management | incentive | NAV | mark |
|---|---|---|---|---|---|
| 2015 | −2,620 | 2,000 | 0 | 95,380 | 100,000 |
| 2016 | −1,776 | 2,000 | 0 | 91,604 | 100,000 |
| 2017 | +4,967 | 1,992 | 0 | 94,579 | 100,000 |
| 2018 | −1,484 | 1,992 | 0 | 91,103 | 100,000 |
| 2019 | +2,803 | 2,000 | 0 | 91,907 | 100,000 |
| 2020 | +9,893 | 2,008 | 0 | 99,791 | 100,000 |
| 2021 | +13,359 | 2,000 | **2,230** | 108,920 | 108,920 |
| 2022 | −14,937 | 1,992 | 0 | 91,991 | 108,920 |
| 2023 | +3,352 | 1,984 | 0 | 93,359 | 108,920 |
| 2024 | +13,680 | 1,992 | 0 | 105,047 | 108,920 |

Six years under the starting mark, because the $2bn-a-year management fee
is bigger than most years' gross; then 2021 clears it by $8.9bn and pays
$2.23bn of incentive in one year; then 2022 gives $14.9bn back, and the
fund finishes the decade $3.9bn under the mark it paid for. The lump's
incentive was $1,455m, a fifth of the whole decade's net. The yearly one is
$2,230m, a fifth of one year's, and the difference is a fifth of the $3.9bn
shortfall to the dollar. The investor's net on the decade goes from $5.8bn
to $5.0bn for the same P&L, and the manager was paid $2.2bn on a high the
investor never saw again. The same shape at $20bn and 5%: 2021 clears the
mark by $650m, pays $130m, 2022 takes $1.56bn back, and the lump — which
paid nothing, because the gross never beat the management fee over the
decade — is $130m under the real fee. In every one of the six cells the
mark was set in 2021, broken in 2022, and not recovered by the end of 2024.

**So the second half of the prediction is wrong too, and the reason is the
better finding.** Past the knee at 5% the extra is $0, $21m, $130m and $0
at $5bn, $10bn, $20bn and $100bn — on a gross that is the same $3.94bn in
all four. The incentive is a share of the P&L, and the P&L is flat; but
whether the fund ever stands above its mark depends on the P&L *net of the
management fee*, and the management fee grows with the AUM. At $5bn the
fee is $100m a year and the curve climbs through its mark in five separate
years, so the yearly fee and the lump see the same decade. At $20bn the fee
is $400m a year, the curve is under water for six years, and only 2021
clears it. At $100bn the fee is $2bn a year and nothing ever does — the
incentive is zero both ways, and the lump matches again. The high-water
mark is where the two fees meet: the fee on the denominator decides whether
the numerator ever crosses the mark, and the cell where the mark costs the
most is not the top of the surface but the rung where the management fee
is just small enough to let one good year through and just large enough to
stop the recovery. Neither side's best AUM moves at any rate — the investor
still stops at the knee and the manager still wants the top — because $775m
is 4% of a $20bn fee. What moves is the shape of the extra, and it is a
hump, not a plateau.

What this does not do: the mark is a plain high-water mark, with no hurdle
and no clawback, and the year-end is the calendar year-end on a curve that
is the strategy's dollars on a fixed position — the fees come out of the
investor's pocket, not the desk's book, so paying them does not change what
the desk trades. A fund that paid fees out of its own NAV would trade a
smaller position every year the mark was cleared, and the P&L column of
section 11 would start to depend on the fee. That is the next thing on the
surface that is not flat.

### 14. Pay the fee out of the fund, and find the fee is the capacity — four to six times the position, forty years away

Reproduce with: `python fill_realism.py --section 14` (arithmetic on sections
11 and 13; nothing is re-run)

Section 13 ended on the thing it did not do: the fee came out of the
investor's pocket, so the desk traded the same shares whether or not anyone
was paid. A fund has one pot. This walks each cell of the surface as a fund:
each year the desk sizes on the NAV, the year's gross comes off the surface
at that NAV (linear between the rungs, through the origin below the smallest,
flat above the largest — past the knee every cell is one run, so the line is
flat there by section 11's result, not by assumption), the 2% comes out of
the NAV, a fifth of what stands above the mark follows it, and next year's
book is whatever is left. `fund_walk` does the walking, `fee_capacity` the
algebra, and nothing in the engine runs.

The prediction, written first. Past the knee the budget sizes the book, not
the NAV, so the gross is section 11's flat dollars whichever pot pays, and
all that moves is the fee basis. The NAV moves by the gross less the fees,
which is zero where 2% of the NAV *is* the gross — call that AUM the fee
capacity, G/0.02 — positive under it and negative over it; so a fund past
its knee is pulled toward its fee capacity from both sides, the manager's
take should be above section 13's between the knee and the fee capacity
and below it past it, and nothing on the surface should be pushed back
under its knee inside a decade, because the pull is (1 − 20%) × 2% = 1.6%
of the distance a year. Under the knee the gross is not flat, and a fund
that keeps a doubling decade's winnings should grow through the knee before
the decade is out.

**Where the NAV finishes the decade, as a multiple of where it started**
(\* = started past its fee capacity):

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $1bn | 1.73 | 1.77 | 1.73 | 1.66 | 1.66 | 1.66 |
| $2bn | 1.46 | 1.69 | 1.65 | 1.59 | 1.58 | 1.57 |
| $5bn | 1.10 | 1.42 | 1.59 | 1.48 | 1.47 | 1.43 |
| $10bn | 0.97\* | 1.15 | 1.37 | 1.50 | 1.45 | 1.39 |
| $20bn | 0.90\* | 1.00\* | 1.12 | 1.30 | 1.52 | 1.48 |
| $100bn | 0.83\* | 0.85\* | 0.89\* | 0.93\* | 0.99\* | 1.05 |

**The fee is the capacity, and it is four to six times the position.** Per
rate: the rung the budget binds on, the dollars it lets the desk hold, the
flat gross past the knee, that gross as a return on the position, and the
AUM at which 2% of it is the whole gross:

| rate | knee rung | position | gross / yr | on the position | fee capacity | × position |
|---|---|---|---|---|---|---|
| 2% | $2bn | $1.4bn | $166m | 12.3% | $8.3bn | 6.1 |
| 5% | $5bn | $3.4bn | $388m | 11.5% | $19.4bn | 5.7 |
| 10% | $10bn | $6.8bn | $703m | 10.4% | $35.2bn | 5.2 |
| 20% | $20bn | $13.5bn | $1,210m | 8.9% | $60.5bn | 4.5 |
| 30% | $100bn | $20.3bn | $1,821m | 9.0% | $91.0bn | 4.5 |
| 50% | $100bn | $33.9bn | $2,724m | 8.0% | $136.2bn | 4.0 |

Section 12 found the fee had eaten the whole profit at three to four times
the knee. This is the same number from the other side, and it has no AUM in
it: the fee capacity over the position is the gross return on the deployed
book over the management fee, 12% on 2% at the patient rate and 8% on 2% at
the aggressive one, because the aggressive desk pays its extra position
away in impact (section 10). A fund can be five parts cash to one part
position before the fee is the alpha — and the incentive fee does not move
that point at all, only the speed toward it, since at the point there is
nothing above the mark to take a fifth of (tested, at 0%, 20% and 50%).
The $100bn book at 30% is the cell that sits on its capacity: NAV 0.99×,
$18.1bn gross, $19.0bn of fees, the investor down $903m for the decade on
a strategy that made money every year it was asked to.

**But the pull is 1.6% a year, so nobody gets anywhere.** No cell crosses
its knee in either direction. The $100bn desk at 2% pays $2bn, then $1.96bn,
then $1.92bn, and finishes at $83bn — $17bn lighter, still forty times its
knee, having made $1.7bn gross and paid $18.4bn, which is $1.6bn *less*
than section 13 charged the same fund, because the basis shrank. The
half-life of the distance to the fee capacity is ln 2 / 0.016 = 43 years.
The first half of the prediction holds in 14 of the 16 cells at or past a
knee: the take is above section 13's between the knee and the capacity, and
below it past the capacity, at 2%, 5% and 10% without exception; the two
misses, $20bn at 20% and $100bn at 50%, are both cells that lose first, and
the table below is about them. The second half — grow through the knee
from below — fails in every cell: the $1bn desk at 2% doubled its gross,
$1,137m on $1,000m, and finishes at $1.73bn, under the $2bn knee, because
$411m of the doubling was the fee. In a decade the fee moves the fund by
less than the gap between two rungs of the grid, in either direction.

**What a decade does move is the fund that loses first.** Gross P&L the
self-paid fund gave up against the fixed position, $m:

| AUM | 2% | 5% | 10% | 20% | 30% | 50% |
|---|---|---|---|---|---|---|
| $1bn | 55 | 76 | 60 | 144 | 148 | 148 |
| $2bn | 3 | 177 | 300 | 274 | 283 | 287 |
| $5bn | 2 | 20 | 420 | **993** | 935 | 1,020 |
| $10bn | 0 | 6 | 56 | 788 | 1,264 | 1,710 |
| $20bn | 0 | 0 | 22 | 289 | 691 | 1,549 |
| $100bn | 0 | 0 | 0 | 18 | 85 | 1,436 |

Past the knee at the low rates the column is zero to the dollar, which is
the test that the walk is doing what section 11 said. Under it the sign is
the order of the years. At $5bn and 20% the fixed book made $4,999m; the
self-paid one made $4,006m, a fifth less, and its year by year says why:
2015 and 2016 lose $242m and pay $194m of fees, the book is $4.6bn going
into 2017, and from there the good years — 2021's $1,868m, 2024's $2,761m —
are traded on a smaller position than the one that lost the money. The
fixed position's $1,744m in 2021 becomes $1,868m here only because 2017–20
had rebuilt the NAV past $5bn; 2022 then takes $2.5bn off a $6.7bn book and
2024 is traded at $4.9bn. The fee is 2% of the NAV, the losses are ten
times that, and the losses decide the book. That is also where the two
misses come from: the knee cell at 20% starts with −$514m
and −$187m, drops under its rung, and trades 2017 at $18.5bn; the manager's
take at the knee is $14m *under* section 13's, not over, because the desk
was paid on a book the first two years had shrunk. Where the first years
win, the sign flips — the $1bn desk at 2% is paid $13m more than section
13 said, on a book its own winnings grew — and the whole table is 13 cells
above and 29 below.

So: the next flat thing on the surface was not flat, and the amount it
bends is the sequence of the years, not the fee. The fee's own effect is
the slow one — a point of attraction four to six times the position that
takes a generation to reach — and the number worth keeping is the ratio,
because it is the only one here with the AUM divided out: gross return on
the deployed book, over the management fee, is how many times its position
a fund can be before its manager is its only investor.

What this does not do: the walk is yearly and the gross between rungs is a
straight line, so a fund crossing a rung mid-year is charged the year's
gross at the NAV it started the year with, and the 30% and 50% columns' "knee
rung" is the top of the grid, where the surface is already nearly flat; the
position the budget allows there is read off the position share, not off a
rung. No flows: nobody subscribes to a winning fund or redeems from a
losing one, which is the half of the capacity story the equilibrium
literature is about and the half this repository has no data for.

### 15. Run the walk at other fee schedules, and find the capacity doubles when the fee halves and vanishes when it goes — and that the investor should never have signed two-and-twenty

Reproduce with: `python fill_realism.py --section 15` (arithmetic on section
11; nothing is re-run)

Section 14 said the point a self-paying fund drifts toward has only the
management fee in it, and said so on one schedule. This runs the same walk on
every cell at four: two-and-twenty, one-and-ten, zero-and-thirty, and
two-and-nothing, the last to take the incentive fee out on its own. Same
surface, same yearly gross, same high-water mark; only the fee changes. It
also turns the question round, because section 14 only looked at the
manager's side: which schedule does the investor want, and does it depend on
the size of the fund.

The prediction, written first. The fee capacity is G / mgmt, so halving the
management fee should double it — the four-to-six-times-the-position becomes
eight to twelve — and dropping it should remove it: an incentive fee is only
ever a share of a profit, so there is no size at which a zero-and-thirty
manager is the only investor. The pull is (1 − perf) × mgmt a year, so
one-and-ten drifts at 0.9% (a half-life of 77 years), two-and-nothing at the
full 2% (35 years) and zero-and-thirty not at all. On the investor's side,
in a year the mark is cleared the investor keeps (1 − perf) × (g − mgmt) of
the NAV, g the gross return on it, so two schedules pay the investor the
same at g\* = ((1 − p₁) m₁ − (1 − p₂) m₂) / (p₂ − p₁), the higher incentive
fee costing more above g\* and the higher management fee below it. Against
two-and-twenty that is 16% for zero-and-thirty, 2% for two-and-nothing, and
a negative number for one-and-ten, which is half of two-and-twenty in both
halves and cheaper at any profit. No cell on the surface grosses 16% a year
on its NAV — the best is 12% on the *position* at the knee — so the investor
should prefer zero-and-thirty in all 42 cells, one-and-ten in all 42, and
two-and-nothing wherever the gross clears 2% of the NAV. The thing the
algebra leaves out is the mark: it charges the incentive on the decade's
mean, and the walk charges it year by year on the new highs only, which
should make the schedules that lean on the incentive fee cheaper than the
formula says in the cells that lose first.

**The capacity, per schedule and rate** — the fee capacity as a multiple of
the position the budget lets the desk hold, and the half-life of the pull:

| rate | 2-and-0 | 2-and-20 | 1-and-10 | 0-and-30 |
|---|---|---|---|---|
| 2% | 6.1× · 35y | 6.1× · 43y | 12.3× · 77y | none |
| 5% | 5.7× · 35y | 5.7× · 43y | 11.5× · 77y | none |
| 10% | 5.2× · 35y | 5.2× · 43y | 10.4× · 77y | none |
| 20% | 4.5× · 35y | 4.5× · 43y | 8.9× · 77y | none |
| 30% | 4.5× · 35y | 4.5× · 43y | 9.0× · 77y | none |
| 50% | 4.0× · 35y | 4.0× · 43y | 8.0× · 77y | none |

The first half of the prediction holds to the digit, which it had to: the
columns are the algebra, and the walk agrees with them in the way section 14
showed — a fund started on its capacity ends on it. Two-and-nothing has
two-and-twenty's capacity and a faster pull, because the incentive fee was
never part of the point, only a brake on the drift toward it: a fifth of
every year's gain above the mark goes to the manager instead of into next
year's fee basis. The number of cells that start past their capacity falls
from 8 at two-and-twenty to 4 at one-and-ten to none at zero-and-thirty.

**The investor's decade, net of fees, $m** — the same 42 cells under each
schedule (\* = started past that schedule's fee capacity):

| AUM | 2-and-20 | | | 1-and-10 | | | 0-and-30 | | |
|---|---|---|---|---|---|---|---|---|---|
| | 2% | 10% | 50% | 2% | 10% | 50% | 2% | 10% | 50% |
| $1bn | 726 | 731 | 656 | 932 | 1,019 | 905 | 820 | 870 | 790 |
| $5bn | 522 | 2,946 | 2,163 | 1,043 | 3,866 | 3,111 | 1,179 | 3,472 | 2,884 |
| $20bn | −2,069\* | 2,463 | 9,577 | −286\* | 4,579 | 12,797 | 1,179 | 5,025 | 11,686 |
| $100bn | −16,677\* | −11,468\* | 4,502 | −7,911\* | −2,562\* | 14,979 | 1,179 | 5,026 | 18,988 |

(The other three rates are in the results file; they sit between these.)

**The investor should have signed zero-and-thirty, at every size.** Across
the surface the investor is better off under zero-and-thirty than under
two-and-twenty in 42 cells of 42, and under one-and-ten in 42 of 42, which
is what g\* said. Under two-and-twenty the investor finishes the decade down
in 8 cells and the manager's take across the surface is $178bn on $202bn
of gross; under zero-and-thirty no cell is down, the take is $63bn on
$210bn, and the gross is higher — $8bn more, because a fund nobody charges
2% of trades a bigger book every year. The $100bn desk at 30% participation
is the cell that sat on its fee capacity in section 14: $18.1bn gross,
$19.0bn to the manager, the investor $903m down. At one-and-ten the same
fund pays $10.7bn and the investor nets $7.5bn; at zero-and-thirty it pays
$5.5bn and nets $12.7bn. The take at $100bn is $18.4bn, $9.6bn and $0.5bn
at the patient rate on a gross of $1.7bn, which is the whole of section 12
in one row: on the denominator, the fee is a function of the AUM, and
zero-and-thirty is the only schedule on the surface that is a function of
the P&L.

**And the investor's share under zero-and-thirty is 70% in every cell, to
the fourth decimal.** This is an identity, not a result of the tape, and
it is why the second half of the prediction was wrong. The mark only moves
in a year the fee is charged, and it moves by (1 − perf) of the gross that
was charged, so a fund that finishes the decade on its mark has paid
exactly perf of its whole gross — however the years were ordered, and
whatever the losses on the way were. The loss that was "protected" by the
mark was charged the year it was made back. All 42 zero-and-thirty cells
end on their mark — with no management fee the NAV only moves with the
gross, and the decade ended at a high — so all 42 split 70/30. Thirty of
the two-and-twenty cells do; the other 12 are the 8 past their capacity,
where the fee takes the NAV down every year and the mark is the starting
NAV, and four more where 2021's mark is still standing over a NAV the fee
has not let back up to it. The mark changes *when* the
investor pays, not how much, unless the fund ends under it — and then the
investor's share is *lower* than 1 − perf, not higher, because the highs on
the way up were charged and the last loss is not refunded. Under
two-and-twenty the share runs from 67% at $100m down to 52% at $20bn and
to −54% at $100bn, and that spread is the management fee, which is the
only part of the bill that scales with the account.

**The algebra's call was right in 123 cells of 126.** Against
two-and-twenty, each schedule's indifference return, the AUM at which the
flat gross is that return, and the walk's score:

| schedule | g\* | indifference AUM (2% … 50%) | investor better | ties | agrees |
|---|---|---|---|---|---|
| 2-and-0 | 2% | $8.3bn … $136bn (= the fee capacity) | 37 of 42 | 5 | 39 of 42 |
| 1-and-10 | any profit | — | 42 of 42 | 0 | 42 of 42 |
| 0-and-30 | 16% | $1.0bn … $17bn | 42 of 42 | 0 | 42 of 42 |

Two-and-nothing's indifference AUM is the fee capacity, by construction: g\*
is the management fee, and the AUM at which the flat gross is 2% of it is
where section 14 said the fund drifts. The five ties are the cells past it,
where no year's gross clears the 2% and no incentive is ever charged, so
the two schedules are the same bill to the dollar. The three misses are the
cells just under it — $10bn at 2%, $20bn at 5%, $100bn at 30%, grossing
1.7%, 2.0% and 1.8% of the NAV on the decade's mean — where the algebra on
the mean says the incentive never bites and the walk charged it anyway,
$23m, $139m and $71m, in the years the gross was above the mean. The
formula is a statement about a flat decade; this one had 2021 and 2024 in
it.

So: the management fee sets where a fund settles and the incentive fee only
sets how fast, which section 14 said and this shows in the table, 6.1× at
two-and-twenty and at two-and-nothing, 12.3× at one-and-ten, nowhere at
zero-and-thirty. And on the other side of the table, a strategy that makes
8–12% on its position and less on its NAV is one whose investor should
never take a schedule with a management fee in it: the indifference return
against two-and-twenty is 16% on the NAV, the strategy never gets there at
any size, and the one schedule that pays the manager out of the P&L rather
than the account is the one under which the split is a constant.

What this does not do: the four schedules are four points, not a sweep,
and none has a hurdle, a clawback or a crystallization period other than
the calendar year, each of which would move the mark and with it the
timing — not, by the identity above, the amount — of the incentive fee. The
investor's preference is on the decade's net dollars, which is the right
number for one investor and the wrong one for a fund that is raising
money: a manager on zero-and-thirty who makes nothing in a year makes
nothing, and the equilibrium-size literature is about why that manager
charges 2% anyway.

### 16. Put a hurdle in the clause, and find it is an exemption, not a delay — the mark catches up to what it let through, and a 2% hurdle draws the fee capacity's line with the sign flipped

Reproduce with: `python fill_realism.py --section 16` (arithmetic on section
11; nothing is re-run)

Section 15 ended on an identity: the high-water mark decides *when* the
investor pays the incentive fee and not how much, because a fund that ends
on its mark has paid exactly perf of its gross. The note that closed that
day said a hurdle rate — the other thing an incentive clause usually has
in it — could not change the amount either, by the same identity, only the
timing. That is a clean claim, so this section tests it. Three forms of
hurdle are in use and all three are run: **hard**, where the fee is perf of
what stands above the hurdle and the first few percent are the investor's
whatever happens; **soft**, where the fee is perf of everything above the
mark but only in a year the hurdle is cleared; and **catch-up**, the
private-equity waterfall, where the manager takes all of what stands above
the hurdle until that equals perf of the excess over the mark, then perf of
the rest. Each at 2%, 5% and 8% on the mark, prorated by bars like the
management fee and reset yearly, on every cell of the surface, at
zero-and-thirty — the schedule section 15 found the split is a constant on
— and at two-and-twenty.

The prediction, written first. The identity is wrong about hurdles, and it
is wrong for a reason: it rests on the mark moving by (1 − perf) of what
was charged, so that every dollar above the mark is charged once. A hurdle
lets some of those dollars through uncharged and the mark moves up by them
all the same, so they are never charged later. The hurdle is an exemption,
not a delay, and precisely: with no management fee, in every cell that
ends on its mark, the investor's share should be (1 − perf) plus the exempt
dollars over the gross, in all three forms. How much is exempt depends on
the form. Hard exempts perf × hurdle × mark in every charged year, so the
share should rise in every cell with a charged year and rise more the
smaller the gross on the NAV; past the AUM at which the flat gross is the
hurdle on the NAV — G / h, the mirror of the fee capacity G / mgmt — nothing
should be charged at all. Soft exempts whole years, the ones that clear the
mark and not the hurdle, so with 2021 and 2024 on the tape the share should
be either the plain 70% or well above it, with little between. Catch-up
completes in a year whose excess over the mark is at least h / (1 − perf)
of the mark, 7.1% at a 5% hurdle and 30%, so it should put the share back
on 70% in the cells near the knee, where the gross on the NAV is 10–12%,
and leave the hard hurdle's share standing past G / h. At two-and-twenty
the hurdle should not move the fee capacity, since at G / mgmt nothing is
above the mark to hurdle; but a hard hurdle is a rebate of perf × h of the
NAV in a charged year, so the indifference return against zero-and-thirty
should fall by twice the hurdle, from 16% to 6% at a 5% hurdle and to zero
at 8%, and the investor should prefer the hurdled two-and-twenty in the
cells near the knee at 5% and in every profitable cell at 8%.

**The investor's share of the gross at zero-and-thirty**, 20%
participation, which is 70.0% in every cell with no hurdle (\* = past the
AUM at which the flat gross is the hurdle on the NAV):

| AUM | hard 2% | hard 5% | hard 8% | soft 2% | soft 5% | soft 8% | catch-up 2% | catch-up 5% | catch-up 8% |
|---|---|---|---|---|---|---|---|---|---|
| $0.1bn | 73.0 | 76.9 | 80.1 | 70.4 | 70.4 | 71.6 | 70.4 | 71.5 | 71.6 |
| $1bn | 72.9 | 76.7 | 80.6 | 70.4 | 70.4 | 70.4 | 70.4 | 70.4 | 70.4 |
| $2bn | 72.7 | 76.7 | 80.7 | 70.0 | 70.0 | 70.0 | 70.0 | 70.0 | 70.0 |
| $5bn | 73.2 | 78.0 | 82.9 | 70.0 | 70.0 | 70.0 | 70.0 | 70.0 | 72.9 |
| $10bn | 73.3 | 78.2 | 83.3 | 70.0 | 70.0 | 70.0 | 70.0 | 70.0 | 71.3 |
| $20bn | 74.6 | 81.7 | 87.8\* | 70.0 | 70.0 | 78.7\* | 70.0 | 70.6 | 78.7\* |
| $100bn | 89.4\* | 99.6\* | 100.0\* | 79.3\* | 86.8\* | 100.0\* | 79.3\* | 98.7\* | 100.0\* |

**The identity was wrong, and the exemption is the whole of the
difference.** Across the 378 no-management-fee cells with a hurdle in them,
all 378 end on their mark — with no fee on the NAV the fund only ever moves
with the gross, and the decade ended at a high — and in all 378 the
investor's share is (1 − perf) + exempt / gross to the ninth decimal, where
*exempt* is what the plain fifth would have charged and the hurdle let
through. It is positive in 334 of them. The manager's take across the
surface, $63bn with no hurdle, is $45bn, $32bn and $23bn at a hard 2%, 5%
and 8%; $57bn, $52bn and $42bn soft; $56bn, $47bn and $40bn with a
catch-up. None of that is deferred: every cell ends on its mark, so there
is nothing left to charge. The mark is not a memory of what the investor
was spared; it is the NAV, and the NAV includes the exemption.

**A 2% hurdle draws the fee capacity's line on the surface with the sign
flipped.** The hard hurdle's capacity, the AUM past which the flat gross
is under the hurdle on the NAV and a flat decade charges nothing, is
G / h — $8.3bn at the patient rate and a 2% hurdle, $19bn at 5%
participation, $136bn at 50% — which is the fee capacity to the digit,
because the fee capacity is G / mgmt and the management fee is also 2%.
The AUM past which a zero-and-thirty manager with a 2% hurdle is paid
nothing is the AUM past which a two-and-twenty manager is paid
everything: the same denominator, read from the other side of the table.
At 5% it is $3.3bn to $55bn, at 8% $2.1bn to $34bn. The hard share is
above 70% in all 112 cells where anything was charged, as predicted, and
rises down the column, 73% at $0.1bn to 89% at $100bn at a 2% hurdle,
because perf × h × mark is a share of the NAV and the gross is not. But
"nothing charged past G / h" held in 14 of 35 cells: the other 21 are
the decade's shape, not its mean. The $100bn desk at 30% grosses 1.8% of
its NAV on the decade and 5.1%, 6.9% and 7.9% in 2020, 2021 and 2024, so
a 2% hurdle charges three years and a 5% hurdle two — 2020 and 2021,
$624m on $18.2bn; 2024's 7.9% was still under a mark 2022 broke — and
only the 8% hurdle finds no year to charge. Section 15's three misses were
these same cells: a threshold in the clause is read against the years, and
the algebra on the mean is a statement about a flat decade.

**Soft was lumpy in the wrong place.** The prediction was 70% or well
above it, with little between; 67 of the 126 soft cells sit within five
points of 70%, and the reason is a selection the prediction missed. A soft
hurdle exempts the whole of a year that cleared the mark and not the
hurdle — and a year that cleared the mark and not a 2% hurdle is, by
construction, a year that made under 2% on the mark. The years a soft
hurdle exempts are the small years. So its cliff is as tall as the hurdle
and no taller, and across the surface it takes $52bn at 5% where the hard
form takes $32bn, because the hard form exempts 5% of the mark in the big
years too. The lumps are real where they are: the $100bn desk at 2%
participation keeps 100% at every hurdle in every form, seven years up
and none of them over 2% of a $100bn mark, and at $20bn and 20% an 8%
hurdle takes the soft share from 70.0% to 78.7% in one step, two years
that cleared a 5% hurdle — 2017 at 6.2% over the mark and 2024 at 7.3% —
dropping out whole.

**Catch-up restored the plain fee in 16 cells, and in the 20 where no
year caught up it is not the hard hurdle.** The 16 are the cells grossing
6–11% on the NAV with four or five up years, every one of which cleared
the 2.9%, 7.1% or 11.4% of the mark the catch-up needs — $2bn to $20bn
at 5% to 50% participation, fifteen of them at a 2% or 5% hurdle — and
in all 16 the share is 70.0% again, to the ninth decimal: the waterfall is a timing device
when it completes. It does not complete at the top of the surface, and
the second half of the prediction said that would leave the hard hurdle's
share standing. It does not. In a year that clears the hurdle and not the
catch-up the manager has *everything* above the hurdle, which is more than
the hard hurdle's perf of it: at $100bn and 30% the 5% catch-up charges
$2.1bn where the hard hurdle charges $624m. Fourteen of the 20 match the
hard hurdle to the dollar because both charged nothing; the six that
charged anything are above it in all six. Across the surface the order is
hard, catch-up, soft, plain — $32bn, $47bn, $52bn, $63bn at 5% — and the
catch-up is the form that sits closest to the plain fee in the cells that
can clear it and closest to the hard hurdle only in the cells nothing
clears.

**Two-and-twenty with a hurdle against zero-and-thirty: the algebra was
right about the bill and wrong about the fund.** g\* falls as predicted —
12%, 6% and 0% against zero-and-thirty at a 2%, 5% and 8% hurdle — and
on the fees alone the hurdled two-and-twenty is cheaper in 6, 15 and 17
cells of 42, against the algebra's 8, 29 and 42: right in 40 of 42 at a
2% hurdle, where g\* is 12% and the call is mostly no, and in 17 of 42 at
8%, where g\* is zero and the call is yes everywhere. But the investor
prefers it on the decade's *net* in 0 cells of 42, at every hurdle. Two
things the algebra leaves out, in the order they matter. The 2% is paid
in every year, and the rebate only in a year the hurdle is cleared: a
cell near the knee has three losing years, two that do not get back to
the mark and one that clears it by less than the hurdle, so an 8% hurdle
rebates in three or four years of ten and the fee is charged in ten. And under the knee the
2% comes out of the book: at $2bn and 50% a 5% hurdle leaves the
two-and-twenty investor a bill $3m lower than zero-and-thirty's and a
gross $174m lower, because the fund traded 2021 and 2024 on the NAV the
2% left it. Section 14 found the losses decide the book; this is the fee
deciding it, by the same mechanism, and the book outweighs the rebate in
every cell on the surface. The hurdle makes two-and-twenty cheaper than
section 15 said and does not make it the investor's schedule.

So: a hurdle is an exemption. Section 15's identity holds for the mark
and fails for anything that lets dollars past the mark uncharged, because
the mark then rises by them and the fee never sees them again — which is
what a hurdle is for. The hard form exempts a share of the NAV and so draws
a capacity on the surface, G / h, that at a 2% hurdle is the fee capacity
with the sign flipped; the soft form exempts whole years and so only the
small ones; the catch-up restores the plain fee where the year is big
enough and takes more than the hard hurdle where it is not. And against
the schedule the investor should have signed, a hurdle on two-and-twenty
moves the bill and not the answer, because the 2% is still on the book.

What this does not do: ~~the hurdle resets every year, so a year that misses
it is not owed it later; a cumulative hurdle would compound against the
mark and charge less, by the compounding, in the cells that lose first. The
catch-up is 100%, the usual form; a partial catch-up sits between the
hard hurdle and this one.~~ Section 17 runs both. And the comparison is still the investor's
decade on net dollars, not a fund raising money: a two-and-twenty manager
with an 8% hurdle made nothing in six years of ten on this tape, and the
equilibrium-size literature is about why that manager would not sign it.

### 17. Let the hurdle compound, and find the clause stops paying — one losing year puts the line out of reach, and a fund $1.2bn over its mark pays nothing for being $1.5m under it

Reproduce with: `python fill_realism.py --section 17` (arithmetic on section
11; nothing is re-run)

Section 16 left two clauses on the list. Its hurdle restarted every
January: a year that missed it was not owed it later. The usual clause in
a private-equity document is the other kind — the hurdle *compounds* from
the capital until it is cleared, so a year that misses it leaves next
year's higher. And its catch-up gave the manager every dollar above the
hurdle until caught up, which is the full waterfall; many documents give
80%, some 50%. `fund_walk()` now takes `cumulative=True` and a `catch`
rate, and this section runs both on every cell at zero-and-thirty, the
schedule the split is a constant on, at 2%, 5% and 8%.

The cumulative line is kept apart from the mark on purpose. The mark still
rises on every up year, as in every section since 13; what compounds is
the hurdle line, from the NAV the last fee was charged on, and it resets
to the NAV whenever a fee is charged. The line is never under the mark,
because a NAV over it would have been charged and reset it, so
`hurdle_incentive()` is unchanged and takes the line as this year's rate
on the mark.

The predictions, written first. Cumulative charges no more than yearly in
every cell and strictly less wherever the yearly clause charged anything,
because the line only ever stands above the yearly hurdle — it compounds
through the down years and through the up years that missed. The identity
of section 16 survives, because the mark's mechanics are untouched. The
gap should open with the hurdle and with the AUM, and at 8% the cumulative
clause should pay the manager nothing in most cells. A partial catch-up
sits between the hard hurdle and the full waterfall in every cell, and the
cells it puts back on 70.0% should fall as the rate falls, because it
needs more dollars over the hurdle to finish — perf × H / (catch − perf),
which is 0.6 H at 80% and 1.5 H at 50% against 0.43 H at the full rate.

All of it held — 126 of 126, 112 of 112, 630 of 630, 252 of 252, and the
restored cells fall 16, 13, 8 — and the numbers are larger than the
predictions were written for.

**The investor's share at 20% participation, and the years charged of the
years up:**

```
                 5% hurdle                                   8% hurdle
   AUM        yearly    cumulative     catch 100%    80%    50%  |  yearly    cumulative
   $0.1bn   76.9% 5/6   83.7% 4/6      71.5%  71.5%  71.6%     |  80.1% 4/6   93.0% 2/6
   $1bn     76.7% 4/5   86.6% 2/5      70.4%  70.4%  70.4%     |  80.6% 4/5   98.5% 1/5
   $2bn     76.7% 4/4   87.7% 2/4      70.0%  70.0%  70.2%     |  80.7% 4/4  100.0% 0/4
   $5bn     78.0% 4/4   91.8% 1/4      70.0%  70.0%  71.3%     |  82.9% 4/4  100.0% 0/4
   $10bn    78.2% 4/5   89.8% 1/5      70.0%  70.0%  70.6%     |  83.3% 4/5  100.0% 0/5
   $20bn    81.7% 4/4   95.9% 1/5      70.6%  71.2%  74.1%     |  87.8% 2/5  100.0% 0/5
   $100bn   99.6% 1/5  100.0% 0/5      98.7%  99.0%  99.4%     | 100.0% 0/5  100.0% 0/5
```

**The compounding hurdle is not a smaller fee. It is a clause that stops
paying.** Across the 42 cells the manager's incentive at a 5% hurdle goes
from $31.8bn yearly to $10.6bn cumulative, and at 8% from $22.9bn to
$0.8bn. The yearly clause at 8% charged nothing in 8 cells; the cumulative
one in 27. Read in years rather than dollars: the yearly 5% hurdle charged
141 of the surface's 223 up years, the cumulative one 73, and at 8% it is
115 against 21. Twenty-one charged years in 42 funds over a decade.

The mechanism is in the first two years of the tape. 2015 and 2016 are
down or flat in every cell — the rule made −4% and +1% at $2bn — and
under a yearly clause that costs the manager nothing, because the hurdle
restarts from the mark each year and 2017's +15% clears 5% of it by a
distance. Under the cumulative clause the two years compound the line to
15.7% over the mark before 2017 arrives, and +15% misses it. The mark
rises by the full 15% anyway, so by section 16 those dollars are exempt
for good, and the line keeps compounding from the 2015 base: 10.7% over
the new mark in 2018, 16.2% in 2019, 22.0% in 2020. The first charge at
$5bn comes in 2021, when +37% finally clears a 16.8% line. One charge in
four up years, and the line's high-water point across the surface is 48%
over the mark, at $100bn, where nothing ever cleared it.

**And then it misses by $1.5m.** The $5bn fund at 20% is the cleanest
case. After the 2021 charge the line resets to the NAV, 2022 loses 39%,
2023 makes 25% and does not get back to the mark, and 2024 makes 52% and
ends $1.2bn above it — 15.66% over, against a line that three years of
compounding have put at 15.68%. The fund paid nothing on the biggest year
of the decade for being 0.02% short of a line that, under the yearly
clause, would have been 5%. That is not an edge case of the tape; it is
what the clause does. A compounding hurdle on a fund that loses first is a
line that grows at the hurdle rate while the fund grows at its gross less
its losses, and on a tape with three down years in ten the line wins
most races. The investor's share at 5% is 84–96% across the column where
the yearly clause had 77–82%, and every point of it is exempt dollars the
mark absorbed.

So the Nov 12 note was right that it "charges less, by the compounding,
in the cells that lose first", and short by an order of magnitude on what
*less* means. The compounding is not a few percent off the fee. It is the
difference between a clause that pays the manager in four years of ten
and one that pays in one.

**The partial catch-up does what the arithmetic says, and the arithmetic
says it hardly matters.** Between the hard hurdle and the full waterfall
in all 252 cells. The cells back on exactly 70.0% fall from 16 to 13 to 8
as the rate falls from 100% to 80% to 50%, and the surface's incentive at
5% goes $47.2bn, $46.3bn, $43.6bn: a fifth of the catch-up dollars handed
back costs the manager 2% of the fee, half of them 8%. The reason is the
same one section 16 found for the full waterfall: in a year big enough to
finish the catch-up the manager has perf of the excess whatever the rate,
and on this tape the charged years are 2021 and 2024, which finish it at
any rate the surface can hold. The rate only bites in the years that do
not finish, and those are the small ones. At $20bn and 5% the 50% rate
moves the share from 70.6% to 74.1%, which is the whole effect at its
largest; at $2bn it is 70.0% to 70.2%.

What this does not do: the cumulative line compounds at the hurdle rate
only — no interest on the shortfall, ~~no clawback of earlier fees when a
later year loses, which is the other half of the private-equity waterfall
and the one that would move the 2021 charge. The catch-up and the hurdle
are run as alternatives to the yearly clause and not stacked; a compounding
hurdle with a catch-up is the common document and would be the next
cell.~~ Section 18 stacks them and adds the clawback. And zero-and-thirty
is still the schedule, because it is the one on which every point of the
share is the clause and not the management fee.

### 18. Stack the clauses and add the clawback, and find the clawback is the clause — a yearly hurdle with a clawback is the compounding one collected late, and the $1.5m miss clears its own line by charging more three years earlier

Reproduce with: `python fill_realism.py --section 18` (arithmetic on section
11; nothing is re-run)

Section 17 ran the compounding hurdle and the partial catch-up as
alternatives to each other. The private-equity document has both at once:
the preferred return compounds until it is cleared, and when it is, the
manager takes the catch-up. `fund_walk()` could already do that —
`cumulative=True` with `form="catch_up"` — and nobody had run it. And the
other half of that document is the **clawback**: when the fund winds up,
the manager's carry over its whole life may not exceed what the clause
would have charged on the whole life as one year, and the excess comes
back. `fund_walk(clawback=True)` runs the terminal form of it — the final
NAV with the paid incentive put back, against the capital that came in,
at the hurdle compounded through every year, charged or not — with the
paid dollars treated as escrowed and earning nothing, the usual
assumption. The returned dollars go back into the final NAV and are
reported as `clawback`; `incentive` is what the manager keeps and
`incentive_paid` what was charged along the way. Every clause of sections
16 and 17 runs with and without it, at zero-and-thirty, at 2%, 5% and 8%,
on every cell: 1,512 walks.

The predictions, written first. Stacking: the catch-up changes the size of
a charge and never whether there is one, because it only acts above the
line and the line is the compounding hurdle's whatever the form — so the
stacked clause charges exactly the years the cumulative hurdle charges, in
every cell at every rate, and takes more wherever the cumulative hurdle
charged anything. The years it does charge are 2021 and 2024, which clear
the catch-up at any rate section 17 could hold, so in those years it takes
the plain fee on the whole excess over the mark; what it cannot touch are
the years the line was not cleared, whose dollars section 17 found are the
bulk, so across the surface it should land under half-way from the
cumulative hurdle toward the yearly catch-up — under $20bn at 5%, against
$10.6bn and $47.2bn — and put fewer cells back on exactly 70.0% than the
yearly catch-up's 10, 5 and 1. The identity survives the clawback with the
returned dollars as exempt dollars by another name: share = (1 − perf) +
(exempt + returned) / gross in every cell on its mark. The clawback bites
the yearly hurdle in most cells, because a yearly hurdle exempts perf × h
× mark in a charged year and nothing in any other, while the lifetime test
compounds the hurdle through all ten: more than half the charged cells at
5%, every charged cell at 8%, and at 8% it returns everything in the cells
whose decade's gross is under the lifetime line, 1.08 to the tenth less
one, 116% of the capital. It bites a cumulative clause nowhere, hard or
stacked, because the compounding line exempts every missed year whole,
which is more than the lifetime test exempts. And on the yearly catch-up
it bites only at the top of the surface, where the decade's profit does
not finish the lifetime catch-up: every cell it bites in the bottom half
by gross on the NAV.

Eight predictions; three failed. Two of the three for the same reason —
the fee comes out of the fund the clause is read on — which is the
finding, and the third because at 8% the whole surface is the top of it.

**The investor's share at 20% participation and the years charged of the
years up, with the yearly hard hurdle after its clawback in the last
column:**

```
                                   5% hurdle                                 |  8% hurdle
   AUM       cumulative     stacked 100%    stacked 50%   yearly, clawed back |  cumulative   stacked 100%  yearly, clawed back
   $0.1bn   83.7% 4/6      72.8% 4/6      77.1% 4/6     82.7%    $9m back    |   93.0% 2/6    83.0% 2/6     93.0%    $19m back
   $1bn     86.6% 2/5      78.2% 2/5      81.7% 2/5     86.2%  $110m back    |   98.5% 1/5    95.0% 2/5     99.4%   $222m back
   $2bn     87.7% 2/4      77.0% 2/4      80.4% 2/4     87.5%  $232m back    |  100.0% 0/4   100.0% 0/4    100.0%   $421m back
   $5bn     91.8% 1/4      83.5% 2/4      85.8% 2/4     91.2%  $585m back    |  100.0% 0/4   100.0% 0/4    100.0%   $767m back
   $10bn    89.8% 1/5      85.0% 1/5      85.0% 1/5     91.3% $1,156m back   |  100.0% 0/5   100.0% 0/5    100.0% $1,480m back
   $20bn    95.9% 1/5      86.4% 1/5      93.1% 1/5    100.0% $2,182m back   |  100.0% 0/5   100.0% 0/5    100.0% $1,448m back
   $100bn  100.0% 0/5     100.0% 0/5     100.0% 0/5    100.0%   $47m back    |  100.0% 0/5   100.0% 0/5    100.0%     $0m back
```

**The manager's incentive across the 42 cells, $bn, and what the clawback
returns under each clause:**

```
                           2% hurdle            5% hurdle            8% hurdle
                        kept   returned      kept   returned      kept   returned
   yearly hard          45.5     15.8        31.8     22.4        22.9     22.8
   cumulative           30.9      1.9        10.6      1.4         0.8      0.5
   yearly catch-up      56.1     11.6        47.2     20.0        39.7     39.3
   stacked, 100%        40.6      0.5        21.3      2.0         2.2      1.4
   stacked, 80%         40.3      0.4        20.1      1.8         1.9      1.3
   stacked, 50%         38.7      1.6        16.2      1.7         1.3      0.9
```

**The stacked clause is the compounding hurdle with the catch-up's
dollars, and it is also the compounding hurdle with a different line.**
The dollars went as predicted: more than the cumulative hurdle in all 80
cells it charged, and 39%, 29% and 4% of the way from the cumulative
hurdle to the yearly catch-up at 2%, 5% and 8% — $21.3bn at 5%, over the
$20bn the prediction named and well under half-way. The cells back on
exactly 70.0% fall to 4, 0 and 0 from the yearly catch-up's 10, 5 and 1,
and the 50% rate takes the surface from $21.3bn to $16.2bn where section
17 found the same cut worth $3.6bn on the yearly clause, because over a
compounded line the catch-up has further to go. But the stacked clause
charged the *same years* in 369 cells of 378, not all of them, and the
nine it did not are the finding. In all nine it charged one year more.
The $5bn fund at 20% is one of them — the fund section 17 found $1.5m
short of its line in 2024. Under the cumulative hurdle its 2021 charge was
$366m, 30% of what stood over a line 16.8% above the mark; under the
stacked clause the catch-up finishes and the charge is $669m, 30% of the
whole $2,230m excess. The fund ends 2021 $303m lower, at $7,585m instead of
$7,888m, and that is the mark the next line is read against. 2024's
excess is then $1,266m on a $7,585m mark — 16.7% over, against a line at
15.68% — where it had been $1,235m on $7,888m, 15.66%. The clause cleared
its own line by charging more three years earlier. The catch-up does act
only above the line; but the fee comes out of the fund, the mark is the
fund, and the line is read on the mark, so a bigger charge in one year is
a lower line in the next. Section 14 found the fee decides the book; here
it decides the hurdle. The other eight are the same mechanism at $1bn and
20% at 8% and $20bn and 50% at 5%, at all three rates.

**The clawback on the yearly hurdle bites in every cell it charged, at
every hurdle, and what is left is the compounding hurdle.** The
prediction said more than half at 5% and all at 8%; it is 40 of 40, 38 of
38 and 34 of 34. The mechanism is the one written down — four charged
years of a 5% hurdle exempt less than a decade of it compounded — and it
has no exceptions on this tape, because no cell charges more than six
years of ten, most charge four or five, and 1.05 to the tenth is 63%
against four or five 5%s of marks that mostly do not grow. At 8% the clawback returns everything in 22 cells,
and they are exactly the 22 whose decade's gross is under 116% of the
capital, as predicted, to the cell. The $5bn fund at 20% paid $977m under
the yearly clause, had $356m exempted along the way, and gives $585m
back: the lifetime line at 5% is $943m of fee on a $5bn start, and the
yearly clause only ever kept $356m of it off the bill. What the clause
keeps after the clawback is $29.8bn, $9.4bn and $0.2bn at 2%, 5% and 8%
— and the compounding hurdle, with its own clawback, keeps $29.1bn, $9.2bn
and $0.3bn. The two clauses that section 17 found an order of magnitude
apart are within 3% of each other at 2% and 5% once the document has a
clawback in it, and both under $0.3bn at 8%.
A yearly hurdle with a terminal clawback is a compounding hurdle whose
exemption is collected at the end instead of along the way — the same
dollars, charged first and returned later rather than never charged.

**And it bites the cumulative clause too — in 18 cells of 126, and 56 of
504 across the four compounding clauses — which the prediction said could
not happen.** The $20bn fund at 20% and 5% is the case. The cumulative
line is cleared once, in 2021, when the NAV at $29.3bn after the fee
stands over a line that has compounded from $20bn for seven years to
$28.1bn; the charge is $493m. Then 2022 loses 39% and the fund ends the
decade at $31.9bn — over its mark, but under a lifetime line of $32.6bn.
The decade did not earn 5% a year, so the whole $493m comes back. The
prediction was that the compounding line exempts more than the lifetime
test, and it does, in the years before a charge: every missed year's
dollars, whole. What it does not do is look at the years after one. The
line resets to the NAV when a fee is charged and compounds from there,
so a charge in 2021 is final whatever 2022 does; the lifetime test is on
the NAV the fund winds up with. The cumulative hurdle looks back, the
clawback looks forward, and a fund that charged on the way up and gave it
back is the case the second half of the document was written for. All
18 cells are of this shape — one to three charged years, a gross on the
decade between 20% and 150% of the capital — and in 5 of them, three at
8% and the $20bn funds at 2% and 5%, everything comes back.

**The catch-up's clawback at 8% bites the whole surface, not the top of
it.** 8 of 10 bitten cells in the bottom half by gross at 2%, 17 of 19 at
5%, as predicted — and 13 of 34 at 8%, because at 8% it bites in 34 cells
of 42 and the bottom half holds 21. The lifetime catch-up at 8% finishes
at an excess of h / (1 − perf) over the capital, which is 1.159 / 0.7 =
166% of it, and no cell on the surface grosses that in a decade; so the
lifetime cap is the catch-up's unfinished form, everything above the
lifetime line, which is zero in the 22 cells under it and small in the
rest. The yearly catch-up at 8% charged $39.7bn across the surface and
keeps $0.4bn of it. Every clause at 8% keeps under $0.8bn once it has a
clawback, the yearly hard hurdle $0.2bn: at a hurdle the decade did not earn, the form of
the yearly clause is the order the dollars move in, and the clawback is
the amount.

So: with a clawback in the document the clause is the lifetime test, and
the yearly form is timing — the identity section 15 found for the mark,
and section 16 found a hurdle breaks, comes back for the hurdle once the
decade is charged as one year. Section 16 found a yearly hurdle is an
exemption because the mark absorbs what it lets through; the clawback is
the exemption done properly, at the end, on the whole life, and it
makes a yearly hurdle and a compounding one the same clause to within 3%
of the dollars.
And a catch-up stacked on a compounding hurdle is not only more dollars
in the charged years: it moves the line, because the line is read on a
mark the fee came out of, and on this tape that is the difference between
a fund that paid once in a decade and one that paid twice.

What this does not do: the clawback is terminal and the escrow earns
nothing — ~~an interim clawback tested every year, or escrowed dollars that
earn the fund's return, would both bite earlier and return less, and are
the next cells.~~ (Section 19: the interim test bites in the year of the
charge and returns *twice* the dollars, because it charges and refunds the
same dollars inside the year; the escrow that earns returns more too, and
the manager keeps a fifth of its growth.) The lifetime test is on the whole decade, so a fund that
wound up in 2022 would have been clawed harder than one that ran to 2024;
the wind-up date is the tape's end and not a choice. And the nine cells
where the stacked clause charged one year more say the line should be
run at two-and-twenty too, where the management fee moves the mark every
year by the same mechanism, which is the one schedule this section does
not run.

### 19. Test the clawback every year, let the escrow earn, and run the stack at two-and-twenty — and find a yearly hurdle with an interim clawback is the compounding hurdle until the first year the fund is over its line, and after that keeps what the compounding one gave up

Reproduce with: `python fill_realism.py --section 19` (arithmetic on section
11; nothing is re-run)

Section 18's clawback was the simplest form of the clause: tested once, at
wind-up, on an escrow that earned nothing. The document usually does
neither. The carry is tested at every distribution, and the escrow sits in
the fund or in treasuries. And section 18 ran everything at zero-and-thirty,
where the split is a constant, and found nine cells where the stacked
clause charged one year more than the compounding hurdle because the fee
comes out of the NAV the line is read on — which is what a management fee
does every year. So three arms on the same 42 cells at 2%, 5% and 8%,
under the four clauses that matter (the yearly hard hurdle, the compounding
one, the yearly catch-up and the stacked clause). `fund_walk(clawback=
"interim")` runs section 18's test at the end of every year on the life so
far — the carry paid to date against what the clause would charge on the
years so far as one, at the hurdle compounded through them — and what
stands over the cap comes back then, into the NAV the next year is sized
on, with the mark raised to meet it so a returned dollar is not charged as
excess twice. `fund_walk(escrow="fund")` lets the paid carry earn the
fund's own net return in every year after the one it was charged in, and
tests the escrow's *value*: the manager keeps the cap and the rest of the
value comes back. And the stacked clause and its neighbours run at
two-and-twenty, with and without the terminal clawback. 3,024 walks, under
a second.

The predictions, written first. The interim test bites earlier: in every
cell the terminal clawback bit on the yearly hurdle, the interim one
returns something before the last year, and in more than half of them the
first return is 2022, the year the surface loses. It returns less and the
manager keeps more: a dollar returned in 2022 goes back into a fund under
its mark and is part of the excess when the mark is re-cleared, so it is
charged again — fewer dollars returned across the surface at every hurdle,
and more kept in every cell where anything came back early. Section 18's
identity, the yearly hurdle within 3% of the compounding one once both are
clawed, does not survive it: under the interim test the yearly clause
keeps more than 3% over the compounding one at 2% and 5%. The escrow that
earns: the manager keeps a fifth of the escrow's own growth and the
investor seven tenths, and this tape ends on its high, so the manager
keeps more than with cash at 2% and 5% and the dollars returned are more
too; at 8% the 22 cells where everything came back stay exactly 22,
because under the lifetime line the cap is zero whatever the escrow
earned. Two-and-twenty: the 2% comes out of the NAV the line is read on
and the line compounds without it, so the stacked clause charges fewer
years than at zero-and-thirty at every hurdle; the cells where it charges
one year more than the compounding hurdle are still there, between 2 and
6 of the 126 against 3 at zero-and-thirty; and the yearly hurdle after its
clawback is still within 3% of the compounding one at 2% and 5%, because
the 2% is in both.

Seven predictions; four failed. The interim test bit *earlier* than
earlier — in the year of the charge — and returned more, not less; the
escrow's growth lifted two cells over a line their decade was under; and
at two-and-twenty the nine cells are gone, not fewer.

**The yearly hard hurdle at 20% participation — what the manager keeps,
$m, and what came back, under each clawback, with the year the interim
test first returned anything; then the stacked clause's years charged of
years up at the two schedules:**

```
                        terminal, cash        interim, cash          terminal, fund    stacked   stacked
   5% hurdle           kept    returned      kept   returned  first    kept   returned     0-30      2-20
   $0.1bn               26         9          25        21    2017      28        14        4/6       2/5
   $1bn                161       110         171       175    2017     178       150        2/5       2/4
   $2bn                267       232         307       308    2017     296       298        2/4       2/4
   $5bn                392       585         424       728    2017     437       690        2/4       1/4
   $10bn               766     1,156         606     1,615    2017     861     1,379        1/5       1/4
   $20bn                 0     2,182           0     2,296    2017       0     2,460        1/5       0/4
   $100bn                0        47           0        47    2021       0        48        0/5       0/0

   2% hurdle
   $5bn                994       187         685       880    2017   1,052       322        4/4       2/4
   $10bn             1,983       368       1,124     1,749    2017   2,101       645        4/5       2/4
   $20bn             2,258       762       1,266     2,282    2017   2,372     1,029        4/4       1/4
```

**Across the 42 cells, $bn — what the manager keeps and what comes back,
on the yearly hard hurdle, and the two clawed clauses against each
other:**

```
                                 2% hurdle           5% hurdle           8% hurdle
                              kept  returned      kept  returned      kept  returned
   terminal, cash (s. 18)     29.8     15.8        9.4     22.4        0.2     22.8
   interim, cash              19.6     34.3        9.2     26.1        0.3     22.7
   terminal, fund             31.5     20.0       10.6     25.7        0.3     25.9

   yearly over compounding, both clawed:
   terminal                  +2.4%               +2.4%              -26%
   interim                  +27%               +128%              +144%
   two-and-twenty, terminal  +2.6%               +2.2%              -58%
```

**The interim test gives a charge back in the year it is made, and until
the fund first stands over the lifetime line the yearly hurdle is the
compounding hurdle to the dollar.** The first return was 2017 in 87 of
the 112 cells, not 2022, and in 76 cells the first charge came back
whole the same December. 2017 is the first year the yearly hurdle charges
— the fund clears its mark and 5% — but three years of 5% compounded is
15.8% and three years of this tape made 9.8% at $5bn, so the life so far
is under its line and the cap is zero. The yearly clause charges 30% of
what stands over the mark plus one year's hurdle; the lifetime test allows
30% of what stands over the capital plus *every* year's hurdle; so the
charge comes back, and the same in 2020. That is the compounding hurdle's
arithmetic, done in two steps: in 80 of the 112 cells the yearly clause
with an interim clawback kept exactly the compounding clause's dollars,
year for year, up to and including the compounding clause's first charge.
At $5bn and 20%, 2021 charged $579m and returned $213m, and $366m is the
compounding clause's 2021 charge to the dollar. The return in a year the
fund *is* over the line is an identity: perf × (lifetime line − the mark
going in × (1 + h)), the hurdle dollars the yearly clause never exempted,
whatever the year made — $213m is 30% of ($5bn × 1.05⁷ − $6,024m × 1.05).
It held in 116 of the 116 partial returns on the surface, and the test
`test_the_interim_test_returns_a_charge_in_the_year_it_was_made…` shows
the same $15.7m coming back from a +20% year and a +40% one. So the
interim test does not return less: it returns $34.3bn at 2% against the
terminal's $15.8bn, because it charges and refunds the same dollars inside
the year, in every up year before the fund has earned its hurdle. The
mechanism written down — returned dollars charged again when the mark is
re-cleared — is not on the tape: the mark is raised to meet them, which
is the one line of the implementation, and after that they are under it.

**After the first year over the line the two clauses part, and the yearly
one keeps what the compounding one gave up.** 2022 loses, and both
clauses give 2021's carry back — the yearly clause its $366m, the
compounding clause its $366m. Then the lines differ. The compounding
clause's line was reset to the NAV when 2021 was charged and has
compounded from there; the return in 2022 does not un-reset it, because
the line resets on a charge and a refund is not one. In 2024 it charges
30% of what stands over a line 15.7% above the 2021 mark: $171m. The
yearly clause charges 30% of what stands over the mark plus one 5%:
$424m, and the lifetime cap at the end is $466m, so it keeps all of it.
The compounding clause looks back at the years since its last charge; the
lifetime test looks at the decade; and in 2024 the decade is over its
line while the three years since 2021 are not. So under the interim test
the yearly hurdle keeps 27%, 128% and 144% more than the compounding one,
where the terminal test had them within 3%. Section 18 said a yearly
hurdle with a clawback is the compounding one collected late; it is that
until the fund earns its line, and after that it is the clause that gets
paid for the recovery, because its own line is a year long. Across the
surface the manager keeps $19.6bn at 2% under the interim test against
$29.8bn under the terminal — a third less — and about the same at 5% and
8%: more in 27 cells, 26 of them under the knee, where the returned
dollars go into a book that grows with its NAV, and less in 49.

**The escrow that earns makes the manager a fifth richer on the growth
and two cells richer on the line.** It grew in all 112 charged cells —
median 16.6% — because the tape ends on its high and every charge is
before the end. The manager keeps $31.5bn at 2% against $29.8bn, $10.6bn
at 5% against $9.4bn, and in all 75 cells where both escrows keep
something the difference is 30% of the growth to the dollar; the
returned dollars are more too, $20.0bn and $25.7bn, the investor's 70%
of the same growth. That was the prediction. The 22 cells at 8% where
everything came back are 20: $2bn at 5% and 10% participation grossed
113% of their capital over the decade, under the 116% line, and the
escrow's growth is counted in the test — the NAV with the escrow's value
put back — so with a $484m escrow on $398m of charges the fund is over
its line and the manager keeps $12m. An escrow that earns the fund's
return is capital the fund did not have to earn its hurdle on, and the
lifetime test does not know the difference.

**At two-and-twenty the nine cells are gone, and the management fee is
ten times the carry.** The stacked clause's charged years fall 135 → 92,
75 → 40 and 22 → 8 across the surface, as predicted, and the yearly
hurdle after its clawback sits 2.6% and 2.2% over the compounding one at
2% and 5%, as predicted. But the cells where the stacked clause charged
one year more than the compounding hurdle are 0 of 126, not 2 to 6. The
$5bn fund at 20% and 5% shows why: at zero-and-thirty the stacked
clause's bigger 2021 charge took the fund from $1.5m under its 2024 line
to over it. At two-and-twenty the 2% has come out of the NAV for ten
years and the line has compounded from the capital for seven of them
before 2021 — the line stands 32% over the mark that year, not 17% — and
in 2024 the fund's excess over its mark is 12.6% against a line at 15.7%,
$270m under, under either clause. The catch-up still lowers the mark by
$68m; it cannot find $270m. The mechanism of section 18 is there and the
tape has nothing for it to tip. And the schedule that runs it: $159bn of
management fee across the surface at every hurdle, against $15.8bn, $5.4bn
and $0.1bn of incentive on the stacked clause — the fee that is not
hurdled, clawed or marked is the one that is ten times the one that is.

So: a terminal clawback is a statement about the decade; an interim one
is a statement about every year, and a yearly hurdle under it *is* the
compounding hurdle until the fund has earned its line, charged and
refunded in the same breath — and after that it is the better clause for
the manager, because its line restarts every year and the compounding
clause's restarts only on a charge. The escrow earning the fund's return
is capital in the test the fund never earned. And at two-and-twenty the
only clause that matters is the one that has no clause.

What this does not do: the interim test is run with the escrow in cash;
the arm with both (`"interim, fund"`) is in the sweep and not in the
tables, and differs from the cash arm by the escrow's growth in the years
it waited, which is under a year in most cells. ~~The escrow that earns
could earn treasuries instead, which is a rate this surface does not
carry. And the two-and-twenty surface is one schedule; section 15's
indifference return, run under the clawback, would say which schedule
the investor should have signed once the document has both halves.~~
Section 20 runs both.

### 20. Ask section 15's question of the finished document, and put the escrow in treasuries — and find a clawback is a bigger hurdle than the one in the clause, big enough to turn section 16 round against the wrong base and not against the right one

Reproduce with: `python fill_realism.py --section 20` (arithmetic on section
11; nothing is re-run)

Section 15 asked which schedule the investor should have signed and said
zero-and-thirty, at every size. Section 16 put a hurdle on two-and-twenty
and found it moved the bill and not the answer. Section 19 finished the
document — a hurdle with a clawback, tested at wind-up or every year — and
closed by saying the indifference return had not been run under it. So the
same 42 cells at 2%, 5% and 8%, yearly hard hurdle, on seven arms:
zero-and-thirty with no hurdle (section 16's base), and each of
zero-and-thirty and two-and-twenty with the hurdle alone, with the terminal
clawback and with the interim one. Each two-and-twenty arm is scored the
way sections 15 and 16 scored it — the algebra's call on the decade's mean
gross on the starting NAV, the walk's on the net and on the bill — against
plain zero-and-thirty and against zero-and-thirty with the same document.
And section 19's other loose end: `fund_walk(escrow="treasury",
escrow_rate=r)` lets the paid carry earn a flat rate, prorated by bars like
the hurdle, from the year after it was charged; it runs at 2% and 4% beside
cash and the fund, on the yearly hurdle at zero-and-thirty under the
terminal test. 1,386 walks, under three seconds.

The predictions, written first. The clawback is a bigger hurdle: in every
cell the terminal test bites and leaves the manager something, what he
keeps is perf of the final NAV plus the carry over the capital at the
hurdle compounded through the decade, so the rebate against the plain fifth
of the lifetime profit is perf × capital × ((1 + h)¹⁰ − 1) to the dollar,
whatever years were charged — a yearly hurdle of ((1 + h)¹⁰ − 1) / 10 on
the capital, 2.19%, 6.29% and 11.59%. So g\* against plain zero-and-thirty
falls further than section 16's 16% − 2h: to 11.6%, 3.4% and any profit,
and on the bill alone the clawed two-and-twenty is cheaper than plain
zero-and-thirty in more cells than the hurdle alone was — 8, 20 and 18 of
42 against section 16's 6, 15 and 17 — while on the decade's net it is
still 0 of 42 at every hurdle, because the clawback gives back carry and
the 2% is what sets the book. With both halves in both documents the
rebate is perf × h_eff on each side and the bigger incentive fee gets the
bigger one, so g\* against clawed zero-and-thirty is 16% + h_eff — 18%,
22% and 28% — and the investor prefers zero-and-thirty in 42 of 42 at
every hurdle, on the net and on the bill. The interim test at
two-and-twenty keeps less carry than the terminal at 2% and within 10% of
it at 5% and 8%, as it did at zero-and-thirty. The treasury escrow: the
manager keeps 30% of its growth to the dollar in every cell where it and
the cash escrow both keep something; at 2% it is worth less than the fund
escrow in at least 80 of the 112 charged cells and at 4% in at least 56,
the cells treasuries win in being the big ones, so at 4% every charged
cell at $100bn has a treasury escrow worth more than the fund's; and the
22 cells that return everything at 8% stay 22 at 2% and fall to 20 at 4%,
the two $2bn cells the fund escrow lifted over their line.

Seven predictions; two failed. The clawback took the whole carry where
the prediction said it would take the compounded hurdle's share of it, and
the clawed two-and-twenty beats plain zero-and-thirty on the net in 19
and 22 cells, where section 16 found none.

**The investor's decade net of fees, $m, and the manager's take, at 20%
participation under each arm — the plain base, then zero-and-thirty and
two-and-twenty with the hurdle alone, with the terminal clawback and with
the interim one:**

```
   5% hurdle            0-30 plain       0-30 none     0-30 terminal   0-30 interim      2-20 none    2-20 terminal   2-20 interim
   $0.1bn               100     43        114    34       123     26      146     25       95     40      102     32      112     32
   $1bn                 794    340        893   271     1,003    161    1,145    171      717    331      795    253      831    267
   $2bn               1,458    625      1,646   499     1,878    267    2,075    307    1,291    619    1,450    459    1,491    476
   $5bn               3,067  1,315      3,466   977     4,051    392    4,270    424    2,618  1,420    3,039    999    3,002  1,012
   $10bn              6,143  2,633      6,904 1,921     8,060    766    8,394    606    5,459  2,911    6,286  2,084    6,319  2,132
   $20bn              8,322  3,567      9,723 2,182    11,905      0   11,911      0    6,682  4,996    7,598  4,079    7,544  4,135
   $100bn             8,574  3,675     12,202    47    12,249      0   12,249      0   -6,571 18,803   -6,571 18,803   -6,571 18,803
```

**Two-and-twenty against plain zero-and-thirty and against zero-and-thirty
with the same document — g\*, the algebra's call, and the cells of 42 the
investor prefers two-and-twenty in on the net and on the bill, with the
algebra's score on each:**

```
                                        against plain 0-and-30                       against the same document
                             g*     algebra   net  agrees   bill  agrees          g*    algebra   net   bill
   hurdle alone     2%     12.0%        8       0     34       6     40          18.0%      0       0     0
                    5%      6.0%       29       0     13      15     28          21.0%      0       0     0
                    8%      any        42       0      0      17     17          24.0%      0       0     0
   terminal         2%     11.6%        9       0     33      15     34          18.2%      0       0     0
                    5%      3.5%       32      19     29      28     38          22.3%      0       0     0
                    8%      any        42      22     22      28     28          27.6%      0       0     0
   interim          2%     11.6%        9      18     33      24     27          18.2%      0       0     0
                    5%      3.5%       32      22     32      28     38          22.3%      0       0     0
                    8%      any        42      22     22      28     28          27.6%      0       0     0
```

(The hurdle-alone rows are section 16's numbers, reproduced.)

**The clawback is a hurdle of ((1 + h)¹⁰ − 1) / 10 on the capital, and at
two-and-twenty it is read on a NAV ten years of 2% have come out of.** The
identity held in 126 of 126 terminal cells that kept anything: the rebate
is 30% or 20% of the capital times 2.19%, 6.27% or 11.56% a year — the
2,515-bar decade, not the 2,520 the prediction compounded — whatever years
the yearly clause charged. That part was arithmetic. What it does at
two-and-twenty was not. The lifetime line compounds from the capital and
the NAV it is read on has paid 2% a year for ten years, so the fund stands
under its line at wind-up in 5, 14 and 33 cells of 42 and the whole carry
comes back: across the surface two-and-twenty charged $13.5bn at a 5%
hurdle and keeps $0.9bn, charged $10.2bn at 8% and keeps $0.7m. A
two-and-twenty document with an 8% hurdle and a clawback is two-and-nothing
on this tape. The $10bn fund at 20% and 5% ends 2024 at $15,459m with
$830m charged along the way, and $15,459m + $830m is $15m over a line at
$16,274m, so it keeps $3m. The prediction had the bill cheaper in 8, 20
and 18 cells; it is 15, 28 and 28, because the rebate is not the
compounded hurdle's share of the carry but, in a third of the surface, all
of it.

**And that is enough to turn section 16 round — against the base it used.**
Section 16 found the hurdled two-and-twenty cheaper on the bill in 15
cells at 5% and better for the investor on the net in none, because the
2% out of the NAV shrinks the book by more than the hurdle rebates. Under
the terminal clawback the investor is ahead on the net in 19 cells at 5%
and 22 at 8%; under the interim one in 18, 22 and 22, the 18 at a 2%
hurdle all under the knee. The $10bn fund at 20% and 5%: a bill $549m
lower than plain zero-and-thirty's, a book $405m smaller, the investor
$144m ahead. At $1bn and 20% the two are a wash — $87m less bill, $86m
less book, $1m — and the cells it loses are the ones past the knee, where
the gross is flat dollars and 2% of the NAV is most of it: $20bn pays
$512m more and grosses $212m less. The interim arm wins at a 2% hurdle
where the terminal does not because its refunds go back into the book in
the December they are made: the $1bn fund at 20% is charged $182m, gets
$99m back along the way, and grosses $1,136m on the bigger NAV — $2m more
than plain zero-and-thirty's $1,134m — against a bill $42m smaller. So
section 16's sentence, that a hurdle on two-and-twenty moves the bill and
not the answer, is a sentence about the hurdle; the clawback moves both.

**Against the document the investor would actually be offered, it moves
neither.** With the same hurdle and the same clawback in both schedules the
rebate is on both sides and the 30% gets more of it than the 20%, so g\*
rises to 18%, 22% and 28% and the investor prefers zero-and-thirty in 42
cells of 42 at every hurdle, on the net and on the bill, under the hurdle
alone and under both clawbacks. Section 15's answer stands with the
document finished: the only thing a hurdle or a clawback can do for
two-and-twenty is give back carry, the 2% is $158bn across the surface at
every hurdle and under every clause, and the turn-round above is what
happens when the other schedule has no clause in it at all.

**The interim test at two-and-twenty keeps half the terminal's carry at
2% and the same at 5% and 8%.** $5.5bn against $10.5bn, $0.81bn against
$0.90bn (9.7% under), $2.3m against $0.7m. The prediction held. And the
interim test leaves the manager under the cap the terminal test would have
left him on, in 99 of the 131 interim cells that kept anything, $18.9bn
across both schedules: a refund raises the mark, the next year's hurdle is
5% of a mark that stands over the lifetime line while the line grows 5% of
itself, and the clause exempts the difference — 30% × 5% × (mark − line),
which the test `test_the_interim_test_can_leave_the_manager_under_the_cap…`
shows to the dollar on a four-year walk. No test hands a manager dollars
he did not charge.

**Treasuries are a third of the fund's growth at 2% and two thirds of it
at 4%, and the same arithmetic.** The manager keeps 30% of the escrow's
growth to the dollar in 75 of 75 cells under every escrow, so the only
question is the growth: median 5.2% at 2% (3.3% to 7.8%), 10.9% at 4%
(6.7% to 16.1%), against the fund's 16.6%. The 2% escrow is worth less
than the fund's in 96 of the 112 charged cells and the 4% one in 84; at
$100bn, where the flat gross is 1–3% of the NAV over the decade, both
rates beat the book in 8 of 8, and the manager keeps $30.4bn, $9.8bn and
$0.2bn at 2% and $31.2bn, $10.2bn and $0.2bn at 4%, between cash and the
fund in every row. The 22 cells at 8% stay 22 at 2% and are 20 at 4%, the
same two $2bn cells: on $398m of charges the fund escrow was worth $484m
and put a fund $46m under its line $39m over it, so the manager keeps
$12m; treasuries at 2% are worth $424m and leave it $21m under, and at
4% $451m, $6m over — the manager keeps $2m. A treasury escrow never shrinks, which the fund's did
not either on a tape that ends on its high; the difference between them
is which number the document fixes.

So: a clawback is a hurdle compounded through the whole life and spread
flat, 6.3% a year for a 5% clause, and at two-and-twenty it is tested on
a NAV the management fee has been coming out of, so it takes most of the
carry and at 8% all of it. That is enough to make two-and-twenty the
cheaper document against a zero-and-thirty with no clause, in half the
surface, and not enough to make it the cheaper document against a
zero-and-thirty with the same clause, anywhere — the bigger incentive fee
gets the bigger rebate. The escrow's rate moves the manager's take by 30%
of whatever it earns and nothing else.

What this does not do: the arms are the yearly hard hurdle; ~~the
compounding hurdle and the catch-up under the clawback are in sections 18
and 19 at zero-and-thirty and would score the same way.~~ (Section 19 had
both at two-and-twenty under the terminal test, unread; section 21 scores
them and they do not: the compounding hurdle needs no clawback to turn
section 16 round, and the catch-up's clawback ties the two schedules on
the net in two cells and undercuts zero-and-thirty on the bill in nine.)
~~The treasury rate is flat across the decade, and the decade had a 0% and
a 5% in it.~~ (Section 21 runs the decade's own rates: between the two
flat rows in every charged cell.) And the comparison is still the
investor's decade on net dollars: a two-and-twenty manager who keeps $0.7m
of carry on a surface that grossed $203bn is not a manager, and the
equilibrium-size literature is about why that document is not offered.

### 21. Run the compounding hurdle and the catch-up under the clawback at two-and-twenty, and put the escrow on the decade's own rates — and find the compounding hurdle needs no clawback to do what section 20's did, an unfinished catch-up pays the investor the line under either schedule and settles the rest among the manager's dollars, and the treasury path is a 2023 escrow

Reproduce with: `python fill_realism.py --section 21` (arithmetic on section
11; nothing is re-run)

Section 20 found that a yearly hard hurdle with a clawback at
two-and-twenty is two-and-nothing — the lifetime line compounds from the
capital, the NAV it is read on has paid 2% for ten years, and at 8% the
carry comes back whole in 33 cells of 42 — and closed by saying the other
two clauses had only been run at zero-and-thirty. That was half wrong:
section 19's sweep walked both at two-and-twenty under the terminal test,
and nobody read the numbers against this question. The compounding hurdle
charged $1.7bn at 5% and kept $0.9bn; the catch-up charged $19.1bn and kept
$3.6bn; at 8% both kept under $2m. What had not been run was the interim
test on either clause at two-and-twenty, and the signing scores — the
indifference return, the net and the bill against plain zero-and-thirty
and against the same document — for any clause but the yearly one. So
section 20's seven arms again under each of the two clauses:
`clause_signing_sweep()` runs the compounding hurdle and the yearly
catch-up alone, with the terminal clawback and with the interim one, at
both schedules, and files each cell the way section 20 filed its own, with
the clause's own lifetime cap in it — the catch-up's cap is everything over
the line until the catch-up finishes, not perf of it. And the escrow:
`fund_walk(escrow="treasury", escrow_rate={...})` takes a table of rates by
calendar year, and `FED_FUNDS_BY_YEAR` is the decade's effective fed funds
as calendar-year means of FRED's monthly series, hard-coded so the repo does
not need the CSV: 0.13%, 0.40%, 1.0%, 1.8%, 2.2%, 0.38%, 0.08%, 1.7%, 5.0%,
5.1%, a decade mean of 1.78%. 1,890 walks, under four seconds.

The predictions, written first. The compounding hurdle alone turns section
16 round: it exempts every missed year whole, which is more than the
lifetime test exempts, so with no clawback it beats plain zero-and-thirty
on the net in at least 15 cells at 5% and at 8%, where the yearly hurdle
alone managed none. Against the same document nothing moves, 756 of 756,
because the 30% gets more of any exemption than the 20% and the 2% is
$158bn. The compounding hurdle's first charge is never refunded by the
interim test, because until the first charge the compounding line *is* the
lifetime line, so the charge is the cap to the dollar. The interim test
keeps under three quarters of the terminal's carry on both clauses at 2%
and 5%, as it did at zero-and-thirty. The catch-up's lifetime test finishes
a quarter of the hurdle dollars over the line — perf / (1 − perf) of them
at 20% — so the terminal test returns nothing in every charged cell past
that and something in every charged cell short of it, and the cells past
it are 30 or more at 2%, fewer than 21 at 5% and none at 8%. Two-and-nothing
survives at 8%: every clawed two-and-twenty arm keeps under $100m across the
surface. And the treasury path sits between the flat 2% and 4% escrows in
every charged cell, nearer 4% because the wait is mostly 2022–2024, and
lifts the same two $2bn cells over their 8% line that the 4% escrow did,
20 cells returning everything rather than 22.

Seven predictions; two failed. One on a tie of six hundredths of a
microdollar, which is the finding; one on the two $2bn cells, which the
path does not lift.

**The investor's decade net of fees, $m, and the manager's take, at 20%
participation and a 5% hurdle, under each clause — the plain base, then
two-and-twenty with the clause alone, with the terminal clawback and with
the interim one (section 20's yearly hurdle in the last column for the
terminal test):**

```
                                        compounding hurdle                        yearly catch-up               yearly hard
   5% hurdle       0-30 plain      alone     terminal    interim          alone     terminal    interim         terminal
   $0.1bn           100    43     105   33    105   33    116   29         89   44     89   44    111   35        102    32
   $1bn             794   340     810  255    810  255    859  238        659  373    659  373    832  302        795   253
   $2bn           1,458   625   1,474  466  1,474  466  1,516  450      1,199  686  1,255  630  1,464  579      1,450   459
   $5bn           3,067 1,315   2,976 1,028 2,993 1,011  3,002 1,012     2,503 1,540 3,047  997  3,051 1,012     3,039   999
   $10bn          6,143 2,633   6,070 2,346 6,299 2,118  6,330 2,121     5,088 3,252 6,274 2,067 6,274 2,274     6,286 2,084
   $20bn          8,322 3,567   7,544 4,135 7,544 4,135  7,544 4,135     6,281 5,387 7,618 4,050 7,544 4,135     7,598 4,079
   $100bn         8,574 3,675  -6,571 18,803 -6,571 18,803 -6,571 18,803 -6,571 18,803 -6,571 18,803 -6,571 18,803 -6,571 18,803
```

**Two-and-twenty against plain zero-and-thirty and against zero-and-thirty
with the same document, per clause — g\*, the algebra's call, and the cells
of 42 the investor prefers two-and-twenty in on the net and on the bill:**

```
                                           against plain 0-and-30                     against the same document
                                  g*    algebra   net  agrees   bill  agrees        g*   algebra   net   bill
   compounding   alone     2%   12.0%       8       0     34      15     35      18.0%      0       0     0
                           5%    6.0%      29      19     32      26     39      21.0%      0       0     0
                           8%     any      42      22     22      28     28      24.0%      0       0     0
                 terminal  2%   11.6%       9       0     33      15     34      18.2%      0       0     0
                           5%    3.5%      32      22     32      28     38      22.3%      0       0     0
                           8%     any      42      22     22      28     28      27.6%      0       0     0
                 interim   2%   11.6%       9      20     31      28     23      18.2%      0       0     0
                           5%    3.5%      32      22     32      28     38      22.3%      0       0     0
                           8%     any      42      22     22      28     28      27.6%      0       0     0
   catch-up      alone     2%   12.0%       8       0     34       0     34      18.0%      0       0     0
                           5%    6.0%      29       0     13       0     13      21.0%      0       0     0
                           8%     any      42       0      0       0      0      24.0%      0       0     0
                 terminal  2%   11.6%       9       0     33       0     33      18.2%      0       0     0
                           5%    3.5%      32       4     14      12     22      22.3%      0       0     9
                           8%     any      42      22     22      28     28      27.6%      0       1     6
                 interim   2%   11.6%       9      17     34      20     31      18.2%      0       0     0
                           5%    3.5%      32      20     30      28     38      22.3%      0       0     0
                           8%     any      42      22     22      28     28      27.6%      0       0     5
```

**Carry charged and kept across the 42 cells, $bn, and the cells where
everything came back:**

```
                                      2% hurdle              5% hurdle              8% hurdle
                                 charged  kept  all back  charged  kept  all back  charged  kept  all back
   compounding  0-30 alone         30.91 30.91      -      10.58 10.58      -        0.77  0.77      -
                0-30 terminal      30.91 29.05      1      10.58  9.20      1        0.77  0.25      3
                0-30 interim       37.91 15.48      2      13.07  4.04      4        0.85  0.14      4
                2-20 alone         10.74 10.74      -       1.73  1.73      -        0.03  0.03      -
                2-20 terminal      10.74 10.23      3       1.73  0.88      5        0.03  0.002     2
                2-20 interim       12.43  3.91      5       1.85  0.28     10        0.03  0.001     6
   catch-up     0-30 alone         56.05 56.05      -      47.18 47.18      -       39.73 39.73      -
                0-30 terminal      56.05 44.43      6      47.18 27.21      9       39.73  0.43     25
                0-30 interim       66.36 26.63      6      54.22 15.18      9       41.07  1.20     20
                2-20 alone         20.17 20.17      -      19.12 19.12      -       17.93 17.93      -
                2-20 terminal      20.17 16.58      5      19.12  3.56     14       17.93  0.0002   33
                2-20 interim       23.06  7.04      5      20.33  2.07     14       18.02  0.021    28
```

**The compounding hurdle does without the clawback what the yearly hurdle
needed one for.** With no clawback in the document the compounding hurdle
at two-and-twenty beats plain zero-and-thirty on the net in 19 cells at 5%
and 22 at 8% — the counts section 20's terminal clawback reached on the
yearly hurdle, and section 16's yearly hurdle alone reached in none — and
on the bill in 26 and 28. The $10bn fund at 20% and 5% says how. The yearly
clause charged it $830m over three years; the compounding clause charges
it once, $235m in 2021, 20% of what stood over a line that had compounded
from $10bn for seven years, and the fund keeps the rest in the book. The
investor's net is $6,070m against plain zero-and-thirty's $6,143m, so this
cell is one of the 23 it loses; under the terminal clawback the same fund
keeps $6.3m of the $235m and the investor has $6,299m, a win. The 19 cells
at 5% are not section 20's 19 — six differ — because the compounding clause
exempts along the way, in the years it does not charge, and the clawback
exempts at the end, on the whole decade; the two land on the same count
from different cells. The algebra agrees with the net in 32 and 22, as it
did in section 20, and its hurdle is the yearly rate, which a compounding
clause is not: g\* says 6% and the clause's exemption on this tape is
nearer the clawback's 6.3%.

**An unfinished lifetime catch-up pays the investor the line, under either
schedule, and settles everything else among the manager's dollars.** The
prediction was zero-and-thirty in 756 of 756; it is 755, and the one is a
tie at $0.00000006. The $100m fund at 5% participation and an 8% line
ends the decade at $215.58m under both documents — $100m at the 2,515-bar
decade's 8% compounded — because the catch-up's lifetime cap short of its
finish is *everything* over the line, and the finish is 43% of the hurdle
dollars at zero-and-thirty and 25% at two-and-twenty, which no cell on the
surface reaches at 8%. Zero-and-thirty grossed $152.0m and the manager
keeps $36.4m, all of what stood over the line; two-and-twenty grossed
$138.2m on a book the 2% had thinned, took $22.4m of management fee, and
keeps $0.2m, all of what stood over the line. The investor has $115.58m
either way. The same tie is at $10bn and 20% at a 5% hurdle, where both
documents leave the investor $6,273.6m and the bill is $435m lower at
two-and-twenty — which is why the catch-up's terminal clawback is the one
arm that undercuts zero-and-thirty with the same document on the bill, in
9 cells at 5% and 6 at 8%, with the investor no better off in any. Under
an unfinished catch-up the fee schedule decides who gets the slice above
the line — the manager, whole — and the smaller book the 2% buys comes out
of that slice, not the investor's. The investor is paid the hurdle and
nothing else; the test `test_an_unfinished_lifetime_catch_up_pays_the_
investor_the_line_under_either_schedule` has the two grosses $90m apart
and the two nets equal to the dollar. At two-and-twenty the interim test
on the catch-up does the same with the refunds: at $10bn and 20% it
refunds $1,219m into the book along the way, the book grosses $207m more
and pays $47m more management fee, and the manager keeps $161m where the
terminal test left him $1.2m — the investor's net is $6,273.6m under both.
The refund is the manager's.

**The compounding hurdle's charges are never refunded in their own year —
not the first, and not any.** 0 of 145 charges at two-and-twenty and 0 of
the charged cells at zero-and-thirty came back in the December they were
made, where section 19 found the yearly hurdle's first charge came back
whole in 76 cells of 112. Until the first charge the compounding line is
the lifetime line, the same product of the same factors, so the charge is
perf of the NAV over the line and so is the cap. After it the compounding
line resets to the NAV *after* the charge, which stands over the lifetime
line by (1 − perf) of what was over it, and compounds from there, so every
later charge is read over a line above the lifetime one and the escrow
stays under its cap. The interim test on this clause refunds only in a
losing year: 16 refunds in 2018 and 65 in 2022 at two-and-twenty, none
anywhere else. The yearly hurdle with an interim clawback is the
compounding hurdle charged and refunded in the same breath (section 19);
the compounding hurdle with one is the compounding hurdle, refunded when
the fund falls under the decade's line.

**The interim test keeps a third to a half of the terminal's on both
clauses, and at 8% the catch-up's refunds are the carry.** 38% and 32% of
the terminal's carry on the compounding hurdle at 2% and 5%, 42% and 58%
on the catch-up, as predicted; in no cell does the interim compounding
arm keep more than the terminal one, and the catch-up's does in one cell
at 5%. At 8% it does in six, the $100m row, and keeps $20.7m across the
surface where the terminal test left $0.2m: ninety-seven times, and still
nothing against $158bn of management fee. The six are under the knee,
where a refund sizes a bigger book: the refunds go in during 2017–2021,
the book grosses on them, and under a catch-up whose finish is 29% of the
capital over a line the fund is barely over, everything the book makes
above the line is the manager's. Two-and-nothing survives every clause
and both tests — $0.2m, $20.7m, $1.6m and $0.8m — because the line at 8%
is 116% of the capital whatever clause sits above it and the NAV it is
tested on has paid 2% for ten years.

**The catch-up's lifetime test finishes a quarter of the hurdle dollars
over the line, to the cell.** 5.5%, 15.7% and 28.9% of the capital at 2%,
5% and 8%. At 2%, 30 of the 35 charged cells stand past it and the
terminal test returns nothing in all 30; the 5 short of it all give
something back. At 5% it is 14 past and 20 short, 14 and 20; at 8% none
past and 34 short, 34. Past the finish the catch-up has charged the plain
fifth of the decade's profit and the lifetime test allows exactly that;
short of it the cap is the slice over the line, which is less than a
fifth of the profit by construction — over < 0.25 × hurdle dollars is the
same inequality as 0.2 × excess > over. So at 2% the clawed catch-up at
two-and-twenty keeps $16.6bn of $20.2bn, nearly the plain fee, and at 5%
$3.6bn of $19.1bn: the clause pays in full where the fund grossed 79% of
its capital net of the 2% over the decade, and gives most of it back
below that.

**The treasury path is between the flat rows in every cell, and it is a
2023 escrow.** 112 of 112 charged cells sit between the 2% and 4% escrows,
the manager keeps 30% of the growth to the dollar in 75 of 75, and the
kept dollars — $30.9bn, $10.1bn, $0.22bn — are nearer the 4% row ($31.2bn,
$10.2bn, $0.24bn) than the 2% ($30.4bn, $9.8bn, $0.21bn) at every hurdle.
Median growth 9.0%, 6.6% to 12.8%, against 5.2% and 10.9%. But the 22
cells at 8% stay 22, not 20. The $2bn fund at 5% participation was charged
$49.7m in 2017, $47.2m in 2020, $232.4m in 2021 and $69.1m in 2024; the 4%
escrow grew that $398m by 13.2% to $450.8m and put the fund $4.6m over its
line, and the path grows it 10.7% to $441.1m and leaves it $3.2m under.
The difference is 2018–2021. On the path the 2017 charge grows 17.3% over
seven years against 31.6% at 4%, because the four years it waited before
2022 averaged 1.1%; the 2021 charge grows 12.3% against 12.5%, the same
three years at 1.7%, 5.0% and 5.1%. Every charge made by 2021 — 2021 in
112 cells, 2020 in 107, 2017 in 88 — earns 12.3% on the path and the
earlier ones five points more; a flat 4% pays the earlier ones twice that.
The decade's rate was not 1.78% spread flat; it was nothing until 2022 and
5% after, and an escrow that waits through it is paid for the last three
years whenever it went in. No cell is charged in 2023, so none sits over
the 4% row.

```
                      treasury 2%     treasury path    treasury 4%        fund
   5% hurdle          kept  growth     kept  growth    kept  growth    kept  growth
   $0.1bn               26   +4.8%       27   +7.8%      27   +9.9%      28  +24.6%
   $1bn                165   +5.0%      168   +8.2%     169  +10.3%     178  +21.3%
   $2bn                274   +4.5%      279   +7.7%     281   +9.4%     296  +19.0%
   $5bn                407   +5.2%      419   +9.2%     423  +10.7%     437  +15.3%
   $10bn               801   +6.1%      826  +10.6%     838  +12.5%     861  +16.6%
   $20bn                 0   +6.4%        0  +11.2%       0  +13.2%       0  +12.7%
   $100bn                0   +6.1%        0  +12.2%       0  +12.4%       0   +1.9%
```

So: the compounding hurdle is the clause that turns section 16 round
without a second half, because its exemption is paid along the way and
is bigger than the one the clawback pays at the end — and against the
same document it still loses 126 of 126, because the 30% gets more of it.
The catch-up with a clawback is a different animal: short of its finish
it pays the investor the hurdle and hands the manager the rest, so two
documents with it in tie on the net wherever both are short, and the only
thing the 2% changes is which manager gets the slice. And two-and-nothing
at 8% is not a property of the yearly hurdle; it is a property of a line
at 116% of the capital read on a NAV that has paid 2% for ten years, and
no clause above the line changes what is under it.

What this does not do: the catch-up runs at the full rate; at 80% or 50%
the finish moves out — perf × hurdle dollars / (catch − perf) — ~~and the
tie window with it~~ (section 22: the window where both schedules are
short of it widens, 4 cells at 80% and 15 at 50%, and there is no tie in
it; short of the finish the investor is paid the line plus (1 − c) of the
slice, and the slice is the zero-and-thirty side's). The escrow path is on
the yearly hard hurdle at
zero-and-thirty only, section 20's arm, and the fund escrow's 16.6% against
the path's 9.0% says the comparison that matters is the book against
2023's 5%, which a treasury escrow in a decade that ended at 0.1% would
lose. And the lifetime line compounds a hurdle the document fixed in 2015;
a document that sets the hurdle to the treasury rate, as some do, would
have drawn a line at 19% over the decade instead of 63%, and every count
in this section is a count against the wrong line for that document.

### 22. Run the catch-up at 80% and 50% under the clawback, and put the escrow path on the other two clauses — and find the tie was the full rate's, a lower rate pays the investor on the zero-and-thirty side only, and an escrow that earns is a clawback on the compounding hurdle and the manager's whole gain on the catch-up

Reproduce with: `python fill_realism.py --section 22` (arithmetic on section
11; nothing is re-run)

Section 21 closed naming two things it had not run. The catch-up ran at the
full rate, where the lifetime cap short of the finish is everything over
the line and two documents with it in tie on the net to the dollar; at 80%
or 50% the finish moves out, to perf × hurdle dollars / (catch − perf).
Section 17 ran those rates on the yearly clause with no clawback and found
they barely moved, because the years that get charged finish the catch-up
at any rate. And the escrow path ran on the yearly hard hurdle only,
section 20's arm. So `catch_up_rate_sweep()` runs section 21's seven arms
on the 42 cells at 2%, 5% and 8% under the catch-up at 80% and at 50%, with
`lifetime_catch_up_finish()` giving each cell its own finish — a third of
the hurdle dollars at 80% and two-and-twenty, two thirds at 50%, against
the full rate's quarter — and `clause_escrow_sweep()` runs section 20's
escrow rows and section 21's path on the compounding hurdle and the
catch-up at zero-and-thirty under the terminal test: cash, treasuries at
2%, the fed funds path, treasuries at 4%, and the fund. 3,024 walks, under
half a second. The harness reproduces section 21's $10bn cell at 20% and a
5% hurdle under the catch-up's terminal clawback to the dollar,
$6,273,560,759.79 net to the investor, before anything new runs.

The predictions, written first. The finish moves out and the 2% row does
not notice: section 21's 2% row had 30 cells past 5.5% of capital and 5
under it with the nearest cell over standing 16% over its line, so 30 stay
past the finish at both rates; at 5% the 14 past 15.7% become 8 to 12 past
20.9% and 3 to 8 past 41.8%; at 8% none; and section 21's identity holds
at both rates, nothing returned past the finish and something short of it.
The tie does not survive the rate: short of the finish the cap at a rate c
is c of what stands over the line, the investor is paid the line plus
(1 − c) of the slice, and the slice is bigger under the document with no
2% in it, so the two ties are 0 at both rates and the investor prefers
zero-and-thirty in 378 of 378 against the same document at each. The
window — both schedules over the line and short of the finish — widens
from 2 cells to at least 8 at 80% and 12 at 50%, and in every one the net
gap is (1 − c) of the difference in the slices to the dollar. The charges
barely move, under 5% at 80% and 20% at 50% everywhere, and the lifetime
test is where the rate bites: the two-and-twenty terminal arm keeps at
least 10% less at 5% at 80% and 25% less at 50%. The path sits between the
flat 2% and 4% rows in every charged cell of both clauses, nearer 4%,
because neither clause charges in 2022 or 2023. The escrow turns the
compounding hurdle's clawback on: its charges sit 3% to 10% under the
lifetime cap in the cells the cash test did not bite, growth of g raises
the escrow by g and the cap by 30% of g, so the path bites in at least 20
cells at 2% and 12 at 5%, the fund in 30 and 20, and every newly bitten
cell still keeps more than cash. And the treasury rate is worth nothing to
the investor under an unfinished catch-up: short of the finish a dollar of
growth is a dollar of cap, so the manager keeps 100% of it and the
investor gets the cash arm's dollars back in every such cell, while the
growth lifts 2 to 4 of the 25 cells that returned everything at 8% over
their line.

Seven predictions; four failed. Three on counts that landed on the wrong
side of a threshold by a few cells, and one on a zero-and-thirty identity
section 21 never checked, which turns out not to be one.

**The lifetime finish, as a share of the capital, and the charged cells
past it on the terminal arms, with the cells past it that returned nothing
and the cells short of it that returned something; then the carry kept
across the surface, $bn:**

```
                                      2% hurdle                 5% hurdle                 8% hurdle
                              finish  past  nothing/something   finish  past  n/s      finish  past  n/s      kept 2%  5%    8%
   100%   0-and-30 terminal    9.4%   33/40    33/7             26.9%   18/38  18/19    49.5%   0/34   0/34     44.43  27.21  0.43
          2-and-20 terminal    5.5%   30/35    30/5             15.7%   14/34  14/20    28.9%   0/34   0/34     16.58   3.56  0.0002
    80%   0-and-30 terminal   13.1%   32/40    32/7             37.6%   17/38  17/20    69.3%   0/34   0/34     43.34  23.26  0.34
          2-and-20 terminal    7.3%   30/35    30/5             20.9%   10/34  10/24    38.5%   0/34   0/34     16.58   3.15  0.0002
    50%   0-and-30 terminal   32.8%   30/40    30/10            94.1%    0/38   0/33   173.4%   0/34   0/34     40.66  15.36  0.23
          2-and-20 terminal   14.6%   30/35    30/5             41.8%    6/34   6/28    77.1%   0/34   0/34     16.55   2.17  0.0002
```

**The finish moves out, the 2% row does not notice, and at zero-and-thirty
the charges can sit under the cap short of it.** At two-and-twenty the 30
cells past the finish at 2% are 30 at 80% and 30 at 50%, the 14 at 5% are
10 and 6, and at 8% nothing reaches 38.5% or 77% of the capital over a
line at 116% of it. On that arm the identity held in every charged cell at
every rate: the 30, 10 and 6 past the finish returned nothing, the 5, 24
and 28 short of it returned something, and 34 of 34 at 8%. The prediction
failed on the zero-and-thirty arm, where the same test returned nothing in
8 cells short of the finish — 1 at the full rate, which section 21 had
not looked at, 2 at 80% and 5 at 50%. The $20bn fund at 30% and 5% charged
$5,039m against a cap of $5,107m; at 80% the $5bn fund at 2% charged
$459.8m against $473.6m and at 10% $1,442.8m against $1,467.0m; and at
50% the whole $100m row at 5% charged $41.4m to $43.3m against caps $0.0m
to $1.2m above them. At 50% with a 30% incentive fee the yearly finish is
one and a half times the year's hurdle dollars, so no year on this tape
finishes, every charged year is half of what stands over the yearly line,
and the cap is half of what stands over the lifetime line; the two differ
by the hurdle dollars the yearly clause exempted along the way against the
ten compounded on the capital, which in a $100m fund that grossed 145%
of its capital is under 3% of the charges, and the test has nothing to
return. The identity that made section 21's finding is a two-and-twenty
fact on this tape — the 2% keeps that fund near the line, so the charges
are a fifth of the up years' excess and the cap is the thin slice at the
end.

**The tie was the full rate's. Short of the finish a lower rate pays the
investor (1 − c) of the slice, and the slice is on the zero-and-thirty
side.** No tie to the dollar in 378 comparisons against the same document
at 80% and none at 50%, and zero-and-thirty preferred in 378 of 378 at
each, on the net; at the full rate 2 of the 378 were ties. The $10bn fund
at 20% and 5% says where the dollars are. Two-and-twenty's terminal arm
leaves the investor $6,274m at every rate, because that fund ends $1.2m
to $1.5m over its line, the manager keeps c of that and the investor the
line whatever c is. Zero-and-thirty's ends $2,502m over the same line: the
investor had $6,273.6m at the full rate, the tie, and has $6,774m at 80%
and $7,532m at 50%, 20% and 50% of the slice. The gaps are −$500.1m and
−$1,258.2m, (1 − c) × ($2,501.8m − $1.2m) and (1 − c) × ($2,517.9m −
$1.5m) to the dollar; the $100m fund at 5% and 8%, section 21's other tie,
goes −$7.2m and −$18.7m the same way, 0.2 and 0.5 of $36.4m less $0.2m.
The window is 4 cells at 80% and 15 at 50%, not 8 and 12. At 80% the
two-and-twenty side stands over its line and short of its finish in 10
cells at 5%, and in 7 of them the zero-and-thirty side is past its 37.6%
finish, because the fund with no 2% in it is the one that gets far over:
3 cells, and the $100m fund at 8%; at 50% the zero-and-thirty finish is
94% of the capital, nothing reaches it, and the window is every cell where
two-and-twenty ends over the line and short — 14 at 5% and 1 at 8%. The
identity holds in every window cell where the test bit on both sides, 3 of
4 and 15 of 15, and the one it misses is the $5bn fund at 10% and 5%,
where the zero-and-thirty charges were $24.3m under the cap: the gap is
−$281.8m, (1 − c) of the slice is −$257.5m, and the $24.3m is the
manager's. The bill follows: the catch-up's terminal clawback undercut the
same document on the bill in 9 and 6 cells at the full rate, in 3 and 5 at
80%, in 0 and 0 at 50% — those were the cells where the two-and-twenty
manager was paid a whole small slice and the zero-and-thirty one a whole
big one, and once the investor keeps half of each the 2% is the bill
again.

**The charges barely move; the lifetime test is where the rate bites.**
The carry charged along the way moves by at most 3.4% at 80% and 15.8% at
50%, both on zero-and-thirty's interim arm at 8%, and at two-and-twenty by
under 0.5% and 8%: section 17's finding, that the years which get
charged finish the catch-up at any rate, is still true of the years. The
decade is another matter. Two-and-twenty's terminal arm keeps $3.56bn at
5% at the full rate, $3.15bn at 80% and $2.17bn at 50%, 11.4% and 39.1%
less, while at 2% it keeps $16.58bn, $16.58bn and $16.55bn, because the 30
cells past the finish keep the plain fifth of the decade's profit at every
rate and the 5 short of it are under the line and keep nothing.
Zero-and-thirty's goes $27.21bn, $23.26bn, $15.36bn at 5%, 14.5% and
43.5% less. The rate is a share of the slice at the end, and the slice at
5% is most of what the test leaves.

**The path is between the flat rows on both clauses, and on the
compounding hurdle it is a 2021 escrow.** 112 of 112 charged cells on the
catch-up and 80 of 80 on the compounding hurdle sit between the 2% and 4%
escrows, over the 4% row in none, growth a median 8.9% and 9.2%; the
clauses charge in 2016, 2017, 2019, 2020, 2021 and 2024, never in 2018,
2022 or 2023. The kept dollars are nearer the 4% row in five of the six
hurdle rows. The sixth is the catch-up at 8%: $0.50bn at 2%, $0.58bn on
the path, $0.66bn at 4%, $72m and $81m apart, because what is kept at 8%
is not 30% of the growth but the growth itself in the cells over the line
and the growth less the shortfall in the four the escrow lifts, and the
path's 8.5% on the $1bn cells sits 3.2 points over the 2% escrow's and
2.6 under the 4% one's. That is the prediction that failed on one row of
six. The
compounding hurdle's path is nearer the 4% row than the yearly hurdle's
was: 34 of its 80 charged cells were charged only in 2021 and 2024, where
the path's 9.8% is the 4% escrow's 10.0%, because a 2021 charge waits
through 1.7%, 5.0% and 5.1% and a 2024 charge waits through nothing.

```
   5% hurdle, 20%         cash      treasury 2%     treasury path     treasury 4%         fund
   compounding        kept       kept  growth      kept  growth      kept  growth     kept  growth
   $0.1bn               25        26   +4.5%        27   +8.1%        27   +9.3%       29  +23.2%
   $1bn                162       168   +4.1%       175   +8.3%       175   +8.4%      181  +15.6%
   $2bn                276       286   +3.6%       296   +7.3%       296   +7.4%      306  +14.2%
   $5bn                366       388   +6.1%       411  +12.2%       411  +12.4%      423  +15.7%
   $10bn               783       800   +6.1%       816  +12.2%       817  +12.4%      814  +11.2%
   $20bn                 0         0   +6.1%         0  +12.2%         0  +12.4%        0   +7.3%
   catch-up
   $0.1bn               41        44   +5.1%        45   +8.1%        45  +10.6%       47  +25.2%
   $1bn                337       347   +5.3%       350   +8.5%       352  +11.1%      363  +21.7%
   $2bn                625       634   +5.0%       640   +8.2%       644  +10.5%      662  +20.1%
   $5bn              1,245     1,317   +5.5%     1,351   +9.1%     1,359  +11.4%    1,380  +16.6%
   $10bn             2,502     2,664   +6.1%     2,713  +10.2%     2,733  +12.7%    2,765  +16.7%
   $20bn                 0         0   +6.3%         0  +10.5%         0  +13.1%        0  +11.8%
   catch-up, 8%
   $0.1bn               30        32   +5.1%        33   +8.1%        34  +10.6%       40  +25.2%
   $1bn                  0         0   +5.3%        10   +8.5%        19  +11.1%       55  +21.7%
   $2bn                  0         0   +5.0%         0   +8.2%         0  +10.5%        0  +20.1%

   across the surface, $bn, 2% / 5% / 8%:
   compounding kept   29.05 9.20 0.25   30.52 9.60 0.26   30.94 9.98 0.27   31.05 9.99 0.27   31.25 10.17 0.29
   test bites, cells     5    7    6       5    7    6      35    9    8      35    9    8      35   30   15
   catch-up kept      44.43 27.21 0.43  46.12 28.74 0.50  46.96 29.62 0.58  47.39 29.98 0.66  47.18 30.80 1.01
   all back at 8%       25                 25                21                21                20
```

**An escrow that earns turns the compounding hurdle's clawback on, and
the manager still keeps more.** In cash the terminal test bit the
compounding hurdle in 5, 7 and 6 cells of 35, 30 and 15 charged; on the
path it bites in 35, 9 and 8, and under the fund escrow in 35, 30 and 15
— every charged cell at 2% and at 8%. Section 21 said this clause's
charges are never refunded because each after the first is read over a
line above the lifetime one; the same arithmetic leaves them 2.5% to 5.5%
under the cap at 2% (median 3.6%), 4.7% to 10.9% at 5% and 5.4% to 17.5%
at 8%. The path grows a 2% hurdle's escrow 7.0% to 12.7%, and 70% of that
— the escrow's growth less the cap's 30% of it — is more than the room in
all 30 cells the cash test missed, so all 30 newly bite; the flat 2%
escrow grows it 3.5% to 7.9%, and 70% of that is less than the room in
every one, so it bites in the same 5 cells cash did. At 5% the median
room is 7.5% and 70% of the path's median 8.5% is 6.0%: two cells. The
prediction had 12 there and failed on that count. What the test does when
it bites is give back 70% of the growth over the room: $1.86bn came back
across the surface at 2% in cash, $3.06bn on the path, $3.33bn at 4%,
$3.77bn in the fund. And the manager is never worse off for it: in 75 of
the 75 charged cells that keep anything he keeps more than in cash, in
the 13 cells where both tests bite and both keep he keeps 30% of the
growth to the dollar, and in the 34 cells the path newly bites he keeps
the cash cap plus 30% of the growth, which is over his cash charges by the
room. Section 21's sentence that the compounding hurdle needs no clawback
is a sentence about an escrow in cash; an escrow that earns 9% hands the
clawback 6% of the charges to find.

**Under an unfinished catch-up the growth is the manager's whole, and the
one thing it does for the investor is lift four funds over the line — to
pay them the line.** In every charged cell that ends over the line and
short of the finish under both the cash escrow and the earning one, the
manager keeps 100% of the growth and the investor gets the cash arm's
dollars back, to the dollar: 20 of 20 at 2%, 18 of 18 on the path and at
4%, 17 of 17 in the fund, the counts differing because the growth pushes
a cell or three past the finish, where the cap is the plain fee and the
manager keeps 30% at the margin. The investor's final NAV in those cells
is the line under either escrow. The growth lifts cells: at 8% the
catch-up returned everything in 25 cells in cash and in 25 at 2%, and in
21 on the path and at 4%, 20 in the fund. The $2bn fund at 5% was charged
$647m, ended $55.6m under its line in cash, and the path grows $647m by
$64.6m, so it ends $9.0m over and the manager keeps $9.0m; the $1bn fund
at 20%, 30% and 50% was charged $337m, ended $18m to $25m under, grows
$28.7m, and the manager keeps $10.3m, $4.1m and $3.7m; the $2bn fund at
10% is $94m under and grows $61m. Section 21's yearly hurdle lifted none
of its 22 because it had charged the $2bn fund $398m; the catch-up charged
it $647m, and 10% of $647m covers the $55.6m. Every one of those dollars is
the manager's, and the investor who was under the line in cash is paid
exactly the line on the path.

So: ~~the tie was a property of the full rate, not of the catch-up~~ (section
23: of the full rate *and* of the yearly clause — under the stacked clause
at the full rate no window cell ties, because the compounding line keeps
the zero-and-thirty charges under the lifetime cap and a document that is
under its cap is paid its charges, not the line) — short
of the finish a rate c pays the investor (1 − c) of a slice that is $2.5bn
on the zero-and-thirty side of the $10bn fund and $1.2m on the
two-and-twenty side, so the lower rate is a zero-and-thirty concession and
the two-and-twenty investor is paid the line at every rate. The charges
along the way do not know the rate, as section 17 said; the slice at the
end does. And an escrow that earns is two different things under the two
clauses: on the compounding hurdle it is the clawback's only income,
because the charges sit a few percent under a cap that rises 30% of the
growth while the escrow rises all of it; on the catch-up it is the
manager's income, because the cap is the slice and the slice has the
escrow in it.

What this does not do: the escrow runs on the terminal test at
zero-and-thirty, section 20's arm; under the interim test the growth
accrues between refunds, and at two-and-twenty, where the catch-up's
terminal test returns everything in 33 cells at 8%, an escrow that grows
5% in three years would lift some of them the way it lifted the $2bn fund
here. ~~The catch-up at 80% and 50% is the yearly clause; the stacked clause
of section 18 has the rate in it too and ran at the full rate only. And
the hurdle is still the document's fixed 2%, 5% or 8%, which section 21
already said is the wrong line for a document that floats it.~~ Section 23
runs both.

### 23. Run the stacked clause at 80% and 50% under the signing arms, and float the hurdle to the treasury rate — and find the tie needed the yearly clause as much as the full rate, a rate on the stacked clause is a share of every charge and not of the slice, and the floating line is lowest in the years the fund earned, so it hands the manager 2017 and 2021 along the way and the lifetime test takes them back

Reproduce with: `python fill_realism.py --section 23` (arithmetic on section
11; nothing is re-run)

Section 22 closed naming two things it had not run. The stacked clause of
section 18 — the compounding hurdle with the catch-up on top of it — has
the rate in it too, and under the signing arms it had only been run at the
full rate; and the hurdle was still the document's fixed 2%, 5% or 8%,
which section 21 had already said is the wrong line for a document that
floats it. So `stacked_rate_sweep()` runs section 21's seven arms under
the stacked clause at the full rate, 80% and 50% — the interim test, both
schedules, the scores against plain zero-and-thirty and against the same
document, and section 22's finish and window — and `floating_hurdle_sweep()`
runs the same seven arms under the yearly hard hurdle, the compounding
hurdle and the catch-up with the line at the decade's own fed funds by
calendar year, at the same decade spread flat (1.78%), and at the flat 2%
every section since 16 has run. `fund_walk()` takes the hurdle as a table
by year now, the way it has taken the escrow rate since section 21; a year
the table does not name is an error, for the reason given there. 5,292
walks, three seconds. Before anything new is read, the zero-and-thirty
arms of the stacked sweep with no clawback and with the terminal one are
checked against section 18's file, 756 cells of 756 to the dollar, and the
flat 2% line of the floating sweep against sections 20's and 21's, 882 of
882. The flat 2% rows are not filed twice.

The predictions, written first. The rate changes the size of a charge and
not whether there is one, so the stacked clause at 80% and 50% charges the
years it charges at the full rate in all but ten of the 756 hurdled cells
at each rate. The tie is the full rate's here too: in every window cell
where the test bites on both sides the two documents tie at the full rate,
there are at least two, and at 80% and 50% there are no ties, the investor
prefers zero-and-thirty in 378 of 378 and the gap in every window cell is
(1 − c) of the slice. The charges fall more than the yearly catch-up's did
and more at two-and-twenty: at the 5% hurdle the two-and-twenty arm with
no clawback charges 6% less at 80% and 24% less at 50%, and its terminal
arm keeps 11.4% and 39.1% less, the yearly catch-up's falls. The finish is
the same and the identity is not: the cells past the finish on the
two-and-twenty terminal arm are section 22's within two, the identity
holds on that arm in every cell, and on the zero-and-thirty arm the
charges sit under the cap short of the finish in at least 8 cells across
the three rates. The path's lifetime line is the flat mean's, 0.2 to 0.3
points of capital under, so every cap on the path is under the flat
mean's by at most perf of that and never over it. The path is lowest in
the years the fund earned — 0.40%, 1.0%, 2.2%, 0.38%, 0.08% and 5.1% in
2016, 2017, 2019, 2020, 2021 and 2024, 9.2 points against 12 at 2% — so
on the yearly hard hurdle it charges more than the flat 2% and the flat
mean in every cell with the same years, adds 2016 where the years differ,
and under the terminal test keeps within 1% of the flat mean where both
tests bite and more where the mean's does not. And the catch-up does not
know which line it cleared: its charges on the path are the flat 2%'s to
the dollar in every cell with the same years, the cells that differ are
the ones the path charges in 2016, and the compounding hurdle on the
path charges 2016 or 2017 in more cells than the 2% line and sits between
section 18's 2% and 5% rows across the surface, nearer the 2%.

Seven predictions; six failed. One on the width of a count, and five on
the same thing from five sides: the fund is the only pot, and a line that
moves changes the fund the next line is read on.

**The stacked clause under the signing arms — the lifetime finish, the
charged cells past it on the terminal arms (returned nothing past it /
returned something short of it / under the cap short of it), and the carry
charged and kept across the surface, $bn:**

```
                                           2% hurdle                   5% hurdle                   8% hurdle
                                    finish  past   n/s/u             finish  past   n/s/u         finish  past   n/s/u       charged / kept  2%           5%           8%
   100%   0-and-30 terminal          9.4%   33/35   33/1/1           26.9%   20/30   20/2/8        49.5%   0/15   0/6/9      40.64 / 40.19   21.29 / 19.31   2.17 / 0.72
          2-and-20 terminal          5.5%   30/33   30/3/0           15.7%   14/25   14/7/4        28.9%   0/7    0/6/1      15.79 / 15.00    5.35 /  2.84   0.12 / 0.01
    80%   0-and-30 terminal         13.1%   32/35   32/1/2           37.6%   18/30   18/3/9        69.3%   0/15   0/7/8      40.33 / 39.95   20.08 / 18.29   1.88 / 0.63
          2-and-20 terminal          7.3%   30/33   30/3/0           20.9%   13/25   13/7/5        38.5%   0/7    0/6/1      15.56 / 14.85    4.83 /  2.57   0.12 / 0.01
    50%   0-and-30 terminal         32.8%   30/35   30/3/2           94.1%    1/30    1/5/24      173.4%   0/15   0/6/9      38.65 / 37.04   16.23 / 14.54   1.27 / 0.42
          2-and-20 terminal         14.6%   30/33   30/3/0           41.8%    6/25    6/8/11       77.1%   0/7    0/6/1      15.10 / 14.56    3.72 /  1.98   0.07 / 0.00
```

**The rate changes the years in seven cells of 1,512, and the tie needed
the yearly clause as much as the full rate.** 755 of 756 hurdled cells at
80% and 749 at 50% charge the years the full rate charges; the seven that
do not are the mechanism of section 18 run backwards, a smaller charge in
one year leaving a higher mark for the next line to be read on, and the
prediction held. The tie did not. The window — both schedules over the
line and short of the finish under the terminal test — has 7 cells at
the full rate, and in none of them does the test bite on the
zero-and-thirty side. The $10bn fund at 20% and 5% is the cell section 21
found the yearly catch-up tying in: under the stacked clause at
zero-and-thirty it is charged once, $1,335m in 2021, and never again,
because 2024's excess over the 2021 mark is 11.6% and the compounding
line stands 15.7% over it; it winds up $2,629m over the lifetime line with
$1,335m in escrow, and a cap of $2,629m has nothing to return. The
two-and-twenty side is charged $809m in 2021, ends $22.5m over its line,
and the test keeps the manager $22.5m. The investor is paid the line on
one side and the line less nothing on the other, and the gap between the
documents is −$1,294m, which is the charges. Section 21's tie was two
documents both at their cap; the stacked clause puts the zero-and-thirty
document under its cap in every window cell, because the compounding line
withheld 2024 before the lifetime line could. At 80% and 50% there are no
ties, zero-and-thirty is preferred in 378 of 378 against the same document
at each rate — those clauses held — and the identity, the gap as (1 − c)
of the slice, holds in 0 of 7 cells at 80% and 1 of 19 at 50%. The one is
the $10bn fund at 20% and 5% at 50%, where the test bites on both sides
and the gap is −$1,301.3m against (1 − c) of the slice of −$1,301.3m. The
identity was never about the catch-up's rate; it was about two documents
at their caps, and the stacked clause is at its cap in 1 cell of 33.

**A rate on the stacked clause is a share of every year's charge, not of
the slice at the end.** At the 5% hurdle the two-and-twenty arm with no
clawback charges $5.35bn at the full rate, $4.83bn at 80% and $3.72bn at
50%, 9.8% and 30.5% less, where the yearly catch-up's moved 0.2% and 1.1%
($19.12bn, $19.09bn, $18.91bn): over a compounded line the catch-up has
further to go, and at two-and-twenty the line stands 32% over the mark
in 2021 and no charged year finishes. That half of the prediction held,
and the other half failed the other way round. The terminal arm keeps
$2.84bn, $2.57bn and $1.98bn, 9.7% and 30.5% less — the same falls as the
charges, where the yearly catch-up's kept carry fell 11.4% and 39.1% on
charges that did not move. The lifetime test is where the rate bit the
yearly clause, because its charges stood over the cap and the cap short
of the finish is c of the slice; on the stacked clause the test returns
nothing in 28 cells of 30 at zero-and-thirty and 18 of 25 at
two-and-twenty at the 5% hurdle, so it has nothing to say and the rate
is paid for in the years. Two-and-twenty is still preferred against
plain zero-and-thirty on the net in 0 cells of 42 at 2% and 5% on the
unclawed arm at every rate, and in 21 or 22 at 8%, where the stacked
clause at two-and-twenty keeps $0.12bn against $158bn of management fee
and the question is section 20's two-and-nothing.

**The finish is the same; the identity is the yearly clause's.** The
two-and-twenty terminal arm has 30, 30, 30 cells past the finish at 2%,
14, 13, 6 at 5% and none at 8%, against the yearly clause's 30, 30, 30;
14, 10, 6; 0 — within two everywhere but the 80% cell at 5%, where the
stacked clause's smaller charges leave three more funds over a finish
that is 20.9% of the capital. The identity does not hold on that arm:
nothing comes back past the finish in every cell, but short of it the
charges sit under the cap in 4, 5 and 11 cells at 5% and 1 at 8% at each
rate, and in 2 of those the charges are the cap to the dollar, the $100m
fund at 5% participation under the 8% hurdle and the $2bn at 20% under
the 5%, both charged in 2021 and 2024. On the zero-and-thirty arm the count is 69 cells under the cap
and 3 at it across the three rates, against the 8 the yearly clause had
in section 22; at 50% and 5% it is 24 of 30, because a rate of 50% over
a line that already compounds takes half of what is left over it and
leaves the rest for the lifetime test to find nothing over. The clause
section 18 found the clawback bites nowhere on is the clause a rate
changes the charges on, and those are the same fact.

**The floating hurdle — the lifetime line, the carry charged and kept
across the surface under each line, $bn, the terminal test's bites, and
the charged years that differ from the flat 2% line on the unclawed
arms:**

```
                               0-and-30 none    0-and-30 terminal (bites/charged)     2-and-20 none    2-and-20 terminal (bites/charged)
   lifetime line                  charged         charged  kept   back                   charged         charged  kept   back
   hard hurdle
     path        119.05%           51.47           51.47  32.03  19.44  (42/42)           18.35           18.35  11.28   7.08  (37/37)
     flat mean   119.28%           46.86           46.86  31.90  14.96  (40/40)           17.71           17.71  11.23   6.48  (35/35)
     flat 2%     121.85%           45.52           45.52  29.75  15.77  (40/40)           17.41           17.41  10.49   6.92  (35/35)
   compounding hurdle
     path                          39.58           39.58  30.62   8.96  (14/40)           13.27           13.27  10.65   2.62  (11/34)
     flat mean                     33.08           33.08  31.25   1.83   (7/37)           11.53           11.53  10.97   0.57   (7/33)
     flat 2%                       30.91           30.91  29.05   1.86   (5/35)           10.74           10.74  10.23   0.51   (7/33)
   catch-up
     path                          56.86           56.86  45.80  11.06   (8/42)           20.06           20.06  16.38   3.68   (7/37)
     flat mean                     56.79           56.79  46.33  10.46   (6/40)           20.17           20.17  16.59   3.58   (5/35)
     flat 2%                       56.05           56.05  44.43  11.62   (7/40)           20.17           20.17  16.58   3.59   (5/35)

   years charged, path against flat 2%, no clawback:    cells differ   adds 2016   adds 2017   drops 2024   drops 2019
     hard         0-and-30 / 2-and-20                       22 / 6        12 / 0      4 / 1        5 / 1        3 / 0
     compounding  0-and-30 / 2-and-20                       25 / 10       13 / 0      7 / 7        6 / 1        0 / 0
     catch-up     0-and-30 / 2-and-20                       22 / 7        12 / 0      4 / 1        5 / 2        3 / 0
```

**The line is the flat mean's and the cap is not, because the cap is read
on a fund the line changed.** The path compounds to 119.05% of the capital
and the flat mean to 119.28%, 0.23 points apart as the algebra said, and
the prediction failed on its second clause: the caps on the path are
within perf of that under the flat mean's in 213 cells of 504, over the
flat mean's in 186 by up to 0.33% of the capital, and under it by more
than the line allows in 105, by as much as 1.31% of the capital in the
$1bn fund at 50% under the catch-up's interim test, where the path's fund
grossed $1,314m against the flat mean's $1,358m. The cap is perf of
what stands over the lifetime line with the escrow put back, and what
stands over it is the fund's — a fund that was charged more in 2017 and
2021 under the path is a smaller book in 2024, under the knee by the gross
it did not make, and under the interim test the refunds it got back in
the Decembers the life so far was under its line are a bigger book. Two
lines that compound to the same place do not put the same fund there.

**The path is lowest in the years the fund earned, and that is worth less
than it looks, because the year it is highest in is read on the decade's
biggest mark.** On the yearly hard hurdle at zero-and-thirty the path
charges $51.5bn across the surface against the flat mean's $46.9bn and
the flat 2%'s $45.5bn, and 22 of 42 cells charge different years from the
2% line: the path adds 2016 in 12, where a line at 0.40% is under the
$100m fund's 1.9% over its mark and a 2% line is not, and drops 2024 in
5 and 2019 in 3, because at the top of the surface the gross is section
11's flat dollars on a NAV the decade has grown and 2024's 5.1% is more
than the $5bn fund at 2% participation made over its mark. Cell for cell
the prediction failed everywhere it could. In the 51 cells that charge
the same years as the 2% line the path charges more in 31, not 51; in the
54 that charge the same years as the flat mean it charges more in 9. The
$1bn fund at 20% says why: its 2017, 2020 and 2021 charges on the path
are $40.1m, $48.3m and $124.4m against $37.7m, $43.7m and $118.8m at the
flat mean, 2.4, 4.6 and 5.6 more, and its 2024 charge is $97.4m against
$113.7m, 16.3 less, because 3.3 points of hurdle on the $1,525m mark 2021
left is $51m exempt where 4.9 points on the marks of 2017-2021, $1,103m
to $1,525m, was $52m — and the fund that paid $12.6m more by 2021 is a
smaller book, under its knee, that grossed $6.2m less. The hurdle is a
rate on the mark, the mark in 2024 is 2021's, and 2021 is the year the
fund was biggest. So the path charges $310.2m and the flat mean $313.9m.
Under the terminal test the two keep within 1% of each other in 67 of 75
cells where both bite, the eight apart by the cap's own difference above,
and there is no cell where the flat mean's test does not bite — it bites
in 40 of 40 and 35 of 35 on the hard hurdle, as it did in section 20 —
so the last clause had nothing to score.

**The catch-up knows the line it cleared after all, through the fund,
and the floating compounding hurdle hands the manager 2017 and 2021 and
has them taken back at the end.** On the catch-up the path's charges are
the flat 2%'s to the dollar in 44 cells of the 50 that charge the same
years, and the six they are not are the $2bn fund at 2%, the $5bn at 10%
and the $10bn and $20bn at 50% at zero-and-thirty and the $1bn at 2% and
$5bn at 10% at two-and-twenty, all under their knee, where the gross
follows the NAV and a different line in 2017 is a different book by 2024:
$5,008m against $4,895m at $20bn and 50%, 2.3% apart, on a gross $20m
apart. Of the 29 cells whose years differ, 9 differ by 2016 only; the
rest drop 2024 or 2019 at the top of the surface, as above. The
compounding hurdle is the clause the path moves most. At the $20bn fund
at 20% and zero-and-thirty the line after 2015 and 2016 stands 0.5% over
the capital on the path and 3.6% at the flat mean, so 2017 is charged
$303m against $69m; 2021's line is 0.08% over a mark the 2020 charge
reset, against 1.78%, so 2021 is charged $1,612m against $1,491m; and
2024 is not charged at all, because the line compounds 1.68%, 5.02% and
5.14% through 2022-2024 to 12.2% over the 2021 mark and 2024's excess
over that mark is 7.8%, where the flat mean's line is 5.4% and charges
$190m. Across the surface the path charges $39.6bn at zero-and-thirty
with no clawback against $33.1bn at the flat mean and $30.9bn at 2% —
over section 18's 2% row, not between it and the 5% row, and the
prediction failed on that clause while holding on the other (the path
charges 2016 or 2017 in 58 cells on the two unclawed arms against 44 on
the 2% line and 46 at the flat mean). Then the terminal test: it bites the path's compounding
hurdle in 14 cells of 40 at zero-and-thirty and 11 of 34 at
two-and-twenty, where it bit the flat mean's in 7 and 7 and section 18
found it bit the 2% line's in 5, and takes back $8.96bn and $2.62bn
against $1.83bn and $0.57bn, so the path keeps $30.6bn and $10.65bn
against the flat mean's $31.25bn and $10.97bn. At the $20bn fund the
$2,554m charged stands $129m over a cap of $2,425m, and $129m comes
back; the flat mean's $2,323m sits $92m under its cap and nothing does.
A line that is nothing in the years the fund earned and 5% in the years
it did not charges the manager's years whole and withholds the one the
flat line charged, and compounds to the same lifetime line the test is
run against; what it gave along the way it gives back at the end, with
interest the escrow did not earn.

So: section 22's tie was a property of the full rate and of the yearly
clause, two documents both at their caps, and the stacked clause is at
its cap in 1 window cell of 33 because the compounding line withheld
2024 before the lifetime line could; a rate under the full one on the
stacked clause is paid for in the years, 9.8% and 30.5% of the charges
at two-and-twenty, and not at the end, because the end has nothing over
the cap to take. And a hurdle that floats to the treasury rate is not a
flat line of the same mean with a different name: it compounds to the
same place and charges a different fund on the way there, lowest in the
years this fund earned and highest in the year its mark was biggest, so
on the yearly clause it exempts about what the flat mean exempts and on
the compounding clause it charges $6.5bn more and keeps $0.6bn less.

What this does not do: the floating line is one path, the decade this
tape covers, ~~and a decade whose rates were high in the years the fund
earned would turn every sentence above round~~ — section 24 hands the
same ten rates to other years and finds the charges along the way turn
round (the path with the six highest rates on the six charged years
charges $37.3bn on the yearly hurdle against $51.5bn) and what the
lifetime test leaves does not (within 0.5% of $32.0bn across nine
lines); the surface has one tape
and cannot say which decade is typical. The flat 2% line is the file's
and the flat mean is this section's, so the comparison nearest the path
is on 1.78% and not on a rate anyone writes into a document. ~~The escrow
under the floating line is cash; a document that floats the hurdle to
the treasury rate would put the escrow in treasuries too, and section
22's path on the escrow and this section's path on the line have not
been run together.~~ Section 24 runs them together. And the stacked
clause's interim test keeps $14.0bn
of $30.6bn charged at the full rate and 5% — under half, where the
terminal test keeps $19.3bn of $21.3bn — ~~and the window under the
interim test, where a refund in one December raises the mark the next
line is read on, is not in this section's tables~~; section 24 reads it
off the file, 2, 8 and 18 cells at the three rates, the yearly clause's
cells to the cell.

### 24. Put the path on the line and on the escrow together, and hand the decade's rates to other years — and find that under the compounding hurdle an escrow on the line's own path is the lifetime cap to the dollar wherever the fund ends on its line, that the order of the rates is the whole of the yearly hurdle's charge and almost none of what the manager keeps, and that the real decade is the escrow's best case and the compounding line's worst

Reproduce with: `python fill_realism.py --section 24` (arithmetic on section
11; nothing is re-run)

Section 23 closed naming three things. The escrow under the floating line
was cash, and a document that floats the hurdle to the treasury rate puts
the escrow in treasuries too, so section 22's path on the escrow and
section 23's path on the line had never been run together. The floating
line was one path, lowest in the years this fund earned, and every
sentence written about it was about that order. And the window under the
interim test had never been read on any clause. So
`floating_escrow_sweep()` runs section 21's seven arms under the yearly
hard hurdle, the compounding hurdle and the catch-up on four documents:
the flat 2% line with the escrow in cash (sections 20 and 21), the flat 2%
line with the escrow on the path (sections 21 and 22 at zero-and-thirty
under the terminal test; the other five arms are new), the path on the
line with the escrow in cash (section 23), and the path on both.
`permuted_line_sweep()` hands the decade's ten rates to other years —
reversed, ascending, descending, the six charged years given the six
highest rates with the biggest mark the highest ("earned high", section
23's sentence), the mirror ("earned low"), and three seeded shuffles —
and runs each on the three clauses at zero-and-thirty and two-and-twenty
with no clawback and with the terminal one, the escrow in cash and, on
the terminal arms, on the same permuted path. `interim_window()` reads
section 22's window off the interim arms sections 21, 22 and 23 filed.
9,576 walks, four seconds. Before anything new is read, section 23's path
rows are checked against its file, 756 cells of 756 to the dollar;
sections 21's and 22's escrow path at the 2% line, 126 of 126; sections
20's and 21's flat rows, 882 of 882; and the arms with no test are found
not to see the escrow in 252 of 252. The file keeps the clawed arms of
the two documents it did not have and the permutations with the escrow in
cash; the escrow-on-the-path arms are totals in the verdicts.

The predictions, written first. The escrow grows more under the path line
than under the 2% line, a median between 9% and 13% of the charges on the
hard hurdle at zero-and-thirty against section 21's 9.0%, and the manager
keeps 30% of it over cash to the dollar in 42 cells of 42 and 37 of 37 at
two-and-twenty. The escrow turns the path's compounding clawback on, as
section 22 found it turned the 2% line's on: the terminal test bites in at
least 35 cells of 40 at zero-and-thirty and 28 of 34, the manager keeps
more than in cash in every charged cell, and $31.5bn to $34bn across the
surface against section 23's $30.6bn. The kept carry orders both > line
alone > escrow alone > flat on the hard and compounding hurdles and both >
escrow alone > line alone > flat on the catch-up, both beats flat at
two-and-twenty on every clause, and on the hard hurdle the two moves add
to within 20%. Under the interim test the manager keeps more than in cash
in every charged cell and the interim arm still keeps less than the
terminal arm everywhere. On the hard hurdle the exemption is the rate
times the mark and the marks rise, so the reversed and descending paths
charge more than the real path's $51.5bn, the earned-high path charges
10% or more under the flat mean's $46.9bn, and catch-up over hard over
compounding holds in 8 permutations of 8. The hard hurdle and the
catch-up span under 30% from the lowest line to the highest and the
compounding hurdle, which compounds through every missed year, over 50%.
Every permutation compounds to within 0.1 points of 119.05%, the hard
hurdle's test bites 42 of 42 under each, its kept carry is within 5% of
the path's $32.0bn in 8 of 8, and the compounding hurdle's spans over
20%. The escrow's growth is a median over 10% under ascending, under 3%
under descending, the path's between, and the 30% identity holds in every
cell where both tests bite under every permutation. And the interim
window has the terminal's count within three cells on every clause and
rate, the identity holds in under half of it, and nothing in it ties.

Nine predictions; nine failed. Four on counts — the $100bn row and the
$20bn fund at 2% keep nothing under either escrow and the window counts
moved by four and five — and five on the things worth knowing.

**The four documents — carry charged, kept and returned across the
surface, $bn, with the cells the terminal test bites in, and the escrow's
growth over its charges where it earns:**

```
                                  flat 2%, cash            flat 2%, escrow path       path, cash               path, escrow path
                                  chg    kept   back        chg    kept   back          chg    kept   back        chg    kept   back
   hard
     0-and-30 terminal          45.52  29.75  15.77 (40/40) 45.52  30.93  19.13 (40/40) 51.47  32.03  19.44 (42/42) 51.47  33.39  23.74 (42/42)
     2-and-20 terminal          17.41  10.49   6.91 (35/35) 17.41  10.77   8.36 (35/35) 18.35  11.28   7.08 (37/37) 18.35  11.59   8.72 (37/37)
     0-and-30 interim           53.94  19.62  34.32         54.07  20.12  34.69         60.20  20.98  39.22         60.38  22.01  39.78
   compounding
     0-and-30 terminal          30.91  29.05   1.86  (5/35) 30.91  30.94   3.06 (35/35) 39.58  30.62   8.96 (14/40) 39.58  33.40  10.80 (16/40)
     2-and-20 terminal          10.74  10.23   0.51  (7/33) 10.74  10.74   1.05 (33/33) 13.27  10.65   2.62 (11/34) 13.27  11.58   3.25 (11/34)
     0-and-30 interim           37.91  15.48  22.43         38.03  15.96  22.79         46.31  15.44  30.87         46.43  16.42  31.41
   catch-up
     0-and-30 terminal          56.05  44.43  11.62  (7/40) 56.05  46.96  14.71 (39/40) 56.86  45.80  11.06  (8/42) 56.86  48.54  14.33 (37/42)
     2-and-20 terminal          20.17  16.58   3.58  (5/35) 20.17  17.05   5.10 (35/35) 20.06  16.38   3.68  (7/37) 20.06  17.04   5.03 (35/37)
     0-and-30 interim           66.36  26.63  39.73         66.49  27.73  40.08         69.56  29.83  39.72         69.77  31.51  40.25

   escrow growth, median (range), 0-and-30 terminal:   hard 9.1% (7.2-12.4)  /  10.0% (8.0-13.2)      compounding 9.2% (7.0-12.7)  /  11.1% (9.0-13.3)
   the manager keeps 30% of it, where both keep:        34 of 34  /  35 of 35                           4 of 4  /  9 of 9, and all of it in 0  /  24 cells
```

**On the hard hurdle the escrow is worth what it was worth, and the two
paths add.** The escrow's growth under the path line is a median 10.0%
of the charges, 8.0% to 13.2%, against 9.1% under the 2% line, because
the path line charges 2016 in twelve cells that wait eight years and
drops 2024 in five that wait none. The lifetime test bites in 42 cells of
42 under either escrow, the manager keeps 30% of the growth over cash to
the dollar in the 35 cells that keep anything, and the investor is
returned 70% of it in all 42: $23.74bn comes back against $19.44bn. The
prediction failed on seven cells that keep nothing — the $100bn row and
the $20bn fund at 2%, whose decade ends under the lifetime line, so the
cap is nothing and the growth comes back whole. Across the surface the
kept carry is $33.39bn with both paths, $32.03bn with the line alone,
$30.93bn with the escrow alone and $29.75bn with neither: the line's move
is $2.28bn and the escrow's $1.18bn, and the two together are $3.64bn
against $3.46bn summed, 5% apart, with the difference 30% of the growth
on the charges the line added. At two-and-twenty, $1.10bn against $1.06bn.

**On the compounding hurdle an escrow on the line's own path is the
lifetime cap, to the dollar, in every cell the fund ends on its line.**
The second prediction failed the other way round from section 22: the
escrow path turned the 2% line's test on in 35 cells of 35, and turns the
path line's on in 16 of 40, two more than cash, while the manager keeps
the escrow's whole growth in 24 cells — $33.40bn across the surface
against $30.62bn. The $10bn fund at 20% is charged $1,898m in 2017, 2020,
2021 and 2024, the escrow compounds to $2,141,707,653, and the cap is
$2,141,707,653: not near, equal. The reason is an identity. Deflate
every number by the line's own compounding, so that the lifetime line is
the capital and the compounding hurdle line between charges is the
deflated NAV the last charge left. A charge is perf of what stands over
the line, and leaves the deflated NAV (1 − perf) of that over it, so each
charge deflated is perf / (1 − perf) of the deflated NAV's rise since the
last one, and the charges telescope to perf / (1 − perf) of the rise from
the capital to the last charged NAV. An escrow earning the line's rates
is exactly those deflated charges, inflated back. The cap is perf of the
final NAV plus the escrow over the lifetime line, and the final NAV over
the lifetime line is that same rise plus how far the fund ended over its
compounding line — which is nothing in a year it was charged, because the
line resets to the NAV the charge left, and negative in a year it was
not. So the escrow stands over the cap by perf of how far the fund ended
under its own compounding line, and never under it: the test returns
exactly that, and nothing where the fund ended on its line. The $10bn
fund charged 2024 and ended on its line, the escrow is the cap, and
nothing comes back; the $20bn fund at 20% did not charge 2024, ended
under its line, and the test returns $358.0m, which is 30% of the
shortfall. The count is 24 cells of 24 at the cap to the dollar at
zero-and-thirty and 23 of 23 at two-and-twenty, and 30% of the shortfall
in the 11 of 16 cells that end under their line and keep anything; the
five that do not — the $10bn and $20bn funds at 2% and the $100bn fund
at 10%, 20% and 30% — end so far under their line that 30% of the
shortfall is more than the escrow, and everything comes back. With the escrow at a flat 2% under the path line, or on
the path under a 2% line, the identity is 0 of 35: section 22's clawback
on the compounding hurdle was the escrow's growth at rates the line did
not compound at. The room under the cap in cash — a median 3.6% of the
charges under the 2% line, 6.8% under the path line — is not a few
percent of slack; under the path line it is the growth the escrow has
not yet earned.

**The escrow's path is worth more than the line's path on the compounding
hurdle too, and the catch-up at two-and-twenty prefers the escrow alone.**
The ordering prediction held on the hard hurdle and the catch-up at
zero-and-thirty and failed on the compounding hurdle: both $33.40bn,
escrow alone $30.94bn, line alone $30.62bn, flat $29.05bn — the escrow's
$1.89bn against the line's $1.57bn, where the prediction had them the
other way about because section 23 counted the line's $6.5bn of extra
charges and not the $9.0bn the test took back. On the catch-up at
two-and-twenty the escrow alone keeps $17.05bn and both $17.04bn, because
the line alone keeps $16.38bn against the flat's $16.58bn (section 23)
and the escrow adds the same $0.47bn to $0.66bn to either. The two moves
add on the hard hurdle only; on the compounding hurdle both is $4.34bn
over flat against $3.45bn summed, because the escrow's growth is the
manager's whole under one line and 30% of it under the other, and on the
catch-up $4.11bn against $3.90bn. The interim arms: the growth between
Decembers is a median 2.1% on the hard hurdle and 2.6% on the compounding
one, because each December's refund empties the escrow, the manager keeps
more than in cash in every cell that keeps anything — 35 of 35 at
zero-and-thirty and 30 of 30 at two-and-twenty on the hard hurdle — and
the interim arm keeps $22.01bn against the terminal
arm's $33.39bn on the hard hurdle, $16.42bn against $33.40bn on the
compounding, $31.51bn against $48.54bn on the catch-up. The prediction
failed on the same seven cells as the first.

**The decade's rates handed to other years — the lifetime line, the
charges across the surface with no clawback at zero-and-thirty and
two-and-twenty, the carry kept under the terminal test with the escrow in
cash and on the same path, $bn, and the cells that charge 2024 (of 42):**

```
                             hard                                compounding                           catch-up
                lifetime   chg 0-30  chg 2-20  kept  kept+esc  2024   chg 0-30  chg 2-20  kept  kept+esc  2024   chg 0-30  chg 2-20  kept  kept+esc  2024
   path          119.05%    51.47    18.35    32.03   33.39     30     39.58    13.27    30.62   33.40     24     56.86    20.06    45.80   48.54     30
   reversed      119.14%    50.36    18.21    32.03   32.28     42     32.10    11.30    32.10   32.53     35     58.98    20.24    47.66   48.23     42
   ascending     119.07%    46.00    16.83    32.02   33.43     30     40.04    13.38    30.42   33.44     23     56.99    19.97    46.59   49.47     30
   descending    119.13%    55.06    19.45    32.03   32.15     42     32.35    11.33    32.35   32.50     35     59.51    20.29    46.96   47.29     42
   earned high   119.12%    37.26    14.58    31.91   32.76     30     32.84    11.52    31.10   32.78     30     51.53    19.76    45.80   47.66     30
   earned low    119.06%    58.76    20.01    32.01   33.19     42     37.76    12.78    30.95   33.23     24     61.60    20.39    47.74   49.28     42
   seed 1        119.11%    52.39    18.85    32.02   32.81     37     34.60    11.78    31.27   32.93     27     58.70    20.23    47.05   48.47     37
   seed 2        119.08%    52.56    18.67    32.05   32.96     41     34.73    11.87    31.00   32.98     27     59.07    20.26    46.78   48.93     41
   seed 3        119.11%    46.51    16.86    31.99   32.86     30     34.57    11.78    31.11   32.93     27     56.90    19.98    46.75   48.55     30

   span, lowest line to highest, charges at 0-and-30:   hard 57.7% (earned high to earned low)   compounding 24.8% (reversed to ascending)   catch-up 19.6%
   span of the kept carry, terminal, 0-and-30:          hard 0.5%                                  compounding 6.4%                           catch-up 4.2%
```

**The order of the rates is the whole of the yearly hurdle's charge and
almost none of what the manager keeps.** The sixth prediction had the
clauses backwards. The yearly hard hurdle's charges span 57.7% across the
nine lines, from $37.26bn under earned-high to $58.76bn under earned-low,
and the compounding hurdle's 24.8%, from $32.10bn to $40.04bn, because
the yearly clause forgets each year's rate at the year's end and the
compounding clause carries a missed one forward: a 5% that lands on 2023,
which nobody charges, is nothing to the yearly clause and is still in the
line in 2024 for the compounding one. Earned-high puts 5.14% on 2024 and
5.02% on 2021, the two biggest marks, and 2.16% on 2020, and exempts
$533.8m of the $2,635m the plain fifth would take from the $10bn fund at
20%, where the real path exempts $274.6m; across the surface it charges 20.5% under the flat mean,
not 10%. The reversed path charges more than the real path in 34 cells
of 42 and less across the surface, $50.36bn against $51.47bn, because
the eight it charges less in are the $20bn and $100bn funds, where 1.83%
on the 2021 mark of a $100bn fund at 20% is about $1.9bn of exemption
against the path's $84m and its 2024 charge at 0.13% does not make it up; and
the fifth prediction failed on that clause while the others held
(descending $55.06bn, catch-up over hard over compounding in 8 of 8).
Then the lifetime test: every line compounds to between 119.05% and
119.14% of the capital, the differences being which rate fell on a
252-bar year, and the hard hurdle's kept carry is $31.91bn to $32.05bn
across all nine — 0.5% apart on charges 58% apart. The $10bn fund at 20%
is charged $2,103m under earned-high and $2,361m under the path, keeps
$2,063.1m and $2,063.9m, and the test returns $39.8m and $297.0m: the
cap is perf of what stands over a line every permutation draws in the
same place, and the order of the rates decides what the manager is paid
along the way and what he gives back, not what he keeps. The seventh
prediction failed on earned-high, whose hard-hurdle test bites in 20
cells of 39 because its charges sit under the cap in the other 19, and
on the compounding hurdle's kept span, 6.4% and not 20%: $30.42bn under
ascending to $32.35bn under descending, where the reversed and descending
paths put the decade's lowest rates on 2022-2024, charge 2024 in 35 cells
of 35, end on their line everywhere, and have nothing taken back.

**The real decade is the escrow's best case and the compounding line's
worst.** The escrow's growth on the hard hurdle is a median 10.6% of the
charges under ascending, 10.0% under the real path, 1.0% under
descending and 1.8% under reversed, and the 30% identity holds in every
cell where both escrows keep anything under every permutation — the
eighth prediction failed on the cells that keep nothing, as the first
did. The escrow's path adds $1.41bn to the hard hurdle's kept carry under
ascending, $1.36bn under the real path and $0.11bn under descending:
what the escrow is worth is which rates come after the charges, and this
decade's came after. The real path is also the line that charges most on
the compounding hurdle but one, $39.58bn against ascending's $40.04bn,
and the earned-high path charges $32.84bn on it — under the flat mean's
$33.08bn, and within 2.3% of the reversed path's $32.10bn, so on the
compounding hurdle the decade whose rates were high in the years the
fund earned charges about what the decade whose rates ran backwards
charges. Section 23's sentence about the charges was right and about the
rest was not.

**The window under the interim test is the same cells on both clauses,
and the test bites on both sides in all of them.** Section 22's window —
both schedules over the lifetime line and short of the catch-up's finish
— read on the interim arms has 2, 8 and 18 cells at the full rate, 80%
and 50% on the yearly catch-up and 2, 8 and 18 on the stacked clause, the
same cells with the same dollars over the line on each side: the $10bn
fund at 20% and 5% stands $2,798.8m over its line at zero-and-thirty and
$161.2m at two-and-twenty under either clause at 80%, because under the
interim test the yearly catch-up is the compounding one until the fund
has earned its line (section 19). The terminal counts were 3, 4, 15 and
7, 7, 19, so the ninth prediction failed on the yearly clause at 80% and
the stacked one at the full rate. Nothing in the window ties, the
identity holds in 0 cells, and where the terminal test left the stacked
clause's zero-and-thirty side under its cap in every window cell, the
interim test bites on both sides in 28 of 28: a December refund keeps the
escrow at the cap, so both documents are at their caps and the investor's
gap is the slice plus what the refunds earned in two books of different
size — $216.9m against (1 − c) of the slice of $153.0m for the $1bn fund
at 2% and 5% at 50%.

So: a document that floats the hurdle to the treasury rate and puts the
escrow in treasuries too has, on the compounding hurdle, no clawback at
all in a fund that ends on its line, because the escrow and the cap are
the same number, and a clawback of exactly 30% of the end-of-life
shortfall in one that does not; on the yearly hurdle it has section 20's
clawback with the escrow's growth split 30/70 as before. The order in
which the decade's rates arrive is the whole of the yearly hurdle's
charge, a 58% spread across nine lines that compound to the same place,
and 0.5% of what the manager keeps under the lifetime test. And the
decade this tape covers put its rates after the charges, which is the
escrow's best case, and under the fund's earning years, which is the
compounding line's worst.

What this does not do: the identity is for the compounding hurdle under
the terminal test; the stacked clause — the catch-up on the compounding
line — charges the catch-up's share over the line and not perf of it, so
its deflated charges do not telescope, and ~~whether an escrow on its own
path stands over or under its cap has not been run~~ section 25 runs it:
over the cap by 70% of the growth less what the line withheld, which is
nothing where 2024 was charged and a quarter of the charges where it was
not. The permutations are
nine lines on one tape; the fund's charged years are the tape's, and
earned-high is built from them, so it is the worst case for this fund
and not for a fund. The escrow on the permuted paths is read on the
terminal arms only, and the window under the interim test with an
escrow that earns — ~~where a refund in one December is 30% smaller for the
growth since the last~~ — is in no table; section 25 finds the window's
December is the one the fund is under its lifetime line in, where the
cap is nothing and the refund is the whole escrow, growth and all.

### 25. Run the stacked clause on the floating documents with the escrow on its own path, and read the interim test December by December — and find that the stacked clause's escrow stands over its cap by 70% of the growth less what the line withheld along the way, which is nothing in a fund that charged 2024 in full and 24% of the charges in one that did not, so the $10bn fund that was at its cap to the dollar on the compounding hurdle is $321m under it on the stacked one; and that under the interim test the compounding hurdle's refund is 30% of the shortfall under the line less 70% of every earlier refund at the line's rates, to the dollar in 546 Decembers of 546

Reproduce with: `python fill_realism.py --section 25` (arithmetic on section
11; nothing is re-run)

Section 24 closed on an identity for one clause. Under the compounding
hurdle an escrow earning the line's own rates is the lifetime cap to the
dollar wherever the fund ends on its line, because the charges deflated by
the line telescope; the stacked clause — the catch-up on the compounding
line — charges c of what stands over the line while catching up and perf of
what stands over the mark once caught up, its deflated charges do not
telescope, and whether its escrow stands over or under its cap had not been
run. The window under the interim test with an escrow that earns had been
in no table either. So `stacked_escrow_sweep()` runs section 21's seven
arms under the stacked clause at the full rate, 80% and 50% on section 24's
four documents — the flat 2% line in cash (section 23's rows), the flat
line with the escrow on the path, the path on the line in cash, and the
path on both — and, because the first run found every window cell at the
2% line and on the path past the lifetime finish, on the flat 5% and 8%
lines in cash (section 23's rows) and with the escrow on the path, which is
where section 23's window is. The plain compounding hurdle runs beside the
stacked clause on every document, and `interim_refund_identity()` reads
every interim walk December by December against the identity the
telescoping gives it. 9,408 walks, six seconds. Before anything new is
read, section 23's stacked rows at the three flat lines are checked against
its file, 2,268 cells of 2,268 to the dollar; section 24's compounding
rows on the two escrow-path documents, 336 of 336, the $10bn fund at 20%
among them at $2,141,707,653 of escrow against a cap of $2,141,707,653;
section 23's compounding rows on the path, 252 of 252; and sections 20's
and 21's compounding rows at the flat lines, 882 of 882. The file keeps the
stacked clause on the five documents it did not have and the compounding
hurdle's interim arms with the December reading.

The predictions, written first; the last two after the first run of the
four documents had found the window empty on them, and before the 5% and 8%
documents ran. The stacked clause's room under its cap in cash is a fraction
of a percent of the charges — section 23's $10bn fund at 20% sat $0.5m under
a $2,632m cap at the 2% line — because a finished catch-up charges the
plain fifth over the mark and the plain fifth's charges are the cap in a
fund that ends on its mark, so with the escrow on the path the terminal
test bites in at least 36 charged cells of 40 at zero-and-thirty and 24 of
34 at two-and-twenty against the compounding hurdle's 16 and 11, and the
escrow is the cap to the dollar in 0 cells that end on their line against
24 of 24. The lifetime cap is linear in the escrow, with slope perf past
the lifetime finish and slope c short of it, and the cash twin ends on the
same NAV, so escrow − cap = (charges − cash cap) + (1 − perf) × growth past
the finish and (1 − c) × growth short of it, to the dollar, in every cell
where the twins are on the same side of the finish, on the compounding
hurdle too, and the cells on different sides are under 6 of 42. At the full
rate and zero-and-thirty the escrow stands over the stacked cap by a median
6% to 9% of the charges and the $10bn fund at 20% has $150m to $250m
returned where the compounding hurdle returned nothing. Where both tests
bite the manager keeps c of the growth short of the finish and perf of it
past it, to the dollar; the stacked clause with both floating keeps $43bn
to $48bn at the full rate, $1.0bn to $1.8bn over cash, and 80% and 50%
within 3 points of section 23's −0.6% and −7.8%. The terminal window on the
path with the escrow on it is the cash path's within 3 cells and never
bigger, the interim window is section 24's 2, 8 and 18 within 2, the
(1 − c) identity holds in 0 cells, nothing ties, and the interim test bites
on both sides in every window cell. Under the interim test on the
compounding hurdle a charged December returns nothing, each refund is perf
of the shortfall under the compounding line less (1 − perf) of the earlier
refunds inflated at the line's rates, the terminal test returns nothing,
and the manager ends under the cap by (1 − perf) of the refunds at the
line less perf of a final shortfall — to the dollar in every charged cell
on both schedules, and in 0 cells with the escrow on the path under the 2%
line. On the stacked clause the December identity holds in under 20% of
the Decembers and the under-the-cap identity in 0 cells. At 5% and 8% the
terminal window at the full rate is section 23's within one cell with the
same refunds to the dollar, at 80% and 50% the zero-and-thirty side bites
in more window cells than in cash, and the (1 − c) identity holds in 0.
And under the interim test at 5% and 8% the refunds at the full rate are
cash's to the dollar, the investor's net is the cash net less the escrow's
growth, and at 80% and 50% it is between that and the cash net.

Nine predictions; nine failed. Two of them on the floor — a cell whose
fund ends under its lifetime line with the escrow put back has a cap of
nothing and no slope, and the predictions said "every cell" — and seven on
the mechanism.

**The stacked clause at the full rate on the four documents beside the
compounding hurdle — carry charged, kept and returned across the surface,
$bn, with the cells the test bites in; and the escrow against its cap on
the escrow documents, as a share of the charges:**

```
                                   flat 2%, cash            flat 2%, escrow path       path, cash               path, escrow path
                                   chg    kept   back        chg    kept   back          chg    kept   back        chg    kept   back
   compounding
     0-and-30 terminal           30.91  29.05   1.86  (5/35) 30.91  30.94   3.06 (35/35) 39.58  30.62   8.96 (14/40) 39.58  33.40  10.80 (16/40)
     2-and-20 terminal           10.74  10.23   0.51  (7/33) 10.74  10.74   1.05 (33/33) 13.27  10.65   2.62 (11/34) 13.27  11.58   3.25 (11/34)
   stacked, full rate
     0-and-30 terminal           40.64  40.19   0.45  (1/35) 40.64  43.26   1.30 (23/35) 49.55  43.72   5.83  (6/40) 49.55  47.29   7.57 (29/40)
     2-and-20 terminal           15.79  15.00   0.79  (3/33) 15.79  16.11   1.15 (21/33) 17.88  14.71   3.17  (4/34) 17.88  16.02   3.76 (24/34)
     0-and-30 interim            49.65  24.76  24.89 (35/35) 49.76  25.83  25.24 (35/35) 56.96  24.63  32.33 (40/40) 57.10  26.27  32.80 (40/40)
   stacked, 80%
     0-and-30 terminal           40.33  39.95   0.38  (1/35) 40.33  43.04   1.19 (22/35) 48.87  42.66   6.22  (7/40) 48.87  46.41   7.75 (28/40)
   stacked, 50%
     0-and-30 terminal           38.65  37.04   1.61  (3/35) 38.65  40.34   2.03 (19/35) 46.04  37.77   8.27  (9/40) 46.04  41.69   9.54 (22/40)

   escrow over the cap, 0-and-30 terminal, median of the charged cells:    flat 2%, escrow path          path, escrow path
     compounding                                                            +2.8%  (room 3.5%, growth 9.2%)   0.0%  (room 6.5%, growth 11.1%)   at the cap where on the line 0 of 30  /  24 of 24
     stacked, full rate                                                     +3.3%  (room 2.7%, growth 8.6%)  +4.7%  (room 1.2%, growth 9.2%)    at the cap where on the line 0 of 30  /   0 of 24
     stacked, 80%                                                           +2.7%  (room 3.3%)               +4.3%  (room 1.7%)
     stacked, 50%                                                           +0.8%  (room 4.6%)               +0.9%  (room 5.3%)
   escrow - cap = cash gap + (1 - slope) x growth, cells with a cap:         34 of 34, 30 of 30 per clause   35 of 35 (compounding), 34 of 34, 35 of 35, 35 of 35
   the manager's share of the growth across the surface, 0-and-30 terminal: compounding 61%, stacked 78% / 79% / 89%   compounding 60%, stacked 67% / 71% / 76%
```

**The gap is the cash gap plus 70% of the growth, in every cell with a
cap, and the stacked clause's cash gap is what the line withheld.** The
second prediction failed on the floor and nowhere else: escrow − cap =
(charges − cash cap) + (1 − slope) × growth holds to the dollar in 34 of
34 cells at zero-and-thirty and 31 of 31 at two-and-twenty on the path at
the full rate, 35 of 35 and 30 of 30 on the compounding hurdle, and the
same on the 2% line and at 80% and 50% — every charged cell but the five
and three whose fund ends under its lifetime line with the escrow put back,
where the cap is nothing and the escrow comes back whole, and one cell at
the full rate on different sides of the finish. The slope is perf past the
lifetime finish, which is every path cell but one, and c short of it. So
the question section 24 left is answered by a subtraction: on the
compounding hurdle the cash gap is perf of the end-of-life shortfall less
70% of the growth, which is why the escrow lands on the cap, and on the
stacked clause it is what the clause exempted along the way. Past the
lifetime finish the stacked cap is the plain fifth of the lifetime profit
with the escrow in — the catch-up at the lifetime level has caught up on
the whole decade's hurdle dollars — and the charges along the way are the
plain fifth of each caught-up year and c of the sliver over the line in a
year that did not. The $10bn fund at 20% on the path caught up in 2017,
2020 and 2021 and in 2024 stood $1,862m over its mark and $50m over a
compounding line 12.2% above it: the clause took the $50m, section 23's
"withholds 2024", and the plain fifth would have taken $559m. Its charges
are $2,123.7m, its cash cap $2,632.6m, the room $509m, 24% of the charges;
its escrow grows 12.6% to $2,392.0m against a cap of $2,713.1m and nothing
comes back. On the compounding hurdle the same fund charged 2024 at $4.7m
on a line it then ended on, and the escrow was the cap. Across the path
surface at zero-and-thirty the room splits in two. 23 cells that charged
2024 have rooms of 0% to 6.5% of the charges and escrows 0.7% to 6.5% over
their caps, 70% of an 8% to 10% growth less the room; six — the $100bn
row, the $10bn and $20bn funds at 2% and the $20bn fund at 5% — have a cap
of nothing or next to it and return all or most of the escrow; and 11
cells, the $1bn to $5bn funds at 2%, the $5bn fund at 5% and 10%, the $10bn
and $20bn funds at 5% to 20% and the $100bn fund at 50%, that did not
charge 2024 or charged the sliver have rooms of 16% to 25% and escrows 8%
to 15% under their caps on growths of 12% to 13%. The first and
third predictions failed on that second population: the test bites in 29
cells of 40, not 36, the median gap is 4.7% and not 6% to 9%, and the $10bn
fund at 20% is $321m under its cap and not $150m to $250m over it. The
escrow is the cap to the dollar in 0 of the 24 cells that end on their
line, against 24 of 24.

**Where the compounding escrow stood over its cap the stacked one stands
under it, and the other way about.** The $20bn fund at 20% ended $1,193m
under its compounding line on the compounding hurdle, and section 24's
identity returned 30% of that, $358.0m, from an escrow of $2,881m; on the
stacked clause it ends $1,147m under the line and the escrow of $3,306m
sits $374m under a cap of $3,680m and returns nothing. The $5bn fund
at 20% charged 2024 in full on both clauses: the compounding escrow is the
cap, $1,072.6m, and the stacked escrow of $1,434.7m stands $84.1m over a
cap of $1,350.6m, which is 70% of its $120.1m growth to the dollar, because
the room was nothing. The manager's share of the growth across the surface
is 60% on the compounding hurdle — all of it in the 24 cells on the line,
30% in the 9 that keep anything under it — and 67% on the stacked clause at
the full rate, 71% at 80% and 76% at 50%, because a lower rate finishes
fewer years and leaves more room: the 50% clause's median room is 5.3%
against 1.2%, its escrow stands a median 0.9% over the cap against 4.7%,
and it keeps all the growth in 18 cells of 40 against 12. The kept carry
with both floating is $47.29bn at the full rate, inside the fourth
prediction's $43bn to $48bn, and $3.57bn over cash, twice the $1.8bn the
prediction allowed, because the prediction had the manager keeping 30% of
the growth and he keeps the room plus 30% of it wherever only his test
bites, all of it in 11 cells, and perf or c of it only where both tests
bite and both keep — 1 of 1, 2 of 2 and 4 of 4 cells at the three rates at
zero-and-thirty, 9 of 9 and 7 of 7 on the compounding hurdle at the two
schedules. The rate
costs more on the path than at the 2% line: 80% and 50% keep 1.9% and 11.8%
under the full rate with both floating against 0.6% and 7.8% at the flat
line in cash, outside the 3 points, because the path withholds 2024 and a
rate on an unfinished year is a rate on the whole charge.

**The window is not on these documents, and with the escrow earning it is
the same cells at 5% and 8%, with different refunds in every one.** The
fifth prediction failed on an empty table: at the 2% line and on the path
every cell is past the lifetime finish under either test, and section 23's
7, 7 and 19 and section 24's 2, 8 and 18 are the 5% and 8% lines' cells —
2, 2, 14 and 5, 5, 5 under the terminal test, 1, 2, 13 and 1, 6, 5 under
the interim one. So the 5% and 8% lines were added with the escrow on the
path, and the eighth and ninth predictions written for them before they
ran. Under the terminal test at the full rate the escrow document's window
is section 23's within one cell — 1 against 2 at 5%, the $10bn fund at 20%
pushed past the finish by its growth, and 5 of 5 at 8% — with the same
refunds to the dollar in the 6 cells in both, because short of the finish
the cap's slope in the escrow is c, which is 1, and the growth is the
manager's whole; the escrow is the cap to the dollar in 2 cells at 8%, the
$1bn fund at 10% and 20%, charged in 2021 and 2024 with neither catch-up
finished, so that each charge left the fund on a compounding line that was
still the lifetime line. At 80% and 50% the prediction failed: the
zero-and-thirty side bites in 0 window cells of 2 and 1 of 14 at 5%,
exactly as in cash, because the room under a cap of c × over is 58% to 67%
of the charges in the two cells at 80% and up to 53% at 50%, and (1 − c)
of a 6% to 13% growth is 1% to 7%. Under the interim test the window
is the cash window cell for cell — 1, 2, 13 and 1, 6, 5 — the test bites on
both sides in every one and nothing holds or ties; and the refunds are the
cash refunds in 0 cells of 28, at the full rate too, which the ninth
prediction had at every one. The $20bn fund at 30% at 5% charged $2,001.6m
in 2021 and in December 2022 stood $3,287m under its lifetime line, $1,285m
with the escrow put back: the cap was nothing, and the test returned the
whole escrow — $2,001.6m in cash and $2,035.2m with the 2022 rate on it —
so the investor had the growth in the fund for 2023 and 2024 and the
manager's 2024 charge was read on a bigger book. The investor's net with
the escrow earning is under the cash net on both schedules in 1, 1 and 3
window cells at 5%, between the cash net less the growth and the cash net
there, and over it on at least one schedule in the other 11, by up to
$1.4m, because the refund went into the fund in 2022 and earned 2023 and
2024 before the next test; at 8% the test empties the escrow nearly every
December and the two nets are within $0.2m of each other in all 12. An
escrow that earns under a yearly test is the investor's money with a
year's delay.

**Under the interim test the compounding hurdle's refund is 30% of the
shortfall less 70% of every earlier refund, to the dollar, in 546
Decembers of 546.** Deflate by the line as section 24 did. After the first
charge the escrow stands over the cap by nothing; in a year the fund is not
charged the gap rises by perf of the deflated NAV's fall, in a year it is
charged the gap falls by perf of last year's shortfall under the
compounding line, and a December that bites refunds the gap. The increments
telescope, so a December's refund is perf of that year's shortfall under
the compounding line less (1 − perf) of every earlier refund inflated at
the line's rates, floored at zero and capped at the escrow; a charged
December returns nothing; the terminal test returns nothing; and the
manager ends under the cap by (1 − perf) of the refunds at the line, less
perf of a final-year shortfall, floored at zero. A December that returns
the whole escrow does not break it, because the next charge starts under
the cap by (1 − perf) of everything refunded so far, which is what the
formula says. Measured on the path with the escrow on it: 315 Decembers of
315 at zero-and-thirty and 231 of 231 at two-and-twenty, 144 and 122 of
them uncharged and 31 and 44 of them returning everything; 171 of 171 and
109 of 109 charged Decembers returning nothing; the terminal test returning
nothing in 40 of 40 and 34 of 34; and the manager under the cap by the
formula in 40 of 40 and 34 of 34. The $10bn fund at 20% is charged $245.5m
in 2017 and in December 2018 stands $1,208.8m under its line: 30% of that is
$362.6m, the escrow is $249.9m, and $249.9m comes back. 2020 and 2021 are
charged, $435.1m and $1,316.3m, and return nothing. December 2022 stands
$5,042.2m under the line: 30% is $1,512.7m, less 70% of the 2018 refund at
the line's rates, $182.6m, is $1,330.1m, and $1,330.1m comes back. December
2023 stands $2,490.8m under the line and returns nothing, because 70% of
the refunds so far at the line's rates, $1,169m, is more than 30% of it. 2024 is charged
$442.8m and the fund ends on its line; the cap is $2,169.5m, the manager
keeps $940.5m, and the $1,229.0m between them is 70% of the $1,755.8m the
refunds come to at the line's rates. The sixth prediction failed on its
control: with the escrow on the path under the 2% line the under-the-cap
identity holds in 1 cell of 35 and 3 of 33, cells whose fund ends under its
lifetime line with nothing kept and nothing predicted, 0 = 0, where the
prediction said 0; the December identity holds there in 235 of 256, most of
them charged Decembers returning nothing. On the stacked clause the
seventh prediction failed the other way: the December identity holds in
246 of 315 and 211 of 231, 83 of 143 and 102 of 121 uncharged, and 163 of
172 charged Decembers return nothing against the compounding hurdle's 171
of 171, and the under-the-cap identity holds in 3 cells of 40.

So: the stacked clause has section 24's identity in it and a subtraction
on top. With the escrow on the line's own path it stands over its cap by
70% of the growth less what the clause withheld along the way, and this
decade's path withholds 2024 behind a line 12.2% over the 2021 mark — in a
fund that caught up in 2024 the room is nothing and the test returns 70%
of the growth, in one that did not it is a quarter of the charges and the
test returns nothing, and the $10bn fund that the compounding hurdle had
at its cap to the dollar is $321m under it. The window under the interim
test with an escrow that earns is the same cells with different refunds in
every one, because the December that bites is the one the fund is under
its lifetime line in, when the cap is nothing and the escrow comes back
whole. And under the interim test the compounding hurdle's refund each
December is 30% of the shortfall under the line less 70% of every earlier
refund inflated at the line's rates, so that the manager ends under the
cap by 70% of what he gave back: a yearly test on this clause is not the
terminal test paid early, it is a hurdle on the refunds.

What this does not do: the room on the stacked clause is read as a number
per cell and reconciled to the exempted dollars in one fund, not written as
an identity, and whether it is the exempted dollars at the final NAV in
every cell — a $10bn fund charged $50m in 2024 is a bigger book in the test
than one charged $559m — is a check, not a result. The December identity
is for the compounding hurdle with the escrow on its own path; the stacked
clause's charged Decembers that return something are counted and not
explained. The investor's net with an earning escrow under the interim
test is within $0.2m of the cash net at 8% and on either side of it at 5%,
and nothing here says what puts a cell on one side or the other. And every
sentence about 2024 is about a line that compounded 2022's 1.7%, 2023's
5.0% and 2024's 5.1% over a 2021 mark; a path that put those rates earlier
would have charged 2024 and left no room, and section 24's permutations
were not run on the stacked clause.

### What this still does not model

- One bar is one book. A day's liquidity is pooled into a single snapshot at
  the open, which overstates what is at the touch in any instant and
  understates how long working an order really takes.
- ~~The book is rebuilt every bar and remembers nothing between them.~~
  Section 5. `persistence` carries a share of each slice's displacement into
  the next bar's mid and `recovery` lets it heal. Permanent impact nets out on
  the round trip and the transient version lands on the square-root formula at
  a half-life of a week, which says what the formula's constant was. Ships at
  0 because both parameters are unobserved here and the memoryless book is
  the one setting nobody chose.
- **The memoryless book that ships does not obey the square-root law, and
  neither does the formula it is compared against.** Section 6. Both charge
  a sliced order the same per share whatever its total size; the law says
  cost grows with the root of it. A book with persistence 0.33 and no
  recovery reproduces the law's exponent and coefficient. It still ships at
  0, for the drift reason in section 5, and the gap this leaves is stated
  rather than tuned away: a strategy that builds a position fast is
  undercharged by every handler here. Section 7 gives the formula handler
  the law's form (`impact_on="order"`) and finds it lands on that book at
  $1bn, for the coefficient rather than the slicing, and that above $1bn no
  handler here describes an order that completes.
- ~~**The law is applied to the order that was sent, not the one that got
  done.**~~ Section 8. The order that was sent now *gets* done: the
  portfolio clips the position to what participation fills inside
  `max_fill_days`, every order completes, and the capacity number is a
  patience — $12bn at a week's, $2.4bn at a day's. And the "90% never
  built" this bullet rested on was the last order's fill, not the book's;
  the book was always in the market, built late and sold late. What a
  five-day metaorder in SPY actually costs — 23 bps a slice on the book or
  43 on the law — is still the open question, and still needs intraday data.
  Section 9 makes the budget bind on the way out too (the longest fill goes
  from 16 bars to 13, for a third of the return at $20bn) and runs the
  long/short rule, whose reversal takes twice as long below the budget and
  half again at it — and which has no capacity to measure, because on this
  tape it has no edge to scale. Section 10 sweeps the participation the
  whole ladder has run on: the worst exit is 13 bars at every rate, because
  the budget and the fill scale together, so aggression buys position and
  not time, and pays for it in impact — 0.60 at 2% to 0.43 at 20% on the
  same tape. Patience is paid in time, aggression in impact, and the Sharpe
  of the capacity number is the participation it was run at. The +0.03 the
  trim read at $5bn bootstraps to [−0.02, +0.09]: noise, as section 9 said.
  Section 11 runs the whole AUM × participation surface and finds capacity
  was never an AUM: past the rung the budget binds on, every cell at a
  rate makes the same dollars to the dollar — $1.7bn at 2%, $7.2bn at 10%,
  $27bn at 50% — and the AUM is a number on the account statement. The
  knee is $0.68bn of position per point of participation and week, and the
  rate is the trade between the Sharpe column and the P&L column. Section
  12 puts two-and-twenty on it as one lump and finds the manager is paid on
  the denominator; section 13 pays the fee yearly against a high-water
  mark and finds the lump was the number in 36 cells of 42, because the
  difference is a fifth of how far under its mark the fund finishes and
  this decade finished at its high. What is still not modeled: a fund that
  pays its fees out of its own NAV, so that clearing the mark shrinks the
  position the desk trades the next year — the one way the fee gets into
  the P&L column rather than sitting beside it. Sections 14 and 15 do
  that, and section 16 puts a hurdle in the clause and finds the mark's
  identity does not survive it: what a hurdle lets through, the mark rises
  by, so it is an exemption and not a delay. Section 17 lets the hurdle
  compound and finds it is a clause that stops paying — one charged year
  in four up years at 5%, and a $5bn fund $1.2bn over its mark paying
  nothing for being $1.5m under the line — and runs the catch-up at 80%
  and 50%, which hardly moves. Still not modeled: a clawback, a
  compounding hurdle with a catch-up on top, and any crystallization
  period other than the calendar year.
- Every order is a taker. Passive execution is deliberately absent, and the
  reason is a measurement: pooling a day's volume puts ~153,000 shares at the
  touch, and section 8 of notes/exchange.md already showed that an order
  joining a queue of 20,000 or more never fills. A passive handler on this
  book would report that quoting is impossible, which is a fact about the
  pooling and not about quoting. That needs intraday data and a persistent
  book.
- Depth varies across days (section 1c) but not within one, so the book
  thinning for minutes around a print is still missing. Volume is also held at
  its actual value while depth responds to volatility; really both move, in
  opposite directions.
- The depth profile that ships rises away from the touch and never decays.
  Section 1d has the decaying version and the reason it is off: it moves the
  crossover by 20x on a parameter nothing here observes, so the dearest book
  of the family ships and the sweep is the error bar.
