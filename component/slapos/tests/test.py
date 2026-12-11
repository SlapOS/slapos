##############################################################################
#
# Copyright (c) 2021 Nexedi SA and Contributors. All Rights Reserved.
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

import configparser
import os
import shutil
import subprocess
import sys

from slapos.testing.testcase import makeModuleSetUpAndTestCaseClass
from slapos.grid import utils

obs_cfg = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'obs.cfg'))

# TODO: can we do this not at import time ? probably using load_test ( https://docs.python.org/3/library/unittest.html#load-tests-protocol )
test_root_dir = os.path.join(os.environ['SLAPOS_TEST_WORKING_DIR'], 'obs')
target_directory = '/opt/slapos'
build_root_directory = os.path.join(test_root_dir, 'build_root_directory')
build_directory = build_root_directory + target_directory
bin_directory = os.path.join(build_directory, 'bin')
buildout_bin = os.path.join(bin_directory, 'buildout')
download_cache = os.path.join(build_directory, 'download_cache')
extends_cache = os.path.join(build_directory, 'extends_cache')
profile_cfg = os.path.join(build_directory, 'buildout.cfg')

for d in build_directory, download_cache, extends_cache, bin_directory:
  os.makedirs(d, exist_ok=True)

with open(profile_cfg, 'w') as f:
  f.write(f'''\
[buildout]
rootdir = {target_directory}
destdir = {build_root_directory}
builddir = {build_directory}
extends = {obs_cfg}
download-cache = {download_cache}
extends-cache = {extends_cache}

[py]
eggs +=
    slapos.core[test]
''')

_, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(
    profile_cfg,
    shared_part_list=[],
    # profile_cfg is generated here, outside the served checkout, so it cannot
    # be built from an URL like the other Software Releases.
    serve_software_release_from_url=False)

def setUpModule():
  utils.launchBuildout(
    path=build_directory,
    # rebootstrap doesn't like a buildout not at the expected location
    buildout_binary=shutil.copy(os.path.join(os.path.dirname(sys.executable), 'buildout'), buildout_bin),
    logger=SlapOSInstanceTestCase.logger,
    debug=SlapOSInstanceTestCase._debug,
  )

class TestSlapOSNodeBuild(SlapOSInstanceTestCase):
  request_instance = False

  def test(self):
    slapos_executable = os.path.join(build_directory, 'bin', 'slapos')
    self.assertTrue(os.access(slapos_executable, os.X_OK))
    self.assertIn('Python 3.11', subprocess.check_output(
      [slapos_executable, '--version'],
      universal_newlines = True
    ))

    firewall_executable = os.path.join(build_directory, 'parts', 'firewalld', 'bin', 'firewall-cmd')
    self.assertTrue(os.access(firewall_executable, os.X_OK))
    with self.assertRaises(subprocess.CalledProcessError) as ctx:
      subprocess.check_output(
        [firewall_executable, '--version'],
        stderr = subprocess.STDOUT,
        universal_newlines = True
      )
    self.assertIn(
      'Failed to connect to socket /opt/slapos/parts/dbus/var/run/dbus/system_bus_socket',
      ctx.exception.stdout)

  def test_run_test_suite(self):
    py = os.path.join(build_directory, 'bin', 'py')
    tests_path = subprocess.check_output(
      [
        py, '-c',
        "import slapos.tests;"
        "test_path, = slapos.tests.__path__;"
        "print(test_path)"
      ],
      text=True
    ).strip()
    cfg = configparser.ConfigParser()
    cfg.read([os.path.join(build_directory, 'environment.cfg')])
    path = cfg.get('environment', 'PATH')
    path = path.replace('$PATH', os.environ['PATH'])

    result = subprocess.run(
      [
        py, '-m', 'unittest',
       'discover', '-v',
       '--start', tests_path,
       '--top-level-directory', os.path.join(tests_path, '..', '..'),
      ],
      env=dict(
        os.environ,
        PATH=path,
        SLAPOS_TEST_EGGS_DIRECTORY=os.path.join(build_directory, 'eggs'),
        SLAPOS_TEST_DEVELOP_EGGS_DIRECTORY=os.path.join(build_directory, 'develop-eggs'),
        SLAPOS_TEST_IPV4=self._ipv4_address,
        SLAPOS_TEST_IPV6=self.slap._getPartitionIpv6(0)[0],
        # setting SLAPOS_CONFIGURATION is for when running tests in theia
        SLAPOS_CONFIGURATION='/etc/opt/slapos/slapos.cfg',
        SLAPOS_CLIENT_CONFIGURATION='/etc/opt/slapos/slapos.cfg',
      ),
      capture_output=True,
      text=True,
    )
    self.logger.info("test output: %s", result.stdout)
    self.logger.info("test error: %s", result.stderr)
    self.assertEqual(result.returncode, 0)
