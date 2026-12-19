"""Monthly point-in-time accounting fundamentals fetcher and snapshot storage."""

from __future__ import annotations

import csv
import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yfinance as yf

from monthly_momentum.live import load_constituents_csv
from monthly_momentum.normalize import normalize_month, normalize_ticker, to_yahoo_ticker
from monthly_momentum.quality_momentum import ANNUAL_ACCOUNTS_FILE

FUNDAMENTAL_SNAPSHOT_COLUMNS: list[str] = [
    "snapshot_month",
    "fetched_on",
    "ticker",
    "quote_currency",
    "financial_currency",
    "fiscal_period_end",
    "market_cap",
    "enterprise_value",
    "total_revenue",
    "gross_profit",
    "operating_income",
    "total_assets",
    "gross_margin",
    "operating_margin",
    "profit_margin",
    "gp_to_assets",
    "roe",
    "roa",
    "pe_trailing",
    "price_to_book",
    "source",
]

ANNUAL_ACCOUNT_COLUMNS: list[str] = [
    "ticker",
    "period_end",
    "gross_margin",
    "gp_to_assets",
    "fetched_on",
]

_MONETARY_FIELDS: tuple[str, ...] = (
    "market_cap",
    "enterprise_value",
    "total_revenue",
    "gross_profit",
    "operating_income",
    "total_assets",
)
_RATIO_FIELDS: tuple[str, ...] = (
    "gross_margin",
    "operating_margin",
    "profit_margin",
    "gp_to_assets",
    "roe",
    "roa",
)
_MULTIPLE_FIELDS: tuple[str, ...] = ("pe_trailing", "price_to_book")


@dataclass(slots=True, frozen=True)
class AnnualAccount:
    """Quality ratios from one set of full-year accounts."""

    period_end: str
    gross_margin: float
    gp_to_assets: float


@dataclass(slots=True)
class FundamentalRecord:
    """Point-in-time fundamental snapshot for a single security."""

    snapshot_month: str
    fetched_on: str
    ticker: str
    quote_currency: str = ""
    financial_currency: str = ""
    fiscal_period_end: str = ""
    market_cap: float | None = None
    enterprise_value: float | None = None
    total_revenue: float | None = None
    gross_profit: float | None = None
    operating_income: float | None = None
    total_assets: float | None = None
    gross_margin: float | None = None
    operating_margin: float | None = None
    profit_margin: float | None = None
    gp_to_assets: float | None = None
    roe: float | None = None
    roa: float | None = None
    pe_trailing: float | None = None
    price_to_book: float | None = None
    source: str = "yfinance"
    annual_accounts: tuple[AnnualAccount, ...] = ()


@dataclass(slots=True)
class FundamentalsRefreshResult:
    """Summary of a monthly US and optional Global fundamentals capture run."""

    snapshot_month: str
    fetched_on: str
    us_requested: int
    us_captured: int
    global_requested: int
    global_captured: int
    us_path: Path
    global_path: Path | None = None
    us_annual: int = 0
    annual_path: Path | None = None


def _finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _clean_str(raw: Any) -> str:
    if raw is None:
        return ""
    return str(raw).strip()


def _format_col_date(col: Any) -> str:
    if hasattr(col, "strftime"):
        try:
            return str(col.strftime("%Y-%m-%d"))
        except Exception:
            pass
    text = str(col).strip()[:10]
    return text if len(text) == 10 and text[4] == "-" and text[7] == "-" else str(col).strip()


def _timestamp_to_iso_date(raw: Any) -> str:
    val = _finite_float(raw)
    if val is None or val <= 0.0:
        return ""
    try:
        return datetime.fromtimestamp(val, tz=UTC).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _safe_statement(ticker_obj: Any, attr_name: str) -> Any:
    try:
        stmt = getattr(ticker_obj, attr_name)
    except Exception:
        return None
    if stmt is None or getattr(stmt, "empty", True):
        return None
    return stmt


