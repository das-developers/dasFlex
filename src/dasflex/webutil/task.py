"""The dasflex work queue: semantic cache requests over redis.

Design authority: co_notes/design_cache_system.md, decisions D9 and D12.
The short form:

  - Redis is the ONLY rendezvous.  A queue client may be remote, with
	the redis connection as its whole world; anything it needs to know
	is published into redis, anything it wants done rides a request.
  - The queue carries small SEMANTIC requests, the one public and
	decade-stable contract.  A request names a source, one contiguous
	coordinate box, the blockSet resolution, and the parameters as the
	client knows them.  The work daemon expands a request against
	internal.json and flex.json as they are at EXECUTION time, through
	the same command templates the front door uses.
  - Requests are deduplicated by a digest over the semantic subset
	only: {source, res, ranges, params, ifOlderThan}.  Task numbers
	and provenance ride along but never enter the digest.
  - ifOlderThan is an unambiguous UTC instant ON THE WIRE; human
	surfaces (CLI, admin page) convert to and from local time.

Keys (no das prefix; separate instances use separate redis db numbers):

  task_queue       LIST, canonical request JSON, the public push surface
  task_queue:low   LIST, lower priority work (drained second)
  task_failed      LIST, records of requests that failed validation
				   or expansion (capped)
  nextid           INCR counter for task numbers
  pending:<digest> short-lived dedup marker, holds the task number
  job:<id>         HASH job record: state, source, res, ranges,
				   blocksTotal/Done/Skipped/Failed, timestamps, took
				   (whole seconds), worker, lastError.  Expires
				   WORK_RECORD_TTL after queuing, refreshed when the
				   job finishes.
  jobs:active      SET of queued and running task numbers
  jobs:recent      LIST of recently finished task numbers (capped)
  events           pub/sub channel carrying progress hints; the job
				   hash is the source of truth, events may be missed
  worker:<name>    HASH heartbeat (host, pid, job, refreshed), short TTL

A request, for example::

	{ "type": "cache", "source": "tracers/tracers-2/l2/msc/psd",
	  "ranges": { "time": ["2026-09-27T00:00:00","2026-09-28T00:00:00"] },
	  "res": "0.5 s",
	  "params": { "read.data": "tscs.bx" },
	  "convention": "flex",
	  "ifOlderThan": "2026-11-07T06:00:00Z" }
"""

import hashlib
import json
import os
import socket
import sys
import time
from datetime import datetime, timezone

try:
	import redis
	g_bHaveRedis = True
except ImportError:
	g_bHaveRedis = False

from . import errors as E


# ########################################################################## #
# Task number display

def fmtTask(nId):
	"""Dash-grouped digits, eyes only: 4223891 -> '4-223-891'.

	Grouping is from the RIGHT (thousands style, not phone style) so a
	number reads the same as it grows.  Redis, the wire and the logs
	hold the bare integer; dashes exist only at display surfaces (CLI,
	admin page).
	"""
	return '{:,}'.format(int(nId)).replace(',', '-')


def parseTask(sId):
	"""Accept '4-223-891' or '4223891'; dashes are display sugar.

	:raises: QueryError, so a bad number from any human surface gets
	   the same loud treatment as a bad request.
	"""
	sBare = str(sId).replace('-', '')
	if not sBare.isdigit():
		raise E.QueryError("'%s' is not a task number"%sId)
	return int(sBare)


# ########################################################################## #
# Key names and limits

KEY_QUEUE     = 'task_queue'
KEY_QUEUE_LOW = 'task_queue:low'
KEY_FAILED    = 'task_failed'
KEY_NEXTID    = 'nextid'
KEY_ACTIVE    = 'jobs:active'
KEY_RECENT    = 'jobs:recent'
KEY_EVENTS    = 'events'

def jobKey(nId):     return 'job:%d'%int(nId)
def pendingKey(sDig):return 'pending:%s'%sDig
def workerKey(sNm):  return 'worker:%s'%sNm

RECENT_MAX    = 100   # finished tasks kept on jobs:recent
FAILED_MAX    = 500   # failed request records kept
PENDING_TTL   = 600   # seconds a dedup marker lives
WORKER_TTL    = 300   # seconds a worker heartbeat lives unrefreshed

# The semantic subset: the members that make two requests "the same
# work".  Task numbers and provenance never enter the dedup digest (D12).
SEMANTIC_KEYS = ('source', 'res', 'ranges', 'params', 'ifOlderThan')


