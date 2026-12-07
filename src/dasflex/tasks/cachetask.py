"""The cache task: build the cache block files one request asks for.

A "cache" request names a data source, a time range, a resolution and the
query parameters (the form is described in tasks/queue.py).  This module
turns one such request into block files on disk.

What it knows: data sources, reader pipelines and block files.  What it
does not know: where requests come from, or that redis exists.  Progress
is passed to a small "report" object handed in by the caller.  The work
daemon (scripts/workd.py) supplies one that writes to the task record;
tests and direct use pass none.

How a request is carried out:

  - The reader command is worked out when the request is RUN, from the
    data source definition as it is at that moment, by the same code the
    web server uses for a live query (webutil/command.py).  There is one
    command line generator with two callers, so what lands in a block is
    what a client asking for that block's range would have been sent.

  - One block is one run of the pipeline.  Output goes to a temporary
    name and is renamed only if every stage of the pipeline succeeded, so
    a file under a block's real name is always complete.

  - After the rename the file's modification time is set back to the
    moment the pipeline STARTED.  A block's time stamp then means "holds
    nothing newer than this".  If the source data changed while the block
    was being built, the block looks older than the change and is built
    again; the other way round it would wrongly look up to date.

  - A block that exists is skipped.  A request may carry "ifOlderThan", a
    UTC time: then blocks stamped before that time are built again, which
    is how a refresh after new data arrives is asked for.  Either way,
    running the same request twice does no harm, and a request cut short
    can simply be run again.

  - Blocks outside the source's valid range, and blocks that start after
    the present moment, are not built whoever asks.  The cache solver
    leaves them out for a web query and for a request typed in by hand
    alike, and here they are counted as skipped.  A mistyped year can not
    fill the disk with empty files.
"""

import glob
import os
import signal
import subprocess
import time

from os.path import join as pjoin

from dasflex import conf
from dasflex import errors as E
from dasflex.tasks.queue import parseUtc
from dasflex.webutil import cache as C
from dasflex.webutil import command

# A temporary file this old belongs to a worker that died, see _sweepTemp
STALE_TEMP_SECS = 24*3600


# ########################################################################## #

def loadSource(fLog, dConf, sLocalId):
	"""Load the two files that define a data source in the catalog.

	internal.json holds the commands and the cache settings, flex.json the
	query interface clients see.  They are written together by the catalog
	tools and were once a single file; the split only keeps server
	internals out of what is published.  So one without the other is a
	broken source, not a source with defaults.

	:returns: (dSrc, dIface) parsed dictionaries.
	:raises: NotFoundError when the source does not exist, ServerError when
	   a file can not be parsed.
	"""
	sDir = pjoin(dConf['DATASRC_ROOT'], 'root', sLocalId.strip('/').lower())
	lOut = []
	for sName in ('internal.json', 'flex.json'):
		sPath = pjoin(sDir, sName)
		if not os.path.isfile(sPath):
			raise E.NotFoundError("No %s for source '%s' (looked at %s)"%(
				sName, sLocalId, sPath))
		try:
			lOut.append(conf.loadJson(sPath))
		except (ValueError, OSError) as e:
			raise E.ServerError("Can't read %s: %s"%(sPath, str(e)))
	fLog.write("   INFO: Loaded %s/{internal,flex}.json"%sDir)
	return (lOut[0], lOut[1])


class _NoReport(object):
	"""Stands in when nobody is listening for progress."""
	def start(self, nSteps): pass
	def progress(self, nDone, nSkipped, nFailed, sNote=''): pass


# ########################################################################## #

