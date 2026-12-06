"""Reading dasflex.conf, the one file every dasFlex program starts from.

The format is KEY = VALUE lines.  '#' starts a comment, blank lines are
skipped, and a value may be wrapped in single or double quotes.

This module imports only the error types, so the web server, the catalog
tools, the queue client and the work daemon can all read the file the same
way without loading each other's code.
"""

import json
import os
import tempfile

from . import errors as E


def _cutComment(sLine):
	"""Drop a trailing comment, but not a '#' inside quotes.

	Values such as  CONTACT_EMAIL = "someone&#64;place&#46;edu"  hold the
	comment character, and the example config recommends writing addresses
	that way.  Cutting at the first '#' regardless turned that one into
	"someone&".
	"""
	cQuote = None
	for (i, c) in enumerate(sLine):
		if cQuote is not None:
			if c == cQuote: cQuote = None
		elif c in ('"', "'"):
			cQuote = c
		elif c == '#':
			return sLine[:i]
	return sLine


def parseLines(fIn, sName=None):
	"""Turn KEY = VALUE lines into a dictionary.

	:param fIn: anything that yields text lines, an open file for example.
	:param sName: what to call the input in an error message.
	:raises ValueError: naming the line that is not KEY = VALUE.
	"""
	if sName is None:
		sName = getattr(fIn, 'name', 'configuration')

	dConf = {}
	nLine = 0
	for sLine in fIn:
		nLine += 1
		sLine = _cutComment(sLine).strip()
		if len(sLine) == 0:
			continue

		iEquals = sLine.find('=')
		if iEquals < 1 or iEquals > len(sLine) - 2:
			raise ValueError("Error in %s line %d"%(sName, nLine))

		sKey = sLine[:iEquals].strip()
		sVal = sLine[iEquals + 1:].strip(' \t\v\r\n\'"')
		dConf[sKey] = sVal

	return dConf


def read(sPath):
	"""Read a dasflex.conf file.

	The path of the file itself is added under the key '__file__', which is
	how the rest of the code names the file in messages.

	:raises ServerError: if the file is missing or a line can not be read.
	   The web server has its own, longer, explanation for a missing file
	   since there the reader is someone setting up a new site.
	"""
	if not os.path.isfile(sPath):
		raise E.ServerError("Configuration file %s is missing"%sPath)

	# Config files may hold any unicode text, site titles for one
	try:
		with open(sPath, encoding='utf-8') as fIn:
			dConf = parseLines(fIn, sPath)
	except ValueError as e:
		raise E.ServerError(str(e))

	dConf['__file__'] = sPath
	return dConf


def find(sGiven=None):
	"""Decide which dasflex.conf to use for a command line program.

	:param sGiven: the path from a -c option, or None.
	:returns: sGiven if set, else the DASFLEX_CONFIG environment variable,
	   else None.  The caller reports the "no config" case in its own words.
	"""
	if sGiven:
		return sGiven
	sEnv = os.getenv('DASFLEX_CONFIG')
	return sEnv if sEnv else None


# ########################################################################## #
# JSON files that people edit
#
# mime.json and the per data source files in the catalog (internal.json,
# flex.json) are JSON, but admins annotate them with // comments, which the
# json module refuses.  Every reader of those files goes through here.

def stripJsonComments(sPath):
	"""Read a text file and drop // comments, except inside double quotes
	(a URL holds two slashes).

	:returns: the remaining text.  Lines keep their numbers, so the line in
	   a json parse error is the line in the file.
	"""
	lLines = []
	with open(sPath, encoding='UTF-8') as fIn:
		for sLine in fIn:
			sLine = sLine.rstrip('\r\n')
			nQuote = 0
			n = len(sLine)
			for i in range(n):
				c = sLine[i]
				if c == '"':
					# an escaped quote inside a string does not end it
					if (i == 0) or (sLine[i-1] != '\\'): nQuote += 1
				elif (c == '/') and (i < n-1) and (sLine[i+1] == '/') \
				     and (nQuote % 2 == 0):
					sLine = sLine[:i]
					break
			lLines.append(sLine)
	return '\n'.join(lLines)


def loadJson(sPath):
	"""Load a JSON file that may hold // comments.

	:raises ValueError: (json.JSONDecodeError is one) if what is left after
	   the comments are removed is not JSON.
	:raises OSError: if the file can not be read.
	"""
	return json.loads(stripJsonComments(sPath))


# ########################################################################## #
# Applying settings to the environment that programs are started in
#
# Reader programs and converters are started by the web server and by the
# work daemon.  Both have to give them the same search paths, or a cache
# block could be built by a different program than the one that would
# answer the same query live.

def envPathMunge(sEnvVar, sAdd, sAddSep=':'):

	if sAdd == None or len(sAdd.strip()) == 0:
		return
	
	lAdd = sAdd.split(sAddSep)
	
	if sEnvVar in os.environ:
		lPath = os.environ[sEnvVar].split(os.pathsep)
	
		for i in range(len(lAdd)-1, -1, -1):
			sAdd = lAdd[i]
			if sAdd not in lPath:
				lPath.insert(0, sAdd)
	else:
		lPath = lAdd
		
	os.environ[sEnvVar] = os.pathsep.join(lPath)	


def envTmpDir(dConf, fLog=None):
	"""Tell the programs this server runs where temporary files go.

	Sets TMPDIR in the environment of this process, which is the environment
	reader programs and format converters are started with.  The directory
	is TMP_PATH from the configuration, or 'tmp' under LOG_PATH if that is
	not given, and is made here if it is missing.

	Why not leave it to the system:  /tmp is small on many servers, on some
	it is kept in memory, and a machine with a full /tmp stops working in
	ways that take a while to trace back.  Some converters build the whole
	output file before sending it (das3_cdf does), which can be gigabytes.
	The log directory is the one place a new server root is sure to have
	that the web server account can write.

	TEMP and TMP are set as well.  Those are the Windows names, python's
	tempfile and some programs look at them on any system.

	:param fLog: If given, a failure to make or use the directory is noted
	   there.  The request goes on with the environment as it was, most
	   requests need no temporary files.

	:returns: The directory, or None if none could be set.
	"""
	sDir = dConf.get('TMP_PATH', '').strip()
	if len(sDir) == 0:
		if 'LOG_PATH' not in dConf: return None
		sDir = os.path.join(dConf['LOG_PATH'], 'tmp')

	try:
		# Only the server account needs to get in.  The mode has no effect
		# on a directory that already exists.
		os.makedirs(sDir, mode=0o700, exist_ok=True)
		if not os.access(sDir, os.W_OK | os.X_OK):
			raise PermissionError("the directory can not be written")
	except OSError as e:
		if fLog is not None:
			fLog.write(
				"WARNING: No directory for temporary files, %s: %s.  Check "
				"TMP_PATH in %s"%(sDir, e.strerror or str(e),
				dConf.get('__file__', 'dasflex.conf'))
			)
		return None

	for sVar in ('TMPDIR', 'TEMP', 'TMP'):
		os.environ[sVar] = sDir

	# python remembers its first answer, make it look again
	tempfile.tempdir = None
	return sDir
