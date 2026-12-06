"""Lockdown checks for the separate Hysteria client credential store."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_freedom_access import CFG, outbound, rp

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('client_hy2', ROOT / 'src/py/client_hy2.py')
backend = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backend)


class HysteriaCredentials(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        folder = Path(workspace.name)
        self.path = folder / 'clients.json'
        self.path.write_text('{}\n')
        self.path.chmod(0o640)
        self.stats = folder / 'stats-secret'
        self.stats.write_text('v' * 36 + '\n')

    def test_isolation_and_retryable_individual_revocation(self):
        backend.mutate(self.path, 'add', 'alice', 'hy2', self.stats)
        backend.mutate(self.path, 'add', 'bob', 'hy2o', self.stats)
        store = backend.load(self.path)
        alice = 'alice:' + store['alice']['password']
        bob = 'bob:' + store['bob']['password']
        self.assertEqual(backend.authenticate(self.path, 'hy2', alice), 'alice')
        self.assertEqual(backend.authenticate(self.path, 'hy2o', alice), '')
        self.assertEqual(backend.authenticate(self.path, 'hy2o', bob), 'bob')
        with patch.object(backend, 'stats_request', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                backend.mutate(self.path, 'revoke', 'alice', None, self.stats)
        self.assertEqual(backend.authenticate(self.path, 'hy2', alice), '')
        self.assertEqual(backend.authenticate(self.path, 'hy2o', bob), 'bob')
        with patch.object(backend, 'stats_request', return_value=200) as request:
            backend.mutate(self.path, 'revoke', 'alice', None, self.stats)
        request.assert_called_once_with(backend.STATS_PORT['hy2'], 'v' * 36, '/kick', ['alice'])
        self.assertEqual(list(backend.load(self.path)), ['bob'])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)

    def test_fails_closed_for_corrupt_content_and_for_insecure_credential_files(self):
        self.path.chmod(0o660)
        with self.assertRaises(ValueError):
            backend.mutate(self.path, 'add', 'alice', 'hy2', self.stats)
        self.assertEqual(json.loads(self.path.read_text()), {})
        self.path.write_text('[]')
        with self.assertRaises(ValueError):
            backend.authenticate(self.path, 'hy2', 'alice:' + 'p' * 36)

    def test_removal_of_a_client_with_no_running_listener_needs_no_kick_api(self):
        backend.mutate(self.path, 'add', 'alice', 'hy2', self.stats)
        backend.mutate(self.path, 'add', 'bob', 'hy2o', self.stats)
        with patch.object(backend, 'stats_request', side_effect=AssertionError):
            backend.mutate(self.path, 'revoke', 'alice', None, self.stats, inactive=True)
        self.assertEqual(list(backend.load(self.path)), ['bob'])

    def test_export_contains_pin_and_salamander_only_for_selected_profile(self):
        row = {'protocol': 'hy2', 'password': 'p' * 36, 'revoked': False}
        plain, uri = backend.profile(row, 'alice', '192.0.2.1', 4443, 'proxy.example', 'A' * 64, '')
        self.assertIn('pinSHA256=', uri)
        self.assertNotIn('obfs', plain)
        row['protocol'] = 'hy2o'
        secure, uri = backend.profile(row, 'alice', '192.0.2.1', 5443, 'proxy.example', 'B' * 64, 's' * 36)
        self.assertEqual(secure['obfs']['type'], 'salamander')
        self.assertIn('obfs=salamander', uri)
        self.assertIn('obfs-password=', uri)
        with self.assertRaises(ValueError):
            backend.profile(row, 'alice', '192.0.2.1', 5443, 'proxy.example', 'bad', 's' * 36)

    def test_hopping_profile_adds_ports_without_changing_authentication(self):
        for protocol, port in (('hy2', 4443), ('hy2o', 5443)):
            row = {'protocol': protocol, 'password': 'p' * 36, 'revoked': False}
            args = row, 'alice', '192.0.2.1', port, 'proxy.example', 'A' * 64, 's' * 36
            old, old_uri = backend.profile(*args)
            new, new_uri = backend.profile(*args, hop_range='25000-25063')
            self.assertEqual(new.pop('server'), old.pop('server') + ',25000-25063')
            self.assertEqual(new, old)
            self.assertEqual(new_uri, old_uri.replace(f':{port}/', f':{port},25000-25063/'))


class HysteriaRouting(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(CFG, CLIENT_PROTOCOLS='wg hy2 hy2o', WG_PORT='31280',
                        HY2C_SOCKS_PASS='a' * 36, HY2C_STATS_SECRET='b' * 36, HY2CO_OBFS='c' * 36)

    def test_listener_is_separate_and_has_no_direct_outbound(self):
        for protocol, port in (('hy2', 4443), ('hy2o', 5443)):
            config = json.loads(backend.server_config(self.cfg, protocol, '192.0.2.90'))
            self.assertEqual(config['listen'], f'192.0.2.90:{port}')
            response, = config['outbounds']
            self.assertEqual(response['type'], 'socks5')
            self.assertEqual(response['socks5']['addr'], f'127.0.0.1:{backend.SOCKS_PORT}')
            self.assertNotIn('acl', config)
            self.assertNotIn('resolver', config)
            self.assertEqual('obfs' in config, protocol == 'hy2o')

    def test_does_not_reuse_wg_or_interserver_ports(self):
        for cfg in (dict(self.cfg, HY2C_PORT='31280'), dict(self.cfg, HY2C_PORT='443'),
                    dict(self.cfg, HY2C_PORT='5443')):
            with self.assertRaises(ValueError):
                backend.server_config(cfg, 'hy2', '192.0.2.90')

    @staticmethod
    def host_udp_ports(path):
        if str(path).endswith('ip_local_port_range'):
            return '32768 60999\n'
        # 25002 is already bound by another process, including IPv6 wildcard binds.
        return 'sl local_address\n 0: 00000000000000000000000000000000:61AA\n' if str(path).endswith('udp6') else 'sl local_address\n'

    def test_hopping_rejects_reversed_busy_ephemeral_and_overlapping_ranges(self):
        with patch.object(Path, 'read_text', self.host_udp_ports), patch.object(Path, 'exists', return_value=True):
            for value in ('25002-25000', '25000-25010', '33000-33010', '31279-31281', '25010-25064'):
                cfg = dict(self.cfg, HY2C_HOP_RANGE=value, HY2CO_HOP_RANGE='25064-25127')
                with self.subTest(value=value), self.assertRaises(ValueError):
                    backend.hop_ranges(cfg)

    def test_hopping_render_reports_the_conflicting_port(self):
        cfg = dict(self.cfg, HY2C_HOP_RANGE='25000-25010')
        with patch.object(Path, 'read_text', self.host_udp_ports), patch.object(Path, 'exists', return_value=True):
            with patch.object(rp, 'die', side_effect=SystemExit) as die, self.assertRaises(SystemExit):
                rp.nft_rules(cfg, '192.0.2.90')
        die.assert_called_once_with('Не удалось настроить Port Hopping: 25000-25010: UDP/25002 уже занят или зарезервирован')

    def test_hopping_redirect_is_bound_to_client_underlay_and_preserves_filters(self):
        cfg = dict(self.cfg, HY2C_HOP_RANGE='22000-22063', HY2CO_HOP_RANGE='25100-25163')
        with patch.object(Path, 'read_text', self.host_udp_ports), patch.object(Path, 'exists', return_value=True):
            rules = rp.nft_rules(cfg, '192.0.2.90')
        self.assertIn('iifname != { "lo", "wg0", "wg-exit" } ip daddr 192.0.2.90', rules)
        self.assertIn('udp dport 22000-22063 counter dnat to 192.0.2.90:4443', rules)
        self.assertIn('udp dport 25100-25163 counter dnat to 192.0.2.90:5443', rules)
        self.assertIn('meta mark 256 fib daddr type local counter drop', rules)
        self.assertNotIn('client_hopping', rp.nft_rules(dict(cfg, CLIENT_PROTOCOLS='wg')))
        self.assertNotIn('client_hopping', rp.nft_rules(self.cfg))

    def test_server_routes_new_clients_through_the_existing_split(self):
        plain = json.loads(rp.xray_server(CFG))
        server = json.loads(rp.xray_server(self.cfg))
        self.assertNotIn('client-hy2-in', [row['tag'] for row in plain['inbounds']])
        self.assertEqual(plain['routing']['balancers'], server['routing']['balancers'])
        self.assertEqual(server['outbounds'][0]['tag'], 'block')
        rules = [rule for rule in server['routing']['rules'] if 'client-hy2-in' in rule.get('inboundTag', [])]
        self.assertEqual(rules[0]['outboundTag'], 'dns-out')
        self.assertIn('::/0', rules[1]['ip'])
        self.assertIn(CFG['PUBLIC_IP'] + '/32', rules[1]['ip'])
        self.assertEqual(rules[1]['outboundTag'], 'block')
        self.assertTrue(any(row.get('outboundTag') == 'client-hy2-direct' for row in rules))
        self.assertEqual(rules[-1]['balancerTag'], 'exit')
        self.assertIn('meta mark 256 fib daddr type local counter drop', rp.nft_rules(self.cfg))

    def test_vps2_rejects_bad_dns_answers_and_keeps_the_control_door(self):
        cfg = dict(self.cfg, HY2_CUSTOMER_GUARD='1', CLIENT_PROTOCOLS='wg')
        for transport in rp.VARIANTS:
            config = json.loads(rp.xray_client(cfg, transport))
            private = ['127.0.0.0/8', '10.0.0.0/8', '::/0', CFG['PUBLIC_IP'] + '/32']
            for server in config['dns']['servers']:
                self.assertTrue(server['address'].startswith('https+local://'))
                self.assertTrue(set(private) <= set(server['unexpectedIPs']))
            self.assertEqual(outbound(config, 'direct')['settings']['domainStrategy'], 'ForceIPv4')
            door = outbound(config, 'door-direct')['settings']['finalRules']
            self.assertEqual((door[0]['network'], door[0]['ip'], door[0]['port']),
                             ('tcp', ['127.0.0.1/32'], '22'))
            self.assertEqual(config['outbounds'][0]['protocol'], 'blackhole')
        guard = rp.vps2_customer_guard(cfg, rp.transports(cfg), 'table ip rp_nat {\n}\n')
        self.assertIn('iifname "rp-wg" ip daddr', guard)
        reply = 'oifname "lo" meta skuid "xray" ct state established ct direction reply return'
        self.assertIn(reply, guard)
        self.assertLess(guard.index(reply), guard.index('meta skuid "xray" ip daddr {'))
        self.assertIn('meta skuid "xray" ip daddr 127.0.0.1 tcp dport 22 return', guard)

    def test_vps2_keeps_only_configured_outer_quic_ports(self):
        cfg = dict(self.cfg, HY2_PORT='3443', HY2O_PORT='5444')
        base = 'table ip rp_nat {\n}\n'
        first = rp.vps2_customer_guard(cfg, ['hy2-wg'], base)
        both = rp.vps2_customer_guard(cfg, ['hy2o-wg', 'hy2-wg'], base)
        outer = 'meta skuid "xray" ip daddr 203.0.113.8 udp dport'
        self.assertIn(outer + ' { 3443 } return', first)
        self.assertNotIn('5444', first)
        self.assertIn(outer + ' { 3443, 5444 } return', both)
