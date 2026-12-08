#!/usr/bin/env python3
"""dasflex_workd, the work daemon: carries out requests from the work queue.

The web server answers data queries.  Work that would make a client wait,
building cache blocks above all, is written to a queue in redis instead
(tasks/queue.py) and done here, in the background.

What this program knows: the queue, worker processes, signals and logging.
What it does not know: how any kind of work is done.  Each request has a
"type", and g_dTaskModules below names the module that handles each type.
That module is loaded the first time a request of its type arrives.

A task module provides one class:

   class Task:
      def __init__(self, fLog, dConf, dReq, report)
      def run(self)        returns {'ok': bool, 'error': text, ...}; a task
                           that answers a question adds 'result', which
                           is kept on the task record for the asker
      def shutdown(self)   called from a signal handler: stop soon, run()
                           then raises dasflex.errors.CancelOp

How it runs
-----------

One parent process starts N workers (-w) and then only minds them: it
restarts one that dies, renews their signs of life in redis, and puts back
on the queue any request that was held by a worker that no longer exists.

Each worker is a loop: take a request, run its task, record the result.
A request is MOVED from the queue to the worker's own list in redis while
it is worked on, so a worker that is killed loses nothing.

The program stays in the foreground and logs to standard error, which is
what systemd expects (Type=simple; the journal keeps the log).  It does
not detach itself or write a pid file.  How much is logged is set with -l:
at "info" one line when a task starts and one when it ends, at "debug"
also how each request was worked out and every command that was run.

Stopping (SIGTERM or SIGINT): the block or step in progress is given up,
the request goes back to the head of the queue, and the next start picks
it up.  Finished blocks are kept, so little is lost.

The settings in dasflex.conf are read once at start.  Restart the daemon
after changing them.  Data source definitions in the catalog are read anew
for each request.
"""

import importlib
import json
import os
import signal
import sys
import time
import traceback

from dasflex import cmdline
from dasflex import conf
from dasflex import errors as E
from dasflex.tasks import queue as Q

# Request type -> the module that carries it out
g_dTaskModules = {
	'cache': 'dasflex.tasks.cachetask',
	'keys':  'dasflex.tasks.keystask',
}

WAIT_SECS     = 5     # longest a worker waits on an empty queue before it
                      # looks at the low priority queue and its stop flag
MIND_SECS     = 2     # how often the parent looks at its workers
RECOVER_SECS  = 60    # how often the parent looks for orphaned requests
STOP_SECS     = 20    # how long workers get to stop before they are killed
RESTART_SECS  = 10    # pause before replacing a worker that died
REDIS_SECS    = 30    # pause between attempts to reach redis
READ_SECS     = WAIT_SECS + 10   # a worker's redis read timeout, longer
                      # than WAIT_SECS so an empty wait ends before it does


# ########################################################################## #

class Log(object):
	"""Timestamped lines on standard error, tagged with who wrote them.

	Messages below the console level are dropped, see cmdline.levelOf()
	for how a message's level is told.  The level is the same for every
	Log of the process, and for the worker processes forked from it.
	"""
	sLevel = 'info'

	def __init__(self, sWho):
		self.sWho = sWho

	def write(self, sMsg):
		if not cmdline.shown(sMsg, Log.sLevel):
			return
		sWhen = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())
		for sLine in str(sMsg).split('\n'):
			if len(sLine.strip()) > 0:
				sys.stderr.write('[%s %s] %s\n'%(sWhen, self.sWho, sLine.rstrip()))
		sys.stderr.flush()


def setEnvironment(fLog, dConf):
	"""Give reader programs the same search paths the web server gives
	them, so that a block is built by the same programs that would answer
	the query live."""
	conf.envPathMunge("PATH", dConf.get('BIN_PATH'))
	conf.envPathMunge("LD_LIBRARY_PATH", dConf.get('LIB_PATH'))

	# The server's directory for temporary files belongs to the web server
	# account, and this daemon usually runs as another.  Use it if it can
	# be written, otherwise stay with the system's.
	sTmp = conf.envTmpDir(dConf)
	if sTmp is None:
		fLog.write("INFO: no usable TMP_PATH, programs use the system's "
		           "directory for temporary files")


