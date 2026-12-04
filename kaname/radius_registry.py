"""Read-only certificate binding registry for the trusted TLS boundary.

No registration or enrollment API exists here. A future authenticated issuer
must atomically write a client certificate and its immutable account binding.
Synthetic bindings in tests do not authorize customer endpoint enrollment.
"""
import sqlite3
from datetime import datetime, timezone

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import ExtendedKeyUsageOID

from .radius import CertificateBinding, CertificateReference, VerifiedClientCertificate
from .radius_trust import TABLE as RETAINED_TABLE, checked_authority
from .root_crl import TABLE as ROOT_CRL_TABLE, authority as root_authority, enforce_if_present


class CertificateRegistry:
    def __init__(self, store):
        self.store = store

    def lookup(self, reference):
        if type(reference) not in (CertificateReference, VerifiedClientCertificate):
            return None
        try:
            now = datetime.now(timezone.utc)
            with self.store.connect() as db:
                tables = {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'pki_authority', 'pki_certificates', 'radius_certificate_bindings'} <= tables:
                    return None
                # One read transaction pins CA, revocation and binding together.
                db.execute('BEGIN')
                active = db.execute('SELECT issuer_cert FROM pki_authority WHERE id=1').fetchone()
                if active is None:
                    return None
                issuer = x509.load_pem_x509_certificate(active[0])
                active_fingerprint = issuer.fingerprint(hashes.SHA256()).hex()
                retained = db.execute('''SELECT issuer_sha256,root_cert,issuer_cert,crl,crl_number
                    FROM pki_retained_authorities WHERE issuer_sha256<>? LIMIT 2''', (active_fingerprint,)).fetchall() if RETAINED_TABLE in tables else []
                verified = type(reference) is VerifiedClientCertificate
                if len(retained) > 1 or (retained and not verified):
                    return None
                if not verified and reference.issuer_sha256 != active_fingerprint:
                    return None
                fingerprints = [active_fingerprint, *(material[0] for material in retained)]
                placeholders = ','.join('?' for _ in fingerprints)
                rows = db.execute(f'''SELECT b.domain,b.object_guid,b.sid,b.kind,b.active,c.certificate,c.revoked_at,b.issuer_sha256
                    FROM radius_certificate_bindings b JOIN pki_certificates c ON c.serial=b.serial
                    WHERE b.issuer_sha256 IN ({placeholders}) AND b.serial=? LIMIT 2''',
                    (*fingerprints, reference.serial)).fetchall()
                if len(rows) != 1:
                    return None
                row = rows[0]
                retirement = db.execute('SELECT retire_at FROM device_retirements WHERE serial=?',
                    (reference.serial,)).fetchone() if 'device_retirements' in tables else None
                if row[6] is not None or row[4] not in (0, 1):
                    return None
                cert = x509.load_pem_x509_certificate(row[5])
                if verified and cert.fingerprint(hashes.SHA256()).hex() != reference.sha256:
                    return None
                issuer_fingerprint = row[7]
                if retained:
                    if issuer_fingerprint == active_fingerprint:
                        material = db.execute('SELECT root_cert,issuer_cert,crl,crl_number FROM pki_authority WHERE id=1').fetchone()
                    else:
                        material = retained[0][1:]
                    issuer, crl = checked_authority(db, material, now)
                    if issuer.fingerprint(hashes.SHA256()).hex() != issuer_fingerprint:
                        return None
                    if crl.get_revoked_certificate_by_serial_number(cert.serial_number) is not None:
                        return None
                elif ROOT_CRL_TABLE in tables:
                    root_pem, = db.execute('SELECT root_cert FROM pki_authority WHERE id=1').fetchone()
                    root, issuer = root_authority(root_pem, active[0], now)
                    enforce_if_present(db, root, issuer, now)
            cert.verify_directly_issued_by(issuer)
            if retirement and now >= datetime.fromisoformat(retirement[0]):
                return None
            if format(cert.serial_number, 'x') != reference.serial or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
                return None
            if cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
                return None
            if set(cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) != {ExtendedKeyUsageOID.CLIENT_AUTH}:
                return None
            if not cert.extensions.get_extension_for_class(x509.KeyUsage).value.digital_signature:
                return None
            binding_reference = CertificateReference(issuer_fingerprint, reference.serial)
            return CertificateBinding(binding_reference, *row[:4], active=bool(row[4]))
        except (ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm, x509.ExtensionNotFound, x509.DuplicateExtension, sqlite3.Error, OSError):
            return None
