"""Default request handler for running Das2 readers"""

import sys
import html
import platform
import os
import json

from os.path import basename as bname
from os.path import join as pjoin
from urllib.parse import quote_plus as urlEnc
from urllib.parse import unquote_plus as urlDec
from urllib.parse import parse_qsl as queryDec

from dasflex import conf
from dasflex import keys
from dasflex.webutil import webio

U = None # Namespace placeholder for the webutil module

##############################################################################
def pout(sOut):
	webio.pout(sOut)
	webio.pout('\r\n')


# ########################################################################## #
def _localId(fLog, sPathInfo):

	if sPathInfo.startswith('/source/'):   # Knock off leading '/source'
		sLocalId = sPathInfo[len('/source/'):]
	else:
		U.webio.queryError(fLog, 
			"Invalid data request, path did not begin with '/source/'"
		)
		return None

	# Pop off the last item and use it as the form handling convertion (aka the
	# actual source type)
	if sLocalId.endswith('/'): sLocalId = sLocalId[:-1]

	lLocalId = sLocalId.split('/')
	if len(lLocalId) < 2:
		U.webio.notFoundError(fLog, "Incomplete data source path.")
		return None

	sLocalId = '/'.join( lLocalId[:-1] )

	return sLocalId

# ########################################################################## #

def _getInternal(fLog, dConf, sPathInfo):
	"""load the json object describing internal operations for this data 
	source.

	Returns (dInternal, sConvention)
	"""
	
	if sPathInfo.startswith('/source/'):   # Knock off leading '/source'
		sLocalId = sPathInfo[len('/source/'):]
	else:
		U.webio.queryError(fLog, 
			"Invalid data request, path did not begin with '/source/'"
		)
		return (None, None)

	# Pop off the last item and use it as the form handling convention (aka the
	# actual source type)
	if sLocalId.endswith('/'): sLocalId = sLocalId[:-1]

	lLocalId = sLocalId.split('/')
	if len(lLocalId) < 2:
		U.webio.notFoundError(fLog, "Incomplete data source path.")
		return (None, None)

	sConv = lLocalId[-1].strip()
	sLocalId = '/'.join( lLocalId[:-1] )

	sInternal = "%s/root/%s/internal.json"%(dConf['DATASRC_ROOT'], sLocalId.lower())

	if not os.path.isfile(sInternal):
		U.webio.notFoundError(fLog, "There is no data source at '%s'"%sInternal)
		return (None, None)

	try:
		# conf.loadJson and not json.load: these files may be edited by
		# hand and are allowed // comments, which plain JSON is not.
		fLog.write("   INFO: Loading %s"%sInternal)
		dIntern = conf.loadJson(sInternal)
	except Exception as e:
		fLog.write("   ERROR: %s"%str(e))
		sContact = ''
		if 'CONTACT_URL' in dConf:
			sContact = ' at <a href="%s">%s</a'%(dConf['CONTACT_URL'],dConf['CONTACT_URL'])
		elif 'CONTACT_EMAIL' in dConf:
			sContact = ' at <a href="mailto: %s">%s</a>'%(dConf['CONTACT_EMAIL'],dConf['CONTACT_EMAIL'])
		U.webio.serverError(fLog, 
			"There is an internal problem with this data source, please contact "+\
			"the server administrator%s"%sContact
		)
		return (None, None)

	return (dIntern, sConv)

# ########################################################################## #

def _defaultName(fLog, dConf, dParams, sLocalId, dTargOut):
	"""No filename creation rules in source document so wing-it
	"""

	return "fixme_default_name.bin"

# ########################################################################## #

# What the shell's own exit codes mean, for the person fixing the server
g_dShellExit = {
	126: "a program named in the pipeline could not be run (check its permissions)",
	127: "a program named in the pipeline was not found on the server",
}

