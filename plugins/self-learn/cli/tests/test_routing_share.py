"""The share-out's arithmetic, against cases worked by hand."""

import ast
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction as F
from pathlib import Path

import pytest

from model_routing import share
from model_routing.share import Ask, Budget, Left, Offer, Rates, Used

THURSDAY = datetime(2027, 1, 7, 19, tzinfo=timezone.utc)
ZERO = F(0)
ONE_POINT = Rates({"plan": F(1), "codex": F(1), "agy": F(1)})
PLAN = Offer("plan", "plan", ("plan/week",))
OPENAI = Offer("openai", "openai", ("openai/credit",), F(1, 2))


def week(*points, share_=5, floor=30, renews=THURSDAY):
    readings = [p if isinstance(p, Used) else Used(F(str(p)), renews) for p in points]
    return share.window(readings, share=None if share_ is None else F(str(share_)), floor=F(floor), tolerance=F(1),
                        same_within=timedelta(minutes=5))


def ask(*offers, block="0", requests=1, **budgets):
    return Ask(("night", "local", "2027-01-02", "self-learn", "occasions", "occasions.read", block), requests, offers,
               {name.replace("_", "/"): budget for name, budget in budgets.items()})


def test_the_worked_example():
    # Opened at 65 used, floor 30, share 5; 3 points seen going, 2 given out on paper: 2 left.
    # $12 left, renewal on the 7th seen from the 1st: 6 nights, $2 tonight. A block is 1 point or $0.50.
    plan = week(65, 68)
    nights = share.nights_left(date(2027, 1, 1), share.next_renewal(date(2027, 1, 1), 7))
    openai = share.credit([Left(F(12), date(2027, 1, 7))], F(12) / nights)
    assert (plan.left(F(2)), nights, openai.left(F(0))) == (2, 6, 2)
    dealt = {"plan/week": F(2)}

    def deal(block):
        return share.place(ask(PLAN, OPENAI, block=block, plan_week=plan, openai_credit=openai), dealt, ONE_POINT)

    first = deal("0")
    assert first.weights == (("openai", "openai", 4), ("plan", "plan", 2))  # one third and two thirds
    # From `printf '["share-v1","night","local","2027-01-02",...,"0"]' | sha256sum`. 0x91/0x100 is 0.57 of the whole,
    # inside openai's two thirds; block 4's 0xfa is beyond them.
    assert first.digest == "9127c8dfba1809d84628bfeb292f3be67a9eaf6cf309545f935b341d650136e0"
    assert (first.chosen, first.takes) == ("openai", {"openai/credit": F(1, 2)})
    assert deal("0") == first and deal("4").chosen == "plan"
    share_of_plan = sum(deal(str(n)).chosen == "plan" for n in range(3000)) / 3000
    assert 0.30 < share_of_plan < 0.37


def test_seen_and_given_out_are_not_added_up():
    assert week(60, 64).left(F(4)) == 1  # four points, not eight
    assert week(60, 64).left(F(5)) == 0 and week(60, 65).left(F(0)) == 0


@pytest.mark.parametrize("used,left,closed", [(70, 0, "at-floor"), (71, 0, "at-floor"), (69.5, F(1, 2), None), (60, 5, None)])
def test_a_subscription_at_its_floor(used, left, closed):
    budget = week(used)
    assert (budget.left(F(0)), budget.closed) == (left, closed)


def test_a_zero_share_gives_nothing_and_no_share_gives_all_above_the_floor():
    assert (week(10, share_=0).left(F(0)), week(10, share_=0).closed) == (0, "no-share")
    assert week(10, share_=None, floor=0).left(F(0)) == 90


def test_a_window_that_begins_again_gives_no_second_share():
    later = THURSDAY + timedelta(days=7)
    for after in ([Used(F(2), later)], [Used(F(2), later), Used(F(3), later)], [Used(F(65), later)]):
        budget = week(65, *after)
        assert (budget.closed, budget.left(F(0))) == ("renewed", 0)
    # A provider rounds the time a little differently each time it is asked.
    assert week(65, Used(F(66), THURSDAY + timedelta(seconds=3))).left(F(0)) == 4


def test_an_unused_window_has_not_begun_so_its_renewal_time_may_move():
    readings = [Used(F(0), THURSDAY + timedelta(hours=n)) for n in range(4)]
    assert week(*readings, Used(F(2), THURSDAY + timedelta(hours=5))).left(F(0)) == 3


