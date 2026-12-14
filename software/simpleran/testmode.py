# testmode.py gives the values of the PDSCH test mode of LTE and NR cells
# (enb software type, cell parameter test_mode).
#
# instance.cfg loads this module as testmode into the context of the
# instance templates. The templates use it only to fill values.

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


def enabled(cell):
  """enabled returns whether the test mode of the cell is enabled."""
  return bool(cell.get('test_mode', {}).get('enabled', False))


def nr_n_rb(bandwidth, subcarrier_spacing):
  return NR_N_RB[subcarrier_spacing][bandwidth]


def nr_dmrs_type_a_pos(bandwidth):
  """nr_dmrs_type_a_pos returns the PDSCH DMRS type A position of an NR
  cell. In test mode, the PDSCH starts at this symbol."""
  return 3 if bandwidth == 3 else 2
