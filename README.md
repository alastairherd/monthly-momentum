# Monthly Momentum

I invest a slice of my Stocks & Shares ISA by one mechanical rule: each month, buy equal amounts of the top three shares scored by **Quality + 1-Year Smooth Momentum** (50% 12-minus-1 month return divided by 12-month volatility, 25% gross margin, 25% gross profit to total assets), never sell because a price has fallen, and review holdings every six months — keeping anything still in the top 20% on **either** its 1-year or 3-year Quality + Momentum rank, while trimming any position over 25% back to 25% after year two. This repo picks the shares, backtests the rule, and tracks my real portfolio against a global index fund. Picks refresh automatically on the 1st of each month.

## Why

It started as a test of **Way II, "Backing winners"**, from Koch and Gough's *The FT Guide to Selecting Shares that Perform*: buy the best recent performers, add to the stars, and cut anything that falls 8–10%. It looked fine on UK data, but that data only held companies still listed today. On US shares it fell apart. From March 2022 to March 2026 it returned about 0.2% a year, against 11.8% for an S&P 500 tracker. The stop-losses fired constantly (537 trades, mostly small losses), and the crash rule sold everything three times, including at the bottom of the April 2025 sell-off.

So I kept the part that worked, buying winners, and dropped the stop-losses. Earlier 20-year tests pointed toward ranking by 3-year total return. Re-testing across **60 years of Wharton CRSP + Compustat data (1966–2025, 26,957 US stocks including delistings, with a 6-month accounting lag)** revealed a cleaner edge: entering on **Quality + 1-Year Smooth Momentum** avoids late-stage reversals and cuts drawdowns, while keeping the **3-year** Quality + Momentum rank as a forgiving retention filter avoids prematurely selling long-term compounders after one flat year. The earlier origin story is in [docs/origin.md](docs/origin.md).

## How far to trust it

- Multiple rule sets were tested before settling on this one, so historical backtests still carry model-selection bias.
- Point-in-time Yahoo Finance accounting fundamentals capture only started in `2026-12`; therefore the embedded Yahoo/ACWI 9-year and 20-year charts below still show the **legacy price-only 3-year momentum** backtest, while the new rule's long-run evidence comes from the 1966–2025 CRSP + Compustat dataset.
- Returns still lean heavily on big compounders (`NVDA`, `AAPL`, `MU`), and even the quality-filtered strategies go through 45–55%+ drawdowns.
- Data outside the US still leaves out companies that failed.

That's why it is a slice of my ISA next to a tracker rather than the whole thing, and why the [live portfolio](#live-portfolio) starts from the day I began (continuing with November and December 2026's legacy buys and applying the updated Quality + 1-Year Smooth Momentum rules from January 2027 onward). Not financial advice.

<!-- AUTO-GENERATED:START -->

## This month's picks

**Latest window:** 2026-12.
**Last updated:** 2026-12-17 (UTC).
**Rule:** Quality + 1-Year Smooth Momentum (50% smooth 12–1m return, 25% gross margin, 25% gross profit / assets, from annual accounts for years ending by 2026-05).

| Universe | Window | Top 3 |
| :--- | :--- | :--- |
| All World — UK-accessible | 2026-12 | **ORNBV.HE**, **DEMANT.CO**, **MRK** |
| US S&P 500 | 2026-12 | **MRK**, **EBAY**, **GILD** |
| UK FTSE 100 | 2026-12 | **PSON.L**, **ITH.L**, **BA.L** |
| All World — Full ACWI | 2026-12 | **ALE.WA**, **4911.T**, **ORNBV.HE** |

### Buy list with backups (All World — UK-accessible)

Buy the first three you can hold as real shares in your ISA. If one is missing or offered only as a CFD, skip it and take the next in line. Search by company name, because a broker may list it under a different ticker or exchange.

| Rank | Company | Ticker | Home exchange country | Role |
| :---: | :--- | :--- | :--- | :--- |
| 1 | ORION CLASS B | ORNBV.HE | Finland | **Buy** |
| 2 | DEMANT | DEMANT.CO | Denmark | **Buy** |
| 3 | MERCK & CO | MRK | United States | **Buy** |
| 4 | EBAY | EBAY | United States | Backup 1 |
| 5 | GILEAD SCIENCES | GILD | United States | Backup 2 |
| 6 | EUROFINS SCIENTIFIC | ERF.PA | France | Backup 3 |
| 7 | ALTRIA GROUP | MO | United States | Backup 4 |
| 8 | ABBVIE | ABBV | United States | Backup 5 |
| 9 | ILLUMINA | ILMN | United States | Backup 6 |
| 10 | SHARKNINJA | SN | United States | Backup 7 |

