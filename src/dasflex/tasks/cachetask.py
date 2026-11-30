"""Cache block builder: realize semantic queue requests into blocks.

Design authority: co_notes/design_cache_system.md (D9 and friends).
The short form:

  - A request is expanded at EXECUTION time against internal.json and
	flex.json as they are NOW, through the very same command templates
	the front door uses.  One command-line generator, two callers; a
	cache block is byte-identical to what a live miss would stream.
  - One block, one pipeline run: write to a temp name, rename on
	success, then stamp the file's mtime back to the pipeline START
	wall time so that mtime always means "contains no data newer than
	this".  Worst case is a false rebuild, never a stale skip.
  - The per-block skip predicate: build unless the file exists AND its
	mtime is at or after the request's ifOlderThan instant.  Miss fill
	is the degenerate case (no ifOlderThan: skip iff the file exists),
	which makes re-queues and crash re-runs idempotent.
  - Requests that fail validation or expansion land on the failed
	list via task.failRequest(), never silently eaten.

This module is the per-request worker.  The pool-managing daemon
(dasflex_workd) is a later effort; the __main__ harness at the bottom
drains a queue single-file for development and spot checks.
"""

import argparse
import json
import os
import subprocess
import sys
import time

from os.path import join as pjoin

from das3.dastime import DasTime

from dasflex.webutil import cache as C
from dasflex.webutil import task as T
from dasflex.webutil import command
from dasflex.webutil import errors as E
from dasflex.webutil import misc as M


# ########################################################################## #

def loadSource(fLog, dConf, sLocalId):
	"""Load a source's internal.json and flex.json pair.

	The two files are always generated together; the split only hides
	internals from the public web (D10), so missing either one is a
	configuration fault, not a soft miss.

	:returns: (dSrc, dIface) parsed dictionaries.
	:raises: NotFoundError when the source does not exist.
	"""
	sDir = pjoin(dConf['DATASRC_ROOT'], 'root', sLocalId.strip('/').lower())
	dOut = []
	for sName in ('internal.json', 'flex.json'):
		sPath = pjoin(sDir, sName)
		if not os.path.isfile(sPath):
			raise E.NotFoundError("No %s for source '%s' (looked at %s)"%(
				sName, sLocalId, sPath))
		with open(sPath, 'r') as fIn:
			dOut.append(json.load(fIn))
	fLog.write("   INFO: Loaded %s/{internal,flex}.json"%sDir)
	return (dOut[0], dOut[1])


# ########################################################################## #

def _expand(fLog, dConf, dReq):
	"""Expand a semantic request into a cache solution.

	:returns: (sol, dParams, rOlder) where rOlder is the ifOlderThan
	   epoch or None.
	:raises: DasError subtypes on any invalid request; the caller
	   records those on the failed list.
	"""
	T.validateRequest(dReq)

	sLid = dReq['source']
	(dSrc, dIface) = loadSource(fLog, dConf, sLid)
	sConv = dReq.get('convention', 'flex')

	dParams = C.internalParams(fLog, dSrc, sConv, dict(dReq.get('params', {})))

	# The request names the blockSet by resolution; bind the request's
	# resolution parameter to it so the realized pipeline carries the
	# right reducer argument (or no reducer at all for intrinsic).
	fLogCoords = C.coordRoles(fLog, dIface)
	if len(fLogCoords) != 1:
		raise E.TodoError("Multi-coordinate build requests are not implemented")
	dCoord = fLogCoords[0]

	dCache = dSrc.get('cache', {})
	lSets = C.blockSets(fLog, dCache, fLogCoords)
	dSet = C.blockSetByRes(fLog, lSets, fLogCoords, dReq['res'])
	if dSet is None:
		raise E.QueryError("Source '%s' declares no blockSet with "
		                   "resolution '%s'"%(sLid, dReq['res']))

	sResParam = dCoord['res']
	sSetRes = str(dSet['res'][0])
	if sSetRes.strip().lower() == 'intrinsic':
		if sResParam and sResParam in dParams:
			del dParams[sResParam]
	else:
		if not sResParam:
			raise E.QueryError("Source '%s' has no resolution parameter "
			                   "but blockSet res is '%s'"%(sLid, sSetRes))
		rSec = C.durToSec(sSetRes)
		sVal = '%d'%int(rSec) if rSec == int(rSec) else repr(rSec)
		dParams[sResParam] = sVal

	# Bind the request box to the coordinate range parameters.  Edition
	# one: single time coordinate (checked above and by solve()).
	dRanges = dReq['ranges']
	sCoord = dCoord['name']
	if sCoord not in dRanges:
		raise E.QueryError("Request ranges do not bound coordinate "
		                   "'%s'"%sCoord)
	dParams[dCoord['min']] = str(dRanges[sCoord][0])
	dParams[dCoord['max']] = str(dRanges[sCoord][1])

	sol = C.solve(fLog, dConf, sLid, dSrc, dIface, dParams, sConv)
	if not sol.cacheable:
		raise E.QueryError("Request is not cacheable: %s"%sol.reason)
	if not C.sameRes(str(sol.dBlockSet['res'][0]), dReq['res']):
		raise E.ServerError(
			"Solver chose blockSet res '%s' for a request naming '%s'; "
			"configuration is inconsistent"%(
			sol.dBlockSet['res'][0], dReq['res']))

	rOlder = None
	if 'ifOlderThan' in dReq:
		rOlder = T.parseUtc(dReq['ifOlderThan'])

	return (sol, dParams, rOlder)


