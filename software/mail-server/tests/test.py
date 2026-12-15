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

import os
import re
import shutil
import socket
import subprocess
import imaplib
import json
import smtplib
import ssl
import tempfile
import time
import urllib.parse
import urllib.request

from contextlib import contextmanager
from email.mime.text import MIMEText

from slapos.testing.testcase import makeModuleSetUpAndTestCaseClass
from slapos.slap.standalone import SlapOSNodeCommandError

setUpModule, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(
  os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "software.cfg"))
)


def snappymail_login(webmail_url, email, password):
  """Log in to SnappyMail and return a function that runs a JSON action."""
  ssl_context = ssl.create_default_context()
  ssl_context.check_hostname = False
  ssl_context.verify_mode = ssl.CERT_NONE
  webmail_url = webmail_url.rstrip('/') + '/'
  opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(),
    urllib.request.HTTPSHandler(context=ssl_context))
  with opener.open(webmail_url + '?/AppData/0/0/', timeout=10) as response:
    session = {'token': json.load(response)['System']['token']}

  def json_action(action, **params):
    request = urllib.request.Request(
      webmail_url + '?/Json/&q[]=/0/',
      data=json.dumps(dict(params, Action=action)).encode(),
      headers={
        'Content-Type': 'application/json',
        'X-SM-Token': session['token'],
      })
    with opener.open(request, timeout=30) as response:
      result = json.load(response)
    if not result.get('Result'):
      raise AssertionError(result)
    return result['Result']

  # The login starts a new session, with a new token.
  session['token'] = json_action(
    'Login', Email=email, Password=password)['System']['token']
  return json_action


def get_served_certificate_der(host, port, protocol, server_name=None):
  """Return the certificate that the server sends, in DER form.

  protocol is "smtp" for SMTP with STARTTLS, or "tls" for implicit TLS.
  server_name is the name sent in the TLS SNI extension, no SNI if None.
  """
  ssl_context = ssl.create_default_context()
  ssl_context.check_hostname = False
  ssl_context.verify_mode = ssl.CERT_NONE
  if protocol == 'tls':
    with socket.create_connection((host, port), timeout=30) as sock:
      with ssl_context.wrap_socket(sock, server_hostname=server_name) as tls:
        return tls.getpeercert(binary_form=True)
  smtp = smtplib.SMTP(host, port, timeout=30)
  try:
    smtp.ehlo()
    code, message = smtp.docmd('STARTTLS')
    if code != 220:
      raise AssertionError('STARTTLS refused: %s %s' % (code, message))
    with ssl_context.wrap_socket(smtp.sock, server_hostname=server_name) as tls:
      return tls.getpeercert(binary_form=True)
  finally:
    smtp.close()


def pem_to_der(pem):
  """Return the first certificate of a PEM bundle, in DER form."""
  header = '-----BEGIN CERTIFICATE-----'
  footer = '-----END CERTIFICATE-----'
  start = pem.index(header)
  end = pem.index(footer, start) + len(footer)
  return ssl.PEM_cert_to_DER_cert(pem[start:end])

