import caucase.client
import caucase.utils
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from cryptography import x509
from cryptography.hazmat.primitives import serialization


class Recipe(object):
  def __init__(self, *args, **kwargs):
    pass

  def install(self):
    return []

  def update(self):
    return self.install()


class FrontendRequest(object):
  """slapos.cookbook:requestoptional.serialised, but a failed request keeps
  the connection parameters of the last successful one instead of emptying
  them. No request is made, and the last parameters are kept, while an option
  of required-option-list is empty."""
  request_class_name = 'RequestOptionalJSONEncoded'

  def __init__(self, buildout, name, options):
    # not a requirement of this egg: its console scripts do not need it, and
    # buildout has it loaded already, as the section uses ${monitor-htpasswd}
    from slapos.recipe import request
    self.options = options
    self.return_list = options.get('return', '').split()
    self.connection_file = options['last-connection-file']
    self.failure_file = options.get('failure-file')
    if all(options[q] for q in options.get('required-option-list', '').split()):
      self.request = getattr(request, self.request_class_name)(
        buildout, name, options)
      self.exception = self.request._raise_request_exception
      keep_last = self.exception is not None
    else:
      self.request = None
      self.exception = None
      keep_last = True
      for param in self.return_list:
        options['connection-%s' % param] = ''
    if keep_last:
      try:
        with open(self.connection_file) as f:
          last_connection_dict = json.load(f)
      except FileNotFoundError:
        last_connection_dict = {}
      for param in self.return_list:
        if param in last_connection_dict:
          options['connection-%s' % param] = last_connection_dict[param]

  def install(self):
    if self.request is None:
      return []
    self.request.install()
    if self.exception is None:
      with open(self.connection_file + '.tmp', 'w') as f:
        json.dump({
          param: self.options['connection-%s' % param]
          for param in self.return_list}, f, sort_keys=True)
      os.rename(self.connection_file + '.tmp', self.connection_file)
      if self.failure_file and os.path.exists(self.failure_file):
        os.unlink(self.failure_file)
    elif self.failure_file:
      with open(self.failure_file, 'w') as f:
        f.write('Request for %r failed: %r\n' % (
          self.options['name'], self.exception))
    return []

  update = install


class FrontendSlaveRequest(FrontendRequest):
  """FrontendRequest with the parameters sent as is, like
  slapos.cookbook:requestoptional."""
  request_class_name = 'RequestOptional'


def validate_netloc(netloc):
  # a bit crazy way to validate that the passed parameter is haproxy
  # compatible server netloc
  parsed = urllib.parse.urlparse('scheme://' + netloc)
  if ':' in parsed.hostname:
    hostname = '[%s]' % parsed.hostname
  else:
    hostname = parsed.hostname
  return netloc == '%s:%s' % (hostname, parsed.port)


def _check_certificate(url, certificate):
  parsed = urllib.parse.urlparse(url)
  got_certificate = ssl.get_server_certificate((parsed.hostname, parsed.port))
  if certificate.strip() != got_certificate.strip():
    raise ValueError('Certificate for %s does not match expected one' % (url,))


def _get_exposed_csr(url, certificate):
  _check_certificate(url, certificate)
  self_signed = ssl.create_default_context()
  self_signed.check_hostname = False
  self_signed.verify_mode = ssl.CERT_NONE
  return urllib.request.urlopen(url, context=self_signed).read().decode()


def _get_caucase_client(ca_url, ca_crt, user_key):
  return caucase.client.CaucaseClient(
    ca_url=ca_url + '/cas',
    ca_crt_pem_list=caucase.utils.getCertList(ca_crt),
    user_key=user_key,
  )


def _get_caucase_csr_list(ca_url, ca_crt, user_key):
  csr_list = []
  for entry in _get_caucase_client(
    ca_url, ca_crt, user_key).getPendingCertificateRequestList():
    csr = caucase.utils.load_certificate_request(
      caucase.utils.toBytes(entry['csr']))
    csr_list.append({
      'csr_id': entry['id'],
      'csr': csr.public_bytes(serialization.Encoding.PEM).decode()
    })
  return csr_list


def _csr_match(*csr_list):
  number_list = set([])
  for csr in csr_list:
    number_list.add(
      x509.load_pem_x509_csr(csr.encode()).public_key().public_numbers())
  return len(number_list) == 1


def _sign_csr(ca_url, ca_crt, user_key, csr, csr_list):
  signed = False
  client = _get_caucase_client(ca_url, ca_crt, user_key)
  for csr_entry in csr_list:
    if _csr_match(csr, csr_entry['csr']):
      client.createCertificate(int(csr_entry['csr_id']))
      print('Signed csr with id %s' % (csr_entry['csr_id'],))
      signed = True
      break
  return signed


def _mark_done(filename):
  with open(filename, 'w') as fh:
    fh.write('done')
  print('Marked file %s' % (filename,))


def _is_done(filename):
  if os.path.exists(filename):
    return True
  return False


def smart_sign():
  ca_url, ca_crt, done_file, user_key, csr_url, \
    csr_url_certificate = sys.argv[1:]
  if _is_done(done_file):
    return
  for name, value in (
      ('CA URL', ca_url), ('CSR URL', csr_url),
      ('CSR URL certificate', csr_url_certificate)):
    if not value:
      print('Not ready: %s not published yet, %s not done' % (
        name, done_file))
      sys.exit(1)
  exposed_csr = _get_exposed_csr(csr_url, csr_url_certificate)
  caucase_csr_list = _get_caucase_csr_list(ca_url, ca_crt, user_key)
  if _sign_csr(
    ca_url, ca_crt, user_key, exposed_csr, caucase_csr_list):
    _mark_done(done_file)
  else:
    print('Failed to sign %s' % (csr_url,))


