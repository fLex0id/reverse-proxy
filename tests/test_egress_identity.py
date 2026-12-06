"""Verify that different DNS backends cannot bypass the saved fingerprint."""

import os
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_freedom_access import CFG, rp


ROOT = Path(__file__).resolve().parents[1]


class CompareExitIdentity(unittest.TestCase):
    def run_probe(self, ipify_vps2='93.184.215.14', ipify_socks='93.184.215.14',
                  cloudflare_vps2='93.184.215.14', cloudflare_socks='93.184.215.14', saved='93.184.215.14',
                  peer='127.0.0.1:1080', guard='ok'):
        script = r'''
set -uo pipefail
source "$1"
SOCKS_PORT=1080
failclosed_static() { [[ $GUARD == ok ]]; }
sx() {
  case " $* " in
    *' --connect-to api.ipify.org:443:8.8.8.8:443 https://api.ipify.org '*)
      [[ -n $IPIFY_SOCKS ]] && printf '%s\n%s' "$IPIFY_SOCKS" "$PEER" ;;
    *' https://1.1.1.1/cdn-cgi/trace '*)
      [[ -n $CLOUDFLARE_SOCKS ]] && printf 'ip=%s\n%s' "$CLOUDFLARE_SOCKS" "$PEER" ;;
    *) return 1 ;;
  esac
}
vps2_read() {
  case $1 in
    *'--resolve "api.ipify.org:443:$address" https://api.ipify.org'*)
      echo ipify >&3
      [[ -n $IPIFY_VPS2 ]] && printf '8.8.8.8 %s\n' "$IPIFY_VPS2" ;;
    *'https://1.1.1.1/cdn-cgi/trace')
      echo cloudflare >&3
      [[ -n $CLOUDFLARE_VPS2 ]] && printf 'ip=%s\n' "$CLOUDFLARE_VPS2" ;;
    *) return 1 ;;
  esac
}
cf() { printf '%s' "$SAVED"; }
ip_hash() { printf '%s' "$1"; }
exec 3>&1
wait_exit_once
'''
        return subprocess.run(['bash', '-c', script, 'egress', str(ROOT / 'src/mod/diagnostics.sh')],
                              env=dict(os.environ, IPIFY_VPS2=ipify_vps2, IPIFY_SOCKS=ipify_socks,
                                       CLOUDFLARE_VPS2=cloudflare_vps2, CLOUDFLARE_SOCKS=cloudflare_socks,
                                       SAVED=saved, PEER=peer, GUARD=guard),
                              check=False, capture_output=True, text=True)

    def test_primary_uses_one_pinned_tls_endpoint(self):
        run = self.run_probe()
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, 'ipify\n')

    def test_fallback_must_reproduce_the_saved_identity_on_both_paths(self):
        run = self.run_probe(ipify_vps2='8.8.4.4', ipify_socks='8.8.4.4')
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, 'ipify\ncloudflare\n')

    def test_fallback_works_when_primary_is_unavailable(self):
        run = self.run_probe(ipify_vps2='')
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, 'ipify\ncloudflare\n')

    def test_matching_responses_cannot_replace_the_saved_fingerprint(self):
        run = self.run_probe(saved='8.8.4.4')
        self.assertEqual(run.returncode, 3)

    def test_fallback_cannot_mask_a_same_endpoint_mismatch(self):
        run = self.run_probe(ipify_socks='8.8.4.4')
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, 'ipify\n')

    def test_fallback_itself_must_match_between_control_and_socks(self):
        run = self.run_probe(ipify_vps2='', cloudflare_socks='8.8.4.4')
        self.assertEqual(run.returncode, 2)

    def test_direct_peer_cannot_pass_even_when_public_ip_matches(self):
        run = self.run_probe(ipify_vps2='', peer='1.1.1.1:443')
        self.assertEqual(run.returncode, 2)

    def test_unprotected_routes_cannot_pass_even_when_public_ip_matches(self):
        run = self.run_probe(guard='missing')
        self.assertEqual(run.returncode, 4)
        self.assertEqual(run.stdout, '')

    def test_disallows_a_direct_rule_ahead_of_the_socks_guard(self):
        current = json.loads(rp.xray_server(CFG))
        snippet = ROOT / 'src/py/snippets/failclosed_static.py'
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'xray.json'
            path.write_text(json.dumps(current))
            self.assertEqual(subprocess.run(['python3', '-I', snippet, path], check=False).returncode, 0)
            current['routing']['rules'].insert(0, {'type': 'field', 'inboundTag': ['socks-in'],
                                                  'outboundTag': 'direct'})
            path.write_text(json.dumps(current))
            self.assertEqual(subprocess.run(['python3', '-I', snippet, path], check=False).returncode, 1)

    def test_no_pin_requires_a_live_pair_and_a_public_ipv4(self):
        self.assertEqual(self.run_probe(saved='').returncode, 0)
        self.assertEqual(self.run_probe(saved='', ipify_vps2='', cloudflare_vps2='').returncode, 1)
        for invalid in ('127.0.0.1', '224.0.0.2', '8.8.4.999', '93.184.215.14\nip=8.8.4.4'):
            with self.subTest(invalid=invalid):
                result = self.run_probe(ipify_vps2='', cloudflare_vps2=invalid, cloudflare_socks=invalid, saved='')
                self.assertEqual(result.returncode, 1)

    def test_socks_probe_ignores_shell_proxy_overrides_and_curl_config(self):
        script = r'''
set -uo pipefail
source "$1"
sx_proxy() { echo 'socks5h://127.0.0.1:1080'; }
curl() {
  [[ $1 == -q && $ALL_PROXY == socks5h://127.0.0.1:1080 ]] || return 1
  for key in HTTP_PROXY http_proxy HTTPS_PROXY https_proxy NO_PROXY no_proxy all_proxy; do
    [[ ! -v $key ]] || return 1
  done
}
sx https://example.net || exit 1
[[ $HTTPS_PROXY == other && $NO_PROXY == '*' ]]
'''
        run = subprocess.run(['bash', '-c', script, 'egress', str(ROOT / 'src/lib/fetch.sh')],
                             env=dict(os.environ, HTTPS_PROXY='other', NO_PROXY='*', all_proxy='other'),
                             check=False, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
