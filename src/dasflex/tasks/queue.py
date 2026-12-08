"""The dasFlex work queue: requests for background work, passed through redis.

Who uses this module, and for what:

  - the web server pushes a request when a data query finds cache blocks
    missing (handlers/d3data.py)
  - dasflex_queue, the command line client, pushes requests for admins and
    cron jobs and shows what is waiting, running and finished
  - dasflex_workd, the work daemon, takes requests off the queue and hands
    each one to the task module for its type (tasks/cachetask.py for
    "cache")

What this module knows: redis, the form of a request, and the record kept
for each task.  What it does not know: how any task is carried out.  It
loads nothing but the standard library, the redis client and the dasFlex
error types, so the client stays a small program.

How the queue is meant to work
------------------------------

Redis is the only meeting point.  A client may sit on another machine with
a redis connection as its only link to the server.  So whatever a client
needs to know has to be written into redis by the server side, and whatever
it wants done has to travel as a request.

A request is small and says WHAT is wanted, never HOW to make it.  For a
cache build that is the data source, a range along a coordinate, a
resolution and the data source keys the blocks are made with::

    { "type": "cache", "source": "tracers/tracers-2/l2/efi_eac_spec",
      "ranges": { "time": ["2026-09-27T00:00:00","2026-09-28T00:00:00"] },
      "res": "60 s",
      "keys": { "read.data": "tscs.bx" },
      "preset": "flex",
      "ifOlderThan": "2026-11-07T06:00:00Z" }

"keys" are the source's own key = value pairs, by the names its command
templates use.  They are not the parameters of a web query: the work
queue sits below the web interface, and a query's parameters have been
turned into keys before a request is written.  The range and the
resolution are never given as keys, the daemon sets those block by block
from "ranges" and "res".

"preset" is optional.  It names a block of ready made key values in the
source's definition (internal.json, parameters.defaults); the keys of the
request are laid over it.  A person typing a request uses one to be spared
the output format keys.  The web server names none, it writes out every
key it used.

"ifOlderThan" is optional too: blocks written before that time are built
again.

The daemon works out the reader command and the file names when it RUNS the
request, from the catalog as it is at that moment.  A request is therefore
never out of step with the catalog, and it is a format a shell script can
write by hand.  The price is that a request can turn out to be impossible
only when it is run; those go to the failed list with the reason, they are
not dropped silently.

Two requests for the same work are the same task.  A digest is taken over
the request with its bookkeeping members left out (task number, time
queued, who asked), and a push that matches a pending digest returns the
existing task number.

Times inside redis are always UTC with an explicit zone.  Programs that
talk to people convert to and from local time at the edge.

Redis keys
----------

No prefix is used.  Two servers sharing one redis use different database
numbers (WORK_QUEUE_CONN = host:port:dbnum).

  task_queue        LIST of requests, JSON text.  New ones are pushed on
                    the left, the daemon takes from the right.
  task_queue:low    LIST, the same, for work that can wait.  Taken only
                    when task_queue is empty.
  working:<worker>  LIST, the request a worker is busy with.  A request is
                    MOVED here from a queue, so it is not lost if the
                    worker dies; see recoverLost().
  task_failed       LIST of requests that could not be run, with the reason
  nextid            counter that task numbers are drawn from
  pending:<digest>  marks a request as already queued, holds its task
                    number, expires after PENDING_TTL seconds
  task:<number>     HASH, the record of one task: state, type, a one line
                    description, the request, step counters, times, worker,
                    last error and, for a task that answers a question,
                    the result.  Expires WORK_RECORD_TTL after queuing,
                    renewed when the task ends.
  tasks:active      SET of task numbers that are queued or running
  tasks:recent      LIST of the last RECENT_MAX task numbers to end
  events            publish/subscribe channel with progress ticks.  Only a
                    hint for programs that are watching: a tick can be
                    missed, the task record is what is true.
  worker:<name>     HASH, a worker's sign of life: host, pid, current task.
                    Expires WORKER_TTL seconds after the last renewal.

A task's state is one of: queued, running, done, failed, flushed.
"""

import hashlib
import json
import os
import re
import socket
from datetime import datetime, timezone

try:
	import redis
	from redis.retry import Retry
	from redis.backoff import NoBackoff
	g_bHaveRedis = True
except ImportError:
	g_bHaveRedis = False

from .. import errors as E
from .. import duration
from .. import keys as K


# ########################################################################## #
# Task numbers as people see them

def fmtTask(nId):
	"""Digits grouped with dashes for reading: 4223891 -> '4-223-891'.

	Grouped from the RIGHT, as thousands are, so a number reads the same as
	it grows.  Only for display.  Redis, requests and log files hold the
	plain integer.
	"""
	return '{:,}'.format(int(nId)).replace(',', '-')


