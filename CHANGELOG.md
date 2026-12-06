# Changelog

## 1.2.9-rc.3 (candidate, NOT_READY)

- Confirm the exit on the same HTTPS endpoint through SOCKS and from VPS-2.
  Let a second reflector corroborate the saved fingerprint if the primary
  reflector is unavailable or both its paths agree on a different IP. A
  demonstrated path mismatch fails verification before any fallback.
- Enforce the loopback SOCKS peer and protected route during egress checks,
  including when both laboratory servers share one public IPv4.

## 1.2.9-rc.2 (candidate, NOT_READY)

- Report a rejected Hysteria2 Port Hopping range without an internal traceback.
- Record the verified HTTP/3 results on all four transports in the field checklist.
- Install the pinned Teleport package only from the verified fLex0id DNF
  repository, shared by the optional cluster and agent.
- Add opt-in UDP port hopping to the Hysteria2 and Salamander client listeners
  on VPS-1. Keep the existing listener ports and client credentials.

## 1.2.9-rc.1 (candidate, NOT_READY)

- Add optional Hysteria2 client ingress on VPS-1, with separate listeners,
  certificate-pinned profiles, QR export, per-client revocation, the existing
  split routes and DNS policy, and private-address filtering at both ends.
- Keep Hysteria2 client DNS inside Xray by using its sole SOCKS outbound
  without the catch-all ACL that enables system name resolution.
- Allow removal of a client when its disabled listener has no live sessions.
- Generate the client Hysteria2 service credentials before validating the
  Russian routing lists on a clean installation.
- Confirm foreign egress against one TLS endpoint when DNS selects different
  backends for the two checks, preserving the saved egress fingerprint.
- Keep diagnostic SOCKS requests on the tunnel even when the administrator's
  shell has proxy overrides or a personal curl configuration.
- Report an unavailable reverse SSH path without an internal Bash warning.
- Read push test results through the retrying SSH path before applying the
  same strict confirmation checks.
- Keep Xray's reverse SSH and health checks compatible with both freedom rule
  formats. Keep the existing core pins and block newer versions from the
  operator upgrade path until their two-server acceptance is complete.
- Add a passive inter-server capture and comparison tool with exclusive
  private output, transport port selection and SNI hidden by default.
- Permit verified certificate rotation when an installed Teleport proxy is
  already stopped because its certificate expired.
- Provide Teleport menus on both roles, allowlist management on VPS-1, and
  explicit agent enrollment, disable, reconnect and managed removal on VPS-2.
- Remove a managed Teleport cluster only after checking ownership, retaining
  its identity, configuration and certificates in a private recovery directory.
- Keep an explicitly registered agent address in the Teleport source allowlist
  when the operator changes the web login addresses.
- Document the one-hour lifetime and possible reuse of Teleport enrollment tokens.
- Remove the exact unowned stock Teleport service unit left behind by the
  signed RPM when removing an rp-managed cluster or agent.
- Add an experimental opt-in quiet route mode for an already confirmed
  primary transport. Keep full polling in manual and failback scenarios.
- Add idle-aware priority return using a counter of inner client IP packets and
  the existing management connection. Keep manual selection and existing
  failback settings. An idle retry window starts only when a higher-priority
  candidate has cleared its existing quarantine.
- Add Teleport certificate status, expiry checks and tested certificate
  replacement with rollback. Add optional TCP/4443 source restrictions,
  require local MFA and protect agents from accidental package upgrades.
- Remove only recorded rp-owned firewall interface bindings and the marked
  prohibit route on uninstall. Keep the binaries and logs with cleanup
  instructions.
- Disable Xray traffic logs, use rp-scoped journal retention for transport
  services, and add backup, checksum and field verification instructions.

## 1.2.9-lab.30 (laboratory, NOT_READY)

- Share the existing VPS-2 mutation lock during Teleport agent installation
  and refuse installation while an rp push is pending.

## 1.2.9-lab.29 (laboratory, NOT_READY)

- Add an opt-in, package-managed Teleport installer. The node on VPS-2
  connects directly to the TLS proxy on TCP/4443 on VPS-1 under the
  owner's explicit P0.1 exception. Teleport uses its own firewall policy
  and service, and has no dependency on the rp transport at runtime.

## 1.2.9-lab.28 (laboratory, NOT_READY)

- Archive historical reports and the old `rp_gpt.sh`. Keep one current
  status and preserve prior failures and raw evidence in the report archive.

