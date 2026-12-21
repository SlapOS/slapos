===================
rapid-cdn Changelog
===================

A functional changelog for CDN operators (**[operator]**) and users
(**[user]**). Each entry targets a single audience; a change that
affects both is written as a separate **[operator]** entry and
**[user]** entry.

Releases
========

.. contents::
   :local:
   :depth: 1
   :backlinks: none

Unreleased
--------------------

Changes on ``master`` since 1.0.531 (`compare <https://lab.nexedi.com/nexedi/slapos/-/compare/1.0.531...master>`__).

The master partition waits for kedifa without reporting an error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The promises ``slave-key-download-url-ready-promise``,
``master-key-upload-url-ready-promise``,
``master-key-generate-auth-url-ready-promise`` and
``master-key-download-url-ready-promise`` of the master partition, and their
anomaly promises, are removed. They failed until the kedifa partition
published a real key URL, after a slave was added or on a new cluster, and
the error opened a ticket for a state which heals itself. The SlapOS Master
processes the master partition again each time kedifa publishes new
connection parameters, so the URLs reach the frontends without a failing
promise. A key URL which stays not ready is still reported by the
``promise-key-download-url-ready`` promise of the frontend partitions.
(`!2348 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2348>`__)

A new slave gets its key URLs one kedifa run earlier
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The kedifa partition reserves the key id of a new slave and publishes the key
URLs of the slave in the same run. Before, the first run published
``NotReadyYet`` and only the next run published the real URLs. The
``promise-kedifa-auth-ready`` promise of the kedifa partition now fails for one
kedifa run less after a slave is added.

A promise reports a failing DNS resolver of the frontend node
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The promise ``backend-haproxy-resolver.py`` fails when most DNS queries of
backend-haproxy to a nameserver of ``/etc/resolv.conf`` got no answer or an
error in the last 5 minutes, or when the node has no nameserver. An answer
without a record of the queried type, as for a name with only an IPv6
address, is an answer and not an error. The message names the nameserver and
the kinds of failures, so that backends failing because the resolver of the
node fails are not taken for a problem of the backends or of haproxy. When
backend-haproxy resolves more than 500 backend hostnames, the message also
says that its own queries can overload the resolver.
(`!2337 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2337>`__)

backend-haproxy keeps backend addresses across reloads and restarts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

backend-haproxy saves the resolved backend addresses to
``var/run/backend-haproxy.state`` before each reload and every 5 minutes, and
loads them when it starts. After a reload or a restart, backends given by
hostname are served at once, also when the resolver does not answer.
(`!2337 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2337>`__)

Backend hostnames no longer delay the start of backend-haproxy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

backend-haproxy used to resolve every backend hostname with a blocking lookup,
one after another, before opening its ports, on each start, configuration check
and reload. A slow or unreachable resolver kept the ports closed for the number
of hostname backends times the resolver round trip, and a name that failed to
resolve stayed disabled until the next restart. Backend hostnames are now
resolved only by DNS, by haproxy in the background, with the nameservers of
``/etc/resolv.conf``, and re-resolved every 60 s; on a resolver error the last
known address is kept for 1 h. The ports open at once whatever the state of the
resolver. A frontend node supports up to 500 distinct backend hostnames: above
that count, the queries sent together at each start, reload and re-resolution
can overload the resolver of the node. Above 600 names the re-resolution
interval grows to one tenth of a second per name, so that the average query
rate stays below about 30 per second.
(`!2337 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2337>`__)

Backend hostnames are resolved by DNS only and prefer IPv4
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

A backend given by hostname in ``url``, ``https-url``, the health check failover
URLs or a ``netloc-list`` now follows changes of its DNS records within about a
minute, without waiting for a restart of the frontend. A frontend node supports
up to 500 distinct backend hostnames; above 600, a backend follows the changes
of its DNS records more slowly. When the name has both an IPv4 and an IPv6
address, the IPv4 address is used. The name is resolved by DNS only: a name
known only to the frontend node, like ``localhost``, or a short name completed
by its search domains, does not resolve anymore. Use the IP
address of such a backend instead.
(`!2337 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2337>`__)

Free disk space is no longer checked per partition
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The ``check-free-disk-space.py`` promise is gone from every partition. Free
disk space is a node-level concern: on a full node the promise used to fail in
every partition at once, flooding operators with tickets for instance trees
that were not at fault. The promise moved to the node monitoring instance
(``software/monitor``, ``default`` software type), where it keeps failing below
5% of the disk size. Make sure each node running frontends has a monitoring
instance.
(`!2167 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2167>`__)

Failed key reservations are retried
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The kedifa partition stores the key id of a slave or of the master only when
kedifa returns a valid key id. A failed reservation is retried at the next run.
An empty reservation, left by a failed reservation of an earlier release, is
replaced automatically. Before, such a slave had key URLs without a key id, and
on 1.0.516 and later the ``slave-key-download-url-ready-promise`` of the master
partition stayed in failure.

1.0.531 (2026-11-30)
--------------------

Tag `1.0.531 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.531>`__.

Frontend node information, log access and replication moved to ``shared-information-url``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

**Breaking:** a slave no longer publishes ``log-access-url``,
``replication_number`` and ``frontend-node-N-node-information-json``. It
publishes ``shared-information-url`` instead: a JSON document with
``log-access-url``, ``replication_number`` and ``frontend-node-information``
(the ``node-id`` and ``version-hash-history`` of each frontend node, to
resolve the ``Via`` header). The URL carries the credentials: the slave
reference as the user and a password generated per slave, like
``log-access-url``. The URL does not change; the document follows the
cluster. Read these values from the document.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

Accept-Encoding with q-values reaches the backend unchanged
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

``normalize-accept-encoding`` now passes a client's ``Accept-Encoding``
with q-values, like ``gzip;q=0``, or with other unusual values to the
backend unchanged.
(`!2296 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2296>`__)

Introspection endpoints of a frontend node listen only on IPv6
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The slave and the trafficserver introspection servers of a frontend
node bind only to IPv6.
(`!2287 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2287>`__)

