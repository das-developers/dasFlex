# attic

Code and data that is no longer part of the installed dasFlex package.  It is
kept in the repository because some of it holds ideas that are due to come
back.  Nothing here is imported, built, tested or shipped in the wheel.

Most of it came forward from das2py-server and does not run as it stands.
The usual reasons: it reads DSDF files at request time (dasFlex reads
`internal.json` and `flex.json`), it talks to the old pipe-delimited redis
work queue (`das2_todo`), or it was left half way through the Python 3 port.

The directory layout mirrors where each file used to live under
`src/dasflex/` or the project root.  History for a file moved here follows
with `git log --follow`.

## Ideas to bring back

| Idea | Where | Notes |
|---|---|---|
| Source definitions written directly in JSON, with shared fragments | `util/convjson.py`, `root/sdef/templates/*.jsof`, `root/sdef/commands/*.json`, `root/etc/commands.json.in`, `root/Examples/*/source.json.in.hide`, `root/Examples/define.sh` | A source file pulls in fragments with `"$include"` and asks for server-dependent sections with `"$generate"`, for example the format conversion commands the server has installed.  This is the intended successor to DSDF files as the thing a person edits.  `convjson.py` has about a dozen undefined names. |
| HAPI server facade | `h_api/` | Answers `/hapi/capabilities`, `catalog`, `info` and `data` by translating to reader commands.  Reads DSDF files, so it needs porting to `internal.json`.  `infotask.py` and `cache.py` cache HAPI info responses through the old work queue.  The `/hapi` path is still reserved in `scripts/cgimain.py`. |
| Data coverage streams | `handlers/coverage.py`, `tasks/covertask.py` | A reduced "is there data here" stream per source, built and cached like any other reduction. |
| Server side plots | `handlers/image.py`, `scripts/autoplot_url2png.py.in` | `?server=image` hands the query to Autoplot and returns a PNG. |
| Usage accounting | `tasks/usagetask.py` | A task type for recording which sources and ranges get read.  Only the record layout exists, `run()` was not written. |
| Catalog rebuild as a queued task | `tasks/listtask.py` | Stub. |
| Password file tool | `scripts/dasflex_passwd` | Adds and updates entries in the server's `passwd` file.  There is no working replacement yet, entries have to be made by hand, see `etc/ReadMe-Passwords.txt`. |
| Work queue daemon | `scripts/dasflex_workd` | **In scope, not replaced.**  A long running worker with a pid file, signal handling and a detached start.  This copy reads the old `das2_todo` queue and its pipe-delimited tasks, so it does not run against the current queue.  Today the only worker is `python -m dasflex.tasks.cachetask --drain`, which exits when the queue is empty.  A new `dasflex_workd` is owed; the daemon code here is the starting point. |
| Worker pool start up, hourly maintenance | `scripts/das_startup.sh.in`, `scripts/das_srv_cron` | Starts N worker processes and forwards SIGTERM to them.  The cron script is a one line placeholder. |
| Stream processing diagram | `root/static/flowdiagram.svg` (`.odg` is the source) | Was on the server's front page. |
| Text for developer docs: URL layout of the server, das2 query summary, client list, handler interface | `handlers/intro_long.py` | The long front page served through 0.6rc3.  A copy; the live page is now a short welcome. |
| Text for a user's guide | `docs/das2_pyserver_ug.odt`, `docs/das2_pyserver_ug.pdf`, `docs/das2_pyserver_specs.odt`, `root/static/temporary.txt` | The das2py-server manuals.  Server setup, DSDF keywords, the old cache and work queue.  `temporary.txt` is a draft section on joining the federated catalog. |

## Replaced, kept for reference

| What | Where | Replaced by |
|---|---|---|
| das2.2 data request handler | `handlers/timedata.py` | `handlers/d3data.py`, reached through the `das2` query convention |
| An earlier draft of the flex data handler, with cache hooks | `handlers/d3data_save.py` | `handlers/d3data.py` |
| DSDF reader for live requests | `webutil/dsdf.py` | `util/convdsdf.py`, which reads a DSDF once at import time |
| Block cache functions keyed on DSDF `cacheLevel` entries | `webutil/cache_das2py_legacy.py` | `webutil/cache.py` |
| Work queue command line tool | `scripts/todo.py` | `scripts/queue.py` (`dasflex_queue`) |
