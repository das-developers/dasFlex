"""Cache solver for the dasflex block cache.

This module answers one question for the front door and the work daemon
alike: for a given data source and a given fully-translated parameter
set, where do the cache blocks live, and which ones are missing?

Design authority: co_notes/design_cache_system.md (decisions D1-D12).
The short form:

  - Two requests share a cache set iff the replaced pipeline stages'
	command lines are identical after template expansion (D4).  The
	norm_params string, the mnemonics map and default removal are an
	encoding of that invariant, never a second source of truth.
  - The cache boundary is the last pipeline stage declaring binary
	variant das output; the reader is assumed binary regardless (D2).
  - Blocks are served as-is at the coarsest stored resolution not
	exceeding the request; there is no re-binning (D3).
  - The disk tree is FROZEN (D6):
	CACHE_ROOT/data/<localid>/<coords>/<fmt>/<norm>/<coarse dirs>/
	   <blockstart>_<res>.<ext>
	Changes to the rendering rules are append-only (D7): new cases may
	be added, the rendering of existing inputs must never change, or
	previously written blocks would be re-interpreted.
  - Everything here is N-coordinate in shape; non-time coordinates are
	refused at the implementation layer only (D11, edition one).

The old das2py-server cache functions that used to live in this file
are retired; thin shims at the bottom keep the legacy das2.2 handlers
importable (they now always see "not cacheable" and serve live).

Schema read from internal.json (final spelling, see ledger section 2)::

	"cache": {
	   "mnemonics": {
		  "read.data": "d",
		  "read.opts": { "ltr": "o", "sep": " ", "sort": false }
	   },
	   "blockSets": [
		  { "blocks": ["1 day"],   "res": ["0.25 s"]   },
		  { "blocks": ["1 month"], "res": ["60 s"]	 },
		  { "blocks": ["1 hour"],  "res": ["intrinsic"] }
	   ],
	   "cacheSets": [
		  { "policy": "keep", "exact": true,
			"match": { "read.data": "fac.bx" } },
		  { "policy": "evict-by-access", "limit": "50GB" }
	   ]
	}

Coordinate roles are never declared here; they are read from the
companion flex.json interface.coords section (D10).
"""

import os
import re

from os.path import join as pjoin

from das2.dastime import DasTime

import das3

from . import task as T
from . import misc as M
from . import errors as E


# ########################################################################## #
# Small vocabulary tables.
#
# All of these are identity bearing: their output is baked into paths on
# disk, so entries may be ADDED but existing renderings must never change
# (D7).  Treat every edit here as a schema migration question.

# Seconds per duration unit, for resolution comparison and TTL parsing.
# Month and year are deliberately absent: they are legal block sizes but
# not fixed durations, so they may never name a resolution.
_dDurSec = {
	's':1.0, 'sec':1.0, 'second':1.0, 'seconds':1.0,
	'ms':0.001, 'millisec':0.001, 'millisecond':0.001, 'milliseconds':0.001,
	'min':60.0, 'minute':60.0, 'minutes':60.0,
	'h':3600.0, 'hr':3600.0, 'hour':3600.0, 'hours':3600.0,
	'd':86400.0, 'day':86400.0, 'days':86400.0,
	'week':604800.0, 'weeks':604800.0,
}

# Canonical time field names (match das2C uri.h das_time_uridef) plus
# accepted aliases from config files.
_dTimeField = {
	'year':'year', 'years':'year', 'yr':'year',
	'month':'month', 'months':'month', 'mon':'month',
	'mday':'mday', 'day':'mday', 'days':'mday',
	'hour':'hour', 'hours':'hour', 'hr':'hour',
	'minute':'minute', 'minutes':'minute', 'min':'minute',
	'second':'second', 'seconds':'second', 'sec':'second', 's':'second',
}

# Field order: index into the DasTime.adjust() argument tuple, and the
# smallest legal value of the field (month and day-of-month are 1 based).
_dTimeIdx  = {'year':0, 'month':1, 'mday':2, 'hour':3, 'minute':4, 'second':5}
_dTimeBase = {'year':0, 'month':1, 'mday':1, 'hour':0, 'minute':0, 'second':0}

# Stream extension by das major version.  Fixed here on purpose: the
# extension is part of the frozen tree, it must not float with mime.json
# edits (D6, D7).
_dFmtExt = {'das2':'d2s', 'das3':'d3b'}

# Win32 device names: a path component with one of these as its stem is
# un-creatable on windows volumes, so the first character gets encoded.
_sDevices = set(
	['con','prn','aux','nul'] +
	['com%d'%i for i in range(1,10)] + ['lpt%d'%i for i in range(1,10)]
)

def snapToTimeBlks(fLog, dsdf, sBeg, sEnd, nLevel, bCoverage=False):
	"""Given a dsdf object which has fully initialize defaults and a 
	cache level, stap begin and end times for cache generation to 
	cache block boundaries.
	
	Returns a three tuple of (dtBeg, tAdj, dtEnd)
	
	dtBeg - A DasTime object for the begining of the cache period
	
	tAdj  - A tuple of time adjustments needed to step from one file start
	        time to the next.  This has the format 
			(nYear, nMonth, nDay, nHour, nMinute, nSec)
			  
	dtEnd - A DasTime object for the ending of the cache period
	"""
	
	(nRes, sUnits, sPeriod, sParams) = dsdf['cacheLevel'][nLevel]
	
	sUnit = None
	if nRes != 0: 
		if sUnits.lower() in ('sec', 's','second','seconds'):
			sUnit = 's'
		elif sUnits.lower() in ('ms', 'millisec', 'millisecond', 'milliseconds'):
			sUnit = 'ms'
		else:
			raise E.TodoError("Handling resolution in units other than seconds"+\
		                " or milliseconds is not yet implemented")
	
	sBeg = sBeg
	sEnd = sEnd
			
	dtB = das3.DasTime(sBeg)
	dtE = das3.DasTime(sEnd)

	if sPeriod == 'persecond':
		fFrac = dtE.sec() - int(dtE.sec())
		if fFrac > 0.0:
			dtE.adjust(0, 0, 0, 0, 0, 1)

		return (
			das3.DasTime(dtB.year(), dtB.month(), dtB.dom(), dtB.hour(),
			             dtB.minute(), dtB.sec()),
			(0, 0, 0, 0, 0, 1),
			das3.DasTime(dtE.year(), dtE.month(), dtE.dom(), dtE.hour(),
			            dtE.minute(), dtE.sec())
		)
	
	elif sPeriod == 'perminute':
		if dtE.sec() > 0.0:
			dtE.adjust(0, 0, 0, 0, 1)

		return (
			das3.DasTime(dtB.year(), dtB.month(), dtB.dom(), dtB.hour(), dtB.minute()),
			(0, 0, 0, 0, 1, 0),
			das3.DasTime(dtE.year(), dtE.month(), dtE.dom(), dtE.hour(), dtE.minute())
		)

	elif sPeriod == 'hourly':
		if dtE.minute() > 0 or dtE.sec() > 0.0:
			dtE.adjust(0, 0, 0, 1)
					
		return (
			das3.DasTime(dtB.year(), dtB.month(), dtB.dom(), dtB.hour()),
			(0, 0, 0, 1, 0, 0),
			das3.DasTime(dtE.year(), dtE.month(), dtE.dom(), dtE.hour())
		)
				
	elif sPeriod == 'daily':
		if dtE.hour() > 0 or dtE.minute() > 0 or dtE.sec() > 0.0:
			dtE.adjust(0, 0, 1, 0)
		
		return (
			das3.DasTime(dtB.year(), dtB.month(), dtB.dom()),
			(0, 0, 1, 0, 0, 0),
			das3.DasTime(dtE.year(), dtE.month(), dtE.dom())
		)

	elif sPeriod == 'monthly':	
		if dtE.dom() > 1 or dtE.hour() > 0 or dtE.minute() > 0 or dtE.sec() > 0.0:
			dtE.adjust(0, 1, 0, 0)

		return (
			das3.DasTime(dtB.year(), dtB.month(), 1),
			(0, 1, 0, 0, 0, 0),
			das3.DasTime(dtE.year(), dtE.month(), 1)
		)

	else:
		raise E.ServerError("Unknown storage period %s, in DSDF %s"%(
		                    sPeriod, sDsdf))

