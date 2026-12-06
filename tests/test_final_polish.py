"""Checks for idle failback and Teleport maintenance without live services."""
import json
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
    def test_idle_waits_for_hysteria_traffic_and_requires_fresh_counters(self):
        script = r'''
set -uo pipefail
source "$1"
STATE=$2
cf() {
  case $1 in
    CLIENT_PROTOCOLS) echo 'wg hy2 hy2o' ;;
    FAILBACK_IDLE_SECONDS) echo 30 ;;
    *) printf '%s\n' "${2:-}" ;;
  esac
}
nft() { echo 'packets 0 bytes 0'; }
client_hy2_python() {
  [[ $* == 'traffic hy2 hy2o' ]] || return 1
  cat "$STATE/hy-traffic"
}
sample() {
  printf '%s.00 0.00\n' "$1" >"$STATE/uptime"
  if failback_idle_sample; then echo ready; else echo busy; fi
}
printf '100\n' >"$STATE/hy-traffic"
sample 100
printf '200\n' >"$STATE/hy-traffic"
sample 110
printf '250\n' >"$STATE/hy-traffic"
sample 120
for seconds in 130 140 150; do sample "$seconds"; done
rm "$STATE/hy-traffic"
sample 160
[[ ! -e $STATE/failback-traffic ]]
'''
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work)
            source = (ROOT / 'src/mod/route.sh').read_text().replace('/proc/uptime', '$STATE/uptime')
            helper = temp / 'route.sh'
            helper.write_text(source)
            result = invoke(script, helper, temp)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(result.stdout.splitlines(), ['busy'] * 5 + ['ready', 'busy'])

    def test_requires_quiet_and_resets_on_traffic_or_sampling_gap(self):
        script = r'''
source "$1"
STATE=$2
cf() { printf '%s\n' "${2:-}"; }
nft() {
  [[ $* == '-n list counter inet rp_guard client_traffic' ]] || return 1
  printf 'packets 1 bytes %s\n' "$(( $(<"$STATE/rx_bytes") + $(<"$STATE/tx_bytes") ))"
}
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
            cases = [("auto", 995, False, True), ("auto", 995, True, False),
                     ("auto", 993, False, False), ("auto", 1001, False, False),
                     ("manual:hy2-wg", 999, False, False)]
            for mode, sample, higher_priority_blocked, permitted in cases:
                with self.subTest(mode=mode, sample=sample, higher_priority_blocked=higher_priority_blocked):
                    (temp / "failback-idle").write_text(f"{sample}\n")
                    result = invoke('''source "$1"
fn() { echo "$TEST_MODE"; }
allowed() { [[ $1 == reality-xhttp2 && $TEST_BLOCKED == 0 ]]; }
order=(reality-xhttp2 hy2-wg)
failback_permitted hy2-wg
''', temp / "watch.sh", TEST_STATE=work, TEST_MODE=mode, TEST_BLOCKED=str(int(higher_priority_blocked)))
                    self.assertEqual(result.returncode == 0, permitted, result.stderr)


class CoreUpgradeAcceptance(unittest.TestCase):
    def test_explicit_and_menu_upgrades_use_the_accepted_ceiling(self):
        result = invoke(r'''
source "$1"
XRAY_PINNED=26.4.25 HY2_PINNED=2.8.2 XRAY_BIN=/unused
cf() { echo 26.4.25; }
gh_tags() { printf '%s\n' 26.11.9 26.4.25 26.3.27; }
need_vps1() { :; }; die() { exit 1; }; yesno() { exit 9; }
[[ $(upg_list xray) == $'26.4.25\n26.3.27' ]] || exit 2
upg_accepted hy2 2.8.2 || exit 3
! upg_accepted hy2 2.14.0 || exit 4
cmd_upgrade xray 26.11.9
''', ROOT / "src/mod/update.sh")
        self.assertEqual(result.returncode, 1, result.stderr)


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

    def test_unverified_repo_installer_is_never_run(self):
        with tempfile.TemporaryDirectory() as directory:
            result = invoke(r'''
