##############################################################################
#
# Copyright (c) 2019 Nexedi SA and Contributors. All Rights Reserved.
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

import base64
import email
import email.policy
import os
import json
import imaplib
import smtplib
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from slapos.testing.testcase import (
  makeModuleSetUpAndTestCaseClass,
  installSoftwareUrlList,
  softwareAsURL,
)


def try_until(condition, *, timeout=60, interval=2, err_msg=None):
  deadline = time.time() + timeout
  last_error = None
  while True:
    value = condition()
    if value:
      return value
    if time.time() >= deadline:
      raise AssertionError(err_msg)
    time.sleep(interval)

def wrap_exception(f):
  def wrapper():
    try:
      return f()
    except Exception as e:
      return False
  return wrapper

def raise_unless(value):
  if not value:
    raise AssertionError(value)

def serialize(d):
  return {'_': json.dumps(d)}

def unwrap(d):
  return json.loads(d['_'])


SR_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
SR_PARDIR = os.path.abspath(os.path.join(SR_DIR, os.pardir))
RELAY_SR = os.path.join(SR_DIR, 'software.cfg')
EMAIL_SR = os.path.join(SR_PARDIR, 'mail-server', 'software.cfg')
OMAILGW_SR = os.path.join(SR_PARDIR, 'omailgw', 'software.cfg')

_, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(RELAY_SR)

DEBUG = bool(int(os.environ.get('SLAPOS_TEST_DEBUG', 0)))
def setUpModule():
  installSoftwareUrlList(
    SlapOSInstanceTestCase,
    [RELAY_SR, EMAIL_SR, OMAILGW_SR],
    debug=DEBUG,
  )


class E2ETestCase(SlapOSInstanceTestCase):
  __partition_reference__ = 'e2e'
  partition_count = 15
  instance_max_retry = 4

  relay_inbound_port = 10025
  relay_outbound_port = 10587
  smtp_timeout = 60

  testmail_password = 'password123'

  @classmethod
  def getConnectionDict(cls, instance):
    return unwrap(instance.getConnectionParameterDict())

  @classmethod
  def requestRelayCluster(
    cls,
    topology,
    proxy_map,
    extra,
    state,
  ):
    parameter_dict = {
      "default-relay-config": {
        "proxy-map": proxy_map,
      } | extra,
      "topology": topology,
    }
    parameters = serialize(parameter_dict)
    requester = lambda: cls.slap.request(
      software_release=RELAY_SR,
      partition_reference='mail-relay-cluster',
      partition_parameter_kw=parameters,
      software_type='cluster',
      state=state,
    )
    relay_cluster = requester()
    relay_cluster.rerequest = requester
    return relay_cluster

  @classmethod
  def requestOMailGw(cls, reference, state):
    requester = lambda: cls.slap.request(
      software_release=OMAILGW_SR,
      partition_reference=reference,
      partition_parameter_kw=serialize({
        'fluentd-port': 24229,
      }),
      software_type='default',
      state=state,
    )
    omailgw = requester()
    omailgw.rerequest = requester
    return omailgw

  @classmethod
  def requestMailServer(cls, domain, state, extra=None):
    param_dict = {
      "mail-domains": [domain],
      # the mail server requests the relay SR from its own process, so this
      # must be the URL the SR was built from, not a local path.
      "inbound-relay": {"relay-sr-url": cls.getSoftwareURL()},
      "test-account": True,
    }
    if extra:
      for k, v in extra.items():
        w = param_dict.setdefault(k, v)
        if w is not v and all(isinstance(x, dict) for x in (w, v)):
          w.update(v)
    requester = lambda: cls.slap.request(
      software_release=EMAIL_SR,
      partition_reference=domain,
      partition_parameter_kw=serialize(param_dict),
      software_type='default',
      state=state,
    )
    mailserver = requester()
    mailserver.rerequest = requester
    mailserver.domain = domain
    class Account:
      def __init__(self, **kwargs):
        self.__dict__.update(kwargs)
    mailserver.testmail = 'testmail@' + domain
    mailserver.test = Account(
      mail=mailserver.testmail,
      password=cls.testmail_password,
      server=mailserver,
    )
    return mailserver

  @classmethod
  def requestExternalMailServer(cls, domain, state):
    return cls.requestMailServer(
      domain,
      state,
      {'inbound-relay': {'enable': False}},
  )

  @classmethod
  def requestMailAccount(cls, name, mailserver, extra_parameters, state):
    mail = '%s@%s' % (name, mailserver.domain)
    parameters = {"address": mail}
    parameters.update(extra_parameters)
    def requester():
      # account = cls.slap.request(
      # wkrd standalone over-disallowing any filter_kw
      account = cls.slap._slap.registerOpenOrder().request(
        software_release=softwareAsURL(EMAIL_SR),
        partition_reference=mail,
        partition_parameter_kw=serialize(parameters),
        filter_kw={'instance_guid': mailserver.getInstanceGuid()},
        shared=True,
        software_type='default',
        state=state,
      )
      account.mail = mail
      account.server = mailserver
      return account
    account = requester()
    account.rerequest = requester
    return account

  @classmethod
  def requestRelayShared(cls, domain, address, extra_parameters, state):
    ipv6, port = address
    parameters = {
      "name": domain,
      "mail-server-host": ipv6,
      "mail-server-port": port,
    }
    parameters.update(extra_parameters)
    def requester():
      relay_shared = cls.slap.request(
        software_release=RELAY_SR,
        partition_reference=domain,
        partition_parameter_kw=serialize(parameters),
        shared=True,
        software_type='cluster',
        state=state,
      )
      relay_shared.domain = domain
      relay_shared.examplemail = 'example@' + domain
      relay_shared.backend_address = address
      return relay_shared
    relay_shared = requester()
    relay_shared.rerequest = requester
    return relay_shared

  @classmethod
  def getRelayNodes(cls):
    return [
      cp for cp in cls.slap.computer.getComputerPartitionList()
      if cp.getState() == 'started' and cp.getType() == 'relay'
    ]

  @classmethod
  def getRelayHost(cls, relay_cluster):
    cluster_params = cls.getConnectionDict(relay_cluster)
    return cluster_params.get('relay-hosts')[0]

  @classmethod
  def getRelaySharedLogin(cls, password_shared):
    params = cls.getConnectionDict(password_shared)
    return params['outbound-user'], params['outbound-password']

  @classmethod
  def smtpAddrOf(self, server):
    smtp_params = self.getConnectionDict(server)
    return smtp_params['imap-smtp-ipv6'], int(smtp_params['smtp-port'])

  @classmethod
  def imapAddrOf(self, server):
    smtp_params = self.getConnectionDict(server)
    return smtp_params['imap-smtp-ipv6'], int(smtp_params['imap-port'])

  @classmethod
  def partitionPath(cls, cp, *paths):
    return os.path.join(cls.slap.instance_directory, cp.getId(), *paths)

  @classmethod
  def slapos(cls, *args):
    subprocess.call((
      cls.slap._slapos_bin, *args,  '--cfg', cls.slap._slapos_config))

  @classmethod
  def client_ssl_context(cls, client_cert_bundle):
    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # do not verify the relay's certificate
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    ssl_context.load_cert_chain(client_cert_bundle)
    return ssl_context

  @staticmethod
  def _get_ssl_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx

  @classmethod
  def omailgwLogin(cls, omailgw):
    parameter_dict = cls.getConnectionDict(omailgw)
    login_url = '%s/user/login?%s' % (
      parameter_dict['api-url'],
      urllib.parse.urlencode({
        'email': parameter_dict['root-user'],
        'password': parameter_dict['root-password'],
      }),
    )

    def login():
      login_request = urllib.request.Request(login_url, method='POST')
      with urllib.request.urlopen(
        login_request,
        context=cls._get_ssl_context(),
      ) as response:
        login_payload = json.load(response)
      token = login_payload.get('token')
      if not token:
        raise AssertionError('oMailGw login should return a token')
      return token

    return try_until(
      wrap_exception(login),
      timeout=60,
      interval=2,
      err_msg='Could not log in to oMailGw API',
    )

  def omailgwApiRequest(self, path, *, method='GET', data=None):
    headers = {
      'Authorization': 'Bearer %s' % self.omailgw_token,
    }
    payload = None
    if data is not None:
      headers['Content-Type'] = 'application/json'
      payload = json.dumps(data).encode('utf-8')
    request = urllib.request.Request(
      self.omailgw_api_url + path,
      data=payload,
      headers=headers,
      method=method,
    )
    try:
      with urllib.request.urlopen(
        request,
        context=self._get_ssl_context(),
      ) as response:
        return json.load(response)
    except urllib.error.HTTPError as error:
      detail = error.read().decode('utf-8', 'replace')
      raise AssertionError(
        'oMailGw API %s %s failed with %s: %s' % (
          method,
          path,
          error.code,
          detail,
        )
      ) from error

  def check_omailgw_received_mail(
    self,
    *,
    relay_hostname,
    sender,
    recipient,
    after_timestamp,
  ):
    def check_log():
      result = self.omailgwApiRequest(
        '/log/search',
        method='POST',
        data={
          'search': [
            { 'column': 'server', 'operator': '=', 'value': relay_hostname },
            { 'column': 'from', 'operator': 'like', 'value': '%%%s%%' % sender },
            { 'column': 'to', 'operator': 'like', 'value': '%%%s%%' % recipient },
            { 'column': 'smtp_date', 'operator': '>=', 'value': after_timestamp },
          ],
          'orderBy': {
            'column': 'smtp_date',
            'order': 'DESC',
          },
          'limit': 10,
        },
      )
      if isinstance(result, dict):
        result = result.get('data', [])
      for entry in result:
        if (
          entry.get('server') == relay_hostname
          and sender in entry.get('from', '')
          and recipient in entry.get('to', '')
        ):
          return entry
      return False

    return try_until(
      wrap_exception(check_log),
      timeout=120,
      interval=2,
      err_msg=(
        'oMailGw did not receive a log entry for %s -> %s via %s'
        % (sender, recipient, relay_hostname)
      ),
    )

  def activate_mail_account(self, account, password):
    conn = self.getConnectionDict(account)
    data = urllib.parse.urlencode({
      'user': account.mail,
      'token': conn['token'],
      'password': password
    }).encode('utf-8')
    url = conn['setup-url'].split('?')[0]
    ctx = self._get_ssl_context()
    try:
      req = urllib.request.Request(url, data=data, method='POST')
      with urllib.request.urlopen(req, timeout=10, context=ctx) as response:
        response_text = response.read().decode('utf-8')
        self.assertIn("Password updated successfully", response_text)
    except Exception as e:
      self.fail(f"Password change failed for {account.mail}: {e}")
    account.password = password

  def send_email(
      self,
      from_account,
      to_account,
      body,
      send_as=None,
      login=None,
      header='',
  ):
    sender = send_as or from_account.mail
    smtp_addr = from_account.server.smtp_addr
    with smtplib.SMTP(*smtp_addr, timeout=self.smtp_timeout) as smtp:
      smtp.starttls()
      smtp.login(login or from_account.mail, from_account.password)
      smtp.sendmail(
        from_addr=sender,
        to_addrs=[to_account.mail],
        msg=f"{header}Subject: Test email from {sender}\n\n{body}",
      )

  def check_inbox(self, account, expected):
    def check_email():
      imap_addr = account.server.imap_addr
      with imaplib.IMAP4(*imap_addr, timeout=self.smtp_timeout) as imap:
        imap.starttls(ssl_context=self._get_ssl_context())
        imap.login(account.mail, account.password)
        imap.select("INBOX")
        result, data = imap.search(None, 'ALL')
        if result != 'OK':
          return False
        email_ids = data[0].split()
        if len(email_ids) == 0:
          return False
        # Check if the last email contains the expected content
        result, data = imap.fetch(email_ids[-1], '(RFC822)')
        if result != 'OK':
          return False
        email_body = data[0][1].decode('utf-8')
        if expected not in email_body:
          return False
        return email_body
    return try_until(
      wrap_exception(check_email),
      timeout=60,
      interval=2,
      err_msg=f"Email with '{expected}' not received by {account.mail}"
    )

  def check_mail_e2e(self, from_account, to_account, body, send_as=None):
    self.send_email(from_account, to_account, body, send_as)
    self.check_inbox(to_account, body)

  def check_not_in_inbox(self, account, unexpected_content, wait_time=30):
    time.sleep(wait_time)
    imap_params = self.getConnectionDict(account.server)
    host, port = imap_params['imap-smtp-ipv6'], imap_params['imap-port']
    imap_addr = account.server.imap_addr
    with imaplib.IMAP4(*imap_addr, timeout=self.smtp_timeout) as imap:
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login(account.mail, account.password)
      imap.select("INBOX")
      result, data = imap.search(None, 'ALL')
      if result != 'OK' or not data[0]:
        return  # no emails at all — pass
      for email_id in data[0].split():
        result, email_data = imap.fetch(email_id, '(RFC822)')
        if result == 'OK':
          body = email_data[0][1].decode('utf-8')
          self.assertNotIn(
            unexpected_content, body,
            f"Email with unexpected content '{unexpected_content}'"
            f"was found in {account.mail}'s inbox",
          )


