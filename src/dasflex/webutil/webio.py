# make py2 code safer by preventing relative imports
from __future__ import absolute_import

import os
import sys
import time
import json
import itertools
import threading

from os.path import join as pjoin

from . import errors as E

##############################################################################
# The request being answered
#
# Handlers are written the way CGI scripts are: they read the request from
# environment variables and write a reply as header lines, an empty line and
# then the body.  The server no longer has to run that way.  The entry point
# is a WSGI application (scripts/wsgimain.py) that may answer thousands of
# requests from one long lived process, so "the environment" and "standard
# output" of a request are kept here instead, and handlers reach them by
# env() and pout().  Running as a CGI script is one more way to call the same
# application (scripts/cgimain.py).
#
# The request is held per thread so that replies can not cross if a site
# runs the application with threads.  That is the only allowance made for
# threads, the rest of the server has not been checked for them: run one
# thread per process.

_g_tls = threading.local()

# Body bytes are passed to the web server when this many are waiting, or when
# flushOut() is called.  Pages are written in hundreds of small pieces; this
# keeps each piece from becoming a network write.
FLUSH_BYTES = 65536

# Reply headers have to fit in this much output, otherwise the handler is
# taken to have forgotten the empty line after them.
MAX_HEADER_BYTES = 65536

# Headers that belong to one network connection.  PEP 3333 forbids an
# application to set them, the web server owns the connection.
_g_tHopByHop = (
	'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
	'te', 'trailers', 'transfer-encoding', 'upgrade'
)

class ClientGone(Exception):
	"""The web server could not pass on the reply, almost always because the
	client closed the connection.  Routine for das clients, which drop a
	stream as soon as the user pans away from it."""


class Response(object):
	"""Turns a reply written CGI style into WSGI calls.

	Output is collected until the empty line that ends the headers.  The
	"Status:" line, if there was one, becomes the response code and the
	other lines are given to the web server as headers.  Everything after
	that is body and is passed on as it arrives, so long streams are not
	held in memory.

	:param fStartResponse: the start_response function the web server gave
	   the application for this request (PEP 3333).
	"""

	def __init__(self, fStartResponse):
		self._fStart = fStartResponse
		self._fWrite = None        # the server's body writer, once headers are out
		self._xBuf = bytearray()
		self._bGone = False
		self.sStatus = None        # for the log, ex: '200 OK'
		self.nBody = 0             # body bytes handed to the server

	def hdrsSent(self):
		return self._fWrite is not None

	def write(self, xData):
		if self._bGone:
			raise ClientGone()
		self._xBuf += xData
		if self._fWrite is None:
			if not self._startBody():
				return
		if len(self._xBuf) >= FLUSH_BYTES:
			self.flush()

	def flush(self):
		"""Hand waiting body bytes to the web server.  Before the headers are
		complete there is nothing that can be sent."""
		if (self._fWrite is None) or (len(self._xBuf) == 0):
			return
		xOut = bytes(self._xBuf)
		del self._xBuf[:]
		self._send(xOut)

	def _send(self, xOut):
		if self._bGone:
			raise ClientGone()
		try:
			self._fWrite(xOut)
		except Exception as e:
			# Servers differ on what is raised for a closed connection:
			# BrokenPipeError, ConnectionResetError, mod_wsgi a plain OSError.
			self._bGone = True
			raise ClientGone(str(e))
		self.nBody += len(xOut)

	def _startBody(self, bFinal=False):
		"""Look for the end of the headers and if found start the response.

		Line ends may be CR LF or a bare LF, both are in use in the handlers.

		:returns: True if the headers have been given to the web server
		"""
		lLines = []
		iPos = 0
		while True:
			iNl = self._xBuf.find(b'\n', iPos)
			if iNl == -1:
				if bFinal and (iPos >= len(self._xBuf)):
					break       # reply ended after the last header line
				if bFinal or (len(self._xBuf) > MAX_HEADER_BYTES):
					self._badReply(
						"Reply headers were not ended with an empty line, the "
						"reply started: %r"%bytes(self._xBuf[:120])
					)
				return False
			xLine = bytes(self._xBuf[iPos:iNl]).rstrip(b'\r')
			iPos = iNl + 1
			if len(xLine) == 0:
				break
			lLines.append(xLine)

		sStatus = None
		lHdrs = []
		for xLine in lLines:
			# WSGI wants header text as str holding one byte per character
			# (latin-1), the web server writes those bytes back out unchanged.
			(sName, sColon, sVal) = xLine.decode('latin-1').partition(':')
			(sName, sVal) = (sName.strip(), sVal.strip())
			if (not sColon) or (not sName):
				self._badReply("Not a reply header: %r"%xLine[:120])
			if sName.lower() == 'status':
				sStatus = sVal
			elif sName.lower() not in _g_tHopByHop:
				lHdrs.append((sName, sVal))

		if sStatus is None:
			# CGI rule: a reply that only gives a new address is a redirect
			if any(t[0].lower() == 'location' for t in lHdrs):
				sStatus = '302 Found'
			else:
				sStatus = '200 OK'
		elif len(sStatus) < 5:
			# Just the number.  WSGI servers insist on the words as well.
			from http import HTTPStatus
			try: sStatus = "%s %s"%(sStatus, HTTPStatus(int(sStatus)).phrase)
			except ValueError: sStatus = "%s Status"%sStatus

		del self._xBuf[:iPos]
		self.sStatus = sStatus
		self._fWrite = self._fStart(sStatus, lHdrs)
		return True

	def _badReply(self, sMsg):
		# Drop what was written, so that the error reply which follows this
		# exception starts clean.
		del self._xBuf[:]
		raise ValueError(sMsg)

	def reset(self):
		"""Forget a reply that has not left yet, so an error can be sent in
		its place.

		:returns: False if the headers are already with the web server, an
		   error can then only be added to the end of the body.
		"""
		if self._fWrite is not None:
			return False
		del self._xBuf[:]
		return True

	def close(self):
		"""Called once when the handler is finished.

		:raises ValueError: if nothing that can be sent as a reply was written
		:raises ClientGone: if the last of the body could not be delivered
		"""
		if self._fWrite is None:
			if len(self._xBuf) == 0:
				raise ValueError("The handler did not write a reply")
			self._startBody(True)
		self.flush()


