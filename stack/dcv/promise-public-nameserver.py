import subprocess

from zope.interface import implementer
from slapos.grid.promise import interface
from slapos.grid.promise.generic import GenericPromise


@implementer(interface.IPromise)
class RunPromise(GenericPromise):
  """Checks the nameservers at their public addresses, port 53"""

  def __init__(self, config):
    super(RunPromise, self).__init__(config)
    self.setPeriodicity(float(self.getConfig('frequency', 5)))
    # the port 53 forwarding is set up outside of the instance: processing
    # the partition again does not fix it
    self.setTestLess()

  def sense(self):
    process = subprocess.Popen(
      [self.getConfig('command')],
      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
      universal_newlines=True)
    output = process.communicate()[0].strip()
    if process.returncode:
      self.logger.error(output)
    else:
      self.logger.info(output)
