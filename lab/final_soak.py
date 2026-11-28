#!/usr/bin/env python3
"""Six-hour acceptance sample for the owner-authorized lab. No service changes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import time


def remote(host, command, timeout=45):
    if isinstance(host, tuple):
        host, relay = host
        command = shlex.join([*relay, command])
    try:
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, command],
            text=True, capture_output=True, timeout=timeout)
        return result.returncode, result.stdout
    except subprocess.TimeoutExpired:
        return 124, ""


def clock_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record(path, row):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def source_identity(lab1, lab2):
    first = """set -euo pipefail
sha256sum /usr/local/bin/rp /etc/rp/rp.conf
release=$(sed -n 's/^RP_RELEASE_ID="\\([a-f0-9]*\\)"$/\\1/p' /usr/local/bin/rp)
if test -n "$release"; then find "/usr/local/lib/rp/releases/$release" -type f -print0 | sort -z | xargs -0 -r sha256sum; fi"""
    second = ("sha256sum /usr/local/bin/rp /usr/local/lib/rp/watch.sh "
              "/usr/local/lib/rp/transaction.py /etc/rp/rp2.conf")
    values = []
    for host, cmd in ((lab1, first), (lab2, second)):
        rc, value = remote(host, cmd)
        if rc or not value.strip():
            return None
        values.append(value)
    return values


def resources(host, units):
    command = ("awk '/^MemAvailable:/{print $2}' /proc/meminfo; "
               "df -Pk /var/lib/rp | awk 'NR==2{print $4}'; "
               "cat /proc/sys/kernel/random/boot_id; "
               f"systemctl show {units} -p Id -p NRestarts -p InvocationID")
    rc, output = remote(host, command)
    lines = output.splitlines()
    if rc or len(lines) < 3 or not all(line.isdigit() for line in lines[:2]):
        return None
    return {"available_memory_kib": int(lines[0]), "available_disk_kib": int(lines[1]),
            "boot_id": lines[2], "units": lines[3:]}


def transcript(host):
    command = """set -uo pipefail
read -r active </var/lib/rp/active || exit 1
case $active in reality-xhttp2|reality-xhttp|hy2-wg|hy2o-wg) ;; *) exit 2;; esac
printf '%s\\n' "$active"
for step in 1 2 3; do
  if rp _fn "t${step}_check" "$active" >/dev/null 2>&1; then status=PASS; else status=FAIL; fi
  printf 'T%s=%s\\n' "$step" "$status"
done
read -r current </var/lib/rp/active && [[ $current == "$active" ]]
"""
    rc, text = remote(host, command, timeout=150)
    fields = text.splitlines()
    if rc or len(fields) != 4:
        return None
    return {"transport": fields[0], "tests": dict(field.split("=", 1) for field in fields[1:])}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("lab1", "client", "output", "commit"):
        p.add_argument("--" + field, required=True)
    a = p.parse_args()
    lab2 = (a.lab1, ("rp", "ssh"))
    root = Path(__file__).resolve().parents[1]
    def git_head():
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if git_head() != a.commit:
        raise SystemExit("Selected commit and current checkout differ")
    os.umask(0o077)
    output = Path(a.output)
    output.mkdir(mode=0o700, parents=True)
    baseline = source_identity(a.lab1, lab2)
    if baseline is None:
        raise SystemExit("Could not verify both installed roles")
    record(output / "starting.jsonl", {"utc": clock_utc(), "commit": a.commit})
    started = time.monotonic()
    end = started + 6 * 3600
    next_probe = started
    targets = [started + hour * 3600 for hour in range(7)]
    initial_resources = None
    results = []
    probe_count = 0
    probes = []
    capture = None
    with ThreadPoolExecutor(max_workers=3) as pool:
        while time.monotonic() < end or targets or capture:
            now = time.monotonic()
            if capture and all(job.done() for job in capture[2]):
                hour, sample, jobs = capture
                info, vps1, vps2 = (job.result() for job in jobs)
                identity_ok = git_head() == a.commit and source_identity(a.lab1, lab2) == baseline
                state = (vps1, vps2)
                if initial_resources is None:
                    initial_resources = state
                stable = all(r is not None for r in state) and all(
                    initial and curr["boot_id"] == initial["boot_id"] and curr["units"] == initial["units"]
                    for curr, initial in zip(state, initial_resources))
                row = {"hour": hour, "utc": sample, "transport": info and info["transport"],
                       "T1_T3": info and info["tests"], "vps1": vps1, "vps2": vps2,
                       "probes": len(probes), "lost_probes": sum(rc != 0 for rc in probes),
                       "code_matches": identity_ok, "services_unchanged": stable}
                row["result"] = "PASS" if (info and all(v == "PASS" for v in info["tests"].values())
                                           and identity_ok and stable and all(rc == 0 for rc in probes)) else "FAIL"
                record(output / "hours.jsonl", row)
                results.append(row["result"])
                probes.clear()
                capture = None
            if targets and now >= targets[0] and capture is None:
                hour = 7 - len(targets)
                targets.pop(0)
                capture = (hour, clock_utc(), [
                    pool.submit(transcript, lab2),
                    pool.submit(resources, a.lab1, "rp-xray rp-hy2 rp-hy2o rp-net teleport"),
                    pool.submit(resources, lab2, "rp-watch rp-xray@xhttp rp-xray@xhttp2 rp-hy2 rp-hy2o teleport"),
                ])
            if now >= next_probe and next_probe < end:
                rc, _ = remote(a.client, "ip netns exec rp-lab-client curl -4 -fsS --max-time 8 "
                                "https://1.1.1.1/cdn-cgi/trace -o /dev/null", timeout=15)
                record(output / "probes.jsonl", {"utc": clock_utc(), "rc": rc})
                probes.append(rc)
                probe_count += 1
                next_probe += 30
            else:
                time.sleep(1)
    result = "PASS" if probe_count == 720 and len(results) == 7 and all(
        result == "PASS" for result in results) else "FAIL"
    record(output / "finished.jsonl", {"utc": clock_utc(), "result": result,
                                       "commit": a.commit, "seconds": round(time.monotonic() - started)})
    return result != "PASS"


if __name__ == "__main__":
    raise SystemExit(main())
