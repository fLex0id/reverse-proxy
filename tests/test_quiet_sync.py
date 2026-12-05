"""Opt-in quiet route synchronisation: probe hint, VPS-1 decision and defaults."""
import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rp_quiet", ROOT / "src/py/rp.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
CLI = (ROOT / "src/vps2/runtime/cli.sh").read_text()
# Only the probe functions: the head of cli.sh needs a configured VPS-2.
PROBES = CLI[CLI.index("# Для коротких проб"):CLI.index("t1_check() {")]


def bash(script, *args, **env):
    return subprocess.run(["bash", "-c", script, "fixture", *map(str, args)],
                          capture_output=True, text=True, timeout=20, env=dict(os.environ, **env))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Decision(unittest.TestCase):
    """route_quiet_due: the management SSH is skipped only when everything agrees."""

    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.dir = Path(self.work.name)
        source = (ROOT / "src/mod/route.sh").read_text().replace("/proc/uptime", "$STATE/uptime")
        (self.dir / "route.sh").write_text(source)
        self.state = {"uptime": "10000.5 0.0\n",
                      "route-quiet": "10180 reality-xhttp2 xray-1\n",
                      "hint": "9990 auto/reality-xhttp2\n",
                      "route-target": "r-xhttp2\n", "route-policy": "auto\n"}

    def due(self, instance="xray-1", **changes):
        for name in ["route-transition", *self.state]:
            (self.dir / name).unlink(missing_ok=True)
        files = dict(self.state, **{k.replace("_", "-"): v for k, v in changes.items()})
        for name, text in files.items():
            if text is not None:
                (self.dir / name).write_text(text)
        result = bash(r'''
source "$1"; STATE=$2; ROUTE_HINT_FILE=$STATE/hint
cf() { case $1 in TRANSPORT_ORDER) echo 'reality-xhttp2 reality-xhttp hy2-wg' ;; *) echo "${2:-}" ;; esac; }
route_xray_instance() { echo "$INSTANCE"; }
if route_quiet_due; then echo ssh; else echo quiet; fi
''', self.dir / "route.sh", self.dir, INSTANCE=instance)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_matching_fresh_hint_skips_ssh(self):
        self.assertEqual(self.due(), "quiet")

    def test_every_doubt_falls_back_to_ssh(self):
        cases = {
            "no record": {"route_quiet": None},
            "damaged record": {"route_quiet": "x y\n"},
            "control check due": {"route_quiet": "10000 reality-xhttp2 xray-1\n"},
            "uptime reset": {"route_quiet": "90000 reality-xhttp2 xray-1\n"},
            "pending switch": {"route_transition": "id=1\n"},
            "no hint": {"hint": None},
            "damaged hint": {"hint": "soon auto/reality-xhttp2\n"},
            "stale hint": {"hint": "9964 auto/reality-xhttp2\n"},
            "hint from the future": {"hint": "10001 auto/reality-xhttp2\n"},
            "extra words": {"hint": "9990 auto/reality-xhttp2 extra\n"},
            "new transport": {"hint": "9990 auto/hy2-wg\n"},
            "manual pin": {"hint": "9990 manual/reality-xhttp2\n"},
            "local target differs": {"route_target": "r-xhttp\n"},
            "local policy differs": {"route_policy": "manual\n"},
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertEqual(self.due(**change), "ssh")
        self.assertEqual(self.due(instance="xray-2"), "ssh")
        self.assertEqual(self.due(instance=""), "ssh")

    def test_staleness_follows_watch_interval(self):
        self.assertEqual(self.due(hint="9965 auto/reality-xhttp2\n"), "quiet")

    def test_fallback_keeps_the_existing_ssh_frequency(self):
        fallback = {"route_target": "r-xhttp\n", "hint": "9990 auto/reality-xhttp\n"}
        self.assertEqual(self.due(route_quiet="10180 reality-xhttp xray-1\n", **fallback), "ssh")

    def test_record_is_kept_only_for_an_authoritative_primary_auto_snapshot(self):
        (self.dir / "uptime").write_text("10000.5 0.0\n")
        result = bash(r'''
source "$1"; STATE=$2; RANDOM=1
cf() { echo 'reality-xhttp2 reality-xhttp hy2-wg'; }
route_xray_instance() { echo xray-1; }
snap() { printf 'mode=%s\nactive=%s\n' "$1" "$2"; }
show() {
  if [[ ! -e $STATE/route-quiet ]]; then echo poll; return; fi
  read -r due rest <"$STATE/route-quiet"
  ((due >= 10120 && due <= 10180)) || exit 9
  echo "$rest"
}
route_quiet_record "$(snap auto reality-xhttp2)"; show
route_quiet_record "$(snap manual:reality-xhttp2 reality-xhttp2)"; show
route_quiet_record "$(snap auto reality-xhttp)"; show
route_xray_instance() { echo xray-2; }
route_quiet_record "$(snap auto reality-xhttp2)"; show
route_quiet_record 'garbage' || echo rejected
''', self.dir / "route.sh", self.dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "reality-xhttp2 xray-1", "poll", "poll", "reality-xhttp2 xray-2", "rejected"])