class Task(object):
	"""One cache request being carried out.

	The work daemon makes one of these for each request of type "cache":

	   task = Task(fLog, dConf, dReq, report)
	   dSummary = task.run()

	and calls task.shutdown() from its signal handler if it is told to stop
	while run() is busy.
	"""

	def __init__(self, fLog, dConf, dReq, report=None):
		"""
		:param fLog: something with a write(text) method
		:param dConf: the dasflex.conf dictionary
		:param dReq: the request, already checked for form by the queue
		:param report: an object with start(nSteps) and
		   progress(nDone, nSkipped, nFailed, sNote), or None
		"""
		self.fLog = fLog
		self.dConf = dConf
		self.dReq = dReq
		self.report = report if report is not None else _NoReport()
		self.proc = None        # the pipeline that is running, if any
		self.bStop = False

	def shutdown(self):
		"""Stop as soon as possible.  Safe to call from a signal handler.

		The block in progress is given up: its pipeline is ended and its
		temporary file removed.  run() then raises CancelOp.  A month long
		block can take hours, and a daemon that is being stopped does not
		have hours.
		"""
		self.bStop = True
		proc = self.proc
		if (proc is not None) and (proc.poll() is None):
			try:
				os.killpg(proc.pid, signal.SIGTERM)
			except OSError:
				pass     # ended on its own in the meantime

	# ..................................................................... #

	def _expand(self):
		"""Work out where this request's blocks go and how to make them.

		:returns: (sol, dParams, rOlder).  sol is the cache solver's answer,
		   dParams the query parameters in the server's own names, rOlder
		   the ifOlderThan time in seconds since 1970 or None.
		:raises: DasError subtypes if the request can not be carried out.
		"""
		(fLog, dConf, dReq) = (self.fLog, self.dConf, self.dReq)

		sLid = dReq['source']
		(dSrc, dIface) = loadSource(fLog, dConf, sLid)
		sConv = dReq.get('convention', 'flex')

		dParams = C.internalParams(fLog, dSrc, sConv, dict(dReq.get('params', {})))

		lCoords = C.coordRoles(fLog, dIface)
		if len(lCoords) != 1:
			raise E.TodoError("Cache builds over more than one coordinate "
			                  "are not implemented")
		dCoord = lCoords[0]

		# The request names a cache level by its resolution.  Set the
		# source's own resolution parameter to match, so that the pipeline
		# gets the right argument for its averaging stage, or no averaging
		# stage at all for full resolution blocks.
		dCache = dSrc.get('cache', {})
		lSets = C.blockSets(fLog, dCache, lCoords)
		dSet = C.blockSetByRes(fLog, lSets, lCoords, dReq['res'])
		if dSet is None:
			raise E.QueryError("Source '%s' has no cache level with "
			                   "resolution '%s'"%(sLid, dReq['res']))

		sResParam = dCoord['res']
		sSetRes = str(dSet['res'][0])
		if sSetRes.strip().lower() == 'intrinsic':
			if sResParam and sResParam in dParams:
				del dParams[sResParam]
		else:
			if not sResParam:
				raise E.QueryError("Source '%s' has no resolution parameter "
				                   "but the cache level is '%s'"%(sLid, sSetRes))
			rSec = C.durToSec(sSetRes)
			dParams[sResParam] = '%d'%int(rSec) if rSec == int(rSec) else repr(rSec)

		sCoord = dCoord['name']
		dRanges = dReq['ranges']
		if sCoord not in dRanges:
			raise E.QueryError("Request gives no range for coordinate "
			                   "'%s'"%sCoord)
		dParams[dCoord['min']] = str(dRanges[sCoord][0])
		dParams[dCoord['max']] = str(dRanges[sCoord][1])

		sol = C.solve(fLog, dConf, sLid, dSrc, dIface, dParams, sConv)
		if not sol.cacheable:
			raise E.QueryError("Request is not cacheable: %s"%sol.reason)
		if not C.sameRes(str(sol.dBlockSet['res'][0]), dReq['res']):
			raise E.ServerError(
				"The request asks for resolution '%s' but for these "
				"parameters the source's cache settings give '%s'"%(
				dReq['res'], sol.dBlockSet['res'][0]))

		rOlder = None
		if 'ifOlderThan' in dReq:
			rOlder = parseUtc(dReq['ifOlderThan'])

		return (sol, dParams, rOlder)

	def _sweepTemp(self, sPath):
		"""Remove temporary files left for this block by workers that died.

		A worker that is killed outright can not clean up.  Its temporary
		file has that worker's process id in the name, so nobody would ever
		write over it.  Anything a day old is not being written any more.
		"""
		rNow = time.time()
		for sOld in glob.glob(glob.escape(sPath) + '.*.tmp'):
			try:
				if rNow - os.path.getmtime(sOld) > STALE_TEMP_SECS:
					os.remove(sOld)
					self.fLog.write("   INFO: removed stale %s"%sOld)
			except OSError:
				pass

	def _buildBlock(self, sol, dParams, dtBeg):
		"""Run the pipeline for one block and put the file in place.

		:returns: True when the block file is in place.
		:raises: CancelOp if shutdown() was called meanwhile.
		"""
		fLog = self.fLog
		sPath = sol.blockPath(dtBeg)
		dtEnd = C.nextBlock(dtBeg, sol.sField, sol.nBlock)

		dBlk = dict(dParams)
		dCoord = sol.lCoords[0]
		dBlk[dCoord['min']] = str(dtBeg)[:19]
		dBlk[dCoord['max']] = str(dtEnd)[:19]

		# Only the stages whose output is kept in the cache.  Converters to
		# text, CSV and so on run after the cache when a client asks.
		sCmd = command.pipeline(fLog, sol.lCmds[:sol.iBound+1], dBlk)

		os.makedirs(os.path.dirname(sPath), exist_ok=True)
		self._sweepTemp(sPath)

		# The process id in the name: two workers that are handed the same
		# block each write their own file, and the last rename wins whole.
		sTmp = '%s.%d.tmp'%(sPath, os.getpid())

		# Taken before the reader starts, see the module comment on what a
		# block's modification time means
		rStart = time.time()

		fLog.write("   Exec: %s > %s"%(sCmd, sTmp))
		try:
			with open(sTmp, 'wb') as fOut:
				# pipefail: without it a pipeline's exit status is that of
				# its LAST stage.  A reader that dies half way feeding an
				# averager that ends normally would count as a success and
				# a short block would be kept.  A live query does not need
				# this, the client is sent the error; a file has nobody to
				# tell.
				#
				# A process group of its own, so that shutdown() can end
				# every stage with one signal.
				self.proc = subprocess.Popen(
					'set -o pipefail; %s'%sCmd, shell=True, stdout=fOut,
					stderr=subprocess.PIPE, executable='/bin/bash',
					start_new_session=True)
				(_, xErr) = self.proc.communicate()
				nRet = self.proc.returncode
				self.proc = None

			for sLine in xErr.decode('utf-8', 'replace').split('\n'):
				if sLine.strip():
					fLog.write("   (block) %s"%sLine.rstrip())

			if self.bStop:
				raise E.CancelOp("Stopped while building block %s"%str(dtBeg)[:19])

			if nRet != 0:
				fLog.write("   ERROR: pipeline returned %d for block %s"%(
					nRet, str(dtBeg)[:19]))
				return False

			os.rename(sTmp, sPath)
			os.utime(sPath, (rStart, rStart))
			return True
		finally:
			self.proc = None
			if os.path.isfile(sTmp):
				try:
					os.remove(sTmp)
				except OSError:
					fLog.write("   WARNING: could not remove %s"%sTmp)

	def run(self):
		"""Build every block the request covers that is missing or stale.

		:returns: a summary dictionary: source, res, blocksTotal,
		   blocksDone, blocksSkipped, blocksFailed, ok (True if none
		   failed) and error (a line of text, empty if ok).
		:raises: DasError subtypes when the request can not be carried out
		   at all, CancelOp when stopped part way by shutdown().
		"""
		(sol, dParams, rOlder) = self._expand()
		nTotal = len(sol.lStarts) + sol.nOutside
		self.report.start(nTotal)

		nDone = nFail = 0
		nSkip = sol.nOutside
		for dtBeg in sol.lStarts:
			if self.bStop:
				raise E.CancelOp("Stopped before block %s"%str(dtBeg)[:19])

			sPath = sol.blockPath(dtBeg)
			if os.path.isfile(sPath) and \
			   (rOlder is None or os.path.getmtime(sPath) >= rOlder):
				nSkip += 1
			else:
				if self._buildBlock(sol, dParams, dtBeg):
					nDone += 1
				else:
					nFail += 1
			self.report.progress(nDone, nSkip, nFail, str(dtBeg)[:19])

		# The last note on the task's record says why, or an admin looking
		# at "0 of 31 completed (31 skipped)" is left to guess
		if sol.nOutside > 0:
			self.report.progress(nDone, nSkip, nFail,
				"%d block(s) outside the valid range of the source, or after "
				"now, were not built"%sol.nOutside)

		self.fLog.write("   INFO: %d built, %d skipped, %d failed of %d blocks"%(
			nDone, nSkip, nFail, nTotal))
		return {
			'source': sol.sSource, 'res': self.dReq['res'],
			'blocksTotal': nTotal, 'blocksDone': nDone,
			'blocksSkipped': nSkip, 'blocksFailed': nFail,
			'blocksOutside': sol.nOutside,
			'ok': (nFail == 0),
			'error': '' if nFail == 0 else '%d of %d blocks failed'%(nFail, nTotal),
		}


