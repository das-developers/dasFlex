"""The dasflex web server as a WSGI application.

WSGI (PEP 3333) is the standard way for a web server to call python code: for
each request the server calls :func:`application` with a dictionary describing
the request and a function for starting the reply.  The python process stays
up between requests, so the cost of starting python and importing das3 is
paid once per process instead of once per request as it was under CGI.

Ways to run it:

* Apache mod_wsgi in daemon mode.  Apache keeps a pool of processes, each
  answers one request at a time::

     WSGIDaemonProcess dasflex processes=16 threads=1 python-home=/path/to/venv
     WSGIProcessGroup  dasflex
     WSGIScriptAlias   /das/server /path/to/server_root/dasflex.wsgi
     WSGIPassAuthorization On
     SetEnv DASFLEX_CONFIG /path/to/server_root/etc/dasflex.conf

  where dasflex.wsgi is the single line::

     from dasflex.scripts.wsgimain import application

* Any other WSGI server that runs one request per process at a time, for
  example ``gunicorn -w 16 dasflex.scripts.wsgimain:application``.

* As a CGI script, see cgimain.py.  Same code, one process per request.

A data stream holds its process for as long as the download runs, so the
number of processes is the number of downloads that can run at once.

Keep threads=1.  Replies can not cross between threads, but nothing else
here has been checked for use from more than one thread at a time, and the
password check is known not to be safe (see webutil/auth.py).
"""

import sys
import time
import os.path
import os
import traceback

from io import StringIO        # handles unicode strings

from dasflex import webutil as U

##############################################################################
# Browser identification for errors in the server setup, where the reader is
# an administrator and not a das client program.

_g_BrowserAgent = ['firefox','explorer','chrome','safari','edge']

##############################################################################
# Default request handler map.  
#
# Here's the user-facing virtual filesystem presented by the server
#
# server/  An introductory html page
#   |
#   |- hapi/  - Reserved for a Heliophysics API subsystem
#   |
#   |- static/ - A blind directory (no output)
#   |    |
#   |    |- static files such as logos, etc
#   |
#   |- source/ - An html directory listing, useful for wget
#   |    |
#   |    |- juno.html - A display page for humans
#   |    |- juno.json - Top-level catalog node for Juno stuff
#   |    |- juno/ - An html directory listing for wget
#   |         |
#   |         |- wav.html  - A sub page for fumans
#   |         |- wav.json  - A sub level catalog node for Waves stuff
#   |         |- wav/ - An html directory listing for wget
#   |             |
#   |             |- survey.html - A query from for survey stuff
#   |             |- survey.json - A sub catalog node for Survey data sources
#   |             |- survey/ - An html directory listing, useful for wget
#   |                  |
#   |                  |- das2.d2t - the old dsdf as das2 stream trick
#   |                  |- flex.json - a fed cat HttpStreamSource object
#   |                  |- voservice.xml 
#   |                  |
#   |                  |- data - form action handler (hidden from indexes)
#   |
#   |- catalog.json  A das2 catalog listing of all items down to the
#   |     HttpStreamSource level, can feed URL to node.c as detached root
#   |
#   |- nodes.csv     A listing of all stand along catalog end points
#   |
#   |- root.json     The root node of the stand alone catalog points
#   |
#   |- verify - Included das2 stream verification tool
#   |
#   |- id.json - Server identification information
#   |- id.txt  - Old das2.2 info text
#   |- logo.png - Old das2.2 logo
#   |- peers.xml - A listing of peer servers
#
#
# To merge sources list here into a central catalog:
#
#  1) Pull root.json
#  2) Iterate through the levels merging information, creating collections

g_dDefHandlers = {

	# No path given
	'HANDLE_NONE':     'dasflex.handlers.intro',

	# ?server=debug /debug
	'HANDLE_DEBUG':    'dasflex.handlers.debug',

	# ?server=peers  /peers.xml
	'HANDLE_PEERS':    'dasflex.handlers.peers',

	# /static/*
	'HANDLE_RESOURCE': 'dasflex.handlers.resource',

	# ?server=logo  /logo.png
	'HANDLE_LOGO':   'dasflex.handlers.logo',

	# ?server=id    /id.txt  /id.json
	'HANDLE_ID':     'dasflex.handlers.id',
	
	# ?server=discovery ?server=list /catalog.json /nodes.csv /root.json
	'HANDLE_LIST':   'dasflex.handlers.catalog',
	
	# Effectively index.html files for wget... /source /static
	'HANDLE_DIR':      'dasflex.handlers.directory',

	# Directory info pages leading to a data source page
	'HANDLE_INFO':     'dasflex.handlers.info',

	# New flex requests: /source/juno/wav/survey.html
	'HANDLE_FORM':     'dasflex.handlers.d3form',

	# New das flex: /source/juno/wav/survey/flex (can handle others as well)
	'HANDLE_DATA':  'dasflex.handlers.d3data',

	# List of services offered by this server (failed experiment)
	#'HANDLE_SERVICES': 'dasflex.handlers.services',

	# /verify the validation service from & action
	'HANDLE_VERIFY': 'dasflex.handlers.verify'
}

