"""Default Handler for no argument hit on the top level of the server"""

import os
import re
import sys
import html

from os.path import join as pjoin
from urllib.parse import quote

# ########################################################################## #
# Card icons

# Stand-in drawings, used until a site supplies real ones.  Project logos
# are not shipped with the server: some may not be redistributed at all, the
# rest are easier to keep current when they are not copied here.
#
# Each is the inside of a 48x48 SVG drawing.  "currentColor" means "the text
# color where the drawing is placed", so the style sheet picks the color.
g_dGlyph = {
	# A compass: ring, four ticks, and a needle
	'autoplot': '''<circle cx="24" cy="24" r="19"/>
<path d="M24 5v5M24 38v5M5 24h5M38 24h5"/>
<path d="M31 17l-4 10-10 4 4-10z" fill="currentColor"/>''',

	# A notebook: one input cell with its prompt, one output cell
	'jupyter': '''<rect x="6" y="7" width="36" height="34" rx="4"/>
<path d="M12 16h4M20 16h16M20 22h10M12 31h4M20 31h16"/>''',

	# A matrix between square brackets
	'matlab': '''<path d="M13 8H8v32h5M35 8h5v32h-5"/>
<path d="M16 17h4M28 17h4M16 24h4M28 24h4M16 31h4M28 31h4" stroke-width="3.2"/>''',

	# A terminal window with a prompt
	'shell': '''<rect x="5" y="8" width="38" height="32" rx="4"/>
<path d="M12 18l7 6-7 6M23 31h12"/>'''
}

def _icon(dConf, sScriptUrl, sKey):
	"""Return the html for one card's icon.

	Looked for in this order:

	  1. ICON_<KEY> in the config file, either the name of a file in the
	     static directory or a full URL.  A URL makes every visitor's
	     browser contact that other site, and the icon disappears when the
	     site moves it; a local file has neither problem.
	  2. icon_<key>.svg or icon_<key>.png in the static directory
	  3. The stand-in drawing above
	"""
	sVal = dConf.get('ICON_%s'%sKey.upper(), '').strip()
	if sVal.startswith(('http://', 'https://')):
		return '<img class="icon" src="%s" alt="">'%html.escape(sVal, quote=True)

	lTry = [sVal] if sVal else ['icon_%s.svg'%sKey, 'icon_%s.png'%sKey]
	for sFile in lTry:
		# No directory parts, so a config typo can't point outside static
		if (os.sep in sFile) or sFile.startswith('.'): continue
		if os.path.isfile(pjoin(dConf.get('RESOURCE_PATH', ''), sFile)):
			return '<img class="icon" src="%s/static/%s" alt="">'%(
				sScriptUrl, html.escape(sFile, quote=True))

	# aria-hidden: decoration only, screen readers should skip it
	return ('<svg class="icon" viewBox="0 0 48 48" fill="none" '
		'stroke="currentColor" stroke-width="2.4" stroke-linecap="round" '
		'stroke-linejoin="round" aria-hidden="true">%s</svg>'%g_dGlyph[sKey])


# ########################################################################## #
# Code samples

g_dKeywords = {
	'python': ('import', 'def', 'for', 'in', 'if', 'elif', 'else', 'print',
	           'return'),
	'matlab': (),
	'shell':  ('export',),
}
g_dComment = {'python':'#', 'matlab':'%', 'shell':'#'}

def _highlight(sCode, sLang):
	"""Color a short code sample by wrapping parts of it in <span> tags.

	This is not a parser.  It knows three things: a comment runs from the
	comment character to the end of the line, text between single quotes is
	a string, and a few words are keywords.  That is enough for the samples
	on this page, and it keeps a real highlighting library (and a script
	download for every visitor) out of the server.

	The copy button reads the text of the block, which leaves the tags out,
	so what lands on the clipboard is the plain code.

	:returns: html, already escaped
	"""
	sCmt = g_dComment[sLang]
	lWords = g_dKeywords[sLang]

	# One pattern, alternatives tried left to right at each position, so a
	# comment character inside a string stays part of the string and a
	# quote inside a comment stays part of the comment.
	lPat = [r"(?P<str>'[^'\n]*')", r"(?P<com>%s.*)"%re.escape(sCmt)]
	if lWords:
		lPat.append(r"(?P<kw>\b(?:%s)\b)"%'|'.join(lWords))
	ptrn = re.compile('|'.join(lPat))

	lOut = []
	iLast = 0
	for m in ptrn.finditer(sCode):
		lOut.append(html.escape(sCode[iLast:m.start()]))
		lOut.append('<span class="%s">%s</span>'%(m.lastgroup, html.escape(m.group())))
		iLast = m.end()
	lOut.append(html.escape(sCode[iLast:]))
	return ''.join(lOut)


