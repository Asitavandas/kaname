"""Opt-in panel entry point for the isolated Connector directory routes."""
import sqlite3
import threading
import time

from .__main__ import main
from .connector_directory_jobs import ConnectorDirectoryJobs, POLL_PATH, PROOF_LIMIT, RESULT_PATH
from .directory import DirectoryError
from .server import DevelopmentServer, Handler


class ConnectorDirectoryServer(DevelopmentServer):
    def __init__(self, *args, **kwargs):
        if not kwargs.get('tls_cert') or not kwargs.get('tls_key'):
            raise ValueError('Connector directory routes require HTTPS')
        super().__init__(*args, **kwargs)
        self.connector_directory = ConnectorDirectoryJobs(self.operations, self.web_certificate)
        self.directory_gate = threading.BoundedSemaphore(2)
        self.directory_rate_lock = threading.Lock()
        self.directory_rates = {}
        self.RequestHandlerClass = ConnectorDirectoryHandler


class ConnectorDirectoryHandler(Handler):
    def do_POST(self):
        if self.path not in (POLL_PATH, RESULT_PATH):
            return super().do_POST()
        forbidden = ('Origin', 'Cookie', 'Authorization', 'Transfer-Encoding')
        required = ('Host', 'Content-Length', 'Content-Type')
        if (not self.server.tls or self.headers.get('Host') not in self.server.hosts or
                any(self.headers.get_all(name) for name in forbidden) or
                any(len(self.headers.get_all(name, [])) != 1 for name in required) or
                self.headers.get_content_type() != 'application/json'):
            self.respond(403, {'error': 'CONNECTOR_REQUEST_REJECTED'})
            return
        with self.server.directory_rate_lock:
            now = time.monotonic()
            rates = {key: value for key, value in self.server.directory_rates.items() if now-value[0] < 60}
            source = self.client_address[0]
            start, count = rates.get(source, (now, 0))
            busy = (source not in rates and len(rates) >= 64) or count >= 90
            if not busy:
                rates[source] = (start, count + 1)
            self.server.directory_rates = rates
        if busy or not self.server.directory_gate.acquire(blocking=False):
            self.respond(429, {'error': 'CONNECTOR_BUSY'})
            return
        try:
            size = int(self.headers['Content-Length'])
            limit = PROOF_LIMIT if self.path == RESULT_PATH else 4096
            if not 1 <= size <= limit:
                raise ValueError()
            raw = self.rfile.read(size)
            self.body_read = True
            if len(raw) != size:
                raise ValueError()
            jobs = self.server.connector_directory
            response = jobs.poll(raw) if self.path == POLL_PATH else jobs.complete(raw)
            self.respond(200, response)
        except (DirectoryError, ValueError, TypeError, KeyError, OSError):
            self.respond(403, {'error': 'CONNECTOR_REQUEST_REJECTED'})
        except sqlite3.Error as error:
            self.store_error(error)
        finally:
            self.server.directory_gate.release()


if __name__ == '__main__':
    main(server_factory=ConnectorDirectoryServer)
