import asyncio, hashlib, hmac, json, os, stat, string, subprocess, sys, tempfile, textwrap, websockets
import xbuildout
import zc.buildout.buildout
from slapos.recipe.librecipe import GenericBaseRecipe, generateHashFromFiles

async def websocket_connect(websocket, password):
    data = json.loads(await websocket.recv())
    res = hmac.new(
      '{}:{}:{}'.format(data['type'], password, data['name']).encode(),
      msg=data['challenge'].encode(),
      digestmod=hashlib.sha256
    ).hexdigest()
    await websocket.send(f'{{"message":"authenticate", "res": "{res}"}}')
    rsp = await websocket.recv()

async def websocket_check(uri, password):
    for i in range(3):
        try:
            async with websockets.connect(uri, origin='simpleran-sr', open_timeout=1) as websocket:
                await websocket_connect(websocket, password)
        except (ConnectionRefusedError,
                websockets.exceptions.ConnectionClosedError,
                websockets.exceptions.InvalidMessage,
                TimeoutError) as e:
            continue
        return True
    return False

async def websocket_quit(uri, password, ignore_error=False):
    try:
        async with websockets.connect(uri, origin='simpleran-sr', open_timeout=1) as websocket:
            await websocket_connect(websocket, password)
            await websocket.send(f'{{"message":"quit"}}')
    except (ConnectionRefusedError,
            websockets.exceptions.ConnectionClosedError,
            websockets.exceptions.InvalidMessage,
            TimeoutError) as e:
        if not ignore_error:
            raise e

def fsync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def atomic_write(path, data, mode=None, tmp_dir=None):
    # Write data to a temporary file, sync it, then rename it over path, so
    # that a power cut leaves either the old or the new content of path.
    # tmp_dir must be on the same filesystem as path.
    if isinstance(data, str):
        data = data.encode()
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=tmp_dir or directory,
      prefix='.' + os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    fsync_dir(directory)

def atomic_copy(src, dst, tmp_dir=None):
    with open(src, 'rb') as f:
        data = f.read()
    atomic_write(dst, data, mode=stat.S_IMODE(os.stat(src).st_mode), tmp_dir=tmp_dir)

def hash_file_list(file_list):
    h = hashlib.sha256()
    for path in file_list:
        with open(path, 'rb') as f:
            h.update(f.read())
    return h.hexdigest()

def parse_amarisoft_stderr(stderr):
    # Filter out non ascii characters
    amarisoft_error = ''.join(filter(lambda x: x in set(string.printable), stderr))
    if 'no license found' in amarisoft_error:
        amarisoft_error = 'License error: no license found\n' + amarisoft_error.split('\n')[-2]
    # NW200 error
    if 'License error' in amarisoft_error:
        amarisoft_error = ' '.join(amarisoft_error.split('\n')[:2])
    return amarisoft_error

def remove_enb_gnb_publish(publish):
    to_remove = []
    for k in publish:
        for s in ['ID', 'NODEB', 'RADIO', 'POWER', 'CELL', 'TEST-MODE']:
            if k.startswith(s):
                to_remove.append(k)
    for k in to_remove:
        del publish[k]

publish = {}
for key in options:
    if key.startswith('publish-'):
        key, value = key.split('publish-')[1], options[key]
        publish[key] = value

dry_config_file_list  = options['dry-config-file-list'].split('\n')
amarisoft_service = options['amarisoft-service']
service_name = options['service-name']
amarisoft_binary = os.path.join(options['amarisoft-directory'], amarisoft_service)

if not os.path.isfile(amarisoft_binary):
    options['error'] = 'Amarisoft binaries are missing'
    publish['0-ERROR.amarisoft'] = 'Amarisoft binaries are missing'

os.environ['AMARISOFT_PATH'] = options['amarisoft-license-dir']

# If an error occured during parameter parsing
if options.get('error'):
    if amarisoft_service == 'lteenb':
        remove_enb_gnb_publish(publish)
        if asyncio.run(websocket_check(options['ws-url'], options['ws-password'])):
            publish['0-INFO.state'] = f'{service_name} is currently running with the previous configuration.'\
              f' The new configuration was not applied after error occured during parameter parsing,'\
              f' please check the error and fix the parameters.'
        else:
            publish['0-INFO.state'] = f'{service_name} is not currently running.'\
              f' An error occured during parameter parsing with the current configuration,'\
              f' please check the error and fix the parameters.'
elif options.get('disabled') == 'true':
    # supervisord stops a service that is not in the service directory
    for path in os.listdir(options['service-directory']):
        if path.startswith(f'{amarisoft_service}-service-'):
            os.remove(os.path.join(options['service-directory'], path))
    fsync_dir(options['service-directory'])
    if amarisoft_service == 'lteenb':
        remove_enb_gnb_publish(publish)
    publish['0-INFO.state'] = f'{service_name} is disabled by the parameters'
