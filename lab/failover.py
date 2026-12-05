#!/usr/bin/env python3
"""Measure client recovery during a bounded outage on the authorized lab pair."""

import argparse
import ipaddress
import json
from pathlib import Path
import shlex
import statistics
import subprocess
import time
import uuid

TRANSPORTS = {
    'reality-xhttp2': ('tcp', 8443), 'reality-xhttp': ('tcp', 443),
    'hy2-wg': ('udp', 443), 'hy2o-wg': ('udp', 8443),
}
PROBE = ('ip netns exec rp-lab-client curl -4 -fsS --noproxy "*" --connect-timeout 2 '
         '--max-time 3 https://1.1.1.1/cdn-cgi/trace -o /dev/null')


def run(host, command, timeout=420):
    try:
        return subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', host, command],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess([], 124, '', 'SSH or command timed out')


def record(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def trial(args, out, transport):
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for mode in (transport, 'auto'):
        response = run(args.lab1, 'rp tunnel ' + mode)
        (out / ('mode-' + mode + '.log')).write_text(response.stdout + response.stderr)
        if response.returncode:
            return {'result': 'NOT_TESTED', 'reason': 'Could not prepare the chosen automatic transport'}
    if run(args.client, PROBE, timeout=10).returncode:
        return {'result': 'NOT_TESTED', 'reason': 'WireGuard client preflight failed'}
    protocol, default_port = TRANSPORTS[transport]
    port = args.port or default_port
    token = uuid.uuid4().hex[:8]
    table = 'rp_lab_failover_' + token
    restore = 'rp-lab-failover-restore-' + token
    inject = 'rp-lab-failover-inject-' + token
    delete = f'nft delete table inet {table}'
    rule = (f'table inet {table} {{\n chain out {{\n  type filter hook output priority -10; policy accept;\n'
            f'  ip daddr {args.lab1_ip} {protocol} dport {port} counter drop\n }}\n}}\n')

    def on_vps2(command, timeout=18):
        if args.vps2_via_rp:
            return run(args.lab1, shlex.join(['rp', 'ssh', command]), timeout=timeout)
        return run(args.lab2, command, timeout=timeout)

    before = on_vps2('cat /var/lib/rp/active')
    if before.returncode or before.stdout.strip() != transport:
        return {'result': 'NOT_TESTED', 'reason': 'Configured transport was not active before the fault'}
    armed = on_vps2(f'systemd-run --quiet --collect --unit={restore} --on-active={args.window + 45}s '
                    f'/usr/sbin/{delete}')
    if armed.returncode:
        return {'result': 'NOT_TESTED', 'reason': 'Could not arm independent cleanup'}
    records = []
    recovered = None
    alternate = None
    observed = False
    try:
        # The command returns over the working path before systemd applies the drop.
        action = 'printf %s ' + shlex.quote(rule) + ' | /usr/sbin/nft -f -'
        scheduled = on_vps2(f'systemd-run --quiet --collect --unit={inject} --on-active=3s '
                            + shlex.join(['/usr/bin/bash', '-c', action]))
        if scheduled.returncode:
            return {'result': 'NOT_TESTED', 'reason': 'Could not schedule fault injection'}
        started = time.monotonic()
        failed = False
        while time.monotonic() - started < args.window:
            response = run(args.client, PROBE, timeout=10)
            elapsed = time.monotonic() - started
            records.append({'seconds_since_scheduling': round(elapsed, 3), 'rc': response.returncode})
            record(out / 'probes.json', records)
            # rc=255 identifies SSH failure in the test controller, not a tunnel failure.
            if elapsed >= 3 and response.returncode in (7, 28, 35, 56):
                failed = True
            if failed and response.returncode == 0:
                state = on_vps2(f'cat /var/lib/rp/active; nft list table inet {table}')
                first, _, body = state.stdout.partition('\n')
                observed = any(word.isdigit() and int(word) > 0
                               for word in (line.split('counter packets ', 1)[1].split()[0]
                                           for line in body.splitlines() if 'counter packets ' in line))
                if state.returncode == 0 and observed and first in TRANSPORTS and first != transport:
                    recovered, alternate = round(elapsed, 3), first
                    break
            time.sleep(1)
    finally:
        cleanup = on_vps2(f'nft list table inet {table}; {delete} && systemctl stop {restore}.timer; '
                          'journalctl --namespace=rp -u rp-watch --since "10 minutes ago" --no-pager')
        (out / 'watch-and-rule.log').write_text(cleanup.stdout + cleanup.stderr)
    if recovered is None:
        return {'result': 'FAIL', 'reason': 'No verified alternate recovery within the observation window',
                'seconds': None, 'drop_verified': observed}
    return {'result': 'PASS', 'from': transport, 'to': alternate, 'seconds': recovered,
            'drop_verified': observed, 'over_guide': recovered > args.guide}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('lab1', 'client', 'output'):
        parser.add_argument('--' + name, required=True)
    remote = parser.add_mutually_exclusive_group(required=True)
    remote.add_argument('--lab2')
    remote.add_argument('--vps2-via-rp', action='store_true')
    parser.add_argument('--lab1-ip', type=ipaddress.IPv4Address, required=True)
    parser.add_argument('--transport', choices=(*TRANSPORTS, 'all'), default='reality-xhttp2')
    parser.add_argument('--port', type=int, help='actual ingress port for a single transport')
    parser.add_argument('--trials', type=int, default=1)
    parser.add_argument('--window', type=int, default=240)
    parser.add_argument('--guide', type=int, default=120, help='reporting guide, does not determine PASS')
    args = parser.parse_args()
    if not (1 <= args.trials <= 30 and 30 <= args.window <= 900 and args.guide > 0):
        parser.error('invalid trial count, observation window or reporting guide')
    if args.port is not None and (args.transport == 'all' or not 1 <= args.port <= 65535):
        parser.error('--port requires one transport and port 1..65535')
    output = Path(args.output)
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    results = []
    for transport in (TRANSPORTS if args.transport == 'all' else (args.transport,)):
        for number in range(1, args.trials + 1):
            directory = output if args.trials == 1 and args.transport != 'all' else output / transport / str(number)
            sample = {'transport': transport, 'trial': number, **trial(args, directory, transport)}
            record(directory / 'result.json', sample)
            results.append(sample)
            print(json.dumps(sample), flush=True)
    measurements = {}
    for transport in {row['transport'] for row in results}:
        values = sorted(row['seconds'] for row in results if row['transport'] == transport and row['result'] == 'PASS')
        measurements[transport] = {'seconds': values, 'median_s': statistics.median(values) if values else None,
                                   'worst_s': max(values) if values else None}
    record(output / 'distribution.json', {'measurements': measurements, 'guide_s': args.guide, 'trials': results})
    return int(any(row['result'] != 'PASS' for row in results))


if __name__ == '__main__':
    raise SystemExit(main())
