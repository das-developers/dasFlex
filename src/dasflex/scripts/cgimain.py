#!/usr/bin/env python
"""Run the dasflex web server as a CGI script.

The server itself is the WSGI application in wsgimain.py.  CGI is the oldest
and simplest way for a web server to run a program: one new process for each
request, the request described by environment variables, the reply written
to standard output.  The standard library can present any WSGI application
that way (wsgiref.handlers.CGIHandler), so this file only has to find the
dasflex package and hand over.

CGI needs nothing from Apache but mod_cgi, at the price of starting python
and importing everything again for each request.  See wsgimain.py for the
ways to avoid that.
"""

import sys
import os.path
import os

def pout(item):
	"""If input item is bytes, write them, if item is a string
	encode as utf-8 first"""	
	if isinstance(item, str):
		sys.stdout.buffer.write(item.encode('utf-8'))
	else:
		sys.stdout.buffer.write(item)

##############################################################################
# Browser identification for use before the dasflex package is loaded

_g_BrowserAgent = ['firefox','explorer','chrome','safari','edge']

##############################################################################
# Cut down version of error handling for use before the module path is loaded

def preLoadError(sOut):
	"""Cut down error handling for use before the util modules are loaded,
	script must exit after calling this or multiple HTTP headers will be 
	emitted.
	"""
	
	sType = 'ServerError'
	
	bClientIsBrowser = False
	if "HTTP_USER_AGENT" in os.environ:
		
		sAgent = os.environ['HTTP_USER_AGENT'].lower()
	
		for sTest in _g_BrowserAgent:
			if sAgent.find(sTest) != -1:
				bClientIsBrowser = True
				break	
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


##############################################################################
# Update sys.path.  The location of the dasflex package can be given in the
# config file, so that much of the file has to be read before the package
# can be imported.  The package reads the whole file itself afterwards.

def setModulePath(sConfPath):
	"""Put the directories named by MODULE_PATH at the front of sys.path.

	A config without MODULE_PATH, or one that can't be read, is not an error
	here: the package may be installed where python finds it anyway, and
	problems with the file are reported properly by wsgimain.
	"""
	try:
		fIn = open(sConfPath, encoding='utf-8')
	except OSError:
		return

	sPath = None
	for sLine in fIn:
		sLine = sLine.split('#')[0]
		(sKey, sEq, sVal) = sLine.partition('=')
		if sEq and (sKey.strip() == 'MODULE_PATH'):
			sPath = sVal.strip(' \t\v\r\n\'"')
	fIn.close()

	if not sPath:
		return

	lDirs = sPath.split(':') # No mater the os.pathsep setting
	for sDir in lDirs:
		if os.path.isdir(sDir):
			if sDir not in sys.path:
				sys.path.insert(0, sDir)

#############################################################################
# Main

def run(sModule):
	"""Run the WSGI application found in the named module as a CGI script.

	Shared with cgilog.py, the log viewer.
	"""
	sConfPath = os.getenv("DASFLEX_CONFIG")
	if sConfPath:
		setModulePath(sConfPath)

	try:
		__import__(sModule)
		application = sys.modules[sModule].application
	except ImportError as e:
		preLoadError(
			"Error importing module '%s': %s\r\nsys.path is:\r\n%s\r\n"%(
			sModule, str(e), sys.path
		))
		return 19

	# CGIHandler builds the WSGI request from os.environ and standard input,
	# calls the application once, and writes what it produces to standard
	# output with the "Status:" line a CGI reply needs.
	from wsgiref.handlers import CGIHandler
	CGIHandler().run(application)
	return 0

def main():
	return run('dasflex.scripts.wsgimain')


##############################################################################
# Stub main for cgi

if __name__ == "__main__":
	main()
	# Return values don't matter in CGI programming.  That's unfortunate
