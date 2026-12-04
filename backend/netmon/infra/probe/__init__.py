"""[infra-S6] S6-02 protocol probes of the kind `probe` (architecture § IT.11.3, IT.11.5).

`tcp.py` (egress-checked connects), `tls_cert.py` (handshake, certificate fields, chain / name
check), `smtp.py` (banner, EHLO, STARTTLS, QUIT — never a mail command), `rootdse.py` (the
anonymous RootDSE read), `dns.py` (one query to the device as the DNS server).

Every probe goes to the **bound device's own host** only, sends **no credential**, and every
connect is egress-checked at request time and again at connect (NL-2). Nothing a server says is
stored except the fields of IT.11.3 (no banner, no transcript: NL-3). Collector code: no
database."""