def _isDasStream(sMimeType):
	"""Can a das exception packet be added to output of this type?  True for
	das2 and das3 packet streams, in their binary and text forms."""
	sMime = sMimeType.split(';')[0].strip().lower()
	return sMime in (
		'application/vnd.das2.das2stream', 'text/vnd.das2.das2stream',
		'application/vnd.das.stream', 'text/vnd.das.stream'
	)

def _logRef(fLog):
	"""A few words that pick this request out of the activity log: the time
	and request id every log line of the request starts with.  Someone who
	may not read the log can pass this on to someone who may."""
	return getattr(fLog, 'sPrefix', '')

def _noOutputPage(dConf, fLog, form, nCmdRet):
	"""Tell a person at a browser that their request produced nothing.

	The page says what happened in plain words, lists the request and gives
	a reference into the activity log.  What the reader programs wrote to
	their error channel is not shown, nor is the command line, see the rule
	at _failReply().
	"""
	pout = U.webio.pout

	# Everything listed below came from the client (URL, parameter names
	# and values, the Referer header), so it is escaped before it goes
	# into html.
	lParams = ['<li>URL = %s</li>'%html.escape(U.webio.getUrl())]
	for sKey in form.keys():
		if form[sKey].file: continue
		lParams.append("<li>%s = %s</li>"%(
			html.escape(sKey), html.escape(str(form.getfirst(sKey, None)))
		))

	sBack = "the previous page"
	sRef = webio.env().get('HTTP_REFERER', '')
	if sRef.startswith(('http://', 'https://')):
		sBack = '<a href="%s">the previous page</a>'%html.escape(sRef, quote=True)

	sLogLink = "the server's activity log"
	if dConf.get('VIEW_LOG_URL'):
		sLogLink = '<a href="%s">the activity log</a>'%html.escape(
			dConf['VIEW_LOG_URL'], quote=True
		)

	if nCmdRet == 0:
		pout('Status: 400 Bad Request\r\n')
		sTitle = "No data came back"
		sWhat = """<p class="lead">The program that reads this data source ran
without complaint but sent nothing at all.</p>
<p>Most often that means there is no data for the time range or options asked
for.  You could go back to %s and try a different range."""%sBack
	else:
		pout('Status: 500 Internal Server Error\r\n')
		sTitle = "The data request failed"
		sWhy = ""
		if nCmdRet in g_dShellExit:
			sWhy = "  Exit code %d usually means %s."%(nCmdRet, g_dShellExit[nCmdRet])
		sWhat = """<p class="lead">The programs that read and convert this data
source stopped with an error (exit code %d) before sending any data.</p>
<p>This is a problem on the server and not with your request.%s  Please let the
server's administrator know, the details below are what they will ask for."""%(
			nCmdRet, sWhy)

	pout('Content-Type: text/html; charset=utf-8\r\n\r\n')
	U.page.head(dConf, sTitle)
	pout('<body>\n<div class="main">\n')
	U.page.sidenav(dConf, fLog, True)
	pout('<div class="article">\n<h1>%s</h1>\n%s</p>\n'%(sTitle, sWhat))

	pout('<h2>The request</h2>\n<ul>\n%s\n</ul>\n'%'\n'.join(lParams))

	sRef = _logRef(fLog)
	if sRef:
		pout('<p>Reference: <code>%s</code></p>\n'%html.escape(sRef))

	pout('<p>The full record of this request is in %s, look for the '
	     'reference above.</p>\n'%sLogLink)

	pout('</div>\n</div>\n</body>\n</html>\n')