Network exposure information provided
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The "Network exposure" section of the README tells where to find each
socket of the cluster and its client, to write the firewall rules.
(`!2287 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2287>`__)

An HTTP/3 request does not stop during a frontend reload
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

When the frontend haproxy reloads, an HTTP/3 connection can complete its
handshake on the stopping haproxy worker. Before, the request on this
connection got no response until the client timeout. The stopping worker
now refuses the connection at once, so the client can retry. This is a
backport of the haproxy fix for
`haproxy issue #3578 <https://github.com/haproxy/haproxy/issues/3578>`__.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

A stopping frontend haproxy worker does not use full CPUs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Before, a stopping frontend haproxy worker with an HTTP/3 connection
that it could not accept used one or more full CPUs until its connections
closed. The same haproxy backport removes this loop.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The frontend reloads haproxy and waits for the new configuration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The frontend haproxy has a master CLI socket,
``var/run/frontend-haproxy-master.sock``. A configuration or certificate
change reloads haproxy through this socket and waits until the new
worker serves. A failed reload is reported by the command that requested
it. Before, the reload signal returned at once, so a new certificate was
served a moment later. The upgrade restarts the frontend haproxy once, as
its command line changes.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

A frontend without a published CSR URL is reported as not ready
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

While a frontend node has not published its CSR URL, or kedifa its CA
URL, the master partition logs ``Not ready: CSR URL not published yet``
(or ``CA URL``) with the done file it waits for, and retries on the next
run. Before, the node log showed a
``ValueError`` traceback of ``smart-caucase-signer``.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

All slave switches accept the same boolean values
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

``disable-no-cache-request`` and ``websocket-transparent`` accept
``yes``, ``no``, ``1``, ``0`` and any case of ``true`` and ``false``,
like the other slave switches. Before, the schema accepted only ``true``
and ``false`` and rejected the slave on other values that the frontend
understands.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The frontend configuration promises tolerate a transient failure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

``frontend-frontend-haproxy-configuration-promise``,
``backend-haproxy-configuration`` and ``slave-introspection-configuration``
report an anomaly only after 5 failed checks in a row, instead of on the
first one: the configuration of a busy frontend node fails the check for a
moment while a slave change propagates. The partition is still reprocessed
at the first failure.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The master partition checks its logrotate setup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The master partition has the ``promise-logrotate-setup`` promise, like the
other partitions: a broken logrotate configuration is reported instead of
going unnoticed until the logs stop rotating.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The error-page-manager no longer restarts when slaves change
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The master partition passes the error-page-manager only the references of
its slaves, so a change of a slave's parameters no longer re-requests the
error-page-manager. When a slave is added or removed, the running
error-page-manager reloads the slave list and drops the pages of removed
slaves, without a restart.
The error-page-manager needs ``shared-reference-list`` and fails to
instantiate without it: upgrade the master partition first.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The master partition runs before the error-page-manager has published
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The master partition no longer fails while the error-page-manager or
kedifa has not published its information yet, as on a new cluster or right
after the upgrade which adds the error-page-manager. The slaves are
published without the missing values, and get them on a later run.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

``error-page-upload-url`` is published only through the CDN
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The master partition requests the "Error Page Manager Frontend" slave only
once the error-page-manager has published its URL, so the slave is no
longer rejected with ``slave url '' invalid``. A slave gets
``error-page-upload-url`` only once it is reachable through the CDN;
before, it got the direct IPv6 address of the error-page-manager until the
frontend slave converged.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The cluster monitor includes the error-page-manager
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The feed list of the master partition monitor (``monitor-setup-url``) now
has an entry for the error-page-manager partition, next to kedifa and the
frontend nodes. Before, the promises of the error-page-manager were not
visible in the cluster monitor. An existing cluster gets the entry on the
first run of the master partition after the upgrade.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

Published frontend node values keep the number of the frontend node
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The ``frontend-node-N-*`` values of the master partition and the
``check-backend-haproxy-statistic-url-frontend-node-N`` promise now
carry the number N of the frontend node ``caddy-frontend-N``. Before,
N was the position among the frontend nodes which are not destroyed.
On a cluster with destroyed frontend nodes, the published keys and the
promise names change at the upgrade. Destroying a frontend node does
not rename the values and the promise of the other frontend nodes.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

A change of the frontend nodes no longer republishes every slave
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Upgrading a frontend node, adding or removing one, or a failed or restored
frontend request does not change the connection parameters of any slave, so
the master partition republishes no slave. The values which follow the
frontend nodes are served by the master partition at each slave's
``shared-information-url``, under ``shared-information/`` of the master
introspection URL, each protected by its own user and password.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

The generated domain drops the dots of the slave reference
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

A slave without ``custom_domain`` gets a domain made from its reference.
The dots of the reference are now dropped too, like ``-`` and ``_``: the
reference ``my.site`` gives ``mysite.<domain>``, not ``my.site.<domain>``.
(`!2205 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2205>`__)

No support request while a new slave waits for its key download URL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A new slave does not open a support request in the SlapOS Master while
the cluster propagates its key download URL. A support request
therefore shows a propagation which is stuck, and not the normal
convergence of the cluster. The master partition still reports each
slave without a key download URL at the first check, and names the
slave.
(`!2237 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2237>`__)

A frontend node can be detached from its cluster
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

``-frontend-i-detach`` makes frontend node ``i`` keep serving the configuration
and the slave list it last received, and ignore everything the cluster sends
afterwards, so that an operation which damages the cluster leaves a node
serving what was being served before it. A detached node reports an error to
the SlapOS Master on every run, until it is re-attached. See `Detaching a
frontend node` in the README for the procedure and its limitations.
(`!2255 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2255>`__, `!2282 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2282>`__)

A failed frontend request keeps the published values of the frontend
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

When the SlapOS Master answers the request of a frontend node with an
error, the master partition no longer blanks the ``frontend-node-i-*``
values of that node nor republishes every slave: it publishes the values
of the last successful request. The promise
``check-request-caddy-frontend-i`` of the master partition fails until a
request of the node succeeds again. The request of a destroyed node still
fails silently.
(`!2273 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2273>`__)

