#!/bin/bash
# Run a command where PRODUCTION is out of reach (CC27, 2026-11-09): the pure and guarded test files at night and in
# affected_tests.py --run. A file the classifier misses then fails harmlessly instead of booting production
# (11-07 B4: with the vault, any create_app on this box is production).
#
#   network   new namespace, only `lo` (up, checked, empty): prod Postgres/Redis on 127.0.0.1 and the internet are gone
#   sockets   tmpfs over /var/run/postgresql (and /run/postgresql): the prod Postgres UNIX socket is gone
#   secrets   tmpfs over /etc/neurogenserver (vault key); /dev/null over the live tree's modules/.env;
#             DATABASE_URL, REDIS_URL, VAULT_KEY_PATH, VAULT_FILE_PATH, CELERY_BROKER_URL unset
#
# Lighter than run_sandboxed_tests.sh (no throwaway Postgres, no overlay): for files that need no database.
#
#   nightly_jail.sh -- CMD ARGS...      run CMD inside
#   nightly_jail.sh --selfcheck         prove the isolation (exit 0 = isolated), run nothing else
set -euo pipefail
LIVE=/opt/neurogenserver

if [[ ${1:-} == --inner ]]; then
    shift
    # Full path: the 21:00 cron runs with PATH=/usr/bin:/bin, where `ip` (/usr/sbin) is missing; lo then stayed
    # down and every 127.0.0.1 test listener failed with Errno 101 (night 11-10, NF20261110ab #1014).
    /usr/sbin/ip link set lo up || { echo "nightly_jail.sh: could not bring lo up" >&2; exit 3; }
    mount -t tmpfs -o size=1m,mode=700 tmpfs /etc/neurogenserver
    for d in /var/run/postgresql /run/postgresql; do
        [[ -d $d ]] && mount -t tmpfs -o size=1m tmpfs "$d" 2>/dev/null || true
    done
    [[ -e $LIVE/modules/.env ]] && mount --bind /dev/null "$LIVE/modules/.env"
    unset DATABASE_URL REDIS_URL VAULT_KEY_PATH VAULT_FILE_PATH CELERY_BROKER_URL CELERY_RESULT_BACKEND SQLALCHEMY_DATABASE_URI
    # No network in here: tiktoken (AG2 token counts) reads its encodings from a cache filled outside (nightly.py
    # warm_tiktoken); its default, $TMPDIR/data-gym-cache, is empty under the night's TMPDIR (NF20261110e, #991).
    export TIKTOKEN_CACHE_DIR=${TIKTOKEN_CACHE_DIR:-/var/lib/neurogen-test/tiktoken-cache}
    if [[ ${1:-} == --selfcheck ]]; then
        ok=1
        say() { echo "jail: $*"; }
        # informational: a cold cache fails only the AG2 token-count tests, not the isolation
        if [[ -n $(ls -A "$TIKTOKEN_CACHE_DIR" 2>/dev/null) ]]; then say "✓ tiktoken cache $TIKTOKEN_CACHE_DIR"
        else say "! tiktoken cache $TIKTOKEN_CACHE_DIR empty (AG2 token-count tests will fail)"; fi
        if [[ -e /etc/neurogenserver/vault.key ]]; then say "✗ vault key visible"; ok=0; else say "✓ vault key hidden"; fi
        if [[ -S /var/run/postgresql/.s.PGSQL.5432 ]]; then say "✗ prod Postgres socket visible"; ok=0; else say "✓ no Postgres socket"; fi
        for port in 5432 6379; do
            if timeout 3 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port" 2>/dev/null; then say "✗ 127.0.0.1:$port reachable"; ok=0
            else say "✓ 127.0.0.1:$port refused"; fi
        done
        if /usr/bin/python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1); socket.create_connection(s.getsockname(), timeout=3)' 2>/dev/null
        then say "✓ loopback up"; else say "✗ loopback down (127.0.0.1 test listeners would fail)"; ok=0; fi
        if timeout 3 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443' 2>/dev/null; then say "✗ internet reachable"; ok=0; else say "✓ no internet"; fi
        if [[ -s $LIVE/modules/.env ]]; then say "✗ live modules/.env readable"; ok=0; else say "✓ live modules/.env empty"; fi
        [[ $ok -eq 1 ]] && { say "SELFCHECK OK"; exit 0; }
        say "SELFCHECK FAIL"; exit 1
    fi
    [[ ${1:-} == -- ]] && shift
    exec "$@"
fi

[[ $EUID -eq 0 ]] || { echo "nightly_jail.sh: run as root (namespaces)"; exit 2; }
[[ $# -gt 0 ]] || { sed -n '2,16p' "$0"; exit 2; }
exec unshare --net --mount --propagation private bash "$0" --inner "$@"