def parseTask(sId):
	"""Accept '4-223-891' or '4223891'.

	:raises: QueryError if the text is not a task number.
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
KEY_ACTIVE    = 'tasks:active'
KEY_RECENT    = 'tasks:recent'
KEY_EVENTS    = 'events'

def taskKey(nId):       return 'task:%d'%int(nId)
def pendingKey(sDig):   return 'pending:%s'%sDig
def workerKey(sName):   return 'worker:%s'%sName
def workingKey(sName):  return 'working:%s'%sName

RECENT_MAX    = 100   # finished tasks kept on tasks:recent
FAILED_MAX    = 500   # failed request records kept
PENDING_TTL   = 600   # seconds a "same request already queued" mark lives
WORKER_TTL    = 300   # seconds a worker's sign of life lasts unrenewed

# Members of a request that record its handling, not the work wanted.  They
# are left out of the digest, so asking twice for the same work gives the
# same task whoever asks and whenever.
BOOKKEEPING = ('task', 'queued', 'requester', 'rhost', 'user')


# ########################################################################## #
# Times.  UTC with an explicit zone inside redis, always ISO 8601.

def utcNow():
	"""The current instant as stored, for example 2026-11-07T05:00:01Z"""
	return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parseUtc(sTime):
	"""Parse a stored timestamp to seconds since 1970.

	Accepts a trailing Z or an explicit offset.  A time without a zone is
	refused: such a time only has one meaning where it was typed, and a
	request may be read on another machine.

	:raises: QueryError on anything else.
	"""
	try:
		dt = datetime.fromisoformat(str(sTime).replace('Z', '+00:00'))
	except ValueError:
		raise E.QueryError("Can't parse UTC time '%s'"%sTime)
	if dt.tzinfo is None:
		raise E.QueryError(
			"Time '%s' has no zone; times in requests must be explicit UTC"%sTime)
	return dt.timestamp()


def ttlSecs(dConf):
	"""How long a task record is kept, in whole seconds.

	WORK_RECORD_TTL in dasflex.conf takes a duration like "2 weeks" or
	"36 hours".  Two weeks if not set.
	"""
	return int(duration.toSec(dConf.get('WORK_RECORD_TTL', '2 weeks')))


# ########################################################################## #
# The connection

class QueueBroker(object):
	"""Thin wrapper around the redis client.  Every redis method is passed
	through; the one thing added is that redis errors come out as dasFlex
	ServerError, so callers have one kind of exception to handle.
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


def getBroker(fLog, dConf, rConnectSecs=3.0, rReadSecs=5.0):
	"""Connect to the redis server named in dasflex.conf.

	WORK_QUEUE_BROKER must be redis (the default); WORK_QUEUE_CONN is
	host:port:dbnum.

	:param rConnectSecs: how long to wait for the connection.  The web
	   server passes less, it calls this while a client waits for data and
	   a redis that does not answer must not hold that up.
	:param rReadSecs: how long to wait for any one reply.  A caller that
	   uses takeRequest() with a wait must pass more than that wait, or the
	   reply "nothing came" races the read timeout.
	:returns: a QueueBroker, or None if there is no connection.  The reason
	   is written to fLog.  No connection is an everyday event for the web
	   server (it then answers the query without queuing anything), so this
	   does not raise.
	"""
	if not g_bHaveRedis:
		fLog.write("   QUEUE: the python redis module is not installed")
		return None

	if 'WORK_QUEUE_BROKER' in dConf:
		if dConf['WORK_QUEUE_BROKER'].lower() != 'redis':
			fLog.write(
				"   QUEUE: configuration error, only redis is supported, not "
				"WORK_QUEUE_BROKER = %s"%dConf['WORK_QUEUE_BROKER'])
			return None

	lConn = ['localhost', 6379, 0]
	try:
		if 'WORK_QUEUE_CONN' in dConf:
			l = dConf['WORK_QUEUE_CONN'].split(':')
			lConn[0] = l[0]
			if len(l) > 1: lConn[1] = int(l[1])
			if len(l) > 2: lConn[2] = int(l[2])
	except ValueError:
		fLog.write("   QUEUE: configuration error, WORK_QUEUE_CONN = %s is "
		           "not host:port:dbnum"%dConf['WORK_QUEUE_CONN'])
		return None

	try:
		# All set here, not left to redis-py, whose defaults changed in 8.0:
		#
		#  * The read timeout went from none to 5 s, see rReadSecs.
		#
		#  * The protocol went from RESP2 to RESP3.  RESP3 needs redis 6 or
		#    later; an older server works, but each connection then logs a
		#    warning on standard error.  Nothing here uses RESP3.
		#
		#  * A failed command is retried 3 times with growing pauses, and a
		#    refused connection about 10 times, 4.4 s in all.  The web
		#    server pays that on each cache miss while the client waits.
		#    One immediate retry is kept: it reconnects a pooled connection
		#    that redis or a firewall closed while idle.
		broker = QueueBroker(
			host=lConn[0], port=lConn[1], db=lConn[2],
			socket_connect_timeout=rConnectSecs, socket_timeout=rReadSecs,
			protocol=2, decode_responses=True,
			retry=Retry(NoBackoff(), 1, supported_errors=(
				redis.exceptions.ConnectionError, redis.exceptions.TimeoutError,
				socket.timeout)))
		broker.ping()
	except Exception as e:
		fLog.write("   QUEUE: no redis server at %s:%d, db=%d (%s)"%(
			lConn[0], lConn[1], lConn[2], str(e)))
		return None

	return broker


# ########################################################################## #
# The form of a request
#
# This module owns how requests are written, because that is what the
# client, the server and the daemon have to agree on.  It checks that a
# request is well formed.  Whether it can be carried out (does the source
# exist, does it have that resolution) is only known to the task module,
# and is checked when the request is run.

def _sourceId(dReq):
	sSrc = dReq.get('source')
	if not isinstance(sSrc, str) or len(sSrc.strip('/')) == 0:
		raise E.QueryError("Request has no source id")
	for sComp in sSrc.split('/'):
		if sComp in ('', '.', '..'):
			raise E.QueryError("Bad source id '%s'"%sSrc)
	return sSrc


