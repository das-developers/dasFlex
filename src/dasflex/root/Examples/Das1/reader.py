# This file is free and unencumbered software released into the public domain.
#
# Anyone is free to copy, modify, publish, use, compile, sell, or
# distribute this software, either in source code form or as a compiled
# binary, for any purpose, commercial or non-commercial, and by any
# means.
#
# In jurisdictions that recognize copyright laws, the author or authors
# of this software dedicate any and all copyright interest in the
# software to the public domain. We make this dedication for the benefit
# of the public at large and to the detriment of our heirs and
# successors. We intend this dedication to be an overt act of
# relinquishment in perpetuity of all present and future rights to this
# software under copyright law.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
# IN NO EVENT SHALL THE AUTHORS BE LIABLE FOR ANY CLAIM, DAMAGES OR
# OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
# ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
# OTHER DEALINGS IN THE SOFTWARE.
#
# For more information, please refer to <https://unlicense.org>

"""A stand-in for a das1 reader

das1 readers come from the 1990s.  They write no headers and no packet tags,
only records of big-endian 4 byte floats: the time, as seconds since the
begin time of the request, then a fixed number of values.  What the numbers
mean is said in the DSDF file, which is why das2_from_das1 needs that file to
make a das2 stream of them.

This one plays back the output of the Cassini ephemeris reader for the day
of the Jupiter flyby, 2000-12-30, one record every 600 seconds, and takes
the same arguments:

   reader.py TARGET INTERVAL BEGIN END

TARGET is 1, Jupiter, the only one kept here.  Each record is the time and
five values: distance in Jupiter radii, system III longitude, magnetic
latitude, local time and Io phase.
"""

import sys
import struct
from os.path import dirname, join as pjoin

import das3

g_sFile  = 'cassini_jupiter_2000-12-30.bin'
g_sFirst = '2000-12-30'   # Time of the first record in the file
g_rStep  = 600.0          # Seconds between records in the file
g_nItems = 5              # Values in a record, after the time

def main(lArgs):
	if len(lArgs) != 5:
		sys.stderr.write("Usage: reader.py TARGET INTERVAL BEGIN END\n")
		return 13

	if lArgs[1] != '1':
		sys.stderr.write("ERROR: Only target 1, Jupiter, is kept in this example\n")
		return 13

	try:
		rInterval = float(lArgs[2])
		dtBeg = das3.DasTime(lArgs[3])
		dtEnd = das3.DasTime(lArgs[4])
	except ValueError as e:
		sys.stderr.write("ERROR: %s\n"%str(e))
		return 13

	with open(pjoin(dirname(__file__), g_sFile), 'rb') as fIn:
		xData = fIn.read()

	# The interval asked for can only be met in whole steps of the file
	nEvery = max(1, int(round(rInterval / g_rStep)))

	nRecLen = 4*(g_nItems + 1)
	sFmt = '>%df'%(g_nItems + 1)  # '>' is big-endian
	dtFirst = das3.DasTime(g_sFirst)
	fOut = sys.stdout.buffer

	for i in range(0, len(xData)//nRecLen, nEvery):
		lRec = list(struct.unpack(sFmt, xData[i*nRecLen : (i+1)*nRecLen]))

		# The stored offsets count from the start of the file, the ones
		# sent have to count from the begin time of this request
		dt = dtFirst + lRec[0]
		if (dt < dtBeg) or (not (dt < dtEnd)): continue
		lRec[0] = dt - dtBeg

		fOut.write(struct.pack(sFmt, *lRec))

	return 0

if __name__ == '__main__':
	sys.exit(main(sys.argv))