class Request(object):
	"""What the server knows about the request it is answering.

	:ivar dEnv: the CGI variables (PATH_INFO, QUERY_STRING, HTTP_ACCEPT, ...)
	:ivar fIn: binary stream holding the request body
	:ivar out: the :class:`Response`
	:ivar fLog: the request's log file once opened, closed by endRequest()
	"""
	def __init__(self, dEnv, fIn, fStartResponse):
		self.dEnv = dEnv
		self.fIn = fIn
		self.out = Response(fStartResponse)
		self.fLog = None


def beginRequest(dEnv, fStartResponse):
	"""Make a request current for this thread, see :func:`env`, :func:`pout`.

	:param dEnv: the WSGI environment dictionary
	:param fStartResponse: the WSGI start_response function
	"""
	req = Request(dEnv, dEnv.get('wsgi.input'), fStartResponse)
	_g_tls.req = req
	return req

def endRequest():
	"""Forget this thread's request.  The reply should already be closed,
	this only releases what the request was holding."""
	req = getattr(_g_tls, 'req', None)
	_g_tls.req = None
	if (req is not None) and (req.fLog is not None):
		try: req.fLog.close()
		except Exception: pass

def request():
	"""The request being answered, None if this is not a web request (the
	command line tools use parts of this package too)."""
	return getattr(_g_tls, 'req', None)

def env():
	"""The CGI variables of the request being answered.

	Use this in place of os.environ for anything that describes the request.
	Outside of a web request it is the process environment, so command line
	tools and the unit tests still work.
	"""
	req = getattr(_g_tls, 'req', None)
	if req is None:
		return os.environ
	return req.dEnv

def pout(item):
	"""Write part of the reply.  If input item is bytes, write them, if item
	is a string encode as utf-8 first"""
	if isinstance(item, str):
		item = item.encode('utf-8')

	req = getattr(_g_tls, 'req', None)
	if req is None:
		sys.stdout.buffer.write(item)
	else:
		req.out.write(item)

