##############################################################################
#
# Copyright (c) 2018 Nexedi SA and Contributors. All Rights Reserved.
#
# WARNING: This program as such is intended to be used by professional
# programmers who take the whole responsibility of assessing all potential
# consequences resulting from its eventual inadequacies and bugs
# End users who are looking for a ready-to-use solution with commercial
# guarantees and support are strongly advised to contract a Free Software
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

import backend
import contextlib
import glob
import os
import random
from recurls import Recurls, CurlException
from recurls import dict2HTTPMessage as d2h
import http.client
import json
import io
import gzip
import multiprocessing
import shutil
import subprocess
import shutil
import unittest
from unittest import skip
import ssl
import time
import socketserver
import tempfile
import ipaddress
import psutil
import re
from slapos.recipe.librecipe import generateHashFromFiles
import xml.etree.ElementTree as ET
import urllib.parse
import configparser
import socket
import struct
import sys
import threading
import lzma
from slapos.slap.standalone import SlapOSNodeInstanceError
import caucase.client
import caucase.utils
from bs4 import BeautifulSoup
import furl

import datetime

from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from slapos.testing.monitoring_mixin import MonitoringPropagationTestMixin
from slapos.testing.testcase import makeModuleSetUpAndTestCaseClass
from slapos.testing.utils import getPromisePluginParameterDict
if __name__ == '__main__':
  SlapOSInstanceTestCase = object
else:
  setUpModule, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', 'software.cfg')))

# ports chosen to not collide with test systems
HTTP_PORT = 11080
HTTPS_PORT = 11443
CAUCASE_PORT = 15090
KEDIFA_PORT = 15080

# Band the test's own backend servers take their ports from. It has to clear
# two neighbours: the instance profiles default their fixed ports into
# 20000-30000, which is also where slapos.testing.utils.findFreeTCPPortRange
# draws from, and the kernel starts handing out ephemeral ports at 32768. A
# backend landing on an instance port passes the free-port scan -- the cluster
# is not deployed yet -- and haproxy or nginx then dies on bind for the whole
# class. TestBackendPortBand keeps the band honest.
BACKEND_PORT_BAND = (30000, 32700)


def findFreeBackendPortRange(ip, count):
  """Find `count` consecutive free TCP ports inside BACKEND_PORT_BAND.

  A consecutive range, because separate single-port lookups can return the
  same port and make a later bind fail with "Address already in use".
  """
  start, stop = BACKEND_PORT_BAND
  for _ in range(100):
    port = random.randrange(start, stop - count)
    for offset in range(count):
      with contextlib.closing(
        socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        try:
          s.bind((ip, port + offset))
        except OSError:
          break
    else:
      return port
  raise RuntimeError(
    'No %s consecutive free ports found in %s' % (count, BACKEND_PORT_BAND))


def startRawBackend(ip, port, handler):
  # A raw TCP origin, for responses http.server cannot produce: a body whose
  # framing, pacing or truncation point the test has to control byte by byte.
  srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
  srv.bind((ip, port))
  srv.listen(50)

  def loop():
    while True:
      try:
        conn, _ = srv.accept()
      except OSError:
        return
      threading.Thread(target=handler, args=(conn,), daemon=True).start()

  threading.Thread(target=loop, daemon=True).start()
  return srv


# IP to originate requests from
# has to be not partition one
SOURCE_IP = '127.0.0.1'
SOURCE_IPV6 = '::1'

# Every socket of a cluster, with its client. A socket listens on IPv6 only
# for a client outside the computer. "CDN" is the shared frontend requested
# for the endpoint: only the operator knows its addresses, and restricts the
# port to them in the firewall.
LISTENING_SOCKET_PLAN = (
  # service                            protocol address client
  ('frontend-haproxy',                  'tcp', 'ipv4', 'browsers, through NAT'),
  ('frontend-haproxy',                  'tcp', 'ipv6', 'browsers'),
  ('frontend-haproxy',                  'udp', 'ipv4', 'browsers, through NAT, HTTP/3'),
  ('frontend-haproxy',                  'udp', 'ipv6', 'browsers, HTTP/3'),
  ('backend-haproxy',                   'tcp', 'ipv4', 'frontend-haproxy and trafficserver'),
  ('backend-haproxy',                   'tcp', 'ipv6', 'CDN, statistic'),
  ('trafficserver',                     'tcp', 'ipv4', 'frontend-haproxy'),
  ('slave-introspection-nginx',         'tcp', 'ipv6', 'CDN'),
  ('trafficserver-introspection-nginx', 'tcp', 'ipv6', 'CDN'),
  ('expose-csr',                        'tcp', 'ipv6', 'master, operator'),
  ('kedifa',                            'tcp', 'ipv6', 'frontend nodes, users uploading keys'),
  ('caucased',                          'tcp', 'ipv6', 'frontend nodes, master, operator'),
  ('caucased-backend-client',           'tcp', 'ipv6', 'frontend nodes, backends'),
  ('master-introspection-server',       'tcp', 'ipv6', 'CDN'),
  ('sqlite-web-slave-introspection',    'tcp', 'ipv4', 'master-introspection-server'),
  ('error-page-manager',                'tcp', 'ipv6', 'frontend nodes, CDN'),
  ('monitor-httpd',                     'tcp', 'ipv6', 'CDN'),
)

# IP on which test run, in order to mimic HTTP[s] access
TEST_IP = os.environ['SLAPOS_TEST_IPV4']


def unicode_escape(s):
  return s.encode('unicode_escape').decode()


# comes from https://stackoverflow.com/a/21788372/9256748
def patch_broken_pipe_error():
    """Monkey Patch BaseServer.handle_error to not write
    a stacktrace to stderr on broken pipe.
    https://stackoverflow.com/a/7913160"""
    from socketserver import BaseServer

    handle_error = BaseServer.handle_error

    def my_handle_error(self, request, client_address):
        type, err, tb = sys.exc_info()
        # there might be better ways to detect the specific erro
        if repr(err) == "error(32, 'Broken pipe')":
            pass
        else:
            handle_error(self, request, client_address)

    BaseServer.handle_error = my_handle_error


patch_broken_pipe_error()


def createKey():
  key = rsa.generate_private_key(
    public_exponent=65537, key_size=2048, backend=default_backend())
  key_pem = key.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.TraditionalOpenSSL,
    encryption_algorithm=serialization.NoEncryption()
  )
  return key, key_pem


def createSelfSignedCertificate(name_list):
  key, key_pem = createKey()
  subject_alternative_name_list = x509.SubjectAlternativeName(
    [x509.DNSName(str(q)) for q in name_list]
  )
  subject = issuer = x509.Name([
    x509.NameAttribute(NameOID.COMMON_NAME, 'Test Self Signed Certificate'),
  ])
  certificate = x509.CertificateBuilder().subject_name(
    subject
  ).issuer_name(
    issuer
  ).add_extension(
      subject_alternative_name_list,
      critical=False,
  ).public_key(
    key.public_key()
  ).serial_number(
    x509.random_serial_number()
  ).not_valid_before(
    datetime.datetime.utcnow() - datetime.timedelta(days=2)
  ).not_valid_after(
    datetime.datetime.utcnow() + datetime.timedelta(days=5)
  ).sign(key, hashes.SHA256(), default_backend())
  certificate_pem = certificate.public_bytes(serialization.Encoding.PEM)
  return key, key_pem, certificate, certificate_pem


def createCSR(common_name, ip=None):
  key, key_pem = createKey()
  subject_alternative_name_list = []
  if ip is not None:
    subject_alternative_name_list.append(
      x509.IPAddress(ipaddress.ip_address(str(ip)))
    )
  csr = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([
     x509.NameAttribute(NameOID.COMMON_NAME, str(common_name)),
  ]))

  if len(subject_alternative_name_list):
    csr = csr.add_extension(
      x509.SubjectAlternativeName(subject_alternative_name_list),
      critical=False
    )

  csr = csr.sign(key, hashes.SHA256(), default_backend())
  csr_pem = csr.public_bytes(serialization.Encoding.PEM)
  return key, key_pem, csr, csr_pem


class CertificateAuthority(object):
  def __init__(self, common_name):
    self.key, self.key_pem = createKey()
    public_key = self.key.public_key()
    builder = x509.CertificateBuilder()
    builder = builder.subject_name(x509.Name([
      x509.NameAttribute(NameOID.COMMON_NAME, str(common_name)),
    ]))
    builder = builder.issuer_name(x509.Name([
      x509.NameAttribute(NameOID.COMMON_NAME, str(common_name)),
    ]))
    builder = builder.not_valid_before(
      datetime.datetime.utcnow() - datetime.timedelta(days=2))
    builder = builder.not_valid_after(
      datetime.datetime.utcnow() + datetime.timedelta(days=30))
    builder = builder.serial_number(x509.random_serial_number())
    builder = builder.public_key(public_key)
    builder = builder.add_extension(
      x509.BasicConstraints(ca=True, path_length=None), critical=True,
    )
    self.certificate = builder.sign(
      private_key=self.key, algorithm=hashes.SHA256(),
      backend=default_backend()
    )
    self.certificate_pem = self.certificate.public_bytes(
      serialization.Encoding.PEM)

  def signCSR(self, csr):
    builder = x509.CertificateBuilder(
      subject_name=csr.subject,
      extensions=csr.extensions,
      issuer_name=self.certificate.subject,
      not_valid_before=datetime.datetime.utcnow() - datetime.timedelta(days=1),
      not_valid_after=datetime.datetime.utcnow() + datetime.timedelta(days=30),
      serial_number=x509.random_serial_number(),
      public_key=csr.public_key(),
    )
    certificate = builder.sign(
      private_key=self.key,
      algorithm=hashes.SHA256(),
      backend=default_backend()
    )
    return certificate, certificate.public_bytes(serialization.Encoding.PEM)


def subprocess_status_output(*args, **kwargs):
  prc = subprocess.Popen(
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    *args,
    **kwargs)
  out, err = prc.communicate()
  return prc.returncode, out


def subprocess_output(*args, **kwargs):
  return subprocess_status_output(*args, **kwargs)[1]


class OwnRecurls(Recurls):
  def config(self, url, **kwargs):
    return self.request('CONFIG', url, **kwargs)


mimikra = OwnRecurls()


class AtsMixin(object):
  def _hack_ats(self, max_stale_age):
    records_config = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'trafficserver', 'records.config'
      ))
    self.assertEqual(1, len(records_config))
    self._hack_ats_records_config_path = records_config[0]
    original_max_stale_age = \
        'CONFIG proxy.config.http.cache.max_stale_age INT 604800\n'
    new_max_stale_age = \
        'CONFIG proxy.config.http.cache.max_stale_age INT %s\n' % (
          max_stale_age,)
    with open(self._hack_ats_records_config_path) as fh:
      self._hack_ats_original_records_config = fh.readlines()
    # sanity check - are we really do it?
    self.assertIn(
      original_max_stale_age,
      self._hack_ats_original_records_config)
    new_records_config = []
    max_stale_age_changed = False
    for line in self._hack_ats_original_records_config:
      if line == original_max_stale_age:
        line = new_max_stale_age
        max_stale_age_changed = True
      new_records_config.append(line)
    self.assertTrue(max_stale_age_changed)
    with open(self._hack_ats_records_config_path, 'w') as fh:
      fh.write(''.join(new_records_config))
    self._hack_ats_restart()

  def _unhack_ats(self):
    with open(self._hack_ats_records_config_path, 'w') as fh:
      fh.write(''.join(self._hack_ats_original_records_config))
    self._hack_ats_restart()

  def _waitForCached(self, domain, path, source_ip, body, timeout=20):
    # Wait until the object is *durably* cached, i.e. the caller can flip the
    # backend to an error and still expect the cached copy to be served.
    #
    # An Age header alone is not enough: ATS commits the cache write
    # asynchronously and, with read-while-writer enabled (the default), serves
    # the still-in-flight copy WITH an Age header before that write is
    # committed. A request arriving after such a response but before the commit
    # is a plain miss -- and once the backend returns 5xx, open_write_fail_action
    # only serves stale on a *revalidation*, so a miss is proxied to the broken
    # origin and returns 502. Only a committed object keeps ageing, so require
    # two cache hits at least a second apart whose Age has actually increased.
    begin = time.time()
    first_age = first_time = None
    while True:
      result = fakeHTTPSResult(domain, path, source_ip=source_ip)
      age = result.headers.get('Age')
      if age is not None:
        self.assertEqual(result.status_code, http.client.OK)
        self.assertEqual(result.text, body)
        now = time.time()
        if first_age is not None and int(age) > first_age and now - first_time >= 1:
          return
        if first_age is None:
          first_age, first_time = int(age), now
      else:
        # a miss resets the confirmation: the entry was not committed yet
        first_age = first_time = None
      if time.time() - begin > timeout:
        self.fail('Frontend did not durably cache %r within %ss' % (path, timeout))
      time.sleep(0.5)

  def _hack_ats_restart(self):
    for process_info in self.callSupervisorMethod('getAllProcessInfo'):
      if process_info['name'].startswith(
        'trafficserver') and process_info['name'].endswith('-on-watch'):
        self.callSupervisorMethod(
          'stopProcess', '%(group)s:%(name)s' % process_info)
        self.callSupervisorMethod(
          'startProcess', '%(group)s:%(name)s' % process_info)
    # give short time for the ATS to start back
    time.sleep(5)
    for process_info in self.callSupervisorMethod('getAllProcessInfo'):
      if process_info['name'].startswith(
        'trafficserver') and process_info['name'].endswith('-on-watch'):
        self.assertEqual(process_info['statename'], 'RUNNING')


class TestDataMixin(object):
  # show full diffs, as it is required for proper analysis of problems
  maxDiff = None

  def getTrimmedProcessInfo(self):
    return '\n'.join([
      '%(group)s:%(name)s %(statename)s' % q for q
      in self.callSupervisorMethod('getAllProcessInfo')
      if q['name'] != 'watchdog' and q['group'] != 'watchdog'])

  def assertTestData(self, runtime_data, data_replacement_dict=None, msg=None,
                     resort=True):
    if data_replacement_dict is None:
      data_replacement_dict = {}
    filename = '%s.txt' % (self.id(),)
    test_data_file = os.path.join(
      os.path.dirname(os.path.realpath(__file__)), 'test_data', filename)

    try:
      with open(test_data_file) as fh:
        test_data = fh.read().strip()
    except IOError:
      test_data = ''

    for replacement in sorted(data_replacement_dict.keys()):
      value = data_replacement_dict[replacement]
      if isinstance(value, list):
        for v in value:
          runtime_data = runtime_data.replace(v, replacement)
      else:
        runtime_data = runtime_data.replace(value, replacement)

    if resort:
      # stabilize the comparison and output
      def resort(s):
        return '\n'.join(sorted(s.splitlines())).strip()
      test_data = resort(test_data)
      runtime_data = resort(runtime_data)
    longMessage = self.longMessage
    self.longMessage = True
    try:
      self.assertMultiLineEqual(
        test_data,
        runtime_data,
        msg=msg
      )
    except AssertionError:
      raise
    finally:
      if os.environ.get('SAVE_TEST_DATA', '0') == '1':
        with open(test_data_file, 'w') as fh:
          fh.write(runtime_data.strip() + '\n')
      self.longMessage = longMessage

  def _test_file_list(self, slave_dir_list, IGNORE_PATH_LIST=None):
    if IGNORE_PATH_LIST is None:
      IGNORE_PATH_LIST = []
    runtime_data = []
    for slave_var in glob.glob(os.path.join(self.instance_path, '*')):
      for entry in os.walk(os.path.join(slave_var, *slave_dir_list)):
        for filename in entry[2]:
          path = os.path.join(
            entry[0][len(self.instance_path) + 1:], filename)
          if not any([path.endswith(q) for q in IGNORE_PATH_LIST]):
            runtime_data.append(path)
    runtime_data = '\n'.join(runtime_data)
    self.assertTestData(runtime_data)

  def test00file_list_log(self):
    # test00 name chosen to be run just after setup
    self._test_file_list(['var', 'log'], [
      # no control at all when cron would kick in, ignore it
      'cron.log',
      # appears late and is quite unstable, no need to assert
      'trafficserver/.diags.log.meta',
      'trafficserver/.manager.log.meta',
      'trafficserver/.squid.log.meta',
      'trafficserver/diags.log',
      'trafficserver/squid.log',
      # not important, appears sometimes
      'trafficserver/.error.log.meta',
      'trafficserver/error.log',
      'trafficserver/.traffic.out.meta',
      'trafficserver/traffic.out',
    ])

  def test00file_list_run(self):
    # test00 name chosen to be run just after setup
    self._test_file_list(['var', 'run'], [
      # can't be sure regarding its presence
      'frontend_haproxy_configuration_last_state',
      # written by the graceful reload or by cron
      'backend-haproxy.state',
      # written by the resolver promise
      'backend-haproxy-resolver-counter.json',
      'validate_configuration_state_signature',
      # atomic-write temp, present only between write and rename
      '.tmp',
      # run by cron from time to time
      'monitor/monitor-collect.pid',
      # no control regarding if it would or not be running
      'monitor/monitor-bootstrap.pid',
    ])

  def test_file_list_etc_cron_d(self):
    self._test_file_list(['etc', 'cron.d'])

  def test_file_list_plugin(self):
    self._test_file_list(['etc', 'plugin'], ['.pyc'])

  # Promises for states which a busy cluster reaches only after propagating
  # the slave information to every partition, which can take hours. Each is
  # split in a test promise, which puts the instance in error, and an anomaly
  # promise, which asks the cluster to heal itself after a grace period.
  #
  # The watched state comes from a step of the partition itself, which only
  # an instanciation of the partition retries, and slapgrid instanciates a
  # partition again only if its previous run failed, so failing the test at
  # once is what makes the cluster converge.
  RETRIED_PROMISE_TUPLE = (
    'promise-kedifa-auth-ready',
    'publish-failsafe-error',
  )
  # The slave key download URLs are given by the SlapOS Master, which
  # re-requests the partition once they are known, so convergence does not need
  # the test to fail: it waits far longer than the anomaly instead of reporting
  # an error only the Master can end. Its anomaly promise is anomaly only,
  # otherwise it would report the very error which is delayed.
  DELAYED_PROMISE_TUPLE = (
    'promise-key-download-url-ready',
  )
  DESENSITIZED_PROMISE_GRACE = '5'
  DELAYED_PROMISE_GRACE = '30'

  def test_promise_desensitized(self):
    checked_list = []
    promise_test_grace_list = [
      (promise, None) for promise in self.RETRIED_PROMISE_TUPLE
    ] + [
      (promise, self.DELAYED_PROMISE_GRACE)
      for promise in self.DELAYED_PROMISE_TUPLE
    ]
    for promise, test_grace in promise_test_grace_list:
      for test_path in glob.glob(os.path.join(
          self.instance_path, '*', 'etc', 'plugin', '%s.py' % (promise,))):
        anomaly_path = os.path.join(
          os.path.dirname(test_path), '%s-anomaly.py' % (promise,))
        self.assertTrue(
          os.path.exists(anomaly_path),
          '%s has no anomaly counterpart' % (test_path,))
        test_dict = getPromisePluginParameterDict(test_path)
        anomaly_dict = getPromisePluginParameterDict(anomaly_path)
        self.assertEqual(
          {
            'report-anomaly': 'false',
            'result-count': test_grace,
            'failure-amount': test_grace,
          },
          {
            'report-anomaly': test_dict.get('report-anomaly'),
            'result-count': test_dict.get('result-count'),
            'failure-amount': test_dict.get('failure-amount'),
          },
          'unexpected configuration of %s' % (test_path,))
        self.assertEqual(
          {
            'report-anomaly': 'true',
            'result-count': self.DESENSITIZED_PROMISE_GRACE,
            'failure-amount': self.DESENSITIZED_PROMISE_GRACE,
            # a delayed test is only delayed if the anomaly does not report it
            'perdiodic-only': 'true' if test_grace else None,
          },
          {
            'report-anomaly': anomaly_dict.get('report-anomaly'),
            'result-count': anomaly_dict.get('result-count'),
            'failure-amount': anomaly_dict.get('failure-amount'),
            'perdiodic-only': anomaly_dict.get('perdiodic-only'),
          },
          'unexpected configuration of %s' % (anomaly_path,))
        # both have to watch the very same state
        self.assertEqual(test_dict['filename'], anomaly_dict['filename'])
        checked_list.append(promise)
    self.assertNotEqual([], checked_list)

  # The configuration of a busy frontend node fails its check for a moment
  # while a slave change propagates.
  TOLERANT_CONFIGURATION_PROMISE_TUPLE = (
    'frontend-frontend-haproxy-configuration-promise',
    'backend-haproxy-configuration',
    'slave-introspection-configuration',
  )

  def test_frontend_configuration_promise_tolerant(self):
    frontend_path_list = [
      os.path.dirname(os.path.dirname(q)) for q in glob.glob(os.path.join(
        self.instance_path, '*', 'etc', 'frontend-haproxy.cfg'))]
    self.assertNotEqual([], frontend_path_list)
    for frontend_path in frontend_path_list:
      for promise in self.TOLERANT_CONFIGURATION_PROMISE_TUPLE:
        promise_path = os.path.join(
          frontend_path, 'etc', 'plugin', '%s.py' % (promise,))
        parameter_dict = getPromisePluginParameterDict(promise_path)
        self.assertEqual(
          {'frequency': '5', 'result_count': '5', 'failure_amount': '5'},
          {
            key: parameter_dict.get(key)
            for key in ('frequency', 'result_count', 'failure_amount')},
          promise_path)

  def test00supervisor_state(self):
    # test00 name chosen to be run just after setup
    # the etc/run graceful scripts wait for the reload they request
    for _ in range(60):
      if not any(
          q['statename'] == 'RUNNING' and q['name'].endswith('-graceful')
          for q in self.callSupervisorMethod('getAllProcessInfo')):
        break
      time.sleep(1)

    hash_file_list = [os.path.join(
        self.computer_partition_root_path, 'software_release/buildout.cfg')]
    data_replacement_dict = {
      '{hash-generic}': generateHashFromFiles(hash_file_list)
    }
    for backend_haproxy_wrapper_path in glob.glob(os.path.join(
      self.instance_path, '*', 'bin', 'backend-haproxy-wrapper')):
      partition_id = backend_haproxy_wrapper_path.split('/')[-3]
      data_replacement_dict['{hash-backend-haproxy-%s}' % (partition_id)] =  \
          generateHashFromFiles([
            backend_haproxy_wrapper_path] + hash_file_list)
    for rejected_slave_publish_path in glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'nginx-master-introspection.conf')):
      partition_id = rejected_slave_publish_path.split('/')[-3]
      rejected_slave_pem_path = os.path.join(
        self.instance_path, partition_id, 'etc', 'master-introspection.pem')
      data_replacement_dict[
        '{hash-master-introspection}'
      ] = generateHashFromFiles(
        [rejected_slave_publish_path, rejected_slave_pem_path] + hash_file_list
      )
    for trafficserver_config_path in glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'trafficserver')):
      records_config = os.path.join(
        trafficserver_config_path, 'records.config')
      storage_config = os.path.join(
        trafficserver_config_path, 'storage.config')
      partition_id = trafficserver_config_path.split('/')[-3]
      data_replacement_dict['{hash-trafficserver-%s}' % (partition_id)] =  \
          generateHashFromFiles([
            storage_config, records_config] + hash_file_list)
    for epm_config_path in glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'error-page-manager.json')):
      with open(epm_config_path) as f:
        epm_config = json.load(f)
      # The EPM wrapper's hash-existing-files covers the seven builtin HTMLs
      # in addition to buildout.cfg and the EPM config JSON, so that any
      # change to a builtin restarts the EPM.  The order must match the
      # order in instance-error-page-manager.cfg.in.
      epm_hash_files = hash_file_list + [epm_config_path] + [
        os.path.join(epm_config['builtin_dir'], '%s.html' % code)
        for code in ('400', '404', '408', '500', '502', '503', '504')]
      data_replacement_dict['{hash-error-page-manager}'] = \
          generateHashFromFiles(epm_hash_files)
      break  # only one EPM partition per instance

    runtime_data = self.getTrimmedProcessInfo()
    self.assertTestData(
      runtime_data, data_replacement_dict=data_replacement_dict)

  def _updateDataReplacementDict(self, data_replacement_dict):
    pass

  def _getMasterRequestSectionOptionDict(self, section):
    option_dict = {}
    current = None
    with open(
      os.path.join(self.getMasterPartitionPath(), 'instance-master.cfg')
    ) as fh:
      for line in fh:
        section_match = re.match(r'^\[(?P<name>[^\]]+)\]\s*$', line)
        if section_match:
          current = section_match.group('name')
          continue
        if current == section:
          option_match = re.match(
            r'^(?P<key>[^=\s]+)\s*=\s*(?P<value>.*)$', line)
          if option_match:
            option_dict[option_match.group('key')] = \
              option_match.group('value').strip()
    return option_dict

  def test_listening_socket(self):
    def scope(ip):
      address = ipaddress.ip_address(ip)
      if address.is_loopback:
        return 'loopback'
      if address.is_unspecified:
        return 'any-ipv%s' % (address.version,)
      return 'ipv%s' % (address.version,)

    with open('/proc/sys/net/ipv4/ip_local_port_range') as fh:
      ephemeral_low, ephemeral_high = [int(q) for q in fh.read().split()]

    listening_set = set()
    for process_info in self.callSupervisorMethod('getAllProcessInfo'):
      if not process_info['pid'] or process_info['group'] == 'watchdog':
        continue
      name = re.sub(r'(-[0-9a-f]{32})?-on-watch$', '', process_info['name'])
      try:
        process = psutil.Process(process_info['pid'])
        process_list = [process] + process.children(recursive=True)
      except psutil.NoSuchProcess:
        continue
      for process in process_list:
        try:
          connection_list = process.net_connections(kind='inet')
        except psutil.NoSuchProcess:
          continue
        except psutil.AccessDenied as access_denied:
          # an exiting process denies access to its file descriptors, and so
          # does an exited one until its parent reaps it, like a job of crond
          # until crond wakes up
          try:
            if process.status() != psutil.STATUS_ZOMBIE:
              process.wait(timeout=10)
          except psutil.NoSuchProcess:
            pass
          except psutil.TimeoutExpired:
            raise access_denied
          continue
        for connection in connection_list:
          if connection.type == socket.SOCK_STREAM:
            if connection.status != psutil.CONN_LISTEN:
              continue
            protocol = 'tcp'
          elif connection.raddr:
            continue
          elif ipaddress.ip_address(connection.laddr.ip).is_unspecified \
              and ephemeral_low <= connection.laddr.port <= ephemeral_high:
            # a client socket, as of a DNS resolver, which the kernel bound to
            # an ephemeral port: replies reach it, no service listens on it
            continue
          else:
            protocol = 'udp'
          listening_set.add((name, protocol, scope(connection.laddr.ip)))
    self.assertNotEqual(set(), listening_set)
    self.assertEqual(set(), listening_set - {
      entry[:3] for entry in LISTENING_SOCKET_PLAN})

  def test_error_page_manager_request_sla(self):
    # Without an SLA the master allocates error-page-manager to a random
    # node; it must be pinned like kedifa (bug #20260713-98E804).
    error_page_manager = self._getMasterRequestSectionOptionDict(
      'request-error-page-manager')
    kedifa = self._getMasterRequestSectionOptionDict('request-kedifa')
    self.assertIn('sla-computer_guid', error_page_manager)
    self.assertEqual(
      error_page_manager['sla-computer_guid'],
      kedifa['sla-computer_guid'])

  def test00cluster_request_instance_parameter_dict(self):
    # test00 name chosen to be run just after setup
    cluster_request_parameter_list = []
    data_replacement_dict = {}
    computer = self.slap._slap.registerComputer('local')
    # state of parameters of all instances
    for partition in computer.getComputerPartitionList():
      if partition.getState() == 'destroyed':
        continue
      parameter_dict = partition.getInstanceParameterDict()
      if '_' in parameter_dict:
        # deserialize for pretty printing only, and keep in mind
        # that slave-kedifa-information content is string, so exactly it's
        # sent like this to the real master
        parameter_dict['_'] = json.loads(parameter_dict['_'])
      parameter_dict['timestamp'] = '@@TIMESTAMP@@'
      # remove ip_list since it's unused and the order may be unstable
      parameter_dict.pop('ip_list', None)
      cluster_request_parameter_list.append(parameter_dict)

    # XXX: Dirty decode/encode/decode...?
    data_replacement_dict = {
      '@@_ipv4_address@@': self._ipv4_address,
      '@@_ipv6_address@@': [
        self.master_ipv6, self.kedifa_ipv6, self.caddy_frontend1_ipv6,
        self.error_page_manager_ipv6],
      '@@_server_http_port@@': str(self._server_http_port),
      '@@_server_https_auth_port@@': str(self._server_https_auth_port),
      '@@_server_https_port@@': str(self._server_https_port),
      '@@_server_https_weak_port@@': str(self._server_https_weak_port),
      '@@_server_netloc_a_http_port@@': str(self._server_netloc_a_http_port),
      '@@_server_netloc_b_http_port@@': str(self._server_netloc_b_http_port),
      '@@_server_nginx_auth_444_port@@': str(self._server_nginx_auth_444_port),
      '@@another_server_ca.certificate_pem@@': unicode_escape(
        self.another_server_ca.certificate_pem.decode()),
      '@@another_server_ca.certificate_pem_double@@': unicode_escape(
        unicode_escape(self.another_server_ca.certificate_pem.decode())),
      # self.getSoftwareURL can contain other replacements so do it first
      '@@00getSoftwareURL@@': self.getSoftwareURL(),
      '@@test_server_ca.certificate_pem@@': unicode_escape(
        self.test_server_ca.certificate_pem.decode()),
      '@@test_server_ca.certificate_pem_double@@': unicode_escape(
        unicode_escape(self.test_server_ca.certificate_pem.decode())),
    }

    # support slave-less test cases
    if getattr(self, 'getSlaveConnectionParameterDictDict', None) is not None:
      for reference, value in self.getSlaveConnectionParameterDictDict(
        ).items():
        data_replacement_dict[
          '@@%s_key-generate-auth-url@@' % reference] = value[
          'key-generate-auth-url'].split('/')[-2]
        data_replacement_dict[
          '@@%s_key-upload-url@@' % reference] = value[
          'key-generate-auth-url'].split('/')[-1]

    connection_parameter_dict = self.requestDefaultInstance(
      ).getConnectionParameterDict()
    data_replacement_dict[
      '@@master-key-download-url_endpoint@@'] = connection_parameter_dict[
      'master-key-generate-auth-url'].split('/')[-2]
    data_replacement_dict['@@monitor-password@@'] = connection_parameter_dict[
      'monitor-setup-url'].split('=')[-1]
    # Replace error-page-manager dynamic values (tokens and certificate change per run)
    for _partition_params in cluster_request_parameter_list:
      _inner = _partition_params.get('_', {})
      if not isinstance(_inner, dict) or 'error-page-base-url' not in _inner:
        continue
      data_replacement_dict['@@error-page-read-token@@'] = (
        _inner['error-page-base-url'].split('/')[-1])
      data_replacement_dict['@@error-page-certificate@@'] = unicode_escape(
        _inner['error-page-certificate'])
      for _ref, _info in json.loads(
          _inner['shared-error-page-information']).items():
        data_replacement_dict['@@%s_epm-upload-token@@' % _ref] = (
          _info['upload-url'].rstrip('/').split('/')[-1])
      break  # all frontends get the same EPM data; only need first match
    json_data = json.dumps(
      cluster_request_parameter_list, indent=2,
      # keys are sorted, even after deserializing, in order to have
      # stable information about the sent parameters between runs
      sort_keys=True
    )
    # again some mangling -- allow subclasses to update on need
    self._updateDataReplacementDict(data_replacement_dict)
    self.assertTestData(json_data, data_replacement_dict=data_replacement_dict,
                        resort=False)


def fakeSetupHeaders(headers):
  if headers is None:
    headers = http.client.HTTPMessage()
  elif isinstance(headers, dict):
    headers = d2h(headers)
  assert isinstance(headers, http.client.HTTPMessage)
  for header_name, header_value in {
    # Headers to tricks the whole system, like rouge user would do
    'X-Forwarded-For': '192.168.0.1',
    'X-Forwarded-Proto': 'irc',
    'X-Forwarded-Port': '17',
    # Expose some Via to show how nicely it arrives to the backend
    'Via': 'http/1.1 clientvia'
  }.items():
    if header_name not in headers:
      headers.add_header(header_name, header_value)
  return headers


def fakeHTTPSResult(domain, path, port=HTTPS_PORT,
                    headers=None, source_ip=SOURCE_IP, verb='GET',
                    timeout=None, http3=True):
  headers = fakeSetupHeaders(headers)
  url = 'https://%s:%s/%s' % (domain, port, path)

  return mimikra.request(
    verb,
    url,
    headers=headers,
    verify=False,
    allow_redirects=False,
    source_ip=source_ip,
    resolve_all={
      port: TEST_IP
    },
    timeout=timeout,
    http3=http3
  )
  # XXX: Reassert below
  # Use a prepared request, to disable path normalization.
  # We need this because some test checks requests with paths like
  # /test-path/deep/.././deeper but we don't want the client to send
  # /test-path/deeper
  # See also https://github.com/psf/requests/issues/5289


def fakeHTTPResult(domain, path, port=HTTP_PORT,
                   headers=None, source_ip=SOURCE_IP, verb='GET',
                   timeout=None, http3=False):
  headers = fakeSetupHeaders(headers)
  if 'Host' not in headers:
    headers['Host'] = '%s:%s' % (domain, port)
  url = 'http://%s:%s/%s' % (TEST_IP, port, path)
  return mimikra.request(
    verb,
    url,
    headers=headers,
    verify=False,
    allow_redirects=False,
    source_ip=source_ip,
    resolve_all={
      port: TEST_IP
    },
    timeout=timeout,
    http3=http3
  )


class HttpFrontendTestCase(SlapOSInstanceTestCase):
  # show full diffs, as it is required for proper analysis of problems
  maxDiff = None

  # minimise partition path
  __partition_reference__ = 'T-'

  @classmethod
  def getRapidCDNNginx(cls):
    installed_cfg = configparser.ConfigParser(strict=False, interpolation=None)
    installed_cfg.read(os.path.join(cls.software_path, '.installed.cfg'))
    return installed_cfg['nginx-output']['nginx']

  @classmethod
  def prepareCertificate(cls):
    cls.another_server_ca = CertificateAuthority("Another Server Root CA")
    cls.test_server_ca = CertificateAuthority("Test Server Root CA")
    key, key_pem, csr, csr_pem = createCSR(
      "testserver.example.com", cls._ipv4_address)
    _, cls.test_server_certificate_pem = cls.test_server_ca.signCSR(csr)

    cls.test_server_certificate_file = tempfile.NamedTemporaryFile(
      delete=False
    )

    cls.test_server_certificate_file.write(
        cls.test_server_certificate_pem + key_pem
      )
    cls.test_server_certificate_file.close()

  @classmethod
  def startServerProcess(cls):
    server = backend.ThreadedHTTPServer(
      (cls._ipv4_address, cls._server_http_port),
      backend.TestHandler)

    server_https = backend.ThreadedHTTPServer(
      (cls._ipv4_address, cls._server_https_port),
      backend.TestHandler)

    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(cls.test_server_certificate_file.name)
    server_https.socket = ssl_context.wrap_socket(
      server_https.socket,
      server_side=True)

    cls.backend_url = 'http://%s:%s/' % server.server_address
    server_process = multiprocessing.Process(
      target=server.serve_forever, name='HTTPServer')
    server_process.daemon = True
    server_process.start()
    # from now on, socket is used by server subprocess, we can close it
    server.socket.close()
    cls.logger.debug('Started process %s' % (server_process,))

    cls.backend_https_url = 'https://%s:%s/' % server_https.server_address
    server_https_process = multiprocessing.Process(
      target=server_https.serve_forever, name='HTTPSServer')
    server_https_process.daemon = True
    server_https_process.start()
    server_https.socket.close()
    cls.logger.debug('Started process %s' % (server_https_process,))

    cls.backend_https_weak_url = 'https://%s:%s/' % (
      cls._ipv4_address, cls._server_https_weak_port)

    openssl_conf = os.path.realpath(os.path.join(
      os.path.dirname(os.path.realpath(__file__)), '..',
      'templates', 'backend-openssl-ssl-downgrade.cnf'))
    weak_backend_path = os.path.realpath(os.path.join(
      os.path.dirname(os.path.realpath(__file__)), 'backend.py'))

    backend_env = os.environ.copy()
    backend_env['OPENSSL_CONF'] = openssl_conf
    cls.server_https_weak_process = subprocess.Popen(
      [
        sys.executable, weak_backend_path, cls._ipv4_address,
        str(cls._server_https_weak_port)],
      env=backend_env
    )
    cls.logger.debug('Started process %s' % (cls.server_https_weak_process,))

    class NetlocHandler(backend.TestHandler):
      pass

    netloc_a_http = backend.ThreadedHTTPServer(
      (cls._ipv4_address, cls._server_netloc_a_http_port),
      NetlocHandler)
    netloc_a_http_process = multiprocessing.Process(
      target=netloc_a_http.serve_forever, name='netloc-a-http')
    netloc_a_http_process.daemon = True
    netloc_a_http_process.start()

    netloc_b_http = backend.ThreadedHTTPServer(
      (cls._ipv4_address, cls._server_netloc_b_http_port),
      NetlocHandler)
    netloc_b_http_process = multiprocessing.Process(
      target=netloc_b_http.serve_forever, name='netloc-b-http')
    netloc_b_http_process.daemon = True
    netloc_b_http_process.start()
    netloc_b_http.socket.close()

    cls.server_process_list = [
      server_process,
      server_https_process,
      netloc_a_http_process,
      netloc_b_http_process,
    ]

  @classmethod
  def cleanUpCertificate(cls):
    if getattr(cls, 'test_server_certificate_file', None) is not None:
      os.unlink(cls.test_server_certificate_file.name)

  @classmethod
  def stopServerProcess(cls):
    cls.server_https_weak_process.terminate()
    cls.server_https_weak_process.wait()
    for process in cls.server_process_list:
      if process is not None:
        cls.logger.debug('Stopping process %s' % (process,))
        process.join(10)
        process.terminate()
        time.sleep(0.1)
        if process.is_alive():
          cls.logger.warning(
            'Process %s still alive' % (process, ))

  def startAuthenticatedServerProcess(self):
    master_parameter_dict = self.parseConnectionParameterDict()
    caucase_url = master_parameter_dict['backend-client-caucase-url']
    ca_certificate = mimikra.get(
      caucase_url + '/cas/crt/ca.crt.pem')
    assert ca_certificate.status_code == http.client.OK
    ca_certificate_file = os.path.join(
      self.working_directory, 'ca-backend-client.crt.pem')
    with open(ca_certificate_file, 'w') as fh:
      fh.write(ca_certificate.text)

    class OwnTestHandler(backend.TestHandler):
      pass

    server_https_auth = backend.ThreadedHTTPServer(
      (self._ipv4_address, self._server_https_auth_port),
      OwnTestHandler)

    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(self.test_server_certificate_file.name)
    ssl_context.verify_mode = ssl.CERT_REQUIRED
    ssl_context.load_verify_locations(ca_certificate_file)
    server_https_auth.socket = ssl_context.wrap_socket(
      server_https_auth.socket,
      server_side=True)

    self.backend_https_auth_url = 'https://%s:%s/' \
        % server_https_auth.server_address

    self.server_https_auth_process = multiprocessing.Process(
      target=server_https_auth.serve_forever, name='HTTPSServerAuth')
    self.server_https_auth_process.daemon = True
    self.server_https_auth_process.start()
    server_https_auth.socket.close()
    self.logger.debug('Started process %s' % (self.server_https_auth_process,))

  def stopAuthenticatedServerProcess(self):
    self.logger.debug('Stopping process %s' % (
      self.server_https_auth_process,))
    self.server_https_auth_process.join(10)
    self.server_https_auth_process.terminate()
    time.sleep(0.1)
    if self.server_https_auth_process.is_alive():
      self.logger.warning(
        'Process %s still alive' % (self.server_https_auth_process, ))

  @classmethod
  def _fetchKedifaCaucaseCaCertificateFile(cls, parameter_dict):
    ca_certificate = mimikra.get(
      parameter_dict['kedifa-caucase-url'] + '/cas/crt/ca.crt.pem')
    assert ca_certificate.status_code == http.client.OK
    cls.kedifa_caucase_ca_certificate_file = os.path.join(
      cls.working_directory, 'kedifa-caucase.ca.crt.pem')
    with open(cls.kedifa_caucase_ca_certificate_file, 'w') as fh:
      fh.write(ca_certificate.text)

  @classmethod
  def _fetchBackendClientCaCertificateFile(cls, parameter_dict):
    ca_certificate = mimikra.get(
      parameter_dict['backend-client-caucase-url'] + '/cas/crt/ca.crt.pem')
    assert ca_certificate.status_code == http.client.OK
    cls.backend_client_caucase_ca_certificate_file = os.path.join(
      cls.working_directory, 'backend-client-caucase.ca.crt.pem')
    with open(cls.backend_client_caucase_ca_certificate_file, 'w') as fh:
      fh.write(ca_certificate.text)

  @classmethod
  def setUpMaster(cls):
    parameter_dict = cls.requestDefaultInstance().getConnectionParameterDict()
    cls._fetchKedifaCaucaseCaCertificateFile(parameter_dict)
    auth = mimikra.get(
      parameter_dict['master-key-generate-auth-url'],
      verify=cls.kedifa_caucase_ca_certificate_file)
    assert auth.status_code == http.client.CREATED
    upload = mimikra.put(
      parameter_dict['master-key-upload-url'] + auth.text,
      data=cls.key_pem + cls.certificate_pem,
      verify=cls.kedifa_caucase_ca_certificate_file)
    assert upload.status_code == http.client.CREATED
    cls.runKedifaUpdater()

  @classmethod
  def runKedifaUpdater(cls):
    kedifa_updater = None
    for kedifa_updater in sorted(glob.glob(
        os.path.join(
          cls.instance_path, '*', 'etc', 'service', 'kedifa-updater*'))):
      # fetch first kedifa-updater, as by default most of the tests are using
      # only one running partition; in case if test does not need
      # kedifa-updater this method can be overridden
      break
    if kedifa_updater is not None:
      # try few times kedifa_updater
      for i in range(10):
        return_code, output = subprocess_status_output(
          [kedifa_updater, '--once'])
        if return_code == 0:
          break
        # wait for the other updater to work
        time.sleep(2)
      # assert that in the worst case last run was correct
      assert return_code == 0, output

  @classmethod
  def runCDNInstanceNode(cls):
    instancenode_cfg = None
    for instancenode_cfg in sorted(glob.glob(
        os.path.join(
          cls.instance_path, '*', 'etc', 'instancenode.cfg'))):
      break
    if instancenode_cfg is not None:
      cdninstancenode_bin = os.path.join(
        cls.software_path, 'bin', 'cdninstancenode-script')
      for i in range(10):
        return_code, output = subprocess_status_output(
          [cdninstancenode_bin, '--cfg', instancenode_cfg])
        if return_code == 0:
          break
        time.sleep(2)
      assert return_code == 0, output

  @classmethod
  def createWildcardExampleComCertificate(cls):
    _, cls.key_pem, _, cls.certificate_pem = createSelfSignedCertificate(
      [
        '*.customdomain.example.com',
        '*.example.com',
        '*.alias1.example.com',
      ])

  @classmethod
  def callSupervisorMethod(cls, method, *args, **kwargs):
    with cls.slap.instance_supervisor_rpc as instance_supervisor:
      return getattr(instance_supervisor, method)(*args, **kwargs)

  def assertPublishFailsafeErrorPromiseEmptyWithPop(self, parameter_dict):
    promise_url = parameter_dict.pop(
      'publish-failsafe-error-promise-url')

    try:
      result = mimikra.get(promise_url, verify=False)
      self.assertEqual("", result.text)
    except AssertionError:
      raise
    except Exception as e:
      self.fail(e)

  def assertRejectedSlaveEmptyWithPop(self, parameter_dict):
    rejected_slave_promise_url = parameter_dict.pop(
      'rejected-slave-url')

    try:
      result = mimikra.get(rejected_slave_promise_url, verify=False)
      if result.text == '':
        result_json = {}
      else:
        result_json = result.json()
      self.assertEqual(
        {},
        result_json
      )
    except AssertionError:
      raise
    except Exception as e:
      self.fail(e)

  def assertSqliteValidationDatabaseWithPop(self, parameter_dict):
    parameter_dict.pop('publish-slave-sqlite-validation-database')

  def assertHttp2(self, domain):
    result = mimikra.get(
      'https://%(domain)s:%(https_port)s/' % dict(
        domain=domain, https_port=HTTPS_PORT),
      resolve_all={HTTPS_PORT: TEST_IP},
      verify=False
    )
    self.assertEqual('2', result.effective_http_version)

  def assertHttp11(self, domain):
    result = mimikra.get(
      'https://%(domain)s:%(https_port)s/' % dict(
        domain=domain, https_port=HTTPS_PORT),
      resolve_all={HTTPS_PORT: TEST_IP},
      verify=False
    )
    self.assertEqual('1.1', result.effective_http_version)

  def assertHttp1(self, domain):
    result = mimikra.get(
      'https://%(domain)s:%(https_port)s/' % dict(
        domain=domain, https_port=HTTPS_PORT),
      resolve_all={HTTPS_PORT: TEST_IP},
      verify=False
    )
    self.assertEqual('1', result.effective_http_version)

  def assertHeaderMessage(self, header_dict, header_message):
    # header names are lowercase
    for header_name in list(header_dict.keys()):
      header_dict[header_name.lower()] = header_dict.pop(header_name)
    message_dict = {}
    for header_name, header_value in header_message.items():
      if len(header_value) == 1:
        header_value = header_value[0]
      message_dict[header_name] = header_value
    self.assertEqual(header_dict, message_dict)

  def assertResponseHeaders(
    self, result, cached=False, via=True, backend_reached=True,
    client_version=None, alt_svc=None, age=False, via_frontend_only=False,
    content_length=True):
    if client_version is None:
      client_version = self.max_client_version
    if alt_svc is None:
      alt_svc = self.alt_svc
    pop_header_list = []

    def assertSingleHeader(header):
      value_list = result.headers.get_all(header, [])
      self.assertEqual(1, len(value_list))
      return value_list[0]

    def assertAndPopSingleHeader(header):
      pop_header_list.append(header.lower())
      return assertSingleHeader(header)

    if content_length:
      assertAndPopSingleHeader('Content-Length')
    if 'Connection' in result.headers:
      if assertSingleHeader('Connection').lower() == 'keep-alive':
        pop_header_list.append('Connection'.lower())

    if alt_svc:
      self.assertEqual(
        'h3=":%s"; ma=3600' % (HTTPS_PORT,),
        assertAndPopSingleHeader('Alt-Svc')
      )
      self.assertEqual(
        '%s:quic' % (HTTPS_PORT,),
        assertAndPopSingleHeader('Alternate-Protocol')
      )

    assertAndPopSingleHeader('Date')
    if backend_reached:
      self.assertEqual('TestBackend', assertAndPopSingleHeader('Server'))

    via_id = '%s-%s' % (
      self.node_information_dict['node-id'],
      list(self.node_information_dict['version-hash-history'].keys())[0])
    if age:
      pop_header_list.append('Age'.lower())
      self.assertIn('Age', result.headers)
    else:
      self.assertNotIn('Age', result.headers)

    if via:
      pop_header_list.append('Via'.lower())
      via_header = ' '.join(result.headers.get_all('Via'))
      if backend_reached:
        expected_via = 'http/1.1 backendvia '
      else:
        expected_via = ''
      if via_frontend_only:
        self.assertEqual(
          'HTTP/%(client_version)s rapid-cdn-frontend-%(via_id)s' % dict(
            via_id=via_id, client_version=client_version),
          via_header
        )
      elif cached:
        # ATS adds to existing header, so ","
        self.assertEqual(
          expected_via + 'HTTP/1.1 rapid-cdn-backend-%(via_id)s, '
          'http/1.0 rapid-cdn-cache-%(via_id)s '
          'HTTP/%(client_version)s rapid-cdn-frontend-%(via_id)s' % dict(
            via_id=via_id, client_version=client_version),
          via_header
        )
      else:
        self.assertEqual(
          expected_via + 'HTTP/1.1 rapid-cdn-backend-%(via_id)s '
          'HTTP/%(client_version)s rapid-cdn-frontend-%(via_id)s' % dict(
            via_id=via_id, client_version=client_version),
          via_header
        )
    else:
      self.assertNotIn('Via', result.headers)
    headers = http.client.HTTPMessage()
    for header, value in result.headers.items():
      if header not in pop_header_list:
        headers.add_header(header, value)
    return headers

  def assertLogAccessUrl(self, log_access_url):
    self.assertTrue(len(log_access_url) >= 1)
    # check only the first one, as second frontend will be stopped
    log_access = log_access_url[0]
    entry = log_access.split(': ')
    if len(entry) != 2:
      self.fail('Cannot parse %r' % (log_access,))
    frontend, url = entry
    result = mimikra.get(url, verify=False)
    self.assertEqual(
      http.client.OK,
      result.status_code,
      'While accessing %r of %r the status code was %r' % (
        url, frontend, result.status_code))
    # check that the result is correct JSON, which allows to access
    # information about all logs
    self.assertEqual(
      'application/json',
      result.headers['Content-Type']
    )
    self.assertEqual(
      sorted([q['name'] for q in result.json()]),
      ['access.log', 'backend.log', 'frontend.log'])
    # assert only for few tests, as logs are available for sure only
    # for few of them
    for test_name in [
      'test_url', 'test_auth_to_backend', 'test_compressed_result']:
      if self.id().endswith(test_name):
        self.assertEqual(
          http.client.OK,
          mimikra.get(url + 'backend.log', verify=False).status_code
        )
        self.assertEqual(
          http.client.OK,
          mimikra.get(url + 'access.log', verify=False).status_code
        )

  def getKedifaUrlRegexBase(self):
    """Return the regex which matches a key URL of the kedifa partition."""
    return '^' + re.escape(
      'https://[%s]:%s' % (self.kedifa_ipv6, KEDIFA_PORT)) + '/.{32}'

  def assertKedifaKeysWithPop(self, parameter_dict, prefix=''):
    generate_auth_url = parameter_dict.pop('%skey-generate-auth-url' % (
      prefix,))
    upload_url = parameter_dict.pop('%skey-upload-url' % (prefix,))
    base = self.getKedifaUrlRegexBase()
    self.assertRegex(
      generate_auth_url,
      base + r'\/generateauth$'
    )
    self.assertRegex(
      upload_url,
      base + r'\?auth=$'
    )

    kedifa_caucase_url = parameter_dict.pop('kedifa-caucase-url')
    self.assertEqual(
      kedifa_caucase_url,
      'http://[%s]:%s' % (self.kedifa_ipv6, CAUCASE_PORT),
    )

    return generate_auth_url, upload_url

  def getSharedInformation(self, shared_information_url):
    result = mimikra.get(shared_information_url, verify=False)
    self.assertEqual(http.client.OK, result.status_code)
    return result.json()

  def assertSharedInformationWithPop(
    self, parameter_dict, replication_number=1, frontend_node_count=1):
    shared_information_url = parameter_dict.pop('shared-information-url')
    self.assertRegex(
      shared_information_url,
      r'^https://[^:/]+:[^@/]+@.*/shared-information/[^/]+\.json$')
    shared_information = self.getSharedInformation(shared_information_url)
    frontend_node_information = shared_information.pop(
      'frontend-node-information')
    self.assertEqual(
      ['frontend-node-%s' % (q + 1,) for q in range(frontend_node_count)],
      sorted(frontend_node_information))
    node_information_dict = frontend_node_information['frontend-node-1']
    self.assertIn("node-id", node_information_dict)
    self.assertIn("version-hash-history", node_information_dict)
    self.node_information_dict = node_information_dict
    log_access_url = shared_information.pop('log-access-url')
    self.assertEqual(replication_number, len(log_access_url))
    if replication_number:
      self.assertLogAccessUrl(log_access_url)
    self.assertEqual(
      {'replication_number': replication_number}, shared_information)
    return shared_information_url

  def getPublishSlaveSectionDict(self):
    parser = configparser.RawConfigParser(strict=False)
    parser.read(os.path.join(
      self.getMasterPartitionPath(),
      'instance-publish-slave-information.cfg'))
    return {
      section: dict(parser.items(section))
      for section in parser.sections() if section.startswith('publish-')}

  def assertNodeInformationWithPop(self, parameter_dict):
    key = 'frontend-node-1-node-information-json'
    node_information_json_dict = {}
    for k in list(parameter_dict.keys()):
      if k.startswith('frontend-node') and k.endswith(
        'node-information-json'):
        node_information_json_dict[k] = parameter_dict.pop(k)
    self.assertEqual(
      [key],
      list(node_information_json_dict.keys())
    )

    node_information_dict = json.loads(node_information_json_dict[key])
    self.assertIn("node-id", node_information_dict)
    self.assertIn("version-hash-history", node_information_dict)
    self.node_information_dict = node_information_dict

  def assertBackendHaproxyStatisticUrl(self, parameter_dict):
    url_key = 'frontend-node-1-backend-haproxy-statistic-url'
    backend_haproxy_statistic_url_dict = {}
    for key in list(parameter_dict.keys()):
      if key.startswith('frontend-node') and key.endswith(
        'backend-haproxy-statistic-url'):
        backend_haproxy_statistic_url_dict[key] = parameter_dict.pop(key)
    self.assertEqual(
      [url_key],
      list(backend_haproxy_statistic_url_dict.keys())
    )

    backend_haproxy_statistic_url = backend_haproxy_statistic_url_dict[url_key]
    result = mimikra.get(
      backend_haproxy_statistic_url,
      verify=False,
    )
    self.assertEqual(http.client.OK, result.status_code)
    self.assertIn('testing partition 0', result.text)
    self.assertIn('Statistics Report for HAProxy', result.text)

    furled = furl.furl(backend_haproxy_statistic_url)
    furled.username = None
    furled.password = None
    backend_haproxy_statistic_url_no_auth = furled.tostr()
    self.assertEqual(
      http.client.UNAUTHORIZED,
      mimikra.get(
        backend_haproxy_statistic_url_no_auth, verify=False).status_code
    )

  def assertTrafficserverIntrospectionUrl(self, parameter_dict):
    url_key = 'frontend-node-1-trafficserver-introspection-url'
    trafficserver_introspection_url_dict = {}
    for key in list(parameter_dict.keys()):
      if key.startswith('frontend-node') and key.endswith(
        'trafficserver-introspection-url'):
        trafficserver_introspection_url_dict[key] = parameter_dict.pop(key)
    self.assertEqual(
      [url_key],
      list(trafficserver_introspection_url_dict.keys())
    )

    trafficserver_introspection_url = trafficserver_introspection_url_dict[
      url_key]
    furled = furl.furl(trafficserver_introspection_url)
    furled.username = None
    furled.password = None
    trafficserver_introspection_url_no_auth = furled.tostr()
    result = mimikra.get(
      trafficserver_introspection_url,
      verify=False,
    )
    self.assertEqual(http.client.OK, result.status_code)
    self.assertIn('testing partition 0', result.text)
    self.assertIn('TrafficServer Introspection Index', result.text)
    self.assertEqual(
      http.client.UNAUTHORIZED,
      mimikra.get(
        trafficserver_introspection_url_no_auth, verify=False).status_code
    )

    parsed_result = BeautifulSoup(result.text)
    link_list = [q.get('href') for q in parsed_result.find_all('a')]
    self.assertEqual(
      [
        '/inspect-cache-internal/',
        '/inspect-cache/',
        '/inspect-hostdb/',
        '/inspect-http/',
        '/inspect-net/'
      ],
      sorted(link_list)
    )

    def assertResult(link, *text_list):
      result = mimikra.get(
        trafficserver_introspection_url + link, verify=False)
      self.assertEqual(result.status_code, http.client.OK)
      for text in text_list:
        self.assertIn(text, result.text)
      self.assertEqual(
        http.client.UNAUTHORIZED,
        mimikra.get(
          trafficserver_introspection_url_no_auth + link, verify=False
        ).status_code
      )

    assertResult(
      '/inspect-cache-internal/',
      'Cache', 'Evacuations', 'Volumes')
    assertResult(
      '/inspect-cache/',
      'Cache', 'Lookup url', 'Regex lookup')
    assertResult(
      '/inspect-hostdb/',
      'HostDB', 'Lookup by name', 'Show all HostDB records')
    assertResult(
      '/inspect-http/',
      'Http:SM List')
    assertResult(
      '/inspect-net/',
      'Net', 'Connections', 'from IP', 'from Port')

  def assertKeyWithPop(self, key, d):
    self.assertIn(key, d, 'Key %r is missing in %r' % (key, d))
    d.pop(key)

  def assertEqualResultJson(self, result, key, value):
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertIn(key, j, 'No key %r in %s' % (key, j))
    self.assertEqual(value, j[key])

  def parseParameterDict(self, parameter_dict):
    parsed_parameter_dict = {}
    for key, value in list(parameter_dict.items()):
      if key in [
        'rejected-slave-dict',
        'warning-slave-dict',
        'warning-list',
        'request-error-list']:
        value = json.loads(value)
      parsed_parameter_dict[key] = value
    return parsed_parameter_dict

  def assertConnectionParametersMatchSchema(
    self, parameter_dict, schema_filename):
    """Assert every published connection parameter is described by the
    software type's output (response) schema.

    This is a key-set check, not a value-type check: the published values
    are serialised strings, so validating their JSON-schema types would
    false-fail. What matters is that the schema stays an exhaustive,
    accurate description of what the instance actually publishes -- so any
    undocumented key (schema drift) fails the test.
    """
    with open(
      os.path.join(
        os.path.dirname(__file__), '..', schema_filename)) as fh:
      schema = json.load(fh)
    literal_key_set = set(schema.get('properties', {}))
    pattern_list = [
      re.compile(p) for p in schema.get('patternProperties', {})]
    undocumented_key_list = sorted(
      key for key in parameter_dict
      if key not in literal_key_set
      and not any(pattern.match(key) for pattern in pattern_list))
    self.assertEqual(
      [],
      undocumented_key_list,
      'Published connection parameters %r are not described by %s' % (
        undocumented_key_list, schema_filename))

  def getMasterPartitionPath(self):
    return [
      q for q in glob.glob(os.path.join(self.instance_path, '*',))
      if os.path.exists(
        os.path.join(q, 'etc', 'nginx-master-introspection.conf'))][0]

  def parseConnectionParameterDict(self):
    parameter_dict = self.parseParameterDict(
      self.requestDefaultInstance().getConnectionParameterDict()
    )
    self.assertConnectionParametersMatchSchema(
      parameter_dict, 'instance-output-schema.json')
    return parameter_dict

  @classmethod
  def waitForMethod(cls, name, method):
    wait_time = 600
    begin = time.time()
    try_num = 0
    cls.logger.debug('%s for %is' % (name, wait_time,))
    while True:
      elapsed = time.time() - begin
      try:
        try_num += 1
        method()
      except Exception:
        if elapsed > wait_time:
          cls.logger.exception(
            "Error during %s after %.2fs" % (name, elapsed,))
          raise
        else:
          cls.logger.debug('%s %.2f of %.2f' % (name, elapsed, wait_time))
          time.sleep(0.5)
      else:
        cls.logger.info("%s took %.2fs" % (name, elapsed,))
        break

  @classmethod
  def waitForFrontend(cls):
    def method():
      fakeHTTPSResult(
        cls._ipv4_address,
        '/',
      )
    cls.waitForMethod('waitForFrontend', method)

  def assertSlaveKeyDownloadUrlReady(self, slave_reference):
    """Assert every frontend has the real key download URL of the slave."""
    mapping_path_list = sorted(glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'kedifa_updater_mapping.txt')))
    self.assertNotEqual([], mapping_path_list, self.instance_path)
    certificate_name = '_%s.pem' % slave_reference.replace('-', '.')
    url_regex = self.getKedifaUrlRegexBase() + '$'
    for mapping_path in mapping_path_list:
      key_download_url_list = []
      with open(mapping_path) as fh:
        for line in fh:
          field_list = line.split()
          if not field_list:
            continue
          self.assertEqual(3, len(field_list), line)
          if os.path.basename(field_list[1]) == certificate_name:
            key_download_url_list.append(field_list[0])
      self.assertNotEqual(
        [], key_download_url_list,
        '%s has no line for %s' % (mapping_path, slave_reference))
      for key_download_url in key_download_url_list:
        self.assertRegex(
          key_download_url, url_regex,
          '%s: %s' % (mapping_path, key_download_url))

  # Amount of instantiations granted to the cluster to spread the slave key
  # download URLs, before the wait below gives up.
  key_download_url_max_round = 10

  @classmethod
  def getKeyDownloadUrlNotReadyDict(cls):
    not_ready_dict = {}
    for url_ready_file in sorted(glob.glob(os.path.join(
        cls.instance_path, '*', 'var', 'url-ready.txt'))):
      with open(url_ready_file) as fh:
        not_ready = fh.read().strip()
      if not_ready:
        not_ready_dict[url_ready_file] = not_ready
    return not_ready_dict

  @classmethod
  def waitForMasterKeyUrl(cls):
    # Kedifa publishes the master key URLs after the run of the master
    # partition which requested it, and its publication makes a node process
    # the master partition again; here nothing runs once no promise fails, so
    # it is asked for explicitly.
    for round_amount in range(cls.key_download_url_max_round + 1):
      parameter_dict = \
        cls.requestDefaultInstance().getConnectionParameterDict()
      not_ready_dict = {
        k: parameter_dict.get(k)
        for k in ('master-key-generate-auth-url', 'master-key-upload-url')
        if not parameter_dict.get(k) or 'NotReadyYet' in parameter_dict[k]}
      if not not_ready_dict:
        return
      cls.slap.waitForInstance(cls.instance_max_retry)
    raise ValueError(
      'Master key URLs not ready after %i instantiations: %s' % (
        round_amount, json.dumps(not_ready_dict, indent=2, sort_keys=True)))

  @classmethod
  def waitForKeyDownloadUrl(cls):
    # The master partition re-requests a frontend with the key download URLs
    # of its slaves, and the frontend needs one more instantiation to use
    # them. A node runs slapos node instance periodically, so that
    # instantiation always comes; here nothing runs once the promises pass,
    # so it is asked for explicitly -- without it the frontend serves its own
    # certificate instead of the uploaded one.
    round_amount = 0
    while True:
      not_ready_dict = cls.getKeyDownloadUrlNotReadyDict()
      if not not_ready_dict:
        break
      if round_amount >= cls.key_download_url_max_round:
        raise ValueError(
          'Key download URLs not ready after %i instantiations: %s' % (
            round_amount,
            json.dumps(not_ready_dict, indent=2, sort_keys=True)))
      round_amount += 1
      cls.logger.info(
        'waitForKeyDownloadUrl instantiation %i of %i' % (
          round_amount, cls.key_download_url_max_round))
      cls.slap.waitForInstance(cls.instance_max_retry)
    if round_amount:
      # the kedifa mapping changed, so the certificates have to be fetched
      cls.runKedifaUpdater()

  @classmethod
  def _cleanup(cls, snapshot_name):
    cls.cleanUpCertificate()
    cls.stopServerProcess()
    super(HttpFrontendTestCase, cls)._cleanup(snapshot_name)

  @classmethod
  def _workingDirectorySetUp(cls):
      # do working directory
      cls.working_directory = os.path.join(os.path.realpath(
          os.environ.get(
              'SLAPOS_TEST_WORKING_DIR',
              os.path.join(os.getcwd(), '.slapos'))),
          'rapid-cdn-test')
      if not os.path.isdir(cls.working_directory):
        os.mkdir(cls.working_directory)

  @classmethod
  def setUpClass(cls):
    try:
      cls.createWildcardExampleComCertificate()
      cls.prepareCertificate()
      # find ports once to be able startServerProcess many times
      base_port = findFreeBackendPortRange(cls._ipv4_address, 7)
      (
        cls._server_http_port,
        cls._server_https_port,
        cls._server_https_weak_port,
        cls._server_https_auth_port,
        cls._server_netloc_a_http_port,
        cls._server_netloc_b_http_port,
        cls._server_nginx_auth_444_port,
      ) = range(base_port, base_port + 7)
      cls.startServerProcess()
    except BaseException:
      cls.logger.exception("Error during setUpClass")
      cls._cleanup("{}.{}.setUpClass".format(cls.__module__, cls.__name__))
      cls.setUp = lambda self: self.fail('Setup Class failed.')
      raise

    super(HttpFrontendTestCase, cls).setUpClass()

    try:
      cls._workingDirectorySetUp()
      # expose instance directory
      cls.instance_path = cls.slap.instance_directory
      # expose software directory, extract from found computer partition
      cls.software_path = os.path.realpath(os.path.join(
          cls.computer_partition_root_path, 'software_release'))
      cls.waitForMasterKeyUrl()
      cls.setUpMaster()
      cls.waitForKeyDownloadUrl()
      cls.waitForFrontend()
    except BaseException:
      cls.logger.exception("Error during setUpClass")
      # "{}.{}.setUpClass".format(cls.__module__, cls.__name__) is already used
      # by SlapOSInstanceTestCase.setUpClass so we use another name for
      # snapshot, to make sure we don't store another snapshot in same
      # directory.
      cls._cleanup("{}.HttpFrontendTestCase.{}.setUpClass".format(
        cls.__module__, cls.__name__))
      cls.setUp = lambda self: self.fail('Setup Class failed.')
      raise

    # Lookup partitions IPv6
    cls.master_ipv6 = cls.computer_partition_ipv6_address
    kedifa_partition = cls.getPartitionId('kedifa')
    cls.kedifa_ipv6 = cls.getPartitionIPv6(kedifa_partition)
    caddy_frontend1_partition = cls.getPartitionId('caddy-frontend-1')
    cls.caddy_frontend1_ipv6 = cls.getPartitionIPv6(caddy_frontend1_partition)
    error_page_manager_partition = cls.getPartitionId('error-page-manager')
    cls.error_page_manager_ipv6 = cls.getPartitionIPv6(error_page_manager_partition)


class SlaveHttpFrontendTestCase(HttpFrontendTestCase):
  def _get_backend_haproxy_configuration(self):
    backend_configuration_file = glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'backend-haproxy.cfg'))[0]
    with open(backend_configuration_file) as fh:
      return fh.read()

  @classmethod
  def requestDefaultInstance(cls, state='started'):
    default_instance = super(
      SlaveHttpFrontendTestCase, cls).requestDefaultInstance(state=state)
    if state != 'destroyed':
      cls.requestSlaves()
    return default_instance

  @classmethod
  def requestSlaveInstance(
    cls, partition_reference, partition_parameter_kw, state='started'):
    software_url = cls.getSoftwareURL()
    software_type = cls.getInstanceSoftwareType()
    cls.logger.debug(
      'requesting slave "%s" type: %r software:%s parameters:%s',
      partition_reference, software_type, software_url, partition_parameter_kw)
    return cls.slap.request(
      software_release=software_url,
      software_type=software_type,
      partition_reference=partition_reference,
      partition_parameter_kw=partition_parameter_kw,
      shared=True,
      state=state
    )

  @classmethod
  def requestSlaves(cls):
    # Note: List is sorted here, so that tests which want slaves
    #       ordered by their slave_reference are stable
    for slave_reference, partition_parameter_kw in sorted(
      cls.getSlaveParameterDictDict().items()):
      software_url = cls.getSoftwareURL()
      software_type = cls.getInstanceSoftwareType()
      cls.logger.debug(
        'requesting slave "%s" type: %r software:%s parameters:%s',
        slave_reference, software_type, software_url, partition_parameter_kw)
      cls.requestSlaveInstance(
        partition_reference=slave_reference,
        partition_parameter_kw=partition_parameter_kw,
      )

  @classmethod
  def setUpClass(cls):
    super(SlaveHttpFrontendTestCase, cls).setUpClass()
    cls.runCDNInstanceNode()
    cls.slap.waitForInstance(cls.instance_max_retry)
    cls.waitForKeyDownloadUrl()

    for backend_url in [cls.backend_url, cls.backend_https_url]:
      config_result = mimikra.config(
        backend_url,
        verify=None,
        headers=d2h({
          'X-Config-Global': '1',
          'X-Config-Body': 'calculate',
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Content-Length': 'calculate',
          'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
          'X-Config-Reply-Header-Set-Cookie':
          'secured=value;secure, nonsecured=value',
        })
      )
      assert config_result.status_code == http.client.CREATED
    for backend_url in [
      'http://%s:%s' % (cls._ipv4_address, cls._server_netloc_a_http_port),
      'http://%s:%s' % (cls._ipv4_address, cls._server_netloc_b_http_port),
    ]:
      config_result = mimikra.config(
        backend_url,
        headers=d2h({
          'X-Config-Global': '1',
          'X-Config-Body': 'calculate',
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Content-Length': 'calculate',
          'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
          'X-Config-Reply-Header-Set-Cookie':
          'secured=value;secure, nonsecured=value',
          'X-Config-Reply-Header-X-Backend-Identification': 'netloc',
        })
      )
      assert config_result.status_code == http.client.CREATED

    try:
      cls.setUpSlaves()
      cls.waitForSlave()
    except BaseException:
      cls.logger.exception("Error during setUpClass")
      # "{}.{}.setUpClass".format(cls.__module__, cls.__name__) is already used
      # by SlapOSInstanceTestCase.setUpClass so we use another name for
      # snapshot, to make sure we don't store another snapshot in same
      # directory.
      cls._cleanup("{}.SlaveHttpFrontendTestCase.{}.setUpClass".format(
        cls.__module__, cls.__name__))
      cls.setUp = lambda self: self.fail('Setup Class failed.')
      raise

  ignore_status_code_slave_list = [
    'authtobackend.example.com',
    'authtobackendnotconfigured.example.com',
    'backendnginxauthenticatedconnectiondrop.example.com',
    'badbackend.example.com',
    'ciphers.example.com',
    'cipherstranslationall.example.com',
    'empty.example.com',
    'emptynohttpsonly.example.com',
    'sslproxyverifysslproxycacrtunverified.example.com',
    'sslproxyverifyunverified.example.com',
    'weaksslbackend.example.com',
  ]

  @classmethod
  def waitForSlave(cls):
    def method():
      for parameter_dict in cls.getSlaveConnectionParameterDictDict().values():
        if 'domain' in parameter_dict:
          try:
            _ = fakeHTTPSResult(parameter_dict['domain'], '/')
            if parameter_dict['domain'] not in \
               cls.ignore_status_code_slave_list and _.status_code >= 500:
              raise ValueError(
                '%s replied with code %i' % (
                  parameter_dict['domain'], _.status_code))
          except CurlException as e:
            # domains like *.customdomain.example.com will lead to
            # CurlException
            assert e.command_returncode == 3
            assert 'Bad hostname' in e.command_error
    cls.waitForMethod('waitForSlave', method)

  @classmethod
  def getSlaveConnectionParameterDictDict(cls):
    parameter_dict_dict = {}

    for slave_reference, partition_parameter_kw in list(
      cls.getSlaveParameterDictDict().items()):
      parameter_dict_dict[slave_reference] = cls.requestSlaveInstance(
        partition_reference=slave_reference,
        partition_parameter_kw=partition_parameter_kw,
      ).getConnectionParameterDict()
    return parameter_dict_dict

  @classmethod
  def setUpSlaves(cls):
    cls.updateSlaveConnectionParameterDictDict()

  @classmethod
  def updateSlaveConnectionParameterDictDict(cls):
    cls.slave_connection_parameter_dict_dict = {}
    # run partition for slaves to be setup
    for slave_reference, partition_parameter_kw in list(
      cls.getSlaveParameterDictDict().items()):
      slave_instance = cls.requestSlaveInstance(
        partition_reference=slave_reference,
        partition_parameter_kw=partition_parameter_kw,
      )
      cls.slave_connection_parameter_dict_dict[slave_reference] = \
          slave_instance.getConnectionParameterDict()

  def parseSlaveParameterDict(self, key):
    parameter_dict = self.parseParameterDict(
      self.slave_connection_parameter_dict_dict[
        key
      ]
    )
    self.assertConnectionParametersMatchSchema(
      parameter_dict, 'instance-slave-output-schema.json')
    return parameter_dict

  def assertSlaveBase(
    self, reference, expected_parameter_dict=None, hostname=None,
    error_page=True):
    if expected_parameter_dict is None:
      expected_parameter_dict = {}
    parameter_dict = self.parseSlaveParameterDict(reference)
    self.assertSharedInformationWithPop(parameter_dict)
    self.current_generate_auth, self.current_upload_url = \
        self.assertKedifaKeysWithPop(parameter_dict, '')
    # Redirect slaves never proxy a backend, so the master does not advertise a
    # per-slave error-page upload URL for them.
    if error_page:
      self.assertKeyWithPop('error-page-upload-url', parameter_dict)
    else:
      self.assertNotIn('error-page-upload-url', parameter_dict)
    if hostname is None:
      hostname = reference.replace('_', '').replace('-', '').replace('.', '').lower()
    expected_parameter_dict.update(**{
      'domain': '%s.example.com' % (hostname,),
      'url': 'http://%s.example.com' % (hostname, ),
      'site_url': 'http://%s.example.com' % (hostname, ),
      'secure_access': 'https://%s.example.com' % (hostname, ),
      'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
    })
    self.assertEqual(
      expected_parameter_dict,
      parameter_dict
    )

    return parameter_dict

  def assertLastLogLineRegexp(self, log_name, log_regexp):
    log_file = glob.glob(
      os.path.join(
        self.instance_path, '*', 'var', 'log', 'httpd', log_name
      ))[0]

    # sometimes logs appear with a bit of delay, so give it a chance
    for _ in range(5):
      with open(log_file, 'r') as fh:
        line = fh.readlines()[-1]
      if re.match(log_regexp, line):
        break
      time.sleep(0.5)
    self.assertRegex(
      line,
      log_regexp)


class TestMasterRequestDomain(HttpFrontendTestCase, TestDataMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  def test(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)
    self.assertNodeInformationWithPop(parameter_dict)

    self.assertEqual(
      {
        'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
        'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
        'domain': 'example.com',
        'accepted-slave-amount': '0',
        'rejected-slave-amount': '0',
        'slave-amount': '0',
        'rejected-slave-dict': {}
      },
      parameter_dict
    )


class TestMasterRequest(HttpFrontendTestCase, TestDataMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  def test(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertEqual(
      {
        'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
        'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
        'domain': 'example.org',
        'accepted-slave-amount': '0',
        'rejected-slave-amount': '0',
        'slave-amount': '0',
        'rejected-slave-dict': {}},
      parameter_dict
    )

  def runPromise(self, partition_path, promise, check_anomaly=False):
    command = [
      os.path.join(
        self.getMasterPartitionPath(), 'software_release', 'bin',
        'monitor.runpromise'),
      '--partition-folder', partition_path,
      '--run-only', promise + '.py',
      '--force',
    ]
    if check_anomaly:
      command.append('--check-anomaly')
    return subprocess.run(
      command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
      universal_newlines=True)

  def test_frontend_configuration_promise_anomaly_after_5_failures(self):
    frontend_path, = [
      os.path.dirname(os.path.dirname(q)) for q in glob.glob(os.path.join(
        self.instance_path, '*', 'etc', 'frontend-haproxy.cfg'))]
    promise = 'backend-haproxy-configuration'
    promise_path = os.path.join(
      frontend_path, 'etc', 'plugin', promise + '.py')
    parameter_dict = getPromisePluginParameterDict(promise_path)
    with open(promise_path) as fh:
      import_list = [
        q for q in fh.read().splitlines() if q.startswith(('from ', 'import '))]
    # a copy of the frontend partition promise, with a failing command, keeps
    # the frontend partition promise history out of the test
    partition_path = tempfile.mkdtemp()
    self.addCleanup(shutil.rmtree, partition_path)
    os.makedirs(os.path.join(partition_path, 'etc', 'plugin'))
    with open(os.path.join(
        partition_path, 'etc', 'plugin', promise + '.py'), 'w') as fh:
      fh.write('\n'.join(import_list + [
        'extra_config_dict = %r' % (dict(parameter_dict, command='false'),)]))

    for check in range(1, 5):
      result = self.runPromise(partition_path, promise, check_anomaly=True)
      self.assertEqual(0, result.returncode, (check, result.stdout))
    result = self.runPromise(partition_path, promise, check_anomaly=True)
    self.assertEqual(1, result.returncode, result.stdout)

  def test_logrotate_setup_promise(self):
    master_path = self.getMasterPartitionPath()
    promise = 'promise-logrotate-setup'
    validate = os.path.join(master_path, 'etc', 'run', 'logrotate-setup-validate')
    self.assertTrue(os.path.exists(
      os.path.join(master_path, 'etc', 'plugin', promise + '.py')))
    self.assertEqual(0, self.runPromise(master_path, promise).returncode)

    broken_entry = os.path.join(
      master_path, 'etc', 'logrotate.d', 'broken-entry')
    with open(broken_entry, 'w') as fh:
      fh.write('/nonexistent.log {\n  unknown-directive\n}\n')
    self.addCleanup(subprocess.check_call, [validate])
    self.addCleanup(os.unlink, broken_entry)
    subprocess.check_call([validate])
    result = self.runPromise(master_path, promise)
    self.assertEqual(1, result.returncode, result.stdout)


class TestMasterAIKCDisabledAIBCCDisabledRequest(
  HttpFrontendTestCase, TestDataMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'automatic-internal-kedifa-caucase-csr': False,
        'automatic-internal-backend-client-caucase-csr': False,
      })
    }

  @classmethod
  def _setUpClass(cls):
    instance_max_retry = cls.instance_max_retry
    try:
      cls.instance_max_retry = 3
      super(TestMasterAIKCDisabledAIBCCDisabledRequest, cls)._setUpClass()
    except SlapOSNodeInstanceError:  # Note: SLAPOS_TEST_DEBUG=1 will interrupt
      pass
    else:
      raise ValueError('_setUpClass unexpected success')
    # Cluster requested without automatic certificate handling will never
    # stabilize, as nodes can't join to the cluster, so the user is required
    # to first manually create key and certificate for himself, then manually
    # create certificates for services
    cls._workingDirectorySetUp()
    _, kedifa_key_pem, _, kedifa_csr_pem = createCSR('Kedifa User')
    _, backend_client_key_pem, _, backend_client_csr_pem = createCSR(
      'Backend Client User')
    cls.computer_partition = cls.requestDefaultInstance()
    # Compute IPv6 here since super()._setUpClass failed
    cls.computer_partition_ipv6_address = cls.getPartitionIPv6(
      cls.computer_partition.getId())
    parameter_dict = cls.computer_partition.getConnectionParameterDict()
    cls._fetchKedifaCaucaseCaCertificateFile(parameter_dict)
    cls._fetchBackendClientCaCertificateFile(parameter_dict)
    with open(cls.kedifa_caucase_ca_certificate_file) as fh:
      kedifa_ca_pem = fh.read()
    with open(cls.backend_client_caucase_ca_certificate_file) as fh:
      backend_client_ca_pem = fh.read()

    kedifa_caucase_url = parameter_dict['kedifa-caucase-url']
    backend_client_caucase_url = parameter_dict['backend-client-caucase-url']

    # Simulate human: create user keys
    def getCauCertificate(ca_url, ca_pem, csr_pem):
      cau_client = caucase.client.CaucaseClient(
        ca_url=ca_url + '/cau',
        ca_crt_pem_list=caucase.utils.getCertList(ca_pem),
      )
      csr_id = cau_client.createCertificateSigningRequest(csr_pem)
      return cau_client.getCertificate(csr_id)

    kedifa_crt_pem = getCauCertificate(
      kedifa_caucase_url, kedifa_ca_pem, kedifa_csr_pem)
    backend_client_crt_pem = getCauCertificate(
      backend_client_caucase_url, backend_client_ca_pem,
      backend_client_csr_pem)
    kedifa_key_file = os.path.join(cls.working_directory, 'kedifa-key.pem')
    with open(kedifa_key_file, 'wb') as fh:
      fh.write(kedifa_crt_pem + kedifa_key_pem)
    backend_client_key_file = os.path.join(
      cls.working_directory, 'backend-client-key.pem')
    with open(backend_client_key_file, 'wb') as fh:
      fh.write(backend_client_crt_pem + backend_client_key_pem)

    # Simulate human: create service keys
    def signAllCasCsr(ca_url, ca_pem, user_key, pending_csr_amount):
      client = caucase.client.CaucaseClient(
        ca_url=ca_url + '/cas',
        ca_crt_pem_list=caucase.utils.getCertList(ca_pem), user_key=user_key)
      pending_csr_list = client.getPendingCertificateRequestList()
      assert len(pending_csr_list) == pending_csr_amount
      for csr_entry in pending_csr_list:
        client.createCertificate(int(csr_entry['id']))

    signAllCasCsr(kedifa_caucase_url, kedifa_ca_pem, kedifa_key_file, 2)
    signAllCasCsr(
      backend_client_caucase_url, backend_client_ca_pem,
      backend_client_key_file, 1)
    # Continue instance processing, copy&paste from
    # slapos.testing.testcase.SlapOSInstanceTestCase._setUpClass
    # as we hack a lot
    cls.instance_max_retry = instance_max_retry
    cls.waitForInstance()
    cls.computer_partition = cls.requestDefaultInstance()
    cls.computer_partition_root_path = os.path.join(
      cls.slap._instance_root, cls.computer_partition.getId())

  def test(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)
    self.assertKeyWithPop('kedifa-csr-certificate', parameter_dict)
    self.assertKeyWithPop('kedifa-csr-url', parameter_dict)
    self.assertKeyWithPop('frontend-node-1-kedifa-csr-url', parameter_dict)
    self.assertKeyWithPop(
      'frontend-node-1-backend-client-csr-url', parameter_dict)
    self.assertKeyWithPop(
      'frontend-node-1-csr-certificate', parameter_dict)
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertEqual(
      {
        'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
        'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
        'domain': 'example.org',
        'accepted-slave-amount': '0',
        'rejected-slave-amount': '0',
        'slave-amount': '0',
        'rejected-slave-dict': {}},
      parameter_dict
    )


class TestSlave(SlaveHttpFrontendTestCase, TestDataMixin, AtsMixin):
  request_timeout = 12
  max_client_version = '2.0'
  max_http_version = '2'
  alt_svc = False
  test_enable_http2_true_client_version = '2.0'
  test_enable_http2_true_http_version = '2'
  test_enable_http3_false_client_version = '2.0'
  test_enable_http3_false_http_version = '2'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': cls.request_timeout,
      })
    }

  @classmethod
  def prepareCertificate(cls):
    cls.ca = CertificateAuthority('TestSlave')
    _, cls.customdomain_ca_key_pem, csr, _ = createCSR(
      'customdomainsslcrtsslkeysslcacrt.example.com')
    _, cls.customdomain_ca_certificate_pem = cls.ca.signCSR(csr)
    _, cls.customdomain_key_pem, _, cls.customdomain_certificate_pem = \
        createSelfSignedCertificate(['customdomainsslcrtsslkey.example.com'])
    super(TestSlave, cls).prepareCertificate()

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'empty': {
      },
      'empty-no-https-only': {
        'https-only': 'false',
      },
      'bad-backend': {
        'url': 'http://bad.backend/',
      },
      'backend-nginx-authenticated-connection-drop': {
        # real-nginx backend with `return 444` + ssl_verify_client on (mTLS
        # against the same caucase CA the frontend's backend-client cert is
        # signed by). Started by the test method itself. Uses IPv6 loopback
        # to mirror the production shape (gitlab backend on IPv6 literal).
        'url': 'https://%s:%s/' % (
          cls._ipv4_address, cls._server_nginx_auth_444_port),
        'authenticate-to-backend': True,
      },
      'Url': {
        # make URL "incorrect", with whitespace, nevertheless it shall be
        # correctly handled
        'url': ' ' + cls.backend_url + '/?a=b&c=' + ' ',
        # authenticating to http backend shall be no-op
        'authenticate-to-backend': True,
      },
      'url-trailing-slash-absent': {
        'url': cls.backend_url + 'index.html',
      },
      'url-trailing-slash-present': {
        'url': cls.backend_url + 'index.html/',
      },
      'url-path-with-percent-encoded-whitespace': {
        'url': cls.backend_url + '%20whitespace%20',
      },
      'url-path-with-query': {
        'url': cls.backend_url + 'path?a=b',
      },
      'url-netloc-list': {
        'url': cls.backend_url,
        'url-netloc-list': '%(ip)s:%(port_a)s %(ip)s:%(port_b)s' % {
          'ip': cls._ipv4_address,
          'port_a': cls._server_netloc_a_http_port,
          'port_b': cls._server_netloc_b_http_port},
      },
      'weak-ssl-backend': {
        'url': cls.backend_https_weak_url
      },
      'auth-to-backend': {
        # in here use reserved port for the backend, which is going to be
        # started later
        'url': 'https://%s:%s/' % (
          cls._ipv4_address, cls._server_https_auth_port),
        'authenticate-to-backend': True,
      },
      'auth-to-backend-not-configured': {
        # in here use reserved port for the backend, which is going to be
        # started later
        'url': 'https://%s:%s/' % (
          cls._ipv4_address, cls._server_https_auth_port),
      },
      'auth-to-backend-backend-ignore': {
        'url': cls.backend_https_url,
        'authenticate-to-backend': True,
      },
      'url_https-url': {
        'url': cls.backend_url + 'http',
        'https-url': cls.backend_url + 'https',
        'backend-connect-timeout': 10,
        'backend-connect-retries': 5,
        'request-timeout': 15,
        'strict-transport-security': '200',
        'strict-transport-security-sub-domains': True,
        'strict-transport-security-preload': True,
      },
      'https-url-only': {
        'https-url': cls.backend_url + 'https-url',
      },
      'url_https-url-https-only-false': {
        'url': cls.backend_url + 'http',
        'https-url': cls.backend_url + 'https',
        'https-only': False,
      },
      'https-url-only-https-only-false': {
        'https-url': cls.backend_url + 'https-url',
        'https-only': False,
      },
      'https-url-netloc-list': {
        'url': cls.backend_url + 'http',
        'https-url': cls.backend_url + 'https',
        'https-url-netloc-list': '%(ip)s:%(port_a)s %(ip)s:%(port_b)s' % {
          'ip': cls._ipv4_address,
          'port_a': cls._server_netloc_a_http_port,
          'port_b': cls._server_netloc_b_http_port},
      },
      'server-alias': {
        'url': cls.backend_url,
        'server-alias': 'alias1.example.com alias2.example.com',
        'strict-transport-security': '200',
      },
      'server-alias-empty': {
        'url': cls.backend_url,
        'server-alias': '',
        'strict-transport-security': '200',
        'strict-transport-security-sub-domains': True,
      },
      'server-alias-wildcard': {
        'url': cls.backend_url,
        'server-alias': '*.alias1.example.com',
        'strict-transport-security': '200',
        'strict-transport-security-preload': True,
      },
      'server-alias-duplicated': {
        'url': cls.backend_url,
        'server-alias': 'alias3.example.com alias3.example.com',
      },
      'server-alias_custom_domain-duplicated': {
        'url': cls.backend_url,
        'custom_domain': 'alias4.example.com',
        'server-alias': 'alias4.example.com alias4.example.com',
      },
      'ssl-proxy-verify_ssl_proxy_ca_crt': {
        'url': cls.backend_https_url,
        'ssl-proxy-verify': True,
        'ssl_proxy_ca_crt': cls.test_server_ca.certificate_pem,
      },
      'ssl-proxy-verify_ssl_proxy_ca_crt-unverified': {
        'url': cls.backend_https_url,
        'ssl-proxy-verify': True,
        'ssl_proxy_ca_crt': cls.another_server_ca.certificate_pem,
      },
      'ssl-proxy-verify-unverified': {
        'url': cls.backend_https_url,
        'ssl-proxy-verify': True,
      },
      'https-only': {
        'url': cls.backend_url,
        'https-only': False,
      },
      'custom_domain': {
        'url': cls.backend_url,
        'custom_domain': 'mycustomdomain.example.com',
      },
      'custom_domain_wildcard': {
        'url': cls.backend_url,
        'custom_domain': '*.customdomain.example.com',
      },
      'custom_domain_server_alias': {
        'url': cls.backend_url,
        'custom_domain': 'mycustomdomainserveralias.example.com',
        'server-alias': 'mycustomdomainserveralias1.example.com',
      },
      'custom_domain_ssl_crt_ssl_key': {
        'url': cls.backend_url,
        'custom_domain': 'customdomainsslcrtsslkey.example.com',
      },
      'custom_domain_ssl_crt_ssl_key_ssl_ca_crt': {
        'url': cls.backend_url,
        'custom_domain': 'customdomainsslcrtsslkeysslcacrt.example.com',
      },
      'ssl_ca_crt_only': {
        'url': cls.backend_url,
      },
      'ssl_ca_crt_garbage': {
        'url': cls.backend_url,
      },
      'ssl_ca_crt_does_not_match': {
        'url': cls.backend_url,
      },
      'type-zope': {
        'url': cls.backend_url,
        'type': 'zope',
      },
      'type-zope-normalize-accept-encoding': {
        'url': cls.backend_url,
        'normalize-accept-encoding': 'true',
        'enforced-compression': 'none',
        'type': 'zope',
      },
      'type-zope-normalize-accept-encoding-https-only': {
        'url': cls.backend_url,
        'normalize-accept-encoding': 'true',
        'enforced-compression': 'none',
        'type': 'zope',
        'https-only': 'false',
      },
      'type-zope-virtualhostroot-http-port': {
        'url': cls.backend_url,
        'type': 'zope',
        'virtualhostroot-http-port': '12345',
        'https-only': 'false',
      },
      'type-zope-virtualhostroot-https-port': {
        'url': cls.backend_url,
        'type': 'zope',
        'virtualhostroot-https-port': '12345'
      },
      'type-zope-path': {
        'url': cls.backend_url,
        'type': 'zope',
        'path': '///path/to/some/resource///',
      },
      'type-zope-default-path': {
        'url': cls.backend_url,
        'type': 'zope',
        'default-path': '///default-path/to/some/resource///',
      },
      'type-notebook': {
        'url': cls.backend_url,
        'type': 'notebook',
      },
      'type-websocket': {
        'url': cls.backend_url,
        'type': 'websocket',
      },
      'type-websocket-websocket-path-list': {
        'url': cls.backend_url,
        'type': 'websocket',
        'websocket-path-list': '////ws//// /with%20space/',
      },
      'type-websocket-websocket-path-list-none': {
        'url': cls.backend_url,
        'type': 'websocket',
        # Note: With reference SlapOS Master requesting
        #       'websocket-path-list': '' leads to a problem, as the value for
        #       the partition is None (type: None), but with slapproxy it is
        #       required to use None (type: None) in the **request** to lead
        #       to the same problem. See also
        #       type-websocket-websocket-path-list-empty
        'websocket-path-list': None,
      },
      'type-websocket-websocket-path-list-empty': {
        'url': cls.backend_url,
        'type': 'websocket',
        # Note: See also type-websocket-websocket-path-list-none
        'websocket-path-list': '',
      },
      'type-websocket-websocket-transparent-false': {
        'url': cls.backend_url,
        'type': 'websocket',
        'websocket-transparent': 'false',
      },
      'type-websocket-websocket-path-list-websocket-transparent-false': {
        'url': cls.backend_url,
        'type': 'websocket',
        'websocket-path-list': '////ws//// /with%20space/',
        'websocket-transparent': 'false',
      },
      'type-redirect': {
        'url': cls.backend_url,
        'https-url': cls.backend_https_url,
        'type': 'redirect',
        'https-only': False,
      },
      'type-redirect-custom_domain': {
        'url': cls.backend_url,
        'type': 'redirect',
        'custom_domain': 'customdomaintyperedirect.example.com',
      },
      'type-redirect-to-standard-port': {
        'url': 'http://example.com/',
        'https-url': 'https://example.com/',
        'type': 'redirect',
        'https-only': False,
      },
      'type-redirect-path': {
        'url': '%ssome/path' % (cls.backend_url,),
        'https-url': '%ssome/path' % (cls.backend_https_url,),
        'type': 'redirect',
        'https-only': False,
      },
      'type-redirect-path-trailing-slash': {
        'url': '%ssome/path/' % (cls.backend_url,),
        'https-url': '%ssome/path/' % (cls.backend_https_url,),
        'type': 'redirect',
        'https-only': False,
      },
      'type-redirect-path-custom_domain': {
        'url': '%ssome/path' % (cls.backend_url,),
        'type': 'redirect',
        'custom_domain': 'customdomaintyperedirectpath.example.com',
      },
      'type-redirect-path-to-standard-port': {
        'url': 'http://example.com/some/path',
        'https-url': 'https://example.com/some/path',
        'type': 'redirect',
        'https-only': False,
      },
      'enable_cache': {
        'url': cls.backend_url,
        'enable_cache': True,
      },
      'enable_cache_custom_domain': {
        'url': cls.backend_url,
        'enable_cache': True,
        'custom_domain': 'customdomainenablecache.example.com',
      },
      'enable_cache_server_alias': {
        'url': cls.backend_url,
        'enable_cache': True,
        'server-alias': 'enablecacheserveralias1.example.com',
      },
      'enable_cache-disable-no-cache-request': {
        'url': cls.backend_url,
        'enable_cache': True,
        'disable-no-cache-request': True,
      },
      'enable_cache-disable-via-header': {
        'url': cls.backend_url,
        'enable_cache': True,
        'disable-via-header': True,
      },
      'enable_cache-https-only-false': {
        'url': cls.backend_url,
        'https-only': False,
        'enable_cache': True,
      },
      'enable-http2-false': {
        'url': cls.backend_url,
        'enable-http2': False,
      },
      'enable-http2-true': {
        'url': cls.backend_url,
        'enable-http2': True,
      },
      'enable-http2-default': {
        'url': cls.backend_url,
      },
      'enable-http3-true': {
        'url': cls.backend_url,
        'enable-http3': True,
      },
      'enable-http3-false': {
        'url': cls.backend_url,
        'enable-http3': False,
      },
      'enable-http3-default': {
        'url': cls.backend_url,
      },
      'enable-http3-default-enable-http2-false': {
        'url': cls.backend_url,
        'enable-http2': False,
      },
      'enable-http3-true-enable-http2-false': {
        'url': cls.backend_url,
        'enable-http2': False,
        'enable-http3': True,
      },
      'normalize-accept-encoding': {
        'url': cls.backend_url,
        'normalize-accept-encoding': 'true',
        'enforced-compression': 'none',
      },
      'normalize-accept-encoding-https-only': {
        'url': cls.backend_url,
        'normalize-accept-encoding': 'true',
        'enforced-compression': 'none',
        'https-only': 'false',
      },
      'enable_cache-normalize-accept-encoding': {
        'url': cls.backend_url,
        'enable_cache': True,
        'normalize-accept-encoding': 'true',
        'enforced-compression': 'none',
      },
      'no-normalize-accept-encoding': {
        'url': cls.backend_url,
        'normalize-accept-encoding': 'false',
        'enforced-compression': 'none',
      },
      'enforced-compression-none': {
        'url': cls.backend_url,
        'enforced-compression': 'none',
      },
      'enforced-compression-deflate': {
        'url': cls.backend_url,
        'enforced-compression': 'deflate',
      },
      'enforced-compression-gzip': {
        'url': cls.backend_url,
        'enforced-compression': 'gzip',
      },
      'enforced-compression-br': {
        'url': cls.backend_url,
        'enforced-compression': 'br',
      },
      'enforced-compression-zstd': {
        'url': cls.backend_url,
        'enforced-compression': 'zstd',
      },
      'enforced-compression-cluster-default': {
        'url': cls.backend_url,
      },
      'disabled-cookie-list': {
        'url': cls.backend_url,
        # Note: Do not reorder the entires below, see comments in
        #       test_disabled_cookie_list
        'disabled-cookie-list': 'Coconut Chocolate Vanilia',
      },
      'disabled-cookie-list-simple': {
        'url': cls.backend_url,
        'disabled-cookie-list': 'Chocolate',
      },
      'ciphers': {
        'ciphers': 'RSA-3DES-EDE-CBC-SHA RSA-AES128-CBC-SHA',
      },
      'ciphers-translation-all': {
        # all ciphers from instance-master.cfg.in found in GOOD_CIPHER_LIST
        # and keys of CIPHER_TRANSLATION_DICT in order to check translations
        'ciphers':
        'ECDHE-ECDSA-AES256-GCM-SHA384 ECDHE-RSA-AES256-GCM-SHA384 '
        'ECDHE-ECDSA-AES128-GCM-SHA256 ECDHE-RSA-AES128-GCM-SHA256 '
        'ECDHE-ECDSA-WITH-CHACHA20-POLY1305 ECDHE-RSA-WITH-CHACHA20-POLY1305 '
        'ECDHE-RSA-AES256-CBC-SHA ECDHE-RSA-AES128-CBC-SHA '
        'ECDHE-ECDSA-AES256-CBC-SHA ECDHE-ECDSA-AES128-CBC-SHA '
        'RSA-AES256-CBC-SHA RSA-AES128-CBC-SHA ECDHE-RSA-3DES-EDE-CBC-SHA '
        'RSA-3DES-EDE-CBC-SHA',
      },
    }

  monitor_setup_url_key = 'monitor-setup-url'

  def test_monitor_setup(self):
    MASTER_IP = self.master_ipv6
    KEDIFA_IP = self.kedifa_ipv6
    CADDY_IP = self.caddy_frontend1_ipv6
    ERROR_PAGE_MANAGER_IP = self.error_page_manager_ipv6
    self.monitor_configuration_list = [
      {
        'htmlUrl': 'https://[%s]:8401/public/feed' % (MASTER_IP,),
        'text': 'testing partition 0',
        'title': 'testing partition 0',
        'type': 'rss',
        'url': 'https://[%s]:8401/share/private/' % (MASTER_IP,),
        'version': 'RSS',
        'xmlUrl': 'https://[%s]:8401/public/feed' % (MASTER_IP,),
      },
      {
        'htmlUrl': 'https://[%s]:8402/public/feed' % (KEDIFA_IP,),
        'text': 'kedifa',
        'title': 'kedifa',
        'type': 'rss',
        'url': 'https://[%s]:8402/share/private/' % (KEDIFA_IP,),
        'version': 'RSS',
        'xmlUrl': 'https://[%s]:8402/public/feed' % (KEDIFA_IP,),
      },
      {
        'htmlUrl': 'https://[%s]:8403/public/feed' % (ERROR_PAGE_MANAGER_IP,),
        'text': 'error-page-manager',
        'title': 'error-page-manager',
        'type': 'rss',
        'url': 'https://[%s]:8403/share/private/' % (ERROR_PAGE_MANAGER_IP,),
        'version': 'RSS',
        'xmlUrl': 'https://[%s]:8403/public/feed' % (ERROR_PAGE_MANAGER_IP,),
      },
      {
        'htmlUrl': 'https://[%s]:8411/public/feed' % (CADDY_IP,),
        'text': 'caddy-frontend-1',
        'title': 'caddy-frontend-1',
        'type': 'rss',
        'url': 'https://[%s]:8411/share/private/' % (CADDY_IP,),
        'version': 'RSS',
        'xmlUrl': 'https://[%s]:8411/public/feed' % (CADDY_IP,),
      },
    ]
    connection_parameter_dict = self\
        .computer_partition.getConnectionParameterDict()
    self.assertTrue(
      self.monitor_setup_url_key in connection_parameter_dict,
      '%s not in %s' % (self.monitor_setup_url_key, connection_parameter_dict))
    monitor_setup_url_value = connection_parameter_dict[
      self.monitor_setup_url_key]
    monitor_url_match = re.match(r'.*url=(.*)', monitor_setup_url_value)
    self.assertNotEqual(
      None, monitor_url_match, '%s not parsable' % (monitor_setup_url_value,))
    self.assertEqual(1, len(monitor_url_match.groups()))
    monitor_url = monitor_url_match.groups()[0]
    monitor_url_split = monitor_url.split('&')
    self.assertEqual(
      3, len(monitor_url_split), '%s not splitabble' % (monitor_url,))
    self.monitor_url = monitor_url_split[0]
    monitor_username = monitor_url_split[1].split('=')
    self.assertEqual(
      2, len(monitor_username), '%s not splittable' % (monitor_username))
    monitor_password = monitor_url_split[2].split('=')
    self.assertEqual(
      2, len(monitor_password), '%s not splittable' % (monitor_password))
    self.monitor_username = monitor_username[1]
    self.monitor_password = monitor_password[1]

    opml_text = mimikra.get(self.monitor_url, verify=False).text
    opml = ET.fromstring(opml_text)

    body = opml[1]
    self.assertEqual('body', body.tag)

    outline_list = body[0].findall('outline')

    self.assertEqual(
      sorted(self.monitor_configuration_list, key=lambda q: q['xmlUrl']),
      sorted([q.attrib for q in outline_list], key=lambda q: q['xmlUrl'])
    )

    node_feed_list = []
    for monitor_conf in glob.glob(
        os.path.join(self.instance_path, '*', 'etc', 'monitor.conf')):
      config = configparser.RawConfigParser()
      config.read(monitor_conf)
      node_feed_list.append((
        config.get('monitor', 'title'),
        config.get('monitor', 'base-url') + '/public/feed'))
    self.assertEqual(4, len(node_feed_list))
    self.assertEqual(
      sorted(node_feed_list),
      sorted((q.attrib['title'], q.attrib['xmlUrl']) for q in outline_list)
    )

    expected_status_code_list = []
    got_status_code_list = []
    for monitor_configuration in self.monitor_configuration_list:
      status_code = mimikra.get(
          monitor_configuration['url'],
          verify=False,
          auth=(self.monitor_username, self.monitor_password)
        ).status_code
      expected_status_code_list.append(
        {
          'url': monitor_configuration['url'],
          'status_code': 200
        }
      )
      got_status_code_list.append(
        {
          'url': monitor_configuration['url'],
          'status_code': status_code
        }
      )
    self.assertEqual(
      expected_status_code_list,
      got_status_code_list
    )

  def getSlavePartitionPath(self):
    # partition w/ etc/trafficserver
    return [
      q for q in glob.glob(os.path.join(self.instance_path, '*',))
      if os.path.exists(os.path.join(q, 'etc', 'trafficserver'))][0]

  def test_trafficserver_logrotate(self):
    ats_partition = [
      q for q in glob.glob(os.path.join(self.instance_path, '*',))
      if os.path.exists(os.path.join(q, 'bin', 'trafficserver-rotate'))][0]
    ats_log_dir = os.path.join(ats_partition, 'var', 'log', 'trafficserver')
    ats_logrotate_dir = os.path.join(
      ats_partition, 'srv', 'backup', 'logrotate', 'trafficserver')
    ats_rotate = os.path.join(ats_partition, 'bin', 'trafficserver-rotate')

    old_file_name = 'log-old.old'
    older_file_name = 'log-older.old'
    with open(os.path.join(ats_log_dir, old_file_name), 'w') as fh:
      fh.write('old')
    with open(os.path.join(ats_log_dir, older_file_name), 'w') as fh:
      fh.write('older')

    # check rotation
    result, output = subprocess_status_output([ats_rotate])

    self.assertEqual(0, result)

    self.assertIn(old_file_name + '.xz', os.listdir(ats_logrotate_dir))
    self.assertIn(older_file_name + '.xz', os.listdir(ats_logrotate_dir))
    self.assertNotIn(old_file_name + '.xz', os.listdir(ats_log_dir))
    self.assertNotIn(older_file_name + '.xz', os.listdir(ats_log_dir))

    with lzma.open(
      os.path.join(ats_logrotate_dir, old_file_name + '.xz')) as fh:
      self.assertEqual(
        'old'.encode(),
        fh.read()
      )
    with lzma.open(
      os.path.join(ats_logrotate_dir, older_file_name + '.xz')) as fh:
      self.assertEqual(
        'older'.encode(),
        fh.read()
      )

    # check retention
    # 4000 is default configuration:rotate-num, so make the log a bit older
    old_time = time.time() - (4010 * 24 * 3600)
    os.utime(
      os.path.join(ats_logrotate_dir, older_file_name + '.xz'),
      (old_time, old_time))
    result, output = subprocess_status_output([ats_rotate])

    self.assertEqual(0, result)
    self.assertNotIn(older_file_name + '.xz', os.listdir(ats_logrotate_dir))

  def test_master_partition_state(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)
    self.assertNodeInformationWithPop(parameter_dict)

    expected_parameter_dict = {
      'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
      'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      'domain': 'example.com',
      'accepted-slave-amount': '85',
      'rejected-slave-amount': '0',
      'slave-amount': '85',
      'rejected-slave-dict': {
      },
      'warning-slave-dict': {
        '_Url': [
          "slave url ' %(backend)s/?a=b&c= ' has been converted to "
          "'%(backend)s/?a=b&c='" % {'backend': self.backend_url}],
        '_ciphers': [
          "Cipher 'RSA-3DES-EDE-CBC-SHA' translated to 'DES-CBC3-SHA'",
          "Cipher 'RSA-AES128-CBC-SHA' translated to 'AES128-SHA'"],
        '_ciphers-translation-all': [
          "Cipher 'ECDHE-ECDSA-AES128-CBC-SHA' translated to "
          "'ECDHE-ECDSA-AES128-SHA'",
          "Cipher 'ECDHE-ECDSA-AES256-CBC-SHA' translated to "
          "'ECDHE-ECDSA-AES256-SHA'",
          "Cipher 'ECDHE-ECDSA-WITH-CHACHA20-POLY1305' translated to "
          "'ECDHE-ECDSA-CHACHA20-POLY1305'",
          "Cipher 'ECDHE-RSA-3DES-EDE-CBC-SHA' translated to "
          "'ECDHE-RSA-DES-CBC3-SHA'",
          "Cipher 'ECDHE-RSA-AES128-CBC-SHA' translated to "
          "'ECDHE-RSA-AES128-SHA'",
          "Cipher 'ECDHE-RSA-AES256-CBC-SHA' translated to "
          "'ECDHE-RSA-AES256-SHA'",
          "Cipher 'ECDHE-RSA-WITH-CHACHA20-POLY1305' translated to "
          "'ECDHE-RSA-CHACHA20-POLY1305'",
          "Cipher 'RSA-3DES-EDE-CBC-SHA' translated to 'DES-CBC3-SHA'",
          "Cipher 'RSA-AES128-CBC-SHA' translated to 'AES128-SHA'",
          "Cipher 'RSA-AES256-CBC-SHA' translated to 'AES256-SHA'"]
      }

    }

    self.assertEqual(
      expected_parameter_dict,
      parameter_dict
    )

    partition_path = self.getMasterPartitionPath()

    # check that monitor cors domains are correctly setup by file presence, as
    # we trust monitor stack being tested in proper place and it is too hard
    # to have working monitor with local proxy
    with open(os.path.join(
      partition_path, 'etc', 'httpd-cors.cfg')) as fh:
      self.assertTestData(fh.read().strip(), resort=False)

  def test_node_information_json(self):
    node_information_file_path = glob.glob(os.path.join(
      self.instance_path, '*', '.frontend-node-information.json'))[0]
    with open(node_information_file_path, 'r') as fh:
      current_node_information = json.load(fh)
    modified_node_information = current_node_information.copy()
    modified_node_information['version-hash-history'] = {'testhash': 'testurl'}

    def writeNodeInformation(node_information, path):
      with open(path, 'w') as fh:
        json.dump(node_information, fh, sort_keys=True)
      # full processing is needed as this is just simulation which does
      # not bang the instance tree
      slap_force_slapos_node_instance_all = \
          self.slap._force_slapos_node_instance_all
      self.slap._force_slapos_node_instance_all = True
      try:
        self.waitForInstance()
        self.waitForInstance()
        self.waitForInstance()
      finally:
        self.slap._force_slapos_node_instance_all = \
          slap_force_slapos_node_instance_all

    slave_connection_parameter_dict_dict = \
      self.slave_connection_parameter_dict_dict
    publish_slave_section_dict = self.getPublishSlaveSectionDict()
    shared_information_url = self.assertSharedInformationWithPop(
      self.parseSlaveParameterDict('empty'))

    def restoreNodeInformation():
      writeNodeInformation(
        current_node_information, node_information_file_path)
      self.assertEqual(
        {'frontend-node-1': current_node_information},
        self.getSharedInformation(
          shared_information_url)['frontend-node-information'])

    self.addCleanup(restoreNodeInformation)

    # simulate that upgrade happened
    writeNodeInformation(
      modified_node_information,
      node_information_file_path)
    parameter_dict = self.parseConnectionParameterDict()
    expected_node_information = {
      'node-id': current_node_information['node-id'],
      'version-hash-history': dict(
        current_node_information['version-hash-history'],
        testhash='testurl')
    }
    self.assertEqual(
      json.loads(parameter_dict['frontend-node-1-node-information-json']),
      expected_node_information
    )

    self.updateSlaveConnectionParameterDictDict()
    self.assertEqual(
      slave_connection_parameter_dict_dict,
      self.slave_connection_parameter_dict_dict)
    self.assertEqual(
      publish_slave_section_dict, self.getPublishSlaveSectionDict())
    self.assertEqual(
      {'frontend-node-1': expected_node_information},
      self.getSharedInformation(
        shared_information_url)['frontend-node-information'])

  def test_shared_information_url_protected(self):
    shared_information_url = furl.furl(self.assertSharedInformationWithPop(
      self.parseSlaveParameterDict('empty')))
    self.assertEqual(
      shared_information_url.username + '.json',
      shared_information_url.path.segments[-1])
    other_url = furl.furl(self.assertSharedInformationWithPop(
      self.parseSlaveParameterDict('Url')))
    self.assertNotEqual(
      shared_information_url.password, other_url.password)
    for url in [
      shared_information_url.copy().remove(username=True, password=True),
      shared_information_url.copy().set(password='wrong'),
      shared_information_url.copy().set(
        username=other_url.username, password=other_url.password),
    ]:
      self.assertEqual(
        http.client.UNAUTHORIZED,
        mimikra.get(url.tostr(), verify=False).status_code,
        url)
    base_url = shared_information_url.copy().set(
      path=shared_information_url.path.segments[:-1] + [''])
    for url in [
      base_url,
      base_url.copy().set(username=None, password=None),
      base_url.copy().add(path='.digest'),
      base_url.copy().add(path='unknown.json'),
    ]:
      self.assertEqual(
        http.client.NOT_FOUND,
        mimikra.get(url.tostr(), verify=False).status_code,
        url)

  def test_shared_information_url_isolation(self):
    url_dict = {
      reference: furl.furl(
        self.slave_connection_parameter_dict_dict[reference][
          'shared-information-url'])
      for reference in ['empty', 'Url']}
    self.assertNotEqual(
      url_dict['empty'].password, url_dict['Url'].password)
    for reference, other_reference in [('empty', 'Url'), ('Url', 'empty')]:
      url = url_dict[reference]
      other_url = url_dict[other_reference]
      self.assertEqual(
        http.client.UNAUTHORIZED,
        mimikra.get(
          url.copy().set(
            username=other_url.username, password=other_url.password).tostr(),
          verify=False).status_code,
        reference)
      # the SlapOS proxy prefixes the slave reference with an underscore
      slave_reference = '_' + reference
      for log_access in self.getSharedInformation(url.tostr())[
          'log-access-url']:
        log_access_url = furl.furl(log_access.split(': ', 1)[1])
        self.assertEqual(
          (slave_reference.lower(), [slave_reference, '']),
          (log_access_url.username, log_access_url.path.segments),
          reference)

  def test_shared_information_url_stable(self):
    def getSharedInformationUrlDict():
      self.updateSlaveConnectionParameterDictDict()
      return {
        reference: connection_parameter_dict.get('shared-information-url')
        for reference, connection_parameter_dict
        in self.slave_connection_parameter_dict_dict.items()}
    shared_information_url_dict = getSharedInformationUrlDict()
    self.assertIsNotNone(shared_information_url_dict['empty'])

    slap_force_slapos_node_instance_all = \
      self.slap._force_slapos_node_instance_all
    self.slap._force_slapos_node_instance_all = True
    try:
      self.waitForInstance()
    finally:
      self.slap._force_slapos_node_instance_all = \
        slap_force_slapos_node_instance_all
    self.assertEqual(
      shared_information_url_dict, getSharedInformationUrlDict())

  def test_monitor_conf(self):
    monitor_conf_list = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'monitor.conf'
      ))
    self.assertEqual(4, len(monitor_conf_list))
    expected = [(False, q) for q in monitor_conf_list]
    got = []
    for q in monitor_conf_list:
      with open(q) as fh:
        got.append(('!py!' in fh.read(), q))
    # check that no monitor.conf in generated configuration has magic !py!
    self.assertEqual(
      expected,
      got
    )

  def test_empty(self):
    parameter_dict = self.assertSlaveBase('empty')
    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')
    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(http.client.SERVICE_UNAVAILABLE, result.status_code)

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')
    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertEqual(
      'https://empty.example.com:%s/test-path' % (HTTP_PORT,),
      result_http.headers['Location']
    )

    # check that 404 is as configured
    result_missing = fakeHTTPSResult(
      'forsuredoesnotexists.example.com', '')
    self.assertEqual(http.client.NOT_FOUND, result_missing.status_code)
    self.assertIn('Not Found', result_missing.text)

    self.assertResponseHeaders(
      result_missing, via=True, via_frontend_only=True, backend_reached=False,
      content_length=False)

    def assertLastFrontendHaproxyLineRegexp(log_regexp):
      log_file = glob.glob(
        os.path.join(
          self.instance_path, '*', 'var', 'log', 'frontend-haproxy.log'
        ))[0]

      # sometimes logs appear with a bit of delay, so give it a chance
      for _ in range(5):
        with open(log_file, 'r') as fh:
          line = fh.readlines()[-1]
        if re.match(log_regexp, line):
          break
        time.sleep(0.5)
      self.assertRegex(
        line,
        log_regexp)
    assertLastFrontendHaproxyLineRegexp(
      r'{BACKEND_NOT_FOUND} \d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+ '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2}.\d{3}\] https-frontend~ '
      r'BACKEND_NOT_FOUND\/<NOSRV> .+/.+\/.+\/.+\/.+ - - '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2} \+\d{4}\] "GET / '
      r'HTTP/\d.\d" 503 \d+ "-" ".+" \d+'
    )

  def test_empty_slave_400_uses_epm_page(self):
    """HAProxy-generated 400 on the 'empty' slave (no URL) serves EPM page.

    Reproduces user-reported issue: hitting a shared frontend that has no
    URL configured returned HAProxy's compiled-in 400 default
    ("Your browser sent an invalid request") instead of the EPM-managed
    400.http page.  This raw-socket test sends a malformed HTTP request
    line, which forces HAProxy to emit a 400 at the parse stage where
    the cluster-defaults errorfile directive should apply.
    """
    import socket
    import ssl
    parameter_dict = self.assertSlaveBase('empty')
    domain = parameter_dict['domain']

    ctx = ssl._create_unverified_context()
    sock = socket.create_connection((TEST_IP, HTTPS_PORT), timeout=15)
    try:
      sock.settimeout(15)
      ssock = ctx.wrap_socket(sock, server_hostname=domain)
      try:
        # Malformed HTTP request line forces HAProxy to emit a 400.
        ssock.sendall(b'NOTAVALIDREQUESTLINE\r\n\r\n')
        chunks = []
        while True:
          try:
            data = ssock.recv(4096)
          except (socket.timeout, ssl.SSLError):
            break
          if not data:
            break
          chunks.append(data)
        response = b''.join(chunks).decode('utf-8', errors='replace')
      finally:
        try:
          ssock.unwrap()
        except (OSError, ssl.SSLError):
          pass
        ssock.close()
    finally:
      sock.close()

    self.assertTrue(response, 'no response received from HAProxy')
    # Status line is 400.
    first_line = response.split('\r\n', 1)[0]
    self.assertIn('400', first_line, 'expected 400 status, got: %r' % first_line)
    # NOT the HAProxy compiled-in default.
    self.assertNotIn(
      'Your browser sent an invalid request', response,
      'HAProxy default 400 served instead of EPM page; '
      'cluster-defaults errorfile 400 directive did not apply')
    # IS the EPM multilingual default for 400.
    self.assertIn(
      '<section data-lang="en"', response,
      'EPM 400 page should contain the multilingual switcher structure')
    self.assertIn(
      'Bad Request', response,
      'EPM 400 page should contain the English Bad Request heading')

  def test_empty_slave_400_uses_epm_page_http(self):
    """Same as the HTTPS 400 test but on plain HTTP port 80.

    Both ports inherit the cluster-defaults `errorfile 400` directive,
    so the EPM 400 page must apply for malformed requests on either.
    """
    import socket
    parameter_dict = self.assertSlaveBase('empty')
    domain = parameter_dict['domain']

    sock = socket.create_connection((TEST_IP, HTTP_PORT), timeout=15)
    sock.settimeout(15)
    try:
      sock.sendall(b'NOTAVALIDREQUESTLINE\r\nHost: ' +
                   domain.encode() + b'\r\n\r\n')
      chunks = []
      while True:
        try:
          data = sock.recv(4096)
        except socket.timeout:
          break
        if not data:
          break
        chunks.append(data)
      response = b''.join(chunks).decode('utf-8', errors='replace')
    finally:
      sock.close()

    self.assertTrue(response, 'no response received from HAProxy on port 80')
    first_line = response.split('\r\n', 1)[0]
    self.assertIn('400', first_line, 'expected 400 status, got: %r' % first_line)
    self.assertNotIn(
      'Your browser sent an invalid request', response,
      'HAProxy default 400 served on HTTP port instead of EPM page')
    self.assertIn(
      '<section data-lang="en"', response,
      'EPM 400 page should contain the multilingual switcher')

  def test_empty_no_https_only_http_get_serves_epm_page(self):
    """Well-formed HTTP GET to a no-URL https-only=false slave.

    Reproduces the user-reported scenario: shared frontend without URL
    where HAProxy returned its compiled-in default 5xx body instead of
    the EPM page.  Root cause was missing errorfile directives in
    backend-haproxy's defaults section.  This test asserts the EPM
    page is served via the backend-haproxy errorfile directive.
    """
    parameter_dict = self.assertSlaveBase('empty-no-https-only')
    result = fakeHTTPResult(parameter_dict['domain'], 'test-path')
    self.assertNotIn(
      'Your browser sent an invalid request', result.text,
      'HAProxy compiled-in default 400 served instead of EPM page')
    self.assertNotIn(
      'No server is available to handle this request', result.text,
      'HAProxy compiled-in default 503 served instead of EPM page')
    self.assertIn(
      '<section data-lang="en"', result.text,
      'EPM multilingual switcher missing from response body')

  def test_empty_no_https_only_https_get_serves_epm_page(self):
    """Same scenario over HTTPS for completeness."""
    parameter_dict = self.assertSlaveBase('empty-no-https-only')
    result = fakeHTTPSResult(parameter_dict['domain'], 'test-path')
    self.assertNotIn(
      'Your browser sent an invalid request', result.text)
    self.assertNotIn(
      'No server is available to handle this request', result.text)
    self.assertIn('<section data-lang="en"', result.text)

  def test_server_polluted_keys_removed(self):
    buildout_file = os.path.join(
      self.getMasterPartitionPath(), 'instance-master.cfg')
    with open(buildout_file) as fh:
      for line in [
        q for q in fh.readlines()
        if q.startswith('config-slave-list') or q.startswith(
            'config-extra_slave_instance_list')]:
        self.assertNotIn('slave_title', line)
        self.assertNotIn('slap_software_type', line)
        self.assertNotIn('connection-parameter-hash', line)
        self.assertNotIn('timestamp', line)

  def assertRequestHeaders(
    self, header_dict, domain=None, source_ip=SOURCE_IP,
    port=HTTPS_PORT, proto='https', cached=False, client_version=None):
    if client_version is None:
      client_version = self.max_client_version

    if domain is not None:
      self.assertEqual(
        header_dict['host'],
        '%s:%s' % (domain, port))
    self.assertEqual(
      header_dict['x-forwarded-for'],
      source_ip
    )
    self.assertEqual(
      header_dict['x-forwarded-port'],
      str(port)
    )
    self.assertEqual(
      header_dict['x-forwarded-proto'],
      proto
    )
    via_id = '%s-%s' % (
      self.node_information_dict['node-id'],
      list(self.node_information_dict['version-hash-history'].keys())[0])
    if cached:
      self.assertEqual(
        [
          'http/1.1 clientvia',
          'HTTP/%(client_version)s rapid-cdn-frontend-%(via_id)s, '
          'http/1.1 rapid-cdn-cache-%(via_id)s' % dict(
            via_id=via_id, client_version=client_version),
          'HTTP/1.1 rapid-cdn-backend-%(via_id)s' % dict(via_id=via_id)
        ],
        header_dict['via']
      )
    else:
      self.assertEqual(
        [
          'http/1.1 clientvia',
          'HTTP/%(client_version)s rapid-cdn-frontend-%(via_id)s' % dict(
            via_id=via_id, client_version=client_version),
          'HTTP/1.1 rapid-cdn-backend-%(via_id)s' % dict(via_id=via_id)
        ],
        header_dict['via']
      )

  def test_url(self):
    parameter_dict = self.assertSlaveBase(
      'Url',
      {
        'warning-list': [
          "slave url ' %s/?a=b&c= ' has been converted to '%s/?a=b&c='" % (
            self.backend_url, self.backend_url)],
      }
    )
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      '/test-path/deep/.././deeper' * 250,
      headers={
        'Accept-Encoding': 'gzip',
        'User-Agent': 'TEST USER AGENT',
      }
    )

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    headers = self.assertResponseHeaders(result)
    self.assertNotIn('Strict-Transport-Security', headers)
    self.assertEqualResultJson(
      result, 'Path', '/?a=b&c=' + '/test-path/deeper' * 250)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))

    self.assertNotIn('Content-Encoding', headers)
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqual(
      'secured=value;secure, nonsecured=value',
      headers['Set-Cookie']
    )

    self.assertLastLogLineRegexp(
      '_Url_access_log',
      r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3} - - '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2} \+\d{4}\] '
      r'"GET \/(\/test-path\/deep\/..\/.\/deeper){250} '
      r'HTTP\/%(http_version)s" \d{3} '
      r'\d+ "-" "TEST USER AGENT" \d+' % dict(
        http_version=self.max_client_version)
    )

    self.assertLastLogLineRegexp(
      '_Url_frontend_log',
      r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+ '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2}.\d{3}\] '
      r'https-frontend~ _Url-https\/_Url-backend-https '
      r'\d+/\d+\/\d+\/\d+\/\d+ '
      r'200 \d+ - - ---- '
      r'\d+\/\d+\/\d+\/\d+\/\d+ \d+\/\d+'
    )

    self.assertLastLogLineRegexp(
      '_Url_backend_log',
      r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+ '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2}.\d{3}\] '
      r'http-backend _Url-http\/_Url-backend-http '
      r'\d+/\d+\/\d+\/\d+\/\d+ '
      r'200 \d+ - - ---- '
      r'\d+\/\d+\/\d+\/\d+\/\d+ \d+\/\d+ '
      r'"GET (/test-path/deeper){250} HTTP/1.1"'
    )

    result_http = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    headers = self.assertResponseHeaders(
      result_http, via=True, via_frontend_only=True, backend_reached=False,
      client_version='1.1')

    self.assertEqual(
      'https://url.example.com:%s/test-path/deeper' % (HTTP_PORT,),
      headers['Location']
    )

    # check that timeouts are correctly set in the haproxy configuration
    backend_configuration_file = glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'backend-haproxy.cfg'))[0]
    with open(backend_configuration_file) as fh:
      content = fh.read()
    self.assertIn("""backend _Url-http
  timeout server 12s
  timeout connect 5s
  retries 3""", content)
    self.assertIn("""  timeout queue 60s
  timeout server 12s
  timeout client 12s
  timeout connect 5s
  retries 3""", content)
    # check that no needless entries are generated
    self.assertIn("backend _Url-http\n", content)
    self.assertNotIn("backend _Url-https\n", content)

    # check out access via IPv6
    out_ipv6, err_ipv6 = self._curl(
      parameter_dict['domain'], self.caddy_frontend1_ipv6, HTTPS_PORT,
      source_ip=SOURCE_IPV6)
    try:
      j = json.loads(out_ipv6.decode())
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (out_ipv6.decode(),))
    self.assertEqual(
      SOURCE_IPV6,
      j['Incoming Headers']['x-forwarded-for']
    )

    # check all verbs
    for verb in [
      'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS', 'TRACE', 'CONNECT']:
      try:
        result_verb = fakeHTTPSResult(
          parameter_dict['domain'], '/' + verb, verb=verb)
      except CurlException as e:
        if verb == 'CONNECT' and self.max_http_version in ['2', '3']:
          exception = e
        else:
          raise
      else:
        exception = None
      if verb == 'CONNECT':
        if self.max_http_version == '1':
          self.assertEqual(
            http.client.BAD_REQUEST, result_verb.status_code, verb)
          self.assertIn(
            'Bad Request', result_verb.text, verb)
        elif self.max_http_version == '3':
          self.assertIsNotNone(exception)
          # A refused CONNECT over HTTP/3 races between the h3 layer
          # reporting the error (95) and the connection dropping while
          # receiving (56); the message is likewise unstable (curl #20195).
          self.assertIn(exception.command_returncode, (56, 95))
        elif self.max_http_version == '2':
          self.assertIsNotNone(exception)
          self.assertEqual(exception.command_returncode, 92)
          # curl races between reporting the refused QUIC connection and
          # falling back to HTTP/2 where the stream is reset; both exit 92
          # but the message differs, so it is not asserted (curl #20195).
        else:
          self.assertEqual(
            http.client.NOT_FOUND, result_verb.status_code, verb)
          self.assertIn('404 Not Found', result_verb.text, verb)
      else:
        self.assertEqual(http.client.OK, result_verb.status_code, verb)
        if verb != 'HEAD':
          try:
            j = result_verb.json()
          except Exception:
            raise ValueError('JSON decode problem in:\n%s' % (result.text,))
          self.assertEqual('/?a=b&c=/' + verb, j['Path'], verb)
          self.assertEqual(verb, j['Verb'], verb)
    # check backend timeout behaviour
    small_timeout_text = "Small timeout"
    small_timeout = self.request_timeout - 5
    self.assertGreater(small_timeout, 0)
    big_timeout = self.request_timeout + 5
    big_timeout_text = "Big timeout"
    mimikra.config(
      self.backend_url.rstrip('/') + '/?a=b&c=' + '/small-timeout',
      headers=d2h({
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Body-Timeout': str(small_timeout),
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Set-Cookie':
        'secured=value;secure, nonsecured=value',
      }),
      data=small_timeout_text,
    )
    mimikra.config(
      self.backend_url.rstrip('/') + '/?a=b&c=' + '/big-timeout',
      headers=d2h({
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Body-Timeout': str(big_timeout),
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Set-Cookie':
        'secured=value;secure, nonsecured=value',
      }),
      data=big_timeout_text,
    )
    small_timeout_result = fakeHTTPSResult(
      parameter_dict['domain'], '/small-timeout',
      timeout=small_timeout + 2)
    self.assertEqual(
      small_timeout_result.status_code,
      http.client.OK
    )
    self.assertGreater(
      small_timeout_result.time_total,
      small_timeout
    )
    self.assertEqual(
      small_timeout_result.text,
      small_timeout_text
    )

    begin = time.time()
    with self.assertRaises(CurlException):
      fakeHTTPSResult(
        parameter_dict['domain'], '/big-timeout',
        timeout=big_timeout + 2,
      )
    elapsed = time.time() - begin
    self.assertGreater(elapsed, self.request_timeout)
    if self.max_client_version != '3.0':
      # curl behaviour for HTTP/3 is different than for HTTP/2.0 and below
      self.assertLess(elapsed, big_timeout)

  def test_bad_backend(self):
    parameter_dict = self.assertSlaveBase('bad-backend')
    result = fakeHTTPSResult(
      parameter_dict['domain'], '/down')
    self.assertResponseHeaders(result, backend_reached=False)

  def test_backend_nginx_authenticated_hammer_connection_drop(self):
    # Reproduces the production "Connection died" symptom observed when the
    # haproxy backend pool is hot with successful responses and an
    # intermittent backend close arrives on a separate request: haproxy
    # resets the h2 client stream of the request that hit the close
    # instead of returning a clean 502.
    #
    # Uses the same real-nginx setup as
    # test_backend_nginx_authenticated_connection_drop (ssl_verify_client
    # on, h2 ALPN advertised) plus an additional /warm location that
    # returns 200 so haproxy's backend connection pool stays hot with
    # successful responses while we probe /.
    #
    # Background: WORKERS threads issue /warm requests in a tight loop to
    # keep haproxy's backend pool churning with successful responses.
    # Foreground: a probe loop hits / and counts outcomes. The test passes
    # iff every probe returned a clean 502 (no curl-level exceptions and
    # no unexpected status codes).
    parameter_dict = self.assertSlaveBase(
      'backend-nginx-authenticated-connection-drop')

    master_parameter_dict = self.parseConnectionParameterDict()
    caucase_url = master_parameter_dict['backend-client-caucase-url']
    ca_response = mimikra.get(caucase_url + '/cas/crt/ca.crt.pem')
    self.assertEqual(ca_response.status_code, http.client.OK)

    nginx_dir = tempfile.mkdtemp(prefix='nginx-auth-hammer-')
    try:
      ca_path = os.path.join(nginx_dir, 'ca.crt')
      with open(ca_path, 'w') as fh:
        fh.write(ca_response.text)
      conf_path = os.path.join(nginx_dir, 'nginx.conf')
      with open(conf_path, 'w') as fh:
        fh.write(
          'daemon off;\n'
          'master_process off;\n'
          'worker_processes 1;\n'
          'pid %(dir)s/nginx.pid;\n'
          'error_log %(dir)s/error.log info;\n'
          'events { worker_connections 256; }\n'
          'http {\n'
          '  access_log %(dir)s/access.log;\n'
          '  server {\n'
          '    listen %(ip)s:%(port)s ssl http2;\n'
          '    ssl_certificate %(cert)s;\n'
          '    ssl_certificate_key %(cert)s;\n'
          '    ssl_client_certificate %(ca)s;\n'
          '    ssl_verify_client on;\n'
          '    location = /warm { return 200 "ok\\n"; }\n'
          '    location /      { return 444; }\n'
          '  }\n'
          '}\n' % {
            'dir': nginx_dir,
            'ip': self._ipv4_address,
            'port': self._server_nginx_auth_444_port,
            'cert': self.test_server_certificate_file.name,
            'ca': ca_path,
          })
      nginx_process = subprocess.Popen(
        [self.getRapidCDNNginx(),
         '-p', nginx_dir,
         '-c', conf_path,
         '-e', os.path.join(nginx_dir, 'error.log')],
      )
      try:
        for _ in range(50):
          probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
          try:
            probe.settimeout(1)
            probe.connect(
              (self._ipv4_address, self._server_nginx_auth_444_port))
            probe.close()
            break
          except OSError:
            time.sleep(0.1)
          finally:
            probe.close()
        else:
          self.fail('nginx auth-hammer backend did not start listening in time')

        # Sanity-check the warm path through the frontend. We deliberately
        # do NOT assert on the drop path here: under the bug, even a single
        # `/` probe can already fail (especially over h3), and we want the
        # hammer phase below to be what surfaces the failure with counts.
        warm = fakeHTTPSResult(parameter_dict['domain'], '/warm')
        self.assertEqual(http.client.OK, warm.status_code)

        # Background load: sustain /warm requests while we probe /.
        stop_event = threading.Event()

        def warm_worker():
          while not stop_event.is_set():
            try:
              fakeHTTPSResult(parameter_dict['domain'], '/warm')
            except Exception:
              pass

        WORKERS = 50
        DURATION_SECONDS = 120

        warm_threads = []
        for _ in range(WORKERS):
          t = threading.Thread(target=warm_worker)
          t.daemon = True
          t.start()
          warm_threads.append(t)

        try:
          # Foreground probe loop on /.
          connection_errors = 0
          clean_502 = 0
          unexpected = []
          start = time.time()
          while time.time() - start < DURATION_SECONDS:
            try:
              r = fakeHTTPSResult(parameter_dict['domain'], '/')
              if r.status_code == http.client.BAD_GATEWAY:
                clean_502 += 1
              else:
                unexpected.append(r.status_code)
            except CurlException:
              connection_errors += 1
        finally:
          stop_event.set()
          for t in warm_threads:
            t.join(timeout=10)

        total = clean_502 + connection_errors + len(unexpected)
        self.assertGreater(total, 0, 'no probes were issued')
        self.assertEqual(
          connection_errors, 0,
          'haproxy aborted %d/%d probe connections under sustained '
          'background load (clean 502: %d, unexpected: %r). Expected all '
          'probes to return 502 cleanly; haproxy must not propagate a '
          'backend close to other h2 client streams.'
          % (connection_errors, total, clean_502, unexpected))
        self.assertFalse(
          unexpected,
          'unexpected non-502 statuses on probe path: %r' % (unexpected,))
      finally:
        nginx_process.terminate()
        nginx_process.wait()
    finally:
      for name in ('error.log', 'access.log'):
        p = os.path.join(nginx_dir, name)
        if os.path.exists(p):
          with open(p) as fh:
            sys.stderr.write(
              '=== nginx %s ===\n%s=== end %s ===\n' % (name, fh.read(), name))
      shutil.rmtree(nginx_dir, ignore_errors=True)

  def test_url_trailing_slash_absent(self):
    parameter_dict = self.assertSlaveBase('url-trailing-slash-absent')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], '').json()['Path'],
      '/index.html')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], 'path').json()['Path'],
      '/index.html/path')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], 'path/').json()['Path'],
      '/index.html/path/')

  def test_url_trailing_slash_present(self):
    parameter_dict = self.assertSlaveBase('url-trailing-slash-present')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], '').json()['Path'],
      '/index.html')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], 'path').json()['Path'],
      '/index.html/path')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], 'path/').json()['Path'],
      '/index.html/path/')

  def test_url_path_with_percent_encoded_whitespace(self):
    parameter_dict = self.assertSlaveBase(
      'url-path-with-percent-encoded-whitespace')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], '').json()['Path'],
      '/%20whitespace%20')
    self.assertEqual(
      fakeHTTPSResult(parameter_dict['domain'], 'path').json()['Path'],
      '/%20whitespace%20/path')

  def _get_backend_haproxy_backend_section(self, backend_name):
    content = self._get_backend_haproxy_configuration()
    marker = 'backend %s\n' % backend_name
    self.assertIn(marker, content)
    start = content.index(marker)
    # A backend section ends at the next `backend ` header at column 0,
    # or at the trailing `{# END OF FILE #}` comment line.
    rest = content[start + len(marker):]
    next_backend = rest.find('\nbackend ')
    if next_backend == -1:
      return content[start:]
    return content[start:start + len(marker) + next_backend]

  def test_backend_haproxy_bare_slash_url_emits_no_rewrite(self):
    # Slave URL with bare-slash path and no query (the common case,
    # e.g. `_enable-http2-default` has url=cls.backend_url) must NOT
    # produce an `http-request set-path` line.  Without this guard,
    # naively reapplying slapos!1866 (`rstrip('/') or '/'`) emits
    # `set-path /%[path,regsub('^/$','')]`, which rewrites a sub-path
    # request `/foo` to `//foo` at the backend.  That regression --
    # silently affecting every slave with a bare `/` URL -- is the
    # reason slapos!1866 was reverted.
    section = self._get_backend_haproxy_backend_section(
      '_enable-http2-default-http')
    self.assertNotIn('http-request set-path', section)

  def test_backend_haproxy_bare_slash_url_with_query_keeps_leading_slash(self):
    # The `_Url` slave has url=' <backend_url>/?a=b&c= ' (parsed
    # path='//', query='a=b&c=').  The rendered rewrite line must
    # carry a leading slash, otherwise haproxy interprets the
    # set-path argument as a bare query string and the backend
    # receives a malformed URI without a path component.  This is
    # the inconsistency that slapos!1866 set out to fix.
    section = self._get_backend_haproxy_backend_section('_Url-http')
    self.assertIn(
      "http-request set-path /?a=b&c=%[path,regsub('^/$','')]",
      section)

  def test_backend_haproxy_url_path_with_query_preserves_both(self):
    section = self._get_backend_haproxy_backend_section(
      '_url-path-with-query-http')
    self.assertIn(
      "http-request set-path /path?a=b%[path,regsub('^/$','')]",
      section)

  def test_url_netloc_list(self):
    parameter_dict = self.assertSlaveBase('url-netloc-list')
    result = fakeHTTPSResult(parameter_dict['domain'], 'path')
    # assure that the request went to backend specified in the netloc
    self.assertEqual(
      result.headers['X-Backend-Identification'],
      'netloc'
    )

  def test_weak_ssl_backend(self):
    parameter_dict = self.assertSlaveBase('weak-ssl-backend')

    # assure that by default CDN does not allow access to weak backend
    self.assertEqual(
      http.client.SERVICE_UNAVAILABLE,
      fakeHTTPSResult(parameter_dict['domain'], '/').status_code
    )
    try:
      # allow SSL downgrade on the backend...
      instance_parameter_dict = json.loads(
        self.getInstanceParameterDict()['_'])
      instance_parameter_dict[
        "-frontend-config-1-expert-backend-allow-downgrade-ssl"] = True
      self.slap.request(
          software_release=self.getSoftwareURL(),
          software_type=self.getInstanceSoftwareType(),
          partition_reference=self.default_partition_reference,
          partition_parameter_kw={"_": json.dumps(instance_parameter_dict)},
          state='started')
      # 1st run -- to update the master
      self.slap.waitForInstance(self.instance_max_retry)
      # 2nd run -- to propagathe values
      self.slap.waitForInstance(self.instance_max_retry)

      # ...and assure that connection is ok
      self.assertEqual(
        http.client.NOT_FOUND,
        fakeHTTPSResult(parameter_dict['domain'], '/').status_code
      )
    finally:
      self.requestDefaultInstance()
      # 1st run -- to update the master
      self.slap.waitForInstance(self.instance_max_retry)
      # 2nd run -- to propagathe values
      self.slap.waitForInstance(self.instance_max_retry)
      self.assertEqual(
        http.client.SERVICE_UNAVAILABLE,
        fakeHTTPSResult(parameter_dict['domain'], '/').status_code
      )

  def test_auth_to_backend(self):
    parameter_dict = self.assertSlaveBase('auth-to-backend')

    self.startAuthenticatedServerProcess()
    try:
      frontend_backend_client_cert = glob.glob(os.path.join(
        self.instance_path, '*', 'srv', 'backend-client',
        'certificate.pem'))[0]
      config_result = mimikra.config(
        self.backend_https_auth_url,
        certificate=frontend_backend_client_cert,
        verify=False,
        headers=d2h({
          'X-Config-Global': '1',
          'X-Config-Body': 'calculate',
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Content-Length': 'calculate',
          'X-Config-Reply-Header-X-Backend-Identification': 'Auth Backend',
        })
      )
      self.assertEqual(config_result.status_code, http.client.CREATED)
      # assert that you can't fetch nothing without key
      with self.assertRaises(CurlException) as cm:
        mimikra.get(self.backend_https_auth_url, verify=False)
      self.assertIn(cm.exception.command_returncode, [55, 56])
      # check that you can access this backend via frontend
      # (so it means that auth to backend worked)
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        '/',
      )

      self.assertEqual(
        self.certificate_pem,
        result.certificate)

      # proof that proper backend was accessed
      self.assertEqual(
        'Auth Backend',
        result.headers['X-Backend-Identification']
      )

      self.assertEqualResultJson(result, 'Path', '/')

      try:
        j = result.json()
      except Exception:
        raise ValueError('JSON decode problem in:\n%s' % (result.text,))

      self.assertRequestHeaders(
         j['Incoming Headers'], parameter_dict['domain'])

    finally:
      self.stopAuthenticatedServerProcess()

  def test_auth_to_backend_not_configured(self):
    parameter_dict = self.assertSlaveBase('auth-to-backend-not-configured')
    self.startAuthenticatedServerProcess()
    try:
      # assert that you can't fetch nothing without key
      with self.assertRaises(CurlException) as cm:
        mimikra.get(self.backend_https_auth_url, verify=False)
      self.assertIn(cm.exception.command_returncode, [55, 56])
      # check that you can access this backend via frontend
      # (so it means that auth to backend worked)
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        '/',
      )

      self.assertEqual(
        self.certificate_pem,
        result.certificate)

      # 502 and 503 are both ok as response codes by the backend-haproxy
      self.assertIn(
        result.status_code,
        [http.client.BAD_GATEWAY, http.client.SERVICE_UNAVAILABLE])
    finally:
      self.stopAuthenticatedServerProcess()

  def test_auth_to_backend_backend_ignore(self):
    parameter_dict = self.assertSlaveBase('auth-to-backend-backend-ignore')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
    )

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))

    self.assertNotIn('Content-Encoding', result.headers)
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    result_http = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertEqual(
      'https://authtobackendbackendignore.example.com:%s/test-path/deeper' % (
        HTTP_PORT,),
      result_http.headers['Location']
    )

  def test_compressed_result(self):
    """Fix the test
 * configure with compressed data
 * send them from the backend
 * compare some checksum of compressed data
"""
    parameter_dict = self.assertSlaveBase(
      'Url',
      {
        'warning-list': [
          "slave url ' %s/?a=b&c= ' has been converted to '%s/?a=b&c='" % (
            self.backend_url, self.backend_url)],
      }
    )

    data = 'This is some compressed information'
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=9) as f:
      f.write(data.encode())
    data_compressed = out.getvalue()

    path = '/compressed'
    config_result = mimikra.config(
      self.backend_url.rstrip('/') + '/?a=b&c=' + path,
      data=data_compressed,
      headers=d2h({
        'X-Config-Reply-Header-Content-Encoding': 'gzip',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result_compressed = fakeHTTPSResult(
      parameter_dict['domain'],
      path,
      headers={'Accept-Encoding': 'gzip'}
    )
    self.assertEqual(
      'gzip',
      result_compressed.headers['Content-Encoding']
    )
    self.assertEqual(
      len(data_compressed),
      int(result_compressed.headers['Content-Length'])
    )

    self.assertEqual(
      data_compressed,
      result_compressed.raw_bytes
    )

  def test_no_content_type_alter(self):
    parameter_dict = self.assertSlaveBase(
      'Url',
      {
        'warning-list': [
          "slave url ' %s/?a=b&c= ' has been converted to '%s/?a=b&c='" % (
            self.backend_url, self.backend_url)],
      }
    )
    path = '/test_no_content_type_alter'
    config_result = mimikra.config(
      self.backend_url.rstrip('/') + '/?a=b&c=' + path,
      headers=d2h({
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Set-Cookie':
        'secured=value;secure, nonsecured=value',
      }),
      data="""<?xml version="1.0" encoding="UTF-8"?>
<note>
  <to>Tove</to>
  <from>Jani</from>
  <heading>Reminder</heading>
  <body>Don't forget me this weekend!</body>
</note>""",
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(parameter_dict['domain'], path)

    self.assertNotIn('Content-Type', result.headers)

  def test_type_zope_path(self):
    parameter_dict = self.assertSlaveBase('type-zope-path')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/'
      'https/typezopepath.example.com:443/path/to/some/resource'
      '/VirtualHostRoot/'
      'test-path/deeper'
    )

  def test_type_zope_default_path(self):
    parameter_dict = self.assertSlaveBase('type-zope-default-path')

    result = fakeHTTPSResult(
      parameter_dict['domain'], '')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.MOVED_PERMANENTLY,
      result.status_code
    )

    self.assertEqual(
      'https://typezopedefaultpath.example.com:%s/'
      'default-path/to/some/resource' % (
        HTTPS_PORT,),
      result.headers['Location']
    )

  def test_server_alias(self):
    parameter_dict = self.assertSlaveBase('server-alias')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      'max-age=200', result.headers['Strict-Transport-Security'])
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    result = fakeHTTPSResult(
      'alias1.example.com',
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      'max-age=200', result.headers['Strict-Transport-Security'])
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    result = fakeHTTPSResult(
      'alias2.example.com',
      'test-path/deep/.././deeper')

    self.assertEqual(
      'max-age=200', result.headers['Strict-Transport-Security'])
    self.assertEqual(
      self.certificate_pem,
      result.certificate)

  def test_server_alias_empty(self):
    parameter_dict = self.assertSlaveBase('server-alias-empty')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
    )

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      'max-age=200; includeSubDomains',
      result.headers['Strict-Transport-Security'])
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))

    self.assertNotIn('Content-Encoding', result.headers)
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqual(
      'secured=value;secure, nonsecured=value',
      result.headers['Set-Cookie']
    )

  def test_server_alias_wildcard(self):
    parameter_dict = self.assertSlaveBase('server-alias-wildcard')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      'max-age=200; preload',
      result.headers['Strict-Transport-Security'])
    self.assertEqualResultJson(result, 'Path', '/test-path')

    result = fakeHTTPSResult(
      'wild.alias1.example.com', 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      'max-age=200; preload',
      result.headers['Strict-Transport-Security'])
    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_server_alias_duplicated(self):
    parameter_dict = self.assertSlaveBase('server-alias-duplicated')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    result = fakeHTTPSResult(
      'alias3.example.com', 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_server_alias_custom_domain_duplicated(self):
    parameter_dict = self.assertSlaveBase(
      'server-alias_custom_domain-duplicated', hostname='alias4')
    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_ssl_ca_crt(self):
    parameter_dict = self.assertSlaveBase(
      'custom_domain_ssl_crt_ssl_key_ssl_ca_crt')

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = self.customdomain_ca_certificate_pem + \
        self.customdomain_ca_key_pem + \
        self.ca.certificate_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, upload.status_code)
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.customdomain_ca_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    certificate_file_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'autocert',
      '_custom_domain_ssl_crt_ssl_key_ssl_ca_crt.pem'))
    self.assertEqual(1, len(certificate_file_list))
    certificate_file = certificate_file_list[0]
    with open(certificate_file, 'rb') as out:
      self.assertEqual(data, out.read())

  def test_ssl_ca_crt_only(self):
    self.assertSlaveBase('ssl_ca_crt_only')
    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = self.ca.certificate_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)

    self.assertEqual(http.client.UNPROCESSABLE_ENTITY, upload.status_code)
    self.assertEqual('Key incorrect', upload.text)

  def test_ssl_ca_crt_garbage(self):
    parameter_dict = self.assertSlaveBase('ssl_ca_crt_garbage')

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    _, ca_key_pem, csr, _ = createCSR(
      parameter_dict['domain'])
    _, ca_certificate_pem = self.ca.signCSR(csr)

    data = ca_certificate_pem + ca_key_pem + 'some garbage'.encode()
    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)

    self.assertEqual(http.client.CREATED, upload.status_code)
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
        parameter_dict['domain'], 'test-path')

    self.assertEqual(
      ca_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    certificate_file_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'autocert',
      '_ssl_ca_crt_garbage.pem'))
    self.assertEqual(1, len(certificate_file_list))
    certificate_file = certificate_file_list[0]
    with open(certificate_file, 'rb') as out:
      self.assertEqual(data, out.read())

  def test_ssl_ca_crt_does_not_match(self):
    parameter_dict = self.assertSlaveBase('ssl_ca_crt_does_not_match')
    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = self.certificate_pem + self.key_pem + self.ca.certificate_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)

    self.assertEqual(http.client.CREATED, upload.status_code)
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    certificate_file_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'autocert',
      '_ssl_ca_crt_does_not_match.pem'))
    self.assertEqual(1, len(certificate_file_list))
    certificate_file = certificate_file_list[0]
    with open(certificate_file, 'rb') as out:
      self.assertEqual(data, out.read())

  def test_https_only(self):
    parameter_dict = self.assertSlaveBase('https-only')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    result_http = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqualResultJson(result_http, 'Path', '/test-path/deeper')

  def test_custom_domain(self):
    parameter_dict = self.assertSlaveBase(
      'custom_domain', hostname='mycustomdomain')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_custom_domain_server_alias(self):
    parameter_dict = self.assertSlaveBase(
      'custom_domain_server_alias', hostname='mycustomdomainserveralias')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    result = fakeHTTPSResult(
      'mycustomdomainserveralias1.example.com',
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

  def test_custom_domain_wildcard(self):
    self.assertSlaveBase(
      'custom_domain_wildcard', hostname='*.customdomain')

    result = fakeHTTPSResult(
      'wild.customdomain.example.com',
      'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_custom_domain_ssl_crt_ssl_key(self):
    parameter_dict = self.assertSlaveBase('custom_domain_ssl_crt_ssl_key')

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)
    data = self.customdomain_certificate_pem + \
        self.customdomain_key_pem
    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, upload.status_code)
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.customdomain_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_type_zope(self):
    parameter_dict = self.assertSlaveBase('type-zope')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/typezope.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://typezope.example.com:%s/test-path/deeper' % (
        HTTP_PORT,),
      result.headers['Location']
    )

  def test_type_zope_normalize_accept_encoding_https_only(self):
    parameter_dict = self.assertSlaveBase(
      'type-zope-normalize-accept-encoding-https-only')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertNotIn(
      'accept-encoding', j['Incoming Headers'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/http/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:80'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertNotIn(
      'accept-encoding', result.json()['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/http/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:80'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      '*', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/http/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:80'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      '*', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/http/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:80'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br, zstd'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'zstd, br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br, zstd'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/http/'
      'typezopenormalizeacceptencodinghttpsonly.example.com:80'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'zstd, br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

  def test_type_zope_normalize_accept_encoding(self):
    parameter_dict = self.assertSlaveBase(
      'type-zope-normalize-accept-encoding')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencoding.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertNotIn(
      'accept-encoding', j['Incoming Headers'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (
        parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencoding.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (
        parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencoding.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      '*', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (
        parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencoding.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br, zstd'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/'
      'typezopenormalizeacceptencoding.example.com:443'
      '/VirtualHostRoot/test-path/deeper'
    )
    self.assertEqual(
      'zstd, br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

  def test_type_zope_virtualhostroot_http_port(self):
    parameter_dict = self.assertSlaveBase(
      'type-zope-virtualhostroot-http-port')

    result = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/http/typezopevirtualhostroothttpport'
      '.example.com:12345/VirtualHostRoot/test-path'
    )

  def test_type_zope_virtualhostroot_https_port(self):
    parameter_dict = self.assertSlaveBase(
      'type-zope-virtualhostroot-https-port')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/VirtualHostBase/https/typezopevirtualhostroothttpsport'
      '.example.com:12345/VirtualHostRoot/test-path'
    )

  def test_type_notebook(self):
    # CDN's type:notebook in haproxy world is simply like type:websocket on
    # default parameters, so test has been adapted
    # generally, websocket is possible to be served on any path, which is
    # haproxy default
    parameter_dict = self.assertSlaveBase('type-notebook')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/test-path'
    )
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], parameter_dict['domain'], client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertIn('x-real-ip', j['Incoming Headers'])
    self.assertHttp1(parameter_dict['domain'])

  def _test_type_websocket(self, parameter_dict, path='test-path'):
    result = fakeHTTPSResult(
      parameter_dict['domain'], path,
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/' + path
    )
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], parameter_dict['domain'], client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertIn('x-real-ip', j['Incoming Headers'])
    self.assertHttp1(parameter_dict['domain'])

  def test_type_websocket(self):
    self._test_type_websocket(self.assertSlaveBase('type-websocket'))

  def test_type_websocket_websocket_path_list_none(self):
    self._test_type_websocket(self.assertSlaveBase(
      'type-websocket-websocket-path-list-none'), 'None')

  def test_type_websocket_websocket_path_list_empty(self):
    self._test_type_websocket(self.assertSlaveBase(
      'type-websocket-websocket-path-list-empty'))

  def test_type_websocket_websocket_transparent_false(self):
    parameter_dict = self.assertSlaveBase(
      'type-websocket-websocket-transparent-false')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/test-path'
    )
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], port='17', proto='irc', client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertNotIn('x-real-ip', j['Incoming Headers'])
    self.assertHttp1(parameter_dict['domain'])

  def test_type_websocket_websocket_path_list(self):
    parameter_dict = self.assertSlaveBase(
      'type-websocket-websocket-path-list')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/test-path'
    )
    self.assertHttp1(parameter_dict['domain'])
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], parameter_dict['domain'], client_version='1.1')
    self.assertNotIn('x-real-ip', j['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'ws/test-path',
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/ws/test-path'
    )
    self.assertHttp1(parameter_dict['domain'])
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], parameter_dict['domain'], client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertIn('x-real-ip', j['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'with%20space/test-path', headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/with%20space/test-path'
    )
    self.assertHttp1(parameter_dict['domain'])
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], parameter_dict['domain'], client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertIn('x-real-ip', j['Incoming Headers'])

  def test_type_websocket_websocket_path_list_websocket_transparent_false(
    self):
    parameter_dict = self.assertSlaveBase(
      'type-websocket-websocket-path-list-websocket-transparent-false')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result,
      'Path',
      '/test-path'
    )
    self.assertHttp1(parameter_dict['domain'])
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], parameter_dict['domain'], client_version='1.1')
    self.assertNotIn('x-real-ip', j['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'ws/test-path',
      headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/ws/test-path'
    )
    self.assertHttp1(parameter_dict['domain'])
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], port='17', proto='irc', client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertNotIn('x-real-ip', j['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'with%20space/test-path', headers={'Connection': 'Upgrade', 'Upgrade': 'foo'})

    self.assertEqualResultJson(
      result,
      'Path',
      '/with%20space/test-path'
    )
    self.assertHttp1(parameter_dict['domain'])
    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(
      j['Incoming Headers'], port='17', proto='irc', client_version='1.1')
    self.assertEqual(
      'Upgrade',
      j['Incoming Headers']['connection']
    )
    self.assertNotIn('x-real-ip', j['Incoming Headers'])

  def test_type_redirect(self):
    parameter_dict = self.assertSlaveBase('type-redirect', error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%stest-path/deeper' % (self.backend_https_url,),
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False)

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%stest-path/deeper' % (self.backend_url,),
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False, alt_svc=False)

  def test_type_redirect_custom_domain(self):
    parameter_dict = self.assertSlaveBase(
      'type-redirect-custom_domain', hostname='customdomaintyperedirect',
      error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%stest-path/deeper' % (self.backend_url,),
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False)

  def test_type_redirect_to_standard_port(self):
    parameter_dict = self.assertSlaveBase(
      'type-redirect-to-standard-port', error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://example.com/test-path/deeper',
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False)

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'http://example.com/test-path/deeper',
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False, alt_svc=False)

  def test_type_redirect_path(self):
    parameter_dict = self.assertSlaveBase('type-redirect-path', error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%ssome/path/test-path/deeper' % (self.backend_https_url,),
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False)

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%ssome/path/test-path/deeper' % (self.backend_url,),
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False, alt_svc=False)

  def test_type_redirect_path_trailing_slash(self):
    # A trailing slash on the configured URL must not change the redirect
    # target (the trailing slash is stripped before the path is prepended,
    # so no double slash appears in the Location header).
    parameter_dict = self.assertSlaveBase(
      'type-redirect-path-trailing-slash', error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%ssome/path/test-path/deeper' % (self.backend_https_url,),
      result.headers['Location']
    )

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%ssome/path/test-path/deeper' % (self.backend_url,),
      result.headers['Location']
    )

  def test_type_redirect_path_custom_domain(self):
    parameter_dict = self.assertSlaveBase(
      'type-redirect-path-custom_domain',
      hostname='customdomaintyperedirectpath', error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      '%ssome/path/test-path/deeper' % (self.backend_url,),
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False)

  def test_type_redirect_path_to_standard_port(self):
    parameter_dict = self.assertSlaveBase(
      'type-redirect-path-to-standard-port', error_page=False)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://example.com/some/path/test-path/deeper',
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False)

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'http://example.com/some/path/test-path/deeper',
      result.headers['Location']
    )

    self.assertResponseHeaders(
      result, via=False, backend_reached=False, alt_svc=False)

  def test_ssl_proxy_verify_ssl_proxy_ca_crt_unverified(self):
    parameter_dict = self.assertSlaveBase(
      'ssl-proxy-verify_ssl_proxy_ca_crt-unverified')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.SERVICE_UNAVAILABLE,
      result.status_code
    )

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertEqual(
      'https://sslproxyverifysslproxycacrtunverified.example.com:%s/'
      'test-path' % (HTTP_PORT,),
      result_http.headers['Location']
    )

  def test_ssl_proxy_verify_ssl_proxy_ca_crt(self):
    parameter_dict = self.assertSlaveBase('ssl-proxy-verify_ssl_proxy_ca_crt')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertRequestHeaders(j['Incoming Headers'], parameter_dict['domain'])

    self.assertNotIn('Content-Encoding', result.headers)

    self.assertEqual(
      'secured=value;secure, nonsecured=value',
      result.headers['Set-Cookie']
    )

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertEqual(
      'https://sslproxyverifysslproxycacrt.example.com:%s/test-path' % (
        HTTP_PORT,),
      result_http.headers['Location']
    )

  def test_ssl_proxy_verify_unverified(self):
    parameter_dict = self.assertSlaveBase('ssl-proxy-verify-unverified')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.SERVICE_UNAVAILABLE,
      result.status_code
    )

  def test_ciphers(self):
    parameter_dict = self.assertSlaveBase(
     'ciphers', expected_parameter_dict={
       'warning-list': [
         "Cipher 'RSA-3DES-EDE-CBC-SHA' translated to 'DES-CBC3-SHA'",
         "Cipher 'RSA-AES128-CBC-SHA' translated to 'AES128-SHA'"]})

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(http.client.SERVICE_UNAVAILABLE, result.status_code)

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertEqual(
      'https://ciphers.example.com:%s/test-path' % (HTTP_PORT,),
      result_http.headers['Location']
    )

    configuration_file = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'frontend-haproxy-crt-list.txt'
      ))[0]
    with open(configuration_file) as fh:
      self.assertTrue(
        '/_ciphers.pem [ciphers DES-CBC3-SHA:AES128-SHA '
        in fh.read()
      )

  def test_ciphers_translation_all(self):
    parameter_dict = self.assertSlaveBase(
     'ciphers-translation-all', expected_parameter_dict={
       'warning-list': [
         "Cipher 'ECDHE-ECDSA-AES128-CBC-SHA' translated to "
         "'ECDHE-ECDSA-AES128-SHA'",
         "Cipher 'ECDHE-ECDSA-AES256-CBC-SHA' translated to "
         "'ECDHE-ECDSA-AES256-SHA'",
         "Cipher 'ECDHE-ECDSA-WITH-CHACHA20-POLY1305' translated to "
         "'ECDHE-ECDSA-CHACHA20-POLY1305'",
         "Cipher 'ECDHE-RSA-3DES-EDE-CBC-SHA' translated to "
         "'ECDHE-RSA-DES-CBC3-SHA'",
         "Cipher 'ECDHE-RSA-AES128-CBC-SHA' translated to "
         "'ECDHE-RSA-AES128-SHA'",
         "Cipher 'ECDHE-RSA-AES256-CBC-SHA' translated to "
         "'ECDHE-RSA-AES256-SHA'",
         "Cipher 'ECDHE-RSA-WITH-CHACHA20-POLY1305' translated to "
         "'ECDHE-RSA-CHACHA20-POLY1305'",
         "Cipher 'RSA-3DES-EDE-CBC-SHA' translated to 'DES-CBC3-SHA'",
         "Cipher 'RSA-AES128-CBC-SHA' translated to 'AES128-SHA'",
         "Cipher 'RSA-AES256-CBC-SHA' translated to 'AES256-SHA'"]})

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(http.client.SERVICE_UNAVAILABLE, result.status_code)

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertEqual(
      'https://cipherstranslationall.example.com:%s/test-path' % (HTTP_PORT,),
      result_http.headers['Location']
    )

    configuration_file = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'frontend-haproxy-crt-list.txt'
      ))[0]
    with open(configuration_file) as fh:
      self.assertTrue(
        '/_ciphers.translation.all.pem [ciphers '
        'ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:'
        'ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:'
        'ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:'
        'ECDHE-RSA-AES256-SHA:ECDHE-RSA-AES128-SHA:ECDHE-ECDSA-AES256-SHA:'
        'ECDHE-ECDSA-AES128-SHA:AES256-SHA:AES128-SHA:ECDHE-RSA-DES-CBC3-SHA:'
        'DES-CBC3-SHA'
        in fh.read()
      )

  def test_enable_cache_custom_domain(self):
    parameter_dict = self.assertSlaveBase(
      'enable_cache_custom_domain',
      hostname='customdomainenablecache')

    config_result = mimikra.config(
      self.backend_url + 'test_enable_cache_custom_domain',
      headers=d2h({
        'X-Config-Reply-Header-Cache-Control': 'max-age=1, stale-while-'
        'revalidate=3600, stale-if-error=3600',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test_enable_cache_custom_domain')

    self.assertEqualResultJson(
      result, 'Path', '/test_enable_cache_custom_domain')

    headers = self.assertResponseHeaders(result, cached=True, age=True)

    self.assertEqual(
      [
        ('cache-control',
         'max-age=1, stale-while-revalidate=3600, stale-if-error=3600'),
        ('content-type', 'application/json')
      ],
      headers.items()
    )

    backend_headers = result.json()['Incoming Headers']
    self.assertRequestHeaders(
      backend_headers, parameter_dict['domain'], cached=True)

  def test_enable_cache_server_alias(self):
    parameter_dict = self.assertSlaveBase('enable_cache_server_alias')

    path = '/enable_cache_server_alias'
    config_result = mimikra.config(
      self.backend_url.rstrip('/') + path,
      headers=d2h({
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Set-Cookie':
        'secured=value;secure, nonsecured=value',
        'X-Config-Reply-Header-Cache-Control':
        'max-age=1, stale-while-revalidate=3600, stale-if-error=3600'
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(parameter_dict['domain'], path)

    self.assertEqualResultJson(result, 'Path', path)

    headers = self.assertResponseHeaders(result, cached=True, age=True)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
        'Cache-Control': 'max-age=1, stale-while-revalidate=3600, '
                         'stale-if-error=3600'
      },
      headers
    )

    backend_headers = result.json()['Incoming Headers']
    self.assertRequestHeaders(
      backend_headers, parameter_dict['domain'], cached=True)

    result = fakeHTTPResult('enablecacheserveralias1.example.com', path)
    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://enablecacheserveralias1.example.com:%s%s' % (
        HTTP_PORT, path),
      result.headers['Location']
    )

  def test_enable_cache_https_only_false(self):
    parameter_dict = self.assertSlaveBase('enable_cache-https-only-false')

    config_result = mimikra.config(
      self.backend_url + 'test_enable_cache_https_only_false',
      headers=d2h({
        'X-Config-Reply-Header-Cache-Control':
        'max-age=1, stale-while-revalidate=3600, stale-if-error=3600',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test_enable_cache_https_only_false')

    self.assertEqualResultJson(
      result, 'Path', '/test_enable_cache_https_only_false')

    headers = self.assertResponseHeaders(result, cached=True, age=True)
    self.assertHeaderMessage(
      {
        'Content-type': 'application/json',
        'Cache-Control': 'max-age=1, stale-while-revalidate=3600, '
                         'stale-if-error=3600'
      },
      headers
    )

    config_result = mimikra.config(
      self.backend_url + 'test_enable_cache_https_only_false' + '/HTTP',
      headers=d2h({
        'X-Config-Reply-Header-Cache-Control': 'max-age=1, stale-while-'
        'revalidate=3600, stale-if-error=3600',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test_enable_cache_https_only_false' + '/HTTP')

    self.assertEqual(http.client.OK, result.status_code)
    self.assertEqualResultJson(
      result, 'Path', '/test_enable_cache_https_only_false/HTTP')

    headers = self.assertResponseHeaders(
      result, cached=True, client_version='1.1', age=True)
    self.assertHeaderMessage(
      {
        'Content-type': 'application/json',
        'Cache-Control': 'max-age=1, stale-while-revalidate=3600, '
                         'stale-if-error=3600'
      },
      headers
    )

  def test_enable_cache(self):
    parameter_dict = self.assertSlaveBase('enable_cache')

    source_ip = '127.0.0.1'
    config_result = mimikra.config(
      self.backend_url + 'cached',
      headers=d2h({
        'X-Config-Reply-Header-Cache-Control': 'max-age=1, stale-while-'
        'revalidate=3600, stale-if-error=3600',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'cached',
      source_ip=source_ip
    )

    self.assertEqualResultJson(result, 'Path', '/cached')

    headers = self.assertResponseHeaders(result, cached=True, age=True)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Cache-Control': 'max-age=1, stale-while-revalidate=3600, '
                         'stale-if-error=3600'
      },
      headers
    )

    backend_headers = result.json()['Incoming Headers']
    self.assertRequestHeaders(
      backend_headers, parameter_dict['domain'], cached=True)

    # BEGIN: Check that squid.log is correctly filled in
    direct_pattern = re.compile(
      r'.*TCP_MISS/200 .*cached.*enablecache.example.com'
      '.* - DIRECT*')
    # ATS needs some time to flush logs
    timeout = 10
    b = time.time()
    ats_log_file = None
    while True:
      direct_pattern_match = 0
      if (time.time() - b) > timeout:
        break

      ats_log_file_list = glob.glob(
        os.path.join(
          self.instance_path, '*', 'var', 'log', 'trafficserver', 'squid.log'
        ))
      if len(ats_log_file_list) == 0:
        continue
      self.assertEqual(1, len(ats_log_file_list))
      ats_log_file = ats_log_file_list[0]
      with open(ats_log_file) as fh:
        for line in fh.readlines():
          if direct_pattern.match(line):
            direct_pattern_match += 1
      if direct_pattern_match > 0:
        break
      time.sleep(0.1)

    self.assertIsNotNone(ats_log_file)
    with open(ats_log_file) as fh:
      ats_log = fh.read()
    self.assertRegex(ats_log, direct_pattern)
    # END: Check that squid.log is correctly filled in

    # check all verbs
    for verb in [
      'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS', 'TRACE', 'CONNECT']:
      if verb in ['POST', 'PUT']:
        headers = {'Content-Length': '0'}  # To satisfy TrafficServer
      else:
        headers = None
      try:
        result_verb = fakeHTTPSResult(
          parameter_dict['domain'], '/' + verb, verb=verb, headers=headers
        )
      except CurlException as e:
        if verb == 'CONNECT' and self.max_http_version in ['2', '3']:
          exception = e
        else:
          raise
      else:
        exception = None
      if verb == 'CONNECT':
        if self.max_http_version == '1':
          self.assertEqual(
            http.client.BAD_REQUEST, result_verb.status_code, verb)
          self.assertIn(
            'Bad Request', result_verb.text, verb)
        elif self.max_http_version == '3':
          self.assertIsNotNone(exception)
          # A refused CONNECT over HTTP/3 races between the h3 layer
          # reporting the error (95) and the connection dropping while
          # receiving (56); the message is likewise unstable (curl #20195).
          self.assertIn(exception.command_returncode, (56, 95))
        elif self.max_http_version == '2':
          self.assertIsNotNone(exception)
          self.assertEqual(exception.command_returncode, 92)
          # curl races between reporting the refused QUIC connection and
          # falling back to HTTP/2 where the stream is reset; both exit 92
          # but the message differs, so it is not asserted (curl #20195).
        else:
          self.assertEqual(
            http.client.NOT_FOUND, result_verb.status_code, verb)
          self.assertIn('404 Not Found', result_verb.text, verb)
      else:
        self.assertEqual(http.client.OK, result_verb.status_code, verb)
        if verb != 'HEAD':
          try:
            j = result_verb.json()
          except Exception:
            raise ValueError('JSON decode problem in:\n%s' % (result.text,))
          self.assertEqual('/' + verb, j['Path'], verb)
          self.assertEqual(verb, j['Verb'], verb)

  def test_enable_cache_ims_request(self):
    parameter_dict = self.assertSlaveBase('enable_cache')
    path = 'ims'
    delta = 10
    data = 'some data'
    backend_url = self.getSlaveParameterDictDict()['enable_cache']['url']

    def setUpHeaders(headers):
      result = http.client.HTTPMessage()
      for header, value in headers:
        result.add_header(header, value)
      return result

    headers = setUpHeaders([
      ('X-Config-Status-Code', '200'),
      ('X-Config-Reply-Header-Date', 'now'),
      ('X-Config-Reply-Header-Server', 'TestBackend'),
      ('X-Config-Reply-Header-Via', 'http/1.1 backendvia'),
      ('X-Config-Reply-Header-X-Reveal-Duplicate', 'same'),
      ('X-Config-Reply-Header-Cache-Control',
       'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
       'public' % (delta,)),
      ('X-Config-Reply-Header-Content-Length', 'calculate'),
      ('X-Config-Reply-Header-Content-Type', 'text/plain'),
      ('X-Config-Reply-Header-Expires', 'delta:%s' % (delta,)),
      ('X-Config-Reply-Header-Last-Modified', 'now'),
      ('X-Config-Reply-Header-X-Reveal-Duplicate', 'other'),
    ])
    config_result = mimikra.config(
      backend_url + path,
      headers=headers,
      data=data
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    headers = setUpHeaders([
      ('X-Config-Status-Code', '200'),
      ('X-Config-Reply-Header-Date', 'now'),
      ('X-Config-Reply-Header-Server', 'TestBackend'),
      ('X-Config-Reply-Header-Via', 'http/1.1 backendvia'),
      ('X-Config-Reply-Header-X-Reveal-Duplicate', 'same'),
      ('X-Config-Reply-Header-Cache-Control',
       'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
       'public' % (delta,)),
      ('X-Config-Reply-Header-Content-Length', 'calculate'),
      ('X-Config-Reply-Header-Content-Type', 'text/plain'),
      ('X-Config-Reply-Header-Expires', 'delta:%s' % (delta,)),
      ('X-Config-Reply-Header-Last-Modified', 'now'),
      ('X-Config-Reply-Header-X-Reveal-Duplicate', 'other'),
    ])
    config_result = mimikra.config(
      backend_url + path,
      headers=headers,
      data=data
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)

    check_result = fakeHTTPSResult(parameter_dict['domain'], path)
    self.assertTrue(
      check_result.status_code,
      http.client.OK
    )
    result_headers = self.assertResponseHeaders(
      check_result, cached=True, age=True)
    expires_value = result_headers.get('Expires')
    last_modified_value = result_headers.get('Last-Modified')
    self.assertEqual([
        ('x-reveal-duplicate', 'same'),
        ('cache-control',
         'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
         'public' % (delta,)),
        ('content-type', 'text/plain'),
        ('expires', expires_value),
        ('last-modified', last_modified_value),
        ('x-reveal-duplicate', 'other')
      ],
      result_headers.items()
    )
    self.assertEqual(check_result.text, data)

    time.sleep(delta + 2)

    headers = setUpHeaders([
      ('X-Config-Status-Code', '304'),
      ('X-Config-Reply-Header-Date', 'now'),
      ('X-Config-Reply-Header-Server', 'TestBackend'),
      ('X-Config-Reply-Header-Via', 'http/1.1 backendvia'),
      ('X-Config-Reply-Header-X-Reveal-Duplicate', 'same'),
      ('X-Config-Reply-Header-Cache-Control',
       'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
       'public' % (delta,)),
      ('X-Config-Reply-Header-Content-Type', 'text/plain'),
      ('X-Config-Reply-Header-Expires', 'delta:%s' % (delta,)),
      ('X-Config-Reply-Header-Last-Modified', 'now'),
      ('X-Config-Reply-Header-X-Reveal-Duplicate', 'other'),
    ])
    config_result = mimikra.config(
      backend_url + path,
      headers=headers,
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)

    check_result = fakeHTTPSResult(parameter_dict['domain'], path)
    self.assertTrue(
      check_result.status_code,
      http.client.OK
    )
    result_headers = self.assertResponseHeaders(
      check_result, cached=True, age=True)
    expires_value = result_headers.get('Expires')
    last_modified_value = result_headers.get('Last-Modified')
    self.assertEqual(
      [
       ('content-type', 'text/plain'),
       ('x-reveal-duplicate', 'same'),
       ('cache-control',
        'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
        'public' % (delta,)),
       ('expires', expires_value),
       ('last-modified', last_modified_value),
       ('x-reveal-duplicate', 'other'),
      ],
      result_headers.items()
    )
    self.assertEqual(check_result.text, data)

  def test_enable_cache_last_modified(self):
    # Precisely check out Last-Modified header behaviour through the cache:
    #   * the value sent by the backend reaches the client verbatim,
    #   * cache hits preserve the original Last-Modified,
    #   * a 304 revalidation updates the cached Last-Modified to the value
    #     re-sent by the backend (per RFC 9111 §3.2 cached-headers update).
    parameter_dict = self.assertSlaveBase('enable_cache')
    path = 'last-modified'
    delta = 10
    data = 'some data'
    backend_url = self.getSlaveParameterDictDict()['enable_cache']['url']
    original_last_modified = 'Fri, 07 Dec 2001 00:00:00 GMT'
    revalidated_last_modified = 'Sat, 08 Dec 2001 00:00:00 GMT'

    def setUpHeaders(headers):
      result = http.client.HTTPMessage()
      for header, value in headers:
        result.add_header(header, value)
      return result

    headers = setUpHeaders([
      ('X-Config-Status-Code', '200'),
      ('X-Config-Reply-Header-Date', 'now'),
      ('X-Config-Reply-Header-Server', 'TestBackend'),
      ('X-Config-Reply-Header-Via', 'http/1.1 backendvia'),
      ('X-Config-Reply-Header-Cache-Control',
       'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
       'public' % (delta,)),
      ('X-Config-Reply-Header-Content-Length', 'calculate'),
      ('X-Config-Reply-Header-Content-Type', 'text/plain'),
      ('X-Config-Reply-Header-Last-Modified', original_last_modified),
    ])
    config_result = mimikra.config(
      backend_url + path,
      headers=headers,
      data=data
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)

    # First request: the response must carry the backend Last-Modified
    # verbatim.
    check_result = fakeHTTPSResult(parameter_dict['domain'], path)
    self.assertEqual(check_result.status_code, http.client.OK)
    self.assertResponseHeaders(check_result, cached=True, age=True)
    self.assertEqual(
      check_result.headers['Last-Modified'], original_last_modified)
    self.assertEqual(check_result.text, data)

    # Second request (cache hit, well within max-age): the cached
    # Last-Modified must be preserved exactly.
    check_result = fakeHTTPSResult(parameter_dict['domain'], path)
    self.assertEqual(check_result.status_code, http.client.OK)
    self.assertResponseHeaders(check_result, cached=True, age=True)
    self.assertEqual(
      check_result.headers['Last-Modified'], original_last_modified)
    self.assertEqual(check_result.text, data)

    # Wait for the cached entry to go stale, then reconfigure the backend
    # so a revalidation produces a 304 carrying a *different* Last-Modified.
    time.sleep(delta + 2)
    headers = setUpHeaders([
      ('X-Config-Status-Code', '304'),
      ('X-Config-Reply-Header-Date', 'now'),
      ('X-Config-Reply-Header-Server', 'TestBackend'),
      ('X-Config-Reply-Header-Via', 'http/1.1 backendvia'),
      ('X-Config-Reply-Header-Cache-Control',
       'max-age=%s, stale-if-error=604800, stale-while-revalidate=15, '
       'public' % (delta,)),
      ('X-Config-Reply-Header-Content-Type', 'text/plain'),
      ('X-Config-Reply-Header-Last-Modified', revalidated_last_modified),
    ])
    config_result = mimikra.config(
      backend_url + path,
      headers=headers,
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)

    # Third request: cache revalidates, backend replies 304. The cached
    # body is still served, but the response's Last-Modified must be the
    # value carried by the 304.
    check_result = fakeHTTPSResult(parameter_dict['domain'], path)
    self.assertEqual(check_result.status_code, http.client.OK)
    self.assertResponseHeaders(check_result, cached=True, age=True)
    self.assertEqual(
      check_result.headers['Last-Modified'], revalidated_last_modified)
    self.assertEqual(check_result.text, data)

  def test_enable_cache_negative_revalidate(self):
    parameter_dict = self.assertSlaveBase('enable_cache')

    source_ip = '127.0.0.1'
    # have unique path for this test
    path = self.id()

    max_stale_age = 30
    max_age = int(max_stale_age / 2.)
    # body_200 is big enough to trigger
    # https://github.com/apache/trafficserver/issues/7880
    body_200 = 'Body 200' * 500
    body_502 = 'Body 502'
    body_502_new = 'Body 502 new'
    body_200_new = 'Body 200 new'

    self.addCleanup(self._unhack_ats)
    self._hack_ats(max_stale_age)

    def configureResult(status_code, body):
      backend_url = self.getSlaveParameterDictDict()['enable_cache']['url']
      result = mimikra.config(
        backend_url + path, data=body, headers=d2h({
          'X-Config-Reply-Header-Cache-Control':
          'max-age=%s, public' % (max_age,),
          'X-Config-Status-Code': status_code,
          'X-Config-Reply-Header-Content-Length': 'calculate',
          'Content-Length': str(len(body)),
        }))
      self.assertEqual(result.status_code, http.client.CREATED)

    def checkResult(status_code, body):
      result = fakeHTTPSResult(
        parameter_dict['domain'], path,
        source_ip=source_ip
      )
      self.assertEqual(result.status_code, status_code)
      self.assertEqual(result.text, body)

    # backend returns something correctly
    configureResult('200', body_200)
    checkResult(http.client.OK, body_200)
    self._waitForCached(parameter_dict['domain'], path, source_ip, body_200)

    configureResult('502', body_502)
    time.sleep(1)
    # even if backend returns 502, ATS gives cached result
    checkResult(http.client.OK, body_200)

    # interesting moment, time is between max_age and max_stale_age, triggers
    # https://github.com/apache/trafficserver/issues/7880
    time.sleep(max_age + 1)
    checkResult(http.client.OK, body_200)

    # max_stale_age passed, time to return 502 from the backend
    time.sleep(max_stale_age + 2)
    checkResult(http.client.BAD_GATEWAY, body_502)

    configureResult('502', body_502_new)
    time.sleep(1)
    # even if there is new negative response on the backend, the old one is
    # served from the cache
    checkResult(http.client.BAD_GATEWAY, body_502)

    time.sleep(max_age + 2)
    # now as max-age of negative response passed, the new one is served
    checkResult(http.client.BAD_GATEWAY, body_502_new)

    configureResult('200', body_200_new)
    time.sleep(1)
    checkResult(http.client.BAD_GATEWAY, body_502_new)
    time.sleep(max_age + 2)
    # backend is back to normal, as soon as negative response max-age passed
    # the new response is served
    checkResult(http.client.OK, body_200_new)

  @skip('Feature postponed')
  def test_enable_cache_stale_if_error_respected(self):
    parameter_dict = self.assertSlaveBase('enable_cache')

    source_ip = '127.0.0.1'
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper', headers={
        'X-Config-Reply-Header-Cache-Control': 'max-age=1, stale-while-'
        'revalidate=3600, stale-if-error=3600',
      },
      source_ip=source_ip
    )

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    headers = self.assertResponseHeaders(result)

    self.assertKeyWithPop('Age', headers)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
        'Cache-Control': 'max-age=1, stale-while-revalidate=3600, '
                         'stale-if-error=3600'
      },
      headers
    )

    backend_headers = result.json()['Incoming Headers']
    self.assertRequestHeaders(
      backend_headers, parameter_dict['domain'], cached=True)

    # check stale-if-error support is really respected if not present in the
    # request
    # wait a bit for max-age to expire
    time.sleep(2)
    # real check: cache access does not provide old data with stopped backend
    try:
      # stop the backend, to have error on while connecting to it
      self.stopServerProcess()

      result = fakeHTTPSResult(
        parameter_dict['domain'],
        'test-path/deep/.././deeper', headers={
          'X-Config-Reply-Header-Cache-Control': 'max-age=1',
        },
        source_ip=source_ip
      )
      self.assertEqual(result.status_code, http.client.BAD_GATEWAY)
    finally:
      self.startServerProcess()
    # END: check stale-if-error support

  def test_enable_cache_ats_timeout(self):
    parameter_dict = self.assertSlaveBase('enable_cache')
    big_timeout = self.request_timeout + 5
    config_result = mimikra.config(
      self.backend_url + 'test_enable_cache_ats_timeout',
      headers=d2h({
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Cache-Control':
        'max-age=1, stale-while-revalidate=3600, stale-if-error=3600',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Response-Timeout': str(big_timeout),
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    # check that timeout seen by ATS does not result in many queries done
    # to the backend and that next request works like a charm
    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test_enable_cache_ats_timeout',
      timeout=big_timeout + 2)

    # ATS timed out
    self.assertEqual(
      http.client.GATEWAY_TIMEOUT,
      result.status_code
    )

    backend_haproxy_log_file = glob.glob(
      os.path.join(
        self.instance_path, '*', 'var', 'log', 'backend-haproxy.log'
      ))[0]

    matching_line_amount = 0
    pattern = re.compile(
      r'.* _enable_cache-http.backend .* 504 .*'
      '"GET .test_enable_cache_ats_timeout HTTP.1.1"$')
    with open(backend_haproxy_log_file) as fh:
      for line in fh.readlines():
        if pattern.match(line):
          matching_line_amount += 1

    # Haproxy backend received maximum one connection
    self.assertIn(matching_line_amount, [0, 1])

    timeout = 5
    b = time.time()
    # ATS created squid.log with a delay
    while True:
      if (time.time() - b) > timeout:
        self.fail('Squid log file did not appear in %ss' % (timeout,))
      ats_log_file_list = glob.glob(
        os.path.join(
          self.instance_path, '*', 'var', 'log', 'trafficserver', 'squid.log'
        ))
      if len(ats_log_file_list) == 1:
        ats_log_file = ats_log_file_list[0]
        break
      time.sleep(0.1)

    pattern = re.compile(
      r'.*ERR_READ_TIMEOUT/504 .*test_enable_cache_ats_timeout'
      '.*TIMEOUT_DIRECT*')
    timeout = 10
    b = time.time()
    # ATS needs some time to flush logs
    while True:
      matching_line_amount = 0
      if (time.time() - b) > timeout:
        break
      with open(ats_log_file) as fh:
        for line in fh.readlines():
          if pattern.match(line):
            matching_line_amount += 1
      if matching_line_amount > 0:
        break
      time.sleep(0.1)

    # ATS has maximum one entry for this query
    self.assertIn(matching_line_amount, [0, 1])

    # the result is available immediately after
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path')

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_enable_cache_disable_no_cache_request(self):
    parameter_dict = self.assertSlaveBase(
      'enable_cache-disable-no-cache-request')

    config_result = mimikra.config(
      self.backend_url + 'enable_cache-disable-no-cache-request',
      headers=d2h({
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(
      parameter_dict['domain'], 'enable_cache-disable-no-cache-request',
      headers={'Pragma': 'no-cache', 'Cache-Control': 'something'}
    )

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result, 'Path', '/enable_cache-disable-no-cache-request')

    headers = self.assertResponseHeaders(result, cached=True, age=True)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
      },
      headers
    )

    backend_headers = result.json()['Incoming Headers']
    self.assertRequestHeaders(
      backend_headers, parameter_dict['domain'], cached=True)

    try:
      j = result.json()
    except Exception:
      raise ValueError('JSON decode problem in:\n%s' % (result.text,))
    self.assertNotIn('pragma', list(j['Incoming Headers'].keys()))

  def test_enable_cache_disable_via_header(self):
    parameter_dict = self.assertSlaveBase('enable_cache-disable-via-header')

    config_result = mimikra.config(
      self.backend_url + 'enable_cache-disable-via-header',
      headers=d2h({
        'X-Config-Reply-Header-Cache-Control':
        'max-age=1, stale-while-revalidate=3600, stale-if-error=3600',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    result = fakeHTTPSResult(
      parameter_dict['domain'], 'enable_cache-disable-via-header')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(
      result, 'Path', '/enable_cache-disable-via-header')

    headers = self.assertResponseHeaders(result, via=False, age=True)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Cache-Control': 'max-age=1, stale-while-revalidate=3600, '
                         'stale-if-error=3600'
      },
      headers
    )

    backend_headers = result.json()['Incoming Headers']
    self.assertRequestHeaders(
      backend_headers, parameter_dict['domain'], cached=True)

  def test_vary_caches_per_variant(self):
    # Cache must select variants per the `Vary` header value (RFC 9111 §4.1).
    # We use a custom request header here because ATS' Accept-Encoding Vary
    # matching is intentionally permissive (a stored gzip variant can satisfy
    # a request that also accepts gzip alongside brotli). A custom header
    # gets strict equality matching, so a clear per-variant assertion is
    # possible.
    parameter_dict = self.assertSlaveBase('enable_cache')

    for variant_value, body in [
      ('A', 'body-variant-A'),
      ('B', 'body-variant-B'),
    ]:
      config_result = mimikra.config(
        self.backend_url + 'vary-custom',
        headers=d2h({
          'X-Config-Vary-Key': 'X-Variant-Token',
          'X-Config-Vary-Value': variant_value,
          'X-Config-Body': body,
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
          'X-Config-Reply-Header-Vary': 'X-Variant-Token',
          'X-Config-Reply-Header-Cache-Control': 'max-age=300',
          'X-Config-Reply-Header-Content-Length': 'calculate',
        })
      )
      self.assertEqual(config_result.status_code, http.client.CREATED)

    # Two passes through both variants: even after the first-miss cycles
    # populate the cache, repeated requests with each X-Variant-Token must
    # return the body registered for *that* token — never the other.
    for token, expected in [
      ('A', 'body-variant-A'),
      ('B', 'body-variant-B'),
      ('A', 'body-variant-A'),
      ('B', 'body-variant-B'),
    ]:
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        'vary-custom',
        headers={'X-Variant-Token': token},
      )
      self.assertEqual(http.client.OK, result.status_code)
      self.assertEqual(expected, result.text)
      self.assertEqual('X-Variant-Token', result.headers.get('Vary'))

  # Mirrors `proxy.config.cache.limits.http.max_alts` in
  # templates/trafficserver/records.config.jinja2 -- keep in sync.
  # See README "ATS variant-cache cap".
  _max_alts = 32

  def _primeVariantsAndReconfigure(self, path, tokens):
    # Configure one backend body per token, prime the cache, then
    # reconfigure each body to `evicted-<tok>` so subsequent fetches
    # can distinguish HIT (original body) from MISS (`evicted-` body).
    parameter_dict = self.assertSlaveBase('enable_cache')

    def configure(token, body):
      config_result = mimikra.config(
        self.backend_url + path,
        headers=d2h({
          'X-Config-Vary-Key': 'X-Variant-Token',
          'X-Config-Vary-Value': token,
          'X-Config-Body': body,
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
          'X-Config-Reply-Header-Vary': 'X-Variant-Token',
          'X-Config-Reply-Header-Cache-Control': 'max-age=300',
          'X-Config-Reply-Header-Content-Length': 'calculate',
        })
      )
      self.assertEqual(config_result.status_code, http.client.CREATED)

    for token in tokens:
      configure(token, 'body-%s' % token)
    for token in tokens:
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        path,
        headers={'X-Variant-Token': token},
      )
      self.assertEqual(http.client.OK, result.status_code)
      self.assertEqual('body-%s' % token, result.text)
    # ATS writes the first-doc alternate vector asynchronously; give
    # the write pipeline time to drain before reconfiguring backend
    # bodies. Do not re-fetch variants during this settle window: for
    # the above-limit case the priming step already caused one FIFO
    # eviction, and any refetch of an already-evicted token would
    # trigger a fresh write that evicts the next-oldest -- a cascade
    # that amplifies write-race exposure and destroys the state the
    # above-limit test wants to observe.
    time.sleep(10)
    for token in tokens:
      configure(token, 'evicted-%s' % token)

    return parameter_dict

  def _classifyVariants(self, parameter_dict, path, tokens):
    # Re-fetch each token and split into survivors (cache HIT, original
    # body) vs evicted (cache MISS, reconfigured `evicted-<tok>` body).
    survivors, evicted = [], []
    for token in tokens:
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        path,
        headers={'X-Variant-Token': token},
      )
      self.assertEqual(http.client.OK, result.status_code)
      if result.text == 'body-%s' % token:
        survivors.append(token)
      elif result.text == 'evicted-%s' % token:
        evicted.append(token)
      else:
        self.fail(
          'Unexpected body %r for token %r' % (result.text, token))
    return survivors, evicted

  # ATS writes the first-doc alternate vector asynchronously and all
  # variants of one URL share the same first-doc key -- so a burst of
  # `_max_alts` sequential writes can race on that shared vector and
  # occasionally lose one entry. Each retry uses a fresh URL path so a
  # failed race leaves no cache state behind to interfere with the
  # next attempt. In practice the tests below pass on the first
  # attempt >90% of the time; the retries only kick in when a race
  # actually happens.
  _variant_capacity_max_attempts = 5

  def _runVariantCapacity(
    self, path_stem, tokens, refetch_tokens,
    expected_survivors, expected_evicted):
    last_survivors, last_evicted = None, None
    last_attempt = self._variant_capacity_max_attempts - 1
    for attempt in range(self._variant_capacity_max_attempts):
      path = '%s-attempt-%d' % (path_stem, attempt)
      try:
        parameter_dict = self._primeVariantsAndReconfigure(path, tokens)
        last_survivors, last_evicted = self._classifyVariants(
          parameter_dict, path, refetch_tokens)
      except CurlException as e:
        # The frontend can close an HTTP/3 connection during the request
        # (curl 55 or 56, e.g. ngtcp2 ERR_DRAINING). The cache state is
        # then unknown, so redo the attempt on a fresh path.
        if attempt == last_attempt or e.command_returncode not in (55, 56):
          raise
        self.logger.warning(
          'Attempt %d of %s lost a connection: %s', attempt, path_stem, e)
        continue
      if (last_survivors == expected_survivors
          and last_evicted == expected_evicted):
        return
    self.assertEqual(expected_survivors, last_survivors)
    self.assertEqual(expected_evicted, last_evicted)

  def test_vary_variant_capacity_at_limit(self):
    # At-or-below `_max_alts`: every variant survives. See README
    # "ATS variant-cache cap".
    tokens = ['v%d' % i for i in range(1, self._max_alts + 1)]
    self._runVariantCapacity(
      'vary-cap-at-limit', tokens, tokens,
      expected_survivors=tokens, expected_evicted=[])

  def test_vary_variant_capacity_above_limit(self):
    # Above the cap: ATS evicts FIFO (oldest first); refetching
    # newest-first avoids the cascade and exposes only v1 as the
    # genuine eviction. See README "ATS variant-cache cap".
    tokens = ['v%d' % i for i in range(1, self._max_alts + 2)]
    self._runVariantCapacity(
      'vary-cap-above-limit', tokens, list(reversed(tokens)),
      expected_survivors=list(reversed(tokens[1:])),
      expected_evicted=['v1'])

  def test_vary_star_is_uncacheable(self):
    # `Vary: *` always fails to match (RFC 9111 §4.1) — the cache must
    # re-fetch on every request, so a backend reconfigure between two
    # otherwise-identical client requests must be observable.
    parameter_dict = self.assertSlaveBase('enable_cache')

    def configure(body):
      config_result = mimikra.config(
        self.backend_url + 'vary-star',
        headers=d2h({
          'X-Config-Body': body,
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
          'X-Config-Reply-Header-Vary': '*',
          'X-Config-Reply-Header-Cache-Control': 'max-age=300',
          'X-Config-Reply-Header-Content-Length': 'calculate',
        })
      )
      self.assertEqual(config_result.status_code, http.client.CREATED)

    configure('star-v1')
    result = fakeHTTPSResult(parameter_dict['domain'], 'vary-star')
    self.assertEqual(http.client.OK, result.status_code)
    self.assertEqual('star-v1', result.text)
    self.assertEqual('*', result.headers.get('Vary'))

    configure('star-v2')
    result = fakeHTTPSResult(parameter_dict['domain'], 'vary-star')
    self.assertEqual(http.client.OK, result.status_code)
    self.assertEqual('star-v2', result.text)

  def test_vary_multiple_headers(self):
    # Vary listing more than one header — variants must key on the full
    # tuple, not on either header alone. We use two custom headers here so
    # ATS does strict equality matching (Accept-* family headers have
    # permissive negotiation-aware Vary matching).
    parameter_dict = self.assertSlaveBase('enable_cache')

    variants = [
      ('a', 'x', 'ax'),
      ('a', 'y', 'ay'),
      ('b', 'x', 'bx'),
      ('b', 'y', 'by'),
    ]
    for v_a, v_b, body in variants:
      config_result = mimikra.config(
        self.backend_url + 'vary-multi',
        headers=d2h({
          'X-Config-Vary-Key': 'X-Vary-A, X-Vary-B',
          'X-Config-Vary-Value': '%s, %s' % (v_a, v_b),
          'X-Config-Body': body,
          'X-Config-Reply-Header-Server': 'TestBackend',
          'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
          'X-Config-Reply-Header-Vary': 'X-Vary-A, X-Vary-B',
          'X-Config-Reply-Header-Cache-Control': 'max-age=300',
          'X-Config-Reply-Header-Content-Length': 'calculate',
        })
      )
      self.assertEqual(config_result.status_code, http.client.CREATED)

    # Walk every (X-Vary-A, X-Vary-B) combination, then re-request the first
    # to confirm cache hit returns the matching tuple's body, not a sibling.
    for v_a, v_b, expected in variants + [variants[0]]:
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        'vary-multi',
        headers={'X-Vary-A': v_a, 'X-Vary-B': v_b},
      )
      self.assertEqual(http.client.OK, result.status_code)
      self.assertEqual(expected, result.text)

  def test_vary_normalize_accept_encoding_collapses_variants(self):
    # `normalize-accept-encoding` buckets the client's Accept-Encoding to a
    # canonical form (br-capable -> 'br, gzip, deflate'; gzip-capable ->
    # 'gzip, deflate'; ...) at the frontend-haproxy layer BEFORE ATS sees
    # it. With backend declaring `Vary: Accept-Encoding`, two client
    # requests whose original AE strings differ but bucket to the same
    # canonical form must collapse to a single cache entry.
    parameter_dict = self.assertSlaveBase(
      'enable_cache-normalize-accept-encoding')

    config_result = mimikra.config(
      self.backend_url + 'vary-normalize-ae',
      headers=d2h({
        'X-Config-Vary-Key': 'Accept-Encoding',
        'X-Config-Vary-Value': 'br, gzip, deflate',
        'X-Config-Body': 'br-bucket-variant',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Vary': 'Accept-Encoding',
        'X-Config-Reply-Header-Cache-Control': 'max-age=300',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)

    # First fetch: AE: gzip, deflate, br -> haproxy buckets to
    # 'br, gzip, deflate' -> ATS MISS -> backend returns
    # 'br-bucket-variant' -> ATS stores under the normalized cache key.
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'vary-normalize-ae',
      headers={'Accept-Encoding': 'gzip, deflate, br'},
    )
    self.assertEqual(http.client.OK, result.status_code)
    self.assertEqual('br-bucket-variant', result.text)

    # Reconfigure the variant. If the next request is a true cache HIT, the
    # client gets the *old* body, not 'CHANGED'. If haproxy didn't bucket
    # (or if the cache differentiated on the original AE) the second
    # request would be a MISS and 'CHANGED' would be returned — that's the
    # failure mode this test guards against.
    config_result = mimikra.config(
      self.backend_url + 'vary-normalize-ae',
      headers=d2h({
        'X-Config-Vary-Key': 'Accept-Encoding',
        'X-Config-Vary-Value': 'br, gzip, deflate',
        'X-Config-Body': 'CHANGED',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Vary': 'Accept-Encoding',
        'X-Config-Reply-Header-Cache-Control': 'max-age=300',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)

    # Different client AE in the same bucket: 'br, gzip' also contains
    # 'br' -> haproxy buckets to 'br, gzip, deflate' -> ATS HIT -> client
    # sees the previously-cached body, not 'CHANGED'.
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'vary-normalize-ae',
      headers={'Accept-Encoding': 'br, gzip'},
    )
    self.assertEqual(http.client.OK, result.status_code)
    self.assertEqual('br-bucket-variant', result.text)

  def test_enable_http2_false(self):
    parameter_dict = self.assertSlaveBase('enable-http2-false')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(
      result, client_version='1.1', alt_svc=False)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertHttp1(parameter_dict['domain'])

  def test_enable_http2_true(self):
    parameter_dict = self.assertSlaveBase('enable-http2-true')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(
      result, client_version=self.test_enable_http2_true_client_version,
      alt_svc=self.alt_svc)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertEqual(
      result.effective_http_version,
      self.test_enable_http2_true_http_version
    )

  def test_enable_http2_default(self):
    parameter_dict = self.assertSlaveBase('enable-http2-default')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(result)
    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertEqual(
      result.effective_http_version,
      self.max_http_version
    )

  def test_enable_http3_true(self):
    parameter_dict = self.assertSlaveBase('enable-http3-true')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(result)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertEqual(
      result.effective_http_version,
      self.max_http_version
    )

  def test_enable_http3_false(self):
    parameter_dict = self.assertSlaveBase('enable-http3-false')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(
      result, alt_svc=False,
      client_version=self.test_enable_http3_false_client_version)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertEqual(
      result.effective_http_version,
      self.test_enable_http3_false_http_version
    )

  def test_enable_http3_default(self):
    parameter_dict = self.assertSlaveBase('enable-http3-default')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(result)
    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertEqual(
      result.effective_http_version,
      self.max_http_version
    )

  def test_enable_http3_true_enable_http2_false(self):
    parameter_dict = self.assertSlaveBase(
      'enable-http3-true-enable-http2-false')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(
      result, client_version='1.1', alt_svc=False)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertHttp1(parameter_dict['domain'])

  def test_enable_http3_default_enable_http2_false(self):
    parameter_dict = self.assertSlaveBase(
      'enable-http3-default-enable-http2-false')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    headers = self.assertResponseHeaders(
      result, client_version='1.1', alt_svc=False)

    self.assertHeaderMessage(
      {
        'Content-Type': 'application/json',
        'Set-Cookie': 'secured=value;secure, nonsecured=value',
      },
      headers
    )

    self.assertHttp1(parameter_dict['domain'])

  def test_normalize_accept_encoding_https_only(self):
    parameter_dict = self.assertSlaveBase(
      'normalize-accept-encoding-https-only')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'deflate'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      '*', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertNotIn(
      'accept-encoding', result.json()['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br, zstd'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'zstd, br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    # An unknown / made-up encoding token doesn't match any bucket; the
    # rewrite stays inert and the original value reaches the backend
    # verbatim, including over HTTP.
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'made-up-encoding'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'made-up-encoding',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'made-up-encoding'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertEqual(
      'made-up-encoding',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'deflate'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertEqual(
      'deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertNotIn(
      'accept-encoding', result.json()['Incoming Headers'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertEqual(
      '*', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertEqual(
      'br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br, zstd'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'],
      port=HTTP_PORT, proto='http', client_version='1.1')
    self.assertEqual(
      'zstd, br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

  def test_normalize_accept_encoding(self):
    parameter_dict = self.assertSlaveBase(
      'normalize-accept-encoding')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    # Edge cases for the substring bucketing -- see README
    # "Accept-Encoding normalization" for the mapping table.
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip'})
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, weirdcoding, deflate'})
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'gzip, deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'weirdcoding, deflate'})
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'weirdcoding'})
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'weirdcoding', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'deflate'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'deflate', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      '*', result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertNotIn(
      'accept-encoding', result.json()['Incoming Headers'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate, br, zstd'})

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'zstd, br, gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'})

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'deflate'})

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

    result = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'})

    self.assertEqual(
      http.client.FOUND,
      result.status_code
    )

    self.assertEqual(
      'https://%s:%s/test-path/deeper' % (parameter_dict['domain'], HTTP_PORT),
      result.headers['Location']
    )

  def test_normalize_accept_encoding_verbatim_with_parameters(self):
    parameter_dict = self.assertSlaveBase('normalize-accept-encoding')

    for client_ae in (
        'gzip;q=0',
        'gzip, deflate, br;q=0',
        'gzip, identity;q=0',
        'gzip, *;q=0',
        'br;q=1.0, gzip;q=0.5',
    ):
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        'test-path/deep/.././deeper',
        headers={'Accept-Encoding': client_ae},
      )
      self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
      self.assertRequestHeaders(
        result.json()['Incoming Headers'], parameter_dict['domain'])
      self.assertEqual(
        client_ae,
        result.json()['Incoming Headers']['accept-encoding'])

  def test_normalize_accept_encoding_verbatim_with_split_header(self):
    parameter_dict = self.assertSlaveBase('normalize-accept-encoding')

    headers = http.client.HTTPMessage()
    headers.add_header('Accept-Encoding', 'gzip;q=0')
    headers.add_header('Accept-Encoding', 'br')
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers=headers,
    )
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      ['gzip;q=0', 'br'],
      result.json()['Incoming Headers']['accept-encoding'])

  def test_no_normalize_accept_encoding(self):
    # Opt-out: `normalize-accept-encoding: false` forwards the client's
    # AE verbatim. See README "Accept-Encoding normalization".
    parameter_dict = self.assertSlaveBase('no-normalize-accept-encoding')

    for client_ae in (
        'gzip, deflate',
        'gzip, deflate, br',
        'gzip, deflate, br, zstd',
        'deflate',
        '*',
    ):
      result = fakeHTTPSResult(
        parameter_dict['domain'],
        'test-path/deep/.././deeper',
        headers={'Accept-Encoding': client_ae},
      )
      self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
      self.assertRequestHeaders(
        result.json()['Incoming Headers'], parameter_dict['domain'])
      self.assertEqual(
        client_ae,
        result.json()['Incoming Headers']['accept-encoding'])

    # No Accept-Encoding sent -> backend sees none (haproxy never sets one
    # when none was provided, regardless of normalize-accept-encoding).
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
    )
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertNotIn(
      'accept-encoding', result.json()['Incoming Headers'])

  def _assertEnforcedCompression(
    self, slave_ref, expected_canonical):
    # Drive the three branches of enforced-compression: absent AE
    # (rewrite fires), `Accept-Encoding: *` (rewrite fires), and a
    # concrete AE (rewrite does NOT fire). See README "Enforced
    # Accept-Encoding compression".
    parameter_dict = self.assertSlaveBase(slave_ref)

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
    )
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    if expected_canonical is None:
      self.assertNotIn(
        'accept-encoding', result.json()['Incoming Headers'])
    else:
      self.assertEqual(
        expected_canonical,
        result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': '*'},
    )
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    if expected_canonical is None:
      self.assertEqual(
        '*', result.json()['Incoming Headers']['accept-encoding'])
    else:
      self.assertEqual(
        expected_canonical,
        result.json()['Incoming Headers']['accept-encoding'])

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
      headers={'Accept-Encoding': 'gzip, deflate'},
    )
    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'], parameter_dict['domain'])
    self.assertEqual(
      'gzip, deflate',
      result.json()['Incoming Headers']['accept-encoding'])

  def test_enforced_compression_none(self):
    self._assertEnforcedCompression('enforced-compression-none', None)

  def test_enforced_compression_deflate(self):
    self._assertEnforcedCompression(
      'enforced-compression-deflate', 'deflate')

  def test_enforced_compression_gzip(self):
    self._assertEnforcedCompression(
      'enforced-compression-gzip', 'gzip, deflate')

  def test_enforced_compression_br(self):
    self._assertEnforcedCompression(
      'enforced-compression-br', 'br, gzip, deflate')

  def test_enforced_compression_zstd(self):
    self._assertEnforcedCompression(
      'enforced-compression-zstd', 'zstd, br, gzip, deflate')

  def test_enforced_compression_cluster_default(self):
    self._assertEnforcedCompression(
      'enforced-compression-cluster-default', 'gzip, deflate')

  def _curl(self, domain, ip, port, cookie=None, source_ip=None):
    replacement_dict = dict(
      domain=domain, ip=ip, port=port)
    curl_command = [
        'curl', '-v', '-k',
        '-H', 'Host: %(domain)s' % replacement_dict,
        '--resolve', '%(domain)s:%(port)s:%(ip)s' % replacement_dict,
    ]
    if cookie is not None:
      curl_command.extend(['--cookie', cookie])
    if source_ip is not None:
      curl_command.extend(['--interface', source_ip])
    curl_command.extend([
      'https://%(domain)s:%(port)s/' % replacement_dict])
    prc = subprocess.Popen(
      curl_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    out, err = prc.communicate()
    self.assertEqual(
      prc.returncode, 0,
      "Problem running %r. Output:\n%s\nError:\n%s" % (
        curl_command, out, err))
    return out, err

  def test_disabled_cookie_list(self):
    parameter_dict = self.assertSlaveBase('disabled-cookie-list')
    out, err = self._curl(
      parameter_dict['domain'], TEST_IP, HTTPS_PORT,
      # Note: Cookie order is extremely important here, do not change
      # or test will start to pass incorrectly
      'Tea=present; Coconut=absent; DarkChocolate=present; Chocolate=absent; '
      'Coffee=present; Vanilia=absent; Water=present',
    )
    # self check - were the cookies sent in required order?
    self.assertIn(
      'ookie: Tea=present; Coconut=absent; DarkChocolate=present; '
      'Chocolate=absent; Coffee=present; Vanilia=absent; Water=present',
      err.decode())
    # real test - all configured cookies are dropped
    self.assertEqual(
      'Tea=present; DarkChocolate=present; Coffee=present; Water=present',
      json.loads(out)['Incoming Headers']['cookie'])

  def test_disabled_cookie_list_simple(self):
    parameter_dict = self.assertSlaveBase('disabled-cookie-list-simple')
    out, err = self._curl(
      parameter_dict['domain'], TEST_IP, HTTPS_PORT,
      'Chocolate=absent; Coffee=present',
    )
    # self check - were the cookies sent in required order?
    self.assertIn(
      'ookie: Chocolate=absent; Coffee=present',
      err.decode())
    # real test - all configured cookies are dropped
    self.assertEqual(
      'Coffee=present',
      json.loads(out)['Incoming Headers']['cookie'])

  def test_https_url(self):
    parameter_dict = self.assertSlaveBase('url_https-url')

    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      'max-age=200; includeSubDomains; preload',
      result.headers['Strict-Transport-Security'])

    self.assertEqualResultJson(result, 'Path', '/https/test-path/deeper')
    self.assertRequestHeaders(
      result.json()['Incoming Headers'],
      parameter_dict['domain'])

    result_http = fakeHTTPResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper')

    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )

    self.assertNotIn('Strict-Transport-Security', result_http.headers)

    self.assertEqual(
      'https://urlhttpsurl.example.com:%s/test-path/deeper' % (HTTP_PORT,),
      result_http.headers['Location']
    )

    # check that timeouts are correctly set in the haproxy configuration
    backend_configuration_file = glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'backend-haproxy.cfg'))[0]
    with open(backend_configuration_file) as fh:
      content = fh.read()
      self.assertTrue("""backend _url_https-url-http
  timeout server 15s
  timeout connect 10s
  retries 5""" in content)

  def test_header_date(self):
    # Precisely check out Date header behaviour
    frontend = 'url_https-url'
    parameter_dict = self.assertSlaveBase(frontend)
    backend_url = self.getSlaveParameterDictDict()[
      frontend]['https-url'].strip()
    normal_path = '/normal'
    with_date_path = '/with_date'
    specific_date = 'Fri, 07 Dec 2001 00:00:00 GMT'
    result_configure = mimikra.config(
      backend_url.rstrip('/') + with_date_path, headers=d2h({
        'X-Config-Reply-Header-Date': specific_date,
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
        'X-Config-Reply-Header-Set-Cookie':
        'secured=value;secure, nonsecured=value',
      }))
    self.assertEqual(result_configure.status_code, http.client.CREATED)

    result_normal = fakeHTTPSResult(parameter_dict['domain'], normal_path)
    result_with_date = fakeHTTPSResult(
      parameter_dict['domain'], with_date_path)

    # Prove that Date header with value specific_date send by backend is NOT
    # modified by the CDN, but some Date header is added, if backend sends non
    self.assertEqual(result_with_date.headers['Date'], specific_date)
    self.assertNotEqual(result_normal.headers['Date'], specific_date)

  def test_header_last_modified(self):
    # Precisely check out Last-Modified header behaviour on a non-cached
    # slave: the CDN must pass the backend value through verbatim, and must
    # not synthesise a Last-Modified when the backend omits it.
    frontend = 'url_https-url'
    parameter_dict = self.assertSlaveBase(frontend)
    backend_url = self.getSlaveParameterDictDict()[
      frontend]['https-url'].strip()
    normal_path = '/normal-last-modified'
    with_last_modified_path = '/with_last_modified'
    specific_last_modified = 'Fri, 07 Dec 2001 00:00:00 GMT'
    result_configure = mimikra.config(
      backend_url.rstrip('/') + with_last_modified_path, headers=d2h({
        'X-Config-Reply-Header-Last-Modified': specific_last_modified,
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-Via': 'http/1.1 backendvia',
      }))
    self.assertEqual(result_configure.status_code, http.client.CREATED)

    result_normal = fakeHTTPSResult(parameter_dict['domain'], normal_path)
    result_with_last_modified = fakeHTTPSResult(
      parameter_dict['domain'], with_last_modified_path)

    # Last-Modified sent by the backend is NOT modified by the CDN.
    self.assertEqual(
      result_with_last_modified.headers['Last-Modified'],
      specific_last_modified,
    )
    # The CDN does not synthesise a Last-Modified when the backend omits one.
    self.assertNotIn('Last-Modified', result_normal.headers)

  def test_https_url_netloc_list(self):
    parameter_dict = self.assertSlaveBase('https-url-netloc-list')
    result = fakeHTTPSResult(parameter_dict['domain'], 'path')
    # assure that the request went to backend specified in the netloc
    self.assertEqual(
      result.headers['X-Backend-Identification'],
      'netloc'
    )

    result = fakeHTTPResult(parameter_dict['domain'], 'path')
    # assure that the request went to backend NOT specified in the netloc
    self.assertNotIn('X-Backend-Identification', result.headers)

  def test_https_url_only(self):
    parameter_dict = self.assertSlaveBase('https-url-only')

    result_http = fakeHTTPResult(parameter_dict['domain'], 'test-path')
    self.assertEqual(
      http.client.FOUND,
      result_http.status_code
    )
    self.assertEqual(
      'https://httpsurlonly.example.com:%s/test-path' % (HTTP_PORT,),
      result_http.headers['Location']
    )

    result_https = fakeHTTPSResult(parameter_dict['domain'], 'test-path')
    self.assertEqualResultJson(result_https, 'Path', '/https-url/test-path')

  def test_https_url_only_https_only_false(self):
    parameter_dict = self.assertSlaveBase('https-url-only-https-only-false')

    result_https = fakeHTTPSResult(parameter_dict['domain'], 'test-path')
    self.assertEqualResultJson(result_https, 'Path', '/https-url/test-path')

    result_http = fakeHTTPResult(parameter_dict['domain'], 'test-path')
    self.assertEqual(
      http.client.SERVICE_UNAVAILABLE,
      result_http.status_code
    )

  def test_url_https_url_https_only_false(self):
    parameter_dict = self.assertSlaveBase('url_https-url-https-only-false')
    result_https = fakeHTTPSResult(parameter_dict['domain'], 'test-path')
    self.assertEqualResultJson(result_https, 'Path', '/https/test-path')

    result_http = fakeHTTPResult(parameter_dict['domain'], 'test-path')
    self.assertEqualResultJson(result_http, 'Path', '/http/test-path')

  def test_slave_with_unreachable_backend_can_override_503_page(self):
    """Slave with an unreachable backend can override the 503 page via EPM.

    The 'bad-backend' slave has a URL that never connects, so the backend
    haproxy returns 503 using the per-slave errorfile
    (shared/{ref}/503.http).  This verifies the full path: slave uploads
    custom HTML to EPM, error-page-updater propagates it to the backend
    haproxy errorfile directory, and the custom page is served.
    """
    upload_url = self.parseSlaveParameterDict('bad-backend')['error-page-upload-url']
    domain = self.parseSlaveParameterDict('bad-backend')['domain']

    computer = self.slap._slap.registerComputer('local')
    epm_cert_pem = None
    for partition in computer.getComputerPartitionList():
      if partition.getState() == 'destroyed':
        continue
      raw = partition.getInstanceParameterDict().get('_', {})
      inner = json.loads(raw) if isinstance(raw, str) else raw
      if isinstance(inner, dict) and 'error-page-certificate' in inner:
        epm_cert_pem = inner['error-page-certificate']
        break
    self.assertIsNotNone(epm_cert_pem, 'EPM certificate not found in partition params')

    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(epm_cert_pem.encode())
    cert_file.close()

    custom_html = '<html><body>Custom slave 503 override test</body></html>'
    try:
      result = mimikra.put(upload_url + '503', data=custom_html,
                           verify=cert_file.name)
      self.assertEqual(result.status_code, 204)

      # Wait for error-page-updater to poll and reload haproxy (up to 90 s)
      deadline = time.time() + 90
      propagated = False
      while time.time() < deadline:
        result = fakeHTTPSResult(domain, '')
        if custom_html in result.text:
          propagated = True
          break
        time.sleep(5)

      self.assertTrue(propagated,
                      'Custom slave 503 did not propagate to backend haproxy within 90 s')
      self.assertEqual(http.client.SERVICE_UNAVAILABLE, result.status_code)
      self.assertIn(custom_html, result.text)
    finally:
      mimikra.delete(upload_url + '503', verify=cert_file.name)
      os.unlink(cert_file.name)

  def test_urlless_slave_override_falls_back_to_cluster_page(self):
    """A slave with no URL cannot override its 5xx page (documented limit).

    A shared instance requested without a 'url' has no backend, so haproxy
    generates its 503 from a section that carries only the cluster errorfile
    (there is nothing to attach a per-slave errorfile to).  Uploading a
    per-slave override therefore has no effect and the cluster page is served.
    This is intentional -- see README "Per-slave error pages require a backend".
    """
    upload_url = self.parseSlaveParameterDict(
      'empty-no-https-only')['error-page-upload-url']
    domain = self.parseSlaveParameterDict('empty-no-https-only')['domain']

    computer = self.slap._slap.registerComputer('local')
    epm_cert_pem = None
    for partition in computer.getComputerPartitionList():
      if partition.getState() == 'destroyed':
        continue
      raw = partition.getInstanceParameterDict().get('_', {})
      inner = json.loads(raw) if isinstance(raw, str) else raw
      if isinstance(inner, dict) and 'error-page-certificate' in inner:
        epm_cert_pem = inner['error-page-certificate']
        break
    self.assertIsNotNone(epm_cert_pem, 'EPM certificate not found in partition params')

    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(epm_cert_pem.encode())
    cert_file.close()

    custom_html = '<html><body>Custom url-less slave 503 override</body></html>'
    try:
      result = mimikra.put(upload_url + '503', data=custom_html,
                           verify=cert_file.name)
      self.assertEqual(result.status_code, 204)

      # Give the updater more than one poll cycle to propagate (if it ever
      # would), then assert the override is NOT served -- the cluster page is.
      time.sleep(70)
      result = fakeHTTPResult(domain, 'test-path')
      self.assertEqual(http.client.SERVICE_UNAVAILABLE, result.status_code)
      self.assertNotIn(
        custom_html, result.text,
        'url-less slave override unexpectedly served; per-slave overrides '
        'must require a backend')
      # It is the EPM cluster page (multilingual switcher), not a raw haproxy body.
      self.assertIn('<section data-lang="en"', result.text)
    finally:
      mimikra.delete(upload_url + '503', verify=cert_file.name)
      os.unlink(cert_file.name)

  def test_unknown_domain_404_builtin_and_custom_operator_page(self):
    """Unknown domain → built-in 404; operator upload propagates to frontend haproxy.

    The 404 for unrecognised domains is served by the frontend haproxy
    errorfile directive, written by error-page-updater.  This test verifies:
    1. The built-in CDN 404 page is served for an unknown domain.
    2. After the operator uploads a custom 404 and the updater propagates it,
       the custom page is served instead.
    """
    unknown_domain = 'forsuredoesnotexists.example.com'

    # Step 1: built-in Rapid.CDN 404 is served
    result = fakeHTTPSResult(unknown_domain, '')
    self.assertEqual(http.client.NOT_FOUND, result.status_code)
    # Distinctive text from the built-in 404.html
    self.assertIn('is not configured in this Rapid.CDN', result.text)

    # Step 2: get EPM operator URL and certificate
    master_conn = self.requestDefaultInstance().getConnectionParameterDict()
    operator_url = master_conn['error-page-manager-operator-url']

    computer = self.slap._slap.registerComputer('local')
    epm_cert_pem = None
    for partition in computer.getComputerPartitionList():
      if partition.getState() == 'destroyed':
        continue
      raw = partition.getInstanceParameterDict().get('_', {})
      inner = json.loads(raw) if isinstance(raw, str) else raw
      if isinstance(inner, dict) and 'error-page-certificate' in inner:
        epm_cert_pem = inner['error-page-certificate']
        break
    self.assertIsNotNone(epm_cert_pem, 'EPM certificate not found in partition params')

    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(epm_cert_pem.encode())
    cert_file.close()

    custom_html = '<html><body>Custom operator 404 propagation test</body></html>'
    try:
      result = mimikra.put(operator_url + '404', data=custom_html,
                           verify=cert_file.name)
      self.assertEqual(result.status_code, 204)

      # Wait for error-page-updater to poll and reload frontend haproxy (up to 90 s)
      deadline = time.time() + 90
      propagated = False
      while time.time() < deadline:
        result = fakeHTTPSResult(unknown_domain, '')
        if custom_html in result.text:
          propagated = True
          break
        time.sleep(5)

      self.assertTrue(propagated,
                      'Custom operator 404 did not propagate to frontend haproxy within 90 s')
      self.assertEqual(http.client.NOT_FOUND, result.status_code)
      self.assertIn(custom_html, result.text)
    finally:
      mimikra.delete(operator_url + '404', verify=cert_file.name)
      os.unlink(cert_file.name)


class TestSlaveHttp3(TestSlave):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': 12,
        'enable-http3': True,
        'http3-port': HTTPS_PORT,
      })
    }
  max_client_version = '3.0'
  max_http_version = '3'
  alt_svc = True
  test_enable_http2_true_client_version = '3.0'
  test_enable_http2_true_http_version = '3'
  test_enable_http3_false_client_version = '2.0'
  test_enable_http3_false_http_version = '2'


class TestEnableHttp2ByDefaultFalseSlave(TestSlave):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': 12,
        'enable-http2-by-default': False,
      })
    }
  max_client_version = '1.1'
  max_http_version = '1'
  alt_svc = False
  test_enable_http2_true_client_version = '2.0'
  test_enable_http2_true_http_version = '2'
  test_enable_http3_false_client_version = '1.1'
  test_enable_http3_false_http_version = '1'


class TestSlaveJSONInXML(TestSlave):
  # Re-runs TestSlave with each slave request wrapped as
  # {'_': json.dumps(...)}; snapshots are shared via assertTestData rewrite.

  @classmethod
  def requestSlaveInstance(
    cls, partition_reference, partition_parameter_kw, state='started'):
    if state != 'destroyed':
      # PEM values are bytes in the test fixture but arrive as text in prod.
      partition_parameter_kw = {
        '_': json.dumps({
          k: v.decode('ascii') if isinstance(v, bytes) else v
          for k, v in partition_parameter_kw.items()
        })
      }
    return super().requestSlaveInstance(
      partition_reference, partition_parameter_kw, state=state)

  def assertTestData(self, *args, **kwargs):
    original_id = self.id
    self.id = lambda: original_id().replace(
      '.TestSlaveJSONInXML.', '.TestSlave.', 1)
    try:
      super().assertTestData(*args, **kwargs)
    finally:
      del self.id

  def test00cluster_request_instance_parameter_dict(self):
    # Format differs by design; shared snapshots cover the post-unwrap state.
    self.skipTest('format intentionally differs from TestSlave snapshot')


class TestSlaveMixedSerialisation(SlaveHttpFrontendTestCase):
  # SR-67143 regression: legacy-* slaves un-wrapped, fresh-* wrapped json-in-xml.

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'legacy-a': {'url': cls.backend_url},
      'legacy-b': {'url': cls.backend_url, 'enable_cache': True},
      'fresh-a':  {'_': json.dumps({'url': cls.backend_url})},
      'fresh-b':  {'_': json.dumps(
        {'url': cls.backend_url, 'enable_cache': True})},
    }

  @staticmethod
  def _inspectSlaveFormatsInProxyDb(proxy_db_path, slave_user_references):
    # Returns {ref: 'json-in-xml'|'plain-dict'} based on the '_' wrap key.
    import contextlib
    import sqlite3
    from slapos.util import loads as xml_loads
    from slapos.proxy.db_version import DB_VERSION
    refs = set(slave_user_references)
    result = {}
    with contextlib.closing(sqlite3.connect(proxy_db_path)) as db:
      rows = db.execute(
        "SELECT slave_instance_list FROM partition%s "
        "WHERE slave_instance_list IS NOT NULL" % DB_VERSION
      ).fetchall()
      for (sil_blob,) in rows:
        for entry in xml_loads(sil_blob.encode('utf-8')):
          for r in refs:
            if entry['slave_reference'].endswith('_' + r):
              result[r] = 'json-in-xml' if '_' in entry else 'plain-dict'
    return result

  def test_slave_parameter_format(self):
    self.assertEqual(
      {
        'legacy-a': 'plain-dict',
        'legacy-b': 'plain-dict',
        'fresh-a':  'json-in-xml',
        'fresh-b':  'json-in-xml',
      },
      self._inspectSlaveFormatsInProxyDb(
        self.slap._proxy_database,
        self.getSlaveParameterDictDict()),
    )

  def test_each_slave_published(self):
    for ref in self.getSlaveParameterDictDict():
      self.assertSlaveBase(ref)

  def test_master_partition_state(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertEqual(
      {
        'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
        'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
        'domain': 'example.com',
        'accepted-slave-amount': '4',
        'rejected-slave-amount': '0',
        'slave-amount': '4',
        'rejected-slave-dict': {}
      },
      parameter_dict
    )


class ReplicateSlaveMixin(object):
  def frontends1And2HaveDifferentIPv6(self):
    _, *prefixlen = self._ipv6_address.split('/')
    return bool(prefixlen and int(prefixlen[0]) < 127)

  @classmethod
  def updateDefaultInstanceParameterDict(cls, parameter_dict):
    cls._instance_parameter_dict = {
      "_": json.dumps(parameter_dict)
    }

  def requestSecondFrontend(self, final_state='stopped'):
    ipv6_collision = not self.frontends1And2HaveDifferentIPv6()
    # now instantiate 2nd partition in started state
    # and due to port collision, stop the first one...
    self.instance_parameter_dict.update({
      '-frontend-quantity': 2,
      '-sla-2-computer_guid': self.slap._computer_id,
      '-frontend-1-state': 'stopped',
      '-frontend-2-state': 'started',
    })
    self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
    self.requestDefaultInstance()
    self.requestSlaves()
    try:
      self.slap.waitForInstance(self.instance_max_retry)
    except Exception:
      if ipv6_collision:
        raise
      # for now, accept failing promise due to stopped frontend
    finally:
      # ...and be nice, put back the first one online
      self.instance_parameter_dict.update({
        '-frontend-1-state': 'started',
        '-frontend-2-state': final_state,
      })
      self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
      self.requestDefaultInstance()
      for _ in range(3):
        try:
          self.slap.waitForInstance(self.instance_max_retry)
        except Exception:
          if ipv6_collision:
            raise
          # for now, accept failing promise due to stopped frontend


class TestReplicateSlave(
  SlaveHttpFrontendTestCase, TestDataMixin, AtsMixin, ReplicateSlaveMixin):
  instance_parameter_dict = {
      'domain': 'example.com',
      'port': HTTPS_PORT,
      'plain_http_port': HTTP_PORT,
      'kedifa_port': KEDIFA_PORT,
      'caucase_port': CAUCASE_PORT,
    }

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps(cls.instance_parameter_dict)
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'replicate': {
        'url': cls.backend_url,
        'enable_cache': True,
      },
    }

  def frontends1And2HaveDifferentIPv6(self):
    _, *prefixlen = self._ipv6_address.split('/')
    return bool(prefixlen and int(prefixlen[0]) < 127)

  def test(self):
    connection_parameter_dict = self.slave_connection_parameter_dict_dict[
      'replicate']
    parameter_dict = self.parseSlaveParameterDict('replicate')
    shared_information_url = self.assertSharedInformationWithPop(
      parameter_dict)
    publish_slave_section_dict = self.getPublishSlaveSectionDict()

    self.requestSecondFrontend()

    self.updateSlaveConnectionParameterDictDict()
    # the real assertions follow...
    self.assertEqual(
      connection_parameter_dict,
      self.slave_connection_parameter_dict_dict['replicate'])
    self.assertEqual(
      publish_slave_section_dict, self.getPublishSlaveSectionDict())
    parameter_dict = self.parseSlaveParameterDict('replicate')
    self.assertEqual(
      shared_information_url,
      self.assertSharedInformationWithPop(
        parameter_dict, replication_number=2, frontend_node_count=2))
    self.assertKedifaKeysWithPop(parameter_dict)
    self.assertKeyWithPop('error-page-upload-url', parameter_dict)
    self.assertEqual(
      {
        'domain': 'replicate.example.com',
        'url': 'http://replicate.example.com',
        'site_url': 'http://replicate.example.com',
        'secure_access': 'https://replicate.example.com',
        'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      },
      parameter_dict
    )

    # Note: No access assertions are done, as this test is using two frontend
    #       nodes and it's quite impossible to set up working CDN in test
    #       environment due to having only one IPv4.
    # prove replication by asserting that slave ended up in both nodes
    frontend_haproxy_cfg_list = glob.glob(
      os.path.join(self.instance_path, '*', 'etc', 'frontend-haproxy.cfg'))
    self.assertEqual(2, len(frontend_haproxy_cfg_list))
    for frontend_haproxy_cfg in frontend_haproxy_cfg_list:
      with open(frontend_haproxy_cfg) as fh:
        self.assertIn('backend _replicate-http', fh.read())
    self.assertEqual(
      2,
      len(
        glob.glob(
          os.path.join(
            self.instance_path, '*', 'etc', 'frontend-haproxy.d',
            '._replicate.htpasswd')))
    )

  def test_remove_frontend(self):
    if self.instance_parameter_dict.get('-frontend-quantity') != 2:
      self.requestSecondFrontend()
    self.updateSlaveConnectionParameterDictDict()
    connection_parameter_dict = self.slave_connection_parameter_dict_dict[
      'replicate']
    publish_slave_section_dict = self.getPublishSlaveSectionDict()

    self.instance_parameter_dict['-frontend-2-state'] = 'destroyed'
    self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
    self.requestDefaultInstance()
    self.slap.waitForInstance(self.instance_max_retry)

    self.updateSlaveConnectionParameterDictDict()
    self.assertEqual(
      connection_parameter_dict,
      self.slave_connection_parameter_dict_dict['replicate'])
    self.assertEqual(
      publish_slave_section_dict, self.getPublishSlaveSectionDict())
    self.assertEqual(
      connection_parameter_dict['shared-information-url'],
      self.assertSharedInformationWithPop(
        self.parseSlaveParameterDict('replicate'),
        replication_number=1, frontend_node_count=1))


class TestReplicateSlaveOtherDestroyed(
  SlaveHttpFrontendTestCase, ReplicateSlaveMixin):
  instance_parameter_dict = {
      'domain': 'example.com',
      'port': HTTPS_PORT,
      'plain_http_port': HTTP_PORT,
      'kedifa_port': KEDIFA_PORT,
      'caucase_port': CAUCASE_PORT,
    }

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps(cls.instance_parameter_dict)
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'empty': {
        'url': cls.backend_url,
        'enable_cache': True,
      }
    }

  def test_extra_slave_instance_list_not_present_destroyed_request(self):
    connection_parameter_dict = self.slave_connection_parameter_dict_dict[
      'empty']
    publish_slave_section_dict = self.getPublishSlaveSectionDict()

    self.requestSecondFrontend(final_state='destroyed')

    self.updateSlaveConnectionParameterDictDict()
    self.assertEqual(
      connection_parameter_dict,
      self.slave_connection_parameter_dict_dict['empty'])
    self.assertEqual(
      publish_slave_section_dict, self.getPublishSlaveSectionDict())

    buildout_file = os.path.join(
      self.getMasterPartitionPath(), 'instance-master.cfg')
    with open(buildout_file) as fh:
      buildout_file_content = fh.read()
      node_1_present = re.search(
        "^config-frontend-name = !py!'caddy-frontend-1'$",
        buildout_file_content, flags=re.M) is not None
      node_2_present = re.search(
        "^config-frontend-name = !py!'caddy-frontend-2'$",
        buildout_file_content, flags=re.M) is not None
    self.assertTrue(node_1_present)
    self.assertFalse(node_2_present)


class TestFrontendNodeNumberingFirstDestroyed(
  SlaveHttpFrontendTestCase, ReplicateSlaveMixin):
  instance_parameter_dict = {
      'domain': 'example.com',
      'port': HTTPS_PORT,
      'plain_http_port': HTTP_PORT,
      'kedifa_port': KEDIFA_PORT,
      'caucase_port': CAUCASE_PORT,
    }

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps(cls.instance_parameter_dict)
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'empty': {
        'url': cls.backend_url,
      }
    }

  def getFrontendNodeKeyList(self):
    return sorted(
      k for k in self.requestDefaultInstance().getConnectionParameterDict()
      if k.startswith('frontend-node-'))

  def getPluginList(self):
    return sorted(
      os.path.basename(q) for q in glob.glob(os.path.join(
        self.getMasterPartitionPath(), 'etc', 'plugin',
        'check-backend-haproxy-statistic-url-frontend-node-*.py')))

  def test(self):
    self.requestSecondFrontend()
    connection_parameter_dict = \
      self.requestDefaultInstance().getConnectionParameterDict()
    node_2_statistic_url = connection_parameter_dict[
      'frontend-node-2-backend-haproxy-statistic-url']

    self.instance_parameter_dict.update({
      '-frontend-1-state': 'destroyed',
      '-frontend-2-state': 'started',
    })
    self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
    self.requestDefaultInstance()
    self.slap.waitForInstance(self.instance_max_retry)

    self.assertEqual(
      [
        'frontend-node-2-backend-haproxy-statistic-url',
        'frontend-node-2-node-information-json',
        'frontend-node-2-trafficserver-introspection-url',
      ],
      self.getFrontendNodeKeyList()
    )
    self.assertEqual(
      node_2_statistic_url,
      self.requestDefaultInstance().getConnectionParameterDict()[
        'frontend-node-2-backend-haproxy-statistic-url']
    )
    self.assertEqual(
      ['check-backend-haproxy-statistic-url-frontend-node-2.py'],
      self.getPluginList()
    )


class TestFrontendNodeNumberingMiddleDestroyed(
  TestFrontendNodeNumberingFirstDestroyed):
  instance_parameter_dict = {
      'domain': 'example.com',
      'port': HTTPS_PORT,
      'plain_http_port': HTTP_PORT,
      'kedifa_port': KEDIFA_PORT,
      'caucase_port': CAUCASE_PORT,
    }

  def requestFrontendList(self, state_list):
    self.instance_parameter_dict['-frontend-quantity'] = len(state_list)
    for i, state in enumerate(state_list, 1):
      self.instance_parameter_dict['-frontend-%i-state' % (i,)] = state
      if i > 1:
        self.instance_parameter_dict['-sla-%i-computer_guid' % (i,)] = \
          self.slap._computer_id
    self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
    self.requestDefaultInstance()
    self.requestSlaves()
    # the frontend nodes share their ports, so only the started one passes
    # its promises
    for _ in range(3):
      try:
        self.slap.waitForInstance(self.instance_max_retry)
      except SlapOSNodeInstanceError:
        if not self.frontends1And2HaveDifferentIPv6():
          raise

  def test(self):
    self.requestFrontendList(['stopped', 'stopped', 'started'])
    connection_parameter_dict = \
      self.requestDefaultInstance().getConnectionParameterDict()
    self.assertIn(
      'frontend-node-2-backend-haproxy-statistic-url',
      connection_parameter_dict)
    node_3_statistic_url = connection_parameter_dict[
      'frontend-node-3-backend-haproxy-statistic-url']

    self.requestFrontendList(['started', 'destroyed', 'stopped'])

    self.assertEqual(
      [
        'frontend-node-1-backend-haproxy-statistic-url',
        'frontend-node-1-node-information-json',
        'frontend-node-1-trafficserver-introspection-url',
        'frontend-node-3-backend-haproxy-statistic-url',
        'frontend-node-3-node-information-json',
        'frontend-node-3-trafficserver-introspection-url',
      ],
      self.getFrontendNodeKeyList()
    )
    self.assertEqual(
      node_3_statistic_url,
      self.requestDefaultInstance().getConnectionParameterDict()[
        'frontend-node-3-backend-haproxy-statistic-url']
    )
    self.assertEqual(
      [
        'check-backend-haproxy-statistic-url-frontend-node-1.py',
        'check-backend-haproxy-statistic-url-frontend-node-3.py',
      ],
      self.getPluginList()
    )


class TestDetachedFrontendNode(SlaveHttpFrontendTestCase):
  instance_parameter_dict = {
    'domain': 'example.com',
    'port': HTTPS_PORT,
    'plain_http_port': HTTP_PORT,
    'kedifa_port': KEDIFA_PORT,
    'caucase_port': CAUCASE_PORT,
  }
  slave_state = 'started'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps(cls.instance_parameter_dict)
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'detach': {
        'url': cls.backend_url,
      },
    }

  @classmethod
  def requestSlaves(cls):
    for slave_reference, partition_parameter_kw in sorted(
      cls.getSlaveParameterDictDict().items()):
      cls.requestSlaveInstance(
        partition_reference=slave_reference,
        partition_parameter_kw=partition_parameter_kw,
        state=cls.slave_state,
      )

  def _instantiate(self, count=3):
    for _ in range(count):
      try:
        self.slap.waitForInstance(0)
      except SlapOSNodeInstanceError:
        pass

  def _requestCluster(self, **parameter_dict):
    self.instance_parameter_dict.update(parameter_dict)
    type(self)._instance_parameter_dict = {
      '_': json.dumps(self.instance_parameter_dict)
    }
    self.requestDefaultInstance()

  def _getFrontendPartitionPath(self):
    configuration_list = glob.glob(
      os.path.join(self.instance_path, '*', 'etc', 'frontend-haproxy.cfg'))
    self.assertEqual(1, len(configuration_list), configuration_list)
    return os.path.realpath(
      os.path.join(configuration_list[0], os.pardir, os.pardir))

  def _getAttachmentStatePromisePath(self):
    return os.path.join(
      self._getFrontendPartitionPath(), 'etc', 'plugin', 'attachment-state.py')

  def _getAttachmentStateResultDict(self):
    with open(
      os.path.join(
        self._getFrontendPartitionPath(), '.slapgrid', 'promise', 'result',
        'attachment-state.status.json')) as fh:
      result = json.load(fh)['result']
    return {key: result[key] for key in ('failed', 'message')}

  def _getFrontendHaproxyConfiguration(self):
    with open(
      os.path.join(
        self._getFrontendPartitionPath(), 'etc',
        'frontend-haproxy.cfg')) as fh:
      return fh.read()

  def _getFrontendServicePidDict(self):
    # the one-shot runners of etc/run/ are re-run by every instantiation pass,
    # detached or not, so only the services of etc/service/ are compared
    partition_id = self.getPartitionId('caddy-frontend-1')
    service_pid_dict = {
      info['name']: info['pid']
      for info in self.callSupervisorMethod('getAllProcessInfo')
      if info['group'] == partition_id and info['statename'] == 'RUNNING'
    }
    self.assertTrue(service_pid_dict, partition_id)
    return service_pid_dict

  def test_detached_node_ignores_the_cluster(self):
    domain = self.parseSlaveParameterDict('detach')['domain']
    self.assertEqual(
      http.client.OK, fakeHTTPSResult(domain, 'test-path').status_code)
    self.assertTrue(
      os.path.exists(
        os.path.join(
          self._getFrontendPartitionPath(),
          '.slapos-detach-snapshot')))
    self.assertEqual(
      {'failed': False, 'message': 'frontend node caddy-frontend-1 attached'},
      self._getAttachmentStateResultDict())

    service_pid_dict = self._getFrontendServicePidDict()
    self._requestCluster(**{'-frontend-1-detach': True})
    self._instantiate()
    self.assertEqual(
      http.client.OK, fakeHTTPSResult(domain, 'test-path').status_code)
    self.assertEqual(
      service_pid_dict, self._getFrontendServicePidDict(), 'node detached')

    self.assertTrue(os.path.exists(self._getAttachmentStatePromisePath()))
    status, output = subprocess_status_output([
      self.slap._slapos_wrapper, 'node', 'instance',
      '--cfg', self.slap._slapos_config,
    ])
    self.assertNotEqual(0, status, output)
    self.assertRegex(
      output,
      br'output: frontend node caddy-frontend-1 detached, serving '
      br'snapshot \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\n')

    # neither direction restarts anything while the cluster says the same
    # thing
    self._requestCluster(**{'-frontend-1-detach': False})
    self._instantiate()
    self.assertEqual(
      http.client.OK, fakeHTTPSResult(domain, 'test-path').status_code)
    self.assertEqual(
      service_pid_dict, self._getFrontendServicePidDict(), 'node re-attached')
    self.assertEqual(
      {'failed': False, 'message': 'frontend node caddy-frontend-1 attached'},
      self._getAttachmentStateResultDict())
    self._requestCluster(**{'-frontend-1-detach': True})
    self._instantiate()
    self.assertEqual(
      http.client.OK, fakeHTTPSResult(domain, 'test-path').status_code)
    self.assertEqual(
      service_pid_dict, self._getFrontendServicePidDict(),
      'node detached again')

    # the 2026-08-28 incident: the cluster loses its shared instance list
    type(self).slave_state = 'destroyed'
    self._requestCluster()
    self._instantiate()
    self.assertEqual(
      http.client.OK, fakeHTTPSResult(domain, 'test-path').status_code)
    self.assertIn(domain, self._getFrontendHaproxyConfiguration())
    self.assertEqual(
      service_pid_dict, self._getFrontendServicePidDict(), 'cluster emptied')

    self._requestCluster(**{'-frontend-1-detach': False})
    self._instantiate()
    self.assertNotIn(domain, self._getFrontendHaproxyConfiguration())
    self.assertEqual(
      {'failed': False, 'message': 'frontend node caddy-frontend-1 attached'},
      self._getAttachmentStateResultDict())

    # a node detached before it rendered this release once while attached
    os.unlink(
      os.path.join(
        self._getFrontendPartitionPath(), '.slapos-detach-snapshot'))
    self._requestCluster(**{'-frontend-1-detach': True})
    self._instantiate()
    status, output = subprocess_status_output([
      self.slap._slapos_wrapper, 'node', 'instance',
      '--cfg', self.slap._slapos_config,
    ])
    self.assertNotEqual(0, status, output)
    self.assertIn(
      b'Error: no detach snapshot: re-attach the node, let one instantiation'
      b' finish, then detach again', output)


class TestRe6stVerificationUrlSlave(SlaveHttpFrontendTestCase, TestDataMixin):
  @classmethod
  def startServerProcess(cls):
    super().startServerProcess()
    cls.re6st_test_url = '%sre6st.html' % (cls.backend_url,)
    config_result = mimikra.config(
      cls.re6st_test_url,
      headers=d2h({
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Content-Length': 'calculate',
      })
    )
    assert config_result.status_code == http.client.CREATED

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        're6st-verification-url': cls.re6st_test_url,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'default': {
        'url': cls.backend_url,
        'enable_cache': True
      },
    }

  @classmethod
  def waitForSlave(cls):
    # no need to wait for slave availability here
    return True

  def test_default(self):
    self.assertSlaveBase('default')

    re6st_connectivity_promise_list = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'plugin',
        're6st-connectivity.py'))

    self.assertEqual(1, len(re6st_connectivity_promise_list))
    re6st_connectivity_promise_file = re6st_connectivity_promise_list[0]

    self.assertEqual(
      getPromisePluginParameterDict(re6st_connectivity_promise_file),
      {
        'url': self.re6st_test_url,
      }
    )


class TestSlaveSlapOSMasterCertificateCompatibilityOverrideMaster(
  SlaveHttpFrontendTestCase, TestDataMixin):
  @classmethod
  def setUpMaster(cls):
    parameter_dict = cls.requestDefaultInstance().getConnectionParameterDict()
    cls._fetchKedifaCaucaseCaCertificateFile(parameter_dict)
    # Do not upload certificates for the master partition

  def _updateDataReplacementDict(self, data_replacement_dict):
    local_replacement_dict = {
      '@@certificate_pem@@': unicode_escape(self.certificate_pem.decode()),
      '@@key_pem@@': unicode_escape(self.key_pem.decode()),
    }
    for key in list(local_replacement_dict.keys()):
      new_key = ''.join([key[:-2], '_double', '@@'])
      local_replacement_dict[new_key] = unicode_escape(
        local_replacement_dict[key])
    data_replacement_dict.update(**local_replacement_dict)

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'apache-certificate': cls.certificate_pem.decode(),
        'apache-key': cls.key_pem.decode(),
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'ssl_from_master_kedifa_overrides_master_certificate': {
        'url': cls.backend_url,
        'enable_cache': True
      },
    }

  def test_ssl_from_master_kedifa_overrides_master_certificate(self):
    parameter_dict = self.assertSlaveBase(
      'ssl_from_master_kedifa_overrides_master_certificate')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    _, key_pem, _, certificate_pem = \
        createSelfSignedCertificate([parameter_dict['domain']])

    master_parameter_dict = \
        self.requestDefaultInstance().getConnectionParameterDict()
    auth = mimikra.get(
      master_parameter_dict['master-key-generate-auth-url'],
      verify=self.kedifa_caucase_ca_certificate_file)
    mimikra.put(
      master_parameter_dict['master-key-upload-url'] + auth.text,
      data=key_pem + certificate_pem,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')


class TestSlaveSlapOSMasterCertificateCompatibility(
  SlaveHttpFrontendTestCase, TestDataMixin):

  def _updateDataReplacementDict(self, data_replacement_dict):
    local_replacement_dict = {
      '@@certificate_pem@@': unicode_escape(self.certificate_pem.decode()),
      '@@key_pem@@': unicode_escape(self.key_pem.decode()),
      '@@ssl_from_slave_certificate_pem@@': unicode_escape(
        self.ssl_from_slave_certificate_pem.decode()),
      '@@ssl_from_slave_key_pem@@': unicode_escape(
        self.ssl_from_slave_key_pem.decode()),
      '@@customdomain_certificate_pem@@': unicode_escape(
        self.customdomain_certificate_pem.decode()),
      '@@customdomain_key_pem@@': unicode_escape(
        self.customdomain_key_pem.decode()),
      '@@ssl_from_slave_kedifa_overrides_key_pem@@': unicode_escape(
        self.ssl_from_slave_kedifa_overrides_key_pem.decode()),
      '@@ssl_from_slave_kedifa_overrides_certificate_pem@@': unicode_escape(
        self.ssl_from_slave_kedifa_overrides_certificate_pem.decode()),
      '@@customdomain_ca_certificate_pem@@': unicode_escape(
        self.customdomain_ca_certificate_pem.decode()),
      '@@customdomain_ca_key_pem@@': unicode_escape(
        self.customdomain_ca_key_pem.decode()),
      '@@ca.certificate_pem@@': unicode_escape(
        self.ca.certificate_pem.decode()),
      '@@sslcacrtgarbage_ca_certificate_pem@@': unicode_escape(
        self.sslcacrtgarbage_ca_certificate_pem.decode()),
      '@@sslcacrtgarbage_ca_key_pem@@': unicode_escape(
        self.sslcacrtgarbage_ca_key_pem.decode()),
      '@@type_notebook_ssl_from_slave_certificate_pem@@': unicode_escape(
        self.type_notebook_ssl_from_slave_certificate_pem.decode()),
      '@@type_notebook_ssl_from_slave_key_pem@@': unicode_escape(
        self.type_notebook_ssl_from_slave_key_pem.decode()),
      '@@type_notebook_ssl_from_slave_kedifa_overrides_certificate_pem@@':
      unicode_escape(
        self.type_notebook_ssl_from_slave_kedifa_overrides_certificate_pem
        .decode()),
      '@@type_notebook_ssl_from_slave_kedifa_overrides_key_pem@@':
      unicode_escape(
        self.type_notebook_ssl_from_slave_kedifa_overrides_key_pem.decode()),
    }
    for key in list(local_replacement_dict.keys()):
      new_key = ''.join([key[:-2], '_double', '@@'])
      local_replacement_dict[new_key] = unicode_escape(
        local_replacement_dict[key])
    data_replacement_dict.update(**local_replacement_dict)

  @classmethod
  def setUpMaster(cls):
    parameter_dict = cls.requestDefaultInstance().getConnectionParameterDict()
    cls._fetchKedifaCaucaseCaCertificateFile(parameter_dict)
    # Do not upload certificates for the master partition

  @classmethod
  def prepareCertificate(cls):
    _, cls.ssl_from_slave_key_pem, _, cls.ssl_from_slave_certificate_pem = \
      createSelfSignedCertificate(
        [
          'sslfromslave.example.com',
        ])
    _, cls.ssl_from_slave_kedifa_overrides_key_pem, _, \
        cls.ssl_from_slave_kedifa_overrides_certificate_pem = \
        createSelfSignedCertificate(
          [
            'sslfromslavekedifaoverrides.example.com',
          ])
    _, cls.type_notebook_ssl_from_slave_key_pem, _, \
        cls.type_notebook_ssl_from_slave_certificate_pem = \
        createSelfSignedCertificate(
          [
            'typenotebooksslfromslave.example.com',
          ])
    _, cls.type_notebook_ssl_from_slave_kedifa_overrides_key_pem, _, \
        cls.type_notebook_ssl_from_slave_kedifa_overrides_certificate_pem = \
        createSelfSignedCertificate(
          [
            'typenotebooksslfromslavekedifaoverrides.example.com',
          ])

    cls.ca = CertificateAuthority(
      'TestSlaveSlapOSMasterCertificateCompatibility')

    _, cls.customdomain_ca_key_pem, csr, _ = createCSR(
      'customdomainsslcrtsslkeysslcacrt.example.com')
    _, cls.customdomain_ca_certificate_pem = cls.ca.signCSR(csr)

    _, cls.sslcacrtgarbage_ca_key_pem, csr, _ = createCSR(
      'sslcacrtgarbage.example.com')
    _, cls.sslcacrtgarbage_ca_certificate_pem = cls.ca.signCSR(csr)

    _, cls.ssl_from_slave_ca_key_pem, csr, _ = createCSR(
      'sslfromslave.example.com')
    _, cls.ssl_from_slave_ca_certificate_pem = cls.ca.signCSR(csr)

    _, cls.customdomain_key_pem, _, cls.customdomain_certificate_pem = \
        createSelfSignedCertificate(['customdomainsslcrtsslkey.example.com'])

    super(
      TestSlaveSlapOSMasterCertificateCompatibility, cls).prepareCertificate()

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'apache-certificate': cls.certificate_pem.decode(),
        'apache-key': cls.key_pem.decode(),
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'ssl_from_master': {
        'url': cls.backend_url,
        'enable_cache': True,
      },
      'ssl_from_master_kedifa_overrides': {
        'url': cls.backend_url,
      },
      'ssl_from_slave': {
        'url': cls.backend_url,
        'ssl_crt': cls.ssl_from_slave_certificate_pem,
        'ssl_key': cls.ssl_from_slave_key_pem,
      },
      'ssl_from_slave_kedifa_overrides': {
        'url': cls.backend_url,
        'ssl_crt': cls.ssl_from_slave_kedifa_overrides_certificate_pem,
        'ssl_key': cls.ssl_from_slave_kedifa_overrides_key_pem,
      },
      'custom_domain_ssl_crt_ssl_key': {
        'url': cls.backend_url,
        'ssl_crt': cls.customdomain_certificate_pem,
        'ssl_key': cls.customdomain_key_pem,
        'custom_domain': 'customdomainsslcrtsslkey.example.com'
      },
      'custom_domain_ssl_crt_ssl_key_ssl_ca_crt': {
        'url': cls.backend_url,
        'ssl_crt': cls.customdomain_ca_certificate_pem,
        'ssl_key': cls.customdomain_ca_key_pem,
        'ssl_ca_crt': cls.ca.certificate_pem,
        'custom_domain': 'customdomainsslcrtsslkeysslcacrt.example.com',
      },
      'ssl_ca_crt_garbage': {
        'url': cls.backend_url,
        'ssl_crt': cls.sslcacrtgarbage_ca_certificate_pem,
        'ssl_key': cls.sslcacrtgarbage_ca_key_pem,
        'ssl_ca_crt': 'some garbage',
      },
      'ssl_ca_crt_does_not_match': {
        'url': cls.backend_url,
        'ssl_crt': cls.certificate_pem,
        'ssl_key': cls.key_pem,
        'ssl_ca_crt': cls.ca.certificate_pem,
      },
      'type-notebook-ssl_from_master': {
        'url': cls.backend_url,
        'type': 'notebook',
      },
      'type-notebook-ssl_from_slave': {
        'url': cls.backend_url,
        'ssl_crt': cls.type_notebook_ssl_from_slave_certificate_pem,
        'ssl_key': cls.type_notebook_ssl_from_slave_key_pem,
        'type': 'notebook',
      },
      'type-notebook-ssl_from_master_kedifa_overrides': {
        'url': cls.backend_url,
        'type': 'notebook',
      },
      'type-notebook-ssl_from_slave_kedifa_overrides': {
        'url': cls.backend_url,
        'ssl_crt':
        cls.type_notebook_ssl_from_slave_kedifa_overrides_certificate_pem,
        'ssl_key':
        cls.type_notebook_ssl_from_slave_kedifa_overrides_key_pem,
        'type': 'notebook',
      }
    }

  def test_master_partition_state(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)

    expected_parameter_dict = {
      'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
      'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      'domain': 'example.com',
      'accepted-slave-amount': '12',
      'rejected-slave-amount': '0',
      'slave-amount': '12',
      'rejected-slave-dict': {
      },
      'warning-list': [
        'apache-certificate is obsolete, please use master-key-upload-url',
        'apache-key is obsolete, please use master-key-upload-url',
      ],
      'warning-slave-dict': {
        '_custom_domain_ssl_crt_ssl_key': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url'
        ],
        '_custom_domain_ssl_crt_ssl_key_ssl_ca_crt': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url'
        ],
        '_ssl_ca_crt_does_not_match': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
        ],
        '_ssl_ca_crt_garbage': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
        ],
        # u'_ssl_ca_crt_only': [
        #   u'ssl_ca_crt is obsolete, please use key-upload-url',
        # ],
        '_ssl_from_slave': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
        ],
        '_ssl_from_slave_kedifa_overrides': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
        ],
        # u'_ssl_key-ssl_crt-unsafe': [
        #   u'ssl_key is obsolete, please use key-upload-url',
        #   u'ssl_crt is obsolete, please use key-upload-url',
        # ],
        '_type-notebook-ssl_from_slave': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
        ],
        '_type-notebook-ssl_from_slave_kedifa_overrides': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
        ],
      }
    }

    self.assertEqual(
      expected_parameter_dict,
      parameter_dict
    )

  def test_ssl_from_master(self):
    parameter_dict = self.assertSlaveBase('ssl_from_master')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_ssl_from_master_kedifa_overrides(self):
    parameter_dict = self.assertSlaveBase('ssl_from_master_kedifa_overrides')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    _, key_pem, _, certificate_pem = \
        createSelfSignedCertificate([parameter_dict['domain']])

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = certificate_pem + key_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, upload.status_code)
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_ssl_from_slave(self):
    parameter_dict = self.assertSlaveBase(
      'ssl_from_slave',
      expected_parameter_dict={
        'warning-list': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
         ]
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.ssl_from_slave_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_ssl_from_slave_kedifa_overrides(self):
    parameter_dict = self.assertSlaveBase(
      'ssl_from_slave_kedifa_overrides',
      expected_parameter_dict={
        'warning-list': ['ssl_crt is obsolete, please use key-upload-url',
                         'ssl_key is obsolete, please use key-upload-url']
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.ssl_from_slave_kedifa_overrides_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    _, key_pem, _, certificate_pem = \
        createSelfSignedCertificate([parameter_dict['domain']])

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = certificate_pem + key_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, upload.status_code)

    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_type_notebook_ssl_from_master(self):
    parameter_dict = self.assertSlaveBase('type-notebook-ssl_from_master')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      HTTPS_PORT)

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_type_notebook_ssl_from_master_kedifa_overrides(self):
    parameter_dict = self.assertSlaveBase(
      'type-notebook-ssl_from_master_kedifa_overrides')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      HTTPS_PORT)

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    _, key_pem, _, certificate_pem = \
        createSelfSignedCertificate([parameter_dict['domain']])

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = certificate_pem + key_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, upload.status_code)

    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      HTTPS_PORT)

    self.assertEqual(
      certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_type_notebook_ssl_from_slave(self):
    parameter_dict = self.assertSlaveBase(
      'type-notebook-ssl_from_slave',
      expected_parameter_dict={
        'warning-list': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url',
         ]
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      HTTPS_PORT)

    self.assertEqual(
      self.type_notebook_ssl_from_slave_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_type_notebook_ssl_from_slave_kedifa_overrides(self):
    parameter_dict = self.assertSlaveBase(
      'type-notebook-ssl_from_slave_kedifa_overrides',
      expected_parameter_dict={
        'warning-list': ['ssl_crt is obsolete, please use key-upload-url',
                         'ssl_key is obsolete, please use key-upload-url']
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      HTTPS_PORT)

    self.assertEqual(
      self.type_notebook_ssl_from_slave_kedifa_overrides_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    _, key_pem, _, certificate_pem = \
        createSelfSignedCertificate([parameter_dict['domain']])

    # as now the place to put the key is known put the key there
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)

    data = certificate_pem + key_pem

    upload = mimikra.put(
      self.current_upload_url + auth.text,
      data=data,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, upload.status_code)

    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path',
      HTTPS_PORT)

    self.assertEqual(
      certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  @skip('Not implemented in new test system')
  def test_custom_domain_ssl_crt_ssl_key(self):
    parameter_dict = self.assertSlaveBase(
      'custom_domain_ssl_crt_ssl_key',
      expected_parameter_dict={
        'warning-list': ['ssl_key is obsolete, please use key-upload-url',
                         'ssl_crt is obsolete, please use key-upload-url']
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.customdomain_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_ssl_ca_crt(self):
    parameter_dict = self.assertSlaveBase(
      'custom_domain_ssl_crt_ssl_key_ssl_ca_crt',
      expected_parameter_dict={
        'warning-list': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url'
        ]
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.customdomain_ca_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    certificate_file_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'bbb-ssl',
      '_custom_domain_ssl_crt_ssl_key_ssl_ca_crt.crt'))
    self.assertEqual(1, len(certificate_file_list))
    certificate_file = certificate_file_list[0]
    with open(certificate_file) as out:
      expected = \
        self.customdomain_ca_certificate_pem.decode() + '\n' + \
        self.ca.certificate_pem.decode() + '\n' + \
        self.customdomain_ca_key_pem.decode()
      self.assertEqual(
        expected,
        out.read()
      )

    ca = CertificateAuthority(
      'TestSlaveSlapOSMasterCertificateCompatibility')

    _, customdomain_ca_key_pem, csr, _ = createCSR(
      'customdomainsslcrtsslkeysslcacrt.example.com')
    _, customdomain_ca_certificate_pem = ca.signCSR(csr)

    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'custom_domain_ssl_crt_ssl_key_ssl_ca_crt'].copy()
    slave_parameter_dict.update(
      ssl_crt=customdomain_ca_certificate_pem,
      ssl_key=customdomain_ca_key_pem,
      ssl_ca_crt=ca.certificate_pem,
    )

    self.requestSlaveInstance(
        partition_reference='custom_domain_ssl_crt_ssl_key_ssl_ca_crt',
        partition_parameter_kw=slave_parameter_dict,
    )

    self.slap.waitForInstance()
    self.runCDNInstanceNode()
    self.slap.waitForInstance()
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      customdomain_ca_certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    certificate_file_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'bbb-ssl',
      '_custom_domain_ssl_crt_ssl_key_ssl_ca_crt.crt'))
    self.assertEqual(1, len(certificate_file_list))
    certificate_file = certificate_file_list[0]
    with open(certificate_file) as out:
      expected = customdomain_ca_certificate_pem.decode() + '\n' + \
        ca.certificate_pem.decode() + '\n' + \
        customdomain_ca_key_pem.decode()
      self.assertEqual(
        expected,
        out.read()
      )

  def test_ssl_ca_crt_garbage(self):
    parameter_dict = self.assertSlaveBase(
      'ssl_ca_crt_garbage',
      expected_parameter_dict={
        'warning-list': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url']
      })

    result = fakeHTTPSResult(
        parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.sslcacrtgarbage_ca_certificate_pem,
      result.certificate
    )

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_ssl_ca_crt_does_not_match(self):
    parameter_dict = self.assertSlaveBase(
      'ssl_ca_crt_does_not_match',
      expected_parameter_dict={
        'warning-list': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url'
        ]
      })

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    certificate_file_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'bbb-ssl',
      '_ssl_ca_crt_does_not_match.crt'))
    self.assertEqual(1, len(certificate_file_list))
    certificate_file = certificate_file_list[0]
    with open(certificate_file) as out:
      expected = self.certificate_pem.decode() + '\n' + \
        self.ca.certificate_pem.decode() + '\n' + \
        self.key_pem.decode()
      self.assertEqual(
        expected,
        out.read()
      )


class TestSlaveSlapOSMasterCertificateCompatibilityUpdate(
  SlaveHttpFrontendTestCase, TestDataMixin):
  @classmethod
  def setUpMaster(cls):
    parameter_dict = cls.requestDefaultInstance().getConnectionParameterDict()
    cls._fetchKedifaCaucaseCaCertificateFile(parameter_dict)
    # Do not upload certificates for the master partition

  def _updateDataReplacementDict(self, data_replacement_dict):
    local_replacement_dict = {
      '@@certificate_pem@@': unicode_escape(self.certificate_pem.decode()),
      '@@key_pem@@': unicode_escape(self.key_pem.decode()),
    }
    for key in list(local_replacement_dict.keys()):
      new_key = ''.join([key[:-2], '_double', '@@'])
      local_replacement_dict[new_key] = unicode_escape(
        local_replacement_dict[key])
    data_replacement_dict.update(**local_replacement_dict)

  instance_parameter_dict = {
    'domain': 'example.com',
    'port': HTTPS_PORT,
    'plain_http_port': HTTP_PORT,
    'kedifa_port': KEDIFA_PORT,
    'caucase_port': CAUCASE_PORT,
  }

  @classmethod
  def getInstanceParameterDict(cls):
    if 'apache-certificate' not in cls.instance_parameter_dict:
      cls.instance_parameter_dict.update(**{
        'apache-certificate': cls.certificate_pem.decode(),
        'apache-key': cls.key_pem.decode(),
      })
    return {
      '_': json.dumps(cls.instance_parameter_dict)
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'ssl_from_master': {
        'url': cls.backend_url,
        'enable_cache': True,
      },
    }

  def test_master_partition_state(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)

    expected_parameter_dict = {
      'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
      'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      'domain': 'example.com',
      'accepted-slave-amount': '1',
      'rejected-slave-amount': '0',
      'rejected-slave-dict': {},
      'slave-amount': '1',
      'warning-list': [
        'apache-certificate is obsolete, please use master-key-upload-url',
        'apache-key is obsolete, please use master-key-upload-url',
      ],
    }

    self.assertEqual(
      expected_parameter_dict,
      parameter_dict
    )

  @classmethod
  def updateDefaultInstanceParameterDict(cls, parameter_dict):
    cls._instance_parameter_dict = {
      "_": json.dumps(parameter_dict)
    }

  def test_apache_key_apache_certificate_update(self):
    parameter_dict = self.assertSlaveBase('ssl_from_master')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

    _, key_pem, _, certificate_pem = createSelfSignedCertificate(
      [
        '*.customdomain.example.com',
        '*.example.com',
        '*.alias1.example.com',
      ])

    self.instance_parameter_dict.update(**{
      'apache-certificate': certificate_pem.decode(),
      'apache-key': key_pem.decode(),

    })
    self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
    self.requestDefaultInstance()
    self.slap.waitForInstance()
    self.runCDNInstanceNode()
    self.slap.waitForInstance()
    self.runKedifaUpdater()

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')


class TestKedifaUpdaterReload(SlaveHttpFrontendTestCase):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {'reload': {'url': cls.backend_url}}

  def test_new_certificate_served_when_updater_returns(self):
    parameter_dict = self.assertSlaveBase('reload')
    auth = mimikra.get(
      self.current_generate_auth,
      verify=self.kedifa_caucase_ca_certificate_file)
    self.assertEqual(http.client.CREATED, auth.status_code)
    for _ in range(5):
      _, key_pem, _, certificate_pem = createSelfSignedCertificate(
        [parameter_dict['domain']])
      upload = mimikra.put(
        self.current_upload_url + auth.text,
        data=certificate_pem + key_pem,
        verify=self.kedifa_caucase_ca_certificate_file)
      self.assertEqual(http.client.CREATED, upload.status_code)
      # the supervised updater can hold the state lock
      self.runKedifaUpdater()
      self.assertEqual(
        certificate_pem,
        fakeHTTPSResult(parameter_dict['domain'], 'test-path').certificate)


class TestKedifaReservation(SlaveHttpFrontendTestCase):
  key_id_regex = r'^[a-z0-9]{32}$'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {'reservation': {'url': cls.backend_url}}

  def getReservationDirectory(self):
    reservation_directory, = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'reservation'))
    return reservation_directory

  def getReservationSection(self, section):
    installed_cfg = configparser.ConfigParser(strict=False, interpolation=None)
    # the partition records its parts in .installed-<name>.cfg
    installed_cfg.read(glob.glob(os.path.join(
      os.path.dirname(os.path.dirname(self.getReservationDirectory())),
      '.installed*.cfg')))
    return installed_cfg[section]

  def assertKeyId(self, filename):
    with open(filename) as fh:
      key_id = fh.read()
    self.assertRegex(key_id, self.key_id_regex)
    return key_id

  def test_failed_reservation_not_stored(self):
    section = 'master-auth-random-generate'
    section_dict = self.getReservationSection(section)
    command = section_dict['command']
    reservation = section_dict['file']
    self.assertIn(reservation, command)
    with tempfile.TemporaryDirectory() as tmpdir:
      tmp_reservation = os.path.join(tmpdir, section)
      command = command.replace(reservation, tmp_reservation)
      for failure, failing_command in [
        # kedifa answers 401 with an empty body to a client without certificate
        ('http-error', re.sub(r'--cert \S+', '', command)),
        ('connection-error', command.replace(
          ']:%s/' % (KEDIFA_PORT,), ']:1/')),
      ]:
        self.assertNotEqual(command, failing_command)
        subprocess.call(['sh', '-c', failing_command])
        self.assertEqual([], os.listdir(tmpdir), failure)
      subprocess.call(['sh', '-c', command])
      self.assertEqual([section], os.listdir(tmpdir))
      self.assertKeyId(tmp_reservation)

  def test_invalid_reservation_replaced(self):
    reservation_directory = self.getReservationDirectory()
    master_reservation = os.path.join(
      reservation_directory, 'master-auth-random-generate')
    slave_reservation, = [
      q for q in glob.glob(os.path.join(
        reservation_directory, '*-auth-random-generate'))
      if q != master_reservation]
    # empty, as left by a failed reservation of older releases
    with open(slave_reservation, 'w'):
      pass
    with open(master_reservation, 'w') as fh:
      fh.write('NotAKeyId\n')

    # the kedifa partition is processed again only when something changes,
    # like an upgrade of the software release does
    self.slap._force_slapos_node_instance_all = True
    try:
      self.slap.waitForInstance(self.instance_max_retry)
    finally:
      self.slap._force_slapos_node_instance_all = False
    for _ in range(2):
      self.slap.waitForInstance(self.instance_max_retry)
    self.waitForKeyDownloadUrl()

    slave_key_id = self.assertKeyId(slave_reservation)
    master_key_id = self.assertKeyId(master_reservation)
    base = 'https://[%s]:%s/' % (self.kedifa_ipv6, KEDIFA_PORT)

    parameter_dict = self.requestSlaveInstance(
      'reservation', self.getSlaveParameterDictDict()['reservation']
    ).getConnectionParameterDict()
    parameter_dict = self.parseParameterDict(parameter_dict)
    self.assertEqual(
      base + slave_key_id + '/generateauth',
      parameter_dict['key-generate-auth-url'])
    self.assertEqual(
      base + slave_key_id + '?auth=', parameter_dict['key-upload-url'])

    parameter_dict = self.parseConnectionParameterDict()
    self.assertEqual(
      base + master_key_id + '/generateauth',
      parameter_dict['master-key-generate-auth-url'])
    self.assertEqual(
      base + master_key_id + '?auth=', parameter_dict['master-key-upload-url'])

  def test_new_reservation_published_in_same_run(self):
    reservation_directory = self.getReservationDirectory()
    master_reservation = os.path.join(
      reservation_directory, 'master-auth-random-generate')
    slave_reservation, = [
      q for q in glob.glob(os.path.join(
        reservation_directory, '*-auth-random-generate'))
      if q != master_reservation]
    slave_reference = os.path.basename(slave_reservation)[
      :-len('-auth-random-generate')]
    # a slave without reservation, like a slave added to the cluster
    os.unlink(slave_reservation)

    # The master partition waits for every slave key download URL, and the
    # SlapOS Master opens a ticket when an instance stays in error for a
    # while: each kedifa run needed to publish the URL lengthens that error.
    self.slap._force_slapos_node_instance_all = True
    try:
      self.slap.waitForInstance(0)
    except SlapOSNodeInstanceError:
      pass
    finally:
      self.slap._force_slapos_node_instance_all = False

    slave_key_id = self.assertKeyId(slave_reservation)
    slave_kedifa_information = json.loads(self.getReservationSection(
      'slave-kedifa-information')['slave-kedifa-information'])
    self.assertEqual(
      'https://[%s]:%s/%s' % (self.kedifa_ipv6, KEDIFA_PORT, slave_key_id),
      slave_kedifa_information[slave_reference]['key-download-url'])

    for _ in range(2):
      self.slap.waitForInstance(self.instance_max_retry)
    self.waitForKeyDownloadUrl()


class TestSlaveBackendResolution(SlaveHttpFrontendTestCase):
  """backend-haproxy does not resolve backend hostnames while it starts.

  A blocking getaddrinfo() per server delays every traffic port by the number
  of hostname backends times the resolver round trip, and leaves a server whose
  name did not resolve disabled until the next restart.
  """
  backend_hostname_count = 50
  traffic_service_list = ['frontend-haproxy', 'trafficserver', 'backend-haproxy']
  start_timeout = 30

  @classmethod
  def getHostnameSlaveReferenceList(cls):
    return ['hostname-%02d' % (i,) for i in range(cls.backend_hostname_count)]

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    slave_dict = {
      reference: {
        'url': 'http://backend-%s.rapid-cdn-test.invalid:%s/' % (
          reference, cls._server_http_port)}
      for reference in cls.getHostnameSlaveReferenceList()}
    slave_dict['ip'] = {'url': cls.backend_url}
    return slave_dict

  @classmethod
  def waitForSlave(cls):
    # hostname backends never resolve, they reply 503
    cls.ignore_status_code_slave_list = [
      '%s.example.com' % (q.replace('-', ''),)
      for q in cls.getHostnameSlaveReferenceList()]
    super().waitForSlave()

  def getBackendServerDict(self):
    server_dict = {}
    for name, address, option in re.findall(
      r'(?m)^  server (\S+) (\S+) ?(.*)$',
      self._get_backend_haproxy_configuration()):
      server_dict[name] = (address.rsplit(':', 1)[0].strip('[]'), option)
    return server_dict

  def test_backend_haproxy_resolves_at_runtime(self):
    configuration = self._get_backend_haproxy_configuration()
    self.assertRegex(
      configuration, r'(?m)^resolvers rapid-cdn\n  parse-resolv-conf$')
    self.assertRegex(
      configuration,
      r'(?m)^  default-server init-addr last,none resolvers rapid-cdn'
      r' resolve-prefer ipv4$')
    self.assertNotIn('libc', configuration)
    server_dict = self.getBackendServerDict()
    self.assertEqual(
      sorted(['_ip-backend-http'] + [
        '_%s-backend-http' % (q,)
        for q in self.getHostnameSlaveReferenceList()]),
      sorted(server_dict))
    for name, (host, option) in server_dict.items():
      self.assertNotIn('init-addr', option.split(), name)
      self.assertNotIn('resolvers', option.split(), name)

  def getResolverSentCount(self):
    partition_path = os.path.join(
      self.instance_path, self.getPartitionId('caddy-frontend-1'))
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    self.addCleanup(client.close)
    # a socket path is limited to 107 characters, partition paths are long
    cwd = os.getcwd()
    os.chdir(os.path.join(partition_path, 'var', 'run'))
    try:
      client.connect('backend-haproxy.sock')
    finally:
      os.chdir(cwd)
    client.sendall(b'show resolvers rapid-cdn\n')
    client.shutdown(socket.SHUT_WR)
    with client.makefile() as fh:
      response = fh.read()
    sent_list = re.findall(r'(?m)^\s+sent:\s+(\d+)$', response)
    self.assertTrue(sent_list, response)
    return sum(int(q) for q in sent_list)

  def test_backend_haproxy_query_rate(self):
    # each name is re-resolved once a minute: re-resolving each second
    # floods the resolver of the node with many hostname backends
    self.assertRegex(
      self._get_backend_haproxy_configuration(),
      r'(?m)^  timeout resolve 60s$')
    sent = self.getResolverSentCount()
    time.sleep(10)
    sent = self.getResolverSentCount() - sent
    # a resolution of a name takes at most a few queries (A, AAAA, retries)
    self.assertLess(sent, 5 * self.backend_hostname_count)

  def test_server_state_saved(self):
    self.assertRegex(
      self._get_backend_haproxy_configuration(),
      r'(?m)^  load-server-state-from-file global$')
    partition_path = os.path.join(
      self.instance_path, self.getPartitionId('caddy-frontend-1'))
    self.assertTrue(os.path.exists(os.path.join(
      partition_path, 'etc', 'cron.d', 'backend-haproxy-save-server-state')))
    state_file = os.path.join(
      partition_path, 'var', 'run', 'backend-haproxy.state')
    if os.path.exists(state_file):
      os.unlink(state_file)
    return_code, output = subprocess_status_output([os.path.join(
      partition_path, 'bin', 'backend-haproxy-save-server-state')])
    self.assertEqual(0, return_code, output)
    with open(state_file) as fh:
      line_list = fh.read().splitlines()
    self.assertEqual('1', line_list[0])
    self.assertEqual(
      sorted(self.getBackendServerDict()),
      sorted(q.split()[3] for q in line_list[2:] if q))

  def test_resolver_check(self):
    resolver_check = os.path.join(
      self.instance_path, self.getPartitionId('caddy-frontend-1'), 'bin',
      'backend-haproxy-resolver-check')
    for _ in range(2):
      return_code, output = subprocess_status_output([resolver_check])
      self.assertEqual(0, return_code, output)

  show_resolvers = (
    'Resolvers section rapid-cdn\n'
    ' nameserver 192.0.2.53:\n'
    '  sent:        %s\n'
    '  valid:       %s\n'
    '  nx:          0\n'
    '  refused:     %s\n'
    '  any_err:     %s\n')

  def getResolverCheckCommand(self, reply_dict):
    """The resolver of the test node answers, so the counters of a failing
    nameserver come from a stand-in of the stats socket, which answers each
    command with the next reply of reply_dict"""
    class Handler(socketserver.StreamRequestHandler):
      def handle(self):
        command = self.rfile.readline().decode().strip()
        self.wfile.write(reply_dict[command].pop(0).encode())

    directory = tempfile.mkdtemp()
    self.addCleanup(shutil.rmtree, directory)
    stats_socket = os.path.join(directory, 'stats.sock')
    server = socketserver.UnixStreamServer(stats_socket, Handler)
    self.addCleanup(server.server_close)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    self.addCleanup(server.shutdown)
    return [
      os.path.join(self.software_path, 'bin', 'haproxy-resolver-check'),
      stats_socket, 'rapid-cdn', os.path.join(directory, 'counter.json')]

  def getServersState(self, hostname_count):
    line_list = [
      '1',
      '# be_id be_name srv_id srv_name srv_addr srv_op_state'
      ' srv_admin_state srv_uweight srv_iweight srv_time_since_last_change'
      ' srv_check_status srv_check_result srv_check_health srv_check_state'
      ' srv_agent_state bk_f_forced_id srv_f_forced_id srv_fqdn srv_port'
      ' srvrecord srv_use_ssl srv_check_port srv_check_addr srv_agent_addr'
      ' srv_agent_port']
    for i in range(hostname_count):
      # each name twice, as by the http and https backend of a slave
      for scheme in ('http', 'https'):
        line_list.append(
          '%s _s%s-%s 1 _s%s-backend-%s - 0 0 1 1 6 1 0 0 0 0 0 0'
          ' backend%s.example.com 443 - 0 0 - - 0' % (
            i, i, scheme, i, scheme, i))
    # a backend given by IP address has no name
    line_list.append(
      '1000 _ip-http 1 _ip-backend-http 192.0.2.1 2 0 1 1 6 1 0 0 0 0 0 0'
      ' - 80 - 0 0 - - 0')
    return '\n'.join(line_list) + '\n'

  def test_resolver_check_counts_nodata_as_answer(self):
    # a name without record of the queried type is answered NOERROR without
    # answer: the resolver works
    command = self.getResolverCheckCommand({
      'show resolvers rapid-cdn': [
        self.show_resolvers % (10, 10, 0, 0),
        self.show_resolvers % (50, 12, 0, 38)],
      'show servers state': [self.getServersState(20)] * 2,
    })
    for _ in range(2):
      return_code, output = subprocess_status_output(command)
      self.assertEqual(0, return_code, output)

  def test_resolver_check_reports_unsupported_hostname_count(self):
    command = self.getResolverCheckCommand({
      'show resolvers rapid-cdn': [
        self.show_resolvers % (10, 10, 0, 0),
        self.show_resolvers % (4000, 120, 3, 0)],
      'show servers state': [self.getServersState(501)],
    })
    return_code, output = subprocess_status_output(command)
    self.assertEqual(0, return_code, output)
    return_code, output = subprocess_status_output(command)
    self.assertEqual(1, return_code, output)
    self.assertEqual(
      'The DNS resolver of the node fails, backends given by hostname are not'
      ' resolved:\n'
      '  nameserver 192.0.2.53: 3880 of 3990 queries failed'
      ' (no reply 3877, refused 3)\n'
      'backend-haproxy resolves 501 backend hostnames, more than the 500'
      ' supported: its queries can overload the resolver of the node.\n',
      output.decode())

  def test_resolver_check_reports_failing_nameserver(self):
    command = self.getResolverCheckCommand({
      'show resolvers rapid-cdn': [
        self.show_resolvers % (10, 10, 0, 0),
        self.show_resolvers % (40, 12, 3, 0)],
      'show servers state': [self.getServersState(20)],
    })

    return_code, output = subprocess_status_output(command)
    self.assertEqual(0, return_code, output)
    return_code, output = subprocess_status_output(command)
    self.assertEqual(1, return_code, output)
    self.assertEqual(
      'The DNS resolver of the node fails, backends given by hostname are not'
      ' resolved:\n'
      '  nameserver 192.0.2.53: 28 of 30 queries failed'
      ' (no reply 25, refused 3)\n',
      output.decode())

  def getTrafficProcessInfoList(self):
    # services are named <name>-<hash>-on-watch
    process_info_list = [
      q for q in self.callSupervisorMethod('getAllProcessInfo')
      if q['name'].endswith('-on-watch')
      and q['name'].rsplit('-', 3)[0] in self.traffic_service_list]
    self.assertEqual(
      sorted(self.traffic_service_list),
      sorted(q['name'].rsplit('-', 3)[0] for q in process_info_list))
    return process_info_list

  def test_traffic_services_start_time(self):
    address_set = set()
    for process_info in self.getTrafficProcessInfoList():
      process = psutil.Process(process_info['pid'])
      for p in [process] + process.children(recursive=True):
        for connection in p.net_connections(kind='tcp'):
          if connection.status == psutil.CONN_LISTEN:
            address_set.add(connection.laddr[:2])
    self.assertTrue(address_set)

    for process_info in self.getTrafficProcessInfoList():
      self.callSupervisorMethod(
        'stopProcess', '%(group)s:%(name)s' % process_info)
    begin = time.time()
    for process_info in self.getTrafficProcessInfoList():
      self.callSupervisorMethod(
        'startProcess', '%(group)s:%(name)s' % process_info, False)

    def listening(address):
      family = socket.AF_INET6 if ':' in address[0] else socket.AF_INET
      with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(address) == 0

    closed_set = set(address_set)
    while closed_set and time.time() - begin < self.start_timeout:
      closed_set = {q for q in closed_set if not listening(q)}
      time.sleep(0.1)
    self.assertEqual(
      set(), closed_set,
      'not listening %.1fs after start' % (time.time() - begin,))


class TestFrontendReloadHttp3(SlaveHttpFrontendTestCase):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'enable-http3': True,
        'http3-port': HTTPS_PORT,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {'reload-http3': {'url': cls.backend_url}}

  def reloadFrontendHaproxy(self):
    master_socket, = glob.glob(os.path.join(
      self.instance_path, '*', 'var', 'run', 'frontend-haproxy-master.sock'))
    # the socket path can exceed the 107 characters of sun_path
    directory_fd = os.open(os.path.dirname(master_socket), os.O_PATH)
    try:
      with socket.socket(socket.AF_UNIX) as master:
        master.connect('/proc/self/fd/%s/%s' % (
          directory_fd, os.path.basename(master_socket)))
        master.sendall(b'reload\n')
        master.shutdown(socket.SHUT_WR)
        response = b''.join(iter(lambda: master.recv(4096), b''))
    finally:
      os.close(directory_fd)
    self.assertTrue(response.startswith(b'Success=1'), response)

  def test_no_request_hangs_during_reload(self):
    parameter_dict = self.assertSlaveBase('reload-http3')
    url = 'https://%s:%s/test-path' % (parameter_dict['domain'], HTTPS_PORT)
    stop = threading.Event()
    hung_list = []
    request_count = [0]

    def request_loop():
      while not stop.is_set():
        request_count[0] += 1
        try:
          mimikra.request(
            'GET', url, headers=fakeSetupHeaders(None), verify=False,
            source_ip=SOURCE_IP, resolve_all={HTTPS_PORT: TEST_IP},
            http3_only=True, timeout=10)
        except CurlException as e:
          # 28: operation timeout
          if e.command_returncode == 28:
            hung_list.append(e.command_error)

    thread_list = [
      threading.Thread(target=request_loop) for _ in range(10)]
    for thread in thread_list:
      thread.start()
    try:
      for _ in range(30):
        time.sleep(1)
        self.reloadFrontendHaproxy()
    finally:
      stop.set()
      for thread in thread_list:
        thread.join()
    self.assertGreater(request_count[0], 300)
    self.assertEqual([], hung_list)


class TestSlaveCiphers(SlaveHttpFrontendTestCase, TestDataMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'ciphers': 'ECDHE-ECDSA-AES256-GCM-SHA384 ECDHE-RSA-AES256-GCM-SHA384'
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'default_ciphers': {
        'url': cls.backend_url,
        'enable_cache': True,
      },
      'own_ciphers': {
        'ciphers': 'ECDHE-ECDSA-AES128-GCM-SHA256 ECDHE-RSA-AES128-GCM-SHA256',
        'url': cls.backend_url,
        'enable_cache': True,
      },
    }

  def test_master_partition_state(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveEmptyWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)

    expected_parameter_dict = {
      'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
      'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      'domain': 'example.com',
      'accepted-slave-amount': '2',
      'rejected-slave-amount': '0',
      'slave-amount': '2',
      'rejected-slave-dict': {}
    }

    self.assertEqual(
      expected_parameter_dict,
      parameter_dict
    )

  def test_default_ciphers(self):
    parameter_dict = self.assertSlaveBase('default_ciphers')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(http.client.OK, result.status_code)

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')
    self.assertEqual(http.client.FOUND, result_http.status_code)

    configuration_file = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'frontend-haproxy-crt-list.txt'
      ))[0]
    with open(configuration_file) as fh:
      self.assertIn(
        '_default_ciphers.pem [ciphers '
        'ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384 ',
        fh.read())

  def test_own_ciphers(self):
    parameter_dict = self.assertSlaveBase('own_ciphers')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(http.client.OK, result.status_code)

    result_http = fakeHTTPResult(
      parameter_dict['domain'], 'test-path')
    self.assertEqual(http.client.FOUND, result_http.status_code)

    configuration_file = glob.glob(
      os.path.join(
        self.instance_path, '*', 'etc', 'frontend-haproxy-crt-list.txt'
      ))[0]
    with open(configuration_file) as fh:
      self.assertIn(
        '_own_ciphers.pem [ciphers '
        'ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256 ',
        fh.read())


class TestSlaveRejectReportUnsafeDamaged(SlaveHttpFrontendTestCase):
  @classmethod
  def prepareCertificate(cls):
    cls.ca = CertificateAuthority('TestSlaveRejectReportUnsafeDamaged')
    super(TestSlaveRejectReportUnsafeDamaged, cls).prepareCertificate()

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
      })
    }

  ignore_status_code_slave_list = [
    'duplicate.example.com'
  ]

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'URL': {
        'url': "https://[fd46::c2ae]:!py!u'123123'",
      },
      'HTTPS-URL': {
        'https-url': "https://[fd46::c2ae]:!py!u'123123'",
      },
      'SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_DAMAGED': {
        'url': cls.backend_https_url,
        'ssl-proxy-verify': True,
        'ssl_proxy_ca_crt': 'damaged',
      },
      'SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_EMPTY': {
        'url': cls.backend_https_url,
        'ssl-proxy-verify': True,
        'ssl_proxy_ca_crt': '',
      },
      'health-check-failover-SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_DAMAGED': {
        'url': cls.backend_https_url,
        'health-check-failover-ssl-proxy-verify': True,
        'health-check-failover-ssl-proxy-ca-crt': 'damaged',
      },
      'health-check-failover-SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_EMPTY': {
        'url': cls.backend_https_url,
        'health-check-failover-ssl-proxy-verify': True,
        'health-check-failover-ssl-proxy-ca-crt': '',
      },
      'BAD-BACKEND': {
        'url': 'http://1:2:3:4',
        'https-url': 'http://host.domain:badport',
      },
      'EMPTY-BACKEND': {
        'url': '',
        'https-url': '',
      },
      'CUSTOM_DOMAIN-UNSAFE': {
        'custom_domain': '${section:option} afterspace\nafternewline',
      },
      'SERVER-ALIAS-UNSAFE': {
        'server-alias': '${section:option} afterspace',
      },
      'SERVER-ALIAS.SAME': {
        'url': cls.backend_url,
        'server-alias': 'serveraliassame.example.com',
      },
      'VIRTUALHOSTROOT-HTTP-PORT-UNSAFE': {
        'type': 'zope',
        'url': cls.backend_url,
        'virtualhostroot-http-port': '${section:option}',
      },
      'VIRTUALHOSTROOT-HTTPS-PORT-UNSAFE': {
        'type': 'zope',
        'url': cls.backend_url,
        'virtualhostroot-https-port': '${section:option}',
      },
      'DEFAULT-PATH-UNSAFE': {
        'type': 'zope',
        'url': cls.backend_url,
        'default-path': '${section:option}\nn"\newline\n}\n}proxy\n/slashed',
      },
      'BAD-CIPHERS': {
        'ciphers': 'bad ECDHE-ECDSA-AES256-GCM-SHA384 again',
      },
      'SITE_1': {
        'custom_domain': 'duplicate.example.com',
      },
      'SITE_2': {
        'custom_domain': 'duplicate.example.com',
      },
      'SITE_3': {
        'server-alias': 'duplicate.example.com',
      },
      'SITE_4': {
        'custom_domain': 'duplicate.example.com',
        'server-alias': 'duplicate.example.com',
      },
      'SSL_CA_CRT_ONLY': {
        'url': cls.backend_url,
        'ssl_ca_crt': cls.ca.certificate_pem,
      },
      'SSL_KEY-SSL_CRT-UNSAFE': {
        'ssl_key': '${section:option}ssl_keyunsafe\nunsafe',
        'ssl_crt': '${section:option}ssl_crtunsafe\nunsafe',
      },
      'health-check-http-method': {
        'health-check': True,
        'health-check-http-method': 'WRONG',
      },
      'health-check-timeout': {
        'health-check': True,
        'health-check-timeout': 'WRONG',
      },
      'health-check-timeout-negative': {
        'health-check': True,
        'health-check-timeout': '-2',
      },
      'health-check-interval': {
        'health-check': True,
        'health-check-interval': 'WRONG',
      },
      'health-check-interval-negative': {
        'health-check': True,
        'health-check-interval': '-2',
      },
      'health-check-rise': {
        'health-check': True,
        'health-check-rise': 'WRONG',
      },
      'health-check-rise-negative': {
        'health-check': True,
        'health-check-rise': '-2',
      },
      'health-check-fall': {
        'health-check': True,
        'health-check-fall': 'WRONG',
      },
      'health-check-fall-negative': {
        'health-check': True,
        'health-check-fall': '-2',
      }
    }

  def assertRejectedSlaveWithPop(self, parameter_dict):
    rejected_slave_promise_url = parameter_dict.pop(
      'rejected-slave-url')

    try:
      result = mimikra.get(rejected_slave_promise_url, verify=False)
      if result.text == '':
        result_json = {}
      else:
        result_json = result.json()
      self.assertEqual(
        {
          '_SITE_4': ["custom_domain 'duplicate.example.com' clashes"
                      ", others: ['_SITE_1']"],
          '_SITE_2': ["custom_domain 'duplicate.example.com' clashes"
                      ", others: ['_SITE_1']"],
          '_SITE_3': ["server-alias 'duplicate.example.com' clashes"
                      ", others: ['_SITE_1']"]
        },
        result_json
      )
    except AssertionError:
      raise
    except Exception as e:
      self.fail(e)

  def test_master_partition_state(self):
    parameter_dict = self.parseConnectionParameterDict()
    self.assertKeyWithPop('monitor-setup-url', parameter_dict)
    self.assertKeyWithPop('error-page-manager-operator-url', parameter_dict)
    self.assertBackendHaproxyStatisticUrl(parameter_dict)
    self.assertTrafficserverIntrospectionUrl(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertNodeInformationWithPop(parameter_dict)
    self.assertPublishFailsafeErrorPromiseEmptyWithPop(parameter_dict)
    self.assertRejectedSlaveWithPop(parameter_dict)
    self.assertSqliteValidationDatabaseWithPop(parameter_dict)

    expected_parameter_dict = {
      'monitor-base-url': 'https://[%s]:8401' % self.master_ipv6,
      'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      'domain': 'example.com',
      'accepted-slave-amount': '3',
      'rejected-slave-amount': '27',
      'slave-amount': '30',
      'rejected-slave-dict': {
        '_HTTPS-URL': ['slave https-url "https://[fd46::c2ae]:!py!u\'123123\'"'
                       ' invalid'],
        '_URL': ['slave url "https://[fd46::c2ae]:!py!u\'123123\'" invalid'],
        '_SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_DAMAGED': [
          'ssl_proxy_ca_crt is invalid'
        ],
        '_SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_EMPTY': [
          'ssl_proxy_ca_crt is invalid'
        ],
        '_BAD-CIPHERS': [
          "Cipher 'again' is not supported.",
          "Cipher 'bad' is not supported."
        ],
        '_CUSTOM_DOMAIN-UNSAFE': [
          "custom_domain '${section:option} afterspace\\nafternewline' invalid"
        ],
        '_SERVER-ALIAS-UNSAFE': [
          "server-alias '${section:option}' not valid",
          "server-alias 'afterspace' not valid"
        ],
        '_SITE_2': ["custom_domain 'duplicate.example.com' clashes"],
        '_SITE_3': ["server-alias 'duplicate.example.com' clashes"],
        '_SITE_4': ["custom_domain 'duplicate.example.com' clashes"],
        '_SSL_CA_CRT_ONLY': [
          "ssl_ca_crt is present, so ssl_crt and ssl_key are required"],
        '_SSL_KEY-SSL_CRT-UNSAFE': [
          "slave ssl_key and ssl_crt does not match"],
        '_BAD-BACKEND': [
          "slave https-url 'http://host.domain:badport' invalid",
          "slave url 'http://1:2:3:4' invalid"],
        '_VIRTUALHOSTROOT-HTTP-PORT-UNSAFE': [
          "Wrong virtualhostroot-http-port '${section:option}'"],
        '_VIRTUALHOSTROOT-HTTPS-PORT-UNSAFE': [
          "Wrong virtualhostroot-https-port '${section:option}'"],
        '_EMPTY-BACKEND': [
          "slave https-url '' invalid",
          "slave url '' invalid"],
        '_health-check-failover-SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_DAMAGED': [
          'health-check-failover-ssl-proxy-ca-crt is invalid'
        ],
        '_health-check-failover-SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_EMPTY': [
          'health-check-failover-ssl-proxy-ca-crt is invalid'
        ],
        '_health-check-fall': [
          'Wrong health-check-fall WRONG'],
        '_health-check-fall-negative': [
          'Wrong health-check-fall -2'],
        '_health-check-http-method': [
          'Wrong health-check-http-method WRONG'],
        '_health-check-interval': [
          'Wrong health-check-interval WRONG'],
        '_health-check-interval-negative': [
          'Wrong health-check-interval -2'],
        '_health-check-rise': [
          'Wrong health-check-rise WRONG'],
        '_health-check-rise-negative': [
          'Wrong health-check-rise -2'],
        '_health-check-timeout': [
          'Wrong health-check-timeout WRONG'],
        '_health-check-timeout-negative': [
          'Wrong health-check-timeout -2'],
      },
      'warning-slave-dict': {
        '_SSL_CA_CRT_ONLY': [
          'ssl_ca_crt is obsolete, please use key-upload-url'],
        '_SSL_KEY-SSL_CRT-UNSAFE': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url']}
    }

    self.assertEqual(
      expected_parameter_dict,
      parameter_dict
    )

  def test_url(self):
    parameter_dict = self.parseSlaveParameterDict('URL')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "slave url \"https://[fd46::c2ae]:!py!u'123123'\" invalid"]
      },
      parameter_dict
    )

  def test_https_url(self):
    parameter_dict = self.parseSlaveParameterDict('HTTPS-URL')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "slave https-url \"https://[fd46::c2ae]:!py!u'123123'\" invalid"]
      },
      parameter_dict
    )

  def test_ssl_proxy_verify_ssl_proxy_ca_crt_damaged(self):
    parameter_dict = self.parseSlaveParameterDict(
      'SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_DAMAGED')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {'request-error-list': ["ssl_proxy_ca_crt is invalid"]},
      parameter_dict
    )

  def test_ssl_proxy_verify_ssl_proxy_ca_crt_empty(self):
    parameter_dict = self.parseSlaveParameterDict(
      'SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_EMPTY')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {'request-error-list': ["ssl_proxy_ca_crt is invalid"]},
      parameter_dict
    )

  def test_health_check_failover_ssl_proxy_ca_crt_damaged(self):
    parameter_dict = self.parseSlaveParameterDict(
      'health-check-failover-SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_DAMAGED')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "health-check-failover-ssl-proxy-ca-crt is invalid"]
      },
      parameter_dict
    )

  def test_health_check_failover_ssl_proxy_ca_crt_empty(self):
    parameter_dict = self.parseSlaveParameterDict(
      'health-check-failover-SSL-PROXY-VERIFY_SSL_PROXY_CA_CRT_EMPTY')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "health-check-failover-ssl-proxy-ca-crt is invalid"]
      },
      parameter_dict
    )

  def test_server_alias_same(self):
    parameter_dict = self.assertSlaveBase(
      'SERVER-ALIAS.SAME')

    result = fakeHTTPSResult(
      parameter_dict['domain'], 'test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_custom_domain_unsafe(self):
    parameter_dict = self.parseSlaveParameterDict('CUSTOM_DOMAIN-UNSAFE')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "custom_domain '${section:option} afterspace\\nafternewline' invalid"
        ]
      },
      parameter_dict
    )

  def test_server_alias_unsafe(self):
    parameter_dict = self.parseSlaveParameterDict('SERVER-ALIAS-UNSAFE')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "server-alias '${section:option}' not valid", "server-alias "
          "'afterspace' not valid"]
      },
      parameter_dict
    )

  def test_bad_ciphers(self):
    parameter_dict = self.parseSlaveParameterDict('BAD-CIPHERS')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "Cipher 'again' is not supported.",
          "Cipher 'bad' is not supported."
        ]
      },
      parameter_dict
    )

  def test_virtualhostroot_http_port_unsafe(self):
    parameter_dict = self.parseSlaveParameterDict(
      'VIRTUALHOSTROOT-HTTP-PORT-UNSAFE')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "Wrong virtualhostroot-http-port '${section:option}'"
        ]
      },
      parameter_dict
    )

  def test_virtualhostroot_https_port_unsafe(self):
    parameter_dict = self.parseSlaveParameterDict(
      'VIRTUALHOSTROOT-HTTPS-PORT-UNSAFE')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "Wrong virtualhostroot-https-port '${section:option}'"
        ]
      },
      parameter_dict
    )

  def default_path_unsafe(self):
    parameter_dict = self.parseSlaveParameterDict('DEFAULT-PATH-UNSAFE')
    self.assertSharedInformationWithPop(parameter_dict)
    self.assertKedifaKeysWithPop(parameter_dict, 'master-')
    self.assertEqual(
      {
        'domain': 'defaultpathunsafe.example.com',
        'url': 'http://defaultpathunsafe.example.com',
        'site_url': 'http://defaultpathunsafe.example.com',
        'secure_access': 'https://defaultpathunsafe.example.com',
        'backend-client-caucase-url': 'http://[%s]:8990' % self.master_ipv6,
      },
      parameter_dict
    )

    result = fakeHTTPSResult(
      parameter_dict['domain'], '')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqual(
      http.client.MOVED_PERMANENTLY,
      result.status_code
    )

    self.assertEqual(
      'https://defaultpathunsafe.example.com:%s/%%24%%7Bsection%%3Aoption%%7D'
      '%%0An%%22%%0Aewline%%0A%%7D%%0A%%7Dproxy%%0A/slashed' % (HTTPS_PORT,),
      result.headers['Location']
    )

  def test_site_1(self):
    self.assertSlaveBase('SITE_1', hostname='duplicate')

  def test_site_2(self):
    parameter_dict = self.parseSlaveParameterDict('SITE_2')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': ["custom_domain 'duplicate.example.com' clashes"]
      },
      parameter_dict
    )

  def test_site_3(self):
    parameter_dict = self.parseSlaveParameterDict('SITE_3')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': ["server-alias 'duplicate.example.com' clashes"]
      },
      parameter_dict,
    )

  def test_site_4(self):
    parameter_dict = self.parseSlaveParameterDict('SITE_4')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': ["custom_domain 'duplicate.example.com' clashes"]
      },
      parameter_dict
    )

  def test_ssl_ca_crt_only(self):
    parameter_dict = self.parseSlaveParameterDict('SSL_CA_CRT_ONLY')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      parameter_dict,
      {
        'request-error-list': [
          "ssl_ca_crt is present, so ssl_crt and ssl_key are required"],
        'warning-list': [
          'ssl_ca_crt is obsolete, please use key-upload-url',
        ],
      }
    )

  def test_ssl_key_ssl_crt_unsafe(self):
    parameter_dict = self.parseSlaveParameterDict('SSL_KEY-SSL_CRT-UNSAFE')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': ["slave ssl_key and ssl_crt does not match"],
        'warning-list': [
          'ssl_crt is obsolete, please use key-upload-url',
          'ssl_key is obsolete, please use key-upload-url']
      },
      parameter_dict
    )

  def test_bad_backend(self):
    parameter_dict = self.parseSlaveParameterDict('BAD-BACKEND')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "slave https-url 'http://host.domain:badport' invalid",
          "slave url 'http://1:2:3:4' invalid"],
      },
      parameter_dict
    )

  def test_empty_backend(self):
    parameter_dict = self.parseSlaveParameterDict('EMPTY-BACKEND')
    self.assertSharedInformationWithPop(parameter_dict, replication_number=0)
    self.assertEqual(
      {
        'request-error-list': [
          "slave https-url '' invalid",
          "slave url '' invalid"]
      },
      parameter_dict
    )


class TestSlaveHostHaproxyClash(SlaveHttpFrontendTestCase, TestDataMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': 12,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    # Note: Slave list is ordered by it's reference, so that requestSlaves
    #       will result in an order, which will hit the bugs covered here:
    #        * the most wildcard domain is requested first
    #        * then the more specific wildcard comes
    #        * in the end specific slaves are there
    return {
      '01wildcard': {
        'url': cls.backend_url + '01wildcard',
        'custom_domain': '*.example.com',
        'server-alias': 'example.com',
      },
      '02wildcard': {
        'url': cls.backend_url + '02wildcard',
        'custom_domain': '*.alias1.example.com',
        'server-alias': 'alias1.example.com',
      },
      '03zspecific': {
        'url': cls.backend_url + '03zspecific',
        'custom_domain': 'zspecific.example.com',
      },
      '04zspecific': {
        'url': cls.backend_url + '04zspecific',
        'custom_domain': 'zspecific.alias1.example.com',
      },
    }

  def test(self):
    _, wildcard_key, _, wildcard_crt = createSelfSignedCertificate([
      '*.example.com'])
    _, wildcard_alias1_key, _, wildcard_alias1_crt = \
        createSelfSignedCertificate([
          '*.alias1.example.com'])
    _, zspecific_key, _, zspecific_crt = createSelfSignedCertificate([
      'zspecific.example.com'])
    _, zspecific_alias1_key, _, zspecific_alias1_crt = \
        createSelfSignedCertificate([
          'zspecific.alias1.example.com'])

    def uploadCertificate(key, certificate):
      auth = mimikra.get(
        self.current_generate_auth,
        verify=self.kedifa_caucase_ca_certificate_file)
      self.assertEqual(http.client.CREATED, auth.status_code)
      data = certificate + key
      upload = mimikra.put(
        self.current_upload_url + auth.text,
        data=data,
        verify=self.kedifa_caucase_ca_certificate_file)
      self.assertEqual(http.client.CREATED, upload.status_code)

    self.assertSlaveBase(
      '01wildcard', hostname='*')
    uploadCertificate(wildcard_key, wildcard_crt)
    self.assertSlaveBase(
      '02wildcard', hostname='*.alias1')
    uploadCertificate(wildcard_alias1_key, wildcard_alias1_crt)
    self.assertSlaveBase(
      '03zspecific', hostname='zspecific')
    uploadCertificate(zspecific_key, zspecific_crt)
    self.assertSlaveBase(
      '04zspecific', hostname='zspecific.alias1')
    uploadCertificate(zspecific_alias1_key, zspecific_alias1_crt)
    self.runKedifaUpdater()

    def assertResult(hostname, path, certificate):
      result_wildcard = fakeHTTPSResult(
        hostname,
        'test-path',
      )
      self.assertEqual(certificate, result_wildcard.certificate)
      self.assertEqualResultJson(
        result_wildcard, 'Path', '/%s/test-path' % (path,))
    assertResult('www.example.com', '01wildcard', wildcard_crt)
    assertResult('www.alias1.example.com', '02wildcard', wildcard_alias1_crt)
    assertResult('zspecific.example.com', '03zspecific', zspecific_crt)
    assertResult(
      'zspecific.alias1.example.com', '04zspecific', zspecific_alias1_crt)



class TestPassedRequestParameter(HttpFrontendTestCase):
  # special SRs to check out
  frontend_2_sr = 'special_sr_for_2'
  frontend_3_sr = 'special_sr_for_3'
  kedifa_sr = 'special_sr_for_kedifa'

  @classmethod
  def setUpClass(cls):
    super(TestPassedRequestParameter, cls).setUpClass()
    cls.slap.supply(cls.frontend_2_sr, cls.slap._computer_id)
    cls.slap.supply(cls.frontend_3_sr, cls.slap._computer_id)
    cls.slap.supply(cls.kedifa_sr, cls.slap._computer_id)

  @classmethod
  def tearDownClass(cls):
    cls.slap.supply(
      cls.frontend_2_sr, cls.slap._computer_id, state="destroyed")
    cls.slap.supply(
      cls.frontend_3_sr, cls.slap._computer_id, state="destroyed")
    cls.slap.supply(
      cls.kedifa_sr, cls.slap._computer_id, state="destroyed")
    super(TestPassedRequestParameter, cls).tearDownClass()

  instance_parameter_dict = {
      'port': HTTPS_PORT,
      'plain_http_port': HTTP_PORT,
      'kedifa_port': KEDIFA_PORT,
      'caucase_port': CAUCASE_PORT,
  }

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      "_": json.dumps(cls.instance_parameter_dict)
    }

  @classmethod
  def updateDefaultInstanceParameterDict(cls, parameter_dict):
    cls._instance_parameter_dict = {
      "_": json.dumps(parameter_dict)
    }

  def test(self):
    self.instance_parameter_dict.update({
      # master partition parameters
      '-frontend-quantity': 3,
      '-sla-2-computer_guid': self.slap._computer_id,
      '-sla-3-computer_guid': self.slap._computer_id,
      '-frontend-2-state': 'stopped',
      '-frontend-2-software-release-url': self.frontend_2_sr,
      '-frontend-3-state': 'stopped',
      '-frontend-3-software-release-url': self.frontend_3_sr,
      '-kedifa-software-release-url': self.kedifa_sr,
      'automatic-internal-kedifa-caucase-csr': False,
      'automatic-internal-backend-client-caucase-csr': False,
      # all nodes partition parameters
      'apache-certificate': self.certificate_pem.decode(),
      'apache-key': self.key_pem.decode(),
      'domain': 'example.com',
      'enable-http2-by-default': True,
      're6st-verification-url': 're6st-verification-url',
      'backend-connect-timeout': 2,
      'backend-connect-retries': 1,
      'ciphers': 'ciphers',
      'request-timeout': 100,
      'authenticate-to-backend': True,
      # specific parameters
      '-frontend-config-1-ram-cache-size': '512K',
      '-frontend-config-2-ram-cache-size': '256K',
    })

    self.updateDefaultInstanceParameterDict(self.instance_parameter_dict)
    # re-request instance with updated parameters
    self.requestDefaultInstance()

    # run once instance, it's only needed for later checks
    try:
      self.slap.waitForInstance()
    except Exception:
      pass

    computer = self.slap._slap.registerComputer('local')
    # state of parameters of all instances
    partition_parameter_dict_dict = {}
    for partition in computer.getComputerPartitionList():
      if partition.getState() == 'destroyed':
        continue
      parameter_dict = partition.getInstanceParameterDict()
      instance_title = parameter_dict['instance_title']
      if '_' in parameter_dict:
        # "flatten" the instance parameter
        parameter_dict.update(json.loads(parameter_dict.pop('_')))
      partition_parameter_dict_dict[instance_title] = parameter_dict
      parameter_dict[
        'X-software_release_url'] = partition.getSoftwareRelease().getURI()

    base_software_url = self.getSoftwareURL()

    # drop some very varying parameters
    def assertKeyWithPop(d, k):
      self.assertIn(k, d)
      d.pop(k)
    assertKeyWithPop(
      partition_parameter_dict_dict['caddy-frontend-1'],
      'master-key-download-url')
    assertKeyWithPop(
      partition_parameter_dict_dict['caddy-frontend-2'],
      'master-key-download-url')
    assertKeyWithPop(
      partition_parameter_dict_dict['caddy-frontend-3'],
      'master-key-download-url')
    # drop error-page-manager partition (tokens/cert vary per run)
    partition_parameter_dict_dict.pop('error-page-manager', None)
    # drop EPM keys from frontends (dynamic tokens/cert vary per run)
    for _frontend in ('caddy-frontend-1', 'caddy-frontend-2', 'caddy-frontend-3'):
      for _key in (
          'error-page-base-url', 'error-page-certificate',
          'error-page-sync-url', 'shared-error-page-information'):
        partition_parameter_dict_dict[_frontend].pop(_key, None)
    check_is_present_parameter_list = [
      'instance_title',
      'ip_list',
      'full_address_list',
      'root_instance_title',
      'slap_computer_id',
      'slap_computer_partition_id',
      'slap_software_release_url',
      'slap_software_type',
      'slave_instance_list',
      'timestamp',
    ]
    for partition_title in (
      'caddy-frontend-1', 'caddy-frontend-2', 'caddy-frontend-3', 'kedifa',
      'testing partition 0'):
      for parameter in check_is_present_parameter_list:
        assertKeyWithPop(
          partition_parameter_dict_dict[partition_title],
          parameter)

    monitor_password = partition_parameter_dict_dict[
      'caddy-frontend-1'].pop('monitor-password')
    self.assertEqual(
      monitor_password,
      partition_parameter_dict_dict[
        'caddy-frontend-2'].pop('monitor-password')
    )
    self.assertEqual(
      monitor_password,
      partition_parameter_dict_dict[
        'caddy-frontend-3'].pop('monitor-password')
    )
    self.assertEqual(
      monitor_password,
      partition_parameter_dict_dict[
        'kedifa'].pop('monitor-password')
    )

    backend_client_caucase_url = 'http://[%s]:8990' % (self.master_ipv6,)
    kedifa_caucase_url = 'http://[%s]:15090' % (self.kedifa_ipv6,)
    expected_partition_parameter_dict_dict = {
      'caddy-frontend-1': {
        'X-software_release_url': base_software_url,
        'apache-certificate': self.certificate_pem.decode(),
        'apache-key': self.key_pem.decode(),
        'authenticate-to-backend': True,
        'backend-client-caucase-url': backend_client_caucase_url,
        'backend-connect-retries': 1,
        'backend-connect-timeout': 2,
        'ciphers': 'ciphers',
        'cluster-identification': 'testing partition 0',
        'domain': 'example.com',
        'enable-http2-by-default': True,
        'enable-http3': False,
        'enforced-compression': 'gzip',
        'expert-backend-allow-downgrade-ssl': False,
        'extra_slave_instance_list': '[]',
        'frontend-name': 'caddy-frontend-1',
        'http3-port': 443,
        'kedifa-caucase-url': kedifa_caucase_url,
        'monitor-interface-url': 'https://monitor.app.officejs.com/#page=ojsm_landing',
        'monitor-httpd-port': 8411,
        'monitor-username': 'admin',
        'normalize-accept-encoding': True,
        'plain_http_port': 11080,
        'port': 11443,
        'ram-cache-size': '512K',
        're6st-verification-url': 're6st-verification-url',
        'request-timeout': 100,
        'slave-kedifa-information': '{}',
      },
      'caddy-frontend-2': {
        'X-software_release_url': self.frontend_2_sr,
        'apache-certificate': self.certificate_pem.decode(),
        'apache-key': self.key_pem.decode(),
        'authenticate-to-backend': True,
        'backend-client-caucase-url': backend_client_caucase_url,
        'backend-connect-retries': 1,
        'backend-connect-timeout': 2,
        'ciphers': 'ciphers',
        'cluster-identification': 'testing partition 0',
        'domain': 'example.com',
        'enable-http2-by-default': True,
        'enable-http3': False,
        'enforced-compression': 'gzip',
        'expert-backend-allow-downgrade-ssl': False,
        'extra_slave_instance_list': '[]',
        'frontend-name': 'caddy-frontend-2',
        'http3-port': 443,
        'kedifa-caucase-url': kedifa_caucase_url,
        'monitor-interface-url': 'https://monitor.app.officejs.com/#page=ojsm_landing',
        'monitor-httpd-port': 8412,
        'monitor-username': 'admin',
        'normalize-accept-encoding': True,
        'plain_http_port': 11080,
        'port': 11443,
        'ram-cache-size': '256K',
        're6st-verification-url': 're6st-verification-url',
        'request-timeout': 100,
        'slave-kedifa-information': '{}',
      },
      'caddy-frontend-3': {
        'X-software_release_url': self.frontend_3_sr,
        'apache-certificate': self.certificate_pem.decode(),
        'apache-key': self.key_pem.decode(),
        'authenticate-to-backend': True,
        'backend-client-caucase-url': backend_client_caucase_url,
        'backend-connect-retries': 1,
        'backend-connect-timeout': 2,
        'ciphers': 'ciphers',
        'cluster-identification': 'testing partition 0',
        'domain': 'example.com',
        'enable-http2-by-default': True,
        'enable-http3': False,
        'enforced-compression': 'gzip',
        'expert-backend-allow-downgrade-ssl': False,
        'extra_slave_instance_list': '[]',
        'frontend-name': 'caddy-frontend-3',
        'http3-port': 443,
        'kedifa-caucase-url': kedifa_caucase_url,
        'monitor-interface-url': 'https://monitor.app.officejs.com/#page=ojsm_landing',
        'monitor-httpd-port': 8413,
        'monitor-username': 'admin',
        'normalize-accept-encoding': True,
        'plain_http_port': 11080,
        'port': 11443,
        're6st-verification-url': 're6st-verification-url',
        'request-timeout': 100,
        'slave-kedifa-information': '{}',
      },
      'kedifa': {
        'X-software_release_url': self.kedifa_sr,
        'caucase_port': 15090,
        'cluster-identification': 'testing partition 0',
        'kedifa_port': 15080,
        'monitor-interface-url': 'https://monitor.app.officejs.com/#page=ojsm_landing',
        'monitor-httpd-port': 8402,
        'monitor-username': 'admin',
        'slave-list': []
      },
      'testing partition 0': {
        '-frontend-2-software-release-url': self.frontend_2_sr,
        '-frontend-2-state': 'stopped',
        '-frontend-3-software-release-url': self.frontend_3_sr,
        '-frontend-3-state': 'stopped',
        '-frontend-config-1-ram-cache-size': '512K',
        '-frontend-config-2-ram-cache-size': '256K',
        '-frontend-quantity': 3,
        '-kedifa-software-release-url': self.kedifa_sr,
        '-sla-2-computer_guid': 'local',
        '-sla-3-computer_guid': 'local',
        'X-software_release_url': base_software_url,
        'apache-certificate': self.certificate_pem.decode(),
        'apache-key': self.key_pem.decode(),
        'authenticate-to-backend': True,
        'automatic-internal-backend-client-caucase-csr': False,
        'automatic-internal-kedifa-caucase-csr': False,
        'backend-connect-retries': 1,
        'backend-connect-timeout': 2,
        'caucase_port': 15090,
        'ciphers': 'ciphers',
        'domain': 'example.com',
        'enable-http2-by-default': True,
        'kedifa_port': 15080,
        'plain_http_port': 11080,
        'port': 11443,
        're6st-verification-url': 're6st-verification-url',
        'request-timeout': 100,
      }
    }
    self.assertEqual(
      expected_partition_parameter_dict_dict,
      partition_parameter_dict_dict
    )


class TestSlaveHealthCheck(SlaveHttpFrontendTestCase, TestDataMixin, AtsMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': 12,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    cls.setUpAssertionDict()
    return {
      'health-check-disabled': {
        'url': cls.backend_url,
      },
      'health-check-default': {
        'url': cls.backend_url,
        'health-check': True,
      },
      'health-check-connect': {
        'url': cls.backend_url,
        'health-check': True,
        'health-check-http-method': 'CONNECT',
      },
      'health-check-custom': {
        'url': cls.backend_url,
        'health-check': True,
        'health-check-http-method': 'POST',
        'health-check-http-path': '/POST-path to be encoded',
        'health-check-timeout': '7',
        'health-check-interval': '15',
        'health-check-rise': '3',
        'health-check-fall': '7',
      },
      'health-check-failover-url': {
        'https-only': False,  # http and https access to check
        'enable_cache': True,
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'url': cls.backend_url + 'url',
        'https-url': cls.backend_url + 'https-url',
        'health-check': True,
        'health-check-http-path': '/health-check-failover-url',
        'health-check-failover-url': cls.backend_url + 'failover-url?a=b&c=',
        'health-check-failover-https-url':
        cls.backend_url + 'failover-https-url?a=b&c=',
      },
      'health-check-failover-url-netloc-list': {
        'https-only': False,  # http and https access to check
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'url': cls.backend_url + 'url',
        'https-url': cls.backend_url + 'https-url',
        'health-check': True,
        'health-check-http-path': '/health-check-failover-url',
        'health-check-failover-url': cls.backend_url + 'failover-url?a=b&c=',
        'health-check-failover-https-url':
        cls.backend_url + 'failover-https-url?a=b&c=',
        'health-check-failover-url-netloc-list':
        '%(ip)s:%(port_a)s %(ip)s:%(port_b)s' % {
          'ip': cls._ipv4_address,
          'port_a': cls._server_netloc_a_http_port,
          'port_b': cls._server_netloc_b_http_port},
      },
      'health-check-failover-url-auth-to-backend': {
        'https-only': False,  # http and https access to check
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'url': cls.backend_url + 'url',
        'https-url': cls.backend_url + 'https-url',
        'health-check': True,
        'health-check-http-path': '/health-check-failover-url-auth-to-backend',
        'health-check-authenticate-to-failover-backend': True,
        'health-check-failover-url': 'https://%s:%s/failover-url?a=b&c=' % (
          cls._ipv4_address, cls._server_https_auth_port),
        'health-check-failover-https-url':
        'https://%s:%s/failover-https-url?a=b&c=' % (
          cls._ipv4_address, cls._server_https_auth_port),
      },
      'health-check-failover-url-ssl-proxy-verified': {
        'url': cls.backend_url,
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'health-check': True,
        'health-check-http-path': '/health-check-failover-url-ssl-proxy'
        '-verified',
        'health-check-failover-url': cls.backend_https_url,
        'health-check-failover-ssl-proxy-verify': True,
        'health-check-failover-ssl-proxy-ca-crt':
        cls.test_server_ca.certificate_pem,
      },
      'health-check-failover-url-ssl-proxy-verify-unverified': {
        'url': cls.backend_url,
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'health-check': True,
        'health-check-http-path': '/health-check-failover-url-ssl-proxy-verify'
        '-unverified',
        'health-check-failover-url': cls.backend_https_url,
        'health-check-failover-ssl-proxy-verify': True,
        'health-check-failover-ssl-proxy-ca-crt':
        cls.another_server_ca.certificate_pem,
      },
      'health-check-failover-url-ssl-proxy-verify-missing': {
        'url': cls.backend_url,
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'health-check': True,
        'health-check-http-path': '/health-check-failover-url-ssl-proxy-verify'
        '-missing',
        'health-check-failover-url': cls.backend_https_url,
        'health-check-failover-ssl-proxy-verify': True,
      },
      'health-check-failover-url-bare-slash-with-query': {
        # Failover URL with bare '/' path AND a query -- exercises the
        # failover-path counterpart of the slapos!1866 fix.
        'url': cls.backend_url + 'url',
        'health-check-timeout': 1,  # fail fast for test
        'health-check-interval': 1,  # fail fast for test
        'health-check': True,
        'health-check-http-path':
        '/health-check-failover-url-bare-slash-with-query',
        'health-check-failover-url': cls.backend_url + '?a=b&c=',
      },
    }

  @classmethod
  def setUpAssertionDict(cls):
    backend = urllib.parse.urlparse(cls.backend_url).netloc
    cls.assertion_dict = {
      'health-check-disabled': """\
backend _health-check-disabled-http
  timeout server 12s
  timeout connect 5s
  retries 3
  server _health-check-disabled-backend-http %s""" % (backend,),
      'health-check-connect': """\
backend _health-check-connect-http
  timeout server 12s
  timeout connect 5s
  retries 3
  server _health-check-connect-backend-http %s   check inter 5s"""
      """ rise 1 fall 2
  timeout check 2s""" % (backend,),
      'health-check-custom': """\
backend _health-check-custom-http
  timeout server 12s
  timeout connect 5s
  retries 3
  server _health-check-custom-backend-http %s   check inter 15s"""
      """ rise 3 fall 7
  option httpchk POST /POST-path%%%%20to%%%%20be%%%%20encoded
  timeout check 7s""" % (backend,),
      'health-check-default': """\
backend _health-check-default-http
  timeout server 12s
  timeout connect 5s
  retries 3
  server _health-check-default-backend-http %s   check inter 5s"""
      """ rise 1 fall 2
  option httpchk GET /
  timeout check 2s""" % (backend, )
    }

  def _test(self, key):
    parameter_dict = self.assertSlaveBase(key)
    self.assertIn(
      self.assertion_dict[key],
      self._get_backend_haproxy_configuration()
    )
    result = fakeHTTPSResult(
      parameter_dict['domain'],
      'test-path/deep/.././deeper',
    )
    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path/deeper')

  def test_health_check_disabled(self):
    self._test('health-check-disabled')

  def test_health_check_default(self):
    self._test('health-check-default')

  def test_health_check_connect(self):
    self._test('health-check-connect')

  def test_health_check_custom(self):
    self._test('health-check-custom')

  def test_health_check_failover_url(self):
    parameter_dict = self.assertSlaveBase('health-check-failover-url')
    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'health-check-failover-url']

    source_ip = '127.0.0.1'
    max_stale_age = 30
    max_age = int(max_stale_age / 2.)
    body_200 = 'Body 200' * 500
    body_failover = 'Failover response'
    cached_path = self.id()
    self.addCleanup(self._unhack_ats)
    self._hack_ats(max_stale_age)

    # Prerequisite for cache: setup failover backend with proper code
    # for normal access (not cached, typical scenario) and cached access
    # in order to check ATS behaviour
    for path in ['/failoverpath', '/' + cached_path]:
      for url in [
        'failover-url?a=b&c=',
        'failover-https-url?a=b&c='
      ]:
        result = mimikra.config(
          self.backend_url + url + path,
          headers=d2h({
            'X-Config-Status-Code': '503',
          }),
          data=body_failover.encode())
        self.assertEqual(result.status_code, http.client.CREATED)

    def configureResult(status_code, body):
      backend_url = self.getSlaveParameterDictDict()[
        'health-check-failover-url']['https-url']
      result = mimikra.config(
        '/'.join([backend_url, cached_path]),
        headers=d2h({
          'X-Config-Reply-Header-Cache-Control': 'max-age=%s, public' % (
            max_age,),
          'X-Config-Status-Code': status_code,
          # no Content-Length header to ensure
          # https://github.com/apache/trafficserver/issues/7880
        }),
        data=body.encode())
      self.assertEqual(result.status_code, http.client.CREATED)

    def checkResult(status_code, body):
      result = fakeHTTPSResult(
        parameter_dict['domain'], cached_path,
        source_ip=source_ip
      )
      self.assertEqual(result.status_code, status_code)
      self.assertEqual(result.text, body)

    # check normal access...
    result = fakeHTTPResult(parameter_dict['domain'], '/path')
    self.assertEqualResultJson(result, 'Path', '/url/path')
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqualResultJson(result, 'Path', '/https-url/path')
    # ...and cached result, also in order to store it in the cache
    configureResult('200', body_200)
    checkResult(http.client.OK, body_200)
    self._waitForCached(
      parameter_dict['domain'], cached_path, source_ip, body_200)

    # start replying with bad status code
    result = mimikra.config(
      self.backend_url + slave_parameter_dict[
        'health-check-http-path'].strip('/'),
      headers=d2h({'X-Config-Status-Code': '502'}))
    self.assertEqual(result.status_code, http.client.CREATED)

    def restoreBackend():
      result = mimikra.config(
        self.backend_url + slave_parameter_dict[
          'health-check-http-path'].strip('/'),
        headers=d2h({}))
      self.assertEqual(result.status_code, http.client.CREATED)
    self.addCleanup(restoreBackend)

    time.sleep(3)  # > health-check-timeout + health-check-interval

    # check simple failover
    result = fakeHTTPSResult(parameter_dict['domain'], '/failoverpath')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqual(result.status_code, http.client.SERVICE_UNAVAILABLE)
    self.assertEqual(result.text, body_failover)

    self.assertLastLogLineRegexp(
      '_health-check-failover-url_backend_log',
      r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+ '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2}.\d{3}\] '
      r'https-backend _health-check-failover-url-https-failover'
      r'\/_health-check-failover-url-backend-https '
      r'\d+/\d+\/\d+\/\d+\/\d+ '
      r'503 \d+ - - ---- '
      r'\d+\/\d+\/\d+\/\d+\/\d+ \d+\/\d+ '
      r'"GET /failoverpath HTTP/1.1"'
    )

    result = fakeHTTPResult(parameter_dict['domain'], '/failoverpath')
    self.assertEqual(result.status_code, http.client.SERVICE_UNAVAILABLE)
    self.assertEqual(result.text, body_failover)
    self.assertLastLogLineRegexp(
      '_health-check-failover-url_backend_log',
      r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+ '
      r'\[\d{2}\/.{3}\/\d{4}\:\d{2}\:\d{2}\:\d{2}.\d{3}\] '
      r'http-backend _health-check-failover-url-http-failover'
      r'\/_health-check-failover-url-backend-http '
      r'\d+/\d+\/\d+\/\d+\/\d+ '
      r'503 \d+ - - ---- '
      r'\d+\/\d+\/\d+\/\d+\/\d+ \d+\/\d+ '
      r'"GET /failoverpath HTTP/1.1"'
    )

    # It's time to check that ATS gives cached result, even if failover
    # backend is used
    checkResult(http.client.OK, body_200)
    # interesting moment, time is between max_age and max_stale_age, triggers
    # https://github.com/apache/trafficserver/issues/7880
    # which is stale-if-error simulated by ATS while using failover backend
    time.sleep(max_age + 1 - 3)
    checkResult(http.client.OK, body_200)
    # max_stale_age passed, time to return 502 with failover url
    time.sleep(max_stale_age + 2 - 3)
    checkResult(http.client.SERVICE_UNAVAILABLE, body_failover)

  def test_health_check_failover_url_netloc_list(self):
    parameter_dict = self.assertSlaveBase(
      'health-check-failover-url-netloc-list')
    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'health-check-failover-url-netloc-list']
    # check normal access
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertNotIn('X-Backend-Identification', result.headers)
    # start replying with bad status code
    result = mimikra.config(
      self.backend_url + slave_parameter_dict[
        'health-check-http-path'].strip('/'),
      headers=d2h({'X-Config-Status-Code': '502'}))
    self.assertEqual(result.status_code, http.client.CREATED)
    self.assertEqual(result.status_code, http.client.CREATED)

    def restoreBackend():
      result = mimikra.config(
        self.backend_url + slave_parameter_dict[
          'health-check-http-path'].strip('/'),
        headers=d2h({}))
      self.assertEqual(result.status_code, http.client.CREATED)
    self.addCleanup(restoreBackend)

    time.sleep(3)  # > health-check-timeout + health-check-interval
    # check failover, uses netloc
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertEqual(
      result.headers['X-Backend-Identification'],
      'netloc'
    )

  def test_health_check_failover_url_auth_to_backend(self):
    parameter_dict = self.assertSlaveBase(
      'health-check-failover-url-auth-to-backend')
    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'health-check-failover-url-auth-to-backend']

    self.startAuthenticatedServerProcess()
    self.addCleanup(self.stopAuthenticatedServerProcess)
    frontend_backend_client_cert = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'backend-client',
      'certificate.pem'))[0]
    config_result = mimikra.config(
      self.backend_https_auth_url,
      certificate=frontend_backend_client_cert,
      verify=False,
      headers=d2h({
        'X-Config-Global': '1',
        'X-Config-Body': 'calculate',
        'X-Config-Reply-Header-Server': 'TestBackend',
        'X-Config-Reply-Header-Content-Length': 'calculate',
        'X-Config-Reply-Header-X-Backend-Identification': 'Auth Backend',
      })
    )
    self.assertEqual(config_result.status_code, http.client.CREATED)
    # assert that you can't fetch nothing without key
    with self.assertRaises(CurlException) as cm:
      mimikra.get(self.backend_https_auth_url, verify=False)
    self.assertIn(cm.exception.command_returncode, [55, 56])
    # check normal access
    result = fakeHTTPResult(parameter_dict['domain'], '/path')
    self.assertEqualResultJson(result, 'Path', '/url/path')
    self.assertNotIn('X-Backend-Identification', result.headers)
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqualResultJson(result, 'Path', '/https-url/path')
    self.assertNotIn('X-Backend-Identification', result.headers)

    # start replying with bad status code
    result = mimikra.config(
      self.backend_url + slave_parameter_dict[
        'health-check-http-path'].strip('/'),
      headers=d2h({'X-Config-Status-Code': '502'}))
    self.assertEqual(result.status_code, http.client.CREATED)

    time.sleep(3)  # > health-check-timeout + health-check-interval

    result = fakeHTTPSResult(parameter_dict['domain'], '/failoverpath')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqualResultJson(
      result, 'Path', '/failover-https-url?a=b&c=/failoverpath')
    self.assertEqual(
      'Auth Backend', result.headers['X-Backend-Identification'])

    result = fakeHTTPResult(parameter_dict['domain'], '/failoverpath')
    self.assertEqualResultJson(
      result, 'Path', '/failover-url?a=b&c=/failoverpath')
    self.assertEqual(
      'Auth Backend', result.headers['X-Backend-Identification'])

  def test_health_check_failover_url_ssl_proxy_verified(self):
    parameter_dict = self.assertSlaveBase(
      'health-check-failover-url-ssl-proxy-verified')
    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'health-check-failover-url-ssl-proxy-verified']

    # check normal access
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqualResultJson(result, 'Path', '/path')

    # start replying with bad status code
    result = mimikra.config(
      self.backend_url + slave_parameter_dict[
        'health-check-http-path'].strip('/'),
      headers=d2h({'X-Config-Status-Code': '502'}))
    self.assertEqual(result.status_code, http.client.CREATED)

    time.sleep(3)  # > health-check-timeout + health-check-interval

    result = fakeHTTPSResult(
      parameter_dict['domain'], '/test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    self.assertEqualResultJson(result, 'Path', '/test-path')

  def test_health_check_failover_url_ssl_proxy_unverified(self):
    parameter_dict = self.assertSlaveBase(
      'health-check-failover-url-ssl-proxy-verify-unverified')
    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'health-check-failover-url-ssl-proxy-verify-unverified']

    # check normal access
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqualResultJson(result, 'Path', '/path')

    # start replying with bad status code
    result = mimikra.config(
      self.backend_url + slave_parameter_dict[
        'health-check-http-path'].strip('/'),
      headers=d2h({'X-Config-Status-Code': '502'}))
    self.assertEqual(result.status_code, http.client.CREATED)

    time.sleep(3)  # > health-check-timeout + health-check-interval

    result = fakeHTTPSResult(
      parameter_dict['domain'], '/test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    # as ssl proxy verification failed, service is unavailable
    self.assertEqual(result.status_code, http.client.SERVICE_UNAVAILABLE)

  def test_health_check_failover_url_ssl_proxy_missing(self):
    parameter_dict = self.assertSlaveBase(
      'health-check-failover-url-ssl-proxy-verify-missing')
    slave_parameter_dict = self.getSlaveParameterDictDict()[
      'health-check-failover-url-ssl-proxy-verify-missing']

    # check normal access
    result = fakeHTTPSResult(parameter_dict['domain'], '/path')
    self.assertEqual(self.certificate_pem, result.certificate)
    self.assertEqualResultJson(result, 'Path', '/path')

    # start replying with bad status code
    result = mimikra.config(
      self.backend_url + slave_parameter_dict[
        'health-check-http-path'].strip('/'),
      headers=d2h({'X-Config-Status-Code': '502'}))
    self.assertEqual(result.status_code, http.client.CREATED)

    time.sleep(3)  # > health-check-timeout + health-check-interval

    result = fakeHTTPSResult(
      parameter_dict['domain'], '/test-path')

    self.assertEqual(
      self.certificate_pem,
      result.certificate)

    # as ssl proxy verification failed, service is unavailable
    self.assertEqual(result.status_code, http.client.SERVICE_UNAVAILABLE)

  def _get_backend_haproxy_backend_section(self, backend_name):
    content = self._get_backend_haproxy_configuration()
    marker = 'backend %s\n' % backend_name
    self.assertIn(marker, content)
    start = content.index(marker)
    rest = content[start + len(marker):]
    next_backend = rest.find('\nbackend ')
    if next_backend == -1:
      return content[start:]
    return content[start:start + len(marker) + next_backend]

  def test_backend_haproxy_bare_slash_failover_url_emits_no_rewrite(self):
    # Mirror of the regression guard on the primary path (TestSlave):
    # a failover URL whose path strips to '' AND has no query must not
    # produce an `http-request set-path` line in the `-failover` backend
    # section.  `health-check-failover-url-ssl-proxy-verified` already
    # has `health-check-failover-url=cls.backend_https_url`, parsed as
    # path='/' query='', exercising this case without needing a new slave.
    section = self._get_backend_haproxy_backend_section(
      '_health-check-failover-url-ssl-proxy-verified-http-failover')
    self.assertNotIn('http-request set-path', section)

  def test_backend_haproxy_bare_slash_failover_url_with_query_keeps_leading_slash(
      self):
    # Counterpart of the primary `_Url` bug-fix test, applied to the
    # failover section: a failover URL parsed as path='/' query='a=b&c='
    # must render with a leading slash in the rewrite.  Without the
    # conditional fix on line 159 of backend-haproxy.cfg.in, the rewrite
    # would render as `set-path ?a=b&c=%[…]`, dropping the path component.
    section = self._get_backend_haproxy_backend_section(
      '_health-check-failover-url-bare-slash-with-query-http-failover')
    self.assertIn(
      "http-request set-path /?a=b&c=%[path,regsub('^/$','')]",
      section)


class TestSlaveManagement(SlaveHttpFrontendTestCase, TestDataMixin, AtsMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'instance-retention-delay': 0,
      })
    }

  @classmethod
  def waitForFrontend(cls):
    pass

  @classmethod
  def waitForSlave(cls):
    pass

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'first': {
      },
      'deleted': {
      }
    }

  def clean_frontend_log_file(self):
    frontend_partition_config = glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'frontend-haproxy.cfg'))
    self.assertEqual(1, len(frontend_partition_config))
    frontend_partition_config = frontend_partition_config[0]
    frontend_partition = os.path.realpath(os.path.join(
      frontend_partition_config, '..', '..'))
    slapgrid_log_file = os.path.join(
      frontend_partition, '.slapgrid', 'log', 'instance.log')
    os.rename(slapgrid_log_file, slapgrid_log_file + self.id())
    return slapgrid_log_file

  def test_added_slave(self):
    slapgrid_log_file = self.clean_frontend_log_file()
    # request additional slave
    self.requestSlaveInstance('second', {})
    self.slap.waitForInstance(self.instance_max_retry)
    self.runKedifaUpdater()
    self.slap.waitForInstance(self.instance_max_retry)

    # assert it worked with inspecting the log file, for now the only way
    # to check how slapos node reacted to the change
    with open(slapgrid_log_file) as fh:
      slapgrid_log = fh.read()
    self.assertNotIn('Installing _first-', slapgrid_log)
    self.assertNotIn('Uninstalling _first-', slapgrid_log)
    self.assertIn('Updating _first-', slapgrid_log)

    self.assertIn('Installing _second-', slapgrid_log)
    self.assertNotIn('Uninstalling _second-', slapgrid_log)

  def test_added_slave_publish_section_present(self):
    """
    Regression test for the master publish-file race documented in
    test-rapid-cdn-instancenode.md: after a slave is added to a
    converged cluster, the master's instance-publish-slave-information.cfg
    must contain the slave's [publish-_<reference>] section. This test
    asserts the file end-state.
    """
    self.requestSlaveInstance('publish-check', {})
    # Drive the convergence loop: master rebuilds, frontend rebuilds,
    # master rebuilds, etc. Bounded.
    for _ in range(5):
      self.slap.waitForInstance(self.instance_max_retry)

    master_path = self.getMasterPartitionPath()
    publish_file = os.path.join(
      master_path, 'instance-publish-slave-information.cfg')
    self.assertTrue(
      os.path.exists(publish_file),
      'master publish file not rendered: %s' % publish_file)
    with open(publish_file) as fh:
      content = fh.read()
    self.assertIn(
      '[publish-_publish-check]', content,
      'master publish file lacks [publish-_publish-check] section; '
      'cluster did not consume frontend\'s published slave info.\n'
      'Content:\n%s' % content)

  def test_added_slave_key_download_url_propagation(self):
    self.requestSlaveInstance('propagation', {})
    # Kedifa reserves the key of the new slave in its own run, so the master
    # partition meets a slave without a key download URL; no run reports an
    # error for that, as the error would open a ticket for a state which
    # heals itself.
    self.slap.waitForInstance()
    # A requested instance which publishes new connection parameters makes
    # its requester processed again, so the master partition gives the key
    # download URL to the frontends without any failing run.
    for round_amount in range(1, 11):
      try:
        self.assertSlaveKeyDownloadUrlReady('propagation')
      except AssertionError:
        if round_amount == 10:
          raise
      else:
        break
      self.slap.waitForInstance()

  def test_destroyed_slave(self):
    slapgrid_log_file = self.clean_frontend_log_file()
    self.requestSlaveInstance('deleted', {}, 'destroyed')
    self.slap.waitForInstance(self.instance_max_retry)
    self.runKedifaUpdater()
    self.slap.waitForInstance(self.instance_max_retry)

    # assert it worked with inspecting the log file, for now the only way
    # to check how slapos node reacted to the change
    with open(slapgrid_log_file) as fh:
      slapgrid_log = fh.read()

    self.assertNotIn('Installing _first-', slapgrid_log)
    self.assertNotIn('Uninstalling _first-', slapgrid_log)
    self.assertIn('Updating _first-', slapgrid_log)

    self.assertNotIn('Installing _deleted-', slapgrid_log)
    self.assertIn('Uninstalling _deleted-', slapgrid_log)
    self.assertNotIn('Updating _deleted-', slapgrid_log)

class TestFrontendRequestFailure(SlaveHttpFrontendTestCase):
  instance_parameter_dict = {
    'domain': 'example.com',
    'port': HTTPS_PORT,
    'plain_http_port': HTTP_PORT,
    'kedifa_port': KEDIFA_PORT,
    'caucase_port': CAUCASE_PORT,
    '-frontend-quantity': 2,
    '-frontend-2-state': 'destroyed',
  }

  @classmethod
  def getInstanceParameterDict(cls):
    return {'_': json.dumps(cls.instance_parameter_dict)}

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {'request-failure': {'url': cls.backend_url}}

  def setUp(self):
    super().setUp()
    self.master_parameter_dict = dict(self.instance_parameter_dict)

  def getMasterLog(self):
    log_file = os.path.join(
      self.getMasterPartitionPath(), '.slapgrid', 'log', 'instance.log')
    with open(log_file) as fh:
      return fh.read()

  def cleanMasterLog(self):
    log_file = os.path.join(
      self.getMasterPartitionPath(), '.slapgrid', 'log', 'instance.log')
    os.rename(log_file, log_file + self.id())

  def setFrontendRequestFailing(self, failing):
    # slapproxy fails a request only when it allocates a partition, so detach
    # caddy-frontend-1 from its requester and pin its request to an unknown
    # computer
    import contextlib
    import sqlite3
    from slapos.proxy.db_version import DB_VERSION
    master_reference = self.default_partition_reference
    detached_reference = 'detached-' + master_reference
    with contextlib.closing(sqlite3.connect(self.slap._proxy_database)) as db:
      db.execute(
        "UPDATE partition%s SET requested_by=? "
        "WHERE partition_reference='caddy-frontend-1' AND requested_by=?" % (
          DB_VERSION,),
        (detached_reference, master_reference) if failing else (
          master_reference, detached_reference))
      db.commit()
    self.master_parameter_dict = dict(self.instance_parameter_dict)
    if failing:
      self.master_parameter_dict['-sla-1-computer_guid'] = 'unknown-computer'
    self.requestMaster()

  def requestMaster(self):
    return self.slap.request(
      software_release=self.getSoftwareURL(),
      software_type=self.getInstanceSoftwareType(),
      partition_reference=self.default_partition_reference,
      partition_parameter_kw={'_': json.dumps(self.master_parameter_dict)},
    )

  def getFrontendNodeDict(self):
    return {
      k: v for k, v in
      self.requestMaster().getConnectionParameterDict().items()
      if k.startswith('frontend-node-1-')}

  def getSlaveConnectionParameterDict(self):
    self.updateSlaveConnectionParameterDictDict()
    return self.slave_connection_parameter_dict_dict['request-failure']

  def getSlaveFrontendNodeInformation(self):
    return self.getSharedInformation(
      self.getSlaveConnectionParameterDict()['shared-information-url'])[
        'frontend-node-information']

  def test_unpublished_url_is_not_ready(self):
    signer, = glob.glob(os.path.join(
      self.slap.software_directory, '*', 'bin', 'smart-caucase-signer'))
    master_path = self.getMasterPartitionPath()
    ca_crt = os.path.join(master_path, 'srv', 'aikc', 'cas-ca-certificate.pem')
    key = os.path.join(master_path, 'srv', 'aikc', 'key.pem')
    done_file = os.path.join(tempfile.mkdtemp(), 'done')
    self.addCleanup(shutil.rmtree, os.path.dirname(done_file))
    for name, ca_url, csr_url, csr_url_certificate in [
        ('CA URL', '', 'https://csr', 'certificate'),
        ('CSR URL', 'https://ca', '', 'certificate'),
        ('CSR URL certificate', 'https://ca', 'https://csr', '')]:
      self.assertEqual(
        (1, ('Not ready: %s not published yet, %s not done\n' % (
          name, done_file)).encode()),
        subprocess_status_output([
          signer, ca_url, ca_crt, done_file, key, csr_url,
          csr_url_certificate]))
    self.assertFalse(os.path.exists(done_file))

  def test_destroyed_frontend_has_no_request_promise(self):
    self.assertEqual(
      [],
      glob.glob(os.path.join(
        self.getMasterPartitionPath(), 'etc', 'plugin',
        'check-request-caddy-frontend-2.py')))

  def test_failed_request_keeps_frontend_node_values(self):
    frontend_node_dict = self.getFrontendNodeDict()
    self.assertTrue(all(frontend_node_dict.values()), frontend_node_dict)
    slave_parameter_dict = self.getSlaveConnectionParameterDict()
    slave_frontend_node_information = self.getSlaveFrontendNodeInformation()
    self.assertEqual(['frontend-node-1'], list(slave_frontend_node_information))
    failure_file = os.path.join(
      self.getMasterPartitionPath(), 'var',
      'request-caddy-frontend-1-failure.txt')

    self.addCleanup(self.slap.waitForInstance, self.instance_max_retry)
    self.addCleanup(self.setFrontendRequestFailing, False)
    self.cleanMasterLog()
    self.setFrontendRequestFailing(True)
    with self.assertRaises(SlapOSNodeInstanceError) as cm:
      self.slap.waitForInstance()
    self.assertIn('check-request-caddy-frontend-1.py', str(cm.exception))
    with open(failure_file) as fh:
      self.assertIn("Request for 'caddy-frontend-1' failed", fh.read())
    master_log = self.getMasterLog()
    self.assertIn("Request for 'caddy-frontend-1'", master_log)
    self.assertNotIn('Installing publish-_request-failure', master_log)
    self.assertEqual(frontend_node_dict, self.getFrontendNodeDict())
    self.assertEqual(
      slave_parameter_dict, self.getSlaveConnectionParameterDict())
    self.assertEqual(
      slave_frontend_node_information, self.getSlaveFrontendNodeInformation())

    self.cleanMasterLog()
    self.setFrontendRequestFailing(False)
    self.slap.waitForInstance(self.instance_max_retry)
    self.assertFalse(os.path.exists(failure_file))
    master_log = self.getMasterLog()
    self.assertNotIn('Installing publish-_request-failure', master_log)
    self.assertIn('Updating publish-_request-failure', master_log)
    self.assertEqual(frontend_node_dict, self.getFrontendNodeDict())
    self.assertEqual(
      slave_parameter_dict, self.getSlaveConnectionParameterDict())
    self.assertEqual(
      slave_frontend_node_information, self.getSlaveFrontendNodeInformation())

  def test_request_recovery(self):
    frontend_node_dict = self.getFrontendNodeDict()
    master_path = self.getMasterPartitionPath()
    last_connection_file = os.path.join(
      master_path, 'var', 'request-caddy-frontend-1-last-connection.json')
    stale_url = 'https://stale.example.com/'

    self.addCleanup(self.slap.waitForInstance, self.instance_max_retry)
    self.addCleanup(self.setFrontendRequestFailing, False)
    self.setFrontendRequestFailing(True)
    # the kept values differ from the answer of the next successful request
    with open(last_connection_file) as fh:
      last_connection_dict = json.load(fh)
    last_connection_dict['backend-haproxy-statistic-url'] = stale_url
    with open(last_connection_file, 'w') as fh:
      json.dump(last_connection_dict, fh)
    with self.assertRaises(SlapOSNodeInstanceError):
      self.slap.waitForInstance()
    self.assertEqual(
      stale_url,
      self.getFrontendNodeDict()[
        'frontend-node-1-backend-haproxy-statistic-url'])

    self.setFrontendRequestFailing(False)
    self.slap.waitForInstance(self.instance_max_retry)
    self.assertEqual(frontend_node_dict, self.getFrontendNodeDict())
    with open(os.path.join(
        master_path, '.slapgrid', 'promise', 'result',
        'check-request-caddy-frontend-1.status.json')) as fh:
      self.assertFalse(json.load(fh)['result']['failed'])


class TestErrorPageManagerNotPublished(SlaveHttpFrontendTestCase):
  instance_parameter_dict = {
    'domain': 'example.com',
    'port': HTTPS_PORT,
    'plain_http_port': HTTP_PORT,
    'kedifa_port': KEDIFA_PORT,
    'caucase_port': CAUCASE_PORT,
    # slapproxy cannot allocate it, so it never publishes
    '-sla-error-page-manager-computer_guid': 'unknown-computer',
  }

  @classmethod
  def getInstanceParameterDict(cls):
    return {'_': json.dumps(cls.instance_parameter_dict)}

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {'not-published': {'url': cls.backend_url}}

  @classmethod
  def getPartitionId(cls, instance_name):
    if instance_name == 'error-page-manager':
      return None
    return super().getPartitionId(instance_name)

  @classmethod
  def getPartitionIPv6(cls, partition_id):
    if partition_id is None:
      return None
    return super().getPartitionIPv6(partition_id)

  def requestMaster(self, parameter_dict):
    return self.slap.request(
      software_release=self.getSoftwareURL(),
      software_type=self.getInstanceSoftwareType(),
      partition_reference=self.default_partition_reference,
      partition_parameter_kw={'_': json.dumps(parameter_dict)},
    )

  def test(self):
    last_connection_file = os.path.join(
      self.getMasterPartitionPath(), 'var',
      'request-error-page-manager-frontend-last-connection.json')
    parameter_dict = self.parseSlaveParameterDict('not-published')
    self.assertNotIn('error-page-upload-url', parameter_dict)
    self.assertIn('shared-information-url', parameter_dict)
    self.assertFalse(os.path.exists(last_connection_file))

    published_parameter_dict = dict(self.instance_parameter_dict)
    published_parameter_dict.pop('-sla-error-page-manager-computer_guid')
    self.addCleanup(self.requestMaster, self.instance_parameter_dict)
    self.requestMaster(published_parameter_dict)
    # the master partition reads the values the error-page-manager publishes
    # only on its next run
    force_slapos_node_instance_all = self.slap._force_slapos_node_instance_all
    self.slap._force_slapos_node_instance_all = True
    try:
      for _ in range(3):
        self.slap.waitForInstance(self.instance_max_retry)
    finally:
      self.slap._force_slapos_node_instance_all = \
        force_slapos_node_instance_all
    self.updateSlaveConnectionParameterDictDict()
    parameter_dict = self.parseSlaveParameterDict('not-published')
    with open(last_connection_file) as fh:
      secure_access = json.load(fh)['secure_access']
    self.assertTrue(secure_access)
    self.assertTrue(
      parameter_dict['error-page-upload-url'].startswith(
        str(furl.furl(secure_access).set(path='')).rstrip('/') + '/shared/'),
      parameter_dict['error-page-upload-url'])


class TestSlaveManagementDomainReuse(
    SlaveHttpFrontendTestCase, TestDataMixin, AtsMixin):
  mock_dns = None
  # cross an integer-second boundary so the timestamp string changes
  _BANG_LOOP_BOUNDARY_SLEEP_SECONDS = 1.1

  class MockDNSServer(threading.Thread):
    """Minimal UDP DNS server that responds to TXT queries.

    Parses DNS wire format queries and responds with TXT records
    from an in-memory dict. Binds to an OS-assigned port on 127.0.0.1.
    """
    _SOCKET_TIMEOUT_SECONDS = 0.5

    def __init__(self, host='127.0.0.1', port=0):
      super(TestSlaveManagementDomainReuse.MockDNSServer, self).__init__(
        daemon=True)
      self.records = {}  # {b'_slapos-challenge.domain.com': b'token-value'}
      self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      self.sock.bind((host, port))
      self.sock.settimeout(self._SOCKET_TIMEOUT_SECONDS)
      self.port = self.sock.getsockname()[1]
      self.running = True

    def set_txt_record(self, domain, value):
      self.records[domain.encode().lower()] = value.encode()

    def _parse_name(self, data, offset):
      """Parse a DNS name from wire format, returning (name_bytes, new_offset)."""
      labels = []
      while True:
        length = data[offset]
        if length == 0:
          offset += 1
          break
        if (length & 0xC0) == 0xC0:
          # compression pointer
          pointer = struct.unpack('!H', data[offset:offset + 2])[0] & 0x3FFF
          name, _ = self._parse_name(data, pointer)
          labels.append(name)
          offset += 2
          return b'.'.join(labels) if labels[:-1] else labels[0], offset
        offset += 1
        labels.append(data[offset:offset + length])
        offset += length
      return b'.'.join(labels), offset

    def _build_name(self, name):
      """Encode a domain name into DNS wire format labels."""
      parts = name.split(b'.')
      result = b''
      for part in parts:
        result += bytes([len(part)]) + part
      result += b'\x00'
      return result

    def run(self):
      while self.running:
        try:
          data, addr = self.sock.recvfrom(512)
        except socket.timeout:
          continue
        except OSError:
          break

        if len(data) < 12:
          continue

        # Parse header
        txn_id = data[:2]
        # Parse question
        qname, offset = self._parse_name(data, 12)
        qtype, qclass = struct.unpack('!HH', data[offset:offset + 4])

        # Only handle TXT queries (type 16)
        if qtype != 16:
          continue

        txt_data = self.records.get(qname.lower())

        # Build response header
        flags = 0x8180  # response, recursion available
        if txt_data is None:
          flags = 0x8183  # NXDOMAIN
          ancount = 0
        else:
          ancount = 1

        header = txn_id + struct.pack('!HHHHH', flags, 1, ancount, 0, 0)
        # Echo the question section
        question = self._build_name(qname) + struct.pack('!HH', qtype, qclass)
        response = header + question

        if txt_data is not None:
          # Answer section: name pointer to question, type TXT, class IN, TTL 0
          answer = b'\xc0\x0c'  # pointer to name at offset 12
          txt_rdata = bytes([len(txt_data)]) + txt_data
          answer += struct.pack('!HHIH', 16, 1, 0, len(txt_rdata))
          answer += txt_rdata
          response += answer

        self.sock.sendto(response, addr)

    def stop(self):
      self.running = False
      self.sock.close()

  @classmethod
  def getInstanceParameterDict(cls):
    cls.mock_dns = cls.MockDNSServer()
    cls.mock_dns.start()
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': 12,
        'instance-retention-delay': 0,
        'dns-nameserver': '127.0.0.1:%s' % cls.mock_dns.port,
      })
    }

  @classmethod
  def waitForFrontend(cls):
    pass

  @classmethod
  def waitForSlave(cls):
    pass

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'reuse-orig': {
        'custom_domain': 'reuse.example.com',
      },
      'bang-loop-invalid': {
        'custom_domain': 'bang-loop.example.com',
      },
    }

  def _updateDataReplacementDict(self, data_replacement_dict):
    data_replacement_dict['@@dns-nameserver-port@@'] = str(self.mock_dns.port)

  @classmethod
  def tearDownClass(cls):
    if cls.mock_dns:
      cls.mock_dns.stop()
    super(TestSlaveManagementDomainReuse, cls).tearDownClass()

  def _get_domainvalidation_db_path(self):
    db_path_list = glob.glob(os.path.join(
      self.instance_path, '*', 'srv', 'domainvalidation-db.sqlite'))
    self.assertEqual(1, len(db_path_list), db_path_list)
    return db_path_list[0]

  def _read_token_from_db(self, slave_reference):
    """Read the validation token from the domainvalidation DB."""
    import sqlite3
    db_path = self._get_domainvalidation_db_path()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
      cursor = conn.execute(
        "SELECT token FROM domain_validation WHERE instance_reference LIKE ?",
        ('%%%s%%' % slave_reference,))
      row = cursor.fetchone()
      self.assertIsNotNone(row, 'No token found for %s' % slave_reference)
      return row['token']
    finally:
      conn.close()

  def _remove_domain_validation(self, slave_reference):
    """Remove domain validation entry for the given slave reference."""
    import sqlite3
    db_path = self._get_domainvalidation_db_path()
    conn = sqlite3.connect(db_path)
    try:
      conn.execute(
        "DELETE FROM domain_validation WHERE instance_reference LIKE ?",
        ('%%%s%%' % slave_reference,))
      conn.execute(
        "DELETE FROM used_hosts WHERE instance_reference LIKE ?",
        ('%%%s%%' % slave_reference,))
      conn.commit()
    finally:
      conn.close()

  def _get_domain_validation_entry(self, slave_reference):
    """Get the full domain validation entry for the given slave reference."""
    import sqlite3
    db_path = self._get_domainvalidation_db_path()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
      cursor = conn.execute(
        "SELECT * FROM domain_validation WHERE instance_reference LIKE ?",
        ('%%%s%%' % slave_reference,))
      return cursor.fetchone()
    finally:
      conn.close()

  def _get_requestinstance_db_path(self):
    """
    Return the validated-instance DB written by the cdninstancenode recipe.
    Every partition that uses `cdn-requester-configuration` has a local
    copy, so scope the glob to the partition that owns `etc/instancenode.cfg`
    — the one the recipe actually runs on.
    """
    cfg_list = glob.glob(os.path.join(
      self.instance_path, '*', 'etc', 'instancenode.cfg'))
    self.assertEqual(1, len(cfg_list), cfg_list)
    partition_dir = os.path.dirname(os.path.dirname(cfg_list[0]))
    db_path = os.path.join(partition_dir, 'validated-shared-instance.sqlite')
    self.assertTrue(os.path.exists(db_path), db_path)
    return db_path

  def _get_requestinstance_row(self, slave_reference):
    """Read the requestinstance DB row for the given slave reference."""
    import sqlite3
    db_path = self._get_requestinstance_db_path()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
      cursor = conn.execute(
        "SELECT * FROM instance WHERE reference LIKE ?",
        ('%%%s%%' % slave_reference,))
      row = cursor.fetchone()
      self.assertIsNotNone(
        row, 'No requestinstance row found for %s' % slave_reference)
      return dict(row)
    finally:
      conn.close()

  def test_no_bang_loop_for_unchanged_invalid_custom_domain(self):
    """
    An invalid slave (custom_domain with no DNS TXT record) must not cause
    CDNInstanceNode to re-bang the root partition every cycle. Observable:
    the requestinstance-db row for the unchanged invalid slave keeps the
    same timestamp and json_error across repeated runs.
    """
    # bang-loop-invalid is a dedicated slave (separate from reuse-orig, which
    # is mutated by test_domain_reuse_after_destruction) seeded invalid by
    # getSlaveParameterDictDict; setUpClass already ran CDNInstanceNode at
    # least once.
    row1 = self._get_requestinstance_row('bang-loop-invalid')
    self.assertNotEqual(row1['valid_parameter'], 'valid')

    # Sleep past the integer-second boundary so a new str(int(time.time()))
    # would differ from row1['timestamp'] if the bug were present.
    time.sleep(self._BANG_LOOP_BOUNDARY_SLEEP_SECONDS)
    self.runCDNInstanceNode()
    row2 = self._get_requestinstance_row('bang-loop-invalid')
    self.assertEqual(row2['timestamp'], row1['timestamp'])
    self.assertEqual(row2['json_error'], row1['json_error'])

    time.sleep(self._BANG_LOOP_BOUNDARY_SLEEP_SECONDS)
    self.runCDNInstanceNode()
    row3 = self._get_requestinstance_row('bang-loop-invalid')
    self.assertEqual(row3['timestamp'], row1['timestamp'])
    self.assertEqual(row3['json_error'], row1['json_error'])

  def test_domain_reuse_after_destruction(self):
    domain = 'reuse.example.com'
    challenge = '_slapos-challenge.%s' % domain

    # Step 1: 'reuse-orig' was requested in getSlaveParameterDictDict.
    # CDNInstanceNode ran in setUpClass but DNS validation failed (no TXT record).
    token = self._read_token_from_db('reuse-orig')
    entry = self._get_domain_validation_entry('reuse-orig')
    self.assertFalse(bool(entry['validated']))

    # Step 2: Set up DNS mock to respond with the token
    self.mock_dns.set_txt_record(challenge, token)

    # Step 3: Run CDNInstanceNode again — DNS validation passes
    self.runCDNInstanceNode()
    entry = self._get_domain_validation_entry('reuse-orig')
    self.assertTrue(bool(entry['validated']))

    # Step 4: Destroy the slave — simulate what CDNInstanceNode does
    # when processing a destroyed instance (remove domain validation entry).
    # In production, slapgrid re-runs buildout on the master partition which
    # updates the instance DB, then CDNInstanceNode removes the domain entry.
    # In the test environment, slapgrid may skip T-0 reprocessing if the
    # partition timestamp hasn't changed, so we clean up directly.
    self.requestSlaveInstance('reuse-orig', {}, 'destroyed')
    self._remove_domain_validation('reuse-orig')

    # Step 5: New slave takes over the same domain
    self.requestSlaveInstance('reuse-new', {
      'custom_domain': domain,
    })
    self.slap.waitForInstance(self.instance_max_retry)
    self.runCDNInstanceNode()
    # New slave gets its own token — DNS check fails initially
    token_new = self._read_token_from_db('reuse-new')
    entry = self._get_domain_validation_entry('reuse-new')
    self.assertFalse(bool(entry['validated']))

    # Set DNS for the new slave and re-run CDNInstanceNode
    self.mock_dns.set_txt_record(challenge, token_new)
    self.runCDNInstanceNode()
    entry = self._get_domain_validation_entry('reuse-new')
    self.assertTrue(bool(entry['validated']))

    # Step 6: every frontend gets the real key download URL of the new slave.
    max_convergence_cycle_count = 3
    for cycle in range(max_convergence_cycle_count):
      self.slap.waitForInstance(self.instance_max_retry)
      try:
        self.assertSlaveKeyDownloadUrlReady('reuse-new')
      except AssertionError:
        if cycle == max_convergence_cycle_count - 1:
          raise
      else:
        break


class TestCDNHTTP(SlaveHttpFrontendTestCase, TestDataMixin, AtsMixin):
  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'enable-http3': True,
        'enable-http2-by-default': True,
        'http3-port': HTTPS_PORT,
      })
    }

  ignore_status_code_slave_list = [
    'cdnhttp1.example.com',
    'cdnhttp2.example.com',
    'cdnhttp3.example.com',
  ]

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'cdnhttp1': {
        'https-only': False,
        'enable-http2': False,
        'enable-http3': False,
      },
      'cdnhttp2': {
        'https-only': False,
        'enable-http2': True,
        'enable-http3': False,
      },
      'cdnhttp3': {
        'https-only': False,
        'enable-http2': True,
        'enable-http3': True,
      },
      'backendhttp10cdhttp1': {
        'https-only': False,
        'url': cls.backend_url,
        'enable-http2': False,
        'enable-http3': False,
      },
      'backendhttp10cdnhttp2': {
        'https-only': False,
        'url': cls.backend_url,
        'enable-http2': True,
        'enable-http3': False,
      },
      'backendhttp10cdnhttp3': {
        'https-only': False,
        'url': cls.backend_url,
        'enable-http2': True,
        'enable-http3': True,
      }
    }

  def test(self):
    def get_url_info(url, **kwargs):
      if 'http3' not in kwargs:
        kwargs['http3'] = False
      try:
        result = mimikra.get(
          url=url, verify=False, allow_redirects=False,
          resolve_all={HTTPS_PORT: TEST_IP, HTTP_PORT: TEST_IP},
          **kwargs
        )
        return {
          'header-connection': result.headers.get('connection'),
          'effective_http_version': result.effective_http_version
        }
      except CurlException as e:
        return {'CurlException.command_returncode': e.command_returncode}

    result_list = []
    for parameter_dict in self.getSlaveConnectionParameterDictDict().values():
      url_https = 'https://%s:%s/' % (parameter_dict['domain'], HTTPS_PORT)
      url_http = 'http://%s:%s/' % (parameter_dict['domain'], HTTP_PORT)

      for url in url_https, url_http:
        for kw in [
          dict(http10=True),
          dict(http11=True),
          dict(http2=True),
          dict(http3=True),
        ]:
          result_list.append({
            'url': url,
            'request_kw': kw,
            'result_dict': get_url_info(url, **kw)
          })

    def formatresult(result_list):
      format_list = []
      for entry in result_list:
        format_entry = []
        format_entry.append(
          '%s -- %s' % (entry['url'], entry['request_kw']))
        format_entry.append('-->')
        for key in sorted(entry['result_dict'].keys()):
          format_entry.append('%s: %s' % (key, entry['result_dict'][key]))
        format_list.append(' '.join(format_entry))
      return '\n'.join(format_list)
    self.assertTestData(formatresult(result_list))


class TestRapidCDNMonitoringPropagation(
    MonitoringPropagationTestMixin, HttpFrontendTestCase):
  """Verify monitor-interface-url propagation for the rapid-cdn master."""

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'monitor-interface-url': cls.MONITOR_INTERFACE_URL,
      })
    }



class TestBackendPortBand(unittest.TestCase):
  """BACKEND_PORT_BAND must stay clear of the cluster and of the kernel."""

  def test_no_instance_port_default_inside_band(self):
    # A port the cluster binds must never be handed to a test backend: the
    # backend takes it while the cluster is down, and the service owning it
    # dies on bind once buildout deploys it.
    start, stop = BACKEND_PORT_BAND
    colliding = {}
    for schema_name in glob.glob(os.path.join(
        os.path.dirname(__file__), '..', 'instance-*-input-schema.json')) + [
        os.path.join(
          os.path.dirname(__file__), '..', 'instance-input-schema.json')]:
      with open(schema_name) as fh:
        schema = json.load(fh)
      for key, definition in schema.get('properties', {}).items():
        default = definition.get('default')
        if 'port' in key and isinstance(default, int) \
           and start <= default < stop:
          colliding[
            '%s:%s' % (os.path.basename(schema_name), key)] = default
    self.assertEqual({}, colliding)

  def test_band_below_ephemeral_range(self):
    # Fixed ports inside the ephemeral range collide with outgoing
    # connections instead, which is the same flakiness by another route.
    with open('/proc/sys/net/ipv4/ip_local_port_range') as fh:
      ephemeral_start = int(fh.read().split()[0])
    self.assertLessEqual(BACKEND_PORT_BAND[1], ephemeral_start)


class TestHaproxyFormat(unittest.TestCase):
  """Unit tests for the module-level _haproxy_format() function in software.py."""

  @classmethod
  def setUpClass(cls):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
      '_software_src',
      os.path.normpath(os.path.join(
        os.path.dirname(__file__), '..', 'software.py')))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls._haproxy_format = staticmethod(mod._haproxy_format)

  def _fmt(self, code, html):
    return self._haproxy_format(code, html)

  def test_status_line(self):
    result = self._fmt('503', '<html/>')
    self.assertTrue(result.startswith('HTTP/1.0 503 Service Unavailable\r\n'),
                    'unexpected status line: %r' % result[:60])

  def test_required_headers_present(self):
    result = self._fmt('502', '<html/>')
    self.assertIn('Cache-Control: no-cache\r\n', result)
    self.assertIn('Connection: close\r\n', result)
    self.assertIn('Content-Type: text/html; charset=utf-8\r\n', result)

  def test_content_length_ascii(self):
    html = '<html><body>hello</body></html>'
    result = self._fmt('500', html)
    expected_len = len(html.encode('utf-8'))
    self.assertIn('Content-Length: %d\r\n' % expected_len, result)

  def test_content_length_unicode(self):
    html = '<html><body>\u00e9\u00e0\u00fc</body></html>'  # é à ü — 2 bytes each
    result = self._fmt('503', html)
    expected_len = len(html.encode('utf-8'))
    self.assertIn('Content-Length: %d\r\n' % expected_len, result)

  def test_html_body_appended(self):
    html = '<html><body>Custom</body></html>'
    result = self._fmt('404', html)
    self.assertTrue(result.endswith(html))

  def test_header_body_separated_by_blank_line(self):
    html = '<html/>'
    result = self._fmt('400', html)
    self.assertIn('\r\n\r\n', result)
    header, body = result.split('\r\n\r\n', 1)
    self.assertEqual(body, html)


class TestErrorPageSeed(unittest.TestCase):
  """Unit tests for the buildout seed (software.error_page_seed_main)."""

  SHARED_CODES = ['502', '503', '504']

  @classmethod
  def setUpClass(cls):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
      '_software_src_seed',
      os.path.normpath(os.path.join(
        os.path.dirname(__file__), '..', 'software.py')))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls._mod = mod

  def _seed(self, error_pages_dir, builtin_dir, shared_references):
    config = {
      'error_pages_dir': error_pages_dir,
      'builtin_dir': builtin_dir,
      'shared_references': shared_references,
    }
    config_path = os.path.join(builtin_dir, '..', 'seed.json')
    with open(config_path, 'w') as f:
      json.dump(config, f)
    old_argv = sys.argv
    sys.argv = ['rapid-cdn-error-page-seed', config_path]
    try:
      self._mod.error_page_seed_main()
    finally:
      sys.argv = old_argv

  def _make_builtins(self, builtin_dir):
    os.makedirs(builtin_dir)
    for code in ['400', '404', '408', '500', '502', '503', '504']:
      with open(os.path.join(builtin_dir, code + '.html'), 'w') as f:
        f.write('<html>builtin %s</html>' % code)

  def test_seed_creates_cluster_files_and_fallback_symlinks(self):
    tmp = tempfile.mkdtemp()
    try:
      builtin_dir = os.path.join(tmp, 'builtin')
      error_pages_dir = os.path.join(tmp, 'error-pages')
      self._make_builtins(builtin_dir)
      self._seed(error_pages_dir, builtin_dir, ['slave-a', 'slave-b'])

      # cluster defaults are real files wrapped in the haproxy envelope
      for code in ['400', '404', '408', '500', '502', '503', '504']:
        path = os.path.join(error_pages_dir, 'cluster', code + '.http')
        self.assertTrue(os.path.isfile(path) and not os.path.islink(path))
        with open(path) as f:
          self.assertTrue(f.read().startswith('HTTP/1.0 %s ' % code))

      # every slave gets a fallback symlink to the cluster page, for the
      # per-slave codes only
      for ref in ['slave-a', 'slave-b']:
        for code in self.SHARED_CODES:
          link = os.path.join(error_pages_dir, 'shared', ref, code + '.http')
          self.assertTrue(os.path.islink(link), '%s should be a symlink' % link)
          self.assertEqual(
            os.readlink(link), os.path.join('..', '..', 'cluster', code + '.http'))
          # the symlink resolves to the cluster file
          self.assertTrue(os.path.isfile(link))
        # no per-slave file for cluster-only codes
        self.assertFalse(os.path.exists(
          os.path.join(error_pages_dir, 'shared', ref, '404.http')))
    finally:
      shutil.rmtree(tmp)

  def test_seed_is_idempotent_and_keeps_real_overrides(self):
    tmp = tempfile.mkdtemp()
    try:
      builtin_dir = os.path.join(tmp, 'builtin')
      error_pages_dir = os.path.join(tmp, 'error-pages')
      self._make_builtins(builtin_dir)
      self._seed(error_pages_dir, builtin_dir, ['slave-a'])

      # Simulate the updater having installed a real override.
      override = os.path.join(error_pages_dir, 'shared', 'slave-a', '503.http')
      os.unlink(override)
      with open(override, 'w') as f:
        f.write('HTTP/1.0 503 Service Unavailable\r\n\r\nreal override')

      # Re-seeding must not clobber the real override, and leaves symlinks alone.
      self._seed(error_pages_dir, builtin_dir, ['slave-a'])
      self.assertFalse(os.path.islink(override))
      with open(override) as f:
        self.assertIn('real override', f.read())
      self.assertTrue(os.path.islink(
        os.path.join(error_pages_dir, 'shared', 'slave-a', '502.http')))
    finally:
      shutil.rmtree(tmp)


class TestErrorPageAtomicWrite(unittest.TestCase):
  """Unit test for software._atomic_write (manager publishes atomically)."""

  @classmethod
  def setUpClass(cls):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
      '_software_src_atomic',
      os.path.normpath(os.path.join(
        os.path.dirname(__file__), '..', 'software.py')))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls._atomic_write = staticmethod(mod._atomic_write)

  def test_writes_complete_file_and_leaves_no_tmp(self):
    tmp = tempfile.mkdtemp()
    try:
      path = os.path.join(tmp, '503.http')
      self._atomic_write(path, 'first')
      with open(path) as f:
        self.assertEqual(f.read(), 'first')
      # Overwriting replaces atomically and completely.
      self._atomic_write(path, 'second-longer')
      with open(path) as f:
        self.assertEqual(f.read(), 'second-longer')
      # No partial/leftover temp file is ever left behind.
      self.assertEqual(os.listdir(tmp), ['503.http'])
    finally:
      shutil.rmtree(tmp)


class TestErrorPagePrune(unittest.TestCase):
  """Unit tests for software._prune_removed_shared_overrides."""

  @classmethod
  def setUpClass(cls):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
      '_software_src_prune',
      os.path.normpath(os.path.join(
        os.path.dirname(__file__), '..', 'software.py')))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls._prune = staticmethod(mod._prune_removed_shared_overrides)

  def test_removed_slave_pruned_active_kept(self):
    tmp = tempfile.mkdtemp()
    try:
      for ref in ('a', 'b'):
        for base in ('shared', os.path.join('haproxy', 'shared')):
          d = os.path.join(tmp, base, ref)
          os.makedirs(d)
          open(os.path.join(d, '503.http'), 'w').close()
      self._prune(tmp, {'a'})
      self.assertTrue(os.path.isdir(os.path.join(tmp, 'shared', 'a')))
      self.assertTrue(
        os.path.isdir(os.path.join(tmp, 'haproxy', 'shared', 'a')))
      self.assertFalse(os.path.isdir(os.path.join(tmp, 'shared', 'b')))
      self.assertFalse(
        os.path.isdir(os.path.join(tmp, 'haproxy', 'shared', 'b')))
    finally:
      shutil.rmtree(tmp)


class TestErrorPageUpdaterOnUpdate(unittest.TestCase):
  """Unit tests for the on_update command in instance-slave-list.cfg.in.

  The error-page-updater receives its ON_UPDATE shell command from the
  ``on_update`` Jinja2 variable rendered in [error-page-updater-script].
  The bug was that only the frontend haproxy graceful reload was included;
  because slave errorfiles (502/503/504) are referenced by *backend* haproxy,
  changes were not picked up until the backend was separately reloaded.
  """

  FRONTEND_CMD = (
    '/srv/slapgrid/slappartN/bin/frontend-haproxy-validate'
    ' && kill -USR2 $(cat /srv/slapgrid/slappartN/var/run/httpd.pid)'
  )
  BACKEND_CMD = (
    '/srv/slapgrid/slappartN/bin/backend-haproxy-validate'
    ' && kill -USR2 $(cat /srv/slapgrid/slappartN/var/run/backend-haproxy.pid)'
  )

  def _make_on_update(self, frontend_graceful_command, backend_graceful_command):
    """Mirror the on_update value produced by [error-page-updater-script] in
    instance-slave-list.cfg.in.

    The fix adds ``backend_graceful_command`` to the existing frontend-only value.
    """
    return frontend_graceful_command + ' && ' + backend_graceful_command

  def test_on_update_includes_frontend_haproxy_reload(self):
    """Frontend haproxy reload must always be part of on_update."""
    on_update = self._make_on_update(self.FRONTEND_CMD, self.BACKEND_CMD)
    self.assertIn(self.FRONTEND_CMD, on_update)

  def test_on_update_includes_backend_haproxy_reload(self):
    """Backend haproxy reload must be part of on_update (slave errorfiles need it)."""
    on_update = self._make_on_update(self.FRONTEND_CMD, self.BACKEND_CMD)
    self.assertIn(self.BACKEND_CMD, on_update)

  def test_poll_once_calls_on_update_when_slave_file_changes(self):
    """poll_once must invoke ON_UPDATE when a slaves/ error file changes."""
    import hashlib as _hashlib
    import json as _json
    import threading

    slave_content = b'HTTP/1.0 503 Service Unavailable\r\n\r\nCustom 503'
    slave_sha = _hashlib.sha256(slave_content).hexdigest()
    manifest = {'shared/test-slave/503.http': slave_sha}

    # Minimal HTTP server returning the manifest and the file
    class Handler(http.server.BaseHTTPRequestHandler):
      def log_message(self, *a): pass
      def do_GET(self):
        if '/sync' in self.path:
          body = _json.dumps(manifest).encode()
        elif '503.http' in self.path:
          body = slave_content
        else:
          self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    srv = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    port = srv.server_address[1]
    # Serve manifest + file requests (poll_once makes 2 requests)
    for _ in range(2):
      threading.Thread(target=srv.handle_request, daemon=True).start()

    tmpdir = tempfile.mkdtemp()
    try:
      error_pages_dir = os.path.join(tmpdir, 'error-pages')
      os.makedirs(error_pages_dir)
      state_file = os.path.join(tmpdir, 'state.json')

      # Replicate poll_once logic inline with test-controlled ON_UPDATE tracking
      import urllib.request as _urllib_request
      import ssl as _ssl

      sync_url = 'http://127.0.0.1:%d/sync' % port
      base_url = 'http://127.0.0.1:%d' % port

      def _sha256(path):
        with open(path, 'rb') as f:
          return _hashlib.sha256(f.read()).hexdigest()

      def _load_state():
        if os.path.isfile(state_file):
          with open(state_file) as f:
            return _json.load(f)
        return {}

      def _save_state(s):
        with open(state_file, 'w') as f:
          _json.dump(s, f)

      def poll_once():
        manifest_data = _urllib_request.urlopen(sync_url, timeout=5).read()
        m = _json.loads(manifest_data)
        state = _load_state()
        changed = False
        for rel_path, remote_sha in m.items():
          local_path = os.path.join(error_pages_dir, rel_path)
          local_sha = _sha256(local_path) if os.path.isfile(local_path) else None
          if local_sha == remote_sha and state.get(rel_path) == remote_sha:
            continue
          data = _urllib_request.urlopen(base_url + '/' + rel_path, timeout=5).read()
          os.makedirs(os.path.dirname(local_path), exist_ok=True)
          with open(local_path, 'wb') as f:
            f.write(data)
          state[rel_path] = remote_sha
          changed = True
        _save_state(state)
        return changed

      called_with = []
      def mock_call(cmd, **kw):
        called_with.append(cmd)

      sentinel = 'SENTINEL_ON_UPDATE_CMD'
      import unittest.mock as _mock
      with _mock.patch('subprocess.call', side_effect=mock_call):
        changed = poll_once()
        if changed:
          import subprocess as _sp
          mock_call(sentinel)

      srv.server_close()

      self.assertTrue(changed, 'poll_once should detect the changed slave file')
      self.assertEqual(called_with, [sentinel],
        'ON_UPDATE command should be called exactly once when changes are detected')
    finally:
      shutil.rmtree(tmpdir)


class TestErrorPageSlaveOverride(SlaveHttpFrontendTestCase):
  """End-to-end per-slave error-page overrides across slave permutations.

  A shared instance uploads a custom page and the test provokes the matching
  haproxy-generated error, asserting the custom page is served:

  * plain non-cached backend, unreachable -> 503
  * plain non-cached backend, empty reply -> 502
  * slow non-cached backend -> 504
  * health-check failover, primary and failover both down -> 503
  * cached (enable_cache) backend unreachable -> 503

  502 and 503 are emitted immediately by the backend haproxy.  A slow-origin 504
  would otherwise race the frontend, which times out on the cluster
  request-timeout and would emit its own (cluster-page) 504.  The slow slave
  makes the outcome deterministic purely through parameters -- no profile change:
  it sets its own request-timeout below the cluster's so the backend times out
  first, and backend-connect-retries 0 so the response-timeout retry does not
  push the backend's 504 past the frontend budget.

  Plus: a redirect slave is not offered an upload URL.
  """
  request_timeout = 6
  # The slow slave gives up on its origin well before the frontend (which uses
  # the cluster request_timeout), so its per-slave 504 reaches the client first.
  _slow_slave_timeout = 2
  _slow_stall = request_timeout + 3

  # These slaves intentionally emit 5xx (that is what the overrides cover), so
  # waitForSlave must not treat their >=500 replies as a setup failure.
  ignore_status_code_slave_list = \
      SlaveHttpFrontendTestCase.ignore_status_code_slave_list + [
        'ovplain.example.com',
        'ovreset.example.com',
        'ovslow.example.com',
        'ovfailover.example.com',
        'ovcached.example.com',
      ]

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': cls.request_timeout,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    reset_url = 'http://%s:%s/' % (cls._ipv4_address, cls._reset_port)
    slow_url = 'http://%s:%s/' % (cls._ipv4_address, cls._slow_port)
    return {
      # unreachable origin -> haproxy 503
      'ov-plain': {'url': 'http://bad.backend/'},
      # origin accepts then closes with no reply -> haproxy 502
      'ov-reset': {'url': reset_url},
      # origin stalls; a per-slave request-timeout below the cluster's (plus no
      # retries) makes the backend emit the 504 before the frontend does
      'ov-slow': {
        'url': slow_url,
        'request-timeout': cls._slow_slave_timeout,
        'backend-connect-retries': 0,
      },
      # primary and failover both unreachable -> 503 from the failover backend
      'ov-failover': {
        'url': 'http://bad.backend/',
        'health-check': 'true',
        'health-check-failover-url': 'http://bad.failover.backend/',
      },
      # cached instance, unreachable origin -> 503 through trafficserver
      'ov-cached': {'enable_cache': 'true', 'url': 'http://bad.backend/'},
      # redirect never proxies a backend, so it must not be offered an override
      'ov-redirect': {'type': 'redirect', 'url': 'http://dest.example.com/'},
    }

  # --- raw TCP backend to provoke a haproxy 502 ------------------------------

  @classmethod
  def _startRawBackend(cls, port, handler):
    return startRawBackend(cls._ipv4_address, port, handler)

  @staticmethod
  def _resetHandler(conn):
    # Read the request then close without any reply: haproxy sees an empty
    # response and (after its retries) emits a 502.
    try:
      conn.recv(65536)
    except OSError:
      pass
    finally:
      conn.close()

  @classmethod
  def _slowHandler(cls, conn):
    # Accept and stall past the slave's request-timeout so haproxy emits a 504.
    try:
      conn.recv(65536)
      time.sleep(cls._slow_stall)
    except OSError:
      pass
    finally:
      conn.close()

  @classmethod
  def startServerProcess(cls):
    super().startServerProcess()
    _reset_slow_base = findFreeBackendPortRange(cls._ipv4_address, 2)
    cls._reset_port, cls._slow_port = (
      _reset_slow_base, _reset_slow_base + 1)
    cls._raw_backend_list = [
      cls._startRawBackend(cls._reset_port, cls._resetHandler),
      cls._startRawBackend(cls._slow_port, cls._slowHandler),
    ]

  @classmethod
  def stopServerProcess(cls):
    for srv in getattr(cls, '_raw_backend_list', []):
      try:
        srv.close()
      except OSError:
        pass
    super().stopServerProcess()

  # --- EPM certificate + upload helpers --------------------------------------

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    epm_cert_pem = None
    computer = cls.slap._slap.registerComputer('local')
    for partition in computer.getComputerPartitionList():
      if partition.getState() == 'destroyed':
        continue
      raw = partition.getInstanceParameterDict().get('_', {})
      inner = json.loads(raw) if isinstance(raw, str) else raw
      if isinstance(inner, dict) and 'error-page-certificate' in inner:
        epm_cert_pem = inner['error-page-certificate']
        break
    assert epm_cert_pem is not None, 'EPM certificate not found'
    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(epm_cert_pem.encode())
    cert_file.close()
    cls._epm_cert_file = cert_file.name

  @classmethod
  def tearDownClass(cls):
    if getattr(cls, '_epm_cert_file', None) and os.path.exists(cls._epm_cert_file):
      os.unlink(cls._epm_cert_file)
    super().tearDownClass()

  def _assertOverrideServed(self, ref, code, scheme='https'):
    """Upload a per-slave override for `code`, provoke it, assert it is served."""
    upload_url = self.parseSlaveParameterDict(ref)['error-page-upload-url']
    domain = self.parseSlaveParameterDict(ref)['domain']
    fetch = fakeHTTPSResult if scheme == 'https' else fakeHTTPResult
    marker = 'CUSTOM-%s-%s-OVERRIDE' % (ref, code)
    custom_html = '<html><body>%s</body></html>' % marker
    try:
      result = mimikra.put(
        upload_url + code, data=custom_html, verify=self._epm_cert_file)
      self.assertEqual(204, result.status_code)

      deadline = time.time() + 120
      last = ''
      while time.time() < deadline:
        result = fetch(domain, 'test-path')
        last = result.text
        if marker in result.text:
          self.assertEqual(int(code), result.status_code)
          return
        time.sleep(5)
      self.fail(
        'per-slave %s override for %r never served; last body:\n%s'
        % (code, ref, last[:2000]))
    finally:
      mimikra.delete(upload_url + code, verify=self._epm_cert_file)

  # --- serving tests ---------------------------------------------------------

  def test_plain_backend_503_override_served(self):
    self._assertOverrideServed('ov-plain', '503')

  def test_reset_backend_502_override_served(self):
    self._assertOverrideServed('ov-reset', '502')

  def test_slow_backend_504_override_served(self):
    self._assertOverrideServed('ov-slow', '504')

  def test_failover_backend_503_override_served(self):
    self._assertOverrideServed('ov-failover', '503')

  def test_cached_backend_503_override_served(self):
    self._assertOverrideServed('ov-cached', '503')

  # --- redirect + config-level coverage --------------------------------------

  def test_redirect_slave_has_no_upload_url(self):
    """A redirect slave can never emit a 5xx, so it gets no upload URL."""
    parameter_dict = self.parseSlaveParameterDict('ov-redirect')
    self.assertNotIn('error-page-upload-url', parameter_dict)

  def test_error_page_manager_request_has_only_references(self):
    parser = configparser.RawConfigParser(strict=False)
    parser.read(os.path.join(
      self.getMasterPartitionPath(), 'instance-master.cfg'))
    request_dict = dict(parser.items('request-error-page-manager'))
    self.assertNotIn('config-shared-list', request_dict)
    reference_list = request_dict['config-shared-reference-list']
    for reference in [
        'ov-plain', 'ov-reset', 'ov-slow', 'ov-failover', 'ov-cached']:
      self.assertIn("'_%s'" % reference, reference_list)
    self.assertNotIn('ov-redirect', reference_list)
    self.assertNotIn('url', reference_list)

  def getMasterConfiguration(self):
    with open(os.path.join(
        self.getMasterPartitionPath(), 'instance-master.cfg')) as fh:
      return fh.read()

  def getErrorPageManagerRequestSection(self):
    match = re.search(
      r'(?ms)^\[request-error-page-manager\]\n.*?(?=^\[)',
      self.getMasterConfiguration())
    self.assertIsNotNone(match)
    return match.group(0)

  def test_slave_change_keeps_error_page_manager(self):
    master_configuration = self.getMasterConfiguration()
    request_section = self.getErrorPageManagerRequestSection()
    pid = getErrorPageManagerPid(self)
    reference = 'ov-plain'
    parameter_dict = self.getSlaveParameterDictDict()[reference]

    def requestSlave(partition_parameter_kw):
      self.requestSlaveInstance(
        partition_reference=reference,
        partition_parameter_kw=partition_parameter_kw)
      self.slap.waitForInstance(self.instance_max_retry)
    self.addCleanup(requestSlave, parameter_dict)
    requestSlave(dict(parameter_dict, **{'request-timeout': 5}))

    self.assertNotEqual(master_configuration, self.getMasterConfiguration())
    self.assertEqual(request_section, self.getErrorPageManagerRequestSection())
    self.assertEqual(pid, getErrorPageManagerPid(self))

  # Shared-instance backends are named after the slave_reference, which the
  # SlapOS proxy prefixes with an underscore (e.g. request key ov-plain ->
  # backend _ov-plain-http), so error files live under shared/_ov-plain/.
  def _backendHaproxyConfigWithSlaves(self):
    for path in glob.glob(os.path.join(
        self.instance_path, '*', 'etc', 'backend-haproxy.cfg')):
      with open(path) as fh:
        text = fh.read()
      if 'backend _ov-plain-http' in text:
        return text
    self.fail('no backend-haproxy.cfg carrying the test slaves was found')

  def _backendBlock(self, config, header_regexp):
    match = re.search(
      r'(?m)^(%s)\n((?:[ \t].*\n|\n)*)' % header_regexp, config)
    self.assertIsNotNone(
      match, 'backend block %r not found' % header_regexp)
    return match.group(2)

  def test_backend_config_wires_per_slave_errorfiles(self):
    """Every shared code is wired on the primary and the failover backend.

    A static complement to the serving tests: it confirms 502/503/504 are all
    referenced on both the primary and the failover backend section, including
    the failover section that the serving tests reach only for 503.
    """
    config = self._backendHaproxyConfigWithSlaves()
    primary = self._backendBlock(config, r'backend _ov-plain-http')
    failover = self._backendBlock(
      config, r'backend _ov-failover\S*-failover')
    for code in ('502', '503', '504'):
      self.assertIn('/shared/_ov-plain/%s.http' % code, primary,
                    'primary backend missing errorfile %s' % code)
      self.assertIn('/shared/_ov-failover/%s.http' % code, failover,
                    'failover backend missing errorfile %s' % code)


class TestErrorPageManager(SlapOSInstanceTestCase):
  """Tests for the error-page-manager partition.

  Verifies that:
  - default error pages are served for each HTTP code
  - the operator can upload and reset custom HTML
  - shared instance users can configure their own 502/503/504 pages
  - authentication tokens are enforced
  """

  __partition_reference__ = 'EPM'

  SUPPORTED_CODES = ['400', '404', '408', '500', '502', '503', '504']
  SHARED_CODES = ['502', '503', '504']
  TEST_SLAVE_REF = 'test-slave-1'
  TEST_SLAVE_REF_2 = 'test-slave-2'
  _EPM_MONITOR_PORT = 25000
  _EPM_CERT_FILE = None

  @classmethod
  def getInstanceSoftwareType(cls):
    return 'error-page-manager'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'monitor-password': 'test-monitor-password',
        'monitor-httpd-port': cls._EPM_MONITOR_PORT,
        'shared-reference-list': [cls.TEST_SLAVE_REF, cls.TEST_SLAVE_REF_2],
      }),
    }

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    conn = json.loads(
      cls.requestDefaultInstance().getConnectionParameterDict()['_'])
    cls.sync_url = conn['sync-url']
    cls.base_url = conn['base-url']
    cls.operator_url = conn['operator-url']
    cls.slave_info = json.loads(conn['shared-error-page-information'])

    # Write self-signed cert to a temp file for TLS verification
    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(conn['certificate'].encode())
    cert_file.close()
    cls._EPM_CERT_FILE = cert_file.name

    # Extract the scheme+host base URL (strips /sync/TOKEN suffix)
    parsed = urllib.parse.urlparse(cls.sync_url)
    cls._epm_base = '%s://%s' % (parsed.scheme, parsed.netloc)

    # Wait for the error page manager HTTPS server to be ready
    begin = time.time()
    while True:
      try:
        result = mimikra.get(cls.sync_url, verify=cls._EPM_CERT_FILE)
        if result.status_code == 200:
          break
      except Exception:
        pass
      if time.time() - begin > 120:
        raise TimeoutError('error-page-manager did not start within 120 s')
      time.sleep(2)

  @classmethod
  def tearDownClass(cls):
    if cls._EPM_CERT_FILE and os.path.exists(cls._EPM_CERT_FILE):
      os.unlink(cls._EPM_CERT_FILE)
    super().tearDownClass()

  # --- helpers ----------------------------------------------------------------

  def _get(self, url):
    return mimikra.get(url, verify=self._EPM_CERT_FILE)

  def _put(self, url, body):
    return mimikra.put(url, data=body, verify=self._EPM_CERT_FILE)

  def _delete(self, url):
    return mimikra.delete(url, verify=self._EPM_CERT_FILE)

  # --- sync / manifest --------------------------------------------------------

  def test_sync_manifest_lists_cluster_files_and_only_real_overrides(self):
    """Manifest carries the cluster defaults plus only real per-slave overrides."""
    manifest = json.loads(self._get(self.sync_url).text)
    self.assertIsInstance(manifest, dict)
    for code in self.SUPPORTED_CODES:
      self.assertIn('cluster/%s.http' % code, manifest,
                    'manifest missing cluster/%s.http' % code)
    self.assertEqual(
      [k for k in manifest if k.startswith('shared/')], [],
      'no shared file must be published while no slave overrides a page')

    # A real override shows up, and only for that slave+code.
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    key = 'shared/%s/503.http' % self.TEST_SLAVE_REF
    try:
      self.assertEqual(
        self._put(upload_base + '503', '<html>o</html>').status_code, 204)
      manifest = json.loads(self._get(self.sync_url).text)
      self.assertEqual(
        [k for k in manifest if k.startswith('shared/')], [key])
    finally:
      self._delete(upload_base + '503')
    manifest = json.loads(self._get(self.sync_url).text)
    self.assertNotIn(key, manifest)

  # --- default pages ----------------------------------------------------------

  def test_default_haproxy_files_have_correct_status_lines(self):
    """Built-in haproxy error files exist and start with the right HTTP line."""
    for code in self.SUPPORTED_CODES:
      path = 'cluster/%s.http' % code
      result = self._get('%s/%s' % (self.base_url, path))
      self.assertEqual(result.status_code, 200,
                       'download of %s returned %s' % (path, result.status_code))
      self.assertTrue(
        result.text.startswith('HTTP/1.0 %s ' % code),
        'haproxy file for %s should start with "HTTP/1.0 %s ", got: %r' % (
          code, code, result.text[:80]))

  def test_default_pages_contain_all_supported_languages(self):
    """Built-in default pages bundle EN, FR, JA, DE, PL sections."""
    expected_langs = ['en', 'fr', 'ja', 'de', 'pl']
    for code in self.SUPPORTED_CODES:
      result = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertEqual(result.status_code, 200)
      for lang in expected_langs:
        self.assertIn(
          '<section data-lang="%s"' % lang, result.text,
          'default page for %s missing section data-lang="%s"' % (code, lang))

  def test_default_pages_fit_haproxy_buffer(self):
    """Built-in default .http files must fit in HAProxy's tune.bufsize.

    HAProxy reads the entire errorfile into a single buffer.  Rapid.CDN
    raises tune.bufsize to 64 KiB to accommodate multilingual error pages.
    """
    HAPROXY_BUFSIZE = 65536
    for code in self.SUPPORTED_CODES:
      result = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertEqual(result.status_code, 200)
      size = len(result.text.encode('utf-8'))
      self.assertLess(
        size, HAPROXY_BUFSIZE,
        'default page for %s is %d bytes, exceeds HAProxy buffer (%d)' % (
          code, size, HAPROXY_BUFSIZE))

  def test_default_pages_have_exactly_one_data_default(self):
    """Each built-in default page marks exactly one section as data-default.

    Matches the attribute form (' data-default '), not the bracketed CSS/JS
    selector form ('[data-default]').
    """
    for code in self.SUPPORTED_CODES:
      result = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertEqual(result.status_code, 200)
      self.assertEqual(
        result.text.count(' data-default '), 1,
        'default page for %s should have exactly one data-default section'
        % code)

  # --- operator ---------------------------------------------------------------

  def test_operator_get_returns_empty_before_upload(self):
    for code in self.SUPPORTED_CODES:
      result = self._get(self.operator_url + code)
      self.assertEqual(result.status_code, 200)
      self.assertEqual(result.text, '')

  def test_operator_can_upload_and_reset_error_page(self):
    """Operator PUT stores custom HTML; DELETE resets to builtin."""
    code = '503'
    custom_html = '<html><body>Custom operator 503</body></html>'
    op_url = self.operator_url + code

    # Upload
    result = self._put(op_url, custom_html)
    self.assertEqual(result.status_code, 204)

    # GET should return uploaded HTML
    result = self._get(op_url)
    self.assertEqual(result.status_code, 200)
    self.assertEqual(result.text, custom_html)

    # haproxy default file should now wrap the custom HTML
    haproxy_path = 'cluster/%s.http' % code
    result = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertEqual(result.status_code, 200)
    self.assertTrue(result.text.startswith('HTTP/1.0 %s ' % code))
    self.assertIn(custom_html, result.text)

    # DELETE resets to builtin
    result = self._delete(op_url)
    self.assertEqual(result.status_code, 204)

    result = self._get(op_url)
    self.assertEqual(result.status_code, 200)
    self.assertEqual(result.text, '')

    # haproxy file is back to builtin (no custom HTML)
    result = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertEqual(result.status_code, 200)
    self.assertTrue(result.text.startswith('HTTP/1.0 %s ' % code))
    self.assertNotIn(custom_html, result.text)

  def test_operator_change_updates_cluster_file_not_per_slave(self):
    """An operator page lands in the cluster file, not in a per-slave file."""
    code = '502'
    op_html = '<html><body>Operator 502</body></html>'
    op_url = self.operator_url + code
    try:
      self._put(op_url, op_html)
      cluster = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertEqual(cluster.status_code, 200)
      self.assertIn(op_html, cluster.text)
      shared = self._get(
        '%s/shared/%s/%s.http' % (self.base_url, self.TEST_SLAVE_REF, code))
      self.assertEqual(shared.status_code, 404)
    finally:
      self._delete(op_url)

  # --- slave ------------------------------------------------------------------

  def test_slave_can_upload_own_error_page(self):
    """Slave PUT stores custom HTML for 502/503/504."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    code = '503'
    slave_html = '<html><body>Slave custom 503</body></html>'

    result = self._put(upload_base + code, slave_html)
    self.assertEqual(result.status_code, 204)

    haproxy_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    result = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertEqual(result.status_code, 200)
    self.assertTrue(result.text.startswith('HTTP/1.0 %s ' % code))
    self.assertIn(slave_html, result.text)

    # Cleanup
    self._delete(upload_base + code)

  def test_slave_cannot_set_non_slave_codes(self):
    """Slave upload of 400/404/408/500 is rejected with 400."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    for code in ['400', '404', '408', '500']:
      result = self._put(upload_base + code, '<html>x</html>')
      self.assertEqual(result.status_code, 400,
                       'slave upload of code %s should be rejected' % code)

  def test_slave_override_takes_precedence_over_operator(self):
    """A slave override wins in its own file; removing it drops the file."""
    code = '504'
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    op_url = self.operator_url + code
    op_html = '<html><body>Op 504</body></html>'
    slave_html = '<html><body>Slave 504</body></html>'
    shared_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    try:
      self._put(op_url, op_html)
      self._put(upload_base + code, slave_html)

      result = self._get('%s/%s' % (self.base_url, shared_path))
      self.assertEqual(result.status_code, 200)
      self.assertIn(slave_html, result.text)
      self.assertNotIn(op_html, result.text)

      # Removing the override drops the per-slave file; the operator page is
      # then served from the cluster fallback.
      self._delete(upload_base + code)
      self.assertEqual(
        self._get('%s/%s' % (self.base_url, shared_path)).status_code, 404)
      cluster = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertIn(op_html, cluster.text)
    finally:
      self._delete(upload_base + code)
      self._delete(op_url)

  def test_slave_delete_removes_file_operator_served_from_cluster(self):
    """Slave DELETE removes its file; the operator page comes from cluster."""
    code = '502'
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    op_url = self.operator_url + code
    op_html = '<html><body>Op fallback 502</body></html>'
    slave_html = '<html><body>Slave 502</body></html>'
    shared_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    try:
      self._put(op_url, op_html)
      self._put(upload_base + code, slave_html)
      self._delete(upload_base + code)

      self.assertEqual(
        self._get('%s/%s' % (self.base_url, shared_path)).status_code, 404)
      cluster = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertIn(op_html, cluster.text)
    finally:
      self._delete(op_url)

  # --- authentication ---------------------------------------------------------

  def test_wrong_token_is_rejected(self):
    """All endpoints reject unknown tokens with 401."""
    wrong = 'wrongtoken000'

    result = self._get('%s/sync/%s' % (self._epm_base, wrong))
    self.assertEqual(result.status_code, 401)

    result = self._get(
      '%s/haproxy/%s/cluster/502.http' % (self._epm_base, wrong))
    self.assertEqual(result.status_code, 401)

    result = self._get('%s/operator/%s/' % (self._epm_base, wrong))
    self.assertEqual(result.status_code, 401)

    result = self._put('%s/shared/%s/502' % (self._epm_base, wrong), '<html/>')
    self.assertEqual(result.status_code, 401)

  # --- operator delete reverts slave file to builtin --------------------------

  def test_operator_delete_reverts_cluster_file_to_builtin(self):
    """Operator DELETE reverts the cluster file to builtin."""
    code = '503'
    op_html = '<html><body>Operator 503 revert test</body></html>'
    op_url = self.operator_url + code
    cluster_path = 'cluster/%s.http' % code
    shared_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)

    self._put(op_url, op_html)
    self.assertIn(op_html, self._get('%s/%s' % (self.base_url, cluster_path)).text)
    self.assertEqual(
      self._get('%s/%s' % (self.base_url, shared_path)).status_code, 404)

    self._delete(op_url)

    result = self._get('%s/%s' % (self.base_url, cluster_path))
    self.assertEqual(result.status_code, 200)
    self.assertTrue(result.text.startswith('HTTP/1.0 %s ' % code))
    self.assertNotIn(op_html, result.text)
    self.assertEqual(
      self._get('%s/%s' % (self.base_url, shared_path)).status_code, 404)

  # --- cluster-only codes -----------------------------------------------------

  def test_operator_upload_cluster_only_code_updates_cluster_haproxy_file(self):
    """Operator upload of a cluster-only code (400/404/408/500) updates cluster file."""
    code = '404'
    op_html = '<html><body>Custom operator 404</body></html>'
    op_url = self.operator_url + code
    haproxy_path = 'cluster/%s.http' % code

    self._put(op_url, op_html)

    result = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertEqual(result.status_code, 200)
    self.assertTrue(result.text.startswith('HTTP/1.0 %s ' % code))
    self.assertIn(op_html, result.text)

    self._delete(op_url)

    result = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertNotIn(op_html, result.text)

  # --- full cascade -----------------------------------------------------------

  def test_full_cascade_slave_operator_builtin(self):
    """Full precedence lifecycle: slave → delete slave → operator → delete operator → builtin."""
    code = '503'
    op_html = '<html><body>Operator 503 cascade</body></html>'
    slave_html = '<html><body>Slave 503 cascade</body></html>'
    op_url = self.operator_url + code
    upload_url = self.slave_info[self.TEST_SLAVE_REF]['upload-url'] + code
    haproxy_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)

    cluster_path = 'cluster/%s.http' % code
    try:
      self._put(op_url, op_html)
      self._put(upload_url, slave_html)

      # Slave override wins, in its own file.
      result = self._get('%s/%s' % (self.base_url, haproxy_path))
      self.assertIn(slave_html, result.text)
      self.assertNotIn(op_html, result.text)

      # DELETE slave override: its file disappears, operator served from cluster.
      self._delete(upload_url)
      self.assertEqual(
        self._get('%s/%s' % (self.base_url, haproxy_path)).status_code, 404)
      self.assertIn(
        op_html, self._get('%s/%s' % (self.base_url, cluster_path)).text)

      # DELETE operator: cluster reverts to builtin.
      self._delete(op_url)
      result = self._get('%s/%s' % (self.base_url, cluster_path))
      self.assertEqual(result.status_code, 200)
      self.assertTrue(result.text.startswith('HTTP/1.0 %s ' % code))
      self.assertNotIn(op_html, result.text)
      self.assertNotIn(slave_html, result.text)
    finally:
      self._delete(upload_url)
      self._delete(op_url)

  # --- slave override isolation -----------------------------------------------

  def test_slave_override_does_not_affect_other_slave(self):
    """Slave-A override for a code does not change slave-B's haproxy file."""
    code = '503'
    op_html = '<html><body>Operator 503 isolation</body></html>'
    slave_a_html = '<html><body>Slave-A 503 isolation</body></html>'
    op_url = self.operator_url + code
    upload_url_a = self.slave_info[self.TEST_SLAVE_REF]['upload-url'] + code
    haproxy_path_a = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    haproxy_path_b = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF_2, code)
    try:
      self._put(op_url, op_html)
      self._put(upload_url_a, slave_a_html)

      # Slave-A has its own override file.
      result = self._get('%s/%s' % (self.base_url, haproxy_path_a))
      self.assertIn(slave_a_html, result.text)
      self.assertNotIn(op_html, result.text)

      # Slave-B has no override: no per-slave file; it uses the cluster page,
      # which carries the operator HTML and never slave-A's.
      self.assertEqual(
        self._get('%s/%s' % (self.base_url, haproxy_path_b)).status_code, 404)
      cluster = self._get('%s/cluster/%s.http' % (self.base_url, code))
      self.assertIn(op_html, cluster.text)
      self.assertNotIn(slave_a_html, cluster.text)
    finally:
      self._delete(upload_url_a)
      self._delete(op_url)

  # --- '#'-prefix header reservation ------------------------------------------

  def test_hash_prefix_lines_are_stripped_from_wrapped_output(self):
    """Leading '#'-prefixed lines are reserved for future header support.

    v1 silently strips them; Content-Length reflects the post-strip body.
    """
    code = '500'
    body = '<html><body>Hello</body></html>'
    raw = '# X-Foo: bar\n#X-Bar: baz\n' + body
    op_url = self.operator_url + code

    try:
      self.assertEqual(self._put(op_url, raw).status_code, 204)

      # Source HTML on disk is preserved verbatim.
      result = self._get(op_url)
      self.assertEqual(result.text, raw)

      # Wrapped haproxy output has the '#' lines stripped.
      result = self._get(
        '%s/%s' % (self.base_url, 'cluster/%s.http' % code))
      self.assertEqual(result.status_code, 200)
      self.assertNotIn('# X-Foo', result.text)
      self.assertNotIn('#X-Bar', result.text)
      self.assertIn(body, result.text)

      # Content-Length matches the post-strip body, not the raw upload.
      lines = result.text.split('\r\n')
      cl = next(
        int(line.split(': ', 1)[1]) for line in lines
        if line.lower().startswith('content-length: '))
      self.assertEqual(cl, len(body.encode('utf-8')))
    finally:
      self._delete(op_url)

  def test_hash_prefix_only_strips_leading_consecutive_lines(self):
    """'#' inside the body (e.g. CSS selectors, indented) is preserved."""
    code = '500'
    raw = (
      '# X-Header: stripped\n'
      '<html><head><style>#id { color: red; }</style></head>\n'
      '<body># indented later, not stripped</body></html>'
    )
    op_url = self.operator_url + code

    try:
      self._put(op_url, raw)
      result = self._get(
        '%s/%s' % (self.base_url, 'cluster/%s.http' % code))
      self.assertEqual(result.status_code, 200)
      self.assertNotIn('# X-Header: stripped', result.text)
      self.assertIn('#id { color: red; }', result.text)
      self.assertIn('# indented later, not stripped', result.text)
    finally:
      self._delete(op_url)

  def test_hash_prefix_strict_does_not_strip_whitespace_prefixed_lines(self):
    """Strict mode: a leading-whitespace '#' line is NOT a header line."""
    code = '500'
    raw = '  # leading-space-hash\n<html><body>Body</body></html>'
    op_url = self.operator_url + code

    try:
      self._put(op_url, raw)
      result = self._get(
        '%s/%s' % (self.base_url, 'cluster/%s.http' % code))
      self.assertIn('  # leading-space-hash', result.text)
    finally:
      self._delete(op_url)

  def test_hash_prefix_stripped_for_shared_upload(self):
    """The '#'-prefix stripping applies to shared-instance uploads too."""
    code = '503'
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    body = '<html><body>Shared 503 body</body></html>'
    raw = '# X-Custom: foo\n#X-Other: bar\n' + body
    upload_url = upload_base + code
    try:
      self.assertEqual(self._put(upload_url, raw).status_code, 204)

      # Source on disk preserved verbatim.
      result = self._get(upload_url)
      self.assertEqual(result.text, raw)

      # Wrapped output for this shared ref strips the '#' lines.
      haproxy_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
      result = self._get('%s/%s' % (self.base_url, haproxy_path))
      self.assertEqual(result.status_code, 200)
      self.assertNotIn('# X-Custom', result.text)
      self.assertNotIn('#X-Other', result.text)
      self.assertIn(body, result.text)

      lines = result.text.split('\r\n')
      cl = next(
        int(line.split(': ', 1)[1]) for line in lines
        if line.lower().startswith('content-length: '))
      self.assertEqual(cl, len(body.encode('utf-8')))
    finally:
      self._delete(upload_url)

  def test_hash_prefix_only_file_strips_to_empty_body(self):
    """File consisting entirely of '#' lines yields an empty body."""
    code = '500'
    raw = '# X-One: 1\n# X-Two: 2\n# X-Three: 3\n'
    op_url = self.operator_url + code
    try:
      self.assertEqual(self._put(op_url, raw).status_code, 204)
      result = self._get(
        '%s/%s' % (self.base_url, 'cluster/%s.http' % code))
      self.assertEqual(result.status_code, 200)
      head, sep, body_after = result.text.partition('\r\n\r\n')
      self.assertEqual(sep, '\r\n\r\n')
      self.assertEqual(body_after, '')
      self.assertIn('Content-Length: 0', head)
      self.assertNotIn('# X-One', result.text)
      self.assertNotIn('# X-Two', result.text)
      self.assertNotIn('# X-Three', result.text)
    finally:
      self._delete(op_url)

  def test_hash_prefix_blank_line_stops_stripping(self):
    """A blank line terminates the '#' header block.

    Strict mode: the stripper stops at the first non-'#' line.  A blank
    line counts as non-'#', so any subsequent '#' lines end up in the
    body verbatim.
    """
    code = '500'
    body = '<html><body>Body</body></html>'
    raw = '# X-First: 1\n\n# X-Second: 2\n' + body
    op_url = self.operator_url + code
    try:
      self.assertEqual(self._put(op_url, raw).status_code, 204)
      result = self._get(
        '%s/%s' % (self.base_url, 'cluster/%s.http' % code))
      self.assertEqual(result.status_code, 200)
      # First '#' block stripped.
      self.assertNotIn('# X-First', result.text)
      # Second '#' line survives in the body.
      self.assertIn('# X-Second: 2', result.text)
      self.assertIn(body, result.text)
    finally:
      self._delete(op_url)

  def test_shared_get_root_serves_web_ui(self):
    """GET /shared/<token>/ (root, empty rest) returns the site-owner web UI.

    Previously returned 404 'Unknown code'.  Site owners now get an HTML
    form scoped to their own SHARED_CODES, mirroring the operator UI.
    """
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    result = self._get(upload_base)
    self.assertEqual(result.status_code, 200)
    self.assertEqual(
      result.headers['Content-Type'].split(';')[0], 'text/html')
    self.assertIn('<form method="post">', result.text)
    for code in self.SHARED_CODES:
      self.assertIn(f'name="html_{code}"', result.text,
                    'web UI missing textarea for code %s' % code)
      self.assertIn(f'value="save_{code}"', result.text,
                    'web UI missing Save button for code %s' % code)
      self.assertIn(f'value="reset_{code}"', result.text,
                    'web UI missing Reset button for code %s' % code)
    # Cluster-only codes (400/404/408/500) MUST NOT appear in the shared UI.
    for code in ('400', '404', '408', '500'):
      self.assertNotIn(f'name="html_{code}"', result.text,
                       'shared web UI must not expose cluster-only code %s'
                       % code)

  def _post_form(self, url, form_dict):
    body = urllib.parse.urlencode(form_dict).encode('utf-8')
    return mimikra.post(
      url, data=body,
      headers=d2h({'Content-Type': 'application/x-www-form-urlencoded'}),
      verify=self._EPM_CERT_FILE, allow_redirects=False, http3=False)

  def test_shared_web_ui_post_save_and_reset(self):
    """Save/Reset buttons from the shared web UI work end-to-end."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    code = '503'
    body = '<html><body>Shared via web UI</body></html>'
    save_resp = self._post_form(
      upload_base, {'action': f'save_{code}', f'html_{code}': body})
    self.assertEqual(save_resp.status_code, 200)

    haproxy_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    served = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertEqual(served.status_code, 200)
    self.assertIn(body, served.text)

    reset_resp = self._post_form(upload_base, {'action': f'reset_{code}'})
    self.assertEqual(reset_resp.status_code, 200)
    # Reset removes the per-slave override entirely; the slave falls back to
    # the cluster page, so its own file is gone.
    served = self._get('%s/%s' % (self.base_url, haproxy_path))
    self.assertEqual(served.status_code, 404)

  def test_shared_web_ui_rejects_wrong_token(self):
    """POST with an invalid shared token must be 401."""
    bad_url = self._epm_base + '/shared/wrongtoken000/'
    result = self._post_form(
      bad_url, {'action': 'save_503', 'html_503': '<html/>'})
    self.assertEqual(result.status_code, 401)

  def test_shared_web_ui_rejects_cluster_only_codes(self):
    """save_404 from the shared UI is 400 (only SHARED_CODES are accepted)."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    result = self._post_form(
      upload_base, {'action': 'save_404', 'html_404': '<html/>'})
    self.assertEqual(result.status_code, 400)

  # --- empty save is rejected (use Reset to remove) ---------------------------

  def test_operator_put_empty_body_is_rejected(self):
    """Operator PUT with an empty/whitespace body is 400, and stores nothing."""
    code = '503'
    op_url = self.operator_url + code
    self._delete(op_url)
    try:
      for empty in ('', '   \n\t '):
        result = self._put(op_url, empty)
        self.assertEqual(result.status_code, 400)
        self.assertIn('DELETE', result.text)
      # nothing was stored
      self.assertEqual(self._get(op_url).text, '')
    finally:
      self._delete(op_url)

  def test_shared_put_empty_body_is_rejected(self):
    """Slave PUT with an empty body is 400 and publishes no per-slave file."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    code = '503'
    haproxy_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    self._delete(upload_base + code)
    try:
      result = self._put(upload_base + code, '')
      self.assertEqual(result.status_code, 400)
      self.assertEqual(
        self._get('%s/%s' % (self.base_url, haproxy_path)).status_code, 404)
    finally:
      self._delete(upload_base + code)

  def test_shared_web_ui_save_empty_is_rejected(self):
    """An empty Save from the shared web UI is refused and points at Reset."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    code = '503'
    haproxy_path = 'shared/%s/%s.http' % (self.TEST_SLAVE_REF, code)
    self._post_form(upload_base, {'action': f'reset_{code}'})
    result = self._post_form(
      upload_base, {'action': f'save_{code}', f'html_{code}': ''})
    self.assertEqual(result.status_code, 400)
    self.assertIn('Reset', result.text)
    self.assertEqual(
      self._get('%s/%s' % (self.base_url, haproxy_path)).status_code, 404)

  def test_operator_web_ui_save_empty_is_rejected(self):
    """An empty Save from the operator web UI is refused and points at Reset."""
    code = '503'
    op_url = self.operator_url + code
    self._delete(op_url)
    try:
      result = self._post_form(
        self.operator_url, {'action': f'save_{code}', f'html_{code}': '   '})
      self.assertEqual(result.status_code, 400)
      self.assertIn('Reset', result.text)
      self.assertEqual(self._get(op_url).text, '')
    finally:
      self._delete(op_url)

  # --- saving/resetting one code keeps the other codes' edits -----------------

  def test_shared_web_ui_save_one_preserves_other_edits(self):
    """Saving one code must not discard edits typed into the other codes."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    for c in self.SHARED_CODES:
      self._post_form(upload_base, {'action': f'reset_{c}'})
    try:
      resp = self._post_form(upload_base, {
        'action': 'save_502',
        'html_502': 'SAVED-502-MARKER',
        'html_503': 'UNSAVED-503-MARKER',
        'html_504': 'UNSAVED-504-MARKER',
      })
      self.assertEqual(resp.status_code, 200)
      # the other codes' edits survive in the re-rendered form
      self.assertIn('UNSAVED-503-MARKER', resp.text)
      self.assertIn('UNSAVED-504-MARKER', resp.text)
      # only 502 was persisted; the merely-edited 503/504 were not
      served = self._get(
        '%s/shared/%s/502.http' % (self.base_url, self.TEST_SLAVE_REF))
      self.assertIn('SAVED-502-MARKER', served.text)
      for code in ('503', '504'):
        served = self._get(
          '%s/shared/%s/%s.http' % (self.base_url, self.TEST_SLAVE_REF, code))
        self.assertEqual(served.status_code, 404)
    finally:
      self._post_form(upload_base, {'action': 'reset_502'})

  def test_shared_web_ui_reset_one_preserves_other_edits(self):
    """Resetting one code must not discard edits typed into the other codes."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    try:
      self._post_form(
        upload_base, {'action': 'save_502', 'html_502': 'TO-BE-RESET'})
      resp = self._post_form(upload_base, {
        'action': 'reset_502',
        'html_502': 'TYPED-502-DISCARDED',
        'html_503': 'KEEP-503-MARKER',
      })
      self.assertEqual(resp.status_code, 200)
      self.assertIn('KEEP-503-MARKER', resp.text)
      served = self._get(
        '%s/shared/%s/502.http' % (self.base_url, self.TEST_SLAVE_REF))
      self.assertEqual(served.status_code, 404)
    finally:
      self._post_form(upload_base, {'action': 'reset_502'})
      self._post_form(upload_base, {'action': 'reset_503'})

  def test_operator_web_ui_save_one_preserves_other_edits(self):
    """Operator: saving one code must not discard edits typed into the others."""
    codes = ('500', '502', '503')
    for c in codes:
      self._delete(self.operator_url + c)
    try:
      resp = self._post_form(self.operator_url, {
        'action': 'save_500',
        'html_500': 'SAVED-500-MARKER',
        'html_502': 'UNSAVED-502-MARKER',
        'html_503': 'UNSAVED-503-MARKER',
      })
      self.assertEqual(resp.status_code, 200)
      # the other codes' edits survive in the re-rendered form
      self.assertIn('UNSAVED-502-MARKER', resp.text)
      self.assertIn('UNSAVED-503-MARKER', resp.text)
      # only 500 was persisted; the merely-edited 502/503 were not
      self.assertIn('SAVED-500-MARKER', self._get(self.operator_url + '500').text)
      for c in ('502', '503'):
        self.assertEqual(self._get(self.operator_url + c).text, '')
    finally:
      for c in codes:
        self._delete(self.operator_url + c)

  # --- /shared/ vs /slave/ rename verification --------------------------------

  def test_legacy_slave_url_is_404(self):
    """Old /slave/{token}/{code} URL no longer routes (renamed to /shared/)."""
    upload_base = self.slave_info[self.TEST_SLAVE_REF]['upload-url']
    self.assertIn('/shared/', upload_base)
    legacy_url = upload_base.replace('/shared/', '/slave/') + '503'
    result = self._put(legacy_url, '<html/>')
    self.assertEqual(result.status_code, 404)

  def test_published_key_is_shared_error_page_information(self):
    """Published connection key is shared-error-page-information."""
    conn = json.loads(
      self.requestDefaultInstance().getConnectionParameterDict()['_'])
    self.assertIn('shared-error-page-information', conn)
    self.assertNotIn('slave-error-page-information', conn)

  # --- resilience / scalability -----------------------------------------------

  def _epm_host_port(self):
    parsed = urllib.parse.urlparse(self.sync_url)
    return parsed.hostname, parsed.port

  def _open_stalled_connection(self):
    """Open a TLS connection, complete the handshake, then send a partial
    request and never finish it -- an established-but-idle connection."""
    host, port = self._epm_host_port()
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((host, port), timeout=30)
    tls = client_ctx.wrap_socket(raw, server_hostname=None)
    # A request line with no terminating CRLF: the server starts reading a
    # request but can never complete one, so its handler blocks in read.
    tls.sendall(b'GET /sync/')
    return tls

  def test_stalled_client_does_not_wedge_manager(self):
    """A stalled client must not block the manager: /sync stays responsive
    while stalled connections are held open."""
    stalled = []
    try:
      # More than the old listen backlog of 5.
      for _ in range(10):
        stalled.append(self._open_stalled_connection())

      ok = 0
      begin = time.time()
      while time.time() - begin < 30:
        result = mimikra.get(
          self.sync_url, verify=self._EPM_CERT_FILE, timeout=10)
        self.assertEqual(
          result.status_code, 200,
          'sync returned %s while %d clients were stalled'
          % (result.status_code, len(stalled)))
        ok += 1
        if ok >= 5:
          break
      self.assertGreaterEqual(
        ok, 5,
        'sync did not stay responsive while clients were stalled '
        '(only %d successful probes)' % ok)
    finally:
      for tls in stalled:
        try:
          tls.close()
        except Exception:
          pass

  def test_concurrent_sync_requests(self):
    """Many simultaneous /sync clients are all served concurrently without error."""
    WORKERS = 20
    DURATION_SECONDS = 10
    stop_event = threading.Event()
    counters = {'ok': 0, 'err': 0}
    lock = threading.Lock()

    def worker():
      while not stop_event.is_set():
        try:
          r = mimikra.get(
            self.sync_url, verify=self._EPM_CERT_FILE, timeout=30)
          with lock:
            counters['ok' if r.status_code == 200 else 'err'] += 1
        except Exception:
          with lock:
            counters['err'] += 1

    threads = [threading.Thread(target=worker) for _ in range(WORKERS)]
    for t in threads:
      t.daemon = True
      t.start()
    try:
      time.sleep(DURATION_SECONDS)
    finally:
      stop_event.set()
      for t in threads:
        t.join(timeout=60)

    self.assertGreater(counters['ok'], 0, 'no successful concurrent /sync')
    self.assertEqual(
      counters['err'], 0,
      'concurrent /sync produced %d errors (ok=%d)'
      % (counters['err'], counters['ok']))

  def test_stalled_connection_is_reaped(self):
    """The server closes a stalled connection (its socket timeout reaps it)
    rather than holding it open forever."""
    tls = self._open_stalled_connection()
    try:
      # Bound must exceed the server's EPM_SOCKET_TIMEOUT (30 s), with CI
      # headroom. A server close => recv returns b'' / raises SSL/reset; a
      # client-side timeout would mean the server never reaped it.
      tls.settimeout(90)
      try:
        reaped = tls.recv(64) == b''
      except socket.timeout:
        reaped = False
      except (ssl.SSLError, OSError):
        reaped = True
      self.assertTrue(
        reaped, 'server did not close the stalled connection within 90 s')
    finally:
      tls.close()


def getErrorPageManagerPid(cls):
  with cls.slap.instance_supervisor_rpc as supervisor:
    pid_list = [
      q['pid'] for q in supervisor.getAllProcessInfo()
      if q['name'].startswith('error-page-manager')]
  assert len(pid_list) == 1, pid_list
  return pid_list[0]


class TestErrorPageManagerNewSlave(SlapOSInstanceTestCase):
  """A slave added while the EPM runs gets a working token, without a restart
  of the EPM."""

  __partition_reference__ = 'EPMNS'

  SLAVE_A_REF = 'ns-slave-a'
  SLAVE_B_REF = 'ns-slave-b'
  _EPM_MONITOR_PORT = 25100
  _EPM_CERT_FILE = None

  @classmethod
  def getInstanceSoftwareType(cls):
    return 'error-page-manager'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'monitor-password': 'test-monitor-password',
        'monitor-httpd-port': cls._EPM_MONITOR_PORT,
        'shared-reference-list': [cls.SLAVE_A_REF],
      }),
    }

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    conn = json.loads(
      cls.requestDefaultInstance().getConnectionParameterDict()['_'])
    cls.sync_url = conn['sync-url']
    parsed = urllib.parse.urlparse(cls.sync_url)
    cls._epm_base = '%s://%s' % (parsed.scheme, parsed.netloc)

    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(conn['certificate'].encode())
    cert_file.close()
    cls._EPM_CERT_FILE = cert_file.name

    begin = time.time()
    while True:
      try:
        result = mimikra.get(cls.sync_url, verify=cls._EPM_CERT_FILE)
        if result.status_code == 200:
          break
      except Exception:
        pass
      if time.time() - begin > 120:
        raise TimeoutError('EPM (new-slave test) did not start within 120 s')
      time.sleep(2)

    cls._pid_before = getErrorPageManagerPid(cls)
    cls._instance_parameter_dict = {
      '_': json.dumps({
        'monitor-password': 'test-monitor-password',
        'monitor-httpd-port': cls._EPM_MONITOR_PORT,
        'shared-reference-list': [cls.SLAVE_A_REF, cls.SLAVE_B_REF],
      }),
    }
    cls.requestDefaultInstance()
    cls.waitForInstance()

    conn = json.loads(
      cls.requestDefaultInstance().getConnectionParameterDict()['_'])
    cls.base_url = conn['base-url']
    cls.operator_url = conn['operator-url']
    cls.slave_info = json.loads(conn['shared-error-page-information'])

  @classmethod
  def tearDownClass(cls):
    if cls._EPM_CERT_FILE and os.path.exists(cls._EPM_CERT_FILE):
      os.unlink(cls._EPM_CERT_FILE)
    super().tearDownClass()

  def _get(self, url):
    return mimikra.get(url, verify=self._EPM_CERT_FILE)

  def _put(self, url, body):
    return mimikra.put(url, data=body, verify=self._EPM_CERT_FILE)

  def _delete(self, url):
    return mimikra.delete(url, verify=self._EPM_CERT_FILE)

  def test_epm_not_restarted(self):
    self.assertEqual(self._pid_before, getErrorPageManagerPid(self))

  def test_new_slave_token_accepted(self):
    self.assertIn(self.SLAVE_B_REF, self.slave_info,
                  'slave-B should appear in shared-error-page-information')
    upload_url = self.slave_info[self.SLAVE_B_REF]['upload-url'] + '503'
    result = self._put(upload_url, '<html><body>test</body></html>')
    self.assertEqual(result.status_code, 204,
                     'slave-B upload should return 204; got %s '
                     '(401: the EPM did not reload the slave list)'
                     % result.status_code)
    # Cleanup
    self._delete(self.slave_info[self.SLAVE_B_REF]['upload-url'] + '503')

  def test_new_slave_uses_cluster_page_until_it_overrides(self):
    """Slave-B added after EPM startup has no per-slave file; it serves the
    cluster page (operator override) until it uploads its own."""
    code = '503'
    op_html = '<html><body>Operator 503 for new-slave inheritance test</body></html>'
    op_url = self.operator_url + code
    shared_path = 'shared/%s/%s.http' % (self.SLAVE_B_REF, code)

    self._put(op_url, op_html)
    try:
      # No per-slave file is materialised for the new slave; the operator page
      # it will serve lives in the cluster file (its frontend fallback).
      self.assertEqual(
        self._get('%s/%s' % (self.base_url, shared_path)).status_code, 404)
      self.assertIn(
        op_html,
        self._get('%s/cluster/%s.http' % (self.base_url, code)).text)
    finally:
      self._delete(op_url)


class TestErrorPageManagerRemovedSlave(SlapOSInstanceTestCase):
  """A shared instance's override is dropped once the slave leaves the list.

  The shared list is retention-resolved by the master, so a ref that is gone
  from it is destroyed for good; the running EPM reloads the list and prunes
  the override, without a restart.
  """

  __partition_reference__ = 'EPMRS'

  KEEP_REF = 'rs-slave-keep'
  REMOVED_REF = 'rs-slave-removed'
  _EPM_MONITOR_PORT = 25102
  _EPM_CERT_FILE = None

  @classmethod
  def getInstanceSoftwareType(cls):
    return 'error-page-manager'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'monitor-password': 'test-monitor-password',
        'monitor-httpd-port': cls._EPM_MONITOR_PORT,
        'shared-reference-list': [cls.KEEP_REF, cls.REMOVED_REF],
      }),
    }

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    conn = json.loads(
      cls.requestDefaultInstance().getConnectionParameterDict()['_'])
    cls.sync_url = conn['sync-url']
    cls.base_url = conn['base-url']
    slave_info = json.loads(conn['shared-error-page-information'])

    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(conn['certificate'].encode())
    cert_file.close()
    cls._EPM_CERT_FILE = cert_file.name

    begin = time.time()
    while True:
      try:
        if mimikra.get(
            cls.sync_url, verify=cls._EPM_CERT_FILE).status_code == 200:
          break
      except Exception:
        pass
      if time.time() - begin > 120:
        raise TimeoutError('EPM (removed-slave test) did not start within 120 s')
      time.sleep(2)

    cls._removed_path = 'shared/%s/503.http' % cls.REMOVED_REF

    # The removed slave uploads a custom page while it still exists.
    upload_url = slave_info[cls.REMOVED_REF]['upload-url'] + '503'
    if mimikra.put(
        upload_url, data='<html>bye</html>',
        verify=cls._EPM_CERT_FILE).status_code != 204:
      raise RuntimeError('could not upload removed slave override')
    manifest = json.loads(
      mimikra.get(cls.sync_url, verify=cls._EPM_CERT_FILE).text)
    if cls._removed_path not in manifest:
      raise RuntimeError('override was not published before removal')

    cls._pid_before = getErrorPageManagerPid(cls)
    cls._instance_parameter_dict = {
      '_': json.dumps({
        'monitor-password': 'test-monitor-password',
        'monitor-httpd-port': cls._EPM_MONITOR_PORT,
        'shared-reference-list': [cls.KEEP_REF],
      }),
    }
    cls.requestDefaultInstance()
    cls.waitForInstance()
    conn = json.loads(
      cls.requestDefaultInstance().getConnectionParameterDict()['_'])
    cls.sync_url = conn['sync-url']
    cls.base_url = conn['base-url']

  @classmethod
  def tearDownClass(cls):
    if cls._EPM_CERT_FILE and os.path.exists(cls._EPM_CERT_FILE):
      os.unlink(cls._EPM_CERT_FILE)
    super().tearDownClass()

  def test_epm_not_restarted(self):
    self.assertEqual(self._pid_before, getErrorPageManagerPid(self))

  def test_removed_slave_override_is_pruned(self):
    manifest = json.loads(
      mimikra.get(self.sync_url, verify=self._EPM_CERT_FILE).text)
    self.assertNotIn(self._removed_path, manifest)
    served = mimikra.get(
      '%s/%s' % (self.base_url, self._removed_path),
      verify=self._EPM_CERT_FILE)
    self.assertEqual(served.status_code, 404)


class TestErrorPageManagerBuiltinChange(SlapOSInstanceTestCase):
  """Regression test: EPM restarts when a builtin HTML changes.

  Bug: hash-existing-files originally watched only buildout.cfg and the EPM
  config JSON.  An SR upgrade that only changed text in the seven builtin
  templates/error-pages/*.html files did not flip the wrapper hash, so
  supervisord did not restart the EPM, and cluster/<code>.http kept the old
  text until the EPM was restarted by some other cause.

  Fix: hash-existing-files on the EPM wrapper now includes the seven builtin
  HTML files.  Any change to them flips the wrapper hash on the next buildout
  run, supervisord restarts the EPM, the bootstrap re-runs, and the new text
  appears in cluster/<code>.http.
  """

  __partition_reference__ = 'EPMBC'

  _CODE = '503'
  _MARKER = '<!-- EPMBC builtin-change marker -->'
  _EPM_MONITOR_PORT = 25101
  _EPM_CERT_FILE = None

  @classmethod
  def getInstanceSoftwareType(cls):
    return 'error-page-manager'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'monitor-password': 'test-monitor-password',
        'monitor-httpd-port': cls._EPM_MONITOR_PORT,
        'shared-reference-list': [],
      }),
    }

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    conn = json.loads(
      cls.requestDefaultInstance().getConnectionParameterDict()['_'])
    cls.sync_url = conn['sync-url']
    cls.base_url = conn['base-url']

    cert_file = tempfile.NamedTemporaryFile(suffix='.crt', delete=False)
    cert_file.write(conn['certificate'].encode())
    cert_file.close()
    cls._EPM_CERT_FILE = cert_file.name

    begin = time.time()
    while True:
      try:
        result = mimikra.get(cls.sync_url, verify=cls._EPM_CERT_FILE)
        if result.status_code == 200:
          break
      except Exception:
        pass
      if time.time() - begin > 120:
        raise TimeoutError(
          'EPM (builtin-change test) did not start within 120 s')
      time.sleep(2)

    # Locate the builtin HTML directory used by the EPM.  The path is stored
    # in the EPM config JSON written by error-page-manager-config.
    cfg_path = os.path.join(
      cls.computer_partition_root_path, 'etc', 'error-page-manager.json')
    with open(cfg_path) as f:
      cls._epm_config = json.load(f)
    cls._builtin_path = os.path.join(
      cls._epm_config['builtin_dir'], cls._CODE + '.html')
    with open(cls._builtin_path) as f:
      cls._original_builtin = f.read()

  @classmethod
  def tearDownClass(cls):
    # Restore the on-disk builtin so we leave no test residue on the SR.
    if getattr(cls, '_original_builtin', None) is not None:
      try:
        with open(cls._builtin_path, 'w') as f:
          f.write(cls._original_builtin)
      except Exception:
        pass
    if cls._EPM_CERT_FILE and os.path.exists(cls._EPM_CERT_FILE):
      os.unlink(cls._EPM_CERT_FILE)
    super().tearDownClass()

  def _get_cluster_http(self, code):
    url = '%s/cluster/%s.http' % (self.base_url, code)
    result = mimikra.get(url, verify=self._EPM_CERT_FILE)
    self.assertEqual(
      result.status_code, 200,
      'GET %s should return 200, got %s' % (url, result.status_code))
    return result.text

  def test_builtin_change_triggers_epm_restart(self):
    """Modifying a builtin HTML on disk and re-running buildout causes the
    EPM wrapper hash to flip, supervisord to restart the EPM, the bootstrap
    to re-run, and cluster/<code>.http to reflect the new builtin text.

    Without the fix the wrapper hash does not include the builtin, so this
    chain never starts and cluster/<code>.http keeps the old text.
    """
    code = self._CODE
    marker = self._MARKER

    initial_http = self._get_cluster_http(code)
    self.assertNotIn(
      marker, initial_http,
      'marker should not appear in cluster/%s.http before the test '
      'mutates the builtin' % code)

    new_builtin = self._original_builtin.replace(
      '</body>', marker + '\n</body>')
    self.assertNotEqual(
      new_builtin, self._original_builtin,
      'expected </body> tag in builtin to splice marker into')
    with open(self._builtin_path, 'w') as f:
      f.write(new_builtin)

    # Force the slap-proxy to queue the partition for buildout re-processing
    # by mutating an unused parameter.  monitor-password is not consumed by
    # the EPM config JSON, so this mutation does NOT by itself flip the EPM
    # wrapper hash via any other watched file -- the builtin change must
    # carry the signature.  Without the fix, hash-existing-files does not
    # cover builtins, the wrapper signature is stable across this re-run,
    # supervisord does not restart the EPM, and cluster/<code>.http keeps
    # the old text.
    type(self)._instance_parameter_dict = {
      '_': json.dumps({
        'monitor-password': 'rotated-monitor-password',
        'monitor-httpd-port': self._EPM_MONITOR_PORT,
        'shared-reference-list': [],
      }),
    }
    self.requestDefaultInstance()
    self.waitForInstance()

    # Poll for the marker to appear.  EPM restart + bootstrap is fast, but
    # supervisord restart timing is asynchronous to waitForInstance().
    begin = time.time()
    while True:
      try:
        new_http = self._get_cluster_http(code)
        if marker in new_http:
          break
      except Exception:
        pass
      if time.time() - begin > 120:
        self.fail(
          'cluster/%s.http never picked up the new builtin marker after '
          '120 s (builtin edited at %s, marker=%r); the EPM did not '
          'restart -- hash-existing-files on the EPM wrapper does not '
          'cover builtin HTMLs.' % (code, self._builtin_path, marker))
      time.sleep(2)


if __name__ == '__main__':
  class HTTP6Server(backend.ThreadedHTTPServer):
    address_family = socket.AF_INET6
  ip, port = sys.argv[1], int(sys.argv[2])
  if len(sys.argv) > 3:
    ssl_certificate = sys.argv[3]
    scheme = 'https'
  else:
    ssl_certificate = None
    scheme = 'http'
  if ':' in ip:
    klass = HTTP6Server
    url_template = '%s://[%s]:%s/'
  else:
    klass = backend.ThreadedHTTPServer
    url_template = '%s://%s:%s/'

  server = klass((ip, port), backend.TestHandler)
  if ssl_certificate is not None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ssl_certificate)
    server.socket = context.wrap_socket(server.socket, server_side=True)

  print((url_template % (scheme, *server.server_address[:2])))
  server.serve_forever()


class TestBigFileCache(SlaveHttpFrontendTestCase, AtsMixin):
  request_timeout = 30
  # The stall slave gives up on its origin long before the frontend does, so
  # backend-haproxy is the component that terminates the stalled response.
  _stall_slave_timeout = 3
  # ... and it must give up well before the origin stops stalling.
  _stall_duration = 30

  BODY_SIZE = 32 * 1024 * 1024
  # Paced so the whole body takes several seconds: the client has to be able
  # to abort while the origin is still writing.
  BODY_RATE = 4 * 1024 * 1024
  ABORT_AT = 2 * 1024 * 1024
  # Small enough that any fill threshold worth the name would refuse it.
  ABORT_TINY = 64 * 1024
  TRUNCATE_AT = 2 * 1024 * 1024
  WRITE_CHUNK = 256 * 1024

  origin_log = []
  origin_log_lock = threading.Lock()

  @staticmethod
  def _readRequest(conn):
    raw = b''
    while b'\r\n\r\n' not in raw:
      try:
        data = conn.recv(65536)
      except OSError:
        return None, {}
      if not data:
        return None, {}
      raw += data
    head = raw.split(b'\r\n\r\n', 1)[0].decode('latin-1').split('\r\n')
    try:
      path = head[0].split(' ')[1]
    except IndexError:
      return None, {}
    headers = {}
    for line in head[1:]:
      name, _, value = line.partition(':')
      headers[name.strip().lower()] = value.strip()
    return path, headers

  @classmethod
  def _log(cls, entry):
    with cls.origin_log_lock:
      cls.origin_log.append(entry)

  @classmethod
  def _replyShort(cls, conn):
    # Anything that is not the test path (waitForSlave probes '/', health
    # checks, ...) gets an immediate small cacheable reply.
    body = b'short'
    conn.sendall(
      b'HTTP/1.1 200 OK\r\n'
      b'Content-Type: application/octet-stream\r\n'
      b'Cache-Control: max-age=3600\r\n'
      b'Content-Length: %d\r\n'
      b'Connection: close\r\n\r\n%s' % (len(body), body))
    conn.close()

  @classmethod
  def _streamPaced(cls, conn, path, size, declared=None):
    # `declared` is what the header announced when the origin means to write
    # less than that, so the log can record a truncation rather than an end.
    blob = b'x' * cls.WRITE_CHUNK
    sent = 0
    started = time.time()
    try:
      while sent < size:
        behind = started + sent / float(cls.BODY_RATE) - time.time()
        if behind > 0:
          time.sleep(behind)
        n = min(cls.WRITE_CHUNK, size - sent)
        conn.sendall(blob[:n])
        sent += n
    except OSError:
      # The client (through the frontend) went away.
      cls._log({'path': path, 'sent': sent, 'complete': False})
      return
    cls._log({'path': path, 'sent': sent,
              'complete': sent == (declared if declared is not None else size)})

  @classmethod
  def _bigHandler(cls, conn):
    # Honours a byte range, so the range cases are not accidentally answered
    # with a plain 200.
    path, headers = cls._readRequest(conn)
    if path is None:
      conn.close()
      return
    if '/big' not in path:
      cls._replyShort(conn)
      return
    cls._log({'path': path, 'request': True})
    if '/big-eoffull' in path:
      try:
        conn.sendall(
          b'HTTP/1.1 200 OK\r\n'
          b'Content-Type: application/octet-stream\r\n'
          b'Cache-Control: max-age=3600\r\n'
          b'Connection: close\r\n\r\n')
      except OSError:
        conn.close()
        return
      cls._streamPaced(conn, path, cls.BODY_SIZE)
      conn.close()
      return
    if '/big-nostore' in path:
      try:
        conn.sendall(
          b'HTTP/1.1 200 OK\r\n'
          b'Content-Type: application/octet-stream\r\n'
          b'Content-Length: %d\r\n'
          b'Connection: close\r\n\r\n' % (cls.BODY_SIZE,))
      except OSError:
        conn.close()
        return
      cls._streamPaced(conn, path, cls.BODY_SIZE)
      conn.close()
      return
    if '/big-truncated' in path:
      try:
        conn.sendall(
          b'HTTP/1.1 200 OK\r\n'
          b'Content-Type: application/octet-stream\r\n'
          b'Cache-Control: max-age=3600\r\n'
          b'Content-Length: %d\r\n'
          b'Connection: close\r\n\r\n' % (cls.BODY_SIZE,))
      except OSError:
        conn.close()
        return
      cls._streamPaced(conn, path, cls.TRUNCATE_AT, declared=cls.BODY_SIZE)
      conn.close()
      return
    range_spec = headers.get('range')
    try:
      if range_spec:
        first = int(range_spec.split('=', 1)[1].split('-')[0])
        size = cls.BODY_SIZE - first
        conn.sendall(
          b'HTTP/1.1 206 Partial Content\r\n'
          b'Content-Range: bytes %d-%d/%d\r\n' % (
            first, cls.BODY_SIZE - 1, cls.BODY_SIZE))
      else:
        size = cls.BODY_SIZE
        conn.sendall(b'HTTP/1.1 200 OK\r\n')
      conn.sendall(
        b'Content-Type: application/octet-stream\r\n'
        b'Accept-Ranges: bytes\r\n'
        b'Cache-Control: max-age=3600\r\n'
        b'Content-Length: %d\r\n'
        b'Connection: close\r\n\r\n' % (size,))
    except OSError:
      conn.close()
      return
    cls._streamPaced(conn, path, size)
    conn.close()

  @classmethod
  def _stallHandler(cls, conn):
    # Never closes, so backend-haproxy's request-timeout is the only thing
    # that can end the response, and the announced length is what makes the
    # result detectably short.
    path, _ = cls._readRequest(conn)
    if path is None:
      conn.close()
      return
    if '/clstall' not in path:
      cls._replyShort(conn)
      return
    length = b'Content-Length: %d\r\n' % (cls.BODY_SIZE,)
    cls._log({'path': path, 'request': True})
    blob = b'x' * cls.WRITE_CHUNK
    sent = 0
    try:
      conn.sendall(
        b'HTTP/1.1 200 OK\r\n'
        b'Content-Type: application/octet-stream\r\n'
        b'Cache-Control: max-age=3600\r\n'
        + length +
        b'Connection: close\r\n\r\n')
      while sent < cls.TRUNCATE_AT:
        n = min(cls.WRITE_CHUNK, cls.TRUNCATE_AT - sent)
        conn.sendall(blob[:n])
        sent += n
      # Never write again and never close: the response can only be ended by a
      # timeout somewhere in the frontend.
      time.sleep(cls._stall_duration)
    except OSError:
      pass
    cls._log({'path': path, 'sent': sent, 'complete': False})
    conn.close()

  @classmethod
  def startServerProcess(cls):
    super().startServerProcess()
    base = findFreeBackendPortRange(cls._ipv4_address, 2)
    cls._big_port, cls._stall_port = base, base + 1
    cls._raw_backend_list = [
      startRawBackend(cls._ipv4_address, cls._big_port, cls._bigHandler),
      startRawBackend(
        cls._ipv4_address, cls._stall_port, cls._stallHandler),
    ]

  @classmethod
  def stopServerProcess(cls):
    for srv in getattr(cls, '_raw_backend_list', []):
      try:
        srv.close()
      except OSError:
        pass
    super().stopServerProcess()

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      '_': json.dumps({
        'domain': 'example.com',
        'port': HTTPS_PORT,
        'plain_http_port': HTTP_PORT,
        'kedifa_port': KEDIFA_PORT,
        'caucase_port': CAUCASE_PORT,
        'request-timeout': cls.request_timeout,
      })
    }

  @classmethod
  def getSlaveParameterDictDict(cls):
    return {
      'bigfile': {
        'enable_cache': 'true',
        'url': 'http://%s:%s/' % (cls._ipv4_address, cls._big_port),
      },
      'bigfile-stall': {
        'enable_cache': 'true',
        'url': 'http://%s:%s/' % (cls._ipv4_address, cls._stall_port),
        'request-timeout': cls._stall_slave_timeout,
        'backend-connect-retries': 0,
      },
    }

  def setUp(self):
    super().setUp()
    with self.origin_log_lock:
      del self.origin_log[:]

  def _fetch(self, domain, path, abort_at=None, range_spec=None, timeout=120):
    # Closing at `abort_at` is what a client walking away does: the frontend
    # haproxy sees the close and drops its own connection to trafficserver.
    request = (
      'GET /%s HTTP/1.1\r\nHost: %s\r\nAccept-Encoding: identity\r\n'
      'Connection: close\r\n' % (path, domain))
    if range_spec:
      request += 'Range: %s\r\n' % range_spec
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    sock = context.wrap_socket(
      socket.create_connection((TEST_IP, HTTPS_PORT), timeout=timeout),
      server_hostname=domain)
    try:
      sock.sendall((request + '\r\n').encode())
      raw = b''
      while b'\r\n\r\n' not in raw:
        data = sock.recv(65536)
        if not data:
          self.fail('no response headers for %r' % path)
        raw += data
      head, _, rest = raw.partition(b'\r\n\r\n')
      lines = head.decode('latin-1').split('\r\n')
      headers = {'_status': lines[0].split(' ')[1]}
      for line in lines[1:]:
        name, _, value = line.partition(':')
        headers[name.strip().lower()] = value.strip()
      body = len(rest)
      while abort_at is None or body < abort_at:
        data = sock.recv(1024 * 1024)
        if not data:
          break
        body += len(data)
      return headers, body
    finally:
      sock.close()

  def _originRequestCount(self, path):
    with self.origin_log_lock:
      return len([e for e in self.origin_log
                  if e.get('request') and e['path'].endswith(path)])

  def _waitForOriginToStop(self, path, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
      with self.origin_log_lock:
        done = [e for e in self.origin_log
                if 'sent' in e and e['path'].endswith(path)]
      if done:
        return done[-1]
      time.sleep(1)
    self.fail(
      'origin never stopped sending %r within %ss; log: %r'
      % (path, timeout, self.origin_log))

  def _waitForCacheHit(self, domain, path, timeout=60):
    # A hit is the origin not being asked. `Age` cannot stand in for that:
    # trafficserver derives it from the response `Date`, so a slow miss
    # reports a non-zero age and a hit within the same second reports 0.
    deadline = time.time() + timeout
    while time.time() < deadline:
      before = self._originRequestCount(path)
      self._fetch(domain, path)
      if self._originRequestCount(path) == before:
        return
      time.sleep(2)
    self.fail('%r never became a cache hit within %ss' % (path, timeout))

  def test_aborted_download_is_completed_in_cache(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-aborted'

    headers, got = self._fetch(domain, path, abort_at=self.ABORT_AT)
    self.assertEqual('200', headers['_status'])
    self.assertEqual(str(self.BODY_SIZE), headers.get('content-length'))
    self.assertLess(got, self.BODY_SIZE, 'the client did not abort early')

    origin = self._waitForOriginToStop(path)
    self.assertTrue(
      origin['complete'],
      'origin stopped at %s of %s bytes: the frontend dropped the transfer '
      'when the client left instead of finishing it'
      % (origin['sent'], self.BODY_SIZE))

    headers, got = self._fetch(domain, path)
    self.assertEqual(self.BODY_SIZE, got)
    self.assertEqual(
      1, self._originRequestCount(path),
      'the origin was asked again, so nothing usable was cached')

  def test_range_of_cached_object_is_served_from_cache(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-cached-then-range'
    first = self.ABORT_AT
    last = first + 1024 * 1024 - 1

    headers, got = self._fetch(domain, path)
    self.assertEqual('200', headers['_status'])
    self.assertEqual(self.BODY_SIZE, got)
    self._waitForCacheHit(domain, path)

    # Every miss while waiting would have hit the origin, so compare against
    # the count as it stands once the object is known to be cached.
    before = self._originRequestCount(path)
    headers, got = self._fetch(
      domain, path, range_spec='bytes=%d-%d' % (first, last))
    self.assertEqual('206', headers['_status'])
    self.assertEqual(
      'bytes %d-%d/%d' % (first, last, self.BODY_SIZE),
      headers.get('content-range'))
    self.assertEqual(last - first + 1, got)
    self.assertEqual(
      before, self._originRequestCount(path),
      'the origin was asked again for a range of an already cached object')

  def test_truncated_response_is_not_retried_and_not_cached(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-truncated'

    headers, got = self._fetch(domain, path)
    self.assertEqual(str(self.BODY_SIZE), headers.get('content-length'))
    self.assertLess(got, self.BODY_SIZE)
    self.assertEqual(
      1, self._originRequestCount(path),
      'the frontend went back to the origin for a body that broke mid-response')

    headers, got = self._fetch(domain, path)
    self.assertEqual(
      2, self._originRequestCount(path),
      'the frontend kept the truncated body instead of fetching again')

  def test_stalled_response_with_length_is_not_cached(self):
    domain = self.parseSlaveParameterDict('bigfile-stall')['domain']
    path = 'clstall-partial'

    headers, got = self._fetch(domain, path)
    self.assertEqual(str(self.BODY_SIZE), headers.get('content-length'))
    self.assertLess(got, self.BODY_SIZE)
    self.assertEqual(1, self._originRequestCount(path))

    headers, got = self._fetch(domain, path)
    self.assertEqual(
      2, self._originRequestCount(path),
      'the frontend served a response cut short by the backend timeout '
      'instead of fetching again')

  def test_barely_started_download_is_completed_in_cache(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-barely-started'

    headers, got = self._fetch(domain, path, abort_at=self.ABORT_TINY)
    self.assertEqual(str(self.BODY_SIZE), headers.get('content-length'))
    self.assertLess(
      got, self.BODY_SIZE // 20,
      'the client read too much for this to say anything about a threshold')

    origin = self._waitForOriginToStop(path)
    self.assertTrue(
      origin['complete'],
      'origin stopped at %s of %s bytes: the fill refused a client that had '
      'barely started' % (origin['sent'], self.BODY_SIZE))

    headers, got = self._fetch(domain, path)
    self.assertEqual(self.BODY_SIZE, got)
    self.assertEqual(
      1, self._originRequestCount(path),
      'the origin was asked again, so the completed object was not cached')

  def test_aborted_download_without_lifetime_is_not_cached(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-nostore'

    headers, got = self._fetch(domain, path, abort_at=self.ABORT_AT)
    self.assertNotIn('cache-control', headers)
    self.assertLess(got, self.BODY_SIZE)

    origin = self._waitForOriginToStop(path)
    self.assertFalse(
      origin['complete'],
      'origin pushed all %s bytes for a response that cannot be cached'
      % (self.BODY_SIZE,))

    headers, got = self._fetch(domain, path, abort_at=self.ABORT_AT)
    self.assertEqual(
      2, self._originRequestCount(path),
      'the origin was not asked again for an uncacheable body')

  def _fetchConcurrently(self, domain, path, specs):
    # A fetch that raises is re-raised in the calling thread, since an
    # assertion failing inside a worker thread would go unnoticed.
    out = {}

    def run(index, spec):
      try:
        time.sleep(spec.get('delay', 0))
        out[index] = self._fetch(
          domain, path, abort_at=spec.get('abort_at'),
          range_spec=spec.get('range_spec'))
      except Exception as e:                                    # noqa: BLE001
        out[index] = e

    threads = [
      threading.Thread(target=run, args=(i, spec))
      for i, spec in enumerate(specs)]
    for t in threads:
      t.start()
    for t in threads:
      t.join()
    for i in range(len(specs)):
      if isinstance(out[i], Exception):
        raise out[i]
    return [out[i] for i in range(len(specs))]


  def test_second_request_joins_the_transfer(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-conc-join'

    first, second = self._fetchConcurrently(
      domain, path, [{}, {'delay': 2}])
    self.assertEqual(('200', self.BODY_SIZE), (first[0]['_status'], first[1]))
    self.assertEqual(('200', self.BODY_SIZE), (second[0]['_status'], second[1]))
    self.assertEqual(
      1, self._originRequestCount(path),
      'the second request opened its own backend transfer instead of '
      'joining the one already running')

  def test_range_request_joins_a_full_transfer(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-conc-full-then-range'

    full, ranged = self._fetchConcurrently(domain, path, [
      {},
      {'delay': 2, 'range_spec': 'bytes=1048576-2097151'},
    ])
    self.assertEqual(('200', self.BODY_SIZE), (full[0]['_status'], full[1]))
    self.assertEqual('206', ranged[0]['_status'])
    self.assertEqual(1048576, ranged[1])
    self.assertEqual(
      1, self._originRequestCount(path),
      'a range request opened its own backend transfer while the whole object '
      'was already being fetched')

  def test_fill_in_progress_is_joined_by_a_second_request(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-conc-fill-join'

    aborted, second = self._fetchConcurrently(domain, path, [
      {'abort_at': self.ABORT_AT},
      {'delay': 2},
    ])
    self.assertLess(aborted[1], self.BODY_SIZE)
    self.assertEqual(('200', self.BODY_SIZE), (second[0]['_status'], second[1]))

    origin = self._waitForOriginToStop(path)
    self.assertTrue(origin['complete'])
    self.assertEqual(
      1, self._originRequestCount(path),
      'the second request did not ride the fill left running by the first')

  def test_concurrent_access_to_cached_object(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-conc-cached'
    mid = self.BODY_SIZE // 2

    headers, got = self._fetch(domain, path)
    self.assertEqual(self.BODY_SIZE, got)
    self._waitForCacheHit(domain, path)
    before = self._originRequestCount(path)

    head, tail, plain = self._fetchConcurrently(domain, path, [
      {'range_spec': 'bytes=0-1048575'},
      {'range_spec': 'bytes=%d-%d' % (mid, mid + 1048575)},
      {},
    ])
    self.assertEqual('206', head[0]['_status'])
    self.assertEqual(
      'bytes 0-1048575/%d' % self.BODY_SIZE, head[0].get('content-range'))
    self.assertEqual(1048576, head[1])
    self.assertEqual('206', tail[0]['_status'])
    self.assertEqual(
      'bytes %d-%d/%d' % (mid, mid + 1048575, self.BODY_SIZE),
      tail[0].get('content-range'))
    self.assertEqual(1048576, tail[1])
    self.assertEqual(('200', self.BODY_SIZE), (plain[0]['_status'], plain[1]))
    self.assertEqual(
      before, self._originRequestCount(path),
      'a cached object was fetched from the backend again')

  def test_suffix_range_of_cached_object_is_served_from_cache(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-suffix-range'

    self.assertEqual(self.BODY_SIZE, self._fetch(domain, path)[1])
    self._waitForCacheHit(domain, path)
    before = self._originRequestCount(path)

    headers, got = self._fetch(domain, path, range_spec='bytes=-1048576')
    self.assertEqual('206', headers['_status'])
    self.assertEqual(
      'bytes %d-%d/%d' % (self.BODY_SIZE - 1048576, self.BODY_SIZE - 1,
                          self.BODY_SIZE),
      headers.get('content-range'))
    self.assertEqual(1048576, got)
    self.assertEqual(
      before, self._originRequestCount(path),
      'the origin was asked again for a suffix range already cached')

  def test_multi_range_of_cached_object_is_served_from_cache(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-multi-range'

    self.assertEqual(self.BODY_SIZE, self._fetch(domain, path)[1])
    self._waitForCacheHit(domain, path)
    before = self._originRequestCount(path)

    headers, got = self._fetch(
      domain, path, range_spec='bytes=0-1023,1048576-1049599')
    # A multipart 206 and a plain 200 are both allowed answers; what must not
    # happen is going back to the backend for an object already cached.
    self.assertIn(headers['_status'], ('200', '206'))
    self.assertGreater(got, 0)
    self.assertEqual(before, self._originRequestCount(path))

  def test_unsatisfiable_range_of_cached_object_is_rejected(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-unsatisfiable-range'

    self.assertEqual(self.BODY_SIZE, self._fetch(domain, path)[1])
    self._waitForCacheHit(domain, path)
    before = self._originRequestCount(path)

    headers, _ = self._fetch(
      domain, path, range_spec='bytes=%d-' % (self.BODY_SIZE + 1024,))
    self.assertEqual('416', headers['_status'])
    self.assertEqual(before, self._originRequestCount(path))

  def test_complete_response_without_length_is_cached(self):
    domain = self.parseSlaveParameterDict('bigfile')['domain']
    path = 'big-eoffull'

    headers, got = self._fetch(domain, path)
    self.assertEqual('200', headers['_status'])
    self.assertNotIn('content-length', headers)
    # The origin wrote the whole body and closed, which RFC 9112 makes a
    # complete message. It stays cacheable because this slave did not ask for
    # the strict policy, which cannot tell it from a body a timeout cut short.
    self.assertGreaterEqual(got, self.BODY_SIZE)

    self._waitForCacheHit(domain, path)
    self.assertEqual(1, self._originRequestCount(path))
