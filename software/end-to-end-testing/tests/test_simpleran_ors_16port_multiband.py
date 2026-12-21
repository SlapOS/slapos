import json
import hashlib
import hmac
import time
from simpleran_e2e import DownloadAmarisoftTest, SimpleranTestCase
from websocket import create_connection
from websocket import _exceptions

# End to end tests of Simpleran: an eNB / gNB, a core network and a simulated
# UE run on one machine.
#
# The machine needs an SDR board that supports all the FR1 bands. A test of an
# ORS Duo with MIMO 4x4 and a UE needs 16 RF ports.
#
# Test parameters, with those of simpleran_e2e.py (machines has one machine):
#   enb_gnb_instance_name, core_network_instance_name,
#   core_network_sim_instance_name, ue_instance_name, ue_cell_instance_name,
#   ue_ue_instance_name: instances that exist

DEBUG              = False      # Sleep for 20 minutes after failure to give time to debug
MAX_RETRY          = 3          # Max retries to connect UE after services have been checked
RERUN_TEST         = 1767374329 # Increase to force test suite to run test again
ONLY_TESTS         = [] # Set test names to run only these tests while debugging

READY_TIMEOUT      = 120        # Seconds to wait for the websockets of lteenb and lteue
CONNECT_TIMEOUT    = 10         # Seconds to wait for the IP address of the UE
SDR_TIMEOUT        = 10         # Seconds to wait for the first TX samples of the UE
PLMN               = "99999"

