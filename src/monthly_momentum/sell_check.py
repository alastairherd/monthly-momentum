"""Sell check: keep the top 20% on either score, and cap any one share at 25%.

The live tracker and ``run`` both use this, so they always sell for the same reasons:

* Only sell in January and July, and never in a share's first six months.
* Sell a holding that is outside the top 20% on both its 1-year and 3-year score, or has left
  the list.
* Hold it, and flag it, while it is on the list without a score. Missing data is not a reason
  to sell.
* From month 24, also trim anything above 25% of the portfolio in those two months. Every month,
  pass over a pick when buying it would take it above 25%.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from monthly_momentum.normalize import (
    EXCHANGE_SUFFIXES,
    add_months,
    month_label,
    ticker_match_key,
)

if TYPE_CHECKING:
    from monthly_momentum.quality_momentum import QualityMomentumRanking

SELL_MONTHS = (1, 7)
HOLD_MONTHS = 6
CAP_WEIGHT = 0.25
CAP_FROM_MONTH = 24
SELL_CHECK_COLUMNS: list[str] = [
    "month",
    "ticker",
    "name",
    "rank_1y",
    "rank_3y",
    "cutoff_1y",
    "cutoff_3y",
]


class Verdict(StrEnum):
    """What the check says about one holding."""

    KEEP = "keep"
    SELL = "sell"
    # Fails the check, but it isn't January or July or the share is too new to sell.
    HOLD = "hold"
    # Something is missing, so it needs a person to decide.
    REVIEW = "review"


@dataclass(frozen=True, slots=True)
class ListedStock:
    """One stock on the list, with its ranks (``None`` when it has no score)."""

    ticker: str
    name: str
    rank_1y: int | None
    rank_3y: int | None


@dataclass(frozen=True, slots=True)
class HoldingCheck:
    """The verdict on one holding. ``listed_as`` is its ticker on the list, if found."""

    ticker: str
    name: str
    verdict: Verdict
    reason: str
    rank_1y: int | None = None
    rank_3y: int | None = None
    listed_as: str | None = None


@dataclass(frozen=True, slots=True)
class Sale:
    """Sell ``fraction`` of a holding (1.0 is all of it)."""

    ticker: str
    fraction: float
    reason: str


def is_sell_month(month: str) -> bool:
    """Whether anything is sold in ``month`` (``YYYY-MM``)."""
    return int(month[5:7]) in SELL_MONTHS


def next_sell_month(month: str, first_bought: str | None = None) -> str:
    """The first January or July, from ``month`` on, when a share can be sold.

    Pass the month it was ``first_bought`` to allow for the six-month hold. Both are counted in
    whole months, so a January buy can first be sold in July.
    """
    if first_bought:
        month = max(month, add_months(first_bought, HOLD_MONTHS))
    while not is_sell_month(month):
        month = add_months(month, 1)
    return month


def _base_symbol(ticker: str) -> str:
    """Drop an exchange suffix: ``ORNBV.HE`` -> ``ORNBV``, but ``BRK.B`` stays whole."""
    base, dot, suffix = ticker.rpartition(".")
    return base if dot and suffix in EXCHANGE_SUFFIXES else ticker


def _first_word(name: str) -> str:
    return name.casefold().split()[0] if name.split() else ""


@dataclass(slots=True)
class SellCheck:
    """Every stock on a list for one month, with its ranks and the top-20% cutoffs."""

    month: str
    cutoff_1y: int
    cutoff_3y: int
    stocks: dict[str, ListedStock]

    @classmethod
    def from_ranking(cls, ranking: QualityMomentumRanking, members: Mapping[str, str]) -> SellCheck:
        """Build the check from a full ranking and every list member's ``{ticker: name}``."""
        rank_1y = {key: row.rank for key, row in ranking.by_ticker.items()}
        stocks = {
            (key := ticker_match_key(ticker)): ListedStock(
                ticker=ticker,
                name=name or ticker,
                rank_1y=rank_1y.get(key),
                rank_3y=ranking.rank_3y_by_ticker.get(key),
            )
            for ticker, name in members.items()
        }
        return cls(
            month=ranking.window_month,
            cutoff_1y=ranking.retention_cutoff_1y,
            cutoff_3y=ranking.retention_cutoff_3y,
            stocks=stocks,
        )

    def find(self, ticker: str, name: str = "") -> ListedStock | None:
        """Look a holding up by ticker, then by company.

        The second step covers brokers that leave off the exchange suffix and companies that
        change ticker. It only counts when exactly one stock fits.
        """
        key = ticker_match_key(ticker)
        if key in self.stocks:
            return self.stocks[key]
        if not name.strip():
            return None
        fits = [
            stock
            for listed_key, stock in self.stocks.items()
            if stock.name.casefold() == name.strip().casefold()
            or (
                _base_symbol(listed_key) == _base_symbol(key)
                and _first_word(stock.name) == _first_word(name)
            )
        ]
        return fits[0] if len(fits) == 1 else None

    def check(self, ticker: str, name: str = "", first_bought: str | None = None) -> HoldingCheck:
        """Decide what to do with one holding this month.

        ``first_bought`` is the month you first bought it. Without that, a share that fails is
        left for you to decide, because it may still be in its first six months.
        """
        stock = self.find(ticker, name)
        if stock is None:
            verdict, reason = self._when_to_sell("no longer on the list", first_bought)
            return HoldingCheck(ticker, name or ticker, verdict, reason)
        in_1y = stock.rank_1y is not None and stock.rank_1y <= self.cutoff_1y
        in_3y = stock.rank_3y is not None and stock.rank_3y <= self.cutoff_3y
        if stock.rank_1y is None and stock.rank_3y is None:
            verdict, reason = Verdict.REVIEW, "on the list, but has no score this month"
        elif in_1y and in_3y:
            verdict, reason = Verdict.KEEP, "top 20% on both scores"
        elif in_1y:
            verdict, reason = Verdict.KEEP, "top 20% on the 1-year score"
        elif in_3y:
            verdict, reason = Verdict.KEEP, "top 20% on the 3-year score"
        else:
            verdict, reason = self._when_to_sell("outside the top 20% on both scores", first_bought)
        return HoldingCheck(
            ticker=ticker,
            name=name or stock.name,
            verdict=verdict,
            reason=reason,
            rank_1y=stock.rank_1y,
            rank_3y=stock.rank_3y,
            listed_as=stock.ticker,
        )

    def _when_to_sell(self, reason: str, first_bought: str | None) -> tuple[Verdict, str]:
        """Sell a share that failed for ``reason``, unless the timetable says to wait."""
        earliest = next_sell_month(self.month, first_bought)
        if earliest != self.month:
            return Verdict.HOLD, f"{reason}, but can't be sold before {month_label(earliest)}"
        if not first_bought:
            return Verdict.REVIEW, f"{reason}, so sell it if you've had it for 6 months"
        return Verdict.SELL, reason


