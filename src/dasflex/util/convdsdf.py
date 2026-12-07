""" dsdf compiler - Converts DSDF source description files into various useful 
things
"""

import sys   # <-- for debugging, remove before commit
import json  # <-- for debugging, remove before commit

from os.path import dirname as dname
from os.path import basename as bname
from io import StringIO
import re
import shlex

from . import formats
from dasflex import keys

g_tKeyConvention = formats.g_tKeyConvention

import das3

#########################################################################

g_d1s_mime = "application/octet-stream"
g_d2s_mime = "application/vnd.das2.das2stream"
g_d2x_mime = "application/vnd.das2.das2doc+xml" #; charset=utf-8 (*.d2x)
g_qs_mime  = "application/vnd.das2.qstream"

def stdFormKeys(sConvention):
	"""Get the standard time parameter keys based on the call convention
	For das flex, the key names are picked for coordinate names to help the
	developer keep different physical dimensions separate.

	Returns 
		(sTimeBegKey, sTimeEndKey, sTimeMaxBinSzKey, sIntervalKey, sOptKey)
	"""
	if sConvention in ("h-api","hapi"):
		return ('time.min', 'time.max', None, None, 'parameters')
	else:
		return ('start_time','end_time','resolution','interval','params')

##############################################################################

def _rawReadDsdf(fIn, fLog):
	"""Pass an open file handle in, get a dictionary out.
	Use codecs.open to read unicode files, and end a unicode string for the
	comment character.

	Throws ValueError with a line number if there is a syntax problem in
	the file.
	"""

	# custom config reader, can improve with a lib later if someone wants to
	lLines = fIn.readlines()
	#fLog.write("   TRACE: %s"%lLines)

	dDsdf = {}
	nLine = 0
	i = -1
	while i < len(lLines) - 1:
		i += 1

		#fLog.write("   TRACE: Reading line %d of %d"%(i+1, len(lLines)))
		sLine = lLines[i].strip()

		iComment = sLine.find(';')
		if iComment > -1:
			sLine = sLine[:iComment]

		if len(sLine) == 0:
			continue

		# Need to strip ' from the end of the current line before appending
		# and strip ' from the beginning of the next line before appending
		while sLine[-1] == '$':

			sLine = sLine[:-1].strip()

			if sLine[-1] == '+':
				sLine = sLine[:-1].strip()

			if sLine[-1] == "'":
				sLine = sLine[:-1]

			if i < (len(lLines) - 1):
				i += 1
				sNext = lLines[i].strip()
				if len(sNext) and (sNext[0] == "'"):
					sNext = sNext[1:]

				sLine += sNext

		iEquals = sLine.find('=')
		if iEquals < 1 or iEquals > len(sLine) - 2:
			fIn.close()
			raise ValueError(u"Error in %s line %d"%(fIn.name, nLine))

		sKey = sLine[:iEquals].strip()
		sVal = sLine[iEquals + 1:].strip(' \t\v\r\n')
		if sVal[0] == "'":
			sVal = sVal[1:]
		if sVal[-1] == "'":
			sVal = sVal[:-1]

		
		# Make every value a dictionary
		sPriKey = sKey
		sSubKey = '00'
		
		n = sKey.find('_')
		if n != -1:
			sPriKey = sKey[:n]

			sSubKey = sKey[n+1:]

			if (not sSubKey.isdigit()) or (len(sSubKey) != 2):
				#Actual _ not list item separater, set the key
				# back the way it was
				sPriKey = sKey
			else:
				sSubKey = "%02d"% int(sKey[n+1:], 10)

		elif sKey[-2:].isdigit():  # Handle thing00 i.e. '_' is missing (questionable)
			sPriKey = sKey[:-2]
			sSubKey = sKey[-2:]
		
		if sPriKey not in dDsdf:
			dDsdf[sPriKey] = {}

		dDsdf[sPriKey][sSubKey] = sVal

	return dDsdf

# ########################################################################## #

def loadDsdf(dConf, sName, sPath, fLog):
		"""Load a dsdf as a dictionary of dictionaries.  Every parameter becomes
		the key name for a dictionary of values.  Thus single values and
		lists take on the same form.

		dDsdf = {
			"reader":{"00": "/project/juno/etc/invoke.sh waves_survey_rdr"}
			"param" :{
				"00": "LFR_B | Low Frequency receiver, B channel",
				"01": "LFR_LO | Low frequency receiver E-lo channel"
			}

			... etc.
		}
		
		"""
		dDsdf = {}

		fIn = open(sPath, encoding='UTF-8')
		dDsdf = _rawReadDsdf(fIn, fLog)
		fIn.close()

		if len(dDsdf) == 0:
			raise ValueError("Data source file %s is empty"%sPath)

		# Say "takes an interval" the das2 way, so that the rest of the
		# import and das2 client programs know to send one.
		if _isDas1(dDsdf) and _das1Ephemeris(dDsdf):
			dDsdf['requiresInterval'] = {'00':'1'}

		dDsdf['__path__'] = sPath  # Save case-sensitive name and disk path
		dDsdf['__name__'] = bname(sName)

		# The case sensitive path portion that leads to this dsdf, without ".dsdf"
		#dDsdf['__caseid__'] = sPath.replace(dConf['DATASRC_ROOT'],'')
		#dDsdf['__caseid__'] = dDsdf['__caseid__'].rstrip('.dsdf')
		#dDsdf['__caseid__'] = dDsdf['__caseid__'].strip('/')

		return dDsdf

def dsdfEntry(dDsdf, sKey, nEnt = -1, oDefault = None):
	"""Return a dsdf Entry.  Entries are found by:

		(key name, entry number)

	If the entry number is less then 0, then the first entry is
	returned, whatever it's value.
	"""
	if sKey not in dDsdf: return oDefault

	if nEnt > -1:
		sEnt = "%02d"%nEnt
		if sEnt in dDsdf[sKey]: return dDsdf[sKey]
		else: return oDefault

	lEnts = list(dDsdf[sKey])
	lEnts.sort()
	return dDsdf[sKey][lEnts[0]]

##############################################################################
# These are used so much, just give it a variable

sV="value"
sT="title"

##############################################################################

def _atOrUnder(lTestPath, lTargPath):
	"""Does the front part of the lTestPath match the lTargPath"""

	# Test is too short to be at or under target
	if len(lTestPath) < len(lTargPath): return False

	for i in range(0, len(lTargPath)):
		if lTestPath[i] != lTargPath[i]:
			return False

	return True


def _leadsTo(lTestPath, lTargPath):
	"""Does the test path lead to the target path, any empty test path is
	assumed to lead to everything """

	# /a/b  (targ)

	# /     (test: true)
	# /a    (test: true)
	# /a/b  (test: false)

	if len(lTestPath) >= len(lTargPath): return False

	for i in range(0, len(lTestPath)):
		if lTestPath[i] != lTargPath[i]:
			return False

	return True

def _getDict(d, key):
	if key not in d: d[key] = {}
	return d[key]

def _getList(d, key):
	if key not in d: d[key] = []
	return d[key]
	
def _isTrue(d, key):
	if key not in d: return False
	if d[key].lower() in ('true','1','yes'):
		return True
	return False

def _isPropTrue(dProps, key):
	if key not in dProps: return False
	
	dSub = dProps[key]
	if '00' not in dSub: return False
	
	if dSub['00'].lower() in ('true','1','yes'):
		return True
	
	return False

def _isDas1(dProps):
	"""Does this DSDF describe a das1 reader?

	das1 readers write bare big-endian floats and leave the description
	of them to the DSDF.  There is no key for that, it is what a DSDF with
	a reader means when it claims none of the stream types.
	"""
	if 'reader' not in dProps: return False
	for sKey in ('qstream', 'das2Stream', 'das3Stream'):
		if _isPropTrue(dProps, sKey): return False
	return True

def _das1Ephemeris(dProps):
	"""das1 readers that take an interval ahead of the times are known by
	their form.  das2_from_das1 goes by the same two keys, the two tests
	have to agree or the reader gets its arguments out of place.
	"""
	return (dProps.get('form',{}).get('00','').strip().lower() == 'x_multi_y') \
		and ('items' in dProps)

def _readerOutput(dProps):
	"""What the first command of a source writes: [type, version, variant]

	The server does not run a das1 reader itself.  das2_from_das1 runs it
	and converts as the data arrive, so a das1 source starts out as das2.
	"""
	if _isPropTrue(dProps, 'qstream'):    return ['qstream', None, 'binary']
	if _isPropTrue(dProps, 'das2Stream'): return ['das', '2', 'binary']
	if _isPropTrue(dProps, 'das3Stream'): return ['das', '3', 'binary']
	return ['das', '2', 'binary']

