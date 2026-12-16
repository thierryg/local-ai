# Host firewall (`local-ai firewall`)

local-ai adds its own firewall rules to the firewall manager the host already uses, so that
only the TLS front ports are reachable from the network, and only from the networks you list.
Everything else (runtimes, API front internals, web application, monitoring) is dropped from
non-loopback sources. This is defense in depth: those services already bind `127.0.0.1`
(decision D-02, `docs/research/ai-security.md` §7.4). Facts below were verified on 2026-12-15
(sources: nft(8), iptables-extensions(8), firewalld.richlanguage(5), ufw(8), RFC 4890,
`docs/research/distributions.md` §2).

```bash
local-ai firewall detect                         # which manager is active (read-only)
local-ai firewall plan -s 10.0.0.0/8             # policy table + exact commands (read-only)
sudo local-ai firewall apply -s 10.0.0.0/8       # applies, schedules the automatic rollback
# from a NEW SSH connection, within 300 s:
sudo local-ai firewall confirm 20261215T101500Z-1a2b3c
local-ai firewall status                         # objects, pending/recent operations
sudo local-ai firewall rollback [OP_ID]          # restore the state saved before OP_ID
sudo local-ai firewall remove                    # remove every local-ai object, nothing else
local-ai firewall verify                         # read-only post-checks (exit 0/8/14)
```

All commands honor `--json` and `--dry-run`. `apply`, `confirm`, `rollback` and `remove` need
root; `detect`, `plan`, `status` and `verify` do not (without root the kernel ruleset cannot be
read, so detection is marked *uncertain* and rule checks are skipped).

## 1. One manager, never two

`detect` probes, read-only:

| Manager | Active when |
|---|---|
| firewalld | `systemctl is-active firewalld` or `firewall-cmd --state` = running |
| ufw | `ufw status` = active (root), else `ENABLED=yes` in `/etc/ufw/ufw.conf`. `ufw.service` being "active" proves nothing: it is a oneshot unit that stays active when ufw is disabled |
| nftables | a native table that belongs to nobody we know (not firewalld, not the iptables-nft compatibility tables, not Docker/Podman/libvirt/LXD, not ours), or `nftables.service` active |
| iptables | rules outside the chains of ufw, firewalld, Docker, Podman, libvirt, fail2ban and ours (`iptables-legacy-save`, `iptables-save`), or `iptables`/`netfilter-persistent` service active |

- **One active manager**: local-ai uses it, and only it.
- **Several active managers**: local-ai refuses (exit 13) and names them with the evidence.
  Two managers on the same hook fight over the same packets. local-ai never disables, stops
  or flushes a manager: you choose which one stays.
- **`firewall.backend`** may name the manager explicitly. It must match the active one
  (exit 13 otherwise).
- **No active manager**: nothing is enabled silently. `plan` shows what the distribution's
  default would do. `apply --enable-manager` enables it with a **default-deny inbound**
  policy, after a critical confirmation:

| Distribution | Default when none is active | Support |
|---|---|---|
| RHEL 8/9/10, Rocky, AlmaLinux, Oracle Linux, Fedora | firewalld | supported (shipped enabled) |
| openSUSE Leap 16, SLES 15/16 | firewalld | supported (shipped enabled) |
| Ubuntu, Linux Mint | ufw (installed, inactive by default); native nftables if ufw is absent | supported |
| Debian, Arch | native nftables table (no manager enabled by default) | supported |
| Alpine | native nftables table | best effort: no OpenRC boot persistence; the rollback watchdog needs util-linux `setsid` (`apk add util-linux-misc`); awall is not driven |
| Gentoo | native nftables table | best effort: boot persistence only with systemd |
| NixOS | nothing is changed | advice only: `plan` prints a `networking.firewall` snippet to paste into `configuration.nix`, because `/etc` is regenerated at every rebuild |

## 2. Policy

