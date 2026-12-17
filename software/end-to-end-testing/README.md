# End To End Testing

This software release is used to run end-to-end test of SlapOS softwares on an actual SlapOS cloud such as Rapid.Space. Since it can supply softwares and request instances on an actual cloud, it needs a SlaPOS client certificate and the URLs of your tests.

## Input parameters

```
{
  "client.crt": <content of client.crt>,
  "client.key": <content of client.key>,
  "master-url": <url of SlapOS master>,
  "tests": [
  {
    "url": "<url of test1 script>",
    "md5sum": "MD5sum of test1 script",
    "parameter_list": [
      {"key": "<name of a parameter of test1>", "value": "<value, a string>"}
    ]
  },
  {
    "url": "<url of test2 python script>",
    "md5sum": "MD5sum of test2 python script"
  },
  ...
  ]
}
```

`parameter_list` is optional. The instance writes it to a JSON file, and gives the path of this file to the test in the
environment variable `SLAPOS_E2E_TEST_PARAMETER_FILE`. Use `parameter_list` for the values that depend on a machine and
for the secrets: keys, certificates, IP addresses, computer GUIDs and instance names. Do not write these values in a test.

Example:
(`e2e-parameters.json`)
```
{
  "client.crt": "Certificate:...-----END CERTIFICATE-----\n",

  "master-url": "https://slap.vifib.com",
  "tests": [
    {
      "url": "https://lab.nexedi.com/lu.xu/slapos/raw/feat/end-to-end-testing/software/end-to-end-testing/test_test.py",
      "md5sum": "c074373dbb4154aa924ef5781dade7a0"
    }
  ]
}
```

## Generate client certificate

