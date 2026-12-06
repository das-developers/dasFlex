"""These items are intended for live use under the main server or websock
server scripts.  They log all errors to a given logger and they use das
server exceptions.

Handlers receive this package as "U" and reach everything through it,
U.webio, U.auth and so on.  Two of the names are only passed along from
elsewhere, so that handler code has one place to look:

   U.errors   the error types, from dasflex/errors.py
   U.task     the work queue, from dasflex/tasks/queue.py.  It lives with
              the tasks because the queue client and the work daemon use
              it too, and those must not have to load the web code here.
"""

from . import errors
from . import webio
from . import misc
from . import auth
from . import cache
from . import command
from . import page
from . import mime

from ..tasks import queue as task

#if webio.isBrowser():
#	from . import site
