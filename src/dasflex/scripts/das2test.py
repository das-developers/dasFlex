#!/usr/bin/env python3
"""Test that das2 compatable data sources for this server work, and are 
compatable with autoplot.
"""

import sys
import ssl
import urllib
import urllib.parse
import urllib.request
import datetime
import logging
import subprocess
import os
import os.path
#import resource
import fcntl
import select
import time
import smtplib
import glob

from os.path import join as pjoin
from os.path import basename as bname
from os.path import dirname as dname

from dasflex import cmdline

das3 = None  # Namespace anchor for das3 module, loaded after sys.path is set
             # via the config file

##############################################################################
def perr(sMsg):
	"""Minor output before regular logging is setup"""
	sys.stderr.write("ERROR: %s\n"%sMsg)

def pinfo(sMsg):
	"""Minor output before regular logging is setup"""
	sys.stderr.write("INFO: %s\n"%sMsg)

##############################################################################
# Get my config file, boiler plate that has to be re-included in each script
# since the location of the modules can be configured in the config file

def getConf(sConfPath):
	
	if not os.path.isfile(sConfPath):
		if os.path.isfile(sConfPath + ".example"):
			perr("Move\n   %s.example\nto\n   %s\nto enable your site\n"%(
				  sConfPath, sConfPath))
		else:
			perr("%s is missing\n"%sConfPath)
			
		return None

	# Yes, the Das2 server config files can contain unicode characters
	fIn = open(sConfPath, 'r', encoding='utf-8')
	
	dConf = {}
	nLine = 0
	for sLine in fIn:
		nLine += 1
		iComment = sLine.find('#')
		if iComment > -1:
			sLine = sLine[:iComment]
	
		sLine = sLine.strip()
		if len(sLine) == 0:
			continue
		
		iEquals = sLine.find('=')
		if iEquals < 1 or iEquals > len(sLine) - 2:
			perr("Error in %s line %d"%(sConfPath, nLine))
			fIn.close()
			return None
		
		sKey = sLine[:iEquals].strip()
		sVal = sLine[iEquals + 1:].strip(' \t\v\r\n\'"')
		dConf[sKey] = sVal
	
	fIn.close()
	
	# As a finial step, inclued a reference to the config file itself
	dConf['__file__'] = sConfPath
	
	return dConf
	
##############################################################################
# Update sys.path, boiler plate code that has to be re-included in each script
# since config file can change module path

def setModulePath(dConf):
	if 'MODULE_PATH' not in dConf:
		perr("Set MODULE_PATH = /dir/containing/dasflex_python_module")
		return False	
	
	lDirs = dConf['MODULE_PATH'].split(os.pathsep)
	for sDir in lDirs:
		if os.path.isdir(sDir):
				if sDir not in sys.path:
					sys.path.insert(0, sDir)
		
	return True


##############################################################################
# Sub-process running, with limit checks

LIMIT_TIMEOUT = 1
LIMIT_STDOUT  = 2
LIMIT_STDERR  = 3

g_LimitMsg = [None, "Command time out", "Standard Output Buffer Limit",
                    "Standard Error Buffer Limit" ]