def _failReply(dConf, fLog, form, nRet, sStdErr, bHdrSent, sMimeType, sDasVer):
	"""Finish the reply for a pipeline that failed or stayed silent.

	The rule for what a client is told: what a program writes to its
	standard output is the reply and goes to whoever asked, error packets
	a reader chooses to send included.  What it writes to standard error
	goes to the activity log and nowhere else, and who may read the log is
	decided in one place, the log viewer.  So the replies made here name
	the exit code and give a reference into the log, and do not repeat
	the programs' messages or the command line.

	Exactly one of three replies is right, depending on how far the output
	got and on who is asking.

	:param nRet: exit value of the pipeline, 0 if it claimed success
	:param bHdrSent: True if data output began, the headers are then gone
	:param sMimeType: the type the output was to have
	:param sDasVer: the das stream version asked for, may be empty
	"""
	# The messages themselves are already in the log, line by line
	if nRet != 0:
		fLog.write("Non-zero exit value, %d from pipeline"%nRet)

	sRef = _logRef(fLog)
	sSeeLog = ""
	if sRef:
		sSeeLog = "  The server's activity log has the details, reference: %s"%sRef
	sFailed = "The reader for this data source failed, exit code %d.%s"%(nRet, sSeeLog)

	# 1. Data was already going out when things went wrong.  The status and
	#    headers can't be taken back.  A das stream can carry the news in an
	#    exception packet; any other format just ends early, adding das
	#    packets to a CSV or CDF file would only damage it further.
	if bHdrSent:
		if _isDasStream(sMimeType):
			U.webio.serverError(None, sFailed, True, sDasVer)
		return

	# 2. Nothing has been sent and a person is looking at a browser
	if U.webio.isBrowser():
		_noOutputPage(dConf, fLog, form, nRet)
		return

	# 3. Nothing has been sent and a program is asking.  das clients expect
	#    a stream holding an exception packet.
	if nRet != 0:
		U.webio.serverError(None, sFailed, False, sDasVer)
	else:
		# Readers are supposed to send at least a stream header even when
		# they have no data.  One that sends nothing is covered for here
		# with the answer it should have given.
		fLog.write("Reader exited without error and without any output")
		U.webio.pout("Status: 400 Bad Request\r\n")
		U.webio.dasExcept(
			'NoDataInInterval',
			"The reader for this data source produced no output for this request",
			None, False, sDasVer
		)


# ########################################################################## #
# ########################################################################## #
# The stream cache
#
# A data source can keep its output on disk in blocks of time, at full
# resolution and at reduced ones ("cacheLevel" lines in a DSDF).  A query
# that every needed block exists for is answered by joining block files,
# which is far quicker than running the reader.  Otherwise the reader runs
# as if there were no cache, and the missing blocks are asked for through
# the work queue, so the next query for that range is quick.
#
# There is no mixing of the two.  One absent block and the whole reply
# comes from the reader.
#
# What this handler does here is small: ask the solver (webutil/cache.py)
# where the blocks are, look whether they exist, and pick a command line.

def _queueBuilds(fLog, dConf, sol):
	"""Ask the work daemon to build the blocks a query found missing."""

	# The example config says to comment this setting out to switch
	# background work off.
	if 'WORK_QUEUE_BROKER' not in dConf:
		fLog.write("   CACHE: no work queue configured, nothing will be built")
		return

	broker = U.task.getBroker(fLog, dConf, 1.0)
	if broker is None:
		return     # getBroker has logged why

	try:
		for dReq in sol.missRequests():
			dReq['requester'] = 'server'
			sAddr = webio.env().get('REMOTE_ADDR')
			if sAddr: dReq['rhost'] = sAddr
			# The low priority queue.  Builds that an admin asked for by hand
			# go first, a busy public server would otherwise hold them up for
			# as long as people keep browsing uncached ranges.
			U.task.pushRequest(fLog, dConf, broker, dReq, bLow=True)
	finally:
		broker.disconnect()