class Loop(unittest.TestCase):
    def calls(self, sync_mode):
        with tempfile.TemporaryDirectory() as work:
            d = Path(work)
            source = (ROOT / "src/mod/route.sh").read_text().replace("/proc/uptime", "$STATE/uptime")
            (d / "route.sh").write_text(source.replace("/run/rp.lock", "$STATE/lock"))
            (d / "uptime").write_text("10000.5 0.0\n")
            result = bash(r'''
source "$1"; STATE=$2; ROUTE_HINT_FILE=$STATE/hint
cf() { case $1 in ROLE) echo vps1 ;; ROUTE_SYNC_MODE) echo "$SYNC" ;; TRANSPORT_ORDER) echo "reality-xhttp2 reality-xhttp" ;; *) echo "${2:-}" ;; esac; }
route_xray_instance() { echo xray-1; }
failback_idle_sample() { return 1; }
vps2_read() { echo ssh >>"$STATE/calls"; printf 'mode=auto\nactive=reality-xhttp2\nfailback=passive\n'; }
route_reconcile_snapshot() { echo r-xhttp2 >"$STATE/route-target"; echo auto >"$STATE/route-policy"; }
for i in 1 2 3; do route_sync || exit; echo '9999 auto/reality-xhttp2' >"$STATE/hint"; done
echo '9999 auto/reality-xhttp' >"$STATE/hint"; route_sync
wc -l <"$STATE/calls"
''', d / "route.sh", d, SYNC=sync_mode)
            self.assertEqual(result.returncode, 0, result.stderr)
            return int(result.stdout)

    def test_default_polls_every_tick(self):
        self.assertEqual(self.calls("poll"), 4)
        self.assertEqual(self.calls("unknown"), 4)

    def test_quiet_opens_ssh_first_and_on_change(self):
        self.assertEqual(self.calls("quiet"), 2)


class Wire(unittest.TestCase):
    """The hint replaces zero bytes: header and payload length stay unchanged."""

    def capture(self, *hint):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        received = bytearray()

        def serve():
            conn, _ = server.accept()
            with conn:
                while len(received) < len(b"UP 700\n") + 700:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    received.extend(chunk)
                conn.sendall(b"OK 700\n")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = bash(PROBES + '\nxfer_up 127.0.0.1 "$1" 700 "" "" "$2"', server.getsockname()[1],
                      hint[0] if hint else "")
        thread.join(5)
        server.close()
        self.assertEqual(result.returncode, 0, result.stderr)
        return bytes(received)

    def test_default_probe_is_unchanged(self):
        self.assertEqual(self.capture(), b"UP 700\n" + bytes(700))

    def test_hint_keeps_probe_length(self):
        data = self.capture("auto/reality-xhttp2")
        line = b"rp-route auto/reality-xhttp2\n"
        self.assertEqual(data, b"UP 700\n" + line + bytes(700 - len(line)))

    def test_hint_only_for_committed_transport_when_enabled(self):
        script = PROBES + r'''
active() { echo "$ACTIVE"; }
mode_get() { echo "$MODE"; }
route_hint "$1"
'''
        cases = [("1", "hy2-wg", "auto", "auto/hy2-wg\n"),
                 ("1", "hy2-wg", "manual:hy2-wg", "manual/hy2-wg\n"),
                 ("1", "reality-xhttp", "auto", ""),
                 ("1", "hy2-wg", "manual:reality-xhttp", ""),
                 ("0", "hy2-wg", "auto", ""), ("", "hy2-wg", "auto", "")]
        for flag, act, mode, expected in cases:
            with self.subTest(flag=flag, active=act, mode=mode):
                result = bash(script, "hy2-wg", ROUTE_HINT=flag, ACTIVE=act, MODE=mode)
                self.assertEqual((result.returncode, result.stdout), (0, expected), result.stderr)

    def test_switch_does_not_run_an_extra_probe(self):
        watch = (ROOT / "src/vps2/runtime/watch.sh").read_text()
        body = watch[watch.index("set_active() {"):watch.index("clear_active() {")]
        for flag in ("1", ""):
            with tempfile.TemporaryDirectory() as work:
                result = bash('ST=$1\nhealth_probe() { echo "probe $1"; return 1; }\n' + body +
                              'set_active hy2-wg', work, ROUTE_HINT=flag)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                self.assertEqual((Path(work) / "active").read_text(), "hy2-wg\n")