def runProc(uCmd, nTimeOutSec=600, nStdOutLimit=1048576, nStdErrLimit=1048576):
	"""Run a sub process collecting standard out and standard error up to 
	a point.  Also don't allow the process to take forever, provide a 
	time limit check.
	
	Args:
	  uCmd  - The command to run, a unicode string

	  nTimeOutSec - The maximum number of seconds to let the command run

	  nStdOutLimit - The mamxmum number of bytes to collect from the command's
	                 standard output channel
						  
	  nStdErrLimit - The mamxmum number of bytes to collect from the command's
	                 standard error channel
	
	Returns: (nLimit, nReturn, sStdOut, sStdErr) Where:
	   nLimit - A value representing hiting a resource limit.  If no
		         limits were hit, the value is None.  Other values are:
					
					1 - Command runtime in seconds limit hit.
					2 - Standard output bytes limit hit
					3 - Standard error bytes limit hit
					
		nReturn - Assuming the command wasn't killed to avoid a resource limit
		         this is the command return value
					
		sStdOut - The standard output data collected up until hitting a 
		         resource limit, or all the stdout data if no limit was 
					encountered.
					
		sStdErr - The standard error data collected up until hitting a 
		         resource limit, ar all the stderr data if no limit was
					encountered. 
	if the process completed without
	         triggering a limit check such as a time out, or output limit
	"""
	
	# There return tuple values
	nLimit = None
	nReturn = None
	lStdOut = []
	lStdErr = []	
	
	
	proc = subprocess.Popen(uCmd, shell=True, stdout=subprocess.PIPE, 
	                        stderr=subprocess.PIPE)
	
	fdStdOut = proc.stdout.fileno()
	fdStdErr = proc.stderr.fileno()
	
	fl = fcntl.fcntl(fdStdOut, fcntl.F_GETFL)
	fcntl.fcntl(fdStdOut, fcntl.F_SETFL, fl | os.O_NONBLOCK)
	
	fl = fcntl.fcntl(fdStdErr, fcntl.F_GETFL)
	fcntl.fcntl(fdStdErr, fcntl.F_SETFL, fl | os.O_NONBLOCK)
	
	nStart = int(time.time())

	nStdOutBytes = 0
	nStdErrBytes = 0

	while True:
		
		nNow = int(time.time())
		nMaxTime = nTimeOutSec - (nNow - nStart)
		
		lReads = [fdStdOut, fdStdErr]
		lReady = select.select(lReads, [], [], float(nMaxTime))
		
		if len(lReady) == 0:
			if proc.poll() == None:
				proc.kill()
				nLimit = LIMIT_TIMEOUT
			break
			
		for fd in lReady[0]:
			
			if fd == fdStdOut:
				sRead = proc.stdout.read().decode(encoding='utf-8')
				
				if len(sRead) != 0:
					if nStdOutBytes + len(sRead) > nStdOutLimit:			
						# Get bytes up to the limit
						lStdOut.append(sRead[:nStdOutLimit - nStdOutBytes] )
						nLimit = LIMIT_STDOUT
						proc.kill()
						
					else:
						lStdOut.append(sRead)
					
					nStdOutBytes += len(sRead)
					
				
			if fd == fdStdErr:
				sRead = proc.stderr.read().decode(encoding='utf-8')
				
				if len(sRead) != 0:
					if nStdErrBytes + len(sRead) > nStdErrLimit:			
						# Get bytes up to the limit
						lStdErr.append(sRead[:nStdErrLimit - nStdErrBytes] )
						nLimit = LIMIT_STDERR
						proc.kill()
						
					else:
						lStdErr.append(sRead)
					
					nStdErrBytes += len(sRead)		
		
		if proc.poll() != None:
			break
	
	if nLimit == None:
		return (None, proc.returncode, "".join(lStdOut), "".join(lStdErr))
	else:
		return (nLimit, None, "".join(lStdOut), "".join(lStdErr))
	

##############################################################################
g_sScriptTplt = '''
import java.lang
import autoplot as ap_lib
import autoplotapp as ap_app
from org.das2.dataset import NoDataInIntervalException
from java.net import SocketTimeoutException

try:
   uri= '%s'
   ds= ap_lib.getDataSet(uri)

except NoDataInIntervalException, e:
   print e
   java.lang.System.exit(101)

except SocketTimeoutException, e:
	print e
	java.lang.System.exit(17)

except java.lang.Exception, e:
   print e
   java.lang.System.exit(102)
	
except java.lang.Error, e:
	print e
	java.lang.System.exit(105)
	
if ( ds==None ):
   java.lang.System.exit(103)
	
elif ( ds.length()==0 ):
   java.lang.System.exit(104)
	
ap_app.plot( ds )
#dom.plots[0].title = "%%s!c%%s"%%(ap_app.dom.plots[0].title,'%s')
ap_app.writeToPng( '%s', 640, 480 )
java.lang.System.exit(0)
'''

def makePlot(log, sServer, sSource, sRange, sInterval, sParams, sAutoplot):
	'''Returns:  The 2-tuple (nRetCode, sMsg)
	the return codes are:
	
	0 - Plot constructed properly
	1 - 3 Setup problem, can't find autoplot or something like that
	7 - Resource limit hit on sub-program
	101-104 - Bad plot, but everything looked like it should have run
	111 - DSDF problem
	'''

	log.info("Testing %s"%sSource)

	lRange = sRange.split('|')[0].split()
	if len(lRange) < 3 or lRange[1].lower() != 'to':
		return (111, "Improper ExampleRange value")
	
	sMsg = "Range: %s to %s"%(lRange[0], lRange[2])
	
	if sInterval:
		sUri = 'vap+das2server:%s?dataset=%s&start_time=%s&end_time=%s&interval=%s'%(
		       sServer, sSource, lRange[0], lRange[2], sInterval)
		sMsg += ", interval: %s"%sInterval
	else:
		fRes = (das3.DasTime(lRange[2])  - das3.DasTime(lRange[0])) / 1000
		sMsg += ", resolution: %f s"%fRes
		sUri = 'vap+das2server:%s?dataset=%s&start_time=%s&end_time=%s&resolution=%f'%(
		       sServer, sSource, lRange[0], lRange[2], fRes)
	
	if sParams:
		sUri += "&%s"%sParams.replace(' ', '%20')
		sMsg += ", parameters: %s"%sParams
	
	log.info(sMsg)
	
	sPngPath = pjoin( os.getcwd(), sSource.replace('/','_') + ".png")
	
	if os.path.isfile(sPngPath):
		os.remove(sPngPath)
	
	sScript = g_sScriptTplt%(sUri, sSource, sPngPath)
	
	sScriptName = sSource.replace('/','_') + ".jy"
	fOut = open(sScriptName, 'w')
	fOut.write(sScript)
	fOut.close()
	
	sScriptPath = pjoin(os.getcwd(), sScriptName)
	
	sCmd = '%s --headless --script "%s"'%(sAutoplot, sScriptPath)
			 
	log.info("Exec: %s"%sCmd)

	# Run command for up to 5 minutes with 1MB StdOut and StdErr	
	(nLimit, nReturn, sStdOut, sStdErr) = runProc(sCmd, 600, 1048576, 1048576)

	if nLimit != None:
		return (7, "Sub-process resource limit hit: %s"%g_LimitMsg[nLimit])
												
	if nReturn != 0:
		if nReturn == 101:
			sMsg = "No data in interval"
		elif nReturn == 104:
			sMsg = "Dataset not created"
		elif nReturn == 105:
			sMsg = "Zero length data set, but NoData exception is missing."
		elif nReturn == 17:
			sMsg = "Network Connection Timeout"
		else:
			sMsg = sStdOut
		
		log.warning("Exec: %s\n          Return: %d\n          Reason: %s"%(sCmd, nReturn, sMsg))
		return (nReturn, sMsg)
	
	if not os.path.isfile(sPngPath):
		log.error(sStdOut)
		return (1, "Proper Autoplot exit, but %s is missing (HINT: If using pyServer check TEST_FROM in das2server.conf."%sPngPath)
	
	return (0, "%s tested okay"%sSource)

