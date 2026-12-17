"""simpleran_e2e is the base of the end-to-end tests of software/simpleran.

It controls the instances on the test machines with the JSON-RPC API of the
SlapOS master, and runs slapos node on the test machines with SSH. Thus a test
does not wait for the cron of the machine.

SimpleranTestCase.setUpClass prepares each machine:

- it stops cron, with a timer that starts cron again if the test is killed;
- it checks out the commit to test in SLAPOS_DIR and builds the software
  releases of the test;
- it disables the Amarisoft programs of the other simpleran instances of the
  machine, with their parameters: the instances stay started;
- it applies the first requests of the test.

A subclass gives the requests with initial_requests, and then uses only
request_and_apply.

DownloadAmarisoftTest adds the tests of the script that installs the Amarisoft
programs in a partition, download-amarisoft.py.

Test parameters (parameter_list of the test in the e2e instance):
  simpleran_commit: full hash of the commit to test. The git remote GIT_REMOTE
    of SLAPOS_DIR must have this commit, on each machine.
  ssh_private_key: Ed25519 private key to connect as root to the machines
  machines: JSON list of {"computer_guid", "ssh_ip", "ssh_host_key"}
"""

import base64
import configparser
import hashlib
import json
import os
import re
import shlex
import time
from io import StringIO

import requests
import slapos.testing.e2e as e2e
from paramiko import Ed25519Key, PKey, RejectPolicy, SSHClient

SLAPOS_DIR = '/opt/slapos-sr'
SOFTWARE_ROOT = '/opt/slapgrid'
INSTANCE_ROOT = '/srv/slapgrid'
GIT_REMOTE = 'local'
# content of the partitions that DownloadAmarisoftTest empties
BACKUP_ROOT = '/srv/simpleran-e2e-backup'
SIMPLERAN = '/software/simpleran/'

CRON_TIMER = 'simpleran-e2e-cron'
CRON_TIMER_DELAY = '8h'
REBUILD_LOCK = '/run/slapos-sr-rebuild.lock'

# exit codes of slapos node instance
SLAPGRID_SUCCESS = 0
SLAPGRID_PROMISE_FAIL = 2
SLAPGRID_ALREADY_RUNNING = 10

# wait_timestamp.py <computer_guid> <timeout> <partition>=<timestamp>...
# slapos console gives the global slap.
WAIT_TIMESTAMP_SCRIPT = """
import sys, time
guid, timeout = sys.argv[1], float(sys.argv[2])
todo = dict(x.split('=') for x in sys.argv[3:])
end = time.time() + timeout
while True:
    seen = {p.getId(): int(p._parameter_dict.get('timestamp') or 0)
            for p in slap.registerComputer(guid).getComputerPartitionList()
            if p.getId() in todo}
    if all(seen.get(p, 0) >= int(t) for p, t in todo.items()):
        break
    if time.time() > end:
        sys.exit('the master gives %s instead of %s' % (seen, todo))
    time.sleep(0.5)
"""

BUILD_TIMEOUT = 4 * 3600
# one job for each 1.5 GiB of memory, at most one for each core: a C++ compiler
# can use 1 GiB, and the kernel kills it when there is no memory left
BUILD_JOBS = (
  "$(awk -v cores=$(nproc) '/^MemTotal:/ {jobs = int($2 / 1572864); "
  "print jobs < 1 ? 1 : jobs < cores ? jobs : cores}' /proc/meminfo)")
APPLY_TIMEOUT = 15 * 60
PROMISE_TIMEOUT = 3 * 60
# the installation downloads the Amarisoft programs
INSTALL_TIMEOUT = 20 * 60
DOWNLOAD_TIMEOUT = 10 * 60
STOP_TIMEOUT = 3 * 60
FRONTEND_TIMEOUT = 20 * 60


# {software type: (directory of the program in the Amarisoft directory,
#                   {program: its capabilities}, programs that run)}
AMARISOFT_PROGRAMS = {
  'enb-gnb': ('enb', {
    'lteenb': {'cap_sys_nice'},
    'lteenb-avx2': {'cap_sys_nice'},
  }, {'lteenb'}),
  'core-network': ('mme', {
    'lteims': {'cap_sys_admin', 'cap_net_raw'},
  }, {'ltemme', 'lteims'}),
  'ue': ('ue', {
    'lteue': {'cap_sys_nice'},
    'lteue-avx2': {'cap_sys_nice'},
  }, {'lteue'}),
}


def parse_getcap(output):
  """parse_getcap returns {file name: capabilities} from the output of getcap.
  The format of a line depends on the version of libcap:
  "<path> cap_a,cap_b=ep" or "<path> = cap_a,cap_b+ep"."""
  result = {}
  for line in output.splitlines():
    m = re.match(r'^(\S+) (?:= )?(\S+)[=+]([eip]+)$', line.strip())
    if m and set(m.group(3)) >= {'e', 'p'}:
      result[os.path.basename(m.group(1))] = set(m.group(2).split(','))
  return result


def unwrap(parameter_dict):
  """unwrap returns the content of the '_' key, which is a JSON document."""
  if '_' in parameter_dict:
    return json.loads(parameter_dict['_'])
  return parameter_dict


def is_simpleran(software_url):
  return SIMPLERAN in software_url