class WebsocketTestClass(SimpleranTestCase):

    required_parameters = SimpleranTestCase.required_parameters + (
        "enb_gnb_instance_name", "core_network_instance_name",
        "core_network_sim_instance_name", "ue_instance_name",
        "ue_cell_instance_name", "ue_ue_instance_name")

    @classmethod
    def initial_requests(cls):
        cls.reset_parameters()
        cls.base_requests = {
            ref: cls.existing_request(cls.instance_name(ref))
            for ref in cls.parameters}
        return [cls.service_request(ref) for ref in cls.parameters]

    @classmethod
    def tearDownClass(cls):
        cls.close_ue_websocket_connection()
        cls.close_enb_websocket_connection()
        cls.close_core_network_websocket_connection()
        cls.close_ims_websocket_connection()
        super().tearDownClass()

    @classmethod
    def instance_name(cls, ref):
        return getattr(cls, f"{ref.replace('#', '_').replace('-', '_')}_instance_name")

    @classmethod
    def service_request(cls, ref):
        return dict(cls.base_requests[ref], state="started",
                    parameters={"_": json.dumps(cls.parameters[ref])})

    @classmethod
    def apply(cls, *refs, **kw):
        """apply requests the instances with cls.parameters and processes
        them. It returns the connection parameters by instance name."""
        cls.logger.info(f"Apply {', '.join(refs)}")
        return cls.request_and_apply([cls.service_request(ref) for ref in refs], **kw)

    @classmethod
    def setup_websocket_connection(cls, name, ws_host, ws_port, ws_pass):
        ws_url = f"wss://{ws_host}/websocket:{ws_port}"

        cls.logger.info(f"{name} Websocket URL: {ws_url}")

        ws = create_connection(ws_url, timeout=30)
        cls.logger.info(f"{name} Websocket connection established.")
        data = json.loads(ws.recv())
        res = hmac.new(
          "{}:{}:{}".format(data["type"], ws_pass, data["name"]).encode(),
          msg=data["challenge"].encode(),
          digestmod=hashlib.sha256
        ).hexdigest()
        msg = {"message": "authenticate", "res": res}
        ws.send(json.dumps(msg))
        ws.recv()
        cls.logger.info(f"{name} Websocket authentication established.")
        return ws

    @classmethod
    def setup_ue_websocket_connection(cls):
        connection_params = cls.connection_parameters(cls.ue_instance_name)
        ws_host = connection_params.get("websocket-hostname")
        ws_port = connection_params.get("websocket-port")
        ws_pass = connection_params.get("websocket-password")
        cls.ue_ws = cls.setup_websocket_connection("UE", ws_host, ws_port, ws_pass)

    @classmethod
    def setup_enb_websocket_connection(cls):
        connection_params = cls.connection_parameters(cls.enb_gnb_instance_name)
        ws_host = connection_params.get("URL.websocket-hostname")
        ws_port = connection_params.get("URL.websocket-port")
        ws_pass = connection_params.get("URL.websocket-password")
        cls.enb_ws = cls.setup_websocket_connection("eNB / gNB", ws_host, ws_port, ws_pass)

    @classmethod
    def setup_core_network_websocket_connection(cls):
        connection_params = cls.connection_parameters(cls.core_network_instance_name)
        ws_host = connection_params.get("URL.websocket-mme-hostname")
        ws_port = connection_params.get("URL.websocket-mme-port")
        ws_pass = connection_params.get("URL.websocket-mme-password")
        cls.core_network_ws = cls.setup_websocket_connection("Core Network", ws_host, ws_port, ws_pass)

    @classmethod
    def setup_ims_websocket_connection(cls):
        connection_params = cls.connection_parameters(cls.core_network_instance_name)
        ws_host = connection_params.get("URL.websocket-ims-hostname")
        ws_port = connection_params.get("URL.websocket-ims-port")
        ws_pass = connection_params.get("URL.websocket-ims-password")
        cls.ims_ws = cls.setup_websocket_connection("IMS", ws_host, ws_port, ws_pass)

    @classmethod
    def close_ue_websocket_connection(cls):
        if hasattr(cls, "ue_ws") and cls.ue_ws is not None:
            cls.logger.info("Closing UE websocket")
            try:
                cls.ue_ws.close()
            except _exceptions.WebSocketConnectionClosedException:
                pass

    @classmethod
    def close_enb_websocket_connection(cls):
        if hasattr(cls, "enb_ws") and cls.enb_ws is not None:
            cls.logger.info("Closing eNB / gNB websocket")
            try:
                cls.enb_ws.close()
            except _exceptions.WebSocketConnectionClosedException:
                pass

    @classmethod
    def close_core_network_websocket_connection(cls):
        if hasattr(cls, "core_network_ws") and cls.core_network_ws is not None:
            cls.logger.info("Closing Core Network websocket")
            try:
                cls.core_network_ws.close()
            except _exceptions.WebSocketConnectionClosedException:
                pass

    @classmethod
    def close_ims_websocket_connection(cls):
        if hasattr(cls, "ims_ws") and cls.ims_ws is not None:
            cls.logger.info("Closing IMS websocket")
            try:
                cls.ims_ws.close()
            except _exceptions.WebSocketConnectionClosedException:
                pass

    @classmethod
    def reset_parameters(cls):
        mnc  = "99"
        mcc = "999"
        plmn = mcc + mnc
        mnc = (3 - len(mnc)) * "0" + mnc

        rf_info = {
            "sdr_map": {
              "0": {
                "serial": "001",
                "sdr_dev": "2",
                "version": "4.5",
                "band": "B39",
                "tdd": "TDD",
                "model": "SDR100"
              },
              "1": {
                "serial": "001",
                "sdr_dev": "3",
                "version": "4.5",
                "band": "B39",
                "tdd": "TDD",
                "model": "SDR100"
              }
            },
            "flavour": "BBU"
          }

        cls.parameters = {}
        cls.parameters["enb-gnb"] = {
            "cell1": {
                "enable_cell": "Disable eNB",
            },
            "cell2": {
                "enable_cell": "Disable eNB",
            },
            "nodeb": {
                "n_antenna_dl": 1,
                "n_antenna_ul": 1,
                "plmn_list": [
                    {
                        "plmn": plmn,
                    },
                ],
                "plmn_list_5g": [
                    {
                        "plmn": plmn,
                        "tac": "100",
                    },
                ],
            },
            "management": {
                "xlog_enabled": False,
                "xlog_forwarding_enabled": False,
            },
            "rf-info": json.dumps(rf_info)
        }
        cls.parameters["core-network#sim"] = {
            "sim_algo": "milenage",
            "plmn": plmn,
            "msin": "0000000001",
            "opc": "000102030405060708090A0B0C0D0E0F",
            "k": "00112233445566778899AABBCCDDEEFF",
        }
        cls.parameters["core-network"] = {
               "core_network_plmn": plmn,
               "iperf3": 1,
               "network_name": "E2E Testing",
               "network_short_name": "E2E Testing",
               "amarisoft_version": "2026-09-11.1789372267",
        }
        cls.parameters["ue"] = {
        }
        cls.parameters["ue#cell"] = {
              "cell_kind": "ue",
              "ru": {
                  "ru_type": "sdr",
                  "ru_link_type": "sdr",
                  "sdr_dev_list": [
                      3
                  ],
                  "n_antenna_dl": 1,
                  "n_antenna_ul": 1,
                  "txrx_active": "ACTIVE"
              },
              "dl_earfcn": 0,
              "cell_type": "lte",
              "rf_mode": "tdd",
              "bandwidth": 20,
        }
        cls.parameters["ue#ue"] = {
              "imsi": f"{plmn}0000000001",
              "k": "00112233445566778899AABBCCDDEEFF",
              "sim_algo": "milenage",
              "opc": "000102030405060708090A0B0C0D0E0F",
              "amf": "0x9001",
              "sqn": "000000000000",
              "impu": f"{plmn}0000000001",
              "impi": f"{plmn}0000000001@ims.mnc{mnc}.mcc{mcc}.3gppnetwork.org",
              "ue_type": "lte"
        }

    def ue_send(self, msg):
        self.ue_ws.send(json.dumps(msg))
    def ue_recv(self):
        return json.loads(self.ue_ws.recv())

    def enb_send(self, msg):
        self.enb_ws.send(json.dumps(msg))
    def enb_recv(self):
        return json.loads(self.enb_ws.recv())

    def ue_config_get_cell(self):
        self.ue_send({"message": "config_get"})
        result = self.ue_recv()
        return list(result["cells"].values())[0]

    def ue_check_sdr(self):
        # tx_count stays 0 when the TRX SDR of the UE is stuck
        t0 = time.time()
        while True:
            self.ue_send({"message": "stats", "rf": True})
            if int(self.ue_recv()["rf"]["tx_count"]):
                return True
            if time.time() - t0 > SDR_TIMEOUT:
                return False
            time.sleep(1)

    def ue_quit(self):
        self.ue_send({"message": "quit"})

    def enb_config_get_cell(self):
        self.enb_send({"message": "config_get"})
        result = self.enb_recv()
        if "nr_cells" in result:
            return list(result["nr_cells"].values())[0]
        else:
            return list(result["cells"].values())[0]

    def core_network_ue_get(self):
        self.core_network_ws.send(json.dumps({"message": "ue_get"}))
        result = json.loads(self.core_network_ws.recv())

        return result

    def ims_ue_get(self):
        self.ims_ws.send(json.dumps({"message": "users_get"}))
        result = json.loads(self.ims_ws.recv())

        return result

    def enb_ue_get(self):
        self.enb_send({"message": "ue_get"})
        result = self.enb_recv()

        return result

    def ue_get(self):
        self.ue_send({"message": "ue_get"})
        result = self.ue_recv()

        if "message" not in result:
            raise ValueError(f"Unexpected response format: {result}")

        if "ue_list" in result:
            if not result["ue_list"]:
                raise ValueError(f"No UE found in response: {result}")
            return result["ue_list"][0]
        else:
            return result

    def power_on(self, ue_id):
        for i in range(10):
            if not self.ue_get()["power_on"]:
                break
            self.power_off(ue_id)
            time.sleep(1)
        self.assertFalse(self.ue_get()["power_on"], "UE already powered on")
        self.ue_send({"message": "power_on", "ue_id": ue_id})
        self.ue_recv()

    def power_off(self, ue_id):
        self.assertTrue(self.ue_get()["power_on"], "UE already powered off")
        self.ue_send({"message": "power_off", "ue_id": ue_id})
        self.ue_recv()

