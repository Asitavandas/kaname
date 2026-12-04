# RADIUS CRL publication and cache refresh

The database CRL is refreshed by the existing device signer maintenance. Before
this correction the native RADIUS CA directory was generated only at service
startup, so its CRL expired even though the database already held a valid newer
list. Certificate-free negative field acceptance must not use that broken state.

`tools/radius_crl_sync.py` runs as `kaname-lab`. It reads a consistent SQLite
snapshot in read-only mode, checks the existing runtime root/issuer pins, verifies
CA chain/constraints/validity, and checks the CRL signature, number and validity.
It rejects rollback, removed prior revocations, same-number replacement and
unsafe file/lock paths. Only the canonical runtime `ca/issuer-crl.pem` is replaced
atomically, retaining the existing OpenSSL hash link. It does not sign anything,
write business-state rows, alter policy or trust anchors, or restart RADIUS.

The timer runs once per minute only while the runtime CA directory exists. It
does not start or enable a stopped RADIUS service. Filesystem write access to the
private state directory allows SQLite WAL/SHM coordination; the database itself
is opened with `mode=ro` and no SQL write or application constructor is used.

Generated EAP configuration uses `ca_path_reload_interval = 300`. The pinned
FreeRADIUS 3.2.10 implementation refreshes its X509 store on a new TLS session
after that interval and clamps smaller values to 300 seconds. Publication and
cache pickup can therefore take approximately six minutes. Current certificate
registry checks still reject revoked/deactivated identities immediately; native
TLS expiration/revocation enforcement remains enabled and fails closed.

Installation uses tested root-owned source, refuses unknown existing timer units,
and verifies protected configuration and the primary RADIUS unit remain intact.
One initial RADIUS restart is necessary if the running EAP configuration lacks
the reload directive. Subsequent timer publication/cache refresh does not restart
the process. Stopping a RADIUS service intentionally remains respected.

The native protocol fixture first authenticates a synthetic computer, publishes
a newer signed CRL that revokes it while leaving its fixture registry row active,
waits the real 300-second interval, and verifies a TLS-level Access-Reject without
an authorization callback or process restart. No real AD, endpoint or production
CA is used. Unit fixtures cover signature/expiry/rollback/path/atomicity failures,
timer installation and rollback. Field acceptance still requires deployment and
observing the installed timer/status; source fixtures alone do not prove that.

Primary implementation references:
- https://github.com/FreeRADIUS/freeradius-server/blob/9071ea041b9172e52eabbba91619afaf3a238795/raddb/mods-available/eap
- https://github.com/FreeRADIUS/freeradius-server/blob/9071ea041b9172e52eabbba91619afaf3a238795/src/main/tls.c

## Published root CRL in application authorization

The RADIUS callback checks any published root CRL in the certificate binding
transaction. A stale or invalid published CRL, or a CRL that revokes the active
issuer, denies access. The post-directory binding check reads it again. Existing
installations without a published root CRL keep their previous behavior. This
check runs independently of native OpenSSL CA directory refresh.

## RADIUS authorization during CA overlap

The native EAP-TLS callback supplies the SHA-256 digest of the verified peer
leaf. Authorization matches it to the complete enrolled certificate and the
immutable issuer binding. While a previous issuer is retained alongside a
different active issuer, both generations require this digest and their
current, signed issuer and root CRLs.

For a rollover rehearsal, `python -m kaname.radius_trust --state-dir <directory>
--retain-current-issuer-sha256 <expected-fingerprint>` records the current
public chain and issuer CRL in an audited SQLite transaction. It requires a
current root CRL in the existing root ledger.

The generated runtime includes both trust chains and uses stable
OpenSSL lookup files for their signed CRLs. It can continue presenting a server
certificate issued by the retained chain. The timer verifies the installed
anchors and advances signed CRLs in place. A chain change goes through runtime
configuration generation and a controlled service rollout. Issuers sharing a
subject and signing key must use the same signed CRL for that identity.

The HTTPS feed at `/api/public/crls/<issuer-sha256>` serves the selected
active or retained chain. The Windows client selects this feed using its
installed issuer certificate and keeps the existing signature checks and HTTPS
pin. A scoped HTTP 404 can use the existing active-chain endpoint within the
same request limit.

An operator can submit externally signed PEM lists for the retained authority
using `python -m kaname.radius_trust --state-dir <directory>
--retained-issuer-sha256 <fingerprint> --root-crl <file> --issuer-crl <file>`.
Either list can be supplied individually. Both supplied lists are committed
together after checking signatures, freshness, sequence numbers and prior
revocations. The import uses the public certificate and existing CRL ledgers.

The native loopback proof generates the runtime with both chains, uses the
timer to publish a new retained issuer CRL, and checks that FreeRADIUS denies the
revoked leaf while the active chain continues to authenticate.

The active signer publishes revocations only for certificates it issued and
carries forward entries from its previous signed list. A device retirement
for a retained issuer is recorded and enforced in the registry. Publishing
that retirement in the retained CRL requires a signed update from its issuer.

The CA cutover rehearsal uses separately generated authorities and activates
the new server certificate in a disposable runtime. It checks the client's
trust in both server roots before the switch. The replay restores the
original signer and server certificate while retaining the successor trust
chain, the issuance records created during cutover and the newer signed CRL.
Run it with `python -m tools.radius_cutover_lab --radius-prefix <prefix>`.

To prepare a same-root successor from an authorized operator console, run
`python -m tools.radius_ca_stage --state-dir <state> --output <private-directory>
--expected-current-issuer-sha256 <fingerprint>`. Run the reviewed source from a
protected location and give it a private output parent outside the live state.
The operator enters the current CA passphrase in the console. The output
contains the public chain, initial signed CRL, encrypted successor issuer key
and manifest. Production still uses the original signer until a separate
approved activation.