Follow [How To Set Up SlapOS Client](https://handbook.rapid.space/user/rapidspace-HowTo.Setup.SlapOS.Client) to prepare `slapos-client.cfg` if you don't have one.

A convenience script `generate_parameters.py` is provided to compute these parameters in JSON format from an existing SlapOS client configuration:

```
python3 generate_parameters.py --cfg <absolute path to slapos-client.cfg> -o <output path>
```


## Adding tests

There are 3 example tests available in end-to-end testing SR:
- test_test.py
  Simple successful test and failed test
- test_kvm.py
  Request a KVM instance with published SR and verify one of the connection parameters
- test_health.py
  Request a Monitor instance with published SR and log promises output

The `tests` directory also has the tests of Simpleran. Their names start with `test_simpleran`:
- test_simpleran_ors_16port_multiband.py
  Connect a simulated UE to an eNB / gNB with the configurations of the ORS, on one machine. The machine needs an SDR
  board that supports all the FR1 bands. A test of an ORS Duo with MIMO 4x4 and a UE needs 16 RF ports
- test_simpleran_ors.py
  Apply configurations to a real ORS (ORS Classic or ORS Duo), without UE
- test_simpleran_rf.py
  Measure the radio of two simpleran nodes (A and B) in both directions and write a report (see below)
- test_simpleran_lopcomm.py
  Test Lopcomm radio units

All tests should be written in Python with a `.py` extension and should have names that start with `test_`.
The name of a Simpleran test must start with `test_simpleran`.

### Simpleran tests

test_simpleran_ors_16port_multiband.py, test_simpleran_ors.py and test_simpleran_rf.py use `simpleran_e2e.py`, which the
software release installs next to the tests. A test does not wait for the cron of the test machines: it sends a request,
and then runs `slapos node instance` on the machine with SSH.

Parameters of each of these tests, in `parameter_list`:

- `simpleran_commit`: full hash of the commit to test. It must be in the git remote `local` of `/opt/slapos-sr`, on each
  machine.
- `ssh_private_key`: Ed25519 private key to connect as root to the machines
- `machines`: JSON list of the machines, `[{"computer_guid": "COMP-XXX", "ssh_ip": "<ip>", "ssh_host_key": "ssh-ed25519 <key>"}]`

What a test does to each machine:

1. It stops cron. A systemd timer starts cron again after 8 hours if the test is killed.
2. It checks out `simpleran_commit` in `/opt/slapos-sr` and builds the software releases of the test. `/opt/slapos-sr`
   stays on this commit, without a branch. The test fails if a tracked file of `/opt/slapos-sr` has changes.
3. It disables the Amarisoft programs of the other simpleran instances of the machine, with their parameters:
   `enable_cell` of each cell for the `enb-gnb` and `test-model` software types, and `enable_amarisoft` for the other
   software types. The instances stay started, and keep their other parameters. The Amarisoft programs stay disabled
   after the test. The test also builds the software releases of these instances if they are in `/opt/slapos-sr`. It
   fails if an Amarisoft program still runs.
4. It starts the instances of the test. Then each request is processed at once, and the promises of the instance must
   pass.
5. It starts cron again.

Two of these tests must not run at the same time on the same machine.

#### Tests of download-amarisoft

test_simpleran_ors_16port_multiband.py and test_simpleran_ors.py have the tests of `DownloadAmarisoftTest`
(`simpleran_e2e.py`). They check the script that installs the Amarisoft programs in a partition:

- `test_download_amarisoft_1_install`: stop the instances, empty their partitions, and install them again. The promises
  must pass. The programs, their capabilities, the license and the FPGA file must be correct. The previous content of
  the partitions stays in `/srv/simpleran-e2e-backup` during the test. If the installation fails, the test puts this
  content back, and the content of the failed installation stays in `/srv/simpleran-e2e-backup/<partition>.failed`.
- `test_download_amarisoft_2_no_restart`: `slapos node instance --force` must not restart the Amarisoft programs, and
  must not replace the programs or the licenses.
- `test_download_amarisoft_3_next_check`: one hour after the download, the script looks for a new version. It must
  download nothing if there is no new version, and then wait one hour again.
- `test_download_amarisoft_4_power_cut`: the script must repair the directories that a power cut leaves during an
  installation.

#### test_simpleran_rf.py

Each side (A and B) has an instance of the `enb-gnb` software type and an instance of the `view` software type of
software/simpleran/software-ors.cfg, on the computer of the side:
- downlink of A: the enb of A sends the PDSCH test signal (cell parameter `test_mode`), the view of B measures it;
- uplink of A: the enb of B sends the test signal on the uplink frequency of A, the view of A measures it.

A direction passes if the view locks on the cell and the SNR and the EVM are in the limits. The report
(`report.html`, `report.json` and a copy of the view reports) goes into a new directory `simpleran-rf-<time>` next to
the log file (`SLAPOS_E2E_TEST_LOG_FILE`).

`CONFIG` at the top of the test gives the computers, the SDRs, the gains, the cells and the limits. To change it
without a change of the test, give parameters to the test: if the file of `SLAPOS_E2E_TEST_PARAMETER_FILE` exists,
its keys replace the keys of `CONFIG`. A value is a string, and the test reads it as JSON.

For a TDD cell, the uplink uses the same cell. For an FDD cell, add `uplink_cell`: a cell with its downlink frequency on
the uplink frequency of the cell. Without `uplink_cell`, the uplink test is skipped. Example of a value of `cells`:
```
[
  {
    "name": "nr_n28_fdd",
    "cell": {"cell_type": "nr", "rf_mode": "fdd", "nr_band": 28, "dl_nr_arfcn": 158000,
             "bandwidth": 5, "subcarrier_spacing": 15, "pci": 1, "cell_id": "0x01"},
    "uplink_cell": {"cell_type": "nr", "rf_mode": "fdd", "nr_band": 12, "dl_nr_arfcn": 147000,
                    "bandwidth": 5, "subcarrier_spacing": 15, "pci": 1, "cell_id": "0x01"}
  }
]
```

Before the test:
- the software release is supplied on the computers of A and B;
- the computers of A and B have an Amarisoft license for each program that runs at the same time: the enb of one side
  and the view of the other side (lteview uses an lteenb or an lteue license). If A and B are on the same computer, this
  computer needs two licenses;
- the computers of A and B can get the unpatched Amarisoft build, which supports the SDR100 boards;
- no program other than simpleran instances uses the SDRs of the test.

The instances stay after the test, for the next run. Their Amarisoft programs are disabled.

Once your test is prepared, you have the option to input a URL and its corresponding md5sum as parameters. This will enable the end-to-end testing instance to automatically detect the test.

## Running tests

### In Nexedi ERP5 automated test environment (testnodes)


When performing tests on a software release (SR) using the ERR5 test suite, you can use "SlapOS.SoftwareReleases.IntegrationTest". Additionally, make sure to fill in the "Slapos Parameters" field with the content of the input parameter mentioned above.

### In Theia locally

#### Using virtualenv

Using slapos.core for quick testing:
```
python3 -m venv testenv
source testenv/bin/activate
pip install -e path/to/my/slapos.core
export SLAPOS_E2E_TEST_CLIENT_CFG=my_test_client_cfg
export SLAPOS_E2E_TEST_LOG_FILE=my_test_log_file
python -m unittest my_test_file_in_development
# edit e2e.py in path/to/my/slapos.core or the instanciated one if improvements are needed
```

#### Using an instance of software/end-to-end-testing

1. Setup and instantiate the runner
```
slapos supply ~/srv/project/slapos/software/end-to-end-testing/software.cfg slaprunner
slapos request <e2e_instance_name> ~/srv/project/slapos/software/end-to-end-testing/software.cfg --parameters-file <e2e_parameter_json_file>
```
Your tests should be listed in <e2e_parameter_json_file> with URL and MD5sum

2. Go to instance directory and run test
```
cd ~/srv/runner/instance/slappartX
./bin/runTestSuite
```
Downloaded tests and the reusable `e2e.py` script can be found in the `~/srv/runner/instance/slappartX/var/tests/` directory.

To quickly test, you have the option to modify the test script directly here(`~/srv/runner/instance/slappartX/var/tests/`). After making the necessary changes, you can relaunch the tests by running `./bin/runTestSuite`.

## FAQ

Q1. What is the difference between `slapos-sr-testing` and `end-to-end-testing`?

- slapos-sr-testing requests SRs on a slapproxy in an SlapOSStandalone inside the slapos-sr-testing instance (same kind of thing as Theia or webrunner).

- end-to-end-testing requests SRs on the actual master, in real compute nodes (COMP-XXX). To do this it needs a slapos certificate which is passed as instance parameter to end-to-end-testing instance in the test suite.

So unlike slapos-sr-testing, end-to-end-testing does not contain the SRs it tests, it merely runs the python tests scripts (like mentioned `test_kvm.py`) and integrates with the ERP5 test suite. This also means we cannot access the files in the partition of the tested SRs, as those are on other computers. All we have access to is what a normal user requesting on panel would have access to. The simpleran tests are an exception: they have an SSH key of the test machines.