The policy is computed from the configuration. No port is written twice in the code:
`runtimes.*.port`, `api_front.internal_port`, `web.internal_port` / `public_port` /
`http_port` (`web.yaml`), `server.api_port`, `monitoring.agent_port`, and the component ports
of `config/monitoring-versions.toml`. `plan` prints it as a table you can review before
`apply`.

| Inbound | Rule |
|---|---|
| SSH | Always allowed (`keep_ssh: true`). Ports come from `sshd -T`, else `Port`/`ListenAddress` in `sshd_config` + `Include` drop-ins, plus a socket-activated `ssh.socket` `ListenStream=`, plus the port of the current session. Fallback: 22. The **source addresses of current SSH sessions** (`SSH_CONNECTION` of the caller or its parent shell, and peers of established connections to the SSH ports) are explicitly allowed **before** any rate limit or source restriction. |
| Web console `web.public_port` (9443) | Allowed only from `firewall.allowed_sources` when the console is installed (`expose_web: auto`). Dropped from every other source. |
| API front `server.api_port` (8443) | Same, when `server.allow_lan` is true (`expose_api: auto`). |
| Web chat `chat.public_port` (443) | Same as the console, when the chat is enabled and the console is installed (`expose_chat: auto`). The chat's loopback ports are never opened. |
| `web.http_port` (80) | Open to **any** source only when `web.tls_mode: letsencrypt` (ACME HTTP-01). See §2.1. Otherwise dropped (Caddy only redirects there). |
| ICMP / ICMPv6 | ICMPv6 neighbor/router discovery, MLD, packet-too-big, time-exceeded and parameter-problem are never dropped: IPv6 does not work without them (RFC 4890 §4.4.1). Echo follows `allow_ping`. |
| Everything local-ai owns | Dropped from non-loopback sources: enabled runtimes (9931, 8000, 11434), API front internal 8081, web application 8090, Prometheus 9090, Alertmanager 9093, node_exporter 9100, smartctl_exporter 9633, DCGM 9400 / AMD 5000 (when installed), Loki 3100, Alloy 12345, Grafana 3000, agent 9464, chat service 8091 (`chat.internal_port`), third-party chat front end 8092 (`chat.frontend_port`) and LibreChat's MongoDB 8093 (when installed), plus `extra_blocked_ports` (default 50052, the default port of llama.cpp `rpc-server`, which has no authentication). |

**Fail-closed exposure.** `allowed_sources` is empty by default, so nothing is exposed. A
component that should be exposed without sources stays filtered, and `plan` says why. Use an
SSH tunnel (`ssh -L 9443:127.0.0.1:9443 host`) or list the client networks. `0.0.0.0/0` and
`::/0` are accepted, with a warning.

**Only owned ports are dropped.** A component that is not installed (vLLM disabled, no AMD GPU)
may leave its default port to another service of the host (8000, 5000 and 3000 are common),
so local-ai does not touch that port.

### 2.1 Why port 80 stays open in Let's Encrypt mode (no issuance windows)

Opening port 80 only during issuance and renewal looks attractive, but it does not work
reliably:

- Caddy schedules renewals itself, at about two thirds of the certificate lifetime, and retries
  with backoff. Nothing outside Caddy can tell when that happens (no hook without a plugin).
- Let's Encrypt validates from several undisclosed vantage points (multi-perspective
  validation). The port therefore cannot be restricted by source.
- Certificate lifetimes are getting shorter (45-day certificates are planned, and 6-day
  certificates are available). Windows would come so often that they buy almost nothing.

On port 80, Caddy answers only the ACME challenge and an HTTPS redirect. If you do not want
port 80 open, use `tls_mode: internal` or `provided`, or set `acme_http: false` and use the
DNS-01 challenge yourself.

### 2.2 Settings (`firewall:` in config.yaml, or `/etc/local-ai/firewall.yaml`)

