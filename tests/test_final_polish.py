"""Checks for idle failback and Teleport maintenance without live services."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def invoke(script, *args, **env):
    return subprocess.run(["bash", "-c", script, "fixture", *map(str, args)],
                          capture_output=True, text=True, timeout=15, env=dict(os.environ, **env))


class FailbackIdle(unittest.TestCase):
    def test_requires_quiet_and_resets_on_traffic_or_sampling_gap(self):
        script = r'''
source "$1"
STATE=$2
cf() { printf '%s\n' "${2:-}"; }
sample() {
  printf '%s.00 0.00\n' "$1" >"$STATE/uptime"
  printf '%s\n' "$2" >"$STATE/rx_bytes"
  printf '%s\n' "$3" >"$STATE/tx_bytes"
  if failback_idle_sample; then echo ready; else echo busy; fi
}
sample 100 1000 1000
for tick in {110..220..10}; do sample "$tick" 1000 1000; done
sample 224 1000 1001
for tick in {234..344..10}; do sample "$tick" 1000 1001; done
sample 400 1000 1001
'''
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work)
            source = (ROOT / "src/mod/route.sh").read_text().replace("/proc/uptime", "$STATE/uptime")
            source = source.replace("/sys/class/net/wg0/statistics/", "$STATE/")
            (temp / "route.sh").write_text(source)
            result = invoke(script, temp / "route.sh", temp)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["busy"] * 12 + ["ready"] + ["busy"] * 12 + ["ready", "busy"])

    def test_window_accepts_midnight_and_old_or_manual_sample_is_denied(self):
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work)
            source = (ROOT / "src/mod/route.sh").read_text()
            (temp / "route.sh").write_text(source)
            result = invoke(r'''
source "$1"; STATE=$2
cf() { case $1 in FAILBACK_WINDOW_UTC) echo 23:45-00:15 ;; *) echo "$2";; esac; }
date() { printf '00 01\n'; }
failback_idle_sample
''', temp / "route.sh", temp)
            self.assertEqual(result.returncode, 0, result.stderr)
            watch = (ROOT / "src/vps2/runtime/watch.sh").read_text().split("# On reboot services", 1)[0]
            watch = watch.replace("ST=/var/lib/rp", "ST=$TEST_STATE").replace(". /etc/rp/rp2.conf", ":")
            watch = watch.replace("/proc/uptime", "$ST/uptime")
            (temp / "watch.sh").write_text(watch)
            (temp / "uptime").write_text("1000.50 0.00\n")
            (temp / "failback-policy").write_text("idle\n")
            for mode, sample, permitted in [("auto", 995, True), ("auto", 993, False),
                                             ("auto", 1001, False), ("manual:hy2-wg", 999, False)]:
                with self.subTest(mode=mode, sample=sample):
                    (temp / "failback-idle").write_text(f"{sample}\n")
                    result = invoke('source "$1"; fn() { echo "$TEST_MODE"; }; failback_permitted',
                                    temp / "watch.sh", TEST_STATE=work, TEST_MODE=mode)
                    self.assertEqual(result.returncode == 0, permitted, result.stderr)


class TeleportMaintenance(unittest.TestCase):
    def run_helper(self, command, *args, **env):
        return invoke(f'source "$1"; shift; {command} "$@"',
                      ROOT / "src/integrations/teleport-maintenance.sh", *args, **env)

    def test_agent_never_selects_a_newer_package(self):
        for agent, cluster, permitted in [("19.9.1", "19.10.0", True),
                                          ("19.1.1", "19.1.1", True),
                                          ("19.1.2", "19.1.1", False),
                                          ("20.0.0", "19.99.99", False),
                                          ("unknown", "19.0.1", False)]:
            with self.subTest(agent=agent, cluster=cluster):
                result = self.run_helper("teleport_version_allowed", agent, cluster)
                self.assertEqual(result.returncode == 0, permitted, result.stderr)

    def test_acl_preserves_agent_and_only_matches_local_proxy_port(self):
        result = self.run_helper("teleport_acl_rules", "192.0.2.2", "192.0.2.8, 2001:db8::/64")
        self.assertEqual(result.returncode, 0, result.stderr)
        for expression in ["fib daddr type != local return", "ip saddr 192.0.2.2/32 tcp dport 4443 return",
                           "ip saddr 192.0.2.8/32 tcp dport 4443 return",
                           "ip6 saddr 2001:db8::/64 tcp dport 4443 return", "tcp dport 4443 counter drop"]:
            self.assertIn(expression, result.stdout)
        for invalid in ["0.0.0.0/0", "::/0", "192.0.2.8;foobar"]:
            self.assertNotEqual(self.run_helper("teleport_acl_rules", "192.0.2.2", invalid).returncode, 0)

    def test_check_missing_ss_is_irrelevant_without_teleport(self):
        result = invoke(r'''
source "$1"
command() { [[ $* != "-v teleport" ]]; }
ss() { exit 98; }
teleport_rp_port_free 4443
''', ROOT / "src/integrations/teleport.sh")
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("openssl"), "openssl отсутствует, проверка доверия и ключа пропущена")
    def test_certificate_requires_right_name_and_key(self):
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work)
            ca = temp / "ca.pem"
            cert, key = temp / "leaf.pem", temp / "leaf.key"
            args = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=proxy.example",
                    "-addext", "subjectAltName=DNS:proxy.example"]
            subprocess.run(args, check=True, capture_output=True)
            ca.write_bytes(cert.read_bytes())
            other = temp / "other.pem"
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-out", str(other)],
                           check=True, capture_output=True)
            for name, pair, permitted in [("proxy.example", key, True), ("wrong.example", key, False),
                                           ("proxy.example", other, False)]:
                with self.subTest(name=name, pair=pair.name):
                    result = self.run_helper("teleport_validate_keypair", name, cert, pair, temp,
                                             SSL_CERT_FILE=str(ca))
                    self.assertEqual(result.returncode == 0, permitted, result.stderr)
