#!/usr/bin/env python3
"""Credentials and admission for the independent Hysteria2 client ingress."""

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
from urllib.parse import quote, urlencode
import urllib.request


AUTH_PORT = 14710
STATS_PORT = {'hy2': 14711, 'hy2o': 14712}
SOCKS_PORT = 14713
PORTS = {'hy2': ('HY2C_PORT', 4443), 'hy2o': ('HY2CO_PORT', 5443)}
HOP_KEYS = {'hy2': 'HY2C_HOP_RANGE', 'hy2o': 'HY2CO_HOP_RANGE'}
RUNTIME = Path('/etc/rp-hy2-client')
NAME = re.compile(r'[A-Za-z0-9_-]{1,24}')
PASSWORD = re.compile(r'[A-Za-z0-9_-]{36}')
STATS_SECRET = re.compile(r'[A-Za-z0-9_-]{20,128}')
HOSTNAME = re.compile(r'(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?')


def enabled(cfg):
    protocols = (cfg.get('CLIENT_PROTOCOLS') or 'wg').split()
    if not protocols or len(protocols) != len(set(protocols)) or any(kind not in ('wg', *PORTS) for kind in protocols):
        raise ValueError('CLIENT_PROTOCOLS: допустимы wg, hy2 и hy2o')
    return tuple(kind for kind in protocols if kind in PORTS)


def ingress_port(cfg, protocol):
    key, default = PORTS[protocol]
    port = int(cfg.get(key, default))
    occupied = {443, 51821, int(cfg.get('WG_PORT', 0)), int(cfg.get('HY2_PORT', 443)),
                int(cfg.get('HY2O_PORT', 8443))}
    if not 1024 <= port <= 65535 or port in occupied:
        raise ValueError(f'{key}: выберите отдельный свободный UDP-порт от 1024 до 65535')
    return port


def hop_bounds(value):
    match = re.fullmatch(r'([1-9][0-9]{3,4})-([1-9][0-9]{3,4})', value)
    if match:
        first, last = map(int, match.groups())
        if 1024 <= first < last <= 65535:
            return first, last
    raise ValueError('Port Hopping: укажите диапазон не менее двух портов от 1024 до 65535')


def hop_ranges(cfg, reserved=()):
    configured = [(protocol, cfg.get(HOP_KEYS[protocol], '')) for protocol in enabled(cfg)]
    if not any(value for _, value in configured):
        return []
    ephemeral_first, ephemeral_last = map(int, Path('/proc/sys/net/ipv4/ip_local_port_range').read_text().split())
    occupied = {51821, int(cfg.get('WG_PORT') or 0), int(cfg.get('HY2_PORT') or 443),
                int(cfg.get('HY2O_PORT') or 8443), *reserved}
    occupied.update(ingress_port(cfg, protocol) for protocol, _ in configured)
    for path in ('/proc/net/udp', '/proc/net/udp6'):
        if Path(path).exists():
            occupied.update(int(row.split()[1].rsplit(':', 1)[1], 16)
                            for row in Path(path).read_text().splitlines()[1:] if row.strip())
    ranges = []
    for protocol, value in configured:
        if not value:
            continue
        first, last = hop_bounds(value)
        if first <= ephemeral_last and last >= ephemeral_first:
            raise ValueError(f'{value}: пересечение с диапазоном исходящих портов ОС {ephemeral_first}-{ephemeral_last}')
        conflict = min((port for port in occupied if first <= port <= last), default=None)
        if conflict is not None:
            raise ValueError(f'{value}: UDP/{conflict} уже занят или зарезервирован')
        if any(first <= previous_last and last >= previous_first for _, previous_first, previous_last in ranges):
            raise ValueError('Диапазоны Port Hopping Hysteria2 и Salamander пересекаются')
        ranges.append((protocol, first, last))
    return ranges


