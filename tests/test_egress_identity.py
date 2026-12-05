"""Verify that different DNS backends cannot bypass the saved fingerprint."""

import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CompareExitIdentity(unittest.TestCase):
    def run_probe(self, direct, vps2='198.51.100.10', pinned='198.51.100.10', saved='198.51.100.10'):
        script = r'''
set -uo pipefail
source "$1"
sx() {
  if [[ " $* " == *' --connect-to api.ipify.org:443:8.8.8.8:443 '* ]]; then
    printf '%s' "$PINNED"
  else
    printf '%s' "$DIRECT"
  fi
}
vps2_read() {
  printf 'asked-vps2\n' >&3
  printf '8.8.8.8 %s\n' "$REFERENCE"
}
cf() { printf '%s' "$SAVED"; }
ip_hash() { printf '%s' "$1"; }
exec 3>&1
wait_exit_once
'''
        return subprocess.run(['bash', '-c', script, 'egress', str(ROOT / 'src/mod/diagnostics.sh')],
                              env=dict(os.environ, DIRECT=direct, REFERENCE=vps2, PINNED=pinned, SAVED=saved),
                              check=False, capture_output=True, text=True)

    def test_existing_match_does_not_need_another_request(self):
        run = self.run_probe(direct='198.51.100.10')
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, '')

    def test_matches_saved_identity_with_one_pinned_tls_endpoint(self):
        run = self.run_probe(direct='203.0.113.20')
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, 'asked-vps2\n')

    def test_matching_responses_cannot_replace_the_saved_fingerprint(self):
        run = self.run_probe(direct='203.0.113.20', vps2='198.51.100.20', pinned='198.51.100.20')
        self.assertNotEqual(run.returncode, 0)

    def test_rejects_mismatch_between_control_and_socks(self):
        run = self.run_probe(direct='203.0.113.20', pinned='198.51.100.20')
        self.assertNotEqual(run.returncode, 0)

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