def _extract_statement_value(
    stmt: Any,
    row_names: Sequence[str],
    *,
    positive_only: bool = False,
) -> tuple[float | None, str]:
    """Return ``(value, period_end_date)`` from the newest non-null column."""
    if stmt is None or getattr(stmt, "empty", True):
        return None, ""
    index = getattr(stmt, "index", None)
    columns = list(getattr(stmt, "columns", []))
    if index is None or not columns:
        return None, ""

    matched_row_name: Any = None
    for candidate in row_names:
        if candidate in index:
            matched_row_name = candidate
            break
    if matched_row_name is None:
        return None, ""

    ordered_cols = sorted(
        ((_format_col_date(col), idx, col) for idx, col in enumerate(columns)),
        key=lambda item: (item[0], -item[1]),
        reverse=True,
    )

    for col_date, _, col in ordered_cols:
        try:
            raw_cell = stmt.loc[matched_row_name, col]
        except Exception:
            continue
        # Handle duplicate index rows defensively if a DataFrame slice comes back.
        if hasattr(raw_cell, "iloc"):
            if len(raw_cell) == 0:
                continue
            raw_cell = raw_cell.iloc[0]
        val = _finite_float(raw_cell)
        if val is None:
            continue
        if positive_only and val <= 0.0:
            continue
        return val, col_date
    return None, ""


def extract_annual_accounts(income_stmt: Any, balance_sheet: Any) -> tuple[AnnualAccount, ...]:
    """Build each year's quality ratios the way the CRSP + Compustat study defines them.

    Compustat's gross profit is before depreciation. Yahoo's usually is not, so depreciation is
    added back unless the income statement already lists it separately or it clearly sits outside
    cost of sales. Banks and insurers have
    no gross profit on Yahoo; pre-tax profit before overheads and depreciation stands in for it.
    Profit and assets always come from the same year end.
    """
    if any(s is None or getattr(s, "empty", True) for s in (income_stmt, balance_sheet)):
        return ()

    def cell(stmt: Any, row: str, col: Any) -> float | None:
        if row not in stmt.index or col not in stmt.columns:
            return None
        raw = stmt.loc[row, col]
        return _finite_float(raw.iloc[0] if hasattr(raw, "iloc") else raw)

    accounts: dict[str, AnnualAccount] = {}
    for col in income_stmt.columns:
        assets = cell(balance_sheet, "Total Assets", col)
        gross = cell(income_stmt, "Gross Profit", col)
        cost = cell(income_stmt, "Cost Of Revenue", col)
        revenue = cell(income_stmt, "Total Revenue", col)
        if revenue is None:
            revenue = cell(income_stmt, "Operating Revenue", col)
        depreciation = max(0.0, cell(income_stmt, "Reconciled Depreciation", col) or 0.0)
        if gross is not None:
            shown = cell(income_stmt, "Depreciation And Amortization In Income Statement", col)
            hidden = max(0.0, depreciation - (shown or 0.0))
            if cost is not None:
                revenue = gross + cost
                # Depreciation this large is booked elsewhere (for example drug-patent write-downs
                # in overheads); checked against Compustat, adding it back overstates profit.
                if hidden > 0.5 * cost:
                    hidden = 0.0
            profit = gross + hidden
            sales = revenue
        else:
            pretax = cell(income_stmt, "Pretax Income", col)
            if pretax is None or revenue is None:
                continue
            interest = cell(income_stmt, "Interest Expense", col)
            if interest is None:
                income = cell(income_stmt, "Interest Income", col)
                net = cell(income_stmt, "Net Interest Income", col)
                interest = income - net if income is not None and net is not None else 0.0
            overheads = cell(income_stmt, "Selling General And Administration", col) or 0.0
            profit = pretax + depreciation + overheads
            sales = revenue + max(0.0, interest)
        if revenue is None or sales is None or revenue <= 0.0 or assets is None or assets <= 0.0:
            continue
        profit = min(profit, revenue)
        period_end = _format_col_date(col)
        accounts[period_end] = AnnualAccount(period_end, profit / sales, profit / assets)
    return tuple(accounts[k] for k in sorted(accounts))


