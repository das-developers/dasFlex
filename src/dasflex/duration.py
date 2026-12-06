"""Durations written the way people write them in config files: "60 s",
"0.25s", "2 weeks".

Shared by the cache solver, where a duration names a cache resolution, and
by the work queue, where one sets how long task records are kept.  It is a
module of its own so that the queue does not have to load the solver to
read one setting.

Months and years are deliberately missing.  They are not fixed lengths of
time, so they can be the size of a cache block but not a resolution or a
time to live.
"""

import re

from . import errors as E

# Seconds per unit.  The cache solver turns resolutions into file names
# (60 s -> bin-60s), so a spelling accepted here stays accepted for as long
# as cache files made under it exist: add entries, do not change them.
UNIT_SEC = {
	's':1.0, 'sec':1.0, 'second':1.0, 'seconds':1.0,
	'ms':0.001, 'millisec':0.001, 'millisecond':0.001, 'milliseconds':0.001,
	'min':60.0, 'minute':60.0, 'minutes':60.0,
	'h':3600.0, 'hr':3600.0, 'hour':3600.0, 'hours':3600.0,
	'd':86400.0, 'day':86400.0, 'days':86400.0,
	'week':604800.0, 'weeks':604800.0,
}


def parse(sVal):
	"""Split a duration string like '600 s' or '0.25s' into value and unit.

	:param sVal: the duration text, a number followed by a unit word.
	:returns: (float, str) the value and the unit text as written.
	:raises: ServerError if the text does not parse.
	"""
	m = re.fullmatch(r'\s*([0-9][0-9.eE+\-]*)\s*([a-zA-Z]+)\s*', str(sVal))
	if not m:
		raise E.ServerError("Can't parse duration '%s' (expect NUMBER UNIT)"%sVal)
	try:
		rVal = float(m.group(1))
	except ValueError:
		raise E.ServerError("Bad number in duration '%s'"%sVal)
	return (rVal, m.group(2))


def toSec(sVal):
	"""Convert a duration string with a time unit to seconds.

	:raises: ServerError for unknown units, including month and year.
	"""
	(rVal, sUnit) = parse(sVal)
	sLow = sUnit.lower()
	if sLow not in UNIT_SEC:
		raise E.ServerError("Unknown time unit '%s' in duration '%s'"%(sUnit, sVal))
	return rVal * UNIT_SEC[sLow]
