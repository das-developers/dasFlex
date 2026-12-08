<!--
Tested 2026-12-07 on Rocky Linux 10 with SELinux enforcing: every server
operation (pages, das2 and das3 downloads, CSV, CDF, das1 sources,
Autoplot).
-->

# Setting up dasFlex on RHEL, Rocky and Alma Linux

For the administrator installing dasFlex on Red Hat Enterprise Linux or a
rebuild of it.  The [README](../README.md) covers the install itself; this
page covers what is different on these systems, above all SELinux.

Paths below assume the server root is `/var/www/dasflex`.  Use your own.

## Packages

|                    | Rocky / RHEL 9          | Rocky / RHEL 10         |
|--------------------|-------------------------|-------------------------|
| Web server         | `httpd mod_ssl`         | `httpd mod_ssl`         |
| mod_wsgi           | `python3.12-mod_wsgi`   | `python3-mod_wsgi`      |
| Work queue         | `redis`                 | `valkey`                |
| SELinux tools      | `policycoreutils-python-utils` | `policycoreutils-python-utils` |

mod_wsgi must match the python the virtual environment was made with.  On
9 that means making the venv with `python3.12`, on 10 the system `python3`
is already 3.12.

RHEL 10 has no Redis.  Valkey replaced it; it speaks the same protocol on
the same port, so the `WORK_QUEUE_CONN` value in `dasflex.conf` needs no
change, only uncommenting along with `WORK_QUEUE_BROKER`:

```bash
sudo dnf install valkey
sudo systemctl enable --now valkey
valkey-cli ping                    # answers PONG
```

In `dasflex_workd.service` change `redis.service` to `valkey.service` on
the `After=` and `Wants=` lines.

## Firewall

```bash
sudo firewall-cmd --permanent --add-service=https
sudo firewall-cmd --reload
```

## HTTPS certificate

`mod_ssl` makes a self-signed certificate for `localhost` when it is
installed.  Browsers warn about it and client programs may refuse it.
Before the server is public, point `SSLCertificateFile` and
`SSLCertificateKeyFile` in `/etc/httpd/conf.d/ssl.conf` at a real
certificate.

## SELinux

SELinux is on (enforcing) by default and should stay on.  It decides what
Apache may do by the label on each file, and files under `/var/www` are
labeled for reading only.  dasFlex needs more than that.

### The symptoms

Every page returns *500 Internal Server Error*, and
`/var/log/httpd/ssl_error_log` ends with:

```
    import _das3
ImportError: .../site-packages/_das3.cpython-312-x86_64-linux-gnu.so:
failed to map segment from shared object
```

Or pages work but downloads fail, and the activity log shows:

```
env: '/var/www/dasflex/dsdf/Examples/Spectra/reader.sh': Permission denied
das2_bin_avgsec: error while loading shared libraries: libdas3.so.3.0.10:
cannot open shared object file: No such file or directory
```

The audit log can show nothing for either.  To confirm it is SELinux,
switch it to permissive, try again, and switch it back:

```bash
sudo setenforce 0      # reload the page now
sudo setenforce 1
```

### Labels

| Directory | Label | Why |
|-----------|-------|-----|
| `venv`, `lib` | `lib_t` | das3 and numpy are compiled modules, and `libdas3` is in `venv/lib` |
| `venv/bin`, `dsdf`, and any other directory with readers | `bin_t` | The server runs the das2C programs and the readers |
| `log` (`LOG_PATH` and `TMP_PATH`) | `httpd_sys_rw_content_t` | The server writes the activity log and scratch files |
| `cache`, `catalog`, `etc`, `static`, `wsgi` | leave as is | The server only reads these.  `dasflex_workd` writes the cache, not Apache |

```bash
sudo semanage fcontext -a -t lib_t '/var/www/dasflex/(venv|lib)(/.*)?'
sudo semanage fcontext -a -t bin_t '/var/www/dasflex/venv/bin(/.*)?'
sudo semanage fcontext -a -t bin_t '/var/www/dasflex/dsdf(/.*)?'
sudo semanage fcontext -a -t httpd_sys_rw_content_t '/var/www/dasflex/log(/.*)?'
sudo restorecon -Rv /var/www/dasflex
sudo systemctl restart httpd
```

Do not use `httpd_sys_script_exec_t`, the usual label for CGI programs.
Programs with that label run in a separate SELinux domain, and the loader
then ignores the `$ORIGIN` path the das2C programs use to find `libdas3`.

Directories outside `/var/www` have no web label at all, and Apache cannot
read them.  A cache on another disk, say `/data/dasflex/cache`, needs:

```bash
sudo semanage fcontext -a -t httpd_sys_content_t '/data/dasflex/cache(/.*)?'
sudo restorecon -Rv /data/dasflex/cache
```

The rules are permanent; a new file takes the label of its directory, so
`pip install` into the venv needs nothing more.  A file brought in with
`mv`, or a venv copied or rebuilt elsewhere and moved into place, keeps
the label it had.  `sudo restorecon -Rv /var/www/dasflex` puts the labels
right and lists what it changed.

Use `semanage` and `restorecon`, not `chcon`.  Labels set with `chcon`
are lost at the next relabel.

### Switches

```bash
sudo setsebool -P httpd_can_network_connect 1   # reach redis or valkey
sudo setsebool -P httpd_use_nfs 1               # only if readers read from NFS
```

### Finding the rest

Some denials are not logged by default.  Turn that off, use the server
(the front page, a download from each kind of source, the activity log),
then list what was refused:

```bash
sudo semodule -DB          # log every denial
sudo ausearch -m avc -ts today | audit2why
sudo semodule -B           # back to normal
```

An empty list means you are done.

## fapolicyd

Some hardened installs run `fapolicyd`, which refuses to load programs and
libraries that did not come from an RPM.  It gives the same *failed to
map segment* error.  Check with `systemctl is-active fapolicyd`; if it is
active, trust the venv:

```bash
sudo fapolicyd-cli --file add /var/www/dasflex/venv/ --trust-file dasflex
sudo fapolicyd-cli --update
sudo systemctl restart httpd
```

Do this again after each upgrade of the venv.