# ########################################################################## #
# Times.  Unambiguous UTC on the wire, always ISO 8601.

def utcNow():
	"""The current instant as wire text, for example 2026-11-07T05:00:01Z"""
	return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parseUtc(sTime):
	"""Parse a wire timestamp to a POSIX epoch float.

	Accepts a trailing Z or an explicit offset.  A naive string is
	refused: naive times belong at human surfaces, never on the wire.

	:raises: QueryError on anything else.
	"""
	try:
		dt = datetime.fromisoformat(str(sTime).replace('Z', '+00:00'))
	except ValueError:
		raise E.QueryError("Can't parse UTC time '%s'"%sTime)
	if dt.tzinfo is None:
		raise E.QueryError(
			"Time '%s' has no zone; wire times must be explicit UTC"%sTime)
	return dt.timestamp()


def curTime():
	"""Legacy naive UTC text used by the old pipe-delimited tasks."""
	rTime = time.time()
	nMilli = int((rTime - int(rTime))*1000)
	t = time.gmtime(rTime)
	return '%s.%03d'%('%04d-%02d-%02dT%02d:%02d:%02d'%tuple(t[:6]), nMilli)


def ttlSecs(dConf):
	"""The job record TTL from dasflex.conf, in whole seconds.

	WORK_RECORD_TTL takes a duration like "2 weeks" or "36 hours"; the
	example file default is two weeks.
	"""
	from . import cache  # the duration vocabulary lives with the solver
	sTtl = dConf.get('WORK_RECORD_TTL', '2 weeks')
	return int(cache.durToSec(sTtl))


# ########################################################################## #
# The broker

class QueueBroker(object):
	"""Thin redis wrapper: standardizes exceptions so callers only see
	dasflex error types, whatever client library is underneath.

	Any redis-py method not wrapped explicitly is reachable through
	attribute delegation with the same exception translation.
	"""

	def __init__(self, **kwargs):
		self.broker = redis.StrictRedis(**kwargs)

	def disconnect(self):
		self.broker.connection_pool.disconnect()

	def __getattr__(self, sName):
		fn = getattr(self.broker, sName)
		def wrapped(*lArgs, **dArgs):
			try:
				return fn(*lArgs, **dArgs)
			except redis.exceptions.RedisError as e:
				raise E.ServerError(str(e))
		return wrapped


def getBroker(fLog, dConf):
	"""Connect to the work queue broker named in dasflex.conf.

	WORK_QUEUE_BROKER must be redis (the default); WORK_QUEUE_CONN is
	host:port:dbnum.  Returns a QueueBroker or None; a missing broker
	is routine (requests are then dropped with a log line), never fatal
	to the front door.
	"""
	if not g_bHaveRedis:
		fLog.write("   Redis client module not installed on sys.path")
		return None

	if 'WORK_QUEUE_BROKER' in dConf:
		if dConf['WORK_QUEUE_BROKER'].lower() != 'redis':
			fLog.write(
				"Configuration error: only redis is supported as a work "
				"queue broker, not WORK_QUEUE_BROKER = %s"%dConf['WORK_QUEUE_BROKER'])
			return None

	lConn = ['localhost', 6379, 0]
	if 'WORK_QUEUE_CONN' in dConf:
		lConn = dConf['WORK_QUEUE_CONN'].split(':')
		if len(lConn) > 1: lConn[1] = int(lConn[1])
		if len(lConn) > 2: lConn[2] = int(lConn[2])

	# Short connect timeout on purpose: the miss path runs inside a CGI
	# request, a dead broker may not stall data delivery.
	try:
		broker = QueueBroker(
			host=lConn[0], port=lConn[1], db=lConn[2],
			socket_connect_timeout=3, decode_responses=True)
		broker.ping()
	except (E.ServerError, Exception) as e:
		fLog.write("   ERROR: Job broker not available at %s:%d, db=%d (%s)"%(
			lConn[0], lConn[1], lConn[2], str(e)))
		return None

	return broker


# ########################################################################## #
# Canonical form, digest, validation

def canonical(dReq):
	"""Serialize the semantic subset of a request canonically.

	Sorted keys, no whitespace: equal work means equal text, so dedup
	is a string compare (D9) and the digest is stable.
	"""
	dSem = {}
	for sKey in SEMANTIC_KEYS:
		if sKey in dReq:
			dSem[sKey] = dReq[sKey]
	return json.dumps(dSem, sort_keys=True, separators=(',', ':'))


