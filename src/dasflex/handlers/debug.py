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
	sClient = os.environ.get('REMOTE_ADDR', '')

	if (not U.misc.isTrue('ENABLE_DEBUG', dConf)) or \
	   (not U.auth.authByAddress(fLog, sClient, sAllow)):
		U.webio.notFoundError(fLog, "/debug not found")
		return 0

	print("Content-Type: text/html; charset=utf-8")
	print("")

	print("""<!DOCTYPE html>
<html>
<title>DasFlex Enviroment</title>
<body>
<h1>DasFlex Environment</h1>

<p>Server is defined by config file: %s</p>
<p>Here's the config values</p>
"""%dConf['__file__'])

	print("<ul>")
	lKeys = list(dConf.keys())
	lKeys.sort()
	for sKey in lKeys:
		if sKey != '__file__':
			print("<li>%s = %s</li>"%(sKey, html.escape(str(dConf[sKey]))))
	print("</ul>")
		
	print("<p>Here's the script environment</p>")
	print("<ul>")
	lKeys = list(os.environ.keys())
	lKeys.sort()
	for sKey in lKeys:
		print("<li>%s = %s</li>"%(html.escape(sKey), html.escape(os.getenv(sKey, ''))))
	print("</ul>")
	

	print("<p>Here's the form data</p>")
	print("<ul>")
	for sKey in form.keys():
		print("<li>%s = %s</li>"%(html.escape(sKey), html.escape(str(form.getfirst(sKey, "None")))))
	print("</ul>")
	
	print("<p>Here's the python module path</p>")
	print("<ul>")
	for item in sys.path:
		print("<li>%s</li>"%item)
	print("</ul>")
	
	print("<p>Here's the binary path</p>")
	print("<ul>")
	lPath = os.environ['PATH'].split(os.pathsep)
	for sPath in lPath:
		print("<li>%s</li>"%sPath)
	print("</ul>")
	
	print("</body>\r\n</html>")
	
	return 0
