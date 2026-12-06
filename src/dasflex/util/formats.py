"""Helpers related to output formatting"""

import os.path
import json

from dasflex import conf

g_sDas1File = 'das1.pro'
g_sParamSecFrac = "format.secfrac"
g_sParamSigDigit = "format.sigdigit"
g_sParamDelim = "format.delim"
g_sParamNoComp = 'format.cdf.nocomp'

# This is just a convetion used by this server, federated catalog items
# advertise thier keys in an API file.
g_tKeyConvention = (
	"read.time.min", "read.time.max", "bin.time.max", "read.time.inter",
	"read.opts", "format.type", "format.version", g_sParamNoComp
)

# ########################################################################## #

def stripCppComments(sPath):
	"""See conf.stripJsonComments, this is the older name for it"""
	return conf.stripJsonComments(sPath)

def loadCommentedJson(sPath):
	"""Read a JSON file that may contain // comments.

	See conf.loadJson, this is the older name for it.
	"""
	return conf.loadJson(sPath)

# ######################################################################### #
def getMime(dMimes, sType, sVersion, sSerial):
	"""Given info on an output type, define the mime string

	Args:
		sType - The basic type, one of 'das', 'csv', 'png', 'qstream', etc.
		sVersion - A type version some of the early das versions are just
		   octet-streams
		sSerial - Sometimes the same information can be represented multiple
		   ways (binary, text, xml)

	Returns a (mime type, extension, title) tuple
	"""

	sMime = None
	sExt = None
	sTitle = None

	if sType not in dMimes:
		return (None, None, None)

	dType = dMimes[sType]

	# The defaults
	sMime = dType['mime']
	sExt  = dType['extension']
	sTitle = dType['title']

	# Override for version
	dVer = {}
	if 'version' in dType:
		if sVersion in dType['version']:
			dVer = dType['version'][sVersion]

			sMime = dVer['mime']
			sExt  = dVer['extension']
			sTitle = dVer['title']
	
	# Override for variant
	if 'variant' in dVer:
		if sSerial in dVer['variant']:
			dVariant = dVer['variant'][sSerial]

			sMime = dVariant['mime']
			sExt  = dVariant['extension']
			sTitle = dVariant['title']

	return (sMime, sExt, sTitle)

#############################################################################

