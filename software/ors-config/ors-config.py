# Run by the init of the [ors-config] section of instance.cfg.in, with the
# variables "options" and "self" of slapos.recipe.build.
#
# Apply the parameters with the ORS root API (/opt/ors-config, see the
# ors-config role of slapos.package), then read the state of the device and
# give it to the [publish] section.

import datetime
import json
import os
import shlex
import subprocess

from zc.buildout import UserError

configuration = options['configuration']
prefix = shlex.split(configuration['root-api-command'])


def callRootApi(command, request=None):
  argv = prefix[:-1] + [prefix[-1] + '/' + command]
  process = subprocess.run(
    argv,
    input='' if request is None else json.dumps(request),
    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    universal_newlines=True)
  try:
    result = json.loads(process.stdout)
  except ValueError:
    raise UserError('ORS root API %s failed (exit code %s): %s' % (
      command, process.returncode, process.stderr.strip()
      or process.stdout.strip()))
  if process.returncode:
    raise UserError('ORS root API %s: %s' % (
      command, result.get('error', process.stderr.strip())))
  return result


def formatTime(timestamp):
  return datetime.datetime.utcfromtimestamp(timestamp).strftime(
    '%Y-%m-%d %H:%M:%S UTC')


request = {}
network = configuration.get('network')
if network is not None:
  request['network'] = network
slapos = configuration.get('slapos')
if slapos is not None:
  # An empty master URL, certificate or key keeps the current value. An empty
  # ca-certificate removes the private root CA certificates.
  request['slapos'] = slapos

attention_list = []
if request:
  for name in ('confirm-timeout-minutes', 'revision', 'confirm'):
    if name in configuration:
      request[name] = configuration[name]
  result = callRootApi('apply', request)
  options['configuration-status'] = result['status']
  options['configuration-hash'] = result['hash']
  if result['status'] == 'pending':
    deadline = formatTime(result['deadline'])
    options['confirm-deadline'] = deadline
    attention_list.append(
      'configuration %s is pending: set the Confirmation parameter to %s'
      ' before %s, or it rolls back' % (
        result['hash'], result['hash'], deadline))
  else:
    options['confirm-deadline'] = ''
  attention_list.extend(result['warning-list'])
else:
  options['configuration-status'] = 'not-requested'
  options['configuration-hash'] = ''
  options['confirm-deadline'] = ''

status = callRootApi('status')
if 'error' in status:
  attention_list.append(status['error'])
attention_list.extend(status.get('warning-list', []))

# The ORS has one network port in use: show no port name.
port_list = status['port-dict'].values()
options['warning'] = '\n'.join(attention_list)
options['ipv6-mode'] = status['ipv6-mode']
options['re6stnet'] = '%s, %s' % (
  status['re6stnet-is-active'], status['re6stnet-is-enabled'])
options['link'] = 'up' if any(p['carrier'] for p in port_list) else 'down'
options['addresses'] = ' '.join(sorted(
  a for p in port_list for a in p['address-list']))
options['default-routes'] = '\n'.join(
  'default%s via %s' % (' from %s' % r['from'] if r['from'] else '',
    r['gateway'] or '-')
  for r in status['default-route-list'])
options['dns-servers'] = ' '.join(status['dns-server-list'])
slapos_status = status['slapos']
options['slapos-master-url'] = slapos_status['master-url']
options['slapos-computer-id'] = slapos_status['computer-id']
options['slapos-certificate'] = '%s, expires %s' % (
  slapos_status.get('certificate-subject', '?'),
  slapos_status.get('certificate-not-after', '?'))
options['slapos-ca-certificates'] = '\n'.join(
  slapos_status.get('ca-certificate-subject-list', []))

os.makedirs(os.path.dirname(options['attention-file']), exist_ok=True)
with open(options['attention-file'], 'w') as f:
  f.write(options['warning'])
