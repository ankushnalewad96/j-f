# Intraday bot for NSE stocks (Zerodha Kite)

Runs unattended from login to square-off. Keep all files in one folder. Needs Python 3.10+.

## Try it now (no account needed)

    python intraday_bot.py demo

Demo prices are made up and have trends built in. A demo profit means nothing.

## What it does

1. Watches the stocks in `config.json` and marks the 9:15-9:30 high and low.
2. Buys when a 5-minute candle closes above that high, above VWAP, with normal or better volume. Shorts on the mirror image.
3. Sizes the trade so a stop-out costs at most 0.5% of capital, and places a stop-loss at the exchange.
4. Books half at 1.5R and moves the stop to the entry price. The rest trails, with a final target at 3R. (1R = distance from entry to first stop.)
5. Closes everything at 15:10.

Limits: 3 open positions, 5 trades a day, one try per stock, and everything is closed when the day's loss reaches 1.5% of capital. Change any of these in `config.json`.

## Set up Zerodha

1. Create an app at developers.kite.trade. You need a plan that includes live and historical data.
2. For live orders, register your static IP in your developer profile there. Home connections usually change IP, so most people use a small cloud server in Mumbai.
3. Install and set your keys. Never put them in a file you share or in a chat.

       pip install -U kiteconnect
       export KITE_API_KEY=...
       export KITE_API_SECRET=...

4. Optional phone alerts: also set `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.

## Go in this order

    python intraday_bot.py login               # every trading morning
    python intraday_bot.py fetch --days 180    # real price history
    python intraday_bot.py backtest            # result after charges
    python intraday_bot.py paper               # live prices, simulated orders
    python intraday_bot.py live                # real money

Start before 9:15. Go live only if the backtest and at least 4 weeks of paper trading are both profitable after charges, and then start with the smallest `capital` that still trades.

## Stop it

Create a file named `STOP` in the folder, or press Ctrl+C. Both close all positions and end the session. Delete `STOP` before the next run.

## Know this before going live

- Stops can fail. In a gap, a fast move or a stock locked at its circuit limit, the loss can be larger than planned.
- If the server or internet dies, the stop-loss stays at the exchange, but targets, trailing and the 15:10 exit do not run. Restart the bot, or close in the Kite app.
- If you get an "URGENT" message, the bot could not confirm an order and has stopped touching that position. Check Kite at once.
- Do not trade the same stocks by hand (MIS) while it runs. It refuses to start if its positions and Kite's differ.
- Run one copy only.
- The charge rates in `config.json` can change. Compare them with your broker's current list.

## Files it writes

`trades_paper.csv`, `trades_live.csv`, `bot.log`, `state_*.json` (lets it resume after a restart) and `.kite_token.json` (today's login; keep it private).

`python -m unittest test_bot` runs the tests against a fake broker.
