"""Disposable GitHub-hosted VM installation check. Never run on user runners."""
import http.client
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from . import linux_install
from .linux_prepare import prepare


def check_failed_first_install(stage, prepared):
    import grp
    import pwd

    before = linux_install.HOSTS.read_bytes()
    directories = (linux_install.PRODUCT, linux_install.STATE, linux_install.SETTINGS)
    existing = {path: set(path.parent.glob('.kaname-lab-failed-*')) for path in directories}
    health = linux_install.healthy_panel

    def inject_failed_health_check(listen):
        if not health(listen):
            raise AssertionError('Fresh HTTPS service did not start before injected failure')
        return False

    args = SimpleNamespace(source_digest=prepared['source_digest'], domain='fixture.invalid',
                           dc_ip='127.0.0.1', dc_fqdn='dc01.fixture.invalid', listen_ip='127.0.0.1', name=None)
    with patch.object(linux_install, '__file__', str(stage / 'tools/linux_install.py')), \
         patch.object(linux_install, 'healthy_panel', side_effect=inject_failed_health_check):
        try:
            linux_install.install(args)
        except RuntimeError as error:
            assert 'Verified HTTPS health check failed. New AuthWire installation rolled back.' in str(error), str(error)
        else:
            raise AssertionError('First installation succeeded despite the failed health check')

    assert linux_install.HOSTS.read_bytes() == before
    assert not linux_install.UNIT.exists()
    assert not Path('/etc/systemd/system/multi-user.target.wants/kaname-lab.service').is_symlink()
    assert not any(path.exists() for path in directories)
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(linux_install.ACCOUNT)
        except KeyError:
            continue
        raise AssertionError('Temporary service identity still exists')
    for path, expected in zip(directories, ('source/kaname/server.py', 'kaname.sqlite3', 'web.key'), strict=True):
        new = set(path.parent.glob('.kaname-lab-failed-*')) - existing[path]
        assert len(new) == 1
        diagnostic = new.pop()
        assert diagnostic.stat().st_uid == 0 and diagnostic.stat().st_mode & 0o777 == 0o700
        assert (diagnostic / path.name / expected).is_file()
    print(json.dumps({'first_install_failed_health_rolled_back': True, 'private_diagnostics_saved': True}))