def digest(dReq):
	"""The dedup digest over the semantic subset of a request."""
	return hashlib.sha256(canonical(dReq).encode('utf-8')).hexdigest()


def validateRequest(dReq):
	"""Check the shape of a semantic request.

	Shape only: whether the source exists and the res names a blockSet
	is the work daemon's business, checked against internal.json at
	execution time (asynchronous validation, D9).  Failures there land
	on the failed list, never silently eaten.

	:raises: QueryError naming the first problem found.
	"""
	if not isinstance(dReq, dict):
		raise E.QueryError("Request is not a JSON object")

	if dReq.get('type') != 'cache':
		raise E.QueryError("Unknown request type '%s'"%dReq.get('type'))

	sSrc = dReq.get('source')
	if not isinstance(sSrc, str) or len(sSrc.strip('/')) == 0:
		raise E.QueryError("Request has no source id")
	for sComp in sSrc.split('/'):
		if sComp in ('', '.', '..'):
			raise E.QueryError("Bad source id '%s'"%sSrc)

	dRanges = dReq.get('ranges')
	if not isinstance(dRanges, dict) or len(dRanges) == 0:
		raise E.QueryError("Request has no coordinate ranges")
	for sCoord in dRanges:
		lRng = dRanges[sCoord]
		if (not isinstance(lRng, list)) or (len(lRng) != 2):
			raise E.QueryError(
				"Range for '%s' is not a [min, max] pair"%sCoord)

	if not isinstance(dReq.get('res'), str) or len(dReq['res']) == 0:
		raise E.QueryError("Request has no blockSet resolution")

	if not isinstance(dReq.get('params', {}), dict):
		raise E.QueryError("Request params member is not an object")

	if 'ifOlderThan' in dReq:
		parseUtc(dReq['ifOlderThan'])  # raises QueryError itself

	return True


# ########################################################################## #
# Pushing work

def pushRequest(fLog, dConf, broker, dReq, bLow=False):
	"""Queue one semantic request and open its job record.

	:param dReq: the request dictionary; this call adds provenance
	   ("queued" time) and the task number ("job") to the pushed copy.
	:param bLow: push to the low priority list (drained second).
	:returns: (nTask, bNew).  When an equivalent request is already
	   pending the existing task number comes back with bNew False and
	   nothing is pushed.
	:raises: QueryError on a malformed request, ServerError on broker
	   trouble.
	"""
	validateRequest(dReq)
	sDig = digest(dReq)
	sPend = pendingKey(sDig)

	sHave = broker.get(sPend)
	if sHave:
		fLog.write("   QUEUE: equivalent request pending as job %s"%sHave)
		return (int(sHave), False)

	nId = int(broker.incr(KEY_NEXTID))
	if not broker.set(sPend, str(nId), nx=True, ex=PENDING_TTL):
		sHave = broker.get(sPend)
		if sHave:  # lost a push race; the other task stands
			fLog.write("   QUEUE: equivalent request pending as job %s"%sHave)
			return (int(sHave), False)
		# marker expired in the race window; our task number proceeds

	dPush = dict(dReq)
	dPush['job'] = nId
	if 'queued' not in dPush:
		dPush['queued'] = utcNow()

	dJob = {
		'state':   'queued',
		'source':  dReq['source'],
		'res':     dReq['res'],
		'ranges':  json.dumps(dReq['ranges'], sort_keys=True),
		'params':  json.dumps(dReq.get('params', {}), sort_keys=True),
		'queued':  dPush['queued'],
		'blocksTotal': '0', 'blocksDone': '0',
		'blocksSkipped': '0', 'blocksFailed': '0',
	}
	for sKey in ('requester', 'rhost', 'user'):
		if sKey in dReq:
			dJob[sKey] = str(dReq[sKey])

	sJobKey = jobKey(nId)
	broker.hset(sJobKey, mapping=dJob)
	# Expire now and refresh at finish: an orphaned record (worker died,
	# queue flushed by hand) still ages out instead of leaking forever.
	broker.expire(sJobKey, ttlSecs(dConf))
	broker.sadd(KEY_ACTIVE, nId)

	sQueue = KEY_QUEUE_LOW if bLow else KEY_QUEUE
	broker.lpush(sQueue, json.dumps(dPush, sort_keys=True,
	                                separators=(',', ':')))
	fLog.write("   QUEUE: job %d pushed to %s"%(nId, sQueue))
	return (nId, True)