def runRequest(fLog, dConf, dReq, report=None):
	"""Carry out one cache request, for callers with no need to stop it."""
	return Task(fLog, dConf, dReq, report).run()


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.tasks.cachetask
#
# The reader in these tests is /bin/echo and the averager is sed, so the
# whole path from request to block file really runs, in a temporary
# directory.

import json
import shutil
import tempfile
import unittest


class _TestLog(object):
	def __init__(self):     self.lLines = []
	def write(self, sMsg):  self.lLines.append(str(sMsg))
	def text(self):         return '\n'.join(self.lLines)


_dTaskSrc = {
	'parameters': {
		'defaults': { 'flex': {'format.type':'das', 'format.version':'2'} },
	},
	'commands': {
		'reader': {
			'label':'Reader', 'order':1,
			'template':'/bin/echo RAW #[read.time.min] #[read.time.max] #[read.opts#@#]',
			'output':{'type':'das','version':'2'},
			'activation':[{'key':'read.time.min'}],
		},
		'binner': {
			'label':'Binner', 'order':3,
			'template':'/bin/sed -e s/RAW/BIN#[bin.time.max]/',
			'activation':[{'key':'bin.time.max','value':0,'compare':'gt'}],
			'input':{'type':'das','version':'2'},
			'output':{'type':'das','version':'2'},
		},
	},
	'cache': {
		'mnemonics': { 'read.opts':'o' },
		'blockSets': [
			{'blocks':['1 day'],  'res':['600 s']},
			{'blocks':['1 hour'], 'res':['intrinsic']},
		],
		'cacheSets': [ {'policy':'keep'} ],
	},
}

