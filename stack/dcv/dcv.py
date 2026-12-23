"""Domain Control Validation tooling of stack/dcv.

sync    nameserver: load the zone apex, TSIG key and static TXT values
        into the gsqlite3 database
update  issuer: lego exec provider (EXEC_MODE=RAW), writes a challenge
        value to every nameserver
node    issuer: for each validated name, check the owner CNAME, issue or
        renew the certificate, and publish the result to the shared
        instance
check   issuer: every nameserver answers the zone and the static values
"""
import argparse
import base64
import calendar
import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time

try:
  from urllib.parse import urlparse
except ImportError:
  from urlparse import urlparse

import dns.exception
import dns.flags
import dns.message
import dns.nameserver
import dns.query
import dns.rcode
import dns.resolver
import dns.tsig
import dns.tsigkeyring
import dns.update

TTL = 60


def load(path):
  with open(path) as f:
    return json.load(f)


def baseName(name):
  # *.example.com is validated at _acme-challenge.example.com (RFC 8555 8.4)
  return name[2:] if name.startswith('*.') else name


def target(name, zone):
  return '%s.%s' % (baseName(name).lower(), zone)


def makeResolver(address):
  """Resolver at IP, IPv4:port or [IPv6]:port, system resolver if empty"""
  resolver = dns.resolver.Resolver()
  resolver.lifetime = 10
  if address:
    port = 53
    if address.startswith('['):
      address, port = address[1:].split(']:')
    elif address.count(':') == 1:
      address, port = address.split(':')
    resolver.nameservers = [dns.nameserver.Do53Nameserver(address, int(port))]
  return resolver


def cnameCheck(name, zone, resolver):
  """Status of the owner CNAME, and its problem"""
  # an order for a name without the owner CNAME fails at the ACME server,
  # and repeated failures pause the ACME account for the name
  challenge = '_acme-challenge.%s' % baseName(name)
  expected = target(name, zone)
  try:
    answer = resolver.resolve(challenge, 'CNAME')
  except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
    return 'missing', 'no CNAME at %s' % challenge
  except dns.exception.DNSException as e:
    # the text of the exception lists every try, too long to publish
    return 'unknown', 'cannot resolve %s: %s' % (
      challenge, type(e).__name__)
  found = sorted(
    rdata.target.to_text(omit_final_dot=True).lower() for rdata in answer)
  if found != [expected]:
    return 'wrong', '%s is a CNAME to %s, not to %s' % (
      challenge, ' '.join(found), expected)
  return 'ok', ''


def txtContent(value):
  return '"%s"' % value.replace('\\', '\\\\').replace('"', '\\"')


def sync(config):
  zone = config['zone']
  new = not os.path.exists(config['database'])
  with sqlite3.connect(config['database']) as db:
    if new:
      with open(config['schema']) as f:
        db.executescript(f.read())
    db.execute(
      'CREATE TABLE IF NOT EXISTS dcv_static (name TEXT PRIMARY KEY)')
    row = db.execute('SELECT id FROM domains WHERE name=?', (zone,)).fetchone()
    domain_id = row[0] if row else db.execute(
      "INSERT INTO domains (name, type) VALUES (?, 'NATIVE')", (zone,)
    ).lastrowid

    db.execute('DELETE FROM tsigkeys WHERE name=?', (config['tsig-key-name'],))
    db.execute(
      "INSERT INTO tsigkeys (name, algorithm, secret)"
      " VALUES (?, 'hmac-sha256', ?)",
      (config['tsig-key-name'], config['tsig-secret']))
    db.execute(
      "DELETE FROM domainmetadata WHERE domain_id=?"
      " AND kind='TSIG-ALLOW-DNSUPDATE'", (domain_id,))
    db.execute(
      "INSERT INTO domainmetadata (domain_id, kind, content)"
      " VALUES (?, 'TSIG-ALLOW-DNSUPDATE', ?)",
      (domain_id, config['tsig-key-name']))

    def insert(name, rtype, content):
      db.execute(
        'INSERT INTO records (domain_id, name, type, content, ttl, prio,'
        ' disabled, auth) VALUES (?, ?, ?, ?, ?, 0, 0, 1)',
        (domain_id, name, rtype, content, TTL))

    nameserver_list = sorted(config['nameserver-list'])
    db.execute(
      "DELETE FROM records WHERE domain_id=? AND name=? AND type IN"
      " ('SOA', 'NS')", (domain_id, zone))
    # dynamic updates do not touch the apex, so a fixed serial is enough
    # for nameservers which never transfer the zone
    insert(zone, 'SOA', '%s. %s. 1 3600 600 86400 %s' % (
      nameserver_list[0], config['soa-email'].replace('@', '.'), TTL))
    for nameserver in nameserver_list:
      insert(zone, 'NS', '%s.' % nameserver)

    static_dict = {target(slave['name'], zone): slave['txt']
                   for slave in config['slave-list'] if slave.get('txt')}
    previous = {name for name, in db.execute('SELECT name FROM dcv_static')}
    for name in previous | set(static_dict):
      db.execute(
        "DELETE FROM records WHERE domain_id=? AND name=? AND type='TXT'",
        (domain_id, name))
    for name, value_list in static_dict.items():
      for value in value_list:
        insert(name, 'TXT', txtContent(value))
    db.execute('DELETE FROM dcv_static')
    db.executemany('INSERT INTO dcv_static VALUES (?)',
                   [(name,) for name in static_dict])