def pem_to_ders(pem):
  """Return the certificates of a PEM bundle, in DER form."""
  return [ssl.PEM_cert_to_DER_cert(m.group()) for m in re.finditer(
    r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', pem, re.S)]

class PostfixTestCase(SlapOSInstanceTestCase):
  __partition_reference__ = 'p'

  def _get_ssl_context(self):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx

  def check_imap(self, address, password):
    """Test IMAP login with STARTTLS and given address and password"""
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    host = parameter_dict["imap-smtp-ipv6"]
    imap = None
    try:
      imap = imaplib.IMAP4(host, int(parameter_dict["imap-port"]), timeout=10)
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login(address, password)
      imap.select("INBOX")
      result, data = imap.search(None, "ALL")
      self.assertEqual(result, "OK")
    except Exception as e:
      self.fail(f"IMAP login failed for {address}: {e}")
    finally:
      if imap:
        imap.logout()

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      "_": json.dumps(
        {
          "mail-domains": [
            "example.com",
            "bogofilter-test.example.com",
            "bogofilter-training.example.com",
          ],
          "inbound-relay": {"enable": False},
          "test-account": True,  # Enable test account creation
        }
      )
    }
  
  @classmethod
  def requestDefaultInstance(cls, state: str = "started"):
    default_instance = super(PostfixTestCase, cls).requestDefaultInstance(state)
    cls.waitForInstance()
    for address in [
      "alice@example.com",
      "bob@example.com"
    ]:
      cls.requestSlaveInstanceForAccount(address, state=state)
    cls.requestSlaveInstanceForAccount("alice@example.com", suffix="-test", state=state)
    return default_instance
  
  @classmethod
  def requestSlaveInstanceForAccount(cls, address, suffix="", state: str = "started", additional={}):
    software_url = cls.getSoftwareURL()
    param_dict = {"address": address, **additional}
    return cls.slap.request(
      software_release=software_url,
      partition_reference="SLAVE-%s%s" % (address.replace('@', '-'), suffix),
      partition_parameter_kw={'_': json.dumps(param_dict)},
      shared=True,
      software_type='default',
      state=state,
    )

  def test_postfix(self):
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    host = parameter_dict["imap-smtp-ipv6"]
    try:
      server = smtplib.SMTP(host, int(parameter_dict["smtp-port"]), timeout=10)
      server.quit()
    except Exception as e:
      self.fail(f"SMTP connection failed: {e}")

  def test_postfix_host_name(self):
    """Without mua-access, Postfix uses the instance name as host name."""
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    with smtplib.SMTP(parameter_dict["imap-smtp-ipv6"],
                      int(parameter_dict["smtp-port"]), timeout=10) as smtp:
      code, message = smtp.ehlo()
    self.assertEqual(code, 250)
    self.assertEqual(
      message.decode().splitlines()[0],
      self.default_partition_reference.replace(' ', '_'))

  def test_dovecot(self):
    self.check_imap("testmail@example.com", "password123")

  def test_imap_plaintext_rejected(self):
    """IMAP login without STARTTLS must be rejected."""
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    host = parameter_dict["imap-smtp-ipv6"]
    imap = None
    try:
      imap = imaplib.IMAP4(host, int(parameter_dict["imap-port"]), timeout=10)
      with self.assertRaises(imaplib.IMAP4.error):
        imap.login("testmail@example.com", "password123")
    finally:
      if imap:
        try:
          imap.logout()
        except Exception:
          pass

  def test_imaps(self):
    """IMAP over implicit TLS (port 10993) must work."""
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    host = parameter_dict["imap-smtp-ipv6"]
    imap = None
    try:
      imap = imaplib.IMAP4_SSL(host, int(parameter_dict["imaps-port"]), timeout=10,
                                ssl_context=self._get_ssl_context())
      imap.login("testmail@example.com", "password123")
      imap.select("INBOX")
      result, data = imap.search(None, "ALL")
      self.assertEqual(result, "OK")
    except Exception as e:
      self.fail(f"IMAPS login failed: {e}")
    finally:
      if imap:
        try:
          imap.logout()
        except Exception:
          pass

  def test_webmail(self):
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    webmail_url = parameter_dict.get("webmail-url", "<missing>")
    self.assertTrue(webmail_url.startswith("http"), "Webmail URL should start with http")

    import urllib.request
    import ssl

    ctx = self._get_ssl_context()

    try:
      with urllib.request.urlopen(webmail_url, timeout=10, context=ctx) as response:
        response_text = response.read().decode('utf-8')
        self.assertIn("SnappyMail", response_text)
    except Exception as e:
      self.fail(f"Webmail access failed: {e}")

  def test_webmail_change_password(self):
    """The change-password plugin of SnappyMail changes the password in the
    Dovecot passwd file."""
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"])
    address = "carol@example.com"
    token = "carol-reset-token"
    old_password = "carol-old-password"
    new_password = "carol-new-password-2026"
    self.requestSlaveInstanceForAccount(
      address, additional={"reset-token": token})
    self.waitForInstance()
    request = urllib.request.Request(
      parameter_dict["password-url"],
      data=urllib.parse.urlencode({
        'user': address,
        'token': token,
        'password': old_password,
      }).encode(),
      method='POST')
    with urllib.request.urlopen(
        request, timeout=10, context=self._get_ssl_context()) as response:
      self.assertIn("Password updated successfully", response.read().decode())
    time.sleep(2)

    json_action = snappymail_login(
      parameter_dict['webmail-url'], address, old_password)
    json_action(
      'PluginChangePassword',
      PrevPassword=old_password, NewPassword=new_password)
    time.sleep(2)

    self.check_imap(address, new_password)
    with self.assertRaises(imaplib.IMAP4.error):
      with self._imap(address, old_password):
        pass

  def test_deltachat_qr_without_mua_access(self):
    """Without mua-access, the QR code gives the IPv6 address of the server,
    with STARTTLS and without certificate checks."""
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"])
    self.assertNotIn('keystore-url', parameter_dict)
    json_action = snappymail_login(
      parameter_dict['webmail-url'], 'testmail@example.com', 'password123')
    data = json_action('PluginDeltachatQrData')
    self.assertNotIn('error', data)
    host = parameter_dict['imap-smtp-ipv6']
    self.assertEqual(
      (data['imapHost'], data['imapSecurity'], data['imapCertificateChecks']),
      (host, 'starttls', '3'))
    self.assertEqual(
      (data['smtpHost'], data['smtpSecurity'], data['smtpCertificateChecks']),
      (host, 'starttls', '3'))

  def test_webmail_defaults(self):
    """SnappyMail shows the messages in threads, saves a reply in the folder
    of the original message, and saves a new message in INBOX."""
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"])
    webmail_url = parameter_dict["webmail-url"].rstrip('/') + '/'
    opener = urllib.request.build_opener(
      urllib.request.HTTPCookieProcessor(),
      urllib.request.HTTPSHandler(context=self._get_ssl_context()))
    with opener.open(webmail_url + '?/AppData/0/0/', timeout=10) as response:
      token = json.load(response)['System']['token']

    def json_action(action, get=False, **params):
      if get:
        # Since SnappyMail 3.3, read-only actions only answer GET requests.
        request = urllib.request.Request(
          webmail_url + '?/Json/&q[]=/0/' + action,
          headers={'X-SM-Token': token})
      else:
        request = urllib.request.Request(
          webmail_url + '?/Json/&q[]=/0/',
          data=json.dumps(dict(params, Action=action)).encode(),
          headers={'Content-Type': 'application/json', 'X-SM-Token': token})
      with opener.open(request, timeout=30) as response:
        result = json.load(response)
      self.assertTrue(result.get('Result'), result)
      return result['Result']

    app_data = json_action(
      'Login', Email='testmail@example.com', Password='password123')
    # The login starts a new session, with a new token.
    token = app_data['System']['token']
    self.assertIs(app_data['useThreads'], True)
    self.assertIs(app_data['ReplySameFolder'], True)
    identity_list = json_action('AccountsAndIdentities', get=True)['Identities']
    self.assertEqual(
      [identity['sentFolder'] for identity in identity_list], ['INBOX'])

    # Without an algorithm, SnappyMail uses THREAD=REFS if the server has it.
    self.assertEqual(app_data['threadAlgorithm'], '')
    imap = imaplib.IMAP4(
      parameter_dict["imap-smtp-ipv6"], int(parameter_dict["imap-port"]),
      timeout=10)
    try:
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login('testmail@example.com', 'password123')
      result, data = imap.capability()
    finally:
      imap.logout()
    self.assertEqual(result, 'OK')
    self.assertIn(b'THREAD=REFS', data[0].split())

  def test_slaves(self):
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    pw_url = parameter_dict.get("password-url", "<missing>")
    self.assertTrue(pw_url.startswith("http"), "Password URL should start with http")

    def reset_password(user, token, new_password):
      import urllib.request
      import urllib.parse
      import ssl

      ctx = ssl.create_default_context()
      ctx.check_hostname = False
      ctx.verify_mode = ssl.CERT_NONE
      
      data = urllib.parse.urlencode({
        'user': user,
        'token': token,
        'password': new_password
      }).encode('utf-8')
      
      try:
        req = urllib.request.Request(pw_url, data=data, method='POST')
        with urllib.request.urlopen(req, timeout=10, context=ctx) as response:
          response_text = response.read().decode('utf-8')
          self.assertIn("Password updated successfully", response_text)
      except Exception as e:
        self.fail(f"Password change failed for {user}: {e}")
      
    import time
    address = "a1@mail.lan"
    
    # request a1@mail.lan for slave S1, then check it's there
    # then destroy it, and request a1@mail.lan for slave S2 and check that it works    
    slave_instance_1 = self.requestSlaveInstanceForAccount(address, suffix="-S1")
    self.waitForInstance()
    slave_instance_1 = self.requestSlaveInstanceForAccount(address, suffix="-S1")
    connection_dict_1 = json.loads(slave_instance_1.getConnectionParameterDict().get("_", "{}"))
    self.assertEqual(connection_dict_1.get("address", "<missing>"), address)
    # to make sure it exists and gets changed, we'll update the password
    pw_token_1 = connection_dict_1.get("token", "<missing>")
    new_password_1 = "firstpass"
    reset_password(address, pw_token_1, new_password_1)
    time.sleep(2)
    self.check_imap(address, new_password_1)
    self.requestSlaveInstanceForAccount(address, suffix="-S1", state="destroyed")
    slave_instance_2 = self.requestSlaveInstanceForAccount(address, suffix="-S2")
    self.waitForInstance()
    slave_instance_2 = self.requestSlaveInstanceForAccount(address, suffix="-S2")
    connection_dict_2 = json.loads(slave_instance_2.getConnectionParameterDict().get("_", "{}"))
    self.assertEqual(connection_dict_2.get("address", "<missing>"), address)
    pw_token_2 = connection_dict_2.get("token", "<missing>")
    new_password_2 = "secondpass"
    reset_password(address, pw_token_2, new_password_2)
    time.sleep(2)
    self.check_imap(address, new_password_2)

    for address in ["alice@example.com", "bob@example.com"]:
      slave_instance = self.requestSlaveInstanceForAccount(address)
      connection_dict = json.loads(slave_instance.getConnectionParameterDict().get("_", "{}"))
      self.assertEqual(connection_dict.get("address", "<missing>"), address)
      pw_token = connection_dict.get("token", "<missing>")
      
      new_password = f"testpass_{address.split('@')[0]}"
      reset_password(address, pw_token, new_password)
      time.sleep(2)

      self.check_imap(address, new_password)

    for address in ["alice@example.com"]:
      slave_instance = self.requestSlaveInstanceForAccount(address, suffix="-test")
      connection_dict = json.loads(slave_instance.getConnectionParameterDict().get("_", "{}"))
      self.assertEqual(connection_dict.get("address", "<missing>"), address)
      error = connection_dict.get("error", "<missing>")
      self.assertIn("address_already_used", error, f"Expected duplicate error for {address}, got {error}")
      self.requestSlaveInstanceForAccount(address, suffix="-test", state="destroyed")

    reset_tok = "unique-12345"
    self.requestSlaveInstanceForAccount("bob@example.com", additional={"reset-token": reset_tok})
    self.waitForInstance()
    reset_inst = self.requestSlaveInstanceForAccount("bob@example.com")
    reset_connection_dict = json.loads(reset_inst.getConnectionParameterDict().get("_", "{}"))
    self.assertEqual(reset_connection_dict.get("token", "<missing>"), reset_tok)
    new_password = "newpass_bob"
    reset_password("bob@example.com", reset_tok, new_password)
    time.sleep(2)
    self.check_imap("bob@example.com", new_password)

  def test_smtp_works_with_bogofilter(self):
    """SMTP service is still reachable when bogofilter is enabled."""
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    host = parameter_dict["imap-smtp-ipv6"]
    try:
      server = smtplib.SMTP(host, int(parameter_dict["smtp-port"]), timeout=10)
      server.quit()
    except Exception as e:
      self.fail(f"SMTP connection failed with bogofilter enabled: {e}")

  def test_bogofilter_adds_bogosity_header(self):
    """Bogofilter adds an X-Bogosity header to incoming (unauthenticated) mail.

    Since smtpd_client_restrictions uses permit_sasl_authenticated first,
    authenticated users bypass bogofilter filtering. Only incoming mail from
    external sources (unauthenticated) is filtered. We simulate this by
    sending without SASL authentication.
    """
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    host = parameter_dict["imap-smtp-ipv6"]
    smtp_port = int(parameter_dict["smtp-port"])
    imap_port = int(parameter_dict["imap-port"])
    to_addr = "TestMail@Example.Com"
    from_addr = "unknown@unknown.domain"
    password = "password123"

    msg = MIMEText("Bogofilter integration test")
    msg['Subject'] = "Bogofilter header test"
    msg['From'] = from_addr
    msg['To'] = to_addr

    try:
      server = smtplib.SMTP(host, smtp_port, timeout=10)
      server.starttls(context=self._get_ssl_context())
      # Send without authentication to trigger bogofilter filtering
      server.sendmail(from_addr, [to_addr], msg.as_string())
      server.quit()
    except Exception as e:
      self.fail(f"SMTP send failed: {e}")

    # Allow time for bogofilter processing and LMTP delivery
    time.sleep(10)

    imap = None
    try:
      imap = imaplib.IMAP4(host, imap_port, timeout=10)
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login(to_addr, password)
      imap.select("INBOX")
      result, msg_ids = imap.search(None, "ALL")
      self.assertEqual(result, "OK")
      ids = msg_ids[0].split()
      self.assertGreater(len(ids), 0, "No messages in INBOX after send")
      result, msg_data = imap.fetch(ids[-1], "(BODY.PEEK[HEADER])")
      self.assertEqual(result, "OK")
      headers = msg_data[0][1].decode("utf-8", errors="replace")
      self.assertIn(
        "X-Bogosity",
        headers,
        "X-Bogosity header missing, bogofilter did not process the message",
      )
      self.assertTrue(os.path.exists(
        os.path.join(
          self.computer_partition_root_path,
          "bogofilter",
          to_addr.lower(),
          "wordlist.db",
        )
      ))
      self.assertFalse(os.path.exists(
        os.path.join(
          self.computer_partition_root_path,
          "bogofilter",
          to_addr,
        )
      ))
    except AssertionError:
      raise
    except Exception as e:
      self.fail(f"IMAP header check failed: {e}")
    finally:
      if imap:
        try:
          imap.logout()
        except Exception:
          pass

  def test_bogofilter_trains_first_message_moved_to_junk(self):
    """Moving mail to Junk creates and trains a new per-user database."""
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    host = parameter_dict["imap-smtp-ipv6"]
    imap_port = int(parameter_dict["imap-port"])
    address = "testmail@bogofilter-test.example.com"
    login_address = "TestMail@Bogofilter-Test.Example.Com"
    password = "password123"
    wordlist_path = os.path.join(
      self.computer_partition_root_path,
      "bogofilter",
      address,
      "wordlist.db",
    )
    self.assertFalse(
      os.path.exists(wordlist_path),
      "Test account unexpectedly already has a bogofilter database",
    )

    msg = MIMEText("A unique message to train as spam")
    msg["Subject"] = "Bogofilter spam training test"
    msg["From"] = "sender@example.net"
    msg["To"] = address

    imap = imaplib.IMAP4(host, imap_port, timeout=10)
    try:
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login(login_address, password)
      result, _ = imap.create("Junk")
      self.assertEqual(result, "OK")
      result, _ = imap.append("INBOX", None, None, msg.as_bytes())
      self.assertEqual(result, "OK")
      result, _ = imap.select("INBOX")
      self.assertEqual(result, "OK")
      result, msg_ids = imap.search(None, "ALL")
      self.assertEqual(result, "OK")
      message_id = msg_ids[0].split()[-1]
      result, _ = imap._simple_command("MOVE", message_id, "Junk")
      self.assertEqual(result, "OK")
    finally:
      try:
        imap.logout()
      except Exception:
        pass

    for _ in range(20):
      if os.path.exists(wordlist_path) and os.path.getsize(wordlist_path) > 0:
        break
      time.sleep(0.5)
    self.assertTrue(
      os.path.exists(wordlist_path),
      "Moving a message to Junk did not create a bogofilter database",
    )
    self.assertGreater(
      os.path.getsize(wordlist_path),
      0,
      "Moving a message to Junk did not train bogofilter",
    )
    self.assertFalse(os.path.exists(
      os.path.join(
        self.computer_partition_root_path,
        "bogofilter",
        login_address,
      )
    ))


  @contextmanager
  def _imap(self, address, password="password123"):
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    imap = imaplib.IMAP4(
      parameter_dict["imap-smtp-ipv6"], int(parameter_dict["imap-port"]),
      timeout=10)
    try:
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login(address, password)
      yield imap
    finally:
      try:
        imap.logout()
      except Exception:
        pass

  def _find_message(self, imap, mailbox, subject, timeout=0):
    """Return the UID of the message with subject in mailbox, or None.

    Wait up to timeout seconds for the message to arrive.
    """
    deadline = time.time() + timeout
    while True:
      result, _ = imap.select(mailbox)
      self.assertEqual(result, "OK")
      result, data = imap.uid("SEARCH", None, '(HEADER Subject "%s")' % subject)
      self.assertEqual(result, "OK")
      uid_list = data[0].split()
      self.assertLessEqual(len(uid_list), 1)
      if uid_list or time.time() >= deadline:
        return uid_list[0] if uid_list else None
      time.sleep(1)

  def _get_flags(self, imap, mailbox, subject):
    uid = self._find_message(imap, mailbox, subject)
    self.assertIsNotNone(uid, "%r not found in %s" % (subject, mailbox))
    result, data = imap.uid("FETCH", uid, "(FLAGS)")
    self.assertEqual(result, "OK")
    return imaplib.ParseFlags(data[0]) if data[0] else ()

  def _move(self, imap, source, destination, subject):
    uid = self._find_message(imap, source, subject)
    self.assertIsNotNone(uid, "%r not found in %s" % (subject, source))
    result, _ = imap.uid("MOVE", uid, destination)
    self.assertEqual(result, "OK")

  def _dump_bogofilter_database(self, address):
    """Return the non-zero counts of the bogofilter database of address.

    The ".MSG_COUNT" key gives the number of registered spam and ham
    messages.
    """
    wordlist_path = os.path.join(
      self.computer_partition_root_path, "bogofilter", address, "wordlist.db")
    if not os.path.exists(wordlist_path):
      return {}
    with open(os.path.join(self.computer_partition_root_path,
        "etc", "sieve", "execute", "bogofilter-learn.sh")) as f:
      bogofilter = re.search(r"(\S+)/bin/bogofilter ", f.read()).group(1)
    output = subprocess.check_output(
      [bogofilter + "/bin/bogoutil", "-d", wordlist_path],
      universal_newlines=True)
    counts = {}
    for line in output.splitlines():
      token, spam, ham = line.split()[:3]
      if token not in (".WORDLIST_VERSION", ".ENCODING") and (spam, ham) != ("0", "0"):
        counts[token] = (int(spam), int(ham))
    return counts

  def _get_bogofilter_message_count(self, address):
    """Return the number of spam and ham messages registered for address."""
    return self._dump_bogofilter_database(address).get(".MSG_COUNT", (0, 0))

  def test_bogofilter_trains_from_junk_moves_and_spam_verdicts(self):
    """Moves to and from Junk train bogofilter, and so does a spam verdict.

    Each message is registered in one class at most. Moving a message from
    Junk to Trash does not train.
    """
    address = "testmail@bogofilter-training.example.com"
    spam_text = (
      "buy cheap pills now, limited offer, click here to order discount "
      "viagra casino lottery winner")
    ham_text = (
      "here are the notes from the project meeting, please review the "
      "budget and the schedule before friday")
    self.assertEqual(self._get_bogofilter_message_count(address), (0, 0))

    with self._imap(address) as imap:
      imap.create("Junk")
      imap.create("Trash")
      for subject, text in (("Cheap pills offer", spam_text),
                            ("Meeting notes", ham_text)):
        msg = MIMEText(text)
        msg["Subject"] = subject
        msg["From"] = "sender@example.net"
        msg["To"] = address
        result, _ = imap.append("INBOX", None, None, msg.as_bytes())
        self.assertEqual(result, "OK")

      # A move to Junk registers spam
      self._move(imap, "INBOX", "Junk", "Cheap pills offer")
      self.assertIn(b"$BogofilterSpam",
        self._get_flags(imap, "Junk", "Cheap pills offer"))
      self.assertEqual(self._get_bogofilter_message_count(address), (1, 0))

      # A move from Junk registers ham, also for a message that the user moved
      # to Junk
      self._move(imap, "INBOX", "Junk", "Meeting notes")
      self.assertEqual(self._get_bogofilter_message_count(address), (2, 0))
      self._move(imap, "Junk", "INBOX", "Meeting notes")
      flags = self._get_flags(imap, "INBOX", "Meeting notes")
      self.assertIn(b"$BogofilterHam", flags)
      self.assertNotIn(b"$BogofilterSpam", flags)
      self.assertEqual(self._get_bogofilter_message_count(address), (1, 1))
      trained_database = self._dump_bogofilter_database(address)

      # Moving a message back and forth does not register it again
      self._move(imap, "INBOX", "Junk", "Meeting notes")
      self._move(imap, "Junk", "INBOX", "Meeting notes")
      self.assertEqual(
        self._dump_bogofilter_database(address), trained_database)

      # A move from Junk to Trash does not train
      self._move(imap, "Junk", "Trash", "Cheap pills offer")
      self.assertIn(b"$BogofilterSpam",
        self._get_flags(imap, "Trash", "Cheap pills offer"))
      self.assertEqual(
        self._dump_bogofilter_database(address), trained_database)

    # Incoming mail classified as spam is registered as spam and filed into
    # Junk. Postfix removes the X-Bogosity header that the sender wrote.
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    msg = MIMEText(spam_text)
    msg["Subject"] = "Cheap pills offer again"
    msg["From"] = "sender@example.net"
    msg["To"] = address
    msg["X-Bogosity"] = "Ham, tests=bogofilter, spamicity=0.000000"
    with smtplib.SMTP(parameter_dict["imap-smtp-ipv6"],
        int(parameter_dict["smtp-port"]), timeout=10) as smtp:
      smtp.starttls(context=self._get_ssl_context())
      smtp.sendmail("sender@example.net", [address], msg.as_string())

    with self._imap(address) as imap:
      uid = self._find_message(imap, "Junk", "Cheap pills offer again",
        timeout=30)
      self.assertIsNotNone(uid, "Incoming spam was not filed into Junk")
      result, data = imap.uid("FETCH", uid, "(FLAGS BODY.PEEK[HEADER])")
      self.assertEqual(result, "OK")
      flags = imaplib.ParseFlags(data[0][0])
      self.assertIn(b"$BogofilterSpam", flags)
      self.assertIn(b"\\Seen", flags)
      bogosity_list = re.findall(
        r"^X-Bogosity: (.*)$",
        data[0][1].decode("utf-8", errors="replace"),
        re.MULTILINE | re.IGNORECASE,
      )
      self.assertEqual(len(bogosity_list), 1, bogosity_list)
      self.assertTrue(bogosity_list[0].startswith("Spam,"), bogosity_list)
      self.assertEqual(self._get_bogofilter_message_count(address), (2, 1))
      delivered_database = self._dump_bogofilter_database(address)

      # Moving the message from Junk and back restores the database exactly
      self._move(imap, "Junk", "INBOX", "Cheap pills offer again")
      self.assertEqual(self._get_bogofilter_message_count(address), (1, 2))
      self._move(imap, "INBOX", "Junk", "Cheap pills offer again")
      self.assertEqual(
        self._dump_bogofilter_database(address), delivered_database)

  def test_bogofilter_header_removed_from_authenticated_mail(self):
    """A sender cannot give its own X-Bogosity header to a local user."""
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    address = "testmail@example.com"
    subject = "Forged bogosity %s" % time.time()
    database = self._dump_bogofilter_database(address)
    msg = MIMEText("A message with a forged X-Bogosity header")
    msg["Subject"] = subject
    msg["From"] = address
    msg["To"] = address
    msg["X-Bogosity"] = "Spam, tests=bogofilter, spamicity=1.000000"
    with smtplib.SMTP(parameter_dict["imap-smtp-ipv6"],
        int(parameter_dict["smtp-port"]), timeout=10) as smtp:
      smtp.starttls(context=self._get_ssl_context())
      smtp.login(address, "password123")
      smtp.sendmail(address, [address], msg.as_string())

    with self._imap(address) as imap:
      uid = self._find_message(imap, "INBOX", subject, timeout=30)
      self.assertIsNotNone(uid, "Authenticated mail was not delivered to INBOX")
      result, data = imap.uid("FETCH", uid, "(BODY.PEEK[HEADER])")
      self.assertEqual(result, "OK")
      self.assertNotIn(b"x-bogosity", data[0][1].lower())
    self.assertEqual(self._dump_bogofilter_database(address), database)

  def test_bcc_only_mail_gets_undisclosed_recipients_header(self):
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    address = "testmail@example.com"
    subject = "Bcc only %s" % time.time()
    msg = MIMEText("A message with only Bcc recipients")
    msg["Subject"] = subject
    msg["From"] = address
    with smtplib.SMTP(parameter_dict["imap-smtp-ipv6"],
        int(parameter_dict["smtp-port"]), timeout=10) as smtp:
      smtp.starttls(context=self._get_ssl_context())
      smtp.login(address, "password123")
      smtp.sendmail(address, [address], msg.as_string())

    with self._imap(address) as imap:
      uid = self._find_message(imap, "INBOX", subject, timeout=30)
      self.assertIsNotNone(uid, "Bcc-only mail was not delivered to INBOX")
      result, data = imap.uid(
        "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (TO CC)])")
      self.assertEqual(result, "OK")
      self.assertEqual(data[0][1].strip(), b"To: undisclosed-recipients:;")


class MuaAccessTestCase(SlapOSInstanceTestCase):
  """The keystore receives the certificates for the host names of mail
  clients. Dovecot serves the certificate of the IMAP host name, Postfix
  serves the certificate of the host name in SNI, and the QR code of the
  webmail enables the certificate checks."""
  __partition_reference__ = 'mua'

  imap_domain = 'imap.example.com'
  smtp_domain = 'smtp.example.com'
  timeout = 60

  @classmethod
  def setUpClass(cls):
    cls.certificate_directory = tempfile.mkdtemp()
    cls.ca = os.path.join(cls.certificate_directory, 'ca.pem')
    cls.ca_key = os.path.join(cls.certificate_directory, 'ca.key.pem')
    cls.intermediates = [
      (
        os.path.join(cls.certificate_directory, 'intermediate%d.pem' % i),
        os.path.join(cls.certificate_directory, 'intermediate%d.key.pem' % i),
      )
      for i in range(2)
    ]
    cls.generateCACertificate(cls.ca, cls.ca_key)
    ca, ca_key = cls.ca, cls.ca_key
    for crt, key in cls.intermediates:
      cls.generateIntermediateCertificate(ca, ca_key, crt, key)
      ca, ca_key = crt, key
    super().setUpClass()
    ssl_dir = cls.partitionPath('etc', 'postfix', 'ssl')
    cls.self_signed = os.path.join(ssl_dir, 'postfix-backend.bundle.pem')
    cls.imap_bundle = os.path.join(ssl_dir, 'mua-imap.bundle.pem')
    cls.smtp_bundle = os.path.join(ssl_dir, 'mua-smtp.bundle.pem')

  @classmethod
  def tearDownClass(cls):
    super().tearDownClass()
    shutil.rmtree(cls.certificate_directory)

  @classmethod
  def getInstanceParameterDict(cls):
    with open(cls.ca) as f:
      ca_certificate = f.read()
    return {
      "_": json.dumps({
        "mail-domains": ["example.com"],
        "inbound-relay": {"enable": False},
        "test-account": True,
        "mua-access": {
          "imap-domain": cls.imap_domain,
          "smtp-domain": cls.smtp_domain,
          "ca-certificate": ca_certificate,
        },
      })
    }

  @staticmethod
  def openssl(*args):
    subprocess.check_call(
      (shutil.which('openssl') or '/usr/bin/openssl',) + args,
      stdout=subprocess.DEVNULL,
      stderr=subprocess.DEVNULL,
    )

  @classmethod
  def generateCACertificate(cls, ca, ca_key):
    cls.openssl(
      'req', '-x509',
      '-newkey', 'rsa:2048', '-noenc',
      '-days', '30',
      '-sha256',
      '-extensions', 'v3_ca',
      '-subj', '/CN=Root CA %s' % os.path.basename(ca),
      '-addext', 'keyUsage=critical,digitalSignature,keyCertSign',
      '-keyout', ca_key, '-out', ca,
    )

  @classmethod
  def generateIntermediateCertificate(cls, root_ca, root_key, ca, ca_key):
    with tempfile.TemporaryDirectory() as tempdir:
      csr = os.path.join(tempdir, 'csr')
      cls.openssl(
        'req',
        '-newkey', 'rsa:2048', '-noenc',
        '-sha256',
        '-subj', '/CN=Intermediate CA %s' % os.path.basename(ca),
        '-addext', 'keyUsage=critical,digitalSignature,keyCertSign',
        '-addext', 'basicConstraints=critical,CA:TRUE',
        '-keyout', ca_key, '-out', csr,
      )
      cls.openssl(
        'x509', '-req',
        '-days', '30',
        '-sha256',
        '-copy_extensions', 'copyall',
        '-CA', root_ca,
        '-CAkey', root_key,
        '-in', csr,
        '-out', ca,
      )

  @classmethod
  def generateLeafCertificate(
      cls, bundle, common_name, names, ca, ca_key, server_only=False):
    """Write the private key, then the certificate, to bundle.
    With server_only, the certificate is for server authentication only,
    like the certificates of public certificate authorities."""
    with tempfile.TemporaryDirectory() as tempdir:
      csr = os.path.join(tempdir, 'csr')
      leaf = os.path.join(tempdir, 'leaf')
      extensions = (
        '-addext', 'subjectAltName=' + ','.join('DNS:' + n for n in names))
      if server_only:
        extensions += ('-addext', 'extendedKeyUsage=serverAuth')
      cls.openssl(
        'req',
        '-newkey', 'rsa:2048', '-noenc',
        '-sha256',
        '-subj', '/CN=%s' % common_name,
        *extensions,
        '-keyout', bundle, '-out', csr,
      )
      cls.openssl(
        'x509', '-req',
        '-days', '30',
        '-sha256',
        '-copy_extensions', 'copyall',
        '-CA', ca,
        '-CAkey', ca_key,
        '-in', csr,
        '-out', leaf,
      )
      with open(leaf) as f:
        leaf_pem = f.read()
    with open(bundle, 'a') as f:
      f.write(leaf_pem)

  def getConnectionParameterDict(self):
    return json.loads(
      self.computer_partition.getConnectionParameterDict()['_'])

  @classmethod
  def partitionPath(cls, *paths):
    return os.path.join(cls.computer_partition_root_path, *paths)

  @staticmethod
  def readPem(path):
    with open(path) as f:
      return f.read()

  def pushCertificate(self, bundle):
    """Send bundle to the keystore, with bundle as client certificate.
    Return the exit code of curl: 22 if the keystore refuses the bundle."""
    connection = self.getConnectionParameterDict()
    return subprocess.call(
      (
        shutil.which('curl') or '/usr/bin/curl',
        '--fail',
        '-T', bundle,
        '-E', bundle,
        '-k', '--pinnedpubkey', connection['pinnedpubkey'],
        connection['keystore-url'],
      ),
      stdout=subprocess.DEVNULL,
      stderr=subprocess.DEVNULL,
    )

  def assertStoredIMAP(self, pem_path):
    self.assertEqual(
      pem_to_der(self.readPem(self.imap_bundle)),
      pem_to_der(self.readPem(pem_path)))

  def assertStoredSMTP(self, pem_path):
    self.assertEqual(
      pem_to_der(self.readPem(self.smtp_bundle)),
      pem_to_der(self.readPem(pem_path)))

  def assertServedCertificate(self, pem_path, port, protocol, server_name):
    expected = pem_to_der(self.readPem(pem_path))
    host = self.getConnectionParameterDict()['imap-smtp-ipv6']
    deadline = time.time() + self.timeout
    while True:
      try:
        served = get_served_certificate_der(host, port, protocol, server_name)
      except Exception:
        if time.time() >= deadline:
          raise
      else:
        if served == expected or time.time() >= deadline:
          self.assertEqual(
            served, expected,
            'port %s with SNI %s does not serve %s' % (
              port, server_name, pem_path))
          return
      time.sleep(2)

  def assertQrData(self, certificate_checks):
    """Check the QR code data, for the host names of mua-access."""
    connection = self.getConnectionParameterDict()
    deadline = time.time() + self.timeout
    while True:
      json_action = snappymail_login(
        connection['webmail-url'], 'testmail@example.com', 'password123')
      data = json_action('PluginDeltachatQrData')
      self.assertNotIn('error', data)
      actual = (
        data['imapHost'], data['imapSecurity'], data['imapCertificateChecks'],
        data['smtpHost'], data['smtpSecurity'], data['smtpCertificateChecks'],
      )
      expected = (
        self.imap_domain, 'starttls', certificate_checks,
        self.smtp_domain, 'starttls', certificate_checks,
      )
      if actual == expected or time.time() >= deadline:
        self.assertEqual(actual, expected)
        break
      time.sleep(2)
    self.assertIn('ic=%s' % certificate_checks, data['dcloginUrl'])
    self.assertIn('ih=%s' % self.imap_domain, data['dcloginUrl'])
    self.assertIn('sh=%s' % self.smtp_domain, data['dcloginUrl'])

  def test_certificate_lifecycle(self):
    connection = self.getConnectionParameterDict()
    self.assertTrue(connection['keystore-url'].startswith('https://['))
    self.assertTrue(connection['pinnedpubkey'].startswith('sha256//'))
    smtp_port = int(connection['smtp-port'])
    imaps_port = int(connection['imaps-port'])

    directory = self.certificate_directory
    valid = os.path.join(directory, 'valid.pem')
    imap_only = os.path.join(directory, 'imap-only.pem')
    smtp_only = os.path.join(directory, 'smtp-only.pem')
    imap_only_and_other_ca = os.path.join(
      directory, 'imap-only-and-other-ca.pem')
    no_host_name = os.path.join(directory, 'no-host-name.pem')
    other_name = os.path.join(directory, 'other-name.pem')
    other_ca = os.path.join(directory, 'other-ca.pem')
    other_ca_key = os.path.join(directory, 'other-ca.key.pem')
    other_ca_leaf = os.path.join(directory, 'other-ca-leaf.pem')
    names = (self.imap_domain, self.smtp_domain)
    self.generateLeafCertificate(
      valid, self.imap_domain, names, self.ca, self.ca_key, server_only=True)
    self.generateLeafCertificate(
      imap_only, self.imap_domain, names[:1], self.ca, self.ca_key)
    self.generateLeafCertificate(
      smtp_only, self.smtp_domain, names[1:], self.ca, self.ca_key)
    self.generateLeafCertificate(
      no_host_name, self.imap_domain, ('other.example.com',),
      self.ca, self.ca_key)
    self.generateLeafCertificate(
      other_name, 'other.example.com', names, self.ca, self.ca_key)
    self.generateCACertificate(other_ca, other_ca_key)
    self.generateLeafCertificate(
      other_ca_leaf, self.imap_domain, names, other_ca, other_ca_key)
    with open(imap_only_and_other_ca, 'w') as f:
      f.write(self.readPem(imap_only) + self.readPem(other_ca))

    # Before a certificate is sent, the self-signed certificate is used,
    # and the QR code disables the certificate checks.
    self.assertStoredIMAP(self.self_signed)
    self.assertStoredSMTP(self.self_signed)
    self.assertServedCertificate(
      self.self_signed, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      self.self_signed, imaps_port, 'tls', self.imap_domain)
    self.assertQrData('3')

    # haproxy refuses a client certificate of another CA, or with a common
    # name that is neither a host name of mua-access nor the wildcard for its
    # parent domain.
    self.assertNotIn(self.pushCertificate(other_ca_leaf), (0, 22))
    self.assertNotIn(self.pushCertificate(other_name), (0, 22))
    # The keystore refuses a certificate valid for none of the names.
    self.assertEqual(self.pushCertificate(no_host_name), 22)
    self.assertStoredIMAP(self.self_signed)
    self.assertStoredSMTP(self.self_signed)

    # The keystore accepts a certificate valid for both names. It is also the
    # client certificate, although it is for server authentication only.
    self.assertEqual(self.pushCertificate(valid), 0)
    self.assertStoredIMAP(valid)
    self.assertStoredSMTP(valid)
    for bundle in self.imap_bundle, self.smtp_bundle:
      self.assertEqual(os.stat(bundle).st_mode & 0o777, 0o600)
    # Postfix serves it for both names in SNI, and serves the self-signed
    # certificate without SNI.
    self.assertServedCertificate(valid, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(valid, smtp_port, 'smtp', self.imap_domain)
    self.assertServedCertificate(self.self_signed, smtp_port, 'smtp', None)
    # Dovecot serves it.
    self.assertServedCertificate(valid, imaps_port, 'tls', self.imap_domain)
    self.assertServedCertificate(valid, imaps_port, 'tls', None)
    # The QR code enables the certificate checks.
    self.assertQrData('1')

    # A certificate valid for one name is used for this name only. Postfix
    # serves the certificate of the name in SNI, and Dovecot serves the
    # certificate of the IMAP host name.
    self.assertEqual(self.pushCertificate(imap_only_and_other_ca), 0)
    self.assertStoredIMAP(imap_only_and_other_ca)
    self.assertStoredSMTP(valid)
    self.assertServedCertificate(valid, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      imap_only, smtp_port, 'smtp', self.imap_domain)
    self.assertServedCertificate(
      imap_only, imaps_port, 'tls', self.imap_domain)
    self.assertEqual(self.pushCertificate(smtp_only), 0)
    self.assertStoredIMAP(imap_only)
    self.assertStoredSMTP(smtp_only)
    self.assertServedCertificate(
      smtp_only, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      imap_only, smtp_port, 'smtp', self.imap_domain)
    self.assertServedCertificate(self.self_signed, smtp_port, 'smtp', None)
    self.assertServedCertificate(
      imap_only, imaps_port, 'tls', self.imap_domain)
    self.assertServedCertificate(imap_only, imaps_port, 'tls', None)
    self.assertQrData('1')

    # The certificates stay after the instance is processed again, and the
    # promises succeed.
    self.waitForInstance()
    self.assertStoredIMAP(imap_only)
    self.assertStoredSMTP(smtp_only)
    self.assertServedCertificate(
      smtp_only, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      imap_only, imaps_port, 'tls', self.imap_domain)
    self.assertQrData('1')

  def test_certificate_with_intermediate(self):
    connection = self.getConnectionParameterDict()
    smtp_port = int(connection['smtp-port'])
    imaps_port = int(connection['imaps-port'])
    directory = self.certificate_directory
    names = (self.imap_domain, self.smtp_domain)
    needs_intermediates = os.path.join(directory, 'needs-intermediates.pem')
    with_intermediates = os.path.join(directory, 'with-intermediates.pem')
    crt, key = self.intermediates[-1]
    self.generateLeafCertificate(
      needs_intermediates, self.imap_domain, names, crt, key, server_only=True)
    # Bundle Intermediates in order
    with open(with_intermediates, 'w') as dst:
      with open(needs_intermediates, 'r') as src:
        shutil.copyfileobj(src, dst)
      for crt, _ in reversed(self.intermediates):
        with open(crt, 'r') as src:
          shutil.copyfileobj(src, dst)
    # Verify pushing with intermediates
    self.assertEqual(self.pushCertificate(with_intermediates), 0)
    self.assertStoredIMAP(with_intermediates)
    self.assertStoredSMTP(with_intermediates)
    self.assertServedCertificate(
      needs_intermediates, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      needs_intermediates, imaps_port, 'tls', self.imap_domain)
    self.assertQrData('1')
    # Bundle Intermediates out of order
    with open(with_intermediates, 'w') as dst:
      with open(needs_intermediates, 'r') as src:
        shutil.copyfileobj(src, dst)
      for crt, _ in self.intermediates:
        with open(crt, 'r') as src:
          shutil.copyfileobj(src, dst)
    # Verify pushing intermediates
    self.assertEqual(self.pushCertificate(with_intermediates), 0)
    self.assertStoredIMAP(with_intermediates)
    self.assertStoredSMTP(with_intermediates)
    self.assertServedCertificate(
      needs_intermediates, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      needs_intermediates, imaps_port, 'tls', self.imap_domain)
    self.assertQrData('1')
    # Bundle too few intermediates
    with open(with_intermediates, 'w') as dst:
      with open(needs_intermediates, 'r') as src:
        shutil.copyfileobj(src, dst)
      for crt, _ in self.intermediates:
        with open(crt, 'r') as src:
          shutil.copyfileobj(src, dst)
        break
    # Verify pushing too few intermediates
    self.assertIn(self.pushCertificate(with_intermediates), (55, 56))

  def test_wildcard_certificate(self):
    """A wildcard certificate is valid for both host names, and can be the
    client certificate."""
    connection = self.getConnectionParameterDict()
    smtp_port = int(connection['smtp-port'])
    imaps_port = int(connection['imaps-port'])
    wildcard = os.path.join(self.certificate_directory, 'wildcard.pem')
    self.generateLeafCertificate(
      wildcard, '*.example.com', ('*.example.com',), self.ca, self.ca_key,
      server_only=True)

    self.assertEqual(self.pushCertificate(wildcard), 0)
    for bundle in 'mua-imap.bundle.pem', 'mua-smtp.bundle.pem':
      self.assertEqual(
        pem_to_der(self.readPem(
          self.partitionPath('etc', 'postfix', 'ssl', bundle))),
        pem_to_der(self.readPem(wildcard)))
    self.assertServedCertificate(
      wildcard, smtp_port, 'smtp', self.smtp_domain)
    self.assertServedCertificate(
      wildcard, imaps_port, 'tls', self.imap_domain)
    self.assertQrData('1')

  def test_smtp_host_name(self):
    """Postfix uses the SMTP host name of mua-access as host name."""
    connection = self.getConnectionParameterDict()
    with smtplib.SMTP(connection['imap-smtp-ipv6'],
                      int(connection['smtp-port']), timeout=10) as smtp:
      code, message = smtp.ehlo()
    self.assertEqual(code, 250)
    self.assertEqual(message.decode().splitlines()[0], self.smtp_domain)


class OrsTestCase(SlapOSInstanceTestCase):
  __partition_reference__ = 'ors'

  @classmethod
  def getInstanceSoftwareType(cls):
    return 'default-ors'

  @classmethod
  def getInstanceParameterDict(cls):
    return {
      "_": json.dumps(
        {
          "mail-domains": [
            "example.com"
          ],
          "inbound-relay": {"enable": False},
          "demo-disable-auth": True,
        }
      )
    }

  def _get_ssl_context(self):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx

  def login_imap(self, address, password):
    parameter_dict = json.loads(self.computer_partition.getConnectionParameterDict()["_"])
    host = parameter_dict["imap-smtp-ipv6"]
    imap = None
    try:
      imap = imaplib.IMAP4(host, int(parameter_dict["imap-port"]), timeout=10)
      imap.starttls(ssl_context=self._get_ssl_context())
      imap.login(address, password)
    except Exception as e:
      self.fail(f"IMAP login failed for {address}: {e}")
    finally:
      if imap:
        try:
          imap.logout()
        except Exception:
          pass

  def test_demo_disable_auth_allows_any_credentials(self):
    self.login_imap("anonymous@example.com", "whatever-password")
    self.login_imap("another@example.com", "different-password")

  def test_demo_disable_auth_allows_smtp_sending(self):
    parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"]
    )
    host = parameter_dict["imap-smtp-ipv6"]
    smtp_port = int(parameter_dict["smtp-port"])
    from_addr = "anonymous@example.com"
    to_addr = "another@example.com"
    with smtplib.SMTP(host, smtp_port, timeout=10) as smtp:
      smtp.starttls()
      smtp.login(from_addr, "whatever-password")
      smtp.sendmail(from_addr, [to_addr], "Subject: Hello")

  def test_demo_disable_auth_is_rejected_on_default_software_type(self):
    partition_reference = "default-demo-rejected"
    try:
      self.slap.request(
        software_release=self.getSoftwareURL(),
        partition_reference=partition_reference,
        partition_parameter_kw={
          "_": json.dumps(
            {
              "mail-domains": [
                "reject-demo.example.com"
              ],
              "inbound-relay": {"enable": False},
              "demo-disable-auth": True,
            }
          )
        },
        software_type='default',
        state='started',
      )
      with self.assertRaises(SlapOSNodeCommandError):
        self.slap.waitForInstance(max_retry=3)
    finally:
      self.slap.request(
        software_release=self.getSoftwareURL(),
        partition_reference=partition_reference,
        partition_parameter_kw={
          "_": json.dumps(
            {
              "mail-domains": [
                "reject-demo.example.com"
              ],
              "inbound-relay": {"enable": False},
            }
          )
        },
        software_type='default',
        state='destroyed',
      )
      self.slap.waitForInstance(max_retry=5)

