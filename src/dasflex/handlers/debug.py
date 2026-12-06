"""Debug handler: shows the server configuration and script environment.

Everything on this page helps someone probing the server (file locations,
the module path, every environment variable), so it is off unless the
administrator turns it on, and then only for the listed addresses:

   ENABLE_DEBUG     = true
   ALLOW_DEBUG_FROM = 127.0.0.1 ::1     # the default

Any other request is told the page does not exist.
"""

import os
import sys
import html

##############################################################################
def handleReq(U, sReqType, dConf, fLog, form, sPathInfo):
	"""See dasflex.handlers.intro.py for a decription of this function
	interface
	"""

	sAllow = dConf.get('ALLOW_DEBUG_FROM', '127.0.0.1 ::1')
	dEnv = U.webio.env()
	sClient = dEnv.get('REMOTE_ADDR', '')

	if (not U.misc.isTrue('ENABLE_DEBUG', dConf)) or \
	   (not U.auth.authByAddress(fLog, sClient, sAllow)):
		U.webio.notFoundError(fLog, "/debug not found")
		return 0

	# print() goes to standard output, which is only the reply under CGI
	def prn(sOut):
		U.webio.pout(sOut + '\n')

	prn("Content-Type: text/html; charset=utf-8")
	prn("")

	prn("""<!DOCTYPE html>
<html>
<title>DasFlex Enviroment</title>
<body>
<h1>DasFlex Environment</h1>

<p>Server is defined by config file: %s</p>
<p>Here's the config values</p>
"""%dConf['__file__'])

	prn("<ul>")
	lKeys = list(dConf.keys())
	lKeys.sort()
	for sKey in lKeys:
		if sKey != '__file__':
			prn("<li>%s = %s</li>"%(sKey, html.escape(str(dConf[sKey]))))
	prn("</ul>")
		
	# Under CGI these are the environment variables of the script.  Under
	# WSGI they come with the request and include the server's wsgi.* items.
	prn("<p>Here's the request environment</p>")
	prn("<ul>")
	lKeys = list(dEnv.keys())
	lKeys.sort()
	for sKey in lKeys:
		prn("<li>%s = %s</li>"%(html.escape(sKey), html.escape(str(dEnv[sKey]))))
	prn("</ul>")
	

	prn("<p>Here's the form data</p>")
	prn("<ul>")
	for sKey in form.keys():
		prn("<li>%s = %s</li>"%(html.escape(sKey), html.escape(str(form.getfirst(sKey, "None")))))
	prn("</ul>")
	
	prn("<p>Here's the python module path</p>")
	prn("<ul>")
	for item in sys.path:
		prn("<li>%s</li>"%item)
	prn("</ul>")
	
	# The process environment, not the request: this is what reader
	# programs are started with.
	prn("<p>Here's the binary path</p>")
	prn("<ul>")
	lPath = os.environ['PATH'].split(os.pathsep)
	for sPath in lPath:
		prn("<li>%s</li>"%sPath)
	prn("</ul>")
	
	prn("</body>\r\n</html>")
	
	return 0
