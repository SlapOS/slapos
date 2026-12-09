import json
import os
import pathlib
import paho.mqtt.client as mqtt
import paho.mqtt.publish as publish
from slapos.testing.testcase import makeModuleSetUpAndTestCaseClass

setUpModule, SlapOSInstanceTestCase = makeModuleSetUpAndTestCaseClass(
  pathlib.Path(__file__).parent.parent / "software.cfg")


class MosquittoTestMixin:

  def _test(self, host, port, username=None, password=None):
    auth = None
    if username is not None:
      auth = {"username": username, "password": password}

    topic = "test"
    payload = "Hello, World!"

    client = mqtt.Client()
    client.enable_logger(self.logger)

    def on_connect(client, userdata, flags, rc):
      client.subscribe(topic)

    client.on_connect = on_connect

    def on_subscribe(client, userdata, mid, granted_qos, properties=None):
      # once our client is subscribed, publish from another connection
      publish.single(
        topic=topic,
        payload=payload,
        hostname=host,
        port=port,
        auth=auth,
      )

    client.on_subscribe = on_subscribe

    def on_message(client, userdata, msg):
      self.topic = msg.topic
      self.payload = str(msg.payload.decode())

    client.on_message = on_message

    if username is not None:
      client.username_pw_set(username=username, password=password)
    client.connect(host, port)

    self.topic = None  # will be set by on_message
    max_retries = 100  # give up after this number of iterations
    for _ in range(max_retries):
      client.loop()
      if self.topic is not None:
        break

    self.assertEqual(self.topic, topic)
    self.assertEqual(self.payload, payload)


class TestMosquitto(MosquittoTestMixin, SlapOSInstanceTestCase):
  """
  Test if mosquitto service can publish and subscribe
  to specific topics with custom authentication ...
  """

  def _testConnectionParameter(self, host_key):
    connection_parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"])
    self._test(
      connection_parameter_dict[host_key],
      int(connection_parameter_dict["port"]),
      connection_parameter_dict["username"],
      connection_parameter_dict["password"],
    )

  def test_ipv4(self):
    self._testConnectionParameter("ipv4")

  def test_ipv6(self):
    self._testConnectionParameter("ipv6")


class TestMosquittoExpert(MosquittoTestMixin, SlapOSInstanceTestCase):
  """
  Test the expert software type: the configuration given in conf-text
  is the full mosquitto configuration.
  """

  port = 1884

  @classmethod
  def getInstanceSoftwareType(cls):
    return "expert"

  @classmethod
  def getConfText(cls):
    return "listener %s %s\nallow_anonymous true\n" % (cls.port, cls._ipv4_address)

  @classmethod
  def getInstanceParameterDict(cls):
    return {"_": json.dumps({"conf-text": cls.getConfText()})}

  def test_configuration(self):
    config_path = os.path.join(
      self.computer_partition_root_path,
      "etc",
      "mosquitto-config-file.cfg",
    )
    with open(config_path) as f:
      self.assertEqual(f.read(), self.getConfText())

  def test_publish_subscribe(self):
    self._test(self._ipv4_address, self.port)

  def test_connection_parameter(self):
    connection_parameter_dict = json.loads(
      self.computer_partition.getConnectionParameterDict()["_"])
    self.assertEqual(connection_parameter_dict, {
      "info": "This instance is completely custom and SlapOS doesn't know"
              " anything about it hence you see no parameters."
              " This service is not monitored.",
    })
