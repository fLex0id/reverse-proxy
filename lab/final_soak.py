#!/usr/bin/env python3
"""Six- or 72-hour acceptance sample for one immutable installation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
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


def journal(path, key):
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    if any(row[key] != index for index, row in enumerate(rows)):
        raise ValueError(f"missing or repeated checkpoints in {path.name}")
    return rows


def receipt(path):
    with path.open(encoding="utf-8") as stream:
        row, = [json.loads(line) for line in stream]
    return row


def source_identity(lab1, lab2):
    first = """set -euo pipefail
sha256sum /usr/local/bin/rp /usr/local/bin/xray /usr/local/bin/hysteria \
  /usr/local/lib/rp/rp.py /etc/rp/rp.conf /etc/rp/xray.json /etc/rp/rp.nft
release=$(sed -n 's/^RP_RELEASE_ID="\\([a-f0-9]*\\)"$/\\1/p' /usr/local/bin/rp)
if test -n "$release"; then find "/usr/local/lib/rp/releases/$release" -type f -print0 | sort -z | xargs -0 -r sha256sum; fi
for f in /usr/local/lib/rp/client_hy2.py /etc/rp/clients.tsv /etc/rp-hy2-client/clients.json \
  /etc/rp-hy2-client/rp-hy2*-client.json /var/lib/rp/assets/geo{ip,site}.dat; do
  if test -f "$f"; then sha256sum "$f"; fi
done"""
    second = """set -euo pipefail
sha256sum /usr/local/bin/rp /usr/local/bin/xray /usr/local/bin/hysteria \
  /usr/local/lib/rp/watch.sh /usr/local/lib/rp/transaction.py /etc/rp/rp2.conf /etc/rp/nat.nft
for f in /etc/rp/xray-*.json /etc/rp/hy2*.yaml /etc/rp/rp-wg.conf; do
  if test -f "$f"; then sha256sum "$f"; fi
done"""
    teleport = """
if binary=$(command -v teleport); then sha256sum "$binary"; fi
for f in /etc/teleport.yaml /etc/teleport/rp-acl.nft; do
  if test -f "$f"; then sha256sum "$f"; fi
done"""
    values = []
    for host, cmd in ((lab1, first), (lab2, second)):
        rc, value = remote(host, cmd + teleport)
        if rc or not value.strip():
            return None
        values.append(value)
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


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
    p.add_argument("--hours", type=int, choices=(6, 72), default=6)
    p.add_argument("--six-hour-evidence", type=Path)
    p.add_argument("--resume", action="store_true", help="Resume an unfinished journal for the same installation")
    a = p.parse_args()
    if a.hours == 72 and a.six_hour_evidence is None:
        p.error("--hours 72 requires --six-hour-evidence")
    lab2 = (a.lab1, ("rp", "ssh"))
    root = Path(__file__).resolve().parents[1]
    def git_head():
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if git_head() != a.commit or subprocess.check_output(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"], text=True).strip():
        raise SystemExit("Selected commit and current checkout differ")
    os.umask(0o077)
    output = Path(a.output)
    output.mkdir(mode=0o700, parents=True, exist_ok=a.resume)
    with (output / "runner.lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another instance is writing this journal") from None
        return run(a, output, lab2, git_head)


def run(a, output, lab2, git_head):
    baseline = source_identity(a.lab1, lab2)
    if baseline is None:
        raise SystemExit("Could not verify both installed roles")
    if a.hours == 72:
        earlier = receipt(a.six_hour_evidence / "finished.jsonl")
        if (earlier.get("hours"), earlier.get("result"), earlier.get("commit"), earlier.get("identity")) != (
                6, "PASS", a.commit, baseline):
            raise SystemExit("Six-hour evidence does not establish a pass for this installation")
    start_file = output / "starting.jsonl"
    finish_file = output / "finished.jsonl"
    if finish_file.exists():
        raise SystemExit("This run has already finished")
    if a.resume:
        start = receipt(start_file)
        if (start["commit"], start["identity"], start["hours"]) != (a.commit, baseline, a.hours):
            raise SystemExit("Installation, commit or duration differs from the original run")
    else:
        start = {"utc": clock_utc(), "commit": a.commit, "identity": baseline,
                 "hours": a.hours, "started_unix": time.time()}
        record(start_file, start)
    age = time.time() - start["started_unix"]
    if age < 0:
        raise SystemExit("Controller clock is earlier than the original start")
    started = time.monotonic() - age
    end = started + a.hours * 3600
    completed_hours = journal(output / "hours.jsonl", "hour")
    completed_probes = journal(output / "probes.jsonl", "probe")
    probe_count = len(completed_probes)
    next_probe = started + probe_count * 30
    next_hour = len(completed_hours)
    results = [row["result"] for row in completed_hours]
    first = completed_hours[0] if completed_hours else None
    initial_resources = (first["vps1"], first["vps2"]) if first else None
    consumed = completed_hours[-1]["through_probe"] if completed_hours else 0
    probes = [row["rc"] for row in completed_probes[consumed:]]
    capture = None
    with ThreadPoolExecutor(max_workers=3) as pool:
        while time.monotonic() < end or next_hour <= a.hours or capture:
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
                       "probes": len(probes), "lost_probes": sum(rc != 0 for rc in probes), "through_probe": probe_count,
                       "code_matches": identity_ok, "services_unchanged": stable}
                row["result"] = "PASS" if (info and all(v == "PASS" for v in info["tests"].values())
                                           and identity_ok and stable and all(rc == 0 for rc in probes)) else "FAIL"
                record(output / "hours.jsonl", row)
                results.append(row["result"])
                probes.clear()
                capture = None
            if next_hour <= a.hours and now >= started + next_hour * 3600 and capture is None:
                hour = next_hour
                next_hour += 1
                if now - (started + hour * 3600) > 180:
                    row = {"hour": hour, "utc": clock_utc(), "result": "FAIL", "reason": "missed sample",
                           "through_probe": probe_count, "vps1": None, "vps2": None}
                    record(output / "hours.jsonl", row)
                    results.append("FAIL")
                else:
                    capture = (hour, clock_utc(), [
                        pool.submit(transcript, lab2),
                        pool.submit(resources, a.lab1, "rp-xray rp-hy2 rp-hy2o rp-net teleport "
                                    "rp-hy2-client-auth rp-hy2-client rp-hy2o-client"),
                        pool.submit(resources, lab2, "rp-watch rp-xray@xhttp rp-xray@xhttp2 rp-hy2 rp-hy2o teleport"),
                    ])
            if now >= next_probe and next_probe < end:
                if now - next_probe >= 30:
                    rc = None
                else:
                    rc, _ = remote(a.client, "ip netns exec rp-lab-client curl -4 -fsS --noproxy '*' --max-time 8 "
                                    "https://1.1.1.1/cdn-cgi/trace -o /dev/null", timeout=15)
                record(output / "probes.jsonl", {"probe": probe_count, "utc": clock_utc(), "rc": rc})
                probes.append(rc)
                probe_count += 1
                next_probe += 30
            else:
                time.sleep(1)
    result = "PASS" if (probe_count == a.hours * 120 and len(results) == a.hours + 1 and
                        all(rc == 0 for rc in probes) and all(row == "PASS" for row in results)) else "FAIL"
    record(output / "finished.jsonl", {"utc": clock_utc(), "result": result,
                                       "commit": a.commit, "identity": baseline, "hours": a.hours,
                                       "seconds": round(time.monotonic() - started)})
    return result != "PASS"


if __name__ == "__main__":
    raise SystemExit(main())
