#!/usr/bin/env python3
"""A small web server for looking at dasFlex from the source tree.

Runs the CGI programs in src/dasflex/scripts for each request, the way
Apache does, so edits to the python sources and to the static files show up
on the next page load without building or installing a wheel.

   test_srv/bin/python test/dev_server.py

then visit  http://localhost:8101/das/server

This is a development aid.  It binds to the loopback interface by default
and has had no hardening at all, do not expose it to a network.

Why not ``python -m http.server --cgi``?  That handler was deprecated in
python 3.13 and is removed in 3.15, and it can't map a URL path onto a
script that lives outside the document root.

With -w the server is run the other way it can be deployed: as a WSGI
application inside this one long lived process, answering one request at a
time.  That is the mode to use when checking that nothing leaks from one
request into the next.  Python sources are then only read at startup, so
restart after an edit.
"""

import argparse
import os
import shutil
import subprocess
import sys

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from os.path import join as pjoin
from os.path import abspath, dirname

g_sProjDir = dirname(dirname(abspath(__file__)))

# URL prefix -> script under src/dasflex/scripts.  Longest prefix first.
g_lRoutes = [
	('/das/server', 'cgimain.py'),
	('/das/log',    'cgilog.py'),
]

# Filled in by main()
g_dCfg = {'conf':None, 'python':sys.executable}


def derivedConf(sBaseConf, sOutDir, sUrl, sQueue=None):
	"""Copy a server config, re-pointing it at the source tree.

	The scripts put every MODULE_PATH directory at the front of sys.path, in
	order, so the last one listed wins.  Listing src/ last makes the working
	sources shadow the dasflex package installed in the venv, while das3 and
	the other dependencies still come from the venv.

	:returns: path of the config file written
	"""
	sSrc = pjoin(g_sProjDir, 'src')
	dOver = {
		'DATASRC_ROOT':  '"%s"'%pjoin(sOutDir, 'catalog'),
		'RESOURCE_PATH': '"%s"'%pjoin(sSrc, 'dasflex', 'root', 'static'),
		'SERVER_URL':    '"%s/das/server"'%sUrl,
		'VIEW_LOG_URL':  '"%s/das/log"'%sUrl,
		# Without a log directory requests are logged to this terminal and
		# the log viewer has nothing to show.
		'LOG_PATH':      '"%s"'%pjoin(sOutDir, 'log'),
		# Follows the log directory, the base config names test_srv's
		'TMP_PATH':      '"%s"'%pjoin(sOutDir, 'log', 'tmp'),
		# A cache per port as well.  Cached blocks do not depend on the
		# port, but a test that expects an empty cache should get one.
		'CACHE_ROOT':    '"%s"'%pjoin(sOutDir, 'cache'),
	}
	if sQueue:
		dOver['WORK_QUEUE_CONN'] = sQueue
	os.makedirs(pjoin(sOutDir, 'log'), exist_ok=True)

	lOut = []
	with open(sBaseConf, 'r', encoding='utf-8') as fIn:
		for sLine in fIn:
			sKey = sLine.split('=')[0].strip()
			if sKey == 'MODULE_PATH':
				sVal = sLine.split('=', 1)[1].strip().strip('"\'')
				sLine = 'MODULE_PATH = "%s:%s"\n'%(sVal, sSrc)
			elif sKey in dOver:
				sLine = '%s = %s\n'%(sKey, dOver.pop(sKey))
			elif sKey in ('PASSWD_FILE', 'GROUP_FILE'):
				# A fresh server root has only passwd.example and
				# group.example (login testuser, password test).  Fall
				# back to those so the Examples/Auth source can be tried.
				sVal = sLine.split('=', 1)[1].strip().strip('"\'')
				if (not os.path.isfile(sVal)) and os.path.isfile(sVal + '.example'):
					sLine = '%s = "%s.example"\n'%(sKey, sVal)
			lOut.append(sLine)

	for sKey in dOver:
		lOut.append('%s = %s\n'%(sKey, dOver[sKey]))

	os.makedirs(sOutDir, exist_ok=True)
	sOut = pjoin(sOutDir, 'dasflex.conf')
	with open(sOut, 'w', encoding='utf-8') as fOut:
		fOut.writelines(lOut)
	return sOut


