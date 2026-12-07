"""Non-realtime catalog utilities"""

import os
import json
from io import StringIO
from os.path import join as pjoin
from os.path import basename as bname
from os.path import dirname as dname

from . import formats

# NOTE: If these change, update class MyOptParse in dasflex_import
g_sStdDas1 = 'das1.pro'
g_sStdDas2 = 'das2.d2t'
g_sStdDas3 = 'flex.json'
g_sStdRt   = 'flexRT.json'
g_sStdHapi2 = 'hapi2.json'
g_sStdVo  = 'voservice.xml'
g_sStdIntern = 'internal.json'

# Versions of catalog items produced by the module
versions = {'Catalog':'0.5', 'SourceSet':'0.1', 'HttpStreamSrc':'0.7'}

# ########################################################################## #

# The source definition files that can sit in one data source's directory.
# A directory that holds any of these is a data source, not a catalog level.
g_tSrcFiles = (g_sStdDas3, g_sStdRt, g_sStdDas2, g_sStdDas1)


class Writer(object):
	"""Reads and writes catalog files, and keeps a list of what changed.

	Every catalog tool goes through one of these, for two reasons:

	  - A file is only written when its content would differ, and each
	    write is noted in .lChanges.  The tools can then report what they
	    changed and nothing else, and a second run right after the first
	    reports nothing at all.

	  - With bDryRun nothing on disk is touched.  The new content is held
	    in memory and handed back to later reads, so that the levels above
	    are worked out from what the levels below WOULD hold.  A dry run
	    then lists the same changes the real run makes.

	.lChanges is a list of (what, path, note) in the order made, where
	what is one of 'new', 'changed', 'removed'.
	"""

	def __init__(self, bDryRun=False):
		self.bDryRun = bDryRun
		self.lChanges = []
		self._dHeld = {}      # dry run only: path -> text, None if removed

	def isfile(self, sPath):
		if sPath in self._dHeld:
			return self._dHeld[sPath] is not None
		return os.path.isfile(sPath)

	def listdir(self, sDir):
		"""Names in a directory, as they are or as they would be."""
		setNames = set(os.listdir(sDir)) if os.path.isdir(sDir) else set()
		for sPath in self._dHeld:
			if dname(sPath) != sDir: continue
			if self._dHeld[sPath] is None: setNames.discard(bname(sPath))
			else:                          setNames.add(bname(sPath))
		return sorted(setNames)

	def text(self, sPath):
		if self._dHeld.get(sPath) is not None:
			return self._dHeld[sPath]
		# newline='' on both sides: nodes.csv has \r\n line ends, and they
		# have to come back as written or the file always looks changed
		with open(sPath, newline='') as fIn:
			return fIn.read()

	def json(self, sPath):
		return json.loads(self.text(sPath))

	def putText(self, sPath, sText, sNote=''):
		""":returns: True if the file is new or its content changed"""
		if self.isfile(sPath):
			if self.text(sPath) == sText:
				return False
			sWhat = 'changed'
		else:
			sWhat = 'new'

		self.lChanges.append((sWhat, sPath, sNote))
		if self.bDryRun:
			self._dHeld[sPath] = sText
			return True

		sDir = dname(sPath)
		if not os.path.isdir(sDir):
			os.makedirs(sDir)
		with open(sPath, 'w', newline='') as f:
			f.write(sText)
		return True

	def putJson(self, sPath, dOutput, sNote=''):
		return self.putText(sPath, json.dumps(dOutput, indent="  "), sNote)

	def remove(self, sPath, sNote=''):
		if not self.isfile(sPath):
			return False
		self.lChanges.append(('removed', sPath, sNote))
		if self.bDryRun:
			self._dHeld[sPath] = None
		else:
			os.remove(sPath)
		return True

def changeLines(out, sRootDir):
	"""What a Writer changed, as lines for a person to read.

	Paths are given from the catalog's root directory.  The note after a
	changed Catalog node names the entries that were added (+) or dropped
	(-), which is usually what one wants to know.
	"""
	# A file can be written more than once in a run, a catalog level gets
	# its title first and its entries later.  One line for each file, with
	# what became of it overall.
	dNet = {}       # path -> [what, [notes]], in order of first change
	for (sWhat, sPath, sNote) in out.lChanges:
		if sPath not in dNet:
			dNet[sPath] = [sWhat, []]
		elif sWhat == 'removed':
			dNet[sPath][0] = None if dNet[sPath][0] == 'new' else 'removed'
		elif dNet[sPath][0] in (None, 'removed'):
			dNet[sPath][0] = 'new' if dNet[sPath][0] is None else 'changed'
		if sNote: dNet[sPath][1].append(sNote)

	lLines = []
	for sPath in dNet:
		(sWhat, lNotes) = dNet[sPath]
		if sWhat is None: continue      # made and removed again, no change
		sRel = os.path.relpath(sPath, sRootDir)
		if sRel.startswith('..'): sRel = sPath
		sLine = "%-8s %s"%(sWhat, sRel)
		if lNotes: sLine += "  (%s)"%' '.join(lNotes)
		lLines.append(sLine)
	return lLines

