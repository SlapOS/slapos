"""test_simpleran_rf measures the radio of two simpleran nodes in both
directions, and writes a report.

Each side (A and B) has two instances of software/simpleran/software-ors.cfg
on the computer of the side:

- the enb: the enb-gnb software type. The parameters of the instance give the
  cell (cell1) and the SDR (rf-info), thus the enb needs no shared instance.
- the view: the view software type.

- downlink of A: the enb of A sends the PDSCH test signal of the cell
  (test_mode), the view of B (lteview) measures it.
- uplink of A: the enb of B sends the test signal on the uplink frequency of
  A, the view of A measures it. For a TDD cell, this is the same cell. For an
  FDD cell, set uplink_cell: a cell with its downlink frequency on the uplink
  frequency of the cell. Without uplink_cell, the uplink test is skipped.

The enb and the view of a side use the same SDR. Thus the test stops the view
of the transmitting side and the enb of the receiving side first.

The view publishes the parameters that it measures. The test reads the
measurement records (view-measure.json.log) and the view report through the
monitor of the view. A direction passes if the view locks on the cell, and
the SNR and the EVM are in the limits of CONFIG. The other values go into the
report only.

The report (JSON and HTML) and a copy of the view reports go into the
directory of SLAPOS_E2E_TEST_LOG_FILE. The instances stay, in the stopped
state, for the next run.

CONFIG gives the parameters. The parameter_list of the test in the
end-to-end-testing instance replaces keys of CONFIG: the instance writes it to
the file of SLAPOS_E2E_TEST_PARAMETER_FILE. A value is a string: the test
reads it as JSON, for example "sides" or "cells".
"""

import datetime
import html
import json
import os
import re
import statistics
import time
import urllib.parse
import warnings

import requests
import slapos.testing.e2e as e2e


CONFIG = {
  # software release of the enb and of the view
  'software_url': '/opt/slapos-view/software/simpleran/software-ors.cfg',
  'instance_prefix': 'e2e-simpleran-rf',
  # the enb and the view of a side use the SDR of ru.sdr_dev_list and of
  # view.sdr_dev. On simbox006, a cable connects the SDR100 boards sdr0 and
  # sdr4.
  'sides': {
    'A': {
      'computer_guid': 'COMP-20261211.021-5408CB',
      'enb': {'com_ws_port': 9201},
      'ru': {'sdr_dev_list': [0], 'tx_gain': 60, 'rx_gain': 20},
      'view': {'sdr_dev': 0, 'sdr100': True, 'sample_rate': 30.72, 'rx_gain': 45, 'com_ws_port': 9208},
    },
    'B': {
      'computer_guid': 'COMP-20261211.021-5408CB',
      'enb': {'com_ws_port': 9211},
      'ru': {'sdr_dev_list': [4], 'tx_gain': 60, 'rx_gain': 20},
      'view': {'sdr_dev': 4, 'sdr100': True, 'sample_rate': 30.72, 'rx_gain': 45, 'com_ws_port': 9218},
    },
  },
  # parameters of the cells, in the format of the cells of the enb software
  # type of software.cfg. ors_cell translates them to cell1 of the enb.
  'cells': [
    {
      'name': 'nr_n78_tdd',
      'cell': {'cell_type': 'nr', 'rf_mode': 'tdd', 'nr_band': 78,
               'dl_nr_arfcn': 632628, 'bandwidth': 20,
               'subcarrier_spacing': 30, 'pci': 1, 'cell_id': '0x01'},
    },
    {
      'name': 'lte_b38_tdd',
      'cell': {'cell_type': 'lte', 'rf_mode': 'tdd', 'dl_earfcn': 38050,
               'bandwidth': 10, 'pci': 1, 'cell_id': '0x01',
               'tac': '0x0001'},
    },
  ],
  # the view measures every measure_period seconds. A direction is measured
  # when the view has n_records locked records.
  'measure_period': 60,
  'n_records': 3,
  'timeout_publish_min': 40,
  'timeout_measure_min': 20,
  'timeout_report_min': 5,
  'min_snr_db': 20,
  # EVM limits of 3GPP TS 36.104 and TS 38.104 for the modulation of the test
  # mode: 64QAM for LTE (MCS 25, as E-TM3.1), 256QAM for NR (MCS 28)
  'max_evm_pct': {'lte': 8.0, 'nr': 3.5},
}

