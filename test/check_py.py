#!/usr/bin/env python3
"""Check that the interpreter running this script fits the test server venv.

Run by the makefile as ``$(PY_BIN) test/check_py.py VENV_DIR [WHEEL]``.
Because PY_BIN runs it, the interpreter under test is simply this one;
nothing is probed or parsed to learn its version.

Both mismatches caught here otherwise surface as pip errors that do not
name the interpreter at fault:

1. An existing venv in VENV_DIR built by a different python version.
   ``python -m venv`` over such a venv re-points the interpreter links but
   leaves the old lib/pythonX.Y tree behind, a mixed venv.  The fix is
   ``make clean``, which also deletes the test server root that lives in
   the same directory, so that call is left to a human.

2. A cpXY tagged wheel built for a different python version.  pip only
   says "not a supported wheel on this platform".

Exits 0 when everything fits, 1 with a message on stderr otherwise.  Keep
this stdlib-only and plain enough for any python3 a PY_BIN might name.
"""

import os
import re
import sys

def err(sMsg):
	sys.stderr.write("ERROR: %s\n" % sMsg)

def venvVersion(sVenv):
	"""Return the "X.Y" python version of an existing venv, or None.

	Pythons before 3.11 write "version = X.Y.Z" to pyvenv.cfg, later ones
	may write "version_info = X.Y.Z" instead, so accept both keys.
	"""
	sCfg = os.path.join(sVenv, 'pyvenv.cfg')
	if not os.path.isfile(sCfg):
		return None
	with open(sCfg) as fIn:
		for sLine in fIn:
			m = re.match(r'\s*version(_info)?\s*=\s*(\d+\.\d+)', sLine)
			if m:
				return m.group(2)
	return None

def wheelPyTag(sWheel):
	"""Return the python tag of a wheel file name, e.g. "cp312".

	Counted from the end: an optional build tag between the version and
	the python tag shifts the fields counted from the front.
	"""
	lParts = os.path.basename(sWheel)[:-len('.whl')].split('-')
	if len(lParts) < 5:
		return None
	return lParts[-3]

def main(lArgs):
	if len(lArgs) not in (2, 3):
		err("usage: %s VENV_DIR [WHEEL]" % os.path.basename(lArgs[0]))
		return 1

	sVenv = lArgs[1]
	sWheel = lArgs[2] if len(lArgs) > 2 else None
	sHave = "%d.%d" % sys.version_info[0:2]
	nRet = 0

	sOld = venvVersion(sVenv)
	if sOld and sOld != sHave:
		err("%s holds a python %s venv, but PY_BIN (%s) is python %s.\n"
			"       Either set PY_BIN to a python %s interpreter, or run 'make clean'\n"
			"       to start over.  Note that 'make clean' also deletes the test\n"
			"       server root in %s." % (sVenv, sOld, sys.executable, sHave, sOld, sVenv)
		)
		nRet = 1

	if sWheel:
		if not os.path.isfile(sWheel):
			err("wheel file %s not found" % sWheel)
			return 1

		# Only cpXY tags pin a python version; py3 and abi3 style wheels
		# are left for pip to judge.
		sTag = wheelPyTag(sWheel)
		sWant = "cp%d%d" % sys.version_info[0:2]
		if sTag and re.match(r'cp\d+$', sTag) and sTag != sWant:
			err("%s is built for %s, but PY_BIN (%s) is python %s (%s).\n"
				"       Set PY_BIN to the interpreter that built the wheel." % (
				os.path.basename(sWheel), sTag, sys.executable, sHave, sWant)
			)
			nRet = 1

	return nRet

if __name__ == '__main__':
	sys.exit(main(sys.argv))