def _dropKey(dDict, sKey):
	"""If the given dictionary has a top level key named 'internal', remove
	it and return the rest of the dictionary
	"""
	if sKey in dDict:
		dDict.pop(sKey)
	
	return dDict

def _confItem(dConf, sKey, sDefault):
	if (sKey in dConf) and (dConf[sKey] != None) and len(dConf[sKey]) > 0:
		return dConf[sKey]
	else:
		return sDefault

def _ageAuthNote(dProps):
	"""Returns a note indicating how old the data must be without requiring
	authentication.

	return (str) If an age note should be appended, None otherwise
	"""

	sRet = None

	if ('readAccess' not in dProps) or ('00' not in dProps['readAccess']):
		return sRet

	lMethods = [s.strip() for s in dProps['readAccess']['00'].split('|')]
	if len(lMethods) > 0:
		lMethOut = []
		for i in range(0, len(lMethods)):

			lMeth = [s.strip() for s in lMethods[i].split(':')]
			
			if len(lMeth) < 2:
				raise ValueError("Syntax error in 'readAccess' key values")

			sCheckType = lMeth[0].lower().strip()
				
			if sCheckType == 'age':
				sAge = lMeth[1].replace('y', ' years ').replace('m', ' months ')
				sAge = sAge.replace('d',' days ')
				
				sRet = "Requests for data older than %s"%sAge +\
				       "will not prompt for authentication."
				break
				
	return sRet

##############################################################################
def _mergeContacts(dOut, dProps, fLog):
	"""Dsdfs list sci contacts using the following format:
	
	name <email>[ , NEXT_NAME, <NEXT_EMAIL> ] ...
	
	Reformat this into a list of  { 'name', 'EMAIL'} and add to 'SCI_CONTACT'
	"""
	
	lOut = _getList(dOut, 'contacts')

	if 'sciContact' in dProps:
	
		lContacts = [ s.strip() for s in dProps['sciContact']['00'].split(',') ]
	
		for sContact in lContacts:
			iTmp = sContact.find('<')
			sWho = sContact
			if iTmp != -1:
				sWho = sContact[:iTmp].strip()
				sEmail = sContact[iTmp + 1:-1].strip()
				if len(sEmail) < 1: sEmail = None
				dContact = {'type':'scientific', 'name':sWho, 'email':sEmail}
			else:
				dContact = {'type':'scientific', 'name':sWho}
			
			if dContact not in lOut: lOut.append( dContact )

	
	if 'techContact' in dProps:
	
		lContacts = [ s.strip() for s in dProps['techContact']['00'].split(',') ]
	
		for sContact in lContacts:
			iTmp = sContact.find('<')
			sWho = sContact
			if iTmp != -1:
				sWho = sContact[:iTmp].strip()
				sEmail = sContact[iTmp + 1:-1].strip()
				if len(sEmail) < 1: sEmail = None
				dContact = {'type':'technical', 'name':sWho, 'email':sEmail} 
			elif len(sWho) > 0:
				dContact = {'type':'technical', 'name':sWho} 
		
			if dContact not in lOut: lOut.append( dContact )

def _mergeProto(dOut, dConf, dProps, fLog, sLocalId):
	# Drop remote server information.  The catalog will take care of 
	# remote servers.  No need to encourage fixed URLs

	dProto = _getDict(dOut, 'protocol')
	dProto['method'] = 'GET'
	
	sServer = dConf['SERVER_URL']
	
	dProto['convention']	= 'HTTP/1.1'
	sBaseUrl = "%s/source/%s/flex"%(sServer, sLocalId.lower())

	dProto['baseUrls'] = [sBaseUrl]

	return sBaseUrl


def _mergeSrcCoordInfo(dOut, dProps, fLog):
	"""Add "coordinates" info to the output dictionary.
	"""
	dIface  = _getDict(dOut, 'interface')
	dCoords = _getDict(dIface, 'coords')
	
	# By default das2 servers only know that there is a time coordinate
	# so set that one up.  
	dTime = _getDict(dCoords, 'time')

	(
		sBegKey, sEndKey, sResKey, sIntKey, sOptKey, sFmtKey, sVerKey, sKeyComp
	) = g_tKeyConvention
	
	if 'label' not in dTime: dTime['label']  = 'Time'

	# Use the lowest numbered example for the default range, interval
	dTime['props'] = {
		'min':{'label':'Minimum', sV:None},'max':{'label':'Maximum', sV:None},
		'units':{'value':'UTC'}
	}
		
	if 'requiresInterval' in dProps:
		dTime['props']['inter'] = {'label':'Interval', sV:None}
	else:
		dTime['props']['res'] = {'label':'Resolution', sV:None, "units":"s"}
	
	sNum = None

	# Don't mix in stuff that is not needed, no default values!
	#if 'exampleRange' in dProps:
	#	lNums = list(dProps['exampleRange'].keys())
	#	lNums.sort()
	#	sNum = lNums[0]
	#
	#	lTmp = [s.strip() for s in dProps['exampleRange'][sNum].split('|')]
	#	lTmp = [s.strip() for s in lTmp[0].split('to')]
	#	dTime['props']['min'][sV] = lTmp[0]		
	#	if len(lTmp) > 1:
	#		dTime['props']['max'][sV] = lTmp[1].replace('UTC','').strip()
	
	#if 'exampleInterval' in dProps:
	#	lNums = list(dProps['exampleRange'].keys())
	#	if not sNum or (not (sNum in lNums)):
	#		lNums.sort()
	#		sNum = lNums[0]
	#	if 'interval' not in dTime:
	#		fLog.write("ERROR: Updating from %s\n"%dOut['path'])
	#		
	#	dTime['props']['inter'][sV] = dProps['exampleInterval'][sNum]
	#else:	
	#	# Default to 1/2000th of the range, here's where we need the
	#	# das2 module.
	#	if dTime['props']['min'][sV] and dTime['props']['max'][sV]:
	#		dtBeg = das3.DasTime(dTime['props']['min'][sV])
	#		dtEnd = das3.DasTime(dTime['props']['max'][sV])
	#		dTime['props']['res'][sV] = (dtEnd - dtBeg) / 2000.0
				
	# Set up the alteration rules
	dTime['props']['min']['set'] = {'param':sBegKey, 'required':True}
	dTime['props']['max']['set'] = {'param':sEndKey, 'required':True}
	
	if 'validRange' in dProps:
		lTimeRng = _validRange(dProps['validRange']['00'], fLog)
		if lTimeRng:
			dTime['validRange'] = lTimeRng
	
	if 'requiresInterval' in dProps:
		dTime['props']['inter']['set'] = {'param':sIntKey, 'required':True}
		dTime['props']['inter']['title'] = 'Time interval between model calculations/interpolations'
		dTime['props']['inter']['description'] = 'This parameter is used with data '+\
			'generated from models or table interpolations such as SPICE Ephemerides '+\
			'and magnetic field models'
	else:
		dTime['props']['res']['set'] = {'param':sResKey, 'required':False}
		dTime['props']['res']['title'] = 'The maximum time bin width for bin-reduced data in seconds'
		dTime['props']['res']['description'] = 'The server will return data at '+\
			'or better than the given x-axis resolution if possible.  Leave '+\
			'un-specified to get data at intrinsic resolution without server side averages'

	if 'coord' in dProps:
		for sNum in dProps['coord']:
			lItem = [s.strip() for s in dProps['coord'][sNum].split('|')]
			if lItem[0].lower() == 'time':
				if len(lItem) > 1:  dTime['title'] = lItem[1]
			else:
				dVar = _getDict(dCoords, lItem[0])
				dVar['label'] = lItem[0][0].upper() + lItem[0][1:]
				if len(lItem) > 1: dVar['title'] = lItem[1]
				if len(lItem) > 2: dVar['props'] = {'units':{'value':lItem[2]}}

def _longest(l):
	lN = [len(s) for s in l]
	return l[ lN.index(max(lN)) ]

def _mergeSrcDataInfo(dOut, dProps, fLog):
	"""In general the das2 server has no understanding of output data 
	values.  This information can be given explicitly in a .json file
	or as a fallback, the .dsdf file can be scraped for hints.
	"""

	# Fallback to scraping the dsdf, if nothing here don't make an
	# empty section
	if ('item' not in dProps) and ('data' not in dProps): return
	
	# Make minimal entries for the data items
	dIface  = _getDict(dOut, 'interface')
	dData = _getDict(dIface, 'data')
	if 'item' in dProps:
		for sNum in dProps['item']:
			lItem = [s.strip() for s in dProps['item'][sNum].split('|')]
			
			dVar = _getDict(dData, lItem[0])
			dVar['label'] = lItem[0][0].upper() + lItem[0][1:]
			if len(lItem) > 1: dVar['title'] = lItem[1]
			if len(lItem) > 2: dVar['props'] = {'units': {'value':lItem[2]}}
		
	if 'data' in dProps:
		for sNum in dProps['data']:
			lItem = [s.strip() for s in dProps['data'][sNum].split('|')]
		
			dVar = _getDict(dData, lItem[0])
			dVar['label'] = lItem[0][0].upper() + lItem[0][1:]
			if len(lItem) > 1: 
				# Assume the longests item is the title.  This is silly but
				# it exists because DSDFs weren't that standard.
				dVar['title'] = _longest(lItem)

			if len(lItem) > 2: dVar['props'] = {'units': {'value':lItem[2]}}