# ########################################################################## #
def topCat(sRoot):
	"""Given the name of some root catalog directory, return the filesystem
	path to the expected top catalog node and the top catalog's child directory.

	Args:
		sRoot (str) - Some filesytem directory

	Returns (str,str) - The top catalog filename and it's contents directory
	"""

	return (pjoin(sRoot, 'root.json'), pjoin(sRoot, 'root'))

# ########################################################################## #
def sourceFiles(sRoot, sLocalId):
	"""Given a root catalog directory and a source local-id, return the 
	filesystem path to standard source and source-set catalog objects.

	Args:
		sRoot (str) - Some filesystem directory

		sLocalId (str) - The local ID for the data source.  Hierachies are denoted
		   by the '/' character.  Use of hierarchies is encouraged.

	Returns (dict): A dictionary containing known standard paths for the given
		local id.  The dictionary will have at least the following keys:

		  d['set'] - Standard location of the SourceSet catalog
		  d['flex'] - Standard location of the das federated catalog entry
		  d['flexRT'] - Standard location of the fed cat realtime source def
		  d['das2'] - Standard location of the das2 source descriptor
		  d['das1'] - Standard location of the das1 source descriptor
		  d['intern']  - Standard location of the internal processing instructions

	Note: All the returned paths are just the standard locations.  This does
	      not mean that there actually is a file at that location
	"""

	(sTopCat, sTopCatDir) = topCat(sRoot)

	sSubPath = sLocalId.lower().replace('/',os.sep)

	d = {
		'set': pjoin(sTopCatDir, sSubPath+'.json'),
      'flex'  : pjoin(sTopCatDir, sSubPath, g_sStdDas3),
      'flexRT': pjoin(sTopCatDir, sSubPath, g_sStdRt),
      'das2'  : pjoin(sTopCatDir, sSubPath, g_sStdDas2),
      'das1'  : pjoin(sTopCatDir, sSubPath, g_sStdDas1),
      'intern'   : pjoin(sTopCatDir, sSubPath, g_sStdIntern),
	}

	return d


# ########################################################################## #
# Update a data source collection #

def _getDas3Fmts(dSource):
	dFmts = dSource['interface']['formats']

	lProvides = []
	for sFmt in dFmts:
		dFmt = dFmts[sFmt]
		for sMime in dFmt['mimeTypes']:
			if sMime not in lProvides:
				lProvides.append(sMime)

	return lProvides

def _getDas2Fmts(dMime, sSource):
	lLines = [sLine.strip() for sLine in sSource.split('\n')]
	for sLine in lLines:
		if sLine.startswith('das2Stream'):
			lSub = [s.strip('"\'').strip() for s in sLine.split('=')]
			if (len(lSub) > 1) and (lSub[1].lower() in ('1','t','true')):
				return [ formats.getMime(dMime, 'das','2','binary')[0] ]

		if sLine.startswith('qstream'):
			lSub = [s.strip('"\'').strip() for s in sLine.split('=')]
			if (len(lSub) > 1) and (lSub[1].lower() in ('1','t','true')):
				return [ formats.getMime(dMime, 'qstream','2','binary')[0] ]

	return [ formats.getMime(dMime, 'das','1','binary')[0]]