##############################################################################
# Get my config file

class ConfError(Exception):
	"""The server config file is missing or can not be understood"""

# The last config read by this process: (path, change time, size, dictionary)
_g_tConf = None

def getConf(sConfPath):
	"""Get the server config, reading the file only if it has changed.

	Under CGI the file was read for every request, so an edit took effect
	at once.  A long lived process could read it once and be done, but then
	the edit would do nothing until someone thought to restart Apache.
	Asking the system for the file's change time costs a few microseconds
	and keeps the old behavior.

	Each request gets its own copy of the dictionary, some handlers add to
	it while they work.

	:raises ConfError: with text meant for the person setting up the server
	"""
	global _g_tConf

	try:
		st = os.stat(sConfPath)
		tStamp = (sConfPath, st.st_mtime_ns, st.st_size)
	except OSError:
		tStamp = None      # readConf explains what is wrong

	if (tStamp is None) or (_g_tConf is None) or (_g_tConf[:3] != tStamp):
		dConf = readConf(sConfPath)
		if tStamp is None:
			return dConf
		_g_tConf = tStamp + (dConf,)

	return dict(_g_tConf[3])


def readConf(sConfPath):
	"""Read the server config file into a dictionary.

	:raises ConfError: with text meant for the person setting up the server
	"""
	
	if not os.path.isfile(sConfPath):
		if os.path.isfile(sConfPath + ".example"):
			raise ConfError("Move\n     %s.example\nto\n     %s\nto enable your site"%(
			      sConfPath, sConfPath))
		else:
			sGuessRoot = os.path.dirname(os.path.dirname(sConfPath))
			raise ConfError(
"""The config file:

   %s 

is missing.  Either update your Apache config to point to some other location
or run:

   dasflex_mkroot %s

, or similar, to initialize the server root area.
"""%(sConfPath, sGuessRoot)
			)

	# Yes, the Das2 server config files can contain unicode characters
	fIn = open(sConfPath, encoding='utf-8')
	
	dConf = {}
	nLine = 0
	for sLine in fIn:
		nLine += 1
		iComment = sLine.find('#')
		if iComment > -1:
			sLine = sLine[:iComment]
	
		sLine = sLine.strip()
		if len(sLine) == 0:
			continue
		
		iEquals = sLine.find('=')
		if iEquals < 1 or iEquals > len(sLine) - 2:
			fIn.close()
			raise ConfError("Error in %s line %d"%(sConfPath, nLine))
		
		sKey = sLine[:iEquals].strip()
		sVal = sLine[iEquals + 1:].strip(' \t\v\r\n\'"')
		dConf[sKey] = sVal
	
	
	fIn.close()
	
	# As finial steps, inclued a reference to the config file itself
	dConf['__file__'] = sConfPath

	# Some replacement text
	if 'SERVER_ID' not in dConf:
		dConf['SERVER_ID'] = "unknown"

	if 'SERVER_NAME' not in dConf:
		dConf['SERVER_NAME'] = "Unknown"

	return dConf


#############################################################################
# Look up a module and call it's handler function

