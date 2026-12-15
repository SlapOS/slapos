import hashlib
import hmac
import json
import os
import time
import slapos.testing.e2e as e2e
from websocket import create_connection
from websocket import _exceptions

# End to end tests of Simpleran on a real ORS (ORS Classic or ORS Duo).
# No UE is connected to the ORS: each test requests a configuration, then
# checks with the Amarisoft websocket API that the parameters are applied and
# that the eNB / gNB and the core network run.
#
# Test parameters (parameter_list of the test in the e2e instance):
#   ors_name, computer_guid, software_url, enb_gnb_instance_name,
#   core_network_instance_name

CHECK_PROMISE      = True       # Disable to run tests faster
DEBUG              = False      # Sleep for 20 minutes after failure to give time to debug
RERUN_TEST         = 1797000000 # Increase to force test suite to run test again
ONLY_TESTS         = []         # Set test names to run only these tests while debugging

PLMN               = "99999"
TX_POWER_DBM       = -45        # The ORS antennas radiate: keep a low TX power
RX_GAIN            = 0          # dB, a strong signal near the ORS must not saturate RX
PARAMETER_TIMEOUT  = 15 * 60    # The ORS process their partitions with their own slapos node

# Number of resource blocks for a bandwidth (MHz)
LTE_N_RB = {3: 15, 5: 25, 10: 50, 15: 75, 20: 100}
# Number of resource blocks for a subcarrier spacing (mu) and a bandwidth (MHz)
NR_N_RB = {
    0: {5: 25, 10: 52, 15: 79, 20: 106},
    1: {10: 24, 15: 38, 20: 51, 40: 106},
}


