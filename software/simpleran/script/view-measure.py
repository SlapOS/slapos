"""view-measure measures the cell that lteview receives and writes a report.

A measurement is done only if lteview is locked on the cell. Without lock
(for example the cell is not in test mode or does not transmit), the
measurement only records "locked": false and the last report stays.

With lock, the measurement records the demodulation results of lteview (SNR,
MER, EVM computed from MER, PCI, RSRP, frequency offset) and an ACLR
indication. For the ACLR, lteview dumps the received IQ samples (remote API
message trx_iq_dump). view-measure computes a Welch power spectral density
with a Blackman-Harris window and integrates it over the transmission
bandwidth of the carrier and of the adjacent channels at 1 and 2 channel
bandwidths. Then it writes an HTML report with the constellation, the
spectrum and the history of the measurements.

The ACLR is an indication, not a calibrated measurement: the SDR receiver
adds its own impairments, and the result is relative (dB) only. Use a
calibrated signal analyzer to check conformance.

usage: view-measure.py --config FILE [option]
  (no option)            measure once, print the result as JSON and add it
                         to the log
  --loop PERIOD          measure every PERIOD seconds
  --iq FILE --rate MHZ   ACLR of an IQ file (little endian float32 I/Q)
                         recorded at MHZ MS/s
  --render-report FILE   write the report from FILE, a JSON dictionary with
                         the keys record, qam, spectrum and history

The configuration FILE is a JSON dictionary that the instance writes, with
the keys websocket-url, password, tmp-dir, log-file, log-backup-dir,
report-file, title, cell-type, frequency-mhz, channel-bandwidth-mhz and
measurement-bandwidth-mhz.
"""

import argparse
import datetime
import glob
import hashlib
import hmac
import html
import json
import math
import os
import struct
import time

import numpy as np
from websocket import create_connection

# configuration, from the file of --config (see load_config)
WS_URL = PASSWORD = TMP_DIR = LOG_FILE = LOG_BACKUP_DIR = REPORT_FILE = None
TITLE = CELL_TYPE = None
FREQUENCY_MHZ = CHANNEL_BW_MHZ = MEASUREMENT_BW_MHZ = None
DURATION_MS = 20
NFFT = 2048
# keep the integrated bands inside this part of the captured span, away from
# the anti-alias filter of the receiver
USABLE_SPAN = 0.9
# measurements of the last REPORT_HISTORY_H hours go into the report
REPORT_HISTORY_H = 24

ACLR_NOTE = ('Indication only, not calibrated: Welch PSD, Blackman-Harris '
             'window, %d points, receiver impairments included' % NFFT)
ACLR_KEYS = ('-2BW', '-1BW', '+1BW', '+2BW')


def load_config(path):
  global WS_URL, PASSWORD, TMP_DIR, LOG_FILE, LOG_BACKUP_DIR, REPORT_FILE
  global TITLE, CELL_TYPE, FREQUENCY_MHZ, CHANNEL_BW_MHZ, MEASUREMENT_BW_MHZ
  with open(path) as f:
    c = json.load(f)
  PASSWORD = c['password']
  WS_URL = c['websocket-url']
  TMP_DIR = c['tmp-dir']
  LOG_FILE = c['log-file']
  LOG_BACKUP_DIR = c['log-backup-dir']
  REPORT_FILE = c['report-file']
  TITLE = c['title']
  CELL_TYPE = c['cell-type']
  FREQUENCY_MHZ = c['frequency-mhz']
  CHANNEL_BW_MHZ = c['channel-bandwidth-mhz']
  MEASUREMENT_BW_MHZ = c['measurement-bandwidth-mhz']


def now():
  return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


# ---- ACLR ----

def blackman_harris(n):
  k = np.arange(n)
  a = (0.35875, 0.48829, 0.14128, 0.01168)
  return (a[0] - a[1] * np.cos(2 * np.pi * k / (n - 1))
          + a[2] * np.cos(4 * np.pi * k / (n - 1))
          - a[3] * np.cos(6 * np.pi * k / (n - 1)))


