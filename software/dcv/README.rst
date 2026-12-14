Domain Control Validation (dcv)
===============================

The dcv software release runs the nameservers of one zone, for example
``dcv.example.net``, and an ACME client that issues certificates for names
whose owners delegate their ACME DNS-01 challenge to this zone.

The software release shows the use of ``stack/dcv``, which other software
releases can use (see ``stack/dcv/README.rst``).

A domain owner keeps the DNS of the domain at any provider. The owner adds one
CNAME record per validated name. The ACME server follows the CNAME into the
``dcv`` zone, where the ACME client writes the challenge value. Only the
``dcv`` nameservers need runtime updates.

Let's Encrypt documents this delegation in
https://letsencrypt.org/docs/challenge-types/ ("you can use CNAME records or NS
records to delegate answering the challenge to other DNS zones").

.. contents::

How it works
------------

The instance tree has two kinds of partitions:

* The **root partition** (software type ``dcv``):

  * requests one nameserver partition per entry of ``nameserver-dict``;
  * generates the TSIG key and sends it to every nameserver;
  * receives the validated names as shared instances, and gives the list to
    every nameserver;
  * runs the dcv node from cron, every minute (see `Processing of a
    validated name`_). The dcv node runs the ACME client
    `lego <https://go-acme.github.io/lego/>`_ and publishes the result to
    the shared instance of each validated name;
  * keeps the ACME account and the certificates in ``srv/lego/<ACME server>``.

* Each **nameserver partition** (software type ``dcv-nameserver``):

  * runs PowerDNS with the ``gsqlite3`` backend;
  * serves the zone apex (SOA and NS records) and the static TXT values;
  * accepts dynamic updates (RFC 2136) only from the IPv6 of the root
    partition, and only when signed with the TSIG key.

The nameservers are independent. No nameserver is primary. When lego asks for
a challenge value, the root partition writes the value to every nameserver. An
order starts only when all nameservers have the value, because the ACME server
asks the nameservers from several network locations.

For a validated name ``www.example.com``:

.. code::

  ; at the owner's DNS provider, one time
  _acme-challenge.www.example.com.  CNAME  www.example.com.dcv.example.net.

  ; on every dcv nameserver, written at each order and removed after it
  www.example.com.dcv.example.net.  60  TXT  "<challenge value>"

The CNAME target is always ``<name>.<zone>``.

One certificate covers the name and its wildcard, for example
``www.example.com`` and ``*.www.example.com``. The ACME server validates both
at ``_acme-challenge.www.example.com``, one name after the other. The
nameservers serve the challenge value of one name at a time at the CNAME
target. Between the two names, the dcv node waits for the TTL of the records,
60 seconds, so that no resolver keeps the first value.

Security
~~~~~~~~

The CNAME target is predictable. A CNAME authorizes any certificate that the
root partition orders for the name. The software release does not check
ownership.

**The software release is not ready for a shared environment** (see `TODO`_).
The operator requests the root instance and requests every validated name.
Do not let other users request shared instances on the root instance.

Before the operator adds a name, the operator makes sure that the owner of
the domain asks for it. The operator uses a method that the operator trusts:
for example, the domain is one of the operator's domains, or a domain of the
operator's company.

The root partition holds the TSIG key, the ACME account key and all
certificates. Anybody with access to the root partition can get certificates
for all delegated names.

