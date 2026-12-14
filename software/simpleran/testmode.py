# testmode.py gives the values of the PDSCH test mode of LTE and NR cells
# (enb software type, cell parameter test_mode), and the parameters of the
# view software type, which measures the test signal with Amarisoft lteview.
#
# instance.cfg loads this module as testmode into the context of the
# instance templates. The templates use it only to fill values.

# number of RBs of an LTE carrier, by bandwidth (MHz)
LTE_N_RB_DL = {1.4: 6, 3: 15, 5: 25, 10: 50, 15: 75, 20: 100}

# number of RBs of an NR carrier, by subcarrier spacing (kHz) and bandwidth
# (MHz): 3GPP TS 38.101-1 Table 5.3.2-1, TS 38.101-2 Table 5.3.2-1
NR_N_RB = {
  15:  {5: 25, 10: 52, 15: 79, 20: 106, 25: 133, 30: 160, 35: 188, 40: 216,
        45: 242, 50: 270},
  30:  {5: 11, 10: 24, 15: 38, 20: 51, 25: 65, 30: 78, 35: 92, 40: 106,
        45: 119, 50: 133, 60: 162, 70: 189, 80: 217, 90: 245, 100: 273},
  60:  {10: 11, 15: 18, 20: 24, 25: 31, 30: 38, 35: 44, 40: 51, 45: 58,
        50: 65, 60: 79, 70: 93, 80: 107, 90: 121, 100: 135, 200: 264},
  120: {50: 32, 100: 66, 200: 132, 400: 264},
}

# defaults of the parameters of the view software type
VIEW_DEFAULTS = {
  'com_ws_port':        9008,
  'com_addr':           '127.0.1.2',
  'websocket_url_ipv6': False,
  'sdr_dev':            0,
  'rx_gain':            20,
  'rx_antenna':         '',
  'gps_sync':           False,
  'sample_rate':        0,
  'measure_period':     300,
  'n_antenna_rx':       1,
  'ssb_period':         20,
}


def enabled(cell):
  """enabled returns whether the test mode of the cell is enabled."""
  return bool(cell.get('test_mode', {}).get('enabled', False))


def lte_n_rb_dl(bandwidth):
  return LTE_N_RB_DL[bandwidth]


def nr_n_rb(bandwidth, subcarrier_spacing):
  return NR_N_RB[subcarrier_spacing][bandwidth]


def nr_dmrs_type_a_pos(bandwidth):
  """nr_dmrs_type_a_pos returns the PDSCH DMRS type A position of an NR
  cell. In test mode, the PDSCH starts at this symbol."""
  return 3 if bandwidth == 3 else 2


def nr_prb_range(n_rb):
  """nr_prb_range returns all the RBs of an NR carrier except the RBs with
  the DC subcarrier, as pairs of first RB and number of RBs."""
  dc = n_rb // 2
  if n_rb % 2:
    return [0, dc, dc + 1, n_rb - dc - 1]
  return [0, dc - 1, dc + 1, n_rb - dc - 1]