##############################################################################
def getBlockPath(dConf, dsdf, sNormParam, nLevel, dtBeg, bCoverage=False):
	
	sDsdf = dsdf.sName
	
	sCacheRoot = pjoin(dConf['CACHE_ROOT'], "data")
	
	(nRes, sUnits, sPeriod, sParams) = dsdf['cacheLevel'][nLevel]
	
	# Get the resolution stub
	if nRes > 0:
		if sUnits != None and len(sUnits) > 0:
			sRes = "bin-%d%s"%(nRes, sUnits)
		else:
			sRes = "bin-%d"%nRes
	else:
		sRes = 'intrinsic'

	sExt = 'd2s'
	if dsdf[u'qstream']:
		sExt = 'qds'
				
	# Get the output directory and file name based of the storage scheme
	# and time period.
	
	if sPeriod == 'persecond':
		sDir = pjoin(sCacheRoot, sDsdf, sNormParam, sRes,
			     "%04d"%dtBeg.year(),"%02d"%dtBeg.month(),
			     "%02d"%dtBeg.dom(),"%02d"%dtBeg.hour(),  
			     "%02d"%dtBeg.minute())

		sFile = "%04d-%02d-%02dT%02d-%02d-%02.0f_%s.%s"%(dtBeg.year(),
			dtBeg.month(), dtBeg.dom(), dtBeg.hour(),
			dtBeg.minute(), dtBeg.sec(), sRes, sExt)
			

	elif sPeriod == 'perminute':
		sDir = pjoin(sCacheRoot, sDsdf, sNormParam, sRes,
			     "%04d"%dtBeg.year(),"%02d"%dtBeg.month(),
			     "%02d"%dtBeg.dom(),"%02d"%dtBeg.hour())

		sFile = "%04d-%02d-%02dT%02d-%02d_%s.%s"%(dtBeg.year(),
			dtBeg.month(), dtBeg.dom(), dtBeg.hour(),
			dtBeg.minute(), sRes, sExt)

	elif sPeriod == 'hourly':
		sDir = pjoin(sCacheRoot, sDsdf, sNormParam, sRes, 
		             "%04d"%dtBeg.year(),"%02d"%dtBeg.month(),
		             "%02d"%dtBeg.dom())
		
		sFile = "%04d-%02d-%02dT%02d_%s.%s"%(dtBeg.year(),
		        dtBeg.month(), dtBeg.dom(), dtBeg.hour(),
				  sRes, sExt)
									  				
	elif sPeriod == 'daily':
		sDir = pjoin(sCacheRoot, sDsdf, sNormParam, sRes, 
		             "%04d"%dtBeg.year(),"%02d"%dtBeg.month())
		
		sFile = "%04d-%02d-%02d_%s.%s"%(dtBeg.year(),
		        dtBeg.month(), dtBeg.dom(), sRes, sExt)
				
	elif sPeriod == 'monthly':
		sDir = pjoin(sCacheRoot, sDsdf, sNormParam, sRes, 
		             "%04d"%dtBeg.year())
		
		sFile = "%04d-%02d_%s.%s"%(dtBeg.year(), dtBeg.month(),
		                           sRes, sExt)
	else:
		assert(False)

	return (sDir, sFile)

##############################################################################

def missList(fLog, dConf, dsdf, sNormParam, rRes, sBeg, sEnd, bCoverage=True):
	"""Get a list of all block periods that are not present in the disk
	cache for a particular dataset.  Arguments are:

	  rRes - The resolution in seconds (may be fractional seconds)
	
	Return value is a list of the following tuples:
	
	     (sBegIdx, sEndIdx, nCacheLevel)
		  
	Here sBegIdx and sEndIdx are times, but when we move to Das3 they
	will need to be a general index.
	"""
		
	# Rank levels that match our normalized parameter string in order from
	# highest resolution to lowest (lowest rRes to highest rRes) .
	dRes = {}
	for nLevel in dsdf['cacheLevel']:
		(nRes, sUnits, sMethod, sParams) = dsdf['cacheLevel'][nLevel]
		if sNormParam == M.normalizeOpts(sParams):
			fRes = float(nRes)
			if sUnits == 'ms':
				fRes /= 1000.0
			dRes[fRes] = nLevel
	
	if len(dRes) == 0:
		raise E.ServerError("missList called for data that are not cacheable")
	
	lRes = list(dRes.keys())
	lRes.sort()
	
	iRes = 0
	for iKey in range(0, len(lRes) - 1):
		if lRes[iKey + 1] > rRes:
			break
		iRes += 1
	
#	fLog.write("dRes: %s"%dRes)
	
	nUseLevel = dRes[lRes[iRes]]
	
	(dtBeg, tAdj, dtEnd) = snapToTimeBlks(fLog, dsdf, sBeg, sEnd, nUseLevel)
	
	lMissing = []
	while dtBeg < dtEnd:
		#fLog.write(" tAdj = %s\n"%str(tAdj))
		#fLog.write(  "   Checking for: %s %s %s"%(dsdf.sName, sNormParam, dtBeg))
		(sDir, sFile) = getBlockPath(dConf, dsdf, sNormParam, nUseLevel, dtBeg)
		#fLog.write(" Need cache block %s/%s"%(sDir, sFile))
		dtEndBlk = dtBeg.copy()
		dtEndBlk.adjust(tAdj[0],tAdj[1],tAdj[2],tAdj[3],tAdj[4],tAdj[5])
		#fLog.write(" dtEndBlk = %s"%str(dtEndBlk))
		
		if not os.path.isfile(pjoin(sDir, sFile)):
			# Trim  the time strings based on the period
			nSz = 10
			if dsdf['cacheLevel'][nUseLevel][2] == 'hourly':
				nSz = 16
			elif dsdf['cacheLevel'][nUseLevel][2] == 'perminute':
				nSz = 16
			elif dsdf['cacheLevel'][nUseLevel][2] == 'persecond':
				nSz = 19
			lMissing.append( (str(dtBeg)[:nSz], str(dtEndBlk)[:nSz], nUseLevel) )
		
		dtBeg = dtEndBlk
			
	return lMissing

##############################################################################

# 
# From user 'tgambin' at StackOverflow --Thanks!
def find_nth(haystack, needle, n):
    start = haystack.find(needle)
    while start >= 0 and n > 1:
        start = haystack.find(needle, start+len(needle))
        n -= 1
    return start


def reqCacheBuild(fLog, dConf, sDsdf, lToBuild, bCoverage=False):
	"""
	Request that one or more cache areas be built (or rebuilt)
	
	lToBuild is a list of three tuples, each of which contains the
	following:
	
	   (sBeg, sEnd, nCacheLevel)
		
	For each tuple if the job is already listed in das2_todo, it's not
	re-added.  This isn't a complete solution since jobs are likely 
	in the process of being worked on, but it least this means we won't
	sumbit more duplicate jobs than there are worker processes
	"""
	# Try to get the broker, if you can't just ignore the request
	broker = T.getBroker(fLog, dConf)
	if broker == None:
		fLog.write("   WARNING: Work queue unreachable, dropping cache request")
		return
		
	# See what jobs are aready on the build list, only need to compare against
	# the Job-Type, DSDF, Start, Stop and Level keys.
	lTmp = broker.lrange('das2_todo', 0, 1)
	lWaiting = []
	for sTmp in lTmp:
		if sTmp.find('TASK_CACHE') > -1:
			i = find_nth(sTmp, '|', CACHE_FIELDS.DATASET)
			if i > -1:
				lWaiting.append( sTmp[i+1:] ) 
		
	for (sBeg, sEnd, nLevel) in lToBuild:
	
		lTask = ['']*CACHE_FIELDS.LEN_INITAL
		
		if 'SERVER_NAME' in os.environ:
			lTask[1] = lTask[1] + os.environ['SERVER_NAME']
		if 'SCRIPT_NAME' in os.environ:
			lTask[1] = "%s%s"%(lTask[1], os.environ['SCRIPT_NAME'])
		if 'REMOTE_ADDR' in os.environ:
			lTask[3] = lTask[3] + os.environ['REMOTE_ADDR']
		
		if sys.platform.lower().startswith('win'):
			lTask[5] = os.environ['USERNAME']
		else:
			lTask[5] = pwd.getpwuid( os.getuid() )[0]
			
		lTask[6] = 'TASK_CACHE'
		lTask[CACHE_FIELDS.DATASET] = sDsdf
		lTask[CACHE_FIELDS.BEGIN] = sBeg
		lTask[CACHE_FIELDS.END] = sEnd
		lTask[CACHE_FIELDS.LEVEL] = "%d"%nLevel
		
		sJobId = '|'.join(lTask[CACHE_FIELDS.DATASET:])
		if sJobId in lWaiting:
			fLog.write('   Cache miss: Job %s already in queue, dropping cache request'%sJobId)
			return 			
		
		lTask[0] = T.curTime()
		sTask = '|'.join(lTask)
		
		try:
			broker.lpush('das2_todo', sTask)
		except E.ServerError as e:
			fLog.write('ERROR: %s'%str(e))
	
	return None