def _codeBlock(sId, sCode, sLang):
	"""A code sample with a Copy button in its corner"""
	return '''<div class="code">
<button type="button" class="copy" data-target="%s">Copy</button>
<pre id="%s">%s</pre>
</div>'''%(sId, sId, _highlight(sCode.strip('\n'), sLang))


# What the copy buttons run.  A plain string, not a template: it is written
# out as is, so nothing in it needs escaping for Python's % operator.
g_sCopyScript = '''<script>
/* Copy buttons.  Each <button class="copy"> names the element whose text it
 * copies in its data-target attribute, which scripts read as
 * button.dataset.target. */
document.querySelectorAll('button.copy').forEach(function (button) {
	button.addEventListener('click', function () {
		var source = document.getElementById(button.dataset.target);
		/* textContent is the text alone, without the <span> tags that color
		 * the code */
		var text = source.textContent;

		function done(ok) {
			/* Say what happened on the button itself, then put the label
			 * back after a moment */
			button.textContent = ok ? 'Copied' : 'Select and copy by hand';
			setTimeout(function () { button.textContent = 'Copy'; }, 1800);
		}

		/* navigator.clipboard only exists on pages served over https (or
		 * from localhost).  Browsers hide it on plain http pages. */
		if (navigator.clipboard && window.isSecureContext) {
			navigator.clipboard.writeText(text).then(
				function () { done(true); },
				function () { done(false); }
			);
			return;
		}

		/* The older way, for http sites: put the text in an off-screen
		 * box, select it, and ask the browser to copy the selection. */
		var box = document.createElement('textarea');
		box.value = text;
		box.style.position = 'fixed';
		box.style.left = '-1000px';
		document.body.appendChild(box);
		box.select();
		var ok = false;
		try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
		document.body.removeChild(box);
		done(ok);
	});
});
</script>
'''

# ########################################################################## #
def _siteBanner(dConf, sScriptUrl):
	"""Optional site content for the top of the front page.

	SITE_BANNER in the config file names a file in the static directory.
	An image is shown as is.  A .html file is copied into the page, so a
	site can say whatever it likes there: news, a mission patch, contacts.
	It is written by the server's administrator and is trusted as such.
	"""
	sFile = dConf.get('SITE_BANNER', '').strip()
	if (not sFile) or (os.sep in sFile) or sFile.startswith('.'):
		return ''
	sPath = pjoin(dConf.get('RESOURCE_PATH', ''), sFile)
	if not os.path.isfile(sPath):
		return ''

	if sFile.lower().endswith(('.html', '.htm')):
		with open(sPath, 'r', encoding='utf-8') as fIn:
			return '<div class="sitebanner">\n%s\n</div>\n'%fIn.read()

	return '<div class="sitebanner"><img src="%s/static/%s" alt=""></div>\n'%(
		sScriptUrl, html.escape(sFile, quote=True))


##############################################################################
def _mimeTypes(dNode, lOut):
	"""Collect every 'mime' value at or under a node of the mime file, in
	the order they appear and without repeats."""
	if not isinstance(dNode, dict):
		return lOut
	sMime = dNode.get('mime')
	if isinstance(sMime, str) and (sMime not in lOut):
		lOut.append(sMime)
	for sSub in ('version', 'variant'):
		if isinstance(dNode.get(sSub), dict):
			for sKey in dNode[sSub]:
				_mimeTypes(dNode[sSub][sKey], lOut)
	return lOut

def _formatLine(U, dConf, fLog):
	"""One line naming the stream formats this server knows, for example:

	   das (1.0, 1.1, 2, 3); qstream; json; xml; csv; png; cdf

	The names are the top level entries of the server's mime file
	(MIME_FILE in the config), which is where a site adds its own, so they
	show up here without a code change.  Resting the mouse on a name lists
	its MIME types.

	This is what the server has a name for, which is not quite what it can
	deliver: that depends on which readers and converter programs each
	data source has.  Listing only formats some source really produces
	would take reading the whole catalog, a job for a background task.

	:returns: html, empty if the mime file can't be read
	"""
	try:
		dMime = U.mime.load(dConf)
	except Exception as e:
		fLog.write("   WARNING: No format list on the front page: %s"%e)
		return ''

	lItems = []
	for sType in dMime:
		dType = dMime[sType]
		if not isinstance(dType, dict):
			continue
		sText = sType
		if isinstance(dType.get('version'), dict) and len(dType['version']) > 0:
			sText += ' (%s)'%', '.join(dType['version'].keys())

		sTip = dType.get('title', '')
		lMime = _mimeTypes(dType, [])
		if lMime:
			sTip = "%s: %s"%(sTip, ', '.join(lMime)) if sTip else ', '.join(lMime)

		lItems.append('<abbr title="%s">%s</abbr>'%(
			html.escape(sTip, quote=True), html.escape(sText)
		))

	if not lItems:
		return ''

	return '<p class="formats">Formats this server knows: %s</p>\n'%'; '.join(lItems)