def keyring(config):
  return dns.tsigkeyring.from_text(
    {config['tsig-key-name']: config['tsig-secret']})


def update(config, action, domain, key_authorization):
  value = base64.urlsafe_b64encode(
    hashlib.sha256(key_authorization.encode()).digest()).decode().rstrip('=')
  # absolute, as a relative name is taken relative to the zone
  name = target(domain, config['zone']) + '.'
  failed = False
  for ip, port in config['nameserver-list']:
    message = dns.update.UpdateMessage(
      config['zone'], keyring=keyring(config),
      keyname=config['tsig-key-name'], keyalgorithm=dns.tsig.HMAC_SHA256)
    if action == 'present':
      message.add(name, TTL, 'TXT', txtContent(value))
    else:
      message.delete(name, 'TXT', txtContent(value))
    try:
      # the nameservers accept updates only from the IPv6 of this partition
      rcode = dns.query.tcp(
        message, ip, port=port, timeout=10, source=config['source']).rcode()
    except Exception as e:
      print('%s %s on [%s]:%s: %s' % (action, name, ip, port, e))
      failed = True
      continue
    print('%s %s on [%s]:%s: %s' % (
      action, name, ip, port, dns.rcode.to_text(rcode)))
    failed = failed or rcode != dns.rcode.NOERROR
  # a nameserver missing the value fails the validation of the vantage
  # points asking it, so the order is only worth starting with all of them
  return 1 if failed else 0


def check(config):
  error_list = []
  for ip, port in config['nameserver-list']:
    def query(name, rtype):
      return dns.query.udp(
        dns.message.make_query(name, rtype), ip, port=port, timeout=5)
    try:
      # a resolver or another server answering at the address has no
      # authority on the zone
      response = query(config['zone'], 'SOA')
      if (response.rcode() != dns.rcode.NOERROR
          or not response.flags & dns.flags.AA):
        error_list.append('[%s]:%s does not serve %s' % (
          ip, port, config['zone']))
        continue
      for name, value_list in sorted(config['txt-dict'].items()):
        answer = sorted(
          b''.join(rdata.strings).decode()
          for rrset in query(name, 'TXT').answer for rdata in rrset)
        if answer != sorted(value_list):
          error_list.append('[%s]:%s serves %r at %s, expected %r' % (
            ip, port, answer, name, sorted(value_list)))
    except Exception as e:
      error_list.append('[%s]:%s: %s' % (ip, port, e))
  if error_list:
    print('\n'.join(error_list))
    return 1
  print('%s nameservers OK' % len(config['nameserver-list']))
  return 0

# delays before the next order of a name after a failure: the ACME server
# allows few failed validations per name and per hour
RETRY_DELAY_LIST = (3600, 7200, 14400, 28800, 86400)
# lego asks the ACME server for the renewal window (ARI) once per day
ARI_CHECK_INTERVAL = 86400
# a name with a valid result gets its owner CNAME checked again every hour
CNAME_CHECK_INTERVAL = 3600


def connectionDict(name, zone, cname_status, error):
  base = baseName(name)
  connection_dict = {
    'challenge-name': '_acme-challenge.%s' % base,
    'cname-status': cname_status,
    'cname-target': '%s.%s' % (base, zone),
    'cname-record': '_acme-challenge.%s. CNAME %s.%s.' % (base, base, zone),
  }
  if error:
    connection_dict['#error'] = error
  return connection_dict


def legoError(output):
  """Last error line of the lego output, short enough to publish"""
  line_list = [line.strip() for line in output.splitlines() if line.strip()]
  for line in reversed(line_list):
    if 'error' in line.lower():
      break
  else:
    line = line_list[-1] if line_list else 'no output'
  return line[:500]


