#!/bin/bash
# End to end check of the stream cache against the test server root, with
# the installed programs:
#
#   1. a query finds no cache blocks, is answered by the reader, and leaves
#      a build request on the work queue
#   2. dasflex_workd builds the blocks
#   3. the same query is now answered from the cache, with the same records
#
# for a das3 source (Examples/Chirp) and a das2 source (Examples/Spectra).
# Then: nothing is built for times after now, blocks are built again when
# asked, a request is read the same with a preset and with its keys
# written out, bad requests are refused with a reason, the daemon tells
# which keys a source takes, importing a source again removes its waiting
# requests, and a daemon that is stopped part way gives its request back
# and the next run finishes it.
#
# Needs a redis server, the one named by WORK_QUEUE_CONN in the test
# server's config.  Without one this prints SKIP and exits 0 on purpose: a
# build on a machine with no redis is not a broken build.
#
# Run from the project root:   test/cache_test.sh

cd "$(dirname "$0")/.." || exit 1

ROOT=$PWD/test_srv
CONF=$ROOT/etc/dasflex.conf
BIN=$ROOT/bin
OUT=$PWD/test_data/cache_test

if [ ! -f "$CONF" ]; then
	echo "cache_test: FAIL ($CONF missing, run 'make test_srv' first)"
	exit 1
fi

# The redis the server root is set up for, not one written in here
SCONN=$(sed -n 's/^[ \t]*WORK_QUEUE_CONN[ \t]*=[ \t]*//p' "$CONF" \
	| tr -d '"' | head -1)
SCONN=${SCONN:-localhost:6379:0}
QUEUE="$BIN/dasflex_queue -d $SCONN"

if ! $QUEUE active > /dev/null 2>&1 ; then
	echo "cache_test: SKIP (no redis server at $SCONN)"
	exit 0
fi

CACHE=$(sed -n 's/^[ \t]*CACHE_ROOT[ \t]*=[ \t]*//p' "$CONF" | tr -d '"' | head -1)
if [ -z "$CACHE" ]; then
	echo "cache_test: FAIL (no CACHE_ROOT in $CONF)"
	exit 1
fi

# Start from an empty cache for the two sources used here, or the first
# query of a second run would be a hit.  Only these two directories, by
# name, under the test server's own cache.
for SRC in chirp spectra ; do
	D="$CACHE/data/examples/$SRC"
	if [ -d "$D" ]; then rm -r "$D" ; fi
	# ... and with nothing waiting for them.  A development server that
	# shares this queue may have left requests behind when no daemon ran.
	$QUEUE flush examples/$SRC > /dev/null 2>&1
done
mkdir -p "$OUT"

nFail=0
check(){   # check LABEL GOT EXPECTED
	if [ "$2" = "$3" ]; then
		echo "   ok    $1"
	else
		echo "   FAIL  $1: got '$2', expected '$3'"
		nFail=$((nFail+1))
	fi
}

