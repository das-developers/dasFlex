#!/usr/bin/env python3
"""dasflex_queue - command line client for the dasFlex work queue.

Puts requests for background work on the queue, cache builds for now, and
shows what is waiting, running and finished.

This program talks to redis and to nothing else.  It does not read
dasflex.conf or the data source catalog, so it runs on any machine that
can reach the redis port and has this package installed.  Whether a
request can actually be carried out is found out by the work daemon when
it runs it; a request that can not ends up on the failed list
(dasflex_queue failed).  What it needs to know about a data source it
asks the work daemon, through the queue (dasflex_queue keys).

How a request is written, what "the same request" means and what is kept
about each task are all decided in dasflex/tasks/queue.py.  Here there is
only argument handling and display, so this program and the server can
not come to disagree.

The word for a NAME=VALUE pair of a data source is "key" here, not
"parameter".  Parameters are what a web query has, and each query
convention has its own names for them.  A cache build is asked for below
all that, in the names the source's own commands use.

A time given to -r, --retire is LOCAL time on the machine where it is
typed, as a clock on the wall would show it, unless it ends in Z.  It is
the time a block FILE was written that is compared, not the time of any
data, which is why local time is natural: it is what "ls -l" shows.  The
time is converted once and sent as UTC.  -f, --force is the same thing
with the present moment as the time: every block in the range is built
again, which is what a processing script wants after it has written new
data.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

from dasflex import cmdline
from dasflex import errors as E
from dasflex.tasks import queue as T

ANSWER_SECS = 10    # how long "keys" waits for the work daemon to answer


class StderrLog(object):
	"""The queue functions write remarks to a log object.  Sending those to
	standard error keeps them out of output a script may want to capture,
	the task number printed by "push" for one."""
	def __init__(self, sLevel='info'):
		self.sLevel = sLevel

	def write(self, sMsg):
		if cmdline.shown(sMsg, self.sLevel):
			sys.stderr.write("%s\n"%str(sMsg).strip())


# Year-month-day only, on purpose.  datetime.fromisoformat() reads more
# or fewer forms depending on the Python version, and day of year dates
# are how DATA times are commonly written; a file time typed that way is
# more likely a mix-up than a wish.
_reStamp = re.compile(
	r'^(\d{4}-\d\d-\d\d)(?:[T ](\d\d)(?::(\d\d)(?::(\d\d)(?:\.\d+)?)?)?)?'
	r'\s*(Z|[+-]\d\d:\d\d)?$', re.IGNORECASE)

def localToWire(sStamp):
	"""A time as typed in, UTC with an explicit zone out.

	Local time on this machine unless the text ends in Z or in an offset
	such as +01:00.

	:raises: QueryError if the text is not a time.
	"""
	m = _reStamp.match(sStamp.strip())
	if m is None:
		raise E.QueryError("Can't read the time '%s'.  Write it as 2026-12-07 "
			"or 2026-12-07T06:30, with a Z on the end if it is UTC."%sStamp)
	(sDate, sHr, sMin, sSec, sZone) = m.groups()
	sIso = '%sT%s:%s:%s'%(sDate, sHr or '00', sMin or '00', sSec or '00')
	if sZone:
		# Python before 3.11 does not read a Z here
		sIso += '+00:00' if sZone.upper() == 'Z' else sZone
	try:
		dt = datetime.fromisoformat(sIso)
	except ValueError as e:
		raise E.QueryError("Can't read the time '%s': %s"%(sStamp, e))
	if dt.tzinfo is None:
		dt = dt.astimezone()  # attach this machine's zone
	return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ########################################################################## #
# Subcommands

def pushRequest(opts):
	"""The request "push" would queue, from its arguments."""
	dKeys = {}
	for sPair in opts.keys:
		if '=' not in sPair:
			raise E.QueryError(
				"'%s' is not a KEY=VALUE word.  (A resolution with a space "
				"in it has to be quoted: '60 s')"%sPair)
		(k, v) = sPair.split('=', 1)
		dKeys[k] = v

	dReq = {
		'type': 'cache', 'source': opts.source.strip('/'),
		'ranges': {opts.coord: [opts.begin, opts.end]},
		'res': opts.res, 'keys': dKeys,
		'requester': 'dasflex_queue',
		'user': os.environ.get('USER', '?'),
	}
	if opts.preset.lower() != 'none':
		dReq['preset'] = opts.preset

	if opts.force and opts.retire:
		raise E.QueryError("-f, --force and -r, --retire can not be used "
		                   "together")
	if opts.force:
		dReq['ifOlderThan'] = datetime.now(timezone.utc).strftime(
			'%Y-%m-%dT%H:%M:%SZ')
	elif opts.retire:
		dReq['ifOlderThan'] = localToWire(opts.retire)
	return dReq


def cmdPush(fLog, broker, opts):
	dReq = pushRequest(opts)

	if opts.test:
		# The same check the queue makes, so that -t finds what a real
		# push would have been refused for
		T.validateRequest(dReq)
		print(json.dumps(dReq, indent=2, sort_keys=True))
		print("Test only, nothing was queued (%s priority)."%(
			'low' if opts.nice else 'normal'))
		return 0

	(nId, bNew) = T.pushRequest(fLog, {}, broker, dReq, bLow=opts.nice)
	if bNew:
		print("task %s"%T.fmtTask(nId))
	else:
		print("already queued as task %s"%T.fmtTask(nId))
	return 0


def cmdStatus(fLog, broker, opts):
	nId = T.parseTask(opts.task)
	d = T.taskStatus(broker, nId)
	if not d:
		print("task %s is unknown or expired"%T.fmtTask(nId))
		return 3
	print("task %s: %s"%(T.fmtTask(nId), d.get('state','?')))
	print("  %-8s %s"%(d.get('type','?'), d.get('about','?')))
	try:
		dReq = json.loads(d.get('request', '{}'))
	except ValueError:
		dReq = {}
	dKeys = dReq.get('keys', {})
	if dKeys:
		print("  keys     %s"%' '.join('%s=%s'%(k, dKeys[k]) for k in sorted(dKeys)))
	if dReq.get('preset'):
		print("  preset   %s"%dReq['preset'])
	nT = int(d.get('stepsTotal', 0))
	if nT > 0:
		# What a step is depends on the kind of task
		sStep = 'blocks' if d.get('type') == 'cache' else 'steps'
		print("  %-8s %s of %d completed (%s skipped, %s failed)"%(
			sStep, d.get('stepsDone','0'), nT, d.get('stepsSkipped','0'),
			d.get('stepsFailed','0')))
	if 'took' in d:
		print("  took     %s s"%d['took'])
	for k in ('queued', 'started', 'finished', 'worker', 'note', 'lastError'):
		if d.get(k):
			print("  %-8s %s"%(k, d[k]))
	return 0


def cmdActive(fLog, broker, opts):
	lIds = sorted(broker.smembers(T.KEY_ACTIVE), key=int)
	for sId in lIds:
		d = T.taskStatus(broker, sId) or {}
		print("%9s  %-8s %s"%(T.fmtTask(sId), d.get('state','?'),
			d.get('about','?')))
	if not lIds:
		print("nothing queued or running")
	return 0


def cmdRecent(fLog, broker, opts):
	lIds = broker.lrange(T.KEY_RECENT, 0, 24)
	for sId in lIds:
		d = T.taskStatus(broker, sId) or {}
		sTook = ('%ss'%d['took']) if 'took' in d else '-'
		print("%9s  %-8s %7s  %-20s %s"%(T.fmtTask(sId), d.get('state','?'),
			sTook, d.get('finished','?'), d.get('about','?')))
	if not lIds:
		print("no recently finished tasks")
	return 0


def cmdFailed(fLog, broker, opts):
	lRecs = broker.lrange(T.KEY_FAILED, 0, 24)
	for sRec in lRecs:
		d = json.loads(sRec)
		print("%s  %s"%(d.get('when','?'), d.get('why','?')))
		if opts.level == 'debug':
			print("   %s"%d.get('request', '?'))
	if not lRecs:
		print("the failed list is empty")
	return 0


def cmdWorkers(fLog, broker, opts):
	dAll = T.workers(broker)
	for sName in sorted(dAll):
		d = dAll[sName]
		sDoing = ('task %s'%T.fmtTask(d['task'])) if d.get('task') else 'idle'
		print("%-24s %-16s last seen %s"%(sName, sDoing, d.get('seen', '?')))
	if not dAll:
		print("no workers have reported in lately, is dasflex_workd running?")
		return 3
	return 0


def cmdFlush(fLog, broker, opts):
	sSrc = opts.source.strip('/').lower()
	n = T.flush(fLog, broker,
		lambda d: str(d.get('source', '')).strip('/').lower() == sSrc)
	print("%d waiting request(s) for %s removed"%(n, sSrc))
	return 0


def printKeys(dAns):
	"""Write the work daemon's answer to "keys" for a person to read."""
	dFrom = {'min': 'BEGIN', 'max': 'END', 'res': 'RES'}
	print(dAns.get('source', '?'))

	lLevels = dAns.get('levels', [])
	print("  cache levels (RES)")
	if lLevels:
		for sRes in lLevels:
			print("    %s"%sRes)
	else:
		print("    none, this source has no cache settings")

	print("  keys")
	lKeys = dAns.get('keys', [])
	nWide = max([len(d['key']) for d in lKeys] + [8])
	for d in lKeys:
		lAbout = [d.get('about', '')]
		if d.get('role') in dFrom:
			lAbout.append('set from %s'%dFrom[d['role']])
		if d.get('note'):
			lAbout.append(d['note'])
		print(("    %-*s  %s"%(nWide, d['key'],
			', '.join(s for s in lAbout if s))).rstrip())

	dPre = dAns.get('presets', {})
	print("  presets (-p)")
	for sName in sorted(dPre):
		print("    %-*s  %s"%(nWide, sName, ' '.join(
			'%s=%s'%(k, dPre[sName][k]) for k in sorted(dPre[sName]))))
	if not dPre:
		print("    none")