ENV_PARAMETER_FILE = 'SLAPOS_E2E_TEST_PARAMETER_FILE'

# kind of instance: (suffix of the instance name, software type)
KINDS = {
  'enb': ('ors-enb', 'enb-gnb'),
  'view': ('view', 'view'),
}

# the enb publishes the view parameters of cell1 with this name
ORS_CELL = 'CELL0'

# the enb publishes this text in place of the SSB NR ARFCN of a cell until
# lteenb runs
SSB_PLACEHOLDER = '__SSB_NR_ARFCN__'

DIRECTIONS = {
  # direction: (transmitting side, receiving side, cell key)
  'downlink': ('A', 'B', 'cell'),
  'uplink': ('B', 'A', 'uplink_cell'),
}

# the values of a record that go into the report, with their title and unit
VALUES = [
  ('pci', 'PCI', ''),
  ('snr_db', 'SNR', 'dB'),
  ('mer_db', 'MER', 'dB'),
  ('evm_pct', 'EVM', '%'),
  ('rsrp', 'RSRP', 'dBm'),
  ('rx_rms_dbfs', 'RX level', 'dBFS'),
  ('freq_shift_hz', 'Frequency offset', 'Hz'),
]
ACLR_KEYS = ['-2BW', '-1BW', '+1BW', '+2BW']


def load_config():
  """load_config returns CONFIG, with the parameters of the file of
  ENV_PARAMETER_FILE. A parameter value that is not JSON stays a string."""
  config = dict(CONFIG)
  path = os.environ.get(ENV_PARAMETER_FILE)
  if path and os.path.exists(path):
    with open(path) as f:
      for key, value in json.load(f).items():
        try:
          config[key] = json.loads(value) if isinstance(value, str) else value
        except ValueError:
          config[key] = value
  return config


def now_utc():
  return datetime.datetime.now(datetime.timezone.utc)


def redact(url):
  """redact removes the user and the password from url, for the log."""
  u = urllib.parse.urlsplit(url)
  return urllib.parse.urlunsplit(u._replace(netloc=u.netloc.rsplit('@', 1)[-1]))


def redact_text(text):
  """redact_text removes the user and the password from the URLs in text,
  for the log."""
  return re.sub(r'//[^/@\s]*@', '//', text)


def sibling_url(url, filename):
  """sibling_url returns the URL of filename in the directory of url."""
  u = urllib.parse.urlsplit(url)
  return urllib.parse.urlunsplit(
    u._replace(path=u.path.rsplit('/', 1)[0] + '/' + filename))


def parse_records(text):
  """parse_records returns the records of a view-measure JSON log."""
  records = []
  for line in text.splitlines():
    try:
      records.append(json.loads(line))
    except ValueError:
      pass
  return records


def select_records(records, since, frequency_mhz):
  """select_records returns the records written after since, for the cell
  at frequency_mhz. The records without frequency are errors of the view."""
  return [r for r in records
          if datetime.datetime.fromisoformat(r['time']) >= since
          and r.get('frequency_mhz') in (None, frequency_mhz)]


def summarize(records, n_records):
  """summarize returns the median of each value of the last n_records locked
  records, and the number of records."""
  locked = [r for r in records if r.get('locked')][-n_records:]
  summary = {
    'locked': len(locked) >= n_records,
    'n_records': len(records),
    'n_locked': len([r for r in records if r.get('locked')]),
  }
  errors = [r['error'] for r in records if r.get('error')]
  if errors:
    summary['last_error'] = errors[-1]
  if not locked:
    return summary
  for key, _, _ in VALUES:
    values = [r[key] for r in locked if r.get(key) is not None]
    if values:
      summary[key] = round(statistics.median(values), 2)
  aclr = {}
  for key in ACLR_KEYS:
    values = [r['aclr_db'][key] for r in locked
              if (r.get('aclr_db') or {}).get(key) is not None]
    if values:
      aclr[key] = round(statistics.median(values), 1)
  summary['aclr_db'] = aclr
  return summary