def haproxy_master_reload():
  master_socket, = sys.argv[1:]
  os.chdir(os.path.dirname(master_socket))
  deadline = time.time() + 600
  while True:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.connect(os.path.basename(master_socket))
    client.sendall(b'reload\n')
    # a refused reload leaves the session open until the client half-closes
    client.shutdown(socket.SHUT_WR)
    response = b''
    while True:
      chunk = client.recv(65536)
      if not chunk:
        break
      response += chunk
    client.close()
    response = response.decode(errors='replace')
    if response.splitlines()[:1] == ['Success=1']:
      return
    # refused while a starting worker initializes
    if 'Another reload is still in progress.' not in response \
        or time.time() > deadline:
      print(response)
      sys.exit(1)
    time.sleep(1)


def _haproxy_stats_command(stats_socket, command):
  os.chdir(os.path.dirname(stats_socket))
  client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
  client.settimeout(30)
  client.connect(os.path.basename(stats_socket))
  client.sendall(command.encode() + b'\n')
  client.shutdown(socket.SHUT_WR)
  response = b''
  while True:
    chunk = client.recv(65536)
    if not chunk:
      break
    response += chunk
  client.close()
  return response.decode(errors='replace')


def haproxy_save_server_state():
  stats_socket, state_file = sys.argv[1:]
  response = _haproxy_stats_command(stats_socket, 'show servers state')
  # the first line is the format version; anything else is an error message,
  # which must not replace the last good state
  if response.splitlines()[:1] != ['1']:
    print(response)
    sys.exit(1)
  _atomic_write(state_file, response)


# counters of "show resolvers" for each nameserver: a query without reply
# increases only "sent"; "any_err" counts answers without record of the
# queried type, as for a name having only an IPv6 address
RESOLVER_ANSWER_COUNTER_LIST = ('valid', 'nx', 'any_err')
RESOLVER_ERROR_COUNTER_LIST = (
  'snd_error', 'refused', 'other', 'invalid', 'too_big', 'truncated',
  'cname_error', 'outdated')
# all names are resolved at once on each start of backend-haproxy, and beyond
# this count the burst of queries exceeds what usual resolvers accept
SUPPORTED_BACKEND_HOSTNAME_COUNT = 500


def _haproxy_backend_hostname_count(stats_socket):
  line_list = _haproxy_stats_command(
    stats_socket, 'show servers state').splitlines()
  header_list = [q for q in line_list if q.startswith('# ')]
  if not header_list:
    return 0
  fqdn_index = header_list[0][2:].split().index('srv_fqdn')
  hostname_set = set()
  for line in line_list[1:]:
    field_list = line.split()
    if line.startswith('#') or len(field_list) <= fqdn_index:
      continue
    if field_list[fqdn_index] != '-':
      hostname_set.add(field_list[fqdn_index])
  return len(hostname_set)


def haproxy_resolver_check():
  """Fails when most queries of a nameserver failed since the previous run,
  so that a broken resolver of the node is reported as such, and not as
  unreachable backends."""
  stats_socket, resolvers, counter_file = sys.argv[1:]
  response = _haproxy_stats_command(
    stats_socket, 'show resolvers %s' % (resolvers,))
  nameserver_dict = {}
  counter_dict = None
  for line in response.splitlines():
    line = line.strip()
    if line.startswith('nameserver '):
      counter_dict = nameserver_dict.setdefault(
        line[len('nameserver '):].rstrip(':'), {})
    elif counter_dict is not None and ':' in line:
      key, value = line.split(':', 1)
      if value.strip().isdigit():
        counter_dict[key.strip()] = int(value)
  if not nameserver_dict:
    print(response.strip())
    print('backend-haproxy has no nameserver, check /etc/resolv.conf of the '
          'node')
    sys.exit(1)
  try:
    with open(counter_file) as fh:
      previous_dict = json.load(fh)
  except (IOError, ValueError):
    previous_dict = {}
  _atomic_write(counter_file, json.dumps(nameserver_dict))
  problem_list = []
  for nameserver, counter_dict in sorted(nameserver_dict.items()):
    previous = previous_dict.get(nameserver)
    if not previous:
      continue
    delta = {k: v - previous.get(k, 0) for k, v in counter_dict.items()}
    # the counters restart with each haproxy worker
    if any(v < 0 for v in delta.values()):
      continue
    sent = delta.get('sent', 0)
    answer = sum(delta.get(k, 0) for k in RESOLVER_ANSWER_COUNTER_LIST)
    error_dict = {
      k: delta[k] for k in RESOLVER_ERROR_COUNTER_LIST if delta.get(k)}
    no_reply = sent - answer - sum(error_dict.values())
    if no_reply > 0:
      error_dict['no reply'] = no_reply
    if sent - answer > answer:
      problem_list.append('nameserver %s: %s of %s queries failed (%s)' % (
        nameserver, sent - answer, sent, ', '.join(
          '%s %s' % q for q in sorted(error_dict.items()))))
  if problem_list:
    print('The DNS resolver of the node fails, backends given by hostname '
          'are not resolved:')
    for problem in problem_list:
      print('  ' + problem)
    hostname_count = _haproxy_backend_hostname_count(stats_socket)
    if hostname_count > SUPPORTED_BACKEND_HOSTNAME_COUNT:
      print('backend-haproxy resolves %s backend hostnames, more than the %s '
            'supported: its queries can overload the resolver of the node.' % (
              hostname_count, SUPPORTED_BACKEND_HOSTNAME_COUNT))
    sys.exit(1)