##############################################################################
def readData(log, sServer, sSource, sRange, sInterval, sParams):
	"""Returns the 2-tuple (nRetCode, sMsg)
	The return codes are:
	0 - Data read and are non-empty
	101 - Data source return definitions, but no data packets
	102 - Data source responded but only with a stream header
	103 - Exception reading from source
	"""

	log.info("Testing %s"%sSource)

	lRange = sRange.split('|')[0].split()
	if len(lRange) < 3 or lRange[1].lower() != 'to':
		return (111, "Improper ExampleRange value")
	
	sMsg = "Range: %s to %s"%(lRange[0], lRange[2])
	
	if sInterval:
		sUrl = '%s?server=dataset&dataset=%s&start_time=%s&end_time=%s&interval=%s'%(
		       sServer, sSource, lRange[0], lRange[2], sInterval)
		sMsg += ", interval: %s"%sInterval
	else:
		fRes = (das3.DasTime(lRange[2])  - das3.DasTime(lRange[0])) / 1000
		sMsg += ", resolution: %f s"%fRes
		sUrl = '%s?server=dataset&dataset=%s&start_time=%s&end_time=%s&resolution=%f'%(
		       sServer, sSource, lRange[0], lRange[2], fRes)
	
	if sParams:
		sUrl += "&%s"%sParams.replace(' ', '%20')
		sMsg += ", parameters: %s"%sParams
	
	log.info(sMsg)

	try:
		log.info('Reading: %s'%sUrl)
		dHdr, lDs = das3.read_http(sUrl, 6.0, "dasFlex-selftest")
	except Exception as e:
		return (103, str(e))
	
	if len(lDs) == 0:
		return (102, "No datasets defined in query return")

	# Find at least one dataset that is non-zero in all ranks
	bGotOne = False
	for ds in lDs:
		nSz = 1
		for n in ds.shape: nSz *= n
		if nSz > 0:
			bGotOne = True
			break

	if not bGotOne:
		return (101, "No data in interval")
	else:
		return (0, "%s tested okay"%sSource)


##############################################################################
def setupLogging(sLogLevel, sLogFile=None):
	"""Utility to setup standard python logger.
	sLogLevel - Logging level, starts with one of: C,c,E,e,W,w,I,i,D,d 
	           [critical,error,warning,info,debug]
	sLogFile - THe file to log to, if None, use stderr
	"""
	sLevel = sLogLevel.lower()
	nLevel = logging.WARNING
	
	sDateFmt = '%Y-%m-%d %H:%M:%S'
	sFileFmt = '%(asctime)s %(levelname)-8s: %(message)s'
	sConFmt = '%(levelname)-8s: %(message)s'
	
	if sLevel.startswith("c"):
		nLevel = logging.CRITICAL
	elif sLevel.startswith("e"):
		nLevel = logging.ERROR
	elif sLevel.startswith("i"):
		nLevel = logging.INFO
	elif sLevel.startswith("d"):
		nLevel = logging.DEBUG
		sFileFmt = '%(asctime)s %(name)-12s %(levelname)-8s: %(message)s'
		sConFmt = '%(name)-12s %(levelname)-8s: %(message)s'
	
	#Logging options:  Console,File|File|Console|None(acually console force crit)
	rootLogger = logging.getLogger('')
	rootLogger.setLevel(nLevel)
	
	if not sLogFile:
		conHdlr = logging.StreamHandler(sys.stderr)
	else:
		conHdlr = logging.StreamHandler( open(sLogFile,'w') )

	formatter = logging.Formatter(sConFmt, sDateFmt)
	conHdlr.setFormatter(formatter)
	rootLogger.addHandler(conHdlr)
	
	return rootLogger