def _hasParam(dParams, sName):
	"""
	Look through items like:
	   param_00 = 'doggy | some info | some more info | other info'

	and see if the leading string ('doggy' above) matches sName
	"""
	for sParam in dParams:
		l = [s.strip() for s in dParams[sParam].split('|')]
		if len(l) and l[0].lower() == sName.lower():
			return True

	return False

class DsdfParam(object):
	"""
	Hold information for a single DSDF "param_XX" value

	New for v0.6 (2026-03-06): Assume options follow the 
	   "Structured Sub-values for Params"
	   entry on the Wiki at:
	   https://github.com/das-developers/das2docs/wiki/Structured-Sub%E2%80%90values-for-Params
	
	According to that document there are up 4 section in a parameter listing, ex:

	   param_00 = 'name0 | label0 | output0 | constraint0'
	   param_11 = 'name0 | label0 | output0 | constraint0'

	with the ancillary item:

		paramSep="sepchar"

	which is only used if whitespace isn't the separator. Param section 
	requirements:

	name
	----
	Required, has a formation rule of a-Z A-Z 0-1 [._-+:]

	label (optional)
	----------------
	String to display to the user, use name if not present

	output (optional)
	-----------------
	@ character represents a human entered value, all other characters
	transmitted as is.  If not present, send the name value.

	constraint (option)  ->  constraint_type : constraint values
	-------------------
	The most complicated. If not present, anything can be submitted by the user.
	Otherwise the types are:

      `option:` Send 1 of the constrain values
	   `set:` Send 1-N of the constraint values
      `range:` Send value between given min and max (integer, float, time autodetect)
	"""

	def __init__(self, sPath, sKey, sValue, sInfo=None):
		"""
		sKey ex: 'param_XX'
		         'name   | label                      | output | constraint'
		sVal ex: 'sensor | Output WBR data for sensor | @      | set: , Bx By Bz Ex Eu Ev Ew'
		"""
		lParam = [s.strip() for s in sValue.split('|') ]
		if len(lParam) == 0:
			raise ValueError("%s: Key %s has no value"%(sPath, sKey))

		self.sName = lParam[0].lower()
		self.sLabel = lParam[0]
		self.sNotes = sInfo
		self.sTitle = self.sLabel if len(lParam) < 2 else lParam[1]
		self.sValue = self.sName  # By default, assume it's a flag till proven otherwise
		self.sPrefix = None       # By default, no prefix
		self.sConstraint = None
		self.sType = 'string'     # Basic type, not enums of flagsets
		self.lConsItems = []
		#self.sSetSep = ' '
		
		if len(lParam) > 2:
			s = lParam[2]
			n = s.find("@")
			if n < 0:
				self.sType = 'boolean'   # no user string entered, so just a toggle
				self.sValue = lParam[0]
			elif n == 0:
				self.sValue = None   # User supplies the value
			else:  #n > 0
				self.sPrefix = s[:n] # Supply a prefix when transmitting the value
				self.sValue = None   # and user supplies the value
		else:
			self.sType = 'boolean'

		if len(lParam) > 3:        # We have a constraint.  See what kind it is
			lConstraint = [s.strip() for s in lParam[3].split(':')]
			self.sConstraint = lConstraint[0].lower()

			if len(lConstraint) != 2:
				raise ValueError("%s: Key %s can't find : separated contraint list in %s"%(
					sPath, sKey, lParam[3]
				))
			self.lConsItems = [s.strip() for s in lConstraint[1].split() ]
			for s in self.lConsItems:
				if len(s) == 0:
					raise ValueError("Empty constraint value")

			if self.sConstraint  == 'option':
				self.sType = 'string'

			elif self.sConstraint == 'range':
				if len(self.lConsItems) > 2 and self.lConsItems[1].lower() == 'to':
					# Drop the 'to', ignore the units
					self.lConsItems = [self.lConsItems[0], self.lConsItems[2]] 

				if self.lConsItems[0] >= self.lConsItems[1]:
					raise ValueError("%s: Key %s min value is greater than or equal to the max value in %s"%(
						sPath, sKey, " ".join(self.lConsItems)
					))
				# type detection
				try:
					b,e = int(self.lConsItems[0], 10), int(self.lConsItems[0], 10)
					self.sType = 'integer'
				except ValueError:
					try:
						b,e = float(self.lConsItems[0]), float(self.lConsItems[0])
						self.sType = 'real'
					except ValueError:
						try:
							b,e = das3.DasTime(self.lConsItems[0]), das3.DasTime(self.lConsItems[0])
							self.sType = 'isotime'
						except ValueError:
							self.sType = 'string'

			elif self.sConstraint == 'set':
				raise ValueError("%s: Key %s, multi select options not supported for %s"%(
					sPath, sKey, lParam[3]
				))
				#self.sSetSep = self.lConsItems[0]
				#self.lConsItems = self.lConsItems[1:]
				#self.sType = 'string'

			else:
				raise ValueError("%s: Key %s unknown constraint type %s"%(
					sPath, sKey, self.sContraint
				))