def makeSrcSet(fLog, dConf, sSet, lInput, sOutPath, out=None):
	"""Create or update the source collection file at sPath.  Source collections
	define a list of sources that basically return the same data but do so
	via different methods.  They are typed by the convention, the following
	conventions are known:

		das/2.2 ---> dsdf.d2t
	   das/3.0 ---> The federated catalog httpstreamsrc object (required)
	   das-websock/1.0 --> The federted catalog websocksrc object
	   hapi/2.0 ---> Output of das2_hapi -d source.dsdf -i -n

	Args:
		fLog - something with a .write method
		dConf - The server configuration file
		sSet - The sub directories (benneith the catalag/root) under which to
		           write the source set
		lInput - The Files that make up the source set.
		sOutPath - The output location for the sourceset file
		out - The Writer to use, see above.  Left out, the file is written
		   if it differs from what is there.

	Returns (bool) False if there was nothing to make a source set from
	"""
	if out is None: out = Writer()

	#fLog.write("lInput is %s"%lInput)
	#fLog.write("Writing source set %s to: %s"%(sSet, sOutPath))

	# First read the stream source to get basic coordinate and data info
	dDas3Src = None
	for sInPath in lInput:
		if bname(sInPath) == g_sStdDas3:
			dDas3Src = out.json(sInPath)
			break

	if not dDas3Src:
		fLog.write("WARNING: Can't update source catalog at %s, couldn't "
		           "find input '%s'"%(sOutPath, g_sStdDas3))
		return False

	dCat = {
		'type':'SourceSet', 'version':versions['SourceSet'],'coords':{},'data':{},
		'contacts':[], 'catalog':{}
	}
	
	for s in ('name', 'label','title'): 
		if s in dDas3Src: dCat[s] = dDas3Src[s]

	# There are many ways to advertise the coordinates and data for this source
	# but the only one I care about are the ones in flex.json
	
	# Pull up the coordinates and data from the interface description
	dIFace = dDas3Src['interface']
	for sCategory in ('coords','data'):
		if sCategory in dIFace:
			for sDim in dIFace[sCategory]:
				dCat[sCategory][sDim] = {}
				for sProp in ('label','validRange'):
					if sProp in dIFace[sCategory][sDim]: 
						dCat[sCategory][sDim][sProp] = dIFace[sCategory][sDim][sProp]

	
	# Pull up any science contacts
	for d in dDas3Src['contacts']: 
		if d['type'] == 'scientific': dCat['contacts'].append(d)

	dSources = dCat['catalog']

	if sSet.startswith('/'): sSet = sSet[1:]
	sSetUrl = "%s/source/%s"%(dConf['SERVER_URL'], sSet.lower())

	# Load our mime dictionary
	# Load the mime dictionary
	if 'MIME_FILE' not in dConf:
		raise EnvironmentError("MIME_FILE is not defined in your dasflex.conf file.")

	if not os.path.isfile(dConf['MIME_FILE']):
		raise EnvironmentError("Move %s.example to %s to finish server configuration"%(
			dConf['MIME_FILE'],dConf['MIME_FILE']
		))

	dMime = formats.loadCommentedJson(dConf['MIME_FILE'])

	# Examine the inputs
	for sInPath in lInput:
		if bname(sInPath) == g_sStdDas3:

			# Re-use the source file already loaded
			dSources['flex'] = {
				'type':'HttpStreamSrc', 'purpose':'primary-stream',
				'label':'DasFlex Source',
				'description':'A successor to das2 DSDFs. Provides multiple output formats '+\
				'and dataset operations along with a user interface definition.',
				'mime':'application/json',
				'provides':_getDas3Fmts(dDas3Src),
				'urls':[ "%s/%s"%(sSetUrl,g_sStdDas3) ]
			}

		elif bname(sInPath) == g_sStdRt:
			dSource = out.json(sInPath)
			
			dSources['flexRT'] = {
				'type':'WebSocSrc', 'purpose':'primary-stream',
				'label':'Real-time Source',
				'description':'Similar to regular dasFlex sources but also '+\
				    'supports real-time data via a web socket.',
				'mime':'application/json',
				'provides':_getDas3Fmts(dSource),
				'urls':[ "%s/%s"%(sSetUrl,g_sStdRt) ]
			}

		if bname(sInPath) == g_sStdDas2:
			sSource = out.text(sInPath)
			dSources['das2'] = {
				'type':'Das2DSDF', 'purpose':'primary-stream',
				'label':'Das2 DSDF',
				'description':'A variable resolution data source description '+\
				   'with optional parameters accessed via a static API',
				'mime':'text/vnd.das2.das2stream',
				'provides':_getDas2Fmts(dMime, sSource),
				'urls':[ "%s/%s"%(sSetUrl,g_sStdDas2)]
			}

		elif bname(sInPath) == g_sStdHapi2:
			dSources['hapi2'] = {
				'type':'HAPIInfo', 'purpose':'primary-stream','label':'HAPI2 Source',
				'description':'A fixed resolution data source description '+\
				    'with selectable output parameters accesed via a static API.',
				'format':'application/json',
				'provides':['text/csv'],
				'urls':[ "%s/%s"%(sSetUrl,g_sStdHapi2) ]
			}

		elif bname(sInPath) == g_sStdDas1:
			dSources['das1'] = {
				'type':'Das1DSDF', 'purpose':'primary-stream','label':'Das1 Source',
				'description':'Legacy local source definition used by Gifferator.pro',
				'provides':'application/octet-stream',
				'mime':'text/plain',
				'urls':[ "%s/%s"%(sSetUrl,g_sStdDas1) ]
			}

		elif bname(sInPath) == g_sStdVo:
			dSources['ivoa'] = {
				'type':'VOService', 'purpose':'primary-stream','label':'VO-DataLink',
				'description':'A fixed resolution data source definition compatable '+\
				'with the IVOA datalink protocol',
				'mime':'application/x-votable+xml;content=datalink',
				'provides':['application/x-votable+xml'],
				'urls':[ "%s/%s"%(sSetUrl,g_sStdVo) ]
			}

		# Ignore anything else

	out.putJson(sOutPath, dCat)
	return True

# ########################################################################## #
def addCatTitle(fLog, dConf, sRoot, sLocalId, sTitle, out=None):
	"""
	Given a local root, add a description for a generic 'Catalog' object from
	an old *.dsdf file
	"""

	if out is None: out = Writer()
	(sTopCat, sTopCatDir) = topCat(sRoot)

	sPath = pjoin( sTopCatDir, sLocalId.lower().replace('/',os.sep) + ".json" )

	if len(sLocalId) > 0: sLabel = bname(sLocalId)
	else: sLabel = ""

	if out.isfile(sPath):
		dCat = out.json(sPath)
	else:
		dCat = {
			'version':versions['Catalog'], 'type':'Catalog', 'label':sLabel, 'catalog':{}
		}

	dCat['title'] = sTitle

	out.putJson(sPath, dCat)

# ########################################################################## #

# Catalog nodes
#
# The catalog on disk is a tree of small JSON files.  A file "wav.json" of
# type Catalog lists what is in the directory "wav/" beside it.  The entries
# of that list are copies of a few facts (label, title, type, address) from
# each node file in the directory, so a node goes out of date when something
# below it is added, edited by hand, or deleted.  refreshNode() brings ONE
# node up to date; the two functions after it decide which nodes to visit:
#
#   refreshAbove()  only the nodes above some data sources.  Used after an
#                   import, which should touch nothing it does not have to.
#
#   refreshTree()   every node.  Used by dasflex_update after hand edits,
#                   and the only one that removes things.