def _onlyMembers(dReq, tKnown):
	"""A member that is not known is refused, not passed over.  A request
	written by hand with "keys" misspelled would otherwise be carried out
	without them, and build blocks nobody asked for."""
	for sName in dReq:
		if (sName not in tKnown) and (sName not in BOOKKEEPING):
			raise E.QueryError(
				"Request member '%s' is not known, a '%s' request has: %s"%(
				sName, dReq.get('type'), ', '.join(tKnown)))


def _cacheShape(dReq):
	"""Check a "cache" request, return a one line description of it."""
	_onlyMembers(dReq, ('type', 'source', 'ranges', 'res', 'keys', 'preset',
	                    'ifOlderThan'))
	sSrc = _sourceId(dReq)

	dRanges = dReq.get('ranges')
	if not isinstance(dRanges, dict) or len(dRanges) == 0:
		raise E.QueryError("Request has no coordinate ranges")
	lAbout = []
	for sCoord in sorted(dRanges):
		lRng = dRanges[sCoord]
		if (not isinstance(lRng, list)) or (len(lRng) != 2):
			raise E.QueryError(
				"Range for '%s' is not a [min, max] pair"%sCoord)
		lAbout.append('%s to %s'%(lRng[0], lRng[1]))

	if not isinstance(dReq.get('res'), str) or len(dReq['res']) == 0:
		raise E.QueryError("Request has no resolution")

	dKeys = dReq.get('keys', {})
	if not isinstance(dKeys, dict):
		raise E.QueryError("Request keys member is not an object")
	for sKey in dKeys:
		sWhy = rangeKeyTrouble(sKey, dRanges)
		if sWhy:
			raise E.QueryError(sWhy)

	if ('preset' in dReq) and (
	   not isinstance(dReq['preset'], str) or len(dReq['preset']) == 0):
		raise E.QueryError("Request preset member is not a name")

	if 'ifOlderThan' in dReq:
		parseUtc(dReq['ifOlderThan'])  # raises QueryError itself

	return '%s, %s, %s'%(sSrc, dReq['res'], ', '.join(lAbout))


def rangeKeyTrouble(sKey, lCoords):
	"""Say why a key may not be given in a cache request, or None if it may.

	The keys that hold the range and the resolution of a coordinate the
	request runs along are set by the daemon, once for every block, from
	"ranges" and "res".  One given by hand as well would either be
	overwritten without a word or, worse, not be.

	:param lCoords: names of the coordinates the request has ranges for.
	"""
	t = K.coordRole(sKey)
	if (t is None) or (t[0] not in lCoords):
		return None
	if t[1] in ('min', 'max'):
		return ("The key '%s' is set from the %s range of the request, "
		        "it can not be given as well"%(sKey, t[0]))
	if t[1] == 'res':
		return ("The key '%s' is set from the resolution of the request, "
		        "it can not be given as well"%sKey)
	return None


def _keysShape(dReq):
	"""Check a "keys" request: which keys does a data source take?"""
	_onlyMembers(dReq, ('type', 'source'))
	return 'keys of %s'%_sourceId(dReq)


# Request type -> function that checks one and describes it in a line
g_dShapes = {
	'cache': _cacheShape,
	'keys':  _keysShape,
}


