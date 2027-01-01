# Monthly Index Momentum Research Notes

Evidence summary supporting [rules.md](rules.md), compiled across 20-year survivorship-aware US testing, UK FTSE 100 analysis, 16 international equity markets, global currency-converted pools, and professional fund comparisons.

> **Note:** Research notes and backtests are historical evidence summaries, not financial advice.

## 1. 20-Year Survivorship-Aware US Study (2006–2025)

Using daily stock histories including delisted companies combined with historical S&P 500 membership intervals (covering 98–100% of index constituents per year, including collapsed or failed firms such as **Lehman Brothers**, **Bear Stearns**, **Wachovia**, **Fannie Mae**, **CIT**, **SVB**, and **First Republic**):

- **Remaining gaps:** Washington Mutual and pre-bankruptcy General Motors (2008–09) are absent from the free dataset, slightly flattering every strategy that could have held them, including the S&P 500 benchmark.
- **Settings:** £100/month invested on the first trading day of each month, dividends reinvested, no commission, fractional shares, `0.2%` transaction cost.

### Sub-Period & Crisis Performance (Annualized Money-Weighted Return)

| Period | S&P 500 Tracker | 10 Random Shares | Top 10 Winners (Hold) | Top 1 Winner (Hold) |
| :--- | :---: | :---: | :---: | :---: |
| 2006–2025 (20 yrs) | 13.3% | 13.3% | 17.7% | 23.4% |
| 2006–2015 (First decade) | 10.1% | 11.0% | 11.1% | 13.4% |
| 2016–2025 (Second decade) | 15.6% | 12.5% | 28.0% | 47.5% |
| 2007–2012 Financial Crisis | 7.7% | 9.1% | 7.9% | 11.3% |
| Worst Drawdown (20 yrs) | −55% | — | −66% | −76% |

Key observations:
- **Regime dependence:** Momentum barely matched equal-weighted random stocks during `2006–2015` (and trailed random picks during `2007–2012`), then outperformed sharply in `2016–2025`.
- **Concentration & tail winners:** In `2016–2025`, **Nvidia (`NVDA`)** alone grew to **46%** of the Top 10 portfolio (and up to **55–70%** in Top 1). Even after **removing Nvidia** (`15.0%`/yr) or **removing Nvidia, AMD, and Broadcom** (`14.2%`/yr), Top 10 still beat the S&P 500 tracker (`13.3%`/yr, which retained those three stocks).
- **Rare catastrophic failures:** Across `344` stocks bought by the Top 10 strategy over 20 years, only `7` fell more than 80% within a year of appearing in the Top 10, and `11` went near zero (e.g., SVB, Signature Bank, SunEdison, Circuit City). Small equal monthly purchases kept single failures immaterial relative to multi-bagger winners.

## 2. Position Count: Top 1 vs Top 3 vs Top 5 vs Top 10

| Rule (2006–2025, £100/mo) | Top 1 | Top 3 | Top 5 | Top 10 |
| :--- | :---: | :---: | :---: | :---: |
| Hold forever (% a year) | 23.4% | 21.6% | 19.5% | 17.7% |
| Hold forever, Nvidia removed | 19.5% | 18.0% | 16.9% | 15.0% |
| Worst drawdown (hold forever) | −76% | −65% | −66% | −66% |

Across all `11` rolling 10-year windows starting each year from `2006` to `2016`:
- **Top 1** beat the S&P 500 tracker in `11 of 11` windows (median `18.2%`, worst window `12.7%`, worst fall `−78%`).
- **Top 3** beat the tracker in `11 of 11` windows (median `17.5%`, worst window `10.7%`, worst fall `−65%`).
- **Top 10** beat the tracker in `8 of 11` windows (median `13.9%`, worst window `7.8%`, worst fall `−67%`).

Top 3–5 delivers most of the concentration upside with materially less single-stock concentration risk than Top 1 (which put up to 55–70% into a single winner and trailed in weaker international markets).