1.0.519 (2026-10-23)
--------------------

Tag `1.0.519 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.519>`__.

The cluster deploys the slave list the SlapOS Master sent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The master partition deploys and publishes the slave list that the
SlapOS Master sent. The CDN instance node and its database do not change
this list. The master partition checks each slave against the JSON schema
and writes the result in the database for the CDN instance node. The next
run of ``slapos node instance`` removes a destroyed slave.
(`!2195 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2195>`__)

The master partition waits for the key download URL of every slave
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A new promise ``slave-key-download-url-ready-promise`` fails while the
kedifa partition has no real key download URL for a slave. While the
promise fails, slapgrid processes the master partition on each run. The
master partition then gives the new URLs to the frontend partitions. The
anomaly promise asks the cluster to heal after five failures.
(`!2195 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2195>`__)

Security updates of the served-traffic components
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The Software Release ships openssl 3.5.9, pcre2 10.49 (used by haproxy),
nginx 1.31.6 with libexpat 2.9.0 and libxml2 2.15.4, xz-utils 5.8.4 and
curl 8.22.0, all with security fixes. haproxy and trafficserver are
unchanged.
(`73026ac51 <https://lab.nexedi.com/nexedi/slapos/-/commit/73026ac51af0f09a2cd5866c5b7fea861d5eebf3>`__, `05a67e80f <https://lab.nexedi.com/nexedi/slapos/-/commit/05a67e80f39ecee46fc29b45d7cfb31c6601fe6a>`__, `f4bccf387 <https://lab.nexedi.com/nexedi/slapos/-/commit/f4bccf3874e626530d463bcb2e92cc0eb3d252a9>`__, `4dc03c20f <https://lab.nexedi.com/nexedi/slapos/-/commit/4dc03c20f29f7d4fa533064b8ed98e4a8cf881a8>`__, `050b19857 <https://lab.nexedi.com/nexedi/slapos/-/commit/050b19857d15ff54bb7bdd223dc2ffcba9bb5a12>`__, `7b22caaa6 <https://lab.nexedi.com/nexedi/slapos/-/commit/7b22caaa651cfb5198a56a45ae649c7595b480bb>`__, `6d0729535 <https://lab.nexedi.com/nexedi/slapos/-/commit/6d072953576660ffe42cb7d63389715d3d10ceb7>`__)

1.0.506 (2026-08-24)
--------------------

Tag `1.0.506 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.506>`__.

Slave key download URLs report an instance error again
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Reverts the 1.0.505 change: a frontend partition whose slaves have no key
download URL yet reports the instance in error on the first check again,
``ERROR '.../url-ready.txt' not empty``. The delay left the partition
unprocessed wherever no SlapOS Master re-requests it, so the slave key
download URLs never resolved and the frontends kept serving their own
certificate instead of the uploaded one. The anomaly still asks the
cluster to heal itself after five failures.
(`5c9d81ecc <https://lab.nexedi.com/nexedi/slapos/-/commit/5c9d81ecc94c4b0360e9e7f8323e1ea37eef3512>`__)

Software Release builds again with the openssl portability check
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The check introduced in 1.0.504 declared openssl's directory as its own
buildout part location. On a node without shared parts the build stops
with ``The following paths are already installed by other sections:
{'.../parts/openssl-3.5': 'openssl-3.5'}``; with shared parts, the next
openssl change removed the shared openssl directory, which the other
Software Releases on the node keep using. Tags 1.0.504 and 1.0.505 are
affected. What the check verifies is unchanged.
(`aeb4fe4e7 <https://lab.nexedi.com/nexedi/slapos/-/commit/aeb4fe4e733b2543d2f803e6b897dd120b4889b2>`__)

1.0.505 (2026-08-19)
--------------------

Tag `1.0.505 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.505>`__.

Slave key download URLs wait before reporting an instance error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A frontend partition whose slaves have no key download URL yet no longer
reports the instance in error on the first check: ``ERROR
'.../url-ready.txt' not empty`` now needs about an hour of consecutive
failures. Those URLs come from the SlapOS Master, which re-requests the
partition as soon as they are known, so a cluster busy propagating slave
information was reporting an error about a delay it could not shorten. The
anomaly still asks the cluster to heal itself after five failures.

Failed slave publication retries before alarming
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The ``publish-failsafe-error`` promise no longer raises a cluster anomaly on
the first slave whose publication to the SlapOS Master failed. It still fails
its test immediately, so the master partition keeps being processed and the
publication is retried; the anomaly is reported only after five consecutive
failures. A cluster busy propagating slave information no longer opens a
self-healing ticket for a publication that the next run fixes. The failing
slaves stay listed at ``publish-failsafe-error-promise-url`` throughout.
(`!2177 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2177>`__)

Binarized builds usable on CPUs older than the build machine again
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Since SlapOS tag 1.0.497 openssl was built with ``-march=native`` on
every architecture, so a build installed from the binary cache raised
``SIGILL`` in ``libcrypto.so.3`` on any CPU older than the machine that
binarized it — including ``slapos node instance`` itself. Do not install
the Software Release from SlapOS tags 1.0.497 through 1.0.503 via the
binary cache. The flag is now restricted to armv7l, where it works
around a build failure; other architectures build generic binaries
again.
(`ae47e0e1a <https://lab.nexedi.com/nexedi/slapos/-/commit/ae47e0e1ad0964ca88a20016a7af71ebefd50e17>`__)

Build fails on a CPU-specific openssl
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The Software Release now refuses to build when its openssl reports a
``-march=native`` (or ``-mtune``/``-mcpu``) compile flag, instead of
producing binaries that pass binary-cache verification yet raise
``SIGILL`` on older CPUs after download. The check runs on every build
and update, so a regression of the flag surfaces on the machine that
introduces it.
(`aeb4fe4e7 <https://lab.nexedi.com/nexedi/slapos/-/commit/aeb4fe4e733b2543d2f803e6b897dd120b4889b2>`__)

1.0.501 (2026-08-07)
--------------------

Tag `1.0.501 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.501>`__.

