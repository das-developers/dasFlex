#!/usr/bin/env python
"""Run the activity log viewer as a CGI script.

The viewer itself is the WSGI application in wsgilog.py, this hands it to
the same CGI launcher the main server uses, see cgimain.py.
"""

def main():
	# Installed, this is dasflex.scripts.cgilog and its neighbor is found
	# through the package.  Run as a plain file there is no package yet (the
	# config file may say where it is), but the directory holding this file
	# is first on the module path.
	if __package__:
		from . import cgimain
	else:
		import cgimain
	return cgimain.run('dasflex.scripts.wsgilog')


if __name__ == "__main__":
	main()