class ORSHardwareTest(e2e.EndToEndTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with open(os.environ['SLAPOS_E2E_TEST_PARAMETER_FILE'], 'r') as f:
            parameter_dict = json.load(f)
        for key in parameter_dict:
            setattr(cls, key, parameter_dict[key])
        cls.logger.info(f"Setting up ORS hardware tests for {cls.ors_name}")

        cls.enb_ws = None
        cls.core_network_ws = None
        # The ORS Duo schema rejects a missing cell2 and the ORS Classic
        # schema rejects cell2: select from the software release before the
        # hardware is detected
        cls.is_duo = cls.software_url.endswith("software-ors-duo.cfg")

        # Request the instances on the ORS, the first request creates them
        cls.request_core_network(PLMN)
        cls.request_enb_gnb({"enable_cell": "Enable gNB", "nr_bandwidth": "20 MHz"})
        cls.detect_hardware()

    @classmethod
    def tearDownClass(cls):
        cls.close_websocket_connections()
        # Don't call super().tearDownClass as we don't want to destroy requested instances

    @classmethod
    def detect_hardware(cls):
        # HARDWARE.ors-version is "<flavour> <rf mode> <band> <power>", for
        # example "ORS Classic TDD B38 2x1W" or "ORS Duo TDD+FDD B39+B28 4x1W"
        t0 = time.time()
        while True:
            try:
                connection_params = cls.getInstanceInfos(cls.enb_gnb_instance_name).connection_dict
            except Exception as e:
                cls.logger.info(f"{cls.enb_gnb_instance_name} is not ready: {e!r}")
                connection_params = {}
            ors_version = connection_params.get('HARDWARE.ors-version', '')
            if ors_version and ors_version != 'No SDR hardware detected':
                break
            cls.checkTimeoutAndSleep(t0, PARAMETER_TIMEOUT / 60, f"{cls.ors_name}: hardware not detected", interval=10)
        tokens = ors_version.split(' ')
        rf_mode_list = tokens[-3].split('+')
        band_list = tokens[-2].split('+')
        cls.is_duo = cls.is_duo or len(band_list) > 1 or ors_version.startswith("ORS Duo")
        cls.rf_mode = [rf_mode_list[0], rf_mode_list[-1]]
        cls.band = [band_list[0], band_list[-1]]
        cls.logger.info(f"{cls.ors_name}: {ors_version}, duo={cls.is_duo}, rf_mode={cls.rf_mode}, band={cls.band}")

    # Requests

    @classmethod
    def request_service(cls, instance_name, software_type, parameters):
        kwargs = {
            "partition_parameter_kw": {"_": json.dumps(parameters)},
            "software_type"         : software_type,
            "filter_kw"             : {"computer_guid": cls.computer_guid},
            "state"                 : "started",
        }
        cls.logger.info(f"Request {instance_name}: {json.dumps(parameters)}")
        cls.request(cls.software_url, instance_name, **kwargs)

    @classmethod
    def request_core_network(cls, plmn):
        cls.request_service(cls.core_network_instance_name, "core-network", {
            "core_network_plmn": plmn,
            "network_name": "E2E Testing",
            "network_short_name": "E2E Testing",
        })

    @classmethod
    def request_enb_gnb(cls, cell1, cell2=None, nodeb=None, plmn=PLMN):
        parameters = {
            "cell1": dict(cell1),
            "nodeb": {
                "plmn_list": [{"plmn": plmn}],
                "plmn_list_5g": [{"plmn": plmn, "tac": "100"}],
            },
            "management": {
                "xlog_enabled": False,
                "xlog_forwarding_enabled": False,
            },
        }
        parameters["nodeb"].update(nodeb or {})
        # The ORS Classic schema has no cell2
        if cls.is_duo:
            parameters["cell2"] = dict(cell2 or {"enable_cell": "Disable eNB"})
        for cell in ("cell1", "cell2"):
            if parameters.get(cell, {}).get("enable_cell", "").startswith("Enable"):
                parameters[cell]["tx_power_dbm"] = TX_POWER_DBM
                parameters[cell]["rx_gain"] = RX_GAIN
        cls.request_service(cls.enb_gnb_instance_name, "enb-gnb", parameters)

    # Websocket

    @classmethod
    def setup_websocket_connection(cls, name, ws_host, ws_port, ws_pass):
        ws_url = f"wss://{ws_host}:{ws_port}"
        cls.logger.info(f"{name} Websocket URL: {ws_url}")
        ws = create_connection(ws_url, timeout=30)
        data = json.loads(ws.recv())
        res = hmac.new(
          "{}:{}:{}".format(data["type"], ws_pass, data["name"]).encode(),
          msg=data["challenge"].encode(),
          digestmod=hashlib.sha256
        ).hexdigest()
        ws.send(json.dumps({"message": "authenticate", "res": res}))
        ws.recv()
        cls.logger.info(f"{name} Websocket authentication established.")
        return ws

    @classmethod
    def setup_websocket_connections(cls):
        cls.close_websocket_connections()
        p = cls.getInstanceInfos(cls.enb_gnb_instance_name).connection_dict
        cls.enb_ws = cls.setup_websocket_connection("eNB / gNB",
            p["URL.websocket-hostname"], p["URL.websocket-port"], p["URL.websocket-password"])
        p = cls.getInstanceInfos(cls.core_network_instance_name).connection_dict
        cls.core_network_ws = cls.setup_websocket_connection("Core Network",
            p["URL.websocket-mme-hostname"], p["URL.websocket-mme-port"], p["URL.websocket-mme-password"])

    @classmethod
    def close_websocket_connections(cls):
        for name in ("enb_ws", "core_network_ws"):
            ws = getattr(cls, name, None)
            if ws is not None:
                try:
                    ws.close()
                except _exceptions.WebSocketConnectionClosedException:
                    pass
                setattr(cls, name, None)

    def enb_query(self, message):
        self.enb_ws.send(json.dumps({"message": message}))
        return json.loads(self.enb_ws.recv())

    def core_network_query(self, message):
        self.core_network_ws.send(json.dumps({"message": message}))
        return json.loads(self.core_network_ws.recv())

    # Checks

    def setUp(self):
        super().setUp()
        if ONLY_TESTS and self._testMethodName not in ONLY_TESTS:
            self.skipTest("Not in ONLY_TESTS")

    def tearDown(self):
        self.close_websocket_connections()
        super().tearDown()

    def fail_debug(self, msg):
        if DEBUG:
            self.logger.info(f"{msg}, sleeping 20 minutes...")
            time.sleep(1200)
        self.fail(msg)

    def wait_connection_parameters(self, instance_name, expected):
        # expected: {connection parameter: value or function returning True if the value matches}
        t0 = time.time()
        while True:
            connection_params = self.getInstanceInfos(instance_name).connection_dict
            error_list = [f"{k}: {v}" for k, v in connection_params.items() if '-ERROR.' in k and v]
            mismatch_list = []
            for key, value in expected.items():
                current = connection_params.get(key)
                ok = value(current) if callable(value) else current == value
                if not ok:
                    mismatch_list.append(f"{key}: {current!r} != {value!r}")
            if not mismatch_list and not error_list:
                self.logger.info(f"{instance_name}: connection parameters are updated")
                return connection_params
            if time.time() - t0 > PARAMETER_TIMEOUT:
                self.fail_debug(f"{instance_name}: connection parameters not updated in time: {mismatch_list} {error_list}")
            self.logger.info(f"{instance_name}: waiting for connection parameters: {mismatch_list} {error_list}")
            time.sleep(10)

    def wait_ready(self, enabled_cell_count, nr_list):
        if CHECK_PROMISE:
            self.logger.info("Waiting until instances are green")
            time.sleep(5 * 60)
            self.waitUntilGreen(self.enb_gnb_instance_name, timeout=10)
            self.waitUntilGreen(self.core_network_instance_name, timeout=10)
        else:
            time.sleep(60)

        # Wait until the eNB / gNB runs the cells and is connected to the core network
        last_error = None
        for i in range(30):
            try:
                self.setup_websocket_connections()
                config = self.enb_query("config_get")
                cell_count = len(config.get("cells", {})) + len(config.get("nr_cells", {}))
                if cell_count != enabled_cell_count:
                    raise Exception(f"{cell_count} cells run instead of {enabled_cell_count}")
                for nr in set(nr_list):
                    link = self.enb_query("ng" if nr else "s1")
                    link_list = link.get("ng_list" if nr else "s1_list", [])
                    if not any(l.get("state") == "setup_done" for l in link_list):
                        raise Exception(f"{'NG' if nr else 'S1'} setup not done: {link_list}")
                return
            except Exception as e:
                last_error = e
                self.logger.info(f"Not ready: {e!r}")
                self.close_websocket_connections()
                time.sleep(10)
        self.fail_debug(f"{self.ors_name}: service was not ready in time: {last_error!r}")

    def get_cell(self, config, nr, pci):
        cells = config.get("nr_cells" if nr else "cells", {})
        id_key = "n_id_nrcell" if nr else "n_id_cell"
        for cell in cells.values():
            if cell.get(id_key) == pci:
                return cell
        self.fail(f"No {'NR' if nr else 'LTE'} cell with PCI {pci} in {list(cells.values())}")

    def check_enb_cell(self, config, nr, pci, bandwidth, plmn=PLMN, tac=None):
        cell = self.get_cell(config, nr, pci)
        self.logger.info(f"Cell PCI {pci}: band={cell.get('band')} mode={cell.get('mode')} n_rb_dl={cell.get('n_rb_dl')}")
        if nr:
            self.assertEqual(cell["n_rb_dl"], NR_N_RB[cell["dl_mu"]][bandwidth], "Unexpected NR bandwidth")
            self.assertEqual(cell["ncgi"]["plmn"], plmn, "Unexpected NR PLMN")
            if tac is not None:
                self.assertEqual(cell["plmn_list"][0]["tac"], tac, "Unexpected NR TAC")
        else:
            self.assertEqual(cell["n_rb_dl"], LTE_N_RB[bandwidth], "Unexpected LTE bandwidth")
        return cell

    def check_tx_gain(self, config, connection_params):
        # The TX gain applied by lteenb matches the TX gain that simpleran
        # computes from tx_power_dbm, "X dB" or "X dB / Y dB" for 2 cells
        # lteenb rounds the gain to the step of the RF hardware (0.25 dB)
        published = sorted(set(float(g.strip().removesuffix(" dB"))
                               for g in connection_params["POWER.tx-gain"].split("/")))
        applied = sorted(set(float(c["gain"]) for c in config["tx_channels"]))
        self.logger.info(f"TX gain: published {published}, applied {applied}")
        self.assertEqual(len(published), len(applied), "TX gain is not applied")
        for p, a in zip(published, applied):
            self.assertLess(abs(p - a), 0.5, f"TX gain is not applied: {published} != {applied}")

    def check_rx_gain(self, config):
        # 1 dB is the lowest RX gain of the RF hardware
        applied = [float(c["gain"]) for c in config["rx_channels"]]
        self.logger.info(f"RX gain: applied {applied}")
        self.assertTrue(applied, "No RX channel")
        for a in applied:
            self.assertLessEqual(abs(a - RX_GAIN), 1, f"RX gain is not applied: {applied} != {RX_GAIN}")

    def check_core_link(self, nr, plmn=PLMN):
        link = self.enb_query("ng" if nr else "s1")
        link_list = link.get("ng_list" if nr else "s1_list", [])
        self.logger.info(f"{'NG' if nr else 'S1'}: {link_list}")
        self.assertTrue(any(l.get("state") == "setup_done" and plmn in l.get("plmn", [])
                            for l in link_list),
                        f"{'NG' if nr else 'S1'} setup not done with PLMN {plmn}: {link_list}")

    def check_running(self, enabled_cell_count):
        stats = self.enb_query("stats")
        self.assertEqual(len(stats.get("cells", {})), enabled_cell_count, f"Unexpected eNB / gNB stats: {stats}")
        config = self.core_network_query("config_get")
        self.assertEqual(config.get("type"), "MME", f"Unexpected core network answer: {config}")
        ue_get = self.core_network_query("ue_get")
        self.assertIn("ue_list", ue_get, f"Unexpected core network answer: {ue_get}")

    def run_config(self, cells, plmn=PLMN, nodeb=None, expected=None, tac=None):
        """cells: list of (nr, bandwidth, pci, extra cell parameters), one or two cells"""
        cell_params = []
        for nr, bandwidth, pci, extra in cells:
            p = {"enable_cell": "Enable gNB" if nr else "Enable eNB", "pci": pci}
            p["nr_bandwidth" if nr else "bandwidth"] = f"{bandwidth} MHz"
            p.update(extra)
            cell_params.append(p)
        self.logger.info(f"{self.ors_name}: checking {cell_params}")

        self.request_core_network(plmn)
        self.request_enb_gnb(cell_params[0], cell_params[1] if len(cell_params) > 1 else None,
                             nodeb=nodeb, plmn=plmn)

        def joined(values):
            return " / ".join(str(v) for v in values)
        enb_expected = {
            "ID.physical-cell-id": joined(c[2] for c in cells),
            "RADIO.bandwidth": joined(f"{float(c[1])} MHz" for c in cells),
            "POWER.tx-power": lambda v: bool(v) and all(
                p.startswith(f"{float(TX_POWER_DBM)} dBm") for p in v.split(" / ")),
            "POWER.rx-gain": joined(f"{RX_GAIN} dB" for c in cells),
        }
        enb_expected.update(expected or {})
        connection_params = self.wait_connection_parameters(self.enb_gnb_instance_name, enb_expected)
        self.wait_connection_parameters(self.core_network_instance_name, {"CORE.plmn": plmn})

        self.wait_ready(len(cells), [c[0] for c in cells])
        config = self.enb_query("config_get")
        for nr, bandwidth, pci, extra in cells:
            self.check_enb_cell(config, nr, pci, bandwidth, plmn=plmn, tac=tac)
        self.check_tx_gain(config, connection_params)
        self.check_rx_gain(config)
        for nr in set(c[0] for c in cells):
            self.check_core_link(nr, plmn=plmn)
        self.check_running(len(cells))

    # Tests

    def lte_capable(self, i):
        # NR-only bands (N77, N78, N79...) have no LTE equivalent
        return not self.band[i].upper().startswith("N")

    def skip_if_nr_only(self):
        if not self.lte_capable(0):
            self.skipTest(f"{self.band[0]} is an NR-only band")

    def test_lte_10(self):
        self.skip_if_nr_only()
        self.run_config([(False, 10, 11, {})])

    def test_lte_20(self):
        self.skip_if_nr_only()
        self.run_config([(False, 20, 12, {})])

    def test_nr_20(self):
        self.run_config([(True, 20, 21, {})])

    def test_nr_tdd_config(self):
        if self.rf_mode[0] != "TDD":
            self.skipTest(f"{self.band[0]} is not a TDD band")
        tdd_config = "DDDSUUDDDD (5ms,   7DL/2UL), S-slot=6DL:4GP:4UL, same ratios as default"
        self.run_config([(True, 20, 22, {"tdd_ul_dl_config": tdd_config})],
                        expected={"RADIO.tdd-ul-dl-config": tdd_config})

    def test_nr_plmn_tac(self):
        self.run_config([(True, 20, 23, {})], plmn="00101",
                        nodeb={"plmn_list_5g": [{"plmn": "00101", "tac": "0x0002"}]},
                        expected={"CELL.5g-plmn-list": lambda v: bool(v) and v.startswith("00101")},
                        tac=2)

    def test_duo_two_cells(self):
        # One cell on each SDR of the ORS Duo: eNB + gNB when the first band
        # supports LTE, gNB + gNB on NR-only bands
        if not self.is_duo:
            self.skipTest(f"{self.ors_name} is not an ORS Duo")
        self.run_config([(not self.lte_capable(0), 20, 31, {}), (True, 20, 32, {})])