Error page editor refuses empty saves and preserves edits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The operator error-page console no longer blanks a served page when an empty
body is submitted: an empty Save (or API PUT) is rejected, pointing at Reset
(or DELETE) to remove an override. Saving one code also keeps the edits typed
into the other codes' fields instead of discarding them.
(`!2159 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2159>`__)

Error page editor refuses empty saves and preserves edits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The per-slave error-page editor no longer blanks a served page when an empty
body is submitted: an empty Save (or API PUT) is rejected, pointing at Reset
(or DELETE) to remove an override. Saving one code also keeps the edits typed
into the other codes' fields instead of discarding them.
(`!2159 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2159>`__)

Per-slave error pages cover failover and skip redirect slaves
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

A per-slave 502/503/504 override is now also served when a request falls
through to the health-check failover backend. Redirect slaves, which never
proxy a backend and cannot emit these errors, are no longer offered an
error-page upload URL.
(`!2159 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2159>`__)

Error Page Manager is resilient and scales to many shared instances
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The ``error-page-manager`` now handles each request in its own thread with a
socket timeout, so a stalled client no longer wedges it, and it publishes a
per-slave page only where a slave overrides one, so ``/sync`` cost scales with
the number of overrides rather than the number of shared instances.
(`!2159 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2159>`__)

Node schemas accept unknown parameters for mixed-release clusters
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The frontend, kedifa and error-page-manager input schemas, and the
cluster/kedifa/error-page-manager output schemas, now allow additional
properties. A node running an older release can then be requested by a newer
master (or the reverse) without failing parameter validation, so the master
instance can be upgraded first and frontend nodes one at a time, with fast
rollback. The operator-facing cluster input schema stays strict.
(`!2154 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2154>`__)

Error Page Manager allocation SLA
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The ``error-page-manager`` partition is now requested with an SLA,
defaulting to the master's computer, instead of being allocated to a
random node.
(`!2150 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2150>`__)

Accurate instance output schemas
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The instance output (``response``) schemas now match what instances
publish. The kedifa output schema, previously an empty stub, now
describes its published values. A new
``instance-frontend-node-output-schema.json`` documents the
single-frontend (``single-custom-personal``) software type, which
previously referenced the cluster schema by mistake.
(`!2141 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2141>`__)

HAProxy upgraded to the 3.4 LTS branch (3.4.2)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The bundled HAProxy moved from the 3.2 to the 3.4 LTS branch (3.4.2),
with its regex engine switched from the end-of-life PCRE1 to PCRE2.
Served-traffic behaviour is preserved across the upgrade (see the
accompanying user entry on backend SSL verification).
(`!2132 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2132>`__)

Backend SSL verification kept chain-only on HAProxy 3.4
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

For shared instances using ``authenticate-to-backend``, chain-only
backend certificate verification is preserved on HAProxy 3.4: the verified
backend now sets ``no-sni-auto``. HAProxy >= 3.3 otherwise enables
automatic SNI and, under ``verify required``, matches it against the
backend certificate's names, which would take the backend down. No
shared instance configuration change is required.
(`!2132 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2132>`__)

1.0.496 (2026-07-13)
--------------------

Tag `1.0.496 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.496>`__.

Fixed URL installation of builtin error pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Fixed a bug introduced in 1.0.495 that made the Software Release
uninstallable from a URL (the builtin error pages were copied with a
filesystem command). (`!2145 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2145>`__)

1.0.495 (2026-07-09)
--------------------

Tag `1.0.495 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.495>`__.

Error Page Manager software type
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The Software Release now exposes a new ``error-page-manager``
software type, allocated automatically as an additional partition of
each rapid-cdn cluster. The cluster publishes
``error-page-manager-operator-url`` for cluster-wide error-page
overrides. See ``README.rst`` for details. (`!1958 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/1958>`__)

Per-site custom error pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Each shared instance now receives ``shared-error-page-information``,
a new published parameter carrying a per-slave ``upload-url`` for
custom 502/503/504 pages. See ``README.rst`` for the upload API and
web UI. (`!1958 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/1958>`__)

CDN instance node with a local audit database
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

rapid-cdn now ships a CDN instance node: a passive audit layer that
validates every slave's parameters against the JSON schema and, for
custom domains, checks DNS domain-ownership, the SSL certificate, and
server-alias conflicts. Results are written to a local SQLite database
the operator browses through a new password-protected sqlite-web
interface, whose URL is published as
``publish-slave-sqlite-validation-database``. It runs from a per-minute
crontab with dedicated promises and its own ``cdn-instance-node.log``.
It is entirely operator-facing for now: nothing is rejected, and nothing
is published or surfaced to slaves/users — operators act on the audit
results manually (automated user notification and enforcement are later
steps).

Two new cluster parameters arrive with it. ``instance-retention-delay``
(integer seconds; default ``7776000`` = 90 days, ``0`` = remove
immediately) sets how long a disappeared instance is kept before the
node removes it. ``dns-nameserver`` now accepts a comma-separated list
in which each entry may pin an explicit resolver port (``ip:port`` or
``[ipv6]:port``, default 53) — a bare host still works unchanged.

(`!1975 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/1975>`__, `226820cb0 <https://lab.nexedi.com/nexedi/slapos/-/commit/226820cb0>`__, `3f4a3e520 <https://lab.nexedi.com/nexedi/slapos/-/commit/3f4a3e520>`__, `ed411f684 <https://lab.nexedi.com/nexedi/slapos/-/commit/ed411f684>`__, `9d0974d2d <https://lab.nexedi.com/nexedi/slapos/-/commit/9d0974d2d>`__, `3c3899068 <https://lab.nexedi.com/nexedi/slapos/-/commit/3c3899068>`__)

Dedicated monitoring-interface URL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The cluster gained a dedicated ``monitor-interface-url`` parameter on
the frontend input schema (it already existed on the cluster and kedifa
schemas). Its default, on all three, was updated from
``https://monitor.app.officejs.com`` to
``https://monitor.app.officejs.com/#page=ojsm_landing``. (`40e3afe24 <https://lab.nexedi.com/nexedi/slapos/-/commit/40e3afe24>`__)