def popRequest(broker, nBlockSecs=0):
	"""Take the next request off the queues, high priority first.

	:param nBlockSecs: 0 polls and returns immediately; a positive
	   count blocks that many seconds across both lists.
	:returns: the raw JSON text, or None when nothing is waiting.
	"""
	if nBlockSecs > 0:
		tRet = broker.brpop([KEY_QUEUE, KEY_QUEUE_LOW], timeout=nBlockSecs)
		return tRet[1] if tRet else None
	sRaw = broker.rpop(KEY_QUEUE)
	if sRaw is None:
		sRaw = broker.rpop(KEY_QUEUE_LOW)
	return sRaw


def failRequest(fLog, broker, sRaw, sWhy):
	"""Record a request that failed validation or expansion.

	Bad requests are never silently eaten (D9): remote pushers find
	their mistakes here and in the log.
	"""
	fLog.write("   QUEUE: request failed, %s"%sWhy)
	sRec = json.dumps(
		{'when': utcNow(), 'why': sWhy, 'request': sRaw},
		sort_keys=True)
	broker.lpush(KEY_FAILED, sRec)
	broker.ltrim(KEY_FAILED, 0, FAILED_MAX - 1)


# ########################################################################## #
# Job lifecycle, called by the work daemon

def workerName():
	"""This process's worker name, host.pid"""
	return '%s.%d'%(socket.gethostname().split('.')[0], os.getpid())


def jobStart(broker, nId, sWorker, nBlocksTotal):
	"""Mark a job running and refresh the worker heartbeat."""
	broker.hset(jobKey(nId), mapping={
		'state': 'running', 'worker': sWorker,
		'started': utcNow(), 'blocksTotal': str(nBlocksTotal),
	})
	broker.hset(workerKey(sWorker), mapping={
		'host': socket.gethostname(), 'pid': str(os.getpid()),
		'job': str(nId), 'refreshed': utcNow(),
	})
	broker.expire(workerKey(sWorker), WORKER_TTL)


def jobProgress(broker, nId, nDone, nSkipped, nFailed, sNote=''):
	"""Update block counters and publish a progress hint.

	The hash is the source of truth ("8 of 18 blocks" is one HGETALL);
	the events channel only wakes up watchers, missing a tick is fine.
	"""
	dUp = {
		'blocksDone': str(nDone), 'blocksSkipped': str(nSkipped),
		'blocksFailed': str(nFailed),
	}
	if sNote:
		dUp['note'] = sNote
	broker.hset(jobKey(nId), mapping=dUp)
	broker.publish(KEY_EVENTS, json.dumps(
		{'job': nId, 'done': nDone, 'skipped': nSkipped,
		 'failed': nFailed}, sort_keys=True, separators=(',', ':')))


def jobFinish(fLog, dConf, broker, nId, bOk, sError=''):
	"""Close out a job record: final state, TTL refresh, recent list."""
	sKey = jobKey(nId)
	dUp = {'state': 'done' if bOk else 'failed', 'finished': utcNow()}

	# "took" is derivable from started/finished but stored anyway: the
	# record expires while the log line below lives on, and a bare
	# integer ranks slow tasks redis-side without date arithmetic.
	sStarted = broker.hget(sKey, 'started')
	if sStarted:
		try:
			dUp['took'] = '%d'%max(0, int(round(
				parseUtc(dUp['finished']) - parseUtc(sStarted))))
		except E.QueryError:
			pass  # a mangled record should not block close-out

	if sError:
		dUp['lastError'] = sError
	broker.hset(sKey, mapping=dUp)
	broker.expire(sKey, ttlSecs(dConf))
	broker.srem(KEY_ACTIVE, nId)
	broker.lpush(KEY_RECENT, str(nId))
	broker.ltrim(KEY_RECENT, 0, RECENT_MAX - 1)
	broker.publish(KEY_EVENTS, json.dumps(
		{'job': nId, 'state': dUp['state']}, sort_keys=True,
		separators=(',', ':')))
	sTook = (', took %s s'%dUp['took']) if 'took' in dUp else ''
	fLog.write("   QUEUE: job %d %s%s"%(nId, dUp['state'], sTook))


def jobStatus(broker, nId):
	"""One job's record, or None when the task number is unknown OR EXPIRED.

	Callers presenting this to humans must say "unknown or expired",
	never bare "unknown": records age out by design and old scripts
	deserve honest error text.
	"""
	dRec = broker.hgetall(jobKey(nId))
	return dRec if dRec else None


# ########################################################################## #
# Unit tests (house pattern, see auth.py):
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.webutil.task
#
# The fake broker below covers the queue logic without a server; the
# live round trip runs only when redis answers on the configured port
# (it cannot from inside the coding sandbox, and that must not hang or
# fail the suite).