##############################################################################
class Das2Pkt(object):
	STREAM_HDR  = 0
	PACKET_HDR  = 1
	PACKET_DATA = 2
	COMMENT     = 3

	########################################################################
	def __init__(self, log, sName, xFirst10):
	
		self.sName = sName
		self.log = log
		
		bCanGetLen = True
		self.nLen = None
		if xFirst10[1:3].lower() == b'xx':
			self.nPktId = None
			self.nType = self.COMMENT
		else:
			self.nPktId = int(xFirst10[1:3].decode(encoding='utf-8'))
			if xFirst10[0] == ord('[') and xFirst10[3] == ord(']'):
				if self.nPktId == 0:
					self.nType = self.STREAM_HDR
				else:
					self.nType = self.PACKET_HDR
			elif xFirst10[0] == ord('|') and xFirst10[3] == ord('|'):
				self.nType = self.PACKET_DATA
				bCanGetLen = False
			else:
				raise ValueError("%s: Can't parse '%s' as a Das2 Packet Header"%(
				                 sName, xFirst10))
				
		if bCanGetLen:
			self.nLen = int(xFirst10[4:10].decode(encoding='utf-8'), 10)
		
	########################################################################
	def setData(self, xData):
		if self.nType == self.PACKET_DATA:
			self.xData = xData
		else:
			self.sData = xData.decode(encoding='utf-8')
			
		
	########################################################################
	# Yea, I should be using regular expressions here... do it later if
	# simple parsing has problems.
	
	def getProperty(self, sProperty):
	
		if self.nType == self.PACKET_DATA:
			raise ValueError("Das2 data packets don't have properties")
	
		iPropTag = self.sData.find('<properties')
		if iPropTag == -1:
			self.log.info("%s: No properties tag"%self.sName)
			return None
		
		iProperty = self.sData.find(sProperty)
		if iProperty == -1:
			return None
		
		iQuote1 = -1
		iQuote2 = -1
		
		for j in range(iProperty, len(self.sData)):
			if self.sData[j] == '"':
				if iQuote1 == -1:
					iQuote1 = j
				else:
					iQuote2 = j
					break

		if iQuote1 == -1 or iQuote2 == -1:
			return None
			
		sVal = self.sData[iQuote1+1:iQuote2].replace('&lt;','<')
		sVal = sVal.replace('&gt;','>').replace('&quot;','"')
		return urllib.parse.unquote_plus( sVal )
			
##############################################################################

def readPkt(log, fIn):
	x10 = fIn.read(10)
	if len(x10) < 10:
		return None
	
	pkt = Das2Pkt(log, fIn.geturl(), x10)
	
	if not pkt.nLen:
		return None
	
	sData = fIn.read(pkt.nLen)
	if len(sData) != pkt.nLen:
		log.error("Couldn't get packet length from stream at %s"%fIn.geturl())
		return None
	
	pkt.setData(sData)
	
	return pkt

##############################################################################
def sendMessages(log, sMailHost, sFrom, dAccum, bTest, bSendMail):
	
	nMsgs = 0
	
	for sContact in dAccum.keys():
		
		if bTest:
			lTo = [sFrom]
		else:
			lTo = sContact.split(',')
			
		sSubject = 'Das2 [Data Source Errors]'
		lBody = [
"The following Das2 Data Sources are failing to provide data in example ranges:",
"" ]
		#(nRet, sDataSource, sRange, sMsg)
		for tResult in dAccum[sContact]:
			
			lBody.append( "Das2 Server: %s"%tResult[4] )
			lBody.append( "Data Source: %s"%tResult[1] )
			lBody.append( "-"*(13+len(tResult[1])) )
			lBody.append( "Query Range: %s"%tResult[2] )
			lBody.append( "Error Message:")
			for sLine in tResult[3].split('\n'):
				lBody.append("     %s"%sLine)
			lBody.append( "" ) 
		
		sBody = '\n'.join(lBody)
		
		sMsg = """From: %s
To: %s
Subject: %s

%s
"""%(sFrom, ", ".join(lTo), sSubject, sBody)

		# Write out the message as as text file
		sMsgFile = pjoin(os.getcwd(), "%s.msg"%(sContact.split()[0]) )
		fOut = open(sMsgFile, 'w')
		fOut.write(sMsg)
		fOut.close()
		
		nMsgs += 1
		
		if bSendMail:
			# Also send the message
			try:
				server = smtplib.SMTP(sMailHost)
				server.sendmail(sFrom, lTo, sMsg)
			except:
				e = sys.exc_info()[0]
				log.error(
					"Couldn't send message to %s, using host %s, reason: %s"%(
					lTo, sMailHost, str(e))
				)
			
	return nMsgs