def getHandler(U, fLog, dConf, sReqType):
	"""Return a handler module object.  This doesn't just return the handler
	function in the module because future handler interfaces my involve more
	than one function in the API"""
	
	if sReqType == None:
		U.webio.queryError(fLog, u"No handler for request type %s"%sReqType)
		return None

	if sReqType != 'HANDLE_RESOURCE':
		fLog.write("   Request Type: %s"%sReqType)
			
	# Take the handler from the conf, if not present, use the default
	if sReqType in dConf:
		sModule = dConf[sReqType]
	elif sReqType in g_dDefHandlers:
		sModule = g_dDefHandlers[sReqType]
	else:
		U.webio.notFoundError(fLog, "No handler for request type %s"%sReqType)
		return None
	
	if sModule.find('.') != -1:
		# If the module is in the form A.B.C then issue a load like
		# from A.B import C.
		
		iLastDot = sModule.rfind('.')
		if iLastDot >= len(sModule) - 2:
			U.webio.svrError("Bad handler for request %s: '%s'"%(
			                    sReqType, sModule), fLog)
			return None
				
		sModPath = sModule[:iLastDot]
		sModName = sModule[iLastDot + 1:]
		
		# Do an absolute import
		try:
			__import__(sModule, globals(), locals(), [], 0)
			module = sys.modules[sModule]
			
		except ImportError as e:
			U.webio.serverError(fLog, "Error loading module %s from %s: %s"%(
			                 sModName, sModPath, e))
			return None
		
	else:
		# If the module name is just a top level object do a call like
		# import A
		try:
			module = __import__(sModule, globals(), locals(), [], 0)
		except ImportError as e:
			U.webio.serverError(fLog, "Error loading module %s: %s"%(sModule, e))
			return None
	
	if sReqType != 'HANDLE_RESOURCE':
		fLog.write("   Handler: %s"%module.__file__)
	return module
	
#############################################################################
# One request

def _setupError(sOut):
	"""Report a problem with how the server is set up.  The reply is plain
	text for browsers, since the reader is the person installing the server.
	"""
	dEnv = U.webio.env()
	sType = 'ServerError'

	bClientIsBrowser = False
	if "HTTP_USER_AGENT" in dEnv:
		sAgent = dEnv['HTTP_USER_AGENT'].lower()
		for sTest in _g_BrowserAgent:
			if sAgent.find(sTest) != -1:
				bClientIsBrowser = True
				break
	pout = U.webio.pout
	pout("Status: 500 Internal Server Error\r\n")

	if bClientIsBrowser:
		pout("Content-Type: text/plain; charset=utf-8\r\n\r\n")
		pout(sOut)
	else:
		pout("Content-Type: text/vnd.das2.das2stream\r\n\r\n")

		sOut = sOut.replace('\n', '\n\r').replace('"', "'")
		sOut = '<exception type="%s" message="%s" />\n'%(sType, sOut)
		xOut = sOut.encode('utf-8')
		pout("[00]%06d"%len(xOut))
		pout(xOut)


def requestConf(req):
	"""Find and read the server config for a request.

	:returns: the config dictionary, or None if there is none to be had.  In
	   that case a reply explaining the problem has been written.
	"""
	# Under Apache "SetEnv DASFLEX_CONFIG" arrives with the request when
	# running as WSGI, and in the process environment when running as CGI.
	sConfPath = req.dEnv.get("DASFLEX_CONFIG") or os.getenv("DASFLEX_CONFIG")
	if sConfPath == None:
		_setupError(
"""Can not load configuration data because the DASFLEX_CONFIG environment variable is not set. 
Add: 

   SetEnv DASFLEX_CONFIG /path/to/dasflex.conf

to your Apache configuration in the appropriate <Directory> section and restart/reload Apache.

The default location on Linux is:

   /var/www/dasflex/etc/dasflex.conf

but any location readable by the web-server user account is sufficent.
""")
		return None

	try:
		return getConf(sConfPath)
	except ConfError as e:
		_setupError(str(e))
		return None