An owner can limit issuance to the ACME account of this instance with a CAA
record with ``accounturi`` (RFC 8657, https://letsencrypt.org/docs/caa/).

Deployment
----------

1. Choose the zone, for example ``dcv.example.net``, and one public host name
   per nameserver, for example ``ns1.example.net`` and ``ns2.example.net``. Put
   the nameserver host names outside the zone.

2. Choose one computer per nameserver. Each computer needs a public IPv4, a
   public IPv6, or both, with port 53 free, reachable from everywhere: the
   ACME server validates from several countries. A nameserver with only an
   IPv6 is not reachable by resolvers without IPv6. Give an IPv4 to at least
   one nameserver when possible, and test on staging first.

3. Request the root instance. The software release uses the JSON-in-XML
   serialisation:

   .. code:: json

     {
       "zone": "dcv.example.net",
       "nameserver-dict": {
         "ns1.example.net": {"computer-guid": "COMP-1", "ipv4": "192.0.2.1",
                             "ipv6": "2001:db8:1::53"},
         "ns2.example.net": {"computer-guid": "COMP-2", "ipv6": "2001:db8:2::53"}
       }
     }

   With ``slapos request``::

     slapos request dcv <software-release-url> --type dcv \
       --parameters '{"_": "{\"zone\": \"dcv.example.net\", ...}"}'

4. Forward port 53 to each nameserver. The root instance publishes, for each
   nameserver, ``<host>-ipv4`` and ``<host>-ipv6`` (the partition addresses)
   and ``<host>-port``. On the computer of the nameserver, as root, for UDP
   and TCP, for the public IPv4::

     iptables -t nat -A PREROUTING -d <public IPv4> -p udp --dport 53 \
       -j DNAT --to-destination <host>-ipv4:<host>-port
     iptables -t nat -A PREROUTING -d <public IPv4> -p tcp --dport 53 \
       -j DNAT --to-destination <host>-ipv4:<host>-port

   and for the public IPv6::

     ip6tables -t nat -A PREROUTING -d <public IPv6> -p udp --dport 53 \
       -j DNAT --to-destination [<host>-ipv6]:<host>-port
     ip6tables -t nat -A PREROUTING -d <public IPv6> -p tcp --dport 53 \
       -j DNAT --to-destination [<host>-ipv6]:<host>-port

   The partition IPv6 can be the public IPv6 itself, when it is routable.
   Make the rules persistent with the tool of the computer's distribution.

5. Delegate the zone in its parent zone (``example.net`` in this example), at
   the DNS provider of the parent zone. The root instance publishes the
   records to add in ``parent-record``: the NS records, and an A and an AAAA
   record per public IPv4 and IPv6::

     dcv.example.net. NS ns1.example.net.
     dcv.example.net. NS ns2.example.net.
     ns1.example.net. A 192.0.2.1
     ns1.example.net. AAAA 2001:db8:1::53
     ns2.example.net. AAAA 2001:db8:2::53

6. Check the delegation from outside::

     dig +short NS dcv.example.net
     dig +short SOA dcv.example.net @ns1.example.net
     dig +short SOA dcv.example.net @ns2.example.net

Parameters
----------

Root instance:

``zone`` (required)
  Zone served by the nameservers.

``nameserver-dict`` (required)
  Nameservers by public host name. Each entry accepts:

  * ``computer-guid``: computer of the nameserver; default: the computer of
    the root instance;
  * ``ipv4``: public IPv4 of the nameserver, published as its A record;
  * ``ipv6``: public IPv6 of the nameserver, published as its AAAA record;
  * ``port``: port of the nameserver on its partition addresses, default
    ``5353``;
  * ``state``: ``started`` (default) or ``stopped``.

  The key is the name of the nameserver instance. If you remove or rename a
  key, the root partition does not destroy the old nameserver instance (see
  `TODO`_). Remove the nameserver from the parent zone, with the new
  ``parent-record``.

``soa-email``
  Contact in the SOA record, default ``hostmaster@<zone>``.

``acme-directory-url``
  ACME server. The default is Let's Encrypt staging,
  ``https://acme-staging-v02.api.letsencrypt.org/directory``. Staging
  certificates are not trusted by browsers. For production, use
  ``https://acme-v02.api.letsencrypt.org/directory``.

``acme-email``
  E-mail of the ACME account, optional.

``acme-renew-days``
  Renew a certificate that expires in less than this amount of days, default
  ``30``. lego also renews earlier when the ACME server asks for it with ACME
  Renewal Information (ARI).

``acme-propagation-wait`` (expert)
  Seconds to wait between writing a challenge value and asking the ACME
  server to validate it, default ``10``.

``acme-ca-certificate`` (expert)
  PEM certificate of the ACME server, for a test ACME server only.

``cname-resolver`` (expert)
  Resolver that checks the CNAME of the owner, as ``IP``, ``IPv4:port`` or
  ``[IPv6]:port``. The default is the system resolver.

Validated name (shared instance):

``name`` (required)
  Host name, like ``www.example.com``. One certificate is issued per shared
  instance, for the name and its wildcard, like ``*.www.example.com``.

``txt`` (expert)
  List of static TXT values. The nameservers serve them at the CNAME target,
  and no certificate is issued for the name. Use it to check a delegation
  without the ACME server.

A validated name publishes:

``challenge-name``
  The name in the owner's zone, ``_acme-challenge.<name>``.

``cname-target``
  The CNAME target, ``<name>.<zone>``.

``cname-record``
  The record that the owner adds, with fully qualified names, for example
  ``_acme-challenge.www.example.com. CNAME www.example.com.dcv.example.net.``.

``cname-status``
  The state of the CNAME of the owner at the last check: ``ok``,
  ``missing``, ``wrong`` (a CNAME to another target), or ``unknown`` when
  the name cannot be resolved.

``#error``
  Only when the name has a problem: the reason, for example
  ``no CNAME at _acme-challenge.www.example.com``, or the error of the ACME
  server when an order or a renewal fails. The problem stays on the shared
  instance, and the root partition stays without error, as the owner of the
  domain fixes most problems.

Adding a validated name
-----------------------

1. Make sure that the owner of the domain asks for the name (see
   `Security`_).

2. Request a shared instance on the root instance::

     slapos request www.example.com <software-release-url> --type dcv \
       --slave --parameters '{"_": "{\"name\": \"www.example.com\"}"}'

3. Give ``cname-record`` to the owner. The owner sets up
   the DNS as described in `Example: the domain owner`_.

4. After the owner adds the CNAME, check it::

     dig +short CNAME _acme-challenge.www.example.com

5. The dcv node orders the certificate in the minute after the owner adds
   the CNAME. Until then, ``#error`` of the shared instance tells what is
   missing.

Processing of a validated name
------------------------------

Cron runs ``bin/dcv-node`` of the root partition every minute. The dcv node
publishes the connection parameters of each shared instance itself, so a
problem and its fix reach the shared instance without a processing of the
root partition. To run the dcv node by hand, after the run in progress, use
``bin/dcv-node --wait``.

For each validated name, the dcv node:

1. checks that ``_acme-challenge.<name>`` is a CNAME to the CNAME
   target. If the CNAME is missing or wrong, the dcv node publishes the
   problem and does not contact the ACME server;
2. orders a certificate when no certificate exists, or when the certificate
   does not cover the wildcard of the name;
3. renews the certificate when it expires in less than ``acme-renew-days``.
   Once per day, lego also asks the ACME server if a renewal is due (ACME
   Renewal Information, ARI);
4. publishes the result to the shared instance.

A name with a problem is checked again at each run. Other names have their
CNAME checked again every hour. After a failed order or renewal, the dcv node
waits 1 hour before the next try, then 2, 4, 8 and at most 24 hours. Until
then, it publishes the error of the last try.

The dcv node contacts the ACME server only for these orders and renewals.
Let's Encrypt limits failed validations, and pauses an account for a name
after many failed validations in sequence
(https://letsencrypt.org/docs/rate-limits/). The CNAME check and the delay
after a failure prevent these failures.

Removing a validated name
-------------------------

Destroy the shared instance of the name. After the next processing of the root
partition, the dcv node does not order or renew the certificate of the name
any more.

The software release does not remove more:

* The certificate files stay in the root partition. Delete them by hand if
  necessary.
* The certificate stays valid until it expires. To stop its use before, revoke
  it with lego in the root partition.
* The CNAME of the owner stays. It points to a name without records, and it
  does not authorize a certificate until the operator adds the name again. Ask
  the owner to delete it.

Example: the domain owner
-------------------------

The owner of ``example.com`` wants certificates for ``www.example.com`` and
for every name under ``shop.example.com``. The operator requests two validated
names, ``www.example.com`` and ``shop.example.com``. The certificate of
``shop.example.com`` also covers ``*.shop.example.com``. The owner adds two
records at the DNS provider of ``example.com``::

  _acme-challenge.www.example.com.   CNAME  www.example.com.dcv.example.net.
  _acme-challenge.shop.example.com.  CNAME  shop.example.com.dcv.example.net.

Rules for the owner:

* Add one CNAME per validated name.
* Remove any other record at the ``_acme-challenge`` name first, like the
  TXT records left by an earlier validation. A CNAME cannot exist next to
  another record: most DNS providers refuse to add it, and others serve
  both, so that the ACME server can find the old TXT records instead of
  following the CNAME.
* Keep the CNAME. Every renewal validates the name again. To stop the
  issuance, delete the CNAME.
* The records that send the traffic of ``www.example.com`` to its servers are
  separate. The CNAME does not change them.

Checking a delegation without the ACME server
---------------------------------------------

Request a validated name with a static value::

  {"name": "check.example.com", "txt": ["dcv-test"]}

The owner adds ``_acme-challenge.check.example.com CNAME
check.example.com.dcv.example.net.``. Then, from outside::

  dig +short TXT _acme-challenge.check.example.com

returns ``"dcv-test"`` when the delegation, the CNAME and the nameservers
work. Remove the ``txt`` parameter to issue a certificate for the name.

Certificates
------------

lego stores the files in ``srv/lego/<ACME server>/certificates`` of the root
partition, for example
``srv/lego/acme-v02.api.letsencrypt.org/certificates``:

* ``<name>.crt``: certificate and chain;
* ``<name>.key``: private key;
* ``<name>.issuer.crt``: issuer certificate;
* ``<name>.json``: metadata.

The software release does not deliver the certificates. The certificates
exist only in the root partition, which limits the use of the software
release (see `TODO`_). Copy them from the root partition, for example with
SSH access to its computer.

Switch from staging to production by changing ``acme-directory-url``. Each
ACME server has its own directory, with its own account and certificates. The
next run of the dcv node issues production certificates for all names.

Monitoring
----------

* The promise ``dcv-nameservers`` of the root partition checks that every
  nameserver serves the zone and the static TXT values.
* The promise ``dcv-public-nameservers`` of the root partition does the same
  check at the ``ipv4`` and ``ipv6`` of each nameserver, on port 53, where
  the ACME servers ask. It fails when the port 53 forwarding is missing.
  It runs every 5 minutes, and its failure does not make the root
  partition processed again. ``bin/dcv-check-public`` of the root partition
  runs it by hand.
* The promise ``check-dcv-node-cron`` of the root partition fails when a run
  of the dcv node fails. A problem of a name does not fail it: see ``#error``
  of the shared instance.
* ``var/log/dcv-node.log`` of the root partition holds the log of the dcv
  node, with the output of lego.
* ``var/dcv-state.json`` of the root partition holds the time of the last
  checks, and the last failure of each name.
* ``bin/dcv-check`` of the root partition runs the promise check by hand.

Troubleshooting
---------------

The ACME server reports a wrong or missing TXT record
  Check the CNAME and the value on each nameserver::

    dig +short CNAME _acme-challenge.www.example.com
    dig TXT www.example.com.dcv.example.net @ns1.example.net
    dig TXT www.example.com.dcv.example.net @ns2.example.net

  A nameserver that is unreachable from the public Internet fails the
  validation of the network locations that ask it. Check the port 53
  forwarding.

  A TXT record left at ``_acme-challenge.www.example.com`` next to the CNAME
  can be served instead of the value. Check that the DNS provider of the owner
  serves no TXT record there::

    dig TXT _acme-challenge.www.example.com @<nameserver of example.com>

  The answer holds only the CNAME. The owner removes any TXT record.

``var/log/dcv-node.log`` reports a failed update
  ``bin/dcv-update`` sends the value to every nameserver over IPv6 and
  prints the result per nameserver. A ``REFUSED`` result means that the
  nameserver does not accept the IPv6 of the root partition, or the TSIG key.
  Process the nameserver partition again to resynchronise it.

Rate limits
  Let's Encrypt limits orders and failed validations per account,
  https://letsencrypt.org/docs/rate-limits/. Test on staging first.

TODO
----

* Check the ownership of a domain before the first order, so that users
  other than the operator can request validated names.
* Delete the certificate files of a removed validated name.
* Destroy the nameserver instance of a key removed from ``nameserver-dict``.
* Use ``stack/dcv`` in rapid-cdn, so that rapid-cdn automates the full
  process: it requests the validated names, does the ownership check with its
  domain validation, and gets the certificates.