def plan_sales(
    checks: Sequence[HoldingCheck],
    values: Mapping[str, float],
    months_invested: int | None,
) -> list[Sale]:
    """List this month's sales: failed holdings in full, then anything above the cap.

    ``values`` are what each holding is worth before the month's deposit. The cap is measured
    against all of them, including any about to be sold, because that money stays invested.
    ``months_invested`` counts from the first buy. Pass ``None`` to leave the cap out, as in any
    month that isn't a sell month.
    """
    sales = [Sale(c.ticker, 1.0, c.reason) for c in checks if c.verdict is Verdict.SELL]
    if months_invested is None or months_invested < CAP_FROM_MONTH:
        return sales
    sold = {sale.ticker for sale in sales}
    limit = CAP_WEIGHT * sum(values.values())
    sales.extend(
        Sale(ticker, 1.0 - limit / value, "trimmed back to 25% of the portfolio")
        for ticker, value in values.items()
        if ticker not in sold and value > limit
    )
    return sales


def choose_buys(
    candidates: Sequence[str],
    values: Mapping[str, float],
    cash: float,
    *,
    top_n: int,
    months_invested: int | None,
) -> list[str]:
    """Take the first ``top_n`` candidates, passing over any the buy would put above the cap.

    ``values`` are what is left after this month's sales, and ``cash`` is the deposit plus the
    sale money.
    """
    if months_invested is None or months_invested < CAP_FROM_MONTH:
        return list(candidates[:top_n])
    limit = CAP_WEIGHT * (sum(values.values()) + cash)
    share = cash / top_n
    return [t for t in candidates if values.get(t, 0.0) + share <= limit][:top_n]


def write_sell_check_csv(check: SellCheck, path: Path) -> None:
    """Save every stock on the list with its ranks, best first, unscored ones last."""

    def order(stock: ListedStock) -> tuple[float, float, str]:
        return (stock.rank_1y or math.inf, stock.rank_3y or math.inf, stock.ticker)

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(SELL_CHECK_COLUMNS)
        for stock in sorted(check.stocks.values(), key=order):
            writer.writerow(
                [
                    check.month,
                    stock.ticker,
                    stock.name,
                    stock.rank_1y or "",
                    stock.rank_3y or "",
                    check.cutoff_1y,
                    check.cutoff_3y,
                ]
            )


def read_sell_check_csv(path: Path) -> SellCheck | None:
    """Load a saved check, or ``None`` if there isn't one."""
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return None
    return SellCheck(
        month=rows[0]["month"],
        cutoff_1y=int(rows[0]["cutoff_1y"]),
        cutoff_3y=int(rows[0]["cutoff_3y"]),
        stocks={
            ticker_match_key(row["ticker"]): ListedStock(
                ticker=row["ticker"],
                name=row["name"],
                rank_1y=int(row["rank_1y"]) if row["rank_1y"] else None,
                rank_3y=int(row["rank_3y"]) if row["rank_3y"] else None,
            )
            for row in rows
        },
    )