def buildCatalog(sConf, sBaseConf):
	"""Import the test DSDF files into a catalog made for this server's URL.

	Catalog nodes hold absolute URLs, fixed when a source is imported, and
	the form pages follow them.  The catalog under test_srv was made for
	http://localhost/das/server, so its links miss a server on another port.

	:returns: True if both catalog tools exited without error
	"""
	sSrc = pjoin(g_sProjDir, 'src')
	dEnv = dict(os.environ)
	dEnv['PYTHONPATH'] = sSrc + os.pathsep + dEnv.get('PYTHONPATH', '')

	# The same inputs 'make test_dsdf' uses: the DSDFs under test/ and the
	# example sources dasflex_mkroot installed.
	lInputs = [
		pjoin(g_sProjDir, 'test'),
		pjoin(dirname(dirname(sBaseConf)), 'dsdf'),
	]
	for sDir in lInputs:
		if not os.path.isdir(sDir): continue
		lCmd = [g_dCfg['python'], '-m', 'dasflex.scripts.cimport', '-I', '-c', sConf, '-d', sDir]
		sys.stderr.write("Run: %s\n"%' '.join(lCmd[1:]))
		if subprocess.call(lCmd, env=dEnv, cwd=g_sProjDir) != 0:
			return False

	lCmd = [g_dCfg['python'], '-m', 'dasflex.scripts.cupdate', '-c', sConf]
	sys.stderr.write("Run: %s\n"%' '.join(lCmd[1:]))
	return subprocess.call(lCmd, env=dEnv, cwd=g_sProjDir) == 0