def _mergeDas2Params(dOut, dProps, fLog):
	"""Merge in params.  This is a das2 thing.  Any option that is needs
	to be handled by the reader and is not a time parameter is crammed into
	params, seriously overloading that one setting.  

	How these are converted to http_param entries.

	1. If everything can be represented as 
	


	Arguments
	  dOut - A dictionary representing the entire JSON output document
	  dProps - The parsed DSDF properties as output by parseDas22SrcProps
	
	We'll classify this object as a string or a flag-set.  If the dsdf
	props provides keys that look like this:
	
	  param_00 = 'thing | description of thing'
	  param_01 = 'other | description of other'
	  ...
	  
	Then set this up as a flagset, otherwise use a generic string option.
	
	Though the final file will likely be hand edited, make a Reader Options
	entry as a courtesy.

	NOTE: If the option 'ascii' is found, it is silently dropped as dasFlex
	      has standardized text output
	"""

	(
		BEG_KEY, END_KEY, RES_KEY, INTR_KEY, OPT_KEY, FMT_KEY, VER_KEY, COMP_KEY
	) = g_tKeyConvention

	sPath = dProps['__path__']

	lParams = []                           # Parse all the 'param_XX' statements
	if 'param' in dProps:
		lNums = list(dProps['param'])
		lNums.sort()
		for sNum in lNums:
			sInfo = None
			if ('paramInfo' in dProps) and (sNum in dProps['paramInfo']):
				sInfo = dProps['paramInfo']['00']

			#sys.stderr.write(
			#	"path=%s, param=%s, props=%s, info=%s\n"%(
			#		sPath, "param_%s"%sNum, dProps['param'][sNum], sInfo
			#))

			p = DsdfParam(sPath, "param_%s"%sNum, dProps['param'][sNum], sInfo)
			if p.sName != 'ascii':
				lParams.append(p)
		
	sParamSep = ' '
	if ('paramSep' in dProps) and ('00' in dProps['paramSep']):
		sParamSep = dProps['paramSep']['00']

	if len(lParams) == 0:                  # Some readers have no options at all
		return 
	
	# Make the lone HTTP GET parameter, this may be complex because das2
	# overloaded 'params=' with very complex arguments
	bUseFlags = (len(lParams) > 0)

	dProto = _getDict(dOut, 'protocol')
	dGet = dProto['httpParams']
	
	if not bUseFlags:               # Single normal option, no enum flags!
		p = lParams[0]
		dGet[OPT_KEY] = { 'required':False, 'type': p.sType }

		if p.sValue:  dGet[OPT_KEY]['value']  = p.sValue
		if p.sPrefix: dGet[OPT_KEY]['prefix'] = p.sPrefix

		if p.sConstraint == 'range': 
			dGet[OPT_KEY]['range'] = p.lConsItems
		elif p.sConstraint == 'option':
			dGet[OPT_KEY]['enum'] = p.lConsItems
			dGet[OPT_KEY]['type'] = 'enum'
		else:
			raise ValueError("Unknown constraint type %s"%p.sConstraint)

	else:  # Gotta cram 'em into a flagset, the bane of the das2 API

		# The simpilest flagsets just have a name and 'string' data type
		# and pass through all values from the interface

		dFlags = {}
		dGet[OPT_KEY] = { 
			'required':False, 'type':'FlagSet', 'flagSep': sParamSep, 'flags': dFlags
		}
		
		# All sub flag values and enums get piled into a generic flag set.
		# range values are lost and enums aren't checked at this level
		# ... hope they are distinct!
		for p in lParams:
			dFlag = {}
			dFlag['type'] = p.sType  # Basic type
			if p.sValue:  dFlag['value']  = p.sValue
			if p.sPrefix: dFlag['prefix'] = p.sPrefix

			# Not allowing in sets for now...
			#if p.sSetSep:
			#	if p.sSetSep == sFlagSep:
			#		raise ValueError(
			#			"%s: A param subset separator is the same as the paramsSep='%s' value"%(
			#			dProps['__path__'], sParamSep
			#		))
			#	dFlag['subSep'] = p.sSetSep
			
			dFlags[p.sName] = dFlag
			
	# Now make all the interface options. This is simpler then above as there is 
	# one interface option for each param_XX line.

	# Some limitations of building interfaces from dsdf files:
	# 1. There is no default value provided, make assumptions
	# 2. No enum string translation, enum values in the interface must protocol layer

	dIface = _getDict(dOut, 'interface')
	dOpts = _getDict(dIface, 'options')
	dOpts['label'] = 'Options'
	dOpts['title'] = 'Optional properties for this data source'
	dOptProps = _getDict(dOpts, 'props')
	
	for p in lParams:
		# Das2 params always starts unset, and are never required
		dOProp = {'label':p.sLabel, 'set':{'required':False, 'param':OPT_KEY} }
		if p.sTitle: dOProp['title'] = p.sTitle
		if p.sNotes: dOProp['notes'] = p.sNotes

		if bUseFlags:
			dOProp['set']['flag'] = p.sName

		if p.sType == 'boolean':
			dOProp['type']  = 'boolean'
			dOProp['value'] = False
			dOProp['set']['value'] = True
		else:
			dOProp['value'] = None
		
		if p.sConstraint == 'range': 
			dOProp['set']['range'] = p.lConsItems
		elif p.sConstraint == 'option':
			dOProp['set']['enum'] = []
			dOProp['type']  = 'enum'
			for s in p.lConsItems:  
				dOProp['set']['enum'].append({"value":s})  # No pval here for das2
		elif p.sConstraint != None:
			raise ValueError("%s: Unknown constraint type %s"%(sPath, p.sConstraint))

		dOptProps[p.sName] = dOProp

	# Older code that attempted to set default values, maybe reuse?
	#if not bFlagSet:
	#	dOpt = _getDict(dOptProps, 'extra')
	#	dOpt['value'] = ''
	#	
	#	if 'exampleParams' in dProps:
	#		for sNum in lNums:
	#			if sNum in dProps['exampleParams']:
	#				dOpt['value'] = dProps['exampleParams'][sNum]
	#			break # Only take the first one since that's what's used for the
	#			      # example time.  We want the entire example to hang together
	#			
	#	dOpt['set'] = {'param':sOptKey}
	#	dOpt['name'] = 'Extra Reader Parameters'
	#	if 'description' in dGet[sOptKey]:
	#		dOpt['description'] = dGet[sOptKey]['description']
		
	# If it's a flag_set, output one option per flag.  Be on the lookout
	# for flags that have type 'integer' and 'real'  These should became
	# text options not booleans
	#else:
	#	for sFlag in dFlags:
	#		dFlag = dFlags[sFlag]
	#		sOptName = sFlag.strip('-').strip().lower()
	#		dOpt = _getDict(dOptProps, sOptName)
	#		dOpt['title'] = dFlag['title']
	#		dFlag.pop('title')
			
	#		if ('type' in dFlag) and (dFlag['type'] in ('real','integer')):
	#			dOpt['type'] = dFlag['type']
	#			dOpt['value'] = None
	#			if sFlag in dDefs: dOpt['value'] = dDefs[sFlag]
	#			dOpt['set'] = {'param':sOptKey, 'flag':sFlag}
						
	#		else:
	#			dOpt['type'] = 'boolean'
	#			dOpt['value'] = False
	#			dOpt['set'] = {'value':True, 'param':sOptKey, 'flag':sFlag}
				
	# If we want to do this as an enum this it would look like:
	#
	#    "units":{
	#    "value":"V/m",
	#    "set":{
	#    	"param":"read.options",
	#    	"map":[
	#    		{"value":"raw", "flag":"--units=DN"},
	#    		{"value":"V**2 m**-2 Hz**-1", "flag":"--units=SD"},
	#    		{"value":"W m**-2 Hz**-1", "flag":"--units=PF"}
	#    	]
	#    }	
						
	
def _validRange(sValue, fLog):
	"""Split a DSDF validRange, 'BEGIN to END [UTC]', into its two ends.

	The trailing UTC is a das2 units string.  It is dropped here so that
	the catalog holds two plain times, or a time and the word "now", which
	is what the programs that read the catalog expect.  Times in a DSDF
	are to be readable by DasTime (day of year forms included); one that
	is not gets a warning and is passed on as written, the admin may know
	something this program does not.

	Returns: A two element list, or None if the value has no ' to ' in it.
	"""
	lRng = [s.strip() for s in re.split(r'\s+to\s+', sValue.strip(), 1)]
	if len(lRng) != 2:
		fLog.write("   WARNING: validRange '%s' is not 'BEGIN to END', "
		           "ignored"%sValue)
		return None

	if lRng[1].lower().endswith('utc'):
		lRng[1] = lRng[1][:-3].strip()

	for s in lRng:
		if s.lower() == 'now': continue
		try:
			das3.DasTime(s)
		except ValueError:
			fLog.write("   WARNING: validRange end '%s' can not be read as "
			           "a time"%s)
	return lRng


def _checkExampleFormats(dOut, fLog):
	"""Drop examples that ask for an output format this source does not
	have.  Run after the formats section is in place.

	An example with a dead link on a public page is worse than one example
	fewer, and the importer's log is where the admin will see why.
	"""
	dIface = dOut.get('interface', {})
	lKeep = []
	for dExample in dIface.get('examples', []):
		bOkay = True
		for sKey in dExample['settings']:
			lPath = sKey.split('/')
			if lPath[0] != 'formats': continue
			dAt = dIface
			for sPart in lPath:
				dAt = dAt.get(sPart) if isinstance(dAt, dict) else None
			if not (isinstance(dAt, dict) and ('set' in dAt)):
				fLog.write("   WARNING: example '%s' dropped, the source has "
				           "no output format '%s'"%(
				           dExample.get('label', '?'), lPath[1]))
				bOkay = False
		if bOkay:
			lKeep.append(dExample)

	if 'examples' in dIface:
		if lKeep: dIface['examples'] = lKeep
		else:     del dIface['examples']