# TODO Claude: Please fix the comment below, it refers to a plane bullet
# that will not be knows by the final code.  Also if you can find another
# phrase then "leaf values" that would be handy for context.
#
# Characters percent-encoded inside leaf values (D5).  The separators we
# assign meaning to ('_' '+' '%'), path and selector characters, and the
# Win32 reserved set.  Space is included: it is only forbidden trailing
# on win32, but an embedded space in a path component is a lifelong
# quoting hazard for admin shell work on the cache tree.
_sEncChars = set('_+%/\\<>:"|?* \'')


# ########################################################################## #
# Duration and block-size parsing

def parseDur(sVal):
	"""Split a duration string like '600 s' or '0.25s' into value and unit.

	:param sVal: the duration text, a number followed by a unit word.
	:returns: (float, str) the value and the unit text as written.
	:raises: ServerError if the text does not parse.
	"""
	m = re.fullmatch(r'\s*([0-9][0-9.eE+\-]*)\s*([a-zA-Z]+)\s*', sVal)
	if not m:
		raise E.ServerError("Can't parse duration '%s' (expect NUMBER UNIT)"%sVal)
	try:
		rVal = float(m.group(1))
	except ValueError:
		raise E.ServerError("Bad number in duration '%s'"%sVal)
	return (rVal, m.group(2))


def durToSec(sVal):
	"""Convert a duration string with a time unit to seconds.

	:raises: ServerError for unknown units, including month and year,
	   which have no fixed length and may not name a resolution.
	"""
	(rVal, sUnit) = parseDur(sVal)
	sLow = sUnit.lower()
	if sLow not in _dDurSec:
		raise E.ServerError("Unknown time unit '%s' in duration '%s'"%(sUnit, sVal))
	return rVal * _dDurSec[sLow]


def parseBlock(sVal):
	"""Split a block size like '1 day' into (count, canonical field name).

	Block sizes are N whole units of a named coordinate field (D8), so
	the count must be a positive integer; only block BOUNDARIES are
	locked to integer field values, resolutions stay arbitrary.
	"""
	m = re.fullmatch(r'\s*([0-9]+)\s*([a-zA-Z]+)\s*', sVal)
	if not m:
		raise E.ServerError("Can't parse block size '%s' (expect INTEGER FIELD)"%sVal)
	n = int(m.group(1))
	sField = m.group(2).lower()
	if n < 1:
		raise E.ServerError("Block size count must be positive in '%s'"%sVal)
	if sField not in _dTimeField:
		raise E.TodoError("Unknown block field '%s' in '%s'"%(m.group(2), sVal))
	return (n, _dTimeField[sField])


def resLiteral(sRes):
	"""Render a declared resolution as the canonical path token.

	'600 s' becomes 'bin-600s', '0.25 s' becomes 'bin-0.25s', and the
	word 'intrinsic' passes through.  The numeric part is re-rendered so
	that '600 s' and '600.0s' land on the same name; the unit keeps its
	declared spelling and case since it comes from config, not users.
	Identity bearing, append-only (D7).
	"""
	if sRes.strip().lower() == 'intrinsic':
		return 'intrinsic'
	(rVal, sUnit) = parseDur(sRes)
	if rVal == int(rVal):
		sNum = '%d'%int(rVal)
	else:
		sNum = ('%f'%rVal).rstrip('0').rstrip('.')
	return 'bin-%s%s'%(sNum, sUnit)


def sameRes(sResA, sResB):
	"""True if two resolution strings name the same amount of time.

	Used to find the blockSet a queued request's "res" member names.
	"""
	bIntA = sResA.strip().lower() == 'intrinsic'
	bIntB = sResB.strip().lower() == 'intrinsic'
	if bIntA or bIntB:
		return bIntA and bIntB
	rA = durToSec(sResA)
	rB = durToSec(sResB)
	if rA == 0.0 and rB == 0.0: return True
	rBig = max(abs(rA), abs(rB))
	return abs(rA - rB) <= rBig * 1e-9


# ########################################################################## #
# Leaf value encoding (D5): a security control, not cosmetics.

def encToken(sTok):
	"""Encode one leaf value token for use inside a path component.

	Folds to lower case (D5, settled), percent-encodes the separator,
	path, and Win32 reserved characters plus controls, encodes a leading
	dot and a trailing dot or space, and defuses Win32 device names by
	encoding their first character.

	:param sTok: one token of a leaf value, as the client sent it.
	:returns: the encoded token, safe as (part of) a path component.
	"""
	sLow = str(sTok).lower()
	lOut = []
	for c in sLow:
		n = ord(c)
		if (c in _sEncChars) or (n < 0x20) or (n == 0x7f) or (n > 0x7e):
			# Non-ascii falls here too: encode each utf-8 byte so the
			# disk name is plain ascii no matter the filesystem locale.
			for byte in c.encode('utf-8'):
				lOut.append('%%%02X'%byte)
		else:
			lOut.append(c)
	sEnc = ''.join(lOut)

	if sEnc.startswith('.'):
		sEnc = '%2E' + sEnc[1:]
	if sEnc.endswith('.'):
		sEnc = sEnc[:-1] + '%2E'

	sStem = sEnc.split('.')[0]
	if sStem in _sDevices:
		sEnc = '%%%02X'%ord(sEnc[0]) + sEnc[1:]

	return sEnc


def safeComponent(sComp):
	"""Verify an assembled path component survived encoding.

	Letter+value pairs are joined after token encoding, so in principle
	a join could re-create a reserved spelling (a 'c' mnemonic next to
	an 'on' value spells a device name).  This is the last-line check
	before a component reaches the filesystem.

	:raises: ServerError when the component is not safe; this is always
	   a dasflex bug, not a user error, so it is loud.
	"""
	if len(sComp) == 0:
		raise E.ServerError("Empty cache path component")
	sStem = sComp.split('.')[0]
	if sStem in _sDevices:
		raise E.ServerError(
			"Cache path component '%s' assembles to a Win32 device name"%sComp)
	if sComp[-1] in ('.', ' '):
		raise E.ServerError(
			"Cache path component '%s' ends in dot or space"%sComp)
	for c in sComp:
		if c in '/\\<>:"|?*' or ord(c) < 0x20:
			raise E.ServerError(
				"Reserved character in cache path component '%s'"%sComp)
	return sComp


def encodeLeaf(sVal, dKnob):
	"""Normalize and encode one identity leaf value.

	The default treatment (bare-letter mnemonic): split the value on
	whitespace and commas, encode each token, sort the tokens bytewise,
	join with '+'.  The object form of a mnemonic may override the
	separator ("sep") or disable sorting ("sort": false) for readers
	whose argument order is significant.

	:param sVal: the raw leaf value from the parameter dictionary.
	:param dKnob: the mnemonic entry, already coerced to object form.
	:returns: the encoded value part of a letter+value pair.
	"""
	sSep = dKnob.get('sep')
	if sSep is None:
		lToks = re.split(r'[\s,]+', str(sVal).strip())
	else:
		lToks = [t for t in str(sVal).split(sSep)]
	lToks = [encToken(t) for t in lToks if len(t) > 0]
	if dKnob.get('sort', True):
		lToks.sort()
	if len(lToks) == 0:
		return ''
	return '+'.join(lToks)


def mnemonic(dMnems, sLeaf):
	"""Fetch one mnemonic entry in object form, or None if undeclared.

	Accepts the bare-string spelling ("read.data": "d") and the object
	spelling ({"ltr": "o", "sep": " ", "sort": false}).  The letter is
	folded lower; letters are case insensitive by design (~36 of them).
	"""
	if sLeaf not in dMnems:
		return None
	item = dMnems[sLeaf]
	if isinstance(item, str):
		dKnob = {'ltr':item}
	elif isinstance(item, dict):
		dKnob = dict(item)
	else:
		raise E.ServerError("Bad mnemonic entry for '%s'"%sLeaf)

	sLtr = str(dKnob.get('ltr','')).lower()
	if not re.fullmatch(r'[a-z0-9]', sLtr):
		raise E.ServerError(
			"Mnemonic letter for '%s' must be one of a-z or 0-9"%sLeaf)
	dKnob['ltr'] = sLtr
	return dKnob


