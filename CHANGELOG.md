# Changelog

Notable changes to dasFlex.  Newest first.  This is a summary for people
who run a server, not a full history; `git log` has the rest.

## [Unreleased]

### Fixed

- `dasflex_workd` logged "Timeout reading from" its redis server about
  once a minute when idle, with redis-py 8.  Workers also logged a HELLO
  (RESP3) warning on start, as did the web server on each cache miss,
  when redis is older than 6.0.  Now needs redis-py 5.0 or later.

- `dasflex_import` and cache misses in the web server no longer wait about
  4 s per redis connection when `WORK_QUEUE_BROKER` is set and redis is not
  running.  The import tries once per run, not once per source.

### Changed

- New server roots have `WORK_QUEUE_BROKER` and `WORK_QUEUE_CONN`
  commented out.  Uncomment both once redis is running.  Existing
  `dasflex.conf` files are not changed.  `dasflex_workd` now refuses to
  start without `WORK_QUEUE_BROKER`.

## [0.3.1] - 2026-12-07

### Fixed

- `dasflex_mkroot` stopped with a python error under Python 3.9, the
  system Python of RHEL and Rocky 9.  0.3.0 and earlier need Python 3.10
  or later to make a server root.

## [0.3.0] - 2026-12-07

### Added

- **The stream cache works.**  A source with a `cache` section in its
  internal.json (written from the `cacheLevel` lines of a DSDF, or by any
  other catalog tool) is answered from block files on disk when every block
  a query needs is there.  Otherwise the reader runs as before and the
  missing blocks are queued to be built.  

- Text, CSV and CDF downloads run on top of the cache.  Needs the das2C
  program `das3_cache_rdr`.  Cache blocks must be one whole unit, an hour,
  day, month or year; a level with a block size such as "6 hours" is not
  supported by das3_cache_rdr.

- The cache keeps inside source valid range, and stays within "now" unless
  the source has an upper range of `forever`. A source without a `validRange`
  is limited only by "not after now".

- `dasflex_workd`, the daemon that builds cache blocks from the work
  queue.  It starts a number of worker processes (`-w`, or `WORK_PROCESSES`
  in dasflex.conf), waits and retries when redis can not be reached, and on
  SIGTERM gives the request it was working on back to the queue.  This
  replaces running `python -m dasflex.tasks.cachetask`, which is gone.

- A systemd unit example is written to `etc/dasflex_workd.service.example`.

- **das3 readers are first class.**  `das3Stream = 1` in a DSDF now gives
  the source the same things a das2 source has: reduced resolution
  (`das3_bin_avgsec`), text output (`das3_text`), CSV, CDF and caching.
  das2 streams are not converted to das3 automatically.

- `Examples/Chirp`, an example das3 source with a short reader to copy.

- **das1 readers can be served.**  A DSDF with a `reader` and none of
  `das2Stream`, `das3Stream` or `qstream` is taken to describe a das1
  reader.  A copy of the SDF is kept in the catalog as `das1.pro` for
  the converter to read

- `dasflex_queue workers` shows the daemon's worker processes, and
  `dasflex_queue flush SOURCE` removes a source's waiting requests.
  `dasflex_import -I` does that flush itself when a source is imported
  again.

- `dasflex_queue push -f` builds the blocks of a range again even if
  they exist.  For the end of a processing script that has just written
  new data: the newest blocks are not rebuilt by themselves as data arrive.

- `dasflex_queue keys SOURCE` lists the keys a source's cache blocks can
  be built with, its cache levels and its presets.  It asks
  `dasflex_workd`, which has to be running.

- `dasflex_queue push -t` prints the request and queues nothing.

- Every program takes `-v, --version`.

- DSDF key `exampleFormat_NN`, the output format of example NN, for
  instance `exampleFormat_01 = 'cdf'`.  `Examples/Chirp` has two.

- `dasflex_update -t` (test) reports what would change and writes
  nothing.

### Changed

- **The das2C programs come from PyPI.**  dasFlex now requires the package
  `das3-tools` (3.0.10 or later), so `pip install dasFlex` brings
  `das2_bin_avgsec`, `das3_cdf` and the rest into the server's `bin`
  directory.  Building das2C from source is no longer part of setting up a
  server.  The package is built for Linux on x86_64.

- `dasflex_mkroot` puts the directory of the Python it runs under first
  in `BIN_PATH`.  That is where pip installs the das2C programs, and with
  a virtual environment in `$ROOT/venv` the old default, `$ROOT/bin`, did
  not contain them.  A `dasflex.conf` made earlier is not changed; add the
  `venv/bin` directory to its `BIN_PATH` by hand if needed.