class CgiHandler(BaseHTTPRequestHandler):
	"""Hand each request to a CGI script and relay its output as it arrives."""

	# HTTP/1.0 responses end when the connection closes.  That lets a data
	# stream of unknown length pass straight through with no chunk framing.
	protocol_version = 'HTTP/1.0'

	def do_GET(self):     self._run()
	def do_POST(self):    self._run()
	def do_OPTIONS(self): self._run()
	def do_HEAD(self):    self._run()

	def _route(self):
		(sPath, _, sQuery) = self.path.partition('?')
		for (sPrefix, sScript) in g_lRoutes:
			if sPath == sPrefix or sPath.startswith(sPrefix + '/'):
				return (sPrefix, sScript, sPath[len(sPrefix):], sQuery)
		return (None, None, None, None)

	def _run(self):
		(sPrefix, sScript, sPathInfo, sQuery) = self._route()
		if sPrefix is None:
			if self.path in ('/', '/das', '/das/'):
				self.send_response(302)
				self.send_header('Location', '/das/server')
				self.end_headers()
			else:
				self.send_error(404, "Try /das/server")
			return

		# The CGI/1.1 variables the dasflex scripts read (RFC 3875)
		dEnv = dict(os.environ)
		dEnv.update({
			'DASFLEX_CONFIG':  g_dCfg['conf'],
			'GATEWAY_INTERFACE': 'CGI/1.1',
			'REQUEST_METHOD':  self.command,
			'SCRIPT_NAME':     sPrefix,
			'PATH_INFO':       sPathInfo,
			'QUERY_STRING':    sQuery,
			'SERVER_NAME':     self.server.server_address[0],
			'SERVER_PORT':     str(self.server.server_address[1]),
			'SERVER_PROTOCOL': self.request_version,
			'REMOTE_ADDR':     self.client_address[0],
		})
		# The bind address is not what the browser typed, prefer its Host
		sHost = self.headers.get('Host')
		if sHost:
			dEnv['SERVER_NAME'] = sHost.split(':')[0]

		for sKey in ('PATH_INFO',):
			if dEnv[sKey] == '': del dEnv[sKey]

		if self.headers.get('Content-Type'):
			dEnv['CONTENT_TYPE'] = self.headers['Content-Type']
		nBody = int(self.headers.get('Content-Length') or 0)
		if nBody > 0:
			dEnv['CONTENT_LENGTH'] = str(nBody)

		# Every other request header arrives as HTTP_UPPER_CASE.  Apache
		# holds back Authorization unless told otherwise (CGIPassAuth On);
		# here it is passed so password protected sources can be tried.
		for (sHdr, sVal) in self.headers.items():
			sVar = 'HTTP_' + sHdr.upper().replace('-', '_')
			if sVar in ('HTTP_CONTENT_TYPE', 'HTTP_CONTENT_LENGTH'):
				continue
			dEnv[sVar] = sVal

		xBody = self.rfile.read(nBody) if nBody > 0 else b''

		sScriptPath = pjoin(g_sProjDir, 'src', 'dasflex', 'scripts', sScript)
		proc = subprocess.Popen(
			[g_dCfg['python'], sScriptPath], env=dEnv,
			stdin=subprocess.PIPE, stdout=subprocess.PIPE
		)
		try:
			if xBody:
				proc.stdin.write(xBody)
			proc.stdin.close()
			self._relay(proc)
		except (BrokenPipeError, ConnectionResetError):
			pass                       # the browser went away mid-stream
		finally:
			if proc.poll() is None:
				proc.kill()
			proc.wait()

	def _relay(self, proc):
		"""Turn CGI output into an HTTP response.

		A CGI script writes header lines, a blank line, then the body.  The
		one special header is "Status:", which carries the response code;
		without it the code is 200.
		"""
		nStatus = 200
		sReason = 'OK'
		lHdrs = []
		while True:
			xLine = proc.stdout.readline()
			if xLine in (b'\r\n', b'\n', b''):
				break
			sLine = xLine.decode('latin-1').rstrip('\r\n')
			(sName, _, sVal) = sLine.partition(':')
			sVal = sVal.strip()
			if sName.lower() == 'status':
				lStat = sVal.split(None, 1)
				nStatus = int(lStat[0])
				sReason = lStat[1] if len(lStat) > 1 else ''
			else:
				lHdrs.append((sName, sVal))

		if (not lHdrs) and (nStatus == 200):
			self.send_error(500, "CGI script sent no headers, see the terminal")
			return

		self.send_response(nStatus, sReason)
		for (sName, sVal) in lHdrs:
			self.send_header(sName, sVal)
		self.end_headers()

		if self.command == 'HEAD':
			return
		shutil.copyfileobj(proc.stdout, self.wfile, 65536)
		self.wfile.flush()


