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
data; client programs use it as their first query.  The DSDF files in the
examples directory show the other keys, including `cacheLevel_NN` for
pre-built reduced resolution data.

A file named `_dirinfo_.dsdf` holding just a `description` (and a
`localId`) gives a title to that level of the tree.

## 4. Import it

```bash
dasflex_cadd -I waves_spectra.dsdf      # write the catalog files
dasflex_cupdate $DASFLEX_CONFIG         # rebuild the listings above them
```

Without `-I` nothing is installed: the files are written to the current
directory so you can look at them first.  To bring over a whole tree of
DSDF files from an older das2 server, where the directory names are the
IDs:

```bash
dasflex_cadd -I -d /old/server/datasets
dasflex_cupdate $DASFLEX_CONFIG
```

Reload the server's front page.  The source is in the list on the left,
and its page has a download form.  Run the example query there before
telling anyone about it.

## 5. The work queue

Jobs that take too long for a web request, building cache blocks above
all, are handed to a work queue kept in [redis](https://redis.io).  The
connection is `WORK_QUEUE_CONN` in the configuration file, by default a
redis on the same machine.

```bash
dasflex_queue active      # tasks waiting or running
dasflex_queue recent      # tasks that finished
dasflex_queue failed      # requests that failed, and why
```

To ask for a stretch of cache to be built:

```bash
dasflex_queue push --source mymission/waves/spectra \
   --min 2024-01-01 --max 2024-02-01 --res '60 s'
```

`--res` is one of the resolutions the source's `cacheLevel` lines
declare, or `intrinsic`.

> **Status, December 2026.**  The queue and the task that builds cache
> blocks are in place.  The long-running worker that takes tasks off the
> queue, and serving requests from the finished blocks, are being
> completed for version 0.2.0.  Until then queued tasks wait.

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
