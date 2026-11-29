#!/bin/sh
# Install the FinBot systemd units on the Muse VM (run as root).
#   deployment/muse/install.sh            # write env files + install units, enable + start ONLY the two tunnels
#   deployment/muse/install.sh --cutover  # additionally enable + start finbot-api and finbot-telegram
# Secrets: /etc/finbot/proxy.env is written from the current HTTPS_PROXY (never printed);
# /etc/finbot/muse.env holds DATABASE_URL (from .local/supabase-conn.txt, pointed at the local tunnel),
# RAG_REMOTE_URL / RAG_REMOTE_TOKEN and BACKGROUND_LOOPS. Re-run after the proxy credential changes.
# The tunnels' targets are not in the repository (it is public): /etc/finbot/tunnel-db.env takes the database host from
# .local/supabase-conn.txt, /etc/finbot/tunnel-mac.env the Mac's tailnet address from .local/mac-tailnet-target.txt (host:port, one line).
# Units installed before 2026-11-29 carried both inline: the first run after that keeps them from there.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
CONN="$ROOT/.local/supabase-conn.txt"
DATA="${FINBOT_DATA_DIR:-/home/hatch/finbot-data}"
umask 077
mkdir -p /etc/finbot "$DATA/config"
[ -n "${HTTPS_PROXY:-}" ] || { echo "HTTPS_PROXY is not set" >&2; exit 1; }
printf 'HTTPS_PROXY=%s\n' "$HTTPS_PROXY" > /etc/finbot/proxy.env
if [ ! -f /etc/finbot/muse.env ]; then
    DB=$(sed -n 's/^DATABASE_URL_DIRECT=//p' "$CONN" | sed -e 's#^postgresql://#postgresql+psycopg://#' -e 's#@db\.[^:/]*:5432#@127.0.0.1:15432#')
    [ -n "$DB" ] || { echo "DATABASE_URL_DIRECT not found in $CONN" >&2; exit 1; }
    {
        printf 'DATABASE_URL=%s\n' "$DB"
        printf 'RAG_ENABLED=true\nRAG_REMOTE_URL=http://127.0.0.1:18765\nRAG_REMOTE_TOKEN=CHANGE_ME\n'
        printf 'RAG_INDEXING_ENABLED=false\nBACKGROUND_LOOPS=true\n'
        printf 'FINBOT_NEWS_SOURCES_CONFIG=%s/config/news_sources.yaml\n' "$DATA"
        for k in TAVILY_API_KEY SEC_EDGAR_USER_AGENT FORECAST_DECISION_MODE LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST; do
            v=$(grep -E "^$k=" "$ROOT/.env" 2>/dev/null | head -n 1 | cut -d= -f2- || true)
            if [ -n "$v" ]; then printf '%s=%s\n' "$k" "$v"; fi
        done
    } > /etc/finbot/muse.env
    echo "wrote /etc/finbot/muse.env — set RAG_REMOTE_TOKEN to the same value as on the Mac"
fi
old_target() { sed -n 's/^Environment=.*TUNNEL_TARGET=\([^ ]*\).*/\1/p' "/etc/systemd/system/$1.service" 2>/dev/null | head -n 1; }
MAC_FILE="$ROOT/.local/mac-tailnet-target.txt"
DB_TARGET=""
if [ -f "$CONN" ]; then
    DB_HOST=$(sed -n 's/^DATABASE_URL_DIRECT=//p' "$CONN" | sed -n 's#.*@\([^:/]*\):5432.*#\1#p' | head -n 1)
    [ -z "$DB_HOST" ] || DB_TARGET="$DB_HOST:5432"
fi
[ -n "$DB_TARGET" ] || DB_TARGET=$(old_target finbot-tunnel-db)
if [ -n "$DB_TARGET" ]; then
    printf 'TUNNEL_TARGET=%s\nTUNNEL_PORT=15432\n' "$DB_TARGET" > /etc/finbot/tunnel-db.env
elif [ ! -f /etc/finbot/tunnel-db.env ]; then
    echo "the database host is not known: put DATABASE_URL_DIRECT in $CONN" >&2; exit 1
fi
if [ ! -f "$MAC_FILE" ]; then
    MAC_OLD=$(old_target finbot-tunnel-mac)
    [ -z "$MAC_OLD" ] || { mkdir -p "$ROOT/.local"; printf '%s\n' "$MAC_OLD" > "$MAC_FILE"; }
fi
if [ -f "$MAC_FILE" ]; then
    printf 'TUNNEL_TARGET=%s\nTUNNEL_PORT=18765\nTUNNEL_PROXY_PORT=3130\n' "$(head -n 1 "$MAC_FILE")" > /etc/finbot/tunnel-mac.env
elif [ ! -f /etc/finbot/tunnel-mac.env ]; then
    echo "WARNING: $MAC_FILE is missing (the Mac's tailnet host:port, one line): finbot-tunnel-mac will not start until it is there" >&2
fi
[ -f "$DATA/config/news_sources.yaml" ] || cp "$ROOT/config/news_sources.yaml" "$DATA/config/news_sources.yaml"
for u in finbot-tunnel-db finbot-tunnel-mac finbot-api finbot-telegram; do
    install -m 644 "$ROOT/deployment/muse/systemd/$u.service" "/etc/systemd/system/$u.service"
done
systemctl daemon-reload
systemctl enable --now finbot-tunnel-db
if [ -f /etc/finbot/tunnel-mac.env ]; then systemctl enable --now finbot-tunnel-mac; else systemctl enable finbot-tunnel-mac; fi
if [ "${1:-}" = "--cutover" ]; then
    systemctl enable --now finbot-api finbot-telegram
else
    echo "units installed; finbot-api and finbot-telegram NOT started (use --cutover at switch time)"
fi
