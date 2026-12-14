"""Utilities to help with page display for browser based das2 server users"""

import os
import sys
import os.path
from os.path import join as pjoin
import json

from . import webio

##############################################################################
def pout(sOut):
	webio.pout(sOut)
	webio.pout('\r\n')

# ########################################################################## #
def staticUrl(dConf, sFile, sBaseUrl=None):
	"""The address of a file in the static directory, stamped with the time
	the file last changed.

	Static files are served with a one year expiry, so a browser that has
	one will not ask for it again.  Putting the file's change time in the
	link makes an edited file a new URL, which is fetched.  Use this for
	anything a site is likely to replace: the style sheet, logos.

	:param sBaseUrl: the main server's URL, for pages that are not served
	   from it (the log viewer).  By default the URL of the running script.
	"""
	if sBaseUrl is None: sBaseUrl = webio.getScriptUrl()
	sUrl = "%s/static/%s"%(sBaseUrl, sFile)
	try:
		sUrl += "?v=%d"%int(os.path.getmtime(pjoin(dConf['RESOURCE_PATH'], sFile)))
	except (OSError, KeyError):
		pass
	return sUrl

def head(dConf, sTitle=None):
	"""Write the doctype, the opening html tag and the whole head element.

	One place for what every page needs: the character set, the viewport
	line that makes phones lay the page out at their own width instead of
	shrinking a desktop layout, and the site's style sheet.

	:param sTitle: text for the browser tab, SITE_TITLE if not given.  Give
	   it html-escaped.
	"""
	if not sTitle:
		sTitle = dConf.get('SITE_TITLE', 'das data server')

	sCssLink = staticUrl(dConf, dConf.get('STYLE_SHEET', 'dasflex.css'))

	pout('''<!DOCTYPE html>
<html lang="en">
<head>
   <meta charset="utf-8">
   <meta name="viewport" content="width=device-width, initial-scale=1">
   <title>%s</title>
   <link rel="stylesheet" type="text/css" href="%s" />
</head>'''%(sTitle, sCssLink))

# ########################################################################## #

def header(dConf, fLog, sTitle=None): 
	"""Write a div with CSS class 'header'
		the div will contain 3 sub divs: hdr_left, hdr_center, hdr_right
	"""
	
	dReplace = {'script':webio.getScriptUrl(), 'lockup':lockup(dConf)}
	
	if sTitle:
		dReplace['SITE_TITLE'] = sTitle
	elif 'SITE_TITLE' in dConf:
		dReplace['SITE_TITLE'] = dConf['SITE_TITLE']
	else:
		dReplace['SITE_TITLE'] = "Set SITE_TITLE in %s"%dConf['__file__']

	if 'SERVER_ID' in dConf:
		sServerId = dConf['SERVER_ID'].upper()
	else:
		sServerId = "{Set SERVER_ID in %s}"%dConf['__file__']
	dReplace['SERVER_ID'] = sServerId

	dReplace['SERVER_VER'] = "Das2/3"
	
	pout('''	
<div class="header">
	<div class="hdr_left">
		<a href="%(script)s/">
		<img src="%(script)s/static/logo.png" alt="%(SERVER_ID)s" >
		</a>
	</div> 
	<div class="hdr_center">
	%(SERVER_ID)s, a %(SERVER_VER)s Server
	<h1>%(SITE_TITLE)s</h1>
	</div>
	<div class="hdr_right">
%(lockup)s
	</div>
</div>
'''%dReplace)

##############################################################################
def allowViewLog(dConf, fLog, sIP):
	"""Check the config and see if sIP is allowed to view log files"""
	
	fLog.write("   WARNING: dasflex.util.page.allowViewLog not implemented, always says yes")
	
	return True

# ########################################################################## #

def _unquote(sVal):
	if (len(sVal) > 0) and (sVal[0] == '"') and (sVal[-1] == '"'):
		sVal = sVal[1:-1]
	return sVal.replace('""','"')

def _parseCatRows(lRows):
	"""Handle CSV escapes etc. to parse a row of csv data.  if it's not a 
	catalog item, ignore it.  This is the tightest CSV parser I've seen,
	should prob post it somewhere for closer inspection.
	"""
	llOut = []

	for sRow in lRows:
		lRow = []
		bInQuote = False
		iBeg = 0
		iEnd = 0
		nLen = len(sRow)
		while(iEnd < nLen):
		
			if (sRow[iEnd] == ',') and (not bInQuote):
				lRow.append( _unquote(sRow[iBeg:iEnd]) )
				iBeg = iEnd + 1

			elif sRow[iEnd] == '"':
				bInQuote = not bInQuote

			iEnd += 1

		# Handle last item
		lRow.append(_unquote(sRow[iBeg:iEnd]))

		# Ignore stuff I don't care about
		if (len(lRow) > 1) and (len(lRow[0]) > 0) and (lRow[1] in ('Catalog','SourceSet')):
			llOut.append(lRow)

	return llOut