def evaluate(summary, cell_type, config):
  """evaluate returns the list of checks of a summary as (name, limit, ok),
  and whether all the checks pass."""
  checks = [('lock', '%d locked records' % config['n_records'],
             summary['locked'])]
  if summary['locked']:
    snr = summary.get('snr_db')
    checks.append(('SNR', '>= %s dB' % config['min_snr_db'],
                   snr is not None and snr >= config['min_snr_db']))
    max_evm = config['max_evm_pct'][cell_type]
    evm = summary.get('evm_pct')
    checks.append(('EVM', '<= %s %%' % max_evm,
                   evm is not None and evm <= max_evm))
  return checks, all(ok for _, _, ok in checks)


def same_cell(published, cell):
  """same_cell returns whether the view parameters that the enb publishes
  are for cell."""
  return all(published.get(k) == cell[k]
             for k in ('dl_earfcn', 'nr_band', 'dl_nr_arfcn', 'bandwidth')
             if k in cell)


def view_state(connection_dict):
  """view_state returns the published values of the view that change with
  the cell."""
  return json.dumps([connection_dict.get(k) for k in (
    'cell-type', 'frequency-mhz', 'prb-range', 'ssb-nr-arfcn')])


def as_json(value):
  if isinstance(value, str):
    return json.loads(value)
  return value


def ors_rf_info(sdr_dev):
  """ors_rf_info returns the rf-info parameter of the enb for the SDR
  sdr_dev. rf-info replaces the detection of the SDR boards by the enb.

  The boards show as model SDR100. Model SDR100 selects the unpatched
  Amarisoft build, which supports the SDR100 boards, and keeps the default
  RX antenna of the SDR100. Band SDR100 selects the TX power table of the
  SDR100: TX power = tx_gain - 80 dBm. Channel 1 has the
  same SDR as channel 0: cell2 stays disabled, and the enb does not probe the
  board of channel 1."""
  board = {'serial': 'B0', 'version': '4.2', 'band': 'SDR100', 'tdd': 'TDD',
           'model': 'SDR100', 'sdr_dev': sdr_dev}
  return json.dumps({'sdr_map': {'0': board, '1': board}, 'flavour': 'ORS'})


def ors_cell(cell, ru):
  """ors_cell returns the cell1 parameter of the enb for cell, in test mode,
  with the gains of ru."""
  lte = cell['cell_type'] == 'lte'
  c = {
    'enable_cell': 'Enable eNB' if lte else 'Enable gNB',
    'test_mode': {'enabled': True},
    'tx_gain': ru['tx_gain'],
    'rx_gain': ru['rx_gain'],
    ('bandwidth' if lte else 'nr_bandwidth'): '%s MHz' % cell['bandwidth'],
  }
  for k in ('pci', 'cell_id', 'tac', 'dl_earfcn', 'dl_nr_arfcn', 'nr_band',
            'ssb_nr_arfcn', 'ssb_pos_bitmap', 'tdd_ul_dl_config'):
    if k in cell:
      c[k] = cell[k]
  return c


# ---- report ----

STYLE = """
:root { --bg: #ffffff; --fg: #1f2328; --muted: #59636e; --line: #d1d9e0;
  --head: #f6f8fa; --pass: #1a7f37; --fail: #cf222e; --skip: #9a6700; }
@media (prefers-color-scheme: dark) { :root { --bg: #0d1117; --fg: #e6edf3;
  --muted: #9198a1; --line: #3d444d; --head: #151b23; --pass: #3fb950;
  --fail: #f85149; --skip: #d29922; } }
body { background: var(--bg); color: var(--fg); margin: 0 auto;
  padding: 16px; max-width: 1200px;
  font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
h1 { font-size: 22px; margin: 0 0 4px; } h2 { font-size: 17px; margin: 28px 0 8px; }
.muted { color: var(--muted); }
.wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { border-bottom: 1px solid var(--line); padding: 6px 8px; text-align: left;
  white-space: nowrap; }
th { background: var(--head); font-weight: 600; }
td.num { text-align: right; }
.pass { color: var(--pass); font-weight: 600; }
.fail { color: var(--fail); font-weight: 600; }
.skip { color: var(--skip); font-weight: 600; }
a { color: inherit; }
"""


