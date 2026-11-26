# mail-server

- Local IMAP / SMTP mail server using Dovecot and Postfix
- Runs on port 10143 and 10025. This will be configurable at a later point
- Designed to be deployed on 4G / 5G base stations such as ORS

This SR can be used along with the `mail-server-relay` SR to connect to an 
external mail delivery service, or to perform load balancing on the sending
and receiving of e-mails.

## Certificate for mail clients

By default, Dovecot and Postfix use a self-signed certificate. Mail clients
must then accept this certificate, or disable the certificate checks.

To use a valid certificate, set the `mua-access` parameter:

```json
{
  "mua-access": {
    "imap-domain": "imap.example.com",
    "smtp-domain": "smtp.example.com"
  }
}
```

The instance then publishes `keystore-url` and `pinnedpubkey`. The private key
does not go through the SlapOS master: send it directly to the keystore, in a
PEM bundle with the certificate chain:

```sh
curl -T bundle.pem -E client.pem --pinnedpubkey <pinnedpubkey> -k <keystore-url>
```

- The bundle holds a private key, its certificate and the intermediate
  certificates. The certificate is used for each host name it is valid for,
  and the other host name keeps its certificate: send one certificate valid
  for the two host names, or one certificate for each host name. By default,
  the certificates must be signed by a public certificate authority. Set
  `mua-access/ca-certificate` to use a different root certificate.
- The client certificate (`-E`) must be signed by the same certificate
  authority, and its common name must be one of the two host names, or the
  wildcard for the parent domain of one of them, like `*.example.com`. The
  bundle itself can be used, even when its certificate is for server
  authentication only.

Dovecot serves the certificate of the IMAP host name. Postfix serves the
certificate of a host name when the client sends this name in the TLS SNI
extension. Other connections to Postfix, for example from the relays, get the
self-signed certificate.

The QR code of the webmail gives the two host names. It enables the
certificate checks of a host name only when its certificate is valid.
The webmail itself connects to the IPv6 address of the server, without
certificate checks.

Postfix uses `smtp-domain` as its host name, in the SMTP greeting, the HELO
name and the `Received` headers. Without `mua-access`, it uses the instance
name.
