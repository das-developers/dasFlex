"""The activity log viewer as a WSGI application.

Shows the log of recent requests from one address, by default the address
of whoever is asking.  It is how a user finds out why a query failed, and
the first place to look when testing a server.

This is a second, small application beside the main one in wsgimain.py,
with its own URL (VIEW_LOG_URL in the server config).  Under mod_wsgi it
gets its own alias in the same process group::

   WSGIScriptAlias /das/log /path/to/server_root/dasflex_log.wsgi

where dasflex_log.wsgi is the single line::

   from dasflex.scripts.wsgilog import application

To run it as a CGI script see cgilog.py.
"""

import os
import re
import html
import os.path
from os.path import join as pjoin

from dasflex import webutil as U
from dasflex.scripts import wsgimain

pout = U.webio.pout

DAYS="(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
MONTHS="(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
TIME=r"\d\d:\d\d:\d\d"
# Fields: day, time, year, request id, line number.  The id is a process id,
# with ".count" added by processes that answer more than one request.
PREFIX=re.compile(r"\[(%s %s [ \d]\d) (%s) (\d{4}) (\d+(?:\.\d+)?)\s+\d+\](.+)"%(DAYS,MONTHS,TIME))


##############################################################################
def error(sText):
	pout("Content-Type: text/plain; charset=utf-8\r\n\r\n")
	pout(sText)

##############################################################################
# One request
##############################################################################
def _handle(req):
	"""Answer one request, writing the reply with webio.pout()."""
	dEnv = req.dEnv

	dConf = wsgimain.requestConf(req)
	if dConf is None:
		return 13

	if 'LOG_PATH' not in dConf:
		error(u"Can't locate das2 service log files, set the LOG_PATH "+\
		       u"value in %s."%(dConf['__file__']))
		return 13

	
	sViewLogUrl = U.webio.getScriptUrl()
	sMainSrvUrl = 'server'
	if 'SERVER_URL' in dConf:
		sMainSrvUrl = dConf['SERVER_URL']

	# TODO: filter type content

	form = U.webio.QueryForm()

	sType = form.getfirst('type', 'das2')
	sClient = dEnv.get("REMOTE_ADDR", '')
	ip = form.getfirst('ip', sClient)

	# Both values become part of a log file name, so they may hold nothing
	# that could step out of the log directory or name some other file.
	if (not re.fullmatch(r'[A-Za-z0-9]{1,16}', sType)) or \
	   (not re.fullmatch(r'[0-9A-Fa-f:.]{2,45}', ip)):
		pout("Status: 400 Bad Request\r\n")
		error(u"Bad log type or address")
		return 14

	# Anyone may look at, and clear, the record of their own requests.  It
	# is how users see why a query failed.  Another address's record is for
	# the hosts in VIEW_LOG_ALLOW only.
	if ip != sClient:
		fLog = U.webio.DasLogFile()
		if not U.auth.authByAddress(fLog, sClient, dConf.get('VIEW_LOG_ALLOW', '')):
			pout("Status: 403 Forbidden\r\n")
			error(u"Viewing the activity of other addresses is not allowed from %s"%sClient)
			return 15

	if 'action' in form:
		if form.getfirst('action') == 'deleteAll':
			deleteAll(dConf['LOG_PATH'], sType,ip)
			
			if "ip" in form:
				sViewLogUrl += '?ip=' + ip
			pout('Status: 302\r\n')
			pout('Location: %s\r\n\r\n'%sViewLogUrl)
			return 0
			

	dRequests = {}
	lFiles = []
	for i in range(0,3):
		try:
			lFiles.append( pjoin(dConf['LOG_PATH'], "%s.%s_%d.log"%(sType, ip, i)) )
			processFile(lFiles[i], dRequests)
		except:
			pass
		
	dReplace = {
		'log-script':sViewLogUrl, 'main-script':sMainSrvUrl, 
		'server-sig':dEnv.get('SERVER_SIGNATURE', ''),
		'files':lFiles,
		# Static files belong to the main server, not to this script's URL
		'lockup':U.page.lockup(dConf, sMainSrvUrl),
		'logo':U.page.staticUrl(dConf, 'logo.png', sMainSrvUrl)
	}
	
	# Get replacement parameters for HTML text output
	if 'SITE_TITLE' in dConf:
		dReplace['site-id'] = dConf['SITE_TITLE']
	else:
		dReplace['site-id'] = "Set SITE_TITLE in %s"%dConf['__file__']

	if 'SERVER_ID' in dConf:
		dReplace['server-id'] = dConf['SERVER_ID'].upper()
	else:
		dReplace['server-id'] = "{Set SERVER_ID in %s}"%dConf['__file__']
	

	dReplace['css-link'] = U.page.staticUrl(
		dConf, dConf.get('STYLE_SHEET', 'dasflex.css'), sMainSrvUrl
	)
		
	if 'CONTACT_EMAIL' in dConf:
		dReplace['contact-email'] = dConf['CONTACT_EMAIL']
	else:
		dReplace['contact-email'] = "update&#45;dasflex&#46;conf&#64;nowhere&#45;ed&#117;"

	if 'CONTACT_URL' in dConf:
		dReplace['contact-url'] = dConf['CONTACT_URL']
	else:
		dReplace['contact-url'] = "https://update-dasflex.conf.nowhere.edu/~someone/"
	
	pout("Content-Type: text/html; charset=utf-8\r\n")
	pout("Cache-Control: no-cache\r\n\r\n")
	
	pout("""<!DOCTYPE html>
<html>
<head>
   <title>%(site-id)s</title>
   <link rel="stylesheet" type="text/css" media="screen" href="%(css-link)s" />
</head>
<body>
<div class="header">
	<div class="hdr_left">
		<a href="%(main-script)s/">
		<img src="%(logo)s" alt="%(server-id)s" width="70" height="70" >
		</a>
	</div>
	<div class="hdr_center">
	%(server-id)s, a Das 3 Server
	<h1>%(site-id)s</h1>
	</div>
	<div class="hdr_right">
%(lockup)s
	</div>
	<br> <br>
</div>
"""%dReplace)
		
	
	pout('<div class="navlinks"> &nbsp; <b>Actions:</b>')
	pout('  <a href="%(main-script)s">%(server-id)s top</a>'%dReplace)
	for k in sorted(dRequests.keys(), key=lambda s: s[3:]):
		pout('<a href="#%s">View %s</a>'%(k,k))
	pout('<a class="caution" href="?action=deleteAll">Delete All</a>')
	pout('</div>')
	
	if len(dRequests.keys()) > 0:
		for key in sorted(dRequests.keys(), key=lambda s: s[3:]):
			oneDay(ip,key,dRequests[key])
	else:
		pout('''
	<div class="day">
		<div class="dayheader">
		  Request logs are empty for type %(type)s and IP %(ip)s, checked:
		  <pre>
'''%{'ip':ip, 'type':sType})
		for i in range(0,3):
			pout("%s\n"%os.path.basename(lFiles[i]))

		pout('''
</pre>
	   </div>
	</div>
''')
	
		
	pout("""
<div class="footer">
  	<address>
		<a href="%(contact-url)s"> %(contact-email)s </a> 
	</address>
  <div>More information about das2 can be found at:
  <a href="https://das2.org/">https://das2.org/</a>.</div>
  <div>%(server-sig)s</div>
</div>"""%dReplace)

	pout("""
</body>
</html>
"""%dReplace)
	
	return 0