[Rankings and returns](docs/report.md#latest-pick-details)

**Get each month's picks by email:** at the top of the repo page, click **Watch → Custom**, tick **Releases**, then **Apply**. GitHub sends one notification when new picks are published on the 1st; the daily live-tracker updates don't notify. For a feed reader, use [releases.atom](https://github.com/alastairherd/monthly-momentum/releases.atom).

## Live portfolio

![Live: $100/month in the All World Top 3 since 25 Nov 2026, against the ACWI ETF](assets/live_tracker.png)

The real portfolio, tracked forward from 25 Nov 2026: `$100` a month split equally across the All World — UK-accessible Top 3, against the same cash in the ACWI ETF. Updated after every US market close. Buys from `2027-01` onward follow the updated Quality + 1-Year Smooth Momentum rules below.

## Backtests

**New rules (60-year Wharton CRSP + Compustat study, 1966–2025, 26,957 US stocks incl. delistings & NVDA, 6-month accounting lag):** `$100/mo` into the Quality + 1-Year Smooth Momentum Top 3 with a 6-month forgiving 1-Yr or 3-Yr Top-20% exit and 25% cap returned **17.2%/yr** over 60 years (**24.4%/yr** in `2006–2025`), beating a Top-500 US ETF (`11.2%/yr` 60y / `13.4%/yr` 20y) in **76%** of 3-year, **94%** of 10-year, and **100%** of 20-year windows.

![New rule vs old rule vs US tracker: $100/month since 1966 and since 2006](assets/new_rule_vs_market.png)

| Return per year, starting fresh | New rule | Old rule | US tracker |
| :--- | ---: | ---: | ---: |
| Since 1966, to 18 Dec 2026 | **16.5%** | 11.7% | 11.1% |
| Since 2006, to 18 Dec 2026 | **21.6%** | 18.2% | 13.0% |
| 1966–1975 | -0.6% | -8.2% | **2.3%** |
| 1976–1985 | **16.3%** | 13.4% | 15.9% |
| 1986–1995 | **22.0%** | 15.7% | 14.5% |
| 1996–2005 | **10.6%** | 2.5% | 5.4% |
| 2006–2015 | **15.3%** | 15.0% | 10.1% |
| 2016–2025 | 28.1% | **34.3%** | 15.5% |
| 2026, to 18 Dec | -7.0% | -38.4% | **3.3%** |
| Worst drop, 1966–2026 | -61% | -80% | **-50%** |

The charts and table carry the study on to 18 December 2026 using public Yahoo Finance prices (the licensed data stops at December 2025). Both rules lost money in 2026 while the tracker rose: `$100` a month put in from January became `$1,157` (new rule), `$949` (old rule) and `$1,220` (tracker) from `$1,200`. The biggest drag on the new rule's 2006 portfolio was AppLovin, 38% of it at the start of the year, which fell 27%. The live picks use the same formula and accounting delay, but buy from index lists (S&P 500, MSCI ACWI) rather than the 500 largest US companies, so they can still differ: for December 2026 the study picks EXEL and GKOS, which are not in the S&P 500.

![What the new rule, old rule and US tracker held since 2006, and which stocks made the profit](assets/strategy_holdings.png)

Because point-in-time Yahoo fundamentals capture started in `2026-12`, the Yahoo/ACWI tables and charts below still show the **legacy price-only 3-year momentum** backtests (`$100/mo` into the Top 3, held without stop-losses):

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

1. Score every eligible index member by percentile across three metrics using prices to the end of the previous month and annual accounts at least 6 months old (the same timing as the backtest): **50% smooth 1-year momentum** (12-minus-1 month total return divided by 12-month monthly volatility, floor 2%), **25% gross margin**, and **25% gross profit to total assets**.
2. On the first trading day of each month, split the month's deposit equally across the **top 3**. Names already held are bought again (unless already at the 25% cap). If your broker doesn't offer one as a real share, take the next-ranked name.
3. Never sell on a falling price — no stop-losses. Takeover cash goes into the next month's buys.
4. Every **6 months**, check each holding's rank on both **1-year** and **3-year** Quality + Momentum: keep it while **either** rank stays in the **top 20%** of its universe (top 100 in the S&P 500); sell only if it falls outside the top 20% on **both**, rolling proceeds into the next month's top 3.
5. After year 2, at the same 6-month check, trim any single holding above **25%** back to 25% and roll the excess into that month's top 3.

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