def _nodeUrl(dConf, sRootDir, sPath):
	"""The address a file under the catalog's root directory is served at"""
	(sTopCat, sTopCatDir) = topCat(sRootDir)
	sRel = os.path.relpath(sPath, sTopCatDir).replace(os.sep, '/')
	if sRel == '.':
		return "%s/source"%dConf['SERVER_URL']
	return "%s/source/%s"%(dConf['SERVER_URL'], sRel)


def refreshNode(fLog, dConf, sRootDir, sCatPath, out, sLabel=None, bPrune=False):
	"""Bring one Catalog node up to date with the node files in its directory.

	Args:
		sCatPath - The node file, ex: $DATASRC_ROOT/root/juno/wav.json.  Made
		   if it is not there.  The fields of an existing node are kept, a
		   title typed in by hand for one, only its list of entries changes.

		sLabel - The label for a node that has to be made.  Directory names
		   are lower case, the local ID 'Juno/WAV' knows better.

		bPrune - Also drop entries whose node file is gone.  Only entries
		   that point into this server are dropped.  One that was put in by
		   hand to point at another server has no file here to begin with.

	Returns (bool): True if the node is new or was changed
	"""
	(sTopCat, sTopCatDir) = topCat(sRootDir)
	sDir = sCatPath[:-len('.json')]

	if out.isfile(sCatPath):
		dObject = out.json(sCatPath)
		if not isinstance(dObject.get('catalog'), dict):
			dObject['catalog'] = {}
	else:
		dObject = {
			'version':versions['Catalog'], 'type':'Catalog',
			'label': sLabel if sLabel else bname(sDir), 'catalog':{}
		}
		if sCatPath == sTopCat:
			dObject.update({'label':'Sources', 'name':'sources',
				'title':'Local Root Catalog', 'separator':':/'})
	dCat = dObject['catalog']

	lNotes = []
	setHere = set()
	for sItem in out.listdir(sDir):
		if not sItem.endswith('.json'): continue
		sItemPath = pjoin(sDir, sItem)
		sKey = sItem.lower()[:-len('.json')]
		setHere.add(sKey)

		try:
			dItem = out.json(sItemPath)
		except ValueError as e:
			# Most likely a slip in a hand edit.  Say so and leave the entry
			# as it was, the file is there, it just can not be read.
			fLog.write("WARNING: %s is not valid JSON, its catalog entry was "
			           "left alone (%s)"%(sItemPath, str(e)))
			continue
		if not isinstance(dItem, dict) or ('type' not in dItem):
			continue     # some other file, not a catalog node

		dEntry = {'urls':[ _nodeUrl(dConf, sRootDir, sItemPath) ]}
		for s in 'label','title','type':
			if s in dItem:
				dEntry[s] = dItem[s]

		if sKey not in dCat: lNotes.append('+%s'%sKey)
		dCat[sKey] = dEntry

	if bPrune:
		sMine = _nodeUrl(dConf, sRootDir, sDir) + '/'
		for sKey in sorted(dCat):
			if sKey in setHere: continue
			lUrls = dCat[sKey].get('urls', []) if isinstance(dCat[sKey], dict) else []
			if (len(lUrls) == 0) or any(str(s).startswith(sMine) for s in lUrls):
				del dCat[sKey]
				lNotes.append('-%s'%sKey)

	return out.putJson(sCatPath, dObject, ' '.join(lNotes))


def refreshAbove(fLog, dConf, sRootDir, lLocalIds, out=None):
	"""Bring the Catalog nodes above the given items up to date, and no
	others.  Nothing is removed.

	Args:
		sRootDir - A root catalog directory, typically $DATASRC_ROOT

		lLocalIds - Local IDs of data sources (or of catalog levels), with
		   their capital letters, ex: ['Juno/WAV/Survey'].  For that one the
		   nodes juno/wav.json, juno.json and root.json are visited.

	Each node is visited once however many of the IDs are below it, lowest
	levels first so that a change on the way up is seen by the level above.
	"""
	if out is None: out = Writer()
	(sTopCat, sTopCatDir) = topCat(sRootDir)

	dNodes = {sTopCat: None}        # node file -> label for a new node
	for sLocalId in lLocalIds:
		lParts = [s for s in sLocalId.strip('/').split('/') if len(s) > 0]
		for i in range(1, len(lParts)):
			sNode = pjoin(sTopCatDir, *[s.lower() for s in lParts[:i]]) + '.json'
			dNodes[sNode] = lParts[i-1]

	for sNode in sorted(dNodes, key=lambda s: (-s.count(os.sep), s)):
		refreshNode(fLog, dConf, sRootDir, sNode, out, dNodes[sNode])


