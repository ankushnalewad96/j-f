# Trading bot for NSE (Upstox, also Zerodha)

Python 3.10+, plus numpy and pandas for the combined AI. Keep the files in one folder.

## Optional long-term strategy: half Nifty, half gold

Off by default. Turn it on with `BOT_STRATEGY=invest`.

The bot holds two ETFs, NIFTYBEES and GOLDBEES, 50% each. Once a month it checks them. If either has drifted more than 5% of the total from its target, it sells some of the winner and buys the other. Otherwise it does nothing. Expect about two orders a year after the first purchase.

It was the best of 6 index and gold strategies on 2010-2018 data, and was then checked on 2019 to October 2026, which played no part in the choice:

| After costs | Return a year, 2010-18 | Return a year, 2019-26 | Worst fall, 2010-26 |
|---|---|---|---|
| **Half Nifty, half gold** | **7.9%** | **16.1%** | **-22%** |
| Nifty 50 alone | 8.5% | 10.1% | -38% |

- Nifty figures leave out dividends, about 1% a year.
- 2019-26 was an unusually strong time for gold. Expect less in future.
- It can lose money: the worst 12 months were -11%.
- Before tax. Selling at a profit is taxed.

12 stock strategies were tried too (momentum, low volatility, breakouts, dips, trend and others). The one that did best on 2010-2018 did not clearly beat the index afterwards.

### Use it

    python intraday_bot.py invest     # check now, during market hours
    python intraday_bot.py serve      # every month by itself, with Telegram

It starts in paper mode. Set `invest_budget` in `config.json` to the rupees it may manage. Raising it later invests the extra. The bot keeps its own ledger, so ETFs you bought yourself are left alone.

In live mode it sends the exact orders to Telegram and places them only after you reply `/yes` and log in to Upstox. Selling shares through the API may need Upstox's DDPI or an eDIS approval; without it the sale is refused and nothing is lost.

If it says an order is unclear, look up what really traded in the Upstox app and run `python intraday_bot.py resolve --qty UNITS --price PRICE`.

# The monthly strong-stocks strategy

Runs beside the intraday bot, on paper only, with a pretend Rs 1,00,000. On the first trading day of each month, after 10:05, it ranks the 200 most traded NSE shares by how strongly and steadily they rose over 6 and 12 months, and holds the best 10. A share is sold only when it falls out of the top 30. Everything else is left alone.

| Historical test, after costs | A year, 2010-18 | A year, 2019-Oct 2026 | Worst fall |
|---|---|---|---|
| Strong stocks | 18.2% | 34.0% | about -43% |
| Nifty 500, without dividends | 8.6% | 11.9% | -38% |

Do not expect these returns. The price history leaves out companies that were delisted, this rule was picked after seeing how several did in both periods, and 2019-26 was an unusually good time for it. Published momentum index funds, which follow a similar idea, did far worse than this in the last few years. It can halve your money.

Double-click `profit.bat` at any time to see every holding, its price now and the profit or loss.

## Small strong stocks

The same rule with a second pretend Rs 1,00,000, on the shares ranked 251 to 500 by trading value, where a large fund has trouble buying and selling. Costs assume 0.4% lost on every order instead of 0.15%.

| After costs, a year | 2010-18 | Jan 2019-Feb 2020 | Jul 2021-Oct 2026 |
|---|---|---|---|
| Small strong stocks | 29% | -5% | 21% |
| Strong stocks | 18% | 2% | 28% |
| Half the money in each | 24% | -2% | 25% |
| Ten random shares from the small group (middle of 25 tries) | 11% | -16% | 15% |
| Nifty 500, without dividends | 9% | 0% | 10% |

March 2020 to June 2021 is left out. The small group is not clearly better than the big one; it is a second, partly different source of return. Nearby size groups gave 9% to 22% in the last column, and missing delisted companies flatter smaller shares even more. Worst fall about -36%. Turn it off with `"momentum_small": false`.

**The rule for judging both:** no changes for 12 months, then keep only what beat the Nifty after costs.

Progress is in the Friday report and `/week`, next to what the same money in the Nifty would have made. Turn it off with `"momentum": false`.

# The intraday strategy

The bot has three intraday strategies, set by `"strategy"` in `config.json`. **None has been shown to make money after charges. Use paper mode.**

## Direct statistics, paper only

A second pretend account beside the AI. Nothing in it is learned. At 10:00 it reads 12 trend indicators for the 33 shares, divides each by its own normal size and averages them. It trades the share with the strongest trend, up or down, if 80% of the indicators agree and the trend is stronger than on two out of three normal days. Rs 40,000 a trade, 1.5% stop, profit taken at +10%, out at 15:00. Messages are marked `[paper-direct]`.