def flushOut():
	"""Send what has been written so far on to the client"""
	req = getattr(_g_tls, 'req', None)
	if req is None:
		sys.stdout.buffer.flush()
	else:
		req.out.flush()

##############################################################################
# Query and form values
#
# The standard library's cgi module did this job until it was removed in
# python 3.13.  Only the parts the handlers used are replaced: first-value
# lookup, key iteration and a single uploaded file.

# Request bodies are read into memory, so they need a ceiling.  Simple forms
# are small; the only large body is a stream uploaded to the validator.
MAX_FORM_BYTES   = 1024*1024
MAX_UPLOAD_BYTES = 64*1024*1024

class FormItem(object):
	"""One value from the query string or request body.

	:ivar value: the value as a string, or the raw bytes of an uploaded file
	:ivar filename: the client's name for an uploaded file, otherwise None
	:ivar file: a binary file object over an upload, otherwise None.
	   Handlers test this to tell uploads from plain values.
	"""
	__slots__ = ('value', 'filename', 'file')

	def __init__(self, value, sFilename=None):
		self.value = value
		self.filename = sFilename
		self.file = None
		if sFilename is not None:
			import io
			self.file = io.BytesIO(value)


class QueryForm(object):
	"""The parameters of one request, from the URL and from a form body.

	Query string values come first, so getfirst() prefers the URL when a key
	is given both ways.  A repeated key keeps every value; indexing returns
	the first, where cgi.FieldStorage returned a list that most callers were
	not written to expect.

	:param dEnv: the CGI variables, those of the current request if not given
	:param fIn: binary stream holding the request body, that of the current
	   request if not given
	:raises errors.QueryError: on an oversize or malformed body
	"""

	def __init__(self, dEnv=None, fIn=None):
		from urllib.parse import parse_qsl

		if dEnv is None: dEnv = env()
		self._dItems = {}  # key -> [FormItem, ...], insertion ordered

		for (sKey, sVal) in parse_qsl(
			dEnv.get('QUERY_STRING', ''), keep_blank_values=True
		):
			self._add(sKey, FormItem(sVal))

		if dEnv.get('REQUEST_METHOD', 'GET').upper() not in ('POST', 'PUT'):
			return

		# The content type is "type/subtype; param=value", let the email
		# package pick it apart since quoting rules are the same.
		from email.message import Message
		msg = Message()
		msg['content-type'] = dEnv.get('CONTENT_TYPE', '')
		sType = msg.get_content_type()
		bMulti = (sType == 'multipart/form-data')
		if (not bMulti) and (sType != 'application/x-www-form-urlencoded'):
			return

		try:
			nLen = int(dEnv.get('CONTENT_LENGTH', '') or 0)
		except ValueError:
			raise E.QueryError("Content-Length is not a number")
		if nLen <= 0:
			return
		if nLen > (MAX_UPLOAD_BYTES if bMulti else MAX_FORM_BYTES):
			raise E.QueryError("Request body of %d bytes is too large"%nLen)

		if fIn is None:
			req = request()
			if (req is not None) and (req.fIn is not None): fIn = req.fIn
			else: fIn = sys.stdin.buffer
		xBody = fIn.read(nLen)

		if not bMulti:
			for (sKey, sVal) in parse_qsl(
				xBody.decode('utf-8', 'replace'), keep_blank_values=True
			):
				self._add(sKey, FormItem(sVal))
			return

		sBound = msg.get_param('boundary')
		if not sBound:
			raise E.QueryError("multipart/form-data body has no boundary")
		self._multipart(xBody, sBound.encode('latin-1'))

	def _add(self, sKey, item):
		self._dItems.setdefault(sKey, []).append(item)

	def _multipart(self, xBody, xBound):
		"""Split a multipart/form-data body (RFC 7578) into items.

		Parts are cut out as bytes, never decoded as text, since an upload
		may be a binary das stream.  A delimiter is CRLF, two dashes and the
		boundary; prefixing the body with CRLF makes the first one match too.
		"""
		from email.message import Message

		lParts = (b'\r\n' + xBody).split(b'\r\n--' + xBound)
		for xPart in lParts[1:]:        # [0] is the preamble
			if xPart.startswith(b'--'):  # closing delimiter
				break
			(xHdrs, xSep, xData) = xPart.partition(b'\r\n\r\n')
			if not xSep:
				raise E.QueryError("Malformed multipart/form-data section")

			msg = Message()
			for xLine in xHdrs.split(b'\r\n'):
				(xName, xColon, xVal) = xLine.partition(b':')
				if xColon:
					msg[xName.decode('latin-1').strip()] = \
						xVal.decode('utf-8', 'replace').strip()

			sKey = msg.get_param('name', header='content-disposition')
			if not isinstance(sKey, str):
				continue
			sFile = msg.get_filename()
			if sFile is not None:
				self._add(sKey, FormItem(xData, sFile))
			else:
				self._add(sKey, FormItem(xData.decode('utf-8', 'replace')))

	def keys(self):
		return list(self._dItems.keys())

	def __iter__(self):
		return iter(self._dItems)

	def __len__(self):
		return len(self._dItems)

	def __contains__(self, sKey):
		return sKey in self._dItems

	def __getitem__(self, sKey):
		return self._dItems[sKey][0]

	def getfirst(self, sKey, default=None):
		"""The first value given for a key, or the default.  An uploaded
		file answers with its bytes."""
		if sKey not in self._dItems:
			return default
		return self._dItems[sKey][0].value

	def getlist(self, sKey):
		"""Every value given for a key, in the order received."""
		return [item.value for item in self._dItems.get(sKey, [])]