def validateRequest(dReq):
	"""Check that a request is well formed.

	:returns: a one line description of the request, for task listings.
	:raises: QueryError naming the first problem found.
	"""
	if not isinstance(dReq, dict):
		raise E.QueryError("Request is not a JSON object")

	sType = dReq.get('type')
	if not isinstance(sType, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', sType):
		raise E.QueryError("Request has no usable 'type' member")

	if sType not in g_dShapes:
		raise E.QueryError("Unknown request type '%s'"%sType)

	return g_dShapes[sType](dReq)


def canonical(dReq):
	"""Write the work a request asks for as one fixed text.

	Bookkeeping members are left out, keys are sorted and no spaces are
	added, so that the same work always gives the same text.
	"""
	dWork = {}
	for sKey in dReq:
		if sKey not in BOOKKEEPING:
			dWork[sKey] = dReq[sKey]
	return json.dumps(dWork, sort_keys=True, separators=(',', ':'))


def digest(dReq):
	"""A fingerprint of the work a request asks for."""
	return hashlib.sha256(canonical(dReq).encode('utf-8')).hexdigest()


# ########################################################################## #
# Putting work on the queue

def pushRequest(fLog, dConf, broker, dReq, bLow=False, bNext=False):
	"""Queue one request and open its task record.

	:param dReq: the request dictionary.  The copy that is queued also gets
	   the task number ("task") and the time ("queued").
	:param bLow: put it on the low priority queue.
	:param bNext: put it at the head of the normal queue, to be the next
	   one taken.  For a question someone is waiting on the answer to.
	:returns: (nTask, bNew).  If the same work is already queued its task
	   number comes back with bNew False and nothing is added.
	:raises: QueryError for a badly formed request, ServerError if redis
	   fails.
	"""
	sAbout = validateRequest(dReq)
	sDig = digest(dReq)
	sPend = pendingKey(sDig)

	sHave = broker.get(sPend)
	if sHave:
		fLog.write("   QUEUE: already queued as task %s"%sHave)
		return (int(sHave), False)

	nId = int(broker.incr(KEY_NEXTID))
	if not broker.set(sPend, str(nId), nx=True, ex=PENDING_TTL):
		sHave = broker.get(sPend)
		if sHave:  # another process queued the same work a moment ago
			fLog.write("   QUEUE: already queued as task %s"%sHave)
			return (int(sHave), False)
		# its mark expired in between; ours goes ahead

	dPush = dict(dReq)
	dPush['task'] = nId
	if 'queued' not in dPush:
		dPush['queued'] = utcNow()

	dRec = {
		'state':   'queued',
		'type':    dReq['type'],
		'about':   sAbout,
		'request': canonical(dReq),
		'queued':  dPush['queued'],
		'stepsTotal': '0', 'stepsDone': '0',
		'stepsSkipped': '0', 'stepsFailed': '0',
	}
	for sKey in ('requester', 'rhost', 'user'):
		if sKey in dReq:
			dRec[sKey] = str(dReq[sKey])

	sKey = taskKey(nId)
	broker.hset(sKey, mapping=dRec)
	# The record is set to expire from the start, not only when the task
	# ends.  One that is never finished (a worker died, someone emptied the
	# queue by hand) then still goes away in time.
	broker.expire(sKey, ttlSecs(dConf))
	broker.sadd(KEY_ACTIVE, nId)

	sQueue = KEY_QUEUE_LOW if (bLow and not bNext) else KEY_QUEUE
	sRaw = json.dumps(dPush, sort_keys=True, separators=(',', ':'))
	if bNext:
		broker.rpush(sQueue, sRaw)   # the right end is the one taken from
	else:
		broker.lpush(sQueue, sRaw)
	fLog.write("   QUEUE: task %d added to %s"%(nId, sQueue))
	return (nId, True)


def failRequest(fLog, broker, sRaw, sWhy):
	"""Put a request that could not be run on the failed list, with the
	reason.  Someone who pushed a bad request from a script finds it there
	and in the daemon's log.
	"""
	fLog.write("   QUEUE: request failed, %s"%sWhy)
	sRec = json.dumps(
		{'when': utcNow(), 'why': sWhy, 'request': sRaw},
		sort_keys=True)
	broker.lpush(KEY_FAILED, sRec)
	broker.ltrim(KEY_FAILED, 0, FAILED_MAX - 1)


def flush(fLog, broker, fMatch):
	"""Remove waiting requests from both queues.

	Used when the thing a request refers to has changed under it, a data
	source that was imported again for example.  Requests a worker has
	already taken are not touched.

	:param fMatch: called with each waiting request (a dictionary), returns
	   True for the ones to remove.
	:returns: the number removed.  Their task records are kept, in the
	   state "flushed", so that a task does not just vanish from listings.
	"""
	nGone = 0
	for sQueue in (KEY_QUEUE, KEY_QUEUE_LOW):
		for sRaw in broker.lrange(sQueue, 0, -1):
			try:
				dReq = json.loads(sRaw)
			except ValueError:
				continue
			if not isinstance(dReq, dict) or not fMatch(dReq):
				continue
			if int(broker.lrem(sQueue, 1, sRaw)) < 1:
				continue    # a worker took it first
			nGone += 1
			broker.delete(pendingKey(digest(dReq)))
			nId = dReq.get('task')
			if nId:
				_closeTask(broker, nId, 'flushed', '')
				fLog.write("   QUEUE: task %s flushed"%nId)
	return nGone


# ########################################################################## #
# Taking work off the queue, for the work daemon

def workerName():
	"""This process as a worker: host.pid"""
	return '%s.%d'%(socket.gethostname().split('.')[0], os.getpid())


def workerBeat(broker, sWorker, nTask=None):
	"""Renew a worker's sign of life.

	Has to be called more often than every WORKER_TTL seconds for as long
	as the worker lives, or recoverLost() takes it for dead.
	"""
	lParts = sWorker.rsplit('.', 1)
	broker.hset(workerKey(sWorker), mapping={
		'host': lParts[0], 'pid': lParts[-1],
		'task': str(nTask) if nTask else '', 'seen': utcNow(),
	})
	broker.expire(workerKey(sWorker), WORKER_TTL)


def workerGone(broker, sWorker):
	"""A worker that is shutting down in good order says so."""
	broker.delete(workerKey(sWorker))


def workers(broker):
	"""The workers that have shown a sign of life lately.

	:returns: {name: {host, pid, task, seen}}
	"""
	dOut = {}
	for sKey in broker.keys(workerKey('*')):
		dRec = broker.hgetall(sKey)
		if dRec:
			dOut[sKey[len(workerKey('')):]] = dRec
	return dOut


def takeRequest(broker, sWorker, nWaitSecs=0):
	"""Take the next request, the normal queue before the low one.

	The request is moved to the worker's own list in a single redis step,
	it is never held only in the memory of a process.  Call doneRequest()
	or returnRequest() when finished with it.

	:param nWaitSecs: 0 returns at once if both queues are empty.  More
	   waits that long for something to arrive on the normal queue.  The low
	   queue is looked at again after the wait.
	:returns: the request as JSON text, or None.
	"""
	sWork = workingKey(sWorker)
	sRaw = broker.rpoplpush(KEY_QUEUE, sWork)
	if sRaw is None:
		sRaw = broker.rpoplpush(KEY_QUEUE_LOW, sWork)
	if (sRaw is None) and (nWaitSecs > 0):
		sRaw = broker.brpoplpush(KEY_QUEUE, sWork, timeout=nWaitSecs)
		if sRaw is None:
			sRaw = broker.rpoplpush(KEY_QUEUE_LOW, sWork)
	return sRaw


def doneRequest(broker, sWorker, sRaw):
	"""The worker has dealt with a request, well or badly."""
	broker.lrem(workingKey(sWorker), 1, sRaw)


def returnRequest(fLog, broker, sWorker, sRaw):
	"""Give a request back unfinished, to be the next one taken.

	For a worker that is told to stop part way through.
	"""
	_requeue(fLog, broker, sRaw)
	broker.lrem(workingKey(sWorker), 1, sRaw)


def _requeue(fLog, broker, sRaw):
	# The right end is the end workers take from
	broker.rpush(KEY_QUEUE, sRaw)
	try:
		nId = json.loads(sRaw).get('task')
	except (ValueError, AttributeError):
		nId = None
	if nId:
		broker.hset(taskKey(nId), mapping={'state': 'queued', 'worker': ''})
		fLog.write("   QUEUE: task %s back on the queue"%nId)


def recoverLost(fLog, broker):
	"""Put back requests held by workers that no longer exist.

	A worker that is killed outright leaves its request on its own list.
	Any such list whose worker shows no sign of life is emptied back onto
	the queue.

	:returns: the number of requests put back.
	"""
	nBack = 0
	nPre = len(workingKey(''))
	for sKey in broker.keys(workingKey('*')):
		if broker.exists(workerKey(sKey[nPre:])):
			continue
		while True:
			sRaw = broker.rpop(sKey)
			if sRaw is None:
				break
			_requeue(fLog, broker, sRaw)
			nBack += 1
		broker.delete(sKey)
	return nBack


# ########################################################################## #
# The record of a task, kept up by whatever runs it
#
# Work is counted in "steps".  What a step is belongs to the task type: for
# a cache build it is one block file.

def taskStart(broker, nId, sWorker, nStepsTotal):
	"""Mark a task as running."""
	broker.hset(taskKey(nId), mapping={
		'state': 'running', 'worker': sWorker,
		'started': utcNow(), 'stepsTotal': str(nStepsTotal),
	})
	workerBeat(broker, sWorker, nId)


def taskProgress(broker, nId, nDone, nSkipped, nFailed, sNote=''):
	"""Update the step counters and tell anyone watching."""
	dUp = {
		'stepsDone': str(nDone), 'stepsSkipped': str(nSkipped),
		'stepsFailed': str(nFailed),
	}
	if sNote:
		dUp['note'] = sNote
	broker.hset(taskKey(nId), mapping=dUp)
	broker.publish(KEY_EVENTS, json.dumps(
		{'task': nId, 'done': nDone, 'skipped': nSkipped,
		 'failed': nFailed}, sort_keys=True, separators=(',', ':')))


def _closeTask(broker, nId, sState, sError):
	sKey = taskKey(nId)
	dUp = {'state': sState, 'finished': utcNow()}

	# "took" could be worked out from the two times, but it is stored: a
	# plain number of seconds is easy to sort on when hunting slow tasks.
	sStarted = broker.hget(sKey, 'started')
	if sStarted:
		try:
			dUp['took'] = '%d'%max(0, int(round(
				parseUtc(dUp['finished']) - parseUtc(sStarted))))
		except E.QueryError:
			pass  # a damaged record should not keep a task from closing

	if sError:
		dUp['lastError'] = sError
	broker.hset(sKey, mapping=dUp)
	broker.srem(KEY_ACTIVE, nId)

	# The work is no longer pending, so the same request may be queued
	# again at once.  Otherwise blocks that were built and then deleted by
	# an admin could not be asked for again until the mark timed out.
	sReq = broker.hget(sKey, 'request')
	if sReq:
		broker.delete(pendingKey(
			hashlib.sha256(sReq.encode('utf-8')).hexdigest()))
	broker.lpush(KEY_RECENT, str(nId))
	broker.ltrim(KEY_RECENT, 0, RECENT_MAX - 1)
	broker.publish(KEY_EVENTS, json.dumps(
		{'task': nId, 'state': sState}, sort_keys=True,
		separators=(',', ':')))
	return dUp


def taskFinish(fLog, dConf, broker, nId, bOk, sError='', result=None):
	"""Close a task's record as done or failed.

	:param result: what the task found out, for a task that answers a
	   question.  Anything JSON can hold; it is kept on the record as text
	   under "result" for the one who asked to read.
	"""
	if result is not None:
		# Before the state changes: whoever is waiting for "done" must
		# find the answer already there
		broker.hset(taskKey(nId), mapping={
			'result': json.dumps(result, sort_keys=True)})
	dUp = _closeTask(broker, nId, 'done' if bOk else 'failed', sError)
	broker.expire(taskKey(nId), ttlSecs(dConf))
	sTook = (', took %s s'%dUp['took']) if 'took' in dUp else ''
	fLog.write("   QUEUE: task %d %s%s"%(nId, dUp['state'], sTook))


class TaskReport(object):
	"""What a task module is handed to say how far along it is.

	A task module calls start() once and progress() after each step.  It
	never sees redis or its own task number, which keeps task code usable
	(and testable) with no queue at all.
	"""

	def __init__(self, broker, nId, sWorker):
		self.broker = broker
		self.nId = nId           # None for a request that carries no number
		self.sWorker = sWorker

	def start(self, nStepsTotal):
		if self.nId:
			taskStart(self.broker, self.nId, self.sWorker, nStepsTotal)

	def progress(self, nDone, nSkipped, nFailed, sNote=''):
		if self.nId:
			taskProgress(self.broker, self.nId, nDone, nSkipped, nFailed, sNote)
		# Every step is also a sign of life, a task can run for hours
		workerBeat(self.broker, self.sWorker, self.nId)


def taskStatus(broker, nId):
	"""One task's record, or None.

	None means the number was never used OR the record has expired, and
	there is no telling which.  Say "unknown or expired" to a person, not
	just "unknown".
	"""
	dRec = broker.hgetall(taskKey(nId))
	return dRec if dRec else None


# ########################################################################## #
# A stand-in for redis, for tests
#
# Kept in the module, not in the test section, because the tests of the
# task modules and of the daemon use it too.

class FakeBroker(object):
	"""Enough of redis, in a dictionary, to run the queue without a server."""

	def __init__(self):
		self.d = {}
		self.published = []

	def ping(self):              return True
	def get(self, k):            return self.d.get(k)
	def exists(self, k):         return 1 if k in self.d else 0
	def delete(self, *lKeys):
		for k in lKeys: self.d.pop(k, None)
	def keys(self, sPtrn):
		rx = re.compile(re.escape(sPtrn).replace('\\*', '.*') + '$')
		return [k for k in self.d if rx.match(k)]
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
	def smembers(self, k):       return set(self.d.get(k, set()))
	def lpush(self, k, v):       self.d.setdefault(k, []).insert(0, v)
	def rpush(self, k, v):       self.d.setdefault(k, []).append(v)
	def rpop(self, k):
		l = self.d.get(k, [])
		v = l.pop() if l else None
		if (k in self.d) and (not l): del self.d[k]   # as redis does
		return v
	def rpoplpush(self, sFrom, sTo):
		v = self.rpop(sFrom)
		if v is not None: self.lpush(sTo, v)
		return v
	def brpoplpush(self, sFrom, sTo, timeout=0):
		return self.rpoplpush(sFrom, sTo)
	def lrange(self, k, i, j):
		l = self.d.get(k, [])
		return list(l[i:] if j == -1 else l[i:j+1])
	def lrem(self, k, n, v):
		l = self.d.get(k, [])
		if v not in l: return 0
		l.remove(v)
		if not l: del self.d[k]
		return 1
	def ltrim(self, k, i, j):
		if k in self.d:          self.d[k] = self.d[k][i:j+1]
	def publish(self, k, v):     self.published.append((k, v))


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.tasks.queue
#
# Most run on the stand-in above.  One test talks to a real redis if one
# answers on localhost, and is skipped if not.

import unittest


class _TestLog(object):
	def __init__(self):       self.lLines = []
	def write(self, sMsg):    self.lLines.append(str(sMsg))


def _req(**dOver):
	dReq = {
		'type': 'cache',
		'source': 'examples/spectra',
		'ranges': {'time': ['2026-09-27T00:00:00', '2026-09-28T00:00:00']},
		'res': '60 s',
		'keys': {'read.opts': '10khz'},
		'preset': 'flex',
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
		                'keys':{}})
		sB = canonical({'keys':{}, 'ranges':{'a':[3,4],'b':[1,2]},
		                'res':'60s', 'source':'x'})
		self.assertEqual(sA, sB)
		self.assertNotIn(' ', sA)

	def test_digest_ignores_bookkeeping(self):
		dA = _req()
		dB = _req()
		dB['requester'] = 'somebody'
		dB['task'] = 42
		dB['queued'] = '2026-11-07T01:00:00Z'
		self.assertEqual(digest(dA), digest(dB))

	def test_digest_sees_the_work(self):
		self.assertNotEqual(digest(_req()), digest(_req(res='600 s')))
		self.assertNotEqual(digest(_req()), digest(_req(preset='das2')))
		self.assertNotEqual(digest(_req()),
			digest(_req(keys={'read.opts': '1khz'})))
		self.assertNotEqual(digest(_req()),
			digest(_req(ifOlderThan='2026-11-07T00:00:00Z')))