def _mergeExamples(dOut, dProps, sBaseUrl, fLog):
	'''Merge in examples from the DSDF into the interface section.
	
	Note: This is a bit difficult as examples are specified from the point of
	view of the final user interface.  This is important because examples 
	shouldn't change depending on the underlying protocol.  In catalog terms
	this means examples can be defined at the source collection level.

	By skiping over the protocol level definition for examples, this function
	must by tightly coupled with decisions made in _mergeDas2Params.  For the
	
	"name":  (required)
	"title": (optional)
	"query":{
	   "coord.time.min":  (required)
	   "coord.time.max":  (required)
	   "coord.time.res":  (optional - set if reducable, or an interval)
	   "option.extra":    (optional - Set if extra parameters not parsable)
	   "option.[A, B, ]:  (optional - Set if extra parameters are flags)
	}

	The DSDF keys, where NN ties the lines of one example together:

	   exampleRange_NN    = 'BEGIN to END [UTC] [| LABEL]'   (required)
	   exampleParams_NN   = 'reader options'
	   exampleInterval_NN = seconds, for sources that require an interval
	   exampleFormat_NN   = 'cdf'     the output format, one of the names
	                        in the formats section (das, csv, cdf, ...).
	                        Left out, the example gives a das stream.
	
	Args:
		dOut - The output HttpStreamSrc object which must have it's
		   'interface' section already defined!
	'''

	if 'interface' not in dOut:
		raise ValueError('inteface section not defined, call _mergeDas2Params() first')
	
	# Match up the example range with example params and example interval
	# Stuff like this is annoying and why we should have moved to a
	# structured config file long ago
	lRange = []
	lParams = []
	lInterval = []
	
	if 'exampleRange' in dProps:
		lRange = list(dProps['exampleRange'].keys())
		lRange.sort()
		
	if 'exampleParams' in dProps:
		lParams = list(dProps['exampleParams'].keys())
		
	if 'exampleInterval' in dProps:
		lInterval = list(dProps['exampleInterval'].keys())
	
	if len(lRange) == 0: return   # No examples provided
	
	lExamples = []
	for sNum in lRange:
		bKeep = True
		dQuery = {}
		dExample = {"settings":dQuery}
			
		# The value is 'BEGIN to END [UTC] [| LABEL]'.  Hold on to the label
		# part here, the range part is split again below.
		lTmp = [s.strip() for s in dProps['exampleRange'][sNum].split('|', 1)]
		sLabel = lTmp[1] if len(lTmp) > 1 else ''

		lTmp = [s.strip() for s in re.split(r'\s+to\s+', lTmp[0], 1)]
		
		if len(lTmp) < 2: continue  # Invalid range string
			
		sBeg = lTmp[0]
		sEnd = lTmp[1].replace('UTC','').strip()
		dQuery["coords/time/props/min"] = sBeg
		dQuery["coords/time/props/max"] = sEnd
			
		# See if we need resolution or interval
		if sNum in lInterval:
			dQuery['coords/time/props/inter'] = dProps['exampleInterval'][sNum]
		else:
			# Default to 1/2000th of the range, here's where we need the das2 module.
			dtBeg = das3.DasTime(sBeg)
			dtEnd = das3.DasTime(sEnd)
			dQuery["coords/time/props/res"] = (dtEnd - dtBeg) / 2000.0

		if sLabel:
			dExample['label'] = sLabel
		else:
			if sNum in lInterval:
				dExample['label'] = "Example %s - %s to %s @ %s s"%(
					sNum,sBeg,sEnd,dProps['exampleInterval'][sNum]
				)
			else:
				dExample['label'] = "Example %s - %s to %s"%(sNum,sBeg,sEnd)

		
		# By default flags are coverted to individual options by value.  This
		# means there is a translation from:
		#
		#  param_00 = "10khz | display data sampled at 25.2 ksps with a 10 kHz filter"
		#  param_01 = "1khz | display data sampled at 25.2 ksps with a 1 kHz filter" 
		#
		# To these interface values:
		# 
		#  options.10kHz = true
		#  options.1kHz = true
		#
		# And to these HTTP param flags:
		#
		#  ?read.opts=10kHz 1kHz&
		#
		# So if a given set of exampleParams exists, we have to determine which
		# UI options to set based on the example parameters.  The fall back is
		# Always the option.extra string value.
		
		if sNum in lParams:
			sOpts = dProps['exampleParams'][sNum]
			if ('options' not in dOut['interface']) or ('extra' in dOut['interface']['options']):
				# Assume no 'param_' items in the DSDF so all options must just
				# be crammed into a string.  Same thing is true if the interface
				# parser just gave up on made an 'extra' item.
				dQuery['options/props/extra'] = sOpts
			else:
				# Okay, param_00 and friends were defined, so set each one
				lFlags = sOpts.split()
				for sFlag in lFlags:
					dQuery['options/props/%s'%sFlag.lower()] = True

		# The output format.  Whether the source has it is not known yet,
		# the formats section is made after this, see _checkExampleFormats
		if sNum in dProps.get('exampleFormat', {}):
			sFmt = dProps['exampleFormat'][sNum].strip().lower()
			if sFmt:
				dQuery['formats/%s/props/enabled'%sFmt] = True

		#if sBaseUrl[-1] in ('?','&'): sSep = ""
		#elif '?' in sBaseUrl: sSep = '&'
		#else: sSep = '?'

		#dExample['url'] = "%s%s%s"%(sBaseUrl, sSep, '&'.join(lQuery))
		
		# TODO: Merge in examples from the DSDFs with hand entered ones
		lExamples.append( dExample )
		
	if len(lExamples) > 0:
		dProto = _getDict(dOut, 'interface')
		dProto['examples'] = lExamples

# ########################################################################## #

def _mergeFormat(dConf, dOut, dProps, fLog):

	# If this really is one of my data sources, add in the extra formatting
	# options provided by this server

	sMe = dConf['SERVER_URL']
	bIsMe = True

	if 'server' in dProps and '00' in dProps['server']:
		sSrv = dProps['server']['00']
		lSrv = [ s.strip() for s in sSrv.split('|')]
		if len(lSrv) > 1:
			sServer = lSrv[1].strip('/')
		else:
			sServer = lSrv[0].strip('/')

		bIsMe = (sServer == sMe)
		if sServer != sMe:
			dOut['interface']['formats'] = {}
	
	lRdrOut = _readerOutput(dProps)

	# Add our supported output conversion interface controls and parameters
	dOut['interface']['formats'] = formats.getFormatSelection(dConf, lRdrOut)
	
	formats.addFormatHttpParams(dConf, dOut['protocol']['httpParams'], lRdrOut)


# ########################################################################## #

def makeGetSrc(fLog, dConf, sPath, sLocalId = None, lFilters = []):
	"""Create an HttpStreamSrc object from a DSDF file and the given server
	configuration information.

	Output makes assumptions about the query parameter interface of the 
	server and format conversion capabilities.

	Args:
		fLog - An object with a .write method
		dConf - The das2 server configuration dictionary
		sPath - The path to the DSDF file
		sLocalId - The local ID of the data source, ex: 'Juno/WAV/Survey'
		lFilters - Any additional filter commands to add, for example a 
		   PSD generator or a SPICE data addition

	Throws:
		QueryError if dsdf doesn't exist
		RemoteServer if dsdf is for someone else
		ServerError if there is a syntax error or other misconfiguration
	"""

	if len(lFilters) > 0:
		raise ValueError("Adding stream filter commands is not yet implemented")

	sName = bname(sPath).replace(".dsdf","")
	dDsdf = loadDsdf(dConf, sName, sPath, fLog)

	dOut = {}

	# The disk entries may have been hand edited.  Don't override the name and
	# description, go ahead and smash the type and path
	if ('localId' in dDsdf) and ('00' in dDsdf['localId']):
		dOut['label'] = bname(dDsdf['localId']['00'])
	else:
		dOut['label'] = dDsdf['__name__']

	if 'description' in dDsdf: 
		dOut["title"] = dDsdf['description']['00']
	dOut['type'] = 'HttpStreamSrc'
	dOut['version'] = "0.7"

	if 'summary' in dDsdf:
		lKeys = list(dDsdf['summary'].keys())
		lKeys.sort()
		sDesc = '\n'.join([dDsdf['summary'][sKey] for sKey in lKeys])
		dOut['description'] = sDesc

	# potentially override the base url and set the protocol convention
	if not sLocalId:
		if ('localId' in dDsdf) and ('00' in dDsdf['localId']):
			sLocalId = dDsdf['localId']['00']
		else:
			raise ValueError("localId not supplied and not in %s"%sPath)

	sBaseUrl = _mergeProto(dOut, dConf, dDsdf, fLog, sLocalId)
	
	# make an ID for the datasource if requested
	#if sIdRoot:
	#	sSrvPath = '.'.join(dNode['_srvPath'])
	#	sUid = sIdRoot + sSrvPath.lower().replace(' ','_')
	#	if 'uris' in dNode:
	#		if sUid not in dNode['uris']:
	#			dNode['uris'].append(sUid)
	#	else:
	#		dNode['uris'] = [sUid]
	#if 'uris' in dNode:
	#	dOut['uris'] = dNode['uris']
		
	_mergeContacts(dOut, dDsdf, fLog)
	_mergeSrcCoordInfo(dOut, dDsdf, fLog)
	_mergeSrcDataInfo(dOut, dDsdf, fLog)

	# Set the authentication information
	dProto = dOut['protocol']
	sRealm = dsdfEntry(dDsdf, 'securityRealm')
	sAccess = dsdfEntry(dDsdf, 'readAccess')
	if sAccess:
		lMethods = [s.strip() for s in sAccess.split('|')]
		lOutMeth = []

		for sMethod in lMethods:
			lInMeth = [s.strip() for s in sMethod.split(':')]
			if len(lInMeth) < 2:
				raise ValueError("Syntax error in 'readAccess' key value")

			sCheck = lInMeth[0].lower()
			if (sCheck == 'age') and (lOutMeth.count('age') == 0):
				lOutMeth.append('query')
			elif (sCheck in ('group','user')) and (lOutMeth.count('http-basic') == 0):
				lOutMeth.append('http-basic')

		dProto['authorization'] = {"required":True, "methods":lOutMeth}

		sAgeNote = _ageAuthNote(dDsdf)
		if sAgeNote:
			dProto['authorization']['description'] = sAgeNote
	else:
		dProto['authorization'] = {'required':False}
	
	dGet = {}
	dProto['httpParams'] = dGet
	
	(
		sBegKey, sEndKey, sResKey, sIntKey, sOptKey, sFmtKey, sVerKey, sKeyComp
	) = g_tKeyConvention


	dGet[sBegKey] = {
		'required':True, 'type':'isotime',
		'label':'Min Time', 'title':'Minimum time value to stream',
	}
		
	dGet[sEndKey] = {
		'required':True, 'type':'isotime',
		'label':'Max Time', 'title':'Maximum Time Value to stream',
	}
	
	# See if requires interval is set, if not
	if _isPropTrue(dDsdf, 'requiresInterval'):
		dGet[sIntKey] = {
			'required':True, 'type':'real', 'units':'s',
			'label':'Interval'
		}

	else:
		dGet[sResKey] = {
			'required':False, 'type':'real', 'units':'s',
			'label':'Resolution'
		}

	# Convert any read params to a read.options parameter
	_mergeDas2Params(dOut, dDsdf, fLog)
		
	# Provide examples for external interfaces
	_mergeExamples(dOut, dDsdf, sBaseUrl, fLog)
	_mergeFormat(dConf, dOut, dDsdf, fLog)
	_checkExampleFormats(dOut, fLog)

	return dOut