def _buildBlock(fLog, sol, dParams, dtBeg):
	"""Run the replaced pipeline for one block and land the file.

	:returns: True when the block file is in place.
	"""
	sPath = sol.blockPath(dtBeg)
	dtEnd = C.nextBlock(dtBeg, sol.sField, sol.nBlock)

	dBlk = dict(dParams)
	dCoord = sol.lCoords[0]
	dBlk[dCoord['min']] = str(dtBeg)[:19]
	dBlk[dCoord['max']] = str(dtEnd)[:19]

	sCmd = command.pipeline(fLog, sol.lCmds[:sol.iBound+1], dBlk)

	sDir = os.path.dirname(sPath)
	if not os.path.isdir(sDir):
		os.makedirs(sDir, exist_ok=True)

	# Temp name carries the pid: two workers racing on one block each
	# write their own temp and the last rename wins, atomically.
	sTmp = '%s.%d.tmp'%(sPath, os.getpid())

	# The stamp below makes mtime mean "no data newer than this", so it
	# must be taken BEFORE the reader starts pulling from the archive.
	rStart = time.time()

	fLog.write("   Exec: %s > %s"%(sCmd, sTmp))
	try:
		with open(sTmp, 'wb') as fOut:
			# pipefail, or a dead reader piping into a healthy reducer
			# exits 0 and a truncated block lands as if it were good.
			# The live path (sendCmdOutput) can skip this because the
			# client sees the exception packet; a cache file cannot.
			proc = subprocess.Popen(
				'set -o pipefail; %s'%sCmd, shell=True, stdout=fOut,
				stderr=subprocess.PIPE, executable='/bin/bash')
			(_, xErr) = proc.communicate()
		for sLine in xErr.decode('utf-8', 'replace').split('\n'):
			if sLine.strip():
				fLog.write("   (block) %s"%sLine.rstrip())

		if proc.returncode != 0:
			fLog.write("   ERROR: pipeline returned %d for block %s"%(
				proc.returncode, str(dtBeg)[:19]))
			return False

		os.rename(sTmp, sPath)
		os.utime(sPath, (rStart, rStart))
		return True
	finally:
		if os.path.isfile(sTmp):
			try:
				os.remove(sTmp)
			except OSError:
				fLog.write("   WARNING: could not remove %s"%sTmp)


