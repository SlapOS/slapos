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
- re6st and slapos take the IPv6 addresses from a physical interface: in
  `/etc/opt/slapos/slapos.cfg`, `interface_name` (or `ipv6_interface`) is a
  physical interface, not `lo`. While it is `lo`, the instance fails with
  `re6st/slapos IPv6 is still on lo`.

## Parameters

All parameters are optional. A missing section changes nothing.

### slapos

| Parameter | Use |
|---|---|
| `master-url` | URL of the SlapOS master |
| `certificate` | PEM certificate of the computer. Its common name ends with `COMP-NNNN` |
| `key` | PEM private key of the certificate |

An empty field keeps the current value. The certificate and the key do not go
to `bouture.json`, so the local slapproxy does not get them.

If you change the master, this instance stays on the old master. Request it
again on the new master.

### network

| Parameter | Use |
|---|---|
| `ipv6-mode` | `re6st` (default) or `static` |
| `static-ipv6.address` | Address and prefix length, for example `2001:db8:0:100::1/56` |
| `static-ipv6.gateway` | IPv6 gateway, link-local or inside the prefix |
| `static-ipv6.mtu` | MTU of the interface |
| `dns.mode` | `default` (system servers), `dhcp` or `manual` |
| `dns.server-list` | Up to 3 servers, in order of priority, for the `manual` mode |
| `confirm-timeout-minutes` | Time to confirm a change, 2 to 60 minutes (default 10) |
| `revision` | Increase it to apply again a configuration that was rolled back |
| `confirm` | Hash of the pending configuration, to keep it |

IPv4 DHCP and IPv6 link-local addressing stay enabled on every physical port.

In the `static` mode, slapos format takes the partition addresses from the
prefix of `static-ipv6.address`. With the default settings of the ORS
(`ipv6_prefixshift = 7`), the prefix must be /56 or shorter. The instance shows
a warning when the prefix is too long.

## Confirmation of a network change

1. Change the `network` parameters and submit.
2. The instance publishes `network-status = pending`, `network-hash` and
   `network-confirm-deadline`. Its promise fails until you confirm.
3. Check that the ORS is still reachable. Copy `network-hash` into the
   `confirm` parameter and submit again before the deadline.
4. The instance publishes `network-status = committed`.

Without a confirmation, the ORS restores the previous configuration at the
deadline, and the instance publishes `network-status = rejected`. A reboot
also restores the previous configuration of a pending change.

A change that gives the same result as the committed configuration is
committed at once.

## Published parameters

`network-status`, `network-hash`, `network-confirm-deadline`, `warning`,
`ipv6-interface`, `ipv6-mode`, `re6stnet`, `interfaces`, `default-routes`,
`dns-servers`, `slapos-master-url`, `slapos-computer-id`,
`slapos-certificate`, and the monitor parameters.