def checkMnemonics(dMnems):
	"""Config sanity: no two leaves may share a letter (case folded).

	:raises: ServerError naming both leaves on a collision.  Loud on
	   purpose; a silent collision would merge two cache identities.
	"""
	dSeen = {}
	for sLeaf in dMnems:
		dKnob = mnemonic(dMnems, sLeaf)
		sLtr = dKnob['ltr']
		if sLtr in dSeen:
			raise E.ServerError(
				"Mnemonic letter '%s' is claimed by both '%s' and '%s'"%(
				sLtr, dSeen[sLtr], sLeaf))
		dSeen[sLtr] = sLeaf


# ########################################################################## #
# Coordinate roles, read from flex.json (D10)

def coordRoles(fLog, dIface):
	"""Walk flex.json interface.coords and report each coordinate's
	parameter roles, in declared order.

	:param dIface: the parsed flex.json dictionary.
	:returns: a list of dictionaries, one per coordinate, each with the
	   keys: name, min, max, res (parameter names, res may be None) and
	   resUnits (units of the res parameter's value, may be None).
	"""
	lCoords = []
	dCoords = dIface.get('interface',{}).get('coords',{})
	for sName in dCoords:  # dict order == declared order, python 3.7+
		dProps = dCoords[sName].get('props',{})
		dCoord = {'name':sName, 'min':None, 'max':None, 'res':None,
		          'resUnits':None}
		for sRole in ('min','max','res'):
			if sRole in dProps and isinstance(dProps[sRole], dict):
				dSet = dProps[sRole].get('set',{})
				if 'param' in dSet:
					dCoord[sRole] = dSet['param']
		if 'res' in dProps and isinstance(dProps['res'], dict):
			dCoord['resUnits'] = dProps['res'].get('units')
		if dCoord['min'] or dCoord['max']:
			lCoords.append(dCoord)
		else:
			fLog.write("   INFO: Coordinate '%s' has no settable range, "
			           "not a cache lookup axis"%sName)
	return lCoords


# ########################################################################## #
# Pipeline boundary (D2)

def boundaryIndex(fLog, lCmds):
	"""Find the index of the last pipeline stage the cache replaces.

	That is the last stage declaring das output that is not the text
	variant.  Stage 0 (the reader) is assumed das binary no matter what
	it declares; a text reader merely wastes disk, its own problem (D2).

	:param lCmds: the triggered command list from command.triggered().
	:returns: the index of the boundary stage, or -1 when even the
	   reader declares non-das output (nothing to cache).
	"""
	iBound = -1
	for i in range(len(lCmds)):
		dOut = lCmds[i].get('output', {})
		bDas = (dOut.get('type') == 'das')
		bText = (dOut.get('variant') == 'text')
		if i == 0:
			if bDas or ('output' not in lCmds[i]):
				iBound = 0
			elif bDas is False and dOut.get('type') not in (None,):
				# Reader declares a non-das product outright (png, etc.)
				fLog.write("   INFO: Reader output type '%s' is not a das "
				           "stream, not cacheable"%dOut.get('type'))
				return -1
		else:
			if bDas and not bText:
				iBound = i
	return iBound


def streamFmt(fLog, lCmds, iBound):
	"""Name the stream format directory for the boundary stage: das2|das3.

	:returns: (sFmt, sExt) or (None, None) when the major version is
	   missing or unknown.
	"""
	dOut = lCmds[iBound].get('output', {})
	sVer = str(dOut.get('version', ''))
	sMajor = sVer.split('.')[0]
	sFmt = 'das%s'%sMajor
	if sFmt not in _dFmtExt:
		fLog.write("   INFO: No das major version on boundary stage "
		           "output (saw '%s'), not cacheable"%sVer)
		return (None, None)
	return (sFmt, _dFmtExt[sFmt])


# Matches the outer parameter name of every #[...] reference in a
# command template.  Must stay in step with command._subForPtrn().
_reTpltParam = re.compile(r'#\[([a-zA-Z][a-zA-Z0-9:_\.\-]*)')

def paramsInStages(lCmds):
	"""Collect every parameter name the given stages can see.

	Both template references and activation keys count: a parameter that
	selects between two readers changes the realized command line even
	when it never appears in the template text, and the identity
	invariant is over realized command lines (D4).
	"""
	lNames = set()
	for dCmd in lCmds:
		tplt = dCmd.get('template','')
		if isinstance(tplt, list):
			sTplt = ' '.join(tplt)
		else:
			sTplt = str(tplt)
		for m in _reTpltParam.finditer(sTplt):
			lNames.add(m.group(1))
		for dTrig in dCmd.get('activation', []):
			if 'key' in dTrig:
				lNames.add(dTrig['key'])
	return lNames


# ########################################################################## #
# Identity (D4)

def identity(fLog, dCache, lReplaced, dParams, dDefaults, lCoords):
	"""Compute the cache identity leaves and the norm_params string.

	:param dCache: the internal.json "cache" dictionary.
	:param lReplaced: the pipeline stages the cache would replace.
	:param dParams: the full translated parameter dictionary.
	:param dDefaults: declared defaults for the request's convention;
	   a leaf sitting at its default is dropped so that "explicitly
	   default" and "omitted" share one cache set.
	:param lCoords: coordinate roles from coordRoles().
	:returns: (sNorm, dLeaves) where dLeaves maps leaf name to a dict
	   with 'ltr', 'raw' and 'enc' members.  On an identity-bearing
	   parameter with no declared mnemonic returns (None, None) after
	   logging; the request is not cacheable, never silently truncated.
	"""
	dMnems = dCache.get('mnemonics', {})
	checkMnemonics(dMnems)

	# Parameters that are coordinates, not identity: range and
	# resolution setters, plus any interval parameter spelling.
	setExclude = set()
	for dCoord in lCoords:
		for sRole in ('min','max','res'):
			if dCoord[sRole]:
				setExclude.add(dCoord[sRole])

	dLeaves = {}
	for sName in sorted(paramsInStages(lReplaced)):
		if sName in setExclude:          continue
		if sName.startswith('format.'):  continue  # the fmt dir covers these
		if sName.endswith('.inter'):     continue  # interval gate ran already
		if sName not in dParams:         continue

		value = dParams[sName]
		if (sName in dDefaults) and (str(value) == str(dDefaults[sName])):
			continue  # default removal: explicitly-default == omitted

		dKnob = mnemonic(dMnems, sName)
		if dKnob is None:
			fLog.write(
				"   CACHE: parameter '%s' bears on the command line but has "
				"no mnemonic letter in internal.json, request not cacheable"%sName)
			return (None, None)

		dLeaves[sName] = {
			'ltr': dKnob['ltr'],
			'raw': value,
			'enc': encodeLeaf(value, dKnob),
		}

	if len(dLeaves) == 0:
		return ('_noparam', dLeaves)

	lPairs = sorted(
		(dLeaves[k]['ltr'], dLeaves[k]['enc']) for k in dLeaves
	)
	sNorm = '_'.join('%s%s'%(l,v) for (l,v) in lPairs)
	return (safeComponent(sNorm), dLeaves)


# ########################################################################## #
# The cacheSets gate (disk DoS control; first match wins)

def gate(fLog, dCache, dLeaves):
	"""Find the first cacheSets rule matching the identity leaves.

	Match rules are written in leaf terms; values are normalized through
	the same token encoder as real request values so that 512 and '512'
	compare equal.  A rule without a "match" member is a catchall.  A
	rule with "exact": true refuses identities carrying any leaf beyond
	the matched ones.

	:returns: the matching rule dictionary, or None when no rule admits
	   this identity (serve live, queue nothing).
	"""
	lRules = dCache.get('cacheSets', [])
	for i, dRule in enumerate(lRules):
		dMatch = dRule.get('match')
		if dMatch is None:
			fLog.write("   CACHE: identity admitted by catchall rule %d"%i)
			return dRule

		bHit = True
		for sLeaf in dMatch:
			if sLeaf not in dLeaves:
				bHit = False
				break
			sWant = encodeLeaf(dMatch[sLeaf], {'ltr':'x'})
			if sWant != dLeaves[sLeaf]['enc']:
				bHit = False
				break
		if not bHit:
			continue

		if dRule.get('exact', False):
			if set(dMatch.keys()) != set(dLeaves.keys()):
				continue

		fLog.write("   CACHE: identity admitted by rule %d (policy %s)"%(
			i, dRule.get('policy','?')))
		return dRule

	fLog.write("   CACHE: no cacheSets rule admits this identity, serving live")
	return None