def runRequest(fLog, dConf, broker, dReq):
	"""Execute one semantic cache request end to end.

	:param broker: a QueueBroker for job records and progress, or None
	   to just do the work (direct invocation, unit tests).
	:param dReq: the parsed request; "job" names the task number if
	   present.
	:returns: a summary dictionary with the block counters.
	:raises: DasError subtypes when the request cannot be expanded; the
	   caller is responsible for recording the failure.
	"""
	nId = dReq.get('job')
	(sol, dParams, rOlder) = _expand(fLog, dConf, dReq)

	if broker and nId:
		T.jobStart(broker, nId, T.workerName(), len(sol.lStarts))

	nDone = nSkip = nFail = 0
	for dtBeg in sol.lStarts:
		sPath = sol.blockPath(dtBeg)
		if os.path.isfile(sPath) and \
		   (rOlder is None or os.path.getmtime(sPath) >= rOlder):
			nSkip += 1
		else:
			if _buildBlock(fLog, sol, dParams, dtBeg):
				nDone += 1
			else:
				nFail += 1
		if broker and nId:
			T.jobProgress(broker, nId, nDone, nSkip, nFail,
			              sNote=str(dtBeg)[:19])

	bOk = (nFail == 0)
	if broker and nId:
		sErr = '' if bOk else '%d of %d blocks failed'%(nFail, len(sol.lStarts))
		T.jobFinish(fLog, dConf, broker, nId, bOk, sErr)

	dSum = {'job': nId, 'source': sol.sSource, 'res': dReq['res'],
	        'blocksTotal': len(sol.lStarts), 'blocksDone': nDone,
	        'blocksSkipped': nSkip, 'blocksFailed': nFail}
	fLog.write("   INFO: job %s: %d built, %d skipped, %d failed of %d"%(
		str(nId), nDone, nSkip, nFail, len(sol.lStarts)))
	return dSum


def workOnce(fLog, dConf, broker, nBlockSecs=0):
	"""Pop and run the next request; high priority queue drains first.

	:returns: True when a request was handled (well or badly), False
	   when the queues were empty.
	"""
	sRaw = T.popRequest(broker, nBlockSecs)
	if sRaw is None:
		return False

	nId = None
	try:
		dReq = json.loads(sRaw)
		nId = dReq.get('job')
		runRequest(fLog, dConf, broker, dReq)
	except (E.DasError, ValueError) as e:
		T.failRequest(fLog, broker, sRaw, str(e))
		if nId:
			T.jobFinish(fLog, dConf, broker, nId, False, str(e))
	return True


# ########################################################################## #
# Development harness.  The real pool-managing daemon (dasflex_workd)
# arrives later; this drains a queue single-file:
#
#	python -m dasflex.tasks.cachetask -c test_srv/etc/dasflex.conf --drain
#	python -m dasflex.tasks.cachetask -c CONF --request req.json

class _StderrLog(object):
	def write(self, sMsg):
		sys.stderr.write('%s\n'%sMsg)


def main(lArgs=None):
	psr = argparse.ArgumentParser(
		description="Drain dasflex cache build requests (dev harness)")
	psr.add_argument('-c', '--config', required=True, metavar='FILE',
		help="the dasflex.conf to run under")
	psr.add_argument('--drain', action='store_true',
		help="keep working until both queues are empty, then exit")
	psr.add_argument('--request', metavar='FILE',
		help="run one request from a JSON file, no redis involved")
	opts = psr.parse_args(lArgs)

	fLog = _StderrLog()
	with open(opts.config, 'r') as fIn:
		dConf = M.parseKeyVal(fIn)

	M.envPathMunge('PATH', dConf.get('BIN_PATH'))
	M.envPathMunge('LD_LIBRARY_PATH', dConf.get('LIB_PATH'))

	if opts.request:
		with open(opts.request, 'r') as fIn:
			dReq = json.load(fIn)
		dSum = runRequest(fLog, dConf, None, dReq)
		print(json.dumps(dSum, indent=2))
		return 0 if dSum['blocksFailed'] == 0 else 13

	broker = T.getBroker(fLog, dConf)
	if broker is None:
		fLog.write("ERROR: work queue broker unreachable")
		return 13

	nJobs = 0
	while workOnce(fLog, dConf, broker):
		nJobs += 1
		if not opts.drain:
			break
	fLog.write("INFO: handled %d request(s)"%nJobs)
	return 0


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.tasks.cachetask
#
# The fixture reader is /bin/echo and the fixture reducer is sed, so the
# whole request-to-block path runs for real, redis-free, in a temp dir.

import shutil
import tempfile
import unittest

