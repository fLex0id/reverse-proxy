#!/usr/bin/env python3
"""Exercise admission and targeted session revocation with a real Hysteria binary."""

import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('client_hy2', ROOT / 'src/py/client_hy2.py')
backend = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backend)


def start(stack, arguments, log):
    with log.open('wb') as stream:
        proc = subprocess.Popen(arguments, stdout=stream, stderr=subprocess.STDOUT,
                                env=dict(os.environ, HYSTERIA_DISABLE_UPDATE_CHECK='1'))
    def stop():
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    stack.callback(stop)
    return proc


def wait_for(test, limit=12):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if test():
            return True
        time.sleep(0.25)
    return False


def listening(port):
    try:
        with socket.create_connection(('127.0.0.1', port), 0.3):
            return True
    except OSError:
        return False


def curl(port):
    return subprocess.run(['curl', '-fsS', '--max-time', '3', '--noproxy', '', '--proxy',
                           f'socks5h://127.0.0.1:{port}', 'http://127.0.0.1:12860/'],
                          capture_output=True, timeout=5).stdout == b'fixture\n'


def write(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)


def exercise(binary, workspace, protocol):
    workspace.mkdir(mode=0o700)
    db = workspace / 'clients.json'
    write(db, {})
    secret = workspace / 'stats-secret'
    secret.write_text('v' * 36 + '\n')
    secret.chmod(0o600)
    cert = workspace / 'cert.pem'
    key = workspace / 'key.pem'
    name = 'rp-client-test.invalid'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-keyout', str(key), '-out', str(cert), '-subj', f'/CN={name}',
                    '-addext', f'subjectAltName=DNS:{name}'], check=True, capture_output=True)
    pin = subprocess.check_output(['openssl', 'x509', '-in', str(cert), '-noout', '-fingerprint', '-sha256'],
                                  text=True).strip().split('=', 1)[1]
    obfs = 's' * 36
    for user in ('alice', 'bob'):
        backend.mutate(db, 'add', user, protocol, secret)
    conf = {'listen': '127.0.0.1:12800', 'tls': {'cert': str(cert), 'key': str(key)},
            'auth': {'type': 'http', 'http': {'url': f'http://127.0.0.1:{backend.AUTH_PORT}/{protocol}'}},
            'trafficStats': {'listen': f'127.0.0.1:{backend.STATS_PORT[protocol]}', 'secret': 'v' * 36}}
    if protocol == 'hy2o':
        conf['obfs'] = {'type': 'salamander', 'salamander': {'password': obfs}}
    config = workspace / 'server.json'
    write(config, conf)
    with ExitStack() as stack:
        start(stack, [sys.executable, '-I', str(ROOT / 'src/py/client_hy2.py'), '--db', str(db), 'serve'],
              workspace / 'auth.log')
        assert wait_for(lambda: listening(backend.AUTH_PORT)), 'auth-not-ready'
        start(stack, [str(binary), 'server', '-c', str(config)], workspace / 'server.log')
        assert wait_for(lambda: listening(backend.STATS_PORT[protocol])), 'server-not-ready'
        for user, port in (('alice', 12851), ('bob', 12852)):
            config = workspace / f'{user}.json'
            profile, _ = backend.profile(backend.load(db)[user], user, '127.0.0.1', 12800, name, pin, obfs)
            profile['socks5']['listen'] = f'127.0.0.1:{port}'
            write(config, profile)
            start(stack, [str(binary), 'client', '-c', str(config)], workspace / f'{user}.log')
            assert wait_for(lambda: curl(port)), 'client-traffic-not-ready'
        assert backend.total_bytes([protocol], secret) > 0, 'real-payload-counter-empty'
        backend.mutate(db, 'revoke', 'alice', None, secret)
        assert wait_for(lambda: not curl(12851)), 'revoked-session-still-working'
        assert curl(12852), 'other-client-interrupted'
        assert 'alice' not in backend.load(db), 'revocation-not-recorded'


class HTTP(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'fixture\n')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('binary', type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix='rp-hy2-client-auth-') as name, ThreadingHTTPServer(('127.0.0.1', 12860), HTTP) as http:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        for protocol in ('hy2', 'hy2o'):
            exercise(args.binary.resolve(), Path(name) / protocol, protocol)
            print(f'PASS {protocol}: two clients, payload counters, revocation of one live session', flush=True)
        http.shutdown()


if __name__ == '__main__':
    main()