import unittest


class FakeBroker(object):
	"""Dict-backed stand-in for QueueBroker, enough for these tests."""

	def __init__(self):
		self.d = {}
		self.published = []

	def get(self, k):            return self.d.get(k)
	def incr(self, k):
		self.d[k] = int(self.d.get(k, 0)) + 1
		return self.d[k]
	def set(self, k, v, nx=False, ex=None):
		if nx and k in self.d:   return None
		self.d[k] = str(v)
		return True
	def expire(self, k, n):      return True
	def hset(self, k, mapping=None):
		self.d.setdefault(k, {}).update(mapping or {})
	def hget(self, k, f):        return self.d.get(k, {}).get(f)
	def hgetall(self, k):        return dict(self.d.get(k, {}))
	def sadd(self, k, v):        self.d.setdefault(k, set()).add(str(v))
	def srem(self, k, v):        self.d.get(k, set()).discard(str(v))
	def lpush(self, k, v):       self.d.setdefault(k, []).insert(0, v)
	def rpop(self, k):
		l = self.d.get(k, [])
		return l.pop() if l else None
	def ltrim(self, k, i, j):
		if k in self.d:          self.d[k] = self.d[k][i:j+1]
	def publish(self, k, v):     self.published.append((k, v))
	def ping(self):              return True


class _TestLog(object):
	def __init__(self):       self.lLines = []
	def write(self, sMsg):    self.lLines.append(str(sMsg))


def _req(**dOver):
	dReq = {
		'type': 'cache',
		'source': 'examples/spectra',
		'ranges': {'time': ['2026-09-27T00:00:00', '2026-09-28T00:00:00']},
		'res': '60 s',
		'params': {'read.opts': '10khz'},
		'convention': 'flex',
	}
	dReq.update(dOver)
	return dReq


class TestTaskNumbers(unittest.TestCase):

	def test_round_trip(self):
		for n in (0, 7, 999, 1000, 4223891):
			self.assertEqual(parseTask(fmtTask(n)), n)
		self.assertEqual(fmtTask(4223891), '4-223-891')

	def test_bad_input(self):
		for s in ('x', '12x3', '', '--', '1.5'):
			self.assertRaises(E.QueryError, parseTask, s)


class TestCanonical(unittest.TestCase):

	def test_stable_text(self):
		sA = canonical({'source':'x', 'res':'60s', 'ranges':{'b':[1,2],'a':[3,4]},
		                'params':{}})
		sB = canonical({'params':{}, 'ranges':{'a':[3,4],'b':[1,2]},
		                'res':'60s', 'source':'x'})
		self.assertEqual(sA, sB)
		self.assertNotIn(' ', sA)  # no serializer whitespace (values may
		                           # carry spaces, this fixture has none)

	def test_digest_ignores_provenance(self):
		dA = _req()
		dB = _req()
		dB['requester'] = 'somebody'
		dB['job'] = 42
		dB['queued'] = '2026-11-07T01:00:00Z'
		self.assertEqual(digest(dA), digest(dB))

	def test_digest_sees_semantics(self):
		self.assertNotEqual(digest(_req()), digest(_req(res='600 s')))
		self.assertNotEqual(digest(_req()),
			digest(_req(ifOlderThan='2026-11-07T00:00:00Z')))


class TestValidate(unittest.TestCase):

	def test_good(self):
		self.assertTrue(validateRequest(_req()))
		self.assertTrue(validateRequest(
			_req(ifOlderThan='2026-11-07T00:00:00Z')))

	def test_bad(self):
		self.assertRaises(E.QueryError, validateRequest, [])
		self.assertRaises(E.QueryError, validateRequest, _req(type='mine'))
		self.assertRaises(E.QueryError, validateRequest, _req(source='a/../b'))
		self.assertRaises(E.QueryError, validateRequest, _req(ranges={}))
		self.assertRaises(E.QueryError, validateRequest,
			_req(ranges={'time': ['2026']}))
		self.assertRaises(E.QueryError, validateRequest, _req(res=''))
		# naive times are refused on the wire
		self.assertRaises(E.QueryError, validateRequest,
			_req(ifOlderThan='2026-11-07T00:00:00'))


