#!/usr/bin/env python3
"""Passive view of the VPS-1 <-> VPS-2 link as an on-path observer sees it.

Standalone and read-only: it never touches rp settings, services or routes.
Only packet headers, timing, sizes and the plaintext TLS ClientHello are
analysed. A quiet report does not prove that the link is undetectable.
"""
import argparse
import collections
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import signal
import statistics
import struct
import subprocess
import sys

SYN, ACK = 0x02, 0x10
MLKEM768 = 0x11EC
HELLO_LIMIT = 32768


class AuditError(Exception):
    pass


# ── pcap ────────────────────────────────────────────────────────────────
def read_pcap(path):
    """Yield (timestamp, linktype, frame) from a classic pcap file."""
    magics = {b'\xd4\xc3\xb2\xa1': ('<', 1e-6), b'\xa1\xb2\xc3\xd4': ('>', 1e-6),
              b'\x4d\x3c\xb2\xa1': ('<', 1e-9), b'\xa1\xb2\x3c\x4d': ('>', 1e-9)}
    with open(path, 'rb') as stream:
        header = stream.read(24)
        if len(header) != 24 or header[:4] not in magics:
            raise AuditError('нужен классический pcap (tcpdump -w), pcapng не поддерживается')
        order, unit = magics[header[:4]]
        linktype = struct.unpack(order + 'I', header[20:24])[0] & 0xFFFF
        while True:
            record = stream.read(16)
            if not record:
                return
            if len(record) != 16:
                raise AuditError('неполный заголовок пакета pcap')
            seconds, fraction, captured, _ = struct.unpack(order + 'IIII', record)
            if captured > 1 << 20:
                raise AuditError('повреждённая запись pcap')
            frame = stream.read(captured)
            if len(frame) != captured:
                raise AuditError('неполный пакет pcap')
            yield seconds + fraction * unit, linktype, frame


def network_layer(linktype, frame):
    if linktype == 1:  # Ethernet, optional VLAN tags
        offset = 12
        while frame[offset:offset + 2] in (b'\x81\x00', b'\x88\xa8'):
            offset += 4
        if frame[offset:offset + 2] not in (b'\x08\x00', b'\x86\xdd'):
            return b''
        return frame[offset + 2:]
    if linktype == 113:  # Linux cooked v1
        return frame[16:]
    if linktype == 276:  # Linux cooked v2
        return frame[20:]
    if linktype in (12, 101, 228, 229):  # raw IP
        return frame
    raise AuditError('неподдерживаемый тип канала pcap: %d' % linktype)


def decode(packet):
    """Return addresses, protocol, IP length and L4 bytes, or None."""
    if len(packet) < 20:
        return None
    version = packet[0] >> 4
    if version == 4:
        header = (packet[0] & 0x0F) * 4
        total = struct.unpack('!H', packet[2:4])[0] or len(packet)
        fragment = struct.unpack('!H', packet[6:8])[0] & 0x1FFF
        if header < 20 or fragment:
            return None
        return (ipaddress.ip_address(packet[12:16]), ipaddress.ip_address(packet[16:20]),
                packet[9], total, packet[header:total])
    if version == 6 and len(packet) >= 40:
        length = struct.unpack('!H', packet[4:6])[0]
        return (ipaddress.ip_address(packet[8:24]), ipaddress.ip_address(packet[24:40]),
                packet[6], length + 40, packet[40:40 + length])
    return None


# ── TLS ClientHello ─────────────────────────────────────────────────────
def grease(value):
    return value & 0x0F0F == 0x0A0A and value >> 8 == value & 0xFF


def words(data):
    return [struct.unpack('!H', data[i:i + 2])[0] for i in range(0, len(data) - 1, 2)]