def cmdKeys(fLog, broker, opts):
	# Asked first: with no daemon the question would sit in the queue and
	# this program would only find out by waiting
	if not T.workers(broker):
		print("No dasflex_workd worker has reported in, so there is nothing "
		      "to answer.\nStart dasflex_workd on the server and ask again.")
		return 3

	dReq = {'type': 'keys', 'source': opts.source.strip('/'),
	        'requester': 'dasflex_queue', 'user': os.environ.get('USER', '?')}
	# Not through fLog: "task N added" is of no use to someone who asked
	# a question
	(nId, bNew) = T.pushRequest(StderrLog('warning'), {}, broker, dReq,
	                            bNext=True)

	rGiveUp = time.time() + ANSWER_SECS
	dRec = {}
	while time.time() < rGiveUp:
		dRec = T.taskStatus(broker, nId) or {}
		if dRec.get('state') in ('done', 'failed', 'flushed'):
			break
		time.sleep(0.2)

	sState = dRec.get('state')
	if sState == 'done':
		try:
			printKeys(json.loads(dRec.get('result', '')))
		except ValueError:
			print("The work daemon's answer can not be read: %s"%dRec.get('result'))
			return 3
		return 0

	if sState == 'failed':
		print(dRec.get('lastError', 'the work daemon could not answer'))
		return 3

	# Still waiting.  Take the question back, an answer nobody reads only
	# keeps a worker from something else
	T.flush(StderrLog('warning'), broker, lambda d: d.get('task') == nId)
	print("No worker answered within %d seconds, they may all be busy "
	      "(see 'dasflex_queue active')."%ANSWER_SECS)
	return 3