def _refreshDir(fLog, dConf, sRootDir, sDir, out):
	"""Bring every node in one catalog directory up to date, lower levels
	first.  Returns True if the directory holds any catalog node afterwards.
	"""
	(sTopCat, sTopCatDir) = topCat(sRootDir)

	# Something called "x" here may be a directory x/, a node x.json or both
	setNames = set()
	for sItem in out.listdir(sDir):
		if os.path.isdir(pjoin(sDir, sItem)):  setNames.add(sItem)
		elif sItem.endswith('.json'):          setNames.add(sItem[:-len('.json')])

	bAny = False
	for sName in sorted(setNames):
		sSub = pjoin(sDir, sName)
		sNode = sSub + '.json'

		# A directory of source definitions.  Its SourceSet node is made
		# over from what is in the directory.
		lSrcFiles = []
		if os.path.isdir(sSub):
			lSrcFiles = [pjoin(sSub, s) for s in g_tSrcFiles
			             if out.isfile(pjoin(sSub, s))]
		if lSrcFiles:
			sSet = os.path.relpath(sSub, sTopCatDir).replace(os.sep, '/')
			makeSrcSet(fLog, dConf, sSet, lSrcFiles, sNode, out)
			bAny = bAny or out.isfile(sNode)
			continue

		sType = None
		if out.isfile(sNode):
			try:
				dNode = out.json(sNode)
				sType = dNode.get('type') if isinstance(dNode, dict) else '?'
			except ValueError as e:
				fLog.write("WARNING: %s is not valid JSON, skipped (%s)"%(
					sNode, str(e)))
				bAny = True
				continue

		# A SourceSet node with no source definitions left under it.  It
		# was made from them and has nothing to say without them.
		if sType == 'SourceSet':
			out.remove(sNode, 'its source definitions are gone')
			continue

		if sType not in (None, 'Catalog'):
			if sType != '?': bAny = True
			continue             # not one of ours to keep up

		bBelow = False
		if os.path.isdir(sSub):
			bBelow = _refreshDir(fLog, dConf, sRootDir, sSub, out)

		# A plain directory with no catalog nodes anywhere under it is not
		# a catalog level, someone just keeps files there
		if (sType is None) and not bBelow:
			continue

		refreshNode(fLog, dConf, sRootDir, sNode, out, None, True)
		bAny = True

	return bAny


def refreshTree(fLog, dConf, sRootDir, out=None):
	"""Bring every node of a catalog up to date with the files on disk.

	  - SourceSet nodes are made over from the source definitions in their
	    directories, and made new where a directory has none yet.
	  - A SourceSet node whose source definitions are gone is removed.
	  - Catalog nodes get entries for what is in their directories and lose
	    the entries for what no longer is.  A Catalog node file itself is
	    not removed even when it ends up empty: a mission can be given a
	    title before it has any sources.
	"""
	if out is None: out = Writer()
	(sTopCat, sTopCatDir) = topCat(sRootDir)
	_refreshDir(fLog, dConf, sRootDir, sTopCatDir, out)
	refreshNode(fLog, dConf, sRootDir, sTopCat, out, None, True)


# ########################################################################## #

def _subNode(fLog, out, sPath):
	"""The node file behind a catalog entry, or None if there is no usable
	one.  An entry put in by hand to point at another server has no file
	here, and a file with a slip from a hand edit can not be read.  Neither
	may stop the listings from being made for everything else.
	"""
	if not out.isfile(sPath):
		return None
	try:
		dNode = out.json(sPath)
	except ValueError as e:
		fLog.write("WARNING: %s is not valid JSON, left out of the "
		           "listings (%s)"%(sPath, str(e)))
		return None
	return dNode if isinstance(dNode, dict) else None


def _gatherDas2List(fLog, out, dCatalog, sCatPath, sId):
	"""Starting with a given catalog point, at a given path and it's localID
	create the das2 server=list response entries.

	Args:
		dCatalog - The catalog to parse
		sCatPath - The filesystem path to this catalog
		sId - The Local ID by which this catalog is known

	Returns:
		A list of all souces and directories below this point.  Empty catalogs
		are ignored.
	"""

	if 'catalog' not in dCatalog: return []

	lKeys = list(dCatalog['catalog'])
	lKeys.sort()

	lEntries = []

	# First pass: add all my sub-catalogs and ask them to define themselves
	for sSub in lKeys:
		dSubEntry = dCatalog['catalog'][sSub]
		if dSubEntry.get('type') != 'Catalog': continue

		sSubPath = pjoin(sCatPath.replace('.json',''), sSub + '.json')
		dSubCat = _subNode(fLog, out, sSubPath)
		if dSubCat is None: continue

		# We can use the nice lable IF it's the same as the key when lowered
		if dSubCat['label'].lower() == sSub.lower():  sSubId = dSubCat['label']
		else: sSubId = sSub

		#print(dSubCat['label'], sSub.lower())
		#sys.exit(117)

		if len(sId) > 0: sSubId = "%s/%s"%(sId, sSubId)

		lSubEntries = _gatherDas2List(fLog, out, dSubCat, sSubPath, sSubId)

		if len(lSubEntries) > 0:
			lEntries += lSubEntries

	# Second pass: if I have any sources sets, pull up any das2 sources listed
	for sSub in lKeys:
		dSubEntry = dCatalog['catalog'][sSub]
		if dSubEntry.get('type') != 'SourceSet': continue

		# Replace sub entry with the full version
		sSubPath = pjoin(sCatPath.replace('.json',''), sSub + '.json')
		dSubCat = _subNode(fLog, out, sSubPath)
		if dSubCat is None: continue

		# Now go looking for Das2 sources
		for sSrc in dSubCat['catalog']:
			if dSubCat['catalog'][sSrc]['type'] == 'Das2DSDF':
				
				if dSubCat['label'].lower() == sSub.lower(): sSubId = dSubCat['label']
				else: sSubId = sSub

				if len(sId) > 0: sSubId = "%s/%s"%(sId, sSubId)

				if 'title' in dSubCat:
					lEntries.append( "%s|%s"%(sSubId, dSubCat['title']))
				else:
					lEntries.append("%s|"%sSubId)

				break  # ... because Highlander (there can be only one)

	# Third job: Only add my name if I had some entries and I am not the empty ID
	if (len(sId) > 0) and (len(lEntries) > 0):
		sEnt = "%s/|"%sId
		if 'title' in dCatalog: sEnt = "%s%s"%(sEnt, dCatalog['title'])
		lEntries.insert(0, sEnt)

	return lEntries

