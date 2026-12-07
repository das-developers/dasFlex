"""The keys task: tell someone which keys a data source takes.

dasflex_queue runs on machines that can reach redis and nothing else, so it
can not read a source's definition to find out what a build request for it
may say.  It asks instead, with a request of type "keys", and the work
daemon, which does have the catalog, answers through the task record.

The answer is made for a person about to type a cache build request.  It
lists the keys that shape cache blocks, not the ones that only steer a
converter to CSV or text after the cache: those never reach a cached
stage, and giving one in a build request changes nothing.
"""

from dasflex import keys as K
from dasflex.tasks.cachetask import loadSource, presetNames
from dasflex.webutil import cache as C


def _cachedStage(dCmd):
	"""True for a command whose output can be kept in cache blocks: one
	that writes a binary das stream, or says nothing about its output.
	The same rule as C.boundaryIndex(), which is the one that decides."""
	if 'output' not in dCmd:
		return True
	dOut = dCmd['output']
	return (dOut.get('type') == 'das') and (dOut.get('variant') != 'text')


def describe(fLog, sLid, dSrc, dIface):
	"""List the keys a source's cached stages look at.

	Which keys a source takes is written nowhere but in its command
	templates and their activation rules, so those are read.  A fixed key
	(dasflex/keys.py) is listed only if a template uses it: a source with
	no averaging stage has no resolution key, and so on.

	:returns: a dictionary for dasflex_queue to print::

	      { "source": "examples/spectra",
	        "levels": ["0.25 s", "60 s"],
	        "keys": [ { "key": "read.time.min", "role": "min",
	                    "about": "start of the time range",
	                    "note": "" }, ... ],
	        "presets": { "flex": {"format.type": "das", ...}, ... } }

	   "role" is min, max or res for a key the daemon sets from the range
	   and resolution of a request, else empty.  "note" says so when giving
	   the key keeps a request out of the cache.
	"""
	dCmds = dSrc.get('commands', {})
	setNames = C.paramsInStages(
		[dCmds[s] for s in dCmds if _cachedStage(dCmds[s])])

	lCoords = C.coordRoles(fLog, dIface)
	dCache = dSrc.get('cache', {})
	dMnems = dCache.get('mnemonics', {})

	# In the order a person thinks of them: the range, the resolution, the
	# source's own keys, the output format
	def _order(sKey):
		t = K.coordRole(sKey)
		if t is not None:
			return (0, t[0], K.ROLES.index(t[1]))
		if sKey.startswith('format.'):
			return (2, sKey, 0)
		return (1, sKey, 0)

	lKeys = []
	for sKey in sorted(setNames, key=_order):
		dKey = {'key': sKey, 'about': K.about(sKey), 'role': '', 'note': ''}
		t = K.coordRole(sKey)
		if (t is not None) and (t[0] in [d['name'] for d in lCoords]):
			if t[1] == 'inter':
				dKey['note'] = 'a request that gives it is not cached'
			else:
				dKey['role'] = t[1]
		elif not sKey.startswith('format.'):
			if C.mnemonic(dMnems, sKey) is None:
				dKey['note'] = ('has no letter in the cache settings, a '
				                'request that gives it is not cached')
		lKeys.append(dKey)

	dDefaults = dSrc.get('parameters', {}).get('defaults', {})
	return {
		'source': sLid.strip('/').lower(),
		'levels': [str(d['res'][0]) for d in dCache.get('blockSets', [])
		           if d.get('res')],
		'keys': lKeys,
		'presets': dict((s, dDefaults[s]) for s in presetNames(dSrc)),
	}


class Task(object):
	"""One "keys" request.  See scripts/workd.py for what a task class has
	to provide."""

	def __init__(self, fLog, dConf, dReq, report=None):
		self.fLog = fLog
		self.dConf = dConf
		self.dReq = dReq

	def shutdown(self):
		pass     # over in a moment either way

	def run(self):
		"""
		:returns: {'ok': True, 'error': '', 'result': see describe()}
		:raises: NotFoundError if there is no such source, ServerError if
		   its definition can not be read.
		"""
		sLid = self.dReq['source']
		(dSrc, dIface) = loadSource(self.fLog, self.dConf, sLid)
		return {'ok': True, 'error': '',
		        'result': describe(self.fLog, sLid, dSrc, dIface)}


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.tasks.keystask

import unittest
from copy import deepcopy


class _TestLog(object):
	def write(self, sMsg): pass


class TestDescribe(unittest.TestCase):

	def _describe(self, dSrc=None):
		return describe(_TestLog(), 'Examples/Spectra',
			dSrc if dSrc is not None else C._dTestSrc, C._dTestIface)

	def test_keys_of_the_cached_stages(self):
		dOut = self._describe()
		self.assertEqual(dOut['source'], 'examples/spectra')
		self.assertEqual([d['key'] for d in dOut['keys']], [
			'read.time.min', 'read.time.max', 'bin.time.max', 'read.opts',
			'format.type', 'format.version'])
		# format.serial only steers the text converter, after the cache
		self.assertEqual([d['role'] for d in dOut['keys']],
			['min', 'max', 'res', '', '', ''])
		self.assertEqual(dOut['keys'][3]['about'],
			'extra arguments for the reader')

	def test_levels_and_presets(self):
		dOut = self._describe()
		self.assertEqual(dOut['levels'], ['0.25 s', '60 s'])
		self.assertEqual(sorted(dOut['presets']), ['das2', 'flex'])
		self.assertEqual(dOut['presets']['flex'],
			{'format.type':'das', 'format.version':'2'})

	def test_fixed_keys_only_where_used(self):
		dSrc = deepcopy(C._dTestSrc)
		del dSrc['commands']['das_average']
		lKeys = [d['key'] for d in self._describe(dSrc)['keys']]
		self.assertNotIn('bin.time.max', lKeys)
		self.assertNotIn('read.time.inter', lKeys)

	def test_keys_that_keep_a_request_out_of_the_cache(self):
		dSrc = deepcopy(C._dTestSrc)
		dSrc['commands']['das2_reader']['template'] += \
			' #[read.time.inter#@#] #[read.data#@#]'
		dNote = dict((d['key'], d['note']) for d in self._describe(dSrc)['keys'])
		self.assertIn('not cached', dNote['read.time.inter'])
		self.assertIn('no letter', dNote['read.data'])
		self.assertEqual(dNote['read.opts'], '')

	def test_source_without_a_cache(self):
		dSrc = deepcopy(C._dTestSrc)
		del dSrc['cache']
		self.assertEqual(self._describe(dSrc)['levels'], [])


if __name__ == '__main__':
	unittest.main()
