"""Read-only publication of signed public revocation lists; never unlocks a CA."""
import base64

from cryptography.hazmat.primitives.serialization import Encoding

from .pki import PKIError, instant
from .radius_trust import MATERIAL_COLUMNS, authority_rows, validated_lists
from .root_crl import RootCRLService


def public_crls(state, *, issuer_sha256=None, now=None):
    now = instant(now)
    # One read-only SQLite snapshot keeps the authority and both CRLs together.
    with RootCRLService(state).connect() as db:
        if issuer_sha256 is None:
            row = db.execute(f'SELECT {MATERIAL_COLUMNS} FROM pki_authority WHERE id=1').fetchone()
        else:
            row = dict(authority_rows(db)).get(issuer_sha256)
            if row is None:
                raise KeyError(issuer_sha256)
        if row is None:
            raise PKIError('AUTHORITY_MISSING')
        _, _, root_list, issuer_list = validated_lists(db, row, now, publish_revocations=issuer_sha256 is not None)
        result = {'version': 1}
        for name, (crl, _) in (('root_crl', root_list), ('issuer_crl', issuer_list)):
            der = crl.public_bytes(Encoding.DER)
            if len(der) > 1048576 or len(crl) > 25000:
                raise PKIError('CRL_PUBLIC_LIMIT')
            result[name] = base64.b64encode(der).decode('ascii')
        return result