from dasflex.webutil.task import FakeBroker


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
		dSum = runRequest(self.fLog, self.dConf, None, _mkReq())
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
		runRequest(self.fLog, self.dConf, None, _mkReq())
		dSum = runRequest(self.fLog, self.dConf, None, _mkReq())
		self.assertEqual(dSum['blocksSkipped'], 2)
		self.assertEqual(dSum['blocksDone'], 0)

	def test_if_older_than(self):
		from datetime import datetime, timezone
		runRequest(self.fLog, self.dConf, None, _mkReq())
		sBlk = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09', '2026-09-27_bin-600s.d2s')
		rMtime = os.path.getmtime(sBlk)

		def _wire(rEpoch):
			return datetime.fromtimestamp(rEpoch, timezone.utc).strftime(
				'%Y-%m-%dT%H:%M:%SZ')

		# horizon after the stamp: the blocks look stale, rebuild
		dSum = runRequest(self.fLog, self.dConf, None,
			_mkReq(ifOlderThan=_wire(rMtime + 10)))
		self.assertEqual(dSum['blocksDone'], 2)
		self.assertEqual(dSum['blocksSkipped'], 0)

		# horizon before the stamp: fresh enough, skip
		rMtime = os.path.getmtime(sBlk)
		dSum = runRequest(self.fLog, self.dConf, None,
			_mkReq(ifOlderThan=_wire(rMtime - 10)))
		self.assertEqual(dSum['blocksSkipped'], 2)
		self.assertEqual(dSum['blocksDone'], 0)

	def test_mtime_is_pipeline_start(self):
		rBefore = time.time()
		runRequest(self.fLog, self.dConf, None, _mkReq())
		sBlk = pjoin(self.dConf['CACHE_ROOT'], 'data', 'test', 'echosrc',
			'time', 'das2', 'oopta', '2026', '09', '2026-09-27_bin-600s.d2s')
		rM = os.path.getmtime(sBlk)
		self.assertGreaterEqual(rM, rBefore - 1.0)
		self.assertLessEqual(rM, time.time() + 1.0)

	def test_intrinsic_build(self):
		dReq = _mkReq(res='intrinsic',
			ranges={'time': ['2026-09-27T00:00:00', '2026-09-27T03:00:00']})
		dSum = runRequest(self.fLog, self.dConf, None, dReq)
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
		dSum = runRequest(self.fLog, self.dConf, None, dReq)
		self.assertEqual(dSum['blocksFailed'], 2)
		self.assertEqual(dSum['blocksDone'], 0)
		# nothing landed, nothing leaked
		for sDirPath, _, lFiles in os.walk(self.dConf['CACHE_ROOT']):
			self.assertEqual([s for s in lFiles], [],
				"unexpected files under %s"%sDirPath)

	def test_unknown_res_is_loud(self):
		dReq = _mkReq(res='42 s')
		self.assertRaises(E.QueryError, runRequest,
			self.fLog, self.dConf, None, dReq)

	def test_work_once_with_broker(self):
		broker = FakeBroker()
		(nId, _) = T.pushRequest(self.fLog, self.dConf, broker, _mkReq())
		bWorked = workOnce(self.fLog, self.dConf, broker)
		self.assertTrue(bWorked)
		dJob = T.jobStatus(broker, nId)
		self.assertEqual(dJob['state'], 'done', self.fLog.text())
		self.assertEqual(dJob['blocksTotal'], '2')
		self.assertEqual(dJob['blocksDone'], '2')
		self.assertFalse(workOnce(self.fLog, self.dConf, broker))

	def test_bad_request_lands_on_failed(self):
		broker = FakeBroker()
		broker.lpush(T.KEY_QUEUE, '{not json')
		self.assertTrue(workOnce(self.fLog, self.dConf, broker))
		self.assertEqual(len(broker.d[T.KEY_FAILED]), 1)
		# a well-formed request for a bogus source also lands on failed
		(nId, _) = T.pushRequest(self.fLog, self.dConf, broker,
			_mkReq(source='test/nosuch'))
		self.assertTrue(workOnce(self.fLog, self.dConf, broker))
		self.assertEqual(len(broker.d[T.KEY_FAILED]), 2)
		self.assertEqual(T.jobStatus(broker, nId)['state'], 'failed')


# Run as a program this module is the dev harness; the tests run under
# "-m unittest dasflex.tasks.cachetask" where __name__ is the dotted path.
if __name__ == '__main__':
	sys.exit(main())
