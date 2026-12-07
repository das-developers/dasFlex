"""The data source keys whose names are fixed.

A data source is run with a set of "keys": name = value pairs that fill in
its command templates and decide which of its commands run.  Most keys
belong to one source and mean whatever its reader makes of them.  The few
below mean the same thing for every source on a server, and programs that
never see a web query rely on that: the cache solver, the work daemon and
dasflex_queue turn "time from A to B at 60 s" into keys by these names
without being told how a source spells them.

THE NAMES ARE NOT A SETTING.  The DSDF importer writes them into every
internal.json it makes, hand written source definitions use them, and the
cache finds its range and resolution by them.  A source that used other
names would import and answer queries, but its cache would not be found
and nothing would say why.  So every place that needs one of these names
gets it from this module, and no place spells one out.

For a coordinate X, almost always "time":

   read.X.min     start of the range to read, inclusive
   read.X.max     end of the range to read, exclusive
   bin.X.max      largest bin the output may be averaged into, the
                  resolution
   read.X.inter   spacing of the points to make, for sources that compute
                  their output (ephemeris) and have no resolution of
                  their own

and for any source:

   read.opts        extra arguments handed to the reader as they are
   format.type      kind of output: das, csv, cdf, png, qstream ...
   format.version   major version of that kind, 2 or 3 for das

What a web client calls these is another matter.  Each query convention
(flex, das2, hapi) has its own parameter names and a table in
internal.json, parameters.translate, that maps them to keys.  That
translation happens once, in the web handler.  Nothing below the handler
knows about query parameters.

This module loads nothing, so that the smallest program can use it.
"""

import re

OPTS        = 'read.opts'
FMT_TYPE    = 'format.type'
FMT_VERSION = 'format.version'

TIME = 'time'     # the coordinate nearly every source is read along


def rangeMin(sCoord=TIME):
	"""The key that holds the start of the range along a coordinate."""
	return 'read.%s.min'%sCoord

def rangeMax(sCoord=TIME):
	"""The key that holds the end of the range along a coordinate."""
	return 'read.%s.max'%sCoord

def resolution(sCoord=TIME):
	"""The key that holds the largest allowed bin along a coordinate."""
	return 'bin.%s.max'%sCoord

def interval(sCoord=TIME):
	"""The key that holds the point spacing along a coordinate."""
	return 'read.%s.inter'%sCoord


# Role names as used by the cache solver's coordinate records, and what
# each is called when talking to a person
ROLES = ('min', 'max', 'res', 'inter')

_dRoleFn = {
	'min': rangeMin, 'max': rangeMax, 'res': resolution, 'inter': interval
}

_dRoleAbout = {
	'min':   'start of the %s range',
	'max':   'end of the %s range',
	'res':   '%s resolution',
	'inter': '%s interval between points',
}

_reCoordKey = re.compile(r'^(read|bin)\.([^.]+)\.(min|max|inter)$')


def coordKey(sCoord, sRole):
	"""The key for one role of a coordinate.

	:param sRole: one of ROLES
	"""
	return _dRoleFn[sRole](sCoord)


def coordRole(sKey):
	"""Tell whether a key is one of the fixed coordinate keys.

	:returns: (sCoord, sRole) with sRole one of ROLES, or None for any
	   other key.  Only the shape of the name is looked at, whether a
	   source has such a coordinate is for the caller to know.
	"""
	m = _reCoordKey.match(str(sKey))
	if m is None:
		return None
	(sSect, sCoord, sEnd) = m.groups()
	if sSect == 'bin':
		return (sCoord, 'res') if sEnd == 'max' else None
	return (sCoord, sEnd)


def about(sKey):
	"""A few words on what a fixed key holds, or '' for a key that belongs
	to its source."""
	if sKey == OPTS:        return 'extra arguments for the reader'
	if sKey == FMT_TYPE:    return 'kind of output'
	if sKey == FMT_VERSION: return 'version of the output kind'
	t = coordRole(sKey)
	if t is None:
		return ''
	return _dRoleAbout[t[1]]%t[0]


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.keys

import unittest

class TestKeys(unittest.TestCase):

	def test_names(self):
		# These spellings are in every internal.json on disk
		self.assertEqual(rangeMin(), 'read.time.min')
		self.assertEqual(rangeMax(), 'read.time.max')
		self.assertEqual(resolution(), 'bin.time.max')
		self.assertEqual(interval(), 'read.time.inter')
		self.assertEqual(rangeMin('scet'), 'read.scet.min')
		self.assertEqual((OPTS, FMT_TYPE, FMT_VERSION),
			('read.opts', 'format.type', 'format.version'))

	def test_round_trip(self):
		for sRole in ROLES:
			self.assertEqual(coordRole(coordKey('time', sRole)), ('time', sRole))

	def test_other_keys(self):
		for sKey in ('read.opts', 'read.data', 'bin.time.min', 'format.type',
		             'read.time', 'read.time.min.x', 'xread.time.min'):
			self.assertIsNone(coordRole(sKey), sKey)

	def test_about(self):
		self.assertEqual(about('bin.time.max'), 'time resolution')
		self.assertEqual(about('read.data'), '')


if __name__ == '__main__':
	unittest.main()