# ########################################################################## #

def _addCommon(p, bSub):
	"""-l and -d are accepted before OR after the command word.

	argparse gives every parser its own copy of an option, and the command's
	copy would set the value back to the default when the option was typed
	before the command.  SUPPRESS on the command's copy means "leave it
	alone unless given here"."""
	if bSub:
		cmdline.addVersion(p)
		cmdline.addLevel(p, default=argparse.SUPPRESS)
	else:
		cmdline.addLevel(p)
	p.add_argument('-d', '--database', metavar='CONN',
		default=(argparse.SUPPRESS if bSub else os.environ.get(
			'DASFLEX_QUEUE', 'localhost:6379:0')),
		help="The redis database the work queue is in, as host:port:dbnum.  "
		"Defaults to the environment variable DASFLEX_QUEUE, or "
		"localhost:6379:0.")


def main(lArgs=None):
	# (command, one line, longer text for its own help or None, function)
	lCmds = (
		('push', "Queue a cache build.", None, cmdPush),
		('keys', "List the keys and cache levels of a data source.", None,
		 cmdKeys),
		('status', "Show one task's record.", None, cmdStatus),
		('active', "List tasks that are queued or running.", None, cmdActive),
		('recent', "List tasks that ended lately.", None, cmdRecent),
		('failed', "List requests that could not be run, and why.",
		 "List requests that could not be run, and why.  With -l debug "
		 "each request is printed as well.", cmdFailed),
		('workers', "List the worker processes of dasflex_workd.", None,
		 cmdWorkers),
		('flush', "Remove the waiting requests for one data source.", None,
		 cmdFlush),
	)

	psr = cmdline.parser('dasflex_queue',
		"Command line client for the dasFlex work queue: ask for cache\n"
		"builds, see what is waiting, running and finished.\n\n"
		"commands:\n" + '\n'.join(
			'  %-8s %s'%(t[0], t[1]) for t in lCmds),
		"Run 'dasflex_queue COMMAND -h' for one command's options, e.g.\n"
		"'dasflex_queue push -h'.", bRaw=True)
	_addCommon(psr, False)
	# The commands are listed in the description above, argparse's own
	# list of them does not line up.  Hiding that list also takes COMMAND
	# out of the usage line, so that is written out.
	psr.usage = '%(prog)s [-h] [-v] [-l LEVEL] [-d CONN] COMMAND ...'
	sub = psr.add_subparsers(dest='cmd', required=True, metavar='COMMAND',
		help=argparse.SUPPRESS)
	dSub = {}

	def _sub(sName, sAbout=None, sEpilog=None):
		(sHelp, sLong, fn) = [t[1:] for t in lCmds if t[0] == sName][0]
		p = sub.add_parser(sName, description=sAbout or sLong or sHelp,
			epilog=sEpilog, formatter_class=cmdline.HelpFormatter)
		_addCommon(p, True)
		p.set_defaults(fn=fn)
		dSub[sName] = p
		return p

	p = _sub('push',
		"Ask for the cache blocks of one data source to be built over a "
		"range, at one resolution.  Prints the task number.  Whole blocks "
		"are built, so the range only picks which ones, and RES has to be "
		"one of the source's cache levels.  KEY=VALUE words are handed to "
		"the source's commands as they are; 'dasflex_queue keys SOURCE' "
		"lists the keys and cache levels a source has.",
		"Example: dasflex_queue push examples/chirp 2026-01-01 2026-02-01 "
		"'60 s'")
	p.add_argument('source', metavar='SOURCE',
		help="The data source, by its id in the catalog: examples/chirp")
	p.add_argument('begin', metavar='BEGIN', help="Start of the range, inclusive.")
	p.add_argument('end', metavar='END', help="End of the range, exclusive.")
	p.add_argument('res', metavar='RES',
		help="Resolution of the cache level to build, '600 s' for "
		"example, or intrinsic for full resolution.")
	p.add_argument('keys', metavar='KEY=VALUE', nargs='*',
		help="A key of the data source to build the blocks with, "
		"read.opts=10khz for example.  The range and the resolution are "
		"not given this way.")
	p.add_argument('-x', '--coord', metavar='COORD', default='time',
		help="The coordinate BEGIN and END are along.  Defaults to time.")
	p.add_argument('-p', '--preset', metavar='NAME', default='flex',
		help="Start from the key values in block NAME of the source's "
		"parameters.defaults, 'none' for no block.  Defaults to flex.")
	p.add_argument('-f', '--force', action='store_true',
		help="Build the blocks in the range again even if they exist.")
	p.add_argument('-r', '--retire', metavar='TIMESTAMP',
		help="Rebuild any cache blocks written before TIMESTAMP, note "
		"that TIMESTAMP is local time unless followed by 'Z'.")
	p.add_argument('-n', '--nice', action='store_true',
		help="Use the low priority queue.  It is worked on only when the "
		"normal queue is empty.")
	p.add_argument('-t', '--test', action='store_true',
		help="Print the request that would be queued, and queue nothing.")

	p = _sub('keys',
		"Ask the work daemon which keys a data source's cache blocks can "
		"be built with, which cache levels it has and which presets.  "
		"This program does not read the catalog itself, so dasflex_workd "
		"has to be running.")
	p.add_argument('source', metavar='SOURCE',
		help="The data source, by its id in the catalog: examples/spectra")

	p = _sub('status')
	p.add_argument('task', metavar='TASK',
		help="The task number, as 'push' printed it.")

	for sName in ('active', 'recent', 'failed', 'workers'):
		_sub(sName)

	p = _sub('flush',
		"Remove requests for one data source that are still waiting.  "
		"For after a source definition was edited by hand; dasflex_import "
		"does this itself when it imports a source again.  A build that "
		"is already running is not stopped.")
	p.add_argument('source', metavar='SOURCE',
		help="The data source, by its id in the catalog: examples/spectra")

	opts = psr.parse_args(lArgs)
	fLog = StderrLog(opts.level)

	try:
		# A test run needs no queue, and has to work where there is none
		if getattr(opts, 'test', False):
			return opts.fn(fLog, None, opts)

		broker = T.getBroker(StderrLog('debug'),
		                     {'WORK_QUEUE_CONN': opts.database})
		if broker is None:  # getBroker has said why
			return 13

		return opts.fn(fLog, broker, opts)
	except E.QueryError as e:
		sys.exit(str(e))
	except E.DasError as e:
		sys.exit("work queue trouble: %s"%e)


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.scripts.queue

