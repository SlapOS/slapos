##############################################################################
#
# Copyright (c) 2026 Nexedi SA and Contributors. All Rights Reserved.
#
# WARNING: This program as such is intended to be used by professional
# programmers who take the whole responsibility of assessing all potential
# consequences resulting from its eventual inadequacies and bugs
# End users who are looking for a ready-to-use solution with commercial
# guarantees and support are strongly adviced to contract a Free Software
# Service Company
#
# This program is Free Software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 3
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 59 Temple Place - Suite 330, Boston, MA  02111-1307, USA.
#
##############################################################################


import ast
import base64
import contextlib
import datetime
import ipaddress
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse

import dns.exception
import dns.flags
import dns.message
import dns.query
import dns.rcode
import dns.rdatatype
import dns.tsig
import dns.tsigkeyring
import dns.update
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from slapos.testing.testcase import makeModuleSetUpAndTestCaseClass
from slapos.testing.utils import findFreeTCPPort

setUpModule, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', 'software.cfg')))

DCV_ZONE = 'dcv.example.net'
DCV_NAMESERVER_DICT = {
  # one computer in tests: the nameservers share the IPs, so not the port
  'ns1.example.net': {'port': 5354, 'ipv4': '192.0.2.1', 'ipv6': '2001:db8::1'},
  'ns2.example.net': {'port': 5355, 'ipv6': '2001:db8::2'},
}
DCV_TXT_NAME = 'check.example.com'
DCV_ISSUED_NAME_LIST = ['issue.example.com', 'wild.example.com']
# with a certificate for the name alone, which the node orders again
DCV_NAME_ONLY_NAME = 'name-only.example.com'
# owner CNAME by name, None for no CNAME: the node must not order these
DCV_SKIPPED_NAME_DICT = {
  'missing.example.com': None,
  'wrong.example.com': 'wrong.example.com.other.example.net',
}
# with the owner CNAME, but the ACME server refuses to issue for it
DCV_REFUSED_NAME = 'refused.example.com'


def makeSelfSignedCertificate(general_name, certificate_path, key_path):
  key = ec.generate_private_key(ec.SECP256R1())
  name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'pebble')])
  now = datetime.datetime.now(datetime.timezone.utc)
  certificate = x509.CertificateBuilder().subject_name(name).issuer_name(
    name).public_key(key.public_key()).serial_number(
    x509.random_serial_number()).not_valid_before(
    now - datetime.timedelta(days=1)).not_valid_after(
    now + datetime.timedelta(days=30)).add_extension(
    x509.SubjectAlternativeName([general_name]),
    critical=False).sign(key, hashes.SHA256())
  with open(certificate_path, 'wb') as f:
    f.write(certificate.public_bytes(serialization.Encoding.PEM))
  with open(key_path, 'wb') as f:
    f.write(key.private_bytes(
      serialization.Encoding.PEM,
      serialization.PrivateFormat.PKCS8,
      serialization.NoEncryption()))


