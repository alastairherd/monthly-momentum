"""Quality + 1-Year Smooth Momentum ranking and forgiving 3-year retention helpers."""

from __future__ import annotations

import csv
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from monthly_momentum.backtest.data import PricePoint
from monthly_momentum.models import RankedSecurity, RankingResult
from monthly_momentum.normalize import add_months, months_between, normalize_month, ticker_match_key

QUALITY_MOMENTUM_RULE = "quality_momentum_1y"
LEGACY_MOMENTUM_RULE = "momentum_3y_legacy"
DEFAULT_VOL_FLOOR = 0.02
DEFAULT_RETENTION_PCT = 20.0
# Same accounting timing as the CRSP + Compustat study: a year's accounts are used from 6 months
# after the year end, for up to 24 months.
ANNUAL_ACCOUNTS_FILE = "annual_accounts.csv"
ACCOUNTS_LAG_MONTHS = 6
ACCOUNTS_MAX_AGE_MONTHS = ACCOUNTS_LAG_MONTHS + 24

QM_RANKING_COLUMNS: list[str] = [
    "month",
    "rank",
    "ticker",
    "name",
    "index",
    "sector",
    "score",
    "return_12_1m_pct",
    "volatility_12m_pct",
    "gross_margin_pct",
    "gp_to_assets_pct",
    "rank_3y_qm",
    "return_3y_pct",
    "return_3m_pct",
    "return_type",
    "source",
    "selected_for_buy",
]


@dataclass(slots=True)
class QualityMomentumRow:
    """Single security scored under Quality + 1-Year Smooth Momentum."""

    month: str
    rank: int
    ticker: str
    name: str
    index: str
    sector: str
    score: float
    return_12_1m_pct: float
    volatility_12m_pct: float
    smooth_1y: float
    gross_margin_pct: float
    gp_to_assets_pct: float
    rank_3y_qm: int | None
    return_3y_pct: float | None
    return_3m_pct: float | None
    selected_for_buy: bool
    in_retention_zone: bool
    source: str = QUALITY_MOMENTUM_RULE
    return_type: str = "total_return"


@dataclass(slots=True)
class QualityMomentumRanking:
    """Complete monthly Quality + 1-Year Smooth Momentum ranking with 3Y retention ranks."""

    window_month: str
    signal_month: str
    fundamentals_month: str
    index: str
    top_n: int
    retention_pct: float
    retention_cutoff_1y: int
    retention_cutoff_3y: int
    eligible_1y_count: int
    eligible_3y_count: int
    ranked: list[QualityMomentumRow]
    rank_3y_by_ticker: dict[str, int]

    @property
    def top_picks(self) -> list[QualityMomentumRow]:
        return self.ranked[: self.top_n]

    @property
    def top10(self) -> list[QualityMomentumRow]:
        return self.ranked[:10]

    @property
    def by_ticker(self) -> dict[str, QualityMomentumRow]:
        return {ticker_match_key(row.ticker): row for row in self.ranked}

    def is_retained(self, ticker: str) -> bool:
        """Return True if ``ticker`` sits in top ``retention_pct``% on 1Y OR 3Y Q+M."""
        key = ticker_match_key(ticker)
        row = self.by_ticker.get(key)
        if row is not None and row.rank <= self.retention_cutoff_1y:
            return True
        rk3 = self.rank_3y_by_ticker.get(key)
        return rk3 is not None and self.retention_cutoff_3y > 0 and rk3 <= self.retention_cutoff_3y


def percentile_ranks(values: Sequence[float]) -> list[float]:
    """Compute deterministic [0.0, 1.0] midpoint percentile ranks handling ties cleanly."""
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [1.0]
    order = sorted(range(n), key=lambda idx: values[idx])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        vi = values[order[i]]
        while j + 1 < n and values[order[j + 1]] == vi:
            j += 1
        avg_rank = 0.5 * (i + j) / (n - 1)
        for pos in range(i, j + 1):
            ranks[order[pos]] = avg_rank
        i = j + 1
    return ranks


