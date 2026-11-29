import importlib.util
import json
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('rp_freedom', ROOT / 'src/py/rp.py')
rp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rp)

CFG = {'ETC': '/nonexistent', 'PUBLIC_IP': '203.0.113.8', 'SOCKS_USER': 'u', 'SOCKS_PASS': 'p',
       'RL_PRIV': 'priv', 'RL_PUB': 'pub', 'RL_SID': '0123456789abcdef',
       'RL_UUID_X': 'a', 'RL_UUID_T': 'b', 'RL_UUID_PX': 'c', 'RL_UUID_PT': 'd',
       'RXH_PORT': '443', 'RXH2_PORT': '8443', 'RXH_SNI': 'one.example', 'RXH2_SNI': 'two.example',
       'TRANSPORT_ORDER': 'reality-xhttp2 reality-xhttp',
       'DOORS': 'ssh=2222=127.0.0.1:22;web=2280=10.1.2.3:80'}


def outbound(document, tag):
    return next(o for o in document['outbounds'] if o['tag'] == tag)


class FreedomAccessTests(unittest.TestCase):
    """Xray 26.11 ignores ipsBlocked and needs finalRules; 26.4 is the reverse."""

    def test_echo_is_limited_to_the_echo_port(self):
        settings = outbound(json.loads(rp.xray_server(CFG)), 'local-echo')['settings']
        self.assertEqual(settings['ipsBlocked'], [])
        self.assertEqual(settings['redirect'], '127.0.0.1:7000')
        self.assertEqual(settings['finalRules'], [
            {'action': 'allow', 'network': 'tcp', 'ip': ['127.0.0.1/32'], 'port': '7000'},
            {'action': 'block'}])

    def test_reverse_exit_allows_doors_then_blocks_private_then_allows_public(self):
        for transport in rp.VARIANTS:
            settings = outbound(json.loads(rp.xray_client(CFG, transport)), 'direct')['settings']
            self.assertEqual(settings['ipsBlocked'], [])
            self.assertEqual(settings['finalRules'], [
                {'action': 'allow', 'network': 'tcp', 'ip': ['127.0.0.1/32'], 'port': '22'},
                {'action': 'allow', 'network': 'tcp', 'ip': ['10.1.2.3/32'], 'port': '80'},
                {'action': 'block', 'ip': ['geoip:private']},
                {'action': 'allow'}])

    def test_routing_and_other_server_exits_are_unchanged(self):
        server = json.loads(rp.xray_server(CFG))
        self.assertNotIn('settings', outbound(server, 'direct'))
        client = json.loads(rp.xray_client(CFG, 'reality-xhttp2'))
        tags = [(r.get('ip'), r['outboundTag']) for r in client['routing']['rules']]
        self.assertEqual(tags[-2:], [(['geoip:private'], 'block'), (None, 'direct')])


if __name__ == '__main__':
    unittest.main()