| Rs 40,000 a trade, zero brokerage | 2015-17 | 2018-20 | 2021-23 | 2024-Oct 2026 | Trades | Worst fall |
|---|---|---|---|---|---|---|
| Direct statistics | +19,787 | +13,887 | +10,586 | +12,989 | 856 | -6,781 |
| Without its best share, ADANIENT | +16,994 | +13,234 | +2,845 | +6,396 | 831 | -10,281 |
| With Upstox brokerage | +8,317 | +5,863 | +627 | +2,039 | 856 | -12,103 |

March 2020 to June 2021 is left out. The stop and target were chosen on 2021-23. The idea of trading only the strongest third of days came after many other ideas had been tried on 2021-26, and the 33 shares are today's large companies, so expect less than this. 2022 and 2025 lost money. Turn it off with `"direct": false`.

## Nifty CE/PE by AI, paper only

One lot (65). Every half hour from 10:00 to 13:30 an AI reads 52 Nifty indicators, how much Nifty has been moving and the days to expiry, and estimates what a CE and a PE would earn in the next half hour. It buys only if that beats the costs, holds while it still likes the trade, and otherwise sells or switches. Safety stop 20 points, everything closed at 15:00, contracts expiring the same day are skipped. It "buys" at the real asking price and "sells" at the real bid, with taxes and Rs 0 brokerage, the published rate for orders through the Kotak Neo API (`options_brokerage`; the report also shows the result at Rs 20). The table below was made with Rs 20. It stops after a Rs 20,000 fall. Messages are marked `[paper-options]`.

**Not proven, and possibly wrong.** Real past option prices were not available, so it was trained and tested on prices calculated from Nifty's moves. On those, learning only from earlier years, January 2019 to October 2026 gave:

| 1 lot, after costs | Result | Worst fall |
|---|---|---|
| AI every half hour, 20-point safety stop | +1,00,963 | -44,061 |
| Same, no stop | +72,318 | -59,627 |
| Same, no stop, prices 1 point worse on each side | -3,787 | -84,853 |
| Same, no stop, options 20% more volatile | +16,698 | -35,782 |
| Another kind of AI | -16,250 | -35,468 |
| Fixed 10-point stop, 20-point target, direct statistics | -21,670 | -43,606 |

The paper test on real quotes is the first real evidence. Turn it off with `"options_ai": false`.

## Default: the combined AI (`"ai"`), paper only

- At eight times a day, 10:00 to 13:30, it reads 61 indicators for 33 large stocks: classic ones (RSI, MACD, Bollinger, ADX, Ichimoku, VWAP) and mathematical ones (volatility, entropy, Markov probabilities, Kalman filter, wavelets, Fourier, mean reversion, principal components).
- Three models vote: Bayesian regression, ridge regression and logistic probability. They learned from the 4 years to 19 October 2026.
- It takes at most one trade a day, of Rs 40,000, and only when the vote is strong. A 3% stop, profit taken at once at +15% (`ai_target_pct`, 0 turns it off), otherwise out at 15:00. In the 422 test trades only one reached +15%; targets of 1% to 12% all earned less than none.
- Capital protection: once its recorded trades have lost Rs 7,000 from their best point (`ai_max_fall`), it stops trading and only records prices.
- Exits learned from data were tried with the past only (learn on earlier years, trade the next one). Targets and stops sized to each share's normal daily move, and AI exits re-checked every half hour, all did worse over 2021-26 than the plain rules, so they are not used.
- It cannot trade real money. The code refuses.
- Every Friday it sends a weekly report. Send `/week` for one at any time.
- It needs two packages: `python -m pip install numpy pandas` (start.bat does this).

How it was tested: for each year from 2021 to October 2026 it learned only from the 4 years before, chose its settings only from earlier results, and then traded the new year. COVID months are left out. Rs 40,000 a trade, 422 trades: about **+Rs 5,100 in total with zero brokerage, and -Rs 14,800 at Upstox**. The zero-brokerage profit is small enough to be luck.

Ten learning methods and two ways of combining them were compared. With zero brokerage most came out slightly ahead, with Upstox charges most lost, and 2025 was a losing year for nearly all of them. 47 single methods (Supertrend, Fibonacci, chart and candle patterns, pairs trading and others) were tested too. None earned enough to cover even zero-brokerage costs.

## 11:30 VWAP strategy (`"vwap"`)

1. At 11:30 it compares 30 large stocks with their average traded price of the morning (VWAP).
2. It buys those more than 0.8% above it and shorts those more than 0.8% below, strongest first, at most 3 at a time.
3. A 2% stop rests at the exchange. There are no targets. Everything closes at 15:00.