def _pop_std(values: Sequence[float]) -> float:
    n = len(values)
    if n == 0:
        return 0.0
    mean = sum(values) / n
    var = sum((x - mean) ** 2 for x in values) / n
    return math.sqrt(max(0.0, var))


def _parse_finite_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def load_annual_accounts(
    path: Path, signal_month: str
) -> tuple[str, dict[str, tuple[float, float]]]:
    """Load the ``(gross_margin, gp_to_assets)`` the tested rule would have used that month.

    Each company gets its newest full-year accounts that ended at least ``ACCOUNTS_LAG_MONTHS``
    before ``signal_month``, dropped once they are ``ACCOUNTS_MAX_AGE_MONTHS`` old. Also returns
    the latest year-end month allowed.
    """
    signal = normalize_month(signal_month)
    cutoff = add_months(signal, -ACCOUNTS_LAG_MONTHS)
    newest: dict[str, tuple[str, float, float]] = {}
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                key = ticker_match_key((row.get("ticker") or "").strip())
                period_end = (row.get("period_end") or "").strip()
                gm = _parse_finite_float(row.get("gross_margin"))
                gpa = _parse_finite_float(row.get("gp_to_assets"))
                if not key or not period_end or gm is None or gpa is None:
                    continue
                age = months_between(normalize_month(period_end[:7]), signal)
                if not ACCOUNTS_LAG_MONTHS <= age <= ACCOUNTS_MAX_AGE_MONTHS:
                    continue
                if key not in newest or period_end > newest[key][0]:
                    newest[key] = (period_end, gm, gpa)
    return cutoff, {key: (gm, gpa) for key, (_, gm, gpa) in newest.items()}


def _consecutive_adj_returns(
    pmap: Mapping[str, PricePoint],
    endpoints: Sequence[str],
) -> list[float] | None:
    rets: list[float] = []
    for m_prev, m_curr in zip(endpoints[:-1], endpoints[1:], strict=True):
        pt_prev = pmap.get(m_prev)
        pt_curr = pmap.get(m_curr)
        if (
            pt_prev is None
            or pt_curr is None
            or pt_prev.adj_close <= 0.0
            or pt_curr.adj_close <= 0.0
        ):
            return None
        rets.append(pt_curr.adj_close / pt_prev.adj_close - 1.0)
    return rets