Explicit slave parameter serialisation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

In ``software.cfg.json`` the shared slave software types
``custom-personal-slave`` and ``default-slave`` now declare
``serialisation: xml`` explicitly, while the cluster itself stays on
``json-in-xml``. (`5b0560583 <https://lab.nexedi.com/nexedi/slapos/-/commit/5b0560583>`__)

Slave parameters serialised as XML
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Requests for the ``custom-personal`` and ``default`` slave types now
encode their parameters as XML (``serialisation: xml``) rather than
inheriting the cluster's ``json-in-xml``. (`5b0560583 <https://lab.nexedi.com/nexedi/slapos/-/commit/5b0560583>`__)

Response headers, redirects and HTTP/2 / HTTP/3 behaviour
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Several changes affect how the CDN serves slave sites. Response headers:
the ``Date`` header is always emitted, a ``Via`` header is added on
https-only redirects and on the not-found backend, HTTP/2 is advertised
via ALPN (when ``enable-http2-by-default`` is set), and an HTTP/3
``alt-svc`` is advertised on the not-found backend. Redirects of
``type=redirect`` now preserve the backend path in the ``Location``
response; a trailing slash is kept when a query string is present; and
``%`` is escaped in backend request paths so encoded octets such as
``%20`` are handled correctly. Backend connection-drops on HTTP/2 and
HTTP/3 clients are fixed with haproxy L7 retries, returning a clean 502
instead of aborting the client stream.

(`c28d7aa47 <https://lab.nexedi.com/nexedi/slapos/-/commit/c28d7aa47>`__, `fcc8f9ecf <https://lab.nexedi.com/nexedi/slapos/-/commit/fcc8f9ecf>`__, `06f1879ed <https://lab.nexedi.com/nexedi/slapos/-/commit/06f1879ed>`__, `73545ea74 <https://lab.nexedi.com/nexedi/slapos/-/commit/73545ea74>`__, `92953c99f <https://lab.nexedi.com/nexedi/slapos/-/commit/92953c99f>`__)

Accept-Encoding normalisation and enforced compression
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Two new cluster parameters, each overridable per slave:
``normalize-accept-encoding`` (default ``true``) collapses the
client's ``Accept-Encoding`` into a small canonical set before
forwarding, so responses cached with ``Vary: Accept-Encoding`` keep a
handful of variants instead of one per browser (the trafficserver
per-URL variant cap was raised from 5 to 32 to match);
``enforced-compression`` (default ``gzip``; ``none``, ``deflate``,
``gzip``, ``br``, ``zstd``) substitutes a canonical encoding when the
client sends no ``Accept-Encoding`` or ``Accept-Encoding: *``. Set
``enforced-compression: none`` for backends whose clients cannot
decompress. (`!2118 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2118>`__)

Compression by default for non-negotiating clients
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Clients that send no ``Accept-Encoding`` header or send
``Accept-Encoding: *`` now receive gzip-compressed responses by
default. Shared instances gained ``normalize-accept-encoding`` and
``enforced-compression`` parameters to tune this per site; set
``enforced-compression: none`` on your slave if your clients cannot
handle compressed content. (`!2118 <https://lab.nexedi.com/nexedi/slapos/-/merge_requests/2118>`__)

1.0.469 (2026-03-06)
--------------------

Tag `1.0.469 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.469>`__.

Cluster parameters formalised via slapconfiguration.jsonschema
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

**Breaking:** cluster parameters are now declared and validated through
``slapconfiguration.jsonschema``. Boolean cluster parameters became
native JSON booleans — pass ``true`` / ``false``, not ``"true"`` /
``"false"`` (``authenticate-to-backend``, ``enable-http2-by-default``,
``enable-http3``, ``automatic-internal-backend-client-caucase-csr``,
``automatic-internal-kedifa-caucase-csr``). Unknown cluster parameters
are now rejected (``additionalProperties: false``). New software types
``single-custom-personal`` and ``kedifa`` are offered, with new frontend
and kedifa input schemas. (`8871f2053 <https://lab.nexedi.com/nexedi/slapos/-/commit/8871f2053>`__)

Slave parameter validation formalised
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Slave parameters are now validated through
``slapconfiguration.jsonschema``. Boolean-style slave parameters now
accept case-insensitive ``yes`` / ``no`` / ``y`` / ``n`` / ``1`` / ``0``
/ ``true`` / ``false`` (previously only ``"true"`` / ``"false"``). URL,
path and ``websocket-path-list`` patterns were tightened and numeric
bounds / integer defaults were added across the slave schema.
(`8871f2053 <https://lab.nexedi.com/nexedi/slapos/-/commit/8871f2053>`__)

Reliable parameter passing to frontend nodes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The indexed per-frontend parameter, previously restricted to
``-frontend-config-N-ram-cache-size``, was generalised to
``-frontend-config-N-<key>`` (pattern ``^-frontend-config-[0-9]+-.+$``).
Operators can now pass any per-frontend config key through to a specific
frontend node (for example ``ram-cache-size`` or
``expert-backend-allow-downgrade-ssl``), not only the RAM cache size.
(`e650ac64e <https://lab.nexedi.com/nexedi/slapos/-/commit/e650ac64e>`__)

1.0.464 (2026-02-05)
--------------------

Tag `1.0.464 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.464>`__.

Cluster JSON schemas upgraded to the latest draft
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The cluster input and output schemas moved to JSON Schema
``draft/2020-12`` (from ``draft-07`` and ``draft-04`` respectively).
Parameter names and meanings are unchanged, but validation tooling and
editor forms may behave differently. (`707bc5b7b <https://lab.nexedi.com/nexedi/slapos/-/commit/707bc5b7b>`__)

Slave JSON schemas upgraded to the latest draft
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The slave input and output schemas moved to JSON Schema
``draft/2020-12``. Parameter names and meanings are unchanged.
(`707bc5b7b <https://lab.nexedi.com/nexedi/slapos/-/commit/707bc5b7b>`__)