# ########################################################################## #
# blockSet selection (D3: coarsest stored resolution at or below request)

def blockSets(fLog, dCache, lCoords):
	"""Validate and return the declared blockSets.

	Each entry's "blocks" and "res" lists must have one member per
	lookup coordinate, in the declared coordinate order.
	"""
	lSets = dCache.get('blockSets', [])
	nCoords = len(lCoords)
	for i, dSet in enumerate(lSets):
		if len(dSet.get('blocks',[])) != nCoords or len(dSet.get('res',[])) != nCoords:
			raise E.ServerError(
				"blockSets[%d]: 'blocks' and 'res' need one entry per "
				"coordinate (%d declared)"%(i, nCoords))
	return lSets


def pickBlockSet(fLog, lSets, lCoords, dParams, setConsumed=None):
	"""Choose the blockSet for a front-door request.

	Serve-as-is policy (D3): among sets whose resolution does not exceed
	the requested bin size, take the coarsest.  With no bin parameter in
	the request only an intrinsic set qualifies (the slow-reader case).
	Edition one: single time coordinate only.

	:param setConsumed: parameter names the REPLACED stages consume.  A
	   resolution parameter that no replaced stage sees cannot change the
	   cached bytes, so the product is intrinsic no matter what the
	   request asked for (the das3-without-a-reducer case).  Pass None
	   to skip the check.
	:returns: the chosen blockSet dictionary or None.
	"""
	if len(lCoords) != 1:
		raise E.TodoError("Multi-coordinate caching is not implemented")
	dCoord = lCoords[0]

	rReq = None
	if dCoord['res'] and (dCoord['res'] in dParams):
		if (setConsumed is not None) and (dCoord['res'] not in setConsumed):
			fLog.write(
				"   CACHE: no replaced stage consumes '%s'; the cached "
				"product is intrinsic regardless of it"%dCoord['res'])
		else:
			sUnits = dCoord['resUnits'] or 's'
			try:
				rReq = float(dParams[dCoord['res']]) * _dDurSec[sUnits.lower()]
			except (ValueError, KeyError):
				raise E.QueryError("Can't interpret resolution parameter "
				                   "'%s'"%dCoord['res'])

	dBest = None
	rBest = -1.0
	for dSet in lSets:
		sRes = str(dSet['res'][0])
		if sRes.strip().lower() == 'intrinsic':
			rRes = 0.0
		else:
			rRes = durToSec(sRes)
		if rReq is None:
			if rRes != 0.0:
				continue  # no bin param: only intrinsic sets qualify
		else:
			if rRes > rReq * (1.0 + 1e-9):
				continue  # finer-or-equal only, serving finer is legal
		if rRes > rBest or dBest is None:
			rBest = rRes
			dBest = dSet

	if dBest is None:
		fLog.write("   CACHE: no blockSet at or below the requested "
		           "resolution, serving live")
	return dBest


def blockSetByRes(fLog, lSets, lCoords, sRes):
	"""Find the blockSet a queued request's "res" member names.

	Queue requests address blockSets by resolution string, never by
	index (ledger section 2, resolved 2026-11-06).
	"""
	if len(lCoords) != 1:
		raise E.TodoError("Multi-coordinate caching is not implemented")
	for dSet in lSets:
		if sameRes(str(dSet['res'][0]), sRes):
			return dSet
	fLog.write("   CACHE: no blockSet has resolution '%s'"%sRes)
	return None


# ########################################################################## #
# Block snapping and iteration (D8)