def client_hello(stream):
    """Parse the first TLS handshake message. None means incomplete or not TLS."""
    body, offset = b'', 0
    while offset + 5 <= len(stream):
        kind, major, _, length = struct.unpack('!BBBH', stream[offset:offset + 5])
        if kind != 22 or major != 3:
            break
        chunk = stream[offset + 5:offset + 5 + length]
        body += chunk
        offset += 5 + length
        if len(body) >= 4 and len(body) >= 4 + int.from_bytes(body[1:4], 'big'):
            break
    if len(body) < 4 or body[0] != 1:
        return None
    size = int.from_bytes(body[1:4], 'big')
    if len(body) < 4 + size:
        return None
    hello = body[4:4 + size]
    try:
        position = 34
        position += 1 + hello[position]
        count = struct.unpack('!H', hello[position:position + 2])[0]
        ciphers = words(hello[position + 2:position + 2 + count])
        position += 2 + count
        position += 1 + hello[position]
        end = position + 2 + struct.unpack('!H', hello[position:position + 2])[0]
        position += 2
        result = {'sni': '', 'alpn': [], 'groups': [], 'key_shares': [], 'signatures': []}
        extensions = []
        while position + 4 <= end:
            kind, length = struct.unpack('!HH', hello[position:position + 4])
            value = hello[position + 4:position + 4 + length]
            position += 4 + length
            extensions.append(kind)
            if kind == 0 and len(value) > 5:
                result['sni'] = value[5:5 + struct.unpack('!H', value[3:5])[0]].decode('ascii', 'replace')
            elif kind == 16:
                cursor = 2
                while cursor < len(value):
                    result['alpn'].append(value[cursor + 1:cursor + 1 + value[cursor]].decode('ascii', 'replace'))
                    cursor += 1 + value[cursor]
            elif kind == 13:
                result['signatures'] = [a for a in words(value[2:]) if not grease(a)]
            elif kind == 10:
                result['groups'] = [g for g in words(value[2:]) if not grease(g)]
            elif kind == 51:
                cursor = 2
                while cursor + 4 <= len(value):
                    group, share = struct.unpack('!HH', value[cursor:cursor + 4])
                    if not grease(group):
                        result['key_shares'].append(group)
                    cursor += 4 + share
    except (IndexError, struct.error):
        return None
    # Extension order is shuffled by browsers, so it is sorted here. This is
    # a local comparison key, NOT JA3 or JA4.
    shape = [sorted(c for c in ciphers if not grease(c)),
             sorted(e for e in extensions if not grease(e) and e not in (21, 41)),
             result['groups'], result['key_shares'], result['alpn'], result['signatures']]
    result['shape'] = hashlib.sha256(json.dumps(shape).encode()).hexdigest()[:12]
    result['bytes'] = size + 4
    return result


class Flow:
    def __init__(self):
        self.isn = None
        self.segments = {}
        self.stored = 0
        self.done = False

    def add(self, sequence, payload):
        if self.done or self.isn is None:
            return None
        offset = (sequence - self.isn - 1) & 0xFFFFFFFF
        if offset >= HELLO_LIMIT:
            return None
        if len(payload) > len(self.segments.get(offset, b'')):
            self.stored += len(payload)
            self.segments[offset] = payload
        data = b''
        for start, chunk in sorted(self.segments.items()):
            if start > len(data):
                break
            data += chunk[len(data) - start:]
        hello = client_hello(data)
        if hello or (data and data[0] != 22) or self.stored > HELLO_LIMIT:
            self.done = True
            self.segments = {}
        return hello


# ── statistics ──────────────────────────────────────────────────────────
def quantile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def spread(values):
    if not values:
        return None
    mean = statistics.fmean(values)
    return {'count': len(values), 'median': round(statistics.median(values), 3),
            'p10': round(quantile(values, 0.1), 3), 'p90': round(quantile(values, 0.9), 3),
            'cv': round(statistics.pstdev(values) / mean, 3) if mean else 0.0}


def max_in_window(times, window):
    best = left = 0
    ordered = sorted(times)
    for right, moment in enumerate(ordered):
        while moment - ordered[left] > window:
            left += 1
        best = max(best, right - left + 1)
    return best


