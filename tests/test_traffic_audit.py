import contextlib
import importlib.util
import io
import ipaddress
import json
from pathlib import Path
import random
import ssl
import struct
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('traffic_audit', ROOT / 'tools/traffic-audit.py')
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)

LOCAL, PEER, OTHER = '192.0.2.10', '203.0.113.20', '198.51.100.30'


def real_client_hello(name):
    """A genuine ClientHello produced by the local OpenSSL, without a network."""
    context = ssl.create_default_context()
    context.set_alpn_protocols(['h2', 'http/1.1'])
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = context.wrap_bio(incoming, outgoing, server_hostname=name)
    with contextlib.suppress(ssl.SSLWantReadError):
        client.do_handshake()
    return outgoing.read()


def tcp(source, destination, source_port, destination_port, sequence, flags, payload=b''):
    segment = struct.pack('!HHIIBBHHH', source_port, destination_port, sequence, 0, 5 << 4,
                          flags, 65535, 0, 0) + payload
    header = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(segment), 0, 0, 64, 6, 0,
                         ipaddress.ip_address(source).packed,
                         ipaddress.ip_address(destination).packed)
    return b'\0' * 12 + b'\x08\x00' + header + segment


def write_pcap(path, frames):
    data = struct.pack('<IHHiIII', 0xA1B2C3D4, 2, 4, 0, 0, 262144, 1)
    for moment, frame in frames:
        data += struct.pack('<IIII', int(moment), int(round((moment % 1) * 1e6)) % 1000000,
                            len(frame), len(frame)) + frame
    path.write_bytes(data)


class TrafficAuditTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.path = Path(self.work.name) / 'link.pcap'

    def session(self, moment, port, hello, split=False, reorder=False):
        frames = [(moment, tcp(PEER, LOCAL, port, 443, 1000, audit.SYN))]
        if split:
            half = len(hello) // 2
            parts = [(1001, hello[:half]), (1001 + half, hello[half:])]
            if reorder:
                parts.reverse()
        else:
            parts = [(1001, hello)]
        for index, (sequence, part) in enumerate(parts):
            frames.append((moment + 0.01 * (index + 1),
                           tcp(PEER, LOCAL, port, 443, sequence, audit.ACK, part)))
        return frames

    def test_hello_survives_split_and_reordering(self):
        hello = real_client_hello('www.example.com')
        frames = self.session(100.0, 40000, hello)
        frames += self.session(100.2, 40001, hello, split=True)
        frames += self.session(100.4, 40002, hello, split=True, reorder=True)
        frames += [frames[-1]]  # retransmission must not count twice
        write_pcap(self.path, frames)
        report = audit.analyze(self.path, PEER)
        self.assertEqual(report['tcp_opened'], 3)
        self.assertEqual(report['tcp_opened_by_peer'], 3)
        group, = report['client_hello']
        self.assertEqual((group['sni'], group['count'], group['port']), ('www.example.com', 3, 443))
        self.assertEqual(group['alpn'], ['h2', 'http/1.1'])
        self.assertEqual(group['max_in_1s'], 3)

    def test_report_hides_addresses_and_ignores_other_hosts(self):
        frames = self.session(10.0, 40000, real_client_hello('site.example'))
        frames.append((11.0, tcp(OTHER, LOCAL, 5000, 22, 1, audit.SYN)))
        write_pcap(self.path, frames)
        report = audit.analyze(self.path, PEER, redact_sni=True)
        text = json.dumps(report) + audit.render(report)
        for secret in (LOCAL, PEER, OTHER, 'site.example'):
            self.assertNotIn(secret, text)
        self.assertEqual(report['packets'], 2)

    def test_regular_probe_period_and_fixed_transfers_are_visible(self):
        frames = []
        for index in range(150):
            frames.append((1000 + index * 4.0, tcp(LOCAL, PEER, 443, 40000, index, audit.ACK, b'x' * 300)))
        for index in range(3):
            moment = 1002 + index * 180.0
            frames += [(moment + part * 0.001,
                        tcp(LOCAL, PEER, 443, 40000, part, audit.ACK, b'x' * 1400))
                       for part in range(145)]
        write_pcap(self.path, frames)
        report = audit.analyze(self.path, PEER)
        self.assertEqual(report['periods'][0]['seconds'], 4.0)
        self.assertAlmostEqual(report['burst_interval_s']['median'], 2.0, delta=2.1)
        self.assertEqual(report['large_burst_kib'], [{'kib': 200, 'count': 3}])

    def test_random_traffic_has_no_strong_period(self):
        generator = random.Random(7)
        moment, frames = 1000.0, []
        for index in range(300):
            moment += generator.expovariate(1 / 4.0)
            frames.append((moment, tcp(LOCAL, PEER, 443, 40000, index, audit.ACK, b'x' * 300)))
        write_pcap(self.path, frames)
        report = audit.analyze(self.path, PEER)
        self.assertTrue(all(p['correlation'] < 0.3 for p in report['periods']), report['periods'])
        self.assertGreater(report['burst_interval_s']['cv'], 0.6)

    def test_malformed_input(self):
        self.path.write_bytes(b'\x0a\x0d\x0d\x0a' + b'\0' * 40)
        with self.assertRaises(audit.AuditError):
            audit.analyze(self.path, PEER)
        self.assertIsNone(audit.client_hello(b'\x16\x03\x01\x00\x05\x01\x00\x00\x40\x00'))
        generator = random.Random(3)
        valid = real_client_hello('fuzz.example')
        for _ in range(2000):
            broken = bytearray(valid)
            for _ in range(generator.randint(1, 8)):
                broken[generator.randrange(len(broken))] = generator.randrange(256)
            audit.client_hello(bytes(broken[:generator.randint(0, len(broken))]))

    def test_cli_compare_and_existing_capture_is_not_overwritten(self):
        write_pcap(self.path, self.session(10.0, 40000, real_client_hello('a.example')))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(audit.main(['analyze', str(self.path), '--peer', PEER, '--json']), 0)
        saved = Path(self.work.name) / 'a.json'
        saved.write_text(output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as table:
            self.assertEqual(audit.main(['compare', str(saved), str(saved)]), 0)
        self.assertIn('tcp_opened_per_hour', table.getvalue())
        self.assertNotIn('a.example', output.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(audit.main(['capture', '--interface', 'lo', '--peer', PEER,
                                         '--seconds', '10', '--output', str(self.path)]), 1)


if __name__ == '__main__':
    unittest.main()
