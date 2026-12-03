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

import json
import os
import pathlib
import shutil
import sys
import tempfile

from slapos.testing.testcase import makeModuleSetUpAndTestCaseClass
from slapos.slap.standalone import SlapOSNodeCommandError

setUpModule, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(
  pathlib.Path(__file__).parent.parent / 'software.cfg')

CONFIGURATION_HASH = 'abcdef012345'
DEADLINE = 2000000000

# The tests replace the ORS root API (/opt/ors-config) with this script. It
# records each call in calls.log and answers with fixed values.
MOCK_ROOT_API = '''#!%(python)s
import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
command = os.path.basename(sys.argv[0])
data = sys.stdin.read()
with open(os.path.join(d, 'calls.log'), 'a') as f:
  f.write(json.dumps([command, data]) + '\\n')
if command == 'status':
  result = {
    'ipv6-mode': 're6st',
    're6stnet-is-active': 'active',
    're6stnet-is-enabled': 'enabled',
    'port-dict': {
      'enp2s0': {'carrier': True, 'mtu': 1500,
                 'address-list': ['192.0.2.2/24', '2001:db8::2/64']},
      'enp0s31f6': {'carrier': False, 'mtu': 1500, 'address-list': []},
    },
    'default-route-list': [
      {'from': '', 'gateway': '192.0.2.1', 'dev': 'enp2s0'},
      {'from': '2001:db8::/48', 'gateway': 'fe80::1', 'dev': 'enp2s0'},
    ],
    'dns-server-list': ['192.0.2.53'],
    'slapos': {
      'master-url': 'https://slap.example.com/',
      'computer-id': 'COMP-1',
      'certificate-subject': 'CN=CERTLOGIN-1-COMP-1',
      'certificate-not-after': 'Jan  1 00:00:00 2036 GMT',
      'ca-certificate-subject-list': ['CN=Private Root CA'],
    },
  }
elif command == 'apply':
  request = json.loads(data)
  if request.get('revision') == 99:
    print(json.dumps({'error': 're6st and slapos still take the IPv6'
      ' addresses from the loopback interface'}))
    sys.exit(1)
  status = 'committed' if request.get('confirm') == '%(hash)s' else 'pending'
  result = {'hash': '%(hash)s', 'status': status, 'warning-list': []}
  if status == 'pending':
    result['deadline'] = %(deadline)s
else:
  sys.exit(2)
print(json.dumps(result))
'''


def setUpMockRootApi():
  path = tempfile.mkdtemp()
  mock = os.path.join(path, 'mock.py')
  with open(mock, 'w') as f:
    f.write(MOCK_ROOT_API % {
      'python': sys.executable, 'hash': CONFIGURATION_HASH, 'deadline': DEADLINE})
  os.chmod(mock, 0o755)
  for command in ('status', 'apply'):
    os.symlink('mock.py', os.path.join(path, command))
  os.chmod(path, 0o755)
  return path


class OrsConfigTestCase(SlapOSInstanceTestCase):

  @classmethod
  def setUpClass(cls):
    cls.root_api = setUpMockRootApi()
    super(OrsConfigTestCase, cls).setUpClass()

  @classmethod
  def tearDownClass(cls):
    super(OrsConfigTestCase, cls).tearDownClass()
    shutil.rmtree(cls.root_api)

  @classmethod
  def getInstanceParameterDict(cls):
    return {'_': json.dumps(dict(cls.getParameterDict(),
      **{'root-api-command': cls.root_api}))}

  @classmethod
  def getParameterDict(cls):
    return {}

  def getCallList(self):
    with open(os.path.join(self.root_api, 'calls.log')) as f:
      return [json.loads(line) for line in f]

  def getConnectionParameterDict(self):
    return json.loads(
      self.computer_partition.getConnectionParameterDict()['_'])

  def requestInstance(self, parameter_dict):
    # A new request also gives the current connection parameters
    self.computer_partition = self.slap.request(
      software_release=self.getSoftwareURL(),
      software_type=self.getInstanceSoftwareType(),
      partition_reference=self.default_partition_reference,
      partition_parameter_kw={'_': json.dumps(dict(parameter_dict,
        **{'root-api-command': self.root_api}))},
      state='started')


