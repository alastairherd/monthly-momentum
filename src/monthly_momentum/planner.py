"""Monthly execution planner combining ranking, sales, and Rule 8 fees."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field, replace

from monthly_momentum.holdings import evaluate_rule6
from monthly_momentum.models import (
    ACTIVE_STATUSES,
    BuyAllocation,
    Holding,
    HoldingStatus,
    MonthlyPlan,
    RankingResult,
    Rule6ActionType,
)
from monthly_momentum.normalize import normalize_month, ticker_match_key
from monthly_momentum.sell_check import (
    CAP_FROM_MONTH,
    HoldingCheck,
    Sale,
    SellCheck,
    Verdict,
    choose_buys,
    is_sell_month,
    plan_sales,
)

DEFAULT_MARKET_FEES: dict[str, float] = {
    "us": 0.15,
    "uk": 0.50,
    "other": 0.0,
    "none": 0.0,
}


def resolve_fee_pct(market: str, fee_pct: float | None) -> float:
    """Resolve fee percentage from explicit override or Rule 8 market defaults."""
    if fee_pct is not None:
        if fee_pct < 0.0 or fee_pct >= 100.0:
            raise ValueError(f"fee_pct must be between 0 and 100, got {fee_pct}.")
        return float(fee_pct)
    key = market.strip().lower()
    if key not in DEFAULT_MARKET_FEES:
        raise ValueError(
            f"Unknown market {market!r}; expected one of {sorted(DEFAULT_MARKET_FEES)}."
        )
    return DEFAULT_MARKET_FEES[key]


@dataclass(slots=True)
class SalesPlan:
    """The sell check applied to your holdings, with anything worth knowing in ``notes``."""

    checks: list[HoldingCheck] = field(default_factory=list)
    sales: list[Sale] = field(default_factory=list)
    values: dict[str, float] = field(default_factory=dict)
    all_valued: bool = True
    notes: list[str] = field(default_factory=list)


def plan_holding_sales(
    holdings: list[Holding], sell_check: SellCheck, months_invested: int | None
) -> SalesPlan:
    """Work out what to sell. The 25% cap needs every holding's value and the time invested."""
    active = [h for h in holdings if h.status in ACTIVE_STATUSES]
    checks = [
        sell_check.check(
            h.ticker,
            h.name,
            normalize_month(h.first_bought_date) if h.first_bought_date else None,
        )
        for h in active
    ]
    values = {h.ticker: h.value for h in active if h.value is not None}
    all_valued = len(values) == len(active)
    capped = all_valued and is_sell_month(sell_check.month)
    sales = plan_sales(checks, values, months_invested if capped else None)

    notes: list[str] = []
    to_sell = [c for c in checks if c.verdict is not Verdict.HOLD]
    if gone := [c.ticker for c in to_sell if c.listed_as is None]:
        notes.append(
            f"{', '.join(gone)}: not on this list. Check it hasn't just changed ticker before "
            "you sell."
        )
    review = [c for c in checks if c.verdict is Verdict.REVIEW]
    unscored = [c.ticker for c in review if c.listed_as and c.rank_1y is None and c.rank_3y is None]
    if unscored:
        notes.append(f"{', '.join(unscored)}: no score this month, so look at it by hand.")
    if undated := [c.ticker for c in review if c.ticker not in unscored]:
        notes.append(
            f"{', '.join(undated)}: fails the check, but the plan doesn't know when you bought "
            "it. If you've had it for 6 months, sell it and add the money with --sale-cash."
        )
    if sales and not all_valued:
        notes.append(
            "The plan doesn't know what your holdings are worth. Pass your Trading 212 export with "
            "--pie, or add what the sales raise with --sale-cash."
        )
    if checks and months_invested is None:
        notes.append("Pass --started YYYY-MM so the 25% cap can start after two years.")
    elif checks and (months_invested or 0) >= CAP_FROM_MONTH and not all_valued:
        notes.append("The 25% cap needs the value of each holding: pass --pie.")
    return SalesPlan(checks, sales, values, all_valued, notes)


