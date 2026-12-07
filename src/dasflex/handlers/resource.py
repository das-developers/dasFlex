"""Default Handler for the resource file interface"""

import sys
import os.path
import mimetypes

from os.path import join as pjoin
from os.path import basename as bname

##############################################################################
def handleReq(U, sReqType, dConf, fLog, form, sPathInfo):
	"""See dasflex.handlers.intro.py for a decription of this function
	interface
	"""
	
	# Get files from either the static or catalog areas
	bStatic = sPathInfo.startswith('/static/')
	if bStatic:
		sResource = sPathInfo.replace('/static/', '', 1)
		sFile = pjoin(dConf['RESOURCE_PATH'], sResource)

	elif sPathInfo.startswith('/source/'):
		sResource = sPathInfo.replace('/source/', 'root/', 1)
		sFile = pjoin(dConf['DATASRC_ROOT'], sResource)

		# internal.json sits beside the public nodes but holds the command
		# lines, file system paths and authorization rules for a source.
		# It is the server's own business, to a client it does not exist.
		# The same goes for das1.pro, a das1 reader's command line is in it.
		if bname(sFile).lower() in ('internal.json', 'das1.pro'):
			U.webio.notFoundError(fLog, u"Resource '%s' doesn't exist"%sPathInfo)
			return 17
	else:
		U.webio.notFoundError(fLog, u"Resource '%s' doesn't exist"%sPathInfo)
		return 17

	if not os.path.isfile(sFile):
		U.webio.notFoundError(fLog, u"Resource '%s' doesn't exist"%sPathInfo)
		return 17

	if bStatic:
		U.webio.pout("Expires: %s\r\n"%U.webio.httpNextYear()) # long time-out for static
		
	# Handle our own mime types...
	tRet = U.mime.getMimeByExt(sFile)
	
	if tRet != None:
		#fLog.write("tuple->'%s'"%str(tRet))
		(sType, sContentDis, sFileExt) = tRet
		
		sOutFile = bname(sFile)	
		U.webio.pout('Content-Disposition: %s; filename="%s"\r\n'%(sContentDis, sOutFile))
	else:
		(sType, sEncode) = mimetypes.guess_type(sFile)
		if sType == None:
			U.webio.serverError(fLog, u"Unrecognized mime type for %s"%sFile)
			return 17

	U.webio.pout('Access-Control-Allow-Origin: *\r\n')
	U.webio.pout('Access-Control-Allow-Methods: GET\r\n')
	U.webio.pout('Access-Control-Allow-Headers: Content-Type\r\n')
	U.webio.pout("Content-Type: %s\r\n"%sType)
	U.webio.pout("\r\n")
		
	with open(sFile, 'rb') as fIn:
		U.webio.pout(fIn.read())
	
	return 0

