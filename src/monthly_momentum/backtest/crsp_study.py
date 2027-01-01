"""The 60-year US backtest behind the current rule, rebuilt from CRSP and Compustat.

``monthly-momentum study`` runs it in three steps, in about two minutes:

1. ``build_panel`` turns the raw files into month-by-stock tables. Both sources are licensed, so
   the tables are never saved and only yearly returns are published.
2. ``compare_with_published`` rebuilds the saved paths in ``quality_momentum_60y.csv``.
3. ``run_versions`` runs every reasonable reading of the rule, to show how far the result moves
   on details nobody would argue about.

The portfolio is run by the same ``plan_sales`` and ``choose_buys`` the live tracker uses.

Timing: a month's signal uses prices up to the end of the month before. Trades happen at that
close and earn the month's return. ``$100`` goes in every month.
"""

from __future__ import annotations

import csv
import math
import tarfile
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import product
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from monthly_momentum.quality_momentum import (
    ACCOUNTS_LAG_MONTHS,
    ACCOUNTS_MAX_AGE_MONTHS,
    DEFAULT_VOL_FLOOR,
)
from monthly_momentum.sell_check import (
    HOLD_MONTHS,
    HoldingCheck,
    Verdict,
    choose_buys,
    plan_sales,
)

Floats = npt.NDArray[np.float64]
Ints = npt.NDArray[np.int64]
Mask = npt.NDArray[np.bool_]

STOCKS_FILE = "raw/crsp/tqd1urs1jokl21c0_csv.zip"
LINKS_FILE = "raw/compustat/ccmxpf_lnkhist.parquet"
ACCOUNTS_FOLDER = "raw/compustat/funda/"

MONTHLY_AMOUNT = 100.0
TRADE_FEE = 0.0015
TRACKER_FEE_PER_YEAR = 0.0007
# The first month of each published path. Both stop at the last month of CRSP data.
START_MONTHS: dict[str, int] = {"60y": 196601, "20y": 200601}
LAST_MONTH = 202512
# Stocks are kept in the panel if they ever ranked this high by size, which leaves plenty of room
# around the 550-name lists.
PANEL_SIZE = 900
CANDIDATES = 40

COMMON, TRADED, US, CORPORATION = 1, 2, 4, 8


@dataclass(slots=True)
class Panel:
    """Month-by-stock tables: one row per month end, one column per CRSP stock."""

    months: Ints
    stocks: Ints
    company: Ints
    flags: Ints
    cap: Floats
    ret: Floats
    price_ret: Floats
    gross_margin: Floats
    gp_to_assets: Floats

    def row(self, month: int) -> int:
        return int(np.searchsorted(self.months, month))


# --------------------------------------------------------------------------- raw data


