# make py2 code safer by preventing relative imports
from __future__ import absolute_import

import os
import sys
import time
import json

from os.path import join as pjoin

from . import errors as E

def pout(item):
	"""If input item is bytes, write them, if item is a string
	encode as utf-8 first"""	
	if isinstance(item, str):
		sys.stdout.buffer.write(item.encode('utf-8'))
	else:
		sys.stdout.buffer.write(item)
			
def flushOut():
	sys.stdout.buffer.flush()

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

	:param dEnv: the CGI environment, os.environ if not given
	:param fIn: binary stream holding the request body, stdin if not given
	:raises errors.QueryError: on an oversize or malformed body
	"""

	def __init__(self, dEnv=None, fIn=None):
		from urllib.parse import parse_qsl

		if dEnv is None: dEnv = os.environ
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

		if fIn is None: fIn = sys.stdin.buffer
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

	if 'SERVER_NAME' not in os.environ:
		if dConf and ('SERVER_URL' in dConf):
			return dConf['SERVER_URL']

	sProto = 'http://'
	sPort = ''

	if os.getenv('HTTPS') != None:
		if os.getenv('HTTPS').lower() in ['1','on']:
			sProto = 'https://'
			
	if os.getenv('SERVER_PORT'):
		nPort = int(os.getenv('SERVER_PORT'))
	else:
		nPort = 80
		if sProto == 'https://':
			nPort = 443
		
	if (sProto == 'http://' and nPort != 80) or (sProto == 'https//' and nPort != 443):
		sPort = ':%d' % nPort
		
	return "%s%s%s%s"%(sProto, os.getenv('SERVER_NAME'), sPort, os.getenv('SCRIPT_NAME'))

##############################################################################
def getUrl():
	"""Returns the full request URL, this could fail with path parameters,
	but those have never been used around here (or most sites that I know of)
	"""
	
	sUri = os.getenv('PATH_INFO')
	if sUri == None:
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

	if "HTTP_ACCEPT" not in os.environ:
		return False
	if os.environ['HTTP_ACCEPT'].find("text/html") >= 0:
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
	
	sys.stdout.flush()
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
			
		self.sPrefix = "%s %d"%(time.asctime(), os.getpid())
		self.nLine = 0
		
	def newPrefix(self):
		self.sPrefix = "%s %d"%(time.asctime(), os.getpid())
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