# ########################################################################## #
def _gatherFullList(fLog, out, dCatalog, sCatPath, sId, sUrl):
	"""Starting with a given catalog point, at a given path and it's localID
	create the flattened CSV of all sources and catalogs.
	
	Args:
		dCatalog - The catalog to parse
		sCatPath - The filesystem path to this catalog
		sId - The Local ID by which this catalog is known

	Returns:
		A list of all souces and directorise below this point.  Empty catalogs
		are ignored.
	"""

	if 'catalog' not in dCatalog: return []

	lEntries = []

	lKeys = list(dCatalog['catalog'])
	lKeys.sort()

	# If I'm a catalog, ask all my sub items to define themselves
	if dCatalog['type'] == 'Catalog':
		for sSub in lKeys:
			dSubEntry = dCatalog['catalog'][sSub]
			if dSubEntry.get('type') not in ('Catalog','SourceSet'): continue
	
			sSubPath = pjoin(sCatPath.replace('.json',''), sSub + '.json')
			sSubUrl =  dSubEntry['urls'][0]
			dSubCat = _subNode(fLog, out, sSubPath)
			if dSubCat is None: continue
	
			sSubId = dSubCat['label']
			if len(sId) > 0: sSubId = "%s/%s"%(sId, sSubId)
	
			lSubEntries = _gatherFullList(fLog, out, dSubCat, sSubPath, sSubId, sSubUrl)
	
			if len(lSubEntries) > 0:
				lEntries += lSubEntries

	# If I'm a source set, define entries directly.
	elif dCatalog['type'] == 'SourceSet':
		for sSub in lKeys:
			dSub = dCatalog['catalog'][sSub]

			if 'title' in dCatalog: sTitle = '%s, %s'%(dCatalog['title'], dSub['label'])
			else: sTitle = '%s, %s'%(dCatalog['label'], dSub['label'])

			# LocalID, Type, Title, Url, TargMime, Provides
			lEntry = [
				"%s/%s"%(sId, sSub), dSub['type'], sTitle, dSub['urls'][0], 
				dSub['mime']
			]
			if len(dSub['provides']) > 0: lEntry += dSub['provides']
			lEntries.append(lEntry)

	# Third job: If I have any entries, add my entry first
	if len(lEntries) > 0:
		lEntry = [sId, dCatalog['type'], "", sUrl, "application/json"]
		if 'title' in dCatalog: lEntry[2] = dCatalog['title']
		lEntries.insert(0, lEntry)

	return lEntries

# ########################################################################### #
def _expandToSource(fLog, out, dCat, sPath):
	"""Get a nested catalog by filling in all sub-items down to the source 
	level for a single catalog
	"""

	if 'catalog' not in dCat: return

	for sSub in dCat['catalog']:

		# If the sub is a catalog type, expand it 
		if dCat['catalog'][sSub].get('type') not in ('Catalog','SourceSet'):
			continue

		sSubPath = pjoin(sPath.replace('.json',''), "%s.json"%sSub)
		dSub = _subNode(fLog, out, sSubPath)
		if dSub is None: continue      # the short entry stays as it is
		dCat['catalog'][sSub] = dSub

		_expandToSource(fLog, out, dSub, sSubPath)


# ########################################################################### #