def makeNode(config):
  # slapos.cookbook only serves the node command
  from cryptography import x509
  from slapos.recipe.instancenode import Recipe

  class Node(Recipe):
    """Publishes the state of each validated name to its shared instance:
    the CNAME the owner adds, and why no certificate exists or renews.

    The CNAME is checked before each order, as an order for a name without
    it fails at the ACME server, and repeated failures pause the account
    for the name. Names with a problem are processed again at each run,
    other names are checked again periodically by
    instanceNodePostProcessing.
    """

    def __init__(self, config):
      self.config = config
      self.zone = config['zone']
      self.now = time.time()
      self.resolver = makeResolver(config['cname-resolver'])
      self.reference_set = set(config['reference-list'])
      self.path = os.path.join(
        config['path'],
        urlparse(config['directory-url']).netloc.replace(':', '_'))
      try:
        self.state = load(config['state-path'])
      except IOError:
        self.state = {}
      self.done_set = set()
      super(Node, self).__init__(None, 'dcv-node', {
        'instance-db-path': config['instance-db-path'],
        'requestinstance-db-path': config['requestinstance-db-path'],
        'server-url': config['server-url'],
        'key-file': config['key-file'],
        'cert-file': config['cert-file'],
        'computer-id': config['computer-id'],
        'partition-id': config['partition-id'],
        'report-error': 'false',
      })

    def _getUpdateList(self):
      # the shared instance database keeps the last removed shared
      # instance, as it is not updated for an empty list
      return [instance for instance in super(Node, self)._getUpdateList()
              if instance['reference'] in self.reference_set]

    def _processDestroyedInstance(self, instance_reference):
      # nothing was requested for the name
      self._removeInstanceFromDB(instance_reference)

    def _publishConnectionParameters(self, instance_reference, conn_params):
      # the database keeps what was last published
      existing = self.requestinstance_db.getInstance(instance_reference)
      if existing is not None and existing['json_error'] == json.dumps(
          conn_params, sort_keys=True):
        return
      if '#error' not in conn_params and 'message' in conn_params:
        # error of the shared instance parameters against the schema
        conn_params = {'#error': conn_params['message']}
      self._getComputerPartition().setConnectionDict(
        {'_': json.dumps(conn_params, sort_keys=True)},
        slave_reference=instance_reference)

    def checkName(self, instance_reference, parameter_dict):
      self.done_set.add(instance_reference)
      name = parameter_dict['name'].lower()
      state = self.state.setdefault(name, {})
      state['cname-check'] = self.now
      cname_status, error = cnameCheck(name, self.zone, self.resolver)
      if not error and not parameter_dict.get('txt'):
        error = self.acme(name, state)
      if error:
        self.logger.info('%s: %s', name, error)
      return connectionDict(name, self.zone, cname_status, error)

    def acme(self, name, state):
      failure = state.get('failure')
      if failure and self.now < state['next-try']:
        return failure
      certificate = self.loadCertificate(name)
      if certificate is not None and self.coversWildcard(name, certificate):
        if not (failure or self.renewalDue(name, state)):
          return ''
        # without a terminal, lego sleeps up to 8 minutes before a renewal
        action = ['renew', '--days', str(self.config['renew-days']),
                  '--no-random-sleep']
      else:
        # an order with a new name list, as renew keeps the old list
        action = ['run']
      state['ari-check'] = self.now
      self.logger.info('%s: %s', name, action[0])
      process = subprocess.Popen(
        self.lego() + ['--domains', name, '--domains', '*.' + name] + action,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=self.environment(), universal_newlines=True)
      output = process.communicate()[0]
      self.logger.info('%s: lego output:\n%s', name, output)
      if process.returncode:
        count = state.get('failure-count', 0)
        delay = RETRY_DELAY_LIST[min(count, len(RETRY_DELAY_LIST) - 1)]
        state['failure'] = 'ACME %s failed, next try in %sh: %s' % (
          action[0], delay // 3600, legoError(output))
        state['next-try'] = self.now + delay
        state['failure-count'] = count + 1
      else:
        for key in 'failure', 'next-try', 'failure-count':
          state.pop(key, None)
      # saved at once, as a later error of the run would lose the delay
      self.saveState()
      return state.get('failure', '')

    def saveState(self):
      with open(self.config['state-path'] + '.tmp', 'w') as f:
        json.dump(self.state, f, indent=2, sort_keys=True)
      os.rename(self.config['state-path'] + '.tmp', self.config['state-path'])

    def lego(self):
      command = [
        self.config['lego'],
        '--accept-tos',
        '--server', self.config['directory-url'],
        '--path', self.path,
        '--dns', 'exec',
        # update returns only once every nameserver has the value
        '--dns.propagation-wait', '%ss' % self.config['propagation-wait'],
      ]
      if self.config['email']:
        command += ['--email', self.config['email']]
      return command

    def environment(self):
      environment = dict(
        os.environ,
        EXEC_PATH=self.config['update'],
        EXEC_MODE='RAW',
        # the name and its wildcard are validated one after the other at
        # the same TXT name, where a resolver keeps the first value for TTL
        EXEC_SEQUENCE_INTERVAL=str(TTL),
      )
      if self.config['ca-certificate']:
        environment['LEGO_CA_CERTIFICATES'] = self.config['ca-certificate']
      return environment

    def preDeployInstanceValidation(self, instance_reference, parameters):
      connection_dict = self.checkName(instance_reference, parameters)
      error = connection_dict.get('#error')
      return not error, [error] if error else [], connection_dict

    def deployInstance(self, instance_reference, instance_data):
      # the certificate is ordered by preDeployInstanceValidation, as an
      # order which fails keeps the name processed at each run
      return True, [], {}

    def postDeployInstanceValidation(
        self, instance_reference, instance_data, publish_information):
      # reached only after checkName found no problem
      return True, [], connectionDict(
        instance_data['name'].lower(), self.zone, 'ok', '')

    def instanceNodePostProcessing(self):
      for row in self.requestinstance_db.getInstanceList(
          'reference, json_parameters, hash', valid_only=True):
        reference = row['reference']
        if reference in self.done_set or reference not in self.reference_set:
          continue
        parameter_dict = json.loads(row['json_parameters'])
        name = parameter_dict['name'].lower()
        state = self.state.get(name, {})
        if (self.now - state.get('cname-check', 0) < CNAME_CHECK_INTERVAL
            and (parameter_dict.get('txt')
                 or not self.renewalDue(name, state))):
          continue
        connection_dict = self.checkName(reference, parameter_dict)
        if '#error' in connection_dict:
          # processed again at each run until the problem is fixed
          self.publishInstanceErrorInformation(
            reference, connection_dict, report_error=False)
          self.updateInstanceInDB(
            reference, {'parameters': parameter_dict}, row['hash'],
            connection_dict, True)
        else:
          # a name processed by an earlier version gets the current
          # connection parameters
          self.publishInstanceInformation(reference, connection_dict)
          self.updateInstanceInDB(
            reference, {'parameters': parameter_dict}, row['hash'],
            connection_dict, False)
      name_set = set()
      for row in self.requestinstance_db.getInstanceList('json_parameters'):
        name_set.add(json.loads(row['json_parameters'])['name'].lower())
      self.state = {name: state for name, state in self.state.items()
                    if name in name_set}
      self.saveState()

    def loadCertificate(self, name):
      try:
        with open(os.path.join(
            self.path, 'certificates', '%s.crt' % name), 'rb') as f:
          return x509.load_pem_x509_certificate(f.read())
      except IOError:
        return None

    def coversWildcard(self, name, certificate):
      # a certificate for the name alone is ordered again
      try:
        dns_name_list = certificate.extensions.get_extension_for_class(
          x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
      except x509.ExtensionNotFound:
        return False
      return {name, '*.' + name}.issubset(dns_name_list)

    def renewalDue(self, name, state):
      """Due when lego has to contact the ACME server for the name"""
      certificate = self.loadCertificate(name)
      if certificate is None or not self.coversWildcard(name, certificate):
        return True
      try:
        not_after = certificate.not_valid_after_utc.timestamp()
      except AttributeError:
        not_after = calendar.timegm(certificate.not_valid_after.utctimetuple())
      return (not_after - self.now < self.config['renew-days'] * 86400
              or self.now - state.get('ari-check', 0) >= ARI_CHECK_INTERVAL)

  return Node(config)


def node(config, wait):
  import logging
  from slapos.recipe.instancenode import configure_logging
  configure_logging(logfile=config['log'])
  with open(config['lock-path'], 'a') as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except IOError:
      # the run before still orders certificates
      logging.getLogger('dcv-node').info('previous run still in progress')
      return 0
    makeNode(config).install()
  return 0


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument('--config', required=True, help='JSON configuration')
  parser.add_argument(
    '--wait', action='store_true',
    help='node: wait for the run before, instead of exiting')
  parser.add_argument('command', choices=('sync', 'update', 'node', 'check'))
  parser.add_argument('argument', nargs='*')
  args = parser.parse_args()
  config = load(args.config)
  if args.command == 'sync':
    return sync(config)
  if args.command == 'update':
    # lego RAW mode: present|cleanup -- domain token key-authorization
    action, domain, _, key_authorization = args.argument
    return update(config, action, domain, key_authorization)
  if args.command == 'node':
    return node(config, args.wait)
  return check(config)


if __name__ == '__main__':
  sys.exit(main())