- **Option letters mean the same thing in every program:** `-c` config
  file, `-l` console log level, `-t` test and change nothing, `-f` force,
  `-s` data source, `-v` version.  Options moved in `dasflex_queue`,
  `dasflex_workd`, `dasflex_import`, `dasflex_mkroot` and
  `dasflex_das2test`.  See each program's `-h`, and check the scripts and
  cron lines that call them.

- `dasflex_queue push` takes the source's keys as plain `KEY=VALUE` words
  after RES, by the names the source's commands use.  The output format
  keys come from a preset (`-p`, default `flex`; `-p none` for none).

- `dasflex_workd` at its default log level writes a line when a task
  starts and when it ends.  `-l debug` logs every command as before.

- The dasFlex logo on server and log pages links to the server's front
  page, not das2.org.

- A data source's form shows the request URL it will send, kept current
  as options change, for copying into scripts.

- **`dasflex_cadd` is now `dasflex_import` and `dasflex_cupdate` is now
  `dasflex_update`.**  

- `dasflex_update` takes the configuration file with `-c` or from 
  `DASFLEX_CONFIG` like the other programs

- `dasflex_import` updates upper level catalogs that change when an 
  new catalog node is inserted. Running the update program
  after an import is no longer needed.  

- `dasflex_import` Reads DSDF files as a hierarchy and `_dirinfo_.dsdf`
  files beside and above it are picked up

- A DSDF that can not be converted no longer stops the import of a whole
  directory tree.

- `dasflex_update` now removes sub-item listing from catalogs if they
  are deleted.  It reports only the files it changed.

- `dasflex_import` reports catalog changes the same way.

- `dasflex_queue push` takes its required values in order, without
  flags: `dasflex_queue push SOURCE BEGIN END RES`.  The `--source`,
  `--min`, `--max` and `--res` options are gone.

- The trailing `UTC` of a DSDF `validRange` is no longer copied into the
  catalog, which now holds two plain times, or a time and `now`.

- The work queue's contents changed shape (key names, task records).  A
  cache request now carries `keys` and an optional `preset` in place of
  `params` and `convention`, and one with a member the daemon does not
  know is refused.  Empty the old queue before upgrading a server that
  used it; cache files on disk are not affected.

### Fixed

- The Download button on a data source's form did nothing unless the
  server was mounted two levels deep, as `/das/server` is.  Downloads now
  use the browser's own download bar, failures show as a page, and the
  form works again for the next download.

- A `#` inside a quoted value in dasflex.conf was taken as the start of a
  comment, which cut `CONTACT_EMAIL` values written with `&#45;` short.

- CSV and CDF converters could not be changed in dasflex.conf: the code
  read `D2S_CSV_CONVERTER` and `D2S_CDF_CONVERTER`, the example config has
  always said `DAS_CSV_CONVERTER` and `DAS_CDF_CONVERTER`.  The `DAS_`
  names are now the ones read.

- A source whose catalog files had comments in them could not be read by
  the data handler or the cache builder.

- `dasflex_import` and `dasflex_update` stopped with a python error, in
  place of the real message, when dasflex.conf could not be read.

- The server's listings (catalog.json, das2list.txt, nodes.csv) could not
  be updated when a Catalog references a missing sub-node file file.

- `dasflex_das2test -u URL` stopped at once unless a configuration file
  was given as well.

- Tagged das1 (v1.1) sources: the converter was not given the begin time,
  and the `#` left in its place cut the rest of the pipeline off.

- CDF downloads failed under mod_wsgi with "Cannot make directory
  '/usr/share/httpd/.das'".  This is fixed by das2C 3.0.10 or 
  later, not a bug here.

### Configuration

- New settings, all with working defaults: `DAS_CACHE_RDR` (the program
  that reads cache blocks, replaces the unused `D2S_CACHE_RDR`),
  `D3S_REDUCER` and `D3S_TO_UTF8` (the das3 averager and text converter),
  and `WORK_PROCESSES`.

- New setting `TMP_PATH`, where the programs the server runs put temporary
  files.  The server sets `TMPDIR` to it before starting any reader or
  converter, and makes the directory if needed.  If missing `LOG_PATH/tmp`
  is used.

## [0.2.0] - 2026-12-06