class TestPushPop(unittest.TestCase):

	def setUp(self):
		self.fLog = _TestLog()
		self.broker = FakeBroker()
		self.dConf = {'WORK_RECORD_TTL': '2 weeks'}

	def test_tasknum_and_dedup(self):
		(nA, bNewA) = pushRequest(self.fLog, self.dConf, self.broker, _req())
		(nB, bNewB) = pushRequest(self.fLog, self.dConf, self.broker, _req())
		self.assertEqual(nA, 1)
		self.assertTrue(bNewA)
		self.assertEqual(nB, nA)       # same semantic work, same task number
		self.assertFalse(bNewB)
		self.assertEqual(len(self.broker.d[KEY_QUEUE]), 1)

		(nC, bNewC) = pushRequest(self.fLog, self.dConf, self.broker,
		                          _req(res='600 s'))
		self.assertEqual(nC, 2)
		self.assertTrue(bNewC)

	def test_job_record(self):
		(nId, _) = pushRequest(self.fLog, self.dConf, self.broker, _req())
		dJob = jobStatus(self.broker, nId)
		self.assertEqual(dJob['state'], 'queued')
		self.assertEqual(dJob['source'], 'examples/spectra')
		self.assertIn('1', self.broker.d[KEY_ACTIVE])

	def test_priority_pop(self):
		pushRequest(self.fLog, self.dConf, self.broker, _req(), bLow=True)
		pushRequest(self.fLog, self.dConf, self.broker, _req(res='600 s'))
		dFirst = json.loads(popRequest(self.broker))
		self.assertEqual(dFirst['res'], '600 s')  # high queue drains first
		dSecond = json.loads(popRequest(self.broker))
		self.assertEqual(dSecond['res'], '60 s')
		self.assertIsNone(popRequest(self.broker))

	def test_lifecycle(self):
		(nId, _) = pushRequest(self.fLog, self.dConf, self.broker, _req())
		jobStart(self.broker, nId, 'testhost.123', 18)
		jobProgress(self.broker, nId, 8, 1, 0)
		dJob = jobStatus(self.broker, nId)
		self.assertEqual(dJob['state'], 'running')
		self.assertEqual(dJob['blocksTotal'], '18')
		self.assertEqual(dJob['blocksDone'], '8')
		jobFinish(self.fLog, self.dConf, self.broker, nId, True)
		dJob = jobStatus(self.broker, nId)
		self.assertEqual(dJob['state'], 'done')
		self.assertGreaterEqual(int(dJob['took']), 0)
		self.assertNotIn(str(nId), self.broker.d[KEY_ACTIVE])
		self.assertEqual(self.broker.d[KEY_RECENT], [str(nId)])
		self.assertTrue(len(self.broker.published) >= 2)

	def test_failed_request(self):
		failRequest(self.fLog, self.broker, '{bad json', 'no parse')
		dRec = json.loads(self.broker.d[KEY_FAILED][0])
		self.assertEqual(dRec['why'], 'no parse')


def _liveBroker():
	"""A real broker, or None; never hangs (sandboxed runs can't reach
	the loopback and must skip instead of fail)."""
	if not g_bHaveRedis:
		return None
	try:
		b = QueueBroker(host='localhost', port=6379, db=0,
		                socket_connect_timeout=1, decode_responses=True)
		b.ping()
		return b
	except Exception:
		return None


class TestLiveRedis(unittest.TestCase):

	def setUp(self):
		self.broker = _liveBroker()
		if self.broker is None:
			self.skipTest("redis not reachable (normal inside the sandbox)")

	def test_round_trip(self):
		fLog = _TestLog()
		dConf = {'WORK_RECORD_TTL': '60 s'}
		dReq = _req(source='examples/unittest_scratch')
		(nId, bNew) = pushRequest(fLog, dConf, self.broker, dReq)
		try:
			sRaw = popRequest(self.broker)
			self.assertIsNotNone(sRaw)
			dBack = json.loads(sRaw)
			self.assertEqual(dBack['job'], nId)
			self.assertEqual(digest(dBack), digest(dReq))
			jobStart(self.broker, nId, workerName(), 1)
			jobProgress(self.broker, nId, 1, 0, 0)
			jobFinish(fLog, dConf, self.broker, nId, True)
			self.assertEqual(jobStatus(self.broker, nId)['state'], 'done')
		finally:  # leave no scratch behind in the shared db
			self.broker.delete(jobKey(nId))
			self.broker.delete(pendingKey(digest(dReq)))
			self.broker.srem(KEY_ACTIVE, nId)
			self.broker.lrem(KEY_RECENT, 0, str(nId))


if __name__ == '__main__':
	unittest.main()