def disabled_parameters(software_url, software_type, parameters):
  """disabled_parameters returns the parameters of a simpleran instance with
  the changes that stop its Amarisoft programs. The other parameters stay."""
  p = json.loads(json.dumps(parameters))
  ors = os.path.basename(software_url).startswith('software-ors')
  if ors and software_type == 'enb-gnb':
    for cell in ('cell1', 'cell2'):
      # the software release for one cell rejects cell2
      if cell == 'cell1' or cell in p:
        c = p.setdefault(cell, {})
        # keep the kind of the cell: it selects the schema of the cell
        c['enable_cell'] = c.get('enable_cell', 'Enable gNB').replace(
          'Enable', 'Disable')
  elif software_type == 'test-model':
    for cell in ('cell1', 'cell2'):
      p.setdefault(cell, {})['enable_cell'] = False
  elif ors and software_type == 'ue':
    p.setdefault('ue', {})['enable_amarisoft'] = False
  else:
    p['enable_amarisoft'] = False
  return p


def instances_to_disable(instance_list, test_names):
  """instances_to_disable returns the instances that run simpleran and are not
  part of the test."""
  return [i for i in instance_list
          if is_simpleran(i['software_release_uri'])
          and i['state'] == 'started'
          and i['title'] not in test_names]


def is_processed(exit_code, local_timestamp, timestamp):
  """is_processed returns whether slapos node instance processed a request.

  slapgrid writes .timestamp after the buildout and the promises succeed, and
  removes the previous one before. Thus after a promise error there is no
  file, and a file with an older timestamp means that slapgrid did not see the
  request. The timestamp can be more recent than the request: the master
  increases it when the instance publishes connection parameters.
  """
  if exit_code == SLAPGRID_SUCCESS:
    return local_timestamp is not None and local_timestamp >= timestamp
  if exit_code == SLAPGRID_PROMISE_FAIL:
    # Machine.wait_timestamp makes sure that slapgrid saw the request
    return local_timestamp is None or local_timestamp >= timestamp
  return False