```yaml
firewall:
  enabled: true
  backend: auto              # auto | nftables | firewalld | ufw | iptables (must match the active one)
  allowed_sources: [10.20.0.0/16, "2001:db8:20::/48"]   # empty = nothing exposed
  expose_web: auto           # auto (console installed) | yes | no
  expose_api: auto           # auto (server.allow_lan) | yes | no
  expose_chat: auto          # auto (chat enabled + console) | yes | no
  acme_http: true
  keep_ssh: true             # false = critical confirmation
  ssh_ports: []              # empty = detected
  ssh_sources: []            # restrict SSH (current sessions always kept)
  ssh_rate_limit: true
  rate_limit_exposed: false
  rate_per_minute: 30        # new connections per source
  allow_ping: true
  log_drops: true
  log_rate_per_minute: 10    # prefix "local-ai-drop"
  egress: off                # off | restricted (advanced, see §6)
  egress_destinations: []
  extra_blocked_ports: [50052]
  confirm_timeout: 300       # 30..3600 s
```

`--source CIDR` on `plan`/`apply` (and `--firewall-sources` on `install`) override
`allowed_sources` for one run.

## 3. Backends: what local-ai owns

| Backend | Objects | Notes |
|---|---|---|
| nftables | table `inet local_ai` (IPv4 + IPv6), file `/etc/local-ai/firewall/local-ai.nft`, unit `local-ai-firewall.service` | File = `table` + `delete table` + definition: `nft -f` replaces the table atomically. Validated with `nft -c -f` first. |
| iptables | chains `LOCAL-AI` (+ `LOCAL-AI-OUT`) in IPv4 **and** IPv6, jumped from `INPUT` position 1; files `local-ai.v4` / `local-ai.v6`; same unit | `iptables-restore --noflush` (only our chain is declared and flushed), `--test` first. The jump is checked with `-C` so it exists once. |
| firewalld | `/etc/firewalld/services/local-ai-{ssh,web,api,acme,internal}.xml`; rich rules referencing them in the default and active zones | `--permanent` then `--reload`. When firewalld was stopped (`--enable-manager`), configured with `firewall-offline-cmd` **before** it starts. |
| ufw | rules with comment `local-ai …` | Restrictions are **prepended** (an operator's broad `allow` cannot bypass them). Plain allows (SSH, ACME) are **appended** (an operator's `deny from <attacker>` keeps precedence). Each rule is checked with `ufw --dry-run`. |

`remove` deletes only these objects. `uninstall` does the same (component `firewall`).

### 3.1 nftables semantics: why an accept in `inet local_ai` cannot open a port

Every base chain registered on the `input` hook sees the packet, in ascending priority order.
A `drop` in **any** table is final. An `accept` only ends the current base chain, and the packet
then goes through the base chains of the other tables. Our chain uses priority
`filter - 10`: it runs before firewalld (`filter + 10`) and iptables-nft/ufw (`filter`), so
its logging sees the packet first. Its drops always win. Its accepts open nothing that
another table drops. The consequences:

- **Restricting always works**: internal ports, non-allowed sources and rate limits are drops.
- **Opening an exposed port with nftables** works only when no other table drops it. When
  another table has an `input` chain with `policy drop`, `plan` and `verify` name the chain.
  Add the accept for the exposed ports there yourself. local-ai never edits other tables.
- With `--enable-manager` (no other manager), the chain's policy is `drop`: `inet local_ai`
  is then the host firewall (`ct state invalid drop`, RFC 4890 ICMPv6, SSH, exposed ports,
  rate-limited log, drop).

The iptables backend is different. In iptables, `ACCEPT` in a chain jumped from `INPUT` is
final for the filter table. So when another ruleset owns the host, loopback, established
traffic and SSH `RETURN` to the operator's rules (fail2ban keeps working), and only the
exposed ports `ACCEPT` their allowed sources.

### 3.2 Rate limiting and logging per backend