def test_a_small_step_back_is_rounding_and_a_larger_one_closes():
    assert (week(60, 63, 62).closed, week(60, 63, 62).left(F(0))) == (None, 2)  # never credited
    assert week(60, 63, 61).closed == "went-down" and week(60, 63, 62, 61).closed == "went-down"
    assert week(60, 63, 61, 64).closed == "went-down"  # for the rest of the night


def test_a_stop_by_the_provider_holds_for_the_night():
    assert week(Used(F(10), THURSDAY, True), 10).closed == "provider-limit"


def test_an_unknown_fable_figure_keeps_only_fable_out():
    fable = Offer("plan", "plan", ("plan/week", "plan/fable"))
    unknown = Budget(closed="no-reading")
    deal = share.place(ask(fable, plan_week=week(10), plan_fable=unknown), {}, ONE_POINT)
    assert (deal.chosen, deal.reason, deal.refused) == (None, "wait", {"plan": "no-reading"})
    assert share.place(ask(PLAN, plan_week=week(10), plan_fable=unknown), {}, ONE_POINT).chosen == "plan"
    # Known, it has to fit both, and the tighter one weighs.
    deal = share.place(ask(fable, plan_week=week(10), plan_fable=week(68)), {}, ONE_POINT)
    assert deal.weights == (("plan", "plan", 2),) and deal.takes == {"plan/week": 1, "plan/fable": 1}


@pytest.mark.parametrize("today,day,renews,nights", [
    (date(2027, 1, 14), 15, date(2027, 1, 15), 1),   # the last night: all that is left
    (date(2027, 1, 15), 15, date(2027, 2, 15), 31),  # the day itself belongs to the new period
    (date(2027, 2, 10), 31, date(2027, 2, 28), 18),  # a short month
    (date(2027, 2, 28), 31, date(2027, 3, 31), 31),
    (date(2027, 12, 20), 1, date(2028, 1, 1), 12),
])
def test_nights_until_a_credit_renews(today, day, renews, nights):
    assert share.next_renewal(today, day) == renews
    assert share.nights_left(today, renews) == nights
    assert share.period_start(renews, day) == renews


def test_the_period_a_short_month_began():
    assert share.period_start(date(2027, 3, 5), 31) == date(2027, 2, 28)
    assert share.period_start(date(2027, 1, 5), 15) == date(2026, 12, 15)


def test_a_credit():
    renews, later = date(2027, 2, 1), date(2027, 3, 1)
    spent = share.credit([Left(F(12), renews), Left(F(11), renews), Left(F("11.5"), renews)], F(2))
    assert spent.left(F(0)) == 1  # what came back is not handed out again
    assert share.credit([Left(F(12), renews), Left(F(1, 4), renews)], F(12)).left(F(0)) == F(1, 4)
    assert share.credit([Left(F(3), renews)], F(5)).left(F(0)) == 3
    assert share.credit([Left(F(12), renews), Left(F(200), later)], F(2)).closed == "renewed"
    assert share.credit([Left(F(0), renews)], F(0)).closed == "spent" and share.credit([Left(F(9), renews)], F(0)).closed == "no-share"


def test_two_routes_on_one_credit_count_once():
    budgets = dict(plan_week=week(10), openai_credit=share.credit([Left(F(12), None)], F(2)))
    agents = Offer("openai-agents", "openai", ("openai/credit",), F(1, 4))
    one = share.place(ask(PLAN, OPENAI, **budgets), {}, ONE_POINT)
    two = share.place(ask(PLAN, OPENAI, agents, **budgets), {}, ONE_POINT)
    assert two.weights == one.weights == (("openai", "openai", 4), ("plan", "plan", 5))
    assert two.refused == {"openai-agents": "same-pool"}
    # The first may be too dear where the second fits.
    budgets["openai_credit"] = share.credit([Left(F(12), None)], F(1, 4))
    assert share.place(ask(OPENAI, agents, **budgets), {}, ONE_POINT).chosen == "openai-agents"


def test_no_route_qualifies():
    gemini = Offer("gemini", "gemini", ("gemini/credit",))
    deal = share.place(ask(PLAN, OPENAI, gemini, requests=3, plan_week=week(68), openai_credit=week(70)), {}, ONE_POINT)
    assert (deal.chosen, deal.reason, deal.takes, deal.weights) == (None, "wait", {}, ())
    assert deal.refused == {"plan": "too-large", "openai": "at-floor", "gemini": "no-estimate"}
    assert share.place(ask(PLAN, plan_week=week(68)), {"plan/week": F(2)}, ONE_POINT).refused == {"plan": "used-up"}
    assert share.place(ask(), {}, ONE_POINT).reason == "wait"


