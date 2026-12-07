"""The cache solver: where a query's cache blocks are, and which are missing.

A data source may keep its output on disk, cut into blocks of time, at full
resolution and at reduced ones.  This module answers one question, for the
web server and for the work daemon alike: given a data source and a query,
which block files hold the answer?

It does not read data, run readers or talk to the work queue.  It reads the
source's definition, does arithmetic on times and names, and looks whether
files exist.

The rules, and the reasons for them
-----------------------------------

What is cached.  A query is answered by a pipeline of programs: a reader,
maybe an averager, maybe a converter to text, CSV or CDF.  The cache keeps
the output of the last stage that writes a binary das stream, normally the
reader or the averager.  Converters after that point run on every query,
on top of the cache.  So one set of blocks serves a query whether it wants
the stream as binary, text, CSV or CDF.

Which queries share blocks.  Two queries may use the same blocks only if
the cached stages would be run with exactly the same command lines for
both.  Every parameter those stages look at, apart from the time range and
the resolution, therefore becomes part of the directory name (the
"norm_params" part below).  Each such parameter needs a one letter
"mnemonic" in the source's cache settings to be written there.  A query
using a parameter that has none is not cached at all: quietly ignoring it
would hand one query's data to another.

No averaging of averages.  Blocks are sent as they are.  A query asking
for bins of at most N seconds is given the coarsest stored level that is
not coarser than N; getting finer data than asked for is allowed by the
das protocol.  Averaging a stored level down further is not done, because
without the count of points behind each stored average the result would be
biased.  A query with no resolution at all can only use full resolution
("intrinsic") blocks.

All or nothing.  If one block a query needs is missing, the whole query is
answered by the reader.  Cached and live data are never spliced together.

The directory tree
------------------

  CACHE_ROOT/data/<source id>/<coordinate>/<das2|das3>/<norm_params>/
     <year>/<month>/.../<block start>_<resolution>.<d2s|d3b>

for example

  .../data/examples/chirp/time/das3/_noparam/2026/01/2026-01-01_bin-60s.d3b
  .../data/cassini/rpws/hires_midfreq_spectra/time/das2/o10khz/2014/2014-06_bin-600s.d2s

The directories go down to one step above the block size, and the file
name holds the block's start time and resolution.  All the levels with one
block size sit side by side in one directory.

THE TREE IS FROZEN.  Files written under these rules stay on disk for
years.  If the way a name is made from its inputs were changed, the server
would look for existing blocks under the new name, miss them, and build
everything again, or worse, find an old file under a name that now means
something else.  So the tables and functions below that make names may
have new cases ADDED, but what they give for an input they already accept
must not change.  Comments below say "name-making" where this applies.

What is not done yet.  The request format, the settings and the tree all
allow for coordinates other than time (spacecraft clock, position) and for
several coordinates at once.  The code only handles a single time
coordinate and says "not implemented" for the rest.

Settings read from a source's internal.json::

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

A "blockSet" is one cache level: a block size and a resolution.  (The older
das2 server called these cache levels, and DSDF files still do.)  The
"cacheSets" list says which parameter combinations may be cached at all;
it exists so that a client can not fill the disk by asking for every
combination there is.

Which coordinates a source has, and the span each is valid over, is read
from the public half of the source definition, flex.json, under
interface.coords.  The keys that carry a coordinate's range and resolution
are not read from anywhere, their names are fixed (dasflex/keys.py).

This module works in data source keys only.  The parameter names of a web
query are turned into keys by the web handler before anything here runs.
"""

import os
import re
import shlex

from os.path import join as pjoin

from das3.dastime import DasTime

from . import errors as E
from .. import duration
from .. import keys as K


# ########################################################################## #
# Small vocabulary tables.
#
# All of these are name-making (see "THE TREE IS FROZEN" above): what they
# give ends up in the names of files on disk.  Entries may be ADDED, the
# result for an entry that exists must not change.

# Durations ("60 s", "0.25s") are read by the shared duration module.  The
# old names are kept here because resolutions are this module's business
# and the rest of the file reads better with them.
_dDurSec = duration.UNIT_SEC
parseDur = duration.parse
durToSec = duration.toSec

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