def lte_prb_range(n_rb, subframes='DDDDDDDDDD'):
  """lte_prb_range returns one entry per subframe: the first half of the RBs
  for a D subframe, and no RB for the other subframes and for subframe 5
  (SIB1), as the lteview example configuration for E-TM3.1."""
  r = [0, n_rb // 2]
  return [r if t == 'D' and i != 5 else [] for i, t in enumerate(subframes)]


def nr_tdd_slots(tdd_ul_dl_config, subcarrier_spacing):
  """nr_tdd_slots returns the types (D, S or U) of the slots of a 10 ms frame
  of an NR TDD cell. tdd_ul_dl_config is the cell parameter: a pattern
  string, or a dictionary with pattern1 and pattern2."""
  if isinstance(tdd_ul_dl_config, dict):
    pattern = ''
    for k in ('pattern1', 'pattern2'):
      q = tdd_ul_dl_config.get(k)
      if q:
        n = int(q['period'] * subcarrier_spacing / 15)
        pattern += ('D' * q['dl_slots']
                    + 'S' * (n - q['dl_slots'] - q['ul_slots'])
                    + 'U' * q['ul_slots'])
  else:
    pattern = tdd_ul_dl_config.split()[0]
  n_slot = 10 * subcarrier_spacing // 15
  return (pattern * n_slot)[:n_slot]


def view_parameters(cell):
  """view_parameters returns the request parameters of the view software
  type for a cell of the enb software type."""
  tdd = cell.get('rf_mode') == 'tdd'
  if cell['cell_type'] == 'nr':
    rbs = nr_prb_range(nr_n_rb(cell['bandwidth'], cell['subcarrier_spacing']))
    p = {
      'nr_band':            cell['nr_band'],
      'dl_nr_arfcn':        cell['dl_nr_arfcn'],
      'bandwidth':          cell['bandwidth'],
      'subcarrier_spacing': cell['subcarrier_spacing'],
      'ssb_pos_bitmap':     cell['ssb_pos_bitmap'],
      'ssb_period':         20,
      'dmrs_type_a_pos':    nr_dmrs_type_a_pos(cell['bandwidth']),
      'start_symb':         nr_dmrs_type_a_pos(cell['bandwidth']),
    }
    p['ssb_nr_arfcn'] = cell.get('ssb_nr_arfcn')
    if not p['ssb_nr_arfcn']:
      # the SSB that lteenb selects for the cell, as slaplte.jinja2
      from xlte import nrarfcn as xnrarfcn
      p['ssb_nr_arfcn'] = xnrarfcn.dl2ssb(cell['dl_nr_arfcn'], cell['nr_band'],
        cell['bandwidth'], cell['subcarrier_spacing'])[0]
    if tdd:
      slots = nr_tdd_slots(cell['tdd_ul_dl_config'], cell['subcarrier_spacing'])
      p['prb_range'] = [rbs if t == 'D' else [] for t in slots]
    else:
      p['prb_range'] = rbs
    return p
  if cell['cell_type'] == 'lte':
    p = {
      'dl_earfcn':  cell['dl_earfcn'],
      'bandwidth':  cell['bandwidth'],
    }
    subframes = 'DDDDDDDDDD'
    if tdd:
      # "[Configuration 2] DSUDDDSUDD (5ms, ...), S-slot=10DL:2GP:2UL, ..."
      token = cell['tdd_ul_dl_config'].split()
      p['uldl_config'] = int(token[1].rstrip(']'))
      p['sp_config'] = 7
      subframes = token[2]
    p['prb_range'] = lte_prb_range(lte_n_rb_dl(cell['bandwidth']), subframes)
    return p
  raise ValueError('cell_type %r: no view parameters' % cell['cell_type'])


def view_parameter_dict(icell_dict):
  """view_parameter_dict returns the view parameters of the cells in test
  mode, by cell reference."""
  out = {}
  for ref, icell in sorted(icell_dict.items()):
    cell = icell['_']
    if cell.get('cell_kind') == 'enb' and enabled(cell):
      out[ref] = view_parameters(cell)
  return out


def report_url(base_url, user, password):
  """report_url returns the URL of the view report through the monitor, with
  the monitor user and password in the URL, as monitor-setup-url."""
  try:
    from urllib.parse import quote, urlsplit, urlunsplit
  except ImportError: # BBB Python 2
    from urllib import quote
    from urlparse import urlsplit, urlunsplit
  u = urlsplit(base_url)
  netloc = '%s:%s@%s' % (quote(user, safe=''), quote(password, safe=''),
                         u.netloc)
  return urlunsplit((u.scheme, netloc,
                     u.path.rstrip('/') + '/private/log/view-report.html',
                     '', ''))


def view_config(parameter_dict, ipv6):
  """view_config returns the parameters of the view software type with their
  defaults, and the values that lteview and view-measure need.

  The defaults of the cell parameters are the defaults of the cell of the enb
  software type, so that the view finds the cell with the same band, ARFCN
  and bandwidth. dl_earfcn selects an LTE cell, nr_band and dl_nr_arfcn
  select an NR cell."""
  p = dict(VIEW_DEFAULTS)
  p.update(parameter_dict)
  if p['websocket_url_ipv6']:
    p['com_addr'] = ipv6
    p['com_url'] = '[%s]:%s' % (ipv6, p['com_ws_port'])
    p['com_unsecure'] = True
  else:
    p['com_url'] = '%s:%s' % (p['com_addr'], p['com_ws_port'])
    p['com_unsecure'] = False

  if 'dl_earfcn' in p:
    from xlte import earfcn
    band = earfcn.band(p['dl_earfcn'])[0]
    tdd = band.rf_mode == 'TDD'
    p['type'] = 'lte'
    p['freq'] = earfcn.frequency(p['dl_earfcn'])
    p['duplex_mode'] = band.rf_mode
    if tdd:
      p.setdefault('uldl_config', 2)
      p.setdefault('sp_config', 7)
    p.setdefault('p_a', 0)
    p.setdefault('p_b', 0)
    n_rb = lte_n_rb_dl(p['bandwidth'])
    if 'prb_range' not in p:
      if tdd:
        raise ValueError('Instantiation Error: prb_range must be set for a '
                         'TDD band (one entry per subframe)')
      p['prb_range'] = lte_prb_range(n_rb)
    # ACLR measurement bandwidth: the transmission bandwidth of the carrier
    p['measurement_bw'] = round(n_rb * 0.18, 6)
  elif 'nr_band' in p and 'dl_nr_arfcn' in p:
    import nrarfcn
    tdd = nrarfcn.get_duplex_mode(p['nr_band']).lower() == 'tdd'
    p['type'] = 'nr'
    p.setdefault('subcarrier_spacing', 30 if tdd else 15)
    p.setdefault('ssb_subcarrier_spacing', p['subcarrier_spacing'])
    p.setdefault('ssb_pos_bitmap', '10000000' if tdd else '1000')
    # TS 38.101-1 table 5.4.3.3-1: the SSB of 30 kHz uses the case C pattern
    # in the TDD bands. lteview uses the case B pattern if ssb_case_c is false.
    p.setdefault('ssb_case_c', tdd and p['ssb_subcarrier_spacing'] == 30)
    if 'ssb_nr_arfcn' not in p:
      # the SSB that lteenb selects for the cell, as slaplte.jinja2
      from xlte import nrarfcn as xnrarfcn
      p['ssb_nr_arfcn'] = xnrarfcn.dl2ssb(p['dl_nr_arfcn'], p['nr_band'],
                                          p['bandwidth'], p['subcarrier_spacing'])[0]
    p.setdefault('dmrs_type_a_pos', nr_dmrs_type_a_pos(p['bandwidth']))
    # in test mode, the enb software type starts the PDSCH at the DMRS type A
    # position
    p.setdefault('start_symb', p['dmrs_type_a_pos'])
    p['freq'] = nrarfcn.get_frequency(p['dl_nr_arfcn'])
    n_rb = nr_n_rb(p['bandwidth'], p['subcarrier_spacing'])
    if 'prb_range' not in p:
      if tdd:
        raise ValueError('Instantiation Error: prb_range must be set for a '
                         'TDD band (one entry per slot)')
      p['prb_range'] = nr_prb_range(n_rb)
    p['measurement_bw'] = round(n_rb * 12 * p['subcarrier_spacing'] / 1000., 6)
  else:
    raise ValueError('Instantiation Error: set dl_earfcn (LTE cell) or '
                     'nr_band and dl_nr_arfcn (NR cell)')
  return p
