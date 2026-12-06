# This is free and unencumbered software released into the public domain.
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

"""An example reader that writes a das version 3 stream.

Usage:  reader.py BEGIN END

Nothing is read from disk.  The output is made up: a spectrogram with a
tone that rises in frequency every ten minutes, a little like the chorus
emissions heard in planetary radiation belts, and a second dataset that
gives the tone's frequency as a line to draw on top.  It is the same for
the same time range every time, which is what makes it useful for trying
out a server's cache.

Three things here are worth copying into a real reader:

  1. Only records with BEGIN <= time < END are written.  The server's
     cache is filled one block of time after another, each by a separate
     run of the reader.  A reader that writes a little extra at either end
     puts the same record into two blocks.

  2. The stream header and the dataset headers go out right away, before
     any data is worked out, so a client learns quickly that the request
     was understood.

  3. Problems are reported on standard error with a non-zero exit, never
     mixed into the data on standard output.
"""

import sys
import math
import datetime

from das3.dastime import DasTime

STEP_SEC  = 10        # one record every ten seconds, on the ten seconds
N_FREQ    = 32        # frequency channels
FREQ_MIN  = 100.0     # Hz, the first channel
FREQ_STEP = 100.0     # Hz between channels
SWEEP_SEC = 600       # the tone climbs through the band this often
EPOCH     = datetime.datetime(2000, 1, 1)


def write(sText):
	sys.stdout.buffer.write(sText.encode('utf-8'))


def packet(sTag, sId, sBody):
	"""One das3 packet.  The number in the tag is the length of the body in
	BYTES, which is why the body is encoded before it is measured."""
	xBody = sBody.encode('utf-8')
	sys.stdout.buffer.write(('|%s|%s|%d|'%(sTag, sId, len(xBody))).encode('utf-8'))
	sys.stdout.buffer.write(xBody)


def toDatetime(sTime):
	"""Any time string das understands -> python datetime"""
	dt = DasTime(sTime)
	nSec = int(dt.sec())
	return datetime.datetime(
		dt.year(), dt.month(), dt.dom(), dt.hour(), dt.minute(), nSec,
		int(round((dt.sec() - nSec)*1e6)) % 1000000
	)


def toneFreq(nSec):
	"""Where the tone is at nSec seconds after the epoch, in Hz"""
	rPhase = (nSec % SWEEP_SEC) / float(SWEEP_SEC)
	return FREQ_MIN + rPhase*(N_FREQ - 1)*FREQ_STEP


def noise(nSec, iChan):
	"""A repeatable number in [0,1) for one point of the spectrogram.  A
	real random number generator would give different data on every run."""
	n = (nSec*2654435761 + iChan*40503 + 12345) & 0xFFFFFFFF
	n ^= (n >> 13); n = (n*1274126177) & 0xFFFFFFFF; n ^= (n >> 16)
	return n / 4294967296.0


g_sStreamHdr = '''
<stream type="das-basic-stream" version="3.0">
  <properties>
    <p name="title">Example das3 source: a rising tone</p>
    <p name="summary">Made up data from the dasFlex Examples/Chirp reader</p>
  </properties>
</stream>
'''

g_sSpecHdr = '''
<dataset name="spectra" rank="2" index="*;%(nFreq)d">
  <coord physDim="time" name="time" axis="x">
    <scalar semantic="datetime" storage="struct" index="*;-" units="UTC">
      <ops kind="point"/>
      <packet numItems="1" itemBytes="24" encoding="utf8" fill="0001-01-01T00:00:00.000" />
    </scalar>
  </coord>
  <coord physDim="frequency" name="frequency" axis="y">
    <properties>
      <p name="label">Frequency</p>
    </properties>
    <scalar semantic="real" storage="float" index="-;%(nFreq)d" units="Hz">
      <sequence minval="%(rMin)g" interval="-;%(rStep)g" />
    </scalar>
  </coord>
  <data physDim="electric" name="spec_dens">
    <properties>
      <p name="label">Spectral Density</p>
      <p name="scaleType">log</p>
    </properties>
    <scalar semantic="real" storage="float" index="*;%(nFreq)d" units="V**2 m**-2 Hz**-1">
      <packet numItems="%(nFreq)d" itemBytes="11" encoding="utf8" fill="-1.000e+31" />
    </scalar>
  </data>
</dataset>
'''%{'nFreq':N_FREQ, 'rMin':FREQ_MIN, 'rStep':FREQ_STEP}

g_sToneHdr = '''
<dataset name="tone" rank="1" index="*">
  <coord physDim="time" name="time" axis="x">
    <scalar semantic="datetime" storage="struct" index="*" units="UTC">
      <ops kind="point"/>
      <packet numItems="1" itemBytes="24" encoding="utf8" fill="0001-01-01T00:00:00.000" />
    </scalar>
  </coord>
  <data physDim="frequency" name="tone_freq">
    <properties>
      <p name="label">Tone Frequency</p>
    </properties>
    <scalar semantic="real" storage="float" index="*" units="Hz">
      <packet numItems="1" itemBytes="11" encoding="utf8" fill="-1.000e+31" />
    </scalar>
  </data>
</dataset>
'''


def main(lArgs):
	if len(lArgs) < 3:
		sys.stderr.write("Usage: reader.py BEGIN END\n")
		return 13

	try:
		dtBeg = toDatetime(lArgs[1])
		dtEnd = toDatetime(lArgs[2])
	except ValueError as e:
		sys.stderr.write("ERROR: %s\n"%str(e))
		return 13

	packet('Sx', '', g_sStreamHdr)
	packet('Hx', '1', g_sSpecHdr)
	packet('Hx', '2', g_sToneHdr)
	sys.stdout.buffer.flush()

	# The first record time at or after BEGIN.  Records sit on whole
	# multiples of STEP_SEC, whatever range is asked for, so two requests
	# that overlap get the very same records where they do.
	rBeg = (dtBeg - EPOCH).total_seconds()
	rEnd = (dtEnd - EPOCH).total_seconds()
	nSec = int(math.ceil(rBeg / STEP_SEC)) * STEP_SEC

	while nSec < rEnd:
		sTime = (EPOCH + datetime.timedelta(seconds=nSec)).strftime(
			'%Y-%m-%dT%H:%M:%S.000 ')    # 24 bytes with the space

		rTone = toneFreq(nSec)
		lVals = []
		for i in range(N_FREQ):
			rFreq = FREQ_MIN + i*FREQ_STEP
			rVal = 1e-12*(0.5 + noise(nSec, i))                       # floor
			rVal += 4e-10*math.exp(-((rFreq - rTone)/150.0)**2)       # tone
			lVals.append('%10.3e'%rVal)

		# Values are fixed width, separated by a space, the last one ends
		# with a newline.  That matches itemBytes in the headers above.
		packet('Pd', '1', sTime + ' '.join(lVals) + '\n')
		packet('Pd', '2', sTime + '%10.3e\n'%rTone)

		nSec += STEP_SEC

	return 0


if __name__ == '__main__':
	sys.exit(main(sys.argv))