class TestValidate(unittest.TestCase):

	def test_good(self):
		self.assertEqual(validateRequest(_req()),
			'examples/spectra, 60 s, 2026-09-27T00:00:00 to 2026-09-28T00:00:00')
		self.assertTrue(validateRequest(
			_req(ifOlderThan='2026-11-07T00:00:00Z')))
		# no preset and no keys at all is a request too
		dReq = _req()
		del dReq['preset']; del dReq['keys']
		self.assertTrue(validateRequest(dReq))
		# the interval is an ordinary key as far as the queue goes
		self.assertTrue(validateRequest(_req(keys={'read.time.inter':'60'})))
		self.assertEqual(validateRequest(
			{'type':'keys', 'source':'examples/spectra'}),
			'keys of examples/spectra')

	def test_bad(self):
		self.assertRaises(E.QueryError, validateRequest, [])
		self.assertRaises(E.QueryError, validateRequest, _req(type='mine'))
		self.assertRaises(E.QueryError, validateRequest, _req(type='../x'))
		self.assertRaises(E.QueryError, validateRequest, _req(source='a/../b'))
		self.assertRaises(E.QueryError, validateRequest, _req(ranges={}))
		self.assertRaises(E.QueryError, validateRequest,
			_req(ranges={'time': ['2026']}))
		self.assertRaises(E.QueryError, validateRequest, _req(res=''))
		# a time without a zone is refused
		self.assertRaises(E.QueryError, validateRequest,
			_req(ifOlderThan='2026-11-07T00:00:00'))
		self.assertRaises(E.QueryError, validateRequest, _req(keys=['a=b']))
		self.assertRaises(E.QueryError, validateRequest, _req(preset=''))

	def test_unknown_member_is_refused(self):
		# a misspelled member must not be passed over in silence
		for sName in ('params', 'convention', 'key', 'ifolderthan'):
			with self.assertRaises(E.QueryError) as ctx:
				validateRequest(_req(**{sName: 'x'}))
			self.assertIn(sName, str(ctx.exception))

	def test_range_and_resolution_are_not_keys(self):
		for sKey in ('read.time.min', 'read.time.max', 'bin.time.max'):
			with self.assertRaises(E.QueryError) as ctx:
				validateRequest(_req(keys={sKey: '1'}))
			self.assertIn(sKey, str(ctx.exception))
		# the same shape of name along a coordinate the request does not
		# run along is the source's own business
		self.assertTrue(validateRequest(_req(keys={'read.scet.min': '1'})))


