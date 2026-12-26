#!/usr/bin/env bash
# Installs or updates the bot on Ubuntu 22.04+ / Debian 12+.  Run: sudo bash server/install.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST=/opt/intraday-bot
ENV=/etc/intraday-bot.env

apt-get update -q
apt-get install -y -q python3 python3-numpy python3-pandas tzdata ca-certificates
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10+ is needed."; exit 1; }

id tradebot >/dev/null 2>&1 || useradd --system --home-dir "$DEST" --shell /usr/sbin/nologin tradebot
mkdir -p "$DEST"
cp "$SRC/intraday_bot.py" "$SRC/upstox_api.py" "$SRC/learner.py" "$SRC/invest.py" "$SRC/brain.py" "$SRC/direct.py" "$SRC/direct_stats.json" "$SRC/options_ai.py" "$SRC/options_model.json" "$SRC/recorder.py" "$SRC/collector.py" "$SRC/momentum.py" "$SRC/features5.py" "$SRC/brain_model.json" "$SRC/test_bot.py" "$DEST/"
[ -f "$DEST/config.json" ] || cp "$SRC/config.json" "$DEST/"      # keep your settings on update
chown -R tradebot:tradebot "$DEST"
[ -f "$ENV" ] || install -m 600 "$SRC/server/bot.env.example" "$ENV"
chmod 600 "$ENV"

cat > /usr/local/bin/tradebot <<'CMD'
#!/usr/bin/env bash
# Runs a bot command with the server's settings, e.g.  sudo tradebot check
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
set -a; . /etc/intraday-bot.env; set +a
cd /opt/intraday-bot && exec setpriv --reuid=tradebot --regid=tradebot --clear-groups \
  python3 intraday_bot.py "$@"
CMD
chmod 755 /usr/local/bin/tradebot

echo "Running the safety tests..."
(cd "$DEST" && setpriv --reuid=tradebot --regid=tradebot --clear-groups python3 -m unittest test_bot)

cp "$SRC/server/intraday-bot.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable intraday-bot
if grep -q '^TELEGRAM_TOKEN=.' "$ENV"; then
  systemctl restart intraday-bot
  echo "Bot restarted."
else
  echo "Installed. Next: sudo nano $ENV   then: sudo systemctl restart intraday-bot"
fi
