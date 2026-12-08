#!/usr/bin/env python3

import sys
import platform
import inspect
import os
import os.path
import copy
import shutil

from os.path import dirname as dname
from os.path import join as pjoin

try:
	from importlib.resources import files as resfiles
except:
	from importlib_resources import files as resfiles

from dasflex import cmdline

# ########################################################################### #

def perr(sMsg):
	sys.stderr.write("ERROR: %s\n"%sMsg)

def pinfo(sMsg):
	sys.stderr.write("INFO: %s\n"%sMsg)

# ########################################################################### #
def copyFile(path, sDest, dRep):
	# Open anything ending in ".in" in text mode and do replacement.
	# otherwise just copy over the bytes.  If the file ends in .sh
	# make it as executable

	if str(path).endswith(".hide"):
		return None

	sDestDir = dname(sDest)
	if not os.path.exists(sDestDir):
		os.makedirs(sDestDir, 0o775, True)

	if str(path).endswith(".in"):
		# Strip off the .in
		# Add install directory
		dRep = copy.deepcopy(dRep)
		dRep["INST_DIR"] = sDestDir
		dRep["SUPER_DIR"] = dname(sDestDir)

		sDest = sDest[:-3]
		pinfo("%s -> %s"%(str(path), sDest))

		with path.open(mode='r') as fIn:
			sTplt = fIn.read()

		# A template may want values this program does not have, the
		# websocket service example is one.  Leave such a file out
		# instead of stopping half way through setting up the root.
		try:
			sOut = sTplt%dRep
		except KeyError as e:
			pinfo("   skipped, no value for %s"%e)
			return None

		with open(sDest, "w") as fOut:
			fOut.write(sOut)
	else:
		pinfo("%s -> %s"%(str(path), sDest))

		with path.open(mode='rb') as fIn:
			with open(sDest, 'wb') as fOut:
				fOut.write(fIn.read())

	if str(sDest).endswith('.sh'):
		os.chmod(sDest, 0o755)


# ########################################################################### #
def copySub(path, sStripTo, sRep, dRep):
	"""Copy a sub items.
	Args:
		sStrip (str) - Find this 
	"""
	for subPath in path.iterdir():
		if str(subPath).find("__pycache__") > -1: continue

		if subPath.is_dir():
			copySub(subPath, sStripTo, sRep, dRep)
		else:
			sDest = str(subPath)
			i = sDest.find(sStripTo)
			n = len(sStripTo) + 1
			sDest = pjoin(sRep, sDest[i+n:])
			copyFile(subPath, sDest, dRep)