class TestDcv(SlapOSInstanceTestCase):
  __partition_reference__ = 'dcv'

  @classmethod
  def setUpClass(cls):
    # pebble validates against ns1, so it must run before the instance
    cls.pebble_directory = tempfile.mkdtemp()
    cls.startPebble()
    try:
      super().setUpClass()
    except BaseException:
      cls.stopPebble()
      raise

  @classmethod
  def tearDownClass(cls):
    try:
      super().tearDownClass()
    finally:
      cls.stopPebble()

  @classmethod
  def startPebble(cls):
    ip = cls._ipv4_address
    port = findFreeTCPPort(ip)
    certificate = os.path.join(cls.pebble_directory, 'cert.pem')
    key = os.path.join(cls.pebble_directory, 'key.pem')
    makeSelfSignedCertificate(
      x509.IPAddress(ipaddress.ip_address(ip)), certificate, key)
    with open(certificate) as f:
      cls.pebble_certificate = f.read()
    config = os.path.join(cls.pebble_directory, 'pebble.json')
    with open(config, 'w') as f:
      json.dump({'pebble': {
        'listenAddress': '%s:%s' % (ip, port),
        'managementListenAddress': '%s:%s' % (ip, findFreeTCPPort(ip)),
        'certificate': certificate,
        'privateKey': key,
        'httpPort': findFreeTCPPort(ip),
        'tlsPort': findFreeTCPPort(ip),
        'externalAccountBindingRequired': False,
        'domainBlocklist': [DCV_REFUSED_NAME],
      }}, f)
    cls.pebble_directory_url = 'https://%s:%s/dir' % (ip, port)
    # the test runner provides pebble, as only this test needs it
    pebble = shutil.which('pebble')
    if pebble is None:
      raise RuntimeError('pebble is not in PATH')
    cls.pebble_log = open(os.path.join(cls.pebble_directory, 'pebble.log'), 'w')
    cls.pebble = subprocess.Popen(
      [pebble, '-config', config, '-dnsserver',
       '%s:%s' % (ip, DCV_NAMESERVER_DICT['ns1.example.net']['port'])],
      stdout=cls.pebble_log, stderr=subprocess.STDOUT,
      env=dict(os.environ, PEBBLE_VA_NOSLEEP='1', PEBBLE_WFE_NONCEREJECT='0'))

  @classmethod
  def stopPebble(cls):
    cls.pebble.terminate()
    cls.pebble.wait()
    cls.pebble_log.close()
    shutil.rmtree(cls.pebble_directory)

  @classmethod
  def getInstanceSoftwareType(cls):
    return 'dcv'

  @classmethod
  def getInstanceParameterDict(cls):
    return {'_': json.dumps({
      'zone': DCV_ZONE,
      'nameserver-dict': DCV_NAMESERVER_DICT,
      'acme-directory-url': cls.pebble_directory_url,
      'acme-ca-certificate': cls.pebble_certificate,
      'acme-propagation-wait': 1,
      'cname-resolver': '%s:%s' % (
        cls._ipv4_address, DCV_NAMESERVER_DICT['ns1.example.net']['port']),
    })}

  @classmethod
  def getSlaveParameterDictDict(cls):
    slave_dict = {DCV_TXT_NAME: {'name': DCV_TXT_NAME, 'txt': ['dcv-test']}}
    for name in DCV_ISSUED_NAME_LIST + sorted(DCV_SKIPPED_NAME_DICT) + [
        DCV_REFUSED_NAME, DCV_NAME_ONLY_NAME]:
      slave_dict[name] = {'name': name}
    return slave_dict

  @classmethod
  def requestDefaultInstance(cls, state='started'):
    default_instance = super().requestDefaultInstance(state=state)
    cls.requestSlaves()
    return default_instance

  @classmethod
  def requestSlaves(cls):
    return {
      reference: cls.slap.request(
        software_release=cls.getSoftwareURL(),
        software_type='dcv',
        partition_reference=reference,
        partition_parameter_kw={'_': json.dumps(parameter_dict)},
        shared=True)
      for reference, parameter_dict in cls.getSlaveParameterDictDict().items()}

  def getConnectionParameterDict(self):
    return json.loads(
      self.computer_partition.getConnectionParameterDict()['_'])

  def getNameserverList(self):
    connection_dict = self.getConnectionParameterDict()
    return [(connection_dict['%s-ipv6' % host],
             int(connection_dict['%s-port' % host]))
            for host in sorted(DCV_NAMESERVER_DICT)]

  def query(self, name, rdtype, nameserver):
    ip, port = nameserver
    return dns.query.udp(
      dns.message.make_query(name, rdtype), ip, port=port, timeout=5)

  def getTsigKeyring(self):
    with open(os.path.join(
        self.computer_partition_root_path, 'etc', 'dcv-update.json')) as f:
      config = json.load(f)
    return (dns.tsigkeyring.from_text(
      {config['tsig-key-name']: config['tsig-secret']}),
      config['tsig-key-name'])

  def test_connection_parameter(self):
    connection_dict = self.getConnectionParameterDict()
    self.assertEqual(DCV_ZONE, connection_dict['zone'])
    for host, nameserver in DCV_NAMESERVER_DICT.items():
      self.assertEqual(
        str(nameserver['port']), str(connection_dict['%s-port' % host]))
    self.assertEqual('\n'.join([
      '%s. NS ns1.example.net.' % DCV_ZONE,
      '%s. NS ns2.example.net.' % DCV_ZONE,
      'ns1.example.net. A 192.0.2.1',
      'ns1.example.net. AAAA 2001:db8::1',
      'ns2.example.net. AAAA 2001:db8::2',
    ]), connection_dict['parent-record'])

  def runNode(self):
    result = subprocess.run(
      [os.path.join(self.computer_partition_root_path, 'bin', 'dcv-node'),
       '--wait'],
      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
      universal_newlines=True)
    self.assertEqual(0, result.returncode, result.stdout)

  def getSlaveConnectionDictDict(self):
    return {
      reference: json.loads(slave.getConnectionParameterDict()['_'])
      for reference, slave in self.requestSlaves().items()}

  def test_slave_connection_parameter(self):
    self.runNode()
    for reference, connection_dict in self.getSlaveConnectionDictDict(
        ).items():
      base = reference
      # the problems depend on the owner zone, see test_node
      connection_dict.pop('#error', None)
      self.assertIn(
        connection_dict.pop('cname-status'), ('ok', 'missing', 'wrong'))
      self.assertEqual({
        'challenge-name': '_acme-challenge.%s' % base,
        'cname-target': '%s.%s' % (base, DCV_ZONE),
        'cname-record': '_acme-challenge.%s. CNAME %s.%s.' % (
          base, base, DCV_ZONE),
      }, connection_dict)

  def test_wildcard_name_refused(self):
    # the certificate of a name covers its wildcard
    def request(state='started'):
      return self.slap.request(
        software_release=self.getSoftwareURL(),
        software_type='dcv',
        partition_reference='star',
        partition_parameter_kw={
          '_': json.dumps({'name': '*.star.example.com'})},
        shared=True, state=state)
    request()
    try:
      # the node knows the shared instances of the last processing
      self.waitForInstance()
      self.runNode()
      self.assertIn('#error', json.loads(
        request().getConnectionParameterDict()['_']))
    finally:
      request('destroyed')

  def getTxtList(self, name, nameserver):
    answer = self.query('%s.%s' % (name, DCV_ZONE), 'TXT', nameserver).answer
    return [rdata.to_text() for rrset in answer for rdata in rrset]

  def test_shared_instance_removed(self):
    name = 'removed.example.com'
    def request(state='started'):
      return self.slap.request(
        software_release=self.getSoftwareURL(),
        software_type='dcv',
        partition_reference=name,
        partition_parameter_kw={
          '_': json.dumps({'name': name, 'txt': ['removed']})},
        shared=True, state=state)
    state_path = os.path.join(
      self.computer_partition_root_path, 'var', 'dcv-state.json')
    database = os.path.join(
      self.computer_partition_root_path, 'var', 'dcv-published.sqlite')
    def getPublishedNameList():
      with contextlib.closing(sqlite3.connect(database)) as db:
        return [json.loads(parameters)['name'] for parameters, in db.execute(
          'SELECT json_parameters FROM instance')]

    request()
    try:
      self.waitForInstance()
      self.waitForInstance()
      self.runNode()
      for nameserver in self.getNameserverList():
        self.assertEqual(['"removed"'], self.getTxtList(name, nameserver))
      with open(state_path) as f:
        self.assertIn(name, json.load(f))
      self.assertIn(name, getPublishedNameList())
    finally:
      request('destroyed')
    # the root partition sends the new list to the nameservers, which the
    # next processing applies
    self.waitForInstance()
    self.waitForInstance()
    self.runNode()
    for nameserver in self.getNameserverList():
      self.assertEqual([], self.getTxtList(name, nameserver))
    with open(state_path) as f:
      self.assertNotIn(name, json.load(f))
    self.assertNotIn(name, getPublishedNameList())
    # the other shared instances are kept
    self.assertIn(DCV_TXT_NAME, getPublishedNameList())
    for nameserver in self.getNameserverList():
      self.assertEqual(['"dcv-test"'], self.getTxtList(DCV_TXT_NAME, nameserver))

  def test_zone_apex(self):
    for nameserver in self.getNameserverList():
      answer = self.query(DCV_ZONE, 'NS', nameserver).answer
      self.assertEqual(
        sorted('%s.' % host for host in DCV_NAMESERVER_DICT),
        sorted(rdata.to_text() for rrset in answer for rdata in rrset))
      soa = self.query(DCV_ZONE, 'SOA', nameserver)
      self.assertEqual(dns.rcode.NOERROR, soa.rcode())
      self.assertTrue(soa.flags & dns.flags.AA)

  def runCheckPublic(self, *args):
    return subprocess.run(
      [os.path.join(
        self.computer_partition_root_path, 'bin', 'dcv-check-public')]
      + list(args),
      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
      universal_newlines=True)

  def test_public_nameserver(self):
    # the promise runs only periodically: the instance processing succeeded
    # with the public addresses of the test, where nothing answers
    with open(os.path.join(
        self.computer_partition_root_path, 'etc', 'plugin',
        'dcv-public-nameservers.py')) as f:
      plugin = ast.parse(f.read())
    config, = [ast.literal_eval(node.value) for node in plugin.body
               if isinstance(node, ast.Assign)
               and getattr(node.targets[0], 'id', None)
               == 'extra_config_dict']
    # a failing promise without its test bangs, and the master processes
    # the instance tree again
    self.assertEqual('false', config['bang-on-failure'])
    result = self.runCheckPublic()
    self.assertEqual(1, result.returncode, result.stdout)
    for address in '[2001:db8::1]:53', '[192.0.2.1]:53', '[2001:db8::2]:53':
      self.assertIn(address, result.stdout)

    # the nameservers answer at their partition addresses, as they do at
    # the public addresses once the port 53 is forwarded
    with open(os.path.join(
        self.computer_partition_root_path, 'etc',
        'dcv-check-public.json')) as f:
      config = json.load(f)
    self.assertEqual(
      [['2001:db8::1', 53], ['192.0.2.1', 53], ['2001:db8::2', 53]],
      config['nameserver-list'])
    config['nameserver-list'] = self.getNameserverList()
    with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
      json.dump(config, f)
      f.flush()
      result = self.runCheckPublic('--config', f.name)
    self.assertEqual(0, result.returncode, result.stdout)
    self.assertEqual('2 nameservers OK\n', result.stdout)

  def test_txt_slave(self):
    for nameserver in self.getNameserverList():
      answer = self.query(
        '%s.%s' % (DCV_TXT_NAME, DCV_ZONE), 'TXT', nameserver).answer
      self.assertEqual(
        ['"dcv-test"'],
        [rdata.to_text() for rrset in answer for rdata in rrset])

  def update(self, nameserver, keyring=None, keyname=None):
    ip, port = nameserver
    update = dns.update.UpdateMessage(
      DCV_ZONE, keyring=keyring, keyname=keyname,
      keyalgorithm=dns.tsig.HMAC_SHA256)
    update.add('update.example.com', 60, 'TXT', '"value"')
    # from the root partition, the only address allowed to update
    return dns.query.tcp(update, ip, port=port, timeout=5,
      source=self.computer_partition_ipv6_address)

  def test_update_needs_tsig(self):
    nameserver = self.getNameserverList()[0]
    self.assertEqual(dns.rcode.REFUSED, self.update(nameserver).rcode())
    wrong_keyring = dns.tsigkeyring.from_text(
      {'dcv': base64.b64encode(b'wrong secret').decode()})
    # the BADSIG answer is not signed, which dnspython refuses
    with self.assertRaises(dns.exception.FormError):
      self.update(nameserver, wrong_keyring, 'dcv')
    keyring, keyname = self.getTsigKeyring()
    self.assertEqual(
      dns.rcode.NOERROR, self.update(nameserver, keyring, keyname).rcode())
    answer = self.query(
      'update.example.com.%s' % DCV_ZONE, 'TXT', nameserver).answer
    self.assertEqual(
      ['"value"'], [rdata.to_text() for rrset in answer for rdata in rrset])

  def addOwnerRecord(self, record_list):
    """Plays the domain owner's DNS: ns1 also serves example.com, and
    follows its CNAMEs into the dcv zone for pebble."""
    partition_id = self.getPartitionId('ns1.example.net')
    database = os.path.join(
      self.slap._instance_root, partition_id, 'srv', 'pdns.sqlite3')
    with contextlib.closing(sqlite3.connect(database)) as db, db:
      row = db.execute(
        "SELECT id FROM domains WHERE name='example.com'").fetchone()
      if row:
        domain_id, = row
      else:
        domain_id = db.execute(
          "INSERT INTO domains (name, type) VALUES ('example.com', 'NATIVE')"
        ).lastrowid
        db.execute(
          "INSERT INTO records (domain_id, name, type, content, ttl, auth)"
          " VALUES (?, 'example.com', 'SOA',"
          " 'ns1.example.net. hostmaster.example.com. 1 3600 600 86400 60',"
          " 60, 1)", (domain_id,))
      for name, cname in record_list:
        db.execute(
          "INSERT INTO records (domain_id, name, type, content, ttl, auth)"
          " VALUES (?, ?, 'CNAME', ?, 60, 1)",
          (domain_id, '_acme-challenge.%s' % name, cname))
    # the caches of a running pdns do not know the new records
    with self.slap.instance_supervisor_rpc as supervisor:
      process, = [
        '%(group)s:%(name)s' % process
        for process in supervisor.getAllProcessInfo()
        if process['group'] == partition_id
        and process['name'].startswith('pdns')]
      supervisor.stopProcess(process)
      supervisor.startProcess(process)
    for _ in range(30):
      try:
        if self.query(
            'example.com', 'SOA', self.getNameserverList()[0]).answer:
          break
      except dns.exception.DNSException:
        pass
      time.sleep(1)
    else:
      self.fail('ns1 does not serve example.com')

  def writeNameOnlyCertificate(self, name):
    certificate_directory = self.getCertificateDirectory()
    os.makedirs(certificate_directory, exist_ok=True)
    makeSelfSignedCertificate(
      x509.DNSName(name),
      os.path.join(certificate_directory, '%s.crt' % name),
      os.path.join(certificate_directory, '%s.key' % name))

  def ownerCname(self, name):
    return name, '%s.%s' % (name, DCV_ZONE)

  def getCertificateDirectory(self):
    return os.path.join(
      self.computer_partition_root_path, 'srv', 'lego',
      urllib.parse.urlparse(self.pebble_directory_url).netloc.replace(':', '_'),
      'certificates')

  def readCertificate(self, name):
    with open(os.path.join(
        self.getCertificateDirectory(), '%s.crt' % name), 'rb') as f:
      return f.read()

  def readPebbleLog(self):
    self.pebble_log.flush()
    with open(self.pebble_log.name) as f:
      return f.read()

  def getErrorDict(self):
    return {reference: connection_dict.get('#error')
            for reference, connection_dict
            in self.getSlaveConnectionDictDict().items()}

  def getCnameStatusDict(self):
    return {reference: connection_dict['cname-status']
            for reference, connection_dict
            in self.getSlaveConnectionDictDict().items()}

  def test_node(self):
    # a static TXT name needs the owner CNAME too, as the delegation it
    # checks goes through the CNAME
    record_list = [self.ownerCname(name) for name in
                   DCV_ISSUED_NAME_LIST + [
                     DCV_REFUSED_NAME, DCV_TXT_NAME, DCV_NAME_ONLY_NAME]]
    record_list += [(name, cname)
                    for name, cname in DCV_SKIPPED_NAME_DICT.items() if cname]
    self.addOwnerRecord(record_list)
    # pebble asks ns1 on the IPv4; asking before the challenge value
    # exists also checks that ns1 does not keep the negative answer
    for name in DCV_ISSUED_NAME_LIST:
      base, cname = self.ownerCname(name)
      response = self.query(
        '_acme-challenge.%s' % base, 'TXT',
        (self._ipv4_address, DCV_NAMESERVER_DICT['ns1.example.net']['port']))
      self.assertEqual(
        ['%s.' % cname],
        [rdata.to_text() for rrset in response.answer for rdata in rrset
         if rrset.rdtype == dns.rdatatype.CNAME], response)
    self.writeNameOnlyCertificate(DCV_NAME_ONLY_NAME)

    self.runNode()
    self.assertEqual({
      DCV_TXT_NAME: 'ok',
      'issue.example.com': 'ok',
      'wild.example.com': 'ok',
      DCV_NAME_ONLY_NAME: 'ok',
      DCV_REFUSED_NAME: 'ok',
      'missing.example.com': 'missing',
      'wrong.example.com': 'wrong',
    }, self.getCnameStatusDict())
    error_dict = self.getErrorDict()
    refused_error = error_dict.pop(DCV_REFUSED_NAME)
    self.assertTrue(refused_error.startswith(
      'ACME run failed, next try in 1h: '), refused_error)
    self.assertEqual({
      DCV_TXT_NAME: None,
      'issue.example.com': None,
      'wild.example.com': None,
      DCV_NAME_ONLY_NAME: None,
      'missing.example.com':
        'no CNAME at _acme-challenge.missing.example.com',
      'wrong.example.com':
        '_acme-challenge.wrong.example.com is a CNAME to'
        ' wrong.example.com.other.example.net, not to'
        ' wrong.example.com.%s' % DCV_ZONE,
    }, error_dict)

    certificate_dict = {}
    for name in DCV_ISSUED_NAME_LIST + [DCV_NAME_ONLY_NAME]:
      certificate_dict[name] = self.readCertificate(name)
      certificate = x509.load_pem_x509_certificate(certificate_dict[name])
      self.assertEqual(
        [name, '*.%s' % name],
        certificate.extensions.get_extension_for_class(
          x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName))
    for name in [DCV_TXT_NAME, DCV_REFUSED_NAME] + list(DCV_SKIPPED_NAME_DICT):
      self.assertFalse(os.path.exists(os.path.join(
        self.getCertificateDirectory(), '%s.crt' % name)))
    # the challenge values are removed after validation
    for nameserver in self.getNameserverList():
      for name in DCV_ISSUED_NAME_LIST:
        self.assertEqual([], self.query(
          self.ownerCname(name)[1], 'TXT', nameserver).answer)
    # a name without the owner CNAME never reaches the ACME server
    pebble_log = self.readPebbleLog()
    for name in DCV_SKIPPED_NAME_DICT:
      self.assertNotIn(name, pebble_log)

    # a run with nothing due contacts the ACME server for nothing: no
    # renewal, and no new order for the refused name before the delay
    pebble_log_size = len(pebble_log)
    self.runNode()
    self.assertEqual(pebble_log_size, len(self.readPebbleLog()))
    for name in DCV_ISSUED_NAME_LIST:
      self.assertEqual(certificate_dict[name], self.readCertificate(name))
    self.assertEqual(refused_error, self.getErrorDict()[DCV_REFUSED_NAME])

    # the next run after the owner adds the CNAME issues the certificate
    self.addOwnerRecord([self.ownerCname('missing.example.com')])
    self.runNode()
    self.assertIsNone(self.getErrorDict()['missing.example.com'])
    self.assertEqual(
      'ok', self.getCnameStatusDict()['missing.example.com'])

    # a name published by an earlier version gets the current connection
    # parameters at its next CNAME check
    name = 'issue.example.com'
    database = os.path.join(
      self.computer_partition_root_path, 'var', 'dcv-published.sqlite')
    with contextlib.closing(sqlite3.connect(database)) as db, db:
      reference, published = db.execute(
        "SELECT reference, json_error FROM instance"
        " WHERE json_parameters LIKE ?", ('%%"%s"%%' % name,)).fetchone()
      published = json.loads(published)
      self.assertEqual('ok', published.pop('cname-status'))
      db.execute(
        "UPDATE instance SET json_error=? WHERE reference=?",
        (json.dumps(published, sort_keys=True), reference))
    state_path = os.path.join(
      self.computer_partition_root_path, 'var', 'dcv-state.json')
    with open(state_path) as f:
      state = json.load(f)
    state[name]['cname-check'] = 0
    with open(state_path, 'w') as f:
      json.dump(state, f)
    self.runNode()
    with contextlib.closing(sqlite3.connect(database)) as db:
      published, = db.execute(
        "SELECT json_error FROM instance WHERE reference=?",
        (reference,)).fetchone()
    self.assertEqual('ok', json.loads(published)['cname-status'])
    self.readCertificate('missing.example.com')
