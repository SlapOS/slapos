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


slapos = configuration.get('slapos') or {}
if any(slapos.values()):
  callRootApi('slapos-apply', slapos)

network = configuration.get('network')
attention_list = []
if network is None:
  options['network-status'] = 'not-requested'
  options['network-hash'] = ''
  options['network-confirm-deadline'] = ''
else:
  result = callRootApi('network-apply', network)
  options['network-status'] = result['status']
  options['network-hash'] = result['hash']
  if result['status'] == 'pending':
    deadline = formatTime(result['deadline'])
    options['network-confirm-deadline'] = deadline
    attention_list.append(
      'network configuration %s is pending: set the Confirmation parameter'
      ' to %s before %s, or it rolls back' % (
        result['hash'], result['hash'], deadline))
  else:
    options['network-confirm-deadline'] = ''
  attention_list.extend(result['warning-list'])

status = callRootApi('status')
if 'error' in status:
  attention_list.append(status['error'])
attention_list.extend(status.get('warning-list', []))

options['warning'] = '\n'.join(attention_list)
options['ipv6-interface'] = status['ipv6-interface'] or ''
options['ipv6-mode'] = status['ipv6-mode']
options['re6stnet'] = '%s, %s' % (
  status['re6stnet-is-active'], status['re6stnet-is-enabled'])
options['interfaces'] = '\n'.join(
  '%s: %s, mtu %s, %s' % (name, link['state'], link['mtu'],
    ' '.join(link['address-list']) or 'no global address')
  for name, link in sorted(status['interface-dict'].items()))
options['default-routes'] = '\n'.join(status['default-route-list'])
options['dns-servers'] = ' '.join(status['dns-server-list'])
slapos_status = status['slapos']
options['slapos-master-url'] = slapos_status['master-url']
options['slapos-computer-id'] = slapos_status['computer-id']
options['slapos-certificate'] = '%s, expires %s' % (
  slapos_status.get('certificate-subject', '?'),
  slapos_status.get('certificate-not-after', '?'))

os.makedirs(os.path.dirname(options['attention-file']), exist_ok=True)
with open(options['attention-file'], 'w') as f:
  f.write(options['warning'])