# ########################################################################### #
def main():

	# The directory options are capital letters.  The small ones mean the
	# same thing in every dasFlex program (see dasflex/cmdline.py), and
	# -l, -c and -s there are not directories.
	psr = cmdline.parser('dasflex_mkroot',
		"dasFlex server root initialization."
	)

	psr.add_argument(
		'-E','--etc-dir', default=None, help="Set the configuration data directory. "+\
		"By default it will be ROOT/etc. The setting directory need not reside "+\
		"under the server ROOT directory.", dest="sEtcDir", metavar="DIR"
	)
	psr.add_argument(
		'-L','--log-dir', default=None, help="Set the web-log directory. Defaults "+\
		"to ROOT/log.  This directory must be writable by the web-server user account",
		dest="sLogDir", metavar="DIR"
	)
	psr.add_argument(
		'-C','--catalog-dir', default=None, help="Set the data source catalog directory."+\
		" Defaults to ROOT/catalog. This is where dasflex_import will write data"+\
		" source definition files.", dest="sCatDir", metavar="DIR"
	)
	psr.add_argument(
		'-S','--static-dir', default=None, help="Set static web resource directory. Defaults"+\
		" to ROOT/static. This is where stylesheets, logos and other static web content"+\
		" will reside.", dest="sResDir", metavar="DIR"
	)
	psr.add_argument(
		'-R','--response-cache', default=None, help="Set the reduced-resolution stream "+\
		"cache directory. This is where cached responces will be kept, and it can "+\
		"grow quite large! Defaults to $ROOT/cache", dest="sCacheDir", metavar="DIR"
	)
	if platform.system() != 'Windows':
		psr.add_argument(
			'-O','--shared-obj-path', default=None, help="Set the shared-object path for "+\
			"any sub programs that are run.  Equivalent to setting LD_LIBRARY_PATH. "+\
			"Defaults to $ROOT/lib", dest="sLibPath", metavar="PATH"
		)

	# pip puts the das2C stream programs (package das3-tools) and the
	# dasflex programs in the directory of the python that runs this
	# script.  That is $ROOT/venv/bin for a server set up as the README
	# says, not $ROOT/bin, so it has to be on the path, and first.
	sExeDir = dname(sys.executable)
	if platform.system() != 'Windows':
		sDef = "%s:$ROOT/bin:/usr/bin"%sExeDir
		sTight = sExeDir
	else:
		# $ROOT here too, it is the text main() replaces with the root
		sWinDir = os.getenv('systemroot')
		sDef = "%s;$ROOT\\bin;%s\\System32"%(sExeDir, sWinDir)
		sTight = sExeDir

	# argparse runs help text through the % operator, so a '%' that came in
	# with a directory name has to be doubled to be printed
	def _inHelp(sText): return sText.replace('%', '%%')

	psr.add_argument(
		'-B','--bin-path', default=sDef, metavar="PATH", dest="sBinPath",
		help="Set the path for any reducers or other sub-programs launched by dasFlex."+\
		" Defaults to: '%s'."%_inHelp(sDef) + " For tighter security you can "+\
		"restrict this to just %s"%_inHelp(sTight)
	)
	# Walk up stack to SOMEPLACE from SOMPLACE/dasflex/scripts/mkroot.py
	sDef = dname(dname(dname(os.path.abspath(inspect.stack()[0][1]))))
	psr.add_argument(
		'-P','--py-path', default=sDef, help="Set the module path for dasFlex components."+\
		" Defaults to: '%s'.  There is rarely a reason to change this"%_inHelp(sDef),
		dest="sPyPath", metavar="PATH"
	)

	psr.add_argument(
		'-n','--no-examples', default=True, action="store_false", dest="bExamples",
		help="Do not copy the example data source definitions and readers to "+\
		"ROOT/dsdf/Examples.  They are not put in the catalog either way, that "+\
		"takes dasflex_import."
	)
	psr.add_argument(
		'ROOT', help="The root directory for this dasFlex web-service end point.",
		metavar='ROOT'
	)
	psr.add_argument(
		'SERVER_ID', help="A token to identify this server in log files.",
		metavar='SERVER_ID'
	)

	opts = psr.parse_args()

	sRoot = opts.ROOT.strip()

	if platform.system() != 'Windows':
		if not sRoot.startswith('/'):
			perr("You must provide an absolute path for the server root directory, "+\
				"'%s' does not start with a '/'"%sRoot)
			return 7

		if len(sRoot.strip('/')) < 1:
			perr("Invalid root directory, '%s'."%sRoot)
			return 7
	else:
		if (len(sRoot) < 3) or (not sRoot[1:3] == ":\\"):
			perr("You must provide an absolute path for the server root directory, "+\
				"'%s' does not start with a drive letter, (ex: 'C:\\opt\\dasflex')."%sRoot)
			return 7

		if len(sRoot.strip('\\')) < 3:
			perr("Invalid root directory, '%s'."%sRoot)
			return 7

	# A trailing separator would end up doubled in every path written below
	sRoot = os.path.normpath(sRoot)

	dRep = {'ROOT_DIR': sRoot}

	if not os.path.isdir(sRoot):
		try:
			os.makedirs(sRoot, 0o775, True)
		except OSError:
			perr("Can't create the top level directory, %s.  Do that manually and re-run"%sRoot)
			return 13

	if opts.sEtcDir: dRep['ETC_DIR'] = opts.sEtcDir
	else: dRep['ETC_DIR'] = pjoin(sRoot, 'etc')

	if opts.sLogDir: dRep['LOG_DIR'] = opts.sLogDir
	else: dRep['LOG_DIR'] = pjoin(sRoot, 'log')

	if opts.sCatDir: dRep['CAT_DIR'] = opts.sCatDir
	else: dRep['CAT_DIR'] = pjoin(sRoot, 'catalog')

	if opts.sResDir: dRep['STATIC_DIR'] = opts.sResDir
	else: dRep['STATIC_DIR'] = pjoin(sRoot, 'static')

	if opts.sCacheDir: dRep['CACHE_DIR'] = opts.sCacheDir
	else: dRep['CACHE_DIR'] = pjoin(sRoot, 'cache')

	# There is no -O option on Windows, but dasflex.conf has a LIB_PATH line
	# everywhere, and a template with a value missing is not written at all
	sLibPath = getattr(opts, 'sLibPath', None)
	if sLibPath: dRep['LIB_PATH'] = sLibPath
	else: dRep['LIB_PATH'] = pjoin(sRoot, 'lib')

	# Some things are never null
	# The same directory twice (python in $ROOT/bin) is written once
	lBin = []
	for sDir in opts.sBinPath.replace('$ROOT', sRoot).split(os.pathsep):
		if sDir and (sDir not in lBin): lBin.append(sDir)
	dRep['BIN_PATH'] = os.pathsep.join(lBin)

	# Assume dasflex bin is always first
	n = dRep['BIN_PATH'].find(os.pathsep)
	if n == -1:
		n = len(dRep['BIN_PATH'])
	dRep['DASFLEX_BIN'] = dRep['BIN_PATH'][:n]

	dRep['PY_PATH'] = opts.sPyPath

	dRep['SERVER_ID'] = opts.SERVER_ID

	# Save off the python executable used to run this command
	dRep['PY_INTERPRETER'] = sys.executable

	# The files Apache's mod_wsgi loads get a directory to themselves.  Apache
	# has to be allowed to read it, which should not be true of etc/, the
	# password file is there.
	dRep['WSGI_DIR'] = pjoin(sRoot, 'wsgi')

	# The python installation or virtual environment this program runs from,
	# mod_wsgi is pointed at the same one.
	dRep['PY_HOME'] = sys.prefix

	# Dictionary is setup, now read and output files

	# Start here:  
	#
	#  copy out items into each ['THING_DIR']
	#
	# make copies of things that don't end in ".in" and
	# use the substitution dictionary above for things that d.

	dDirs = {
		'etc'           : dRep['ETC_DIR'], 
		'static'        : dRep['STATIC_DIR'],
		'wsgi'          : dRep['WSGI_DIR']
	}

	if opts.bExamples:
		dDirs['Examples'] = "%s/dsdf/Examples"%sRoot

	for sDir in dDirs.keys():
		# The directories under root/ have no __init__.py.  files() takes
		# such a directory by name only on Python 3.10 and later, so start
		# from the dasflex package, which works on 3.9 too.
		for path in resfiles('dasflex').joinpath('root', sDir).iterdir():
			sIn = str(path)
			sStrip = pjoin('dasflex/root', sDir.replace('.','/'))
			i = sIn.find(sStrip)
			if i < 0:
				raise EnvironmentError("Couldn't find %s in resource path %s"%(sStrip, sIn))
			i += len(sStrip) + 1 # Get dir posix sep
			sOut = pjoin(dDirs[sDir], sIn[i:])

			if sIn.find("__pycache__") > -1: continue

			# If the sub item is a directory, go recursive
			if path.is_dir():
				copySub(path, sStrip, dDirs[sDir], dRep)
			else:
				copyFile(path, sOut, dRep)

	# Top level special item.  If dasflex.conf.example exists but not dasflex.conf,
	# then copy over to dasflex.conf.  Same for mime.json.example.
	for sFile in ('dasflex.conf', 'mime.json'):
		sSrc = pjoin(dRep['ETC_DIR'], "%s.example"%sFile)
		sDest = pjoin(dRep['ETC_DIR'], sFile)
		if not os.path.isfile(sDest):
			pinfo("%s missing, copying over the example file"%sFile)
			shutil.copy2(sSrc, sDest)


	if not os.path.isdir(dRep['CAT_DIR']):
		os.makedirs(dRep['CAT_DIR'], 0o775, True)

	sConfFile = pjoin(dRep['ETC_DIR'], 'dasflex.conf')
	sBin = dname(sys.executable)

	print('''
DasFlex root directory minimally initialized.  Next:

1. Edit
      %s
   Set SERVER_URL first, catalog entries keep the address the server has
   when they are imported.
'''%sConfFile)

	if opts.bExamples:
		print('''2. Import the example data sources, they are not in the catalog yet:
      %s -I -c %s -d %s
'''%(pjoin(sBin, 'dasflex_import'), sConfFile, pjoin(sRoot, 'dsdf')))

	print('''%d. Connect Apache.  An example configuration for mod_wsgi was written to
      %s
   Whichever way Apache runs the server, it has to be given
      SetEnv DASFLEX_CONFIG %s
'''%(3 if opts.bExamples else 2,
	     pjoin(dRep['WSGI_DIR'], 'apache.conf.example'), sConfFile))
	return 0

# ########################################################################### #
if __name__ == '__main__':
	sys.exit(main())
