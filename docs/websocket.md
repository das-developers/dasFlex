# Experimental: WebSocket support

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
The user account on RHEL is different, but otherwise the command is the 
same.  A system-d unit file will be created as time permits.

To stop your server send **SIGINT** to the runing daemon
```bash
sudo kill -INT $(cat /path/to/log/websock.pid)
```
