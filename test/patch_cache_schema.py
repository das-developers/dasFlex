#!/usr/bin/env python3
"""Rewrite draft-era "cache" sections of internal.json files to the current
schema.

TEMPORARY TOOL.  Catalogs imported before November 2026 carry an early draft
of the cache section that the cache solver (dasflex/webutil/cache.py) does
not read.  Importing the DSDF again with dasflex_import produces the current
schema and is the proper fix; this script is for catalogs where the original
DSDF files are not at hand, or a re-import is not wanted yet.

Draft layout (parallel arrays, numbered sets)::

   "cache": {
     "minCoordParams": [["read.time.min"]],
     "maxCoordParams": [["read.time.max"]],
     "blockSets": {
       "1": {"blockSize": ["1 day"], "resolution": ["6 s"],
             "resolutionParams": ["bin.time.max"],
             "fixedParams": {"read.opts": "10khz"}},
       "2": {"blockSize": ["1 day"]}
     }
   }

Current layout (described at the top of src/dasflex/webutil/cache.py;
util/convdsdf.py writes the same thing from a DSDF)::

   "cache": {
     "mnemonics": {"read.opts": "o"},
     "blockSets": [
       {"blocks": ["1 day"], "res": ["6 s"]},
       {"blocks": ["1 day"], "res": ["intrinsic"]}
     ],
     "cacheSets": [
       {"policy": "keep", "exact": true, "match": {"read.opts": "10khz"}},
       {"policy": "keep"}
     ]
   }

What happens to each draft item:

  * blockSize, resolution    -> one blockSets entry; a set with no
                                resolution was a full resolution set and
                                becomes "intrinsic".  Duplicates merge.
  * fixedParams              -> a cacheSets rule admitting exactly those
                                parameter values.  A set without any adds
                                the catch-all rule {"policy": "keep"}.
  * resolutionParams,        -> dropped.  Which query parameter is the range
    minCoordParams,             minimum, maximum and resolution now comes
    maxCoordParams              from the coordinate definitions in flex.json.

Nothing is written unless -w is given.  With -w each changed file is
replaced in one step and the original kept beside it as internal.json.bak.

Standard library only, so it runs with any python 3.6 or later.
"""

import argparse
import json
import os
import sys

from os.path import join as pjoin

# Letters for the parameters that may select a cache set.  Append only: a
# letter is part of the path of every cache block built with it.
g_dLetters = {'read.opts': 'o'}


def stripComments(sText):
	"""Remove // comments from JSON text, leaving string contents alone.

	Server config files may carry C++ style comments, which json.loads()
	refuses.  A // inside a quoted string (every URL has one) is data, so
	the scan has to track whether it is inside a string.

	:returns: (text without comments, True if any were removed)
	"""
	lOut = []
	bInStr = False
	bFound = False
	i = 0
	n = len(sText)
	while i < n:
		c = sText[i]
		if bInStr:
			lOut.append(c)
			if c == '\\' and i + 1 < n:      # escaped character, keep both
				lOut.append(sText[i+1])
				i += 2
				continue
			if c == '"':
				bInStr = False
		elif c == '"':
			bInStr = True
			lOut.append(c)
		elif c == '/' and sText[i:i+2] == '//':
			bFound = True
			while i < n and sText[i] != '\n':
				i += 1
			continue
		else:
			lOut.append(c)
		i += 1
	return (''.join(lOut), bFound)


def isDraft(dCache):
	"""Is this cache section in the draft layout?"""
	if not isinstance(dCache, dict):
		return False
	if ('minCoordParams' in dCache) or ('maxCoordParams' in dCache):
		return True
	return isinstance(dCache.get('blockSets'), dict)


def convert(dCache):
	"""Build a current-schema cache section from a draft one.

	:returns: (new cache dict, list of warning strings)
	:raises ValueError: when the draft holds something with no equivalent
	"""
	lWarn = []

	for sKey in ('minCoordParams', 'maxCoordParams'):
		lVal = dCache.get(sKey)
		if lVal is not None and len(lVal) != 1:
			raise ValueError("%s names %d coordinates, only single "
			                 "coordinate caches can be converted"%(sKey, len(lVal)))

	dOld = dCache.get('blockSets', {})
	if not isinstance(dOld, dict):
		raise ValueError("blockSets is not a keyed object")

	# Draft sets were numbered "1", "2", ...  Keep that order, numerically.
	def _order(sKey):
		try: return (0, int(sKey))
		except ValueError: return (1, sKey)

	lSets = []
	lRules = []
	dMnem = {}
	bCatchAll = False

	for sNum in sorted(dOld, key=_order):
		dSet = dOld[sNum]

		lBlocks = dSet.get('blockSize')
		if (not isinstance(lBlocks, list)) or (len(lBlocks) != 1):
			raise ValueError("blockSets.%s: blockSize must be a one item list"%sNum)

		lRes = dSet.get('resolution')
		if lRes is None:
			lRes = ['intrinsic']
		elif (not isinstance(lRes, list)) or (len(lRes) != 1):
			raise ValueError("blockSets.%s: resolution must be a one item list"%sNum)

		dNew = {'blocks': [str(lBlocks[0])], 'res': [str(lRes[0])]}
		if dNew not in lSets:
			lSets.append(dNew)

		dFixed = dSet.get('fixedParams')
		if dFixed:
			for sParam in dFixed:
				if sParam not in g_dLetters:
					raise ValueError(
						"blockSets.%s: no path letter is assigned for the fixed "
						"parameter '%s', add one to g_dLetters in this script"%(
						sNum, sParam))
				dMnem[sParam] = g_dLetters[sParam]
			dRule = {'policy': 'keep', 'exact': True, 'match': dict(dFixed)}
			if dRule not in lRules:
				lRules.append(dRule)
		else:
			bCatchAll = True

		for sKey in dSet:
			if sKey not in ('blockSize', 'resolution', 'resolutionParams', 'fixedParams'):
				lWarn.append("blockSets.%s.%s is not understood and was dropped"%(sNum, sKey))

	if len(lSets) == 0:
		raise ValueError("no blockSets to convert")

	# The catch-all goes last, rules are tried in order and first match wins
	if bCatchAll or (len(lRules) == 0):
		lRules.append({'policy': 'keep'})

	# Every das2.2 era source takes a reader options string, so its letter
	# is always declared, as the DSDF converter does.
	if 'read.opts' not in dMnem:
		dMnem['read.opts'] = g_dLetters['read.opts']

	for sKey in dCache:
		if sKey not in ('minCoordParams', 'maxCoordParams', 'blockSets'):
			lWarn.append("cache.%s is not understood and was dropped"%sKey)

	return ({'mnemonics': dMnem, 'blockSets': lSets, 'cacheSets': lRules}, lWarn)


