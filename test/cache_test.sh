#!/bin/bash
# End-to-end spot check of the cache pipeline against the test server
# root: push a semantic task for the builtin spectra example through
# dasflex_queue, drain it with the cache worker, then das_verify the
# block that lands on disk.
#
# Needs a reachable redis broker.  When there is none this script
# prints SKIP and exits 0 on purpose: offline builds must stay green,
# only a broken pipeline may turn the target red.

cd "$(dirname "$0")/.." || exit 1

CONF=test_srv/etc/dasflex.conf
QUEUE=test_srv/bin/dasflex_queue
PY=test_srv/bin/python

if [ ! -f "$CONF" ]; then
	echo "cache_test: FAIL ($CONF missing, run 'make test_srv' first)"
	exit 1
fi

# The broker the server root is configured for, not a hardcoded one
SCONN=$(sed -n 's/^[ \t]*WORK_QUEUE_CONN[ \t]*=[ \t]*//p' "$CONF" \
	| tr -d '"' | head -1)
SCONN=${SCONN:-localhost:6379:0}

if ! "$QUEUE" --conn "$SCONN" active > /dev/null 2>&1 ; then
	echo "cache_test: SKIP (no redis broker at $SCONN)"
	exit 0
fi

set -e

echo "--- push a cache task (builtin spectra example, 1 s daily set) ---"
"$QUEUE" --conn "$SCONN" push --source examples/spectra \
	--min 1979-03-01T12:00:00 --max 1979-03-01T13:00:00 \
	--res '1 s' --convention das2

echo "--- drain the queue with the cache worker ---"
"$PY" -m dasflex.tasks.cachetask -c "$CONF" --drain

echo "--- verify the newest block ---"
BLK=$(find test_srv/cache/data/examples/spectra -name '*.d2s' \
	-newermt '-10 minutes' 2>/dev/null | head -1)
if [ -z "$BLK" ]; then
	echo "cache_test: FAIL (worker drained but no fresh block on disk)"
	exit 1
fi
test_srv/bin/das_verify "$BLK"

echo "--- task record must say done ---"
LAST=$("$QUEUE" --conn "$SCONN" recent | head -1 | awk '{print $1}')
"$QUEUE" --conn "$SCONN" status "$LAST"

echo "cache_test: PASS ($BLK)"