def rank_quality_momentum(
    prices: Mapping[str, Mapping[str, PricePoint]],
    *,
    window_month: str,
    signal_month: str,
    fundamentals: Mapping[str, tuple[float, float]],
    fundamentals_month: str,
    active_tickers: set[str] | None = None,
    meta_by_ticker: Mapping[str, tuple[str, str, str]] | None = None,
    index: str = "S&P 500",
    top_n: int = 3,
    retention_pct: float = DEFAULT_RETENTION_PCT,
    vol_floor: float = DEFAULT_VOL_FLOOR,
) -> QualityMomentumRanking:
    """Score and rank active index members by Quality + 1-Year Smooth Momentum."""
    if top_n < 1:
        raise ValueError(f"top_n must be >= 1, got {top_n}.")

    win_norm = normalize_month(window_month)
    sig_norm = normalize_month(signal_month)
    fund_norm = normalize_month(fundamentals_month)

    m_lag1 = add_months(sig_norm, -1)
    m_lag3 = add_months(sig_norm, -3)
    m_lag12 = add_months(sig_norm, -12)
    m_lag36 = add_months(sig_norm, -36)
    months_12 = [add_months(sig_norm, -k) for k in range(12, -1, -1)]
    months_36 = [add_months(sig_norm, -k) for k in range(36, -1, -1)]

    norm_active = (
        {ticker_match_key(t) for t in active_tickers if ticker_match_key(t)}
        if active_tickers is not None
        else None
    )

    rows_1y: list[tuple[str, float, float, float, float, float]] = []
    rows_3y: list[tuple[str, float, float, float, float]] = []
    r3y_pct_by_ticker: dict[str, float] = {}
    r3m_pct_by_ticker: dict[str, float] = {}

    for raw_ticker in sorted(prices):
        key = ticker_match_key(raw_ticker)
        if norm_active is not None and key not in norm_active:
            continue
        fund_vals = fundamentals.get(key)
        if fund_vals is None:
            continue
        gm, gpa = fund_vals
        if not (math.isfinite(gm) and math.isfinite(gpa)):
            continue

        pmap = prices[raw_ticker]
        rets_12 = _consecutive_adj_returns(pmap, months_12)
        if rets_12 is not None and len(rets_12) == 12:
            r12_1 = pmap[m_lag1].adj_close / pmap[m_lag12].adj_close - 1.0
            vol_12 = _pop_std(rets_12)
            smooth_1y = r12_1 / max(vol_12, vol_floor)
            rows_1y.append((raw_ticker, r12_1, vol_12, smooth_1y, gm, gpa))

        rets_36 = _consecutive_adj_returns(pmap, months_36)
        if rets_36 is not None and len(rets_36) == 36:
            r3y = pmap[sig_norm].adj_close / pmap[m_lag36].adj_close - 1.0
            vol_36 = _pop_std(rets_36)
            smooth_3y = r3y / max(vol_36, vol_floor)
            rows_3y.append((raw_ticker, smooth_3y, gm, gpa, r3y))
            r3y_pct_by_ticker[key] = r3y * 100.0
        elif (
            m_lag36 in pmap
            and sig_norm in pmap
            and pmap[m_lag36].adj_close > 0.0
            and pmap[sig_norm].adj_close > 0.0
        ):
            r3y_pct_by_ticker[key] = (
                pmap[sig_norm].adj_close / pmap[m_lag36].adj_close - 1.0
            ) * 100.0

        if (
            m_lag3 in pmap
            and sig_norm in pmap
            and pmap[m_lag3].close > 0.0
            and pmap[sig_norm].close > 0.0
        ):
            r3m_pct_by_ticker[key] = (pmap[sig_norm].close / pmap[m_lag3].close - 1.0) * 100.0

    # 3-Year Quality + Smooth Momentum rank (used as forgiving patience check).
    rank_3y_by_ticker: dict[str, int] = {}
    if rows_3y:
        rk3_m = percentile_ranks([r[1] for r in rows_3y])
        rk3_gp = percentile_ranks([r[3] for r in rows_3y])
        rk3_gm = percentile_ranks([r[2] for r in rows_3y])
        # Scores are rounded so exact ties go to the stronger momentum, not to rounding noise.
        scored_3y = sorted(
            (
                (
                    round(0.50 * rk3_m[i] + 0.25 * rk3_gp[i] + 0.25 * rk3_gm[i], 9),
                    rows_3y[i][1],
                    rows_3y[i][0],
                )
                for i in range(len(rows_3y))
            ),
            key=lambda item: (-item[0], -item[1], item[2]),
        )
        for pos, (_, _, tk) in enumerate(scored_3y, start=1):
            rank_3y_by_ticker[ticker_match_key(tk)] = pos

    retention_cutoff_1y = max(1, math.ceil(len(rows_1y) * retention_pct / 100.0)) if rows_1y else 0
    retention_cutoff_3y = max(1, math.ceil(len(rows_3y) * retention_pct / 100.0)) if rows_3y else 0

    ranked_rows: list[QualityMomentumRow] = []
    if rows_1y:
        rk1_m = percentile_ranks([r[3] for r in rows_1y])
        rk1_gp = percentile_ranks([r[5] for r in rows_1y])
        rk1_gm = percentile_ranks([r[4] for r in rows_1y])
        scored_1y = sorted(
            (
                (
                    round((0.50 * rk1_m[i] + 0.25 * rk1_gp[i] + 0.25 * rk1_gm[i]) * 100.0, 9),
                    rows_1y[i][0],
                    rows_1y[i][1],
                    rows_1y[i][2],
                    rows_1y[i][3],
                    rows_1y[i][4],
                    rows_1y[i][5],
                )
                for i in range(len(rows_1y))
            ),
            key=lambda item: (-item[0], -item[4], item[1]),
        )
        for pos, (score, tk, r12_1, v12, sm1y, gm, gpa) in enumerate(scored_1y, start=1):
            key = ticker_match_key(tk)
            meta = meta_by_ticker.get(key) if meta_by_ticker else None
            name = meta[0] if meta and meta[0] else tk
            sector = meta[1] if meta else ""
            row_index = meta[2] if meta and meta[2] else index
            rk3 = rank_3y_by_ticker.get(key)
            in_ret = pos <= retention_cutoff_1y or (
                rk3 is not None and retention_cutoff_3y > 0 and rk3 <= retention_cutoff_3y
            )
            ranked_rows.append(
                QualityMomentumRow(
                    month=win_norm,
                    rank=pos,
                    ticker=tk,
                    name=name,
                    index=row_index,
                    sector=sector,
                    score=score,
                    return_12_1m_pct=r12_1 * 100.0,
                    volatility_12m_pct=v12 * 100.0,
                    smooth_1y=sm1y,
                    gross_margin_pct=gm * 100.0,
                    gp_to_assets_pct=gpa * 100.0,
                    rank_3y_qm=rk3,
                    return_3y_pct=r3y_pct_by_ticker.get(key),
                    return_3m_pct=r3m_pct_by_ticker.get(key),
                    selected_for_buy=pos <= top_n,
                    in_retention_zone=in_ret,
                )
            )

    return QualityMomentumRanking(
        window_month=win_norm,
        signal_month=sig_norm,
        fundamentals_month=fund_norm,
        index=index,
        top_n=top_n,
        retention_pct=retention_pct,
        retention_cutoff_1y=retention_cutoff_1y,
        retention_cutoff_3y=retention_cutoff_3y,
        eligible_1y_count=len(rows_1y),
        eligible_3y_count=len(rows_3y),
        ranked=ranked_rows,
        rank_3y_by_ticker=rank_3y_by_ticker,
    )


