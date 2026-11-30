#!/usr/bin/env python3
"""dasflex_queue - command line client for the dasflex work queue.

Redis is this tool's whole world (design D12): it never reads
internal.json, flex.json or dasflex.conf, so it works from any host
that can reach the broker port.  All queue semantics (canonical form,
digest, record layout) live in dasflex.webutil.task; this module is
argument parsing and display only, so the pusher and the server can
never drift apart on what "the same request" means.

Times given to --if-older-than are NAIVE LOCAL TIME, interpreted in
this machine's zone, converted once, and sent as UTC on the wire; no
human types a Z (D12).
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from dasflex.webutil import errors as E
from dasflex.webutil import task as T


class StderrLog(object):
	"""task.py expects a log object; stderr keeps its chatter out of
	output a script might want to capture (task numbers on stdout)."""
	def write(self, sMsg):
		sys.stderr.write("%s\n"%str(sMsg).strip())


def localToWire(sLocal):
	"""Naive local time in, unambiguous UTC out."""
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
		'ranges': {opts.coord: [opts.min, opts.max]},
		'res': opts.res, 'params': dParams,
		'convention': opts.convention,
		'requester': 'dasflex_queue',
		'user': os.environ.get('USER', '?'),
	}
	if opts.if_older_than:
		dReq['ifOlderThan'] = localToWire(opts.if_older_than)

	(nId, bNew) = T.pushRequest(fLog, {}, broker, dReq, bLow=opts.low)
	if bNew:
		print("task %s"%T.fmtTask(nId))
	else:
		print("equivalent request already pending, task %s"%T.fmtTask(nId))
	return 0


def cmdStatus(fLog, broker, opts):
	nId = T.parseTask(opts.task)
	d = T.jobStatus(broker, nId)
	if not d:
		print("task %s is unknown or expired"%T.fmtTask(nId))
		return 3
	print("task %s: %s"%(T.fmtTask(nId), d.get('state','?')))
	print("  source  %s @ %s"%(d.get('source','?'), d.get('res','?')))
	print("  ranges  %s"%d.get('ranges','?'))
	if d.get('params') not in (None, '{}'):
		print("  params  %s"%d['params'])
	nT = int(d.get('blocksTotal', 0))
	if nT > 0:
		print("  blocks  %s of %d completed (%s skipped, %s failed)"%(
			d.get('blocksDone','0'), nT, d.get('blocksSkipped','0'),
			d.get('blocksFailed','0')))
	if 'took' in d:
		print("  took    %s s"%d['took'])
	for k in ('queued', 'started', 'finished', 'worker', 'lastError'):
		if k in d:
			print("  %-7s %s"%(k, d[k]))
	return 0


def cmdActive(fLog, broker, opts):
	lIds = sorted(broker.smembers(T.KEY_ACTIVE), key=int)
	for sId in lIds:
		d = T.jobStatus(broker, sId) or {}
		print("%9s  %-8s %s"%(T.fmtTask(sId), d.get('state','?'),
			d.get('source','?')))
	if not lIds:
		print("nothing queued or running")
	return 0


def cmdRecent(fLog, broker, opts):
	lIds = broker.lrange(T.KEY_RECENT, 0, 24)
	for sId in lIds:
		d = T.jobStatus(broker, sId) or {}
		sTook = ('%ss'%d['took']) if 'took' in d else '-'
		print("%9s  %-8s %7s  %-20s %s"%(T.fmtTask(sId), d.get('state','?'),
			sTook, d.get('finished','?'), d.get('source','?')))
	if not lIds:
		print("no recently finished tasks")
	return 0


def cmdFailed(fLog, broker, opts):
	lRecs = broker.lrange(T.KEY_FAILED, 0, 24)
	for sRec in lRecs:
		d = json.loads(sRec)
		print("%s  %s"%(d.get('when','?'), d.get('why','?')))
	if not lRecs:
		print("the failed list is empty")
	return 0


# ########################################################################## #

def _addConn(p, bSub):
	"""--conn is accepted before OR after the subcommand.  The
	subcommand copies default to SUPPRESS so an unused late --conn
	cannot clobber a value given early (argparse parents gotcha)."""
	p.add_argument('--conn',
		default=(argparse.SUPPRESS if bSub else os.environ.get(
			'DASFLEX_QUEUE', 'localhost:6379:0')),
		help="redis connection as host:port:dbnum (or set DASFLEX_QUEUE)")


def main():
	psr = argparse.ArgumentParser(prog='dasflex_queue',
		description="Command line client for the dasflex work queue",
		epilog="Run 'dasflex_queue COMMAND -h' for one command's "
		       "options, e.g. 'dasflex_queue push -h'.")
	_addConn(psr, False)
	sub = psr.add_subparsers(dest='cmd', required=True)

	p = sub.add_parser('push', help="queue a cache build")
	_addConn(p, True)
	p.add_argument('--source', required=True, help="catalog local id")
	p.add_argument('--coord', default='time')
	p.add_argument('--min', required=True, help="range begin, inclusive")
	p.add_argument('--max', required=True, help="range end, exclusive")
	p.add_argument('--res', required=True,
		help="blockSet resolution, e.g. '600 s' or intrinsic")
	p.add_argument('--param', action='append', metavar='KEY=VALUE')
	p.add_argument('--convention', default='flex')
	p.add_argument('--if-older-than', metavar='LOCALTIME',
		help="rebuild blocks older than this LOCAL time")
	p.add_argument('--low', action='store_true',
		help="use the low priority queue")
	p.set_defaults(fn=cmdPush)

	p = sub.add_parser('status', help="one task's record")
	_addConn(p, True)
	p.add_argument('task')
	p.set_defaults(fn=cmdStatus)

	for (sName, sHelp, fn) in (
			('active', "live tasks", cmdActive),
			('recent', "finished tasks", cmdRecent),
			('failed', "failed requests", cmdFailed)):
		p = sub.add_parser(sName, help=sHelp)
		_addConn(p, True)
		p.set_defaults(fn=fn)

	opts = psr.parse_args()
	fLog = StderrLog()

	broker = T.getBroker(fLog, {'WORK_QUEUE_CONN': opts.conn})
	if broker is None:  # getBroker already said why on stderr
		return 13

	try:
		return opts.fn(fLog, broker, opts)
	except E.QueryError as e:
		sys.exit(str(e))
	except E.ServerError as e:
		sys.exit("work queue trouble: %s"%e)


if __name__ == '__main__':
	sys.exit(main())