## 3. Exit Rules & "Sleeping Giants"

### Rejected Stop-Losses
- **Way II's 8% / 10% stop-losses** (even with a 5-day pause): `4.1%`–`10.4%`/yr, far below buy-and-hold.
- **50% trailing fall exit (full or half at 50% / rest at 75%):** Hurts returns severely because eventual multi-baggers suffer huge drawdowns along the way (**Nvidia** fell `−85%` after its 2008 purchase, **AMD** `−96%`, **Netflix** `−82%`). Market-wide crashes still drive portfolio drawdowns regardless.

### Laggard Exits: Why 4 Years Hurts vs Staged 6/7/8 Years

| Exit Rule (2006–2025, %/yr) | Top 1 | Top 3 | Top 5 | Top 10 |
| :--- | :---: | :---: | :---: | :---: |
| Hold forever (with / without NVDA) | 23.4 / 19.5 | 21.6 / 18.0 | 19.5 / 16.9 | 17.7 / 15.0 |
| Sell all at 4 yrs out of Top 10 | 31.8 / 14.8 | 26.8 / 13.9 | 23.1 / 13.1 | 19.2 / 12.7 |
| Staged 4 / 5 / 6 yrs | 28.0 / 20.0 | 24.7 / 17.0 | 21.3 / 15.1 | 18.4 / 13.7 |
| **Staged exits at 6 / 7 / 8 years** | **26.4 / 22.0** | **22.6 / 18.4** | **19.9 / 16.6** | **17.9 / 14.9** |

- **Why 4-year exits fail without Nvidia:** Although ~70% of individual 4-year sales moved cash into higher-returning replacements, the remaining ~30% sold "sleeping giants" during multi-year plateaus (**Apple** Oct 2016 went on to `10.8×`, **Amazon** Nov 2015 `7.5×`, **Alphabet** Jan 2012 `19×`, **Broadcom** Jan 2022 `6.5×`). Without Nvidia (`77` replacement buys), the 4-year rule trailed plain holding (`$173k` vs `$198k` in Top 10).
- **Why 6 / 7 / 8-year staging works:** Giants like Apple stayed outside the Top 10 for six years (`2012–2018`) before compounding `5.7×`. Delaying trims to years **6** (`1/3`), **7** (`1/2` remaining), and **8** (remainder) spared Amazon and Broadcom, improving returns slightly for Top 1–3 even without Nvidia (`18.4%` vs `18.0%` in Top 3), while stopping sales if the holding returns to the Top 10.

## 4. UK FTSE 100 & 16 International Markets

Testing `£100`/month across international equity sets (including `0.5%` UK stamp duty on FTSE purchases; note non-US datasets lack delisted failures, so equal-split within the same dataset serves as the survivorship-matched baseline):

- **UK FTSE 100:** Winners beat the equal-split baseline in all three tested windows (`2010–2018`: Top 3 `23.1%` vs `11.5%`; `2015–Mar 2020`: Top 3 `1.7%` vs `0.7%`; `2022–2026`: Top 3 `26.6%` vs `15.7%` FTSE tracker). Staged exits and four-year exits rarely triggered in the smaller UK index.
- **2022–2026 Europe (with dividends):** Top 10 beat the equal-split baseline in all `6` tested markets (Germany, Italy, Spain, France, Sweden, Switzerland). Dividends added `~4%`/yr to the baseline and `~5%`/yr to winners (energy, banks, utilities).
- **2009–2018 Global Bear-Rebound Decade:** Top 10 won in Canada and Norway, roughly matched in China, and **lost** in Japan, South Korea (`8.2%` vs `12.2%`), Australia, Turkey, Vietnam, and both US NYSE/Nasdaq samples (`9.8%` vs `15.0%`). Momentum systematically struggled after the 2009 crash and in Japan/Korea.
- **Payoff Asymmetry Across 16 Markets:** Buying and holding builds 100–200 positions so losses are bounded (`−9%` average money shortfall when trailing), while big winning runs add `+16%` average surplus (overall median `+1%`, mean `+2%` across all 16 markets when including 2009–2018).
- **Global USD-Converted Pool:** Combining markets in USD (`2010–2018` and `2022–2026`) gave Top 3 `24.0%`–`32.8%`/yr, though non-US survivorship bias flatters foreign selections until survivorship-free global data (e.g., Norgate / EODHD) is connected.