def fetch_ticker_fundamentals(
    ticker: str,
    snapshot_month: str,
    fetched_on: date,
    retries: int = 2,
) -> FundamentalRecord | None:
    """Fetch current accounting fundamentals for ``ticker`` via ``yfinance``."""
    canonical = normalize_ticker(ticker)
    if not canonical:
        return None
    norm_month = normalize_month(snapshot_month)
    yahoo_sym = to_yahoo_ticker(canonical)

    tk: Any = None
    info: Mapping[str, Any] = {}
    max_attempts = max(1, retries + 1)
    for attempt in range(max_attempts):
        try:
            tk = yf.Ticker(yahoo_sym)
            raw_info = tk.info
            info = raw_info if isinstance(raw_info, Mapping) else {}
            break
        except Exception:
            if attempt + 1 >= max_attempts:
                return None
            time.sleep(1.0 * (2**attempt))

    if tk is None:
        return None

    quote_ccy = _clean_str(info.get("currency"))
    fin_ccy = _clean_str(info.get("financialCurrency")) or quote_ccy

    market_cap = _finite_float(info.get("marketCap"))
    enterprise_value = _finite_float(info.get("enterpriseValue"))
    total_revenue = _finite_float(info.get("totalRevenue"))
    gross_profit = _finite_float(info.get("grossProfits"))
    gross_margin = _finite_float(info.get("grossMargins"))
    operating_margin = _finite_float(info.get("operatingMargins"))
    profit_margin = _finite_float(info.get("profitMargins"))
    roe = _finite_float(info.get("returnOnEquity"))
    roa = _finite_float(info.get("returnOnAssets"))
    pe_trailing = _finite_float(info.get("trailingPE"))
    price_to_book = _finite_float(info.get("priceToBook"))

    # Balance sheet for total assets (and most recent reported period end).
    bs_stmt = _safe_statement(tk, "balance_sheet")
    total_assets, bs_date = _extract_statement_value(
        bs_stmt, ("Total Assets", "TotalAssets"), positive_only=True
    )
    if total_assets is None:
        qbs_stmt = _safe_statement(tk, "quarterly_balance_sheet")
        total_assets, qbs_date = _extract_statement_value(
            qbs_stmt, ("Total Assets", "TotalAssets"), positive_only=True
        )
        if not bs_date:
            bs_date = qbs_date

    # Only request income statement if info lacks gross profit or revenue.
    operating_income: float | None = None
    inc_date = ""
    if gross_profit is None or total_revenue is None:
        inc_stmt = _safe_statement(tk, "income_stmt")
        if gross_profit is None:
            inc_gp, inc_gp_date = _extract_statement_value(
                inc_stmt, ("Gross Profit", "GrossProfit")
            )
            gross_profit = inc_gp
            inc_date = inc_date or inc_gp_date
        if total_revenue is None:
            inc_rev, inc_rev_date = _extract_statement_value(
                inc_stmt, ("Total Revenue", "TotalRevenue")
            )
            total_revenue = inc_rev
            inc_date = inc_date or inc_rev_date
        inc_op, inc_op_date = _extract_statement_value(
            inc_stmt, ("Operating Income", "OperatingIncome")
        )
        operating_income = inc_op
        inc_date = inc_date or inc_op_date

    if operating_income is None and operating_margin is not None and total_revenue is not None:
        operating_income = operating_margin * total_revenue

    if (
        gross_margin is None
        and gross_profit is not None
        and total_revenue is not None
        and total_revenue > 0.0
    ):
        gross_margin = gross_profit / total_revenue

    gp_to_assets: float | None = None
    if gross_profit is not None and total_assets is not None and total_assets > 0.0:
        gp_to_assets = gross_profit / total_assets

    fiscal_period_end = (
        bs_date
        or _timestamp_to_iso_date(info.get("mostRecentQuarter"))
        or _timestamp_to_iso_date(info.get("lastFiscalYearEnd"))
        or inc_date
    )

    annual_accounts = extract_annual_accounts(_safe_statement(tk, "income_stmt"), bs_stmt)
    for attempt in range(retries):
        if annual_accounts:
            break
        time.sleep(1.0 * (2**attempt))
        fresh = yf.Ticker(yahoo_sym)
        annual_accounts = extract_annual_accounts(
            _safe_statement(fresh, "income_stmt"), _safe_statement(fresh, "balance_sheet")
        )

    core_metrics = (
        market_cap,
        total_revenue,
        gross_profit,
        total_assets,
        gross_margin,
        operating_margin,
    )
    if all(v is None for v in core_metrics):
        return None

    return FundamentalRecord(
        snapshot_month=norm_month,
        fetched_on=fetched_on.isoformat(),
        ticker=canonical,
        quote_currency=quote_ccy,
        financial_currency=fin_ccy,
        fiscal_period_end=fiscal_period_end,
        market_cap=market_cap,
        enterprise_value=enterprise_value,
        total_revenue=total_revenue,
        gross_profit=gross_profit,
        operating_income=operating_income,
        total_assets=total_assets,
        gross_margin=gross_margin,
        operating_margin=operating_margin,
        profit_margin=profit_margin,
        gp_to_assets=gp_to_assets,
        roe=roe,
        roa=roa,
        pe_trailing=pe_trailing,
        price_to_book=price_to_book,
        source="yfinance",
        annual_accounts=annual_accounts,
    )