def updateLists(fLog, dConf, sRoot=None, out=None):
	"""
	Walk the sources updating the three collapsed lists.  Will update at least
	the catalogs:
		$DATASRC_ROOT/node.csv      Flat listing
	   $DATASRC_ROOT/catalog.json  Hierarchical listing
	   $DATASRC_ROOT/das2list.txt  (das2 compat)
	   $DATASRC_ROOT/hcat.json     (hapi compat)
	   ???                         (IVOA compat)

	By reading root.json and assuming that collections of sub objects are
	always in an adjacent sub-directory with the same name of a catalog, but
	with *.json stripped off.  For example for the catalog object:

		   /some/path/collection.json

   all directly referenced items will be in:

         /some/path/collection/

   This is just an internal local convention for das2py-servers and is not
   a property of federated das catalogs when accessed in the normal matter.
	"""

	lWrote = []
	if out is None: out = Writer()

	if sRoot == None:
		sRoot = dConf['DATASRC_ROOT']

	(sTopPath, _ignore) = topCat(sRoot)

	dTopCat = out.json(sTopPath)

	# Das2 list
	lDas2Items = _gatherDas2List(fLog, out, dTopCat, sTopPath, "") 

	lWrote.append( pjoin(sRoot, 'das2list.txt') )
	out.putText(lWrote[-1], "\n".join(lDas2Items) + "\n")

	# Flat all-sources list
	sTopUrl = "%s/%s"%(dConf['SERVER_URL'], bname(sTopPath))
	llCsvItems  = _gatherFullList(fLog, out, dTopCat, sTopPath, "", sTopUrl)

	# Get number of "provides" columns
	nMax = 0
	for lRow in llCsvItems:
		if len(lRow) > nMax: nMax = len(lRow)

	nProvides = nMax - 5

	lWrote.append( pjoin(sRoot, 'nodes.csv'))
	fOut = StringIO()
	fOut.write('"LocalID","Type","Title","URL","Item-MIME"')
	for i in range(nProvides):
		fOut.write(',"Provides-MIME"')
	fOut.write('\r\n')

	for lItem in llCsvItems:
		# CSV Rule: Double quotes if " appears in an item
		lItem = [s.replace('"','""') for s in lItem]
		sRow = ','.join(['"%s"'%s if len(s) > 0 else "" for s in lItem])

		if len(lItem) < nMax:
			sRow += ","*(nMax - len(lItem))

		fOut.write(sRow)
		fOut.write('\r\n')
	out.putText(lWrote[-1], fOut.getvalue())

	# Nested catalogs
	_expandToSource(fLog, out, dTopCat, sTopPath)
	dTopCat['title'] = 'Combined %s Server Catalog'%dConf['SERVER_NAME']

	lWrote.append( pjoin(sRoot, 'catalog.json'))
	out.putJson(lWrote[-1], dTopCat)

	return lWrote
	

# ########################################################################### #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.util.catalog
#
# A small catalog is made in a temporary directory and the files on disk are
# looked at after each step.

import shutil
import tempfile
import unittest


class _TestLog(object):
	def __init__(self):     self.lLines = []
	def write(self, sMsg):  self.lLines.append(str(sMsg))
	def text(self):         return '\n'.join(self.lLines)