def getFormatSelection(dConf, lRdrOut, bWebSockConn=False):
	"""
	Args:
		dConf (dict) - The server configuration information
		lRdrOut (tuple) - The default output type and version (sType, sVersion, sVariant)

	Return (dict):
	   A format controls interface suitable for conversion to a json description

	Notes:
	Here we solve for the formats that can be supported and return them as
	output options.  Since the rule in das2 is that everything is a stream,
	so long as A -transforms-> B and B -transforms-> C, then A -> C.
	
	Unrolled List of all outputs and mimes:

	Type    Ver  Variant MIME                             Ext  Note
	----    ---  ------- ------------------------        ----  ------------------
	das     1.0  binary  application/octet-stream         .bin  Pile of big-endian floats
	das     1.0  text    text/plain                       .tab  A pile of numbers
	
	das     1.1  binary  application/vnd.das2.das1stream  .d1s  Tagged das1
	das     1.1  text    text/vnd.das2.das1stream         .d1t

	das     2    binary  application/vnd.das2.das2stream  .d2s
	das     2    text    text/vnd.das2.das2stream         .d2t
	
	das     3    binary  application/vnd.das.stream       .das   Can contain verson 3
	
	das     3    text    text/vnd.das.stream              .tdas  files, but usable for
	das     3    xml     application/vnd.das.doc+xml      .xdas  others as well.
	das     3    json    application/vnd.das.doc+json     .jdas  

	h-api        text    text/csv                         .csv

	qstream      binary  application/vnd.das2.qstream     .qds

	png                  image/png                        .png

	csv                  text/csv                         .csv

	cdf                  application/x-cdf                .cdf

	votable      header  application/x-votable+xml        .xml
	votable      data    application/octet-stream         .bin
	

	Some transforms are missing, currently only the following work:

	  das1 [all variants] -> das1 [text] 

	  das2 [all variants] -> das2 [text]
	                      -> h-api
	                      -> png [maybe]
                         -> csv
                         -> cdf
     
     das3 [all variants] -> csv
                         -> cdf

	  qstream -> png [maybe] 

	What we want is:

	  das1 [all variants] -> das2 [binary]
     
     das2 [binary]       -> das2 [text]
	  das2 [all variants] -> das3 [binary]

	  das3 [all variants] -> das3 [text,xml]
	  das3 [all variants] -> csv
	                      -> cdf
	                      -> png
	                      -> votable
	                      -> h-api
	"""

	#####
	#   TODO: Replace with a list of atomic transitions and a solver
	#

	# Load the mime dictionary
	if 'MIME_FILE' not in dConf:
		raise EnvironmentError("MIME_FILE is not defined in your dasflex.conf file.")

	if not os.path.isfile(dConf['MIME_FILE']):
		raise EnvironmentError("Move %s.example to %s to finish server configuration"%(
			dConf['MIME_FILE'],dConf['MIME_FILE']
		))

	dMime = loadCommentedJson(dConf['MIME_FILE'])

	dFmts = {}

	sRdr = lRdrOut[0]
	sVer = lRdrOut[1]
	sVar = lRdrOut[2]


	# General properties to add in for many text formats
	dTextOpts = {
		"fracSecs":{
			"label":  "Factional Seconds",
			"title": "Number of fractional seconds digits in text streams",
			"value": 3,
			"set":{"param":g_sParamSecFrac}
		},
		"sigDigits":{
			"label":"Significant Digits",
			"title":"General significant digits for values in text streams",
			"value":5,					
			"set":{"param":g_sParamSigDigit}
		}
	}
	lTextOptOrder = ['sigDigits','fracSecs']

	# Stream formats.....

	# Handle qstream
	if sRdr == 'qstream':
		dSettings = {
			"enabled":{'type':'boolean', "value":True,
				"set":{"param":"format.type", "value":"qstream"},
			}
		}
		dFmts['qstream'] = {
			"label":"QStream",
			"title":"Native Autoplot data format",
			"mimeTypes":[getMime(dMime, 'qstream', None, 'binary')[0]],
			'props':dSettings
		}

		if 'QDS_TO_UTF8' in dConf:
			dSettings['serial'] = {
				"label":"Serialization",
				"value":"binary",
				"set":{
					"param":"format.serial",
					"enum": [{"value":"text"},{"value":"binary"}]
				}
			}
			dFmts['qstream']['mimeTypes'].append(getMime(
				dMime, 'qstream',None,'text')[0]
			)

			# Don't know if qds transformer has sig-digit options don't add them
			# in for now.
	
	elif sRdr == 'das':
		lMimes = []
		lPropOrder = ['enabled']
		dFmts['das'] = {
			"label":"Das Stream",
			"title":"Streaming format for plots",
			"mimeTypes":lMimes,
			'props':{
				"enabled":{'type':'boolean', "xorGroup":"format", "value":True, 
					"set":{"value":True, "param":"format.type", 'pval':'das'}
				}
			}
		}

		# Set the output versions, with regard to supported transforms, since
		# we don't down-convert only the supported version and higher are allowed

		# Uncomment when das-2 to das-3 converter exists
		#if sVer in ("1.0", "1.1"): lVals = [sVer, "2", "3"]
		#elif sVer == "2":        lVals = [sVer, "3"]
		#elif sVer == "3":        lVals = [sVer]

		if sVer in ("1.0", "1.1"):
			lVers = [sVer, "2"]
			lMimes = [getMime(dMime, 'das', sVer, "binary")[0]]
		elif sVer == "2":
			lVers = [sVer]
			lMimes = []
		elif sVer == "3":
			lVers = [sVer]
			lMimes = [getMime(dMime, 'das', sVer, "binary")[0]]
			# das3_text re-writes a das3 stream with its values as text
			lMimes.append( getMime(dMime, 'das', sVer, "text")[0] )

		# We always have das2_ascii
		if "2" in lVers:
			lMimes.append( getMime(dMime, sRdr, "2", "binary")[0] )
			lMimes.append( getMime(dMime, sRdr, "2", "text")[0] )

		dFmts['das']['mimeTypes'] = lMimes
		dFmts['das']['label'] = "das%s stream"%sVer
		if sVer == '3':
			dFmts['das']['title'] = "Semantic streaming format for plots"
		dFmts['das']['props']['version'] = { "label":"Stream Version", "value": sVer}

		if len(lVers) > 1:
			lVers = [ {"value":s} for s in lVers ]
			dFmts['das']['props']['version']['set'] = { 
				"param":"format.version", "enum":lVers 
			}
			lPropOrder.append('version')

		# Can always convert das streams to text, sometimes to XML!
		
		lSerials = [ {"value":s} for s in ("text","binary")]

		# This is a vapor-ware, disable it until the XML converter is online
		# if "3.0" in lVers:
		#	lSerials.append( {"value":"xml"} )
		
		if sVer in ('2', '3'):
			dFmts['das']['props']['serial'] = {
				"label":"Serialization",
				"value":"binary",
				"set":{"param":"format.serial", "enum":lSerials }
			}
			lPropOrder.append('serial')
		
			# Add in general purpose text formating information:
			for sOpt in dTextOpts:
				dFmts['das']['props'][sOpt] = dTextOpts[sOpt]
			lPropOrder += lTextOptOrder

		if len(lPropOrder) > 1:
			dFmts['das']['order'] = lPropOrder


	# Generic translation formats, depending on installed converters
	if ('DAS_CSV_CONVERTER' in dConf) and (sRdr == 'das'):
		lPropOrder = ['enabled']
		lPropOrder += lTextOptOrder
		dFmts['csv'] = {
			"label":"Delimited Text",
			"title":"Delimited Text (CSV, TSV, etc.)",
			"mimeTypes":["text/csv"],
			#"extension":".csv",
			'props':{
				"enabled":{'type':'boolean', "xorGroup":"format", "value":False,
					"set":{"value":True, "param":"format.type", "pval":"csv"},
				},
				"delim":{
					"label":"Field Deliminator",
					#"title":"Field Deliminator",
					"value":"semicolon",
					"set":{
						"param":g_sParamDelim,
						"enum":[{"value":"comma"},{"value":"semicolon"},{"value":"tab"}]
					}
				}	
			},
			'order':lPropOrder
		}
		
		# Add in general purpose text formating information:
		for sOpt in dTextOpts:
			dFmts['csv']['props'][sOpt] = dTextOpts[sOpt]

	if ('DAS_CDF_CONVERTER' in dConf) and (sRdr == 'das') and ('cdf' in dMime):
		lPropOrder = ['enabled', 'nocompress']
		dFmts['cdf'] = {
			"label":"CDF file",
			"title":"NASA Common Data Format file",
			"mimeTypes":[dMime['cdf']['mime']],
			#"extension":".cdf",
			'props':{
				"enabled":{'type':'boolean', "xorGroup":"format", "value":False,
					"set":{"value":True, "param":"format.type", "pval":"cdf"},
				},
				"nocompress":{
					"label":"No-Compression",
					"title":"Do not compress variables, needed for PDS compliant output.",
					"value":False,
					"set":{
						"value":True,
						"param":g_sParamNoComp,
						"pval":"1"
					}
				}	
			},
			'order':lPropOrder
		}

	if ('DAS_TO_PNG' in dConf) and (sRdr == 'das') and (not sVer.startswith('3')):
		dFmts['png'] = {
			"label":"PNG Image",
			"title":"Output a plot image instead of data",
			#"mime":"image/png",
			#"extension":".png",
			'props':{
				"enabled":{'type':'boolean', "value":False,
					"set":{"param":"format.mime","value":"image/png"}
				},
				"width":{
					"label":"Image Width",
					"title":"The width of the plot image in pixels",
					"value":800,
					"set":{"param":"format.width"}
				},
				"height":{
					"label":"Image Height",
					"title":"The height of the plot image in pixels",
					"value":640,
					"set":{"param":"format.height"}
				}
			}
		}

	if ('DAS_TO_VOTABLE' in dConf):
		dFmts["votable"] = {
			"label":"VOTable",
			"title":"Output a VOTable for use with TOPCAT, application/x-votable+xml (*.xml)",
			#"mime":"application/x-votable+xml",
			#"extension":".xml",
			"enabled":{'type':'boolean', "value":False,
				"set":{"param":"format.mime","value":"application/x-votable+xml"}
			},
			"serial":{
				"label":"Serialization",
				"title":"VOTable data can be included within the file, or as an external stream",
				"value":"tabledata",
				"set":{"param":"format.serial",
					"enum":[{"value":"tabledata"},{"value":"binary"}]
				}
			}
		}

	return dFmts