def fetch_fundamentals_batch(
    tickers: Sequence[str],
    snapshot_month: str,
    fetched_on: date,
    max_workers: int = 6,
    retries: int = 2,
    fetcher: Callable[[str, str, date], FundamentalRecord | None] | None = None,
) -> dict[str, FundamentalRecord]:
    """Concurrently fetch fundamental snapshots for deduplicated canonical tickers."""
    norm_month = normalize_month(snapshot_month)
    unique_tickers = sorted({normalize_ticker(t) for t in tickers if normalize_ticker(t)})
    if not unique_tickers:
        return {}

    eff_fetcher: Callable[[str, str, date], FundamentalRecord | None]
    if fetcher is not None:
        eff_fetcher = fetcher
    else:

        def _default_fetch(t: str, m: str, d: date) -> FundamentalRecord | None:
            return fetch_ticker_fundamentals(t, m, d, retries=retries)

        eff_fetcher = _default_fetch

    results: dict[str, FundamentalRecord] = {}
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        future_map = {
            pool.submit(eff_fetcher, t, norm_month, fetched_on): t for t in unique_tickers
        }
        for fut in as_completed(future_map):
            t = future_map[fut]
            try:
                rec = fut.result()
            except Exception:
                continue
            if rec is not None:
                results[t] = rec

    return {t: results[t] for t in sorted(results)}


def _format_num(value: float | None, decimals: int) -> str:
    if value is None or not math.isfinite(value):
        return ""
    return f"{value:.{decimals}f}"


def record_to_csv_row(record: FundamentalRecord) -> dict[str, str]:
    """Serialize a ``FundamentalRecord`` into normalized CSV strings."""
    row: dict[str, str] = {
        "snapshot_month": normalize_month(record.snapshot_month),
        "fetched_on": record.fetched_on,
        "ticker": normalize_ticker(record.ticker),
        "quote_currency": record.quote_currency,
        "financial_currency": record.financial_currency,
        "fiscal_period_end": record.fiscal_period_end,
        "source": record.source or "yfinance",
    }
    for field_name in _MONETARY_FIELDS:
        row[field_name] = _format_num(getattr(record, field_name), 2)
    for field_name in _RATIO_FIELDS:
        row[field_name] = _format_num(getattr(record, field_name), 6)
    for field_name in _MULTIPLE_FIELDS:
        row[field_name] = _format_num(getattr(record, field_name), 4)
    return row