- Keep the repository entry point as source and publish the generated bootstrap,
  archive and standalone fallback as release artifacts. CI checks the SHA-256
  embedded in the generated and published bootstrap against the archive bytes.

- Exclude Microsoft from automatic Reality target selection after the
  laboratory packet-up failure at T2. Keep explicit choices and Hysteria2.

- Provide an owner-triggered `rp sni stream-up` for up to three candidates,
  with the existing VPS-1 migration and VPS-2 push rollback protections.
  Report a stream-up T2 failure without changing manual fail-closed policy.

- Show a short owner report from `rp diag`, using fixed labels that omit IPs,
  keys, and passwords. Preserve the private probes and their exit status.

## 1.2.9-lab.18 (unreleased, NOT_READY)

- Self-update invokes the validated candidate's transactional migrate command
  while retaining the parent lock. Snapshot schema and recovery code now come
  from the candidate, allowing later versions to add managed paths safely.
- Reject candidates without transactional migration before installing them;
  cover that refusal and candidate selection with real-process lock tests.

## 1.2.9-lab.17 (unreleased, NOT_READY)

- Match owned policy-routing rules by exact selectors and priorities, preserving
  adjacent source addresses, table numbers and unrelated priorities on rollback.
- Do not interrupt an active rollback merely because the candidate deadline
  expired; the timer still recovers a dead owner.
- Exercise actual VPS-1 reboot during migration and immutable-URL self-update,
  including configuration/client preservation and idempotent update.

## 1.2.9-lab.16 (unreleased, NOT_READY)

- Wrap VPS-1 migration and self-update in a private, verified snapshot of managed
  files, units and network state. Restore it on failure instead of restoring only
  the executable; retain nonterminal status when restoration fails.
- Add durable recovery supervision for interrupted migration and explicit
  `rp migrate-recover`; retain the operation lock and gate candidate startup.
- Flush managed data before committing the transaction. Keep a private diagnostic
  archive and remove recovery units during uninstall.
- Add local and real-Linux rollback fixtures; final acceptance remains open.

## 1.2.9-lab.15 (unreleased, NOT_READY)

- Reject failed VPS-1 unit/helper writes, permissions, sysctl application and
  daemon reload instead of continuing installation/migration.
- Require a private configuration backup, working network service, local service
  readiness and the route-sync timer before reporting successful migration.
- Remove the misleading claim of complete migration rollback after apply failure.
  Full migration-state rollback remains pending.

## 1.2.9-lab.14 (unreleased, NOT_READY)

- Preserve the previous configuration and return an error on copy/read/write,
  staging, permissions or rename failure. Distinguish empty grep output from
  actual I/O errors; keep every intermediate file in a private directory.
- Reproduce actual ENOSPC in a bounded Rocky tmpfs: the baseline corrupted its
  config with rc=0; the candidate preserves it with rc=1.

## 1.2.9-lab.13 (unreleased, NOT_READY)

- Hold the operation lock across self-update, child migration and executable
  rollback. Validate the inherited lock descriptor instead of releasing it
  between commands. Four real-process regression cases pass locally and on Rocky.
- Full configuration/service rollback remains pending; this change closes the
  concurrent-operation window only.

## 1.2.9-lab.11 (unreleased, NOT_READY)

- Omit inner-WG credentials from VPS-2 bundles when neither Hysteria variant is
  selected. Stop and verify any old inner-WG interface before removing its
  generated/installed configs. Remove the unsupported legacy TCP config.
- Add all-subset bundle checks and real 4-to-2-to-4 deployment/client/identity
  regression tooling. Retain complete T1–T3 checks for every configured transport.

## 1.2.9-lab.10 (unreleased, NOT_READY)

- Abort VPS-2 installation when binary/data writes, publication, configuration
  permissions, WG installation, sysctl, service reload or management-key updates
  fail. Safe updates enter rollback instead of reaching READY using old files.
- Include owned binary staging paths in durable rollback, so interrupted
  publication does not leave newly created `.new` binaries behind.

## 1.2.9-lab.9 (unreleased, NOT_READY)

- VPS-2 egress diagnostics inspect the active runtime `rp-tunnel-egress` policy,
  its ACCEPT target and both zone directions. The unrelated intra-zone switch
  no longer falsely reports a broken inter-zone route. Runtime-query failures
  are unknown; no firewalld is explicitly not applicable. Firewall rules are
  unchanged and each report field occupies one line.

## 1.2.9-lab.8 (unreleased, NOT_READY)

- `rp diag` returns a nonzero status for failed or unconfirmed checks and checks
  every configured DoH endpoint. A partial failed HTTPS transfer cannot count
  as success just because its recorded HTTP status is 204.