def fmt(value, unit=''):
  if value is None:
    return '-'
  return ('%s %s' % (value, unit)).strip()


def render_report(report):
  """render_report returns the HTML document of the report."""
  e = html.escape
  verdict_class = {'PASS': 'pass', 'FAIL': 'fail', 'SKIP': 'skip'}

  rows = []
  for r in report['results']:
    s = r.get('summary', {})
    cells = [
      e(r['cell']), e(r['direction']), e('%s → %s' % (r['tx'], r['rx'])),
      '<td class="num">%s</td>' % e(fmt(r.get('frequency_mhz'), 'MHz')),
      '<span class="%s">%s</span>' % (verdict_class[r['verdict']],
                                      r['verdict']),
      '-' if r['verdict'] == 'SKIP' else 'yes' if s.get('locked') else 'no',
    ]
    cells += ['<td class="num">%s</td>' % e(fmt(s.get(k), u))
              for k, _, u in VALUES]
    aclr = s.get('aclr_db') or {}
    cells.append(e(' / '.join(fmt(aclr.get(k)) for k in ACLR_KEYS)))
    link = r.get('view_report')
    cells.append('<a href="%s">view report</a>' % e(link) if link else '-')
    rows.append('<tr>%s</tr>' % ''.join(
      c if c.startswith('<td') else '<td>%s</td>' % c for c in cells))

  checks = []
  for r in report['results']:
    if r['verdict'] == 'SKIP':
      checks.append('<tr><td>%s</td><td>%s</td><td colspan="3" class="skip">'
                    'skipped: %s</td></tr>' % (
                      e(r['cell']), e(r['direction']), e(r['reason'])))
      continue
    for name, limit, ok in r['checks']:
      checks.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
                    '<td class="%s">%s</td></tr>' % (
                      e(r['cell']), e(r['direction']), e(name), e(limit),
                      'pass' if ok else 'fail', 'pass' if ok else 'fail'))
    if r.get('summary', {}).get('last_error'):
      checks.append('<tr><td>%s</td><td>%s</td><td colspan="3" class="muted">'
                    'last view error: %s</td></tr>' % (
                      e(r['cell']), e(r['direction']),
                      e(r['summary']['last_error'])))

  setup = []
  for name, side in sorted(report['sides'].items()):
    setup.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
                 '<td>%s</td><td>%s</td></tr>' % (
                   e(name), e(side['computer_guid']),
                   e(str(side['ru'].get('sdr_dev_list'))),
                   e(fmt(side['ru'].get('tx_gain'))),
                   e(str(side['view'].get('sdr_dev'))),
                   e(fmt(side['view'].get('rx_gain')))))
  cells = []
  for c in report['cells']:
    cells.append('<tr><td>%s</td><td><code>%s</code></td><td><code>%s</code>'
                 '</td></tr>' % (
                   e(c['name']), e(json.dumps(c['cell'], sort_keys=True)),
                   e(json.dumps(c.get('uplink_cell'), sort_keys=True))
                   if c.get('uplink_cell') else 'same cell (TDD)'
                   if c['cell'].get('rf_mode') == 'tdd' else '-'))

  n = {v: len([r for r in report['results'] if r['verdict'] == v])
       for v in ('PASS', 'FAIL', 'SKIP')}
  value_heads = ''.join('<th>%s</th>' % e(t) for _, t, _ in VALUES)
  return """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SimpleRAN RF test</title><style>{style}</style></head><body>
<h1>SimpleRAN RF test</h1>
<p class="muted">{start} to {end} (UTC). {sr} (enb-gnb and view).
Amarisoft {amarisoft}.</p>
<p><span class="pass">{n_pass} pass</span>, <span class="fail">{n_fail}
fail</span>, <span class="skip">{n_skip} skipped</span>.</p>

<h2>Results</h2>
<p class="muted">Downlink: the enb of A transmits, the view of B measures.
Uplink: the enb of B transmits on the uplink frequency of A, the view of A
measures. Values are the median of the last {n_records} locked records.</p>
<div class="wrap"><table>
<tr><th>Cell</th><th>Direction</th><th>Path</th><th>Frequency</th><th>Verdict</th>
<th>Lock</th>
{value_heads}<th>ACLR −2/−1/+1/+2 BW (dB)</th><th>Details</th></tr>
{rows}
</table></div>
<p class="muted">ACLR is an indication only: it includes the impairments of the
receiver of the view. Frequency offset, RSRP, RX level and ACLR do not change
the verdict.</p>

<h2>Checks</h2>
<div class="wrap"><table>
<tr><th>Cell</th><th>Direction</th><th>Check</th><th>Limit</th><th>Result</th></tr>
{checks}
</table></div>

<h2>Setup</h2>
<div class="wrap"><table>
<tr><th>Side</th><th>Computer</th><th>enb SDR</th><th>enb TX gain</th>
<th>view SDR</th><th>view RX gain</th></tr>
{setup}
</table></div>
<div class="wrap"><table>
<tr><th>Cell</th><th>Cell parameters</th><th>Uplink cell</th></tr>
{cells}
</table></div>
</body></html>
""".format(
    style=STYLE, start=e(report['start']), end=e(report.get('end', '-')),
    sr=e(report['software_url']),
    amarisoft=e(', '.join(sorted(set(report['amarisoft_version'])))
                or 'version not known'),
    n_pass=n['PASS'], n_fail=n['FAIL'], n_skip=n['SKIP'],
    n_records=report['n_records'], value_heads=value_heads,
    rows='\n'.join(rows), checks='\n'.join(checks),
    setup='\n'.join(setup), cells='\n'.join(cells))