# ########################################################################## #

def _mergeWsProto(dOut, dConf, dProps, fLog, sLocalId):
	# Drop remote server information.  The catalog will take care of 
	# remote servers.  No need to encourage fixed URLs

	dProto = _getDict(dOut, 'protocol')
	
	sServer = dConf['SERVER_URL']
	
	dProto['subprotocols'] = ['forward-stream-v1.das2.org']
	sBaseUrl = "%s/%s/flexRT"%(dConf['WEBSOCKET_URI'], sLocalId.lower())

	dProto['baseUrls'] = [sBaseUrl]

	return sBaseUrl

# ########################################################################## #

def _mergeWsFormat(dConf, dOut, dProps, fLog):

	# Different flex servers can have different capabilities so we *really*
	# shouldn't make api.json files for others.  I have done so here, but
	# they aren't in the catalog at least and they are hidden from wget.
	
	# If this really is one of my data sources, add in the extra formatting
	# options provided by this server

	sMe = dConf['SERVER_URL']
	bIsMe = True

	if 'server' in dProps and '00' in dProps['server']:
		sSrv = dProps['server']['00']
		lSrv = [ s.strip() for s in sSrv.split('|')]
		if len(lSrv) > 1:
			sServer = lSrv[1].strip('/')
		else:
			sServer = lSrv[0].strip('/')

		bIsMe = (sServer == sMe)
		if sServer != sMe:
			dOut['interface']['formats'] = {}
	
	lRdrOut = _readerOutput(dProps)

	# Add our supported output conversion interface controls and parameters
	dOut['interface']['formats'] = formats.getFormatSelection(dConf, lRdrOut, True)
	
	formats.addFormatHttpParams(dConf, dOut['protocol']['httpParams'], lRdrOut, True)

# ########################################################################## #
def hasRtSupport(fLog, dConf, sPath):

	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)

	return ('realTime' in dProps)

def getLocalId(fLog, dConf, sPath):
	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)

	if ('localId' in dProps) and '00' in dProps['localId']:
		return dProps['localId']['00']
	else:
		return None

def getDescription(fLog, dConf, sPath):
	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)

	if ('description' in dProps) and '00' in dProps['description']:
		return dProps['description']['00']
	else:
		return None

# ########################################################################## #
def makeSockSrc(fLog, dConf, sPath, sLocalId=None):
	"""Create an WebSockSrc object from a DSDF file and the given server
	configuration information.  

	Requires a DSDF with the setting:

	   realTime = 1  (or equivalent)

	The difference between the HTTP get interface an the websocket interface
	is that web-sockets exist to support real-time display.  Real time readers
	must be able to handle the new time range parameters:

	   start: "isotime" or "now"
	   stop:  "isotime" or "forever"

	if the reader does not support the meta-times above for its time range
	then it can't support a real-time query and thus 

	   realTime = 0 

	should be set, or not included at all.

	In addition, the a websocket server must be enabled.  To enable the
	websocket server set:

	   WEBSOCKET_URI

	in the corresponding dasflex.conf.

	returns (dict): If the source has realTime = 1, None otherwise.
	"""

	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)

	if ('realTime' not in dProps) or ('WEBSOCKET_URI' not in dConf):
		return None

	sName = bname(sPath).replace(".dsdf","")
	dDsdf = loadDsdf(dConf, sName, sPath, fLog)

	dOut = {}

	# The disk entries may have been hand edited.  Don't override the name and
	# description, go ahead and smash the type and path
	dOut['label'] = dDsdf['__name__']
	if 'description' in dDsdf: 
		dOut["title"] = dDsdf['description']['00']
	dOut['type'] = 'WebSockSrc'
	dOut['version'] = "0.1"

	# potentially override the base url and set the protocol convention
	if not sLocalId:
		if ('localId' in dProps) and ('00' in dProps['localId']):
			sLocalId == dProps['localId']['00']
		else:
			raise ValueError("localId not supplied and not in %s"%sPath)
					
	sBaseUrl = _mergeWsProto(dOut, dConf, dDsdf, fLog, sLocalId)
	
	# make an ID for the datasource if requested
	#if sIdRoot:
	#	sSrvPath = '.'.join(dNode['_srvPath'])
	#	sUid = sIdRoot + sSrvPath.lower().replace(' ','_')
	#	if 'uris' in dNode:
	#		if sUid not in dNode['uris']:
	#			dNode['uris'].append(sUid)
	#	else:
	#		dNode['uris'] = [sUid]
	#if 'uris' in dNode:
	#	dOut['uris'] = dNode['uris']
		
	_mergeContacts(dOut, dDsdf, fLog)
	
	_mergeSrcCoordInfo(dOut, dDsdf, fLog)
	_mergeSrcDataInfo(dOut, dDsdf, fLog)
	
	# Set the authentication information
	dProto = dOut['protocol']	
	if 'securityRealm' in dDsdf:
		sAuthContact = None
		for dContact in dOut['contacts']:
			if dContact['type'] == 'scientific':
				sAuthContact = dContact['name']
				break

		dProto['authorization'] = {'required':True, 'contact':sAuthContact}
		dProto['authentications'] = [{
			'method':'HTTP/Basic','realm':dDsdf['securityRealm']['00']
		}]
	else:
		dProto['authorization'] = {'required':False}
	
	dGet = {}
	dProto['httpParams'] = dGet
	
	(
		sBegKey, sEndKey, sResKey, sIntKey, sOptKey, sFmtKey, sVerKey, sKeyComp
	) = g_tKeyConvention


	dGet[sBegKey] = {
		'required':True, 'type':'isotime',
		'label':'Min Time', 'title':'Minimum time value to stream',
	}
		
	dGet[sEndKey] = {
		'required':True, 'type':'isotime',
		'label':'Max Time', 'title':'Maximum Time Value to stream',
	}
	
	# See if requires interval is set, if not
	if _isPropTrue(dDsdf, 'requiresInterval'):
		dGet[sIntKey] = {
			'required':True, 'type':'real', 'units':'s', 'label':'Interval'
		}

	else:
		dGet[sResKey] = {
			'required':False, 'type':'real', 'units':'s', 'label':'Resolution'
		}

	# Convert any read params to a read.options parameter
	_mergeDas2Params(dOut, dDsdf, fLog)
		
	# Provide examples for external interfaces
	_mergeExamples(dOut, dDsdf, sBaseUrl, fLog)
	_mergeWsFormat(dConf, dOut, dDsdf, fLog)
	_checkExampleFormats(dOut, fLog)

	return dOut

# ########################################################################## #

def _das1Command(dConf, dProps, sLocalId, sDas1Path):
	"""The start of the command that stands in for a das1 reader

	das2_from_das1 reads the copy of the DSDF kept in the catalog, runs the
	reader named there and writes a das2 stream.  It builds the packet
	header from the DSDF, so the keys it can not do without are checked
	here, at import, where the person who can fix the file sees the message.
	"""
	sPath = dProps['__path__']
	tForms = ('x_multi_y', 'x_tagged_y_scan', 'x_y_z')

	sForm = dProps.get('form',{}).get('00','').strip().lower()
	if not sForm:
		raise ValueError(
			"%s: has none of the keys das2Stream, das3Stream or qstream, so "
			"it is taken to describe a das1 reader, but the 'form' key such "
			"a reader needs is missing.  If the reader writes a das2 stream "
			"add the line: das2Stream = 1"%sPath
		)
	if sForm not in tForms:
		raise ValueError("%s: das1 form '%s' is not known, use one of: %s"%(
			sPath, sForm, ', '.join(tForms)
		))

	# Only seen for a file that sets requiresInterval by hand, loadDsdf
	# sets it for the ones das2_from_das1 gives an interval
	if _isPropTrue(dProps, 'requiresInterval') and not _das1Ephemeris(dProps):
		raise ValueError(
			"%s: requiresInterval is set, but a das1 reader is given an "
			"interval only when it has form = x_multi_y and an 'items' key"%sPath
		)

	if not sDas1Path:
		from . import catalog
		sDas1Path = catalog.sourceFiles(dConf['DATASRC_ROOT'], sLocalId)['das1']

	return "%s %s"%(
		dConf.get('DAS1_TO_DAS2', 'das2_from_das1'), shlex.quote(sDas1Path)
	)