def _fromCache(dConf, fLog, sPathInfo, dSrc, dParams, sLiveCmd):
	"""Decide between the cache and the reader for one query.

	:param dParams: the keys of the query, translated and with defaults
	   filled in.  The query convention is not passed on: the cache works
	   in data source keys and has no use for it.
	:param sLiveCmd: the command line that runs the reader
	:returns: the command line to run.  That is sLiveCmd unless every block
	   the query needs is in the cache.

	Nothing that goes wrong in here may cost the client its data.  The
	cache is a shortcut; a broken cache setting, a redis that is down or a
	fault in the solver gets a line in the log and the reader runs.
	"""
	if ('cache' not in dSrc) or ('CACHE_ROOT' not in dConf):
		return sLiveCmd

	try:
		sLocalId = sPathInfo[len('/source/'):].rstrip('/').rsplit('/', 1)[0].lower()

		# The solver needs to know which coordinates the source has and
		# the span each is valid over.  That is written in the public half
		# of the source definition, next to the one already loaded.
		sIface = "%s/root/%s/flex.json"%(dConf['DATASRC_ROOT'], sLocalId)
		dIface = conf.loadJson(sIface)

		sol = U.cache.solve(fLog, dConf, sLocalId, dSrc, dIface, dParams)
		if not sol.cacheable:
			return sLiveCmd

		# All of the query lies before the source's data begin, after
		# they end, or in the future.  There are no blocks to read and
		# none to build; the reader gives the answer it always gave.
		if len(sol.lStarts) == 0:
			fLog.write("   CACHE: not used, the query is outside the valid "
			           "range of the source")
			return sLiveCmd

		lMissing = sol.missing()
		if len(lMissing) == 0:
			sCmd = U.cache.readPipeline(fLog, dConf, sol, dParams)
			fLog.write("   CACHE: hit, %d block(s) at resolution %s"%(
				len(sol.lStarts), sol.dBlockSet['res'][0]))
			return sCmd

		fLog.write("   CACHE: miss, %d run(s) of blocks absent out of %d block(s), "
			"reading live"%(len(lMissing), len(sol.lStarts)))
		_queueBuilds(fLog, dConf, sol)

	except Exception as e:
		fLog.write("   CACHE: not used, %s: %s"%(type(e).__name__, str(e)))

	return sLiveCmd


# ########################################################################## #