The rule was chosen on 2015-2019 and checked on 2020 to July 2026. Average result per trade before costs, on 33 large stocks:

| Period | Per trade |
|---|---|
| 2015 to Feb 2020 | +0.11% |
| COVID, Mar 2020 to Jun 2021 | +0.24% |
| Jul 2021 to 2023 | +0.10% |
| 2024 to Jul 2026 | +0.00% |

A round trip costs about 0.28% on Rs 25,000 and 0.14% on Rs 1 lakh, slippage included. The full bot on Rs 1 lakh, reset each day, lost about Rs 21,000 a year, with or without COVID. With Rs 5 lakh it made money during COVID and lost about Rs 33,000 a year otherwise.

Setup steps for the PC, server, Telegram and Upstox apply to both.

    python intraday_bot.py demo      # try it, no account needed

## Breakout strategy (`"breakout"`): test result

Replayed on real 1-minute NSE prices, January 2022 to October 2026, with slippage and Upstox charges:

- Default setup (5 stocks, Rs 1 lakh reset each day): 3,855 trades, Rs 2,68,925 lost, of which Rs 2,20,132 was charges. Every year lost money.
- 33 large stocks, 8 versions of the rules (opening range length, stop width, volume, targets, and trading the opposite way): every version lost, even before charges.
- The AI, tested on days it had not seen, found no profitable set of breakouts.

The software is useful for paper trading and for testing other strategies. This strategy has no edge.

Price data: github.com/nathamlan2020-create/nsedata (not included here).

### Order safety on real days

`python test_real.py --faults 3` replays the days in `./data` through the live order code against a simulated exchange, with lost requests, part fills, rejected orders, failed status checks, restarts and positions closed outside the bot.

Result on 1,684 real trading days, January 2020 to October 2026, each run once cleanly and three times with faults: 6,736 runs, 20,387 trades, no run ended with a wrong position, a missing stop or a wrong P&L. This shows that orders are handled safely, not that the strategy earns money: the clean runs lost about Rs 4.1 lakh.

### Search for a better intraday strategy

268 other intraday rules were tested on 33 large stocks: gaps, morning momentum and reversal, relative strength, market direction, VWAP distance, volume surges and "stocks in play" breakouts. Rules were chosen on 2015-2019 and checked on 2020 to July 2026.

None earned enough to cover costs. The steadiest idea became the VWAP strategy above.

## What the breakout strategy does

1. Watches the stocks in `config.json` and marks the 9:15-9:30 high and low.
2. Buys when a 5-minute candle closes above that high, above VWAP, with normal or better volume. Shorts on the mirror image.
3. Sizes the trade so a stop-out costs at most about 0.5% of capital, and places a stop-loss at the exchange.
4. Books half at 1.5R and moves the stop to the entry price. The rest trails, with a final target at 3R. (1R = distance from entry to first stop.)
5. Closes everything at 15:00, before the broker's own cut-off.

Limits: 3 open positions, 5 trades a day, one try per stock, and everything is closed when the day's loss reaches 1.5% of capital. Prices are read once a second.

## The AI

`python intraday_bot.py learn` (or `learn.bat`) downloads about a year of 1-minute prices for 30 large stocks, replays every past breakout, and learns which ones paid after charges. At each one it reads 16 indicators: RSI, EMA trend, MACD, VWAP distance, breakout strength, opening range, ATR, volume, Bollinger position, candle shape, the last three candles, time of day and others.

It is then tested only on days later than those it learned from. It passes if, on those unseen days, it made money after charges, beat the plain rules, and did so by more than luck would explain.

- **Passed:** at each new breakout it estimates the result, and the bot trades only if that is above zero.
- **Not passed:** in paper mode it only watches and reports its score. Live mode does not open trades.
- It can only skip trades. It cannot raise the size, move a stop or lift a loss limit.
- While `start.bat` or the server runs, it retrains itself every week outside market hours. A model older than 30 days, or trained with different settings, stops being used.
- `"ai": "off"` in `config.json` trades the plain rules, in live mode too.

Passing is evidence, not a promise. Markets change.

## Run it on a Windows PC

1. Install Python 3.10+ from python.org and tick **Add python.exe to PATH**.
2. On GitHub, choose the `question_answer_system` branch, then Code > Download ZIP, and unzip it.
3. In the `intraday-bot` folder, double-click `demo.bat` to see it work. No account needed.
4. Set up and run `start.bat`. The first time, it opens `bot.env` in Notepad. Fill in the Telegram and Analytics Token lines (steps 2 and 3 of the server section), keep `BOT_MODE=paper`, save, and run `start.bat` again.
5. Double-click `learn.bat` to train the AI. Do this outside market hours.