Operator promises and monitoring
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The reject-slave promise was dropped — a rejected slave no longer raises
a cluster anomaly, it stays listed at ``rejected-slave-url``. The
clashed-domain promise now lists the conflicting slaves. Kedifa-related
promises were desensitised (they retry before alarming, so the instance
keeps processing). A slave-list promise error message was made clearer.
(`492a0b5a4 <https://lab.nexedi.com/nexedi/slapos/-/commit/492a0b5a4>`__, `5f96e7a89 <https://lab.nexedi.com/nexedi/slapos/-/commit/5f96e7a89>`__, `fa1ddd659 <https://lab.nexedi.com/nexedi/slapos/-/commit/fa1ddd659>`__, `d2228fda0 <https://lab.nexedi.com/nexedi/slapos/-/commit/d2228fda0>`__)

1.0.453 (2025-11-26)
--------------------

Tag `1.0.453 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.453>`__.

Backend empty-path behaviour restored
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Reverts the 1.0.446 change: an empty backend path is again forwarded as
an empty string, not as ``/``. (`931bc1191 <https://lab.nexedi.com/nexedi/slapos/-/commit/931bc1191>`__)

1.0.448 (2025-10-28)
--------------------

Tag `1.0.448 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.448>`__.

TrafficServer connection and transfer timeouts extended
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Apache TrafficServer timeouts were greatly extended to permit long-lived
connections and streams: keep-alive 120s → 3600s, active transaction
900s → 2 days, and the no-activity / net-inactivity timeouts likewise.
(`e1741564e <https://lab.nexedi.com/nexedi/slapos/-/commit/e1741564e>`__)

1.0.446 (2025-10-21)
--------------------

Tag `1.0.446 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.446>`__.

request-timeout changes now restart the service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Because some Apache TrafficServer settings only take effect on restart,
changing the affected cluster parameters now triggers a TrafficServer
service restart. The ``request-timeout`` parameter title documents this;
expect a brief service restart when you change it. (`8eff44b0b <https://lab.nexedi.com/nexedi/slapos/-/commit/8eff44b0b>`__)

TrafficServer inspection interface
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A basic-auth-protected per-frontend
``frontend-node-N-trafficserver-introspection-url`` is published,
exposing the ATS Cache / HostDB / HTTP / NET inspectors. (`8d93dbb76 <https://lab.nexedi.com/nexedi/slapos/-/commit/8d93dbb76>`__)

Slave-only software type
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A new ``software_slave_only.cfg.json`` offers a node that exposes only
the slave request schema. (`30a7e8995 <https://lab.nexedi.com/nexedi/slapos/-/commit/30a7e8995>`__)

Date response header assured
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The backend now sets a ``Date`` response header when the origin omits
one, and ``Date`` / ``Via`` are emitted on all responses, including
haproxy-generated ones. (`1fbcf18e0 <https://lab.nexedi.com/nexedi/slapos/-/commit/1fbcf18e0>`__, `edee1298f <https://lab.nexedi.com/nexedi/slapos/-/commit/edee1298f>`__)

All HTTP verbs pass through TrafficServer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Apache TrafficServer now allows all HTTP verbs; previously PURGE, PUSH,
DELETE and TRACE were denied. (`014785e50 <https://lab.nexedi.com/nexedi/slapos/-/commit/014785e50>`__)

Backend empty path forwarded as slash
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

An empty backend path is forwarded as ``/``. (Later reverted in
1.0.453.) (`821e25303 <https://lab.nexedi.com/nexedi/slapos/-/commit/821e25303>`__)

1.0.427 (2025-07-24)
--------------------

Tag `1.0.427 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.427>`__.

Backend health checks fixed to HTTP/1.0
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

**Breaking:** the per-slave ``health-check-http-version`` parameter (an
enum of ``HTTP/1.1`` / ``HTTP/1.0``, default ``HTTP/1.1``) was removed,
and health checks now always use HTTP/1.0. rapid-cdn sends no Host header
on health-check requests, which HTTP/1.1 origins (e.g. nginx) answered
with status 400 — marking healthy backends as down. If you set
``health-check-http-version``, drop it: the parameter no longer exists.
(`4c036fdc3 <https://lab.nexedi.com/nexedi/slapos/-/commit/4c036fdc3>`__)

1.0.395 (2025-02-06)
--------------------

Tag `1.0.395 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.395>`__.

Expert SSL downgrade to the backend
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A new master parameter ``expert-backend-allow-downgrade-ssl`` (default
``false``, requires a node restart) re-enables legacy OpenSSL ciphers
when negotiating SSL to origins that cannot present a modern
certificate. It is documented in the README and is not part of the input
schema. (`498e3ad1e <https://lab.nexedi.com/nexedi/slapos/-/commit/498e3ad1e>`__)

1.0.377 (2024-11-21)
--------------------

Tag `1.0.377 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.377>`__.

Default software type is now ``default``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Requesting the frontend master without an explicit software type now
resolves to ``default``; the old ``RootSoftwareInstance`` request still
works. (`54ff69a8d <https://lab.nexedi.com/nexedi/slapos/-/commit/54ff69a8d>`__)

re6st-verification-url is now optional
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Its default is now empty, and the re6st connectivity promise is installed
only when the parameter is set. (`895dd80c1 <https://lab.nexedi.com/nexedi/slapos/-/commit/895dd80c1>`__)

Logging improvements
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

Apache TrafficServer access-log retention now follows ``rotate-num``
(default raised from 365 to 4000 days), and long request lines are no
longer truncated in the haproxy logs. (`5b2556a13 <https://lab.nexedi.com/nexedi/slapos/-/commit/5b2556a13>`__, `ea0da24ac <https://lab.nexedi.com/nexedi/slapos/-/commit/ea0da24ac>`__)

Cluster domain validated as idn-hostname
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The cluster ``domain`` parameter is validated as ``idn-hostname``
(accepting internationalised names) instead of a restrictive regex.
(`113361909 <https://lab.nexedi.com/nexedi/slapos/-/commit/113361909>`__)