##############################################################################
def getScriptUrl(dConf=None):
	"""Returns an ascii string (not utf-8) that provides the portion of the
	url that leads to this script, should work for any python CGI program.

	If you are offline AND the config is given AND it has SERVER_URL set, 
	then you can also get something from that area as well, but live 
	information from environment vars always takes precedence.
	"""

	dEnv = env()

	if 'SERVER_NAME' not in dEnv:
		if dConf and ('SERVER_URL' in dConf):
			return dConf['SERVER_URL']

	sProto = 'http://'
	sPort = ''

	# Apache says HTTPS=on, other WSGI servers only give wsgi.url_scheme
	if dEnv.get('HTTPS') != None:
		if dEnv.get('HTTPS').lower() in ['1','on']:
			sProto = 'https://'
	elif dEnv.get('wsgi.url_scheme') == 'https':
		sProto = 'https://'
			
	if dEnv.get('SERVER_PORT'):
		nPort = int(dEnv.get('SERVER_PORT'))
	else:
		nPort = 80
		if sProto == 'https://':
			nPort = 443
		
	if (sProto == 'http://' and nPort != 80) or (sProto == 'https://' and nPort != 443):
		sPort = ':%d' % nPort
		
	return "%s%s%s%s"%(sProto, dEnv.get('SERVER_NAME'), sPort, dEnv.get('SCRIPT_NAME'))

##############################################################################
def getUrl():
	"""Returns the full request URL, this could fail with path parameters,
	but those have never been used around here (or most sites that I know of)
	"""
	
	sUri = env().get('PATH_INFO')
	if not sUri:
		sUri = '/'
	
	return "%s%s"%(getScriptUrl(), sUri)

def httpNextYear():
	"""Return a string representation of a date one year from now according to
	RFC 1123 (HTTP/1.1).

	This is used to set expires headers for long term items that shouldn't
	be re-downloaded over and over even though they are sent via script
	"""
	import calendar
	import datetime

	dtNow = datetime.datetime.now(datetime.timezone.utc)
	dateNow = dtNow.date()

	delta = datetime.timedelta(
		days=366 if (
			(dtNow.month >= 3 and calendar.isleap(dtNow.year+1)) or
			(dtNow.month < 3 and calendar.isleap(dtNow.year))
		) else 365
	)

	dt = dtNow + delta

	weekday = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][dt.weekday()]
	month = [
		"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
	][dt.month - 1]

	return "%s, %02d %s %04d %02d:%02d:%02d GMT" % (
		weekday, dt.day, month, dt.year, dt.hour, dt.minute, dt.second
	)

