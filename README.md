# Monthly Momentum

I invest a slice of my Stocks & Shares ISA by one mechanical rule: each month, buy equal amounts of the three shares with the best 3-year total return, skip any that fell over the last 3 months, and never sell because a price has fallen. This repo picks the shares, backtests the rule, and tracks my real portfolio against a global index fund. Picks refresh automatically on the 1st of each month.

## Why

It started as a test of **Way II, "Backing winners"**, from Koch and Gough's *The FT Guide to Selecting Shares that Perform*: buy the best recent performers, add to the stars, and cut anything that falls 8–10%. It looked fine on UK data, but that data only held companies still listed today. On US shares it fell apart. From March 2022 to March 2026 it returned about 0.2% a year, against 11.8% for an S&P 500 tracker. The stop-losses fired constantly (537 trades, mostly small losses), and the crash rule sold everything three times, including at the bottom of the April 2025 sell-off.

So I kept the part that worked, buying winners, and dropped nearly all the selling. Buying monthly changed the question from "when do I sell?" to "where does new money go?". Testing Top 1, 3, 5 and 10 over rolling 10-year windows, then 16 markets and a global pool, led to this rule: buy the top 3 every month and hold. The full story is in [docs/origin.md](docs/origin.md).

## How far to trust it

- About a dozen rule sets were tried on the same 20 years and the best was kept, so the backtest flatters it.
- Returns rest on a few very large winners (Nvidia, Netflix) and an exceptional run for US mega-cap tech.
- Per unit of risk, Top 3 only slightly beats the market.
- The backtests below fell 47–66% at their worst.
- Data outside the US still leaves out companies that failed.

That's why it is a slice of my ISA next to a tracker rather than the whole thing, and why the [live portfolio](#live-portfolio) starts from the day I began. That day turned out to be mid-month, right after the November picks had fallen hard; the live chart marks it. Not financial advice.

<!-- AUTO-GENERATED:START -->

## This month's picks

**Latest window:** 2026-12.
**Last updated:** 2026-12-02 (UTC).

| Universe | Window | Top 3 |
| :--- | :--- | :--- |
| All World — UK-accessible | 2026-12 | **APP**, **ECHO**, **INSM** |
| US S&P 500 | 2026-12 | **APP**, **ECHO**, **TPR** |
| UK FTSE 100 | 2026-12 | **IAG.L**, **BAB.L**, **BBY.L** |
| All World — Full ACWI | 2026-12 | **603268.SS**, **688256.SS**, **APP** |

[Rankings and returns](docs/report.md#latest-pick-details)

**Get each month's picks by email:** at the top of the repo page, click **Watch → Custom**, tick **Releases**, then **Apply**. GitHub sends one notification when new picks are published on the 1st; the daily live-tracker updates don't notify. For a feed reader, use [releases.atom](https://github.com/alastairherd/monthly-momentum/releases.atom).

## Live portfolio

![Live: $100/month in the All World Top 3 since 25 Nov 2026, against the ACWI ETF](assets/live_tracker.png)

The real portfolio, tracked forward from 25 Nov 2026: `$100` a month split equally across the All World — UK-accessible Top 3, against the same cash in the ACWI ETF. Updated after every US market close.

## Backtests

`$100` a month into the Top 3, held without stop-losses:

| Universe | 2017–2026 | 2006–2026 | Worst drop |
| :--- | ---: | ---: | ---: |
| **All World — UK-accessible** (968 stocks) | $38,717 (26.6%/yr) | — | -47% |
| **US S&P 500** (663 stocks, incl. delisted) | $38,420 (26.5%/yr) | $340,385 (21.1%/yr) | -66% |
| All World — full ACWI (2079 stocks) | $38,630 (26.6%/yr) | — | -38% |
| UK FTSE 100 (100 stocks, GBP) | £18,082 (11.1%/yr) | — | -38% |
| *S&P 500 tracker* | $21,840 (14.7%/yr) | $118,406 (13.1%/yr) | — |
| *ACWI ETF* | $19,482 (12.4%/yr) | — | — |

![$100/month: Top 3 vs S&P 500 and ACWI trackers](assets/hero_vs_sp500.png)

![Which shares the $100/month backtests ended up owning](assets/stock_contribution.png)

Returns come from a few multi-baggers held through deep falls, so the five largest holdings end up at 70–75% of the portfolio.

## Rules

1. Rank the universe by 3-year total return (dividends included), using prices to the end of the previous month.
2. Drop anything trading below its price of three months ago.
3. On the first trading day, split the month's deposit equally across the top 3. Names already held are bought again.
4. Never sell on a falling price. Takeover cash goes into the next month's buys.
5. Optional staged exit: after 6 years outside the top 10 sell a third, at 7 years half the rest, at 8 years the remainder.

Details: [rules](docs/rules.md) · [research](docs/research.md) · [full report with rankings, variants and history](docs/report.md)

<!-- AUTO-GENERATED:END -->

## Usage

Requires [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
uv run monthly-momentum run --use-public --contribution 500 --currency GBP   # plan this month's buys
uv run monthly-momentum refresh --with-global                                # fetch data, rebuild everything
uv run monthly-momentum report                                               # rebuild offline from data/
uv run monthly-momentum track                                                # update the live portfolio
uv run monthly-momentum compare --signal-mode next_month                     # Top 1/3/5/10 side by side
```

Run `uv run monthly-momentum --help` for the rest (personal holdings, lump sums, exclusions).

## Automation

- [Monthly refresh](.github/workflows/monthly-refresh.yml): 08:00 UTC on the 1st. Fetches data, regenerates rankings, charts, this README and [docs/report.md](docs/report.md), and publishes a release.
- [Live tracker](.github/workflows/live-tracker.yml): 22:30 UTC on weekdays. Marks the live portfolio to the latest close.

Data sources and file layout are described in [data/README.md](data/README.md).
