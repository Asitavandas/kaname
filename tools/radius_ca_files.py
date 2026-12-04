"""Plan pinned CA files and signed CRLs for an overlapping RADIUS runtime."""
from dataclasses import dataclass
import hashlib

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from kaname.pki import PKIError
from kaname.radius_trust import validated_lists


MARKER = '.ca-overlap'
PEM = Encoding.PEM


@dataclass
class CAFiles:
    certificates: dict
    roots: dict
    issuers: list
    crls: dict


def certificate_name(cert):
    return cert.fingerprint(hashes.SHA256()).hex() + '-ca.pem'


def crl_name(cert):
    # A renewal with the same name and signing key uses the same CRL identity.
    key = cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(cert.subject.public_bytes() + key).hexdigest() + '-crl.pem'


def overlap_files(db, rows, now):
    if len(rows) != 2:
        raise PKIError('TWO_AUTHORITIES_REQUIRED')
    files = CAFiles({}, {}, [], {})
    for fingerprint, material in rows:
        root, issuer, root_list, issuer_list = validated_lists(
            db, material, now, expired_ok=True, publish_revocations=True)
        if issuer.fingerprint(hashes.SHA256()).hex() != fingerprint:
            raise PKIError('ISSUER_IDENTITY_MISMATCH')
        files.roots[certificate_name(root)] = root.public_bytes(PEM)
        files.issuers.append(issuer)
        for cert, crl in ((root, root_list), (issuer, issuer_list)):
            files.certificates[certificate_name(cert)] = cert.public_bytes(PEM)
            filename = crl_name(cert)
            existing = files.crls.get(filename)
            if existing and existing[1][0].public_bytes(PEM) != crl[0].public_bytes(PEM):
                raise PKIError('CONFLICTING_CRLS_FOR_SAME_SIGNER')
            files.crls[filename] = (cert, crl)
    # Existing appliance status reads these paths for the active chain.
    active_issuer = files.issuers[0]
    files.certificates['root-ca.pem'] = files.certificates.pop(next(iter(files.roots)))
    files.certificates['issuer-ca.pem'] = files.certificates.pop(certificate_name(active_issuer))
    files.crls['issuer-crl.pem'] = files.crls.pop(crl_name(active_issuer))
    return files