##############################################################################
def workDir(dConf, sDas2Srv):

	# Now make a file name based of the host
	sHost = sDas2Srv.replace('http://','').replace('https://','')
	if sHost.find('/') > 3:
		sHost = sHost[:sHost.find('/')]

	nDayMod3 = datetime.datetime.now().day % 3
	sWorkDir = pjoin(dConf['LOG_PATH'], 'das2test_%s.%d'%(sHost, nDayMod3))

	nVer = 0
	sVerDir = sWorkDir + ".%d"%nVer
	while os.path.isdir(sVerDir) and nVer < 2:
		nVer += 1
	
	sVerDir = sWorkDir + ".%d"%nVer
	if not os.path.isdir(sVerDir):
		os.makedirs(sVerDir)
	else:
		lFiles = glob.glob(pjoin(sVerDir, "*"))
		for sFile in lFiles:
			os.remove(sFile)
		
	return sVerDir

##############################################################################
# Which data sources to check

class SourceFilter(object):
	"""The -i, --include and -e, --exclude options.

	Each option value is FIELD:TEXT.  FIELD is "source" for the ID of the
	data source, or the name of a property in its das2 description
	(techContact, exampleRange, ...); "tech" is short for techContact.
	TEXT may be a comma separated list.  A source's field matches if it
	contains one of the texts, upper and lower case taken as the same.

	  - With includes, a source is checked only if every FIELD named has a
	    match (one field: any of its texts will do).
	  - A source with any exclude match is not checked, included or not.

	The ID is known before a source's description is fetched, so the
	"source" field is asked about first, with idPasses(), and saves the
	fetch for the sources it drops.
	"""

	ID = 'source'
	g_dAlias = {'tech': 'techContact'}

	def __init__(self, lInclude, lExclude):
		"""
		:param lInclude: the values of every -i option, may be None
		:raises: ValueError saying what is wrong with a value
		"""
		self.dIn = self._parse(lInclude, '-i')
		self.dEx = self._parse(lExclude, '-e')
		self.setSeen = set()   # property fields some source did have

	def _parse(self, lValues, sOpt):
		dOut = {}
		for sValue in (lValues or []):
			if ':' not in sValue:
				raise ValueError("%s %s does not say which field to look in, "
					"write it as FIELD:TEXT, %s tech:%s for example"%(
					sOpt, sValue, sOpt, sValue))
			(sField, sText) = sValue.split(':', 1)   # TEXT may hold a ':'
			sField = sField.strip()
			sField = self.g_dAlias.get(sField.lower(), sField)
			if sField.lower() == self.ID:
				sField = self.ID
			lText = [s.strip().lower() for s in sText.split(',') if s.strip()]
			if (not sField.replace('_','').isalnum()) or (len(lText) == 0):
				raise ValueError("%s %s is not FIELD:TEXT"%(sOpt, sValue))
			dOut.setdefault(sField, []).extend(lText)
		return dOut

	def active(self):
		return (len(self.dIn) + len(self.dEx)) > 0

	@staticmethod
	def _hit(lText, sValue):
		if sValue is None:
			return False
		sValue = sValue.lower()
		return any(s in sValue for s in lText)

	def idPasses(self, sId):
		"""Go by the source ID alone.  False: skip the source."""
		if (self.ID in self.dEx) and self._hit(self.dEx[self.ID], sId):
			return False
		if (self.ID in self.dIn) and not self._hit(self.dIn[self.ID], sId):
			return False
		return True

	def propsPass(self, fGet):
		"""Go by the properties of the source's description.

		:param fGet: called with a property name, returns its value or
		   None if the description has no such property.
		"""
		bPass = True
		# Every field is looked up, also after the answer is known, so
		# that a field no source has can be told from one this source lacks
		for (dSet, bInclude) in ((self.dEx, False), (self.dIn, True)):
			for sField in dSet:
				if sField == self.ID:
					continue
				sValue = fGet(sField)
				if sValue is not None:
					self.setSeen.add(sField)
				if self._hit(dSet[sField], sValue) != bInclude:
					bPass = False
		return bPass

	def unseen(self):
		"""Property fields that were asked about and that no source had.
		Most likely misspelled."""
		setAsked = (set(self.dIn) | set(self.dEx)) - set([self.ID])
		return sorted(setAsked - self.setSeen)

	def lines(self):
		"""The filter written out, for the log."""
		lOut = []
		for (sWhat, dSet) in (('include', self.dIn), ('exclude', self.dEx)):
			for sField in sorted(dSet):
				lOut.append("%s %s: %s"%(sWhat, sField, ', '.join(dSet[sField])))
		return lOut