# File extension by das major version.  Written here on purpose and not
# taken from mime.json: the extension is part of every block's name, and it
# must not change because someone edited a config file.
_dFmtExt = {'das2':'d2s', 'das3':'d3b'}

# Win32 device names: a path component with one of these as its stem is
# un-creatable on windows volumes, so the first character gets encoded.
_sDevices = set(
	['con','prn','aux','nul'] +
	['com%d'%i for i in range(1,10)] + ['lpt%d'%i for i in range(1,10)]
)

# Characters that are percent-encoded when a parameter value is written into
# a directory name.  The separators this module gives meaning to ('_' '+'
# '%'), path and selector characters, and the set Windows reserves.  Space is included: it is only forbidden trailing
# on win32, but an embedded space in a path component is a lifelong
# quoting hazard for admin shell work on the cache tree.
_sEncChars = set('_+%/\\<>:"|?* \'')


# ########################################################################## #
# Duration and block-size parsing

def parseBlock(sVal):
	"""Split a block size like '1 day' into (count, canonical field name).

	A block is N whole units of one field of the coordinate: 1 day, 1 hour.
	Whole units so that block edges fall on round values of that field,
	which is what lets a block's start time serve as its file name.  A
	resolution has no such limit, "0.25 s" is fine.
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
	Name-making: do not change what an accepted input gives.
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
# Writing parameter values into directory names
#
# A value comes from a client and ends up as part of a path on the server's
# disk.  The encoding below is what keeps "../../etc" a harmless directory
# name; it is a security measure first and a naming convention second.

def encToken(sTok):
	"""Encode one leaf value token for use inside a path component.

	Folds to lower case (so that 10KHz and 10khz share one set of
	blocks, as nearly all readers take them to mean), percent-encodes the separator,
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


def safeIdComponent(sComp):
	"""Verify one directory of a source's local id may name a cache dir.

	These are used verbatim, never encoded: an encoded id would put two
	spellings of one source on disk.  '_', '+' and '%' are legal here.
	They are separators only inside the norm_params component, which is
	built by encodeLeaf(), and real source names are full of underscores
	(cassini/rpws/hires_midfreq_spectra).

	:raises: ServerError for a name that is unsafe as a directory or is
	   not plain ascii.  Names on disk stay ascii so that they read the
	   same whatever locale an admin's shell is in.
	"""
	if sComp.startswith('.'):
		raise E.ServerError(
			"Source local id component '%s' starts with a dot"%sComp)
	for c in sComp:
		if ord(c) > 0x7e:
			raise E.ServerError(
				"Source local id component '%s' is not plain ascii, "
				"refusing to cache under it"%sComp)
	return safeComponent(sComp)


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
# The coordinates of a source and the keys that carry them