def patchFile(sPath, bWrite, bDropComments):
	"""Convert one internal.json.

	:returns: one of 'current', 'nocache', 'patched', 'would-patch', 'skipped'
	"""
	with open(sPath, 'r', encoding='utf-8') as fIn:
		sText = fIn.read()

	(sPlain, bComments) = stripComments(sText)
	try:
		dSrc = json.loads(sPlain)
	except ValueError as e:
		print("SKIP   %s: not parseable as JSON (%s)"%(sPath, e))
		return 'skipped'

	if 'cache' not in dSrc:
		return 'nocache'
	if not isDraft(dSrc['cache']):
		return 'current'

	try:
		(dNew, lWarn) = convert(dSrc['cache'])
	except ValueError as e:
		print("SKIP   %s: %s"%(sPath, e))
		return 'skipped'

	for sWarn in lWarn:
		print("NOTE   %s: %s"%(sPath, sWarn))

	# Rewriting through the json module can't carry comments across
	if bComments and (not bDropComments):
		print("SKIP   %s: has // comments which a rewrite would lose, "
		      "use --drop-comments to convert anyway"%sPath)
		return 'skipped'

	sSummary = "%d blockSets, %d cacheSets"%(
		len(dNew['blockSets']), len(dNew['cacheSets']))

	if not bWrite:
		print("WOULD  %s: %s"%(sPath, sSummary))
		return 'would-patch'

	dSrc['cache'] = dNew

	# Same formatting dasflex_import uses.  Write beside the target and
	# rename over it, so a reader never sees half a file; the server may be
	# answering requests from this catalog right now.
	sTmp = "%s.%d.tmp"%(sPath, os.getpid())
	with open(sTmp, 'w', encoding='utf-8') as fOut:
		fOut.write(json.dumps(dSrc, indent="  "))
		fOut.write("\n")

	sBak = sPath + '.bak'
	if not os.path.exists(sBak):        # never clobber the first backup
		os.link(sPath, sBak)
	os.replace(sTmp, sPath)

	print("PATCH  %s: %s"%(sPath, sSummary))
	return 'patched'


def main():
	psr = argparse.ArgumentParser(
		description="Convert draft-era cache sections in internal.json files "
		"to the current schema.  Reports only, unless -w is given.",
		epilog="Example:  %(prog)s /var/www/dasflex/catalog/root")
	psr.add_argument('paths', nargs='+', metavar='FILE_OR_DIR',
		help="internal.json files, or directories to search for them")
	psr.add_argument('-w', '--write', action='store_true',
		help="change the files; originals are kept as internal.json.bak")
	psr.add_argument('--drop-comments', action='store_true',
		help="also convert files holding // comments (the comments are lost)")
	opts = psr.parse_args()

	lFiles = []
	for sPath in opts.paths:
		if os.path.isdir(sPath):
			for (sDir, lDirs, lNames) in os.walk(sPath, followlinks=True):
				lDirs.sort()
				if 'internal.json' in lNames:
					lFiles.append(pjoin(sDir, 'internal.json'))
		elif os.path.isfile(sPath):
			lFiles.append(sPath)
		else:
			sys.stderr.write("ERROR: %s does not exist\n"%sPath)
			return 13

	dCount = {}
	for sFile in lFiles:
		sRet = patchFile(sFile, opts.write, opts.drop_comments)
		dCount[sRet] = dCount.get(sRet, 0) + 1

	print("\n%d internal.json files: %d without a cache section, %d already "
	      "current, %d %s, %d skipped"%(
		len(lFiles), dCount.get('nocache', 0), dCount.get('current', 0),
		dCount.get('patched', 0) + dCount.get('would-patch', 0),
		"converted" if opts.write else "to convert (run again with -w)",
		dCount.get('skipped', 0)))

	return 0 if dCount.get('skipped', 0) == 0 else 3


if __name__ == '__main__':
	sys.exit(main())