# ########################################################################## #
# One worker

class Worker(object):
	"""The loop of a single worker process.  Split into small steps so the
	tests can drive it without processes or signals."""

	def __init__(self, fLog, dConf, broker, sName):
		self.fLog = fLog
		self.dConf = dConf
		self.broker = broker
		self.sName = sName
		self.bStop = False
		self.task = None        # the task being run, for stop()
		self.dModules = {}

	def stop(self):
		"""Signal handler body: finish up as soon as possible."""
		self.bStop = True
		task = self.task
		if task is not None:
			task.shutdown()

	def _module(self, sType):
		if sType not in self.dModules:
			if sType not in g_dTaskModules:
				raise E.QueryError("This daemon has no task module for "
				                   "requests of type '%s'"%sType)
			try:
				self.dModules[sType] = importlib.import_module(g_dTaskModules[sType])
			except ImportError as e:
				raise E.ServerError("Can't load %s: %s"%(g_dTaskModules[sType], e))
		return self.dModules[sType]

	def _fail(self, sRaw, nId, sWhy):
		Q.failRequest(self.fLog, self.broker, sRaw, sWhy)
		if nId:
			Q.taskFinish(self.fLog, self.dConf, self.broker, nId, False, sWhy)

	def handle(self, sRaw):
		"""Carry out one request taken from the queue.

		:returns: False if the request was given back unfinished because
		   the worker was told to stop, True otherwise.
		"""
		(fLog, broker) = (self.fLog, self.broker)
		nId = None
		try:
			dReq = json.loads(sRaw)
			if isinstance(dReq, dict):
				nId = dReq.get('task')
			sAbout = Q.validateRequest(dReq)
			mod = self._module(dReq['type'])
		except (ValueError, E.DasError) as e:
			self._fail(sRaw, nId, str(e))
			Q.doneRequest(broker, self.sName, sRaw)
			return True

		fLog.write("Task %s: %s"%(nId if nId else '(no number)', sAbout))

		if self.bStop:   # told to stop between taking it and starting it
			Q.returnRequest(fLog, broker, self.sName, sRaw)
			return False

		report = Q.TaskReport(broker, nId, self.sName)
		try:
			self.task = mod.Task(fLog, self.dConf, dReq, report)
			if self.bStop:           # the signal came while it was created
				self.task.shutdown()
			dSum = self.task.run()
			if nId:
				Q.taskFinish(fLog, self.dConf, broker, nId,
				             bool(dSum.get('ok', True)), dSum.get('error', ''),
				             dSum.get('result'))
		except E.CancelOp as e:
			fLog.write("   %s"%str(e))
			Q.returnRequest(fLog, broker, self.sName, sRaw)
			return False
		except E.DasError as e:
			# The request could not be carried out: no such source, no
			# such resolution, a broken source definition.
			self._fail(sRaw, nId, str(e))
		except Exception as e:
			# A fault in the task code.  One bad request must not take the
			# worker down with it, the next one may be fine.
			fLog.write(traceback.format_exc())
			self._fail(sRaw, nId, "%s: %s"%(type(e).__name__, e))
		finally:
			self.task = None

		Q.doneRequest(broker, self.sName, sRaw)
		return True

	def step(self, nWaitSecs):
		"""Take and carry out one request.

		:returns: True if there was one, False if the queues were empty.
		"""
		Q.workerBeat(self.broker, self.sName)
		sRaw = Q.takeRequest(self.broker, self.sName, nWaitSecs)
		if sRaw is None:
			return False
		self.handle(sRaw)
		return True

	def loop(self, bDrain):
		"""Work until told to stop, or with bDrain until nothing is left."""
		while not self.bStop:
			try:
				bWorked = self.step(0 if bDrain else WAIT_SECS)
			except E.ServerError as e:
				# Redis went away.  Whatever was in hand stays on this
				# worker's list in redis and is put back by recoverLost().
				self.fLog.write("ERROR: %s"%str(e))
				if bDrain:
					return 13
				time.sleep(REDIS_SECS)
				continue
			if bDrain and not bWorked:
				break
		try:
			Q.workerGone(self.broker, self.sName)
		except E.ServerError:
			pass
		return 0