class Relay(E2ETestCase):
  # Use IPv6 of extra free partitions
  partition_count = 15

  mail_server_domains = ["mail%d.domain.lan" % i for i in range(1, 3)]
  password_relay_domain = "mail.relay.password.domain.lan"
  ip_auth_relay_domain = "mail.relay.ip-auth.domain.lan"
  fingerprint_relay_domain = "mail.relay.fingerprint.domain.lan"
  unknown_domain = "unknown.domain.lan"
  well_known_domain = "rapid.space"
  owned_mx_domain = "mx-ipv6.messwithdns.test.rapid.space"

  @classmethod
  def requestDefaultInstance(cls, state="started"):
    cls.relay_cluster = relay_cluster = cls.requestRelayCluster(
      # Request two relays nodes to cover corner cases
      # such as multiple relay TLS fingerprints
      topology = {
        "relay-one": {"fqdn": "ipv6.messwithdns.test.rapid.space"},
        "relay-two": {"fqdn": "ipv4.messwithdns.test.rapid.space"},
      },
      proxy_map = {},
      extra = {
        "greylisting": {
          "greylisting-delay": 5,
          "whitelist-recipients": [cls.mail_server_domains[1]],
        },
      },
      state = state
    )
    # Request two backend mail servers with relays
    cls.mail_servers = mail_servers = [
      cls.requestMailServer(domain, state) for domain in cls.mail_server_domains
    ]
    # Request one unrelated mail server unknown to the relay cluster
    # (mostly to reuse its TLS certificates directly)
    cls.unknown_mailserver = cls.requestExternalMailServer(
      cls.unknown_domain,
      state,
    )
    # Ensure every sub-instance is allocated into a partition
    # so that the remaining partition's IPv6 can be used.
    if not relay_cluster.getConnectionParameterDict():
      # requestDefaultInstance is called twice by the framework:
      # the first time to make the initial requests, and the second
      # time after the framework ran waitForInstance, to obtain the
      # connection dict (a first request always returns an empty dict).
      # We don't need to reprocess the partitions the second time, when
      # the relay cluster already returns a non-empty connection dict.
      cls.waitForInstance()
    if not all(s.getConnectionParameterDict() for s in mail_servers):
      # Due to brittle "publish only new accounts" logic, mail servers must be
      # ready before requesting mail accounts, as otherwise account connection
      # parameters may never be published. XXX: this is a defect.
      cls.waitForInstance()
    # Request dedicated accounts on mail2 for inbound -> backend fingerprint
    # tests, to avoid caching verification results
    mail2 = mail_servers[1]
    mail2.alice = cls.requestMailAccount('alice', mail2, {}, state)
    # Request various shared domain redirection
    cls.available_ipv6 = available_ipv6 = (
      cls.getPartitionIPv6(cp.getId())
      for cp in cls.slap.computer.getComputerPartitionList()
      if cp.getState() != 'started'
    )
    cls.free_ipv6 = next(available_ipv6)
    # password auth relay
    extra = {"authentication": "password"}
    cls.password_relay_shared, cls.well_known_shared, cls.owned_mx_shared = (
      cls.requestRelayShared(d, (next(available_ipv6), 10025), extra, state)
      for d in (
        cls.password_relay_domain, cls.well_known_domain, cls.owned_mx_domain
      )
    )
    cls.password_relays = (cls.password_relay_shared, cls.owned_mx_shared)
    # (obsolete) ip auth relay
    cls.ip_auth_relay_shared = cls.requestRelayShared(
      cls.ip_auth_relay_domain,
      (next(available_ipv6), 10025),
      {
        "authentication": "none",
      },
      state,
    )
    # (recommended) TLS fingerprint auth relay
    fingerprint_path = cls.partitionPath(
      cls.unknown_mailserver,
      'etc', 'postfix', 'ssl', 'postfix-backend.fingerprint'
    )
    with open(fingerprint_path) as f:
      fingerprint = f.read().split('=', 1)[1].strip()
    cls.fingerprint_relay_shared = cls.requestRelayShared(
      cls.fingerprint_relay_domain,
      (next(available_ipv6), 10025),
      {
        "authentication": "fingerprint",
        "fingerprints": [fingerprint],
      },
      state,
    )
    cls.fingerprint_relay_shared.cert_bundle = cls.partitionPath(
      cls.unknown_mailserver,
      'etc', 'postfix', 'ssl', 'postfix-backend.bundle.pem'
    )
    # We need to return an instance here because the framework expects it.
    return relay_cluster

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    # Process the partitions again to propagate all shared relay
    # requests to the cluster's relay nodes sub-instances.
    cls.waitForInstance()
    # Fetch instance information for use in tests
    relay_host = cls.getRelayHost(cls.relay_cluster)
    cls.relay_inbound = {
      'host': relay_host,
      'port': cls.relay_inbound_port,
      'timeout': cls.smtp_timeout,
    }
    cls.relay_outbound = {
      'host': relay_host,
      'port': cls.relay_outbound_port,
      'timeout': cls.smtp_timeout,
    }
    for relay in cls.password_relays:
      relay.login = cls.getRelaySharedLogin(relay)
    cls.relay_nodes = cls.getRelayNodes()
    for server in cls.mail_servers:
      server.smtp_addr = cls.smtpAddrOf(server)
      server.imap_addr = cls.imapAddrOf(server)
    cls.free_port = 10011

  def test_relay_inbound_fqdn(self):
    with smtplib.SMTP(**self.relay_inbound) as smtp:
      _, resp = smtp.helo()
      self.assertEqual(resp, b'ipv6.messwithdns.test.rapid.space')

  def test_relay_outbound_fqdn(self):
    with smtplib.SMTP(**self.relay_outbound) as smtp:
      _, resp = smtp.helo()
      self.assertEqual(resp, b'ipv6.messwithdns.test.rapid.space')

  def test_relay_unknown_sender_rejected(self):
    mail1 = self.mail_servers[0]
    body = "Send to relay from unknown sender address"
    source = (self.free_ipv6, self.free_port)
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr='unknown@' + self.unknown_domain,
          to_addrs=[mail1.testmail],
          msg="Subject: Unknown sender should be rejected\n\n" + body,
       )

  def test_relay_usurped_well_known_domain_rejected(self):
    mail1 = self.mail_servers[0]
    # Check request is reported as rejected
    params = self.getConnectionDict(self.well_known_shared)
    self.assertEqual(
      params.get('error'),
      "Your domain has not yet passed our domain verification:\n"
      "please set MX records pointing to this mail relay cluster"
    )
    self.assertNotIn('outbound-host', params)
    self.assertNotIn('outbound-user', params)
    self.assertNotIn('outbound-password', params)

  def test_relay_owned_mx_domain_accepted(self):
    mail1 = self.mail_servers[0]
    msg = "Subject: Send to relay from domain with cluster MX"
    with smtplib.SMTP(**self.relay_outbound) as smtp:
      smtp.starttls()
      smtp.login(*self.owned_mx_shared.login)
      smtp.sendmail(
        from_addr=self.owned_mx_shared.examplemail,
        to_addrs=[mail1.testmail],
        msg=msg,
      )
    self.check_inbox(mail1.test, msg)

  def test_relay_password_shared_output_stable(self):
    params = self.getConnectionDict(self.password_relay_shared)
    password = params.get('outbound-password')
    user = params.get('outbound-user')
    self.assertTrue(password, "Password must be published")
    self.assertTrue(user, "User must be published")
    self.assertEqual(
      params.get('outbound-smtp-port'), str(self.relay_outbound_port))
    self.assertTrue(
      params.get('tls-fingerprints'), "TLS fingerprints must be published")
    self.assertIsInstance(
      params['tls-fingerprints'], list, "TLS fingerprints should be a list")
    # Reprocess the cluster
    self.relay_cluster.bang("Reprocess to check password stability")
    self.waitForInstance()
    # Assert password remain stable
    params = self.getConnectionDict(self.password_relay_shared.rerequest())
    self.assertEqual(password, params.get('outbound-password'))
    self.assertEqual(user, params.get('outbound-user'))

  def test_relay_password_shared_add_new(self):
    new_password_relay_domain = 'new-' + self.password_relay_domain
    mail1 = self.mail_servers[0]
    # Check new domain is refused
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(**self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr='unknown@' + new_password_relay_domain,
          to_addrs=[mail1.testmail],
          msg="Subject: Unknown sender should be rejected\n\n",
       )
    # Test existing domain works
    self.test_relay_password_auth_legitimate("Existing password domain works")
    # Request new password relay
    new_password_relay = self.requestRelayShared(
      new_password_relay_domain,
      (next(self.available_ipv6), 10025),
      {"authentication": "password"},
      'started',
    )
    # Reprocess the cluster
    for _ in range(2):
      self.waitForInstance()
    new_password_relay = new_password_relay.rerequest()
    new_password_relay.login = self.getRelaySharedLogin(new_password_relay)
    # Check new relay works
    mail1 = self.mail_servers[0]
    body = "New password auth works"
    with smtplib.SMTP(**self.relay_outbound) as smtp:
      smtp.starttls()
      smtp.login(*new_password_relay.login)
      smtp.sendmail(
        from_addr=new_password_relay.examplemail,
        to_addrs=[mail1.testmail],
        msg="Subject: New password Auth Legit\n\n" + body,
      )
    self.check_inbox(mail1.test, body)
    # Test existing domain still works after
    self.test_relay_password_auth_legitimate(
      "Existing password domain still works"
    )

  def test_relay_password_auth_legitimate(self, body=None):
    """Authenticate as <domain> on the relay's submission port
    and send as @<domain> — must be accepted."""
    mail1 = self.mail_servers[0]
    body = body or "Password auth legitimate test."
    with smtplib.SMTP(**self.relay_outbound) as smtp:
      smtp.starttls()
      smtp.login(*self.password_relay_shared.login)
      smtp.sendmail(
        from_addr=self.password_relay_shared.examplemail,
        to_addrs=[mail1.testmail],
        msg="Subject: Password Auth Legit\n\n" + body,
      )
    self.check_inbox(mail1.test, body)

  def test_relay_password_auth_impersonation_blocked(self):
    """Authenticate as <domain> on the submission port but try
    to send as @<other-domain> — relay must reject."""
    mail1 = self.mail_servers[0]
    spoofed_sender = self.ip_auth_relay_shared.examplemail
    msg = "Subject: Password Auth Impersonation\n\nThis should be rejected."
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(**self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.login(*self.password_relay_shared.login)
        smtp.sendmail(
          from_addr=spoofed_sender,
          to_addrs=[mail1.testmail],
          msg=msg,
        )

  def test_relay_password_auth_login_required(self):
    """Attempting to authenticate on the submission port with the backend IP
    but no password login must be rejected"""
    mail1 = self.mail_servers[0]
    body = "Password auth login required test."
    source = self.password_relay_shared.backend_address
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr=self.password_relay_shared.examplemail,
          to_addrs=[mail1.testmail],
          msg="Subject: Password auth login required\n\n" + body,
        )

  def test_relay_password_auth_rejected_without_tls(self):
    """Attempting to authenticate on the submission port without STARTTLS
    must be rejected — credentials must never be sent in cleartext."""
    with self.assertRaises(smtplib.SMTPNotSupportedError):
      with smtplib.SMTP(**self.relay_outbound) as smtp:
        # Attempt login without starttls — server must refuse
        smtp.login(*self.password_relay_shared.login)

  def test_relay_ip_auth_legitimate(self):
    mail1 = self.mail_servers[0]
    body = "IP auth legitimate test."
    source = self.ip_auth_relay_shared.backend_address
    with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
      smtp.starttls()
      smtp.sendmail(
        from_addr=self.ip_auth_relay_shared.examplemail,
        to_addrs=[mail1.testmail],
        msg="Subject: IP Auth Legit\n\n" + body,
      )
    self.check_inbox(mail1.test, body)

  def test_relay_ip_auth_impersonation_blocked(self):
    mail1 = self.mail_servers[0]
    body = "IP auth impersonation test."
    source = self.ip_auth_relay_shared.backend_address
    spoofed_sender = self.password_relay_shared.examplemail
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr=spoofed_sender,
          to_addrs=[mail1.testmail],
          msg="Subject: IP Auth Impersonation\n\n" + body,
        )

  def test_relay_ip_auth_unknown_ip_blocked(self):
    mail1 = self.mail_servers[0]
    body = "IP auth impersonation test."
    source = (self.free_ipv6, self.free_port)
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr=self.ip_auth_relay_shared.examplemail,
          to_addrs=[mail1.testmail],
          msg="Subject: IP Auth Impersonation\n\n" + body,
        )

  def test_relay_fingerprint_auth_legitimate(self):
    mail1 = self.mail_servers[0]
    body = "Authenticate to relay with backend client certificate"
    ssl_context = self.client_ssl_context(
      self.fingerprint_relay_shared.cert_bundle
    )
    source = self.fingerprint_relay_shared.backend_address
    with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
      smtp.starttls(context=ssl_context)
      smtp.sendmail(
        from_addr=self.fingerprint_relay_shared.examplemail,
        to_addrs=[mail1.testmail],
        msg="Subject: TLS fingerprint auth to relay\n\n" + body,
      )
    self.check_inbox(mail1.test, body)

  def test_relay_fingerprint_auth_impersonation_blocked(self):
    mail1 = self.mail_servers[0]
    body = "Impersonate to relay with backend client certificate"
    ssl_context = self.client_ssl_context(
      self.fingerprint_relay_shared.cert_bundle
    )
    source = self.fingerprint_relay_shared.backend_address
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls(context=ssl_context)
        smtp.sendmail(
          from_addr=self.password_relay_shared.examplemail,
          to_addrs=[mail1.testmail],
          msg="Subject: TLS fingerprint impersonate to relay\n\n" + body,
       )

  def test_relay_fingerprint_auth_required(self):
    mail1 = self.mail_servers[0]
    body = "Send to relay without backend client certificate"
    source = self.fingerprint_relay_shared.backend_address
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr=self.password_relay_shared.examplemail,
          to_addrs=[mail1.testmail],
          msg="Subject: Send to relay without client certificate\n\n" + body,
        )

  def test_relay_outbound_to_backend_fingerprint_verified(self):
    mail1, mail2 = self.mail_servers[:2]
    # Sanity checks
    outbound_logs = self.partitionPath(
      self.relay_nodes[0], 'var', 'log', 'outbound_postfix.log'
    )
    err_line = (
      "server certificate verification failed for %(0)s[%(0)s]:%(1)s"
        % {str(i): v for i, v in enumerate(self.smtpAddrOf(mail2))}
    )
    with open(outbound_logs) as f:
      self.assertNotIn(err_line, f.read())
    # Prepare to authenticate as mail1
    cert_bundle = self.partitionPath(
      mail1, 'etc', 'postfix', 'ssl', 'postfix-backend.bundle.pem'
    )
    mail1_ssl_context = self.client_ssl_context(cert_bundle)
    # Rotate mail2 certificates without informing the relay
    rotate = self.partitionPath(mail2, 'bin', 'postfix-certificate-rotate')
    for _ in range(2):
      subprocess.check_output((rotate))
      self.slapos('node', 'instance', '--only', mail2.getId())
    # Send to outbound addressed to mail2
    err_body = "(Mail1 --->) Outbound --x--> Mail2"
    with smtplib.SMTP(**self.relay_outbound) as smtp:
      smtp.starttls(context=mail1_ssl_context)
      smtp.sendmail(
        from_addr=mail1.testmail,
        to_addrs=[mail2.testmail],
        msg="Subject: Mail2 fingerprint is invalid\n\n" + err_body,
      )
    # Check outbound refuses to send to mail2
    self.check_not_in_inbox(mail2.test, err_body)
    with open(outbound_logs) as f:
      self.assertIn(err_line, f.read())
    # Reprocess relay to inform of certificate rotation
    self.slapos('node', 'instance', '--only', self.relay_cluster.getId())
    relay_nodes = ','.join(p.getId() for p in self.relay_nodes)
    self.slapos('node', 'instance', '--only', relay_nodes)
    # Check outbound accepts to send to mail2
    ok_body = "(Mail1 --->) Outbound ---> Mail2"
    with smtplib.SMTP(**self.relay_outbound) as smtp:
      smtp.starttls(context=mail1_ssl_context)
      smtp.sendmail(
        from_addr=mail1.testmail,
        to_addrs=[mail2.testmail],
        msg="Subject: Mail2 fingerprint is verified\n\n" + ok_body,
      )
    self.check_inbox(mail2.test, ok_body)

  def test_relay_inbound_to_backend_fingerprint_verified(self):
    unknown = self.unknown_mailserver
    mail2 = self.mail_servers[1]
    # Use a dedicated recpient account to ensure recipient is not yet cached
    # in verify cache, so that this tet behaves consistently.
    self.activate_mail_account(mail2.alice, 'alice123')
    # Rotate mail2 certificates without informing the relay
    rotate = self.partitionPath(mail2, 'bin', 'postfix-certificate-rotate')
    for _ in range(2):
      subprocess.check_output((rotate))
      self.slapos('node', 'instance', '--only', mail2.getId())
    # Check inbound refuses to send to alice@mail2
    err_body = "(Unknown --->) Inbound --x--> Alice@Mail2"
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      with smtplib.SMTP(**self.relay_inbound) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr=unknown.testmail,
          to_addrs=[mail2.alice.mail],
          msg="Subject: Mail2 fingerprint is invalid\n\n" + err_body,
        )
      self.assertIn("Server certificate not verified", str(exc.exception))
    # Reprocess relay to inform of certificate rotation
    self.slapos('node', 'instance', '--only', self.relay_cluster.getId())
    relay_nodes = ','.join(p.getId() for p in self.relay_nodes)
    self.slapos('node', 'instance', '--only', relay_nodes)
    # Check inbound accepts to send to mail2
    ok_body = "(Unknown --->) Inbound ---> Alice@Mail2"
    with smtplib.SMTP(**self.relay_inbound) as smtp:
      smtp.starttls()
      smtp.sendmail(
        from_addr=unknown.testmail,
        to_addrs=[mail2.alice.mail],
        msg="Subject: Mail2 fingerprint is verified\n\n" + ok_body,
      )
    self.check_inbox(mail2.alice, ok_body)

  def test_relay_auth_sender_to_untransportable_recipient_rejected(self):
    """Mail from an authentified backend domain that does not have a proxy
    to an external address must be rejected directly by the relay."""
    msg = "Subject: No Proxy Test\n\nThis should be rejected - untransportable"
    # Connect directly to the relay with authentification
    # The relay should reject because this sender has no proxy configured
    ssl_context = self.client_ssl_context(
      self.fingerprint_relay_shared.cert_bundle
    )
    source = self.fingerprint_relay_shared.backend_address
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(source_address=source, **self.relay_outbound) as smtp:
        smtp.starttls(context=ssl_context)
        smtp.sendmail(
          from_addr=self.fingerprint_relay_shared.examplemail,
          to_addrs=['unknown@' + self.unknown_domain],
          msg=msg,
        )

  def test_server_authenticated_relay_with_client_tls(self):
    mailserver = self.mail_servers[0]
    for i, relay_node in enumerate(self.relay_nodes):
      body = "Authenticate to backend with relay %d's client certificates" % i
      cert_bundle = self.partitionPath(
        relay_node, 'etc', 'postfix', 'ssl', 'postfix.bundle.pem'
      )
      ssl_context = self.client_ssl_context(cert_bundle)
      addr = mailserver.smtp_addr
      timeout = self.smtp_timeout
      source = (self.free_ipv6, self.free_port)
      with smtplib.SMTP(*addr, timeout=timeout, source_address=source) as smtp:
        smtp.starttls(context=ssl_context)
        smtp.sendmail(
          from_addr=self.password_relay_shared.examplemail,
          to_addrs=[mailserver.testmail],
          msg="Subject: TLS fingerprint auth as relay\n\n" + body,
        )
      self.check_inbox(mailserver.test, body)

  def test_server_non_authenticated_relay_rejected(self):
    msg = "Subject: Unauthenticated Connection\n\nThis should be rejected."
    mailserver = self.mail_servers[0]
    addr = mailserver.smtp_addr
    timeout = self.smtp_timeout
    source = (self.free_ipv6, self.free_port)
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(*addr, timeout=timeout, source_address=source) as smtp:
        smtp.starttls()
        smtp.sendmail(
          from_addr=self.password_relay_shared.examplemail,
          to_addrs=[mailserver.testmail],
          msg=msg,
        )

  def test_server_authenticated_sender_impersonation_blocked(self):
    msg = "Subject: Authenticated Connection with spoofed sender\n\nReject it."
    mailserver = self.mail_servers[0]
    addr = mailserver.smtp_addr
    timeout = self.smtp_timeout
    source = (self.free_ipv6, self.free_port)
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(*addr, timeout=timeout, source_address=source) as smtp:
        smtp.starttls()
        smtp.login(mailserver.testmail, self.testmail_password)
        smtp.sendmail(
          from_addr='unknown@' + mailserver.domain,
          to_addrs=[mailserver.testmail],
          msg=msg,
        )

  def test_server_authenticated_sender_unknown_domain_blocked(self):
    msg = "Subject: Authenticated Connection with spoofed sender\n\nReject it."
    mailserver = self.mail_servers[0]
    addr = mailserver.smtp_addr
    timeout = self.smtp_timeout
    source = (self.free_ipv6, self.free_port)
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(*addr, timeout=timeout, source_address=source) as smtp:
        smtp.starttls()
        smtp.login(mailserver.testmail, self.testmail_password)
        smtp.sendmail(
          from_addr='unknown@' + self.unknown_domain,
          to_addrs=[mailserver.testmail],
          msg=msg,
        )

  def test_spf_impersonation_rejected(self):
    mail1 = self.mail_servers[0]
    msg_body = "This inbound impersonation should be rejected by SPF."
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(**self.relay_inbound) as smtp:
        smtp.sendmail(
          from_addr="testmail@spf-always-fail.messwithdns.test.rapid.space",
          to_addrs=[mail1.testmail],
          msg=f"Subject: SPF Impersonation\n\n{msg_body}",
        )
    self.check_not_in_inbox(mail1.test, msg_body, wait_time=5)

  def test_inbound_internal_sender_domain_rejected(self):
    mail1 = self.mail_servers[0]
    msg_body = "This inbound email should be rejected for spoofing an internal sender."
    with self.assertRaises(smtplib.SMTPRecipientsRefused):
      with smtplib.SMTP(**self.relay_inbound) as smtp:
        smtp.sendmail(
          from_addr=mail1.testmail,
          to_addrs=[mail1.testmail],
          msg=f"Subject: Inbound Internal Sender Spoof\n\n{msg_body}",
        )

  def test_spf_pass(self):
    mail1 = self.mail_servers[0]
    msg_body = "This inbound email should bypass greylisting on first delivery."
    with smtplib.SMTP(**self.relay_inbound) as smtp:
      smtp.sendmail(
        from_addr="testmail@spf-always-pass.messwithdns.test.rapid.space",
        to_addrs=[mail1.testmail],
        msg=f"Subject: SPF Pass\n\n{msg_body}",
      )
    self.check_inbox(mail1.test, msg_body)

  def test_greylist_whitelist_recipient(self):
    mail2 = self.mail_servers[1]
    msg_body = "This inbound email should bypass greylisting on first delivery."
    with smtplib.SMTP(**self.relay_inbound) as smtp:
      smtp.sendmail(
        from_addr='unknown@' + self.unknown_domain,
        to_addrs=[mail2.testmail],
        msg=f"Subject: Mock SPF Pass\n\n{msg_body}",
      )
    self.check_inbox(mail2.test, msg_body)