def update_fundamentals_snapshots(
    snapshots_path: Path,
    snapshot_month: str,
    records: Sequence[FundamentalRecord],
) -> int:
    """Append or merge point-in-time fundamentals into ``snapshots_path``.

    Preserves prior months and non-destructively preserves existing rows in
    ``snapshot_month`` for tickers absent from ``records`` on a partial retry.
    """
    norm_month = normalize_month(snapshot_month)
    by_key: dict[tuple[str, str], dict[str, str]] = {}

    if snapshots_path.exists():
        with snapshots_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for raw in csv.DictReader(fh):
                m_raw = (raw.get("snapshot_month") or "").strip()
                t_raw = normalize_ticker(raw.get("ticker") or "")
                if not m_raw or not t_raw:
                    continue
                try:
                    m_norm = normalize_month(m_raw)
                except ValueError:
                    continue
                cleaned = {
                    col: (raw.get(col) or "").strip() for col in FUNDAMENTAL_SNAPSHOT_COLUMNS
                }
                cleaned["snapshot_month"] = m_norm
                cleaned["ticker"] = t_raw
                by_key[(m_norm, t_raw)] = cleaned

    for rec in records:
        row = record_to_csv_row(rec)
        row["snapshot_month"] = norm_month
        t_norm = row["ticker"]
        if t_norm:
            by_key[(norm_month, t_norm)] = row

    snapshots_path.parent.mkdir(parents=True, exist_ok=True)
    ordered = [by_key[k] for k in sorted(by_key)]
    with snapshots_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FUNDAMENTAL_SNAPSHOT_COLUMNS)
        writer.writeheader()
        writer.writerows(ordered)
    return len(ordered)


def update_annual_accounts(
    path: Path, records: Sequence[FundamentalRecord], fetched_on: date
) -> int:
    """Add newly reported years to ``path``; years already stored keep their first-seen values."""
    by_key: dict[tuple[str, str], dict[str, str]] = {}
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            for raw in csv.DictReader(fh):
                by_key[(raw["ticker"], raw["period_end"])] = {
                    col: raw.get(col) or "" for col in ANNUAL_ACCOUNT_COLUMNS
                }
    for rec in records:
        ticker = normalize_ticker(rec.ticker)
        for account in rec.annual_accounts:
            row = {
                "ticker": ticker,
                "period_end": account.period_end,
                "gross_margin": _format_num(account.gross_margin, 6),
                "gp_to_assets": _format_num(account.gp_to_assets, 6),
                "fetched_on": fetched_on.isoformat(),
            }
            by_key.setdefault((ticker, account.period_end), row)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=ANNUAL_ACCOUNT_COLUMNS)
        writer.writeheader()
        writer.writerows(by_key[k] for k in sorted(by_key))
    return len(by_key)