def workerMain(dConf, bDrain):
	"""Body of a worker process, does not return."""
	sName = Q.workerName()
	fLog = Log(sName)

	broker = Q.getBroker(fLog, dConf, rReadSecs=READ_SECS)
	while (broker is None) and (not bDrain):
		time.sleep(REDIS_SECS)
		broker = Q.getBroker(fLog, dConf, rReadSecs=READ_SECS)
	if broker is None:
		os._exit(13)

	worker = Worker(fLog, dConf, broker, sName)

	def onSignal(nSig, frame):
		worker.stop()
	signal.signal(signal.SIGTERM, onSignal)
	signal.signal(signal.SIGINT, onSignal)

	fLog.write("Worker started")
	nRet = 13
	try:
		nRet = worker.loop(bDrain)
		fLog.write("Worker stopped")
	except Exception:
		fLog.write(traceback.format_exc())
	finally:
		# _exit, not exit: this is a forked copy of the parent, and its
		# cleanup handlers are the parent's to run
		sys.stderr.flush()
		os._exit(nRet)


# ########################################################################## #
# The parent

class Parent(object):

	def __init__(self, fLog, dConf, nWorkers, bDrain):
		self.fLog = fLog
		self.dConf = dConf
		self.nWorkers = nWorkers
		self.bDrain = bDrain
		self.bStop = False
		self.dKids = {}          # pid -> worker name
		self.sHost = Q.workerName().rsplit('.', 1)[0]

	def stop(self, nSig=None, frame=None):
		self.bStop = True

	def _spawn(self):
		sys.stderr.flush()
		nPid = os.fork()
		if nPid == 0:
			workerMain(self.dConf, self.bDrain)    # does not return
		self.dKids[nPid] = '%s.%d'%(self.sHost, nPid)

	def _reap(self):
		"""Collect workers that have ended.  Returns how many."""
		nGone = 0
		for nPid in list(self.dKids):
			try:
				(nDone, nStatus) = os.waitpid(nPid, os.WNOHANG)
			except ChildProcessError:
				nDone = nPid; nStatus = 0
			if nDone == 0:
				continue
			sName = self.dKids.pop(nPid)
			nGone += 1
			if os.WIFSIGNALED(nStatus):
				self.fLog.write("Worker %s ended by signal %d"%(
					sName, os.WTERMSIG(nStatus)))
			elif os.WEXITSTATUS(nStatus) != 0:
				self.fLog.write("Worker %s ended with status %d"%(
					sName, os.WEXITSTATUS(nStatus)))
		return nGone

	def _mind(self, broker):
		"""Renew signs of life for workers that are alive and put back the
		requests of ones that are not.  A worker deep in a long block may
		not get to renew its own for hours."""
		if broker is None:
			return None
		try:
			for nPid in self.dKids:
				sKey = Q.workerKey(self.dKids[nPid])
				if broker.exists(sKey):
					broker.expire(sKey, Q.WORKER_TTL)
			return broker
		except E.ServerError as e:
			self.fLog.write("ERROR: %s"%str(e))
			return None

	def run(self):
		fLog = self.fLog
		signal.signal(signal.SIGTERM, self.stop)
		signal.signal(signal.SIGINT, self.stop)

		broker = Q.getBroker(fLog, self.dConf)
		if broker is None and self.bDrain:
			fLog.write("ERROR: the work queue can not be reached")
			return 13
		if broker is not None:
			n = Q.recoverLost(fLog, broker)
			if n: fLog.write("Put back %d request(s) left by dead workers"%n)

		for i in range(self.nWorkers):
			self._spawn()
		fLog.write("Started %d worker(s): %s"%(
			len(self.dKids), ' '.join(sorted(self.dKids.values()))))

		rRecover = time.time()
		while not self.bStop:
			time.sleep(MIND_SECS)
			nGone = self._reap()

			if self.bDrain:
				if len(self.dKids) == 0:
					break
				continue

			if broker is None:
				broker = Q.getBroker(Log('workd'), self.dConf)
			broker = self._mind(broker)

			if (broker is not None) and (time.time() - rRecover > RECOVER_SECS):
				rRecover = time.time()
				try:
					n = Q.recoverLost(fLog, broker)
					if n: fLog.write("Put back %d request(s) left by dead workers"%n)
				except E.ServerError as e:
					fLog.write("ERROR: %s"%str(e))
					broker = None

			if nGone and not self.bStop:
				# Not at once: a worker that dies at start would otherwise
				# be replaced in a tight loop
				time.sleep(RESTART_SECS)
				while (len(self.dKids) < self.nWorkers) and (not self.bStop):
					self._spawn()
					fLog.write("Replaced a worker: %s"%sorted(self.dKids.values())[-1])

		# Stopping.  Each worker gives its request back and ends by itself;
		# one that does not is killed, and its request is recovered at the
		# next start.
		if self.dKids:
			fLog.write("Stopping %d worker(s)"%len(self.dKids))
			for nPid in list(self.dKids):
				try: os.kill(nPid, signal.SIGTERM)
				except OSError: pass
			rGive = time.time() + STOP_SECS
			while self.dKids and (time.time() < rGive):
				time.sleep(0.2)
				self._reap()
			for nPid in list(self.dKids):
				fLog.write("Worker %s did not stop, killing it"%self.dKids[nPid])
				try: os.kill(nPid, signal.SIGKILL)
				except OSError: pass
			while self.dKids:
				time.sleep(0.2)
				self._reap()

		fLog.write("dasflex_workd stopped")
		return 0


