#!/usr/bin/env python3
"""dasflex_update - bring a whole catalog up to date with the files on disk.

For after source definitions were written by some other tool, edited by
hand, or deleted.  It says what it changed and nothing else; when the
catalog is already up to date that is a single line.
"""

import sys
import os.path
import optparse

U = None  # Namespace anchor for dasflex.util module, loaded after sys.path 
          # is set via the config file

# ########################################################################## #
# Work around ubuntu apport bugs
if sys.excepthook != sys.__excepthook__:
	if sys.excepthook.__name__ == 'apport_excepthook':
		#sys.stderr.write("Info: disabling Ubuntu's Apport hook\n")
		sys.excepthook = sys.__excepthook__
	else:
		sys.stderr.write("Warning: 3rd party exception hook is active\n")

# ########################################################################## #
# handle output
			
def perr(item):
	"""If input item is bytes encode as utf-8 first"""	
	if not isinstance(item, str):
		item = item.encode('utf-8')
	sys.stderr.write(item)
	sys.stderr.write('\n')

class SimpleLog(object):
	def write(self, sThing):
		sys.stderr.write(sThing)
		sys.stderr.write('\n')

# ########################################################################## #
# Get my config file, boiler plate that has to be re-included in each script
# since the location of the server module is in the config file, not sys.path

def getConf(sConfPath):
	
	if not os.path.isfile(sConfPath):
		if os.path.isfile(sConfPath + ".example"):
			perr(u"Move\n   %s.example\nto\n   %s\nto enable your site\n"%(
				  sConfPath, sConfPath))
		else:
			perr(u"%s is missing\n"%sConfPath)
			
		return None

	# The same parser the server uses, so both read the same values
	from dasflex import conf
	try:
		with open(sConfPath, 'r', encoding='utf-8') as fIn:
			dConf = conf.parseLines(fIn, sConfPath)
	except ValueError as e:
		perr(u"%s\n"%str(e))
		return None
	
	# As a final step, inclued a reference to the config file itself
	dConf['__file__'] = sConfPath
	
	return dConf

# ########################################################################## #
# Update sys.path since config file can change module path

def setModulePath(dConf):
	if 'MODULE_PATH' not in dConf:
		perr(u"Set MODULE_PATH = /dir/containing/dasflex_python_module")
		return False	
	
	lDirs = dConf['MODULE_PATH'].split(os.pathsep)
	for sDir in lDirs:
		if os.path.isdir(sDir):
				if sDir not in sys.path:
					sys.path.insert(0, sDir)
		
	return True

# ########################################################################## #

class MyOptParse(optparse.OptionParser):
	def print_help(self, file=None):
		if file == None:
			file = sys.stdout

		file.write("""
NAME:
   dasflex_update - Bring the server catalog up to date with the files on disk

SYNOPSIS:
   dasflex_update [options] [CONFIG_FILE]

DESCRIPTION:
   dasflex_update goes over the whole catalog area from the bottom up and
   makes each catalog node agree with what is below it:

      * A SourceSet node is made for each directory of source definitions
        (flex.json, das2.d2t, ...), or made over if the definitions changed.

      * A SourceSet node whose source definitions are gone is removed.

      * Catalog nodes get an entry for each node in their directory, and
        lose the entries for nodes that are no longer there.  Entries that
        point to some other server are left alone.

      * The top level listings catalog.json, das2list.txt and nodes.csv
        are written again if any of the above changed them.

   Run it after source definitions were written by a mission's own tools,
   edited by hand, or deleted.  It is not needed after dasflex_import, which
   updates the levels above what it imports by itself.

   Only changes are reported, one line each:

      new      root/juno/wav/burst.json
      changed  root/juno/wav.json  (+burst -old_survey)
      removed  root/juno/wav/old_survey.json  (its source definitions are gone)

   Files that would come out the same are not written, so running the
   program twice in a row reports nothing the second time.

OPTIONS:
   -h, --help  Print this help message and exit

   -v, --version
               Print the version of the installed dasFlex package and exit

   -c FILE, --config=FILE
               Use FILE as the dasflex.conf configuration.  The file can also
               be given as the one argument, or left out if the environment
               variable DASFLEX_CONFIG is set.

   -t, --test  Report what would change, write nothing.

   -d DIR, --cat-dir=DIR
               Instead of updating the server's catalogs, update an alternate
               external catalog area.

EXAMPLES:
   See what a cleanup would do after removing a data source by hand, then
   do it:

      rm -r /var/www/dasflex/catalog/root/juno/wav/old_survey
      dasflex_update -t -c /var/www/dasflex/etc/dasflex.conf
      dasflex_update -c /var/www/dasflex/etc/dasflex.conf

SEE ALSO:
   The companion program dasflex_import defines catalog nodes from DSDF
   files.
""")

