#!/usr/bin/env python3
"""Verify private access controls and fail-closed behavior on the three-host lab."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import time

from client_ingress_matrix import CLIENTS, HTTPS, SSH, prepare_client, probe, remote, transport_state


IPV6 = '2606:4700:4700::1111'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('lab1', 'client', 'hysteria', 'output'):
        parser.add_argument('--' + arg, required=True)
    args = parser.parse_args()
    evidence = Path(args.output)
    evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    records = {}

    def record(name, result, detail=None):
        records[name] = dict(result=result, detail=detail)
        (evidence / 'results.json').write_text(json.dumps(records, indent=2) + '\n')
        print(f'{result} {name}', flush=True)

    def vps2(command, **options):
        return remote(args.lab1, ['rp', 'ssh', command], **options)

    nonce = secrets.token_hex(4)
    remote(args.client, ['test', '-x', args.hysteria])
    if transport_state(args.lab1).get('mode') != 'auto':
        raise SystemExit('Fixture expects automatic transport selection')
    remote(args.lab1, ['systemctl', 'is-active', '--quiet', 'rp-xray'])
    remote(args.lab1, ['systemctl', 'is-active', '--quiet', 'rp-route-sync.timer'])
    folder = remote(args.client, ['mktemp', '-d', '/root/rp-ingress-security.XXXXXXXX']).stdout.decode().strip()
    client_units = {protocol: f'rp-audit-{protocol}-{nonce}' for protocol in ('hy2', 'hy2o')}
    created = set()
    restore = 'rp-audit-restore-' + nonce
    recorder = 'rp-audit-capture-' + nonce
    listener = 'rp-audit-private-' + nonce
    capture = None
    armed = False

    try:
        remote(args.lab1, ['rp', 'tunnel', 'reality-xhttp2'], timeout=480)
        for protocol, unit in client_units.items():
            created.add(protocol)
            prepare_client(args.lab1, args.client, args.hysteria, folder, protocol, unit, unit)
        for protocol in CLIENTS:
            baseline = probe(args.client, protocol, HTTPS, retries=5)
            if baseline.returncode:
                raise RuntimeError(f'{protocol} baseline failed with code {baseline.returncode}')
        private_server = shlex.join(['systemd-run', '--quiet', '--collect', '--unit=' + listener,
                                     '--property=RuntimeMaxSec=180', '/usr/bin/python3', '-m',
                                     'http.server', '17809', '--bind', '127.0.0.1', '--directory', '/var/empty'])
        remote(args.lab1, private_server)
        vps2(private_server)
        readiness = 'curl --noproxy "*" -sS -m 5 http://127.0.0.1:17809/ -o /dev/null'
        remote(args.lab1, readiness)
        vps2(readiness)
        for protocol in client_units:
            private = probe(args.client, protocol, 'http://127.0.0.1:17809/')
            record(f'{protocol} denied private listener on both VPS',
                   'PASS' if private.returncode in (7, 28, 52, 56, 97) else 'FAIL', private.returncode)
        vps2('systemctl stop ' + listener)
        remote(args.lab1, ['systemctl', 'stop', listener])
        predicate = (f'(dst host 1.1.1.1 and tcp dst port 443) or '
                     f'(ip6 and dst host {IPV6}) or dst port 53 or dst port 853')
        capture_command = ['systemd-run', '--wait', '--pipe', '--quiet', '--unit=' + recorder,
                           '--property=RuntimeMaxSec=130', 'tcpdump', '-i', 'ens18', '-Q', 'out',
                           '-U', '-nn', '-w', '-', predicate]
        with (evidence / 'vps1.pcap').open('wb') as packets, (evidence / 'capture.log').open('wb') as stderr:
            capture = subprocess.Popen([*SSH, args.lab1, shlex.join(capture_command)],
                                       stdout=packets, stderr=stderr)
            for _ in range(10):
                time.sleep(1)
                if (evidence / 'vps1.pcap').stat().st_size >= 24:
                    break
            else:
                raise RuntimeError('Capture did not produce a packet file header before the fault')
            remote(args.lab1, ['systemd-run', '--quiet', '--unit=' + restore, '--on-active=70s',
                              '/usr/bin/systemctl', 'start', 'rp-xray', 'rp-route-sync.timer'])
            armed = True
            remote(args.lab1, 'systemctl stop rp-route-sync.timer rp-route-sync.service && systemctl stop rp-xray')
            if remote(args.lab1, ['systemctl', 'is-active', 'rp-xray'], check=False).stdout.strip() != b'inactive':
                raise RuntimeError('Xray did not stop')
            query_names = {protocol: f'rp-audit-{nonce}-{protocol}.example.net' for protocol in CLIENTS}
            urls = {'IPv4': HTTPS, 'IPv6': f'https://[{IPV6}]/'}
            jobs = {(protocol, family): url for protocol in CLIENTS for family, url in urls.items()}
            jobs.update({(protocol, 'DNS name'): f'https://{name}/' for protocol, name in query_names.items()})
            with ThreadPoolExecutor(max_workers=9) as pool:
                running = {key: pool.submit(probe, args.client, key[0], url) for key, url in jobs.items()}
                for (protocol, family), future in running.items():
                    attempt = future.result()
                    result = 'PASS' if attempt.returncode in (5, 6, 7, 28, 35, 52, 56, 97) else 'FAIL'
                    record(f'{protocol} {family} during Xray outage', result, attempt.returncode)
            if remote(args.lab1, ['systemctl', 'is-active', 'rp-xray'], check=False).stdout.strip() != b'inactive':
                raise RuntimeError('Xray restarted during the observed outage')
            remote(args.lab1, ['systemctl', 'kill', '--signal=SIGINT', recorder])
            capture.wait(timeout=20)
            decoded = remote(args.client, ['tcpdump', '-nn', '-vv', '-r', '-'],
                             data=(evidence / 'vps1.pcap').read_bytes()).stdout.decode()
            local_exit = ' > 1.1.1.1.443:' in decoded
            local_dns = [protocol for protocol, name in query_names.items() if name in decoded]
            local_ipv6 = IPV6 in decoded
            record('VPS-1 WAN during outage', 'PASS' if not (local_exit or local_dns or local_ipv6) else 'FAIL',
                   dict(direct_ipv4=local_exit, plaintext_dns=local_dns, direct_ipv6=local_ipv6))
    finally:
        if armed:
            remote(args.lab1, ['systemctl', 'start', 'rp-xray', 'rp-route-sync.timer'])
            remote(args.lab1, ['systemctl', 'stop', restore + '.timer'], check=False)
        remote(args.lab1, ['systemctl', 'stop', recorder, listener], check=False)
        if capture and capture.poll() is None:
            capture.wait(timeout=20)
        for protocol in CLIENTS:
            if armed:
                resumed = probe(args.client, protocol, HTTPS, retries=5)
                record(f'{protocol} after service restoration', 'PASS' if resumed.returncode == 0 else 'FAIL',
                       resumed.returncode)
        vps2('systemctl stop ' + listener, check=False)
        for protocol in created:
            unit = client_units[protocol]
            remote(args.client, ['systemctl', 'stop', unit], check=False)
            removed = remote(args.lab1, ['rp', 'client', 'del', unit], check=False)
            record(f'{protocol} temporary account removed', 'PASS' if removed.returncode == 0 else 'FAIL',
                   removed.returncode)
        remote(args.client, ['rm', '-f', f'{folder}/hy2.json', f'{folder}/hy2o.json'])
        remote(args.client, ['rmdir', folder])
        restored = remote(args.lab1, ['rp', 'tunnel', 'auto'], timeout=480, check=False)
        record('starting transport policy restored', 'PASS' if restored.returncode == 0 else 'FAIL', restored.returncode)
    return int(any(item['result'] != 'PASS' for item in records.values()))


if __name__ == '__main__':
    raise SystemExit(main())