Keep the window open and the PC on, awake and online from 9:00 to 15:15. Closing the lid can still put a laptop to sleep. If the bot starts after 9:15 it loads the morning's prices and carries on.

For live orders your home internet needs a static IP registered with Upstox; ask your provider. If the PC loses power or internet in live mode, only the stop-loss at the exchange keeps working.

## Put it on a server

Any small Ubuntu 22.04+ server in India works. Pick one with a **static IP**.

**1. Install.** On the server:

    git clone -b question_answer_system https://github.com/ankushnalewad96/j-f
    cd j-f/intraday-bot
    sudo bash server/install.sh

**2. Telegram.** Message @BotFather, create a bot, and send your new bot any message. Get your chat id from @userinfobot.

**3. Upstox read-only token.** Create an Analytics Token on the Upstox developer page. It lasts a year and cannot place orders.

**4. Fill in the settings.** Keep `BOT_MODE=paper`.

    sudo nano /etc/intraday-bot.env
    sudo tradebot check
    sudo systemctl restart intraday-bot

The bot now runs by itself and reports on Telegram.

**5. Test on real history.**

    sudo tradebot learn       # trains and tests the AI
    sudo tradebot backtest    # plain rules, for comparison

## Control it from your phone

| Send | What happens |
|---|---|
| `/status` | Open positions and the day's P&L |
| `/stop` | Intraday: closes everything. Nifty + gold: places no more orders, keeps the ETFs. Stays stopped until you send `/start` |
| `/week` | This week's profit or loss and the running total |
| `/yes` | Approves the orders it just showed you (Nifty + gold, live mode) |
| `/start` | Allows trading again |
| `/login` | Sends a new Upstox login link (live mode) |

Only your own chat id is obeyed.

## Going live

Do this only if the AI has passed its test and at least 4 weeks of paper trading are profitable after charges.

1. Create an app on the Upstox developer page. Set its redirect address to `https://127.0.0.1/` and register your server's static IP. Upstox rejects orders from any other IP.
2. In `/etc/intraday-bot.env`, fill in the API key and secret and set `BOT_MODE=live`.
3. Set a small `capital` in `/opt/intraday-bot/config.json`.
4. `sudo systemctl restart intraday-bot`

Every trading morning at 8:30 the bot sends a login link. Log in, copy the address of the page you land on, and send it back. It then starts trading with real money, with no further question. If you don't log in, it doesn't trade. Upstox ends every login at 3:30 AM, so this step cannot be skipped.

## Charges

`config.json` is set to **zero brokerage** (`"brokerage_pct": 0`), so paper results show what a zero-brokerage API would give. Taxes, exchange charges and slippage are still taken off. The weekly report also shows the result with Upstox brokerage. The bot cannot place orders at a zero-brokerage broker yet. **If you ever trade real money through Upstox, set `brokerage_pct` back to 0.1.**


Upstox takes 0.1% or Rs 20 per order, whichever is lower. On small orders this is about three times Zerodha's 0.03%, and a full trade here is up to three orders. The backtest includes these charges. For Zerodha, set `"broker": "zerodha"` and `"brokerage_pct": 0.03`, and see `KITE_API_KEY` / `KITE_API_SECRET` in the code.

## Know this before going live

- It has not yet been run against a real broker account. Watch the first live days closely.
- Stops can fail. In a gap, a fast move or a stock locked at its circuit limit, the loss can be larger than planned.
- If the server or internet dies, the stop-loss stays at the exchange, but targets, trailing and the 15:00 exit do not run. The bot restarts itself and picks up its positions. If it can't, close them in the Upstox app.
- An "URGENT" message means the bot could not confirm an order and has stopped touching that position. Check the Upstox app at once.
- Do not trade the same stocks intraday by hand while it runs.
- Run one copy only.

## The recorder

While the bot runs it saves the live buy and sell queues of its stocks (5 levels each side, once a second) in `recordings`, one file a day. This cannot be downloaded later, so it is the raw material for testing new ideas. It also saves company news, the Nifty options table every 5 minutes, and Nifty, Bank Nifty and India VIX every minute. Each article is stored with the time the bot first saw it, because any fair test must use that time, not the time it was published. Every afternoon Telegram shows how much was saved, and the real gap between buyers and sellers. It stops by itself if less than 2 GB of disk is free, and it never affects trading. Turn it off with `"record": false`. Keep the files for your own use; do not publish them.

## Files it writes

`trades_paper.csv`, `trades_live.csv`, `bot.log`, `state_*.json` (lets it resume after a restart) and `.broker_token.json` (today's login; keep it private).