def resolve_snapshot_month(
    root_dir: Path,
    snapshot_month: str | None,
    as_of: date,
) -> str:
    """Resolve snapshot month: explicit -> latest constituent snapshot -> summary -> as_of."""
    if snapshot_month is not None and snapshot_month.strip():
        return normalize_month(snapshot_month)

    const_snapshots_path = root_dir / "data" / "constituent_snapshots.csv"
    if const_snapshots_path.exists():
        found_months: list[str] = []
        with const_snapshots_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                raw_m = (row.get("snapshot_month") or "").strip()
                if not raw_m:
                    continue
                try:
                    found_months.append(normalize_month(raw_m))
                except ValueError:
                    continue
        if found_months:
            return max(found_months)

    summary_path = root_dir / "data" / "summary.json"
    if summary_path.exists():
        try:
            payload = json.loads(summary_path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        if isinstance(payload, Mapping):
            raw_win = payload.get("latest_window")
            if isinstance(raw_win, str) and raw_win.strip():
                try:
                    return normalize_month(raw_win)
                except ValueError:
                    pass

    return as_of.strftime("%Y-%m")


def _load_ticker_list(path: Path, default_index: str) -> list[str]:
    if not path.exists():
        return []
    records = load_constituents_csv(path, default_index=default_index)
    return [r.ticker for r in records]


def refresh_fundamentals_snapshots(
    root_dir: Path = Path("."),
    snapshot_month: str | None = None,
    as_of: date | None = None,
    with_global: bool | None = None,
    max_workers: int = 6,
    min_us_coverage_pct: float = 50.0,
    retries: int = 2,
    fetcher: Callable[[str, str, date], FundamentalRecord | None] | None = None,
) -> FundamentalsRefreshResult:
    """Capture monthly point-in-time US and optional Global fundamentals snapshots."""
    eff_as_of = as_of or datetime.now(UTC).date()
    eff_month = resolve_snapshot_month(root_dir, snapshot_month, as_of=eff_as_of)
    data_dir = root_dir / "data"
    global_dir = data_dir / "global"

    us_tickers = sorted(set(_load_ticker_list(data_dir / "constituents.csv", "S&P 500")))

    acwi_const_path = global_dir / "acwi_constituents.csv"
    global_const_path = global_dir / "constituents.csv"
    run_global = (
        with_global
        if with_global is not None
        else (acwi_const_path.exists() or global_const_path.exists())
    )

    global_tickers: list[str] = []
    if run_global:
        global_tickers = sorted(
            set(_load_ticker_list(acwi_const_path, "MSCI ACWI"))
            | set(_load_ticker_list(global_const_path, "Global Index"))
        )

    all_tickers = sorted(set(us_tickers) | set(global_tickers))
    records = fetch_fundamentals_batch(
        all_tickers,
        snapshot_month=eff_month,
        fetched_on=eff_as_of,
        max_workers=max_workers,
        retries=retries,
        fetcher=fetcher,
    )

    us_records = [records[t] for t in us_tickers if t in records]
    global_records = [records[t] for t in global_tickers if t in records]

    if us_tickers:
        coverage_pct = (len(us_records) / len(us_tickers)) * 100.0
        if coverage_pct < min_us_coverage_pct:
            raise RuntimeError(
                f"US fundamentals coverage too low: {len(us_records)}/{len(us_tickers)} "
                f"({coverage_pct:.1f}% < {min_us_coverage_pct:.1f}%)."
            )

        us_annual = sum(1 for r in us_records if r.annual_accounts)
        annual_pct = us_annual / len(us_tickers) * 100.0
        if annual_pct < min_us_coverage_pct:
            raise RuntimeError(
                f"US annual accounts coverage too low: {us_annual}/{len(us_tickers)} "
                f"({annual_pct:.1f}% < {min_us_coverage_pct:.1f}%)."
            )

    annual_path = data_dir / ANNUAL_ACCOUNTS_FILE
    update_annual_accounts(annual_path, list(records.values()), eff_as_of)

    us_path = data_dir / "fundamentals_snapshots.csv"
    update_fundamentals_snapshots(us_path, eff_month, us_records)

    global_path: Path | None = None
    if run_global:
        global_path = global_dir / "fundamentals_snapshots.csv"
        update_fundamentals_snapshots(global_path, eff_month, global_records)

    return FundamentalsRefreshResult(
        snapshot_month=eff_month,
        fetched_on=eff_as_of.isoformat(),
        us_requested=len(us_tickers),
        us_captured=len(us_records),
        global_requested=len(global_tickers),
        global_captured=len(global_records),
        us_path=us_path,
        global_path=global_path,
        us_annual=sum(1 for r in us_records if r.annual_accounts),
        annual_path=annual_path,
    )


__all__ = [
    "ANNUAL_ACCOUNT_COLUMNS",
    "AnnualAccount",
    "FUNDAMENTAL_SNAPSHOT_COLUMNS",
    "FundamentalRecord",
    "FundamentalsRefreshResult",
    "extract_annual_accounts",
    "fetch_fundamentals_batch",
    "fetch_ticker_fundamentals",
    "record_to_csv_row",
    "refresh_fundamentals_snapshots",
    "resolve_snapshot_month",
    "update_annual_accounts",
    "update_fundamentals_snapshots",
]
