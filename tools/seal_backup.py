#!/usr/bin/env python3
"""Encrypt or verify and open an AuthWire backup for off-host storage on Linux."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


AGE = '/usr/bin/age'
BLOCK_SIZE = 1024 * 1024
RECIPIENT = re.compile(r'age1[023456789acdefghjklmnpqrstuvwxyz]{58}')
IDENTITY = re.compile(rb'AGE-SECRET-KEY-1[023456789ACDEFGHJKLMNPQRSTUVWXYZ]{58}')


def regular_input(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Input must be a regular file')
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


def copy_and_hash(source, target):
    digest = hashlib.sha256()
    for block in iter(lambda: source.read(BLOCK_SIZE), b''):
        target.write(block)
        digest.update(block)
    return digest.hexdigest()


def seal(source, target, recipient):
    if not RECIPIENT.fullmatch(recipient):
        raise ValueError('A native age X25519 recipient is required')
    with subprocess.Popen(
        [AGE, '--encrypt', '--recipient', recipient], stdin=subprocess.PIPE,
        stdout=target, stderr=subprocess.DEVNULL,
    ) as process:
        try:
            with process.stdin:
                digest = copy_and_hash(source, process.stdin)
        except BrokenPipeError:
            raise ValueError('age encryption failed') from None
        if process.wait():
            raise ValueError('age encryption failed')
    return digest


def open_sealed(source, target, identity_path):
    with regular_input(identity_path) as identity:
        mode = os.fstat(identity.fileno())
        if mode.st_uid != os.geteuid() or mode.st_mode & 0o077:
            raise ValueError('Identity file must be private and owned by the operator')
        content = identity.read(4097)
        keys = [line for line in content.splitlines() if line and not line.startswith(b'#')]
        if len(content) > 4096 or len(keys) != 1 or not IDENTITY.fullmatch(keys[0]):
            raise ValueError('Identity file must contain one native age X25519 key')
        identity.seek(0)
        with subprocess.Popen(
            [AGE, '--decrypt', '--identity', f'/proc/self/fd/{identity.fileno()}'],
            stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            pass_fds=(identity.fileno(),),
        ) as process:
            with process.stdout:
                digest = copy_and_hash(process.stdout, target)
            if process.wait():
                raise ValueError('age decryption failed')
    return digest


def run(args):
    if not re.fullmatch(r'[a-fA-F0-9]{64}', args.sha256):
        raise ValueError('Expected SHA-256 must contain 64 hexadecimal characters')
    parent = args.output.parent.absolute()
    if parent != parent.resolve(strict=True):
        raise ValueError('Output directory must use a canonical path without symlinks')
    mode = parent.stat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.geteuid() or mode.st_mode & 0o077:
        raise ValueError('Output directory must be private and owned by the operator')
    output = parent / args.output.name
    if os.path.lexists(output):
        raise FileExistsError(f'Output already exists: {output}')

    with regular_input(args.input) as source, tempfile.TemporaryDirectory(dir=parent) as work:
        staged = Path(work) / 'archive'
        with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as target:
            if args.operation == 'seal':
                digest = seal(source, target, args.recipient)
            else:
                digest = open_sealed(source, target, args.identity)
            if digest != args.sha256.lower():
                raise ValueError('Original archive SHA-256 mismatch')
            target.flush()
            os.fsync(target.fileno())
        os.link(staged, output)
    print(f'{output} (original SHA-256 {digest})')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    encrypt = commands.add_parser('seal')
    encrypt.add_argument('--recipient', required=True)
    decrypt = commands.add_parser('open')
    decrypt.add_argument('--identity', required=True, type=Path)
    for command in (encrypt, decrypt):
        command.add_argument('--input', required=True, type=Path)
        command.add_argument('--output', required=True, type=Path)
        command.add_argument('--sha256', required=True)
    try:
        run(parser.parse_args())
    except (OSError, RuntimeError, ValueError) as error:
        print(f'Backup packaging failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
