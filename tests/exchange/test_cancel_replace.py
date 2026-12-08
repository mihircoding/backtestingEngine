"""Section 12: a cancel that is a re-post, one tick nearer the touch.

The default has to be the old flow to the event, the re-post has to land
where the docstring says and never cross, and the pairing sections 9-11
lean on has to survive it. Then the cached warm-up: the same book to the
order, or sections 9-11 would not reproduce.
"""

import copy

import pytest

from exchange.order import Side
from exchange.orderbook import LimitOrderBook
from exchange.queue_position import paired_melt, rest_one_order, warm_book
from exchange.simulator import replace_price, seed_book, simulate


def fresh():
    book = LimitOrderBook()
    seed_book(book, mid=100.0, levels=20, qty=200)
    return book


def test_no_re_posts_is_the_old_flow_to_the_event():
    a = simulate(fresh(), n_events=3_000, seed=5, clean_stale=True)
    b = simulate(fresh(), n_events=3_000, seed=5, clean_stale=True, p_replace=0.0)
    assert a["mids"] == b["mids"]
    assert a["replaced"] == 0


def test_the_re_post_is_one_tick_nearer_the_touch_and_never_crosses():
    book = LimitOrderBook()
    book.add_limit_order(Side.BUY, 99.95, 100)
    deep, _ = book.add_limit_order(Side.BUY, 99.90, 100)
    book.add_limit_order(Side.SELL, 99.96, 100)
    assert replace_price(book, book._by_id[deep]) == pytest.approx(99.91)
    # at the touch of a one-tick market there is nowhere nearer to go
    at_touch, _ = book.add_limit_order(Side.BUY, 99.95, 50)
    assert replace_price(book, book._by_id[at_touch]) == pytest.approx(99.95)
    # a sell with a two-tick spread steps inside it, and no further
    ask, _ = book.add_limit_order(Side.SELL, 99.97, 100)
    book.cancel(next(o.order_id for o in book._by_id.values()
                     if o.side is Side.SELL and o.price == pytest.approx(99.96)))
    assert replace_price(book, book._by_id[ask]) == pytest.approx(99.96)


def test_every_cancel_a_re_post_prints_nothing_and_keeps_the_order_count():
    """A re-post rests; it never trades on arrival. So with every live
    cancel a re-post, an order leaves the book by trading or not at all."""
    kept, removed = fresh(), fresh()
    res = simulate(kept, n_events=4_000, seed=2, clean_stale=True, p_replace=1.0)
    assert res["replaced"] == res["live_cancels"] == res["cancel_events"]
    gone = simulate(removed, n_events=4_000, seed=2, clean_stale=True)
    assert len(kept._by_id) > len(removed._by_id) + res["replaced"] // 2
    assert res["n_trades"] >= gone["n_trades"] * 0.9       # the same market orders


def test_re_posts_do_not_change_which_events_happen():
    a = simulate(fresh(), n_events=2_000, seed=9, clean_stale=True)
    b = simulate(fresh(), n_events=2_000, seed=9, clean_stale=True, p_replace=1.0)
    assert a["cancel_events"] == b["cancel_events"]
    assert len(a["impacts"]) == len(b["impacts"])


def test_a_re_post_share_outside_the_unit_interval_is_refused():
    with pytest.raises(ValueError):
        simulate(fresh(), n_events=10, p_replace=1.5)


def test_re_posts_keep_the_book_the_rate_was_emptying():
    """Section 11's finding, in one seed: at a cancel share of 0.45 the clean
    book is a handful of orders; with the cancels re-posted it is not."""
    empty = warm_book(0, cancel_focus=0.3, p_cancel=0.45, clean_stale=True)
    deep = warm_book(0, cancel_focus=0.3, p_cancel=0.45, clean_stale=True,
                     p_replace=1.0)
    assert len(empty._by_id) < 50
    assert len(deep._by_id) > 500


def test_the_cached_warm_book_is_the_same_book_to_the_order():
    """paired_melt() warms once per seed and deep-copies. Resting the order
    in the copy has to give what resting it in a fresh warm-up gave."""
    warm = warm_book(3, cancel_focus=0.3, p_cancel=0.15, clean_stale=True)
    a = rest_one_order(copy.deepcopy(warm), pad=2_000, seed=3, horizon=300,
                       melt=True, cancel_focus=0.3, p_cancel=0.15)
    b = rest_one_order(warm_book(3, cancel_focus=0.3, p_cancel=0.15, clean_stale=True),
                       pad=2_000, seed=3, horizon=300, melt=True,
                       cancel_focus=0.3, p_cancel=0.15)
    assert a == b
    pairs = paired_melt(pads=(2_000,), seeds=[3], horizon=300,
                        cancel_focus=0.3, p_cancel=0.15, clean_stale=True)
    assert pairs[0][1] == a


def test_a_re_posted_order_ahead_of_us_counts_as_cancelled():
    """From our own level in a one-tick market the re-post lands behind us,
    so it has left the queue ahead, and nothing traded to make it leave."""
    pairs = paired_melt(pads=(8_000,), seeds=[1], horizon=500, cancel_focus=0.3,
                        p_cancel=0.45, clean_stale=True, p_replace=1.0)
    _, melted = pairs[0]
    assert melted.cancelled_ahead > 0
    assert melted.cancelled_ahead + melted.traded_ahead <= melted.ahead