source "$1"
fetch() { printf 'unexpected bytes\n' >"$2"; }
run() { printf 'unexpected command\n'; }
err() { printf '%s\n' "$*" >&2; }
teleport_install_package "$2" 19.0.2
''', ROOT / "src/integrations/teleport.sh", directory)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("проверенный установщик", result.stderr)

    def test_verified_repo_scopes_the_package_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            result = invoke(r'''
source "$1"
fetch() { : >"$2"; }
sha256sum() { cat >/dev/null; }
run() { shift; printf '%s\n' "$*"; }
teleport_install_package "$2" 19.0.2
''', ROOT / "src/integrations/teleport.sh", directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("TELEPORT_REPO_EXPECTED_FPR=95AB1A0D022288C96B135E395D6220FDB9C74356", result.stdout)
            self.assertIn("dnf -y repository-packages flex0id-teleport install teleport-19.0.2", result.stdout)

    def test_unhealthy_https_is_a_real_failure(self):
        result = invoke(r'''
source "$1"
systemctl() { :; }; tctl() { :; }; sleep() { :; }
curl() { return 22; }; err() { printf '%s\n' "$*" >&2; }
teleport_wait_cluster proxy.example 1
''', ROOT / "src/integrations/teleport.sh")
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_acl_preserves_agent_and_only_matches_local_proxy_port(self):
        result = self.run_helper("teleport_acl_rules", "192.0.2.2", "192.0.2.8, 2001:db8::/64")
        self.assertEqual(result.returncode, 0, result.stderr)
        for expression in ["fib daddr type != local return", "ip saddr 192.0.2.2/32 tcp dport 4443 return",
                           "ip saddr 192.0.2.8/32 tcp dport 4443 return",
                           "ip6 saddr 2001:db8::/64 tcp dport 4443 return", "tcp dport 4443 counter drop"]:
            self.assertIn(expression, result.stdout)
        for invalid in ["0.0.0.0/0", "::/0", "192.0.2.8;foobar"]:
            self.assertNotEqual(self.run_helper("teleport_acl_rules", "192.0.2.2", invalid).returncode, 0)

    def test_acl_handles_cluster_without_an_agent_and_explicit_public_access(self):
        admin = self.run_helper("teleport_acl_rules", "", "192.0.2.8")
        self.assertEqual(admin.returncode, 0, admin.stderr)
        self.assertIn("192.0.2.8/32 tcp dport 4443 return", admin.stdout)
        self.assertIn("tcp dport 4443 counter drop", admin.stdout)
        public = self.run_helper("teleport_acl_rules", "", "")
        self.assertEqual(public.returncode, 0, public.stderr)
        self.assertNotIn("counter drop", public.stdout)

    def test_change_web_allowlist_preserves_or_explicitly_unpins_the_agent(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "etc/teleport").mkdir(parents=True)
            units = root / "etc/systemd/system"
            units.mkdir(parents=True)
            (units / "teleport.service.d").mkdir()
            (units / "teleport.service.d/90-rp-acl.conf").write_text("BindsTo=teleport-rp-acl.service\n")
            (units / "teleport-rp-acl.service").write_text("Description=Teleport TCP/4443 source addresses\n")
            source = (ROOT / "src/integrations/teleport-maintenance.sh").read_text()
            helper = root / "teleport.sh"
            helper.write_text(source.replace("/etc/", work + "/etc/"))
            rules = root / "etc/teleport/rp-acl.nft"
            script = '''