##############################################################################
# Client communication globals

# I wish there was a more reliable way to do this, for example if all
# das2 apps set a user agent string that could be known to the server.

# g_lNotDas2App = ['firefox','explorer', 'safari', 'chrome', 'edge', 'konqueror']

def isBrowser():
	#if "HTTP_USER_AGENT" not in os.environ:
	#	return False
	
	#sAgent = os.environ['HTTP_USER_AGENT'].lower()
	#
	#for sTest in g_lNotDas2App:
	#	if sAgent.find(sTest) != -1:
	#		return True

	dEnv = env()
	if "HTTP_ACCEPT" not in dEnv:
		return False
	if dEnv['HTTP_ACCEPT'].find("text/html") >= 0:
		return True
	
	return False

##############################################################################
# Printing errors in a format most useful to the client

# Only ever send one set of headers
g_bHdrSent = False

def prnCorsHdrs():
	"""
	Tell pages it's okay to get data here. CORS is just wierd, why 
	would I put pages on the public internet that scripts can't read?
	Java and C clients ignore this.  Seems like it should be the 
	opposite. That the default (no headers) mean world read.  If you
	want to restrict readers *that* should require a header.
	"""
	pout("Access-Control-Allow-Origin: *\r\n")
	pout("Access-Control-Allow-Methods: GET\r\n")
	pout("Access-Control-Allow-Headers: Content-Type, Authorization\r\n")


def dasExcept(sType, uOut, fLog=None, bHdrSent=False, sDasVer="2"):
	"""Send headers if needed, then replace error text newlines with 
	carrage-return newline pairs
	"""
	global g_bHdrSent
	
	if fLog != None:
		fLog.write(uOut)
	
	bClientIsBrowser = isBrowser()
	
	if not bHdrSent:
		prnCorsHdrs()
		if bClientIsBrowser:
			pout("Content-Type: text/plain; charset=utf-8\r\n\r\n")
		else:
			pout("Content-Type: text/vnd.das2.das2stream\r\n\r\n")
		g_bHdrSent = True
	
	# If headers were already sent before we entered this function then it
	# means we were in the middle of a response already, to be safe encode
	# the error as a das2 exception regardless of the client type
	
	if bClientIsBrowser and (not bHdrSent):
		pout(uOut)
	else:
		
		if not bHdrSent:
			if sDasVer.startswith("3"):
				sOut = "<stream version=\"3.0\" type=\"das-basic-stream\"/>\n"
				pout("|Sx||%d|%s"%(len(sOut), sOut))
			else:
				sOut = "<stream version=\"2.2\" />\n"
				pout("[00]%06d%s"%(len(sOut), sOut))

		uOut = uOut.strip()
		uOut = uOut.replace(u'\n', u'&#13;&#10;').replace(u'"', u"'")
		
		# Handle replacement of < and >
		uOut = uOut.replace(u'<', u'&lt;').replace(u'>',u'&gt;')
		
		if sDasVer.startswith("3"):
			sOut = u'<exception type="%s">\n%s\n</exception>\n'%(sType, uOut)
			pout("|Ex||%d|\n%s"%(len(sOut)+1, sOut))
		else:
			sOut = u'<exception type="%s" message="%s" />\n'%(sType, uOut)
			pout("[xx]%06d%s"%(len(sOut), sOut))
	
	flushOut()
	return 3

##############################################################################
# Error types

def serverError(fLog, uOut, bHdrSent=False, sDasVer="2"):
	if not bHdrSent:
		pout("Status: 500 Internal Server Error\r\n")
	return dasExcept('ServerError', uOut, fLog, bHdrSent, sDasVer)

def todoError(fLog, uOut, bHdrSent=False, sDasVer="2"):
	if not bHdrSent:
		pout("Status: 501 Not Implemented\r\n")
	return dasExcept('NotImplemented', uOut, fLog, bHdrSent, sDasVer)

def queryError(fLog, uOut, bHdrSent=False, sDasVer="2"):
	if not bHdrSent:
		pout("Status: 400 Bad Request\r\n")
	return dasExcept('BadRequest', uOut, fLog, bHdrSent, sDasVer)
	
