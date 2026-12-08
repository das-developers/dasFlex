# Just pushes commands down to setupuptools

# The python wrecking ball swings again, "setup.py install" is no longer
# supported.  This is a major adjustment.
#
# Going forward we assume that the end user has setup thier path so that
# the command "python" is the version of python desired, most likely from
# a python virtual environment.  Thus the following environment variables
# are no longer used for python3.12:
#
#   N_ARCH
#   PY_VER

# Make sure this matches with pyproject.toml
VERSION:=0.3.1

ifeq ($(PY_BIN),)
PY_BIN=$(shell which python)

ifeq ($(PY_BIN),)
PY_BIN=$(shell which python3)
endif

ifeq ($(PY_BIN),)
$(error Neither python nor python3 were found, set PY_BIN to the path to your python interpreter)
endif
endif

# Directory for the test server
TEST_SRV:=test_srv

# ########################################################################### #
# Try to predict our own wheel name.  This is a fool's game but most standard
# tools will skip this makefile anyway and jump straight to a python -m build
# style command.

PY_MAJ_VER_TOK:=$(shell $(PY_BIN) -c "import sys; print(sys.version_info[0])")

WHEEL_FILE:=dasflex-$(VERSION)-py$(PY_MAJ_VER_TOK)-none-any.whl
VENV_MOD:=venv

# Where test_srv gets das3py.  Left empty, pip resolves the das3py
# requirement in pyproject.toml from PyPI.  To test against a local das3py
# build instead, name its wheel, for example:
#
#   make test DAS_WHEEL=../das3py/dist/das3py-3.0.8-cp312-cp312-linux_x86_64.whl
#
# The wheel is named rather than guessed: a guessed name silently goes
# stale when das3py's version moves, and a quiet fallback to PyPI would
# leave doubt about which das3py the tests actually ran against.  Caveat:
# a named wheel older than the pyproject.toml minimum gets upgraded from
# PyPI when dasflex itself is installed.
DAS_WHEEL=

# Where test_srv gets the das2C stream programs (das2_bin_avgsec, das3_cdf
# and so on).  Left empty, pip resolves the das3-tools requirement in
# pyproject.toml from PyPI and the programs land in test_srv/bin.  Nothing
# is copied from a das2C checkout any more.  To test against a local build
# of the package instead, name its wheel, for example:
#
#   make test TOOLS_WHEEL=../dasPackage/dist/das3_tools-3.0.10-py3-none-manylinux_2_28_x86_64.whl
#
# The same caveat applies as for DAS_WHEEL.
TOOLS_WHEEL=

PIP_ARGS=--isolated --no-python-version-warning

# ########################################################################### #

SRC:= \
__init__.py cmdline.py conf.py duration.py errors.py keys.py \
\
handlers/__init__.py handlers/catalog.py handlers/d3data.py \
handlers/d3form.py handlers/debug.py handlers/directory.py handlers/id.py \
handlers/info.py handlers/intro.py handlers/logo.py handlers/peers.py \
handlers/resource.py handlers/verify.py \
\
scripts/cgimain.py scripts/cgilog.py scripts/wsgimain.py scripts/wsgilog.py \
scripts/websocd.py scripts/cupdate.py \
scripts/das2test.py scripts/mkroot.py scripts/cimport.py \
scripts/queue.py scripts/workd.py \
\
tasks/__init__.py tasks/cachetask.py tasks/keystask.py tasks/queue.py \
\
util/__init__.py util/catalog.py util/convdsdf.py util/formats.py \
\
webutil/__init__.py webutil/auth.py webutil/cache.py webutil/command.py \
webutil/errors.py webutil/mime.py webutil/misc.py webutil/page.py \
webutil/webio.py \
\
root/etc/dasflex.conf.example.in \
root/etc/mime.json.example \
root/etc/das2peers.ini.example.in \
root/etc/dasflex_workd.service.example.in \
root/wsgi/dasflex.wsgi root/wsgi/dasflex_log.wsgi root/wsgi/apache.conf.example.in \
root/Examples/_dirinfo_.dsdf \
root/Examples/UNLICENSE \
root/Examples/Auth/sine.py \
root/Examples/Auth.dsdf.in \
root/Examples/Params/reader.py \
root/Examples/Params.dsdf.in \
root/Examples/Params/themis_data/CAA_EST_UG_STA_v36.pdf \
root/Examples/Params/themis_data/tha_l3_sm_20080629_171151_20080629_171152_burst_v01.cdf \
root/Examples/Random/reader.py \
root/Examples/Random.dsdf.in \
root/Examples/Model.dsdf.in \
root/Examples/Model/reader.py \
root/Examples/Chirp.dsdf.in \
root/Examples/Chirp/reader.py \
root/Examples/Das1.dsdf.in \
root/Examples/Das1/reader.py \
root/Examples/Das1/cassini_jupiter_2000-12-30.bin \
root/Examples/Spectra/reader.sh.in \
root/Examples/Spectra.dsdf.in \
root/Examples/Waveform/reader.py \
root/Examples/Waveform.dsdf.in \
root/Examples/Waveform/vgr_data/example_wfrm-spectra.png \
root/Examples/Waveform/vgr_data/PDSFORMAT.LBL \
root/Examples/Waveform/vgr_data/VG1_1979-03-01_12-26-11-956.DAT \
root/Examples/Waveform/vgr_data/VG1_1979-03-01_12-27-47-956.DAT \
root/Examples/Waveform/vgr_data/VG1_1979-03-01_12-26-59-956.DAT \
root/Examples/Waveform/vgr_data/VG1_1979-03-01_12-28-35-956.DAT \
root/Examples/Waveform/vgr_data/WFENGHDR.FMT \
root/Examples/Waveform/vgr_data/WFROWPFX.FMT \