def build_monthly_plan(
    ranking: RankingResult,
    holdings: list[Holding],
    contribution: float,
    rule6_cash: float = 0.0,
    takeover_cash: float = 0.0,
    currency: str = "GBP",
    market: str = "us",
    fee_pct: float | None = None,
    rule6_enabled: bool = True,
    sell_check: SellCheck | None = None,
    months_invested: int | None = None,
    skip: Collection[str] = (),
) -> MonthlyPlan:
    """Create a complete monthly plan: what to sell, then what to buy.

    With a ``sell_check`` this follows the current rule, and the estimated sale money joins the
    month's cash. Without one it falls back to the old rule's staged exits (Rule 6).
    ``rule6_cash`` is money from sales already made. Tickers in ``skip`` are passed over for the
    next in line, for shares your broker doesn't offer.
    """
    if contribution < 0.0 or rule6_cash < 0.0 or takeover_cash < 0.0:
        raise ValueError("Cash amounts must be non-negative.")

    eff_fee_pct = resolve_fee_pct(market, fee_pct)
    warnings: list[str] = []
    active_keys = {ticker_match_key(h.ticker) for h in holdings if h.status in ACTIVE_STATUSES}
    skip_keys = {ticker_match_key(t) for t in skip}
    candidates = [r for r in ranking.ranked if ticker_match_key(r.ticker) not in skip_keys]

    rule6_recs = []
    selling = SalesPlan()
    sale_proceeds = 0.0
    cash = contribution + rule6_cash + takeover_cash
    if sell_check is None:
        rule6_recs = evaluate_rule6(
            holdings,
            run_month=ranking.month,
            top10_tickers=ranking.top10_tickers,
            enabled=rule6_enabled,
        )
        picks = candidates[: ranking.top_n]
    else:
        selling = plan_holding_sales(holdings, sell_check, months_invested)
        raised = {s.ticker: selling.values.get(s.ticker, 0.0) * s.fraction for s in selling.sales}
        # Stamp duty is only charged on buys; a currency fee is charged both ways.
        sale_fee_pct = 0.0 if market.strip().lower() == "uk" else eff_fee_pct
        sale_proceeds = round(sum(raised.values()) * (1.0 - sale_fee_pct / 100.0), 2)
        cash += sale_proceeds

        # A broker's ticker can differ from the list's, so match on the list's.
        listed = {c.ticker: ticker_match_key(c.listed_as or c.ticker) for c in selling.checks}
        active_keys |= set(listed.values())
        by_key = {ticker_match_key(r.ticker): r for r in candidates}
        chosen = choose_buys(
            list(by_key),
            {listed[t]: v - raised.get(t, 0.0) for t, v in selling.values.items()},
            cash,
            top_n=ranking.top_n,
            months_invested=months_invested if selling.all_valued else None,
        )
        picks = [by_key[key] for key in chosen]
        warnings.extend(selling.notes)
    total_investable = round(cash, 2)

    allocations: list[BuyAllocation] = []

    if ranking.top_n == 1:
        warnings.append(
            "Aggressive Top 1 variant selected: historical backtests showed drawdowns up to -76%."
        )

    if len(picks) < ranking.top_n:
        if sell_check is None:
            shortfall = f"Only {len(picks)} eligible securities passed the 3-month filter"
        else:
            shortfall = f"Only {len(picks)} shares to buy"
        warnings.append(f"{shortfall} (requested top {ranking.top_n}).")

    pending_sells = [
        rec
        for rec in rule6_recs
        if rec.action
        in {
            Rule6ActionType.SELL_THIRD,
            Rule6ActionType.SELL_HALF,
            Rule6ActionType.SELL_REMAINING,
        }
    ]
    if pending_sells and rule6_cash == 0.0:
        tickers = ", ".join(rec.holding.ticker for rec in pending_sells)
        warnings.append(
            f"Rule 6 recommends selling {tickers}. Once executed, include proceeds via "
            "--rule6-cash so they reinvest into this month's buys."
        )

    if picks and total_investable > 0.0:
        gross_each = total_investable / len(picks)
        for pick in picks:
            est_fee = round(gross_each * (eff_fee_pct / 100.0), 4)
            net = round(gross_each - est_fee, 4)
            allocations.append(
                BuyAllocation(
                    rank=pick.rank,
                    ticker=pick.ticker,
                    name=pick.name,
                    gross_amount=round(gross_each, 2),
                    fee_pct=eff_fee_pct,
                    estimated_fee=round(est_fee, 2),
                    net_amount=round(net, 2),
                    already_held=ticker_match_key(pick.ticker) in active_keys,
                )
            )
    elif not picks and total_investable > 0.0:
        warnings.append(
            "No eligible securities passed the 3-month momentum filter; hold cash until next month."
        )

    return MonthlyPlan(
        month=ranking.month,
        currency=currency.upper(),
        contribution=round(contribution, 2),
        rule6_cash=round(rule6_cash, 2),
        takeover_cash=round(takeover_cash, 2),
        total_investable=total_investable,
        market=market.lower(),
        fee_pct=eff_fee_pct,
        ranking=ranking,
        rule6_recommendations=rule6_recs,
        allocations=allocations,
        warnings=warnings,
        checks=selling.checks,
        sales=selling.sales,
        sale_proceeds=sale_proceeds,
    )


def apply_plan_to_holdings(
    holdings: list[Holding], plan: MonthlyPlan, buy_date: str, *, apply_sells: bool
) -> list[Holding]:
    """Record a current-rule plan: add new buys and, if asked, mark full sales as sold."""
    updated = [replace(h, extra=dict(h.extra)) for h in holdings]
    active = {ticker_match_key(h.ticker): h for h in updated if h.status in ACTIVE_STATUSES}
    if apply_sells:
        for sale in plan.sales:
            if sale.fraction >= 1.0:
                sold = active.pop(ticker_match_key(sale.ticker))
                sold.status = HoldingStatus.SOLD
                note = f"Sold {plan.month}: {sale.reason}"
                sold.notes = f"{sold.notes}; {note}" if sold.notes else note
    for buy in plan.allocations:
        key = ticker_match_key(buy.ticker)
        if key in active:
            active[key].last_top10_month = plan.month
            continue
        active[key] = Holding(
            ticker=buy.ticker,
            name=buy.name,
            index=plan.ranking.index,
            first_bought_date=buy_date,
            last_top10_month=plan.month,
            status=HoldingStatus.HOLDING,
            notes=f"Bought in {plan.month} rank #{buy.rank}",
        )
        updated.append(active[key])
    return updated