import io
import unittest
from contextlib import redirect_stdout


class _Opts(object):
	def __init__(self, **d):
		self.source = 'Examples/Chirp'; self.begin = '2026-01-01'
		self.end = '2026-02-01'; self.res = '60 s'; self.keys = []
		self.coord = 'time'; self.preset = 'flex'; self.force = False
		self.retire = None; self.nice = False; self.test = False
		self.__dict__.update(d)


class TestPush(unittest.TestCase):

	def test_request(self):
		dReq = pushRequest(_Opts(keys=['read.opts=10khz', 'a=b=c']))
		self.assertEqual(dReq['source'], 'Examples/Chirp')
		self.assertEqual(dReq['ranges'], {'time': ['2026-01-01', '2026-02-01']})
		self.assertEqual(dReq['keys'], {'read.opts': '10khz', 'a': 'b=c'})
		self.assertEqual(dReq['preset'], 'flex')
		self.assertNotIn('ifOlderThan', dReq)
		T.validateRequest(dReq)

	def test_no_preset(self):
		self.assertNotIn('preset', pushRequest(_Opts(preset='none')))

	def test_unquoted_resolution_is_explained(self):
		with self.assertRaises(E.QueryError) as ctx:
			pushRequest(_Opts(res='60', keys=['s']))
		self.assertIn('quoted', str(ctx.exception))

	def test_force_and_retire(self):
		self.assertIn('ifOlderThan', pushRequest(_Opts(force=True)))
		self.assertEqual(pushRequest(
			_Opts(retire='2026-12-07T06:00Z'))['ifOlderThan'],
			'2026-12-07T06:00:00Z')
		self.assertRaises(E.QueryError, pushRequest,
			_Opts(force=True, retire='2026-12-07'))

	def test_test_queues_nothing_and_needs_no_redis(self):
		fOut = io.StringIO()
		with redirect_stdout(fOut):
			nRet = main(['-d', 'nohost.invalid:1:0', 'push', '-t', '-n',
				'examples/chirp', '2026-01-01', '2026-02-01', '60 s',
				'read.opts=10khz'])
		self.assertEqual(nRet, 0)
		self.assertIn('"read.opts": "10khz"', fOut.getvalue())
		self.assertIn('nothing was queued (low priority)', fOut.getvalue())

	def test_test_refuses_what_a_push_would(self):
		with redirect_stdout(io.StringIO()):
			self.assertRaises(SystemExit, main, ['push', '-t',
				'examples/chirp', '2026-01-01', '2026-02-01', '60 s',
				'read.time.min=2025-01-01'])