def qm_rows_to_dicts(rows: Sequence[QualityMomentumRow]) -> list[dict[str, str]]:
    """Serialize Quality + Momentum ranking rows to canonical CSV dictionaries."""
    return [
        {
            "month": item.month,
            "rank": str(item.rank),
            "ticker": item.ticker,
            "name": item.name,
            "index": item.index,
            "sector": item.sector,
            "score": f"{item.score:.4f}",
            "return_12_1m_pct": f"{item.return_12_1m_pct:.4f}",
            "volatility_12m_pct": f"{item.volatility_12m_pct:.4f}",
            "gross_margin_pct": f"{item.gross_margin_pct:.4f}",
            "gp_to_assets_pct": f"{item.gp_to_assets_pct:.4f}",
            "rank_3y_qm": str(item.rank_3y_qm) if item.rank_3y_qm is not None else "",
            "return_3y_pct": (
                f"{item.return_3y_pct:.4f}" if item.return_3y_pct is not None else ""
            ),
            "return_3m_pct": (
                f"{item.return_3m_pct:.4f}" if item.return_3m_pct is not None else ""
            ),
            "return_type": item.return_type,
            "source": item.source,
            "selected_for_buy": "true" if item.selected_for_buy else "false",
        }
        for item in rows
    ]


def write_qm_ranking_csv(
    ranking: QualityMomentumRanking,
    path: Path,
    limit: int | None = 25,
) -> None:
    """Persist Quality + 1-Year Smooth Momentum ranking CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = ranking.ranked if limit is None else ranking.ranked[:limit]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=QM_RANKING_COLUMNS)
        writer.writeheader()
        writer.writerows(qm_rows_to_dicts(rows))


def read_pre_ranked_qm_csv(
    path: Path,
    *,
    top_n: int = 3,
    month: str | None = None,
) -> RankingResult | None:
    """Load pre-ranked Quality + Momentum CSV into ``RankingResult``, or ``None`` if legacy."""
    if top_n < 1:
        raise ValueError(f"top_n must be >= 1, got {top_n}.")
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            return None
        headers = {h.strip().lower() for h in reader.fieldnames if h is not None}
        if "score" not in headers or "rank" not in headers:
            return None

        # The world lists label their return columns as US dollars.
        raw_rows = [
            {(col or "").replace("_usd_pct", "_pct"): val for col, val in row.items()}
            for row in reader
        ]

    parsed_rows: list[tuple[int, QualityMomentumRow]] = []
    file_month: str | None = None
    first_index = "S&P 500"
    first_source = QUALITY_MOMENTUM_RULE
    first_rtype = "total_return"

    for raw in raw_rows:
        tk = ticker_match_key(raw.get("ticker") or "")
        if not tk:
            continue
        try:
            rk = int(float(raw["rank"]))
            score = float(raw["score"])
        except (KeyError, TypeError, ValueError):
            continue
        m_str = normalize_month(raw.get("month") or month or "1970-01")
        if file_month is None:
            file_month = m_str
            first_index = (raw.get("index") or "S&P 500").strip() or "S&P 500"
            first_source = (raw.get("source") or QUALITY_MOMENTUM_RULE).strip()
            first_rtype = (raw.get("return_type") or "total_return").strip()

        rk3_val = _parse_finite_float(raw.get("rank_3y_qm"))
        parsed_rows.append(
            (
                rk,
                QualityMomentumRow(
                    month=m_str,
                    rank=rk,
                    ticker=tk,
                    name=(raw.get("name") or tk).strip(),
                    index=(raw.get("index") or first_index).strip() or first_index,
                    sector=(raw.get("sector") or "").strip(),
                    score=score,
                    return_12_1m_pct=_parse_finite_float(raw.get("return_12_1m_pct")) or 0.0,
                    volatility_12m_pct=_parse_finite_float(raw.get("volatility_12m_pct")) or 0.0,
                    smooth_1y=0.0,
                    gross_margin_pct=_parse_finite_float(raw.get("gross_margin_pct")) or 0.0,
                    gp_to_assets_pct=_parse_finite_float(raw.get("gp_to_assets_pct")) or 0.0,
                    rank_3y_qm=int(rk3_val) if rk3_val is not None else None,
                    return_3y_pct=_parse_finite_float(raw.get("return_3y_pct")),
                    return_3m_pct=_parse_finite_float(raw.get("return_3m_pct")),
                    selected_for_buy=False,
                    in_retention_zone=rk <= 100,
                    source=(raw.get("source") or first_source).strip(),
                    return_type=(raw.get("return_type") or first_rtype).strip(),
                ),
            )
        )

    parsed_rows.sort(key=lambda pair: pair[0])
    eff_month = normalize_month(month) if month else (file_month or "1970-01")
    ranked: list[RankedSecurity] = []
    for pos, (_, item) in enumerate(parsed_rows, start=1):
        ranked.append(
            RankedSecurity(
                month=eff_month,
                rank=pos,
                ticker=item.ticker,
                name=item.name,
                index=item.index,
                return_3y_pct=item.return_3y_pct if item.return_3y_pct is not None else 0.0,
                return_3m_pct=item.return_3m_pct if item.return_3m_pct is not None else 0.0,
                return_type=item.return_type,
                source=item.source,
                selected_for_buy=pos <= top_n,
                in_top10=pos <= 10,
                sector=item.sector,
                score=item.score,
                return_12_1m_pct=item.return_12_1m_pct,
                volatility_12m_pct=item.volatility_12m_pct,
                gross_margin_pct=item.gross_margin_pct,
                gp_to_assets_pct=item.gp_to_assets_pct,
                rank_3y_qm=item.rank_3y_qm,
            )
        )

    return RankingResult(
        month=eff_month,
        index=first_index,
        top_n=top_n,
        ranked=ranked,
        excluded=[],
        source=first_source,
        return_type=first_rtype,
    )