def _month_index(yyyymm: Ints) -> Ints:
    return (yyyymm // 100) * 12 + yyyymm % 100 - 1


def _stock_months(archive: tarfile.TarFile) -> dict[str, npt.NDArray[Any]]:
    """Read the CRSP monthly stock file, keeping only what the study needs."""
    text = ["PrimaryExch", "ConditionalType", "TradingStatusFlg", "USIncFlg", "IssuerType"]
    text += ["SecurityType", "SecuritySubType", "ShareType"]
    whole = ["PERMNO", "PERMCO", "YYYYMM"]
    decimal = ["MthCap", "MthRet", "MthRetx"]
    parts: dict[str, list[npt.NDArray[Any]]] = {c: [] for c in [*whole, *decimal, "flags"]}
    conditions: list[tuple[int, str, list[str]]] = [
        (COMMON, "SecurityType", ["EQTY"]),
        (COMMON, "SecuritySubType", ["COM"]),
        (TRADED, "PrimaryExch", ["N", "A", "Q"]),
        (TRADED, "ConditionalType", ["RW"]),
        (TRADED, "TradingStatusFlg", ["A"]),
        (TRADED, "ShareType", ["NS"]),
        (US, "USIncFlg", ["Y"]),
        (CORPORATION, "IssuerType", ["ACOR", "CORP"]),
    ]

    source = archive.extractfile(STOCKS_FILE)
    assert source is not None
    with zipfile.ZipFile(source) as zipped, zipped.open(zipped.namelist()[0]) as raw:
        reader = pacsv.open_csv(
            raw,
            read_options=pacsv.ReadOptions(block_size=1 << 25),
            convert_options=pacsv.ConvertOptions(
                include_columns=[*text, *whole, *decimal],
                column_types={
                    **dict.fromkeys(text, pa.string()),
                    **dict.fromkeys(whole, pa.int64()),
                    **dict.fromkeys(decimal, pa.float64()),
                },
            ),
        )
        for batch in reader:
            flags = np.full(batch.num_rows, COMMON | TRADED | US | CORPORATION, np.int64)
            for bit, column, allowed in conditions:
                passed = pc.is_in(batch[column], value_set=pa.array(allowed))
                flags[~passed.to_numpy(zero_copy_only=False)] &= ~bit
            parts["flags"].append(flags)
            for column in [*whole, *decimal]:
                parts[column].append(batch[column].to_numpy(zero_copy_only=False))
    # Join one column at a time, freeing its pieces, to keep memory use down.
    return {column: np.concatenate(parts.pop(column)) for column in list(parts)}


def _links(archive: tarfile.TarFile) -> dict[str, list[tuple[int, date, date]]]:
    """Which CRSP stock each Compustat company was, and when."""
    source = archive.extractfile(LINKS_FILE)
    assert source is not None
    links: dict[str, list[tuple[int, date, date]]] = {}
    for row in pq.read_table(source).to_pylist():
        if row["linktype"] not in ("LU", "LC") or row["linkprim"] not in ("P", "C"):
            continue
        if row["lpermno"] is None:
            continue
        end = str(row["linkenddt"] or "E")
        links.setdefault(row["gvkey"], []).append(
            (
                int(row["lpermno"]),
                date.fromisoformat(str(row["linkdt"])[:10]),
                date.max if end == "E" else date.fromisoformat(end[:10]),
            )
        )
    return links


def _annual_accounts(
    archive: tarfile.TarFile,
) -> Iterator[tuple[int, date, float, float]]:
    """Yield ``(stock, year end, gross margin, gross profit / assets)``, oldest first."""
    links = _links(archive)
    names = sorted(
        m.name for m in archive.getmembers() if m.isfile() and m.name.startswith(ACCOUNTS_FOLDER)
    )
    columns = ["gvkey", "datadate", "indfmt", "datafmt", "popsrc", "consol", "gp", "revt", "at"]
    tables = []
    for name in names:
        source = archive.extractfile(name)
        assert source is not None
        table = pq.read_table(source, columns=columns)
        standard = pc.and_(pc.equal(table["datafmt"], "STD"), pc.equal(table["popsrc"], "D"))
        standard = pc.and_(standard, pc.equal(table["consol"], "C"))
        standard = pc.and_(standard, pc.greater(table["revt"], 0.0))
        standard = pc.and_(standard, pc.greater(table["at"], 0.0))
        standard = pc.and_(standard, pc.is_valid(table["gp"]))
        standard = pc.and_(standard, pc.is_in(table["indfmt"], pa.array(["INDL", "FS"])))
        tables.append(table.filter(standard).drop_columns(["datafmt", "popsrc", "consol"]))
    # Where a bank files both layouts for one year, the industrial one comes last and wins.
    accounts = pa.concat_tables(tables).sort_by(
        [("datadate", "ascending"), ("indfmt", "ascending")]
    )
    for row in accounts.to_pylist():
        year_end = row["datadate"].date()
        for stock, start, end in links.get(row["gvkey"], []):
            if start <= year_end <= end:
                yield stock, year_end, row["gp"] / row["revt"], row["gp"] / row["at"]


def build_panel(archive_path: Path) -> Panel:
    """Turn the raw CRSP and Compustat archive into month-by-stock tables."""
    with tarfile.open(archive_path) as archive:
        raw = _stock_months(archive)
        month, stock, cap = raw["YYYYMM"], raw["PERMNO"], raw["MthCap"]

        sized = np.flatnonzero((raw["flags"] & COMMON > 0) & (cap > 0.0))
        order = sized[np.lexsort((-cap[sized], month[sized]))]
        first_of_month = np.searchsorted(month[order], month[order])
        large = np.arange(len(order)) - first_of_month < PANEL_SIZE
        stocks = np.unique(stock[order[large]])

        kept = np.flatnonzero(np.isin(stock, stocks))
        months = np.unique(month[kept])
        rows = np.searchsorted(months, month[kept])
        cols = np.searchsorted(stocks, stock[kept])
        shape = (len(months), len(stocks))

        def table(column: str, blank: float) -> npt.NDArray[Any]:
            grid = np.full(shape, blank, dtype=raw[column].dtype)
            grid[rows, cols] = raw[column][kept]
            return grid

        panel = Panel(
            months=months,
            stocks=stocks,
            company=table("PERMCO", 0),
            flags=table("flags", 0),
            cap=table("MthCap", np.nan),
            ret=table("MthRet", np.nan),
            price_ret=table("MthRetx", np.nan),
            gross_margin=np.full(shape, np.nan),
            gp_to_assets=np.full(shape, np.nan),
        )

        column_of = {int(s): i for i, s in enumerate(stocks)}
        first = int(_month_index(panel.months[:1])[0])
        for permno, year_end, margin, profitability in _annual_accounts(archive):
            col = column_of.get(permno)
            row = year_end.year * 12 + year_end.month - 1 - first
            start = max(0, row + ACCOUNTS_LAG_MONTHS)
            stop = row + ACCOUNTS_MAX_AGE_MONTHS + 1
            if col is not None and stop > 0:
                panel.gross_margin[start:stop, col] = margin
                panel.gp_to_assets[start:stop, col] = profitability
    return panel


# --------------------------------------------------------------------------- lists and scores


@dataclass(frozen=True, slots=True)
class StockList:
    """Which companies the rule can choose from each month: the ``size`` largest."""

    size: int = 500
    reits: bool = True
    foreign: bool = False

    @property
    def label(self) -> str:
        if self.foreign:
            return "US-listed, including foreign-registered"
        return "US companies" if self.reits else "US companies, no REITs"


def list_members(panel: Panel, stock_list: StockList) -> Mask:
    """Mark each month's members, counting a company once through its largest share class."""
    needed = COMMON | TRADED
    if not stock_list.foreign:
        needed |= US
        if not stock_list.reits:
            needed |= CORPORATION
    allowed = (panel.flags & needed == needed) & (panel.cap > 0.0)
    members = np.zeros(panel.ret.shape, bool)
    for t in range(len(panel.months)):
        cols = np.flatnonzero(allowed[t])
        cols = cols[np.argsort(-panel.cap[t, cols], kind="stable")]
        _, largest_class = np.unique(panel.company[t, cols], return_index=True)
        members[t, cols[np.sort(largest_class)][: stock_list.size]] = True
    return members


def _rolling_sum(values: Floats, window: int) -> Floats:
    """Sum the last ``window`` months, blank unless all of them are there."""
    there = np.isfinite(values)
    total = np.cumsum(np.where(there, values, 0.0), axis=0)
    count = np.cumsum(there, axis=0)
    total[window:] = total[window:] - total[:-window]
    count[window:] = count[window:] - count[:-window]
    return np.where(count == window, total, np.nan)


def _growth(returns: Floats, window: int) -> Floats:
    """Compound return over the last ``window`` months."""
    logs = np.log1p(np.maximum(returns, -0.999999))
    return np.expm1(_rolling_sum(logs, window))


def _volatility(returns: Floats, window: int) -> Floats:
    """Population standard deviation of the last ``window`` monthly returns."""
    mean = _rolling_sum(returns, window) / window
    square = _rolling_sum(returns * returns, window) / window
    return np.sqrt(np.maximum(square - mean * mean, 0.0))


def smooth_momentum(returns: Floats) -> tuple[Floats, Floats]:
    """The 1-year (skipping the last month) and 3-year return, each divided by volatility."""
    one_year = np.full_like(returns, np.nan)
    one_year[1:] = _growth(returns, 11)[:-1]
    one_year /= np.maximum(_volatility(returns, 12), DEFAULT_VOL_FLOOR)
    three_year = _growth(returns, 36) / np.maximum(_volatility(returns, 36), DEFAULT_VOL_FLOOR)
    return one_year, three_year


def _percentiles(values: Floats) -> Floats:
    """Rank from 0 to 1, with ties sharing the middle of their range."""
    if len(values) < 2:
        return np.ones(len(values))
    _, group, size = np.unique(values, return_inverse=True, return_counts=True)
    last = np.cumsum(size) - 1
    return np.asarray((last - (size - 1) / 2.0)[group] / (len(values) - 1))


def rank_members(panel: Panel, members: Mask, momentum: Floats) -> list[Ints]:
    """Rank each month's scored members, best first: half momentum, a quarter each on quality."""
    ranked = []
    usable = members & np.isfinite(momentum)
    usable &= np.isfinite(panel.gross_margin) & np.isfinite(panel.gp_to_assets)
    for t in range(len(panel.months)):
        cols = np.flatnonzero(usable[t])
        score = (
            0.50 * _percentiles(momentum[t, cols])
            + 0.25 * _percentiles(panel.gross_margin[t, cols])
            + 0.25 * _percentiles(panel.gp_to_assets[t, cols])
        )
        # Rounded, like the live score, so exact ties go to the stronger momentum.
        ranked.append(cols[np.lexsort((-momentum[t, cols], -np.round(score, 9)))])
    return ranked


def rank_old_rule(panel: Panel, members: Mask) -> list[Ints]:
    """Rank by 3-year return, leaving out anything whose price fell over the last 3 months."""
    three_year = _growth(panel.ret, 36)
    usable = members & np.isfinite(three_year) & (_growth(panel.price_ret, 3) >= 0.0)
    ranked = []
    for t in range(len(panel.months)):
        cols = np.flatnonzero(usable[t])
        ranked.append(cols[np.argsort(-three_year[t, cols], kind="stable")])
    return ranked


# --------------------------------------------------------------------------- portfolio


@dataclass(frozen=True, slots=True)
class Rule:
    """How the portfolio is run. The defaults are the live rule."""

    picks: int = 3
    check_every: int = 6
    # How many months after the start the cycle of checks begins, to see what that timing was worth.
    # The paths start in January, so 0 checks in January and July.
    check_offset: int = 0
    # Nothing is sold for its rank until it has been held this long.
    hold_months: int = HOLD_MONTHS
    # Keep a fixed number on each score instead of the top 20%.
    keep_top: int | None = None
    sells: bool = True
    skip_at_cap: bool = True


LIVE_RULE = Rule()
# The published backtest had no hold, kept a fixed top 100 and bought a pick even if that took it
# above 25% until the next check.
PUBLISHED_RULE = Rule(hold_months=0, keep_top=100, skip_at_cap=False)
# The old rule ran this way, on its own ranking.
NEVER_SELL = Rule(sells=False, skip_at_cap=False)


@dataclass(slots=True)
class Result:
    """Month-end values of a portfolio fed ``$100`` a month."""

    values: Floats

    @property
    def growth(self) -> Floats:
        """Each month's return on last month's value plus the new money, after all costs."""
        earlier = np.concatenate([[0.0], self.values[:-1]])
        return np.asarray(self.values / (earlier + MONTHLY_AMOUNT) - 1.0)

    @property
    def yearly_return(self) -> float:
        return yearly_return(self.values)

    @property
    def worst_fall(self) -> float:
        worth = np.cumprod(1.0 + self.growth)
        peak = np.maximum.accumulate(np.concatenate([[1.0], worth]))[1:]
        return float((worth / peak - 1.0).min())


def yearly_return(values: Floats) -> float:
    """The steady yearly return that turns ``$100`` a month into the final value."""
    months, final = len(values), float(values[-1])
    low, high = -0.5, 0.5
    for _ in range(100):
        rate = (low + high) / 2.0
        grown = months if rate == 0.0 else (1 + rate) * ((1 + rate) ** months - 1) / rate
        low, high = (rate, high) if MONTHLY_AMOUNT * grown < final else (low, rate)
    return float((1.0 + (low + high) / 2.0) ** 12 - 1.0)


def _kept(ranked: Ints, keep_top: int | None) -> Ints:
    return ranked[: keep_top if keep_top is not None else math.ceil(len(ranked) * 0.20)]


def simulate(
    panel: Panel,
    ranks_1y: Sequence[Ints],
    ranks_3y: Sequence[Ints],
    rule: Rule = LIVE_RULE,
    *,
    start: int,
    end: int = LAST_MONTH,
) -> Result:
    """Run one portfolio from ``start`` to ``end`` (both ``YYYYMM``)."""
    first, last = panel.row(start), panel.row(end)
    names = panel.stocks.astype(str)
    column = {name: i for i, name in enumerate(names)}
    held: dict[str, float] = {}
    bought: dict[str, int] = {}  # the month each holding was first bought, counted from the start
    waiting = 0.0  # cash from takeovers and delistings, for next month's buys
    values = np.empty(last - first + 1)
    for age, t in enumerate(range(first, last + 1)):
        signal = t - 1
        cash, waiting = MONTHLY_AMOUNT + waiting, 0.0
        if rule.sells and age > 0 and (age - rule.check_offset) % rule.check_every == 0:
            keep = {
                *_kept(ranks_1y[signal], rule.keep_top),
                *_kept(ranks_3y[signal], rule.keep_top),
            }
            failed = [
                HoldingCheck(name, name, Verdict.SELL, "")
                for name in held
                if column[name] not in keep and age - bought[name] >= rule.hold_months
            ]
            for sale in plan_sales(failed, held, age):
                cash += held[sale.ticker] * sale.fraction * (1.0 - TRADE_FEE)
                held[sale.ticker] *= 1.0 - sale.fraction
                if sale.fraction >= 1.0:
                    del held[sale.ticker]
        buys = choose_buys(
            [str(names[i]) for i in ranks_1y[signal][:CANDIDATES]],
            held,
            cash,
            top_n=rule.picks,
            months_invested=age if rule.skip_at_cap else None,
        )
        for name in buys:
            held[name] = held.get(name, 0.0) + cash / len(buys) * (1.0 - TRADE_FEE)
        if not buys:
            waiting = cash
        bought = {name: bought.get(name, age) for name in held}
        for name in list(held):
            i = column[name]
            if np.isfinite(panel.ret[t, i]):
                held[name] *= 1.0 + float(panel.ret[t, i])
            gone = t + 1 < len(panel.months) and not (
                np.isfinite(panel.ret[t + 1, i]) or np.isfinite(panel.cap[t + 1, i])
            )
            if gone or held[name] <= 0.0:
                waiting += held.pop(name)
        values[age] = sum(held.values()) + waiting
    return Result(values)


def simulate_tracker(panel: Panel, members: Mask, *, start: int, end: int = LAST_MONTH) -> Result:
    """Put the same money into every member by size, like an index fund."""
    first, last = panel.row(start), panel.row(end)
    values = np.empty(last - first + 1)
    value = 0.0
    for age, t in enumerate(range(first, last + 1)):
        cols = np.flatnonzero(members[t - 1] & np.isfinite(panel.ret[t]))
        growth = np.average(panel.ret[t, cols], weights=panel.cap[t - 1, cols])
        value = (value + MONTHLY_AMOUNT) * (1.0 + growth - TRACKER_FEE_PER_YEAR / 12)
        values[age] = value
    return Result(values)


# --------------------------------------------------------------------------- the study


@dataclass(frozen=True, slots=True)
class Comparison:
    """One rebuilt path against the saved one."""

    strategy: str
    start: int
    rebuilt: float
    published: float
    worst_fall: float
    # How many months match the saved path to within 0.01%, counted from the start.
    months_matched: int
    months: int


def read_published(path: Path) -> dict[tuple[str, str], Result]:
    """The saved paths by strategy and period, up to the last month of CRSP data."""
    with path.open("r", encoding="utf-8", newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if int(r["month"].replace("-", "")) <= LAST_MONTH]
    return {
        (strategy, years): Result(
            np.array([float(v) for r in rows if (v := r[f"{strategy}_{years}"])])
        )
        for strategy in ("rule", "old_rule", "tracker")
        for years in START_MONTHS
    }


def compare_with_published(
    panel: Panel, published: Mapping[tuple[str, str], Result]
) -> list[Comparison]:
    """Rebuild the saved new-rule, old-rule and tracker paths."""
    members = list_members(panel, StockList())
    one_year, three_year = smooth_momentum(panel.ret)
    ranks = rank_members(panel, members, one_year), rank_members(panel, members, three_year)
    old_ranks = rank_old_rule(panel, members)
    comparisons = []
    for years, start in START_MONTHS.items():
        results = {
            "rule": simulate(panel, *ranks, PUBLISHED_RULE, start=start),
            "old_rule": simulate(panel, old_ranks, old_ranks, NEVER_SELL, start=start),
            "tracker": simulate_tracker(panel, members, start=start),
        }
        for strategy, result in results.items():
            saved = published[strategy, years]
            gap = np.abs(saved.growth - result.growth) > 1e-4
            comparisons.append(
                Comparison(
                    strategy=strategy,
                    start=start,
                    rebuilt=result.yearly_return,
                    published=saved.yearly_return,
                    worst_fall=result.worst_fall,
                    months_matched=int(np.argmax(gap)) if gap.any() else len(gap),
                    months=len(gap),
                )
            )
    return comparisons


VERSION_COLUMNS = [
    "stock_list",
    "size",
    "check_every_months",
    "check_offset_months",
    "hold_months",
    "keep",
    "skip_at_cap",
    "since_1966_pct",
    "since_2006_pct",
    "since_1966_worst_fall_pct",
    "since_2006_worst_fall_pct",
]


def _describe(stock_list: StockList, rule: Rule) -> dict[str, str]:
    """The columns that say which version a row is."""
    keep = f"top {rule.keep_top}" if rule.keep_top else "top 20%"
    return {
        "stock_list": stock_list.label,
        "size": str(stock_list.size),
        "check_every_months": str(rule.check_every) if rule.sells else "never",
        "check_offset_months": str(rule.check_offset) if rule.sells else "",
        "hold_months": str(rule.hold_months) if rule.sells else "",
        "keep": keep if rule.sells else "everything",
        "skip_at_cap": "yes" if rule.skip_at_cap else "no",
    }


def run_versions(panel: Panel) -> Iterator[dict[str, str]]:
    """Run each version of the rule that someone could reasonably have written down.

    They differ in which companies count, how many, which months the sell check falls on, whether
    new shares are held for six months first, and small print about what to keep and when to skip a
    buy. Each list of companies also gets one run that never sells, to compare with. Yields one
    row per version.
    """
    one_year, three_year = smooth_momentum(panel.ret)
    lists = [StockList(), StockList(reits=False), StockList(foreign=True)]
    timings = [(1, 0), *((6, offset) for offset in range(6))]
    for base, size in product(lists, (450, 500, 550)):
        stock_list = replace(base, size=size)
        members = list_members(panel, stock_list)
        ranks = rank_members(panel, members, one_year), rank_members(panel, members, three_year)
        rules = [
            Rule(
                check_every=every,
                check_offset=offset,
                hold_months=hold,
                keep_top=keep_top,
                skip_at_cap=skip,
            )
            for (every, offset), hold, keep_top, skip in product(
                timings, (0, HOLD_MONTHS), (None, size // 5), (False, True)
            )
        ]
        for rule in (*rules, NEVER_SELL):
            row = _describe(stock_list, rule)
            for start in START_MONTHS.values():
                result = simulate(panel, *ranks, rule, start=start)
                row[f"since_{start // 100}_pct"] = f"{result.yearly_return * 100:.2f}"
                row[f"since_{start // 100}_worst_fall_pct"] = f"{result.worst_fall * 100:.2f}"
            yield row


def versions_table(
    rows: Sequence[Mapping[str, str]], published: Mapping[tuple[str, str], Result]
) -> list[str]:
    """Show the published version and the live rule against the spread of every version."""

    def version(rule: Rule) -> Mapping[str, str]:
        wanted = _describe(StockList(), rule).items()
        return next(row for row in rows if wanted <= row.items())

    charted, live = version(PUBLISHED_RULE), version(LIVE_RULE)
    selling = [row for row in rows if row["check_every_months"] != "never"]
    table = [
        f"| Per year, to December {LAST_MONTH // 100} | Charted | Live rule | "
        f"All {len(selling)} versions | US tracker |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for label, column, digits, tracker in (
        ("Since 1966", "since_1966_pct", 1, published["tracker", "60y"].yearly_return),
        ("Since 2006", "since_2006_pct", 1, published["tracker", "20y"].yearly_return),
        (
            "Worst fall since 1966",
            "since_1966_worst_fall_pct",
            0,
            published["tracker", "60y"].worst_fall,
        ),
    ):
        results = [float(row[column]) for row in selling]
        shown = [float(charted[column]), float(live[column]), min(results), max(results)]
        shown += [float(np.median(results)), tracker * 100.0]
        chart, now, low, high, middle, index = (f"{value:.{digits}f}%" for value in shown)
        table.append(f"| {label} | {chart} | {now} | {low} to {high}, middle {middle} | {index} |")
    return table


def read_versions_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def write_versions_csv(rows: Sequence[Mapping[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=VERSION_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
