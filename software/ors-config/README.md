# ors-config

This software release configures the network and the slapos node of an ORS
from the SlapOS panel. It works with the SlapOS master when the ORS is online,
and with the local slapproxy of the ORS (offline mode) after
`slapos node bouture`.

The instance does not change the system itself. It calls the root API of the
ORS in `/opt/ors-config` through `sudo -n`. The `ors-config` role of the ors
playbook (slapos.package) installs this API. Read `/opt/ors-config/README.md`
on the ORS for the API.

## Requirements

- The ors playbook with the `ors-config` role.
- re6st and slapos take the IPv6 addresses from the network port of the ORS,
  not from the loopback interface. The ors-offline playbook does this
  configuration. Before it, the instance fails with
  `re6st and slapos still take the IPv6 addresses from the loopback interface`.

## Parameters

All parameters are optional. Without `network` and `slapos`, the instance
changes nothing and shows the state of the ORS.

### slapos

| Parameter | Use |
|---|---|
| `master-url` | URL of the SlapOS master |
| `certificate` | PEM certificate of the computer. Its common name ends with `COMP-NNNN` |
| `key` | PEM private key of the certificate |
| `ca-certificate` | PEM root CA certificates of a private deployment, at most 10 |

An empty `master-url`, `certificate` or `key` keeps the current value. The
certificate and the key do not go to `bouture.json`, so the local slapproxy
does not get them.

`ca-certificate` gives the full list of private root CA certificates: an empty
value removes them. The ORS adds them to the certificate store of the system.
The ors playbook makes the slapos node use this store, and the slapos node gives
it to the services and promises of the partitions (for example a promise that
checks a frontend of the private deployment). The root CA certificates go to
`bouture.json`.

If you change the master, this instance stays on the old master. Request it
again on the new master, with the confirmation.

### network

A missing section keeps the current network configuration.

| Parameter | Use |
|---|---|
| `ipv6-mode` | `re6st` (default) or `static` |
| `static-ipv6.address` | Address and prefix length, for example `2001:db8:0:100::1/56` |
| `static-ipv6.gateway` | IPv6 gateway, link-local or inside the prefix |
| `static-ipv6.mtu` | MTU of the network port |
| `dns.mode` | `default` (system servers), `dhcp` or `manual` |
| `dns.server-list` | Up to 3 servers, in order of priority, for the `manual` mode |

IPv4 DHCP and IPv6 link-local addressing stay enabled on every network port.

In the `static` mode, slapos format takes the partition addresses from the
prefix of `static-ipv6.address`. With the default settings of the ORS
(`ipv6_prefixshift = 7`), the prefix must be /56 or shorter. The instance shows
a warning when the prefix is too long.

### Confirmation

These parameters apply to the `network` and `slapos` sections together.

| Parameter | Use |
|---|---|
| `confirm-timeout-minutes` | Time to confirm a change, 2 to 60 minutes (default 10) |
| `revision` | Increase it to apply again a configuration that was rolled back |
| `confirm` | Hash of the pending configuration, to keep it |

## Confirmation of a change

1. Change the `network` or `slapos` parameters and submit.
2. The instance publishes `configuration-status = pending`,
   `configuration-hash` and `confirm-deadline`. Its promise fails until you
   confirm.
3. Check that the ORS is still reachable. Copy `configuration-hash` into the
   `confirm` parameter and submit again before the deadline.
4. The instance publishes `configuration-status = committed`.

Without a confirmation, the ORS restores the previous network and slapos
configuration at the deadline, and the instance publishes
`configuration-status = rejected`. A reboot also restores the previous
configuration of a pending change. If the new master URL or certificate does
not work, the ORS cannot get the confirmation, so the previous configuration
comes back.

A change that gives the same result as the committed configuration is
committed at once.

## Published parameters

`configuration-status`, `configuration-hash`, `confirm-deadline`, `warning`,
`ipv6-mode`, `re6stnet`, `link`, `addresses`, `default-routes`, `dns-servers`,
`slapos-master-url`, `slapos-computer-id`, `slapos-certificate`,
`slapos-ca-certificates`, and the monitor parameters.

The ORS uses one network port, so the published parameters do not show port
names.