| | nftables | iptables | firewalld | ufw |
|---|---|---|---|---|
| SSH per-source limit | dynamic set `ssh_meter4/6` (`limit rate over N/minute`) | `hashlimit --hashlimit-mode srcip` | not implemented (rich-rule limits are global, not per source): use fail2ban's firewalld action | `ufw limit` (6 connections / 30 s, fixed by ufw) |
| Exposed ports (`rate_limit_exposed`) | same meters | same | `accept limit value="N/m"` (global) | `limit` |
| Drop log | `log prefix "local-ai-drop "`, `limit rate N/minute` | `LOG --log-prefix "local-ai-drop "` + `limit` | `log prefix="local-ai-drop " limit value="N/m"` | ufw's own prefixes (`[UFW BLOCK]`); not configurable |

## 4. Never lock out the administrator

1. **Validation**: the generated rules go through the manager's own parser first (`nft -c`,
   `iptables-restore --test`, `ufw --dry-run`, XML parsing). As non-root, `plan` validates
   nftables and iptables rules in a private user + network namespace (`unshare -rn`), so the
   host is not touched.
2. **One operation at a time**: `apply` refuses while another operation waits for
   confirmation.
3. **Snapshot**: `/var/backups/local-ai/<op-id>/firewall/` receives `nft list ruleset`,
   `iptables-save`/`ip6tables-save`, `ufw status verbose|numbered` plus copies of
   `/etc/ufw/user*.rules`, `ufw.conf` and `/etc/default/ufw`, the firewalld zone and
   `local-ai-*` service files, and `policy.json`.
4. **Timed automatic rollback, scheduled before any change**:
   `systemd-run --unit=local-ai-firewall-rollback-<op-id> --on-active=<N>s` creates a
   transient timer that survives the end of the SSH session and runs
   `local-ai firewall rollback <op-id> --auto`. Without systemd (Alpine, Gentoo OpenRC), a
   detached `setsid --fork local-ai firewall watchdog <op-id> <N>` is used (util-linux ≥ 2.31;
   busybox `setsid` has no `--fork`). `at` is not used: it has minute granularity and `atd`
   is rarely enabled. If neither is available, **nothing is changed**.
5. **Apply in a transaction**: an error, or a failed post-check, restores the snapshot
   immediately.
6. **Confirm from a NEW connection**: `local-ai firewall confirm <op-id>` refuses to run from
   the SSH connection that applied the rules (same `SSH_CONNECTION`), because only a new
   connection proves that new connections still work. `--force` skips this check. Confirming
   cancels the timer, then enables boot persistence (`local-ai-firewall.service`, for
   nftables/iptables). Before confirmation, a reboot also returns to the previous rules for
   nftables/iptables. firewalld and ufw persist their own rules: their rollback restores
   their files.
7. **Rollback** restores only what local-ai owns: the previous `inet local_ai` table, or no
   table; the previous `LOCAL-AI` chains, or none; the firewalld and ufw files from the
   snapshot, followed by a reload. A manager that the operation enabled is disabled again.
   Rules that other tools changed in the meantime are not reverted. The full dumps stay in
   the snapshot directory for manual recovery.

The installer applies the firewall **at the end of stage 3**, in its own operation (journal
`firewall`), with a timeout of `confirm_timeout` + `--health-timeout`. The confirm command is
printed right away and again in the installation summary. A failed installation verification
does not undo the firewall operation: without confirmation, its timer does. `--no-firewall`
skips the step. `--firewall-sources` lists the client networks.

### 4.1 SSH brute-force protection (fail2ban)

The per-source SSH rate limit (`ssh_rate_limit`) slows guessing down; it does not stop a
patient attacker. The installer therefore also configures **fail2ban** (`firewall.ssh_guard`,
on by default; `--no-ssh-guard` skips it, Ansible `localai_ssh_guard: false`):