source "$1"
yesno() { return 0; }; nft() { return 0; }; ok() { :; }; restorecon() { :; }
teleport_acl_rules 192.0.2.2 192.0.2.8 >"$2"
teleport_access set 192.0.2.9
grep -Fq '192.0.2.2/32 tcp dport 4443 return' "$2" || exit 1
grep -Fq '192.0.2.9/32 tcp dport 4443 return' "$2" || exit 1
teleport_access all
grep -Fxq '# rp-teleport-agent 192.0.2.2' "$2" || exit 1
if grep -Fq 'counter drop' "$2"; then exit 1; fi
teleport_access set 192.0.2.9 clear
if grep -Fq '192.0.2.2' "$2"; then exit 1; fi
'''
            result = invoke(script, helper, rules)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_agent_management_requires_owned_state_and_stock_role(self):
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work)
            marker = temp / "state/role"
            marker.parent.mkdir()
            conf = temp / "teleport.yaml"
            helper = temp / "agent.sh"
            src = (ROOT / "src/integrations/teleport.sh").read_text()
            src = src.replace("/var/lib/teleport-rp/role", str(marker)).replace("/etc/teleport.yaml", str(conf))
            helper.write_text(src)
            if os.geteuid() != 0:
                self.skipTest("проверка принадлежности файла root требует root")
            marker.write_text("agent\n")
            marker.chmod(0o600)
            script = 'source "$1"; teleport_agent_config proxy.example node >"$2"; chmod 600 "$2"; teleport_agent_owned'
            result = invoke(script, helper, conf)
            self.assertEqual(result.returncode, 0, result.stderr)
            cfg = json.loads(conf.read_text())
            cfg["auth_service"]["enabled"] = True
            conf.write_text(json.dumps(cfg))
            result = invoke('source "$1"; teleport_agent_owned', helper)
            self.assertNotEqual(result.returncode, 0)

    def test_cluster_removal_requires_unmodified_owned_config_and_keeps_recovery_copy(self):
        if os.geteuid() != 0:
            self.skipTest("проверка принадлежности файла root требует root")
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name in ('etc/teleport/rp-certificates/initial', 'etc/firewalld/policies', 'etc/rp',
                         'var/lib/teleport', 'var/lib/teleport-rp'):
                (root / name).mkdir(parents=True)
            (root / 'etc/rp/rp.conf').write_text('rp fixture\n')
            (root / 'var/lib/teleport/identity').write_text('cluster fixture\n')
            marker = root / 'var/lib/teleport-rp/role'
            marker.write_text('cluster\n')
            marker.chmod(0o600)
            config = root / 'etc/teleport.yaml'
            maint = root / 'maintenance.sh'
            original = (ROOT / 'src/integrations/teleport-maintenance.sh').read_text()
            for prefix in ('/etc/', '/var/', '/usr/local/'):
                original = original.replace(prefix, work + prefix)
            maint.write_text(original)
            setup = '''
source "$1"; source "$2"
cert="$3/etc/teleport/rp-certificates/initial"
teleport_cluster_config proxy.example node "$cert/fullchain.pem" "$cert/key.pem" >"$3/etc/teleport.yaml"
chmod 600 "$3/etc/teleport.yaml"
'''
            module = ROOT / 'src/integrations/teleport.sh'
            result = invoke(setup, maint, module, root)
            self.assertEqual(result.returncode, 0, result.stderr)
            command = '''
source "$1"; source "$2"
CONF="$3/etc/rp/rp.conf"
need_vps1() { :; }; err() { echo "$*"; }; note() { echo "$*"; }; ok() { echo "$*"; }
yesno() { test "$ANSWER" = yes; }
systemctl() { echo "systemctl $*"; return 0; }
rpm() { echo "rpm $*"; return 0; }
cmd_teleport remove
'''
            policy = root / 'etc/firewalld/policies/teleport-rp.xml'
            policy.write_text('<policy><service name="external"/></policy>')
            refusal = invoke(command, maint, module, root, ANSWER='yes')
            self.assertNotEqual(refusal.returncode, 0, refusal.stdout)
            self.assertNotIn('systemctl', refusal.stdout)
            policy.unlink()
            refused = invoke(command, maint, module, root, ANSWER='no')
            self.assertEqual(refused.returncode, 0, refused.stderr + refused.stdout)
            self.assertNotIn('systemctl', refused.stdout)
            result = invoke(command, maint, module, root, ANSWER='yes')
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            archive, = (root / 'var/lib').glob('teleport-removed.*')
            self.assertEqual(archive.stat().st_mode & 0o777, 0o700)
            self.assertEqual((archive / 'teleport/identity').read_text(), 'cluster fixture\n')
            self.assertTrue((archive / 'teleport.yaml').is_file())
            self.assertFalse(config.exists())
            self.assertEqual((root / 'etc/rp/rp.conf').read_text(), 'rp fixture\n')

    def test_teleport_rpm_removal_cleans_only_the_inactive_unowned_stock_unit(self):
        if os.geteuid() != 0:
            self.skipTest("проверка принадлежности файла root требует root")
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            unit = root / "teleport.service"
            source = (ROOT / "src/integrations/teleport-maintenance.sh").read_text()
            source = source.replace("/usr/lib/systemd/system/teleport.service", str(unit))
            helper = root / "maintenance.sh"
            helper.write_text(source)
            script = r'''