def pullNavItems(dConf):
	""" Get a list of side name items based off the nodes.csv file  Reading
	this one file is faster then looking at a lot of disk locations.
	Args:
		dConf - Server config (could be cashed)

	Returns list( (sName, nIndent, sUrl) ): 
		A list of navigation items that should be around 20 items long
	"""

	LOCAL_ID  = 0
	TYPE      = 1
	TITLE     = 2
	URL       = 3
	ITEM_MIME = 4
	PROV_MIME_0 = 5

	sNodes = pjoin(dConf['DATASRC_ROOT'], 'nodes.csv')
	if not os.path.isfile(sNodes):
		return []
		
	with open(sNodes, 'r') as fIn:
		lRows = [s.strip() for s in fIn.read().split('\n')]
	
	llRows = _parseCatRows(lRows)  # pull out the catalog items

	dLevels = {}                   # key = level, val = count
	for i in range(len(llRows)):
		lRow = llRows[i]

		iLevel = lRow[LOCAL_ID].count('/')
		if iLevel in dLevels: dLevels[iLevel] += 1
		else: dLevels[iLevel] = 1

	if len(dLevels) == 0:  # No data sources !!!
		return []

	nMaxCatLevels = max(dLevels.keys()) + 1
	lLevels = [0]*(nMaxCatLevels)  # Make into a list
	for i in range(nMaxCatLevels):
		lLevels[i] = dLevels[i]

	# How far can I go down the list and be less than 40 ?
	iMaxPrnLevel = -1
	nTotal = 0
	
	for i in range(len(lLevels)):
		if lLevels[i] + nTotal < 50:
			iMaxPrnLevel += 1
			nTotal += lLevels[i]
		else:
			break

	# Always show at least the first level no matter how crazy big it is
	if iMaxPrnLevel < 0: iMaxPrnLevel = 0 

	# Now Build the output down to level X
	lOut = []
	for i in range(len(llRows)):
		lRow = llRows[i]
		iLevel = lRow[LOCAL_ID].count('/')
		if iLevel > iMaxPrnLevel:
			continue

		#print(lRow)
		sPage = lRow[URL].replace('.json','.html')
		lOut.append( (lRow[LOCAL_ID].split('/')[-1], iLevel, sPage) )

	return lOut

# ########################################################################## #

def sidenav(dConf, fLog, bAddExtra=False):
	"""Write a div with CSS class 'nav' that includes the upper two levels
	of the data source hierarchy.

	Args:
		dConf - The server configuration file
		fLog  - A file-like object
		bAddExtra - If true extra logo's etc. are added.  This is useful when
		   a page header is not output.

	This div should be written inside your "main" div, before the central 
	'article' div is written
	"""
	
	sScriptUrl = webio.getScriptUrl()

	sValidationNav = ""
	if 'ENABLE_VALIDATOR' in dConf:
		sVal = dConf['ENABLE_VALIDATOR']
		if sVal.lower() in ('1','true'):
			sValidationNav = '<a href="%s/verify">Stream Validator</a>'%sScriptUrl

	sViewLogNav = ""
	if 'VIEW_LOG_URL' in dConf:
		if len(dConf['VIEW_LOG_URL']) > 0:
			sViewLogNav = '<a href="%s">Activity Log</a>'%dConf['VIEW_LOG_URL']

	pout('<div class="nav">')

	if bAddExtra:
		if 'SITE_TITLE' in dConf:
			sSite = dConf['SITE_TITLE']
		else:
			sSite = "Set SITE_TITLE in %s"%dConf['__file__']

		if 'SITE_URL' in dConf:
			sSite = '<a href="%s">%s</a>'%(dConf['SITE_URL'], sSite)

		if 'SERVER_NAME' in dConf:
			sServer = dConf['SERVER_NAME']
		elif 'SERVER_ID' in dConf:
			sServer = dConf['SERVER_ID'].upper()
		else:
			sServer = "{Set SERVER_NAME in %s}"%dConf['__file__']
			
		pout('''<b>%s</b><br>
<a href="%s/">
<img src="%s" alt="%s" height="192" ></a>
<br>
'''%(sSite, sScriptUrl, staticUrl(dConf, 'logo.png'), sServer))

	# Returns an ordered list of: (sName, nIndent, sUrl) 
	# Uses fuzzy algorithm to decide how many levels to decend
	lItems = pullNavItems(dConf)

	pout('<hr>\n<div class="navhead">Data Sources</div>')

	if len(lItems) == 0:
		pout("""
<p><b>None defined.</b></p>
<p>Import source definitions with <tt>dasflex_import</tt>.</p>"""
		)
	else:
		# One flat list.  The depth of each entry rides in its class name
		# (lvl0, lvl1, ...) and the style sheet turns that into indentation,
		# so the markup carries no spacing of its own.  The entry for the
		# page being shown is marked so it can be highlighted.
		sHere = "%s%s"%(sScriptUrl, webio.env().get('PATH_INFO') or '')
		pout('<ul class="navtree">')
		for (sName, nIndent, sUrl) in lItems:
			sClass = "lvl%d"%min(nIndent, 5)
			if sUrl == sHere: sClass += " here"
			pout('  <li class="%s"><a href="%s">%s</a></li>'%(
				sClass, sUrl, sName.replace('_', ' ')
			))
		pout('</ul>\n<hr>')

	lLinks = []
	if len(lItems) > 0:
		lLinks.append('<a href="%s/catalog.json">Full Catalog</a>'%sScriptUrl)
		lLinks.append('<a href="%s/nodes.csv">Catalog Nodes</a>'%sScriptUrl)
	if sValidationNav: lLinks.append(sValidationNav)
	if sViewLogNav:    lLinks.append(sViewLogNav)
	if 'PEERS_FILE' in dConf:
		lLinks.append('<a href="%s/peers.xml">Peer Servers</a>'%sScriptUrl)

	pout('<ul class="navextra">')
	for sLink in lLinks:
		pout('  <li>%s</li>'%sLink)
	pout('</ul>')

	# If no top header, then add the das3 dasFlex name plate below with an
	# info link.  Two copies of the plate are written, blue and gold, one on
	# top of the other; the style sheet shows the gold one under the mouse.
	if bAddExtra:
		pout('<hr>\n' + lockup(dConf))

	pout('</div>')