## 5. Hedge Funds, Active Managers & Live Momentum ETFs

On a **time-weighted return (TWR)** basis (`2006–2025` US large caps):

| Strategy | TWR CAGR | Volatility | Max Drawdown | Sharpe Ratio |
| :--- | :---: | :---: | :---: | :---: |
| S&P 500 Tracker | 10.9% | 19% | −55% | 0.48 |
| Top 10 Winners (Hold) | 13.6% | 24% | −66% | 0.50 |
| Top 3 Winners (Hold) | 17.5% | 26% | −65% | 0.62 |
| Top 1 Winner (Hold) | 19.2% | 30% | −76% | 0.58 |
| Top 1 + Staged 6/7/8y | 21.6% | 33% | −76% | 0.60 |

- **Live ETF validation:** iShares MSCI USA Momentum Factor ETF (`MTUM`, `0.15%` ER) returned `17.58%`/yr over 10 years to June 2026, confirming real-money momentum persistence.
- **Why institutions cannot replicate Top 3:** Concentration limits, benchmark tracking-error caps, and career risk during `−65%` to `−76%` drawdowns prevent institutional funds from holding 40–70% weights in a single winner.

## 6. Practical Verdict & Execution Notes

- **As an S&P 500 replacement:** **3/10** — excessive single-stock concentration, regional failures (Japan/Korea), and `−65%` to `−76%` drawdowns.
- **As a satellite slice (e.g., ~20% of equity portfolio inside a UK Stocks & Shares ISA):** **6/10** — captures individual-investor concentration advantage tax-free with low costs (`0.15%` US FX / `0.50%` UK stamp duty) alongside a core global/S&P tracker, evaluated over 5+ years.
- **Broker API note:** Trading 212's API (`Invest` and `Stocks ISA`, beta) supports orders, positions, and account state, but provides **no historical price or candle endpoints** — historical price feeds must come from public datasets (`yfinance`, Hugging Face/Norgate/EODHD) or screeners (Finviz, Market Chameleon).

## 7. Tests of the Current Rule (1966–2025, US)

These use the CRSP and Compustat study behind the current rule: the 500 largest US companies each month, including ones later delisted, `$100` a month, yearly money-weighted returns. Sections 1–6 cover the older 3-year rule.

### When to use new accounts

The backtest waits 6 months after the year end so that it never uses figures before they were published. "Announced" uses the real earnings dates.

| Accounts used | Since 1966 | Since 2006 | Worst drop since 1966 |
| :--- | ---: | ---: | ---: |
| **6 months after year end (current)** | **17.2%** | **24.4%** | -61% |
| 3 months after | 17.1% | 24.7% | -61% |
| 4 months after | 17.2% | 24.8% | -63% |
| 9 months after | 16.7% | 23.0% | -60% |
| 12 months after | 17.0% | 23.0% | -63% |
| Annual results, from the month announced | 17.2% | 24.8% | -57% |
| Last four quarters, from the month announced | 17.0% | 24.4% | -61% |

The differences are too small to act on, so the 6-month wait stays.

### Adding debt or liabilities