class Machine:
  """Machine runs commands as root on a test machine."""

  def __init__(self, logger, private_key, computer_guid, ssh_ip, ssh_host_key):
    self.logger = logger
    self.computer_guid = computer_guid
    self.ssh_ip = ssh_ip
    self.restore_cron = False
    self._private_key = private_key
    key_type, key_string = ssh_host_key.split(' ')[:2]
    self._client = SSHClient()
    self._client.set_missing_host_key_policy(RejectPolicy())
    self._client.get_host_keys().add(
      ssh_ip, key_type,
      PKey.from_type_string(key_type, base64.b64decode(key_string)))

  def run(self, command, timeout=120):
    """run returns the exit code and the output of a shell command."""
    transport = self._client.get_transport()
    if transport is None or not transport.is_active():
      self._client.connect(self.ssh_ip, username='root',
                           pkey=self._private_key, timeout=30,
                           allow_agent=False, look_for_keys=False)
      self._client.get_transport().set_keepalive(30)
    channel = self._client.get_transport().open_session()
    try:
      channel.set_combine_stderr(True)
      channel.settimeout(timeout)
      channel.exec_command(command)
      output = channel.makefile('rb').read().decode(errors='replace')
      return channel.recv_exit_status(), output
    finally:
      channel.close()

  def check(self, command, timeout=120):
    """check returns the output of a command that must succeed."""
    code, output = self.run(command, timeout)
    if code:
      raise RuntimeError('%s: %s: exit code %s\n%s' % (
        self.computer_guid, command, code, output[-4000:]))
    return output.strip()

  def read_file(self, path):
    """read_file returns the content of a file, None if it does not exist."""
    code, output = self.run('cat %s' % shlex.quote(path))
    return None if code else output

  def close(self):
    self._client.close()

  # ---- cron ----

  def stop_cron(self):
    """stop_cron stops cron, and waits until no slapos node command runs.

    A timer starts cron again if the test process is killed."""
    # the midnight rebuild stops cron, and starts cron again at its end: the
    # state of cron is correct only after the rebuild
    self.check('touch %s; flock %s true' % (REBUILD_LOCK, REBUILD_LOCK),
               timeout=BUILD_TIMEOUT)
    timer_active = not self.run(
      'systemctl is-active --quiet %s.timer' % CRON_TIMER)[0]
    cron_active = not self.run('systemctl is-active --quiet cron.service')[0]
    self.restore_cron = timer_active or cron_active
    if self.restore_cron:
      self._remove_cron_timer()
      self.check('systemd-run --quiet --unit=%s --on-active=%s '
                 'systemctl start cron.service' % (
                   CRON_TIMER, CRON_TIMER_DELAY))
    self.check('systemctl stop cron.service')
    self.check("while pgrep -f 'bin/slapos node (software|instance)' "
               "> /dev/null; do sleep 1; done", timeout=BUILD_TIMEOUT)
    self.logger.info('%s: cron is stopped', self.computer_guid)

  def start_cron(self):
    if self.restore_cron:
      self.check('systemctl start cron.service')
      self._remove_cron_timer()
      self.logger.info('%s: cron is started', self.computer_guid)

  def _remove_cron_timer(self):
    self.run('systemctl stop {0}.timer; systemctl reset-failed {0}.service '
             '{0}.timer'.format(CRON_TIMER))

  # ---- software release ----

  def checkout(self, commit):
    """checkout checks out commit in SLAPOS_DIR. It moves no branch, and
    raises an error if a tracked file is modified."""
    git = 'git -C %s ' % SLAPOS_DIR
    modified = self.check(git + 'status --porcelain --untracked-files=no')
    if modified:
      raise RuntimeError('%s: %s has modified files, commit them first:\n%s' % (
        self.computer_guid, SLAPOS_DIR, modified))
    if self.check(git + 'rev-parse HEAD') == commit:
      return
    self.check(git + 'fetch --quiet ' + GIT_REMOTE, timeout=1800)
    if self.run(git + 'cat-file -e %s^{commit}' % commit)[0]:
      raise RuntimeError('%s: commit %s is not in the git remote %s' % (
        self.computer_guid, commit, GIT_REMOTE))
    self.check(git + 'checkout --quiet --detach ' + commit)
    self.logger.info('%s: %s is at %s (detached HEAD)',
                     self.computer_guid, SLAPOS_DIR, commit)

  def check_hash(self, software_url):
    """check_hash raises an error if update-hash changes a file."""
    directory = os.path.dirname(software_url)
    self.check('cd %s && %s/update-hash' % (
      shlex.quote(directory), SLAPOS_DIR))
    git = 'git -C %s ' % SLAPOS_DIR
    modified = self.check(git + 'status --porcelain --untracked-files=no')
    if modified:
      # checkout raises an error for a file that was modified before
      self.check(git + 'checkout -- ' + shlex.quote(
        os.path.join(directory, 'buildout.hash.cfg')))
      raise RuntimeError('%s: the commit has wrong hashes, run update-hash '
                         'and commit:\n%s' % (self.computer_guid, modified))

  def build(self, software_url):
    """build builds a software release. slapos node software also succeeds
    when the master does not list the software release for the machine: the
    time of .completed tells if there was a build."""
    completed = 'stat -c %%Y.%%y %s/%s/.completed' % (
      SOFTWARE_ROOT, hashlib.md5(software_url.encode()).hexdigest())
    before = self.run(completed)
    self.logger.info('%s: build %s', self.computer_guid, software_url)
    t0 = time.time()
    self.check('MAKEFLAGS=-j%s slapos node software --force --only %s' % (
      BUILD_JOBS, shlex.quote(software_url)), timeout=BUILD_TIMEOUT)
    after = self.run(completed)
    if after[0] or after == before:
      raise RuntimeError('%s: %s is not supplied on this machine' % (
        self.computer_guid, software_url))
    self.logger.info('%s: built in %d s', self.computer_guid, time.time() - t0)

  # ---- partitions ----

  def check_no_amarisoft(self, partition):
    """check_no_amarisoft raises an error if an Amarisoft program runs in
    partition."""
    code, output = self.run(
      "pgrep -a -u $(stat -c %%U %s/%s) -f '/(lte(enb|ue|mme|ims|view)"
      "(-avx2)?|sdr_play) '" % (INSTANCE_ROOT, partition))
    if code != 1:
      raise RuntimeError(
        '%s: %s still runs Amarisoft programs. Its software release must have '
        'the parameters that disable them:\n%s' % (
          self.computer_guid, partition, output))

  def amarisoft_processes(self, partition):
    """amarisoft_processes returns {(pid, start time): program} for the
    Amarisoft programs that run in partition. It ignores the checks of a
    configuration (option -d)."""
    output = self.check(
      'ps -ww -o pid=,lstart=,args= -u $(stat -c %%U %s/%s) || true' % (
        INSTANCE_ROOT, partition))
    result = {}
    for line in output.splitlines():
      m = re.match(r'^\s*(\d+) (.{24}) \S*/(lte(?:enb|ue|mme|ims|view))'
                   r'(?:-avx2)? (?!-d )', line)
      if m:
        result[m.group(1), m.group(2)] = m.group(3)
    return result

  def empty_partition(self, partition):
    """empty_partition moves the content of a stopped partition to
    BACKUP_ROOT. It keeps .slapos-resource: slapos node format writes this
    file, and slapgrid also ignores the file when it checks that a partition is
    empty."""
    path = '%s/%s' % (INSTANCE_ROOT, partition)
    backup = '%s/%s' % (BACKUP_ROOT, partition)
    t0 = time.time()
    while True:
      code, output = self.run('pgrep -a -u $(stat -c %%U %s)' % path)
      if code == 1:
        break
      # the jobs of the cron of the partition continue when its cron stops
      if time.time() - t0 > STOP_TIMEOUT:
        raise RuntimeError('%s: programs run in %s:\n%s' % (
          self.computer_guid, partition, output))
      time.sleep(1)
    self.check(
      'set -e; install -d -m 700 {root}; rm -rf {backup}; mkdir {backup}; '
      'find {path} -mindepth 1 -maxdepth 1 ! -name .slapos-resource '
      '-exec mv -t {backup} {{}} +'.format(
        root=BACKUP_ROOT, backup=backup, path=path), timeout=600)
    content = self.check('ls -A %s' % path)
    if content != '.slapos-resource':
      raise RuntimeError('%s: %s is not empty: %s' % (
        self.computer_guid, partition, content))

  def restore_partition(self, partition):
    """restore_partition replaces the content of a stopped partition with the
    content that empty_partition moved. The previous content goes to
    <partition>.failed in BACKUP_ROOT."""
    self.check(
      'set -e; [ -e {backup}/buildout.cfg ]; '
      'rm -rf {backup}.failed; mkdir {backup}.failed; '
      'find {path} -mindepth 1 -maxdepth 1 ! -name .slapos-resource '
      '-exec mv -t {backup}.failed {{}} +; '
      'find {backup} -mindepth 1 -maxdepth 1 -exec mv -t {path} {{}} +; '
      'rmdir {backup}'.format(
        backup='%s/%s' % (BACKUP_ROOT, partition),
        path='%s/%s' % (INSTANCE_ROOT, partition)), timeout=600)

  def delete_backup(self, partition):
    self.check('rm -rf %s/%s' % (BACKUP_ROOT, partition), timeout=600)

  def wait_download(self, partition):
    """wait_download waits until download-amarisoft does not run.
    slapos node instance starts it, and does not wait for its end."""
    t0 = time.time()
    while True:
      # supervisorctl status fails if the program does not run
      output = self.run('slapos node supervisorctl status '
                        '%s:download-amarisoft' % partition)[1]
      if re.search(r'\b(EXITED|STOPPED|FATAL)\b', output):
        return
      if time.time() - t0 > DOWNLOAD_TIMEOUT:
        raise TimeoutError('%s: download-amarisoft of %s: %s' % (
          self.computer_guid, partition, output))
      time.sleep(1)

  def download_log(self, partition):
    return self.read_file('%s/%s/.%s_download-amarisoft.log' % (
      INSTANCE_ROOT, partition, partition)) or ''

  def timestamp(self, partition):
    """timestamp returns the timestamp of the last request that slapgrid
    processed with success, None if there is none."""
    content = self.read_file('%s/%s/.timestamp' % (INSTANCE_ROOT, partition))
    return int(content) if content and content.strip() else None

  def wait_timestamp(self, partition_dict, timeout=300):
    """wait_timestamp waits until the master gives the timestamps of
    partition_dict to this machine, with the call that slapgrid uses. This
    answer is some seconds late after a request. Before, slapgrid processes
    the previous parameters, or does nothing."""
    path = '/run/simpleran-e2e-wait-timestamp.py'
    self.check('printf %%s %s > %s' % (
      shlex.quote(WAIT_TIMESTAMP_SCRIPT), path))
    cfg = '/etc/opt/slapos/slapos.cfg'
    self.check(
      'get() { sed -n "s/^$1 *= *//p" %s | head -n 1; }; '
      'slapos console --cfg %s -u "$(get master_url)" -k "$(get key_file)" '
      '-c "$(get cert_file)" %s %s %s %s' % (
        cfg, cfg, path, shlex.quote(self.computer_guid), timeout,
        ' '.join('%s=%s' % i for i in partition_dict.items())), timeout + 60)

  def process(self, partition_list, *args):
    """process runs slapos node instance, and returns its exit code and its
    output."""
    t0 = time.time()
    while True:
      code, output = self.run('slapos node instance --only %s %s' % (
        ','.join(partition_list), ' '.join(args)), APPLY_TIMEOUT)
      if code != SLAPGRID_ALREADY_RUNNING:
        return code, output
      if time.time() - t0 > APPLY_TIMEOUT:
        raise TimeoutError('%s: another slapos node runs' % self.computer_guid)
      time.sleep(1)