def aclr(iq, rate_mhz):
  """aclr returns the ACLR dictionary of the IQ samples iq recorded at
  rate_mhz MS/s."""
  nseg = len(iq) // NFFT
  if nseg < 1:
    raise ValueError('not enough samples: %d' % len(iq))
  w = blackman_harris(NFFT)
  seg = iq[:nseg * NFFT].reshape(nseg, NFFT) * w
  psd = (np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2).mean(axis=0)
  f = (np.arange(NFFT) - NFFT / 2) * rate_mhz / NFFT
  def band(centre):
    lo = centre - MEASUREMENT_BW_MHZ / 2
    hi = centre + MEASUREMENT_BW_MHZ / 2
    if max(abs(lo), abs(hi)) > USABLE_SPAN * rate_mhz / 2:
      return None
    return psd[(f >= lo) & (f < hi)].sum()
  carrier = band(0)
  result = {}
  for name, k in zip(ACLR_KEYS, (-2, -1, 1, 2)):
    p = band(k * CHANNEL_BW_MHZ)
    result[name] = None if p is None else round(float(10 * np.log10(carrier / p)), 1)
  return result


def rx_rms_dbfs(iq):
  return round(float(10 * np.log10(np.mean(np.abs(iq) ** 2))), 1)


# ---- lteview remote API ----

class Api(object):
  def __init__(self):
    self.ws = create_connection(WS_URL, origin='http://localhost', timeout=15)
    first = json.loads(self.ws.recv())
    if 'challenge' in first:
      res = hmac.new(
        '{}:{}:{}'.format(first['type'], PASSWORD, first['name']).encode(),
        msg=first['challenge'].encode(),
        digestmod=hashlib.sha256).hexdigest()
      self.ws.send(json.dumps({'message': 'authenticate', 'res': res}))
      r = json.loads(self.ws.recv())
      if not r.get('ready'):
        raise RuntimeError('remote API authentication failed: %s' % r.get('error'))
    self.n = 0

  def close(self):
    self.ws.close()

  def call(self, msg):
    self.n += 1
    mid = 'm%d' % self.n
    self.ws.send(json.dumps(dict(msg, message_id=mid)))
    while True:
      op, data = self.ws.recv_data()
      if op == 2:
        n = struct.unpack('<I', data[:4])[0]
        r = json.loads(data[4:4 + n])
        r['__binary__'] = data[4 + n:] if r.get('binary') else data[8 + n:]
      else:
        r = json.loads(data)
      if r.get('message_id') == mid:
        return r

  def demod(self):
    # lteview gives the demodulation results since the previous stats
    # message: the first one starts the period
    self.call({'message': 'stats', 'demod': True})
    time.sleep(2)
    return self.call({'message': 'stats', 'demod': True}).get('demod') or {}

  def plot(self, kind):
    for _ in range(5):
      r = self.call({'message': 'plots', 'plots': [{'type': kind}]})
      p = (r.get('plots') or [{}])[0]
      if p.get('size'):
        raw = r['__binary__'][p['offset']:p['offset'] + p['size']]
        return [float(x) for x in np.frombuffer(raw, dtype='<f4')]
      time.sleep(1)
    return None

  def dump_iq(self):
    """dump_iq dumps DURATION_MS of the first RX channel and returns the
    samples and the sample rate in MS/s."""
    path = os.path.join(TMP_DIR, 'view-measure-rx%d.bin')
    path0 = path % 0
    if os.path.exists(path0):
      os.remove(path0)
    r = self.call({'message': 'trx_iq_dump', 'duration': DURATION_MS,
                   'rx_filename': path, 'rx_channels': [0]})
    if 'error' in r:
      raise RuntimeError('trx_iq_dump: %s' % r['error'])
    # wait for the end of the dump: the file size stays the same
    size = -1
    for _ in range(int(DURATION_MS / 100) + 50):
      time.sleep(0.2)
      if os.path.exists(path0) and os.path.getsize(path0) == size and size > 0:
        break
      size = os.path.getsize(path0) if os.path.exists(path0) else -1
    else:
      raise RuntimeError('trx_iq_dump: no data in %s' % path0)
    x = np.fromfile(path0, dtype='<f4')
    os.remove(path0)
    # the dump length gives the sample rate: round it to 10 kHz
    return x[0::2] + 1j * x[1::2], round(len(x) / 2 / (DURATION_MS * 1e3), 2)


