
<a href="https://github.com/das-developers/dasFlex/blob/main/src/dasflex/root/static/dasflex_lockup.png"><img src="https://github.com/das-developers/dasFlex/raw/main/src/dasflex/root/static/dasflex_lockup.png" width="254" alt="dasFlex Server Logo"></a>

## A multi-format space-physics data server

[Das](https://das2.org) servers typically provide data relevant to space
plasma and magnetospheric physics research.  To retrieve data, an HTTP GET
request is posted to server by a client program.  The server then replies
with data formatted into the requested MIME-type.  The most flexible
reply is a *dasStream* version 3, though other output types are supported,
such as CSV files.

This software, *dasFlex* provides middleware layer between server-side data
readers, which stream data at full resolution to standard out, and remote client
programs such as [SDDAS](http://www.sddas.org/), [SPEDAS](https://github.com/spedas),
and [Autoplot](https://autoplot.org), or custom programs written in Java
([das2java](https://github.com/das-developers/das2java)), 
Python ([das3py](https://github.com/das-developers/das3py)), IDL
([das2pro](https://github.com/das-developers/das2pro), 
[das2dlm](https://github.com/das-developers/das2dlm) ), or C
([das2C](https://github.com/das-developers/das2C) ).  Since dasFlex is a multi-MIME
server, data may also be output as delimited text [CSV](https://github.com/das-developers/das2C/wiki/das3_csv) and as [CDF](https://github.com/das-developers/das2C/wiki/das3_cdf) files, 
which are common in space-physics research.

When a request for data is received, dasFlex inspects the HTTP GET URL against
local data source definitions and solves for the commands needed to
produced the desired output.  The command pipeline is then excuted and output
is transmitted to the client as an HTTP body, or as part of a WebSocket communication
session.

DasFlex runs behind Apache in either of two ways, from the same code:

* **WSGI**, under Apache's `mod_wsgi`.  A pool of dasFlex processes stays
  running, so pages and catalog requests are answered in a few milliseconds.
  This is the recommended setup.
* **CGI**, under Apache's own `mod_cgi`.  One process is started for each
  request.  Slower to answer, but it needs nothing added to Apache, which
  suits sites where installing modules is not an option.

A site can start with one and move to the other by changing only its Apache
configuration.

DasFlex itself is released under the GPL, but the core server merely acts 
as a command runner and output transport agent.  Data producing program may be
writen in **any** language, and released under almost **any** license.

## Installation

A dasFlex server has only been tested on Linux.  It needs:

1. Python >= 3.9
2. Apache2, any remotely recent version, with either `mod_wsgi` or `mod_cgi`
3. Redis, for background tasks such as cache building

Everything else comes from PyPI, including
[das3py](https://github.com/das-developers/das3py) and the
[das2C](https://github.com/das-developers/das2C) stream programs:
```bash
$ ROOT=/var/www/dasflex             # Adjust to taste
$ mkdir $ROOT
$ python3 -m venv $ROOT/venv
$ $ROOT/venv/bin/python -m pip install dasFlex
```

To build from source, or to install some other way, see
[docs/building.md](docs/building.md).

## Server Root Setup

To setup a server root area run `dasflex_mkroot`.
```bash
$ROOT/venv/bin/dasflex_mkroot -h                  # View help text first

$ROOT/venv/bin/dasflex_mkroot $ROOT "My_Srv"    # Adjust ID as desired

$ROOT/venv/bin/dasflex_mkroot -n $ROOT "My_Srv" # (Alt) use -n to skip examples
```

The only file that the server programs need to know about is `dasflex.conf`. 
This contains the locations of all other items such as the data source catalog.
Feel free to break-up and move directories as desired.  So long as `dasflex.conf`
is updated with the new locations, top-level programs will be able to find all
the necessary server components.

After the server root has been created, customize `dasflex.conf`.  Starting with
the SERVER_NAME, SERVER_ID settings.

You'll need a logging area that's writable by Apache.
```bash
sudo mkdir $ROOT/log          # Also set 'LOG_PATH' in dasflex.conf
sudo chown apache $ROOT/log   # Rocky
sudo chown www-data $ROOT/log # Debian
```

## Configure Apache - mod_wsgi

This is the recommended setup.  Apache keeps a pool of dasFlex processes
running, so the cost of starting python and loading das3 is paid once per
process instead of once per request.  Pages and catalog files are answered
in a few milliseconds instead of a quarter second.

`dasflex_mkroot` writes an example configuration, with the paths for your
server root and python environment already filled in, to:
```
$ROOT/wsgi/apache.conf.example
```
Copy it into Apache's configuration directory (`/etc/httpd/conf.d/` on Rocky,
`/etc/apache2/conf-available/` on Debian) and read through the comments.  The
points that matter most:

* **mod_wsgi must be built for the python version dasFlex runs under.**
  Distribution packages are named for it, for example `python3.12-mod_wsgi`
  on Rocky, and Apache can load only one of them.  If there is no package
  for your python, `pip install mod_wsgi` in the virtual environment builds
  one (the Apache development package is needed), and
  `mod_wsgi-express module-config` prints the `LoadModule` line to use.

* **`processes=` is the number of downloads that can run at once.**  A data
  stream holds one process until it is finished, further requests wait in
  line.  Each process uses roughly 40 to 60 MB of memory.

* **`threads=1` is required.**  mod_wsgi's default is 15.  dasFlex has not
  been made safe for more than one request at a time in a process.

* **Do not set `request-timeout`.**  It ends long downloads.

* **Restart Apache after upgrading dasFlex**, the processes only load the
  python code when they start.  Edits to `dasflex.conf` and to the catalog
  take effect without a restart.

To try a server without touching the system Apache configuration, mod_wsgi's
own launcher starts a private Apache on a high port:
```bash
pip install mod_wsgi      # needs the Apache development package
DASFLEX_CONFIG=$ROOT/etc/dasflex.conf mod_wsgi-express start-server \
   $ROOT/wsgi/dasflex.wsgi --port 8080 --mount-point /das/server \
   --processes 4 --threads 1
```

## Configure Apache - CGI

CGI still works and needs nothing but Apache's own `mod_cgi`.  Apache starts
a new python process for every request, which costs about a quarter second
each time.  Use it where mod_wsgi can't be installed.


Apache configurations vary widely by Linux distribution and personal taste.
The following procedure is provided as an example and has been tested on
Rocky Linux 9.  It assumes you're using a python virtual environment to host
the main server scripts.

In the root of your SSL server, or in a `<VirtualHost>` section:
```apache
Alias /das/server /var/www/dasflex/venv/bin/dasflex_cgimain
<Location /das/server>

  # Provide CGI scripts with the location of the dasflex.conf file.
  # The location used here is just an example and changes depending
  # on the area selected by the `dasflex_mkroot` command above.
  SetEnv DASFLEX_CONFIG /var/www/dasflex/etc/dasflex.conf
  
  # Allow HTTP basic authentication to propogate to main script
  RewriteRule ^ - [E=HTTP_AUTHORIZATION:%{HTTP:Authorization}]

  Options ExecCGI FollowSymLinks
  SetHandler cgi-script
  RewriteEngine on
</Location>

Alias /das/log /var/www/dasflex/venv/bin/dasflex_cgilog
<Location /das/log>
  SetEnv DASFLEX_CONFIG /var/www/dasflex/etc/dasflex.conf
  Options ExecCGI FollowSymLinks
  SetHandler cgi-script
  RewriteRule ^ - [E=HTTP_AUTHORIZATION:%{HTTP:Authorization}]
  RewriteEngine on
  Require ip <LOG_IP_1> <LOG_IP_2>
</Location>
```

By default, authorization headers are not made available to CGI scripts.
The re-write rule above allows the `Authorization` header to be passed down
to the `dasflex_cgimain` script.  This is needed to allow your server to
support password protected data sources.

For security the log end-point shouldn't be open to the world, hence the `<LOG_IP_1>`
`<LOG_IP_2>` replacement text above.


## Finish up, either way

The server needs to know its external URLs for generating links.  Set these
entries in your `dasflex.conf` to match the URLs chosen in the Apache
configuration:
```ini
SERVER_URL   = "https://my.site.org/das/server"
VIEW_LOG_URL = "https://my.site.org/das/log"
```

Then trigger a re-read of the Apache's configuration data:

```bash
$ sudo systemctl restart httpd.service
$ sudo systemctl status httpd.service
```

## Test the server

Point your web browser at the URLs from your Apache configuration and see
what you get.  It should be the server's front page, or a simple text message
instructing you to setup you're dasflex.conf file if you haven't done so.  By
default these are:

```
http://localhost/das/server
http://localhost/das/log
```
If this works, try browsing your new server with Autoplot.  To do so, copy the
following URI into the Autoplot address bar and hit the green "Go" button:

```
vap+das2server:https://localhost/das/server
```

## Next steps

The server and its worker programs read thier configuration data from the
file:

```bash
/var/www/dasflex/etc/dasflex.conf
```

Take time to customize a few items in your config file such as the 
`SITE_TITLE` and the `CONTACT_EMAIL`.   You may also want change the file
`${ROOT}/static/logo.png` or even the style sheet at 
`${ROOT}/static/dasflex.css` to something a little nicer.

**DasFlex** is a caching and web-transport layer for data readers.  Readers
are the programs that generate the initial full resolution data streams.  The
entire purpose of dasFlex and das2 clients is to leverage the output of
your reader programs to produce efficient, interactive science data displays.
Example readers are included in the `/var/www/dasflex/dsdf/Examples` directory to assist you
with the task of creating readers for your own data.  These examples happen to
be written in python, however there is no requirement to use python for your
programs, in fact much more efficent compiled languages such as Java,
[D](https://dlang.org/) and C++ are more suitable for the task.  Any language
may be used so long as:

  1) all data are written to standard output
  2) all error messages are written to standard error

For further information on your dasFlex server instance, including:

  * reader programs
  * authentication 
  * request caching
  * [federated catalog](https://das2.org/browse) integration
  
start with [docs/GettingStarted.md](docs/GettingStarted.md).

## Examples License

All code in the examples directory (not including the temporary pycdf subdirectory)
is release under the UNLICENSE and may be used without restrictions of any kind.


## Experimental Feature: WebSocket support

> **NOTE** WebSocket support is still in development and has only been used
> for bench testing.  It is not installed as a command.  The daemon module
> ships with the package and is started with
> `python -m dasflex.scripts.websocd`, written below as **dasflex_websocd**.
> It does not check passwords, so do not use it for restricted data sources.

The dasFlex server includes a websocket daemon for communicating with real-time
data sources.  This is not needed for standard server functionality, but it is
very useful for supporting hardware development, since technicians want to see 
instrument data immediately.  The assumption in the instructions below is that 
Apache will serve as the front door to the included **dasflex_websocd** daemon and
will handle encryption/decription.  The websocket daemon will only listen to the
local host and all backend communication between Apache and dasflex_websocd will
be unencrypted.

First add the trio-websocket package to your server virutal environment:

```bash
$ /var/www/dasflex/venv/bin/python -m pip install trio_websocket
```

Next, make sure mode the following apache modules are enabled:
```bash
a2enmod proxy proxy_wstunnel proxy_http rewrite
```
For RHEL-like systems, check the conf files in `/etc/httpd/conf.modules.d`.

Second in your applicable SSL server add the following.  If you're using 
the default SSL server on Ubuntu the file is located at `/etc/apache2/sites-enabled/default-ssl.conf`
or for RHEL, `/etc/httpd/conf.d/ssl.conf`.
```
<Location "/dasws/" >
  RewriteEngine on
  RewriteRule ^ - [E=HTTP_AUTHORIZATION:%{HTTP:Authorization}]
  ProxyPreserveHost on
  ProxyPass "ws://localhost:52242/dasws/"
  ProxyPassReverse "ws://localhost:52242/dasws/"
</Location>
```
Here the value ws://localhost:52242/dasws/ should be whatever you've specifed 
for the `WEBSOCKET_URI` in your **dasflex.conf** file.

A client program is included for testing your websocket server.  An example of
running it for the included spectra example would be:
```
$ python3 dasflex/test/ws_test_client.py \
   wss://localhost/dasws/examples/spectra/flexRT \
   read.time.min=1979-03-01T12:26:11 \
   read.time.max=1979-03-01T12:29:24 \
   format.serial=text
```

The websock server should run as the same user as the regular CGI server.  This
is critical because the log to the same files.  That bears reapeating:

> **NOTE** Run dasflex_websocd as the apache user on your system.

To do this the following command will work work on Debian and derivitives:
```bash
sudo su -s /usr/bin/bash -c "/path/to/venv/bin/python -m dasflex.scripts.websocd 127.0.0.1 52242 -D /path/to/log/websock.pid" www-data
```
The user account on Rocky Linux is different, but otherwise the command is the 
same.  A system-d unit file will be created as time permits.

To stop your server send **SIGINT** to the runing daemon
```bash
sudo kill -INT $(cat /path/to/log/websock.pid)
```