def main():
    if os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted' or os.geteuid() != 0:
        raise SystemExit('Installation fixture is restricted to disposable GitHub-hosted CI')
    listeners = []
    stopped = threading.Event()
    def accept_loop(listener):
        while not stopped.is_set():
            try:
                connection, _ = listener.accept(); connection.close()
            except socket.timeout: pass
            except OSError: return
    for port in (88, 389):
        listener = socket.socket(); listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port)); listener.listen(5); listener.settimeout(0.2)
        listeners.append(listener)
        threading.Thread(target=accept_loop, args=(listener,), daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary) / 'source'
            prepared = prepare(Path(__file__).resolve().parent.parent, stage)
            check_failed_first_install(stage, prepared)
            result = subprocess.run(['/usr/bin/python3', str(stage / 'tools/linux_install.py'),
                '--source-digest', prepared['source_digest'], '--domain', 'fixture.invalid',
                '--dc-ip', '127.0.0.1', '--dc-fqdn', 'dc01.fixture.invalid', '--listen-ip', '127.0.0.1'],
                check=True, timeout=600)
            context = ssl.create_default_context(cafile='/etc/kaname-lab/web.crt')
            def request(method, path, value=None, extra=None):
                connection = http.client.HTTPSConnection('127.0.0.1', 8765, context=context, timeout=5)
                try:
                    headers = {'Origin': 'https://127.0.0.1:8765', 'Content-Type': 'application/json', **(extra or {})}
                    connection.request(method, path, json.dumps(value) if value is not None else None, headers)
                    response = connection.getresponse()
                    return response.status, json.loads(response.read()), response.getheader('Set-Cookie')
                finally: connection.close()
            status, health, _ = request('GET', '/healthz')
            assert status == 200 and health['product'] == 'AuthWire'
            status, actor, cookie = request('POST', '/api/auth/login', {'username': 'admin', 'password': 'Kaname'})
            assert status == 200 and '; Secure' in cookie
            cookie = cookie.split(';', 1)[0]
            status, session, _ = request('GET', '/api/auth/session', extra={'Cookie': cookie})
            assert status == 200
            status, _, _ = request('POST', '/api/auth/password', {'current': 'Kaname', 'new': 'fixture-password-changed'},
                {'Cookie': cookie, 'X-Kaname-CSRF': session['csrf']})
            assert status == 200
            subprocess.run(['systemctl', 'restart', 'kaname-lab.service'], check=True, timeout=70)
            # systemd Type=simple can report active before the HTTPS socket is ready.
            import time
            for attempt in range(20):
                try:
                    status, actor, cookie = request('POST', '/api/auth/login', {'username': 'admin', 'password': 'fixture-password-changed'})
                    if status == 200: break
                except OSError: time.sleep(0.5)
            else: raise AssertionError('Restart lost the edited admin password or service health')
            headers = {'Cookie': cookie.split(';',1)[0], 'X-Kaname-CSRF': actor['csrf']}
            status, ca, _ = request('POST','/api/pki/initialize',
                {'ca_password':'fixture-ca-upgrade-passphrase', 'confirm':'fixture-ca-upgrade-passphrase'},headers)
            assert status == 200
            # Reproduce legacy cache permissions without executing its contents.
            cache=Path('/opt/kaname-lab/source/kaname/__pycache__')
            cache.mkdir(exist_ok=True);cache.chmod(0o777)
            (cache/'fixture-untrusted.pyc').write_bytes(b'never execute fixture cache')
            subprocess.run(['/usr/bin/python3',str(stage/'tools/linux_update.py'),
                '--source-digest',prepared['source_digest']],check=True,timeout=120)
            assert not cache.exists()
            assert list(Path('/opt/kaname-lab/backups').glob('upgrade-*/bytecode/kaname/__pycache__/fixture-untrusted.pyc'))
            status, actor, cookie = request('POST','/api/auth/login',{'username':'admin','password':'fixture-password-changed'})
            assert status == 200
            status, updated, _ = request('GET','/api/state',extra={'Cookie':cookie.split(';',1)[0]})
            assert status == 200 and updated['pki_public']['root']['fingerprint_sha256'] == ca['root']['fingerprint_sha256']
            # Deliberate post-swap health failure must restore the exact prior
            # source directory and keep state/CA/admin credentials intact.
            from . import linux_update
            previous_inode=Path('/opt/kaname-lab/source').stat().st_ino
            with patch('tools.linux_update.health',return_value=False), patch('tools.linux_update.time.sleep',return_value=None):
                try: linux_update.update(stage,prepared['source_digest'])
                except ValueError: pass
                else: raise AssertionError('Injected upgrade failure did not reject')
            assert Path('/opt/kaname-lab/source').stat().st_ino == previous_inode
            for attempt in range(20):
                try:
                    status, _, _=request('POST','/api/auth/login',{'username':'admin','password':'fixture-password-changed'})
                    if status==200:break
                except OSError:time.sleep(0.5)
            else:raise AssertionError('Code rollback failed to restore the prior panel')
            user = subprocess.check_output(['systemctl', 'show', 'kaname-lab.service', '--property=User', '--value'], text=True).strip()
            assert user == 'kaname-lab'
            for binary in ('kinit',):
                assert Path('/usr/bin/' + binary).is_file()
            print(json.dumps({'installation_fixture': 'passed', 'tls_verified': True, 'non_root_service': True,
                'changed_password_survives_restart': True, 'real_ad_called': False, 'radius_started': False}))
            print(json.dumps({'upgrade_fixture':'passed', 'existing_ca_preserved':True,'changed_password_preserved':True,
                             'state_backup_created':True,'legacy_bytecode_quarantined':True,'rollback_after_health_failure':True,'real_ad_called':False,'radius_started':False}))
    except Exception:
        subprocess.run(['journalctl', '-u', 'kaname-lab.service', '-n', '40', '--no-pager'], check=False)
        raise
    finally:
        stopped.set()
        for listener in listeners: listener.close()
        subprocess.run(['systemctl', 'stop', 'kaname-lab.service'], check=False)


if __name__ == '__main__':
    main()