- `rp diag --fix` repeats diagnostics after repair; a successful repair command
  alone no longer implies a healthy system. Reject unsupported arguments.

## 1.2.9-lab.7 (unreleased, NOT_READY)

- On VPS-2, query installed RPM dependencies before requesting only missing
  packages from DNF. Code updates no longer refresh repositories or upgrade
  already installed base packages unnecessarily. Missing dependencies remain
  fatal; verify installed packages and required commands before proceeding.
- Keep DNF diagnostics in a private package log instead of discarding them.

## 1.2.9-lab.6 (unreleased, NOT_READY)

- Route kernel-generated replies from the inner WG address through its exit
  table even after the application socket loses its mark. Keep the prohibit
  route and add an output firewall guard against direct underlay escape.
- Add a deterministic, lab-only closed-socket TCP reset leak probe and paired
  direct/proxied strict DoH diagnostics with packet capture.

## 1.2.9-lab.5 (unreleased, NOT_READY)

- Validate DoH HTTP status/content type, transfer completion, DNS question,
  response flags, record boundaries and an actual A answer. Reject HTML,
  truncated/error responses and partial transfers instead of accepting byte count.
- Store private structured probe diagnostics, including curl's failure reason.
  `rp dns test` now returns failure for any failed resolver, an empty resolver list
  or an error generating the list, while still checking all configured servers.

## 1.2.9-lab.4 (unreleased, NOT_READY)

- Preserve the requested resolver address in intercepted DNS replies when a
  client reuses its UDP source port. Redirect WG DNS through conntrack to a
  dedicated Xray inbound, retaining the existing split-DNS policy and kill switch.
  Restrict the new listener to WG/loopback ingress. General UDP forwarding and
  the pinned Xray version are unchanged.
- Add repeated same-source-port DNS checks to each transport regression.

## 1.2.9-lab.3 (unreleased, NOT_READY)

- Serialize mutating menu actions, installation, save and bundle creation with
  the same operation lock as CLI commands.
- Raise the inner WireGuard factory MTU from 1080 to 1280 on migration/reinstall
  and new installation. QUIC's minimum 1200-byte UDP payload cannot cross an
  IPv4 tunnel with MTU 1080 when DF is set. Preserve other operator values and
  reject invalid or QUIC-incompatible MTUs when rendering either endpoint.
- Updating the MTU requires `rp migrate` on VPS-1 and `rp push` to VPS-2.
- Add actual isolated ENOSPC and before/after MTU tests, plus full per-transport
  restart, repeated T3, DNS and application capture regression tooling.

## 1.2.9-lab.2 (unreleased, NOT_READY)

- Arm persistent recovery before stopping the watcher or creating its backup;
  recover interrupted PREPARING transactions without extracting partial archives.
- Recheck the confirmation deadline after the live probe. Make rollback cleanup
  retryable and restore supervision before publishing the terminal state.
- Try reserves before restarting a failed auto-mode primary, retaining three
  failure samples and full T2/T3 validation. Migrate the previous factory cadence
  to 10..15 seconds and reconcile routes every 3..4 seconds.
- Preserve configured networks, transport choices, ports, DNS, doors and pinned
  Hysteria certificates on reinstall; reject incomplete or mismatched identities.
- Remove explicit rp-owned unit files and only rp's WireGuard drop-in; preserve
  unrelated rp-prefixed services and operator drop-ins.
- Bind Hysteria to an assigned underlay IPv4, avoiding UDP/443 wildcard collisions
  with Xray's transparent UDP reply sockets. Detect NAT source addresses and allow
  an explicitly validated HY2_BIND_IP.
- Add real SIGKILL preparation recovery, full 30-minute timer, DNS and application
  traffic tests. Final acceptance and the operator-gated six-hour soak remain pending.

## 1.2.9-lab.1 (unreleased, NOT_READY)

- Reject empty, partial, duplicated and degraded transport results before confirming a push.
- Verify Xray routing overrides by reading the actual RoutingService JSON state.
- Preserve existing WireGuard clients and complete key groups on reinstall.
- Add a durable VPS-2 transaction helper with a private verified backup,
  serialized confirm/rollback, a persistent wall-clock timer and boot recovery.
  Restore only rp-managed SSH keys; retain unrelated authorized_keys entries.
- Add orchestration regression tests, static checks and laboratory evidence tooling.

Acceptance is incomplete. No 24/7 readiness or completed final soak is claimed.