##############################################################################
# Read one file
##############################################################################
def deleteAll(sLogDir, sType,ip):
	files=[
		pjoin(sLogDir, '%s.%s_0.log'%(sType,ip)),
		pjoin(sLogDir, '%s.%s_1.log'%(sType,ip)),
		pjoin(sLogDir, '%s.%s_2.log'%(sType,ip)),
	]
	
	fOut = open("%s/das2.%s_loghndlr.log"%(sLogDir, ip), "w")
	fOut.write("Removing %s"%files)
	fOut.close()

	for f in files:
		if os.path.exists(f):
			os.remove(f)

##############################################################################
# Read one file
##############################################################################
def processFile(sFile, dRequests):
	fd = open(sFile, "r")
	#pout('<p>Opened %s\n</p><pre>'%sFile)
	for line in fd:
		#pout(line)
		m = PREFIX.match(line)
		if m == None:
			#pout('>>>>no match\n')
			continue
		#pout('>>>match\n')

		key1 = "%s %s"%(m.group(1),m.group(3))
		key2 = "%s %s"%(m.group(2),m.group(4))
		if key1 in dRequests:
			day=dRequests[key1]
			if key2 in day:
				day[key2].append(m.group(5))
			else:
				day[key2] = [m.group(5)]
		else:
			dRequests[key1] = {key2: [m.group(5)]}

##############################################################################
# Output one day
##############################################################################

def oneDay(ip,title,day):

	pout('''
	<div class="day">
		<div class="dayheader">
		  <a name="%(date)s">Request log for IP %(ip)s for %(date)s</a>
	   </div>
'''%{'date':title,'ip':ip})
	
	for key in sorted(day.keys()):
		oneRequest(key,day[key])
		
	pout('''
	</div>
''')

##############################################################################
# Output one request section
##############################################################################
def oneRequest(title,info):

	pout('''
	<div class="request">
		<h3>%(time)s</h3>
		<pre class="request">
'''%{'time':title})

	# Log lines hold request text sent by clients, show it as text
	for line in info:
		pout("%s\n"%html.escape(line, quote=False))
		
	pout('''
		</pre>
	</div>
''')

##############################################################################
# The WSGI entry point

def application(dEnv, fStartResponse):
	"""Answer one request.  This is the function a WSGI server calls."""
	return wsgimain.runRequest(dEnv, fStartResponse, _handle)
