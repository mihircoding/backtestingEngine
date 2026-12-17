# Market Simulation Stack

**[Live site &rarr;](https://mihircoding.github.io/backtestingEngine/)** — the
equity curves, the trade log, the parameter grid, the emergent order-book
statistics, and a browser port of the matching engine you can send orders to.

Two halves of the same question, in one repository.

**`exchange/`** is a price-time priority matching engine — the piece of
infrastructure that *is* an exchange — plus a zero-intelligence order flow
simulator to run through it. The agents flip coins. The book still produces a
realistic spread distribution, concave price impact, and a mid price that
mean-reverts at short horizons the way real equity data does. None of that was
programmed in; it falls out of the matching rules.

**`src/`** is an event-driven backtester, built the way production trading
systems are built: components that talk to each other only through a queue of
events, one timestamp at a time. No component can see the future, because the
future has not been pushed onto the queue yet.

They were separate projects, and separately they both had the same hole in
them. A backtester has to decide what price your order filled at, and every
backtester in the world decides it with a formula — some basis points, maybe
scaled by order size. An order book does not need a formula. It knows what the
fill was, because it printed it.

**`src/book_execution.py` wires them together**: the backtester's orders go
into the matching engine, and the fill price is the volume-weighted average of
the resting orders the order actually consumed. Cost stops being a parameter
and becomes a consequence of depth.

The first thing that falls out is that the standard assumption is wrong in both
directions. A flat 2 bps on SPY overcharges a small order by a factor of five
and undercharges a 23-million-share order by a factor of fourteen; the two
cross at about 2% of a day's volume — or at 0.4%, or at 7%, depending on where
in the book the depth is assumed to sit, which is a twentyfold error bar on a
number nothing here can observe and the reason the dearest profile is the one
that ships. The second thing only shows up once the
book is allowed to thin when the market gets loud: this strategy's fills land
at the 64th percentile of realized volatility rather than the 50th, so it meets
a book a fifth thinner than it was being charged for, and four fifths of the
extra cost is the timing rather than the size. A moving-average crossover fires
when a trend breaks, and a trend breaking is a volatility event. The third is a
flaw the comparison exposed in the capacity study that was already here — its Sharpe ratio *rises*
above $5bn, because the participation cap stops filling and the statistic ends
up describing idle cash instead of a strategy. The fourth is about the formula
itself: it charges a square root of each *slice's* share of volume, so once an
order is sliced it costs the same per share at any size, and the law it is
named after says otherwise. A book that keeps a third of what each slice moved
reproduces that law in both exponent (0.48) and coefficient (0.49) — which
is to say the matching engine, given one parameter, produces the empirical
impact law that the formula only cites. Give the formula the law's form
(`impact_on="order"`) and it lands on that book at $1bn — 0.57 Sharpe against
0.57, 15 bps a slice against 16 — and the reason turns out to be the
coefficient rather than the slicing: at $1bn every order fits in a bar or
two, and the shipped Y of 1 is twice the empirical value. Above that the two
come apart, because the order takes a month to fill and a law measured on
completed metaorders has nothing to say about one that is still working. The
fifth is a correction to the third: the "deployed" column that said 98% of a
$100bn book never reached the market was measuring the last order of the
sample — a sell, two bars old when the data ran out. Averaged over every bar
the $100bn book was in the market as much as the $100m one. It was not idle,
it was stuck, taking 161 bars to build a position and 161 to sell it, and
the Sharpe that rose with AUM was a seven-month-lagged buy-and-hold with the
strategy's costs. Give the portfolio a liquidity budget — hold only what 10%
participation can fill in five days — and every order completes, the Sharpe
stops rising, and capacity becomes a patience: $12bn at a week's, $2.4bn at
a day's, with the return on AUM falling as 1/AUM above it. The sixth makes
the budget bind on the way out as well — a desk that cannot get out in five
days does not own the position — and finds it costs a third of the return
at $20bn to shorten the worst exit from 16 bars to 13, because a trim is an
order into the same thin tape; and runs the rule that flips, whose reversal
takes twice as long below the budget and has no capacity worth measuring,
because on this tape the short leg has no edge to scale. The seventh sweeps
the one parameter all of that ran on, the 10% participation, and finds the
worst exit is 13 bars at 2% and at 50% — the budget and the fill scale
together, so taking more of the tape buys position, not time — while the
Sharpe goes from 0.60 to 0.43 as the book pays for the bigger position in
impact. Doubling the $20bn book by waiting twice as long costs nothing a
slice and seven bars; doubling it by taking twice the bar costs ten basis
points a slice and a tenth of Sharpe. Patience is paid in time and
aggression in impact, and the capacity number's Sharpe is the participation
it was run at. The trim's +0.03 at $5bn bootstraps to [−0.02, +0.09], which
is the noise section 9 called it. The eighth runs the whole surface, AUM
against participation, and finds capacity was never an AUM: past the rung
the budget binds on, every cell at a rate makes the same dollars to the
dollar — $1.7bn over the ten years at 2%, $7.2bn at 10%, $27bn at 50% —
and the AUM is a number on the account statement. The knee sits at the
same place in every column, $0.68bn of position per point of
participation and week, and the rate is the trade between the Sharpe
column and the P&L column: the patient desk has the best Sharpe and the
smallest P&L. The ninth puts two-and-twenty on every cell of that surface
and finds the manager is paid on the denominator: charged on the AUM, the
fee keeps growing past the knee while the gross does not, so the
investor's best AUM is the knee and the manager's is the top of the
surface, and the fee has eaten the whole profit at three to four times
the knee — at $100bn the 2% desk has made $1.7bn gross, the manager has
taken $20bn, and the take is the same $20bn in five columns out of six
whose gross differs by $16bn. Charged on the position the budget let the
desk hold, the fee stops growing where the position does and both sides
stop at the knee. Along the rate axis the fee already aligns them: at
every AUM the rate the investor nets most at is the rate the manager
takes most at, and the Sharpe's pick, 2% in every row, leaves the $10bn
investor $311m down net of fees where the fee's pick leaves them $5.7bn
up. The tenth pays that fee the way a fund does, yearly against a
high-water mark on the equity curve, having called the lump a floor on
it — and finds the floor was the number in 36 cells of 42, because the
yearly fee exceeds the lump by exactly a fifth of how far under its mark
the fund finishes, and this decade ended at its high. The six cells
where it does not are the ones where one year, 2021, set a mark that
2022 broke and nothing recovered: at $100bn and 50% the manager is paid
$2.2bn on a high the investor never saw again, and the extra past the
knee is $0, $21m, $130m, $0 up the column on a P&L that is the same in
every cell, because the fee on the denominator decides whether the
numerator ever crosses the mark. The eleventh pays the fee out of the
fund itself, so the book next year is what is left after this year's
bill, and finds the fee is the capacity: a self-paying fund past its
knee is pulled toward the AUM at which 2% of it is the whole gross, and
that AUM is four to six times the position the budget lets it hold —
the gross return on the deployed book over the management fee, 12% on
2% at the patient rate, 8% on 2% at the aggressive one. But the pull is
1.6% of the distance a year, a half-life of 43 years, so in a decade no
cell crosses its knee in either direction; what a decade does move is
the fund that loses first, which trades its good years on the smaller
book its bad years left it and gives up a fifth of its gross at $5bn
and 20%. The twelfth runs that walk at one-and-ten, zero-and-thirty
and two-and-nothing beside two-and-twenty, and finds the capacity
doubles when the management fee halves, 12× the position, and vanishes
when it goes, while the incentive fee only sets the speed of the drift —
and, turning the table round, that the investor should have signed
zero-and-thirty at every size on the surface: two schedules pay the
investor the same at one gross return on the NAV, 16% a year for
zero-and-thirty against two-and-twenty, and no cell gets there. Under
zero-and-thirty the investor's share is 70% in all 42 cells, which is an
identity about the high-water mark — it moves when the investor pays,
not how much — and under two-and-twenty it runs from 67% at $100m to
−54% at $100bn, the spread being the management fee, the one part of
the bill that scales with the account. The thirteenth puts a hurdle in
the clause — hard, soft and with a catch-up, at 2%, 5% and 8% — having
claimed that the same identity makes it a timing device, and finds it is
an exemption instead: what the hurdle lets through, the mark rises by,
so it is never charged later, and in all 378 cells the investor's share
is 70% plus exactly the exempt dollars over the gross. A hard 2% hurdle
draws the fee capacity's line on the surface with the sign flipped, the
AUM past which the manager is paid nothing being the AUM past which, at
two-and-twenty, the manager is paid everything; a soft hurdle only ever
exempts the small years, by construction; the catch-up is the plain fee
where the year is big enough to finish it and takes more than the hard
hurdle where it is not. And a hurdle on two-and-twenty moves the
investor's bill and not the answer, because the 2% still comes out of
the book. The fourteenth lets the hurdle compound until it is cleared,
the private-equity form, and finds a clause that stops paying: one
losing year puts the line out of reach of the next good one, the mark
absorbs that year anyway, and at 5% the surface's 141 charged years
become 73, at 8% 21 — a $5bn fund ends 2024 $1.2bn over its mark and
pays nothing, for being $1.5m under a line three years of compounding
drew. A catch-up at 80% or 50% instead of the full waterfall barely
moves, because the years that get charged here finish it at any rate.
The fifteenth stacks the two — the private-equity document, a
compounding hurdle with a catch-up — and adds the clawback, the other
half of that document, under every clause: at wind-up the manager keeps
no more than the clause would charge on the whole decade as one year.
The clawback bites the yearly hurdle in every cell it charged and leaves
it within 3% of the compounding one, because a yearly hurdle only ever
exempts the hurdle in the years it charges and the lifetime test
compounds it through all ten; it bites the compounding hurdle too, in 18
cells, where a fund charged on the way up and gave it back, because the
line looks back and the clawback looks forward; and at 8% every clause
keeps under $0.8bn of a surface the yearly catch-up charged $39.7bn on.
And the stacked clause charges one year more than the compounding hurdle
in nine cells — the $5bn fund that missed its line by $1.5m clears it,
because the bigger 2021 charge left a lower mark for the line to be read
on. The sixteenth takes the clawback's two assumptions away and runs the
stack at two-and-twenty. Tested every year instead of at wind-up, the
clawback gives a charge back in the December it is made — 2017, in 87
cells of 112 — because three years of the hurdle compounded is more than
three years of this tape made, so a yearly hurdle with an interim
clawback is the compounding hurdle to the dollar until the fund first
stands over its lifetime line, and after that keeps what the compounding
one gave up, because its line restarts every year and the compounding
clause's only on a charge: 27% to 144% more, where the terminal test had
them within 3%. An escrow that earns the fund's return makes the manager
a fifth richer on the growth, to the dollar, and lifts two funds over a
line their decade was under. And at two-and-twenty the nine cells are
gone — the 2% drags the NAV $270m under a line that compounds without it
— while the management fee across the surface is ten times the carry.
The seventeenth asks section 15's question of the finished document —
which schedule should the investor sign once it has a hurdle and a
clawback in it — and puts the escrow in treasuries. A clawback is a
bigger hurdle than the one in the clause: the rebate is the hurdle
compounded through every year and spread flat, 6.3% a year for a 5%
clause, to the dollar in 126 cells of 126, and at two-and-twenty it is
read on a NAV ten years of 2% have come out of, so the carry mostly comes
back — $13.5bn charged at 5%, $0.9bn kept; at 8% $0.7m of $10.2bn. That
is enough to make the clawed two-and-twenty the cheaper document against
a zero-and-thirty with no clause in 19 and 22 cells of 42 on the net,
where the hurdle alone managed none, and not enough against a
zero-and-thirty with the same clause, anywhere, because the bigger
incentive fee gets the bigger rebate. The treasury escrow moves the take
by 30% of what it earns and nothing else, a third of the fund's growth at
2% and two thirds at 4%. The eighteenth runs the other two clauses —
the compounding hurdle and the catch-up — under the clawback at
two-and-twenty, and puts the escrow on the decade's own rates. The
compounding hurdle needs no clawback to do what the yearly one needed
one for: it exempts every missed year whole, so alone it beats plain
zero-and-thirty on the net in 19 and 22 cells, and its charges are never
refunded in their own year, because after the first charge its line sits
above the lifetime one. The catch-up with a clawback is a different
animal: short of its finish, a quarter of the hurdle dollars over the
line, it pays the investor exactly the hurdle under either schedule and
settles the rest among the manager's dollars — two documents tie on the
net to the dollar, and the 2% only changes which manager gets the slice.
Two-and-nothing at 8% survives every clause and both tests, because it
was never a property of the clause; it is a line at 116% of the capital
read on a NAV that has paid 2% for ten years. And the decade's rates
were not 1.78% spread flat but nothing until 2022 and 5% after, so an
escrow that waited through it is paid for the last three years whenever
it went in: between the flat 2% and 4% rows in 112 cells of 112, nearer
the 4%. The nineteenth runs the catch-up at 80% and 50% under the
clawback, and puts the escrow path on the compounding hurdle and the
catch-up. The tie was the full rate's: short of the finish a rate c pays
the investor the line plus (1 − c) of the slice over it, the slice is
$2.5bn on the zero-and-thirty side of the $10bn fund and $1.2m on the
two-and-twenty side, so no comparison ties at either rate, zero-and-thirty
wins 378 of 378, and the two-and-twenty investor is paid the line
whatever the rate. The charges along the way move under 4% and 16%, as
section 17 said; the carry the lifetime test leaves moves 11% and 39%.
And an escrow that earns is two different things under the two clauses:
on the compounding hurdle its charges sit 3% to 10% under a cap that
rises 30% of the growth while the escrow rises all of it, so the fed
funds path turns the terminal test on in 35 cells of 35 at 2% where cash
bit in 5, and the manager still keeps more; on the catch-up short of its
finish the cap is the slice with the escrow in it, so the manager keeps
100% of the growth to the dollar in 18 cells of 18 and the investor gets
the cash arm's dollars back, and the one thing the growth does for the
investor is lift four funds over an 8% line — to pay them exactly the
line. The twentieth runs the stacked clause — the compounding hurdle with
the catch-up on top — at 80% and 50% under the same seven arms, and floats
the hurdle to the decade's own fed funds rate instead of a fixed 2%, 5% or
8%. The tie needed the yearly clause as much as the full rate: the
compounding line withholds 2024 before the lifetime line can, so the
zero-and-thirty document sits under its cap in every window cell and is
paid its charges, not the line, and the two documents tie in 0 cells of
33 at any rate. A rate on the stacked clause is a share of every year's
charge and not of the slice at the end — at two-and-twenty the charges
fall 9.8% and 30.5% and the kept carry falls by the same, where the
yearly clause's charges moved 1% and its kept carry 39%. And the floating
line is lowest in the years this fund earned and highest in 2024, read on
the decade's biggest mark: on the yearly hurdle it charges about what a
flat line at its own 1.78% mean charges, cell for cell less in 45 of 54,
and on the compounding hurdle it hands the manager 2017 and 2021 nearly
whole, withholds 2024, charges $6.5bn more across the surface, and has
$9.0bn taken back by a lifetime test that compounds to the same place —
so it keeps $0.6bn less. Two lines that compound to the same place do not
put the same fund there. The twenty-first puts the path on the line and
on the escrow together, and hands the decade's ten rates to other years
— reversed, sorted, shuffled, and the six highest on the six years the
fund earned. Under the compounding hurdle an escrow that earns the line's
own rates is the lifetime cap to the dollar in every fund that ends on
its line, 24 cells of 24, because the charges deflated by the line
telescope to the cap; the test returns exactly 30% of the end-of-life
shortfall under the compounding line, and nothing else, so section 22's
clawback on that clause was the escrow earning rates the line did not
compound at. The order of the rates is the whole of the yearly hurdle's
charge — $37.3bn to $58.8bn across nine lines that compound to the same
119% — and 0.5% of what the manager keeps under the lifetime test, which
is perf of what stands over a line every order draws in the same place.
And this decade's rates came after the charges and under the fund's
earning years: the escrow's best case and the compounding line's worst.
The twenty-second runs the stacked clause — the catch-up on the
compounding line, whose deflated charges do not telescope — on the same
documents with the escrow on its own path, and reads every interim walk
December by December. The stacked escrow stands over its cap by 70% of
the growth less what the clause withheld along the way, to the dollar in
every cell with a cap, and this decade's path withholds 2024: in a fund
that caught up in 2024 the room is nothing and the test returns 70% of the
growth, in one that did not it is a quarter of the charges and the test
returns nothing, so the $10bn fund that the compounding hurdle had at its
cap to the dollar is $321m under it on the stacked clause. The window
under the interim test with an escrow that earns is the same cells with
different refunds in every one, because the December that bites is the
one the fund is under its lifetime line in, when the cap is nothing and
the whole escrow comes back. And under the interim test the compounding
hurdle's refund each December is 30% of the shortfall under the line less
70% of every earlier refund inflated at the line's rates, 546 Decembers of
546, so the manager ends under the cap by 70% of what he gave back: a
yearly test on this clause is a hurdle on the refunds, not the terminal
test paid early.
[RESULTS.md](RESULTS.md) has all of it, and the corrections.

536 tests.

```bash
pip install -r requirements.txt
python -m pytest -q                 # 536 passed

# the two halves together
python fill_realism.py              # fill models compared, the headline result
python fill_realism.py --section 12   # re-run one section, keep the rest
python fill_realism.py --section 21   # the clauses under the clawback at two-and-twenty
python fill_realism.py --section 22   # the catch-up at 80% and 50%, and the escrow path on the other two clauses
python fill_realism.py --section 23   # the stacked clause at 80% and 50%, and a hurdle that floats to the treasury rate
python fill_realism.py --section 24   # the path on the line and on the escrow together, and the decade's rates handed to other years
python fill_realism.py --section 25   # the stacked clause with the escrow on its own path, and the interim test December by December

# the strategy side
python run_backtest.py              # synthetic + SPY, writes engine_backtest.png
python run_backtest.py --walk-forward    # refit the windows yearly, trade out of sample
python run_backtest.py --capacity        # how much money it holds, at 10% of volume
python run_backtest.py --significance    # bootstrap error bars, deflate the grid's best cell
python cross_section.py             # the same rule across 24 assets
python long_short.py                # and with a short leg, which makes it worse

# the venue side
python run_simulation.py            # 50k events, writes simulation.png
python benchmark.py                 # throughput and latency
python queue_study.py               # what a place in the queue is worth
python melt_study.py                # and what holding the queue still was hiding
python focus_study.py               # and whether it melts once the cancels know where the touch is
python cancel_rate_study.py --part facts   # turn the cancel rate up; and the stylized facts on a clean cancel list
python cancel_replace_study.py --part report   # let a cancel be a re-post, and keep the book at a busy touch
python replace_share_study.py --part report    # sweep the re-post share where the book survives
python replace_seed_study.py --part all        # the 0.15 dip on three times the seeds; the 0.30 cells split by the spread at entry
python replace_decision_study.py --part all    # join or improve in the books that re-post; the 0.15 all-re-post cell on 135 seeds
python replace_repost_study.py --part all      # the improver re-posts; markouts at three horizons; a pad at 16,000
python replace_wide_study.py --part all        # the improver split by the spread at entry; the re-poster in 93 wide books; six pads at 4,000 events
python latency_study.py             # what a 15us disadvantage costs a market maker
python auction_study.py             # the opening auction, where the rules differ
```

![Synthetic and SPY backtests](engine_backtest.png)
![Emergent spread, impact and variance scaling](simulation.png)

## Layout

```
src/              the backtester: events, data handler, strategy, portfolio, execution
  book_execution.py   the bridge — execution that asks exchange/ what the fill was
exchange/         the matching engine: order book, order types, fees, latency, auction
tests/            backtester tests
  exchange/       matching engine tests
notes/            the two long write-ups, and the interview notes for each
RESULTS.md        the result that needs both halves
```

## Results

| | |
|---|---|
| [RESULTS.md](RESULTS.md) | fills simulated vs. assumed, and what the capacity study got wrong |
| [notes/backtester.md](notes/backtester.md) | costs, significance, walk-forward, sizing, capacity, 24 assets, long/short |
| [notes/exchange.md](notes/exchange.md) | spread, impact, mean reversion, fees, latency, auctions, queue value |
| [notes/interview-backtester.md](notes/interview-backtester.md) | how to talk about the strategy side |
| [notes/interview-exchange.md](notes/interview-exchange.md) | how to talk about the microstructure side |

The short version of all of it: the 50/200 moving-average rule loses to buy and
hold on SPY, loses across 24 assets, loses worse with a short leg added, and
does not survive an honest walk-forward. Those write-ups lead with that rather
than with the best cell of the parameter grid, and the engine exists to make
the negative result trustworthy rather than to find a positive one.

---

## How the two halves work

### The matching engine

An order book is two sorted collections of resting limit orders — bids below,
asks above — and the gap between the best of each is the **spread**. Everything
else is bookkeeping.

```
         asks (sellers)          Someone willing to sell at 101.00
  101.00 |████ 300              is offering; someone willing to buy
  100.60 |██ 150                at 100.50 is bidding. Nothing trades
  100.50 |█ 100     <- best ask  until one side reaches across.
  ---------------------- spread = 0.05
  100.45 |██ 200    <- best bid
  100.40 |████ 400
  100.30 |███ 250
         bids (buyers)
```

Two orders at the same price are not the same order. The one that arrived first
fills first, which is **price-time priority**, and section 8 of
notes/exchange.md prices what that priority is worth to the trader holding it.
Section 9 lets the queue in front of that trader melt, and finds that in a
book whose cancels do not know where the touch is, it hardly does. Section 10
points the cancels at the touch, and the queue melts four times as fast - and
only half as fast as the arithmetic said, because a long queue is the touch
only half the time, and the cancels follow the touch. Section 11 turns the
cancel rate up and the trade-to-cancel ratio inverts at a cancel share of
0.30 - sooner than the arithmetic said, because the rate thins the book the
arithmetic held fixed, and by 0.45 the book is empty and the focus no longer
matters. The same section finds the depth hump of section 2 was mostly a
bookkeeping artifact: two thirds of the cancels were landing on orders that
had already traded.
Section 12 lets a cancel be a re-post one tick nearer the touch, the way
most real cancels are, and the book keeps its depth at the rate that emptied
it: 1,600 live orders, a one-tick spread, and a trade-to-cancel ratio of
0.85, where the empty market gave 0.31. The rate that inverted the empty
market does not invert the deep one, and a re-post into a wide spread turns
out to be an improver - it steps in front of the queue rather than behind it,
which is the one case that zeroes the fill rate.
Section 13 sweeps that re-post share at rates the book survives, and the two
effects section 12 had together come apart: the held fill rate rises with the
share at both rates, because the re-posts close the spread, while the
trade-to-cancel ratio at a cancel share of 0.30 dips at the half share to
0.35 against 0.73 with no re-posts, in a book that holds 254 orders. The dip
is the queue's own pads being cancelled and coming back one tick in front of
it, and it never needed the book empty.
Section 14 reruns the one cell section 13 could not read, the ten-point drop
in the 0.15 column, on three times the seeds, and there was no drop: the two
cells are 60% and 58% on 135 seeds, 2.7 points apart with a standard error
of 5.4, and the 90 seeds section 13 never saw have them in the other order.
The same section splits the 0.30 cells by the spread the order was placed
into, since the simulator has no knob that pins the spread: within a bucket
the trade-to-cancel ratio still dips at the half share, so the dip is the
pads and not the spread, while the held fill rate keeps two thirds of its
rise with the share, because the spread at entry is one instant of the
spread the order lives under.
Section 15 lets the order under study do what every section since 12 said
a real maker does in the 0.30 book, which is pay a tick to stand in front of
the queue, and prices it against joining, with the melt and the re-posts
both on. The tick buys the first print and the worst price: in the book
where half the cancels re-post the improved quote fills in six events and is
worth +0.57 ticks a quote, against +1.4 to +2.1 for joining 2,000 shares
behind, because what reaches the queue is the sell that cleared it and in
this book that sell's mid comes back; with every cancel a re-post the
improver's markout is nothing and its value is the rebate, and the
break-even runs from 155 shares in the empty book to 25,400 in the deep one.
At 0.15 the re-posts do not move the decision - 18,500 to 19,100 shares
against section 8's 17,600 - and the column's last cell, rerun on 135
seeds, is 70% where 54 pairs had said 74%: a twelve-point step from the
0.75 cell at 2.4 standard errors, where section 14 could not tell a step
from a draw.
Section 16 lets the improver re-post when something steps in front of it,
with the second message landing 0, 1 or 4 events later, and finds it buys
the fill six events sooner and three and a half ticks worse: -0.84 ticks a
quote in the empty book, where the one-shot filled behind the order that
improved on it at a markout of +2.97 and the re-poster filled first at
-0.12, because being improved on had put the quote in a queue and the queue
is where the fill worth having comes from. Being slow saves half of that.
The same seeds mark the fills out at 50, 250 and 1,000 events and the 2,000
pad's +3.0 in the empty book is there at all three - none of it is the
horizon - and a measured row at 16,000 shares, where a held order cannot
fill in 1,000 events, takes the deep book's break-even from 25,400 to
15,200 and the 0.15 cells' from 19,000 to 12,000, which section 8's 17,600
never had.
Section 17 splits the improver by the spread it was placed into and the
half share's +0.57 comes apart: -0.49 in the 24 books placed into a two-tick
spread, where the improver buys at the mid of a narrow instant that the next
thousand events take back by a tick, and +1.37 in the 32 with room. The
re-poster tried only where it can be improved on - 180 new books warmed, 61
wide, 93 with section 16's - is the empty book's number at the half share
too, -0.56 ticks a quote and -2.25 a book it moved in, so section 16's
six-book draw was a draw; being four events slow takes 37% off, not half.
And six pads at 4,000 events in the three cells whose break-even was over
10,000 find there is no break-even: the held order 16,000 back fills 79% to
88% of the time, 30,000 back 21% to 62%, and the joined order is worth more
than the improver at every pad, so sections 8, 15 and 16's 17,600, 25,400
and 15,200 were crossings of a column that reached zero because the window
closed on it.

### The event-driven backtester

The natural way to backtest in pandas is **vectorized**: compute a signal
column, shift it, multiply by a returns column, take a cumulative product. It
is fast and fine for research, and it has three structural problems.

- **Lookahead is one typo away.** The entire price series exists in memory as a
  column. Forget a `.shift(1)` and you are trading on a close you could not
  have known. Nothing crashes; your Sharpe just quietly triples.
- **Order handling does not map to column arithmetic.** Partial fills, limit
  orders, stops, position limits, latency — none of these are expressible as
  elementwise operations on a Series.
- **The research code looks nothing like the live code.** Going to production
  means a rewrite, and a rewrite means a fresh set of bugs in the one place you
  can least afford them.

The event-driven alternative is a queue. A `MarketEvent` releases one bar. The
strategy sees it and may emit a `SignalEvent`. The portfolio turns that into a
sized `OrderEvent`. The execution handler turns that into a `FillEvent`. Each
component can only read what has already been released, so lookahead is not
something to be careful about — it is unrepresentable.

### Why that matters for the bridge

Because the execution handler is just another component behind the queue,
swapping the one that applies a formula for the one that routes into a real
matching engine changes nothing else in the system. Four handlers now exist —
same-bar close, next-bar open, participation-limited, and the book — and they
differ in how the fill price is formed and in nothing else. That is what makes
them comparable, and comparability is the only reason the numbers in RESULTS.md
mean anything.
