# Changelog

Notable changes to dasFlex.  Newest first.  This is a summary for people
who run a server, not a full history; `git log` has the rest.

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