class E2E(E2ETestCase):
  instance_max_retry = 4

  mail_server_domains = ["mail%d.domain.lan" % i for i in range(1, 4)]
  external_domains = ["external%d.domain.lan" % i for i in range(1, 3)]
  unknown_domain = "unknown.domain.lan"
  testmail_password = 'password123'
  omailgw_relay_hostname = 'relay.one.lan'

  @classmethod
  def requestDefaultInstance(cls, state="started"):
    external_mail_servers = [
      cls.requestExternalMailServer(external_domain, state)
      for external_domain in cls.external_domains
    ]
    omailgw = cls.requestOMailGw('omailgw', state)
    prerequired = external_mail_servers + [omailgw]
    if not (all(e.getConnectionParameterDict() for e in prerequired)):
      # requestDefaultInstance is called twice by the framework:
      # the first time to make the initial requests, and the second
      # time after the framework ran waitForInstance, to obtain the
      # connection dict (a first request always returns an empty dict).
      # We need to run waitForInstance directly here to pass the connection
      # dict of the external mail servers to the cluster parameters. But we
      # don't need to do it the second time, when the external mail servers
      # already have an up to date non-empty connection dict.
      cls.waitForInstance()
      external_mail_servers = [e.rerequest() for e in external_mail_servers]
      omailgw = omailgw.rerequest()
    cls.external_mail_servers = external_mail_servers
    cls.omailgw = omailgw
    external = [cls.getConnectionDict(e) for e in external_mail_servers]
    omailgw_connection = cls.getConnectionDict(omailgw)
    cls.relay_cluster = relay_cluster = cls.requestRelayCluster(
      topology = {
        "relay-one": {"fqdn": cls.omailgw_relay_hostname},
      },
      # Request rate-limits on both proxies to make sure there are no issues
      # when there are multiple custom limits in policyd-rate-limit config
      proxy_map = {
        "external-proxy-1": {
          "host": external[0]['imap-smtp-ipv6'],
          "port": int(external[0]['smtp-port']),
          "domains": cls.mail_server_domains[:-1],
          "rate-limits": [
            {"cap": 1000000, "per": 1}, # extremly much/second, no real limit
          ],
        },
        "external-proxy-2": {
          "host": external[1]['imap-smtp-ipv6'],
          "port": int(external[1]['smtp-port']),
          "domains": cls.mail_server_domains[-1:],
          "rate-limits": [
            {"cap": 1, "per": 3600}, # 1 mail/hour max
          ],
        },
      },
      extra = {
        "greylisting": {
          "greylisting-delay": 5,
        },
        "fluentbit": {
          'enable': True,
          'host': omailgw_connection['fluentd-host'],
          'port': int(omailgw_connection['fluentd-port']),
          'shared-key': omailgw_connection['fluentd-shared-key'],
        },
      },
      state = state,
    )
    cls.mail_servers = mail_servers = [
      cls.requestMailServer(domain, state) for domain in cls.mail_server_domains
    ]
    if not all(s.getConnectionParameterDict() for s in mail_servers):
      # Due to brittle "publish only new accounts" logic, mail servers must be
      # ready before requesting mail accounts, as otherwise account connection
      # parameters may never be published. XXX: this is a defect.
      cls.waitForInstance()
    rate_limits = {'sending-rate-limits': [{'cap': 1, 'per': 3600}]}
    for server in mail_servers:
      server.alice = cls.requestMailAccount('alice', server, rate_limits, state)
    # Request additional rate-limited accounts on one of the servers to make
    # sure there are no issues when there are multiple custom limits in
    # policyd-rate-limit config
    server.bob = cls.requestMailAccount('bob', server, rate_limits, state)
    server.eve = cls.requestMailAccount('eve', server, rate_limits, state)
    # We need to return an instance here because the framework expects it.
    return relay_cluster

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    # Fetch instance information for use in tests
    cls.external_mail_server = cls.external_mail_servers[0]
    cls.omailgw_api_url = cls.getConnectionDict(cls.omailgw)['api-url']
    cls.omailgw_token = cls.omailgwLogin(cls.omailgw)
    relay_host = cls.getRelayHost(cls.relay_cluster)
    cls.relay_inbound = {
      'host': relay_host,
      'port': cls.relay_inbound_port,
      'timeout': cls.smtp_timeout,
    }
    cls.relay_outbound = {
      'host': relay_host,
      'port': cls.relay_outbound_port,
      'timeout': cls.smtp_timeout,
    }
    cls.relay_nodes = cls.getRelayNodes()
    for server in cls.mail_servers + cls.external_mail_servers:
      server.smtp_addr = cls.smtpAddrOf(server)
      server.imap_addr = cls.imapAddrOf(server)

  def _managesieve(self, account, script_name, script_content):
    """Upload and activate (or deactivate) a sieve script via ManageSieve,
    the same protocol SnappyMail uses."""
    host = self.getConnectionDict(account.server)['imap-smtp-ipv6']
    sock = socket.create_connection((host, 4190), timeout=30)

    def recv_response():
      lines = []
      while True:
        line = b''
        while not line.endswith(b'\r\n'):
          c = sock.recv(1)
          if not c:
            raise ConnectionError("ManageSieve: connection closed")
          line += c
        line = line.decode('utf-8').strip()
        lines.append(line)
        if line.startswith(('OK', 'NO', 'BYE')):
          return lines

    def send(cmd):
      sock.sendall((cmd + '\r\n').encode('utf-8'))

    recv_response()  # greeting

    send('STARTTLS')
    resp = recv_response()
    self.assertTrue(resp[-1].startswith('OK'), f"STARTTLS: {resp}")

    sock = self._get_ssl_context().wrap_socket(sock)
    recv_response()  # post-TLS capabilities

    creds = base64.b64encode(
      b'\0' + account.mail.encode()
      + b'\0' + account.password.encode()
    ).decode()
    send(f'AUTHENTICATE "PLAIN" "{creds}"')
    resp = recv_response()
    self.assertTrue(resp[-1].startswith('OK'), f"AUTH: {resp}")

    if script_content is not None:
      data = script_content.encode('utf-8')
      send(f'PUTSCRIPT "{script_name}" {{{len(data)}+}}')
      sock.sendall(data + b'\r\n')
      resp = recv_response()
      self.assertTrue(resp[-1].startswith('OK'), f"PUTSCRIPT: {resp}")
      send(f'SETACTIVE "{script_name}"')
    else:
      send('SETACTIVE ""')
    resp = recv_response()
    self.assertTrue(resp[-1].startswith('OK'), f"SETACTIVE: {resp}")

    send('LOGOUT')
    sock.close()

  def check_from_header(self, msg, expected_name, expected_sender):
    self.assertEqual(
      [(a.display_name, a.addr_spec)
       for x in msg.get_all('From') for a in x.addresses],
      [(expected_name, expected_sender)],
    )

  def test_servers(self):
    for server in self.mail_servers:
      params = self.getConnectionDict(server)
      self.assertIn('imap-port', params, "Vibe check")

  def test_send_email(self):
    # each mail server has testmail@{{domain}}:password123::
    from_mail, to_mail = self.mail_servers[:2]
    send_timestamp = int(time.time())
    self.check_mail_e2e(
      from_mail.test,
      to_mail.test,
      "This is a test email.",
    )
    self.check_omailgw_received_mail(
      relay_hostname=self.omailgw_relay_hostname,
      sender=from_mail.testmail,
      recipient=to_mail.testmail,
      after_timestamp=send_timestamp,
    )

  def test_send_email_to_external(self):
    self.check_mail_e2e(
      self.mail_servers[0].test,
      self.external_mail_server.test,
      "This is a test email to external server.",
    )

  def test_send_email_via_proxy2_with_rate_limit(self):
    """Mail from a domain whitelisted in the second proxy entry is routed
    through the second external relay and arrives at the second external
    mail server."""
    from_server = self.mail_servers[-1]
    to_server = self.external_mail_servers[1]
    # Check first email reaches external destination
    self.check_mail_e2e(
      from_server.test,
      to_server.test,
      "This is a test email routed via the second proxy.",
    )
    # Check second email is rejected
    from_cert_bundle = self.partitionPath(
      from_server, 'etc', 'postfix', 'ssl', 'postfix-backend.bundle.pem'
    )
    # XXX use source_address
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      with smtplib.SMTP(**self.relay_outbound) as smtp:
        smtp.starttls(context=self.client_ssl_context(from_cert_bundle))
        smtp.sendmail(
          from_addr=from_server.testmail,
          to_addrs=[to_server.testmail],
          msg=f"Subject: Test Second Email to External\n\n2"
        )
    self.assertIn("Rate limit reach", str(exc.exception))
    # Check un-normalized domain is still rate-limited
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      with smtplib.SMTP(**self.relay_outbound) as smtp:
        smtp.starttls(context=self.client_ssl_context(from_cert_bundle))
        smtp.sendmail(
          from_addr=from_server.testmail.upper(),
          to_addrs=[to_server.testmail],
          msg=f"Subject: Test Capitalized Email to External\n\n2"
        )
    self.assertIn("Rate limit reach", str(exc.exception))
    # Check relay-internal mails are not rate limited
    self.check_mail_e2e(
      from_server.test,
      self.mail_servers[0].test,
      "This is an internal test email not rate-limited",
    )

  def test_server_account_rate_limit(self):
    # Activate two accounts
    from_server, to_server = self.mail_servers[:2]
    from_account, to_account = from_server.alice, to_server.alice
    self.activate_mail_account(from_account, 'alice123')
    self.activate_mail_account(to_account, 'alice456')
    # Check first email reaches external destination
    self.check_mail_e2e(
      from_account,
      to_account,
      "This is a test email from a rate-limited account"
    )
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      self.send_email(
        from_account,
        to_account,
        "Test second email from rate-limited account",
      )
    self.assertIn("Rate limit reach", str(exc.exception))
    # Check un-normalized address is still rate-limited
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      self.send_email(
        from_account,
        to_account,
        "Test email with capitalized sender from rate-limited account",
        send_as=from_account.mail.upper(),
      )
    self.assertIn("Rate limit reach", str(exc.exception))
    # Check +foo addresses do not allow bypassing rate limit
    # (they don't because Postfix rejects them as not matching the SASL user)
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      self.send_email(
        from_account,
        to_account,
        "Test email with sender+foo@ from rate-limited account",
        send_as='+foo@'.join(from_account.mail.split('@')),
      )
    self.assertIn("not owned by user " + from_account.mail, str(exc.exception))
    # Check un-normalized login is still rate-limited
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      self.send_email(
        from_account,
        to_account,
        "Test email with capitalized sender from rate-limited account",
        login=from_account.mail.upper(),
      )
    self.assertIn("Rate limit reach", str(exc.exception))
    # Check server-internal mails are not rate limited
    self.check_mail_e2e(
      from_account,
      from_server.test,
      "This is an internal test email not rate-limited",
    )

  def test_send_email_from_external_via_relay(self):
    # try sending a mail from external to mail1 via the relay
    mail1 = self.mail_servers[0]
    msg_body = "This is a test email from external via relay."
    # first try, greylisted
    with self.assertRaises(smtplib.SMTPRecipientsRefused) as exc:
      with smtplib.SMTP(**self.relay_inbound) as smtp:
        smtp.sendmail(
          from_addr=self.external_mail_server.testmail,
          to_addrs=[mail1.testmail],
          msg=f"Subject: Test Email from External\n\n{msg_body}"
        )

    for _addr, (code, _msg) in exc.exception.recipients.items():
      self.assertEqual(code, 450, f"Expected 450 greylisting, got {code}: {_msg}")

    time.sleep(10)

    with smtplib.SMTP(**self.relay_inbound) as smtp:
      smtp.sendmail(
        from_addr=self.external_mail_server.testmail,
        to_addrs=[mail1.testmail],
        msg=f"Subject: Test Email from External\n\n{msg_body}"
      )
    # Verify email was received at mail1
    self.check_inbox(mail1.test, msg_body)

  def test_sender_restriction_legitimate(self):
    """mail1 (whitelisted) sends as @mail1.domain.lan through the relay to
    mail2 — this is a legitimate sender domain and must be accepted."""
    mail1, mail2 = self.mail_servers[:2]
    self.check_mail_e2e(
      mail1.test,
      mail2.test,
      "This is a legitimate sender domain test.",
    )

  def test_sieve_redirect(self):
    """Upload via ManageSieve on mail2 the sieve script that SnappyMail
    generates for a forwarding rule, send from mail1, and verify that the
    mail arrives at mail3 with the header that bin/dovecot-sendmail edits.
    Also upload a redirect from mail3 to mail1, and verify the mail that
    arrives at mail1."""
    mail1, mail2, mail3 = self.mail_servers
    self._managesieve(
      mail2.test, 'redirect', 'redirect "%s";\n' % mail3.testmail)
    self.addCleanup(self._managesieve, mail2.test, None, None)
    self._managesieve(
      mail3.test, 'redirect',
      'require "copy";\nredirect :copy "%s";\n' % mail1.testmail)
    self.addCleanup(self._managesieve, mail3.test, None, None)
    body = "Sieve redirect via ManageSieve test"
    # The display name is encoded and contains a comma.
    self.send_email(mail1.test, mail2.test, body, header=(
      'From: =?UTF-8?Q?M=C3=BCller=2C_Hans?= <%s>\n' % mail1.testmail))
    mailmsg = self.check_inbox(mail3.test, body)
    msg = email.message_from_string(mailmsg, policy=email.policy.default)
    self.assertEqual(
      [(a.display_name, a.addr_spec) for a in msg['Reply-To'].addresses],
      [('Müller, Hans', mail1.testmail)],
    )
    self.check_from_header(
      msg,
      'Müller, Hans (%s) via' % mail1.testmail.replace('@', ' at '),
      mail2.testmail)
    self.assertEqual(msg.get_all('X-Forwarded-To'), [mail3.testmail])
    self.assertIn("Return-Path: <%s>" % mail2.testmail, mailmsg)
    mailmsg = self.check_inbox(mail1.test, body)
    msg = email.message_from_string(mailmsg, policy=email.policy.default)
    self.assertEqual(
      [(a.display_name, a.addr_spec) for a in msg['Reply-To'].addresses],
      [('Müller, Hans', mail1.testmail)],
    )
    self.check_from_header(
      msg,
      'Müller, Hans (%s) via (%s) via' % (
        mail1.testmail.replace('@', ' at '),
        mail2.testmail.replace('@', ' at ')),
      mail3.testmail)
    self.assertEqual(
      msg.get_all('X-Forwarded-To'), [mail1.testmail, mail3.testmail])
    self.assertIn("Return-Path: <%s>" % mail3.testmail, mailmsg)

  def test_sieve_redirect_same_domain(self):
    """Upload via ManageSieve on mail1.bob the sieve script that SnappyMail
    generates for a forwarding rule, send from mail1.alice, and verify that the
    mail arrives at mail1.eve with the header that bin/dovecot-sendmail edits."""
    mail = self.mail_servers[-1]
    alice, bob, eve = mail.alice, mail.bob, mail.eve
    self.activate_mail_account(alice, 'alice456')
    self.activate_mail_account(bob, 'bob789')
    self.activate_mail_account(eve, 'eve123')
    self._managesieve(bob, 'redirect', 'redirect "%s";\n' % eve.mail)
    self.addCleanup(self._managesieve, bob, None, None)

    body = "Sieve redirect via ManageSieve test from Alice to Bob"
    self.send_email(alice, bob, body, header=(
      'From: Alice <%s>\n' % alice.mail))
    mailmsg = self.check_inbox(eve, body)
    msg = email.message_from_string(mailmsg, policy=email.policy.default)
    self.check_from_header(msg, 'Alice (%s) via' % alice.mail, bob.mail)

    body = "Sieve redirect via ManageSieve test from ''"
    self.send_email(alice, bob, body, header=('From: %s\n' % alice.mail))
    mailmsg = self.check_inbox(eve, body)
    msg = email.message_from_string(mailmsg, policy=email.policy.default)
    self.check_from_header(msg, '%s via' % alice.mail, bob.mail)

  def test_sieve_redirect_two_rules(self):
    """Two forwarding rules of mail2 match the same mail. Each recipient
    gets only its own address in X-Forwarded-To. The second rule tests the
    original From. The copy that the second rule keeps in INBOX is the
    original mail."""
    mail1, mail2, mail3 = self.mail_servers
    external = self.external_mail_server
    sieve_script = (
      'require ["fileinto"];\n'
      'redirect "%(mail3)s";\n'
      'if address :is "from" "%(mail1)s" {\n'
      '  fileinto "INBOX";\n'
      '  redirect "%(external)s";\n'
      '}\n'
    ) % {
      'mail1': mail1.testmail,
      'mail3': mail3.testmail,
      'external': external.testmail,
    }
    self._managesieve(mail2.test, 'redirect', sieve_script)
    self.addCleanup(self._managesieve, mail2.test, None, None)

    body = "Sieve redirect with two rules test"
    self.send_email(mail1.test, mail2.test, body,
      header='From: %s\n' % mail1.testmail)
    for account in (mail3.test, external.test):
      msg = email.message_from_string(
        self.check_inbox(account, body), policy=email.policy.default)
      self.check_from_header(
        msg, '%s via' % mail1.testmail.replace('@', ' at '), mail2.testmail)
      self.assertEqual(msg.get_all('Reply-To'), [mail1.testmail])
      self.assertEqual(msg.get_all('X-Forwarded-To'), [account.mail])
    msg = email.message_from_string(
      self.check_inbox(mail2.test, body), policy=email.policy.default)
    self.assertEqual(msg.get_all('From'), [mail1.testmail])
    self.assertIsNone(msg['Reply-To'])
    self.assertIsNone(msg['X-Forwarded-To'])

  def test_sieve_redirect_to_author(self):
    """mail2 redirects to all its members, like a shared address. The
    author of the mail is a member, and does not get the mail back. The
    other member get the mail."""
    mail1, mail2, mail3 = self.mail_servers
    # The redirect to the author comes first, so that its mail goes out
    # before the mail that check_inbox waits for.
    self._managesieve(mail2.test, 'redirect', 'redirect "%s";\nredirect "%s";\n'
      % (mail1.testmail, mail3.testmail))
    self.addCleanup(self._managesieve, mail2.test, None, None)

    body = "Sieve redirect to author test"
    self.send_email(mail1.test, mail2.test, body,
      header='From: Author <%s>\n' % mail1.testmail)
    self.check_inbox(mail3.test, body)
    self.check_not_in_inbox(mail1.test, body)

  def test_server_certificate_rotation(self):
    server = self.mail_servers[0]
    rotate = self.partitionPath(server, 'bin', 'postfix-certificate-rotate')
    fingerprint = self.partitionPath(
      server, 'etc', 'postfix', 'ssl', 'postfix-backend.fingerprint')
    next_fingerprint = self.partitionPath(
      server, 'etc', 'postfix', 'ssl', 'postfix-backend.next.fingerprint')
    # check server before rotation
    self.assertTrue(os.path.exists(fingerprint))
    self.assertTrue(os.path.exists(next_fingerprint))
    with open(fingerprint) as f:
      tls_fingerprint = f.read().split('=', 1)[1].strip()
    with open(next_fingerprint) as f:
      tls_next_fingerprint = f.read().split('=', 1)[1].strip()
    # check relay nodes before rotation
    for relay_node in self.relay_nodes:
      relay_node.tls_policy_map = self.partitionPath(
        relay_node, 'etc', 'postfix', 'backend_tls_policy_map')
      with open(relay_node.tls_policy_map) as f:
        tls_policy_map = f.read()
      self.assertIn(tls_fingerprint, tls_policy_map)
      self.assertIn(tls_next_fingerprint, tls_policy_map)
    # rotate (simulate cron)
    subprocess.check_output((rotate))
    self.assertFalse(os.path.exists(fingerprint))
    # reprocess and check server
    self.slapos('node', 'instance', '--only', server.getId())
    self.assertTrue(os.path.exists(fingerprint))
    with open(fingerprint) as f:
      self.assertEqual(f.read().split('=', 1)[1].strip(), tls_next_fingerprint)
    with open(next_fingerprint) as f:
      tls_next_next_fingerprint = f.read().split('=', 1)[1].strip()
    # reprocess and check cluster
    relay_nodes = ','.join(p.getId() for p in self.relay_nodes)
    self.slapos('node', 'instance', '--only', self.relay_cluster.getId())
    self.slapos('node', 'instance', '--only', relay_nodes)
    for relay_node in self.relay_nodes:
      with open(relay_node.tls_policy_map) as f:
        tls_policy_map = f.read()
      self.assertNotIn(tls_fingerprint, tls_policy_map)
      self.assertIn(tls_next_fingerprint, tls_policy_map)
      self.assertIn(tls_next_next_fingerprint, tls_policy_map)

  def test_relay_certificate_rotation(self):
    server = self.mail_servers[0]
    relay_node = self.relay_nodes[0]
    rotate = self.partitionPath(relay_node, 'bin', 'postfix-certificate-rotate')
    fingerprint = self.partitionPath(
      relay_node, 'etc', 'postfix', 'ssl', 'postfix.fingerprint')
    next_fingerprint = self.partitionPath(
      relay_node, 'etc', 'postfix', 'ssl', 'postfix.next.fingerprint')
    # check relay before rotation
    self.assertTrue(os.path.exists(fingerprint))
    self.assertTrue(os.path.exists(next_fingerprint))
    with open(fingerprint) as f:
      tls_fingerprint = f.read().split('=', 1)[1].strip()
    with open(next_fingerprint) as f:
      tls_next_fingerprint = f.read().split('=', 1)[1].strip()
    # check server nodes before rotation
    relay_clientcerts = self.partitionPath(
      server, 'etc', 'postfix', 'relay_clientcerts')
    with open(relay_clientcerts) as f:
      clientcerts = f.read()
    self.assertIn(tls_fingerprint, clientcerts)
    self.assertIn(tls_next_fingerprint, clientcerts)
    # rotate (simulate cron)
    subprocess.check_output((rotate))
    self.assertFalse(os.path.exists(fingerprint))
    # reprocess and check relay node
    self.slapos('node', 'instance', '--only', relay_node.getId())
    self.assertTrue(os.path.exists(fingerprint))
    with open(fingerprint) as f:
      self.assertEqual(f.read().split('=', 1)[1].strip(), tls_next_fingerprint)
    with open(next_fingerprint) as f:
      tls_next_next_fingerprint = f.read().split('=', 1)[1].strip()
    # reprocess and check relay cluster and server
    self.slapos('node', 'instance', '--only', self.relay_cluster.getId())
    self.slapos('node', 'instance', '--only', server.getId())
    with open(relay_clientcerts) as f:
      clientcerts = f.read()
    self.assertNotIn(tls_fingerprint, clientcerts)
    self.assertIn(tls_next_fingerprint, clientcerts)
    self.assertIn(tls_next_next_fingerprint, clientcerts)