Changes since [v0.1.0](https://github.com/das-developers/dasFlex/tree/v0.1.0).

Restores what the python server could do before its standard library
pieces were retired, gives the pages a new look, and adds a second way to
run under Apache: mod_wsgi, beside CGI.  Still form based.

### Running under mod_wsgi

- The server is now a WSGI application and can run inside Apache with
  mod_wsgi.  Apache keeps a pool of dasFlex processes, so python and das3
  are loaded once per process instead of once per request.  Pages and
  catalog files answer in a few milliseconds, they took a quarter second.

- `dasflex_mkroot` writes `wsgi/apache.conf.example` in the server root,
  with your paths filled in.  The README has the short version.

- `processes=` in that file is the number of downloads that can run at the
  same time.  `threads=1` is required.

- CGI still works, `dasflex_cgimain` and `dasflex_cgilog` now start the
  same application for one request.  Nothing changes for a site that stays
  on CGI.

- Reader programs are stopped when a client drops a download part way.

- The activity log viewer tells apart requests that one process answered
  in the same second.

### Check after upgrading

- das3py 3.0.9 or later is required.  It is the first version with
  packages on PyPI for Linux, macOS and Windows alike.

- `/debug` is off.  Set `ENABLE_DEBUG = true` to get it back; it then only
  answers the addresses in `ALLOW_DEBUG_FROM`.  It used to accept any
  login at all.

- The activity log viewer shows other addresses' requests only to
  addresses in `VIEW_LOG_ALLOW`.  Everyone can still see their own.

- An address in an `ALLOW_*` list without a `/bits` suffix now means that
  one host.  It used to match many more.

- Password entries made by plain `htpasswd` (the `$apr1$` kind) do not
  work and are reported in the log.  Remake them with `htpasswd -B`.  See
  `etc/ReadMe-Passwords.txt`.

- `SITE_ID` and `SITE_CATALOG_TAG` are gone from the configuration file.
  `SERVER_URI` replaces them, see `docs/FedCat.md`.

- `dasflex_todo` and `dasflex_websocd` are no longer installed commands.

- Sites with their own style sheet: category pages now list entries as
  cards (`ul.cards`), and the sidebar tree is a flat list with `lvlN`
  classes.

### Python

- Runs on python 3.13 and later: no more `cgi`, `cgitb`, `crypt`,
  `SafeConfigParser` or `utcnow`.

- Passwords are checked by the system's crypt library, so `htpasswd -B`,
  `-5`, `-2` and `-d` entries all work.

- `test/dev_server.py` serves the source tree for testing in a browser,
  in place of `python -m http.server --cgi`, which python 3.15 removes.

### Fixed

- `internal.json` files, which hold reader command lines, were served to
  anyone who asked.

- A request without a login got a server error instead of a login prompt.

- Missing catalog and static files answered 500, now 404.

- Two handlers ran HTTP headers together, losing `Content-Disposition`.

- The "no output" page printed request text without escaping it.

- Cache paths refused data source names containing an underscore.

- The Examples/Auth reader needed classes das3py no longer has.

- CDF is the NASA *Common* Data Format.

- A data request whose reader failed, or sent nothing, got two replies run
  together.  Browsers now get one page in the site style, das clients get
  one stream holding an exception packet: `ServerError` for a failure,
  `NoDataInInterval` for a reader that exited cleanly without output.

- What reader programs write to standard error, and the command lines,
  are no longer part of error replies.  They are in the activity log, and
  the reply gives the reference to look for there.  What a reader writes
  to standard output, its own error packets included, still goes to the
  client as it is.

- A failure after CSV, CDF or other non-das output has begun no longer
  adds das packets to the end of it.

- `dasflex_mkroot` could not create a new server root.

- `dasflex_mkroot` left a new server with an empty catalog and no word on
  why.  It now ends by listing what to do next, including the two commands
  that import the example data sources.

- URLs the server makes for itself left out the port for https on a port
  other than 443.

- The activity log viewer showed request text without escaping it.

- Example buttons on the download forms showed the end time of the example
  in place of its label.  The label is fixed when a source is imported, so
  run `dasflex_cadd` again on sources that have labeled examples.

### Pages

- New default style sheet in the das3js colors, with a phone layout.

- The front page shows how to read the server from Autoplot, Jupyter with
  das3py, MATLAB with das3mat and the shell, with code that lists and
  plots the server's own data.  `SAMPLE_SOURCE` picks the data source the
  code names, `SERVER_URI` makes it use catalog names.

- `SITE_BANNER` puts a site's own image or html at the top of the front
  page.  `ICON_*` replaces the icons on the program cards.

- New das3 dasFlex name plate in the sidebar and on the log viewer.

- The front page names the formats the server knows, taken from the mime
  file, so formats a site adds there are listed too.

- Links to the style sheet and logos change when the files do, so a
  replaced file is not hidden by the one year cache lifetime.

### Other

- Code that is out of scope or was superseded moved to `attic/`;
  `attic/README.md` says what each piece was for.

- `test/patch_cache_schema.py` converts cache sections written by imports
  before November 2026 to the current layout.

- `docs/GettingStarted.md` is new; `docs/FedCat.md` is rewritten.

## [0.1.0] - 2026-11-30

The starting point for this log, tagged `v0.1.0`.  The server as it stood
after the das2 to das3 conversion and the first cache solver and work
queue, before the changes above.  Earlier history is in `git log`.