Custom domain validated as idn-hostname
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The slave ``custom_domain`` parameter is validated as ``idn-hostname``
instead of a restrictive regex. (`113361909 <https://lab.nexedi.com/nexedi/slapos/-/commit/113361909>`__)

Redirects fixed for standard ports
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

``type=redirect`` no longer appends the standard port (80 / 443) to the
``Location``. (`a0d10c844 <https://lab.nexedi.com/nexedi/slapos/-/commit/a0d10c844>`__)

1.0.344 (2023-11-03)
--------------------

Tag `1.0.344 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.344>`__.

Backend path, wildcard-domain and websocket fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

No needless trailing slash is sent to the backend; wildcard domains are
handled correctly; and ``websocket-path-list`` is hardened against
invalid values. (`45c2762dd <https://lab.nexedi.com/nexedi/slapos/-/commit/45c2762dd>`__, `a039c8cf1 <https://lab.nexedi.com/nexedi/slapos/-/commit/a039c8cf1>`__, `7b5b19676 <https://lab.nexedi.com/nexedi/slapos/-/commit/7b5b19676>`__)

1.0.319 (2023-04-24)
--------------------

Tag `1.0.319 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.319>`__.

HTTP/3 support
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

HTTP/3 becomes a first-class citizen, with new cluster parameters
``enable-http3`` and ``http3-port``. (`e8faa79ff <https://lab.nexedi.com/nexedi/slapos/-/commit/e8faa79ff>`__)

HTTP/3 per slave
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

New slave parameter ``enable-http3`` serves a slave over HTTP/3.
(`e8faa79ff <https://lab.nexedi.com/nexedi/slapos/-/commit/e8faa79ff>`__)

Per-slave frontend log
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The frontend HAProxy log is split out from the access log and made
available per slave. (`cde4559a7 <https://lab.nexedi.com/nexedi/slapos/-/commit/cde4559a7>`__)

1.0.309 (2023-02-20)
--------------------

Tag `1.0.309 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.309>`__.

Renamed from caddy-frontend; frontend rewritten Caddy to HAProxy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

First rapid-cdn release. Between caddy-frontend
1.0.298 and this release the frontend / TLS terminator was rewritten
from Caddy to HAProxy (the backend was already HAProxy) and the Software
Release was renamed ``caddy-frontend`` → ``rapid-cdn`` — both landed at
tag 1.0.299. (`643457a37 <https://lab.nexedi.com/nexedi/slapos/-/commit/643457a37>`__)

Slave sites served through HAProxy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

From this release slave sites are served by HAProxy instead of Caddy;
response and redirect behaviour follows HAProxy semantics onward.

1.0.298 (2023-01-09, caddy-frontend)
------------------------------------

Tag `1.0.298 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.298>`__. Last caddy-frontend release before the rename to rapid-cdn.

Per-frontend cache sizing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

New cluster parameters ``ram-cache-size`` and ``disk-cache-size`` size
the Apache TrafficServer cache; the ``global-disable-http2`` switch was
dropped. (`81c528e13 <https://lab.nexedi.com/nexedi/slapos/-/commit/81c528e13>`__, `4141b8118 <https://lab.nexedi.com/nexedi/slapos/-/commit/4141b8118>`__)

Master Introspection Frontend
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A new password-protected Master Introspection Frontend exposes cluster
internals to operators, and the published node values were renamed
``caddy-frontend-N-*`` → ``frontend-node-N-*``. (`7498ab60f <https://lab.nexedi.com/nexedi/slapos/-/commit/7498ab60f>`__, `0a0bb6cbb <https://lab.nexedi.com/nexedi/slapos/-/commit/0a0bb6cbb>`__)

Parameter schema files renamed to stable names
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The parameter schemas were renamed to their generic names —
``instance-caddy-input-schema.json`` → ``instance-input-schema.json``
and ``instance-slave-caddy-input-schema.json`` →
``instance-slave-input-schema.json`` — carrying the same parameters.
(`419df6b78 <https://lab.nexedi.com/nexedi/slapos/-/commit/419df6b78>`__)

Failover URL cached; simplified slave schema retired
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The failover URL is now covered by the cache, and the separate
"simplified" slave request schema
(``instance-slave-caddy-simplified-input-schema.json``) was removed —
use the standard slave schema. (`238008f62 <https://lab.nexedi.com/nexedi/slapos/-/commit/238008f62>`__, `419df6b78 <https://lab.nexedi.com/nexedi/slapos/-/commit/419df6b78>`__)

1.0.266 (2022-08-22, caddy-frontend)
------------------------------------

Tag `1.0.266 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.266>`__.

Header handling on HTTPS backends and HTTP/2 endpoints
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The backend ``Via`` header is fixed for HTTPS backends, and ALPN
(HTTP/2) is now set on the special endpoints too. (`87bac5c07 <https://lab.nexedi.com/nexedi/slapos/-/commit/87bac5c07>`__, `0ee8f7bea <https://lab.nexedi.com/nexedi/slapos/-/commit/0ee8f7bea>`__)

Kedifa auth-generation promise
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

A new promise checks Kedifa authentication generation. (`7f26a9ace <https://lab.nexedi.com/nexedi/slapos/-/commit/7f26a9ace>`__)

1.0.240 (2022-04-07, caddy-frontend)
------------------------------------

Tag `1.0.240 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.240>`__.

Backend netloc lists and hostname handling
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

New slave parameters ``url-netloc-list``, ``https-url-netloc-list``,
``health-check-failover-url-netloc-list`` and
``health-check-failover-https-url-netloc-list`` let a backend be
addressed by an explicit set of netlocs; backends whose hostname does
not resolve are now supported; the ``Via`` header was improved and the
origin ``Server`` header is kept intact; a double-slash bug for
``type:zope`` was fixed. (`a9d98dd18 <https://lab.nexedi.com/nexedi/slapos/-/commit/a9d98dd18>`__, `14d90bcdc <https://lab.nexedi.com/nexedi/slapos/-/commit/14d90bcdc>`__, `d45e9cdf1 <https://lab.nexedi.com/nexedi/slapos/-/commit/d45e9cdf1>`__, `3d6af70d1 <https://lab.nexedi.com/nexedi/slapos/-/commit/3d6af70d1>`__, `8e03e8309 <https://lab.nexedi.com/nexedi/slapos/-/commit/8e03e8309>`__)