##############################################################################
def main(lArgs=None):
	
	global das3 # To be replaced with the loaded module

	psr = cmdline.parser("dasflex_das2test",
		"Checks all data sources on a das2 compatable server to determine "
		"if data from the example range can be plotted.  Returns non-zero "
		"if one or more data sources cannot plot.  This program does not "
		"test newer catalog based definitions, only legacy das2 reponses.  "
		"The technical contact of a source that fails is sent mail.",
		"Example: dasflex_das2test -t -c /var/www/dasflex/etc/dasflex.conf "
		"-i source:juno/wav -e tech:chris"
	)
	psr.usage = "dasflex_das2test [options] (-c FILE | -u URL)"

	psr.add_argument(
		'-c', '--config', dest="sConfig", metavar="FILE", default=None,
		help="Check sources for the server defined by this dasflex.conf FILE."
	)
	psr.add_argument(
		'-u', '--url', dest="sServer", metavar="URL", default=None,
		help="Read and check data for the server at URL instead of the one "+\
		"defined by a configuration file.  Without -c, also give --from and "+\
		"-w, or -t."
	)
	cmdline.addLevel(psr, 'warning', dest="sLevel")
	psr.add_argument(
		'-t', '--test', dest="bListOnly", action="store_true", default=False,
		help="Just list the sources that would have been checked, but don't "+\
		"actually download data.  Nothing is written or mailed, and the log "+\
		"goes to stderr."
	)
	psr.add_argument(
		'-i', '--include', dest="lInclude", metavar="FIELD:TEXT",
		action="append", default=None,
		help="Only check data sources whose FIELD contains TEXT, upper and "+\
		"lower case taken as the same.  FIELD is 'source' for the source ID, "+\
		"'tech' for the technical contact, or any property of the source's "+\
		"das2 description.  TEXT may be a comma separated list and the option "+\
		"may be given more than once: a source has to match one TEXT for "+\
		"every FIELD named.  For example '-i source:juno/wav,juno/fgm "+\
		"-i tech:chris' checks the Juno Waves and magnetometer sources that "+\
		"chris looks after."
	)
	psr.add_argument(
		'-e', '--exclude', dest="lExclude", metavar="FIELD:TEXT",
		action="append", default=None,
		help="Do not check data sources whose FIELD contains TEXT.  Written "+\
		"the same way as -i.  A source that is both included and excluded "+\
		"is not checked."
	)
	psr.add_argument(
		'-n', '--num', dest="nCheck", metavar="N", default=-1, type=int,
		help="Limit the number of sources checked to N.  By default all "+\
		"sources are checked."
	)
	psr.add_argument(
		'-w', '--work-dir', dest="sWorkDir", metavar="DIR",
		default=None, help="Instead of writing data to the server's log area, use "+\
		"the given DIRectory instead.  Will be created if does not exist."
	)
	psr.add_argument(
		'--log-stderr', dest="bLogStdErr", action="store_true", default=False,
		help="Don't output to the server log area, instead send all processing "+\
		"status messages to stderr.  Use this when checking a remote server via '-u'."
	)
	psr.add_argument(
		'--no-mail', dest="bSendMail", action="store_false", default=True,
		help="Don't actually send any mail regardless of the destination, just write "+\
		"the messages to disk in *.msg files."
	)
	psr.add_argument(
		'--to-sender', dest="bToSender", action="store_true",
		help="Test the test.  Sends all messages that would have generated to the "+\
		"senders email address instead of the tech contact."
	)
	psr.add_argument(
		'--from', dest="sFrom", metavar="EMAIL", default=None,
		help="Send email from this address instead of CONTACT_EMAIL in the config file." +\
		" This is needed when contacting a remote server without using a local config."
	)
	psr.add_argument(
		'--mail-dest', dest="sSmtpSrv", metavar="HOST", default="localhost",
		help="By default messages are sent via SMTP to localhost, which is typically "+\
		"configured to forward them on.  Use this option to contact a specific SMTP "+\
		"server instead."
	)
	psr.add_argument(
		'--autoplot', dest="sAutoplot", metavar="EXEC", default=None,
		action="store", help="Attempt to plot data using this autoplot "+\
		"EXECutabale.  By default data are loaded but not plotted."
	)
	psr.add_argument(
		'--ignore-cert', dest="bIgnoreCert", action="store_true", default=False,
		help="Ignore HTTPS certificate errors.  Normally these should receive attention."
	)

	opts = psr.parse_args(lArgs)

	try:
		filt = SourceFilter(opts.lInclude, opts.lExclude)
	except ValueError as e:
		perr(str(e))
		return 13

	if (not opts.sConfig) and (not opts.sServer):
		perr("Give the server to check, with -c FILE or -u URL.  Use -h for help.")
		return 13

	# Get the server definition (maybe)
	dConf = {}
	if opts.sConfig:
		pinfo("Server definition from: %s\n"%opts.sConfig)
		dConf = getConf(opts.sConfig)
		if dConf == None:
			return 17

	if opts.sServer:
		sDas2Srv = opts.sServer
	else:
		if 'SERVER_URL' not in dConf:
			perr("SERVER_URL is not set in %s"%opts.sConfig)
			return 20
		sDas2Srv = dConf['SERVER_URL']
		if sDas2Srv.find('//') < 4:
			perr("Use full URLs for SERVER_URL in %s, "%opts.sConfig +\
				"or provide the server URL via the command line.")
			return 20

	if opts.bListOnly:
		# A test changes nothing: no work directory, no log file
		log = setupLogging(opts.sLevel)
	else:
		if opts.sWorkDir:
			sWorkDir = opts.sWorkDir
			if not os.path.isdir(sWorkDir):
				os.makedirs(sWorkDir)
		elif 'LOG_PATH' in dConf:
			sWorkDir = workDir(dConf, sDas2Srv)
		else:
			perr("There is no configuration file to take the log directory "
			     "from, give a work directory with -w")
			return 13

		os.chdir(sWorkDir)

		if opts.bLogStdErr:
			log = setupLogging(opts.sLevel)
		else:
			log = setupLogging(opts.sLevel, pjoin(sWorkDir, 'd2check.log'))

	# Set the system path, if I have a config file
	if opts.sConfig:
		if not setModulePath(dConf):
			return 18

	try:
		das3 = __import__('das3', globals(), locals(), [], 0)
	except ImportError as e:
		perr("Error importing module 'das3'\r\n: %s\n"%(str(e)))
		return 19

	
	# Get other key parameters from config
	if opts.sFrom:
		sFrom = opts.sFrom
	elif 'CONTACT_EMAIL' in dConf:
		sFrom = dConf['CONTACT_EMAIL']
	elif opts.bListOnly:
		sFrom = None     # nothing is mailed in a test
	else:
		perr("There is no CONTACT_EMAIL from a configuration file, give the "
		     "address to send mail from with --from")
		return 13

	if opts.sAutoplot and (not os.path.isfile(opts.sAutoplot)):
		log.error("Can't find autoplot at %s"%opts.sAutoplot)
		return 99
			
	nTestedDsdfs = 0
	nErrorDsdfs = 0

	# Use a custom SSL context if cert checking is ignored
	ctx = None
	if opts.bIgnoreCert:
		log.info("Ignoring host certificate checks by user request")
		ctx = ssl.create_default_context()
		ctx.check_hostname = False
		ctx.verify_mode = ssl.CERT_NONE
	
	dMessages = {}  # Collection of failure messages to send out
	
	log.info("Sending das2.2 list message")
	sURL = '%s?server=list'%sDas2Srv
	fDsdfs = urllib.request.urlopen(sURL, context=ctx)
	sDsdfs = fDsdfs.read().decode(encoding='utf-8')
	fDsdfs.close()
	lDsdfs = sDsdfs.split('\n')
	nSysError = 0
	for i in range(0, len(lDsdfs)):
	
		if (opts.nCheck != -1) and (nTestedDsdfs >= opts.nCheck): break
	
		lTmp = lDsdfs[i].strip().split('|')
		if len(lTmp) < 1:
			continue
		sDataSource = lTmp[0].strip()
		if len(sDataSource) < 1:
			continue
		
		if sDataSource.endswith('/'):
			continue
			
		if sDataSource.lower().find('/test/') != -1:
			continue
			
		if sDataSource.lower().find('/testing/') != -1:
			continue
		
		
		# By its ID first, that saves fetching the description of a
		# source that is not wanted
		if not filt.idPasses(sDataSource):
			continue

		if len(lTmp) > 1:
			sDescription = '|'.join(lTmp[1:])
	
		sDsdfUrl = '%s?server=dsdf&dataset=%s'%(sDas2Srv, sDataSource)
		fDas2Stream = urllib.request.urlopen(sDsdfUrl, context=ctx)
		log.info("")
		log.info("Checking: Server '%s' Source '%s'"%(sDas2Srv, sDataSource))
		pkt = readPkt(log, fDas2Stream)
		if pkt.nType != Das2Pkt.STREAM_HDR:
			log.error("Stream %s doesn't start with stream header"%sDsdfUrl)
			
		fDas2Stream.close()
		
		sDsdfContact = pkt.getProperty('techContact')
		if not sDsdfContact:
			log.error("No one is repsonsible for: %s !"%sDataSource)
			continue
		sDsdfContact = sDsdfContact.strip('" \t')
		
		# Then by the properties of its description
		if not filt.propsPass(pkt.getProperty):
			continue

		if sDsdfContact.find(',') != -1:
			sTmp = 'are'
		else:
			sTmp = 'is'
			
		log.info("%s %s responsible for: %s"%(sDsdfContact, sTmp, sDataSource))
		
		sRange = pkt.getProperty('exampleRange')
		
		if not sRange:
			log.warning("TODO: Send missing exampleRange message")
			continue
			
		sInterval = pkt.getProperty('exampleInterval')
		
		sParams = pkt.getProperty('exampleParams')
				
		#nKbSelf0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
		#nKbSub0  = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
		
		if opts.bListOnly:
			nRet = 0
			sMsg = None
			print("Would have tested: %s,%s"%(sDas2Srv,sDataSource))
		else:
			if opts.sAutoplot:
				(nRet, sMsg) = makePlot(
					log, sDas2Srv, sDataSource, sRange, sInterval, sParams, opts.sAutoplot
				)
			else:
				(nRet, sMsg) = readData(
					log, sDas2Srv, sDataSource, sRange, sInterval, sParams
				)
										
		#nKbSelf1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
		#nKbSub1  = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
		
		#log.info("Memory usage change:  Self %+d kB, Children %+d kB"%(
		#         nKbSelf1 - nKbSelf0, nKbSub1 - nKbSub0))
		
		nTestedDsdfs += 1
		
		if nRet == 0:
			log.info("%s: OKAY"%sDataSource)
		elif nRet < 100:
			log.error(sMsg)
		else:
			if sDsdfContact not in dMessages:
				dMessages[sDsdfContact] = []
			dMessages[sDsdfContact].append( (nRet, sDataSource, sRange, sMsg, sDas2Srv) )	
			nSysError = 13
			nErrorDsdfs += 1
	
	# A field that no source has is more likely a slip of the keyboard than
	# a wish, and would quietly check nothing (-i) or everything (-e)
	lUnseen = filt.unseen()
	if lUnseen:
		for sField in lUnseen:
			sMsg = ("No data source on %s has a '%s' in its description, "
			        "check the spelling of the -i and -e fields"%(sDas2Srv, sField))
			log.error(sMsg)
			# also for the person at the terminal, if the log is a file
			if not (opts.bListOnly or opts.bLogStdErr):
				perr(sMsg)
		return 15

	if opts.bListOnly:
		print("Test only: %d source(s) would be checked, nothing was read "
		      "or mailed"%nTestedDsdfs)
		return 0

	if filt.active() and (nTestedDsdfs == 0):
		log.info("No data sources matched the filter criteria:")
		for sLine in filt.lines():
			log.info("   %s"%sLine)

		return nSysError  # which is ususally 0

	# Handle sending emails:	
	nMsgs = sendMessages(
		log, opts.sSmtpSrv, sFrom, dMessages, opts.bToSender, opts.bSendMail
	)
		
	if nErrorDsdfs != 0:
		print("%d Sources OK, %d fail(s)"%(nTestedDsdfs-nErrorDsdfs, nErrorDsdfs))
		return nSysError
	else:
		print("%d sources OK"%nTestedDsdfs)
		return nSysError
		
