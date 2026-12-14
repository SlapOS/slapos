stack/dcv
=========

Domain Control Validation (DCV) gets TLS certificates for names in domains
that the operator does not host. The owner of a domain adds one CNAME for
each name. The CNAME delegates the ACME DNS-01 challenge to a zone that the
dcv nameservers serve.

``software/dcv`` uses this stack, and its ``README.rst`` describes the
deployment and the use. This file describes what a software release gets
from the stack.

Software
--------

``buildout.cfg`` builds:

* PowerDNS with the ``gsqlite3`` backend, for the nameservers;
* lego, the ACME client;
* ``[dcv-python]``: a Python interpreter, ``bin/dcv-python``, with
  dnspython, cryptography and slapos.cookbook;
* ``[dcv-script]``: ``dcv.py``, run with ``bin/dcv-python``;
* ``[dcv-promise-public]``: ``promise-public-nameserver.py``, the promise
  plugin that checks the nameservers at their public addresses;
* ``[dcv-template-root]`` and ``[dcv-template-nameserver]``: the instance
  templates.

Instances
---------

``instance-dcv.cfg.jinja2`` is the root partition. It requests one
nameserver partition for each entry of ``nameserver-dict``, with the
software type ``dcv-nameserver``. It runs the dcv node from cron, every
minute. Its context:

* ``parameter_dict``: the instance parameters, with the defaults set;
* ``shared_list_json``: JSON list of the shared instances with valid
  parameters, as ``{"reference": ..., "parameters": ...}``;
* ``reference_list_json``: JSON list of the references of all shared
  instances, valid or not, so that the dcv node publishes the errors;
* ``instance_db_path``: the database of the shared instances, which the
  ``slapos.cookbook:slapconfiguration.jsonschema.localdb`` recipe writes;
* ``ipv6``: the IPv6 of the partition;
* ``dcv_promise_public``: ``${dcv-promise-public:target}``;
* ``dcv_python``, ``dcv_script``, ``lego``, ``template_monitor``,
  ``eggs_directory``, ``develop_eggs_directory``, ``json_module``.

``instance-dcv-nameserver.cfg.jinja2`` is a nameserver partition, for the
software type ``dcv-nameserver``. Its context:

* ``parameter_dict``: the parameters that the root partition sends;
* ``ipv4``, ``ipv6``: the addresses of the partition;
* ``pdns_server``, ``pdns_schema``: from ``${powerdns:location}``;
* ``dcv_python``, ``dcv_script``, ``eggs_directory``,
  ``develop_eggs_directory``, ``json_module``.

``software/dcv/instance.cfg`` renders both templates, and is the example to
follow.