class TestCatalog(unittest.TestCase):

	def setUp(self):
		self.fLog = _TestLog()
		self.sTmp = tempfile.mkdtemp(prefix='catalog_test_')
		self.sCat = pjoin(self.sTmp, 'catalog')
		sMime = pjoin(self.sTmp, 'mime.json')
		with open(sMime, 'w') as f: f.write('{}')
		self.dConf = {
			'SERVER_URL':'https://example.org/das', 'SERVER_NAME':'Test',
			'MIME_FILE':sMime,
		}

	def tearDown(self):
		shutil.rmtree(self.sTmp, ignore_errors=True)

	def _addSource(self, sLocalId, out=None):
		"""What an importer does for one source: the definition, then its
		SourceSet node"""
		dPaths = sourceFiles(self.sCat, sLocalId)
		os.makedirs(dname(dPaths['flex']))
		with open(dPaths['flex'], 'w') as f:
			json.dump({
				'type':'HttpStreamSrc', 'label':bname(sLocalId),
				'title':'About %s'%sLocalId, 'contacts':[],
				'interface':{
					'coords':{'time':{'label':'Time'}},
					'formats':{'das':{'mimeTypes':['application/vnd.das.stream']}},
				}
			}, f)
		self.assertTrue(makeSrcSet(self.fLog, self.dConf, sLocalId,
			[dPaths['flex']], dPaths['set'], out))

	def _import(self, lIds):
		out = Writer()
		for sId in lIds:
			self._addSource(sId, out)
		refreshAbove(self.fLog, self.dConf, self.sCat, lIds, out)
		updateLists(self.fLog, self.dConf, self.sCat, out)
		return out

	def _node(self, sRel):
		with open(pjoin(self.sCat, sRel)) as f:
			return json.load(f)

	def _what(self, out):
		"""{relative path: what} of a Writer's changes"""
		return dict((os.path.relpath(t[1], self.sCat), t[0]) for t in out.lChanges)

	def test_levels_above_a_source_are_made(self):
		self._import(['Juno/WAV/Survey'])
		self.assertEqual(list(self._node('root.json')['catalog']), ['juno'])
		# labels keep the capitals of the ID, directories are lower case
		self.assertEqual(self._node('root/juno.json')['label'], 'Juno')
		dWav = self._node('root/juno/wav.json')
		self.assertEqual(dWav['label'], 'WAV')
		self.assertEqual(dWav['catalog']['survey'], {
			'urls':['https://example.org/das/source/juno/wav/survey.json'],
			'label':'Survey', 'title':'About Juno/WAV/Survey', 'type':'SourceSet'})
		self.assertEqual(self._node('root.json')['catalog']['juno']['urls'],
			['https://example.org/das/source/juno.json'])
		self.assertIn('Juno/WAV/Survey', Writer().text(pjoin(self.sCat, 'nodes.csv')))

	def test_nothing_to_do_reports_nothing(self):
		self._import(['Juno/WAV/Survey', 'Juno/WAV/Burst', 'Chirp'])
		# the same import again
		out = Writer()
		refreshAbove(self.fLog, self.dConf, self.sCat, ['Juno/WAV/Survey'], out)
		updateLists(self.fLog, self.dConf, self.sCat, out)
		self.assertEqual(out.lChanges, [])
		# going over the whole tree finds nothing the import left undone
		out = Writer()
		refreshTree(self.fLog, self.dConf, self.sCat, out)
		updateLists(self.fLog, self.dConf, self.sCat, out)
		self.assertEqual(out.lChanges, [])

	def _deleteBurst(self):
		"""A source directory removed by hand, plus two hand edits that a
		cleanup has to leave alone"""
		self._import(['Juno/WAV/Survey', 'Juno/WAV/Burst'])
		shutil.rmtree(pjoin(self.sCat, 'root', 'juno', 'wav', 'burst'))

		dJuno = self._node('root/juno.json')
		dJuno['title'] = 'Typed in by hand'
		dJuno['catalog']['elsewhere'] = {'type':'Catalog',
			'urls':['https://other.example.com/das/source/juno/elsewhere.json']}
		with open(pjoin(self.sCat, 'root', 'juno.json'), 'w') as f:
			json.dump(dJuno, f, indent="  ")

	def test_update_removes_what_is_gone(self):
		self._deleteBurst()
		out = Writer()
		refreshTree(self.fLog, self.dConf, self.sCat, out)
		updateLists(self.fLog, self.dConf, self.sCat, out)

		dWhat = self._what(out)
		self.assertEqual(dWhat['root/juno/wav/burst.json'], 'removed')
		self.assertEqual(dWhat['root/juno/wav.json'], 'changed')
		self.assertFalse(os.path.exists(pjoin(self.sCat, 'root/juno/wav/burst.json')))
		self.assertEqual(list(self._node('root/juno/wav.json')['catalog']), ['survey'])
		self.assertNotIn('Burst', Writer().text(pjoin(self.sCat, 'nodes.csv')))
		lLines = changeLines(out, self.sCat)
		self.assertIn('changed  root/juno/wav.json  (-burst)', lLines)

		# the hand edits are still there
		dJuno = self._node('root/juno.json')
		self.assertEqual(dJuno['title'], 'Typed in by hand')
		self.assertIn('elsewhere', dJuno['catalog'])
		self.assertIn('wav', dJuno['catalog'])

	def test_dry_run_lists_the_same_and_writes_nothing(self):
		self._deleteBurst()
		dBefore = {}
		for (sDir, lDirs, lFiles) in os.walk(self.sCat):
			for sFile in lFiles:
				with open(pjoin(sDir, sFile), newline='') as f:
					dBefore[pjoin(sDir, sFile)] = f.read()

		dry = Writer(True)
		refreshTree(self.fLog, self.dConf, self.sCat, dry)
		updateLists(self.fLog, self.dConf, self.sCat, dry)

		dAfter = {}
		for (sDir, lDirs, lFiles) in os.walk(self.sCat):
			for sFile in lFiles:
				with open(pjoin(sDir, sFile), newline='') as f:
					dAfter[pjoin(sDir, sFile)] = f.read()
		self.assertEqual(dBefore, dAfter)

		real = Writer()
		refreshTree(self.fLog, self.dConf, self.sCat, real)
		updateLists(self.fLog, self.dConf, self.sCat, real)
		self.assertEqual(changeLines(dry, self.sCat), changeLines(real, self.sCat))
		self.assertGreater(len(real.lChanges), 3)

	def test_import_does_not_remove(self):
		self._deleteBurst()
		out = Writer()
		refreshAbove(self.fLog, self.dConf, self.sCat, ['Juno/WAV/Survey'], out)
		self.assertIn('burst', self._node('root/juno/wav.json')['catalog'])
		self.assertTrue(os.path.exists(pjoin(self.sCat, 'root/juno/wav/burst.json')))

	def test_new_source_dir_gets_a_node(self):
		# Definitions written by some other tool, with no SourceSet node
		# and no catalog levels above them
		self._import(['Juno/WAV/Survey'])
		sDir = pjoin(self.sCat, 'root', 'tracers', 'efi', 'spectra')
		shutil.copytree(pjoin(self.sCat, 'root', 'juno', 'wav', 'survey'), sDir)
		out = Writer()
		refreshTree(self.fLog, self.dConf, self.sCat, out)
		dWhat = self._what(out)
		for sRel in ('root/tracers/efi/spectra.json', 'root/tracers/efi.json',
		             'root/tracers.json'):
			self.assertEqual(dWhat[sRel], 'new')
		self.assertEqual(dWhat['root.json'], 'changed')
		self.assertIn('tracers', self._node('root.json')['catalog'])

	def test_damaged_node_is_left_alone(self):
		self._import(['Juno/WAV/Survey', 'Juno/Ephemeris/Orbit'])
		with open(pjoin(self.sCat, 'root', 'juno', 'ephemeris.json'), 'w') as f:
			f.write('{ "type":"Catalog", oops')
		out = Writer()
		refreshTree(self.fLog, self.dConf, self.sCat, out)
		self.assertIn('ephemeris.json is not valid JSON', self.fLog.text())
		self.assertIn('ephemeris', self._node('root/juno.json')['catalog'])
		self.assertEqual(out.lChanges, [])

	def test_one_line_for_each_file(self):
		out = Writer(True)
		out.putText('/c/a.json', '1', '+x')
		out.putText('/c/a.json', '2', '+y')
		out.putText('/c/b.json', '1')
		out.remove('/c/b.json')
		self.assertEqual(changeLines(out, '/c'), ['new      a.json  (+x +y)'])


if __name__ == '__main__':
	unittest.main()