class TestQueue(unittest.TestCase):

	def setUp(self):
		self.fLog = _TestLog()
		self.broker = FakeBroker()
		self.dConf = {'WORK_RECORD_TTL': '2 weeks'}

	def _push(self, **dOver):
		bLow = dOver.pop('bLow', False)
		return pushRequest(self.fLog, self.dConf, self.broker, _req(**dOver),
		                   bLow=bLow)

	def test_tasknum_and_dedup(self):
		(nA, bNewA) = self._push()
		(nB, bNewB) = self._push()
		self.assertEqual(nA, 1)
		self.assertTrue(bNewA)
		self.assertEqual(nB, nA)       # same work, same task number
		self.assertFalse(bNewB)
		self.assertEqual(len(self.broker.d[KEY_QUEUE]), 1)

		(nC, bNewC) = self._push(res='600 s')
		self.assertEqual(nC, 2)
		self.assertTrue(bNewC)

	def test_task_record(self):
		(nId, _) = self._push()
		dRec = taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'queued')
		self.assertEqual(dRec['type'], 'cache')
		self.assertTrue(dRec['about'].startswith('examples/spectra, 60 s'))
		self.assertEqual(json.loads(dRec['request'])['source'], 'examples/spectra')
		self.assertIn('1', self.broker.d[KEY_ACTIVE])

	def test_take_in_priority_order(self):
		self._push(bLow=True)
		self._push(res='600 s')
		dFirst = json.loads(takeRequest(self.broker, 'w.1'))
		self.assertEqual(dFirst['res'], '600 s')  # normal queue first
		dSecond = json.loads(takeRequest(self.broker, 'w.1'))
		self.assertEqual(dSecond['res'], '60 s')
		self.assertIsNone(takeRequest(self.broker, 'w.1'))

	def test_a_question_goes_first(self):
		self._push()
		pushRequest(self.fLog, self.dConf, self.broker,
			{'type':'keys', 'source':'examples/spectra'}, bNext=True)
		self.assertEqual(
			json.loads(takeRequest(self.broker, 'w.1'))['type'], 'keys')

	def test_result_is_there_when_done(self):
		(nId, _) = pushRequest(self.fLog, self.dConf, self.broker,
			{'type':'keys', 'source':'examples/spectra'})
		taskFinish(self.fLog, self.dConf, self.broker, nId, True,
		           result={'keys': ['read.opts']})
		dRec = taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'done')
		self.assertEqual(json.loads(dRec['result']), {'keys': ['read.opts']})

	def test_taken_request_is_held_until_done(self):
		self._push()
		sRaw = takeRequest(self.broker, 'w.1')
		self.assertEqual(self.broker.d[workingKey('w.1')], [sRaw])
		doneRequest(self.broker, 'w.1', sRaw)
		self.assertNotIn(workingKey('w.1'), self.broker.d)

	def test_return_puts_it_next(self):
		(nA, _) = self._push()
		self._push(res='600 s')
		sRaw = takeRequest(self.broker, 'w.1')
		taskStart(self.broker, nA, 'w.1', 3)
		returnRequest(self.fLog, self.broker, 'w.1', sRaw)
		self.assertEqual(taskStatus(self.broker, nA)['state'], 'queued')
		self.assertEqual(takeRequest(self.broker, 'w.2'), sRaw)

	def test_recover_from_dead_worker(self):
		(nA, _) = self._push()
		sRaw = takeRequest(self.broker, 'dead.1')
		taskStart(self.broker, nA, 'dead.1', 3)      # also a sign of life
		self.assertEqual(recoverLost(self.fLog, self.broker), 0)
		workerGone(self.broker, 'dead.1')            # now it is dead
		self.assertEqual(recoverLost(self.fLog, self.broker), 1)
		self.assertEqual(takeRequest(self.broker, 'w.2'), sRaw)
		self.assertEqual(taskStatus(self.broker, nA)['state'], 'queued')

	def test_flush(self):
		(nA, _) = self._push()
		(nB, _) = self._push(source='examples/random')
		(nC, _) = self._push(source='examples/random', res='600 s', bLow=True)
		n = flush(self.fLog, self.broker,
		          lambda d: d.get('source') == 'examples/random')
		self.assertEqual(n, 2)
		self.assertEqual(taskStatus(self.broker, nB)['state'], 'flushed')
		self.assertEqual(taskStatus(self.broker, nC)['state'], 'flushed')
		self.assertEqual(taskStatus(self.broker, nA)['state'], 'queued')
		self.assertEqual(json.loads(takeRequest(self.broker, 'w.1'))['task'], nA)
		self.assertIsNone(takeRequest(self.broker, 'w.1'))
		# the same work can be asked for again right away
		(nD, bNew) = self._push(source='examples/random')
		self.assertTrue(bNew)

	def test_lifecycle(self):
		(nId, _) = self._push()
		taskStart(self.broker, nId, 'testhost.123', 18)
		taskProgress(self.broker, nId, 8, 1, 0)
		dRec = taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'running')
		self.assertEqual(dRec['stepsTotal'], '18')
		self.assertEqual(dRec['stepsDone'], '8')
		self.assertEqual(workers(self.broker)['testhost.123']['task'], str(nId))
		taskFinish(self.fLog, self.dConf, self.broker, nId, True)
		dRec = taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'done')
		self.assertGreaterEqual(int(dRec['took']), 0)
		self.assertNotIn(str(nId), self.broker.d[KEY_ACTIVE])
		self.assertEqual(self.broker.d[KEY_RECENT], [str(nId)])
		self.assertTrue(len(self.broker.published) >= 2)

	def test_finished_work_can_be_asked_for_again(self):
		(nA, _) = self._push()
		sRaw = takeRequest(self.broker, 'w.1')
		(nSame, bNew) = self._push()          # still in hand: the same task
		self.assertEqual((nSame, bNew), (nA, False))
		taskFinish(self.fLog, self.dConf, self.broker, nA, True)
		doneRequest(self.broker, 'w.1', sRaw)
		(nB, bNew) = self._push()
		self.assertTrue(bNew)
		self.assertNotEqual(nB, nA)

	def test_failed_request(self):
		failRequest(self.fLog, self.broker, '{bad json', 'no parse')
		dRec = json.loads(self.broker.d[KEY_FAILED][0])
		self.assertEqual(dRec['why'], 'no parse')