# ########################################################################## #

def main(lArgs=None):
	psr = cmdline.parser("dasflex_workd",
		"Carry out background work for a dasFlex server, such as building "
		"cache blocks.  Takes requests from the work queue named by "
		"WORK_QUEUE_CONN in the server's dasflex.conf.  Runs in the "
		"foreground and logs to standard error; stop it with SIGTERM or "
		"Ctrl-C.",
		"Requests are queued by the server when a query finds cache "
		"blocks missing, and by hand with dasflex_queue."
	)
	psr.add_argument('-c', '--config', metavar='FILE',
		help="The server's dasflex.conf.  Without this option the "
		"environment variable DASFLEX_CONFIG is used.")
	cmdline.addLevel(psr)
	psr.add_argument('-w', '--workers', type=int, default=None, metavar='N',
		help="How many requests to work on at the same time.  The default "
		"is WORK_PROCESSES from dasflex.conf, or 4.")
	psr.add_argument('--drain', action='store_true',
		help="Work until the queue is empty, then exit.  For scripts and "
		"tests.")
	opts = psr.parse_args(lArgs)
	Log.sLevel = opts.level

	fLog = Log('workd')

	sConf = conf.find(opts.config)
	if sConf is None:
		fLog.write("ERROR: give the server's dasflex.conf with -c, or set "
		           "DASFLEX_CONFIG")
		return 17
	try:
		dConf = conf.read(sConf)
	except E.ServerError as e:
		fLog.write("ERROR: %s"%str(e))
		return 17

	# The web server queues nothing without this setting, so a daemon
	# started anyway would wait on a queue that stays empty.
	if 'WORK_QUEUE_BROKER' not in dConf:
		fLog.write("ERROR: WORK_QUEUE_BROKER is not set in %s, background "
		           "work is switched off.  Uncomment it, and WORK_QUEUE_CONN, "
		           "once redis is running."%sConf)
		return 17

	nWorkers = opts.workers
	if nWorkers is None:
		try:
			nWorkers = int(dConf.get('WORK_PROCESSES', 4))
		except ValueError:
			fLog.write("ERROR: WORK_PROCESSES in %s is not a number"%sConf)
			return 17
	if nWorkers < 1:
		fLog.write("ERROR: at least one worker is needed")
		return 17

	fLog.write("dasflex_workd starting, configuration %s"%sConf)
	setEnvironment(fLog, dConf)

	# Background work gives way to live queries on a busy machine
	try:
		os.nice(5)
	except OSError:
		pass

	# Files made here are read by the web server, which normally runs
	# under another account.  Group writable as well, so that more than one
	# admin account can maintain a cache.
	os.umask(0o002)

	return Parent(fLog, dConf, nWorkers, opts.drain).run()


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.scripts.workd
#
# These drive one Worker by hand against the stand-in for redis, with the
# cache task's own test source (its reader is /bin/echo).  Processes and
# signals are covered by test/cache_test.sh, which runs the real program.

