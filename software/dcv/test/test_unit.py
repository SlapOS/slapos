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

"""Tests without the instance: the dcv node with the ACME client and the
resolver mocked, for time-dependent paths, and the parameter schema."""

import datetime
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import dns.exception
import jsonschema
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

spec = importlib.util.spec_from_file_location('dcv', os.path.join(
  os.path.dirname(os.path.abspath(__file__)),
  '..', '..', '..', 'stack', 'dcv', 'dcv.py'))
dcv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dcv)

ZONE = 'dcv.example.net'
NAME = 'www.example.com'
DAY = 86400


class TestNode(unittest.TestCase):

  def setUp(self):
    self.directory = tempfile.mkdtemp()
    self.addCleanup(shutil.rmtree, self.directory)
    self.config = {
      'lego': 'lego',
      'path': os.path.join(self.directory, 'lego'),
      'update': 'dcv-update',
      'ca-certificate': '',
      'directory-url': 'https://acme.example.org/dir',
      'email': '',
      'renew-days': 30,
      'propagation-wait': 10,
      'zone': ZONE,
      'cname-resolver': '192.0.2.1:53',
      'reference-list': [],
      'instance-db-path': os.path.join(self.directory, 'instance.sqlite'),
      'requestinstance-db-path': os.path.join(
        self.directory, 'published.sqlite'),
      'state-path': os.path.join(self.directory, 'state.json'),
      'server-url': 'http://master.example.org',
      'key-file': '',
      'cert-file': '',
      'computer-id': 'COMP-1',
      'partition-id': 'slappart0',
    }
    self.node = dcv.makeNode(self.config)
    popen_patcher = mock.patch.object(dcv.subprocess, 'Popen')
    self.popen = popen_patcher.start()
    self.addCleanup(popen_patcher.stop)
    self.setLegoResult(0, '')

  def setLegoResult(self, returncode, output):
    self.popen.return_value.communicate.return_value = (output, None)
    self.popen.return_value.returncode = returncode

  def legoAction(self):
    command = self.popen.call_args[0][0]
    return command[command.index('*.' + NAME) + 1:]

  def writeCertificate(self, days):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
    now = datetime.datetime.fromtimestamp(
      self.node.now, datetime.timezone.utc)
    certificate = x509.CertificateBuilder().subject_name(name).issuer_name(
      name).public_key(key.public_key()).serial_number(
      x509.random_serial_number()).not_valid_before(
      now - datetime.timedelta(days=1)).not_valid_after(
      now + datetime.timedelta(days=days)).add_extension(
      x509.SubjectAlternativeName(
        [x509.DNSName(NAME), x509.DNSName('*.' + NAME)]),
      critical=False).sign(key, hashes.SHA256())
    directory = os.path.join(self.node.path, 'certificates')
    os.makedirs(directory)
    with open(os.path.join(directory, NAME + '.crt'), 'wb') as f:
      f.write(certificate.public_bytes(serialization.Encoding.PEM))

  def readState(self):
    with open(self.config['state-path']) as f:
      return json.load(f)

  def test_cname_unknown(self):
    self.node.resolver = mock.Mock()
    self.node.resolver.resolve.side_effect = dns.exception.Timeout
    connection_dict = self.node.checkName('ref', {'name': NAME})
    self.assertEqual('unknown', connection_dict['cname-status'])
    self.assertEqual(
      'cannot resolve _acme-challenge.%s: Timeout' % NAME,
      connection_dict['#error'])
    self.popen.assert_not_called()

  def test_failure_saved_at_once(self):
    # a run which fails later, like when publishing to the master, keeps
    # the delay before the next order
    self.setLegoResult(1, 'error: refused\n')
    self.node.acme(NAME, self.node.state.setdefault(NAME, {}))
    state = self.readState()[NAME]
    self.assertEqual(self.node.now + 3600, state['next-try'])
    self.assertEqual(1, state['failure-count'])

  def test_retry_delay(self):
    self.setLegoResult(1, 'error: refused\n')
    state = {}
    self.assertEqual(
      'ACME run failed, next try in 1h: error: refused',
      self.node.acme(NAME, state))
    self.popen.reset_mock()
    self.node.now = state['next-try'] - 1
    self.assertEqual(
      'ACME run failed, next try in 1h: error: refused',
      self.node.acme(NAME, state))
    self.popen.assert_not_called()

    self.node.now = state['next-try']
    self.assertEqual(
      'ACME run failed, next try in 2h: error: refused',
      self.node.acme(NAME, state))
    self.assertEqual(['run'], self.legoAction())

    self.setLegoResult(0, '')
    self.node.now = state['next-try']
    self.assertEqual('', self.node.acme(NAME, state))
    self.assertEqual({'ari-check': self.node.now}, state)

  def test_renew(self):
    self.writeCertificate(days=10)
    self.assertEqual('', self.node.acme(NAME, {}))
    # lego renew sleeps up to 8 minutes without a terminal, with the lock
    # of the node held
    self.assertEqual(
      ['renew', '--days', '30', '--no-random-sleep'], self.legoAction())

  def test_renewal_window_asked_daily(self):
    self.writeCertificate(days=80)
    state = {'ari-check': self.node.now - DAY + 1}
    self.assertEqual('', self.node.acme(NAME, state))
    self.popen.assert_not_called()
    state['ari-check'] = self.node.now - DAY
    self.assertEqual('', self.node.acme(NAME, state))
    self.assertEqual('renew', self.legoAction()[0])
    self.assertEqual(self.node.now, state['ari-check'])

  def test_challenge_sequence(self):
    # the name and its wildcard share one TXT name, validated one after
    # the other: a resolver keeps the first value for the TTL
    self.assertGreaterEqual(
      int(self.node.environment()['EXEC_SEQUENCE_INTERVAL']), dcv.TTL)


class TestSchema(unittest.TestCase):

  def setUp(self):
    with open(os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        '..', 'instance-input-schema.json')) as f:
      schema = json.load(f)
    self.validator = jsonschema.Draft202012Validator(schema)

  def parameterDict(self, zone=ZONE, host='ns1.example.net'):
    return {'zone': zone, 'nameserver-dict': {host: {}}}

  def test_valid(self):
    for zone in ZONE, ZONE + '.', 'DCV.Example.NET':
      self.validator.validate(self.parameterDict(zone=zone))

  def test_host_name(self):
    # the values go to JSON and buildout files without escaping
    for value in ('dcv"example.net', 'dcv example.net', '$dcv.example.net',
                  '', 'example', '-dcv.example.net'):
      with self.assertRaises(jsonschema.ValidationError):
        self.validator.validate(self.parameterDict(zone=value))
      with self.assertRaises(jsonschema.ValidationError):
        self.validator.validate(self.parameterDict(host=value))


if __name__ == '__main__':
  unittest.main()