def server_config(cfg, protocol, bind):
    port = ingress_port(cfg, protocol)
    if len(enabled(cfg)) == 2 and ingress_port(cfg, 'hy2') == ingress_port(cfg, 'hy2o'):
        raise ValueError('клиентские UDP-порты должны различаться')
    socks_secret, stats_secret = cfg.get('HY2C_SOCKS_PASS', ''), cfg.get('HY2C_STATS_SECRET', '')
    if not STATS_SECRET.fullmatch(socks_secret) or not STATS_SECRET.fullmatch(stats_secret):
        raise ValueError('отсутствуют локальные учётные данные клиентской службы')
    # Hysteria installs its system resolver whenever an ACL is configured,
    # even with one catch-all rule. The sole SOCKS outbound forwards the name
    # unchanged to Xray so rp's split DNS remains the only client resolver.
    config = {
        'listen': f'{bind}:{port}',
        'tls': {'cert': str(RUNTIME / 'client.crt'), 'key': str(RUNTIME / 'client.key')},
        'auth': {'type': 'http', 'http': {'url': f'http://127.0.0.1:{AUTH_PORT}/{protocol}'}},
        'outbounds': [{'name': 'xr', 'type': 'socks5', 'socks5': {
            'addr': f'127.0.0.1:{SOCKS_PORT}', 'username': 'hy2-ingress', 'password': socks_secret}}],
        'trafficStats': {'listen': f'127.0.0.1:{STATS_PORT[protocol]}', 'secret': stats_secret},
    }
    if protocol == 'hy2o':
        obfs = cfg.get('HY2CO_OBFS', '')
        if not STATS_SECRET.fullmatch(obfs):
            raise ValueError('отсутствует секрет Salamander для клиентского входа')
        config['obfs'] = {'type': 'salamander', 'salamander': {'password': obfs}}
    return json.dumps(config, indent=2) + '\n'


def load(path):
    try:
        data = json.loads(path.read_text(encoding='ascii'))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError('invalid client database')
    for name, row in data.items():
        if (not NAME.fullmatch(name) or not isinstance(row, dict) or
                set(row) != {'protocol', 'password', 'revoked'} or row['protocol'] not in STATS_PORT or
                not isinstance(row['password'], str) or not PASSWORD.fullmatch(row['password']) or
                not isinstance(row['revoked'], bool)):
            raise ValueError('invalid client database entry')
    return data