else:
    # Check if the generated configuration files have changed
    new_hash = hash_file_list(dry_config_file_list)
    new_service = f'{amarisoft_service}-service-{new_hash}'
    try:
        with open(options['hash-output-file'], 'r') as f:
            previous_hash = f.read()
    except FileNotFoundError:
        previous_hash = ''

    # Check if installed service is different from one generated by buildout
    print("Checking if need update")
    update_service_needed = True
    for path in os.listdir(options['bin-directory']):
        if path.startswith(f'{amarisoft_service}-service-'):
            print(f"buildout service path = {repr(path)}")
            buildout_service = os.path.join(options['bin-directory'], path)
            break
    for path in os.listdir(options['service-directory']):
        if path.startswith(f'{amarisoft_service}-service-'):
            print(f"{amarisoft_service} service path = {repr(path)}")
            if hash_file_list([os.path.join(options['service-directory'], path)]) == \
              hash_file_list([buildout_service]):
                print(f"no update nedeed")
                update_service_needed = False
                break

    # Check if any configuration file in running-config-directory is missing
    file_missing = False
    for path in dry_config_file_list:
        filename = os.path.basename(path)
        if not os.path.exists(os.path.join(options['running-config-directory'], filename)):
            file_missing = True

    # List current installed services
    service_list = []
    for path in os.listdir(options['service-directory']):
        if path.startswith(f'{amarisoft_service}-service-'):
            service_list.append(path)

    # Dry run amarisoft to check for any errors
    # Always dry run amarisoft even if configuration hasn't changed in case licenses are invalid
    proc = subprocess.run([amarisoft_binary, '-d', options['amarisoft-config-file']], timeout=1,
      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, check=False)

    # All services run the same amarisoft binary and bind the same ports,
    # so the service directory must contain new_service only
    stale_service = service_list != [new_service]

    if proc.returncode or file_missing or new_hash != previous_hash or stale_service or \
      update_service_needed:

        if proc.returncode:
            print(f'{amarisoft_service} dry run failed')
            publish['0-ERROR.amarisoft'] = parse_amarisoft_stderr(proc.stderr)
            if amarisoft_service == 'lteenb':
                remove_enb_gnb_publish(publish)
            if asyncio.run(websocket_check(options['ws-url'], options['ws-password'])):
                publish['0-INFO.state'] = f'{service_name} is currently running with the previous configuration.'\
                  f' The new configuration was not applied after Amarisoft {amarisoft_service} dry run failed,'\
                  f' please check the error and fix the parameters.'
            else:
                publish['0-INFO.state'] = f'{service_name} is not currently running.'\
                  f' Amarisoft {amarisoft_service} dry run failed with the current configuration,'\
                  f' please check the error and fix the parameters.'
        else:
            # Write working config files to etc
            for path in dry_config_file_list:
                filename = os.path.basename(path)
                atomic_copy(path, os.path.join(options['running-config-directory'], filename))
            # Remove previous installed services
            for path in os.listdir(options['service-directory']):
                if path.startswith(f'{amarisoft_service}-service-'):
                    os.remove(os.path.join(options['service-directory'], path))
            fsync_dir(options['service-directory'])
            # Install new service. The temporary file is created in bin-directory
            # so that a file left by a power cut is never started as a service.
            for path in os.listdir(options['bin-directory']):
                if path.startswith(f'{amarisoft_service}-service-'):
                    atomic_copy(os.path.join(options['bin-directory'], path), os.path.join(
                      options['service-directory'], new_service), tmp_dir=options['bin-directory'])

            # Restart amarisoft service
            if new_hash != previous_hash or stale_service or update_service_needed:
                if new_hash != previous_hash:
                    reason = f'{new_hash} != {previous_hash}'
                elif new_service not in service_list:
                    reason = f'{new_service} is missing'
                elif stale_service:
                    reason = f'stale services in {service_list}'
                elif update_service_needed:
                    reason = f'service needs updating'
                print(f'{reason}, restarting {amarisoft_service}')

                # Kill previous amarisoft service
                asyncio.run(websocket_quit(options['ws-url'], options['ws-password'], ignore_error=True))

                atomic_write(options['hash-output-file'], new_hash)
            publish['0-INFO.state'] = f'{service_name} is currently starting or already running'
    else:
        if asyncio.run(websocket_check(options['ws-url'], options['ws-password'])):
            publish['0-INFO.state'] = f'{service_name} is currently running with the current configuration'
        else:
            publish['0-INFO.state'] = f'{service_name} is not currently running, please check the monitor app in order to debug'

if amarisoft_service != "lteims":
    PUBLISH_BUILDOUT= textwrap.dedent("""\
    [buildout]
    parts=
      publish-connection-information
    
    [publish-connection-information]
    recipe = slapos.cookbook:publish.serialised
    """)
    for key in publish:
        value = str(publish[key])
        if key == 'TEST-MODE.view-parameters':
            # the cell references in the JSON can contain buildout syntax
            value = zc.buildout.buildout.dumps(value)
        PUBLISH_BUILDOUT += f"{key} = {value}\n"
else:
    PUBLISH_BUILDOUT= textwrap.dedent("""\
    [buildout]
    parts=
    """)

atomic_write(options['template-publish'], PUBLISH_BUILDOUT)