def coordRoles(fLog, dIface):
	"""List the coordinates a source can be read along, in declared order,
	with the keys that carry the range and resolution of each.

	Which coordinates there are comes from flex.json, interface.coords.
	The key names do not: they are fixed, see dasflex/keys.py, and must
	not be taken from a file here.  flex.json does name a query parameter
	for each role, but that is what a web client calls it.  A build
	request from the work queue never saw a web client, and has to arrive
	at the same keys as a query did.

	:param dIface: the parsed flex.json dictionary.
	:returns: a list of dictionaries, one per coordinate, each with the
	   members: name, min, max, res (key names, res is None for a source
	   with no settable resolution) and resUnits (units of the res key's
	   value, may be None).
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
					dCoord[sRole] = K.coordKey(sName, sRole)
					if dSet['param'] != dCoord[sRole]:
						fLog.write("   INFO: flex.json has '%s' for the %s of "
							"'%s', the cache goes by the key '%s'"%(
							dSet['param'], sRole, sName, dCoord[sRole]))
		if 'res' in dProps and isinstance(dProps['res'], dict):
			dCoord['resUnits'] = dProps['res'].get('units')
		if dCoord['min'] or dCoord['max']:
			lCoords.append(dCoord)
		else:
			fLog.write("   INFO: Coordinate '%s' has no settable range, "
			           "not a cache lookup axis"%sName)
	return lCoords


# ########################################################################## #
# Where the cached part of a pipeline ends

def boundaryIndex(fLog, lCmds):
	"""Find the index of the last pipeline stage the cache replaces.

	That is the last stage declaring das output that is not the text
	variant.  Stage 0 (the reader) is assumed das binary no matter what
	it declares.  The das programs read text streams as readily as binary
	ones, so a reader that writes text still works, its blocks are just
	bigger than they need to be.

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
	rule is about the command lines actually run (see "Which queries
	share blocks" at the top).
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
# A query's place among the cached parameter combinations ("identity")

def _isInterval(sKey):
	"""True for the interval key of any coordinate (read.time.inter)."""
	t = K.coordRole(sKey)
	return (t is not None) and (t[1] == 'inter')


def identity(fLog, dCache, lReplaced, dParams, lCoords):
	"""Compute the cache identity leaves and the norm_params string.

	A key counts with the value it has, whether the client typed it or a
	default filled it in.  Defaults belong to query conventions and are
	applied before this module is reached, so "left out" and "given with
	the default value" arrive here looking the same and share blocks.

	:param dCache: the internal.json "cache" dictionary.
	:param lReplaced: the pipeline stages the cache would replace.
	:param dParams: the keys of the request, defaults already filled in.
	:param lCoords: coordinate roles from coordRoles().
	:returns: (sNorm, dLeaves) where dLeaves maps leaf name to a dict
	   with 'ltr', 'raw' and 'enc' members.  On an identity-bearing
	   parameter with no declared mnemonic returns (None, None) after
	   logging; the request is not cacheable, never silently truncated.
	"""
	dMnems = dCache.get('mnemonics', {})
	checkMnemonics(dMnems)

	# Keys that are coordinates, not identity: range, resolution and
	# interval.
	setExclude = set()
	for dCoord in lCoords:
		for sRole in ('min','max','res'):
			if dCoord[sRole]:
				setExclude.add(dCoord[sRole])

	dLeaves = {}
	for sName in sorted(paramsInStages(lReplaced)):
		if sName in setExclude:          continue
		if sName.startswith('format.'):  continue  # the fmt dir covers these
		if _isInterval(sName):           continue  # interval gate ran already
		if sName not in dParams:         continue

		value = dParams[sName]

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
# Choosing the cache level: the coarsest one that is not coarser than asked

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
	"""Choose the cache level (blockSet) for a query.

	Among the levels whose resolution is not coarser than the bin size
	asked for, take the coarsest.  A query that names no bin size can only
	use a full resolution ("intrinsic") level; that is worth having for a
	reader that is slow whatever the resolution.  Only a single time
	coordinate is handled so far.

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
	"""Find the cache level a build request's "res" member names.

	Requests name a level by its resolution, "60 s", not by its position
	in the blockSets list.  A position would silently come to mean another
	level when someone inserts a line in the source's settings.
	"""
	if len(lCoords) != 1:
		raise E.TodoError("Multi-coordinate caching is not implemented")
	for dSet in lSets:
		if sameRes(str(dSet['res'][0]), sRes):
			return dSet
	fLog.write("   CACHE: no blockSet has resolution '%s'"%sRes)
	return None


# ########################################################################## #
# Block boundaries: which blocks cover a time range

def snapTime(dt, sField, n):
	"""Snap a time down to the containing block boundary.

	blockSize is N units of a named field: the field value is lowered to
	the nearest multiple of N (counted from the field's base, since month
	and day-of-month start at 1) and every finer field drops to its base.

	:param dt: a das3.DasTime.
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
# Where blocks may exist at all
#
# A source's time coordinate can carry a "validRange" in flex.json, the span
# over which the source has data: a mission's start and end, or a start and
# the word "now".  The cache keeps inside it, and in any case does not go
# past the present moment.  Without this rule a query for the year 2900, or
# for a time before launch, makes the work daemon run the reader once for
# each block of nothing, and a crawler that walks time ranges fills the
# disk with empty files.
#
# The rule is for the cache alone.  A query outside the range still gets
# its answer from the reader, which is the one that knows what it has.

def _validEnd(fLog, sEnd, dtNow):
	"""One end of a validRange as a DasTime, or None if it can not be read.

	Catalog files are also written by tools other than the DSDF importer, so
	the spellings found in the wild are accepted here: any time DasTime
	reads (day of year included), the word "now", and a trailing "UTC",
	which is a das2 units string and says nothing new.
	"""
	s = str(sEnd).strip()
	if s.lower().endswith('utc'):
		s = s[:-3].strip()
	if s.lower() == 'now':
		return dtNow
	try:
		return DasTime(s)
	except (ValueError, TypeError):
		fLog.write("   WARNING: validRange end '%s' can not be read as a "
		           "time, ignored"%sEnd)
		return None


def validWindow(fLog, dIface, sCoord, dtNow=None):
	"""The span of a time coordinate inside which cache blocks may exist.

	:param dIface: the parsed flex.json dictionary.
	:param dtNow: the present moment, given by tests only.
	:returns: (dtLo, dtHi).  dtLo is None when there is no lower limit.
	   dtHi is always a time and not later than now, whatever the catalog
	   says: data from the future does not exist yet.  (Predicted ephemeris
	   is the one exception, it comes from a model and is not cached.)
	"""
	if dtNow is None:
		dtNow = DasTime.now()
	(dtLo, dtHi) = (None, dtNow)

	dCoord = dIface.get('interface',{}).get('coords',{}).get(sCoord,{})
	lRng = dCoord.get('validRange')
	if isinstance(lRng, (list, tuple)) and len(lRng) > 1:
		dtLo = _validEnd(fLog, lRng[0], dtNow)
		dtEnd = _validEnd(fLog, lRng[1], dtNow)
		if (dtEnd is not None) and (dtEnd < dtNow):
			dtHi = dtEnd
	return (dtLo, dtHi)


# ########################################################################## #
# Block file names (name-making, see "THE TREE IS FROZEN" at the top)
#
# Directories go down to ONE STEP ABOVE the block size, and the file name
# holds the block's start time, to the precision of the block size, and the
# resolution.  Each table has a twin written with $Y, $m ... in place of the
# numbers.  That one makes the path template handed to the cache reader,
# das3_cache_rdr, which is told nothing else about the tree: it gets a
# template and a time range and finds the files.  The two tables of a pair
# have to be changed together.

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
	"""Everything the web server or the work daemon needs to know about
	where one request's cache blocks are.  Produced by solve(); treat the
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
		self.dBuild    = {}        # keys a build request must carry
		self.lStarts   = []        # block start DasTimes for the request
		self.nOutside  = 0         # blocks left out, see validWindow()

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
		"""Requests for the work queue that would build the missing blocks,
		one for each unbroken run of them.

		Each carries the keys that shape the cached stages, with their
		values written out (self.dBuild, see solve()), and names no preset.
		The daemon then arrives at the same pipeline and the same cache
		directory as this request did, with nothing left for it to fill in.
		A key left for the daemon to default could get another value there,
		and it would build perfectly good blocks somewhere this request
		will never look.
		"""
		lReqs = []
		sCoord = self.lCoords[0]['name']
		for (dtBeg, dtEnd) in self.missing():
			dReq = {
				'type': 'cache',
				'source': self.sSource,
				'ranges': { sCoord: [str(dtBeg)[:19], str(dtEnd)[:19]] },
				'res': str(self.dBlockSet['res'][0]),
				'keys': dict(self.dBuild),
			}
			if sIfOlderThan:
				dReq['ifOlderThan'] = sIfOlderThan
			lReqs.append(dReq)
		return lReqs


# ########################################################################## #
# Reading a request back out of the cache

def readPipeline(fLog, dConf, sol, dParams):
	"""The shell command that answers a request from cache blocks.

	It replaces the stages whose output is kept in the cache (the reader,
	and the averager for a reduced level) with one run of the cache reader.
	The stages after those, a converter to text or CSV for example, are
	added unchanged.

	Only call this when sol.missing() is empty.  The cache reader joins
	the block files it finds and can not tell that one is absent.

	:param sol: a solution from solve() with .cacheable True
	:param dParams: the same parameters given to solve()
	:returns: the command line as text
	"""
	from . import command  # see solve()

	sRdr = dConf.get('DAS_CACHE_RDR', 'das3_cache_rdr')
	lCmd = [sRdr]

	# Times are passed in one fixed form whatever the client typed, a
	# comma inside one would split the range in the wrong place.
	sBeg = str(DasTime(sol.lRanges[0][1]))
	sEnd = str(DasTime(sol.lRanges[0][2]))

	sRes = str(sol.dBlockSet['res'][0]).strip()
	bBinned = (sRes.lower() != 'intrinsic')
	if bBinned:
		rRes = durToSec(sRes)
		# Two bins more on each side.  A client drawing lines between
		# averages needs a point beyond each edge of its plot, or the line
		# stops short of the edge.  Sparse data is the case that shows it.
		# The neighbor blocks this reaches into are not checked for, if
		# one is absent the reply just has no extra points on that side.
		lCmd += ['-w', '%g'%(2*rRes)]

	# What the old das2 server wrote into the header of a reply that came
	# from its cache.  Clients use it to tell what they were sent, since
	# the resolution can be finer than the one they asked for.
	lCmd += ['-p', 'datetimeRange:xCacheRange=%s,%s'%(sBeg, sEnd)]
	if bBinned:
		lCmd += ['-p', 'real:xCacheResolution=%gs'%rRes]

	if sol.sFmt == 'das2':
		# das2 readers commonly put the time range they were ASKED for in
		# the stream header as xRange, and clients use it as the range of
		# the plot.  A block holds its own range there, and the cache
		# reader keeps the first block's header, so without this a reply
		# covering a month would say it covers its first day.
		lCmd += ['-p', 'datetimeRange:xRange=%s,%s'%(sBeg, sEnd)]

	lCmd.append(sol.pathTemplate())
	lCmd.append('time:%s,%s'%(sBeg, sEnd))

	# Quoted for the shell: the path template is full of '$' signs, and the
	# pieces of it that come from query parameters are not ours to trust.
	lStages = [' '.join(shlex.quote(s) for s in lCmd)]

	sAfter = command.pipeline(fLog, sol.lCmds[sol.iBound+1:], dParams)
	if len(sAfter) > 0:
		lStages.append(sAfter)
	return ' | '.join(lStages)


# ########################################################################## #
# The solver

def solve(fLog, dConf, sLocalId, dSrc, dIface, dParams, dtNow=None):
	"""Solve one request against a source's cache configuration.

	:param dConf: the dasflex.conf dictionary (CACHE_ROOT is read).
	:param sLocalId: the source's catalog local id, e.g. 'examples/spectra'.
	:param dSrc: the parsed internal.json dictionary.
	:param dIface: the parsed flex.json dictionary.
	:param dParams: the keys of the request, by their internal names and
	   with defaults filled in.  The web handler has translated a query's
	   parameters into these, the work daemon has them from the request.
	:param dtNow: the present moment as a DasTime, given by tests only.
	:returns: a CacheSolution.  Check .cacheable; when False the request
	   is served live and .reason says why in one line.  A cacheable
	   solution can still have an empty .lStarts: the request then lies
	   wholly outside the span where blocks may exist, there is nothing
	   to read from the cache and nothing to build.  Configuration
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
		if _isInterval(sKey):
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

	# What a request to BUILD these blocks has to say, so that the work
	# daemon realizes the same cached stages.  That is every parameter one
	# of those stages looks at, with the value the stage actually saw.  A
	# later stage can set parameters for the ones before it: a query for
	# CSV carries format.type=csv, but the CSV converter tells the reader
	# format.type=das, and it is the reader that is being cached.  The
	# coordinate range and resolution are left out, the daemon sets those
	# block by block.
	dSeen = dict(dParams)
	for dCmd in reversed(sol.lCmds):      # the order command.triggered() uses
		for dSet in dCmd.get('set', []):
			if 'key' in dSet:
				dSeen[dSet['key']] = dSet.get('value', True)
	setCoordParams = set()
	for dCoord in sol.lCoords:
		for sRole in ('min', 'max', 'res'):
			if dCoord[sRole]: setCoordParams.add(dCoord[sRole])
	for sName in paramsInStages(sol.lCmds[:sol.iBound+1]):
		if (sName in dSeen) and (sName not in setCoordParams):
			sol.dBuild[sName] = dSeen[sName]

	(sol.sNorm, sol.dLeaves) = identity(
		fLog, dCache, sol.lCmds[:sol.iBound+1], dParams, sol.lCoords)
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

	# Put the directory for this query's blocks together.  Every part is
	# checked once more on the way: this is where text that came from a
	# client becomes a path on disk.
	sSect = safeComponent('_'.join(c['name'] for c in sol.lCoords))
	lIdComps = [s for s in sol.sSource.split('/') if len(s) > 0]
	for sComp in lIdComps:
		safeIdComponent(sComp)
	sol.sSetDir = pjoin(
		dConf['CACHE_ROOT'], 'data', *(lIdComps + [
		sSect, safeComponent(sol.sFmt), sol.sNorm]))

	try:
		(sol.sField, sol.nBlock, sol.lStarts) = blockStarts(
			fLog, sol.dBlockSet, sol.lRanges[0][1], sol.lRanges[0][2])
	except ValueError as e:
		raise E.QueryError(str(e))    # a time that can not be read

	# Keep only the blocks that touch the span where the source can have
	# data.  The ones dropped here are not needed for a cache hit and are
	# not built, by a query or by a request pushed by hand: the work daemon
	# comes through this same function.  A block that holds the present
	# moment is kept and built like any other.
	(dtLo, dtHi) = validWindow(fLog, dIface, sol.lCoords[0]['name'], dtNow)
	lAll = sol.lStarts
	sol.lStarts = [
		dt for dt in lAll if (dt < dtHi) and (
			(dtLo is None) or (nextBlock(dt, sol.sField, sol.nBlock) > dtLo))
	]
	sol.nOutside = len(lAll) - len(sol.lStarts)

	# The cache reader (das3_cache_rdr) takes each block file to cover ONE
	# unit of the smallest time field in its name: one day, one hour.  A
	# "6 hour" block would be read as if it ended after its first hour, and
	# five hours of data would go missing from the reply without any error.
	# So such a cache level is not used at all until the reader learns
	# multiples.  The block arithmetic in this module already handles them.
	if sol.nBlock != 1:
		return _no("cache blocks of %d %ss are not supported yet, use blocks "
		           "of one year, month, day, hour, minute or second"%(
		           sol.nBlock, sol.sField))

	sol.cacheable = True
	sol.reason = ''
	fLog.write("   CACHE: set dir %s, %d block(s) span the request"%(
		sol.sSetDir, len(sol.lStarts)))
	if sol.nOutside > 0:
		fLog.write("   CACHE: %d more block(s) are outside the valid range "
		           "of the source, or after now, and are left out"%sol.nOutside)
	return sol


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


def _asHandler(dSrc, sConv, dQuery):
	"""Turn a web query into keys the way the data handler does
	(handlers/d3data.py, handleReq): the convention's defaults first, then
	the query with its parameter names translated."""
	dSect = dSrc.get('parameters', {})
	dParams = dict(dSect.get('defaults', {}).get(sConv, {}))
	dXlate = dSect.get('translate', {}).get(sConv, {})
	for sKey in dQuery:
		if sKey in dXlate:
			if dXlate[sKey]:  # some items map away to nothing
				dParams[dXlate[sKey]] = dQuery[sKey]
		else:
			dParams[sKey] = dQuery[sKey]
	return dParams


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

	def test_id_component(self):
		# Underscores are everywhere in real source names
		self.assertEqual(safeIdComponent('hires_midfreq_spectra'), 'hires_midfreq_spectra')
		self.assertEqual(safeIdComponent('specanalyzer-4s-efield'), 'specanalyzer-4s-efield')
		self.assertEqual(safeIdComponent('l2+l3'), 'l2+l3')
		for sBad in ('.hidden', '..', 'a/b', 'con', 'trail.', 'caf\u00e9', 'a:b'):
			self.assertRaises(E.ServerError, safeIdComponent, sBad)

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

	def _solve(self, dQuery, sConv='das2', dSrc=None, lValid=None, sNow=None):
		dSrc = dSrc if dSrc is not None else _dTestSrc
		dParams = _asHandler(dSrc, sConv, dQuery)
		dIface = _dTestIface
		if lValid is not None:
			dIface = deepcopy(_dTestIface)
			dIface['interface']['coords']['time']['validRange'] = lValid
		return solve(self.fLog, self.dConf, 'Examples/Spectra',
		             dSrc, dIface, dParams,
		             DasTime(sNow) if sNow else None)

	# Four daily blocks, 26 to 29 September, for the valid range tests
	_dFourDays = {'start_time':'2026-09-26', 'end_time':'2026-09-30',
	              'resolution':'0.3', 'params':'10khz'}

	def _days(self, sol):
		return [str(dt)[8:10] for dt in sol.lStarts]

	def test_valid_range_limits_the_blocks(self):
		# The first block ends before the range begins and the last one
		# starts where it ends.  The trailing UTC is a das2 units string.
		sol = self._solve(self._dFourDays, sNow='2026-12-01',
			lValid=['2026-09-27T06:00', '2026-09-29 UTC'])
		self.assertTrue(sol.cacheable)
		self.assertEqual(self._days(sol), ['27', '28'])
		self.assertEqual(sol.nOutside, 2)
		lReqs = sol.missRequests()
		self.assertEqual(len(lReqs), 1)
		self.assertEqual(lReqs[0]['ranges']['time'],
			['2026-09-27T00:00:00', '2026-09-29T00:00:00'])

	def test_no_blocks_after_now(self):
		# No valid range at all: now is the limit, and the block that
		# holds now is built like the others
		sol = self._solve(self._dFourDays, sNow='2026-09-28T12:00')
		self.assertEqual(self._days(sol), ['26', '27', '28'])
		# a valid range that runs on into the future changes nothing
		sol = self._solve(self._dFourDays, sNow='2026-09-28T12:00',
			lValid=['2026-01-01', '2030-01-01'])
		self.assertEqual(self._days(sol), ['26', '27', '28'])

	def test_valid_range_spellings(self):
		# day of year (2026-270 is 27 September) and the word now
		sol = self._solve(self._dFourDays, sNow='2026-09-29T00:00:01',
			lValid=['2026-270', 'now'])
		self.assertEqual(self._days(sol), ['27', '28', '29'])
		# ends that can not be read are passed over with a warning, they
		# do not cost the source its cache
		sol = self._solve(self._dFourDays, sNow='2026-12-01',
			lValid=['whenever', 'forever'])
		self.assertEqual(self._days(sol), ['26', '27', '28', '29'])
		self.assertIn("'forever' can not be read", self.fLog.text())

	def test_wholly_outside_needs_nothing(self):
		sol = self._solve({'start_time':'2900-01-01', 'end_time':'2900-01-03',
		                   'resolution':'0.3', 'params':'10khz'})
		self.assertTrue(sol.cacheable)
		self.assertEqual(sol.lStarts, [])
		self.assertEqual(sol.nOutside, 2)
		self.assertEqual(sol.missing(), [])
		self.assertEqual(sol.missRequests(), [])
		# before the mission, same thing
		sol = self._solve(self._dFourDays, lValid=['2027-01-01', 'now'])
		self.assertEqual(sol.lStarts, [])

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
		# everything the cached stages look at, written out, with nothing
		# left for the daemon to fill in
		self.assertEqual(lReqs[0]['keys'], {'read.opts':'10khz',
			'format.type':'das', 'format.version':'2'})
		self.assertNotIn('preset', lReqs[0])
		self.assertNotIn('convention', lReqs[0])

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
		dParams = _asHandler(dSrc, 'flex', dQuery)
		sol = solve(self.fLog, self.dConf, 'examples/spectra',
		            dSrc, _dTestIface, dParams)
		self.assertFalse(sol.cacheable)  # no intrinsic set declared yet

		dSrc['cache']['blockSets'].append(
			{'blocks':['1 hour'], 'res':['intrinsic']})
		sol = solve(self.fLog, self.dConf, 'examples/spectra',
		            dSrc, _dTestIface, dParams)
		self.assertTrue(sol.cacheable, sol.reason)
		self.assertEqual(sol.sFmt, 'das3')
		self.assertEqual(sol.sResLit, 'intrinsic')
		self.assertTrue(sol.blockPath(sol.lStarts[0]).endswith('.d3b'))
		self.assertIn('/time/das3/', sol.blockPath(sol.lStarts[0]))

	def test_default_and_typed_share_blocks(self):
		# A key left out and filled in by a default, and the same value
		# typed by the client, are one cache set
		dSrc = deepcopy(_dTestSrc)
		dSrc['parameters']['defaults']['das2']['read.opts'] = '10khz'
		solA = self._solve({'start_time':'2026-09-27','end_time':'2026-09-28',
		                    'resolution':'600', 'params':'10khz'}, dSrc=dSrc)
		solB = self._solve({'start_time':'2026-09-27','end_time':'2026-09-28',
		                    'resolution':'600'}, dSrc=dSrc)
		self.assertTrue(solA.cacheable, solA.reason)
		self.assertEqual(solA.sNorm, 'o10khz')
		self.assertEqual(solA.sSetDir, solB.sSetDir)

	def test_keys_are_fixed_not_read_from_flex_json(self):
		# What flex.json calls the query parameters is a web matter.  The
		# range still comes from the fixed keys.
		dIface = deepcopy(_dTestIface)
		dProps = dIface['interface']['coords']['time']['props']
		dProps['min']['set']['param'] = 'begin'
		dProps['max']['set']['param'] = 'end'
		lCoords = coordRoles(self.fLog, dIface)
		self.assertEqual(
			(lCoords[0]['min'], lCoords[0]['max'], lCoords[0]['res']),
			('read.time.min', 'read.time.max', 'bin.time.max'))

	def test_path_template(self):
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-28',
		                   'resolution':'0.3', 'params':'10khz'})
		self.assertTrue(sol.pathTemplate().endswith(
			'/time/das2/o10khz/$Y/$m/$Y-$m-$d_bin-0.25s.d2s'))

	def test_read_pipeline(self):
		dQuery = {'start_time':'2026-09-27', 'end_time':'2026-09-28',
		          'resolution':'0.3', 'params':'10khz'}
		dParams = _asHandler(_dTestSrc, 'das2', dQuery)
		sol = self._solve(dQuery)
		self.assertTrue(sol.cacheable, sol.reason)
		sCmd = readPipeline(self.fLog, self.dConf, sol, dParams)
		lArgs = shlex.split(sCmd.split(' | ')[0])
		self.assertEqual(lArgs[0], 'das3_cache_rdr')
		# two bins of 0.25 s on each side
		self.assertEqual(lArgs[lArgs.index('-w') + 1], '0.5')
		self.assertIn('real:xCacheResolution=0.25s', lArgs)
		# das2 clients take the plot range from xRange
		self.assertTrue(any(a.startswith('datetimeRange:xRange=2026-09-27T')
		                    for a in lArgs))
		# the '$' signs reach the program, the shell does not get at them
		self.assertEqual(lArgs[-2], sol.pathTemplate())
		self.assertTrue(lArgs[-1].startswith('time:2026-09-27T00:00:00'))
		self.assertIn(',2026-09-28T00:00:00', lArgs[-1])

	def test_multi_unit_blocks_refused(self):
		# The cache reader takes a block to be ONE unit of its time field
		dSrc = json.loads(json.dumps(_dTestSrc))
		for dSet in dSrc['cache']['blockSets']:
			dSet['blocks'] = ['6 hour']
		sol = self._solve({'start_time':'2026-09-27', 'end_time':'2026-09-28',
		                   'resolution':'0.3', 'params':'10khz'}, dSrc=dSrc)
		self.assertFalse(sol.cacheable)
		self.assertIn('not supported', sol.reason)

	def test_unreadable_time_is_the_clients_error(self):
		self.assertRaises(E.QueryError, self._solve,
			{'start_time':'garbage', 'end_time':'2026-09-28',
			 'resolution':'0.3', 'params':'10khz'})


if __name__ == '__main__':
	unittest.main()