def save(path, data):
    # The existing file group comes from the dedicated client ingress service.
    # Preserve it across the atomic replacement while never exposing a partial list.
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o037:
        raise ValueError('unsafe client database permissions')
    descriptor, temporary = tempfile.mkstemp(prefix='.clients.', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='ascii') as stream:
            os.fchown(stream.fileno(), st.st_uid, st.st_gid)
            os.fchmod(stream.fileno(), 0o640)
            json.dump(data, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        folder_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder_fd)
        finally:
            os.close(folder_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def authenticate(path, protocol, value):
    if protocol not in STATS_PORT or not isinstance(value, str):
        return ''
    name, separator, password = value.partition(':')
    if not separator or not NAME.fullmatch(name) or not PASSWORD.fullmatch(password):
        return ''
    row = load(path).get(name)
    if row and row['protocol'] == protocol and not row['revoked'] and hmac.compare_digest(row['password'], password):
        return name
    return ''


def serve(path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(4)

        def do_POST(self):
            identity = ''
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if 0 < length <= 4096:
                    body = json.loads(self.rfile.read(length))
                    if isinstance(body, dict):
                        identity = authenticate(path, self.path.removeprefix('/'), body.get('auth'))
            except (OSError, UnicodeError, ValueError):
                pass
            response = json.dumps({'ok': bool(identity), 'id': identity}).encode('ascii')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            try:
                self.wfile.write(response)
            except OSError:
                pass

    with ThreadingHTTPServer(('127.0.0.1', AUTH_PORT), Handler) as server:
        server.serve_forever()


def stats_request(address, secret, path, body=None):
    request = urllib.request.Request(f'http://127.0.0.1:{address}{path}',
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={'Authorization': secret, 'Content-Type': 'application/json'})
    # The state and API secret are local. Environment proxies must never receive it.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=4) as response:
        return json.load(response) if path != '/kick' else response.status


def total_bytes(protocols, path):
    secret = path.read_text(encoding='ascii').strip()
    if not STATS_SECRET.fullmatch(secret):
        raise ValueError('invalid statistics credential')
    count = 0
    for protocol in protocols:
        data = stats_request(STATS_PORT[protocol], secret, '/traffic')
        for row in data.values():
            tx, rx = row.get('tx', 0), row.get('rx', 0)
            if type(tx) is not int or type(rx) is not int or min(tx, rx) < 0:
                raise ValueError('invalid traffic counters')
            count += tx + rx
    return count


def mutate(path, action, name, protocol, stats_path, inactive=False):
    if not NAME.fullmatch(name):
        raise ValueError('invalid client name')
    data = load(path)
    if action == 'add':
        if name in data:
            raise ValueError('client name already exists')
        data[name] = {'protocol': protocol, 'password': secrets.token_urlsafe(27), 'revoked': False}
        save(path, data)

    else:
        if name not in data:
            raise ValueError('unknown client name')
        row = data[name]
        if not row['revoked']:
            row['revoked'] = True
            save(path, data)
        if not inactive:
            secret = stats_path.read_text(encoding='ascii').strip()
            if not STATS_SECRET.fullmatch(secret) or stats_request(
                    STATS_PORT[row['protocol']], secret, '/kick', [name]) != 200:
                raise ValueError('client revoked, active session cleanup must be retried')
        del data[name]
        save(path, data)


def profile(row, name, host, port, sni, pin, obfs, hop_range=''):
    if not NAME.fullmatch(name) or not HOSTNAME.fullmatch(host) or not HOSTNAME.fullmatch(sni):
        raise ValueError('invalid profile address')
    if re.fullmatch(r'[0-9.]+', host):
        ipaddress.IPv4Address(host)
    if not 1 <= port <= 65535:
        raise ValueError('invalid port')
    if not re.fullmatch(r'[A-Fa-f0-9]{64}', pin.replace(':', '')):
        raise ValueError('invalid certificate pin')
    if not isinstance(row, dict) or row['revoked'] or row['protocol'] not in STATS_PORT:
        raise ValueError('client not active')
    auth = name + ':' + row['password']
    pin = pin.replace(':', '').upper()
    pin = ':'.join(pin[n:n + 2] for n in range(0, 64, 2))
    endpoint = f'{host}:{port}'
    if hop_range:
        first, last = hop_bounds(hop_range)
        if first <= port <= last:
            raise ValueError('Базовый UDP-порт уже входит в диапазон Port Hopping')
        endpoint += f',{first}-{last}'
    config = {'server': endpoint, 'auth': auth,
              'tls': {'sni': sni, 'insecure': True, 'pinSHA256': pin},
              'socks5': {'listen': '127.0.0.1:1080'}}
    query = {'sni': sni, 'insecure': '1', 'pinSHA256': pin}
    if row['protocol'] == 'hy2o':
        if not STATS_SECRET.fullmatch(obfs):
            raise ValueError('invalid Salamander credential')
        config['obfs'] = {'type': 'salamander', 'salamander': {'password': obfs}}
        query.update(obfs='salamander', **{'obfs-password': obfs})
    uri = f'hysteria2://{quote(auth, safe=":")}@{endpoint}/?{urlencode(query)}#{quote(name)}'
    return config, uri


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('/etc/rp-hy2-client/clients.json'))
    parser.add_argument('--stats-file', type=Path, default=Path('/etc/rp-hy2-client/stats-secret'))
    actions = parser.add_subparsers(dest='action', required=True)
    add = actions.add_parser('add')
    add.add_argument('name')
    add.add_argument('protocol', choices=STATS_PORT)
    revoke = actions.add_parser('revoke')
    revoke.add_argument('name')
    revoke.add_argument('--inactive', action='store_true')
    export = actions.add_parser('profile')
    export.add_argument('name')
    export.add_argument('host')
    export.add_argument('port', type=int)
    export.add_argument('sni')
    export.add_argument('pin')
    export.add_argument('--obfs-file', type=Path, default=Path('/etc/rp-hy2-client/salamander-secret'))
    export.add_argument('--hop-range', default='')
    export.add_argument('--format', choices=('yaml', 'uri'), default='yaml')
    actions.add_parser('list')
    actions.add_parser('serve')
    actions.add_parser('traffic').add_argument('protocols', nargs='+', choices=STATS_PORT)
    args = parser.parse_args()
    try:
        if args.action == 'serve':
            serve(args.db)
        elif args.action == 'traffic':
            print(total_bytes(args.protocols, args.stats_file))
        elif args.action in ('add', 'revoke'):
            mutate(args.db, args.action, args.name, getattr(args, 'protocol', None), args.stats_file,
                   inactive=getattr(args, 'inactive', False))
        elif args.action == 'profile':
            row = load(args.db).get(args.name)
            if not row or row['revoked']:
                return 1
            obfs = args.obfs_file.read_text(encoding='ascii').strip() if row['protocol'] == 'hy2o' else ''
            config, uri = profile(row, args.name, args.host, args.port, args.sni, args.pin, obfs, args.hop_range)
            print(uri if args.format == 'uri' else json.dumps(config, indent=2))
        else:
            for name, row in sorted(load(args.db).items()):
                print(f"{name}\t{row['protocol']}\t{'revoked' if row['revoked'] else 'active'}")
    except (OSError, ValueError, UnicodeError, TypeError, AttributeError) as exc:
        if args.action == 'revoke':
            parser.exit(1, 'Отзыв не завершён. Проверьте состояние службы и повторите команду.\n')
        # Avoid dumping malformed database content or tokens in error output.
        parser.exit(1, f'Не удалось выполнить {args.action} ({type(exc).__name__}).\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