def forbidError(fLog, uOut, bHdrSent=False, sDasVer="2"):
	if not bHdrSent:
		pout("Status: 403 Forbidden\r\n")
	return dasExcept('Forbidden', uOut, fLog, bHdrSent, sDasVer)

def notFoundError(fLog, uOut, bHdrSent=False, sDasVer="2"):
	if not bHdrSent:
		pout("Status: 404 Not Found\r\n")
	return dasExcept('NoSuchDataSource', uOut, fLog, bHdrSent, sDasVer)
	
	
# Taking any DasError exception and outputting the proper HTTP codes
def dasErr2HttpMsg(fLog, exp, bHdrSent=False):
	
	if isinstance(exp, E.ServerError):
		serverError(fLog, str(exp), bHdrSent)
	
	elif isinstance(exp, E.QueryError):
		queryError(fLog, str(exp), bHdrSent)
		
	elif isinstance(exp, E.TodoError):
		todoError(fLog, str(exp), bHdrSent)
	
	elif isinstance(exp, E.NotFoundError):
		notFoundError(fLog, str(exp), bHdrSent)
	
	elif isinstance(exp, E.ForbidError):
		forbidError(fLog, str(exp), bHdrSent)
	
	else:
		raise ValueError("Unknown DasError type")
	
	
##############################################################################
# Counts the log objects made by this process, see DasLogFile.__init__
_g_logCount = itertools.count(1)

class DasLogFile(object):
	"""Replicates the functionality of the prepender script for the perl server.
	"""

	def __init__(self, sDir=None, sRmtAddr="direct_invoke"):
		"""Arguments: Log directory and remote client address"""
		
		if sDir == None or not os.path.isdir(sDir):
			self._file = sys.stderr
		else:
			nSuffix = (int(time.time()) / 86400) % 3
			sLogFile = 'das2.%s_%d.log'%(sRmtAddr, nSuffix)
			sLogPath = pjoin( sDir, sLogFile)
			self._file = open(sLogPath, 'a')

		# The log viewer groups lines into requests by the time and the id
		# that follow.  A CGI process answers one request, so its process
		# id was enough.  A long lived process answers many, some within
		# the same second, so from its second request on the id is
		# "process.count".  The first stays a bare process id, which keeps
		# CGI logs looking as they always have.
		nReq = next(_g_logCount)
		self._sId = "%d"%os.getpid() if nReq == 1 else "%d.%d"%(os.getpid(), nReq)

		self.sPrefix = "%s %s"%(time.asctime(), self._sId)
		self.nLine = 0
		
	def newPrefix(self):
		self.sPrefix = "%s %s"%(time.asctime(), self._sId)
		self.nLine = 0
		
	def fileno(self):
		return self._file.fileno()
		
	def write(self, sMsg):
	
		if isinstance(sMsg, str):
			lMsg = sMsg.split(u'\n')
			
			for sLine in lMsg:
				if len(sLine.strip()) > 0:

					sOut = '[%s %4d] %s\n'%(self.sPrefix, self.nLine, sLine)
					self._file.buffer.write(sOut.encode('utf-8'))
					self.nLine += 1

		else:
			lMsg = sMsg.split(b'\n')
			
			for xLine in lMsg:
				if len(xLine.strip()) > 0:
					
					sPre = '[%s %4d] '%(self.sPrefix, self.nLine)
					self._file.buffer.write(sPre.encode('utf-8'))					
					self._file.buffer.write(xLine)
					self._file.buffer.write(b'\n')
					self.nLine += 1

		self._file.flush()

		
	def close(self):
		if self._file != sys.stderr:
			self._file.close()

# ########################################################################## #

