# Changelog

Notable changes to dasFlex.  Newest first.  This is a summary for people
who run a server, not a full history; `git log` has the rest.

## Unreleased

Changes since [v0.1.0](https://github.com/das-developers/dasFlex/tree/v0.1.0).

Restores what the python server could do before its standard library
pieces were retired, and gives the pages a new look.  Still CGI under
Apache, still form based.

### Check after upgrading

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

### Pages

- New default style sheet in the das3js colors, with a phone layout.
- The front page shows how to read the server from Autoplot, Jupyter with
  das3py, MATLAB with das3mat and the shell, with code that lists and
  plots the server's own data.  `SAMPLE_SOURCE` picks the data source the
  code names, `SERVER_URI` makes it use catalog names.
- `SITE_BANNER` puts a site's own image or html at the top of the front
  page.  `ICON_*` replaces the icons on the program cards.
- New das3 dasFlex name plate in the sidebar.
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