import shutil
import tempfile
import unittest


class _TestLog(object):
	def __init__(self):     self.lLines = []
	def write(self, sMsg):  self.lLines.append(str(sMsg))
	def text(self):         return '\n'.join(self.lLines)


class TestWorker(unittest.TestCase):

	def setUp(self):
		from dasflex.tasks import cachetask as CT
		self.CT = CT
		self.fLog = _TestLog()
		self.sTmp = tempfile.mkdtemp(prefix='workd_test_')
		sSrcDir = os.path.join(self.sTmp, 'catalog', 'root', 'test', 'echosrc')
		os.makedirs(sSrcDir)
		with open(os.path.join(sSrcDir, 'internal.json'), 'w') as f:
			json.dump(CT._dTaskSrc, f)
		with open(os.path.join(sSrcDir, 'flex.json'), 'w') as f:
			json.dump(CT._dTaskIface, f)
		self.dConf = {
			'CACHE_ROOT': os.path.join(self.sTmp, 'cache'),
			'DATASRC_ROOT': os.path.join(self.sTmp, 'catalog'),
		}
		self.broker = Q.FakeBroker()
		self.worker = Worker(self.fLog, self.dConf, self.broker, 'test.1')

	def tearDown(self):
		shutil.rmtree(self.sTmp, ignore_errors=True)

	def _push(self, **dOver):
		return Q.pushRequest(self.fLog, self.dConf, self.broker,
		                     self.CT._mkReq(**dOver))[0]

	def test_one_request(self):
		nId = self._push()
		self.assertTrue(self.worker.step(0))
		dRec = Q.taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'done', self.fLog.text())
		self.assertEqual(dRec['stepsTotal'], '2')
		self.assertEqual(dRec['stepsDone'], '2')
		self.assertEqual(dRec['worker'], 'test.1')
		self.assertNotIn(Q.workingKey('test.1'), self.broker.d)   # let go of
		self.assertFalse(self.worker.step(0))                      # queue empty

	def test_bad_requests_go_to_the_failed_list(self):
		self.broker.lpush(Q.KEY_QUEUE, '{not json')
		self.assertTrue(self.worker.step(0))
		self.assertEqual(len(self.broker.d[Q.KEY_FAILED]), 1)

		# well formed, but there is no such source
		nId = self._push(source='test/nosuch')
		self.assertTrue(self.worker.step(0))
		self.assertEqual(len(self.broker.d[Q.KEY_FAILED]), 2)
		dRec = Q.taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'failed')
		self.assertIn('nosuch', dRec['lastError'])

		# a type nothing handles; pushed raw, the client would refuse it
		self.broker.lpush(Q.KEY_QUEUE, '{"type":"paint","task":77}')
		self.assertTrue(self.worker.step(0))
		self.assertEqual(len(self.broker.d[Q.KEY_FAILED]), 3)
		self.assertNotIn(Q.workingKey('test.1'), self.broker.d)

	def test_failed_blocks_fail_the_task(self):
		dBad = json.loads(json.dumps(self.CT._dTaskSrc))
		dBad['commands']['reader']['template'] = \
			'/bin/false #[read.time.min] #[read.time.max]'
		sPath = os.path.join(self.dConf['DATASRC_ROOT'], 'root', 'test',
		                     'echosrc', 'internal.json')
		with open(sPath, 'w') as f: json.dump(dBad, f)
		nId = self._push(keys={})
		self.worker.step(0)
		dRec = Q.taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'failed')
		self.assertEqual(dRec['stepsFailed'], '2')
		self.assertEqual(dRec['lastError'], '2 of 2 blocks failed')

	def test_a_question_is_answered_on_the_record(self):
		(nId, _) = Q.pushRequest(self.fLog, self.dConf, self.broker,
			{'type':'keys', 'source':'test/echosrc'})
		self.assertTrue(self.worker.step(0))
		dRec = Q.taskStatus(self.broker, nId)
		self.assertEqual(dRec['state'], 'done', self.fLog.text())
		dAns = json.loads(dRec['result'])
		self.assertEqual([d['key'] for d in dAns['keys']],
			['read.time.min', 'read.time.max', 'bin.time.max', 'read.opts'])
		self.assertEqual(dAns['levels'], ['600 s', 'intrinsic'])
		self.assertEqual(sorted(dAns['presets']), ['flex'])

	def test_stop_gives_the_request_back(self):
		nId = self._push()
		self._push(res='intrinsic',
			ranges={'time': ['2026-09-27T00:00:00', '2026-09-27T01:00:00']})
		self.worker.stop()
		sRaw = Q.takeRequest(self.broker, 'test.1')
		self.assertFalse(self.worker.handle(sRaw))
		self.assertEqual(Q.taskStatus(self.broker, nId)['state'], 'queued')
		# and it is the next one out, ahead of the one queued after it
		self.assertEqual(Q.takeRequest(self.broker, 'other.2'), sRaw)

	def test_redis_outage_is_waited_out(self):
		# Redis unreachable for the first two attempts, then back.  The
		# worker must neither exit nor lose the request waiting there.
		global REDIS_SECS
		nId = self._push()
		worker = self.worker
		dState = {'nFails': 2}
		fStep = worker.step
		def flakyStep(nWaitSecs):
			if dState['nFails'] > 0:
				dState['nFails'] -= 1
				raise E.ServerError("Connection refused")
			bWorked = fStep(nWaitSecs)
			worker.stop()         # one request is enough for this test
			return bWorked
		worker.step = flakyStep
		nSave = REDIS_SECS
		REDIS_SECS = 0
		try:
			self.assertEqual(worker.loop(False), 0)
		finally:
			REDIS_SECS = nSave
		self.assertEqual(dState['nFails'], 0)
		self.assertEqual(Q.taskStatus(self.broker, nId)['state'], 'done',
		                 self.fLog.text())
		self.assertEqual(self.fLog.text().count('Connection refused'), 2)

	def test_drain(self):
		self._push()
		self._push(res='intrinsic',
			ranges={'time': ['2026-09-27T00:00:00', '2026-09-27T03:00:00']})
		self.assertEqual(self.worker.loop(True), 0)
		self.assertEqual(len(self.broker.d.get(Q.KEY_RECENT, [])), 2)
		self.assertEqual(Q.workers(self.broker), {})   # said goodbye


if __name__ == '__main__':
	sys.exit(main())