def handleReq(modUtil, sReqType, dConf, fLog, form, sPathInfo):
	"""Run a command pipeline and stream the result as an http message body.
	
	Args:
		See dasflex.handlers.intro.py for a decription of this function
		interface
	"""

	global U
	U = modUtil

	#U.webio.pout("Content-Type: text/plain\r\n")
	#U.webio.pout("Status: 200 OK\r\n\r\n")

	fLog.write("\ndas flex data request handler")

	if 'DATASRC_ROOT' not in dConf:
		U.webio.serverError(fLog, u"DATASRC_ROOT not set in %s"%dConf['__file__'])
		return 17

	if sys.platform.startswith('win'):
		U.webio.todoError(fLog, "Not yet compatible with windows:\n"+\
	     	"Change the shell pipelines to use the python subprocess module "+\
			"before running on windows."
		)
		return 7

	(dSrc, sConv) = _getInternal(fLog, dConf, sPathInfo)
	fLog.write("   INFO: Query convention is %s"%sConv)
	if not dSrc:
		return 7

	# Get all the query keys as a dictionary, and preform translations.
	# Ignore:
	#   Form keys that upload files
	#   Form keys that are empty
	#
	# This is the one place where the parameters of a web query become data
	# source keys: the defaults of the query convention go in first, then
	# each parameter under the key name its convention maps it to.  Past
	# this point nothing knows which convention the query came under.  The
	# cache and the work queue get dParams as they stand here, so a default
	# or a translation added anywhere else would not reach them.
	#
	# The key names a translation maps the range and resolution TO are not
	# free to choose, see dasflex/keys.py.

	dParams = {}
	if ('parameters' in dSrc) and ('defaults' in dSrc['parameters']) \
	   and (sConv in dSrc['parameters']['defaults']):  # Insert convention keys
		dInsert = dSrc['parameters']['defaults'][sConv]
		for sParam in dInsert:
			dParams[sParam] = dInsert[sParam]

	dTranslate = {}
	if ('parameters' in dSrc) and ('translate' in dSrc['parameters']) \
	   and (sConv in dSrc['parameters']['translate']):
		dTranslate = dSrc['parameters']['translate'][sConv]

	for sKey in form.keys():
		if form[sKey].file: continue
		sVal = form.getfirst(sKey, None)
		if sVal:
			if sKey in dTranslate:
				if dTranslate[ sKey ]: # Some items map away to nothing
					dParams[ dTranslate[ sKey ] ] = urlDec(sVal)
			else:
				dParams[sKey] = urlDec(sVal)

	# Using translated parameters, see if we pass authentication checks
	if 'authorization' in dSrc:
		fLog.write("   AUTH: Authorization required.")
		(nRet, sRealm) = U.auth.authorize(dConf, fLog, dSrc, dParams)

		if nRet == U.auth.AUTH_SRV_ERR:
			U.webio.serverError(fLog, "Server authentication misconfigured")
			return 8

		if nRet == U.auth.AUTH_FAIL:
			if sRealm:
				U.webio.pout("Status: 401 Authorization Required\r\n")
				U.webio.prnCorsHdrs()  # else a browser script can't even see the 401
				U.webio.pout('WWW-Authenticate: Basic realm="%s"\r\n\r\n'%sRealm)
				return 0
			else:
				fLog.write("Authentication failed and no security realm provided")
				U.webio.pout("Status: 403 Forbidden\r\n")
				U.webio.prnCorsHdrs()
				U.webio.pout("\r\n")
				return 0

		if nRet == U.auth.AUTH_DENIED:
			U.webio.forbidError(fLog,
				"This login is valid on this server but is not permitted to read "
				"this data source"
			)
			return 0

		# Everything past here runs the reader, so a status this handler does
		# not know must not get there by falling through
		if nRet != U.auth.AUTH_SUCCESS:
			U.webio.serverError(fLog, "Unknown authorization status %s"%nRet)
			return 8

	# Get the triggered commands of each type
	lTmp = [ "%s=%s"%(sKey, dParams[sKey]) for sKey in dParams]
	fLog.write("   INFO: Solving command-line for params: %s"%(" ".join(lTmp)))
	try:
		lCmds = U.command.triggered(fLog, dSrc, dParams)
		sCmd = U.command.pipeline(fLog, lCmds, dParams)
	except U.errors.DasError as exc:
		U.webio.dasErr2HttpMsg(fLog, exc)
		return 17
	except Exception as exAll:
		U.webio.serverError(fLog, str(exAll))
		return 18

	if 'output' not in lCmds[-1]:
		sLocalId = _localId(fLog, sPathInfo)
		U.webio.serverError(fLog, "Output definition missing for command in %s"%sLocalId)
		return 19
	
	dTargOut = lCmds[-1]['output'] # output of last command is our type


	if ('files' in dSrc) and ('baseName' in dSrc['files']):
		(sMimeType, sContentDis, sOutFile) = U.command.filename(
			fLog, dConf, dParams, dSrc['files']['baseName'], dTargOut
		)
	else:
		sLocalId = _localId(fLog, sPathInfo)
		(sMimeType, sContentDis, sOutFile) = _defaultName(
			fLog, dConf, dParams, sLocalId, dTargOut
		)

	# Authorization was checked above, so a reply from the cache is held to
	# the same access rules as one from the reader.
	sCmd = _fromCache(dConf, fLog, sPathInfo, dSrc, dParams, sCmd)

	fLog.write("   Exec Host: %s"%platform.node())
	fLog.write("   Exec Cmd: %s"%sCmd)
	fLog.write("   Out File: %s"%sOutFile)
		
	(nRet, sStdErr, bHdrSent, bMsgBody) = U.command.sendCmdOutput(
		fLog, sCmd, sMimeType, sContentDis, sOutFile
	)

	U.webio.flushOut()

	# Make sure the standard error output of the command shows up in the log
	for sLine in sStdErr.split('\n'):
		fLog.write(sLine.strip())

	if (nRet != 0) or (not bMsgBody):
		sVer = ""
		if keys.FMT_VERSION in dParams: sVer = dParams[keys.FMT_VERSION]
		_failReply(dConf, fLog, form, nRet, sStdErr, bHdrSent, sMimeType, sVer)

	return nRet