class ORSTest(DownloadAmarisoftTest, WebsocketTestClass):

    def setUp(self):
        super().setUp()
        if ONLY_TESTS and self._testMethodName not in ONLY_TESTS:
            self.skipTest("Not in ONLY_TESTS")

    def wait_until_ready(self, nr, dl_arfcn, wait_ue=True):
        """wait_until_ready waits until lteenb and lteue run the cell"""
        def check():
            enb_cell = self.enb_config_get_cell()
            key = "dl_nr_arfcn" if nr else "dl_earfcn"
            if enb_cell[key] != dl_arfcn:
                raise ValueError(f"eNB / gNB {key} is {enb_cell[key]}, not {dl_arfcn}")
            if wait_ue:
                ue_dl_arfcn = self.ue_config_get_cell()["dl_earfcn"]
                if ue_dl_arfcn != dl_arfcn:
                    raise ValueError(f"UE dl_earfcn is {ue_dl_arfcn}, not {dl_arfcn}")
                if not self.ue_check_sdr():
                    self.logger.info("UE TRX SDR is stuck, lteue will restart")
                    self.ue_quit()
                    raise RuntimeError("UE TRX SDR is stuck")
            self.logger.info(f"checked {key} is {dl_arfcn}")

        t0 = time.time()
        while True:
            try:
                self.setup_enb_websocket_connection()
                if wait_ue:
                    self.setup_ue_websocket_connection()
                return check()
            except Exception as e:
                self.logger.info(f"Not ready: {e!r}")
                if time.time() - t0 > READY_TIMEOUT:
                    self.fail(f"Service was not ready in time: {e!r}")
                time.sleep(1)
            finally:
                self.close_enb_websocket_connection()
                if wait_ue:
                    self.close_ue_websocket_connection()

    def download_amarisoft_requests(self):
        ue_params = self.setup_enb_gnb(False, "B39", "TDD")
        self.setup_ue(False, "TDD", ue_params, {})
        return [self.service_request(ref) for ref in self.parameters]

    def start_enb_gnb(self, nr, dl_arfcn, *refs):
        """start_enb_gnb waits until lteenb runs the cell, then starts refs
        and waits until the promises pass. The promises run when lteenb is
        ready: before, they can pass with the data of the previous lteenb."""
        self.apply("enb-gnb", check_promise=False)
        self.wait_until_ready(nr, dl_arfcn, wait_ue=False)
        self.apply("enb-gnb", *refs, force=True)

    def wait_ue_ip(self):
        t0 = time.time()
        while True:
            result = self.ue_get()
            if any("ipv4" in pdn for pdn in result.get("pdn_list", [])[:1]) or \
                    time.time() - t0 > CONNECT_TIMEOUT:
                return result
            time.sleep(0.5)

    def check_lteue_ip(self, connected_check=None):
        for i in range(MAX_RETRY):
            ue_id = None
            try:
                self.setup_ue_websocket_connection()
                ue_id = self.ue_get()["ue_id"]
                self.power_on(ue_id)
                result = self.wait_ue_ip()
                if DEBUG and ("pdn_list" not in result or "ipv4" not in result["pdn_list"][0]):
                    self.logger.info("UE did not connect, sleeping 20 minutes...")
                    time.sleep(1200)
                self.assertIn("pdn_list", result, "UE didn't connect")
                self.assertIn("ipv4", result["pdn_list"][0], "UE didn't get IPv4")
                self.logger.info("UE connected with ip: " + result["pdn_list"][0]["ipv4"])
                if connected_check:
                    connected_check()
                return
            except (_exceptions.WebSocketException, OSError, json.decoder.JSONDecodeError) as e:
                self.logger.info(f"Websocket error, attempt {i + 1}: {e!r}")
                if i == MAX_RETRY - 1:
                    raise
            finally:
                try:
                    if ue_id is not None:
                        self.power_off(ue_id)
                except (_exceptions.WebSocketException, OSError):
                    pass
                self.close_ue_websocket_connection()

    def config_enb_gnb(self, nr, band, rf_mode, bandwidth=None, freq=None, enb_params={}):

        self.reset_parameters()

        if freq:
            self.parameters["enb-gnb"]["cell1"]["dl_frequency"] = freq
        self.parameters["enb-gnb"]["cell1"]["enable_cell"] = f'Enable {"gNB" if nr else "eNB"}'
        self.parameters["enb-gnb"]["cell2"]["enable_cell"] = 'Disable eNB'

        rf_info = json.loads(self.parameters["enb-gnb"]["rf-info"])
        rf_info["sdr_map"]["0"].update({
              "band": band,
              "tdd": rf_mode.upper()
            })
        self.parameters["enb-gnb"]["rf-info"] = json.dumps(rf_info)

        if bandwidth:
            if nr:
                self.parameters["enb-gnb"]["cell1"]["nr_bandwidth"] = f"{bandwidth} MHz"
            else:
                self.parameters["enb-gnb"]["cell1"]["bandwidth"] = f"{bandwidth} MHz"

        self.parameters["enb-gnb"].setdefault("cell1", {}).update(enb_params.get("cell1", {}))
        self.parameters["enb-gnb"].setdefault("nodeb", {}).update(enb_params.get("nodeb", {}))

    def set_enb_gain(self, freq):
        """set_enb_gain sets and returns the TX and RX gains for a frequency
        in MHz: the cables lose more power on the high frequencies"""
        tx_gain = 80
        rx_gain = 44
        for max_freq, db in [
                (1500, 20.0),
                (3500, 13.0)]:
            if freq < max_freq:
                tx_gain -= db
                rx_gain -= db
                break
        self.parameters["enb-gnb"]["cell1"]["tx_gain"] = tx_gain
        self.parameters["enb-gnb"]["cell1"]["rx_gain"] = rx_gain
        self.parameters["enb-gnb"]["cell1"].pop("tx_power_dbm", None)
        return tx_gain, rx_gain

    @staticmethod
    def check_connection_parameters(connection_params, band, bandwidth, freq, check):
        """check_connection_parameters returns the list of the connection
        parameters that do not match the configuration"""
        error_list = [f"{k}: {v}" for k, v in connection_params.items() if "-ERROR." in k and v]
        model = connection_params["HARDWARE.ors-version"].split(" ")[2]
        if not model.startswith(band):
            error_list.append(f"{model} != {band}")
        published_bandwidth = connection_params.get("RADIO.bandwidth", "")
        if not published_bandwidth:
            error_list.append("RADIO.bandwidth is missing")
        elif bandwidth and float(published_bandwidth.removesuffix(" MHz")) != bandwidth:
            error_list.append(f"{published_bandwidth} != {bandwidth} MHz")
        if freq:
            published_freq = connection_params["RADIO.dl-frequency"]
            if abs(float(published_freq.removesuffix(" MHz")) - freq) > 0.5:
                error_list.append(f"{published_freq} != {freq} MHz")
        for key, value in check.items():
            if connection_params.get(key) != value:
                error_list.append(f"{key}: {connection_params.get(key)} != {value}")
        return error_list

    def check_enb_gnb(self, nr, band, bandwidth=None, freq=None, check={}, check_plmn=PLMN):

        if freq:
            # With the gains in the first request, lteenb starts only once
            self.set_enb_gain(freq)
        result = self.apply("core-network", "core-network#sim")
        self.assertEqual(result[self.core_network_instance_name]["CORE.plmn"], check_plmn)
        result = self.apply("enb-gnb", check_promise=False)
        connection_params = result[self.enb_gnb_instance_name]
        error_list = self.check_connection_parameters(connection_params, band, bandwidth, freq, check)
        self.assertFalse(error_list, "Unexpected eNB / gNB connection parameters")
        self.logger.info("Checked eNB / gNB connection parameters")

        connection_parameter_bandwidth = float(connection_params["RADIO.bandwidth"].removesuffix(" MHz"))
        gain = self.set_enb_gain(float(connection_params["RADIO.dl-frequency"].removesuffix(" MHz")))

        ue_params = {
            "tx_gain": gain[0],
            "rx_gain": gain[1],
            "bandwidth": connection_parameter_bandwidth,
        }
        if nr:
            ue_params.update({
                "ssb_nr_arfcn": int(connection_params['RADIO.ssb-nr-arfcn']),
                "dl_nr_arfcn": int(connection_params['RADIO.dl-nr-arfcn']),
                "ul_nr_arfcn": int(connection_params['RADIO.ul-nr-arfcn']),
                "nr_band": int(connection_params['RADIO.band'][1:]),
            })
        else:
            ue_params.update({
                "dl_earfcn": int(connection_params['RADIO.dl-earfcn']),
                "ul_earfcn": int(connection_params['RADIO.ul-earfcn']),
            })
        return ue_params

    def setup_enb_gnb(self, nr, band, rf_mode, bandwidth=None, freq=None, enb_params={}, check={}):

        self.config_enb_gnb(nr, band, rf_mode, bandwidth=bandwidth, freq=freq, enb_params=enb_params)
        return self.check_enb_gnb(nr, band, bandwidth=bandwidth, freq=freq, check=check)

    def setup_ue(self, nr, rf_mode, ue_params, ue_cell_params):

        self.parameters["ue#cell"].update(
            {
              "cell_type": "nr" if nr else "lte",
              "rf_mode": rf_mode.lower(),
              "bandwidth": ue_params["bandwidth"],
              "rx_to_tx_latency": 4,
            })
        if nr:
            self.parameters["ue#cell"].pop("dl_earfcn", None)
            self.parameters["ue#cell"].pop("ul_earfcn", None)
            self.parameters["ue#ue"]["ue_type"] = "nr"
        else:
            self.parameters["ue#cell"].pop("dl_nr_arfcn", None)
            self.parameters["ue#cell"].pop("ul_nr_arfcn", None)
            self.parameters["ue#ue"]["ue_type"] = "lte"

        self.parameters["ue#cell"].update(ue_cell_params)

        if nr:
            self.parameters["ue#cell"].update({
              "ssb_nr_arfcn": ue_params["ssb_nr_arfcn"],
              "dl_nr_arfcn" : ue_params["dl_nr_arfcn"],
              "ul_nr_arfcn" : ue_params["ul_nr_arfcn"],
              "nr_band"     : ue_params["nr_band"],
            })
        else:
            self.parameters["ue#cell"].update({
              "dl_earfcn": ue_params["dl_earfcn"],
              "ul_earfcn": ue_params["ul_earfcn"],
            })
        self.parameters["ue#cell"]["ru"]["tx_gain"] = ue_params["tx_gain"]
        self.parameters["ue#cell"]["ru"]["rx_gain"] = ue_params["rx_gain"]

    def check_ue_connect(self, nr, band, rf_mode, bandwidth=None, freq=None, enb_params={}, ue_cell_params={}, check={},
                         ue_sim_params={}, connected_check=None):

        self.logger.info(f"Checking following configuration: 5G={nr}, {band}, {rf_mode}, {bandwidth}, {freq}")
        ue_params = self.setup_enb_gnb(nr, band, rf_mode, bandwidth,
                                       freq=freq, enb_params=enb_params, check=check)
        self.setup_ue(nr, rf_mode, ue_params, ue_cell_params)
        self.parameters["ue#ue"].update(ue_sim_params)

        dl_arfcn = ue_params['dl_nr_arfcn'] if nr else ue_params['dl_earfcn']
        self.start_enb_gnb(nr, dl_arfcn, "ue", "ue#cell", "ue#ue")
        self.wait_until_ready(nr, dl_arfcn)
        self.check_lteue_ip(connected_check=connected_check)

    def check_redcap_ue(self, redcap, bwp_id, n_rb_dl=None):
        # Check on the gNB that the connected UE has the expected (e)RedCap
        # type and uses the expected DL / UL BWP
        try:
            self.setup_enb_websocket_connection()
            if n_rb_dl is not None:
                enb_cell = self.enb_config_get_cell()
                self.assertEqual(enb_cell['n_rb_dl'], n_rb_dl, "Unexpected gNB cell bandwidth")
            for i in range(10):
                self.enb_send({"message": "ue_get", "stats": True})
                ue_list = self.enb_recv().get("ue_list", [])
                if ue_list and ue_list[0].get("cells"):
                    break
                time.sleep(1)
            self.assertEqual(len(ue_list), 1, f"{len(ue_list)} UE are connected to the gNB instead of 1")
            ue = ue_list[0]
            self.logger.info(f"gNB UE: redcap={ue.get('redcap')} eredcap={ue.get('eredcap')} cells={ue.get('cells')}")
            self.assertEqual(ue.get("redcap", False),  redcap == "redcap",  "Unexpected gNB redcap UE flag")
            self.assertEqual(ue.get("eredcap", False), redcap == "eredcap", "Unexpected gNB eredcap UE flag")
            cell = ue["cells"][0]
            self.assertEqual(cell.get("dl_bwp_id", 0), bwp_id, "Unexpected UE DL BWP")
            self.assertEqual(cell.get("ul_bwp_id", 0), bwp_id, "Unexpected UE UL BWP")
        finally:
            self.close_enb_websocket_connection()

    def check_redcap_connect(self, band, rf_mode, bandwidth, freq, redcap, bwp_id, n_rb_dl=None):
        # The default 10 s inactivity timer can release the UE RRC connection
        # before the gNB check runs, so keep the UE connected longer
        self.parameters["enb-gnb"]["inactivity_timer"] = 60000
        try:
            self.check_ue_connect(True, band, rf_mode, bandwidth, freq=freq,
                enb_params={"cell1": {"enable_redcap": True}},
                ue_sim_params={"redcap": redcap},
                connected_check=lambda: self.check_redcap_ue(redcap, bwp_id, n_rb_dl))
        finally:
            # Parameters are shared by all tests: restore the defaults
            self.parameters["enb-gnb"].pop("inactivity_timer", None)
            self.parameters["enb-gnb"]["cell1"].pop("enable_redcap", None)
            self.parameters["ue#ue"].pop("redcap", None)

    def check_vonr_established(self, core_network_ue_list, ims_user_list, gnb_ue_list):
        if len(gnb_ue_list) != 1:
            self.logger.info(f"{len(gnb_ue_list)} UE are connected instead of 1")
            return False
        amf_ue_id = gnb_ue_list[0].get('amf_ue_id')
        found = False
        for ue in core_network_ue_list:
            if ue.get('amf_ue_id') == amf_ue_id:
                core_network_ue = ue
                break
        else:
            self.logger.info(f"{amf_ue_id} UE not in core network ue list")
            return False
        imsi = core_network_ue.get('imsi')
        for bearer in core_network_ue.get('bearers', []):
            if bearer.get('apn') == 'ims':
                break
        else:
            self.logger.info(f"No IMS APN found in {amf_ue_id} bearer list")
            return False
        for user in ims_user_list:
            if imsi in user.get('impi'):
                ims_user = user
                break
        else:
            self.logger.info(f"{imsi} not found in IMS user list IMPIs")
            return False
        if not ims_user.get('bindings'):
            self.logger.info(f"No active bindings for IMS user {imsi}")
            return False
        return True

    def check_error_handling(self, nr, invalid_enb_params, expected_error, error_key):
        # First setup a normal B38 or N41 config
        self.logger.info(f"Setup valid {'N41' if nr else 'B38'} configuration")
        ue_params = self.setup_enb_gnb(nr, 'B38', 'TDD', check={"RADIO.band": "n41" if nr else "b38"})
        self.start_enb_gnb(nr, ue_params['dl_nr_arfcn'] if nr else ue_params['dl_earfcn'])

        # Then, setup invalid B39 or N39 config
        self.logger.info("Setup invalid N39 configuration")
        self.config_enb_gnb(nr, 'B39', 'TDD', enb_params=invalid_enb_params)

        # The invalid configuration makes a promise fail
        result = self.apply("enb-gnb", check_promise=False)
        error = result[self.enb_gnb_instance_name].get(error_key, '')
        self.assertIn(expected_error, error, f"Unexpected connection parameter {error_key}")
        self.logger.info(f'"{error}" contains "{expected_error}"')

        # Check that previous lteenb is still running with working N41 configuration
        try:
            self.setup_enb_websocket_connection()
            enb_cell = self.enb_config_get_cell()
            if nr:
                self.assertTrue(enb_cell['band'] == 41,
                  f'Previous configuration is not running anymore: {enb_cell["band"]} != 41')
            else:
                self.assertTrue(enb_cell['band'] == 38,
                  f'Previous configuration is not running anymore: {enb_cell["band"]} != 38')
        finally:
            self.close_enb_websocket_connection()

    def test_nr_B38_20_tdd1(self):
        tdd_config = "DDDDDDDSUU (5ms,   7DL/2UL), S-slot=6DL:4GP:4UL, default"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2601,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            })
    def test_nr_B38_20_tdd2(self):
        tdd_config = "DDDSUUDDDD (5ms,   7DL/2UL), S-slot=6DL:4GP:4UL, same ratios as default"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2602,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            })
    def test_nr_B38_20_tdd3(self):
        tdd_config = "DDDSUUUUDD (5ms,   5DL/4UL), S-slot=6DL:4GP:4UL, balanced downlink and uplink"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2603,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            })
    def test_nr_B38_20_tdd4(self):
        tdd_config = "DDDSUUUUUU (5ms,   3DL/6UL), S-slot=2DL:2GP:10UL, high uplink"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2604,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            })
    def test_nr_B38_20_tdd5(self):
        tdd_config = "DDSUUUUUUU (5ms,   2DL/7UL), S-slot=6DL:4GP:4UL, EXPERIMENTAL very high uplink"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2605,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            })
    def test_nr_B38_20_tdd6(self):
        tdd_config = "DSUUUUUUUU (5ms,   1DL/8UL), S-slot=10DL:2GP:2UL, EXPERIMENTAL maximum uplink"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2606,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            })
    def test_nr_B38_20_tdd7(self):
        tdd_config = "DDDSU      (2.5ms, 2DL/2UL), S-slot=6DL:4GP:4UL, reduced latency, balanced downlink and uplink"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2607,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            },
            ue_cell_params={"rx_to_tx_latency": 2})
    def test_nr_B38_20_tdd8(self):
        tdd_config = "DSUUU      (2.5ms, 1DL/3UL), S-slot=6DL:4GP:4UL, reduced latency, high uplink, no TRS"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2608,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            },
            ue_cell_params={"rx_to_tx_latency": 2})
    def test_nr_B38_20_tdd9(self):
        tdd_config = "DSUUU      (2.5ms, 1DL/3UL), S-slot=9DL:4GP:1UL, reduced latency, high uplink"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2609,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            },
            ue_cell_params={"rx_to_tx_latency": 2})
    def test_nr_B38_20_tdd10(self):
        tdd_config = "DS         (1ms, 1DL/0UL), S-slot=0DL:2GP:12UL, minimum latency, balanced downlink and uplink, no TRS"
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2610,
            enb_params={"cell1": {
                "tdd_ul_dl_config": tdd_config,
                "mcs_table_ul": "qam64",
                "mcs_table_dl": "qam64",
                }}, check={
                "RADIO.tdd-ul-dl-config": tdd_config
            },
            ue_cell_params={"rx_to_tx_latency": 3})

    def test_lte_B38_3(self):
        self.check_ue_connect(False, 'B38', 'TDD', 3, freq=2572)
    def test_lte_B38_5(self):
        self.check_ue_connect(False, 'B38', 'TDD', 5, freq=2573)
    def test_lte_B38_10(self):
        self.check_ue_connect(False, 'B38', 'TDD', 10, freq=2575)
    def test_lte_B38_15(self):
        self.check_ue_connect(False, 'B38', 'TDD', 15, freq=2578)
    def test_lte_B38_20(self):
        self.check_ue_connect(False, 'B38', 'TDD', 20, freq=2580)

    def test_nr_B28_5(self):
        self.check_ue_connect(True, 'B28', 'FDD', 5, freq=781)
    def test_nr_B38_10(self):
        self.check_ue_connect(True, 'B38', 'TDD', 10, freq=2575)
    def test_nr_B38_15(self):
        self.check_ue_connect(True, 'B38', 'TDD', 15, freq=2578)
    def test_nr_B38_20(self):
        self.check_ue_connect(True, 'B38', 'TDD', 20, freq=2581)
    def test_nr_B38_25(self):
        self.check_ue_connect(True, 'B38', 'TDD', 25, freq=2583)
    def test_nr_B38_30(self):
        self.check_ue_connect(True, 'B38', 'TDD', 30, freq=2585)
    def test_nr_B38_35(self):
        self.check_ue_connect(True, 'B38', 'TDD', 35, freq=2588)
    def test_nr_B38_40(self):
        self.check_ue_connect(True, 'B38', 'TDD', 40, freq=2590)
    def test_nr_B38_45(self):
        self.check_ue_connect(True, 'B38', 'TDD', 45, freq=2593)
    def test_nr_B38_50(self):
        self.check_ue_connect(True, 'B38', 'TDD', 50, freq=2595)

    def test_nr_redcap_B38_20(self):
        self.check_redcap_connect('B38', 'TDD', 20, 2581, 'redcap', bwp_id=0)
    def test_nr_eredcap_B38_50(self):
        # (e)RedCap UE uses the 20 MHz RedCap BWP #1 of the 50 MHz cell
        self.check_redcap_connect('B38', 'TDD', 50, 2595, 'eredcap', bwp_id=1, n_rb_dl=133)
    def test_nr_redcap_on_normal_ue_B38_50(self):
        # Normal NR UE keeps the full 50 MHz BWP #0 when RedCap is enabled
        self.check_redcap_connect('B38', 'TDD', 50, 2595, 'none', bwp_id=0, n_rb_dl=133)
    def test_nr_redcap_B28_5(self):
        self.check_redcap_connect('B28', 'FDD', 5, 781, 'redcap', bwp_id=0)

    def test_lte_B28(self):
        self.check_ue_connect(False, 'B28', 'FDD')
    def test_lte_B38(self):
        self.check_ue_connect(False, 'B38', 'TDD')
    def test_lte_B39(self):
        self.check_ue_connect(False, 'B39', 'TDD')
    def test_lte_B40(self):
        self.check_ue_connect(False, 'B40', 'TDD')
    def test_lte_B42(self):
        self.check_ue_connect(False, 'B42', 'TDD')
    def test_lte_B43(self):
        self.check_ue_connect(False, 'B43', 'TDD')
    def test_nr_B28(self):
        self.check_ue_connect(True, 'B28', 'FDD')
    def test_nr_B38(self):
        self.check_ue_connect(True, 'B38', 'TDD')
    def test_nr_B39(self):
        self.check_ue_connect(True, 'B39', 'TDD')
    def test_nr_B40(self):
        self.check_ue_connect(True, 'B40', 'TDD')
    def test_nr_N77(self):
        self.check_ue_connect(True, 'N77', 'TDD')
    def test_nr_B42(self):
        self.check_ue_connect(True, 'B42', 'TDD')
    def test_nr_B43(self):
        self.check_ue_connect(True, 'B43', 'TDD')
    def test_nr_N79(self):
        self.check_ue_connect(True, 'N79', 'TDD')

    def test_invalid_param_nr_n150(self):
        self.check_error_handling(
            True,
            {
                "cell1": {
                  "nr_band": 150,
                },
            },
            'n150 is not a valid NR band',
            '0-ERROR.BAND.cell1',
        )

    def test_invalid_param_nr_freq0(self):
        self.check_error_handling(
            True,
            {
                "cell1": {
                  "dl_frequency": 0,
                },
            },
            'band39: NR-ARFCN=0 is outside of downlink spectrum',
            '0-ERROR.CELL.cell1',
        )

    def test_invalid_param_nr_arfcn(self):
        self.check_error_handling(
            True,
            {
                "cell1": {
                  "dl_nr_arfcn": 380001,
                },
            },
            'DL frequency of NR-ARFCN=380001 is not a multiple of 100 kHz',
            '0-ERROR.CELL.cell1',
        )

    def test_invalid_param_lte_freq0(self):
        self.check_error_handling(
            False,
            {
                "cell1": {
                  "dl_frequency": 0,
                },
            },
            'B39 does not cover frequency=0 MHz',
            '0-ERROR.CELL.cell1',
        )


    def test_vonr(self):
        machine, = self.machines.values()
        airplane_mode = 'adb shell cmd connectivity airplane-mode '
        machine.check(airplane_mode + 'enable')

        self.logger.info(f"Checking VoNR")

        self.config_enb_gnb(True, 'B39', 'TDD', bandwidth=20)

        rf_info = json.loads(self.parameters["enb-gnb"]["rf-info"])
        rf_info["sdr_map"]["0"]["sdr_dev"] = 6
        rf_info["sdr_map"]["1"]["sdr_dev"] = 7
        self.parameters["enb-gnb"]["rf-info"] = json.dumps(rf_info)

        self.parameters["enb-gnb"]["nodeb"]["plmn_list_5g"][0]["plmn"] = "00101"
        self.parameters["core-network#sim"]["plmn"] = "00101"
        self.parameters["core-network"]["core_network_plmn"] = "00101"

        ue_params = self.check_enb_gnb(True, 'B39', bandwidth=20, check_plmn="00101")

        self.parameters["enb-gnb"]["cell1"]["tx_gain"] = 90
        self.parameters["enb-gnb"]["cell1"]["rx_gain"] = 60

        self.start_enb_gnb(True, ue_params['dl_nr_arfcn'])

        retry = True

        success = False
        for i in range(MAX_RETRY):
            if not retry:
              break
            retry = False
            try:
                self.setup_core_network_websocket_connection()
                self.setup_ims_websocket_connection()
                self.setup_enb_websocket_connection()
                machine.check(airplane_mode + 'disable')
                time.sleep(1.5)
                for i in range(20):
                    time.sleep(0.1)
                    core_network_ue_list = self.core_network_ue_get()['ue_list']
                    ims_user_list = self.ims_ue_get()['users']
                    gnb_ue_list = self.enb_ue_get()['ue_list']
                    if self.check_vonr_established(core_network_ue_list, ims_user_list, gnb_ue_list):
                        success = True
                        break
                if success:
                    break
            except (_exceptions.WebSocketConnectionClosedException, _exceptions.WebSocketBadStatusException, json.decoder.JSONDecodeError):
                retry = True
            finally:
                machine.check(airplane_mode + 'enable')
                self.close_core_network_websocket_connection()
                self.close_ims_websocket_connection()
                self.close_enb_websocket_connection()
        self.assertTrue(success, "VoNR check didn't pass")

    # TODO: uncomment these tests
    #def test_max_rx_sample_db(self):
    #    custom_params = {}
    #    custom_params.update(self.parameters["enb"])
    #    custom_params.update({"max_rx_sample_db": -99})
    #    self.update_service("enb", "started", custom_params)
    #    self.waitUntilPromises(ORSTest.enb_instance_name, promise_name="check-rx-saturated", expected=False)

    #def test_min_rxtx_delay(self):
    #    # Fixed by 9798ef1e, change `expected` to False when released
    #    custom_params = {}
    #    custom_params.update(self.parameters["enb"])
    #    custom_params.update({"min_rxtx_delay": 99})
    #    self.update_service("enb", "started", custom_params)
    #    self.waitUntilPromises(ORSTest.enb_instance_name, promise_name="check-baseband-latency", expected=True)