class TestStatusOnly(OrsConfigTestCase):

  def test_publish_status(self):
    connection = self.getConnectionParameterDict()
    self.assertEqual(connection['configuration-status'], 'not-requested')
    self.assertEqual(connection['warning'], '')
    self.assertEqual(connection['re6stnet'], 'active, enabled')
    self.assertEqual(connection['link'], 'up')
    self.assertEqual(connection['addresses'], '192.0.2.2/24 2001:db8::2/64')
    self.assertEqual(connection['default-routes'],
      'default via 192.0.2.1\ndefault from 2001:db8::/48 via fe80::1')
    # The ORS has one network port in use: no port name is published
    self.assertNotIn('enp', json.dumps(connection))
    self.assertEqual(connection['dns-servers'], '192.0.2.53')
    self.assertEqual(connection['slapos-master-url'],
      'https://slap.example.com/')
    self.assertEqual(connection['slapos-computer-id'], 'COMP-1')
    self.assertEqual(connection['slapos-ca-certificates'], 'CN=Private Root CA')
    self.assertIn('monitor-setup-url', connection)

  def test_only_status_is_called(self):
    # Without slapos and network parameters, nothing is applied
    self.assertEqual({c[0] for c in self.getCallList()}, {'status'})


class TestConfirmed(OrsConfigTestCase):

  @classmethod
  def getParameterDict(cls):
    return {
      'slapos': {
        'master-url': 'https://slap.example.com/',
        'certificate': 'SECRET-CERTIFICATE',
        'key': 'SECRET-KEY',
        'ca-certificate': 'PUBLIC-ROOT-CA',
      },
      'network': {
        'ipv6-mode': 'static',
        'static-ipv6': {'address': '2001:db8::2/56', 'gateway': 'fe80::1'},
      },
      'confirm': CONFIGURATION_HASH,
    }

  def test_publish(self):
    connection = self.getConnectionParameterDict()
    self.assertEqual(connection['configuration-status'], 'committed')
    self.assertEqual(connection['configuration-hash'], CONFIGURATION_HASH)
    self.assertEqual(connection['confirm-deadline'], '')
    self.assertEqual(connection['warning'], '')

  def test_root_api_requests(self):
    call_dict = {}
    for command, data in self.getCallList():
      call_dict.setdefault(command, []).append(data)
    # One request for the network and the slapos node
    self.assertEqual(set(call_dict), {'apply', 'status'})
    request = json.loads(call_dict['apply'][-1])
    self.assertEqual(request['slapos'], {
      'master-url': 'https://slap.example.com/',
      'certificate': 'SECRET-CERTIFICATE',
      'key': 'SECRET-KEY',
      'ca-certificate': 'PUBLIC-ROOT-CA',
    })
    self.assertEqual(request['network']['ipv6-mode'], 'static')
    self.assertEqual(request['confirm'], CONFIGURATION_HASH)
    # Defaults of the schema
    self.assertEqual(request['confirm-timeout-minutes'], 10)
    self.assertEqual(request['revision'], 0)

  def test_bouture(self):
    with open(os.path.join(self.computer_partition_root_path,
                           'bouture.json')) as f:
      bouture = json.load(f)
    self.assertEqual(bouture['software-url'], self.getSoftwareURL())
    self.assertEqual(bouture['shared-list'], [])
    config = json.loads(bouture['config']['_'])
    # The secrets do not go to the local slapproxy
    # The root CA certificates are public: the local slapproxy gets them
    self.assertEqual(config['slapos'], {
      'master-url': 'https://slap.example.com/',
      'ca-certificate': 'PUBLIC-ROOT-CA'})
    self.assertEqual(config['confirm'], CONFIGURATION_HASH)
    self.assertNotIn('SECRET', json.dumps(bouture))


class TestPending(OrsConfigTestCase):

  def test_pending_then_confirm(self):
    parameter_dict = {'network': {'ipv6-mode': 're6st',
      'dns': {'mode': 'manual', 'server-list': ['192.0.2.53']}}}
    self.requestInstance(parameter_dict)
    # The promise fails while the change waits for a confirmation
    with self.assertRaises(SlapOSNodeCommandError) as e:
      self.slap.waitForInstance(max_retry=2)
    self.assertIn('ors-config-attention-promise', str(e.exception))
    self.requestInstance(parameter_dict)
    connection = self.getConnectionParameterDict()
    self.assertEqual(connection['configuration-status'], 'pending')
    self.assertEqual(connection['configuration-hash'], CONFIGURATION_HASH)
    self.assertEqual(connection['confirm-deadline'],
      '2033-05-18 03:33:20 UTC')
    self.assertIn('set the Confirmation parameter to %s' % CONFIGURATION_HASH,
      connection['warning'])

    parameter_dict['confirm'] = CONFIGURATION_HASH
    self.requestInstance(parameter_dict)
    self.waitForInstance()
    self.requestInstance(parameter_dict)
    connection = self.getConnectionParameterDict()
    self.assertEqual(connection['configuration-status'], 'committed')
    self.assertEqual(connection['warning'], '')

  def test_root_api_error(self):
    self.requestInstance({'network': {'ipv6-mode': 're6st'}, 'revision': 99})
    with self.assertRaises(SlapOSNodeCommandError) as e:
      self.slap.waitForInstance(max_retry=2)
    self.assertIn('loopback interface', str(e.exception))
    self.requestInstance({})
    self.waitForInstance()