def snapTime(dt, sField, n):
	"""Snap a time down to the containing block boundary.

	blockSize is N units of a named field: the field value is lowered to
	the nearest multiple of N (counted from the field's base, since month
	and day-of-month start at 1) and every finer field drops to its base.

	:param dt: a das2.DasTime.
	:param sField: canonical field name ('year'...'second').
	:param n: block size count, a positive integer.
	:returns: a new DasTime on the block boundary.
	"""
	lVals = [dt.year(), dt.month(), dt.dom(), dt.hour(), dt.minute(),
	         int(dt.sec())]
	iField = _dTimeIdx[sField]
	nBase = _dTimeBase[sField]
	lVals[iField] = nBase + (((lVals[iField] - nBase) // n) * n)
	for i in range(iField + 1, 6):
		lVals[i] = _dTimeBase[list(_dTimeIdx)[i]]
	return DasTime(lVals[0], lVals[1], lVals[2], lVals[3], lVals[4],
	               float(lVals[5]))


def nextBlock(dt, sField, n):
	"""Return the start of the block after the one starting at dt."""
	dtNext = dt.copy()
	lAdj = [0]*6
	lAdj[_dTimeIdx[sField]] = n
	dtNext.adjust(lAdj[0], lAdj[1], lAdj[2], lAdj[3], lAdj[4], lAdj[5])
	return dtNext


def blockStarts(fLog, dBlockSet, sBeg, sEnd):
	"""List the block start times covering the half-open range [sBeg, sEnd).

	:returns: (sField, n, lStarts) where lStarts is a list of DasTime.
	"""
	(n, sField) = parseBlock(str(dBlockSet['blocks'][0]))
	dtBeg = DasTime(sBeg)
	dtEnd = DasTime(sEnd)
	if not (dtBeg < dtEnd):
		raise E.QueryError("Empty coordinate range %s to %s"%(sBeg, sEnd))

	lStarts = []
	dtCur = snapTime(dtBeg, sField, n)
	while dtCur < dtEnd:
		lStarts.append(dtCur)
		dtCur = nextBlock(dtCur, sField, n)
	return (sField, n, lStarts)


# ########################################################################## #
# Path rendering for the frozen tree (D6)
#
# Directory components descend to ONE LEVEL ABOVE the block field; the
# file name carries the block start at full block precision plus the
# resolution literal.  The $-token twin of each rule feeds the future
# das3_cache_rdr argv (D1); keep the two in step.

_dDirFmt = {
	'year':   [],
	'month':  ['%04d'],
	'mday':   ['%04d','%02d'],
	'hour':   ['%04d','%02d','%02d'],
	'minute': ['%04d','%02d','%02d','%02d'],
	'second': ['%04d','%02d','%02d','%02d','%02d'],
}

_dDirTok = {
	'year':   [],
	'month':  ['$Y'],
	'mday':   ['$Y','$m'],
	'hour':   ['$Y','$m','$d'],
	'minute': ['$Y','$m','$d','$H'],
	'second': ['$Y','$m','$d','$H','$M'],
}

_dStemFmt = {
	'year':   '%04d',
	'month':  '%04d-%02d',
	'mday':   '%04d-%02d-%02d',
	'hour':   '%04d-%02d-%02dT%02d',
	'minute': '%04d-%02d-%02dT%02d-%02d',
	'second': '%04d-%02d-%02dT%02d-%02d-%02d',
}

_dStemTok = {
	'year':   '$Y',
	'month':  '$Y-$m',
	'mday':   '$Y-$m-$d',
	'hour':   '$Y-$m-$dT$H',
	'minute': '$Y-$m-$dT$H-$M',
	'second': '$Y-$m-$dT$H-$M-$S',
}

def blockRelPath(sField, dtBeg, sResLit, sExt):
	"""Render a block's path below the norm_params directory.

	:returns: for example '2026/09/2026-09-27_bin-600s.d2s'
	"""
	lVals = [dtBeg.year(), dtBeg.month(), dtBeg.dom(), dtBeg.hour(),
	         dtBeg.minute(), int(dtBeg.sec())]
	lDirs = [f%lVals[i] for i, f in enumerate(_dDirFmt[sField])]
	nStem = _dStemFmt[sField].count('%')
	sStem = _dStemFmt[sField]%tuple(lVals[:nStem])
	sFile = '%s_%s.%s'%(sStem, sResLit, sExt)
	return pjoin(*(lDirs + [sFile])) if lDirs else sFile


def blockTemplate(sField, sResLit, sExt):
	"""Render the $-token twin of blockRelPath for das3_cache_rdr argv."""
	lDirs = _dDirTok[sField]
	sFile = '%s_%s.%s'%(_dStemTok[sField], sResLit, sExt)
	return '/'.join(lDirs + [sFile])


# ########################################################################## #
# The solution record

class CacheSolution(object):
	"""Everything the front door or a worker needs to know about where
	one request's cache blocks live.  Produced by solve(); treat the
	members as read-only.

	When .cacheable is False, .reason says why in one line.
	"""

	def __init__(self, sSource):
		self.sSource   = sSource   # the catalog local id, lower case
		self.cacheable = False
		self.reason    = 'solver did not run'
		self.lCoords   = []        # coordinate roles, declared order
		self.lCmds     = []        # full triggered pipeline
		self.iBound    = -1        # last replaced stage index
		self.sFmt      = None      # 'das2' | 'das3'
		self.sExt      = None      # 'd2s' | 'd3b'
		self.sNorm     = None      # norm_params path component
		self.dLeaves   = {}        # identity leaves
		self.dRule     = None      # the admitting cacheSets rule
		self.dBlockSet = None      # the chosen blockSet entry
		self.sField    = None      # block field name
		self.nBlock    = 0         # block field count
		self.sResLit   = None      # 'bin-600s' | 'intrinsic'
		self.lRanges   = []        # [(coord, sMin, sMax)]
		self.sSetDir   = None      # abs dir: CACHE_ROOT/data/.../norm
		self.lStarts   = []        # block start DasTimes for the request

	def blockPath(self, dtBeg):
		"""Absolute path of the block starting at dtBeg."""
		return pjoin(self.sSetDir,
		             blockRelPath(self.sField, dtBeg, self.sResLit, self.sExt))

	def pathTemplate(self):
		"""The $-token path template below CACHE_ROOT, for the reader."""
		sRel = blockTemplate(self.sField, self.sResLit, self.sExt)
		return '%s/%s'%(self.sSetDir, sRel)

	def missing(self):
		"""Contiguous runs of absent blocks, as [(dtBeg, dtEnd)."""
		lRuns = []
		dtRunBeg = None
		for dtBeg in self.lStarts:
			if os.path.isfile(self.blockPath(dtBeg)):
				if dtRunBeg is not None:
					lRuns.append((dtRunBeg, dtBeg))
					dtRunBeg = None
			else:
				if dtRunBeg is None:
					dtRunBeg = dtBeg
		if dtRunBeg is not None:
			lRuns.append((dtRunBeg,
			              nextBlock(self.lStarts[-1], self.sField, self.nBlock)))
		return lRuns

	def missRequests(self, sIfOlderThan=None):
		"""Semantic queue requests for the missing runs (D9).

		Parameters ride in the internal (flex) namespace since identity
		operates post-translation; one request per contiguous run.
		"""
		dParams = {}
		for sLeaf in self.dLeaves:
			dParams[sLeaf] = self.dLeaves[sLeaf]['raw']
		lReqs = []
		sCoord = self.lCoords[0]['name']
		for (dtBeg, dtEnd) in self.missing():
			dReq = {
				'type': 'cache',
				'source': self.sSource,
				'ranges': { sCoord: [str(dtBeg)[:19], str(dtEnd)[:19]] },
				'res': str(self.dBlockSet['res'][0]),
				'params': dParams,
				'convention': 'flex',
			}
			if sIfOlderThan:
				dReq['ifOlderThan'] = sIfOlderThan
			lReqs.append(dReq)
		return lReqs


# ########################################################################## #
# Parameter translation, shared with the work daemon
#
# The front door (handlers/d3data.py) applies convention defaults and
# translations inline; the worker must realize requests through the same
# rules or cache blocks drift from live output (D9).  Keep in step with
# d3data.handleReq until that handler is refactored onto this helper.

def internalParams(fLog, dSrc, sConv, dQuery):
	"""Translate a client-namespace query into internal parameter names.

	:param dSrc: the parsed internal.json dictionary.
	:param sConv: the query convention ('flex', 'das2', 'hapi', ...).
	:param dQuery: parameters as the client sent them.
	:returns: the translated dictionary with defaults applied.
	"""
	dParams = {}
	dSect = dSrc.get('parameters', {})
	dDefaults = dSect.get('defaults', {}).get(sConv, {})
	for sKey in dDefaults:
		dParams[sKey] = dDefaults[sKey]

	dXlate = dSect.get('translate', {}).get(sConv, {})
	for sKey in dQuery:
		value = dQuery[sKey]
		if value is None or value == '':
			continue
		if sKey in dXlate:
			if dXlate[sKey]:  # some items map away to nothing
				dParams[dXlate[sKey]] = value
		else:
			dParams[sKey] = value
	return dParams


def convDefaults(dSrc, sConv):
	"""The declared default values for one convention, for default
	removal during identity computation."""
	return dSrc.get('parameters', {}).get('defaults', {}).get(sConv, {})


# ########################################################################## #
# The solver

def solve(fLog, dConf, sLocalId, dSrc, dIface, dParams, sConv='flex'):
	"""Solve one request against a source's cache configuration.

	:param dConf: the dasflex.conf dictionary (CACHE_ROOT is read).
	:param sLocalId: the source's catalog local id, e.g. 'examples/spectra'.
	:param dSrc: the parsed internal.json dictionary.
	:param dIface: the parsed flex.json dictionary.
	:param dParams: translated parameters, as internalParams() returns.
	:param sConv: the convention the request arrived under, for default
	   removal.
	:returns: a CacheSolution.  Check .cacheable; when False the request
	   is served live and .reason says why in one line.  Configuration
	   errors raise ServerError instead: a broken config must be loud,
	   an uncacheable request is routine.
	"""
	# Local ids come out of the catalog tooling lower case, but the
	# request path spelling reaches here, so fold rather than trust.
	sol = CacheSolution(sLocalId.strip('/').lower())

	def _no(sWhy):
		sol.reason = sWhy
		fLog.write("   CACHE: not cacheable, %s"%sWhy)
		return sol

	dCache = dSrc.get('cache')
	if not isinstance(dCache, dict) or 'blockSets' not in dCache:
		return _no("no cache section in the source definition")

	if 'CACHE_ROOT' not in dConf:
		return _no("CACHE_ROOT not set in the server configuration")

	for sKey in dParams:
		if sKey.endswith('.inter'):
			return _no("interval driven request (%s)"%sKey)

	sol.lCoords = coordRoles(fLog, dIface)
	if len(sol.lCoords) == 0:
		return _no("source declares no settable coordinates")
	if len(sol.lCoords) > 1:
		return _no("multi-coordinate caching is not implemented")
	if sol.lCoords[0]['name'] != 'time':
		return _no("non-time coordinate caching is not implemented "
		           "(coordinate '%s')"%sol.lCoords[0]['name'])

	# The ranges must be fully specified or there is nothing to loop over
	for dCoord in sol.lCoords:
		if not dCoord['min'] or not dCoord['max']:
			return _no("coordinate '%s' lacks a min or max parameter"%dCoord['name'])
		if dCoord['min'] not in dParams or dCoord['max'] not in dParams:
			return _no("request does not bound coordinate '%s'"%dCoord['name'])
		sol.lRanges.append((dCoord['name'],
		                    str(dParams[dCoord['min']]),
		                    str(dParams[dCoord['max']])))

	# Realize the pipeline this request would run, find the boundary
	from . import command  # deferred: command imports webio (CGI leaning)
	sol.lCmds = command.triggered(fLog, dSrc, dParams)
	sol.iBound = boundaryIndex(fLog, sol.lCmds)
	if sol.iBound < 0:
		return _no("no das binary stage in the realized pipeline")

	(sol.sFmt, sol.sExt) = streamFmt(fLog, sol.lCmds, sol.iBound)
	if sol.sFmt is None:
		return _no("boundary stage das version is not recognized")

	(sol.sNorm, sol.dLeaves) = identity(
		fLog, dCache, sol.lCmds[:sol.iBound+1], dParams,
		convDefaults(dSrc, sConv), sol.lCoords)
	if sol.sNorm is None:
		return _no("an identity parameter has no mnemonic letter")

	sol.dRule = gate(fLog, dCache, sol.dLeaves)
	if sol.dRule is None:
		return _no("no cacheSets rule admits this parameter set")

	lSets = blockSets(fLog, dCache, sol.lCoords)
	sol.dBlockSet = pickBlockSet(fLog, lSets, sol.lCoords, dParams,
	                             paramsInStages(sol.lCmds[:sol.iBound+1]))
	if sol.dBlockSet is None:
		return _no("no blockSet at or below the requested resolution")

	sol.sResLit = resLiteral(str(sol.dBlockSet['res'][0]))

	# Assemble the cache set directory: every component re-checked, the
	# tree is the one namespace we can never reinterpret (D6/D7).
	sSect = safeComponent('_'.join(c['name'] for c in sol.lCoords))
	lIdComps = [s for s in sol.sSource.split('/') if len(s) > 0]
	for sComp in lIdComps:
		if encToken(sComp) != sComp:
			raise E.ServerError(
				"Source local id component '%s' needs encoding; refusing "
				"to cache under an aliased name"%sComp)
	sol.sSetDir = pjoin(
		dConf['CACHE_ROOT'], 'data', *(lIdComps + [
		sSect, safeComponent(sol.sFmt), sol.sNorm]))

	(sol.sField, sol.nBlock, sol.lStarts) = blockStarts(
		fLog, sol.dBlockSet, sol.lRanges[0][1], sol.lRanges[0][2])

	sol.cacheable = True
	sol.reason = ''
	fLog.write("   CACHE: set dir %s, %d block(s) span the request"%(
		sol.sSetDir, len(sol.lStarts)))
	return sol


# ########################################################################## #
# Legacy shims
#
# The old das2.2-era handlers (timedata.py, coverage.py, d3data_save.py,
# h_api/*) still import this module and call the das2py-server cache
# functions.  Those code paths were already inoperable before this
# rewrite (they referenced variables that did not exist), so the shims
# simply report "not cacheable" and let every request run live.  Remove
# them when the old handlers are reworked or retired.

def isCacheable(*t, **d):
	return False

def isExactlyCacheable(*t, **d):
	return False

def missList(*t, **d):
	return []

def reqCacheBuild(*t, **d):
	return None

def solveCacheCmd(*t, **d):
	return None


# ########################################################################## #
# Unit tests (house pattern, see auth.py):
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.webutil.cache

import json
import shutil
import tempfile
import unittest
from copy import deepcopy


class _TestLog(object):
	"""Collects log lines so failed assertions can show the trail."""
	def __init__(self):
		self.lLines = []
	def write(self, sMsg):
		self.lLines.append(str(sMsg))
	def text(self):
		return '\n'.join(self.lLines)


# A trimmed spectra-like source carrying the final cache schema.  The
# pipeline mirrors test_srv Examples/Spectra: reader, das2_bin_avgsec,
# and a text formatter downstream of the boundary.
_dTestSrc = {
	'parameters': {
		'translate': {
			'das2': {
				'start_time':'read.time.min', 'end_time':'read.time.max',
				'params':'read.opts', 'resolution':'bin.time.max',
				'interval':'read.time.inter', 'server': None,
			}
		},
		'defaults': {
			'das2': {'format.type':'das', 'format.version':'2'},
			'flex': {'format.type':'das', 'format.version':'2'},
		},
	},
	'commands': {
		'das2_reader': {
			'label':'Reader', 'order':1,
			'template':'reader.sh #[read.time.min] #[read.time.max] #[read.opts#@#]',
			'output':{'type':'das','version':'2'},
			'activation':[
				{'key':'read.time.min'},
				{'key':'format.type','value':'das'},
				{'key':'format.version','value':'2'},
			],
		},
		'das3_reader': {
			'label':'Reader3', 'order':1,
			'template':'reader3.sh #[read.time.min] #[read.time.max] #[read.opts#@#]',
			'output':{'type':'das','version':'3'},
			'activation':[
				{'key':'read.time.min'},
				{'key':'format.type','value':'das'},
				{'key':'format.version','value':'3'},
			],
		},
		'das_average': {
			'label':'das2_bin_avgsec', 'order':3,
			'template':'das2_bin_avgsec #[bin.time.max]',
			'activation':[{'key':'bin.time.max','value':0,'compare':'gt'},
			              {'key':'format.version','value':'2'}],
			'input':{'type':'das','version':'2'},
			'output':{'type':'das','version':'2'},
		},
		'das_text': {
			'label':'das2_ascii', 'order':5,
			'template':'das2_ascii -c',
			'activation':[{'key':'format.serial','value':'text'}],
			'input':{'type':'das','version':'2'},
			'output':{'type':'das','version':'2','variant':'text'},
		},
	},
	'cache': {
		'mnemonics': { 'read.opts':'o' },
		'blockSets': [
			{'blocks':['1 day'],   'res':['0.25 s']},
			{'blocks':['1 month'], 'res':['60 s']},
		],
		'cacheSets': [
			{'policy':'keep', 'exact':True, 'match':{'read.opts':'10khz'}},
			{'policy':'evict-by-access', 'limit':'50GB'},
		],
	},
}

_dTestIface = {
	'interface': { 'coords': { 'time': { 'props': {
		'min': {'set':{'param':'read.time.min'}},
		'max': {'set':{'param':'read.time.max'}},
		'res': {'units':'s', 'set':{'param':'bin.time.max'}},
	}}}}
}


class TestEncoding(unittest.TestCase):

	def test_fold_and_reserved(self):
		self.assertEqual(encToken('+5.0'), '%2B5.0')
		self.assertEqual(encToken('10KHz'), '10khz')
		self.assertEqual(encToken('a_b'), 'a%5Fb')
		self.assertEqual(encToken('50%'), '50%25')
		self.assertEqual(encToken('a b'), 'a%20b')

	def test_dots_and_devices(self):
		self.assertEqual(encToken('.hidden'), '%2Ehidden')
		self.assertEqual(encToken('name.'), 'name%2E')
		self.assertEqual(encToken('CON'), '%63on')
		self.assertEqual(encToken('nul.txt'), '%6Eul.txt')
		self.assertEqual(encToken('console'), 'console')  # stem only

	def test_non_ascii(self):
		self.assertEqual(encToken('µs'), '%C2%B5s')

	def test_leaf_token_handling(self):
		dKnob = {'ltr':'o'}
		self.assertEqual(encodeLeaf('512 2 10khz', dKnob), '10khz+2+512')
		self.assertEqual(encodeLeaf('b,a', dKnob), 'a+b')
		self.assertEqual(encodeLeaf(512, dKnob), '512')
		self.assertEqual(encodeLeaf('x y', {'ltr':'o','sort':False}), 'x+y')

	def test_safe_component(self):
		self.assertEqual(safeComponent('o10khz'), 'o10khz')
		self.assertRaises(E.ServerError, safeComponent, 'con')
		self.assertRaises(E.ServerError, safeComponent, 'bad:name')
		self.assertRaises(E.ServerError, safeComponent, '')

	def test_mnemonic_collision(self):
		self.assertRaises(E.ServerError, checkMnemonics,
			{'read.a':'d', 'read.b':{'ltr':'D'}})


class TestDurations(unittest.TestCase):

	def test_parse(self):
		self.assertEqual(parseDur('600 s'), (600.0, 's'))
		self.assertEqual(parseDur('0.25s'), (0.25, 's'))
		self.assertRaises(E.ServerError, parseDur, 'intrinsic')

	def test_to_seconds(self):
		self.assertEqual(durToSec('2 weeks'), 1209600.0)
		self.assertEqual(durToSec('1 min'), 60.0)
		self.assertRaises(E.ServerError, durToSec, '1 month')

	def test_literal(self):
		self.assertEqual(resLiteral('600 s'), 'bin-600s')
		self.assertEqual(resLiteral('600.0 s'), 'bin-600s')
		self.assertEqual(resLiteral('0.25 s'), 'bin-0.25s')
		self.assertEqual(resLiteral('intrinsic'), 'intrinsic')
		self.assertEqual(resLiteral('0.1 Rj'), 'bin-0.1Rj')

	def test_same_res(self):
		self.assertTrue(sameRes('60 s', '1 min'))
		self.assertTrue(sameRes('intrinsic', 'INTRINSIC'))
		self.assertFalse(sameRes('60 s', 'intrinsic'))
		self.assertFalse(sameRes('60 s', '61 s'))


class TestBlocks(unittest.TestCase):

	def test_snap(self):
		dt = DasTime('2026-09-27T13:45:10')
		self.assertEqual(str(snapTime(dt,'mday',1))[:19], '2026-09-27T00:00:00')
		self.assertEqual(str(snapTime(dt,'month',1))[:19], '2026-09-01T00:00:00')
		self.assertEqual(str(snapTime(dt,'hour',6))[:19], '2026-09-27T12:00:00')
		self.assertEqual(str(snapTime(dt,'minute',10))[:19], '2026-09-27T13:40:00')

	def test_next(self):
		dt = DasTime(2026,12,31)
		self.assertEqual(str(nextBlock(dt,'mday',1))[:10], '2027-01-01')
		dt = DasTime(2026,12,1)
		self.assertEqual(str(nextBlock(dt,'month',1))[:10], '2027-01-01')

	def test_starts(self):
		fLog = _TestLog()
		dSet = {'blocks':['1 day'], 'res':['0.25 s']}
		(sF, n, lS) = blockStarts(fLog, dSet, '2026-09-27T06:00', '2026-09-29T00:00')
		self.assertEqual(sF, 'mday')
		self.assertEqual([str(t)[:10] for t in lS], ['2026-09-27','2026-09-28'])
		# exact boundary on the exclusive end adds no block
		(sF, n, lS) = blockStarts(fLog, dSet, '2026-09-27', '2026-09-28')
		self.assertEqual(len(lS), 1)

	def test_rel_path(self):
		dt = DasTime(2026,9,27)
		self.assertEqual(blockRelPath('mday', dt, 'bin-600s', 'd2s'),
			'2026/09/2026-09-27_bin-600s.d2s')
		self.assertEqual(blockRelPath('month', dt, 'bin-60s', 'd2s'),
			'2026/2026-09_bin-60s.d2s')
		dt = DasTime(2026,9,27,13)
		self.assertEqual(blockRelPath('hour', dt, 'intrinsic', 'd3b'),
			'2026/09/27/2026-09-27T13_intrinsic.d3b')

	def test_template_twin(self):
		self.assertEqual(blockTemplate('mday','bin-600s','d2s'),
			'$Y/$m/$Y-$m-$d_bin-600s.d2s')
		self.assertEqual(blockTemplate('hour','intrinsic','d3b'),
			'$Y/$m/$d/$Y-$m-$dT$H_intrinsic.d3b')


class TestSolver(unittest.TestCase):

	def setUp(self):
		self.fLog = _TestLog()
		self.sTmp = tempfile.mkdtemp(prefix='cache_test_')
		self.dConf = {'CACHE_ROOT': self.sTmp}

	def tearDown(self):
		shutil.rmtree(self.sTmp, ignore_errors=True)

	def _solve(self, dQuery, sConv='das2', dSrc=None):
		dSrc = dSrc if dSrc is not None else _dTestSrc
		dParams = internalParams(self.fLog, dSrc, sConv, dQuery)
		return solve(self.fLog, self.dConf, 'Examples/Spectra',
		             dSrc, _dTestIface, dParams, sConv)

	def test_noparam_catchall(self):
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-30',
		                   'resolution':'600'})
		self.assertTrue(sol.cacheable, sol.reason + '\n' + self.fLog.text())
		self.assertEqual(sol.sNorm, '_noparam')
		self.assertEqual(sol.dRule['policy'], 'evict-by-access')
		# coarsest stored res at or below 600 s is the 60 s monthly set
		self.assertEqual(str(sol.dBlockSet['res'][0]), '60 s')
		self.assertEqual(sol.sResLit, 'bin-60s')
		self.assertEqual(len(sol.lStarts), 1)
		self.assertTrue(sol.blockPath(sol.lStarts[0]).endswith(
			'/data/examples/spectra/time/das2/_noparam/2026/2026-09_bin-60s.d2s'))

	def test_keep_rule_and_daily_set(self):
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-30',
		                   'resolution':'0.3', 'params':'10KHz'})
		self.assertTrue(sol.cacheable, sol.reason)
		self.assertEqual(sol.sNorm, 'o10khz')
		self.assertEqual(sol.dRule['policy'], 'keep')
		self.assertEqual(sol.sResLit, 'bin-0.25s')
		lPaths = [sol.blockPath(t) for t in sol.lStarts]
		self.assertEqual(len(lPaths), 3)
		self.assertTrue(lPaths[0].endswith(
			'/time/das2/o10khz/2026/09/2026-09-27_bin-0.25s.d2s'))

	def test_missing_runs(self):
		sol = self._solve({'start_time':'2026-09-26', 'end_time':'2026-09-30',
		                   'resolution':'0.3', 'params':'10khz'})
		self.assertEqual(len(sol.lStarts), 4)
		# fill the middle block, expect two runs either side of it
		sMid = sol.blockPath(sol.lStarts[1])
		os.makedirs(os.path.dirname(sMid), exist_ok=True)
		with open(sMid, 'w') as f: f.write('x')
		lRuns = sol.missing()
		self.assertEqual(len(lRuns), 2)
		self.assertEqual(str(lRuns[0][0])[:10], '2026-09-26')
		self.assertEqual(str(lRuns[0][1])[:10], '2026-09-27')
		self.assertEqual(str(lRuns[1][0])[:10], '2026-09-28')
		self.assertEqual(str(lRuns[1][1])[:10], '2026-09-30')
		lReqs = sol.missRequests()
		self.assertEqual(len(lReqs), 2)
		self.assertEqual(lReqs[0]['source'], 'examples/spectra')
		self.assertEqual(lReqs[0]['res'], '0.25 s')
		self.assertEqual(lReqs[0]['params'], {'read.opts':'10khz'})
		self.assertEqual(lReqs[0]['convention'], 'flex')

	def test_no_bin_param_needs_intrinsic(self):
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-28'})
		self.assertFalse(sol.cacheable)
		# now declare an intrinsic set and expect it to be chosen
		dSrc = deepcopy(_dTestSrc)
		dSrc['cache']['blockSets'].append(
			{'blocks':['1 hour'], 'res':['intrinsic']})
		sol = self._solve({'start_time':'2026-09-27T00:00',
		                   'end_time':'2026-09-27T03:00'}, dSrc=dSrc)
		self.assertTrue(sol.cacheable, sol.reason)
		self.assertEqual(sol.sResLit, 'intrinsic')
		self.assertEqual(len(sol.lStarts), 3)

	def test_interval_source_refused(self):
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-28',
		                   'interval':'1800'})
		self.assertFalse(sol.cacheable)
		self.assertIn('interval', sol.reason)

	def test_letterless_param_is_loud(self):
		dSrc = deepcopy(_dTestSrc)
		del dSrc['cache']['mnemonics']['read.opts']
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-28',
		                   'resolution':'600', 'params':'10khz'}, dSrc=dSrc)
		self.assertFalse(sol.cacheable)
		self.assertIn('mnemonic', sol.reason)

	def test_das3_lands_in_its_own_subtree(self):
		# No das3 reducer exists, so the das3 pipeline never consumes
		# bin.time.max: only an intrinsic set may serve it, even though
		# the request names a bin size.
		dQuery = {'read.time.min':'2026-09-27T00:00',
		          'read.time.max':'2026-09-27T04:00',
		          'bin.time.max':'600', 'format.version':'3'}
		dSrc = deepcopy(_dTestSrc)
		dSrc['parameters']['defaults']['flex']['format.version'] = '3'
		dParams = internalParams(self.fLog, dSrc, 'flex', dQuery)
		sol = solve(self.fLog, self.dConf, 'examples/spectra',
		            dSrc, _dTestIface, dParams, 'flex')
		self.assertFalse(sol.cacheable)  # no intrinsic set declared yet

		dSrc['cache']['blockSets'].append(
			{'blocks':['1 hour'], 'res':['intrinsic']})
		sol = solve(self.fLog, self.dConf, 'examples/spectra',
		            dSrc, _dTestIface, dParams, 'flex')
		self.assertTrue(sol.cacheable, sol.reason)
		self.assertEqual(sol.sFmt, 'das3')
		self.assertEqual(sol.sResLit, 'intrinsic')
		self.assertTrue(sol.blockPath(sol.lStarts[0]).endswith('.d3b'))
		self.assertIn('/time/das3/', sol.blockPath(sol.lStarts[0]))

	def test_default_removal(self):
		# an explicitly-default format.version must not create a new
		# identity; format.* is excluded, so test with a reader param
		dSrc = deepcopy(_dTestSrc)
		dSrc['parameters']['defaults']['das2']['read.opts'] = '10khz'
		solA = self._solve({'start_time':'2026-09-27','end_time':'2026-09-28',
		                    'resolution':'600', 'params':'10khz'}, dSrc=dSrc)
		self.assertTrue(solA.cacheable, solA.reason)
		self.assertEqual(solA.sNorm, '_noparam')

	def test_path_template(self):
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-28',
		                   'resolution':'0.3', 'params':'10khz'})
		self.assertTrue(sol.pathTemplate().endswith(
			'/time/das2/o10khz/$Y/$m/$Y-$m-$d_bin-0.25s.d2s'))


if __name__ == '__main__':
	unittest.main()