class Echo(unittest.TestCase):
    def test_hint_requires_trusted_peer_and_exact_form(self):
        with tempfile.TemporaryDirectory() as work:
            path = str(Path(work) / "hint")
            good = b"rp-route auto/reality-xhttp2\n" + bytes(20)
            for head, peer in [(good, "10.8.0.2"), (good, "203.0.113.9"), (bytes(64), "127.0.0.1"),
                               (b"rp-route auto/tcp\n", "127.0.0.1"),
                               (b"rp-route auto/hy2-wg", "127.0.0.1"),
                               (b"x" + good, "127.0.0.1")]:
                self.assertFalse(rp.save_route_hint(head, peer, path), (head, peer))
            self.assertFalse(os.path.exists(path))
            for peer in ("127.0.0.1", "10.77.0.2"):
                self.assertTrue(rp.save_route_hint(good, peer, path))
            self.assertRegex(Path(path).read_text(), r"^\d+ auto/reality-xhttp2\n$")
            self.assertFalse(rp.save_route_hint(good, "127.0.0.1", work + "/missing/hint"))

    def test_running_echo_with_real_probe_and_selftest(self):
        with tempfile.TemporaryDirectory() as work:
            hint, port = Path(work) / "hint", free_port()
            code = ("import importlib.util, sys\n"
                    "s = importlib.util.spec_from_file_location('rp', sys.argv[1])\n"
                    "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                    "m.ECHO_PORT = int(sys.argv[2]); m.ROUTE_HINT_FILE = sys.argv[3]\n"
                    "m.cmd_echo(None)\n")
            server = subprocess.Popen([sys.executable, "-B", "-c", code, str(ROOT / "src/py/rp.py"),
                                       str(port), str(hint)])
            self.addCleanup(server.wait, 5)
            self.addCleanup(server.terminate)
            for _ in range(100):
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                except OSError:
                    time.sleep(0.05)
            probe = PROBES + '\nxfer_up 127.0.0.1 "$1" 900 "" "" "$2"'
            self.assertEqual(bash(probe, port, "").returncode, 0)
            self.assertFalse(hint.exists())
            self.assertEqual(bash(probe, port, "manual/hy2o-wg").returncode, 0)
            self.assertTrue(hint.read_text().endswith(" manual/hy2o-wg\n"))
            source = (ROOT / "src/mod/route.sh").read_text().replace("/dev/tcp/127.0.0.1/7000",
                                                                    f"/dev/tcp/127.0.0.1/{port}")
            self.assertIn(f"/{port}", source)
            (Path(work) / "route.sh").write_text(source)
            result = bash('source "$1"; ROUTE_HINT_FILE=$2; route_quiet_selftest',
                          Path(work) / "route.sh", hint)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(hint.exists())


class Config(unittest.TestCase):
    def test_flag_reaches_vps2_only_in_quiet_mode(self):
        base = {"PUBLIC_IP": "203.0.113.1"}
        for value, present in [(None, False), ("poll", False), ("", False), ("quiet", True)]:
            cfg = dict(base) if value is None else dict(base, ROUTE_SYNC_MODE=value)
            text = rp.vps2_conf(cfg, ["reality-xhttp2"])
            self.assertEqual('ROUTE_HINT="1"\n' in text, present, value)


if __name__ == "__main__":
    unittest.main()