| Item | Value |
|---|---|
| Packages | Debian/Ubuntu `fail2ban` + `python3-systemd`; Fedora/RHEL `fail2ban-server` + `fail2ban-systemd` (EPEL on RHEL clones); SUSE/Arch `fail2ban` |
| File written | `/etc/fail2ban/jail.d/local-ai.conf` only (journaled, backed up, removed on rollback); `jail.conf` and other `jail.d` files are never touched |
| Jail | `sshd`, `mode = aggressive`, `backend = systemd`, journal match `ssh.service`/`sshd.service`, `sshd`/`sshd-session` (OpenSSH ≥ 9.8) |
| Bans | `maxretry` 5 failures in `findtime` 10m → ban `bantime` 1h, doubled at each new ban of the same address (`bantime.increment`) up to `ban_time_max` 1w |
| Ban action | follows the firewall manager: ufw → `ufw`, firewalld → `firewallcmd-rich-rules`, nftables → `nftables-multiport`, iptables → `iptables-multiport` |
| Never banned | loopback, the source addresses of the SSH sessions open while the installer runs, `firewall.ssh_sources`, `firewall.ssh_guard.ignore_sources` |
| Checks | `fail2ban-client -t` before the restart (a rejected configuration rolls the installation back); `fail2ban-client status sshd` at verify (warning) |

The whole client LAN is deliberately **not** in the ignore list: an attacker on the LAN would
then never be banned. Add a bastion or an administration workstation to
`firewall.ssh_guard.ignore_sources` if needed.

```bash
sudo fail2ban-client status sshd                 # failures, current bans
sudo fail2ban-client set sshd unbanip 172.16.0.2 # lift a ban
sudo local-ai config set firewall.ssh_guard.max_retry 3   # then: sudo local-ai install ...
```

## 5. Containers: Docker/Podman-published ports bypass these rules

A container port published as `-p 8080:80` is DNAT-ed in `nat PREROUTING`, then traverses
`FORWARD`, not `INPUT`. Host firewall rules on `INPUT` (ours, ufw's, firewalld's zones) do not
see it. Docker's documented place for such filters is the `DOCKER-USER` chain. That chain
belongs to Docker, and local-ai does not touch it.

local-ai publishes its containers on loopback only:
`--publish=127.0.0.1:<port>:8000` (vLLM, `runtimes/vllm.py`), `-p 127.0.0.1:9400:9400` (DCGM
exporter) and `-p 127.0.0.1:5000:5000` (AMD exporter) in the units under `systemd/`, and the chat front ends
(Open WebUI, LibreChat and its MongoDB) on `127.0.0.1:chat.frontend_port` (+1). This was
verified on 2026-12-15, and no unit publishes on `0.0.0.0`. `plan` and `verify` list every
running container that is published on all addresses (`docker|podman ps`), with this warning.

## 6. Egress restriction (advanced, risky; off by default)

`egress: restricted` (nftables and iptables only) drops outbound traffic except loopback,
established flows, DNS (53), DHCP (67/547), NTP (123), ICMP and HTTP(S) (80/443), optionally
only to `egress_destinations`. Hostnames cannot be enforced at layer 3: the destinations of
dependencies.md §4 (package mirrors, `github.com`, `huggingface.co` and its CDN,
`registry.ollama.ai`, `acme-v02.api.letsencrypt.org`, CVE feeds) sit behind CDNs whose
addresses change. To allow exactly those hosts, put an HTTPS egress proxy in
`egress_destinations` and let it filter by name. Side effects: Alertmanager e-mail (25/587),
NTS (4460) and any tool you add are dropped (logged as `local-ai-egress-drop`). It is not
applied with ufw (`ufw default deny outgoing` changes the whole host) nor with firewalld
(policies are out of scope).

## 7. Verification

`verify` (also the `firewall` section of `local-ai doctor`) is read-only. It checks that the
backend objects are present and complete (as root), that SSH is allowed, and that no owned
port listens on a non-loopback address (`ss -Htln`). Such a port would then be protected only
by the firewall. It also lists containers published on all addresses and operations still
waiting for confirmation. It sends no packet: traffic from the host to its own addresses goes
through `lo`, which the rules accept, so a local probe proves nothing. To test from outside,
from a machine in, then outside, `allowed_sources`:

```bash
nc -vz -w3 <server> 9443     # open from an allowed source, timeout elsewhere
nc -vz -w3 <server> 9931     # always times out (dropped)
journalctl -k -g local-ai-drop --since -10min
```