def wsgiServer(opts):
	"""Make a server that runs the dasflex WSGI application in this process.

	wsgiref is the WSGI server from the standard library.  It is single
	threaded: a long download holds up every other request until it is done.
	Production servers get around that with a pool of processes.
	"""
	from wsgiref.simple_server import make_server, WSGIRequestHandler

	# Stand in for "SetEnv DASFLEX_CONFIG" and for MODULE_PATH, which only
	# the CGI script reads.
	os.environ['DASFLEX_CONFIG'] = g_dCfg['conf']
	if not opts.installed:
		sys.path.insert(0, pjoin(g_sProjDir, 'src'))
	from dasflex.scripts.wsgimain import application
	from dasflex.scripts import wsgilog

	# URL prefix -> application, in the order of g_lRoutes
	lApps = [(g_lRoutes[0][0], application), (g_lRoutes[1][0], wsgilog.application)]

	def mounted(dEnv, fStartResponse):
		"""Do what "WSGIScriptAlias /das/server ..." does in Apache: split
		the URL path into the part that selects the application
		(SCRIPT_NAME) and the part the application gets to see (PATH_INFO).
		"""
		sPath = dEnv.get('PATH_INFO', '')
		for (sPrefix, fApp) in lApps:
			if (sPath == sPrefix) or sPath.startswith(sPrefix + '/'):
				dEnv['SCRIPT_NAME'] = sPrefix
				dEnv['PATH_INFO'] = sPath[len(sPrefix):]
				# The bind address is not what the browser typed, prefer its Host
				if dEnv.get('HTTP_HOST'):
					dEnv['SERVER_NAME'] = dEnv['HTTP_HOST'].split(':')[0]
				return fApp(dEnv, fStartResponse)

		if sPath in ('/', '/das', '/das/'):
			fStartResponse('302 Found', [('Location', lApps[0][0])])
			return []
		fStartResponse('404 Not Found', [('Content-Type', 'text/plain')])
		return [("Try %s\n"%lApps[0][0]).encode('utf-8')]

	class Quiet(WSGIRequestHandler):
		# One line per request on the terminal is noise next to the
		# server's own log, keep only the errors.
		def log_request(self, *args, **kwargs): pass

	return make_server(opts.bind, opts.port, mounted, handler_class=Quiet)


def main():
	psr = argparse.ArgumentParser(description=__doc__.split('\n')[0])
	psr.add_argument('-c', '--config', metavar='FILE',
		default=pjoin(g_sProjDir, 'test_srv', 'etc', 'dasflex.conf'),
		help="server config to start from (default: test_srv/etc/dasflex.conf)")
	psr.add_argument('-b', '--bind', default='127.0.0.1',
		help="interface to listen on (default: 127.0.0.1)")
	psr.add_argument('-p', '--port', type=int, default=8101)
	psr.add_argument('-r', '--rebuild', action='store_true',
		help="import the test DSDF files again, the catalog is otherwise "
		     "only built the first time a port is used")
	psr.add_argument('-i', '--installed', action='store_true',
		help="use the config as given, so the dasflex package installed "
		     "in the venv is served instead of the source tree")
	psr.add_argument('-w', '--wsgi', action='store_true',
		help="run the server as a WSGI application inside this process "
		     "instead of starting a CGI script for each request")
	psr.add_argument('-q', '--queue', metavar='HOST:PORT:DB',
		help="redis connection for the work queue, in place of the one in "
		     "the config.  Tests use a database number of their own.")
	opts = psr.parse_args()

	if not os.path.isfile(opts.config):
		sys.stderr.write("No config at %s, run 'make test_srv' first\n"%opts.config)
		return 13

	sUrl = 'http://localhost:%d'%opts.port
	if opts.installed:
		g_dCfg['conf'] = opts.config
	else:
		# One work area per port, since the port is part of every catalog URL
		sWork = pjoin(g_sProjDir, 'tmp', 'dev_server', str(opts.port))
		g_dCfg['conf'] = derivedConf(opts.config, sWork, sUrl, opts.queue)
		sCat = pjoin(sWork, 'catalog')
		if opts.rebuild and os.path.isdir(sCat):
			shutil.rmtree(sCat)
		if not os.path.isdir(sCat):
			if not buildCatalog(g_dCfg['conf'], opts.config):
				sys.stderr.write("Catalog build failed, see above\n")
				return 14

	if opts.wsgi:
		srv = wsgiServer(opts)
	else:
		srv = ThreadingHTTPServer((opts.bind, opts.port), CgiHandler)
	sys.stderr.write("Config:  %s\nServing: %s/das/server as %s\n(Ctrl-C to stop)\n"%(
		g_dCfg['conf'], sUrl, "WSGI, in this process" if opts.wsgi else "CGI"))
	try:
		srv.serve_forever()
	except KeyboardInterrupt:
		sys.stderr.write("\n")
	return 0


if __name__ == '__main__':
	sys.exit(main())
