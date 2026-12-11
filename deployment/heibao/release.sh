#!/usr/bin/env bash
# Release a merged commit to the heibao box by archive-swap, in one command (docs/finbot-humanlike-plan-2026-11-28, section 8 item 2).
#
#   deployment/heibao/release.sh [<git ref>] [--force-busy]     # default origin/main; run from a checkout of this repository
#
# What it does, in order, stopping at the first failure:
#   0. no chat turn may be working (scripts/running_turns.py): it waits up to WAIT_MINUTES (20) for them to finish, then gives up
#      and changes nothing, unless --force-busy (11-29: a release cut a 14-minute research turn in the middle);
#   1. the ref must be on origin/main (only merged code is released) and the box must answer;
#   2. back up the database (/opt/finbot/bin/finbot-db-backup.sh with /opt/finbot/backup.env);
#   3. upload `git archive <ref>` to /opt/finbot/incoming-<sha>.tar.gz and unpack it into /opt/finbot/src-new;
#   4. stop telegram, wechat, sentinel and the API; move src to the next free src-oldNNN; move src-new to src; carry .env and data/ over;
#   5. start the API and wait for /health (3 minutes).  If it does not come up, put the old tree back, start everything again and exit 1;
#   6. start the other three and print each service's state;
#   7. keep the newest KEEP_OLD (3) previous trees for a manual rollback and remove older src-oldNNN; the uploaded archive is
#      removed once unpacked (12-11: 17 old trees and 17 archives had piled up, about 660 MB).
# It never touches boot settings, mounts, the network or Tailscale.  Stopping is by service name (systemctl), never pkill.
set -euo pipefail

FORCE_BUSY=0
ARGS=()
for arg in "$@"; do
  if [ "$arg" = "--force-busy" ]; then FORCE_BUSY=1; else ARGS+=("$arg"); fi
done
REF="${ARGS[0]:-origin/main}"
HOST="${HEIBAO_HOST:-heibao-ts}"
WAIT_MINUTES="${WAIT_MINUTES:-20}"
KEEP_OLD="${KEEP_OLD:-3}"
case "$KEEP_OLD" in ''|*[!0-9]*) echo "release: KEEP_OLD must be a whole number of at least 1" >&2; exit 1 ;; esac
[ "$KEEP_OLD" -ge 1 ] || { echo "release: KEEP_OLD must be a whole number of at least 1" >&2; exit 1; }   # also 00, 000
ROOT=/opt/finbot
OTHERS="finbot-telegram finbot-wechat finbot-sentinel"

git fetch -q origin
SHA="$(git rev-parse --short "$REF")"
git merge-base --is-ancestor "$SHA" origin/main || { echo "release: $SHA is not on origin/main" >&2; exit 1; }
ssh -n -o ConnectTimeout=10 "$HOST" true || { echo "release: $HOST does not answer" >&2; exit 1; }
echo "release: $SHA to $HOST"

# Nobody's turn is cut: wait for the working ones (read from the live database by the live code), or stop here.
# This checkout's scripts/running_turns.py is sent on stdin (the live tree may not have it yet) and runs with the live code and database.
busy() { ssh "$HOST" "cd $ROOT/src && sudo bash -c 'set -a; . $ROOT/src/.env; set +a; PYTHONPATH=$ROOT/src timeout 60 $ROOT/venv/bin/python -'" \
           < "$(git rev-parse --show-toplevel)/scripts/running_turns.py" 2>/dev/null | head -1; }
if [ "$FORCE_BUSY" = 1 ]; then
  echo "release: --force-busy: not waiting for working turns"
else
  waited=0
  while :; do
    n="$(busy || true)"
    case "$n" in ''|*[!0-9]*) echo "release: cannot tell whether a turn is working (running_turns said: ${n:-nothing}); nothing was changed" >&2; exit 1 ;; esac
    [ "$n" -eq 0 ] && break
    if [ "$waited" -ge $((WAIT_MINUTES * 60)) ]; then
      echo "release: $n turn(s) still working after $WAIT_MINUTES minutes; nothing was changed (--force-busy to release anyway)" >&2; exit 1
    fi
    echo "release: $n turn(s) working; waiting (${waited}s so far)"
    sleep 15; waited=$((waited + 15))
  done
fi

# The backup must succeed and be fresh (written in the last 15 minutes): a failed one stops the release before anything is touched.
ssh -n "$HOST" "sudo bash -o pipefail -c 'set -a; . $ROOT/backup.env; set +a; $ROOT/bin/finbot-db-backup.sh > /tmp/finbot-release-backup.log 2>&1' || { tail -3 /tmp/finbot-release-backup.log; exit 1; }" \
  || { echo "release: the backup failed; nothing was changed" >&2; exit 1; }
BACKUP="$(ssh -n "$HOST" "find $ROOT/backups/db -maxdepth 1 -name 'finbot-*.dump' -mmin -15 -printf '%T@ %f\n' | sort -n | tail -1 | cut -d' ' -f2")"
[ -n "$BACKUP" ] || { echo "release: no fresh backup found; nothing was changed" >&2; exit 1; }
echo "release: backup $BACKUP"

git archive --format=tar.gz "$SHA" | ssh "$HOST" "sudo tee $ROOT/incoming-$SHA.tar.gz >/dev/null && sudo rm -rf $ROOT/src-new && sudo mkdir $ROOT/src-new && sudo tar -xzf $ROOT/incoming-$SHA.tar.gz -C $ROOT/src-new && test -f $ROOT/src-new/app/main.py && sudo rm -f $ROOT/incoming-$SHA.tar.gz"

# shellcheck disable=SC2087  # the remote script is meant to expand there
ssh "$HOST" "sudo bash -s" <<REMOTE
set -u
cd $ROOT
last=\$(ls -d src-old* 2>/dev/null | sed 's/src-old//' | grep -E '^[0-9]+$' | sort -n | tail -1)
OLD=src-old\$(( \${last:-0} + 1 ))
health() { for i in \$(seq 1 60); do c=\$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/health || true); [ "\$c" = "200" ] && return 0; sleep 3; done; return 1; }
back() {      # put the old tree back and start everything again
  systemctl stop finbot-api || true
  [ -d src ] && mv src src-failed-$SHA
  mv \$OLD src
  systemctl start finbot-api || true
  health && echo "release: the old tree is serving again" || echo "release: the old tree did not come up either"
  systemctl start $OTHERS || true
  exit 1
}
systemctl stop $OTHERS finbot-api || true
mv src \$OLD || { echo "release: could not move src aside"; systemctl start finbot-api $OTHERS || true; exit 1; }
if ! { mv src-new src && cp -a \$OLD/.env src/.env && rsync -a \$OLD/data/ src/data/; }; then
  echo "release: the swap failed; putting \$OLD back"
  back
fi
systemctl start finbot-api || true
if ! health; then
  echo "release: the API did not come up; putting \$OLD back"
  back
fi
systemctl start $OTHERS || true
sleep 6
for s in finbot-api $OTHERS finbot-rag-slim; do echo "\$s \$(systemctl is-active \$s)"; done
echo "release: $SHA is live; the previous tree is $ROOT/\$OLD"
for n in \$(ls -d src-old* 2>/dev/null | sed 's/src-old//' | grep -E '^[0-9]+$' | sort -n | head -n -$KEEP_OLD); do
  rm -rf "src-old\$n" && echo "release: removed src-old\$n (keeping the newest $KEEP_OLD)" || echo "release: could not remove src-old\$n"
done
true   # the release is live by now; a tree that could not be removed must not turn it into a failure
REMOTE