##############################################################################
def addFormatHttpParams(dConf, dParams, lRdrOut, bWebSockConn=False):
	"""Add our output formatting parameters to the protocol/http_params section
	Should check dConf to see if:
		Image server is set

	Here we say what the server will accept and don't really care if any of these
	are enabled in the inteface section or not.
	"""
	sRdr = lRdrOut[0]
	sVer = lRdrOut[1]
	sVar = lRdrOut[2]

	dParams["format.type"]     = {
		"required":False, 'type':'enum',	"enum":["das","csv","png","votable","qstream"]
	}
	dParams["format.secfrac"]  = {"required":False, "type":"integer", "range":[0,9]}
	dParams["format.sigdigit"] = {"required":False, "type":"integer", "range":[2,17]}
	
	if ('DAS_CSV_CONVERTER' in dConf) and (sRdr == 'das'):
		dParams["format.delim"]     = {"required":False, "type":"string"}
		dParams["format.headers"]   = {"required":False, "type":"boolean"}
		dParams["format.csv.props"] = {"required":False, "type":"boolean"}
		dParams["format.csv.dsid"]  = {"required":False, "type":"boolean"}

	if ('DAS_CDF_CONVERTER' in dConf) and (sRdr == 'das'):
		dParams["format.cdf.nocomp"]    = {"required":False, "type":"boolean"}

	if (not bWebSockConn) and  ('DAS_TO_PNG' in dConf) \
	   and (sRdr == 'das') and (sVer != '3.0'):
		dParams["format.width"]    = {"required":False, "type":"integer"}
		dParams["format.height"]   = {"required":False, "type":"integer"}

	dParams["format.serial"]   = {
		"name":"Serialization",
		"required":False,
		"type":"enum",
		"enum":["text","xml","binary"]
	}
	dParams['format.version']  = {"required":False, "type":"string"}
	
