"""The server's error types, under their long-standing name.

The classes live in dasflex/errors.py so that code with nothing to do with
answering web requests (the work queue, its client, the work daemon) can
raise and catch them without loading this package.
"""

from ..errors import (
	DasError, CancelOp, ServerError, TodoError, QueryError, ForbidError,
	NotFoundError, RemoteServer
)
