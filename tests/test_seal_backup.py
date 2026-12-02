import hashlib
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / 'tools' / 'seal_backup.py'


@unittest.skipUnless(Path('/usr/bin/age').is_file() and Path('/usr/bin/age-keygen').is_file(),
                     'Ubuntu age package required')
class BackupPortabilityTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.identity = self.root / 'identity.txt'
        self.recipient = self.generate_key(self.identity)
        self.source = self.root / 'backup.tar.gz'
        with tarfile.open(self.source, 'w:gz') as archive:
            payload = os.urandom(256 * 1024)
            member = tarfile.TarInfo('synthetic-fixture.bin')
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
        self.sha256 = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.sealed = self.root / 'backup.tar.gz.age'
        self.restored = self.root / 'restored.tar.gz'

    @staticmethod
    def generate_key(path):
        subprocess.run(['/usr/bin/age-keygen', '-o', str(path)], check=True, capture_output=True)
        return subprocess.check_output(['/usr/bin/age-keygen', '-y', str(path)], text=True).strip()

    def invoke(self, operation, source, target, *options, sha256=None):
        return subprocess.run(
            [sys.executable, str(TOOL), operation, '--input', str(source), '--output', str(target),
             '--sha256', self.sha256 if sha256 is None else sha256, *options],
            capture_output=True, text=True, timeout=10,
        )

    def seal(self, sha256=None):
        return self.invoke('seal', self.source, self.sealed, '--recipient', self.recipient, sha256=sha256)

    def open(self, identity=None, sha256=None):
        return self.invoke('open', self.sealed, self.restored, '--identity', str(identity or self.identity),
                           sha256=sha256)

    def succeeded(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def rejected(self, result, output, message):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertFalse(output.exists())
        self.assertFalse(any(path.is_dir() for path in self.root.iterdir()))

    def test_transfer_round_trip_and_private_output(self):
        original = self.source.read_bytes()
        self.succeeded(self.seal())
        self.assertTrue(self.sealed.read_bytes().startswith(b'age-encryption.org/v1\n'))
        self.assertEqual(stat.S_IMODE(self.sealed.stat().st_mode), 0o600)
        self.source.unlink()
        self.succeeded(self.open())
        self.assertEqual(self.restored.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.restored.stat().st_mode), 0o600)

    def test_refuses_wrong_digest_on_both_sides(self):
        self.rejected(self.seal(sha256='0' * 64), self.sealed, 'SHA-256 mismatch')
        self.succeeded(self.seal())
        self.rejected(self.open(sha256='0' * 64), self.restored, 'SHA-256 mismatch')

    def test_refuses_wrong_key(self):
        self.succeeded(self.seal())
        other = self.root / 'other-identity.txt'
        self.generate_key(other)
        self.rejected(self.open(identity=other), self.restored, 'age decryption failed')

    def test_rejects_tampered_ciphertext_after_multiple_chunks(self):
        self.succeeded(self.seal())
        ciphertext = bytearray(self.sealed.read_bytes())
        ciphertext[-1] ^= 1
        self.sealed.write_bytes(ciphertext)
        self.rejected(self.open(), self.restored, 'age decryption failed')

    def test_does_not_overwrite_existing_output(self):
        self.succeeded(self.seal())
        self.restored.write_bytes(b'existing data')
        result = self.open()
        self.assertEqual(result.returncode, 1)
        self.assertIn('already exists', result.stderr)
        self.assertEqual(self.restored.read_bytes(), b'existing data')

    def test_requires_a_private_regular_identity(self):
        self.succeeded(self.seal())
        symlink = self.root / 'identity-link'
        symlink.symlink_to(self.identity)
        result = self.open(identity=symlink)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.restored.exists())
        self.identity.chmod(0o644)
        self.rejected(self.open(), self.restored, 'Identity file must be private')


if __name__ == '__main__':
    unittest.main()