##############################################################################
def getCommands(dConf, lRdrOut):
	"""Add command templates for formatting output."""

	(
		sKeyBeg, sKeyEnd, sKeyRes, sKeyIntr, sKeyParams, sKeyFmt, sKeyVer, sKeyComp
	) = g_tKeyConvention

	dFormatters = {}

	sRdr = lRdrOut[0]
	sVer = lRdrOut[1]
	sVar = lRdrOut[2]

	# Assume that das1 -to-> das2 converters have to happen early

	if sRdr == 'qstream' and ('QDS_TO_UTF8' in dConf):
		dFormatters["qds_text"] = {
			'label':'.qds to .qdt converter',
			'activation':[{'key':'format.serial','value':'text'}],
			'template': dConf['QDS_TO_UTF8'],
			'input':{'type':'qstream'},
			'output':{'type':'qstream','variant':'text'},
			'order':5
		}
		return   # Don't know of anything else I can do with QStream

	if sRdr == 'das':
		
		# If this is a das1 stream, add in the converter for to get to das2
		if sVer == '1.0': # Raw big-endian floats
			sCmd = 'das2_from_das1'
			if 'DAS1_TO_DAS2' in dConf: sCmd = dConf['DAS1_TO_DAS2']

			dFormatters['das1_to_das2'] = {
				'label':sCmd,
				'title':'Das v1 to v2 converter',
				'template':[
					"%s #[_THIS_DIRECTORY_]/%s #%s #%s #[%s#@#]"%(
						sCmd, g_sDas1File, sKeyBeg, sKeyEnd, sKeyIntr
					)
				],
				'activation':[{'key':'format.version','value':"2", 'compare':'ge'}],
				'input':{'type':'das','version':'1'},
				'output':{'type':'das','version':'2'},
				'order': 2
			}

			# Now act as if my version was v2 :)
			sVer = '2'

		elif sVer == '1.1': # Tagged stream (B0, etc.)
			sCmd = 'das2_from_tagged_das1'
			dFormatters['das1_to_das2'] = {
				'label':sCmd,
				'title':'das v1.1 (tagged) to v2 converter',
				'template':'%s -s -tBeg #%s'%(sCmd, sKeyBeg),
				'activation':[{'key':'format.version','value':"2", 'compare':'ge'}],
				'input':{'type':'das','version':'1.1'},
				'output':{'type':'das','version':'2'},
				'order': 2
			}
			
			sVer = '2'

		if sVer == '2':
			sCmd = 'das2_ascii'
			if 'D2S_TO_UTF8' in dConf: sCmd = dConf['D2S_TO_UTF8']
			dFormatters['das_text'] = {
				'label':sCmd,
				'title':'das 2 binary to text',
				'template':'%s -c #[%s#-s @#] #[%s#-r @#]'%(
					sCmd, g_sParamSecFrac, g_sParamSigDigit
				),
				'activation':[
					{'key':'format.serial', 'value':'text'},
					{'key':'format.type',   'value':'das'},
					{'key':'format.version','value':'2'}
				],
				'input':{'type':'das','version':'2'},
				'output':{'type':'das','version':'2','variant':'text'},
				'order': 5
			}

		elif sVer == '3':
			# The das3 twin of the stage above.  Same options on purpose, so
			# a client asks for text the same way from either kind of source.
			sCmd = 'das3_text'
			if 'D3S_TO_UTF8' in dConf: sCmd = dConf['D3S_TO_UTF8']
			dFormatters['das_text'] = {
				'label':sCmd,
				'title':'das 3 binary to text',
				'template':'%s -c #[%s#-s @#] #[%s#-r @#]'%(
					sCmd, g_sParamSecFrac, g_sParamSigDigit
				),
				'activation':[
					{'key':'format.serial', 'value':'text'},
					{'key':'format.type',   'value':'das'},
					{'key':'format.version','value':'3'}
				],
				'input':{'type':'das','version':'3'},
				'output':{'type':'das','version':'3','variant':'text'},
				'order': 5
			}

		if sVer.startswith('2') or sVer.startswith('3'):

			# The settings are named DAS_..., not D2S_..., because these two
			# converters read das2 and das3 streams alike.  (They were looked
			# up under D2S_ names the example config never had, so the
			# settings did nothing.)
			sCmd = 'das3_csv'
			if 'DAS_CSV_CONVERTER' in dConf: sCmd = dConf['DAS_CSV_CONVERTER']
			dFormatters['das_csv'] = {
				'label':sCmd,
				'title':'das to CSV converter',
				'template':[
					'%s #[%s#-s @#] #[%s#-r @#] #[%s#-d @#] '%(
						sCmd, g_sParamSecFrac, g_sParamSigDigit, g_sParamDelim
					),
					'#[format.headers# #-n] #[format.csv.props#-p#] ',
					'#[format.csv.dsid# #-i] '
				],
				'activation':[{'key':'format.type','value':'csv'}],
				'input':{'type':'das'}, # Can do both das2 and das3
				'output':{'type':'csv'}, 
				'order': 5,    # Same as the das2_ascii converter on purpose
				'set':[ 
					{"key":"format.type",   "value":"das"}, 
					{"key":"format.version","value":sVer }
				]
			}

			sCmd = "das3_cdf"
			if 'DAS_CDF_CONVERTER' in dConf: sCmd = dConf['DAS_CDF_CONVERTER']
			dFormatters['das_cdf'] = {
				'label':sCmd,
				'title':'das to CDF converter',
				'template':'%s #[%s#-u#]'%(sCmd, sKeyComp),
				'activation':[{'key':'format.type','value':'cdf'}],
				'input':{'type':'das'},
				'output':{'type':'cdf'},
				'order':5,
				'set':[ 
					{"key":"format.type",   "value":"das"}, 
					{"key":"format.version","value":sVer }
				]
			}
			
			if 'DAS_TO_PNG' in dConf:
				sCmd = dConf['DAS_TO_PNG']
				dFormatters['das_png'] = {
					'label':sCmd,
					'title':'das v2 plot image generator',
					'template':'%s #[%s#-w @#] #[%s#-h @#]'%(
						sCmd, 'format.width', 'format.height'
					),
					'activation':[{'key':'format.type','value':'png'}],
					'input':{'type':'das','version':'2'},
					'output':{'type':'png'},
					'streaming':False,
					'order': 5   # Same as text converters on purpose
				}

	return dFormatters
				
			