class TestTimes(unittest.TestCase):

	def test_utc(self):
		self.assertEqual(localToWire('2026-12-07T06:30Z'), '2026-12-07T06:30:00Z')
		self.assertEqual(localToWire('2026-12-07 06:30:15z'), '2026-12-07T06:30:15Z')
		self.assertEqual(localToWire('2026-12-07Z'), '2026-12-07T00:00:00Z')
		self.assertEqual(localToWire('2026-12-07T06:30+01:00'),
			'2026-12-07T05:30:00Z')

	def test_local(self):
		# Whatever zone this machine is in, the instant is the one its
		# own clock would give for that wall time
		rWant = time.mktime((2026, 12, 7, 6, 30, 0, 0, 0, -1))
		self.assertEqual(T.parseUtc(localToWire('2026-12-07T06:30')), rWant)
		rWant = time.mktime((2026, 7, 4, 0, 0, 0, 0, 0, -1))
		self.assertEqual(T.parseUtc(localToWire('2026-07-04')), rWant)

	def test_refused(self):
		for s in ('2026-341', 'yesterday', '2026-12-07T25:00', '12/07/2026', ''):
			self.assertRaises(E.QueryError, localToWire, s)


class TestKeys(unittest.TestCase):

	def setUp(self):
		self.broker = T.FakeBroker()
		self.opts = _Opts(source='examples/spectra')

	def _run(self):
		fOut = io.StringIO()
		with redirect_stdout(fOut):
			nRet = cmdKeys(StderrLog('error'), self.broker, self.opts)
		return (nRet, fOut.getvalue())

	def test_no_daemon_is_said_at_once(self):
		rBeg = time.time()
		(nRet, sOut) = self._run()
		self.assertEqual(nRet, 3)
		self.assertIn('dasflex_workd', sOut)
		self.assertLess(time.time() - rBeg, 1.0)
		self.assertNotIn(T.KEY_QUEUE, self.broker.d)     # nothing left behind

	def test_busy_daemon_gets_its_question_taken_back(self):
		global ANSWER_SECS
		T.workerBeat(self.broker, 'host.1', 5)
		nSave = ANSWER_SECS
		ANSWER_SECS = 0.5
		try:
			(nRet, sOut) = self._run()
		finally:
			ANSWER_SECS = nSave
		self.assertEqual(nRet, 3)
		self.assertIn('No worker answered', sOut)
		self.assertNotIn(T.KEY_QUEUE, self.broker.d)

	def test_print(self):
		fOut = io.StringIO()
		with redirect_stdout(fOut):
			printKeys({'source': 'examples/spectra', 'levels': ['60 s'],
				'keys': [
					{'key': 'read.time.min', 'role': 'min', 'note': '',
					 'about': 'start of the time range'},
					{'key': 'read.data', 'role': '', 'note': '', 'about': ''}],
				'presets': {'flex': {'format.type': 'das'}}})
		lLines = fOut.getvalue().split('\n')
		self.assertIn('    read.time.min  start of the time range, set from BEGIN',
			lLines)
		self.assertIn('    read.data', lLines)
		self.assertIn('    flex           format.type=das', lLines)


if __name__ == '__main__':
	sys.exit(main())