def _handle(req):
	"""Answer one request, writing the reply with webio.pout().

	:param req: the current webio.Request
	:returns: 0 if the request was answered without error
	"""
	dEnv = req.dEnv

	rStartTime = time.time()

	dConf = requestConf(req)
	if dConf is None:
		return 17

	# These change the environment of the process, which is what reader
	# programs are started with.  Repeating them for each request is
	# harmless, a directory already in the path is not added again.
	U.misc.envPathMunge("PATH", dConf['BIN_PATH'])
	U.misc.envPathMunge("LD_LIBRARY_PATH", dConf['LIB_PATH'])
	
	if 'LOG_PATH' in dConf:
		fLog = U.webio.DasLogFile(dConf['LOG_PATH'], dEnv.get('REMOTE_ADDR'))
		#fLog.write("INFO: Logging to %s"%dConf['LOG_PATH'])
	else:
		fLog = U.webio.DasLogFile()
	req.fLog = fLog   # closed when the request ends

	#for sKey in list(dConf.keys()):
	#	fLog.write("%s = %s"%(sKey, dConf[sKey]))	
	
	# WSGI lets a server leave these two out when they are empty
	dEnv.setdefault('SCRIPT_NAME', '')
	dEnv.setdefault('QUERY_STRING', '')

	if 'SERVER_NAME' not in dEnv:
		_setupError("Wierd Error, SERVER_NAME is not set in the request environment\r\n")
		return 21
	

	# Answer CORS preflight requests from browser scripts.
	# Max-Age lets the browser skip asking again for a day.
	if dEnv.get('REQUEST_METHOD', 'GET').upper() == 'OPTIONS':
		U.webio.pout("Status: 204 No Content\r\n")
		U.webio.prnCorsHdrs()
		U.webio.pout("Access-Control-Max-Age: 86400\r\n\r\n")
		U.webio.flushOut()
		return 0

	try:
		form = U.webio.QueryForm()
	except U.webio.E.QueryError as e:
		U.webio.queryError(fLog, str(e))
		return 13

	# Way up high, before anything Check the query parameters for obvious problems
	if not U.misc.checkParams(fLog, form):  # check for obvious problems, 
		U.webio.queryError(fLog, 
			"One or more of the query parameters looks like a shell injection "+\
			"attack, data output halted."
		)
		return 13


	sPathInfo = ''
	if dEnv.get("PATH_INFO"):
		sPathInfo = dEnv.get("PATH_INFO")
		
	if sPathInfo.find('..') != -1:
		U.webio.queryError(fLog, u"Bad Path")
		return 25
	
	# Don't log static resource requests, this just clutters up the logs
	if not sPathInfo.startswith('/static'):
		fLog.write("Input")
		fLog.write("   Request URL: %s"%U.webio.getUrl())
		fLog.write("   On Host: %s"%dEnv.get('SERVER_NAME'))
		fLog.write("   For Program: %s"%dEnv.get('SCRIPT_NAME'))
		fLog.write("   For Path: %s"%sPathInfo)
		fLog.write("   Parameters: %s"%dEnv.get('QUERY_STRING'))
	
		if "HTTP_USER_AGENT" in dEnv:
			fLog.write("   User Agent: %s"%dEnv['HTTP_USER_AGENT'])
		else:
			fLog.write("   User Agent: Unknown (HTTP_USER_AGENT not given)")
	
		
	# Check to see that our resource path is sent and exist, or just 
	# exit with an error
	if not 'RESOURCE_PATH' in dConf:
		U.webio.serverError(fLog, u"Set the RESOURCE_PATH keyword in %s"%dConf['__file__'])
		return 22
	
	if not os.path.isdir(dConf['RESOURCE_PATH']):
		U.webio.serverError(fLog, u"Can't locate resources, server path "
		      "%s doesn't exsit"%dConf['RESOURCE_PATH'])
		return 23
		
	# Handle Das2.2 style queries, except for the intro, these all have 
	# the server = keyword pattern
	sServer = form.getfirst('server', None)
	sReqType = None
	if sServer != None:
		sServer = sServer.lower()
		
		if sServer == 'list':
			sReqType = 'HANDLE_LIST'

		elif sServer == 'discovery':
			sReqType = 'HANDLE_LIST'
			
		elif sServer == 'dsdf':
			# For this one just re-write as a file request
			sLocalId = form.getfirst('dataset', 'nosuchset')
			sPathInfo = '/source/%s/das2.d2t'%(sLocalId.lower())
			sReqType = 'HANDLE_RESOURCE'
						
		elif sServer == 'logo':
			sReqType = 'HANDLE_LOGO'
	
		elif sServer == 'id':
			sReqType = 'HANDLE_ID'

		# Note as a das2 request and send to general das3 handler
		elif sServer in ['dataset', 'compactdataset']:
			sPathInfo = "/source/%s/das2"%(
				form.getfirst('dataset', 'nosuchset').lower()
			)
			sReqType = 'HANDLE_DATA'
	
		#elif sServer == 'image':
		#	sReqType = 'HANDLE_DSDF_IMAGE'
		
		elif sServer == 'peers':
			sReqType = 'HANDLE_PEERS'
			
		elif sServer == 'debug':
			sReqType = 'HANDLE_DEBUG'
		
		else:
			U.webio.queryError(fLog, "Bad server keyword.  Server must be "
	   	      "[dataset|dsdf|logo|list|discovery|logo|id|peers]\n")
					
	# The '/hapi' path stays reserved.  The HAPI handlers read DSDF files at
	# request time and were not carried over to the JSON source catalog, they
	# are parked in attic/h_api of the source distribution.  Answered here so
	# the client is told why, instead of falling through to a missing handler.
	elif sPathInfo.startswith('/hapi'):
		U.webio.todoError(fLog,
			u"The Heliophysics API subsystem is not available in this version "+\
			u"of dasFlex"
		)
		return 15

	# Handle DasFlex path oriented queries
	else:
		if sPathInfo in [None, '', '/']:
			sReqType = 'HANDLE_NONE'

		elif sPathInfo in ("/catalog.json", "/nodes.csv", "/root.json"):
			sReqType = 'HANDLE_LIST'
		
		elif sPathInfo == "/id.txt" or sPathInfo == "/id.json":
			sReqType = 'HANDLE_ID'
		
		elif sPathInfo == "/logo.png":
			sReqType = 'HANDLE_LOGO'

		elif sPathInfo.startswith('/peers.xml'):
			sReqType = 'HANDLE_PEERS'		
					
		elif sPathInfo.startswith('/debug'):
			sReqType = 'HANDLE_DEBUG'
		
		elif sPathInfo.startswith('/static'):
			sReqType = 'HANDLE_RESOURCE'		
		
		elif sPathInfo.startswith('/verify'):
			sReqType = 'HANDLE_VERIFY'

		elif sPathInfo.startswith('/source/'):
			if  sPathInfo.endswith('das2') or sPathInfo.endswith('flex'):
				sReqType = 'HANDLE_DATA'

			elif sPathInfo.endswith('/') or sPathInfo.endswith('index.html'):
				sReqType = 'HANDLE_DIR'
			elif sPathInfo.endswith('.html'):
				sReqType = 'HANDLE_FORM'
			elif sPathInfo.endswith('vodata'):
				sReqType = 'HANDLE_VOSERVICE'
			else:
				sReqType = 'HANDLE_RESOURCE'

		#elif sPathInfo.startswith('/coverage'):
		#	sReqType = 'HANDLE_COVERAGE'
	
	H = getHandler(U, fLog, dConf, sReqType)
	if H == None:
		return 25
	
	try:
		nRet = H.handleReq(U, sReqType, dConf, fLog, form, sPathInfo)
		U.webio.flushOut()
	except U.webio.ClientGone:
		raise   # Nobody to tell, application() notes it in the log
	except Exception:
		fString = StringIO()
		traceback.print_exc(file=fString)
		sMsg = "\nException in handler: %s\n%s"%(H.__name__, fString.getvalue())
		# If the handler was still writing headers, start the reply over
		U.webio.serverError(fLog, sMsg, not req.out.reset())
		nRet = 26
	
	if nRet != 0:
		fLog.write("\nError handling query, return value = %s"%nRet)
		return nRet
	
	rEndTime = time.time()
	rDuration = rEndTime - rStartTime
	if rDuration < 0.001:
		sDuration = "%.1f nanoseconds"%( rDuration * 1000000) 
	elif rDuration < 1.0:
		sDuration = "%.1f milliseconds"%( rDuration * 1000 )
	elif rDuration < 120.0:
		sDuration = "%.1f seconds"%rDuration
	else:
		sDuration = "%.2f minutes"%(rDuration / 60.0)
	
	if not sPathInfo.startswith('/static'):
		fLog.write("\nQuery handled without error in %s."%sDuration)
	return 0