def makeInternal(fLog, dConf, sPath, sLocalId, lFilters = [], sDas1Path = None):
	"""Get all the items needed for the internal server interface that are
	not to be sent out to the clients.  This includes:

	commands
		read.      (from reader=, das2Stream=, qstream=)
		date.
		bin.       (from reducer=, das2Stream=, qstream=)
		format.    (just include everything we have)

	authorization (from readAccess=, from securityRealm=)

	Args:
		lFilters - A list of filter plugins for items like PSD 
		           and SPICE X-Forms

		sDas1Path - Where the copy of a das1 DSDF is going to be written,
		           the first command of a das1 source reads it.  Not used
		           for other sources.  If None the standard place in the
		           server's catalog is used.
	"""

	dOut = {}

	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)
	bDas1 = _isDas1(dProps)
	
	# Save the mime-type for the command inputs and outputs
	lRdrOut = _readerOutput(dProps)
	dOutType = {'type':lRdrOut[0]}
	if lRdrOut[1]: dOutType['version'] = lRdrOut[1]

	(
		sBegKey, sEndKey, sResKey, sIntKey, sOptKey, sFmtKey, sVerKey, sKeyComp
	) = g_tKeyConvention

	dParams = _getDict(dOut, 'parameters')
	dTr = _getDict(dParams, 'translate')
	for sSys in ('das2','hapi'):
		(sBegTr, sEndTr, sResTr, sIntTr, sOptTr) = stdFormKeys(sSys)
		dTr[sSys] = {
			sBegTr:sBegKey, sEndTr:sEndKey, sOptTr:sOptKey, 'start':sBegKey, 
			'stop':sEndKey, 'server':None, 'dataset':None
		}
		if sSys == 'das2':
			dTr[sSys][sResTr] = sResKey
			dTr[sSys][sIntTr] = sIntKey

	# Make generic output file naming instructions
	(sF, sA) = ('function', 'args')
	dFiles = _getDict(dOut, 'files')
	lBaseName = _getList(dFiles, 'baseName')
	lId = [s.lower() for s in sLocalId.split('/')]
	lBaseName.append({sF:'echo',    sA:[ "%s_%s_"%tuple(lId[:2])  ]} )
	lBaseName.append({sF:'isorange',sA:["#[%s]"%sBegKey, "#[%s]"%sEndKey]} )
	dCmds = _getDict(dOut, 'commands')
	
	# By default, both das2 and dasFlex sources output the same thing
	# User can customize if desired downstream
	
	# Reader Section #################################
	if 'reader' in dProps and '00' in dProps['reader']:
		sRdr = dProps['reader']['00']

		# Look for $(PARAMS) substitutions in the file to make a read.options
		# subsitution in the command line
		iBeg = sRdr.find('$(PARAMS')
		if (iBeg != -1) and (not bDas1):
			iEnd = sRdr[iBeg:].find(')')
			if iEnd == -1:
				fLog.write("Invalid DSDF: %s"%dProps['__path__'])
				return
			else:
				iEnd += iBeg + 1
			
			sSub = sRdr[iBeg+2:iEnd-1]
			lSub = sSub.split(',')
			
			if len(lSub) > 1:
				sOptTplt = '#[%s # @ # %s]'%(sOptKey, lSub[1])
			else:
				sOptTplt = '#[%s # @ #]'%sOptKey

			sCmd = "%s%s%s"%(sRdr[:iBeg], sOptTplt, sRdr[iEnd+1:])
		else:
			sCmd = sRdr

		# A das1 reader is not run from here.  das2_from_das1 takes the
		# same arguments a das2 reader does, in the same order, and passes
		# them on to the reader named in its copy of the DSDF.
		if bDas1:
			sCmd = _das1Command(dConf, dProps, sLocalId, sDas1Path)

		#lBaseName.append({sF:'timeres', sA:["_", "#[%s#@#]"%sResKey, "s"]})

		# Two variations, one for requires interval
		sInterval = ''
		if _isPropTrue(dProps, 'requiresInterval'):  # Ephemeris readers
			 lBaseName.append({sF:'timeres', sA:["_", "#[%s]"%sIntKey]})
			 sInterval = '#[%s] '%sIntKey
			
		if _isPropTrue(dProps, 'dropParams'):
			dReader = {'template':'%s %s#[%s] #[%s]'%(sCmd, sInterval, sBegKey, sEndKey)}
		else:
			dReader = {'template':
				'%s %s#[%s] #[%s] #[%s#@#]'%(sCmd, sInterval, sBegKey, sEndKey, sOptKey
			)}

		lBaseName.append({sF:'normparams', sA:'#[%s#@#]'%sOptKey})

		dReader['label']  = 'Reader'
		dReader['title']  = 'Full resolution upstream data reader'
		if bDas1:
			dReader['title'] = 'Full resolution das1 reader, converted to das2 as it runs'
		dReader['output'] = dOutType
		dReader['order']  = 1
		sRdr = dOutType['type']
		dReader['activation'] = [
			{"key":sBegKey},
			{"key":sFmtKey, "value":dOutType['type']}
		]
		if 'version' in dOutType:
			dReader['activation'].append({
				"key":sVerKey, "value":dOutType['version']
			})
			sRdr += dOutType['version'].split('.')[0]

		sRdr += '_reader'

		dCmds[sRdr] = dReader

	# Is reduction allowed? ####################################
	bReduce = True
	if ('reducer' in dProps) and '00' in dProps['reducer']:
		if dProps['reducer']['00'] in ('not_reducable','not_reducible'):
			bReduce = False

	if bReduce:
		sReducer = None
		sRedCmdSec = 'das_average'
		if dOutType['type'] == 'qstream':
			sRedCmdSec = 'qstream_average'
		# Specific reducer overrides any automatic decisions
		if ('reducer' in dProps) and '00' in dProps['reducer']:
			sReducer = dProps['reducer']['00']
		else:
			# Go by data type and config settings.  Assume the reducer
			# doesn't change the format
			if dOutType['type'] == 'das':
				if dOutType['version'] == '2':
					if 'D2S_REDUCER' in dConf:
						sReducer = dConf['D2S_REDUCER']
				elif dOutType['version'] == '3':
					# das3 sources get an averaging stage even if the
					# server's config predates the setting.  Without one a
					# das3 source could only be cached at full resolution,
					# and a client asking for one minute averages would be
					# sent everything.
					sReducer = dConf.get('D3S_REDUCER', 'das3_bin_avgsec')

			elif dOutType['type'] == 'qstream':
				if 'QDS_REDUCER' in dConf:
					sReducer = dConf['QDS_REDUCER']

		if sReducer:
			dCmds[sRedCmdSec] = {
				'label':sReducer,
				'template':'%s #[%s]'%(sReducer, sResKey),
				'activation':[{"key":sResKey,"value":0,"compare":"gt"}],
				'input': dOutType, 'output': dOutType,
				'order': 3
			}
			lBaseName.append({sF:'timeres', sA:['_','#[%s#@#]'%sResKey,'s']})
	
	# Cache Section #####################################
	# Writes the cache settings that webutil/cache.py reads (described at
	# the top of that file).  Each DSDF cacheLevel line becomes one entry
	# of "blockSets", a block size and a resolution.  "cacheSets" lists the
	# reader option strings that may be cached, first match wins.  Which
	# query parameters carry the time range is not written here, the cache
	# code reads that from the query interface in flex.json.
	if 'cacheLevel' in dProps:

		dCache = _getDict(dOut, 'cache')

		# The reader options string is the only identity leaf a das2.2
		# source can carry; coords and format.* are excluded by design.
		dCache['mnemonics'] = {sOptKey: 'o'}

		dSchemeToSize = {
			"yearly":"1 year", "monthly":"1 month", "daily":"1 day",
			"hourly":"1 hour", "perminute":"1 minute", "persecond":"1 s"
		}

		lSets = []
		lRules = []
		bCatchall = False
		for sLevel in sorted(dProps['cacheLevel']):
			l = [s.strip() for s in dProps['cacheLevel'][sLevel].split('|')]
			if len(l) < 2:
				fLog.write("ERROR: Misconfigured cache level in %s"%dProps['cacheLevel'][sLevel])
				continue
			sRes = l[0]

			if l[1] not in dSchemeToSize:
				fLog.write("ERROR: Misconfigured cache block size in %s"%l)
				continue

			# Old das2.2 levels wrote bare seconds; the new schema wants
			# an explicit unit everywhere a human might read it
			if sRes.lower() != 'intrinsic':
				try:
					float(sRes)
					sRes = '%s s'%sRes
				except ValueError:
					pass

			dSet = {'blocks': [dSchemeToSize[l[1]]], 'res': [sRes]}
			if dSet not in lSets:
				lSets.append(dSet)

			# A das2.2 level restricted to one reader options string is,
			# in the new schema, an identity gate, not a blockSet member
			if len(l) > 2 and len(l[2]) > 0:
				dRule = {'policy':'keep', 'exact':True,
				         'match':{sOptKey:l[2]}}
				if dRule not in lRules:
					lRules.append(dRule)
			else:
				bCatchall = True

		dCache['blockSets'] = lSets
		if bCatchall or (len(lRules) == 0):
			lRules.append({'policy':'keep'})
		dCache['cacheSets'] = lRules

	# Authorization
	sRealm = None
	if 'securityRealm' in dProps and '00' in dProps['securityRealm']:
		sRealm = dProps['securityRealm']['00']

	if 'readAccess' in dProps and '00' in dProps['readAccess']:
		dAuth = _getDict(dOut, 'authorization')
		dAllow = _getDict(dAuth, 'allow')

		lMethods = [s.strip() for s in dProps['readAccess']['00'].split('|')]
		if len(lMethods) > 0:
			lMethOut = []
			lGroups = []
			lUsers = []
			for i in range(0, len(lMethods)):

				lMeth = [s.strip() for s in lMethods[i].split(':')]
				#fLog.write("DEBUG: auth methods %s"%lMeth)
				if len(lMeth) < 2:
					raise ValueError("Syntax error in 'readAccess' key value")

				sCheckType = lMeth[0].lower().strip()
				
				if sCheckType == 'age':
					dAllow['params'] = [{
						"value":"#[%s]"%sEndKey, "compare":"le", "to":"age %s"%lMeth[1],
					}]
				elif sCheckType == 'group':
					lGroups.append(lMeth[1])
				elif sCheckType == 'user':
					lUsers.append(lMeth[1])

			if len(lGroups) > 0 or len(lUsers) > 0:
				dAllow['passfile'] = {}
				if sRealm: dAllow['passfile']["realm"] = sRealm
				if len(lGroups) > 0: dAllow['passfile']['groups'] = lGroups
				if len(lUsers) > 0: dAllow['passfile']['users']  = lUsers
				

	# Formatting commands and default format
	# Put in auto-keys and translations for other systems by default
	dDefParams = _getDict(dParams, 'defaults')
	if _isPropTrue(dProps, 'qstream'):
		lRdrOut = ['qstream', None, 'binary']
		dDefParams["das2"] = {keys.FMT_TYPE:"qstream"}
		dDefParams["flex"] = {keys.FMT_TYPE:"qstream"}

	elif _isPropTrue(dProps, 'das2Stream'):
		lRdrOut = ['das', '2', 'binary']
		# flex requests can handle das2 streams, we're not pulling a python here
		dDefParams["das2"] = {keys.FMT_TYPE:"das",keys.FMT_VERSION:"2"}
		dDefParams["flex"] = {keys.FMT_TYPE:"das",keys.FMT_VERSION:"2"}

	elif _isPropTrue(dProps, 'das3Stream'):
		lRdrOut = ['das', '3', 'binary']
		dDefParams["flex"] = {keys.FMT_TYPE:"das",keys.FMT_VERSION:"3"}
		
	else:
		# A das1 reader, or a source with no reader of its own.  das1 is
		# converted by the first command, see _readerOutput().
		lRdrOut = ['das', '2', 'binary']
		dDefParams["das2"] = {keys.FMT_TYPE:"das",keys.FMT_VERSION:"2"}
		if bDas1:
			dDefParams["flex"] = {keys.FMT_TYPE:"das",keys.FMT_VERSION:"2"}


	# Add our supported output conversion interface controls and parameters
	dFmtCmds = formats.getCommands(dConf, lRdrOut)
	for sCmd in dFmtCmds:
		dCmds[sCmd] = dFmtCmds[sCmd]

	return dOut