def caucase_csr_sign_check():
  ca_url, ca_crt, user_key = sys.argv[1:]
  if len(_get_caucase_csr_list(ca_url, ca_crt, user_key)) != 0:
    print('ERR There are CSR to sign on %s' % (ca_url,))
    sys.exit(1)
  else:
    print('OK No CSR to sign on %s' % (ca_url,))


_EPM_HTTP_REASONS = {
  '400': 'Bad Request',
  '404': 'Not Found',
  '408': 'Request Timeout',
  '500': 'Internal Server Error',
  '502': 'Bad Gateway',
  '503': 'Service Unavailable',
  '504': 'Gateway Timeout',
}

# One-sentence description per code, shown next to the code in the web UI.
# Mirrors the wording used in the README's "Supported error codes" table.
_EPM_CODE_DESCRIPTIONS = {
  '400': 'Frontend HAProxy could not parse the incoming HTTP request.',
  '404': 'Host header did not match any shared instance configured in this cluster.',
  '408': 'Client did not send a complete request within the cluster timeout.',
  '500': 'The CDN infrastructure itself failed to process the request.',
  '502': 'Backend was reached but the response is unparseable.',
  '503': 'No healthy backend to serve the request.',
  '504': 'Backend connection was established but did not produce a response in time.',
}

# Shared by the manager and the buildout seed to avoid drift. SHARED_CODES are
# the codes a shared instance may override (503-family); the rest are cluster-only.
_EPM_SUPPORTED_CODES = ['400', '404', '408', '500', '502', '503', '504']
_EPM_SHARED_CODES = ['502', '503', '504']


def _haproxy_format(code, html):
  reason = _EPM_HTTP_REASONS[code]
  # Leading '#'-prefixed lines are reserved for future header support.
  lines = html.split('\n')
  i = 0
  while i < len(lines) and lines[i].startswith('#'):
    i += 1
  html = '\n'.join(lines[i:])
  body = html.encode('utf-8')
  header = (
    f'HTTP/1.0 {code} {reason}\r\n'
    f'Cache-Control: no-cache\r\n'
    f'Connection: close\r\n'
    f'Content-Type: text/html; charset=utf-8\r\n'
    f'X-Content-Type-Options: nosniff\r\n'
    f'Content-Length: {len(body)}\r\n'
    f'\r\n'
  )
  return header + html


# Bounds the TLS handshake and every socket read/write so a stalled client is
# reaped. Above a normal request, below the updater's 60 s /sync poll.
EPM_SOCKET_TIMEOUT = 30


def _atomic_write(path, text):
  """Write text then rename into place, so a concurrent /sync or /haproxy read
  never observes a partial file (os.replace is atomic on POSIX)."""
  import os
  tmp = path + '.tmp'
  with open(tmp, 'w', encoding='utf-8') as f:
    f.write(text)
  os.replace(tmp, path)


def _prune_removed_shared_overrides(error_pages_dir, active_references):
  """Remove per-slave override files for slaves no longer in the shared list.

  The shared list (authorized_slave_list) is already retention-resolved by the
  master, so a slave absent from it is gone for good and its override is
  dropped at once.
  """
  import os
  import shutil
  pruned = set()
  for base in ('shared', os.path.join('haproxy', 'shared')):
    directory = os.path.join(error_pages_dir, base)
    if not os.path.isdir(directory):
      continue
    for ref in os.listdir(directory):
      if ref not in active_references:
        shutil.rmtree(os.path.join(directory, ref), ignore_errors=True)
        pruned.add(ref)
  return pruned