class SimpleranTestCase(e2e.EndToEndTestCase):

  required_parameters = ('simpleran_commit', 'ssh_private_key', 'machines')
  # wait for the monitor frontends of the instances before the tests
  check_frontend = True

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    cls.load_parameters()
    cls.machines = {}
    # {instance name: (last request applied, promises checked)}
    cls._applied = {}
    cls._host_guid = {}
    private_key = Ed25519Key.from_private_key(StringIO(cls.ssh_private_key))
    machine_list = cls.machines_parameter
    for m in machine_list:
      machine = Machine(cls.logger, private_key, **m)
      cls.machines[machine.computer_guid] = machine
      cls.addClassCleanup(machine.close)
    try:
      cls.prepare_machines()
    except Exception as e:
      cls.logger.error('Error during setup: %s', e)
      raise

  @classmethod
  def tearDownClass(cls):
    # super().tearDownClass destroys the requested instances: keep them
    pass

  @classmethod
  def load_parameters(cls):
    """load_parameters sets each test parameter as an attribute of the
    class. The values can be secrets: the log has only the names."""
    with open(os.environ['SLAPOS_E2E_TEST_PARAMETER_FILE']) as f:
      parameter_dict = json.load(f)
    cls.logger.info('Test parameters: %s', ', '.join(parameter_dict))
    missing = [k for k in cls.required_parameters if not parameter_dict.get(k)]
    if missing:
      raise ValueError('missing test parameters: ' + ', '.join(missing))
    if not re.match('^[0-9a-f]{40}$', parameter_dict['simpleran_commit']):
      raise ValueError('simpleran_commit is not a full commit hash')
    machines = parameter_dict.pop('machines')
    cls.machines_parameter = \
      json.loads(machines) if isinstance(machines, str) else machines
    for key, value in parameter_dict.items():
      setattr(cls, key, value)

  @classmethod
  def initial_requests(cls):
    """initial_requests returns the first requests of the test. They name all
    the instances of the test."""
    raise NotImplementedError

  @classmethod
  def prepare_machines(cls):
    request_list = cls.initial_requests()
    test_names = {r['name'] for r in request_list}
    for machine in cls.machines.values():
      guid = machine.computer_guid
      instance_list = cls.rpc('slapos.allDocs.v0.compute_node_instance_list',
                              computer_guid=guid)['result_list']
      for i in instance_list:
        cls.logger.info('%s: %s is %s, %s', guid, i['compute_partition_id'],
                        i['title'], i['state'])

      cls.addClassCleanup(machine.start_cron)
      machine.stop_cron()

      machine.checkout(cls.simpleran_commit)

      disable_list = []
      partition_list = []
      for i in instances_to_disable(instance_list, test_names):
        info = cls.rpc('slapos.get.v0.software_instance',
                       instance_guid=i['instance_guid'])
        if info['root_instance_title'] != info['title']:
          # only its parent can change its parameters
          cls.logger.warning('%s: cannot disable %s', guid, info['title'])
          continue
        disable_list.append(cls._disable_request_of(info))
        partition_list.append(i['compute_partition_id'])

      software_url_list = sorted({
        r['software_url'] for r in request_list
        if r['computer_guid'] == guid})
      for software_url in software_url_list:
        if not software_url.startswith(SLAPOS_DIR + '/'):
          raise ValueError('%s is not in %s' % (software_url, SLAPOS_DIR))
      # the build of an instance to disable can be too old for the parameters
      # that disable it
      software_url_list += sorted({
        r['software_url'] for r in disable_list
        if r['software_url'].startswith(SLAPOS_DIR + '/')
      } - set(software_url_list))
      for software_url in software_url_list:
        machine.check_hash(software_url)
        machine.build(software_url)

      cls.request_and_apply(disable_list, force=True, check_promise=False)
      for partition in partition_list:
        machine.check_no_amarisoft(partition)
    # The software release can change without a change of the parameters. Each
    # test applies its own parameters, and then checks the promises.
    result = cls.request_and_apply(request_list, force=True,
                                   check_promise=False)
    if cls.check_frontend:
      for name, connection_dict in result.items():
        cls.wait_frontend(name, connection_dict)

  @classmethod
  def wait_frontend(cls, name, connection_dict):
    """wait_frontend waits until the monitor frontend of an instance works.
    After an instance goes from stopped to started, its frontends answer 404
    for some minutes, and the promises that check them fail."""
    url = connection_dict.get('URL.monitor-base') or \
      connection_dict.get('monitor-base-url')
    if not url:
      return
    t0 = time.time()
    while True:
      try:
        # the monitor asks for a password
        status = requests.get(url, timeout=30).status_code
        if status in (200, 401):
          break
      except requests.RequestException as e:
        status = type(e).__name__
      if time.time() - t0 > FRONTEND_TIMEOUT:
        raise TimeoutError('the monitor frontend of %s answers %s' % (
          name, status))
      time.sleep(5)
    cls.logger.info('%s: frontend ready after %d s', name, time.time() - t0)

  # ---- SlapOS master ----

  @classmethod
  def rpc(cls, command, **args):
    """rpc calls a command of the JSON-RPC API of the SlapOS master."""
    if not hasattr(cls, '_rpc_session'):
      configp = configparser.ConfigParser()
      configp.read(os.environ['SLAPOS_E2E_TEST_CLIENT_CFG'])
      cls._master_url = configp['slapos']['master_url'].rstrip('/')
      cls._rpc_session = requests.Session()
      cls._rpc_session.cert = (configp['slapconsole']['cert_file'],
                               configp['slapconsole']['key_file'])
    for attempt in range(5):
      try:
        r = cls._rpc_session.post('%s/%s' % (cls._master_url, command),
                                  json=args, timeout=120)
        # the commands are idempotent, the master can fail for a short time
        if r.status_code < 500:
          break
        error = 'HTTP status %s' % r.status_code
      except requests.RequestException as e:
        error = type(e).__name__
      cls.logger.info('%s: %s, attempt %d', command, error, attempt + 1)
      time.sleep(5)
    else:
      raise RuntimeError('%s: %s' % (command, error))
    if r.status_code >= 400:
      raise RuntimeError('%s: %s' % (command, r.text[:1000]))
    return r.json()

  @classmethod
  def get_instance(cls, name):
    """get_instance returns an instance, None if it does not exist."""
    try:
      return cls.rpc('slapos.get.v0.instance_tree', title=name)
    except RuntimeError as e:
      if 'INSTANCE-TREE-NOT-FOUND' in str(e):
        return None
      raise

  @classmethod
  def connection_parameters(cls, name):
    return unwrap(cls.get_instance(name)['connection_parameters'])

  @classmethod
  def _request_of(cls, info, state):
    """_request_of returns the request that changes only the state of an
    instance."""
    return {
      'name': info['title'],
      'software_url': info['software_release_uri'],
      'software_type': info['software_type'],
      'parameters': info['parameters'],
      'shared': info['shared'],
      'computer_guid': info['computer_guid'],
      'state': state,
    }

  @classmethod
  def _disable_request_of(cls, info):
    """_disable_request_of returns the request that stops the Amarisoft
    programs of an instance. The instance stays started."""
    request = cls._request_of(info, 'started')
    request['parameters'] = {'_': json.dumps(disabled_parameters(
      info['software_release_uri'], info['software_type'],
      unwrap(info['parameters'])))}
    return request

  @classmethod
  def existing_request(cls, name, parameters=None, state='started'):
    """existing_request returns a request for an instance that exists, with
    its software release and its computer. Without parameters, it keeps the
    parameters of the instance."""
    info = cls.get_instance(name)
    if info is None:
      raise ValueError('instance %s does not exist' % name)
    request = cls._request_of(info, state)
    if parameters is not None:
      request['parameters'] = {'_': json.dumps(parameters)}
    return request

  @classmethod
  def _send_request(cls, request):
    """_send_request sends a request to the master, and returns the partition
    and the timestamp of the request.

    The answer to the request has the timestamp of the previous request. Thus
    the timestamp comes from the instance, when it has the parameters and the
    state of the request."""
    args = {
      'title': request['name'],
      'software_release_uri': request['software_url'],
      'software_type': request['software_type'],
      'parameters': request['parameters'],
      'shared': request.get('shared', False),
      'state': request['state'],
      'sla_parameters': {'computer_guid': request['computer_guid']},
    }
    cls.rpc('slapos.post.v0.software_instance', **args)
    t0 = time.time()
    while True:
      info = cls.get_instance(request['name']) or {}
      if info.get('compute_partition_id') and \
          info['state'] == request['state'] and \
          info['software_release_uri'] == request['software_url'] and \
          unwrap(info['parameters']) == unwrap(request['parameters']):
        return info['compute_partition_id'], info['processing_timestamp']
      if time.time() - t0 > 120:
        raise TimeoutError('%s: the master does not have the request, or '
                           'there is no partition' % request['name'])
      time.sleep(1)

  @classmethod
  def _wait_host_timestamp(cls, computer_guid, partition, timestamp):
    """_wait_host_timestamp waits until the host of a shared instance has the
    request of the shared instance: the master finds the shared instances of a
    host in its catalog, some time after the request."""
    if (computer_guid, partition) not in cls._host_guid:
      for i in cls.rpc('slapos.allDocs.v0.compute_node_instance_list',
                       computer_guid=computer_guid)['result_list']:
        cls._host_guid[computer_guid, i['compute_partition_id']] = \
          i['instance_guid']
    instance_guid = cls._host_guid[computer_guid, partition]
    t0 = time.time()
    while True:
      host = cls.rpc('slapos.get.v0.software_instance',
                     instance_guid=instance_guid)['processing_timestamp']
      if host >= timestamp:
        return host
      if time.time() - t0 > 300:
        raise TimeoutError('%s: the host in %s does not have the request of '
                           'its shared instance' % (computer_guid, partition))
      time.sleep(1)

  # ---- requests ----

  @classmethod
  def request_and_apply(cls, request_list, check_promise=True, force=False,
                        promise_timeout=PROMISE_TIMEOUT):
    """request_and_apply sends requests to the master, and processes the
    partitions on the machines at once. It returns the connection parameters
    by instance name.

    request_list: requests, see existing_request. A request that is the same
      as the last one for the instance is skipped.
    check_promise: wait until the promises of the instances pass
    force: process the partitions also if nothing changed
    """
    t0 = time.time()
    if isinstance(request_list, dict):
      request_list = [request_list]
    # {computer_guid: {partition: timestamp}}
    todo = {}
    done = []
    for request in request_list:
      name = request['name']
      key = json.dumps(request, sort_keys=True)
      if not force and cls._applied.get(name) in (
          (key, True), (key, check_promise)):
        continue
      cls._applied.pop(name, None)
      guid = request['computer_guid']
      partition, timestamp = cls._send_request(request)
      if request.get('shared'):
        timestamp = cls._wait_host_timestamp(guid, partition, timestamp)
      partition_dict = todo.setdefault(guid, {})
      partition_dict[partition] = max(partition_dict.get(partition, 0),
                                      timestamp)
      done.append((name, (key, check_promise)))

    for guid, partition_dict in todo.items():
      cls._apply(cls.machines[guid], partition_dict, force, check_promise,
                 promise_timeout)
    cls._applied.update(done)
    if done:
      cls.logger.info('applied in %.1f s: %s', time.time() - t0,
                      ', '.join(name for name, _ in done))
    return {r['name']: cls.connection_parameters(r['name'])
            for r in request_list}

  @classmethod
  def _apply(cls, machine, partition_dict, force, check_promise,
             promise_timeout):
    """_apply runs slapos node instance until it processed the timestamps of
    partition_dict, and until the promises pass if check_promise is true.

    While a promise fails, each slapos node instance also starts the services
    that exited: amarisoft-stats exits if it starts before lteenb is ready."""
    guid = machine.computer_guid
    machine.wait_timestamp(partition_dict)
    if force:
      # with --force, slapgrid keeps the old file after a promise error
      machine.check('rm -f ' + ' '.join(
        '%s/%s/.timestamp' % (INSTANCE_ROOT, p) for p in partition_dict))
    t0 = time.time()
    args = ['--force'] if force else []
    todo = dict(partition_dict)
    count = 0
    previous_failed = ''
    while True:
      code, output = machine.process(list(todo), *args)
      count += 1
      args = []
      failed = ', '.join(sorted(set(
        '%s %s' % i for i in re.findall(
          r"(\S+)\[[^]]*\]: Promise '([^']+)' failed", output))))
      if failed != previous_failed:
        cls.logger.info('%s: run %d, failed promises: %s', guid, count,
                        failed or 'none')
        previous_failed = failed
      if code not in (SLAPGRID_SUCCESS, SLAPGRID_PROMISE_FAIL):
        raise RuntimeError('%s: slapos node instance: exit code %s\n%s' % (
          guid, code, output[-4000:]))
      accept = SLAPGRID_SUCCESS if check_promise else code
      todo = {p: timestamp for p, timestamp in todo.items()
              if not is_processed(accept, machine.timestamp(p), timestamp)}
      if not todo:
        if count > 1:
          cls.logger.info('%s: slapos node instance ran %d times', guid, count)
        return
      if time.time() - t0 > promise_timeout:
        # slapgrid logs the failed promises again at the end of its output
        raise AssertionError(
          '%s: request not processed by %s, or promise failed, for %d s:\n%s' % (
            guid, ', '.join(todo), promise_timeout,
            '\n'.join(output.strip().splitlines()[-5:])))
      time.sleep(1)