SRC_FILES:=$(patsubst %,src/dasflex/%,$(SRC)) pyproject.toml MANIFEST.in

SCRIPTS:=websocd cupdate das2test mkroot cimport queue workd
SCRIPT_MOD:=$(patsubst %,dasflex.scripts.%,$(SCRIPTS))

# ########################################################################### #

.PHONY: build test test_srv test_dsdf cache_test install distclean clean dist

# We have no C-code here, easy to guess the wheelfile name (until some new
# fad takes over)
build: dist/$(WHEEL_FILE)

dist/$(WHEEL_FILE):$(SRC_FILES) build_venv/.complete
	build_venv/bin/python -m build

# The stamp, not the interpreter, satisfies make: the bare interpreter
# path also exists when the venv was made but pip failed, and such a
# half-made venv must not look finished.
build_venv/.complete:
	$(PY_BIN) -m $(VENV_MOD) build_venv
	build_venv/bin/python -m pip install build
	touch $@

# Make sure top level scripts can at least run well enough to print their help
# text, then run the unit tests.
#
# check_py.py first stops on an interpreter mismatch with an existing
# test_srv venv or with DAS_WHEEL; both otherwise show up later as pip
# errors that don't name the interpreter at fault.
#
# Each wheel is installed twice.  pip skips a wheel whose version is
# already installed, so between version bumps a plain install leaves
# stale code in test_srv.  The first install pulls in dependencies, the
# second (--no-deps) forces in the freshly built wheel.  A single
# --force-reinstall with deps would also reinstall every dependency,
# replacing a local DAS_WHEEL das3py with the PyPI one.  A TOOLS_WHEEL
# is handled the same way.
test_srv:dist/$(WHEEL_FILE)
	$(PY_BIN) test/check_py.py $(TEST_SRV) $(DAS_WHEEL)
	$(PY_BIN) -m $(VENV_MOD) $(TEST_SRV)
ifneq ($(DAS_WHEEL),)
	./test_srv/bin/python -m pip install $(PIP_ARGS) $(abspath $(DAS_WHEEL))
	./test_srv/bin/python -m pip install $(PIP_ARGS) --force-reinstall --no-deps $(abspath $(DAS_WHEEL))
endif
ifneq ($(TOOLS_WHEEL),)
	./test_srv/bin/python -m pip install $(PIP_ARGS) $(abspath $(TOOLS_WHEEL))
	./test_srv/bin/python -m pip install $(PIP_ARGS) --force-reinstall --no-deps $(abspath $(TOOLS_WHEEL))
endif
	./test_srv/bin/python -m pip install $(PIP_ARGS) dist/$(WHEEL_FILE)
	./test_srv/bin/python -m pip install $(PIP_ARGS) --force-reinstall --no-deps dist/$(WHEEL_FILE)
	@for MOD in $(SCRIPT_MOD) ; do ./test_srv/bin/python -m $$MOD -h ; done
	./test_srv/bin/python -m unittest dasflex.webutil.auth dasflex.webutil.webio \
	   dasflex.webutil.cache dasflex.tasks.queue dasflex.tasks.cachetask \
	   dasflex.tasks.keystask dasflex.scripts.workd dasflex.scripts.queue \
	   dasflex.scripts.das2test dasflex.keys dasflex.cmdline \
	   dasflex.util.catalog
	./test_srv/bin/dasflex_mkroot $(PWD)/test_srv BUILD_HOST
	@# The example config ships with the work queue off; cache_test needs it on
	sed -i 's/^#\(WORK_QUEUE_\(BROKER\|CONN\) *=\)/\1/' test_srv/etc/dasflex.conf