# ########################################################################### #
# Given a dsdf, make an old das2 interface file #

def makeD2t(fLog, dConf, sPath):

	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)

	tDrop = (
		'reader', 'reducer', 'compressor', 'readAccess', 'groupAccess',
		'hapi', 'subSource', 'hapi', 'readerCmd', 'reducerCmd', 'exampleQuery',
		'readerTrans','coverageReducer','hasCoverage', '__path__'
	
		# Autoplot developers built a hard limit buffer into their das2 info
		# parser.  Try to route around the problem by dropping extra stuff
		,'paramValInfo'
	)

	# To a das2 client a das1 source is a das2 source, the conversion is
	# the server's business.  The keys that describe the reader's bare
	# output mean nothing to it, and y_coordinate alone can hold a thousand
	# numbers.
	if _isDas1(dProps):
		tDrop += (
			'form', 'items', 'ny', 'label(', 'format', 'x_parameter', 'x_unit',
			'x_sample_width', 'y_parameter', 'y_unit', 'y_coordinate',
			'z_parameter', 'z_unit', 'z_fill'
		)
		dProps['das2Stream'] = {'00':'1'}

	tSingletons = (
		'description','das2Stream','qstream','validRange','server',
		'techContact','sciContact', 'securityRealm',

		# Autoplot matches this name exactly; left indexed as
		# requiresInterval_00 it goes unrecognized and the client sends
		# resolution= instead of interval=, starving model-type readers
		'requiresInterval'
	)

	"""Write a utf-8 string that contains the stream"""
	fOut = StringIO()
	
	fOut.write("<stream version=\"2.2\">\r\n")
	fOut.write("  <properties\r\n")
	
	for sKey in dProps.keys():

		bCont = False
		for sTmp in tDrop:
			if sKey.startswith(sTmp):
				bCont = True
				break
		
		if bCont: continue

		if not isinstance(dProps[sKey], dict): continue

		# Now we're at the level where each item is a list, need to put them
		# back together for output
		for sSubKey in dProps[sKey]:
		
			# Replace special characters
			lValue = list( dProps[sKey][sSubKey])
			dReplace = {'&':'&amp;', '"':'&quot;', "'":'&apos;', "<":"&lt;",
		            	'>':'&gt;', '(':'', ')':''}
			lRepKeys = dReplace.keys()
			
			lNewValue = [None]*len(lValue)
			for i in range(0, len(lValue)):
				if lValue[i] in lRepKeys:
					lNewValue[i] = dReplace[ lValue[i] ]
				else:
					lNewValue[i] = lValue[i]
					
			sValue = "".join(lNewValue)

			if (sSubKey == '00') and (sKey in tSingletons):
				fOut.write( '    %s="%s"\r\n'%(sKey, sValue.strip("'")))
			else:
				fOut.write( '    %s_%s="%s"\r\n'%(sKey, sSubKey, sValue.strip("'")))

	fOut.write('  />\r\n')
	fOut.write('</stream>')
	sOut = fOut.getvalue()

	sRet = "[00]%06d%s"%(len(sOut), sOut)
	
	return sRet

# ########################################################################## #
# A real blast from the past... das1! 

def makeDas1(fLog, dConf, sPath):

	# For a das1 reader, output the dsdf itself.  das2_from_das1 reads it
	# each time the source is queried, see _das1Command().
	sName = bname(sPath).replace(".dsdf","")
	dProps = loadDsdf(dConf, sName, sPath, fLog)

	if not _isDas1(dProps):
		return None

	# das2_from_das1 puts every key it has no use for in the stream header.
	# The ones that are instructions to this server, access rules among
	# them, are not for clients to read, so those lines are left out.
	tDrop = (
		'localid', 'readaccess', 'groupaccess', 'securityrealm', 'reducer',
		'dropparams', 'requiresinterval', 'cachelevel', 'example', 'param',
		'server'
	)

	lOut = []
	bDropping = False   # True inside a dropped value that runs over lines
	bContinued = False  # True if the line before ended with a '$'
	with open(sPath, 'r') as fIn:
		for sLine in fIn:
			sCode = sLine.split(';')[0].strip()
			if not bContinued:
				sKey = sCode.split('=')[0].strip().lower()
				bDropping = sKey.startswith(tDrop)
			bContinued = sCode.endswith('$')
			if not bDropping:
				lOut.append(sLine)

	return ''.join(lOut)

	