# ########################################################################## #
def main():
	global U

	psr = MyOptParse(prog="dasflex_update",
		usage="dasflex_update [options] [CONFIG_FILE]")

	psr.add_option('-c', '--config', dest="sConfig",
		default=os.getenv('DASFLEX_CONFIG'))
	psr.add_option('-d', '--cat-dir', dest="sCatDir", default=None)
	psr.add_option('-t', '--test', action="store_true", dest="bTest",
		default=False)
	psr.add_option('-v', '--version', action="store_true", dest="bVersion",
		default=False)

	(opts,lPaths) = psr.parse_args()

	if opts.bVersion:
		from dasflex import cmdline
		print("dasflex %s"%cmdline.version())
		return 0

	if len(lPaths) > 1:
		perr("Only one configuration file can be given.  Use -h for help.")
		return 16
	if len(lPaths) == 1:
		opts.sConfig = lPaths[0]

	if not opts.sConfig:
		perr("The location of the server definition file, dasflex.conf, was not provided.")
		if os.getenv('DASFLEX_PREFIX'):
			perr("Since DASFLEX_PREFIX is set, there's a high probability the "+\
				  "file you're looking for is %s/etc/dasflex.conf ."%os.getenv('DASFLEX_PREFIX'))
		else:
			perr("Use -c, or set DASFLEX_CONFIG.  Use -h for help.")
		return 16

	dConf = getConf(opts.sConfig)
	if dConf == None:
		return 17

	if not setModulePath(dConf):   # Set the system path
		return 18

	if not opts.sCatDir:
		opts.sCatDir = dConf['DATASRC_ROOT']
	opts.sCatDir = os.path.abspath(opts.sCatDir)

	fLog = SimpleLog()

	# Load the dasflex.util module
	try:
		mTmp = __import__('dasflex', globals(), locals(), ['util'], 0)
	except ImportError as e:
		perr("Error importing module 'dasflex' using %s\r\n: %s\n"%(
			str(e), opts.sConfig))
		return 19
	try:
		U = mTmp.util
	except AttributeError:
		perr("Server definition: %s"%opts.sConfig)
		perr('No module named dasflex.util under %s\n'%dConf['MODULE_PATH'])
		return 20

	# Everything is read and written through this, it is what knows the
	# difference between a real run and a test and keeps the list of
	# changes.  A catalog area with nothing in it yet gets an empty root.
	out = U.catalog.Writer(opts.bTest)

	U.catalog.refreshTree(fLog, dConf, opts.sCatDir, out)

	if not U.catalog.updateLists(fLog, dConf, opts.sCatDir, out):
		return 8

	lLines = U.catalog.changeLines(out, opts.sCatDir)
	for sLine in lLines:
		print(sLine)
	sys.stdout.flush()     # so the closing remark comes last on a terminal

	if len(lLines) == 0:
		perr("No changes, %s is up to date"%opts.sCatDir)
	elif opts.bTest:
		perr("Test only: %d file(s) would change under %s, nothing was written"%(
			len(lLines), opts.sCatDir))

	return 0

# ########################################################################## #
if __name__ == '__main__':
	sys.exit(main())