# Test importing DSDF files
test_dsdf:
	./test_srv/bin/dasflex_import -o tmp -c test_srv/etc/dasflex.conf -d test test/Juno/Ephemeris/Jovicentric.dsdf
	./test_srv/bin/dasflex_import -I -c test_srv/etc/dasflex.conf -d test
	./test_srv/bin/dasflex_import -I -c test_srv/etc/dasflex.conf -d test_srv/dsdf
	./test_srv/bin/dasflex_update -c $(PWD)/test_srv/etc/dasflex.conf

# Test legacy queries
test_das2:
	./test/cgi_main.sh >/dev/null
	./test/cgi_main.sh "" "server=list"

# Test new flexible queries
test_forms:
	./test/cgi_main.sh "/source/juno.html" > /dev/null
	./test/cgi_main.sh "/source/juno/wav/survey.html" > /dev/null
	./test/cgi_main.sh "/source/juno/ephemeris/jovicentric.html" > /dev/null
	./test/cgi_main.sh "/source/examples/random.html" > /dev/null
	./test/cgi_main.sh "/source/voyager/2/pws/specanalyzer-4s-efield.html" > /dev/null
	mkdir -p test_data

test_random:
	./test/cgi_main.sh /source/examples/random/flex read.time.min=2025-01-01 read.time.max=2025-02-01 > test_data/random.d2t
	./test_srv/bin/python test/cut_http_hdrs.py test_data/random.d2t
	./test_srv/bin/das_verify test_data/random.d2t

test_model:
	./test/cgi_main.sh /source/examples/model/flex read.time.inter=1800 read.time.min=2026-03-01 read.time.max=2026-03-04 > test_data/model.d2t
	./test_srv/bin/python test/cut_http_hdrs.py test_data/model.d2t
	./test_srv/bin/das_verify test_data/model.d2t

# A das1 reader, run and converted by das2_from_das1
test_das1:
	./test/cgi_main.sh /source/examples/das1/flex read.time.inter=1200 read.time.min=2000-12-30 read.time.max=2000-12-31 > test_data/das1.d2s
	./test_srv/bin/python test/cut_http_hdrs.py test_data/das1.d2s
	./test_srv/bin/das_verify test_data/das1.d2s

test_avg:
	./test/cgi_main.sh /source/examples/spectra/flex bin.time.max=10 read.time.min=1979-03-01T12:26:11 read.time.max=1979-03-01T12:29:24 > test_data/spectra.d2s
	./test_srv/bin/python test/cut_http_hdrs.py test_data/spectra.d2s
	./test_srv/bin/das_verify test_data/spectra.d2s

test_csv:
	./test/cgi_main.sh /source/examples/random/flex format.type=csv read.time.min=2025-01-01 read.time.max=2025-02-01 > test_data/random.csv
	./test_srv/bin/python test/cut_http_hdrs.py test_data/random.csv
	# no csv verify

test_cdf:
	./test/cgi_main.sh /source/examples/waveform/flex format.type=cdf read.time.min=1979-03-01T12:26:11 read.time.max=1979-03-01T12:29:24 > test_data/waveform.cdf
	./test_srv/bin/python test/cut_http_hdrs.py test_data/waveform.cdf
	./test_srv/bin/das_cdfinfo test_data/waveform.cdf

test_data: test_random test_model test_das1 test_avg test_csv test_cdf

# End-to-end cache spot check: push a task for the builtin spectra
# example, drain it with the worker, verify the block on disk.  Needs
# a reachable redis broker (WORK_QUEUE_CONN in test_srv's conf); skips
# politely when there is none so offline builds stay green.
cache_test:
	./test/cache_test.sh

test:test_srv test_dsdf test_das2 test_forms test_data

install:
	@$(PY_BIN) -m pip uninstall -y ./dist/$(WHEEL_FILE)
	$(PY_BIN) -m pip install --pre ./dist/$(WHEEL_FILE)

distclean:
	-rm -r dist build_venv test_srv test_data

clean:
	-rm -r build_venv test_srv test_data