def periods(events, duration, step=0.5, longest=120.0, keep=3):
    """Autocorrelation peaks of 'something was sent in this half second'."""
    size = int(duration / step) + 1
    if size < 40:
        return []
    series = [0.0] * size
    for moment in events:
        series[min(size - 1, int(moment / step))] = 1.0
    mean = sum(series) / size
    centred = [value - mean for value in series]
    variance = sum(value * value for value in centred)
    if not variance:
        return []
    last = min(int(longest / step), size // 3)
    scores = {}
    for lag in range(2, last + 1):
        total = sum(a * b for a, b in zip(centred, centred[lag:]))
        scores[lag] = total / variance * size / (size - lag)
    peaks = [(score, lag) for lag, score in scores.items()
             if score >= 0.1 and score >= scores.get(lag - 1, -1) and score > scores.get(lag + 1, -1)]
    # Report fundamentals: a multiple of an equally strong shorter period is noise.
    chosen = []
    for score, lag in sorted(peaks, key=lambda item: item[1]):
        if not any(lag % short == 0 and strength >= 0.8 * score for strength, short in chosen):
            chosen.append((score, lag))
    return [{'seconds': lag * step, 'correlation': round(score, 3)}
            for score, lag in sorted(chosen, key=lambda item: (-item[0], item[1]))[:keep]]


def analyze(path, peer, idle_gap=0.3, redact_sni=False):
    peer = ipaddress.ip_address(peer)
    stamps, sizes = [], []
    totals = collections.Counter()
    ports = collections.Counter()
    flows, hellos, opened = {}, [], []
    for moment, linktype, frame in read_pcap(path):
        found = decode(network_layer(linktype, frame))
        if not found:
            continue
        source, destination, protocol, length, segment = found
        if peer not in (source, destination) or protocol not in (6, 17) or len(segment) < 8:
            continue
        direction = 'from_peer' if source == peer else 'to_peer'
        source_port, destination_port = struct.unpack('!HH', segment[:4])
        service = min(source_port, destination_port)
        ports['%s/%d' % ('tcp' if protocol == 6 else 'udp', service)] += length
        totals[direction + '_bytes'] += length
        totals[direction + '_packets'] += 1
        stamps.append(moment)
        sizes.append(length)
        if protocol != 6 or len(segment) < 20:
            continue
        sequence = struct.unpack('!I', segment[4:8])[0]
        flags = segment[13]
        key = (source, source_port, destination, destination_port)
        if flags & SYN and not flags & ACK:
            flow = flows.get(key)
            if flow is None or flow.isn != sequence:
                flows[key] = flow = Flow()
                flow.isn = sequence
                opened.append((moment, direction, destination_port))
        payload = segment[(segment[12] >> 4) * 4:]
        if payload and key in flows:
            hello = flows[key].add(sequence, payload)
            if hello:
                hello.update(time=moment, direction=direction, port=destination_port)
                hellos.append(hello)
    if not stamps:
        raise AuditError('в записи нет TCP/UDP-пакетов указанного узла')
    order = sorted(range(len(stamps)), key=stamps.__getitem__)
    start = stamps[order[0]]
    duration = stamps[order[-1]] - start
    bursts = []  # [start, end, bytes]
    for index in order:
        moment = stamps[index] - start
        if bursts and moment - bursts[-1][1] < idle_gap:
            bursts[-1][1] = moment
            bursts[-1][2] += sizes[index]
        else:
            bursts.append([moment, moment, sizes[index]])
    minutes = [0] * (int(duration // 60) + 1)
    for index in order:
        minutes[int((stamps[index] - start) // 60)] += sizes[index]
    full = minutes[:int(duration // 60)]
    starts = [burst[0] for burst in bursts]
    large = collections.Counter(round(burst[2] / 10240) * 10 for burst in bursts if burst[2] >= 102400)
    groups = {}
    for hello in hellos:
        name = 'redacted' if redact_sni else hello['sni']
        group = groups.setdefault((hello['port'], name, hello['shape']), {
            'port': hello['port'], 'sni': name, 'shape': hello['shape'], 'alpn': hello['alpn'],
            'mlkem768_key_share': MLKEM768 in hello['key_shares'], 'times': []})
        group['times'].append(hello['time'])
    for group in groups.values():
        times = group.pop('times')
        group.update(count=len(times), max_in_1s=max_in_window(times, 1.0),
                     max_in_60s=max_in_window(times, 60.0))
    volume = sum(sizes)
    return {
        'format': 1, 'duration_s': round(duration, 1), 'idle_gap_s': idle_gap,
        'packets': len(stamps), 'bytes': volume,
        'mb_per_day': round(volume / duration * 86400 / 1e6, 1) if duration >= 60 else None,
        'directions': dict(totals), 'bytes_by_service_port': dict(ports.most_common(8)),
        'bytes_per_full_minute': spread(full),
        'bursts': len(bursts), 'burst_interval_s': spread([b - a for a, b in zip(starts, starts[1:])]),
        'periods': periods(starts, duration),
        'large_burst_kib': [{'kib': size, 'count': count} for size, count in large.most_common(5)],
        'tcp_opened': len(opened),
        'tcp_opened_per_hour': round(len(opened) / duration * 3600, 1) if duration >= 60 else None,
        'tcp_opened_by_peer': sum(direction == 'from_peer' for _, direction, _ in opened),
        'client_hello': sorted(groups.values(), key=lambda g: -g['count']),
    }


# ── output ──────────────────────────────────────────────────────────────
def render(report):
    lines = ['Длительность: %s с, пакетов: %d, байт IP: %d' %
             (report['duration_s'], report['packets'], report['bytes'])]
    if report['mb_per_day'] is not None:
        lines.append('Экстраполяция: %s МБ/сутки' % report['mb_per_day'])
    lines.append('Направления: ' + ', '.join('%s=%d' % item for item in sorted(report['directions'].items())))
    lines.append('Порты: ' + ', '.join('%s=%d' % item for item in report['bytes_by_service_port'].items()))
    lines.append('Новых TCP-соединений: %d (в час: %s, от узла --peer: %d)' %
                 (report['tcp_opened'], report['tcp_opened_per_hour'], report['tcp_opened_by_peer']))
    gap = report['burst_interval_s']
    if gap:
        lines.append('Всплески: %d; интервал медиана %s с (p10 %s, p90 %s, разброс CV %s)' %
                     (report['bursts'], gap['median'], gap['p10'], gap['p90'], gap['cv']))
    if report['periods']:
        lines.append('Повторяющиеся периоды: ' + ', '.join(
            '%s с (r=%s)' % (p['seconds'], p['correlation']) for p in report['periods']))
    else:
        lines.append('Выраженный период не найден (это не доказывает случайность)')
    if report['large_burst_kib']:
        lines.append('Крупные всплески, КиБ×раз: ' + ', '.join(
            '%d×%d' % (i['kib'], i['count']) for i in report['large_burst_kib']))
    for hello in report['client_hello']:
        lines.append('ClientHello tcp/%d %s: %d шт., максимум %d за 1 с и %d за 60 с, ALPN %s, '
                     'MLKEM768 %s, форма %s' %
                     (hello['port'], hello['sni'] or '(без SNI)', hello['count'], hello['max_in_1s'],
                      hello['max_in_60s'], ','.join(hello['alpn']) or '—',
                      'да' if hello['mlkem768_key_share'] else 'нет', hello['shape']))
    if not report['client_hello']:
        lines.append('TCP ClientHello не найдены (соединения открыты до записи или это UDP/QUIC)')
    return '\n'.join(lines)


METRICS = (('mb_per_day',), ('tcp_opened_per_hour',), ('bursts',), ('burst_interval_s', 'median'),
           ('burst_interval_s', 'cv'), ('bytes_per_full_minute', 'median'), ('duration_s',))


def metric(report, path):
    for key in path:
        report = report.get(key) if isinstance(report, dict) else None
    return report


def compare(before, after):
    lines = ['%-32s %14s %14s' % ('показатель', 'до', 'после')]
    for path in METRICS:
        values = [metric(report, path) for report in (before, after)]
        lines.append('%-32s %14s %14s' % ('.'.join(path), *('—' if v is None else v for v in values)))
    for title, report in (('до', before), ('после', after)):
        shapes = ', '.join('%s×%d' % (h['shape'], h['count']) for h in report['client_hello'])
        lines.append('формы ClientHello %s: %s' % (title, shapes or '—'))
    return '\n'.join(lines)


def capture(interface, peer, seconds, output, port=None):
    peer = str(ipaddress.ip_address(peer))
    if not 10 <= seconds <= 86400:
        raise AuditError('длительность записи: от 10 до 86400 секунд')
    packet_filter = ['host', peer]
    if port is not None:
        if not 1 <= port <= 65535:
            raise AuditError('порт записи: от 1 до 65535')
        packet_filter += ['and', 'port', str(port)]
    old = os.umask(0o077)
    try:
        # Exclusive creation also rejects symlinks. tcpdump writes through the
        # open descriptor after dropping privileges and never reopens the path.
        with output.open('xb') as stream:
            process = subprocess.Popen(['tcpdump', '-n', '-i', interface, '-s', '0', '-w', '-',
                                        *packet_filter], stdout=stream)
            try:
                code = process.wait(timeout=seconds)
                raise AuditError('tcpdump завершился досрочно с кодом %d' % code)
            except subprocess.TimeoutExpired:
                pass
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        code = process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        raise AuditError('tcpdump не завершился после остановки записи') from None
                    if code:
                        raise AuditError('tcpdump не завершил запись чисто (код %d)' % code)
    finally:
        os.umask(old)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    record = commands.add_parser('capture', help='записать pcap (содержит IP-адреса, храните закрыто)')
    record.add_argument('--interface', required=True)
    record.add_argument('--peer', required=True, help='публичный IP второй VPS')
    record.add_argument('--seconds', type=int, default=3600)
    record.add_argument('--port', type=int, help='записать только выбранный порт транспорта')
    record.add_argument('--output', required=True, type=Path)
    report = commands.add_parser('analyze', help='отчёт без IP-адресов')
    report.add_argument('pcap', type=Path)
    report.add_argument('--peer', required=True)
    report.add_argument('--idle-gap', type=float, default=0.3)
    report.add_argument('--show-sni', action='store_true', help='включить имена SNI в закрытый отчёт')
    report.add_argument('--json', action='store_true')
    both = commands.add_parser('compare', help='сравнить два JSON-отчёта')
    both.add_argument('before', type=Path)
    both.add_argument('after', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'capture':
            capture(args.interface, args.peer, args.seconds, args.output, args.port)
        elif args.command == 'analyze':
            if not math.isfinite(args.idle_gap) or args.idle_gap <= 0:
                raise AuditError('--idle-gap должен быть положительным числом')
            result = analyze(args.pcap, args.peer, args.idle_gap, not args.show_sni)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
        else:
            print(compare(*(json.loads(p.read_text()) for p in (args.before, args.after))))
    except (AuditError, OSError, ValueError, KeyError) as exc:
        print('Ошибка: %s' % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