def measure():
  """measure returns the measurement record, and the constellation and the
  spectrum of lteview if lteview is locked."""
  record = {
    'time': now(),
    'cell_type': CELL_TYPE,
    'frequency_mhz': FREQUENCY_MHZ,
    'channel_bandwidth_mhz': CHANNEL_BW_MHZ,
  }
  api = Api()
  try:
    d = api.demod()
    record['locked'] = bool(d.get('locked'))
    if not record['locked']:
      record['note'] = 'not locked: no cell signal, no measurement'
      return record, None, None
    mer = d.get('mer')
    record.update({
      'pci': d.get('n_id_cell'),
      'snr_db': d.get('snr'),
      'mer_db': mer,
      'evm_pct': None if mer is None else round(100 * 10 ** (-mer / 20), 2),
      'rsrp': d.get('rsrp'),
      'freq_shift_hz': None if d.get('freq_shift') is None else round(d['freq_shift']),
    })
    iq, rate = api.dump_iq()
    record.update({
      'sample_rate_mhz': rate,
      'measurement_bandwidth_mhz': MEASUREMENT_BW_MHZ,
      'rx_rms_dbfs': rx_rms_dbfs(iq),
      'aclr_db': aclr(iq, rate),
      'aclr_note': ACLR_NOTE,
    })
    return record, api.plot('qam'), api.plot('spectrum')
  finally:
    api.close()


def read_history():
  """read_history returns the measurements of the last REPORT_HISTORY_H
  hours: from the log, and from the last rotated log (logrotate keeps it
  uncompressed for one day)."""
  rotated = sorted(f for f in glob.glob(os.path.join(
    LOG_BACKUP_DIR, os.path.basename(LOG_FILE) + '-*')) if not f.endswith('.xz'))
  history = []
  for path in rotated[-1:] + [LOG_FILE]:
    if not os.path.exists(path):
      continue
    with open(path) as f:
      for line in f:
        try:
          history.append(json.loads(line))
        except ValueError:
          pass
  limit = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=REPORT_HISTORY_H)
  return [h for h in history
          if datetime.datetime.fromisoformat(h['time']) >= limit]


# ---- report ----

def ticks(lo, hi, n=5):
  if hi <= lo:
    hi = lo + 1
  step = 10 ** math.floor(math.log10((hi - lo) / n))
  for m in (1, 2, 5, 10):
    if (hi - lo) / (step * m) <= n:
      step *= m
      break
  t = math.ceil(lo / step) * step
  result = []
  while t <= hi + step / 1e6:
    result.append(round(t, 10))
    t += step
  return result


def svg_chart(series, xlabel, ylabel, xrange_=None, yrange=None, bands=(),
              width=720, height=260, points=False):
  """svg_chart returns an SVG line chart. series is a list of
  (label, colour, xs, ys); a None y is a gap. bands is a list of
  (x0, x1, colour) drawn behind the lines."""
  ml, mr, mt, mb = 55, 15, 10, 45
  xs = [x for _, _, sx, sy in series for x, y in zip(sx, sy) if y is not None]
  ys = [y for _, _, sx, sy in series for y in sy if y is not None]
  if not xs:
    return '<p>No data.</p>'
  x0, x1 = xrange_ or (min(xs), max(xs))
  y0, y1 = yrange or (min(ys), max(ys))
  if y1 - y0 < 1:
    y0, y1 = y0 - 0.5, y1 + 0.5
  pad = (y1 - y0) * 0.08
  y0, y1 = y0 - pad, y1 + pad
  if x1 <= x0:
    x1 = x0 + 1
  pw, ph = width - ml - mr, height - mt - mb
  X = lambda x: ml + (x - x0) / (x1 - x0) * pw
  Y = lambda y: mt + (y1 - y) / (y1 - y0) * ph
  o = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" '
       'width="100%%" style="max-width:%dpx">' % (width, height, width)]
  for b0, b1, colour in bands:
    b0, b1 = max(b0, x0), min(b1, x1)
    if b1 > b0:
      o.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="%s" '
               'opacity="0.15"/>' % (X(b0), mt, X(b1) - X(b0), ph, colour))
  for t in ticks(y0, y1):
    o.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" class="grid"/>'
             '<text x="%d" y="%.1f" class="tick" text-anchor="end">%g</text>'
             % (ml, ml + pw, Y(t), Y(t), ml - 6, Y(t) + 4, t))
  for t in ticks(x0, x1, 8):
    o.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" class="grid"/>'
             '<text x="%.1f" y="%d" class="tick" text-anchor="middle">%g</text>'
             % (X(t), X(t), mt, mt + ph, X(t), mt + ph + 16, t))
  o.append('<rect x="%d" y="%d" width="%d" height="%d" class="frame"/>' % (ml, mt, pw, ph))
  for label, colour, sx, sy in series:
    path, pen = [], 'M'
    for x, y in zip(sx, sy):
      if y is None:
        pen = 'M'
        continue
      path.append('%s%.1f,%.1f' % (pen, X(x), Y(y)))
      pen = 'L'
      if points:
        o.append('<circle cx="%.1f" cy="%.1f" r="2.5" fill="%s"/>' % (X(x), Y(y), colour))
    o.append('<path d="%s" fill="none" stroke="%s" stroke-width="1.5"/>' % (' '.join(path), colour))
  o.append('<text x="%.1f" y="%d" class="label" text-anchor="middle">%s</text>'
           % (ml + pw / 2, height - 6, html.escape(xlabel)))
  o.append('<text transform="translate(14,%.1f) rotate(-90)" class="label" '
           'text-anchor="middle">%s</text>' % (mt + ph / 2, html.escape(ylabel)))
  lx = ml + 10
  for label, colour, _, _ in series:
    o.append('<rect x="%d" y="%d" width="12" height="3" fill="%s"/>'
             '<text x="%d" y="%d" class="tick">%s</text>'
             % (lx, mt + 8, colour, lx + 16, mt + 12, html.escape(label)))
    lx += 30 + 7 * len(label)
  o.append('</svg>')
  return ''.join(o)