##############################################################################
def handleReq(U, sReqType, dConf, fLog, form, sPathInfo):
	"""The front page: where to start, and the programs that read this server

	This docstring is also the reference for the handler interface, every
	module named in the handler table of scripts/cgimain.py provides a
	function with this signature.

	:param U: the dasflex.webutil package, helper functions live there
	:param sReqType: the internal name for this type of request, one of the
	   HANDLE_* keys in scripts/cgimain.py
	:param dConf: every keyword loaded from the configuration file
	:param fLog: a webio.DasLogFile, call its write() method
	:param form: a webio.QueryForm holding the query parameters.  Any request
	   body has already been read from stdin to build it.
	:param sPathInfo: the URL path after the script name itself

	The standard CGI environment variables are set, and some of the helper
	functions read them behind the scenes.

	Write the response, headers first, to standard output; U.webio.pout()
	takes str or bytes.  Standard error is not sent to the client.

	:returns: 0 if all went well, non-zero to have the failure logged

	Exceptions are caught at the top level, logged, and sent to the client
	as plain text or as a das exception packet depending on what it accepts.
	Prefer the error functions in U.webio, which also set the HTTP status.

	The long page this replaced, with the server's URL layout and the das2
	query summary, is in attic/handlers/intro_long.py of the source tree.
	"""
	# The page helpers in U.page write text through sys.stdout, so this page
	# must too.  U.webio.pout() writes bytes underneath that text layer, and
	# mixing the two in one response puts the pieces out of order.
	pout = U.webio.pout

	sScriptUrl = U.webio.getScriptUrl()

	if 'SITE_TITLE' in dConf:
		sSite = html.escape(dConf['SITE_TITLE'])
	else:
		sSite = "Set SITE_TITLE in %s"%html.escape(dConf['__file__'])

	pout('Content-Type: text/html; charset=utf-8\r\n\r\n')
	U.page.head(dConf, "%s data server"%sSite)

	pout('<body>\n<div class="main">\n')
	U.page.sidenav(dConf, fLog, True)
	pout('<div class="article">\n')

	pout(_siteBanner(dConf, sScriptUrl))

	pout("""
<h1>%s data server</h1>

<p class="lead">
Pick a data source from the <b>Data Sources</b> list to get its download
form.  To plot or process data without saving files first, use one of the
programs below; each can read this server directly.
</p>
"""%sSite)

	pout(_formatLine(U, dConf, fLog))

	pout('<h2>Programs that read this server</h2>\n')

	# Which data source the samples name.  SAMPLE_SOURCE is a path in this
	# server's catalog; older config files only have SAMPLE_DSDF, the das2
	# name for the same thing, and catalog paths are those names lower-cased.
	sSample = dConf.get('SAMPLE_SOURCE', dConf.get('SAMPLE_DSDF', ''))
	sSample = sSample.strip().strip('/').lower()
	bSample = len(sSample) > 0
	if not bSample:
		sSample = 'PATH/OF/A/SOURCE'
	sFile = sSample.split('/')[-1]

	# How the samples find this server.
	#
	# A server listed in the das catalog has a name there, SERVER_URI, and
	# programs reach it by that name: nobody types a server address, and
	# scripts keep working if the server moves.  A server that is not
	# listed is reached by pointing the program at its root.json, called
	# "seeding".  After a seed, paths are the bare ones from this server.
	sRoot = "%s/root.json"%sScriptUrl
	sUri = dConf.get('SERVER_URI', '').strip().rstrip('/')
	sDasTag = 'tag:das2.org,2012:'
	if sUri:
		# das3py and das3mat take 'site:' as short for the das2.org tag
		sBase = sUri
		if sUri.startswith(sDasTag + 'site:') or sUri.startswith(sDasTag + 'test:'):
			sBase = sUri[len(sDasTag):]
		sSrcPath = "%s/%s"%(sBase, sSample)

		# das_fetch starts one level further down, at the site list, and
		# needs -r (start at the root) for names anywhere else
		if sUri.startswith(sDasTag + 'site:/'):
			sFetch = 'das_fetch'
			sFetchBase = sUri[len(sDasTag + 'site:/'):]
		else:
			sFetch = 'das_fetch -r'
			sFetchBase = sUri
		sFetchSrc = "%s/%s"%(sFetchBase, sSample)

		sPySeed = ''
		sMlSeed = ''
		sShSeed = ''
		sPyTop  = "das3.get_node('%s'), '%s/'"%(sBase, sBase)
		sMlTop  = sBase
		sWhere  = 'is in the das catalog as <code>%s</code>'%html.escape(sBase)
	else:
		sSrcPath = sSample
		sFetch = 'das_fetch'
		sFetchBase = ''
		sFetchSrc = sSample
		sPySeed = "# Start catalog paths at this server\ndas3.seed('%s')\n\n"%sRoot
		sMlSeed = "% Start catalog paths at this server\ndas3.seed('{root}')\n\n".replace('{root}', sRoot)
		sShSeed = "# Start catalog paths at this server\nexport DASFETCH_SEED='%s'\n\n"%sRoot
		sPyTop  = "das3.get_node('')"
		sMlTop  = ''
		sWhere  = ''

	# Autoplot.  With a das2 sample configured, also give a complete address
	# that plots something when pasted, in Autoplot's "vap+das2server:" form.
	sVap = ''
	if ('SAMPLE_DSDF' in dConf) and ('SAMPLE_START' in dConf) and ('SAMPLE_END' in dConf):
		sAddr = "vap+das2server:%s?dataset=%s&start_time=%s&end_time=%s"%(
			sScriptUrl, quote(dConf['SAMPLE_DSDF'].strip()),
			quote(dConf['SAMPLE_START'].strip(), safe=':'),
			quote(dConf['SAMPLE_END'].strip(), safe=':')
		)
		sVap = '''<p class="or">Or paste a complete address into the address bar
at the top of the Autoplot window, this one plots a sample:</p>
<div class="code wrap">
<button type="button" class="copy" data-target="code_vap">Copy</button>
<pre id="code_vap">%s</pre>
</div>
'''%html.escape(sAddr)

	sAutoplot = '''
<li class="client">
%s
<h3><a href="https://autoplot.org">Autoplot</a></h3>
<p class="what">Interactive plots on your desktop, nothing to write.</p>
<ol>
<li>Choose <b>File</b> &rarr; <b>Add Plot From...</b> &rarr; <b>das2Server</b></li>
<li>Add this address to the list of das2 servers:
<div class="code">
<button type="button" class="copy" data-target="code_ap">Copy</button>
<pre id="code_ap">%s</pre>
</div></li>
<li>Pick a data source and a time range, then <b>Plot</b></li>
</ol>
%s
</li>
'''%(_icon(dConf, sScriptUrl, 'autoplot'), html.escape(sScriptUrl), sVap)

	# das3py.  Two samples: what is here, and a first plot.
	sPyList = '''import das3

{seed}# Print the path and title of each data source
def walk(cat, path=''):
    for name in cat:
        node = cat[name]
        if isinstance(node, das3.SourceSet):
            title = node.props.get('title')
            print(path + name, '-', title)
        elif isinstance(node, das3.Catalog):
            walk(node, path + name + '/')

walk({top})
'''.replace('{seed}', sPySeed).replace('{top}', sPyTop)

	# The plot sample does not know what the source holds, so it asks: one
	# coordinate is drawn as a line, two as a spectrogram.
	sPyPlot = '''import das3
import matplotlib.pyplot as plt

{seed}src = das3.get_source('{src}')
print(src.info())            # what a query can ask for
hdr, datasets = src.get()    # no query: the source's own example
ds = datasets[0]

coords = ds.coordKeys()
dim = ds[ds.dataKeys()[0]]
x = ds[coords[0]]['center'].array
z = dim['center'].array

if len(coords) > 1:          # two coordinates: a spectrogram
    y = ds[coords[1]]['center'].array
    scale = dim.props.get('scaleType', 'linear')
    plt.pcolormesh(x, y, z.astype(float), norm=scale)
    plt.colorbar()
else:
    plt.plot(x.ravel(), z.ravel())
plt.show()
'''.replace('{seed}', sPySeed).replace('{src}', sSrcPath)

	sPython = '''
<li class="client wide">
%s
<h3>Jupyter notebooks with
<a href="https://github.com/das-developers/das3py">das3py</a></h3>
<p class="what">Data as NumPy arrays.  Install with
<code>pip install das3py matplotlib</code>, then paste into a cell.</p>
<div class="pair">
<div><p class="step">List the data sources</p>
%s
</div>
<div><p class="step">Plot one</p>
%s
</div>
</div>
<p class="more">More in the
<a href="https://github.com/das-developers/das3py/tree/main/examples">das3py
examples</a>.</p>
</li>
'''%(_icon(dConf, sScriptUrl, 'jupyter'),
		_codeBlock('code_py1', sPyList, 'python'),
		_codeBlock('code_py2', sPyPlot, 'python'))

	# das3mat
	sMlList = "{seed}das3.list('{top}')\n".replace('{seed}', sMlSeed).replace('{top}', sMlTop)

	sMlPlot = '''{seed}das3.source('{src}')      % what a query can ask for
ds = das3.get('{src}');   % no query: the source's own example
ds = ds(1);

c = fieldnames(ds.coords);
d = fieldnames(ds.data);
t = das3.datetime(ds.coords.(c{1}).center.values);
z = ds.data.(d{1}).center.values;

if numel(c) > 1           % two coordinates: a spectrogram
    y = ds.coords.(c{2}).center.values;
    pcolor(t, y, log10(z)); shading flat; colorbar
else
    plot(t, z)
end
'''.replace('{seed}', sMlSeed).replace('{src}', sSrcPath)

	sMatlab = '''
<li class="client wide">
%s
<h3>MATLAB scripts with
<a href="https://github.com/das-developers/das3mat">das3mat</a></h3>
<p class="what">Data as MATLAB arrays.  With the das3mat add-on installed,
paste into a live script.</p>
<div class="pair">
<div><p class="step">List the data sources</p>
%s
</div>
<div><p class="step">Plot one</p>
%s
</div>
</div>
<p class="more">More in the
<a href="https://github.com/das-developers/das3mat/tree/main/examples">das3mat
examples</a>.</p>
</li>
'''%(_icon(dConf, sScriptUrl, 'matlab'),
		_codeBlock('code_ml1', sMlList, 'matlab'),
		_codeBlock('code_ml2', sMlPlot, 'matlab'))

	# Shell
	sCode = '''{seed}# What is here, then one source's query keys
{fetch} node{base}
{fetch} node {src}

# Read its example, convert to CSV
{fetch} data {src} |
   das3_csv > {file}.csv
'''.replace('{seed}', sShSeed).replace('{fetch}', sFetch).replace(
		'{base}', (' ' + sFetchBase) if sFetchBase else '').replace(
		'{src}', sFetchSrc).replace('{file}', sFile)

	sShell = '''
<li class="client">
%s
<h3>Shell scripts with
<a href="https://github.com/das-developers/das2C">das2C</a></h3>
<p class="what">Command line programs that fetch, convert and reduce
streams, for pipelines and batch jobs.</p>
<p class="step">Look around, then download</p>
%s
<p class="more">Each program prints its manual with <code>-h</code>.</p>
</li>
'''%(_icon(dConf, sScriptUrl, 'shell'), _codeBlock('code_sh', sCode, 'shell'))

	if sWhere:
		pout('<p>This server %s, the samples below use that name.</p>\n'%sWhere)

	# Top row: the two short cards.  Then the two with a pair of code
	# samples, each across the full width so the samples sit side by side.
	pout('<ul class="clients">\n%s%s%s%s</ul>\n'%(
		sAutoplot, sShell, sPython, sMatlab))

	if not bSample:
		pout('<p class="minor">Replace PATH/OF/A/SOURCE with a path from the '
		     'listing, for example the part of a download form\'s address '
		     'between <code>/source/</code> and <code>.html</code>.</p>\n')

	pout("""
<h2>For other programs</h2>
<ul>
<li><a href="%(script)s/catalog.json">catalog.json</a> - every data source
    on this server in one file</li>
<li><a href="%(script)s/nodes.csv">nodes.csv</a> - one line for each catalog
    node, any URL in it can be queried</li>
<li><a href="%(script)s?server=list">das2 source list</a> - for
    das2/v2.2 clients</li>
</ul>

<p class="adminhelp">
Running a server like this one?  See
<a href="https://github.com/das-developers/dasFlex/blob/main/docs/GettingStarted.md">Getting
started with dasFlex</a>: the configuration file, adding data sources, and
the work queue.
</p>
"""%{'script':sScriptUrl})

	pout(g_sCopyScript)
	pout('</div>\n</div>\n</body>\n</html>\n')

	return 0