_dTaskIface = {
	'interface': { 'coords': { 'time': { 'props': {
		'min': {'set':{'param':'read.time.min'}},
		'max': {'set':{'param':'read.time.max'}},
		'res': {'units':'s', 'set':{'param':'bin.time.max'}},
	}}}}
}


def _mkReq(**dOver):
	dReq = {
		'type':'cache', 'source':'test/echosrc',
		'ranges': {'time': ['2026-09-27T00:00:00', '2026-09-29T00:00:00']},
		'res':'600 s', 'params': {'read.opts':'OptA'},
		'convention':'flex',
	}
	dReq.update(dOver)
	return dReq


class TestCacheTask(unittest.TestCase):

	def setUp(self):
		self.fLog = _TestLog()
		self.sTmp = tempfile.mkdtemp(prefix='cachetask_test_')
		sSrcDir = pjoin(self.sTmp, 'catalog', 'root', 'test', 'echosrc')
		os.makedirs(sSrcDir)
		with open(pjoin(sSrcDir, 'internal.json'), 'w') as f:
			json.dump(_dTaskSrc, f)
		with open(pjoin(sSrcDir, 'flex.json'), 'w') as f:
			json.dump(_dTaskIface, f)
		self.dConf = {
			'CACHE_ROOT': pjoin(self.sTmp, 'cache'),
			'DATASRC_ROOT': pjoin(self.sTmp, 'catalog'),
			'WORK_RECORD_TTL': '2 weeks',
		}

	def tearDown(self):
		shutil.rmtree(self.sTmp, ignore_errors=True)

	def test_binned_build(self):
		dSum = runRequest(self.fLog, self.dConf, _mkReq())
		self.assertEqual(dSum['blocksTotal'], 2, self.fLog.text())
		self.assertEqual(dSum['blocksDone'], 2)
		self.assertEqual(dSum['blocksFailed'], 0)
		sBlk = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09', '2026-09-27_bin-600s.d2s')
		self.assertTrue(os.path.isfile(sBlk), self.fLog.text())
		with open(sBlk) as f:
			sBody = f.read().strip()
		# the realized pipeline saw block-snapped coordinates and the
		# blockSet resolution, exactly as a live miss would have
		self.assertEqual(sBody,
			'BIN600 2026-09-27T00:00:00 2026-09-28T00:00:00 OptA')
		# no temp droppings
		lLeft = [s for s in os.listdir(os.path.dirname(sBlk))
		         if s.endswith('.tmp')]
		self.assertEqual(lLeft, [])

	def test_skip_is_idempotent(self):
		runRequest(self.fLog, self.dConf, _mkReq())
		dSum = runRequest(self.fLog, self.dConf, _mkReq())
		self.assertEqual(dSum['blocksSkipped'], 2)
		self.assertEqual(dSum['blocksDone'], 0)

	def test_if_older_than(self):
		from datetime import datetime, timezone
		runRequest(self.fLog, self.dConf, _mkReq())
		sBlk = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09', '2026-09-27_bin-600s.d2s')
		rMtime = os.path.getmtime(sBlk)

		def _wire(rEpoch):
			return datetime.fromtimestamp(rEpoch, timezone.utc).strftime(
				'%Y-%m-%dT%H:%M:%SZ')

		# horizon after the stamp: the blocks look stale, rebuild
		dSum = runRequest(self.fLog, self.dConf,
			_mkReq(ifOlderThan=_wire(rMtime + 10)))
		self.assertEqual(dSum['blocksDone'], 2)
		self.assertEqual(dSum['blocksSkipped'], 0)

		# horizon before the stamp: fresh enough, skip
		rMtime = os.path.getmtime(sBlk)
		dSum = runRequest(self.fLog, self.dConf,
			_mkReq(ifOlderThan=_wire(rMtime - 10)))
		self.assertEqual(dSum['blocksSkipped'], 2)
		self.assertEqual(dSum['blocksDone'], 0)

	def test_mtime_is_pipeline_start(self):
		rBefore = time.time()
		runRequest(self.fLog, self.dConf, _mkReq())
		sBlk = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09', '2026-09-27_bin-600s.d2s')
		rM = os.path.getmtime(sBlk)
		self.assertGreaterEqual(rM, rBefore - 1.0)
		self.assertLessEqual(rM, time.time() + 1.0)

	def test_intrinsic_build(self):
		dReq = _mkReq(res='intrinsic',
			ranges={'time': ['2026-09-27T00:00:00', '2026-09-27T03:00:00']})
		dSum = runRequest(self.fLog, self.dConf, dReq)
		self.assertEqual(dSum['blocksTotal'], 3)
		sBlk = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09', '27',
			'2026-09-27T00_intrinsic.d2s')
		self.assertTrue(os.path.isfile(sBlk), self.fLog.text())
		with open(sBlk) as f:
			sBody = f.read().strip()
		# no binner stage in an intrinsic pipeline
		self.assertEqual(sBody,
			'RAW 2026-09-27T00:00:00 2026-09-27T01:00:00 OptA')

	def test_failed_reader(self):
		dSrcBad = json.loads(json.dumps(_dTaskSrc))
		dSrcBad['commands']['reader']['template'] = \
			'/bin/false #[read.time.min] #[read.time.max]'
		sPath = pjoin(self.dConf['DATASRC_ROOT'], 'root', 'test', 'echosrc',
		              'internal.json')
		with open(sPath, 'w') as f:
			json.dump(dSrcBad, f)
		dReq = _mkReq(params={})
		dSum = runRequest(self.fLog, self.dConf, dReq)
		self.assertEqual(dSum['blocksFailed'], 2)
		self.assertEqual(dSum['blocksDone'], 0)
		# nothing landed, nothing leaked
		for sDirPath, _, lFiles in os.walk(self.dConf['CACHE_ROOT']):
			self.assertEqual([s for s in lFiles], [],
				"unexpected files under %s"%sDirPath)

	def test_unknown_res_is_loud(self):
		dReq = _mkReq(res='42 s')
		self.assertRaises(E.QueryError, runRequest,
			self.fLog, self.dConf, dReq)

	def test_report_is_told(self):
		class Rec(object):
			def __init__(self): self.l = []
			def start(self, n): self.l.append(('start', n))
			def progress(self, nDone, nSkip, nFail, sNote=''):
				self.l.append((nDone, nSkip, nFail, sNote))
		rec = Rec()
		dSum = runRequest(self.fLog, self.dConf, _mkReq(), rec)
		self.assertTrue(dSum['ok'])
		self.assertEqual(rec.l, [('start', 2),
			(1, 0, 0, '2026-09-27T00:00:00'), (2, 0, 0, '2026-09-28T00:00:00')])

	def test_outside_the_valid_range_is_not_built(self):
		# Give the source two days of data, then ask for four
		dIface = json.loads(json.dumps(_dTaskIface))
		dIface['interface']['coords']['time']['validRange'] = [
			'2026-09-27', '2026-09-29']
		sIface = pjoin(self.dConf['DATASRC_ROOT'], 'root', 'test', 'echosrc',
			'flex.json')
		with open(sIface, 'w') as f:
			json.dump(dIface, f)

		class Rec(object):
			def __init__(self): self.l = []
			def start(self, n): self.l.append(('start', n))
			def progress(self, nDone, nSkip, nFail, sNote=''):
				self.l.append((nDone, nSkip, nFail, sNote))
		rec = Rec()
		dSum = runRequest(self.fLog, self.dConf, _mkReq(ranges={'time':
			['2026-09-26T00:00:00', '2026-09-30T00:00:00']}), rec)
		self.assertTrue(dSum['ok'])
		self.assertEqual(dSum['blocksTotal'], 4)
		self.assertEqual(dSum['blocksDone'], 2)
		self.assertEqual(dSum['blocksSkipped'], 2)
		self.assertEqual(dSum['blocksOutside'], 2)
		self.assertEqual(rec.l[0], ('start', 4))
		self.assertIn('outside the valid range', rec.l[-1][3])
		lBlks = glob.glob(pjoin(self.dConf['CACHE_ROOT'], 'data', 'test',
			'echosrc', 'time', 'das2', 'oopta', '*', '*', '*.d2s'))
		self.assertEqual(sorted(os.path.basename(s)[:10] for s in lBlks),
			['2026-09-27', '2026-09-28'])

	def test_the_future_is_not_built(self):
		# No valid range in the catalog at all.  The request is carried
		# out, it just has nothing to do, and the reader is not run.
		dSum = runRequest(self.fLog, self.dConf, _mkReq(ranges={'time':
			['2900-01-01T00:00:00', '2900-01-04T00:00:00']}))
		self.assertTrue(dSum['ok'])
		self.assertEqual(dSum['blocksDone'], 0)
		self.assertEqual(dSum['blocksSkipped'], 3)
		self.assertFalse(os.path.isdir(pjoin(self.dConf['CACHE_ROOT'], 'data')))

	def test_commented_source_file(self):
		# admins annotate these files, the server has to keep reading them
		sPath = pjoin(self.dConf['DATASRC_ROOT'], 'root', 'test', 'echosrc',
		              'internal.json')
		with open(sPath) as f: sBody = f.read()
		with open(sPath, 'w') as f:
			f.write('// edited by hand\n' + sBody)
		dSum = runRequest(self.fLog, self.dConf, _mkReq())
		self.assertEqual(dSum['blocksDone'], 2, self.fLog.text())

	def test_stale_temp_is_swept(self):
		sDir = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09')
		os.makedirs(sDir)
		sOld = pjoin(sDir, '2026-09-27_bin-600s.d2s.99999.tmp')
		sNew = pjoin(sDir, '2026-09-28_bin-600s.d2s.99998.tmp')
		for sPath in (sOld, sNew):
			with open(sPath, 'w') as f: f.write('half a block')
		rThen = time.time() - 2*STALE_TEMP_SECS
		os.utime(sOld, (rThen, rThen))
		runRequest(self.fLog, self.dConf, _mkReq())
		self.assertFalse(os.path.isfile(sOld))
		self.assertTrue(os.path.isfile(sNew))   # might still be in use

	def test_shutdown_part_way(self):
		import threading
		dSrcSlow = json.loads(json.dumps(_dTaskSrc))
		dSrcSlow['commands']['reader']['template'] = \
			'/bin/sh -c "echo #[read.time.min] #[read.time.max]; exec sleep 30"'
		sPath = pjoin(self.dConf['DATASRC_ROOT'], 'root', 'test', 'echosrc',
		              'internal.json')
		with open(sPath, 'w') as f:
			json.dump(dSrcSlow, f)

		task = Task(self.fLog, self.dConf, _mkReq(params={}))
		tmr = threading.Timer(0.5, task.shutdown)
		tmr.start()
		rBeg = time.time()
		try:
			self.assertRaises(E.CancelOp, task.run)
		finally:
			tmr.cancel()
		self.assertLess(time.time() - rBeg, 10.0, "the reader was not stopped")
		# no block, and no temporary file either
		for sDirPath, _, lFiles in os.walk(self.dConf['CACHE_ROOT']):
			self.assertEqual(lFiles, [], "unexpected files under %s"%sDirPath)


if __name__ == '__main__':
	unittest.main()
