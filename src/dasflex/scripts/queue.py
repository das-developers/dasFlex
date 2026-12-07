#!/usr/bin/env python3
"""dasflex_queue - command line client for the dasFlex work queue.

Puts requests for background work on the queue, cache builds for now, and
shows what is waiting, running and finished.

This program talks to redis and to nothing else.  It does not read
dasflex.conf or the data source catalog, so it runs on any machine that
can reach the redis port and has this package installed.  Whether a
request can actually be carried out is found out by the work daemon when
it runs it; a request that can not ends up on the failed list
(dasflex_queue failed).

How a request is written, what "the same request" means and what is kept
about each task are all decided in dasflex/tasks/queue.py.  Here there is
only argument handling and display, so this program and the server can
not come to disagree.

A time given to --if-older-than is LOCAL time on the machine where it is
typed, as a clock on the wall would show it.  It is converted once and
sent as UTC.  --rebuild is the same thing with the present moment as the
time: every block in the range is built again, which is what a processing
script wants after it has written new data.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from dasflex import errors as E
from dasflex.tasks import queue as T


class StderrLog(object):
	"""The queue functions write remarks to a log object.  Sending those to
	standard error keeps them out of output a script may want to capture,
	the task number printed by "push" for one."""
	def write(self, sMsg):
		sys.stderr.write("%s\n"%str(sMsg).strip())


def localToWire(sLocal):
	"""Local time as typed in, UTC with an explicit zone out."""
	dt = datetime.fromisoformat(sLocal)
	if dt.tzinfo is None:
		dt = dt.astimezone()  # attach this machine's zone
	return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ########################################################################## #
# Subcommands

def cmdPush(fLog, broker, opts):
	dParams = {}
	for sPair in opts.param or []:
		if '=' not in sPair:
			sys.exit("--param wants KEY=VALUE, not '%s'"%sPair)
		(k, v) = sPair.split('=', 1)
		dParams[k] = v

	dReq = {
		'type': 'cache', 'source': opts.source.strip('/'),
		'ranges': {opts.coord: [opts.begin, opts.end]},
		'res': opts.res, 'params': dParams,
		'convention': opts.convention,
		'requester': 'dasflex_queue',
		'user': os.environ.get('USER', '?'),
	}
	if opts.rebuild and opts.if_older_than:
		sys.exit("--rebuild and --if-older-than can not be used together")
	if opts.rebuild:
		dReq['ifOlderThan'] = datetime.now(timezone.utc).strftime(
			'%Y-%m-%dT%H:%M:%SZ')
	elif opts.if_older_than:
		dReq['ifOlderThan'] = localToWire(opts.if_older_than)

	(nId, bNew) = T.pushRequest(fLog, {}, broker, dReq, bLow=opts.low)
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
		dParams = json.loads(d.get('request', '{}')).get('params', {})
	except ValueError:
		dParams = {}
	if dParams:
		print("  params   %s"%' '.join('%s=%s'%(k, dParams[k]) for k in sorted(dParams)))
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
		if opts.verbose:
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


# ########################################################################## #

def _addConn(p, bSub):
	"""--conn is accepted before OR after the command word.

	argparse gives every parser its own copy of an option, and the command's
	copy would set the value back to the default when --conn was typed
	before the command.  SUPPRESS on the command's copy means "leave it
	alone unless given here"."""
	p.add_argument('--conn',
		default=(argparse.SUPPRESS if bSub else os.environ.get(
			'DASFLEX_QUEUE', 'localhost:6379:0')),
		help="redis connection as host:port:dbnum (or set DASFLEX_QUEUE)")


def main(lArgs=None):
	psr = argparse.ArgumentParser(prog='dasflex_queue',
		description="Command line client for the dasFlex work queue: ask "
		"for cache builds, see what is waiting, running and finished.",
		epilog="Run 'dasflex_queue COMMAND -h' for one command's "
		       "options, e.g. 'dasflex_queue push -h'.")
	_addConn(psr, False)
	sub = psr.add_subparsers(dest='cmd', required=True)

	p = sub.add_parser('push', help="queue a cache build",
		description="Ask for the cache blocks of one data source to be "
		"built over a range, at one resolution.  Prints the task number.  "
		"Think of it as a web query left for the work daemon: it is read "
		"by the same rules as a query from a client, but the output is "
		"kept as cache files in place of being sent to anyone.  Whole "
		"blocks are built, so the range only picks which ones, and RES "
		"has to be one of the source's cache levels.",
		epilog="Example: dasflex_queue push examples/chirp 2026-01-01 "
		"2026-02-01 '60 s'")
	_addConn(p, True)
	p.add_argument('source', metavar='SOURCE',
		help="catalog local id, examples/chirp for one")
	p.add_argument('begin', metavar='BEGIN', help="range begin, inclusive")
	p.add_argument('end', metavar='END', help="range end, exclusive")
	p.add_argument('res', metavar='RES',
		help="resolution of the cache level to build, '600 s' for "
		"example, or intrinsic for full resolution")
	p.add_argument('--coord', default='time',
		help="coordinate BEGIN and END are along (default: time)")
	p.add_argument('--param', action='append', metavar='KEY=VALUE',
		help="a query parameter the blocks are built with, may be "
		"given more than once")
	p.add_argument('--convention', default='flex',
		help="query convention of the parameters, flex or das2 "
		"(default: flex)")
	p.add_argument('--if-older-than', metavar='LOCALTIME',
		help="rebuild blocks older than this LOCAL time")
	p.add_argument('--rebuild', action='store_true',
		help="build the blocks in the range again even if they exist "
		"(the same as --if-older-than with the time right now)")
	p.add_argument('--low', action='store_true',
		help="use the low priority queue")
	p.set_defaults(fn=cmdPush)

	p = sub.add_parser('status', help="one task's record")
	_addConn(p, True)
	p.add_argument('task')
	p.set_defaults(fn=cmdStatus)

	for (sName, sHelp, fn) in (
			('active', "tasks that are queued or running", cmdActive),
			('recent', "tasks that ended lately", cmdRecent),
			('failed', "requests that could not be run, and why", cmdFailed),
			('workers', "worker processes of dasflex_workd", cmdWorkers)):
		p = sub.add_parser(sName, help=sHelp)
		_addConn(p, True)
		if sName == 'failed':
			p.add_argument('-v', '--verbose', action='store_true',
				help="also print each request")
		p.set_defaults(fn=fn)

	p = sub.add_parser('flush',
		help="remove the waiting requests for one data source",
		description="Remove requests for one data source that are still "
		"waiting.  For after a source definition was edited by hand; "
		"dasflex_import does this itself when it imports a source again.  A "
		"build that is already running is not stopped.")
	_addConn(p, True)
	p.add_argument('source', help="catalog local id, examples/spectra for one")
	p.set_defaults(fn=cmdFlush)

	opts = psr.parse_args(lArgs)
	fLog = StderrLog()

	broker = T.getBroker(fLog, {'WORK_QUEUE_CONN': opts.conn})
	if broker is None:  # getBroker has said why
		return 13

	try:
		return opts.fn(fLog, broker, opts)
	except E.QueryError as e:
		sys.exit(str(e))
	except E.ServerError as e:
		sys.exit("work queue trouble: %s"%e)


if __name__ == '__main__':
	sys.exit(main())