def fileOut(fLog, lHeaders, sPath, sErrMsg=None):
	"""Send a web response that's just a single file and the headers.  If 
	the file can't be sent, then a not-found error is transmitted instead.

	Returns: 0 if everything went well, 1 otherwise
	"""

	try:
		fIn = open(sPath, 'rb')
	except:
		pout("Status: 404 Not Found\r\n")
		prnCorsHdrs()
		pout("\r\n")
		if sErrMsg:
			pout(sErrMsg)
			fLog.write("File %s not found on this server"%sPath)
		return 1
	
	try:
		sHdrs = "%s\r\n\r\n"%('\r\n'.join(lHeaders))
		pout(sHdrs)
		flushOut()

		xBytes = fIn.read(8192)
		while len(xBytes) > 0: 
			pout(xBytes)
			xBytes = fIn.read(8192)

	except Exception as e:
		# Nothing much we can do, data has already went out the door, just log it
		fLog.write(str(e))
		return 1
	
	return 0

def d2sOut(fLog, lHeaders, sPath, sErrMsg):
	"""Send a web response that just a das2 stream on disk and it's headers.
	If an error occurs, send a message as a das2 error packet
	"""

	try:
		fIn = open(sPath, 'rb')
	except:
		if not sErrMsg: sErrMsg = "File %s not found on this server"%sPath
		return notFoundError(fLog, sErrMsg)

	try: 
		sHdrs = "%s\r\n\r\n"%('\r\n'.join(lHeaders))
		pout(sHdrs)

		xBytes = fIn.read(8192)
		while len(xBytes) > 0:
			pout(xBytes)
			xBytes = fIn.read(8192)

	except Exception as e:
		# Nothing much we can do, data has already went out the door, just log it
		fLog.write(str(e))
		return 1

	return 0

# ########################################################################## #
# Unit tests:  python -m unittest dasflex.webutil.webio

import unittest

class _FakeServer(object):
	"""Stands in for a WSGI server: records what the reply was started with
	and what was written as body."""
	def __init__(self, nFailAfter=None):
		self.sStatus = None
		self.lHdrs = None
		self.lBody = []
		self.nFailAfter = nFailAfter   # refuse body writes after this many

	def startResponse(self, sStatus, lHdrs):
		self.sStatus = sStatus
		self.lHdrs = lHdrs
		return self.write

	def write(self, xData):
		if (self.nFailAfter is not None) and (len(self.lBody) >= self.nFailAfter):
			raise BrokenPipeError("client went away")
		self.lBody.append(xData)

	def body(self):
		return b''.join(self.lBody)