| Version | Since 1966 | Since 2006 | Worst drop since 1966 |
| :--- | ---: | ---: | ---: |
| **Current rule** | **17.2%** | **24.4%** | **-61%** |
| Low liabilities as 10% of the score | 15.3% | 23.5% | -70% |
| Liabilities as a third of the quality half | 13.9% | 19.1% | -73% |
| Debt as a third of the quality half | 13.9% | 20.5% | -83% |
| Debt minus cash as a third of the quality half | 13.5% | 20.6% | -78% |
| Liabilities instead of gross margin | 12.8% | 17.9% | -76% |
| Liabilities instead of gross profit / assets | 13.3% | 20.3% | -74% |
| Exclude the 20% with the most liabilities | 16.6% | 24.3% | -67% |
| Exclude the 20% with the most debt | 15.5% | 21.5% | -69% |
| Exclude companies that owe more than they own | 16.8% | 24.1% | -63% |

The current picks already had liabilities of 47% of assets on average, against 58% for a typical company in the group, and held more cash than debt.

### "Still climbing" filter

Skipping shares that had recently fallen made 16.8–17.2% a year across every version tried, against 17.2% without it.

## 8. How Much the Result Depends on Small Choices

The 17.2% in section 7 comes from one way of writing the rule down. `monthly-momentum study` rebuilds it from the raw data, then runs 504 versions that would have been just as reasonable. They share the same score and the same three picks a month, and differ only in:

- **Companies:** US-incorporated, the same without property trusts, or everything US-listed.
- **How many:** the largest 450, 500 or 550.
- **When to sell:** every month, or twice a year in any of the six possible pairs of months.
- **New shares:** sell at any time, or hold for 6 months first.
- **What to keep:** the top 20% of scored companies, or a fixed top 90, 100 or 110.
- **A pick that would pass the 25% cap:** skip it, or buy it and trim later.

| 504 versions, to December 2025 | Lowest | Middle | Highest | Charted version | Live rule, same companies | US tracker |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Per year since 1966 | 12.5% | 16.1% | 18.6% | 17.2% | 17.8% | 11.2% |
| Per year since 2006 | 14.0% | 18.5% | 26.0% | 24.4% | 25.1% | 13.4% |
| Worst fall since 1966 | -72% | -62% | -54% | -61% | -60% | -50% |
| Worst fall since 2006 | -46% | -38% | -33% | -42% | -42% | -50% |

Every version beat the tracker, so the idea holds up. The size of the lead doesn't: since 1966 the charted version beat 86% of the others and the live rule 97%, so expect less than either. The true range is wider still, because the score itself was chosen after testing many others on this history.

### When to sell

Averages over the nine company lists, with everything else as in the live rule:

| Sell in | Since 1966 | Since 2006 | Worst fall since 1966 | Worst fall since 2006 |
| :--- | ---: | ---: | ---: | ---: |
| **January and July (live)** | 16.3% | 22.6% | -61% | -41% |
| February and August | 17.0% | 23.0% | -61% | -44% |
| March and September | 16.6% | 19.6% | -60% | -36% |
| April and October | 14.7% | 16.5% | -66% | -37% |
| May and November | 16.7% | 18.2% | -61% | -38% |
| June and December | 13.7% | 15.6% | -63% | -38% |
| Average of those six | 15.8% | 19.3% | -62% | -39% |
| Every month, without the 6-month hold | 15.9% | 18.8% | -66% | -37% |
| Never, and with no 25% cap | 12.9% | 14.7% | -56% | -38% |

- **Twice a year is enough.** On average it made the same as checking every month, so the rule uses two fixed dates, which are easier to stick to.
- **Which two months is luck.** I know of no reason for January and July to beat April and October, so plan on the average of the six.
- **The 6-month hold costs nothing.** Without it the average of the six is 15.8% and 19.2%. It stops a share being sold weeks after it was bought.
- **Never selling made less.** The worst fall since 1966 was smaller, but so was the return, by about 3 points a year.

Each row of [rule_versions.csv](../data/research/rule_versions.csv) is one version. The code is in [crsp_study.py](../src/monthly_momentum/backtest/crsp_study.py), and runs the same sell and buy steps as the live tracker.