source "$1"
rpm() { [[ $RPM_OWNS_UNIT == yes ]]; }
systemctl() { [[ $1 == daemon-reload || $UNIT_ACTIVE == yes ]]; }
sha256sum() {
  if [[ $UNIT_CONTENT == stock ]]; then
    printf 'c06fc20ec16d0bbce2419b51d9cb560e19e59bfa553dd7ae9126b06831873091  %s\n' "$2"
  else
    command sha256sum "$@"
  fi
}
teleport_remove_generated_service
'''
            for content, owned, running, remains, status in (
                ("stock", "no", "no", False, 0), ("custom", "no", "no", True, 0),
                ("stock", "yes", "no", True, 0), ("stock", "no", "yes", True, 1),
            ):
                with self.subTest(content=content, owned=owned, running=running):
                    unit.write_text(content)
                    unit.chmod(0o644)
                    result = invoke(script, helper, UNIT_CONTENT=content, RPM_OWNS_UNIT=owned, UNIT_ACTIVE=running)
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual(unit.exists(), remains)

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

    def test_rotation_restores_old_config_when_teleport_fails_to_restart(self):
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work)
            (temp / "etc").mkdir()
            (temp / "state").mkdir()
            old_cert = temp / "old.pem"
            old_key = temp / "old.key"
            old_cert.write_text("old public test data\n")
            old_key.write_text("old private test data\n")
            old = temp / "etc/teleport.yaml"
            config = {
                "teleport": {"nodename": "test"},
                "proxy_service": {"public_addr": "proxy.example:4443",
                                  "https_keypairs": [{"cert_file": str(old_cert), "key_file": str(old_key)}]},
            }
            original = json.dumps(config).encode()
            old.write_bytes(original)
            new_cert = temp / "new.pem"
            new_key = temp / "new.key"
            new_cert.write_text("new public test data\n")
            new_key.write_text("new private test data\n")
            src = (ROOT / "src/integrations/teleport-maintenance.sh").read_text()
            src = src.replace("/etc/.teleport.yaml.rp", str(temp / "etc/.teleport.yaml.rp"))
            src = src.replace("/etc/teleport", str(temp / "etc/teleport"))
            src = src.replace("/var/lib/teleport-rp", str(temp / "state"))
            helper = temp / "maintenance.sh"
            helper.write_text(src)
            result = invoke(r'''
set -uo pipefail
source "$1"
teleport_domain_ok() { :; }; teleport_validate_keypair() { :; }
restorecon() { :; }; teleport() { :; }
openssl() { echo 'SHA256 Fingerprint=candidate'; }
teleport_wait_cluster() { :; }; warn() { echo "$*"; }; err() { echo "$*" >&2; }
systemctl() {
  [[ $1 != is-active ]] || return 3
  [[ $1 != restart ]] && return 0
  if [[ -f $TEST_STATE/first_restart_failed ]]; then return 0; fi
  touch "$TEST_STATE/first_restart_failed"
  return 1
}
teleport_rotate_cert "$2" "$3"
''', helper, new_cert, new_key, TEST_STATE=str(temp / "state"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Прежняя конфигурация Teleport восстановлена", result.stdout)
            self.assertEqual(old.read_bytes(), original)
            backups = list((temp / "state/cert-backups").glob("set.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "fullchain.pem").read_bytes(), old_cert.read_bytes())