class TestResponse(unittest.TestCase):

	def _reply(self, lParts, nFailAfter=None):
		srv = _FakeServer(nFailAfter)
		out = Response(srv.startResponse)
		for part in lParts:
			out.write(part if isinstance(part, bytes) else part.encode('utf-8'))
		out.close()
		return srv

	def test_status_line(self):
		srv = self._reply(["Status: 404 Not Found\r\nContent-Type: text/plain\r\n\r\nnope"])
		self.assertEqual(srv.sStatus, '404 Not Found')
		self.assertEqual(srv.lHdrs, [('Content-Type', 'text/plain')])
		self.assertEqual(srv.body(), b'nope')

	def test_default_status(self):
		srv = self._reply(["Content-Type: text/html\r\n\r\n<p>hi</p>"])
		self.assertEqual(srv.sStatus, '200 OK')

	def test_pieces(self):
		# Headers that arrive a few bytes at a time, as page code writes them
		sAll = "Content-Type: text/plain\r\nX-Thing: a: b\r\n\r\nbody text"
		srv = self._reply([sAll[i:i+3] for i in range(0, len(sAll), 3)])
		self.assertEqual(srv.lHdrs, [('Content-Type', 'text/plain'), ('X-Thing', 'a: b')])
		self.assertEqual(srv.body(), b'body text')

	def test_bare_newlines(self):
		srv = self._reply(["Content-Type: text/html\n", "\n", "<html>\n\n</html>"])
		self.assertEqual(srv.sStatus, '200 OK')
		self.assertEqual(srv.body(), b'<html>\n\n</html>')

	def test_mixed_line_ends(self):
		srv = self._reply(["Content-Type: text/html\n\r\nbody"])
		self.assertEqual(srv.body(), b'body')

	def test_number_only_status(self):
		srv = self._reply(["Status: 302\r\nLocation: http://x/y\r\n\r\n"])
		self.assertEqual(srv.sStatus, '302 Found')
		self.assertEqual(srv.body(), b'')

	def test_redirect_without_status(self):
		srv = self._reply(["Location: http://x/y\r\n\r\n"])
		self.assertEqual(srv.sStatus, '302 Found')

	def test_headers_only(self):
		# No empty line at all, the reply just ends
		srv = self._reply(["Status: 204 No Content\r\nX-A: 1\r\n"])
		self.assertEqual(srv.sStatus, '204 No Content')
		self.assertEqual(srv.lHdrs, [('X-A', '1')])

	def test_connection_headers_dropped(self):
		srv = self._reply(["Connection: close\r\nContent-Type: text/plain\r\n\r\nx"])
		self.assertEqual(srv.lHdrs, [('Content-Type', 'text/plain')])

	def test_binary_body(self):
		xBody = bytes(range(256)) * 600           # more than one flush
		srv = self._reply([b"Content-Type: application/octet-stream\r\n\r\n", xBody])
		self.assertEqual(srv.body(), xBody)

	def test_not_a_header(self):
		srv = _FakeServer()
		out = Response(srv.startResponse)
		with self.assertRaises(ValueError):
			out.write(b"<html>forgot the headers</html>\n\n")
		# An error reply can follow
		self.assertTrue(out.reset())
		out.write(b"Status: 500 Internal Server Error\r\n\r\noops")
		out.close()
		self.assertEqual(srv.sStatus, '500 Internal Server Error')
		self.assertEqual(srv.body(), b'oops')

	def test_nothing_written(self):
		out = Response(_FakeServer().startResponse)
		with self.assertRaises(ValueError):
			out.close()

	def test_reset_after_headers(self):
		srv = _FakeServer()
		out = Response(srv.startResponse)
		out.write(b"Content-Type: text/plain\r\n\r\npartial")
		self.assertFalse(out.reset())             # too late, headers are out

	def test_client_gone(self):
		srv = _FakeServer(nFailAfter=1)
		out = Response(srv.startResponse)
		out.write(b"Content-Type: text/plain\r\n\r\n")
		out.write(b"first"); out.flush()
		out.write(b"second")
		with self.assertRaises(ClientGone):
			out.flush()
		with self.assertRaises(ClientGone):       # and it stays gone
			out.write(b"third")


class TestRequest(unittest.TestCase):

	def test_env_outside_request(self):
		self.assertIs(env(), os.environ)

	def test_env_and_form(self):
		import io
		xBody = b"b=2&c=3"
		dEnv = {
			'REQUEST_METHOD': 'POST', 'QUERY_STRING': 'a=1&b=0', 'SERVER_NAME': 'h.org',
			'SERVER_PORT': '8443', 'SCRIPT_NAME': '/das/server', 'PATH_INFO': '/id.txt',
			'wsgi.url_scheme': 'https', 'wsgi.input': io.BytesIO(xBody),
			'CONTENT_TYPE': 'application/x-www-form-urlencoded',
			'CONTENT_LENGTH': str(len(xBody)), 'HTTP_ACCEPT': 'text/html,*/*',
		}
		srv = _FakeServer()
		beginRequest(dEnv, srv.startResponse)
		try:
			self.assertIs(env(), dEnv)
			self.assertEqual(getUrl(), 'https://h.org:8443/das/server/id.txt')
			self.assertTrue(isBrowser())
			form = QueryForm()
			self.assertEqual(form.getfirst('a'), '1')
			self.assertEqual(form.getlist('b'), ['0', '2'])
			self.assertEqual(form.getfirst('c'), '3')
			pout("Content-Type: text/plain\r\n\r\n")
			pout("café")
			request().out.close()
		finally:
			endRequest()
		self.assertEqual(srv.body(), "café".encode('utf-8'))
		self.assertIs(env(), os.environ)

	def test_requests_do_not_cross_threads(self):
		lSeen = []
		def other():
			lSeen.append(request())
		beginRequest({'SERVER_NAME': 'x'}, _FakeServer().startResponse)
		try:
			t = threading.Thread(target=other)
			t.start(); t.join()
		finally:
			endRequest()
		self.assertEqual(lSeen, [None])


if __name__ == '__main__':
	unittest.main()