def error_page_manager_main():
  import hashlib
  import http.client
  import json
  import logging
  import os
  import socket
  import ssl
  import sys
  import threading
  import urllib.parse
  from wsgiref.simple_server import make_server
  from caucase.http import ThreadingWSGIServer, CaucaseWSGIRequestHandler

  with open(sys.argv[1]) as f:
    config = json.load(f)

  logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
    handlers=[
      logging.FileHandler(config['log_file']),
      logging.StreamHandler(sys.stdout),
    ],
  )
  logger = logging.getLogger('error-page-manager')

  IP = config['ip']
  PORT = config['port']
  CERTIFICATE = config['certificate']
  KEY = config['key']
  ERROR_PAGES_DIR = os.path.normpath(config['error_pages_dir'])
  BUILTIN_DIR = os.path.normpath(config['builtin_dir'])

  READ_TOKEN = open(config['read_token_file']).read().strip()
  OPERATOR_TOKEN = open(config['operator_token_file']).read().strip()
  SHARED_FILE = config['shared_file']
  # replaced as a whole, so a request never sees a half-built map
  _shared = {'token_map': {}, 'stat': None}

  SUPPORTED_CODES = _EPM_SUPPORTED_CODES
  SHARED_CODES = _EPM_SHARED_CODES

  _lock = threading.Lock()
  # Cached /sync manifest, rebuilt lazily only after a write marks it dirty, so
  # steady-state polling does not re-walk and re-hash the tree under _lock.
  _manifest_state = {'dirty': True, 'manifest': {}}

  def _read_html(path):
    if os.path.isfile(path):
      with open(path, encoding='utf-8') as f:
        return f.read()
    return None

  def _sha256(path):
    if not os.path.isfile(path):
      return None
    with open(path, 'rb') as f:
      return hashlib.sha256(f.read()).hexdigest()

  def _publish_haproxy_file(slot, code):
    _manifest_state['dirty'] = True  # published set changes; drop the cache
    if slot == 'cluster':
      # Always published: every frontend falls back to the cluster page.
      haproxy_dir = os.path.join(ERROR_PAGES_DIR, 'haproxy', 'cluster')
      haproxy_path = os.path.join(haproxy_dir, f'{code}.http')
      html = _read_html(os.path.join(ERROR_PAGES_DIR, 'operator', f'{code}.html'))
      if html is None:
        html = _read_html(os.path.join(BUILTIN_DIR, f'{code}.html'))
      os.makedirs(haproxy_dir, exist_ok=True)
      _atomic_write(haproxy_path, _haproxy_format(code, html))
      return

    # Publish a per-slave file only when the slave overrides this code;
    # otherwise the frontend falls back to the cluster page. Keeps the manifest
    # O(overrides), not O(shared instances).
    haproxy_dir = os.path.join(ERROR_PAGES_DIR, 'haproxy', 'shared', slot)
    haproxy_path = os.path.join(haproxy_dir, f'{code}.http')
    html = _read_html(os.path.join(ERROR_PAGES_DIR, 'shared', slot, f'{code}.html'))
    if html is None:
      if os.path.isfile(haproxy_path):
        os.unlink(haproxy_path)
      return
    os.makedirs(haproxy_dir, exist_ok=True)
    _atomic_write(haproxy_path, _haproxy_format(code, html))

  def _build_manifest():
    if not _manifest_state['dirty']:
      return _manifest_state['manifest']
    manifest = {}
    haproxy_dir = os.path.join(ERROR_PAGES_DIR, 'haproxy')
    for dirpath, _, filenames in os.walk(haproxy_dir):
      for fname in filenames:
        if not fname.endswith('.http'):
          continue  # skip a transient .tmp from an atomic write
        full = os.path.join(dirpath, fname)
        rel = os.path.relpath(full, haproxy_dir)
        sha = _sha256(full)
        if sha:
          manifest[rel] = sha
    _manifest_state['manifest'] = manifest
    _manifest_state['dirty'] = False
    return manifest

  def _render_web_ui(codes, source_dir, values=None, message=None,
                     message_kind='error', error_code=None):
    def _esc(s):
      return s.replace('&', '&amp;').replace('<', '&lt;')
    rows = ''
    for code in codes:
      stored_raw = _read_html(os.path.join(source_dir, f'{code}.html')) or ''
      # Prefer the just-submitted value when re-rendering after a POST, so the
      # operator's other unsaved edits are not lost; fall back to what is stored.
      if values is not None and code in values:
        displayed_raw = values[code]
      else:
        displayed_raw = stored_raw
      html = _esc(displayed_raw)
      # data-stored carries the on-disk baseline: the script compares each
      # field's current value against it, so a still-unsaved field stays yellow
      # after another field is saved, an emptied field turns red, and Restore can
      # bring the saved content back. Escaped for a double-quoted attribute.
      stored_attr = _esc(stored_raw).replace('"', '&quot;')
      error_attr = ' data-error="1"' if code == error_code else ''
      reason = _EPM_HTTP_REASONS[code]
      desc = _EPM_CODE_DESCRIPTIONS[code]
      rows += f'''
        <tr>
          <td class="code">
            <div class="code-num">{code}</div>
            <div class="code-reason">{reason}</div>
            <div class="code-desc">{desc}</div>
          </td>
          <td><textarea name="html_{code}" rows="6" data-stored="{stored_attr}"{error_attr}>{html}</textarea></td>
          <td>
            <button type="submit" name="action" value="save_{code}">Save</button>
            <button type="button" class="js-restore"
                    title="Discard unsaved edits and restore the saved content">Restore</button>
            <button type="submit" name="action" value="reset_{code}"
                    title="Remove the override and fall back to the default page">Reset</button>
          </td>
        </tr>'''
    banner = f'<div class="banner {message_kind}">{message}</div>' if message else ''
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Error Page Manager</title>
  <style>
    body {{ font-family: sans-serif; margin: 2rem; background: #f7f8fa; }}
    h1 {{ margin-bottom: 1.5rem; }}
    table {{ border-collapse: collapse; width: 100%; background: #fff;
             box-shadow: 0 1px 4px rgba(0,0,0,.08); border-radius: 6px; overflow: hidden;
             table-layout: fixed; }}
    th, td {{ padding: .75rem 1rem; text-align: left; border-bottom: 1px solid #eef0f3;
              vertical-align: top; }}
    th {{ background: #f0f2f5; font-size: .85rem; color: #555; }}
    th.code-col, td.code {{ width: 22%; min-width: 14rem; }}
    th.actions-col, td.actions {{ width: 8rem; }}
    td.code .code-num {{ font-weight: 700; font-size: 1.4rem; color: #333;
                         line-height: 1; }}
    td.code .code-reason {{ font-weight: 600; color: #555; margin-top: .35rem; }}
    td.code .code-desc {{ font-size: 0.8rem; color: #888; margin-top: .35rem;
                          line-height: 1.4; font-weight: normal; }}
    textarea {{ width: 100%; min-height: 6rem; font-family: monospace;
                font-size: .85rem; border: 1px solid #dde; border-radius: 4px;
                padding: .4rem; resize: both; }}
    /* Field-state cues driven by the dirty-tracking script: an unsaved edit is
       yellow; emptying a field (which cannot be saved) is red. */
    textarea.dirty {{ background: #fff8d6; border-color: #e6d47a; }}
    textarea.error {{ background: #fde2e0; border-color: #d98b86; }}
    button {{ padding: .3rem .8rem; border: none; border-radius: 4px;
              cursor: pointer; margin: .15rem 0; }}
    button[value^="save"] {{ background: #4a90d9; color: #fff; }}
    button[value^="reset"] {{ background: #e0e4ea; color: #333; }}
    button.js-restore {{ background: #eef1f5; color: #333; }}
    .banner {{ padding: .6rem 1rem; border-radius: 6px; margin-bottom: 1.25rem;
               font-size: .9rem; }}
    .banner.error {{ background: #fdecec; color: #a12622; border: 1px solid #f3c2c0; }}
    .banner.ok {{ background: #eaf6ec; color: #256a30; border: 1px solid #bfe3c5; }}
  </style>
</head>
<body>
  <h1>Error Page Manager</h1>
  {banner}
  <form method="post">
    <table>
      <thead><tr>
        <th class="code-col">Code</th>
        <th>HTML Content</th>
        <th class="actions-col">Actions</th>
      </tr></thead>
      <tbody>{rows}
      </tbody>
    </table>
  </form>
  <script>
    // Per-field state, compared against data-stored (the on-disk baseline, not
    // the value the page happened to load with): an unsaved non-empty change is
    // yellow, emptying a field is red (an empty page cannot be saved). Saving
    // one field re-renders with its baseline updated, so it goes clean while the
    // other still-unsaved fields keep their colour. Restore puts the saved
    // content back; a beforeunload guard warns about leaving with unsaved edits.
    (function () {{
      var form = document.querySelector('form');
      var areas = Array.prototype.slice.call(form.querySelectorAll('textarea'));
      var submitting = false;
      function changed(t) {{ return t.value !== (t.getAttribute('data-stored') || ''); }}
      function evaluate(t) {{
        var c = changed(t);
        var empty = t.value.trim() === '';
        // Keep the server's empty-save error until the field is edited again.
        var forced = t.getAttribute('data-error') === '1' && !c;
        t.classList.toggle('error', (c && empty) || forced);
        t.classList.toggle('dirty', c && !empty);
      }}
      areas.forEach(function (t) {{
        evaluate(t);  // reflect the server-rendered state on load
        t.addEventListener('input', function () {{ evaluate(t); }});
      }});
      Array.prototype.forEach.call(
        form.querySelectorAll('.js-restore'), function (b) {{
          b.addEventListener('click', function () {{
            var t = b.closest('tr').querySelector('textarea');
            t.value = t.getAttribute('data-stored') || '';
            t.removeAttribute('data-error');
            evaluate(t);
          }});
        }});
      form.addEventListener('submit', function () {{ submitting = true; }});
      window.addEventListener('beforeunload', function (e) {{
        if (submitting) return;
        if (areas.some(changed)) {{ e.preventDefault(); e.returnValue = ''; }}
      }});
    }})();
  </script>
</body>
</html>'''

  def _operator_web_ui():
    return _render_web_ui(
      SUPPORTED_CODES,
      os.path.join(ERROR_PAGES_DIR, 'operator'))

  def _shared_web_ui(ref):
    return _render_web_ui(
      SHARED_CODES,
      os.path.join(ERROR_PAGES_DIR, 'shared', ref))

  def _refresh_shared():
    # Buildout rewrites SHARED_FILE when slaves are added or removed: reload
    # the token map and drop the overrides of removed slaves.
    st = os.stat(SHARED_FILE)
    stat = (st.st_ino, st.st_mtime_ns, st.st_size)
    if stat == _shared['stat']:
      return set()
    with _lock:
      if stat == _shared['stat']:
        return set()
      with open(SHARED_FILE) as f:
        shared = json.load(f)
      token_map = {}
      for ref, token_file in shared:
        with open(token_file) as f:
          token_map[f.read().strip()] = ref
      pruned = _prune_removed_shared_overrides(
        ERROR_PAGES_DIR, set(token_map.values()))
      if pruned:
        _manifest_state['dirty'] = True
      _shared['token_map'] = token_map
      _shared['stat'] = stat
    if pruned:
      logger.info('Removed slaves pruned: %s', ' '.join(sorted(pruned)))
    return pruned

  # Served by the threaded WSGI server below: each request runs in its own
  # thread, so one stalled client cannot block the others.
  def _parse_path(path):
    parts = path.lstrip('/').split('/', 2)
    section = parts[0] if parts else ''
    token = parts[1] if len(parts) > 1 else ''
    rest = parts[2] if len(parts) > 2 else ''
    return section, token, rest

  def application(environ, start_response):
    _refresh_shared()
    method = environ['REQUEST_METHOD']
    path = environ.get('PATH_INFO', '') or ''
    section, token, rest = _parse_path(path)

    def send(code, body, content_type='text/plain'):
      if isinstance(body, str):
        body = body.encode()
      start_response(
        '%d %s' % (code, http.client.responses.get(code, 'Unknown')),
        [
          ('Content-Type', content_type),
          ('Content-Length', str(len(body))),
        ])
      return [body]

    def send_json(data, code=200):
      return send(code, json.dumps(data), 'application/json')

    def read_body():
      try:
        length = int(environ.get('CONTENT_LENGTH') or 0)
      except (TypeError, ValueError):
        length = 0
      if length > 2 * 1024 * 1024:  # 2 MB limit
        return None
      data = environ['wsgi.input'].read(length) if length > 0 else b''
      return data.decode('utf-8', errors='replace')

    if method == 'GET':
      if section == 'sync':
        if token != READ_TOKEN:
          return send(401, 'Unauthorized')
        with _lock:
          return send_json(_build_manifest())
      elif section == 'haproxy':
        if token != READ_TOKEN:
          return send(401, 'Unauthorized')
        full = os.path.normpath(
          os.path.join(ERROR_PAGES_DIR, 'haproxy', rest))
        if not full.startswith(ERROR_PAGES_DIR + os.sep + 'haproxy' + os.sep):
          return send(403, 'Forbidden')
        if not os.path.isfile(full):
          return send(404, 'Not found')
        with open(full, 'rb') as f:
          return send(200, f.read(), 'application/octet-stream')
      elif section == 'operator':
        if token != OPERATOR_TOKEN:
          return send(401, 'Unauthorized')
        if not rest:
          return send(200, _operator_web_ui(), 'text/html')
        elif rest in SUPPORTED_CODES:
          op_file = os.path.join(ERROR_PAGES_DIR, 'operator', f'{rest}.html')
          return send(200, _read_html(op_file) or '', 'text/html')
        else:
          return send(404, 'Unknown code')
      elif section == 'shared':
        ref = _shared['token_map'].get(token)
        if ref is None:
          return send(401, 'Unauthorized')
        if not rest:
          return send(200, _shared_web_ui(ref), 'text/html')
        elif rest in SHARED_CODES:
          shared_file = os.path.join(
            ERROR_PAGES_DIR, 'shared', ref, f'{rest}.html')
          return send(200, _read_html(shared_file) or '', 'text/html')
        else:
          return send(404, 'Unknown code')
      else:
        return send(404, 'Not found')

    elif method == 'POST':
      if section == 'operator' and token == OPERATOR_TOKEN:
        valid_codes = SUPPORTED_CODES
        source_dir = os.path.join(ERROR_PAGES_DIR, 'operator')
        def _refresh(code):
          _publish_haproxy_file('cluster', code)
      elif section == 'shared' and _shared['token_map'].get(token) is not None:
        ref = _shared['token_map'][token]
        valid_codes = SHARED_CODES
        source_dir = os.path.join(ERROR_PAGES_DIR, 'shared', ref)
        def _refresh(code):
          _publish_haproxy_file(ref, code)
      else:
        return send(401, 'Unauthorized')
      body = read_body()
      if body is None:
        return send(413, 'Too large')
      params = urllib.parse.parse_qs(body, keep_blank_values=True)
      action = params.get('action', [''])[0]
      # Every textarea is submitted with the form; keep them to re-render the
      # page with the operator's edits intact when a save is rejected.
      submitted = {
        c: params[f'html_{c}'][0]
        for c in valid_codes if f'html_{c}' in params}
      message = None
      if action.startswith('save_'):
        code = action[5:]
        if code not in valid_codes:
          return send(400, 'Unknown code')
        html = submitted.get(code, '')
        if not html.strip():
          # Saving an empty body would silently blank the page; refuse it, mark
          # the field red, and point at Reset (remove the override) or Restore
          # (bring the saved content back).
          return send(400, _render_web_ui(
            valid_codes, source_dir, submitted,
            f'{code}: an empty page cannot be saved. Use Reset to remove the '
            'override, or Restore to bring the saved content back.',
            error_code=code), 'text/html')
        with _lock:
          os.makedirs(source_dir, exist_ok=True)
          with open(os.path.join(source_dir, f'{code}.html'), 'w') as f:
            f.write(html)
          _refresh(code)
        message = f'Saved the {code} page.'
      elif action.startswith('reset_'):
        code = action[6:]
        if code not in valid_codes:
          return send(400, 'Unknown code')
        with _lock:
          source_file = os.path.join(source_dir, f'{code}.html')
          if os.path.exists(source_file):
            os.unlink(source_file)
          _refresh(code)
        # This code has no stored page any more; show it cleared while keeping
        # whatever the operator typed into the other fields.
        submitted[code] = ''
        message = f'Reset the {code} page to the default.'
      # Re-render the form with the submitted values rather than reloading a
      # fresh GET: saving or resetting one code must never discard edits the
      # operator has typed into the other codes' fields.
      return send(200, _render_web_ui(
        valid_codes, source_dir, submitted, message, 'ok'), 'text/html')

    elif method == 'PUT':
      if section == 'operator':
        if token != OPERATOR_TOKEN:
          return send(401, 'Unauthorized')
        code = rest
        if code not in SUPPORTED_CODES:
          return send(400, 'Unknown code')
        html = read_body()
        if html is None:
          return send(413, 'Too large')
        if not html.strip():
          return send(
            400, 'An empty page cannot be saved; DELETE to remove the override.')
        with _lock:
          os.makedirs(os.path.join(ERROR_PAGES_DIR, 'operator'), exist_ok=True)
          with open(os.path.join(ERROR_PAGES_DIR, 'operator', f'{code}.html'), 'w') as f:
            f.write(html)
          _publish_haproxy_file('cluster', code)
        return send(204, '')
      elif section == 'shared':
        ref = _shared['token_map'].get(token)
        if ref is None:
          return send(401, 'Unauthorized')
        code = rest
        if code not in SHARED_CODES:
          return send(
            400,
            f'Shared instances may only set: {", ".join(SHARED_CODES)}')
        html = read_body()
        if html is None:
          return send(413, 'Too large')
        if not html.strip():
          return send(
            400, 'An empty page cannot be saved; DELETE to remove the override.')
        with _lock:
          shared_dir = os.path.join(ERROR_PAGES_DIR, 'shared', ref)
          os.makedirs(shared_dir, exist_ok=True)
          with open(os.path.join(shared_dir, f'{code}.html'), 'w') as f:
            f.write(html)
          _publish_haproxy_file(ref, code)
        return send(204, '')
      else:
        return send(404, 'Not found')

    elif method == 'DELETE':
      if section == 'operator':
        if token != OPERATOR_TOKEN:
          return send(401, 'Unauthorized')
        code = rest
        if code not in SUPPORTED_CODES:
          return send(400, 'Unknown code')
        with _lock:
          op_file = os.path.join(ERROR_PAGES_DIR, 'operator', f'{code}.html')
          if os.path.exists(op_file):
            os.unlink(op_file)
          _publish_haproxy_file('cluster', code)
        return send(204, '')
      elif section == 'shared':
        ref = _shared['token_map'].get(token)
        if ref is None:
          return send(401, 'Unauthorized')
        code = rest
        if code not in SHARED_CODES:
          return send(
            400,
            f'Shared instances may only set: {", ".join(SHARED_CODES)}')
        with _lock:
          shared_file = os.path.join(
            ERROR_PAGES_DIR, 'shared', ref, f'{code}.html')
          if os.path.exists(shared_file):
            os.unlink(shared_file)
          _publish_haproxy_file(ref, code)
        return send(204, '')
      else:
        return send(404, 'Not found')

    else:
      return send(404, 'Not found')

  pruned = _refresh_shared()
  with _lock:
    for code in SUPPORTED_CODES:
      _publish_haproxy_file('cluster', code)
    # Re-publish the survivors that still have an override on disk; the rest
    # are never materialised.
    shared_source_dir = os.path.join(ERROR_PAGES_DIR, 'shared')
    if os.path.isdir(shared_source_dir):
      for ref in os.listdir(shared_source_dir):
        for code in SHARED_CODES:
          _publish_haproxy_file(ref, code)
    published = sum(
      1 for _, _, fs in os.walk(
        os.path.join(ERROR_PAGES_DIR, 'haproxy', 'shared'))
      for f in fs if f.endswith('.http'))
  logger.info(
    'Initialized error pages: %d shared slaves, %d overrides published, '
    '%d removed slaves pruned', len(_shared['token_map']), published,
    len(pruned))

  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  ctx.load_cert_chain(CERTIFICATE, KEY)

  # Wrap the listening socket before bind/activate, as kedifa does:
  # ThreadingWSGIServer is built with bind_and_activate=False for this.
  socket.setdefaulttimeout(EPM_SOCKET_TIMEOUT)

  class _LoggingWSGIServer(ThreadingWSGIServer):
    # Log handler and file-write exceptions to the manager log, not just stderr.
    def handle_error(self, request, client_address):
      logger.exception('Error handling request from %s', client_address[0])

  httpd = make_server(
    IP, PORT, application, _LoggingWSGIServer, CaucaseWSGIRequestHandler)
  httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
  httpd.server_bind()
  httpd.server_activate()
  logger.info('Error Page Manager listening on [%s]:%s', IP, PORT)
  httpd.serve_forever()


def error_page_updater_main():
  import hashlib
  import json
  import logging
  import os
  import ssl
  import subprocess
  import sys
  import time
  import urllib.request

  with open(sys.argv[1]) as f:
    config = json.load(f)

  logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
    handlers=[
      logging.FileHandler(config['log_file']),
      logging.StreamHandler(sys.stdout),
    ],
  )
  logger = logging.getLogger('error-page-updater')

  SYNC_URL = config['sync_url']
  BASE_URL = config['base_url']
  CA_CERT = config['ca_cert_file']
  ERROR_PAGES_DIR = config['error_pages_dir']
  BUILTIN_DIR = config['builtin_dir']
  STATE_FILE = config['state_file']
  ON_UPDATE = config['on_update']
  POLL_INTERVAL = 60

  def _sha256(path):
    with open(path, 'rb') as f:
      return hashlib.sha256(f.read()).hexdigest()

  def _make_ssl_ctx():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(CA_CERT)
    return ctx

  def _get(url, ctx):
    with urllib.request.urlopen(url, context=ctx, timeout=30) as resp:
      return resp.read()

  def _load_state():
    if os.path.isfile(STATE_FILE):
      try:
        with open(STATE_FILE) as f:
          return json.load(f)
      except Exception:
        pass
    return {}

  def _save_state(state):
    with open(STATE_FILE, 'w') as f:
      json.dump(state, f)

  def _ensure_builtins():
    cluster_dir = os.path.join(ERROR_PAGES_DIR, 'cluster')
    os.makedirs(cluster_dir, exist_ok=True)
    import glob
    for src in glob.glob(os.path.join(BUILTIN_DIR, '*.html')):
      code = os.path.splitext(os.path.basename(src))[0]
      dst = os.path.join(cluster_dir, code + '.http')
      if not os.path.exists(dst):
        with open(src, encoding='utf-8') as f:
          html = f.read()
        with open(dst, 'w', encoding='utf-8') as f:
          f.write(_haproxy_format(code, html))

  def _restore_fallback_symlink(rel_path):
    # A reset drops the override from the manifest, but backend-haproxy still
    # names the path -- restore the fallback symlink instead of deleting.
    local_path = os.path.join(ERROR_PAGES_DIR, rel_path)
    code_http = rel_path.rsplit('/', 1)[-1]
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    # Swap in atomically so a concurrent haproxy reload never sees it missing.
    tmp_path = local_path + '.tmp'
    if os.path.lexists(tmp_path):
      os.unlink(tmp_path)
    os.symlink(os.path.join('..', '..', 'cluster', code_http), tmp_path)
    os.replace(tmp_path, local_path)

  def poll_once(ctx):
    try:
      manifest_data = _get(SYNC_URL, ctx)
      manifest = json.loads(manifest_data)
    except Exception as e:
      logger.warning('Could not fetch sync manifest: %s', e)
      return False

    state = _load_state()
    changed = False

    for rel_path, remote_sha in manifest.items():
      local_path = os.path.join(ERROR_PAGES_DIR, rel_path)
      # A fallback symlink counts as absent, so an override replaces it and we
      # never hash the cluster content as if it were this slave's.
      local_sha = _sha256(local_path) if (
        os.path.isfile(local_path) and not os.path.islink(local_path)) else None

      if local_sha == remote_sha and state.get(rel_path) == remote_sha:
        continue

      url = BASE_URL + '/' + rel_path
      try:
        data = _get(url, ctx)
      except Exception as e:
        logger.warning('Could not download %s: %s', url, e)
        continue

      os.makedirs(os.path.dirname(local_path), exist_ok=True)
      # Write then atomically replace (over the fallback symlink or a previous
      # file), so a concurrent haproxy reload never validates a partial file.
      tmp_path = local_path + '.tmp'
      with open(tmp_path, 'wb') as f:
        f.write(data)
      os.replace(tmp_path, local_path)
      state[rel_path] = remote_sha
      logger.info('Updated %s', rel_path)
      changed = True

    for rel_path in list(state.keys()):
      if rel_path not in manifest:
        if rel_path.startswith('shared/') and rel_path.endswith('.http'):
          _restore_fallback_symlink(rel_path)
          logger.info('Reverted %s to cluster fallback', rel_path)
        else:
          local_path = os.path.join(ERROR_PAGES_DIR, rel_path)
          if os.path.isfile(local_path):
            os.unlink(local_path)
          logger.info('Removed %s (no longer in manifest)', rel_path)
        del state[rel_path]
        changed = True

    _save_state(state)
    return changed

  _ensure_builtins()
  ctx = _make_ssl_ctx()
  logger.info('Error Page Updater started, polling %s every %ss', SYNC_URL, POLL_INTERVAL)
  while True:
    try:
      if poll_once(ctx):
        logger.info('Pages changed, triggering haproxy reload')
        subprocess.call(ON_UPDATE, shell=True)
    except Exception as e:
      logger.error('Unexpected error in poll loop: %s', e)
    time.sleep(POLL_INTERVAL)


def error_page_seed_main():
  # Buildout seed run before backend-haproxy validates: it names
  # shared/<ref>/<code>.http for every slave and won't start if one is missing,
  # so create the cluster defaults and a fallback symlink per slave.
  import glob
  import json
  import os
  import sys

  with open(sys.argv[1]) as f:
    config = json.load(f)

  error_pages_dir = config['error_pages_dir']
  builtin_dir = config['builtin_dir']
  shared_references = config['shared_references']
  shared_codes = _EPM_SHARED_CODES

  # Seeding the cluster builtins overlaps the updater's _ensure_builtins; both
  # are idempotent (only create what is missing), so running either is safe.
  cluster_dir = os.path.join(error_pages_dir, 'cluster')
  os.makedirs(cluster_dir, exist_ok=True)
  for src in glob.glob(os.path.join(builtin_dir, '*.html')):
    code = os.path.splitext(os.path.basename(src))[0]
    dst = os.path.join(cluster_dir, code + '.http')
    if not os.path.exists(dst):
      with open(src, encoding='utf-8') as f:
        html = f.read()
      with open(dst, 'w', encoding='utf-8') as f:
        f.write(_haproxy_format(code, html))

  for ref in shared_references:
    ref_dir = os.path.join(error_pages_dir, 'shared', ref)
    os.makedirs(ref_dir, exist_ok=True)
    for code in shared_codes:
      link = os.path.join(ref_dir, code + '.http')
      # Don't clobber a real override or symlink the updater may have installed.
      if not os.path.lexists(link):
        os.symlink(os.path.join('..', '..', 'cluster', code + '.http'), link)