TEST_DB = 9   # redis database number the live test may write to


def liveTestBroker():
	"""A real redis for tests, or None.  Does not hang: inside a sandbox
	with no network the connection is refused and the test is skipped."""
	if not g_bHaveRedis:
		return None
	try:
		b = QueueBroker(host='localhost', port=6379, db=TEST_DB,
		                socket_connect_timeout=1, socket_timeout=5,
		                protocol=2, decode_responses=True)
		b.ping()
		return b
	except Exception:
		return None


class TestLiveRedis(unittest.TestCase):
	"""The same calls against a real server, since the stand-in can only
	show that the code agrees with my idea of redis."""

	def setUp(self):
		self.broker = liveTestBroker()
		if self.broker is None:
			self.skipTest("no redis on localhost (normal inside a sandbox)")

	def test_wait_ends_before_read_timeout(self):
		# The worker case: an empty blocking wait one second shorter than
		# the read timeout must come back with nothing, not an error.
		broker = getBroker(_TestLog(),
			{'WORK_QUEUE_CONN': 'localhost:6379:%d'%TEST_DB}, 1.0, rReadSecs=2.0)
		self.assertIsNotNone(broker)
		dKw = broker.broker.connection_pool.connection_kwargs
		self.assertEqual((dKw['socket_timeout'], dKw['protocol']), (2.0, 2))
		sKey = 'unittest_empty.%d'%os.getpid()
		self.assertIsNone(broker.brpoplpush(sKey, sKey + '.to', timeout=1))

	def test_round_trip(self):
		fLog = _TestLog()
		dConf = {'WORK_RECORD_TTL': '60 s'}
		dReq = _req(source='examples/unittest_scratch')
		sWorker = 'unittest.%d'%os.getpid()
		(nId, bNew) = pushRequest(fLog, dConf, self.broker, dReq)
		try:
			self.assertTrue(bNew)
			sRaw = takeRequest(self.broker, sWorker, 1)
			self.assertIsNotNone(sRaw)
			dBack = json.loads(sRaw)
			self.assertEqual(dBack['task'], nId)
			self.assertEqual(digest(dBack), digest(dReq))
			self.assertEqual(self.broker.lrange(workingKey(sWorker), 0, -1), [sRaw])
			taskStart(self.broker, nId, sWorker, 1)
			self.assertIn(sWorker, workers(self.broker))
			taskProgress(self.broker, nId, 1, 0, 0)

			# told to stop: give it back, take it again
			returnRequest(fLog, self.broker, sWorker, sRaw)
			self.assertEqual(taskStatus(self.broker, nId)['state'], 'queued')
			self.assertEqual(takeRequest(self.broker, sWorker), sRaw)

			taskFinish(fLog, dConf, self.broker, nId, True)
			doneRequest(self.broker, sWorker, sRaw)
			self.assertEqual(taskStatus(self.broker, nId)['state'], 'done')
			self.assertEqual(self.broker.exists(workingKey(sWorker)), 0)
		finally:  # leave nothing behind
			workerGone(self.broker, sWorker)
			self.broker.delete(taskKey(nId), pendingKey(digest(dReq)),
			                   workingKey(sWorker))
			self.broker.srem(KEY_ACTIVE, nId)
			self.broker.lrem(KEY_RECENT, 0, str(nId))
			flush(fLog, self.broker,
			      lambda d: d.get('source') == 'examples/unittest_scratch')


if __name__ == '__main__':
	unittest.main()