# ########################################################################## #

def lockup(dConf, sBaseUrl=None):
	"""The das3 dasFlex name plate as a link to the dasFlex project page.

	Two copies of the plate are written, blue and gold, one on top of the
	other; the style sheet shows the gold one under the mouse.

	:param sBaseUrl: the main server's URL, used to find the plate images
	   from pages that are not served from it (the log viewer).  By default
	   the URL of the running script.
	:returns: the html as a string
	"""
	if sBaseUrl is None: sBaseUrl = webio.getScriptUrl()
	return '''<a class="lockup" href="https://github.com/das-developers/dasFlex">
<img src="%s" alt="das3 dasFlex">
<img class="hover" src="%s" alt="">
</a>'''%(staticUrl(dConf, 'dasflex_lockup.png', sBaseUrl),
		staticUrl(dConf, 'dasflex_lockup_gold.png', sBaseUrl))

# ########################################################################## #

def navheader(dConf, fLog, sPathInfo):
	"""Write an unordered list of the current source path as CSS style 'navlist'"""
	
	sScriptUrl = webio.getScriptUrl()
	
	sDataSet = sPathInfo.replace('/source/', '').replace('.html','')
	
	# Split the path up into parts that retain the trailing '/'
	lParts = sDataSet.split('/')
	
	if lParts[-1] == '/':
		lParts = lParts[:-1]
	
	if len(lParts) < 1:
		return
	
	# TODO: Consult the filesystem for each part and get the capitalization
	#       from there.
	
	pout('  <ul id="navlist">')
	if 'SERVER_NAME' in dConf:
		sTmp = dConf['SERVER_NAME']
		sTmp = sTmp[0].upper() + sTmp[1:]
		pout('    <li> <a href="%s">%s</a>'%(sScriptUrl, sTmp))
	else:
		pout('    <li> <a href="%s">This Server</a>'%sScriptUrl)
	
	nParts = len(lParts)
	for i in range(0, len(lParts)):
		sPart = lParts[i]
		sName = 	lParts[i].replace('_',' ')
		sName = sName[0].upper() + sName[1:]
		
		if i < (nParts - 1):
			sUrl = '%s/source/%s.html'%(sScriptUrl, '/'.join(lParts[:i+1]))
			pout('    <li> &gt; <a href="%s">%s</a></li>'%(sUrl, sName))
		else:
			pout('    <li> &gt; &nbsp; <i>%s</i></li>'%sName)
	
	pout('  </ul>')


# ########################################################################## #

def footer(dConf, fLog):
	"""write a div with CSS class 'footer'.  This shoudld be written after your
	main div."""
	
	pout('''<div class="footer">
  <div>More information about das2 can be found at:
  <a href="https://das2.org/">https://das2.org/</a>.</div>
  <div>%s</div>
</div>'''%webio.env().get('SERVER_SIGNATURE'))
