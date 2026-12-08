# Getting started with dasFlex

For the person who looks after a dasFlex server.  It picks up where the
[README](../README.md) leaves off: the software is installed, a server root
was made with `dasflex_mkroot`, and Apache answers at your server's address
with the example data sources.

Paths below assume the server root is `/var/www/dasflex`.  Use your own.

## 1. The configuration file

Everything a server knows about itself is in one file:

```
/var/www/dasflex/etc/dasflex.conf
```

It is plain `KEY = value` text and each setting is explained in comments
beside it.  The command line programs find it through an environment
variable, so set that first in any shell you work in:

```bash
export DASFLEX_CONFIG=/var/www/dasflex/etc/dasflex.conf
```

Settings worth changing on day one:

| Setting | What it is |
|---------|------------|
| `SITE_TITLE` | Your organization's name, shown on every page |
| `SERVER_URL` | The public address of the server.  It is written into the catalog, so set it before adding data sources |
| `CONTACT_EMAIL` | Who visitors should write to |
| `SAMPLE_SOURCE` | A data source anyone may read, as a path in this server's catalog.  The code samples on the front page plot it |
| `SAMPLE_DSDF`, `SAMPLE_START`, `SAMPLE_END` | The same sample for das2 clients such as Autoplot |
| `SERVER_URI` | Only once the server is linked into a das catalog: the catalog name of its top level, for example `tag:das2.org,2012:site:/mysite`.  The front page samples then use catalog names instead of the server's address |
| `SITE_BANNER` | Optional.  An image or `.html` file in the static directory, shown at the top of the front page |

Also replace `static/logo.png` with your own logo.  To change colors, copy
`static/dasflex.css` to a new name, edit the first block of the copy, and
name the copy in `STYLE_SHEET`.

## 2. Data sources are programs

dasFlex does not read data files.  It runs a program you supply, a
*reader*, and sends on what the reader writes.  A reader:

* takes a begin time and an end time on its command line,
* writes a das stream to standard output,
* writes anything it has to say to standard error.

It can be in any language, and it can be a shell pipeline.  The readers in
`/var/www/dasflex/examples` are short python programs meant for copying.

## 3. Describe the source in a DSDF file

A DSDF (data source definition file) is a few lines of `key = 'value'`
text that tell the server how to run the reader and what to say about the
data:

```
description = 'Electric field spectra from the wave receiver'
localId     = 'MyMission/Waves/Spectra'

reader      = '/var/www/dasflex/bin/waves_rdr'
reducer     = 'das2_bin_avgsec'
das2Stream  = 1

techContact = 'Your Name <you@your.place>'
exampleRange_00 = '2024-01-01 to 2024-01-02 UTC'
```

`localId` places the source in the tree visitors browse, here under
MyMission, then Waves.  `exampleRange_00` must be a range that returns
data; client programs use it as their first query.  An example can have
a label and ask for another output format:

```
exampleRange_01  = '2024-01-01 to 2024-01-02 | One day as a CDF file'
exampleFormat_01 = 'cdf'
```

The DSDF files in the examples directory show the other keys.

### Which kind of stream the reader writes

Say which with one line:

```
das2Stream = 1      # the reader writes a das2 stream  (.d2s)
das3Stream = 1      # the reader writes a das3 stream  (.d3b)
```

Both kinds get the same treatment: reduced resolution on request, text,
CSV and CDF downloads, and caching.  The server picks the das3 or the das2
averaging program to match, so `reducer` only needs to be given if you want
a different one.  A das2 stream is not turned into a das3 stream for you;
das3 can say much more about the data than das2 can, and filling that in
well takes a person who knows the data.

`Examples/Chirp` is a complete das3 source to copy from, `Examples/Spectra`
a das2 one.

A third kind is older than both.  A das1 reader writes records of
big-endian floats and nothing else, the description of them is in its
DSDF (`form`, `items`, `label(N)`, `y_coordinate` and so on).  A DSDF with
a `reader` and neither of the lines above (nor `qstream = 1`) is taken to be
one of these.
The server runs it through `das2_from_das1`, which makes a das2 stream of
the output, and treats the result as a das2 source.  `Examples/Das1` is
one, with comments.

### Keeping data on disk: cache levels

A reader that takes a while, or a query for a year of one minute averages,
need not be run every time.  Each `cacheLevel` line asks the server to keep
the source's output on disk at one resolution, cut into blocks of time:

```
cacheLevel_00 = 'intrinsic | hourly'    # full resolution, one file an hour
cacheLevel_10 = '60 s | daily'          # one minute averages, one file a day
cacheLevel_20 = '600 s | monthly'       # ten minute averages, one file a month
```

A query is answered from the coarsest level that is still at least as fine
as what was asked for, if every block it needs is there.  If one is
missing the reader runs as usual, and the missing blocks are put on the
work queue (below) to be built, so the next query for that range is quick.
Blocks are one hour, day, month or year; "6 hours" is not supported yet.

The cache keeps inside the time span the source says it has data for:

```
validRange = '2011-08-06 to 2025-09-30'    # or:  '2016-183 to now'
```

Blocks wholly outside that span, and blocks that start after the present
moment, are ignored. Without a `validRange` the only limit is "not after
now".

Nothing is built ahead of time unless you ask for it, see `dasflex_queue
push` below.

A file named `_dirinfo_.dsdf` holding just a `description` (and a
`localId`) gives a title to that level of the tree.

## 4. Import it

```bash
dasflex_import -I waves_spectra.dsdf
```

That writes the catalog files for the source and brings the catalog levels
above it, and the server's listings, up to date.  If the DSDF sits in
directories named after its ID (`.../Juno/WAV/Survey.dsdf`), the
`_dirinfo_.dsdf` files beside and above it are picked up too.

Without `-I` nothing is installed: the files are written to the current
directory so you can look at them first.  To bring over a whole tree of
DSDF files from an older das2 server, where the directory names are the
IDs:

```bash
dasflex_import -I -d /old/server/datasets
```

`dasflex_import` only adds and replaces.  After catalog files were edited
or deleted by hand, or written by a tool of your own, run

```bash
dasflex_update -t      # -t: only say what would change
dasflex_update
```

which goes over the whole catalog, drops what is no longer there, and
reports only what it changed.

Reload the server's front page.  The source is in the list on the left,
and its page has a download form.  Run the example query there before
telling anyone about it.

## 5. The work queue and its daemon

Jobs that take too long for a web request, building cache blocks above
all, are handed to a work queue kept in [redis](https://redis.io).  The
connection is `WORK_QUEUE_CONN` in the configuration file, by default a
redis on the same machine.  A new server root has `WORK_QUEUE_BROKER` and
`WORK_QUEUE_CONN` commented out.  Uncomment both once redis answers, then
reload the web server.

The program that does the work is `dasflex_workd`.  Nothing is built
unless it is running:

```bash
dasflex_workd -c /var/www/dasflex/etc/dasflex.conf        # runs until stopped
dasflex_workd -c /var/www/dasflex/etc/dasflex.conf --drain   # until the queue is empty
```

Run it as the account that owns the cache directory, not as root and not
as the web server.  `etc/dasflex_workd.service.example` is a systemd unit
for it.  Stopping it is safe at any time: the block being built is given
up, its request goes back on the queue, and the next start carries on
from the blocks already finished.  It logs a line when a task starts and
when it ends; `-l debug` adds every command it runs.

```bash
dasflex_queue active      # tasks waiting or running
dasflex_queue recent      # tasks that finished
dasflex_queue failed      # requests that failed, and why
dasflex_queue workers     # is the daemon alive, and what is it doing
```

To ask for a stretch of cache to be built:

```bash
dasflex_queue push SOURCE BEGIN END RES

dasflex_queue push mymission/waves/spectra 2024-01-01 2024-02-01 '60 s'
```

`RES` is one of the resolutions the source's `cacheLevel` lines
declare, or `intrinsic`.  Blocks that exist are left alone.  Add `-f` to
build them again anyway, or `-r 2024-06-01T12:00` (local time, add a `Z`
for UTC) to rebuild only those written before a reader was fixed.  With
`-t` the request is printed and nothing is queued.

A source whose reader takes options has one set of blocks for each
combination in use.  Give the options after `RES` as `KEY=VALUE` words,
by the key names of the source, not the parameter names of a web query:

```bash
dasflex_queue push mymission/waves/spectra 2024-01-01 2024-02-01 '60 s' \
   read.opts=10khz

dasflex_queue keys mymission/waves/spectra   # its keys, cache levels and presets
```

The keys that pick the output format come from a preset, a block of
ready made values in the source definition.  `flex` is used unless `-p`
names another, and `-p none` uses none, then every key has to be given.
`dasflex_queue keys` asks the daemon, so the daemon has to be running.

The block that holds the present moment is built like any other, from the
data that exist at that time, and it is not rebuilt by itself as more
arrive.  A processing script that adds data should end by asking for its
range again, once for each cache level:

```bash
dasflex_queue push -f mymission/waves/spectra 2024-06-01 2024-06-02 '60 s'
```

Importing a source again with `dasflex_import -I` removes the requests still
waiting for it, since they were made for the old definition.  `dasflex_queue
flush SOURCE` does the same by hand.  Cache files are never deleted by the
server; after a change that makes old blocks wrong, remove the source's
directory under `CACHE_ROOT/data` yourself.

## 6. When something is wrong

* The activity log, linked from the sidebar, shows each request the server
  handled and the command line it ran.  By default you can only see
  requests from your own address; `VIEW_LOG_ALLOW` widens that.
* Run the `Exec Cmd` line from the log in a shell.  A reader that fails
  there fails the same way under the server.
* `das_verify` checks that a reader's output is a well formed stream:
  `my_reader 2024-01-01 2024-01-02 | das_verify`
* Password protected sources: see `etc/ReadMe-Passwords.txt` in the server
  root.
