#!/usr/bin/env python3
"""Check all client/transport combinations on a prepared three-machine lab."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import time


TRANSPORTS = ('reality-xhttp2', 'reality-xhttp', 'hy2-wg', 'hy2o-wg')
CLIENTS = {'wg': None, 'hy2': 14810, 'hy2o': 14811}
HTTPS = 'https://1.1.1.1/cdn-cgi/trace'
HTTPS_NAME = 'https://example.net/'
SSH = ('ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=8')


def remote(host, argv, *, timeout=60, data=None, check=True):
    command = argv if isinstance(argv, str) else shlex.join(argv)
    return subprocess.run([*SSH, host, command], input=data, capture_output=True, timeout=timeout, check=check)


def transport_state(lab1):
    status = remote(lab1, ['rp', 'ssh', 'rp mode status']).stdout.decode().splitlines()
    return dict(line.split('=', 1) for line in status if '=' in line)


def curl(protocol, url):
    route = (['ip', 'netns', 'exec', 'rp-lab-client'] if protocol == 'wg' else [])
    proxy = (['--noproxy', '*'] if protocol == 'wg' else
             ['--noproxy', '', '--socks5-hostname', f'127.0.0.1:{CLIENTS[protocol]}'])
    return [*route, 'curl', *proxy, '-fsS', '--max-time', '10', '-o', '/dev/null', url]


def probe(host, protocol, url, retries=1):
    for i in range(retries):
        response = remote(host, curl(protocol, url), check=False)
        if response.returncode == 0:
            break
        if i + 1 < retries:
            time.sleep(2)
    return response


def prepare_client(lab1, client, binary, folder, protocol, name, unit):
    remote(lab1, ['rp', 'client', 'add', name, protocol])
    profile = remote(lab1, ['cat', f'/root/rp-clients/{name}.hysteria.yaml']).stdout
    profile = json.loads(profile)
    profile['socks5']['listen'] = f'127.0.0.1:{CLIENTS[protocol]}'
    config = f'{folder}/{protocol}.json'
    remote(client, ['install', '-m', '600', '/dev/null', config])
    remote(client, ['tee', config], data=json.dumps(profile).encode())
    remote(client, ['systemd-run', '--quiet', '--collect', '--unit=' + unit, '--service-type=exec',
                    '--property=RuntimeMaxSec=3600', '--setenv=HYSTERIA_LOG_LEVEL=error',
                    '--setenv=HYSTERIA_DISABLE_UPDATE_CHECK=1', binary, 'client', '-c', config])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('lab1', 'client', 'hysteria', 'output'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    out = Path(args.output)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    records = []

    def record(transport, protocol, name, result, rc=None):
        row = dict(transport=transport, protocol=protocol, check=name, result=result, rc=rc)
        records.append(row)
        (out / 'results.json').write_text(json.dumps(records, indent=2) + '\n')
        print(json.dumps(row), flush=True)

    def results(protocol):
        https = probe(args.client, protocol, HTTPS, retries=6)
        named = probe(args.client, protocol, HTTPS_NAME) if https.returncode == 0 else None
        return protocol, https, named

    remote(args.client, ['test', '-x', args.hysteria])
    remote(args.client, ['ip', 'netns', 'exec', 'rp-lab-client', 'ip', 'link', 'show', 'wg0'])
    remote(args.lab1, 'rp ssh true && systemctl is-active --quiet rp-hy2-client && systemctl is-active --quiet rp-hy2o-client')
    state = transport_state(args.lab1)
    former_mode = state.get('mode', '')
    former_transport = state.get('active', '')
    if former_transport not in TRANSPORTS or former_mode not in ('auto', f'manual:{former_transport}'):
        raise SystemExit('Existing transport state could not be established; no changes made')
    nonce = secrets.token_hex(4)
    folder = remote(args.client, ['mktemp', '-d', '/root/rp-ingress-matrix.XXXXXXXX']).stdout.decode().strip()
    units = {protocol: f'rp-lab-{protocol}-{nonce}' for protocol in ('hy2', 'hy2o')}
    created = set()
    revoked = set()
    restored = False
    try:
        for protocol, unit in units.items():
            created.add(protocol)
            prepare_client(args.lab1, args.client, args.hysteria, folder, protocol, unit, unit)
        for transport in TRANSPORTS:
            pin = remote(args.lab1, ['rp', 'tunnel', transport], timeout=480, check=False)
            (out / f'{transport}-pin.log').write_bytes(pin.stdout + pin.stderr)
            if pin.returncode != 0:
                record(transport, None, 'pin', 'FAIL', pin.returncode)
                continue
            with ThreadPoolExecutor(max_workers=3) as pool:
                outcomes = list(pool.map(results, CLIENTS))
            for protocol, https, named in outcomes:
                (out / f'{transport}-{protocol}.log').write_bytes(https.stderr + (named.stderr if named else b''))
                ok = https.returncode == 0 and named is not None and named.returncode == 0
                record(transport, protocol, 'simultaneous outbound HTTPS by address and name', 'PASS' if ok else 'FAIL',
                       https.returncode if named is None else named.returncode)
        if probe(args.client, 'hy2', HTTPS).returncode == 0 and probe(args.client, 'hy2o', HTTPS).returncode == 0:
            # Leave the other client running when revoking the first one.
            remote(args.lab1, ['rp', 'client', 'del', units['hy2']])
            revoked.add('hy2')
            denied = probe(args.client, 'hy2', HTTPS)
            other = probe(args.client, 'hy2o', HTTPS)
            reconnect = remote(args.client,
                               ['env', 'HYSTERIA_LOG_LEVEL=error', 'HYSTERIA_DISABLE_UPDATE_CHECK=1',
                                'timeout', '15', args.hysteria, 'client', '-c', f'{folder}/hy2.json'],
                               timeout=25, check=False)
            (out / 'revoke-session.log').write_bytes(denied.stderr + other.stderr)
            (out / 'revoke-reconnect.log').write_bytes(reconnect.stdout + reconnect.stderr)
            blocked = (denied.returncode != 0 and reconnect.returncode not in (0, 124, 255) and
                       b'authentication error' in (reconnect.stdout + reconnect.stderr).lower())
            record(None, 'hy2', 'revoke current session, Salamander stays connected',
                   'PASS' if blocked and other.returncode == 0 else 'FAIL',
                   denied.returncode)
        else:
            record(None, 'hy2', 'revoke current session, Salamander stays connected', 'NOT_TESTED')
    finally:
        for protocol in created:
            unit = units[protocol]
            remote(args.client, ['systemctl', 'stop', unit], check=False)
            if protocol not in revoked:
                removed = remote(args.lab1, ['rp', 'client', 'del', unit], check=False)
                record(None, protocol, 'temporary credential cleanup',
                       'PASS' if removed.returncode == 0 else 'FAIL', removed.returncode)
        remote(args.client, ['rm', '-f', f'{folder}/hy2.json', f'{folder}/hy2o.json'])
        remote(args.client, ['rmdir', folder])
        restore = remote(args.lab1, ['rp', 'tunnel', 'auto' if former_mode == 'auto' else former_transport],
                         timeout=480, check=False)
        restored = restore.returncode == 0
        record(None, None, 'restore starting transport policy', 'PASS' if restored else 'FAIL', restore.returncode)
    return int(not restored or any(row['result'] != 'PASS' for row in records))


if __name__ == '__main__':
    raise SystemExit(main())