class CustomOutbound(E2ETestCase):
  instance_max_retry = 4

  custom_domain = 'custom-outbound.domain.lan'

  @classmethod
  def requestDefaultInstance(cls, state="started"):
    relay_cluster = cls.requestRelayCluster(
      topology = {
        "relay-one": {"fqdn": "relay.one.lan"},
      },
      proxy_map = {},
      extra = {},
      state = state
    )
    password_relay_shared = cls.requestRelayShared(
      cls.custom_domain,
      # Use whatever IPv6, this test will not send to it
      (cls.getPartitionIPv6(relay_cluster.getId()), 10025),
      {"authentication": "password"},
      state,
    )
    if not password_relay_shared.getConnectionParameterDict():
      # Process partitions to obtain the connection dict of the password relay
      cls.waitForInstance()
      relay_cluster = relay_cluster.rerequest()
      password_relay_shared = password_relay_shared.rerequest()
    cls.relay_cluster = relay_cluster
    cls.password_relay_shared = password_relay_shared
    relay_host = cls.getRelayHost(relay_cluster)
    relay_user, password = cls.getRelaySharedLogin(password_relay_shared)
    cls.custom_mailserver = custom_mailserver = cls.requestMailServer(
      cls.custom_domain,
      state,
      extra={
        "inbound-relay": {"enable": False},
        "outbound-relay": {
          "host": relay_host,
          "port": cls.relay_outbound_port,
          "user": relay_user,
          "password": password,
        }
      },
    )
    cls.mailserver = mailserver = cls.requestMailServer(
      'mail.domain.lan',
      state,
    )
    return custom_mailserver

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    # Fetch instance information for use in tests
    for server in (cls.custom_mailserver, cls.mailserver):
      server.smtp_addr = cls.smtpAddrOf(server)
      server.imap_addr = cls.imapAddrOf(server)

  def test_send_via_custom_outbound_relay(self):
    self.check_mail_e2e(
      self.custom_mailserver.test,
      self.mailserver.test,
      "This is a test email.",
    )

