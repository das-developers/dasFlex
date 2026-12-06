"""Default logo request handler"""

import glob
import sys
import mimetypes

from dasflex.webutil import webio

##############################################################################
def pout(sOut):
	webio.pout(sOut)
	webio.pout('\r\n')

##############################################################################
def handleReq(U, sReqType, dConf, fLog, form, sPathInfo):
	"""See dasflex.handlers.intro.py for a decription the handler
	interface
	"""
	
	pout = U.webio.pout
	
	if 'SITE_TITLE' in dConf and len(dConf['SITE_TITLE'].strip()) > 0:
		pout('Access-Control-Allow-Origin: *\r\n')
		pout('Access-Control-Allow-Methods: GET\r\n')
		pout('Access-Control-Allow-Headers: Content-Type\r\n')
		pout("Content-Type: text/plain; charset=utf-8\r\n\r\n")
		pout("%s\r\n"%dConf['SITE_TITLE'])
		return 0

	U.webio.serverError(fLog, u"Bad Server Configuration, SITE_TITLE missing")
	return 17
	

	