class DownloadAmarisoftTest:
  """DownloadAmarisoftTest has the tests of download-amarisoft.py, the script
  that installs the Amarisoft programs, their capabilities, their license and
  the FPGA file in a partition. It is a mixin of SimpleranTestCase.

  slapos node instance starts the script and does not wait for its end. Thus an
  error of the script is only in its log, and in the promises of the next
  slapos node instance."""

  # number of slapos node instance --force, and seconds between them
  force_count = 4
  force_interval = 5

  def download_amarisoft_requests(self):
    """download_amarisoft_requests returns the requests of the instances to
    check, with parameters that start their Amarisoft programs."""
    raise NotImplementedError

  def _setup_download_amarisoft(self):
    """_setup_download_amarisoft applies the requests, and returns them with
    [(software type, machine, partition)]."""
    request_list = self.download_amarisoft_requests()
    self.request_and_apply(request_list)
    return request_list, self._partitions_of(request_list)

  def _partitions_of(self, request_list):
    result = []
    for r in request_list:
      if not r.get('shared'):
        info = self.get_instance(r['name'])
        result.append((r['software_type'], self.machines[r['computer_guid']],
                       info['compute_partition_id']))
    return result

  def _state(self, partition_list):
    """_state returns what must not change when slapos node instance runs
    again: the processes, the programs and the licenses."""
    state = {}
    for software_type, machine, partition in partition_list:
      directory = AMARISOFT_PROGRAMS[software_type][0]
      state[partition] = {
        'processes': machine.amarisoft_processes(partition),
        'files': machine.check(
          "cd %s/%s/bin; stat -L -c '%%n %%i %%y' [0-9]*/%s/lte*; "
          "find amarisoft-licenses -type f -printf '%%p %%i %%t\\n' | sort" % (
            INSTANCE_ROOT, partition, directory)),
      }
    return state

  def _check_programs_run(self, partition_list):
    for software_type, machine, partition in partition_list:
      programs = machine.amarisoft_processes(partition)
      self.assertEqual(
        sorted(programs.values()), sorted(AMARISOFT_PROGRAMS[software_type][2]),
        '%s: unexpected Amarisoft programs: %s' % (partition, programs))

  def _process(self, partition_list):
    """_process runs slapos node instance --force, waits for the end of
    download-amarisoft, and returns the exit code of slapos node instance and
    the new lines in the log of download-amarisoft, by partition."""
    log = {p: m.download_log(p) for _, m, p in partition_list}
    code_dict = {}
    for machine in {id(m): m for _, m, _ in partition_list}.values():
      code_dict[machine.computer_guid] = machine.process(
        [p for _, m, p in partition_list if m is machine], '--force')
    new_log = {}
    for _, machine, partition in partition_list:
      machine.wait_download(partition)
      text = machine.download_log(partition)
      previous = log[partition]
      # supervisord can rotate the log
      new_log[partition] = \
        text[len(previous):] if text.startswith(previous) else text
    return code_dict, new_log

  def _check_log(self, log_dict):
    for partition, text in log_dict.items():
      self.assertNotRegex(text, r'(?m)^(Traceback|Error)',
                          '%s: download-amarisoft failed' % partition)

  def _check_promises(self, code_dict, request_list):
    """_check_promises waits until the promises pass: after an installation,
    the frontends can fail for a short time."""
    for guid, (code, output) in code_dict.items():
      self.assertIn(code, (SLAPGRID_SUCCESS, SLAPGRID_PROMISE_FAIL),
                    '%s: slapos node instance: exit code %s\n%s' % (
                      guid, code, output[-3000:]))
    if any(code for code, _ in code_dict.values()):
      self.request_and_apply(request_list, force=True)

  def _restore(self, request_list, partition_list):
    self.logger.info('The installation failed: restore %s', ', '.join(
      p for _, _, p in partition_list))
    self._stop(request_list)
    for _, machine, partition in partition_list:
      machine.restore_partition(partition)
    self.request_and_apply(request_list, force=True, check_promise=False)

  def _stop(self, request_list):
    self.request_and_apply(
      [dict(r, state='stopped') for r in request_list if not r.get('shared')],
      check_promise=False)

  def test_download_amarisoft_1_install(self):
    """Install the instances in empty partitions."""
    request_list, partition_list = self._setup_download_amarisoft()
    self._stop(request_list)
    moved = []
    try:
      for i in partition_list:
        i[1].empty_partition(i[2])
        moved.append(i)
      # The first slapos node instance starts the download. The next ones start
      # the Amarisoft programs, when the download is complete.
      self.request_and_apply(request_list, force=True,
                             promise_timeout=INSTALL_TIMEOUT)
      for i in partition_list:
        i[1].wait_download(i[2])
        self._check_install(*i)
      self._check_programs_run(partition_list)
    except BaseException:
      # the other tests need instances that work
      self._restore(request_list, moved)
      raise
    for _, machine, partition in partition_list:
      machine.delete_backup(partition)

  def _check_install(self, software_type, machine, partition):
    directory, capabilities, _ = AMARISOFT_PROGRAMS[software_type]
    path = '%s/%s' % (INSTANCE_ROOT, partition)
    self._check_log({partition: machine.download_log(partition)})

    output = machine.check('getcap -r %s/bin' % path)
    self.logger.info('%s: %s', partition, output)
    current = parse_getcap(output)
    for program, expected in capabilities.items():
      self.assertEqual(current.get(program), expected,
                       '%s: wrong capabilities of %s: %s' % (
                         partition, program, output))

    file_list = machine.check(
      "cd %s/bin; find -L . -maxdepth 3 -type f -size +0 "
      "\\( -path './[0-9]*/%s/*' -o -path './fpga-*' -o "
      "-path './amarisoft-licenses/*' \\)" % (path, directory)).splitlines()
    for program in set(capabilities) | AMARISOFT_PROGRAMS[software_type][2]:
      self.assertTrue(
        [f for f in file_list if f.endswith('/%s/%s' % (directory, program))],
        '%s: %s is missing' % (partition, program))
    command = machine.read_file(path + '/etc/run/download-amarisoft')
    if software_type != 'core-network':
      # this argument is 1 for the SDR100 boards: they use the unpatched
      # Amarisoft build, and keep their own FPGA file
      sdr100 = re.search(r'\b([01])\s+%s\b' % software_type, command).group(1)
      self.assertEqual(
        len([f for f in file_list if f.endswith('/fpga.bin')]),
        0 if sdr100 == '1' else 1, '%s: wrong FPGA files' % partition)
    empty = machine.check(
      'find %s/bin/amarisoft-licenses -type f -size 0' % path)
    self.assertFalse(empty, '%s: empty license' % partition)
    self._check_no_temporary_file(machine, partition)

  def _check_no_temporary_file(self, machine, partition):
    left = machine.check(
      "cd %s/%s/bin; find . amarisoft-licenses -maxdepth 1 "
      "\\( -name '.download-*' -o -name '*.old' -o -name '.*.tmp' \\)" % (
        INSTANCE_ROOT, partition))
    self.assertFalse(left, '%s: temporary files' % partition)

  def test_download_amarisoft_2_no_restart(self):
    """slapos node instance does not restart the Amarisoft programs, and does
    not replace the programs and the licenses."""
    request_list, partition_list = self._setup_download_amarisoft()
    for _, machine, partition in partition_list:
      machine.wait_download(partition)
    self._check_programs_run(partition_list)
    state = self._state(partition_list)
    for i in range(self.force_count):
      time.sleep(self.force_interval)
      code_dict, log_dict = self._process(partition_list)
      self._check_log(log_dict)
      self._check_promises(code_dict, request_list)
      self.assertEqual(self._state(partition_list), state,
                       'changed by slapos node instance, run %d' % (i + 1))

  def test_download_amarisoft_3_next_check(self):
    """One hour after the download, the script looks for a new version. It
    downloads nothing if there is no new version, and then waits one hour
    again."""
    request_list, partition_list = self._setup_download_amarisoft()
    for _, machine, partition in partition_list:
      machine.wait_download(partition)
    state = self._state(partition_list)
    for _, machine, partition in partition_list:
      machine.check(
        'for f in %s/%s/bin/*/download_time; do '
        'echo -n $(($(date +%%s) - 7200)) > $f; done' % (
          INSTANCE_ROOT, partition))
    code_dict, log_dict = self._process(partition_list)
    self._check_log(log_dict)
    self._check_promises(code_dict, request_list)
    self.assertEqual(self._state(partition_list), state,
                     'download without new version')
    for _, machine, partition in partition_list:
      old = machine.check(
        'for f in %s/%s/bin/*/download_time; do '
        '[ $(($(date +%%s) - $(cat $f))) -lt 3600 ] || echo $f; done' % (
          INSTANCE_ROOT, partition))
      self.assertFalse(old, 'the script looks for a new version at each run')

  def test_download_amarisoft_4_power_cut(self):
    """The script repairs the directories that a power cut leaves between the
    two renames that install a new version."""
    request_list, partition_list = self._setup_download_amarisoft()
    for _, machine, partition in partition_list:
      machine.wait_download(partition)
    state = self._state(partition_list)
    for _, machine, partition in partition_list:
      machine.check(
        'set -e; cd %s/%s/bin; '
        'for d in [0-9]*.* fpga-*; do [ ! -d $d ] || mv $d $d.old; done; '
        'mkdir .download-e2e; touch .download-e2e/file '
        'amarisoft-licenses/.e2e.key.tmp; '
        'chown -R --reference=. .download-e2e '
        'amarisoft-licenses/.e2e.key.tmp' % (INSTANCE_ROOT, partition))
    # the first run starts the script, which repairs the directories
    _, log_dict = self._process(partition_list)
    self._check_log(log_dict)
    for _, machine, partition in partition_list:
      self._check_no_temporary_file(machine, partition)
    code_dict, log_dict = self._process(partition_list)
    self._check_log(log_dict)
    self._check_promises(code_dict, request_list)
    self.assertEqual(self._state(partition_list), state,
                     'changed after a power cut')