# ---- test ----

class SimpleRANRFTest(e2e.EndToEndTestCase):

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    cls.config = load_config()
    cls.parameter_dict = {}
    start = now_utc()
    cls.report_dir = os.path.join(
      os.path.dirname(os.path.abspath(os.environ['SLAPOS_E2E_TEST_LOG_FILE'])),
      start.strftime('simpleran-rf-%Y%m%d-%H%M%S'))
    os.makedirs(cls.report_dir)
    cls.report = {
      'start': start.isoformat(timespec='seconds'),
      'software_url': cls.config['software_url'],
      'sides': cls.config['sides'],
      'cells': cls.config['cells'],
      'n_records': cls.config['n_records'],
      'amarisoft_version': [],
      'results': [],
    }
    cls.logger.info('simpleran RF test: report in %s', cls.report_dir)
    # a view that runs with the parameters of an earlier run writes records
    # that the test must not use
    for side in cls.config['sides']:
      cls.stop(side, 'view')

  @classmethod
  def tearDownClass(cls):
    for side in cls.config['sides']:
      for kind in KINDS:
        cls.stop(side, kind)
    cls.report['end'] = now_utc().isoformat(timespec='seconds')
    cls.write_report()
    # super().tearDownClass destroys the requested instances: keep them

  # ---- instances ----

  @classmethod
  def name(cls, side, kind):
    return '%s-%s-%s' % (cls.config['instance_prefix'], side, KINDS[kind][0])

  @classmethod
  def request_on(cls, side, kind, parameter_dict, state):
    """request_on requests the instance kind of side on the computer of
    side."""
    name = cls.name(side, kind)
    _, software_type = KINDS[kind]
    cls.parameter_dict[name] = parameter_dict
    cls.logger.info('request %s: %s', name, state)
    return cls._request(
      cls.config['software_url'], name,
      partition_parameter_kw={'_': json.dumps(parameter_dict)},
      software_type=software_type, state=state,
      filter_kw={'computer_guid': cls.config['sides'][side]['computer_guid']})

  @classmethod
  def stop(cls, side, kind):
    """stop requests the stopped state with the last parameters of the
    instance. It does nothing for an instance that does not exist."""
    name = cls.name(side, kind)
    parameter_dict = cls.parameter_dict.get(name)
    try:
      infos = cls.getInstanceInfos(name)
    except Exception:
      return
    if parameter_dict is None:
      parameter_dict = as_json(infos.parameter_dict.get('_', '{}'))
    try:
      cls.request_on(side, kind, parameter_dict, 'stopped')
    except Exception as e:
      cls.logger.error('stop %s: %s', name, e)

  @classmethod
  def wait_for(cls, what, function, timeout_min, interval=30):
    """wait_for returns the first true value of function. It raises
    TimeoutError after timeout_min minutes."""
    t0 = time.time()
    while True:
      try:
        value = function()
      except Exception as e:
        cls.logger.info('%s: %s', what, redact_text(str(e)))
        value = None
      if value:
        return value
      cls.logger.info('waiting: %s', what)
      cls.checkTimeoutAndSleep(t0, timeout_min, 'timeout: ' + what, interval)

  def start_enb(self, side, cell):
    """start_enb starts the enb of side with cell in test mode, and returns
    the view parameters that the enb publishes for the cell."""
    s = self.config['sides'][side]
    ru = s['ru']
    if len(ru['sdr_dev_list']) != 1:
      raise ValueError('side %s: the enb uses one SDR, sdr_dev_list %r' % (
        side, ru['sdr_dev_list']))
    parameter_dict = {
      'rf-info': ors_rf_info(ru['sdr_dev_list'][0]),
      'cell1': ors_cell(cell, ru),
      'nodeb': {'n_antenna_dl': 1, 'n_antenna_ul': 1},
      # the enb parameters of the side, for example com_ws_port
      'management': dict({'xlog_enabled': False,
                          'check_core_network': False}, **s['enb']),
    }
    self.request_on(side, 'enb', parameter_dict, 'started')
    name = self.name(side, 'enb')

    def published():
      p = self.getInstanceInfos(name).connection_dict.get(
        'TEST-MODE.view-parameters')
      p = as_json(p or '{}').get(ORS_CELL)
      if not p or SSB_PLACEHOLDER in json.dumps(p):
        return None
      return p if same_cell(p, cell) else None
    return self.wait_for('view parameters of %s' % name, published,
                         self.config['timeout_publish_min'])

  def start_view(self, side, view_parameters):
    """start_view starts the view of side with view_parameters, and returns
    its connection parameters and the time of the request."""
    name = self.name(side, 'view')
    try:
      before = self.getInstanceInfos(name)
      old_parameters = as_json(before.parameter_dict.get('_', '{}'))
      old_state = view_state(before.connection_dict)
    except Exception:
      old_parameters, old_state = None, None
    parameter_dict = dict(view_parameters,
                          measure_period=self.config['measure_period'],
                          name=name, **self.config['sides'][side]['view'])
    since = now_utc()
    self.request_on(side, 'view', parameter_dict, 'started')
    # the published values are for the new cell only once they change
    changed = old_parameters is not None and any(
      old_parameters.get(k) != v for k, v in view_parameters.items())

    def published():
      c = self.getInstanceInfos(name).connection_dict
      # the report URL has a host when the frontend of the monitor is ready
      if not urllib.parse.urlsplit(c.get('report-url') or '').hostname or \
          not c.get('frequency-mhz'):
        return None
      if changed and view_state(c) == old_state:
        return None
      return c
    return self.wait_for('connection parameters of %s' % name, published,
                         self.config['timeout_publish_min']), since

  # ---- measurement ----

  @staticmethod
  def http_get(url):
    with warnings.catch_warnings():
      warnings.simplefilter('ignore')
      r = requests.get(url, verify=False, timeout=60)
    r.raise_for_status()
    return r

  def read_records(self, connection_dict, since):
    url = sibling_url(connection_dict['report-url'], 'view-measure.json.log')
    return select_records(parse_records(self.http_get(url).text), since,
                          float(connection_dict['frequency-mhz']))

  def measure(self, name, direction):
    """measure runs one direction of a cell, adds the result to the report
    and returns it."""
    config = self.config
    tx, rx, key = DIRECTIONS[direction]
    item = next(c for c in config['cells'] if c['name'] == name)
    result = {'cell': name, 'direction': direction, 'tx': tx, 'rx': rx}
    cell = item.get(key)
    if cell is None and direction == 'uplink' and \
        item['cell'].get('rf_mode') == 'tdd':
      cell = item['cell']
    if cell is None:
      result.update(verdict='SKIP', reason='FDD cell without uplink_cell')
      self.add_result(result)
      return result

    # the enb and the view of a side use the same SDR
    self.stop(tx, 'view')
    self.stop(rx, 'enb')
    view_parameters = self.start_enb(tx, cell)
    connection_dict, since = self.start_view(rx, view_parameters)
    version = connection_dict.get('amarisoft-version')
    if version:
      self.report['amarisoft_version'].append(version)
    result['frequency_mhz'] = float(connection_dict['frequency-mhz'])
    self.logger.info('%s %s: %s -> %s at %s MHz, view report %s', name,
                     direction, tx, rx, result['frequency_mhz'],
                     redact(connection_dict['report-url']))

    records = []
    def readable():
      self.read_records(connection_dict, since)
      return True
    def measured():
      records[:] = self.read_records(connection_dict, since)
      return len([r for r in records if r.get('locked')]) >= \
        config['n_records']
    try:
      # the frontend of the view can answer 404 for some minutes after the
      # view starts: the measure time starts when the log is readable
      self.wait_for('measure log of %s' % self.name(rx, 'view'), readable,
                    config['timeout_publish_min'])
      self.wait_for('%d locked records of %s' % (config['n_records'],
                                                  self.name(rx, 'view')),
                    measured, config['timeout_measure_min'],
                    interval=config['measure_period'])
    except TimeoutError as e:
      self.logger.error('%s', e)

    summary = summarize(records, config['n_records'])
    checks, ok = evaluate(summary, cell['cell_type'], config)
    result.update(summary=summary, checks=checks,
                  verdict='PASS' if ok else 'FAIL',
                  records=[r for r in records if r.get('locked')][-config['n_records']:])
    if summary['locked']:
      filename = '%s-%s-view-report.html' % (name, direction)
      try:
        # the frontend of the view can answer 404 or 503 for some minutes
        content = self.wait_for(
          'view report of %s %s' % (name, direction),
          lambda: self.http_get(connection_dict['report-url']).content,
          config['timeout_report_min'])
        with open(os.path.join(self.report_dir, filename), 'wb') as f:
          f.write(content)
        result['view_report'] = filename
      except Exception as e:
        self.logger.error('view report of %s %s: %s', name, direction,
                          redact_text(str(e)))
    self.add_result(result)
    return result

  # ---- report ----

  @classmethod
  def add_result(cls, result):
    cls.report['results'].append(result)
    s = result.get('summary', {})
    line = '%s %s %s->%s: %s' % (result['cell'], result['direction'],
                                 result['tx'], result['rx'], result['verdict'])
    if s.get('locked'):
      line += ' SNR %s dB, MER %s dB, EVM %s %%, RSRP %s dBm' % (
        s.get('snr_db'), s.get('mer_db'), s.get('evm_pct'), s.get('rsrp'))
    elif result.get('reason'):
      line += ' (%s)' % result['reason']
    cls.logger.info(line)
    print(line)
    cls.write_report()

  @classmethod
  def write_report(cls):
    with open(os.path.join(cls.report_dir, 'report.json'), 'w') as f:
      json.dump(cls.report, f, indent=2)
    with open(os.path.join(cls.report_dir, 'report.html'), 'w') as f:
      f.write(render_report(cls.report))

  def check(self, name, direction):
    result = self.measure(name, direction)
    if result['verdict'] == 'SKIP':
      self.skipTest(result['reason'])
    failed = ['%s (%s)' % (n, limit) for n, limit, ok in result['checks']
              if not ok]
    self.assertFalse(failed, '%s %s: %s; summary %s' % (
      name, direction, ', '.join(failed), result['summary']))


# one test per direction and cell: test_downlink_<cell>, test_uplink_<cell>.
# unittest runs the tests in name order: all the cells of a direction run
# one after the other, and each view starts once for each direction.
def _add_tests():
  for item in load_config()['cells']:
    if not re.match(r'^\w+$', item['name']):
      raise ValueError('cell name %r: use letters, digits and _' % item['name'])
    for direction in DIRECTIONS:
      def test(self, name=item['name'], direction=direction):
        self.check(name, direction)
      test.__name__ = 'test_%s_%s' % (direction, item['name'])
      setattr(SimpleRANRFTest, test.__name__, test)
_add_tests()