def svg_constellation(qam, size=360):
  i, q = np.array(qam[0::2]), np.array(qam[1::2])
  r = max(1e-9, float(np.max(np.abs(np.concatenate([i, q])))) * 1.08)
  S = lambda v: (v / r + 1) / 2 * size
  o = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" '
       'height="%d"><rect width="%d" height="%d" class="frame"/>'
       '<line x1="%g" x2="%g" y1="0" y2="%d" class="grid"/>'
       '<line y1="%g" y2="%g" x1="0" x2="%d" class="grid"/>'
       % (size, size, size, size, size, size, size / 2, size / 2, size,
          size / 2, size / 2, size)]
  step = max(1, len(i) // 3000)
  for x, y in zip(i[::step], q[::step]):
    o.append('<circle cx="%.1f" cy="%.1f" r="1" class="pt"/>' % (S(x), size - S(y)))
  o.append('</svg>')
  return ''.join(o)


def fmt(v, unit=''):
  return 'n/a' if v is None else '%s%s' % (v, unit)


def write_report(record, qam, spectrum, history, path):
  locked = [h for h in history if h.get('locked')]
  rows = [
    ('Cell type / frequency', '%s / %s MHz' % (record['cell_type'], record['frequency_mhz'])),
    ('PCI', fmt(record.get('pci'))),
    ('SNR', fmt(record.get('snr_db'), ' dB')),
    ('MER', fmt(record.get('mer_db'), ' dB')),
    ('EVM rms (from MER)', fmt(record.get('evm_pct'), ' %')),
    ('RSRP / frequency offset', '%s / %s Hz' % (fmt(record.get('rsrp')), fmt(record.get('freq_shift_hz')))),
    ('ACLR ' + ' / '.join(ACLR_KEYS),
     ' / '.join(fmt((record.get('aclr_db') or {}).get(k), ' dB') for k in ACLR_KEYS)),
    ('RX level / sample rate', '%s dBFS / %s MS/s' % (fmt(record.get('rx_rms_dbfs')), fmt(record.get('sample_rate_mhz')))),
    ('Measurements in the last %d h' % REPORT_HISTORY_H,
     '%d, %d locked' % (len(history), len(locked))),
  ]
  table = ''.join('<tr><th>%s</th><td>%s</td></tr>' % (html.escape(a), html.escape(b))
                  for a, b in rows)
  # history: hours before the report, gaps for the measurements without lock
  t_end = datetime.datetime.fromisoformat(record['time'])
  hx = [(datetime.datetime.fromisoformat(h['time']) - t_end).total_seconds() / 3600
        for h in history]
  def hy(key, sub=None):
    out = []
    for h in history:
      v = h.get(key)
      if sub is not None:
        v = (v or {}).get(sub)
      out.append(v if h.get('locked') else None)
    return out
  history_svg = svg_chart(
    [('SNR', '#1f77b4', hx, hy('snr_db')), ('MER', '#ff7f0e', hx, hy('mer_db'))],
    'hours before the report', 'dB', points=True)
  aclr_svg = svg_chart(
    [(k, c, hx, hy('aclr_db', k)) for k, c in zip(
      ACLR_KEYS, ('#d62728', '#ff7f0e', '#2ca02c', '#9467bd'))],
    'hours before the report', 'ACLR (dB)', points=True)
  spectrum_svg = '<p>No spectrum.</p>'
  if spectrum and record.get('sample_rate_mhz'):
    fs, n = record['sample_rate_mhz'], len(spectrum)
    f = [(k - n / 2 + 0.5) * fs / n for k in range(n)]
    bands = [(k * CHANNEL_BW_MHZ - MEASUREMENT_BW_MHZ / 2,
              k * CHANNEL_BW_MHZ + MEASUREMENT_BW_MHZ / 2, c)
             for k, c in ((0, '#2ca02c'), (-1, '#ff7f0e'), (1, '#ff7f0e'),
                          (-2, '#d62728'), (2, '#d62728'))]
    spectrum_svg = svg_chart([('spectrum', '#1f77b4', f, spectrum)],
                             'offset from the carrier (MHz)', 'dB', bands=bands)
  qam_svg = svg_constellation(qam) if qam else '<p>No constellation.</p>'
  doc = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
body {{ font-family: sans-serif; margin: 2em auto; max-width: 780px; color: #222; }}
h1 {{ font-size: 1.4em; }} h2 {{ font-size: 1.1em; margin-top: 2em; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border: 1px solid #ccc; padding: 4px 8px; text-align: left; font-size: 0.9em; }}
th {{ background: #f2f2f2; width: 45%; }}
.note {{ font-size: 0.85em; color: #555; }}
.grid {{ stroke: #ddd; stroke-width: 1; }} .frame {{ fill: none; stroke: #888; }}
.tick {{ font-size: 11px; fill: #444; }} .label {{ font-size: 12px; fill: #222; }}
.pt {{ fill: #1f77b4; opacity: 0.5; }}
</style></head><body>
<h1>{title}</h1>
<p>Measured {time} (UTC) by lteview through the view software type.</p>
<table>{table}</table>
<p class="note">EVM is computed from MER: EVM = 100 &times; 10^(&minus;MER/20).
{aclr_note}. Use a calibrated signal analyzer to check conformance.
Measurements without lock (no cell signal) are not plotted.</p>
<h2>PDSCH constellation</h2>{qam}
<h2>Received spectrum (lteview, no window), carrier and adjacent channels</h2>{spectrum}
<h2>SNR and MER, last {h} h</h2>{history}
<h2>ACLR indication, last {h} h</h2>{aclr}
</body></html>
'''.format(title=html.escape(TITLE), time=html.escape(record['time']),
           table=table, aclr_note=html.escape(ACLR_NOTE), qam=qam_svg,
           spectrum=spectrum_svg, history=history_svg, aclr=aclr_svg,
           h=REPORT_HISTORY_H)
  tmp = path + '.tmp'
  with open(tmp, 'w') as f:
    f.write(doc)
  os.rename(tmp, path)


def run_once():
  try:
    record, qam, spectrum = measure()
  except Exception as e:
    record, qam, spectrum = {'time': now(), 'locked': False, 'error': str(e)}, None, None
  with open(LOG_FILE, 'a') as f:
    f.write(json.dumps(record) + '\n')
  if record.get('locked'):
    write_report(record, qam, spectrum, read_history(), REPORT_FILE)
  return record


def main():
  parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
  parser.add_argument('--config', required=True, metavar='FILE',
                      help='configuration written by the instance')
  parser.add_argument('--loop', type=float, metavar='PERIOD',
                      help='measure every PERIOD seconds')
  parser.add_argument('--iq', metavar='FILE', help='ACLR of an IQ file')
  parser.add_argument('--rate', type=float, metavar='MHZ',
                      help='sample rate of the IQ file in MS/s')
  parser.add_argument('--render-report', metavar='FILE',
                      help='write the report from a JSON file')
  args = parser.parse_args()
  load_config(args.config)

  if args.iq:
    if not args.rate:
      parser.error('--iq needs --rate')
    x = np.fromfile(args.iq, dtype='<f4')
    iq = x[0::2] + 1j * x[1::2]
    print(json.dumps({
      'sample_rate_mhz': args.rate, 'samples': len(iq),
      'measurement_bandwidth_mhz': MEASUREMENT_BW_MHZ,
      'rx_rms_dbfs': rx_rms_dbfs(iq), 'aclr_db': aclr(iq, args.rate),
      'aclr_note': ACLR_NOTE}))
    return

  if args.render_report:
    with open(args.render_report) as f:
      d = json.load(f)
    write_report(d['record'], d.get('qam'), d.get('spectrum'),
                 d.get('history', []), REPORT_FILE)
    print(REPORT_FILE)
    return

  if not args.loop:
    print(json.dumps(run_once()))
    return

  while True:
    run_once()
    time.sleep(args.loop)


if __name__ == '__main__':
  main()