##############################################################################
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.scripts.das2test
#
# Only the source filter.  The rest of the program reads a live server and
# mails people.

import unittest

class TestSourceFilter(unittest.TestCase):

	def _props(self, **d):
		return lambda sName: d.get(sName)

	def test_source_id(self):
		f = SourceFilter(['source:Juno/WAV,juno/fgm'], ['Source:survey'])
		self.assertTrue(f.idPasses('Juno/FGM/Payload'))
		self.assertTrue(f.idPasses('juno/wav/burst'))
		self.assertFalse(f.idPasses('Juno/WAV/Survey'))      # exclude wins
		self.assertFalse(f.idPasses('Cassini/RPWS/Survey'))
		self.assertEqual(f.unseen(), [])

	def test_or_within_a_field_and_across_fields(self):
		f = SourceFilter(['tech:chris,matt', 'tech:larry', 'validRange:2016'], None)
		self.assertTrue(f.propsPass(self._props(
			techContact='Larry G <lg@x.edu>', validRange='2016-07-01 to now')))
		self.assertFalse(f.propsPass(self._props(
			techContact='Larry G <lg@x.edu>', validRange='2001 to 2004')))
		self.assertFalse(f.propsPass(self._props(techContact='Joe')))

	def test_exclude(self):
		f = SourceFilter(None, ['tech:chris'])
		self.assertFalse(f.propsPass(self._props(techContact='Chris P')))
		self.assertTrue(f.propsPass(self._props(techContact='Matt')))
		self.assertTrue(f.propsPass(self._props()))   # no contact, no match

	def test_text_may_hold_a_colon(self):
		f = SourceFilter(['exampleRange:T12:00'], None)
		self.assertTrue(f.propsPass(self._props(exampleRange='2020-01-01T12:00 to x')))

	def test_field_no_source_has(self):
		f = SourceFilter(['teck:chris'], ['tech:matt'])
		f.propsPass(self._props(techContact='Chris'))
		self.assertEqual(f.unseen(), ['teck'])

	def test_value_without_a_field(self):
		with self.assertRaises(ValueError) as ctx:
			SourceFilter(['chris'], None)
		self.assertIn('FIELD:TEXT', str(ctx.exception))
		self.assertRaises(ValueError, SourceFilter, None, ['tech:'])
		self.assertRaises(ValueError, SourceFilter, None, [':chris'])

	def test_no_filter(self):
		f = SourceFilter(None, None)
		self.assertFalse(f.active())
		self.assertTrue(f.idPasses('a/b'))
		self.assertTrue(f.propsPass(self._props()))


##############################################################################
if __name__ == "__main__":
	sys.exit( main() )
