"""What the dasFlex command line programs have in common.

The programs installed with this package are run by server administrators
and data technicians, often months apart.  They are easier to keep in
one's head if the same letter means the same thing in each of them:

   -h, --help      what the program does and how to call it
   -v, --version   the version of the installed dasFlex package
   -c, --config    the server's dasflex.conf
   -l, --level     how much to write to the console: debug, info, warning
                   or error (the programs that keep a log)
   -t, --test      show what would be done, change nothing
   -f, --force     do it again even if it looks done
   -s, --source    a data source, by its id in the catalog

A program takes the ones that mean something for it and gives none of
these letters another meaning.  This module holds the parts that can be
shared, so the wording stays the same as well.
"""

import argparse

LEVELS = ('debug', 'info', 'warning', 'error')


def version():
	"""The version of the installed dasFlex package, as text."""
	try:
		from importlib.metadata import version as pkgVersion
		return pkgVersion('dasflex')
	except Exception:
		# Run from a source tree with PYTHONPATH, nothing is installed
		return 'unknown (not installed as a package)'


class HelpFormatter(argparse.HelpFormatter):
	"""Help with the explanations indented a little, not half way across
	the page.  argparse lines them up with the longest option of a program,
	which leaves a narrow column of text down the right edge."""

	def __init__(self, prog, **dArgs):
		dArgs.setdefault('max_help_position', 6)
		argparse.HelpFormatter.__init__(self, prog, **dArgs)


class RawHelpFormatter(HelpFormatter, argparse.RawDescriptionHelpFormatter):
	"""The same, for a program whose description is laid out by hand, a
	table of commands for example."""


def parser(sProg, sAbout, sEpilog=None, bRaw=False):
	"""An argparse parser with the shared help layout and -v, --version.

	:param bRaw: print sAbout and sEpilog as they are, without re-wrapping.
	"""
	psr = argparse.ArgumentParser(prog=sProg, description=sAbout,
		epilog=sEpilog,
		formatter_class=(RawHelpFormatter if bRaw else HelpFormatter))
	addVersion(psr)
	return psr


def addVersion(psr):
	psr.add_argument('-v', '--version', action='version',
		version='dasflex %s'%version(),
		help="Print the version of the installed dasFlex package and exit.")


def addLevel(psr, sDefault='info', **dArgs):
	"""Add -l, --level.

	:param dArgs: passed on to add_argument, so a program can give
	   default=argparse.SUPPRESS on a subcommand's copy.
	"""
	dArgs.setdefault('default', sDefault)
	psr.add_argument('-l', '--level', metavar='LEVEL', choices=LEVELS,
		help="The console logging level, one of debug, info, warning, "
		"error.  Defaults to %s."%sDefault, **dArgs)


# ########################################################################## #
# Levels for the write(text) kind of log
#
# The server code does not use the logging module.  Every function is
# handed an object with a write(text) method and says how important a line
# is with a word at its start:
#
#    ERROR: ...      something failed
#    WARNING: ...    something looks wrong, work goes on
#       INFO: ...    detail of how a request is being carried out, also
#       CACHE: ...   Exec: and (block), always indented
#    anything else   what the program itself is doing
#
# The web server keeps every line, a CGI log is read after the fact.  A
# program run by hand or by systemd lets its user choose.

_tDetail = ('INFO:', 'CACHE:', 'Exec:', 'Exec ', '(block)')

def levelOf(sMsg):
	"""Tell the level of a message from the word it starts with.

	:returns: an index into LEVELS.
	"""
	s = str(sMsg)
	sBare = s.lstrip()
	if sBare.startswith('ERROR') or sBare.startswith('Traceback'):
		return 3
	if sBare.startswith('WARNING'):
		return 2
	if (s != sBare) and sBare.startswith(_tDetail):
		return 0
	return 1


def shown(sMsg, sLevel):
	"""True if a message is to be written at console level sLevel."""
	return levelOf(sMsg) >= LEVELS.index(sLevel)


# ########################################################################## #
# Unit tests:
#
#	PYTHONPATH=src test_srv/bin/python -m unittest dasflex.cmdline

import unittest

class TestCmdLine(unittest.TestCase):

	def test_levels(self):
		self.assertEqual(levelOf("ERROR: no such file"), 3)
		self.assertEqual(levelOf("   ERROR: pipeline returned 3"), 3)
		self.assertEqual(levelOf("Traceback (most recent call last):"), 3)
		self.assertEqual(levelOf("   WARNING: odd"), 2)
		self.assertEqual(levelOf("   INFO: Loaded x"), 0)
		self.assertEqual(levelOf("   CACHE: hit"), 0)
		self.assertEqual(levelOf("   Exec: reader.sh"), 0)
		self.assertEqual(levelOf("Task 12: examples/spectra"), 1)
		self.assertEqual(levelOf("   QUEUE: task 12 done"), 1)
		# a program's own remark, not indented, is not detail
		self.assertEqual(levelOf("INFO: no usable TMP_PATH"), 1)

	def test_shown(self):
		self.assertTrue(shown("   INFO: x", 'debug'))
		self.assertFalse(shown("   INFO: x", 'info'))
		self.assertTrue(shown("Worker started", 'info'))
		self.assertFalse(shown("Worker started", 'warning'))
		self.assertTrue(shown("ERROR: x", 'error'))

	def test_parser(self):
		psr = parser('prog', 'About.')
		addLevel(psr)
		self.assertEqual(psr.parse_args([]).level, 'info')
		self.assertEqual(psr.parse_args(['-l', 'debug']).level, 'debug')
		self.assertIn('\n      The console logging level', psr.format_help())


if __name__ == '__main__':
	unittest.main()