# query NAME PATH KEY=VAL...   Reply body in $OUT/NAME, server log in NAME.log
#
# The server writes its activity log to standard error if it has no log
# directory and to files in LOG_PATH if it has one.  Both are collected,
# the second by taking the lines the query added.
LOGDIR=$(sed -n 's/^[ \t]*LOG_PATH[ \t]*=[ \t]*//p' "$CONF" | tr -d '"' | head -1)
logLines(){ cat "$LOGDIR"/*.log 2>/dev/null | wc -l ; }
query(){
	local NAME=$1; shift
	local nBefore=$(logLines)
	./test/cgi_main.sh "$@" > "$OUT/$NAME" 2> "$OUT/$NAME.log"
	cat "$LOGDIR"/*.log 2>/dev/null | tail -n +$((nBefore+1)) >> "$OUT/$NAME.log"
	"$BIN/python" test/cut_http_hdrs.py "$OUT/$NAME"
}
cacheLine(){ grep -o "CACHE: \(hit\|miss\|not used\)[^,]*" "$OUT/$1.log" | tail -1 ; }
# -l debug: the log is only read when a check fails, and then all of it
# is wanted
workd(){ "$BIN/dasflex_workd" -c "$CONF" -l debug "$@" 2>> "$OUT/workd.log" ; }
: > "$OUT/workd.log"

# How many block files of one source match a name pattern
nBlocks(){ find "$CACHE/data/examples/$1" -name "$2" 2>/dev/null | wc -l ; }

# The time tag and values of every record of one dataset, as text, so that
# a reply from the cache can be compared with one from the reader.
records3(){ "$BIN/das3_text" -c < "$OUT/$1" 2>/dev/null | grep -a "^|Pd|$2|" | cut -d'|' -f5 ; }
records2(){ "$BIN/das2_ascii" -s 3 < "$OUT/$1" 2>/dev/null | grep -a '^:' | cut -c5- ; }

echo "--- das3 source, one minute averages over two days ---"
Q3="read.time.min=2026-01-01 read.time.max=2026-01-03 bin.time.max=60"
query chirp_live.d3b /source/examples/chirp/flex $Q3
check "first query is a cache miss" "$(cacheLine chirp_live.d3b)" "CACHE: miss"
check "a build request is waiting" "$($QUEUE active | grep -c 'examples/chirp, 60 s')" 1

workd -w 2 --drain
check "the daemon ended normally" $? 0
check "two daily blocks were built" \
	"$(nBlocks chirp '*_bin-60s.d3b')" 2
for BLK in $(find "$CACHE/data/examples/chirp" -name '*_bin-60s.d3b' 2>/dev/null) ; do
	"$BIN/das_verify" "$BLK" > /dev/null 2>&1
	check "block $(basename $BLK) is a valid stream" $? 0
done

query chirp_hit.d3b /source/examples/chirp/flex $Q3
check "second query is a cache hit" "$(cacheLine chirp_hit.d3b)" "CACHE: hit"
"$BIN/das_verify" "$OUT/chirp_hit.d3b" > /dev/null 2>&1
check "the reply from the cache is a valid stream" $? 0
check "spectra from the cache match the reader" \
	"$(records3 chirp_hit.d3b 1 | md5sum)" "$(records3 chirp_live.d3b 1 | md5sum)"
check "second dataset from the cache matches the reader" \
	"$(records3 chirp_hit.d3b 2 | md5sum)" "$(records3 chirp_live.d3b 2 | md5sum)"
check "2880 one minute records" "$(records3 chirp_hit.d3b 1 | wc -l)" 2880

echo "--- converters run after the cache ---"
query chirp_hit.d3t /source/examples/chirp/flex $Q3 format.serial=text
check "text: cache hit" "$(cacheLine chirp_hit.d3t)" "CACHE: hit"
check "text: starts as a das3 stream" "$(head -c 4 "$OUT/chirp_hit.d3t")" "|Sx|"
query chirp_hit.csv /source/examples/chirp/flex $Q3 format.type=csv
check "csv: cache hit" "$(cacheLine chirp_hit.csv)" "CACHE: hit"
check "csv: has the data rows" "$(grep -c '^1;"data"\|^2026-' "$OUT/chirp_hit.csv" | awk '{print ($1 > 2000)}')" 1

echo "--- nothing is built after now ---"
QF="read.time.min=2900-01-01 read.time.max=2900-01-03 bin.time.max=60"
query chirp_future.d3b /source/examples/chirp/flex $QF
check "a query for the year 2900 leaves the cache alone" \
	"$(cacheLine chirp_future.d3b)" "CACHE: not used"
check "and queues nothing" "$($QUEUE active)" "nothing queued or running"
TASK=$($QUEUE push examples/chirp 2900-01-01 2900-01-04 \
	'60 s' 2>/dev/null | awk '{print $2}')
workd -w 1 --drain
check "the same range pushed by hand ends as done" \
	"$($QUEUE status $TASK | head -1 | awk '{print $3}')" "done"
check "with every block skipped" \
	"$($QUEUE status $TASK | grep -c '0 of 3 completed (3 skipped, 0 failed)')" 1
check "and says why" "$($QUEUE status $TASK | grep -c 'outside the valid range')" 1
check "no block files for 2900" "$(nBlocks chirp '2900-*')" 0

echo "--- blocks that exist are built again on request ---"
BLK=$(find "$CACHE/data/examples/chirp" -name '2026-01-01_bin-60s.d3b' 2>/dev/null)
tBefore=$(stat -c %Y "$BLK")
sleep 1.1   # block time stamps are compared to the second below
TASK=$($QUEUE push examples/chirp 2026-01-01 2026-01-03 \
	'60 s' 2>/dev/null | awk '{print $2}')
workd -w 1 --drain
check "without -f both are skipped" \
	"$($QUEUE status $TASK | grep -c '0 of 2 completed (2 skipped, 0 failed)')" 1
# The push above took its output format keys from the default preset,
# flex.  This one names no preset and writes them out, as the web server
# does.  It has to arrive at the very same block files.
TASK=$($QUEUE push -f -p none examples/chirp 2026-01-01 2026-01-03 \
	'60 s' format.type=das format.version=3 2>/dev/null | awk '{print $2}')
workd -w 1 --drain
check "with -f, and the keys written out, both are built" \
	"$($QUEUE status $TASK | grep -c '2 of 2 completed (0 skipped, 0 failed)')" 1
check "the block file is newer" "$([ $(stat -c %Y "$BLK") -gt $tBefore ] && echo yes)" "yes"
check "and there are still two of them" "$(nBlocks chirp '*_bin-60s.d3b')" 2
check "the task record shows the keys" \
	"$($QUEUE status $TASK | grep -c 'keys  *format.type=das format.version=3')" 1

echo "--- a test push queues nothing ---"
$QUEUE push -t -n examples/chirp 2026-01-01 2026-01-03 '60 s' read.opts=x \
	> "$OUT/push_test.txt" 2>&1
check "push -t ends normally" $? 0
check "it prints the request" "$(grep -c '"read.opts": "x"' "$OUT/push_test.txt")" 1
check "with the default preset" "$(grep -c '"preset": "flex"' "$OUT/push_test.txt")" 1
check "and nothing is waiting" "$($QUEUE active)" "nothing queued or running"

echo "--- requests that can not be carried out say why ---"
$QUEUE push examples/chirp 2026-01-01 2026-01-03 '60 s' \
	read.time.min=2025-01-01 > "$OUT/push_range.txt" 2>&1
check "the range given as a key is refused at the door" $? 1
check "with the key named" "$(grep -c "read.time.min" "$OUT/push_range.txt")" 1

TASK=$($QUEUE push -p none examples/chirp 2026-01-01 2026-01-03 \
	'60 s' 2>/dev/null | awk '{print $2}')
workd -w 1 --drain
check "no preset and no format keys: the task fails" \
	"$($QUEUE status $TASK | head -1 | awk '{print $3}')" "failed"
check "and says what to add" \
	"$($QUEUE status $TASK | grep -c 'Add format.type=das format.version=3')" 1

TASK=$($QUEUE push -p flux examples/chirp 2026-01-01 2026-01-03 \
	'60 s' 2>/dev/null | awk '{print $2}')
workd -w 1 --drain
check "a preset the source does not have: the task fails" \
	"$($QUEUE status $TASK | head -1 | awk '{print $3}')" "failed"
check "and lists the ones it has" \
	"$($QUEUE status $TASK | grep -c "no preset 'flux', it has: flex")" 1
check "both are on the failed list, with the request at -l debug" \
	"$($QUEUE failed -l debug | grep -c '"source":"examples/chirp"' | awk '{print ($1 >= 2)}')" 1

echo "--- the daemon tells which keys a source takes ---"
$QUEUE keys examples/spectra > "$OUT/keys_nodaemon.txt" 2>&1
check "with no daemon running the question is not asked" $? 3
check "and the reason is given" "$(grep -c 'dasflex_workd' "$OUT/keys_nodaemon.txt" | awk '{print ($1 >= 1)}')" 1
check "nothing was left on the queue" "$($QUEUE active)" "nothing queued or running"

"$BIN/dasflex_workd" -c "$CONF" -w 1 2>> "$OUT/workd.log" &
PID=$!
for i in $(seq 1 50); do
	$QUEUE workers > /dev/null 2>&1 && break
	sleep 0.2
done
$QUEUE keys examples/spectra > "$OUT/keys.txt" 2>&1
check "with a daemon running it is answered" $? 0
check "the range keys are there" \
	"$(grep -c 'read.time.min .*set from BEGIN\|read.time.max .*set from END' "$OUT/keys.txt")" 2
check "the resolution key is there" "$(grep -c 'bin.time.max .*set from RES' "$OUT/keys.txt")" 1
check "the reader's options key is there" "$(grep -c '^ *read.opts ' "$OUT/keys.txt")" 1
check "the cache levels are listed" "$(grep -c '^ *250 ms$\|^ *1 s$' "$OUT/keys.txt")" 2
check "the presets are listed" \
	"$(grep -c '^ *das2 .*format.version=2\|^ *flex .*format.version=2' "$OUT/keys.txt")" 2
$QUEUE keys examples/nosuch > "$OUT/keys_nosuch.txt" 2>&1
check "a source that does not exist is said to be missing" \
	"$(grep -c 'nosuch' "$OUT/keys_nosuch.txt" | awk '{print ($1 >= 1)}')" 1
kill -TERM $PID
wait $PID
check "the daemon ended normally on SIGTERM" $? 0
sed 's/^/   /' "$OUT/keys.txt"

echo "--- das2 source through the das2 query form ---"
Q2="server=dataset dataset=Examples/Spectra start_time=1979-03-01T12:26:11 end_time=1979-03-01T12:29:24 resolution=1"
query spectra_live.d2s "" $Q2
check "first query is a cache miss" "$(cacheLine spectra_live.d2s)" "CACHE: miss"
workd -w 1 --drain
query spectra_hit.d2s "" $Q2
check "second query is a cache hit" "$(cacheLine spectra_hit.d2s)" "CACHE: hit"
check "records from the cache match the reader" \
	"$(records2 spectra_hit.d2s | md5sum)" "$(records2 spectra_live.d2s | md5sum)"

echo "--- importing a source again removes its waiting requests ---"
TASK=$($QUEUE push examples/chirp 2026-02-01 2026-03-01 \
	'600 s' -n 2>/dev/null | awk '{print $2}')
check "pushed by hand" "$($QUEUE status $TASK | head -1 | awk '{print $3}')" "queued"
"$BIN/dasflex_import" -I -c "$CONF" "$ROOT/dsdf/Examples/Chirp.dsdf" > "$OUT/import.log" 2>&1
check "the import ran" $? 0
check "its task is marked flushed" "$($QUEUE status $TASK | head -1 | awk '{print $3}')" "flushed"
check "nothing is left waiting" "$($QUEUE active | grep -c 'examples/chirp')" 0

echo "--- a daemon stopped part way gives its request back ---"
TASK=$($QUEUE push examples/chirp 2026-03-01 2026-03-06 \
	intrinsic 2>/dev/null | awk '{print $2}')
"$BIN/dasflex_workd" -c "$CONF" -w 1 2>> "$OUT/workd.log" &
PID=$!
# wait until it has built a few of the 120 hourly blocks
for i in $(seq 1 100); do
	[ "$(nBlocks chirp '2026-03-*_intrinsic.d3b')" -ge 5 ] && break
	sleep 0.2
done
kill -TERM $PID
wait $PID
check "the daemon ended normally on SIGTERM" $? 0
nPart=$(nBlocks chirp '2026-03-*_intrinsic.d3b')
check "it had built some blocks, not all" "$([ $nPart -ge 5 ] && [ $nPart -lt 120 ] && echo yes)" "yes"
check "the task is waiting again" "$($QUEUE status $TASK | head -1 | awk '{print $3}')" "queued"
check "no temporary files were left" "$(nBlocks chirp '*.tmp')" 0

workd -w 2 --drain
check "the next run finished it" "$($QUEUE status $TASK | head -1 | awk '{print $3}')" "done"
check "all 120 blocks are there" \
	"$(nBlocks chirp '2026-03-*_intrinsic.d3b')" 120
$QUEUE status $TASK | sed 's/^/   /'

echo "--- the queue is clean ---"
check "nothing queued or running" "$($QUEUE active)" "nothing queued or running"
$QUEUE failed | sed 's/^/   /'

if [ $nFail -ne 0 ]; then
	echo "cache_test: FAIL ($nFail checks, replies and logs are in $OUT)"
	exit 1
fi
echo "cache_test: PASS"