def test_a_block_is_never_split():
    budgets = dict(plan_week=week(68), openai_credit=share.credit([Left(F(12), None)], F(2)))
    here = ask(PLAN, OPENAI, **budgets)  # the worked example's weights, 4 and 2
    first = share.place(here, {}, ONE_POINT)
    assert first.chosen == "openai"
    assert share.place(here, {"openai/credit": F(3, 2)}, ONE_POINT, pinned=first).chosen == "openai"
    lost = share.place(here, {"openai/credit": F(2)}, ONE_POINT, pinned=first)
    assert (lost.chosen, lost.reason, lost.takes) == (None, "pin-lost", {})
    # Drawn anew, the third would go to the plan: by then the weights are 2 and 2.
    assert share.place(here, {"openai/credit": F(1)}, ONE_POINT).chosen == "plan"
    assert [deal.chosen for deal in share.again([(here, ONE_POINT)] * 5)] == ["openai"] * 4 + [None]


def test_a_night_dealt_again_under_a_measured_cost():
    night = [ask(PLAN, block=str(n), plan_week=week(10)) for n in range(8)]
    count = lambda rates: sum(deal.chosen == "plan" for deal in share.again([(ask_, rates) for ask_ in night]))  # noqa: E731
    assert count(ONE_POINT) == 5 and count(Rates({"plan": F(1, 20)})) == 8 and count(Rates({"plan": F(2)})) == 2
    dear = [ask(OPENAI, block=str(n), openai_credit=share.credit([Left(F(12), None)], F(2))) for n in range(20)]
    assert sum(d.chosen == "openai" for d in share.again([(d, ONE_POINT) for d in dear])) == 4
    assert sum(d.chosen == "openai" for d in share.again([(d, Rates({}, {"openai": F(1, 4)})) for d in dear])) == 16


def test_the_highest_cost_has_to_fit_however_little_is_expected():
    def deal(has, offer=OPENAI, dealt=ZERO):
        budget = share.credit([Left(F(has), None)], F(has))
        return share.place(ask(offer, openai_credit=budget), {"openai/credit": dealt}, Rates({}, {"openai": F(3, 10)}))

    assert (deal("0.20").chosen, deal("0.20").refused) == (None, {"openai": "too-large"})  # 15 cents expected, 50 booked
    assert deal("0.50").takes == {"openai/credit": F(15, 100)} and deal("0.60", dealt=F(2, 10)).chosen is None
    # Tonight's part may be less than one booking, as long as the credit itself holds it.
    tonight = share.credit([Left(F(12), None)], F(2, 10))
    assert share.place(ask(OPENAI, openai_credit=tonight), {}, Rates({}, {"openai": F(3, 10)})).chosen == "openai"
    # Of a block of several, each has to fit, not their sum.
    assert deal("0.50", Offer("openai", "openai", ("openai/credit",), F(3, 2), None, F(1, 2))).chosen == "openai"


def test_what_joins_a_block_goes_with_the_same_model_from_the_same_pool():
    budgets = dict(openai_credit=share.credit([Left(F(12), None)], F(2)), other_credit=share.credit([Left(F(12), None)], F(2)))
    first = share.place(ask(OPENAI, **budgets), {}, ONE_POINT)
    for changed in (replace(OPENAI, model="larger"), replace(OPENAI, pool="other", limits=("other/credit",))):
        assert share.place(ask(changed, **budgets), {}, ONE_POINT).chosen == "openai"  # by itself it would do
        assert share.place(ask(changed, **budgets), {}, ONE_POINT, pinned=first).reason == "pin-lost"


def test_the_package_knows_nothing_of_self_learn_and_the_arithmetic_reads_nothing():
    folder = Path(share.__file__).parent
    names = {file: {n.split(".")[0] for node in ast.walk(ast.parse((folder / file).read_text(encoding="utf-8")))
                    for n in ([a.name for a in node.names] if isinstance(node, ast.Import) else
                              [node.module or "."] if isinstance(node, ast.ImportFrom) else [])}
             for file in ("share.py", "allowances.py")}
    assert names["share.py"] == {"__future__", "calendar", "hashlib", "json", "collections", "dataclasses", "datetime", "fractions"}
    assert "self_learn" not in names["allowances.py"]
    source = (folder / "share.py").read_text(encoding="utf-8")
    assert not any(word in source for word in (".now(", ".today(", "open("))
