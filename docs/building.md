# Building dasFlex from source

These instructions build das2C, dasFlex and, optionally, das3py from source
in sibling directories, run the dasFlex test suite, and install the result
into a self-contained area.  This is the route for developing dasFlex and
for sites that want to run from their own checkouts.  Most servers need none
of it: the [README](../README.md) installs everything with `pip`.

In the instructions below, the `$` character at the start of a line marks a
command to run in a Bourne-compatible shell (bash, ksh, etc.).

## Prerequisites

Building and installing a dasFlex server has only been tested on Linux.  It
depends on:

1. Python >= 3.9.  This is the oldest Python that has das3py packages on
   PyPI.
2. [das3py](https://github.com/das-developers/das3py) >= 3.0.9.  It is
   installed from PyPI automatically along with dasFlex, unless you supply a
   local build.
3. [das2C](https://github.com/das-developers/das2C) >= 3.0.  This provides
   the stream reduction programs (`das2_bin_avg`, `das2_psd`, etc.) that
   dasFlex runs.  They are not part of any Python package, so das2C is
   always built from source.
4. Apache2, any remotely recent version.
5. [Redis](https://redis.io), for background tasks such as cache building.
   The Python client (redis-py) is installed automatically along with
   dasFlex.

System packages for RHEL 9 and similar:
```bash
$ sudo dnf install git gcc make curl expat-devel fftw-devel openssl-devel python3-devel
$ sudo dnf install httpd redis
$ sudo systemctl enable --now redis
```
For Debian 12 and similar:
```bash
$ sudo apt install git gcc make curl libexpat-dev libfftw3-dev libssl-dev zlib1g-dev
$ sudo apt install python3-dev python3-venv apache2 redis-server
```

Pick the Python interpreter that will run the server.  The makefiles and
the steps below all use it through `PY_BIN`:
```bash
$ export PY_BIN=/usr/bin/python3.12   # Adjust to taste
```

## Get the Source

Clone the packages into sibling directories.  The dasFlex makefile finds
das2C, and optionally das3py, by their relative paths, so keep the
directory names as shown.

```bash
$ mkdir -p git && cd git
$ git clone https://github.com/das-developers/das2C.git
$ git clone https://github.com/das-developers/dasFlex.git

# Optional, only to test against a development version of das3py
$ git clone --recursive https://github.com/das-developers/das3py.git
```
The rest of these instructions start in this `git` directory.

## Build and Test

1. **das2C**

   ```bash
   $ cd das2C
   $ make
   $ make test          # Contacts remote services, okay if some network tests fail
   $ cd ../
   ```
   The first `make` downloads and builds the NASA CDF and SPICE libraries.
   dasFlex needs CDF, since `das3_cdf` produces its CDF output.  SPICE is
   optional for dasFlex; to skip it, add `SPICE=no` to every das2C `make`
   command, including the `install` below.

   To build against a private copy of OpenSSL instead of the system's, add
   `OPENSSL=source` to every das2C `make` command as well.  This needs
   `perl`.  It mostly matters for building portable wheels; a server can
   use the system OpenSSL.

   The dasFlex and das3py makefiles look for das2C in
   `../das2C/build.$(N_ARCH)`.  None of the makefiles needs `N_ARCH` set,
   and it is simplest to leave it unset.  It is picked up from the
   environment, so check with `echo $N_ARCH`.  If it is set, use the same
   value for all three packages, and note that das2C then installs its
   programs in `$PREFIX/bin/$N_ARCH` rather than `$PREFIX/bin`.

2. **das3py (optional)**

   Skip this step to use the das3py release from PyPI.  To test against a
   development version of das3py, build its wheel as described in the
   das3py README:
   ```bash
   $ cd das3py
   $ make PY_BIN=$PY_BIN
   $ make PY_BIN=$PY_BIN test
   $ ls dist/           # Note the wheel name for the next step
   $ cd ../
   ```
   das3py bundles its own pinned copy of das2C.  To build it against the
   sibling das2C checkout instead, add `DAS2C=$PWD/../das2C` to each `make`
   command.

3. **dasFlex**

   ```bash
   $ cd dasFlex
   $ make               # Builds the wheel in dist/
   $ make test
   $ cd ../
   ```
   `make test` creates a test server in `dasFlex/test_srv`.  It makes a
   Python virtual environment there, installs the dasFlex wheel and das3py,
   copies the das2C programs into it, and creates a server root.  Then it
   imports example DSDF files, runs example queries through the CGI
   programs, and checks the output streams with das3py's `das_verify` and
   `das_cdfinfo`.  Some tests contact remote servers.

   By default das3py comes from PyPI.  To use the wheel from step 2
   instead, name it:
   ```bash
   $ make test DAS_WHEEL=../das3py/dist/das3py-3.0.8-cp312-cp312-linux_x86_64.whl
   ```
   Before touching `test_srv`, `make test` checks that `PY_BIN` is the
   same Python version as an existing `test_srv` and as a named wheel, and
   stops with an explanation if not.  To switch Python versions, run
   `make clean` first.  That deletes the test server root along with its
   venv, so copy out anything in `test_srv` you want to keep.

   To test the cache system end to end against a running Redis server:
   ```bash
   $ make cache_test
   ```
   This uses the Redis server named by `WORK_QUEUE_CONN` in
   `test_srv/etc/dasflex.conf`.  If none is reachable it prints SKIP and
   exits successfully.

   After `make test`, `test_srv` is a complete server root that can be used
   for development.

## Install

Decide where your dasFlex code and configuration information will reside.
The example below uses `/var/www/dasflex`, but any location works.  Leaving
your terminal window open through the configuration stage will save
retyping these variables.

```bash
$ export PREFIX=/var/www/dasflex   # Adjust to taste
```

Build and install commands can run without `sudo` if the install directory
is created manually.  The following makes the install directory and sets
its ownership to the current account.  It is locked down after
configuration.
```bash
$ sudo mkdir -p $PREFIX
$ sudo chown $LOGNAME $PREFIX
```

1. Install the das2C programs.  Add any options used to build them, such
   as `SPICE=no` or `OPENSSL=source`:
   ```bash
   $ cd das2C
   $ make PREFIX=$PREFIX install
   $ cd ../
   $ ls $PREFIX/bin
   ```

2. Create a Python virtual environment for the server, so that its
   packages are separate from your system ecosystem:
   ```bash
   $ $PY_BIN -m venv $PREFIX/venv
   $ $PREFIX/venv/bin/python -m pip install --upgrade pip
   ```

3. If you built das3py in step 2 above, install its wheel first:
   ```bash
   $ $PREFIX/venv/bin/python -m pip install das3py/dist/das3py-*.whl
   ```

4. Install dasFlex.  This also installs das3py from PyPI (unless already
   present) and redis-py:
   ```bash
   $ $PREFIX/venv/bin/python -m pip install dasFlex/dist/dasflex-*.whl
   $ ls $PREFIX/venv/bin
   dasflex_cgilog    dasflex_cgimain   dasflex_das2test  dasflex_import
   dasflex_mkroot    dasflex_queue     dasflex_update    dasflex_workd
   das_cdfinfo       das_verify
   # Among a few other items
   ```

## Configure

The software is now installed, but no server is defined yet.  Continue with
the *Server Root Setup* section of the [README](../README.md), which runs
`dasflex_mkroot` and covers `dasflex.conf`, Apache, and testing the server.

When configuration is done, lock down the install area if desired.  The
`cache` subdirectory should be owned by the account that runs asynchronous
data-reduction processing.  That should not be the webserver account or
root; any other account is fine.
```bash
$ sudo chown -R root:root $PREFIX
$ sudo chown $LOGNAME $PREFIX/cache   # i.e. any non-apache, non-root account
```

## Experimental features

A WebSocket daemon for real-time data sources ships with the package but is
not installed as a command and may never be finished.  What exists is
described in [websocket.md](websocket.md).

## Other ways to install

### From Conda (uncommon)

```bash
conda install -c dasdevelopers dasflex
```