1.0.207 (2021-09-13, caddy-frontend)
------------------------------------

Tag `1.0.207 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.207>`__.

eventsource frontend type removed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

The ``eventsource`` slave ``type`` was removed. (`db4d05e51 <https://lab.nexedi.com/nexedi/slapos/-/commit/db4d05e51>`__)

1.0.201 (2021-06-15, caddy-frontend)
------------------------------------

Tag `1.0.201 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.201>`__.

Backend health checks and failover
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

A full backend health-check suite was added — ``health-check`` plus
``health-check-http-method`` / ``-http-path`` / ``-http-version`` /
``-timeout`` / ``-interval`` / ``-rise`` / ``-fall`` — together with a
failover backend (``health-check-failover-url`` and the
``health-check-failover-*`` family). (`20c1b3262 <https://lab.nexedi.com/nexedi/slapos/-/commit/20c1b3262>`__, `482463e47 <https://lab.nexedi.com/nexedi/slapos/-/commit/482463e47>`__)

HTTP Strict-Transport-Security (HSTS)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

New slave parameters ``strict-transport-security``,
``strict-transport-security-sub-domains`` and
``strict-transport-security-preload``. (`b71cf56ed <https://lab.nexedi.com/nexedi/slapos/-/commit/b71cf56ed>`__)

Query string supported in the backend URL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

``url`` and ``https-url`` now support a query string (the characters
after ``?``). (`1593304e7 <https://lab.nexedi.com/nexedi/slapos/-/commit/1593304e7>`__)

Unused cluster parameters dropped
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The unused cluster parameters ``nginx-domain``, ``public-ipv4`` and
``private-ipv4`` were removed. (`3d0cc5e8d <https://lab.nexedi.com/nexedi/slapos/-/commit/3d0cc5e8d>`__)

1.0.164 (2020-09-24, caddy-frontend)
------------------------------------

Tag `1.0.164 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.164>`__.

Serve stale content when the origin is down
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

A stale cached result is served for up to one day when the origin
server is unreachable, and wildcard-domain slaves now match the correct
hostname. (`865bc5d47 <https://lab.nexedi.com/nexedi/slapos/-/commit/865bc5d47>`__, `65c9c4cb6 <https://lab.nexedi.com/nexedi/slapos/-/commit/65c9c4cb6>`__)

Per-node software release and slave introspection
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

The software release can be set per node instead of for the whole
cluster; slave introspection (log access) now goes through the real
frontend; and a Kedifa reloading bug (access denied after a while) was
fixed. (`4865135af <https://lab.nexedi.com/nexedi/slapos/-/commit/4865135af>`__, `3373e99d6 <https://lab.nexedi.com/nexedi/slapos/-/commit/3373e99d6>`__, `6c8432334 <https://lab.nexedi.com/nexedi/slapos/-/commit/6c8432334>`__)

1.0.160 (2020-08-25, caddy-frontend)
------------------------------------

Tag `1.0.160 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.160>`__.

Backend access reliability
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

haproxy was updated (2.0.15 → 2.0.17) to fix an issue accessing
unavailable backends.

1.0.159 (2020-07-30, caddy-frontend)
------------------------------------

Tag `1.0.159 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.159>`__.

Frontend and backend logs available to slaves
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

Logs are ensured available in the slave's ``log-access-url``, and the
backend HAProxy logs are also made available to slaves. (`657002847 <https://lab.nexedi.com/nexedi/slapos/-/commit/657002847>`__, `a4a2555b9 <https://lab.nexedi.com/nexedi/slapos/-/commit/a4a2555b9>`__)

1.0.158 (2020-07-24, caddy-frontend)
------------------------------------

Tag `1.0.158 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.158>`__.

HAProxy is the gateway to backends
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[operator]**

HAProxy is now used as the gateway to backends (Caddy no longer connects
to the backend): ``proxy-try-duration`` / ``proxy-try-interval`` were
dropped in favour of ``backend-connect-timeout`` /
``backend-connect-retries``; ``automatic-internal-backend-client-caucase-csr``
controls backend-client CSR signing; and ``backend-client-caucase-url``
is returned so backends can fetch the cluster CA. QUIC was dropped
(``enable-quic`` removed) in favour of HTTP/3, and the unused
``-frontend-authorized-slave-string`` master parameter was removed.
(`ec3d4ae9d <https://lab.nexedi.com/nexedi/slapos/-/commit/ec3d4ae9d>`__, `3be5f4ce0 <https://lab.nexedi.com/nexedi/slapos/-/commit/3be5f4ce0>`__, `5b024d04f <https://lab.nexedi.com/nexedi/slapos/-/commit/5b024d04f>`__)

Per-slave backend controls and stricter URL validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
**[user]**

``request-timeout`` and ``authenticate-to-backend`` (default ``false``)
became per-slave. Backend ``url`` / ``https-url`` validation is
stricter: empty values are rejected and whitespace is supported. The
unused manual-customisation slave keys (``apache_custom_http`` /
``apache_custom_https`` / ``caddy_custom_http`` / ``caddy_custom_https``)
and ``re6st-optimal-test`` were removed. (`cf57840de <https://lab.nexedi.com/nexedi/slapos/-/commit/cf57840de>`__, `2c4227e23 <https://lab.nexedi.com/nexedi/slapos/-/commit/2c4227e23>`__, `409a68232 <https://lab.nexedi.com/nexedi/slapos/-/commit/409a68232>`__)

1.0.149 (2020-05-05, caddy-frontend)
------------------------------------

Tag `1.0.149 <https://lab.nexedi.com/nexedi/slapos/-/tags/1.0.149>`__.

Earliest release covered
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

This is the earliest release in this changelog. The Software Release
descends from **apache-frontend** (the original, from 2012):
caddy-frontend began in 2018 as a copy of apache-frontend, which was
obsoleted in 2020. apache-frontend kept no changelog of its own.