#############################################################################
# The WSGI entry point

def runRequest(dEnv, fStartResponse, fHandle):
	"""Run one request through a function that writes its reply with
	webio.pout(), and see to it that the reply is finished and the request
	cleaned up whatever happens.  Shared with the log viewer (wsgilog.py).

	:param fHandle: called with the webio.Request
	:returns: an empty list.  The body is handed over as it is produced,
	   through the writer that fStartResponse returns, so that a stream
	   reaches the client while the reader program is still running.
	"""
	req = U.webio.beginRequest(dEnv, fStartResponse)
	try:
		try:
			fHandle(req)
			req.out.close()

		except U.webio.ClientGone:
			if req.fLog is not None:
				req.fLog.write("Client closed the connection after %d bytes"%req.out.nBody)

		except Exception:
			# Only reached for trouble outside of the handlers: a bad reply
			# (see webio.Response) or a bug in the dispatch code.
			sMsg = "Exception in the request dispatcher\n%s"%traceback.format_exc()
			fLog = req.fLog
			if fLog is None:
				fLog = U.webio.DasLogFile()   # the web server's error log
			try:
				U.webio.serverError(fLog, sMsg, not req.out.reset())
				req.out.close()
			except Exception:
				pass     # The reply is beyond repair, the log has the reason
	finally:
		U.webio.endRequest()

	return []


def application(dEnv, fStartResponse):
	"""Answer one request.  This is the function a WSGI server calls.

	:param dEnv: dictionary of CGI style variables plus the wsgi.* items
	:param fStartResponse: call with the status and headers to begin a reply
	"""
	return runRequest(dEnv, fStartResponse, _handle)
