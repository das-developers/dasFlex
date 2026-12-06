# Federated Catalog Integration

A new dasFlex server stands alone.  Programs can read it, but only if
someone gives them its address, for example:
```
  https://example.domain.org/das/server/root.json
```
The server's front page shows how to do that from Autoplot, python, MATLAB
and the shell.  To have your data sources found by *name* instead, the way
`site:/uiowa/juno/wav/survey` is, link the server into the federated das
catalog.

## Names in the catalog

The das catalog is a tree of small JSON files.  Its root is the tag URI
(RFC-4151):
```
   tag:das2.org,2012
```
kept at two addresses, so one can fail:
```
   https://das2.org/catalog/das.json
   https://raw.githubusercontent.com/das-developers/das-cat/main/cat/das.json
```
Under it, production data sources live below `site:/` and sources still
being tried out live below `test:/`.  Once linked, a data source this
server calls `juno/wav/survey` is also:
```
  tag:das2.org,2012:site:/mysite/juno/wav/survey   (production)
  tag:das2.org,2012:test:/mysite/juno/wav/survey   (test sources)
```
Client programs accept `site:/mysite/juno/wav/survey` as short for the
first.  Scripts written with these names keep working when a server is
renamed or the data moves to another one, since only the catalog entry
changes.

## Getting linked

Ask for a place in the catalog, either by:

   1) opening an issue at  https://github.com/das-developers/das-cat
   2) or sending email to  das-developers@uiowa.edu.

You will need a short name for your site, `mysite` above.  It only has to
be unique among das sites, so keep it simple.  Examples of picking one
from an organization's address:

| Organization URL           | Site name |
|----------------------------|-----------|
| jsoc.swri.org              |  swri     |
| physics.uiowa.edu          |  uiowa    |
| ufa.cas.cz                 |  ufa_cas  |
| voparis-maser-das.obspm.fr |  obspm    |

One site may have several servers.  Each one is linked in where its own top
level catalog belongs: at the site's node if the servers' trees are merged
there, or at a node below it.

## Configuration Option: SERVER_URI

When the link exists, tell the server its catalog name in `dasflex.conf`:
```
SERVER_URI = "tag:das2.org,2012:site:/mysite"
```
This is the name of the node that corresponds to the top level catalog of
*this server*, which is not always a whole site.  With it set, the code
samples on the server's front page use catalog names instead of the
server's address.  Leave it unset until the link exists, or the samples
will not find anything.
