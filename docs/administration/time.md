# Date, time zone and time synchronization (NTP)

Accurate time is a dependency of almost everything local-ai runs: TLS certificates (validity
windows, ACME), two-factor codes (TOTP accepts ±30 s), session expiry, log correlation,
Prometheus, scheduled scans. local-ai therefore configures the time zone and an NTP client at
installation, reports their state everywhere (doctor, console, chat header, alerts) and lets an
administrator change the time zone and the NTP servers from the console.

Code: `src/local_ai_infra/timesync/` (detection, plan/apply, console bridge),
`cli/time.py`, `webadmin/time_view.py`.

## Settings (`time:` in `/etc/local-ai/config.yaml`)

```yaml
time:
  timezone: Europe/Paris      # IANA name; empty/absent = keep the host's time zone
  ntp:
    enabled: true             # false = do not touch the NTP configuration (still reported)
    servers: []               # host names or addresses; empty = distribution defaults (pool)
    client: auto              # auto | chrony | timesyncd
    max_offset_ms: 100        # warning threshold (doctor, console, alert rule)
  display: server             # server | browser: how the web UIs render timestamps
```

* `timezone` is checked against `zoneinfo.available_timezones()` (the system tz database).
  `local-ai time list-timezones --filter paris` lists valid names.
* `servers` accepts only RFC 1123 host names and IPv4/IPv6 addresses (no spaces, no IPv6
  zone index, at most 16): a value can never inject a directive into a configuration file.
* Environment override, as for every section: `LOCAL_AI__TIME__TIMEZONE=UTC`.

## What the installer does

`plan_time` / `apply_time` run inside the installer's Transaction (every step journaled and
undone on failure, `local-ai rollback <op-id>` later):

1. **Time zone**: `timedatectl set-timezone <zone>` (undo: the previous zone). Without
   `timedatectl` (containers without D-Bus), `/etc/localtime` is re-linked to
   `/usr/share/zoneinfo/<zone>` and `/etc/timezone` rewritten when it exists (Debian family).
2. **NTP client** (`time.ntp.client`):

   | Situation | `auto` does |
   |---|---|
   | A client is active (chrony, systemd-timesyncd, ntpd/ntpsec, OpenNTPD) | keeps it (operator's choice); servers applied only to chrony/timesyncd |
   | chrony installed, not active (EL, SUSE) | enables chrony |
   | systemd-timesyncd present (Debian, Ubuntu, Arch) | enables it with `timedatectl set-ntp true` |
   | no client at all | installs chrony with the distribution's package manager, enables it |

   An explicit `chrony` or `timesyncd` installs/enables that client. An active
   systemd-timesyncd is disabled when chrony replaces it; any other active client (ntpd,
   OpenNTPD, chrony) is a **conflict** (exit 13) unless `--force`: local-ai never removes the
   operator's choice silently. Package installation is not undone by a rollback.
3. **Servers** are written as a drop-in, never by rewriting the distribution's file:

   | Client | File |
   |---|---|
   | systemd-timesyncd | `/etc/systemd/timesyncd.conf.d/local-ai.conf` (`NTP=` then `NTP=<servers>`: replaces the defaults) |
   | chrony, Debian/Ubuntu | `/etc/chrony/conf.d/local-ai.conf` (`confdir` of the packaged chrony.conf) |
   | chrony, openSUSE | `/etc/chrony.d/local-ai.conf` (`include /etc/chrony.d/*.conf`) |
   | chrony, RHEL/Rocky/Alma/Fedora | `/etc/chrony.d/local-ai.conf` + one marked `include` line appended to `/etc/chrony.conf` (backed up, restored byte for byte on rollback) |

   With chrony our servers are **added** to the distribution's `pool` line (chrony selects
   the best sources). "Distribution defaults" writes a comment-only drop-in (an `include` of a
   missing file is an error for chrony, so the file is kept). The client is restarted after a
   change; on rollback it is restarted again on the restored files (that hook runs last).
4. **Verification**: up to 30 s of polling for synchronization. Not synchronized yet is a
   **warning**, not a failure (first poll, DNS, a firewall in the way).

Support: Tier 1/2 distributions with systemd. Tier 3 (Alpine, Gentoo, NixOS, Tumbleweed) and
hosts without systemd are **detect-only**: status and warnings work (chrony detected through
`chronyc`, time zone from `/etc/localtime`/`/etc/timezone`), changes are not applied.

## Status and warnings

`local-ai time status [--json]` (exit 14 when there are warnings), the doctor
(`verify_time`), the console page and the API report:

* time zone, abbreviation, UTC offset, DST; configured vs. actual zone;
* NTP client and unit, synchronized yes/no, offset, stratum, current source, last
  synchronization, sources (chrony `chronyc -n tracking`/`sources`, timesyncd
  `timedatectl timesync-status` + the mtime of `/var/lib/systemd/timesync/clock`, ntpd
  `ntpq -pn`);
* warnings: no active client, several active clients, not synchronized, offset above
  `max_offset_ms`, RTC kept in local time (`timedatectl set-local-rtc 0`), configured servers
  differing from the drop-in.

Prometheus (`monitoring/prometheus/rules/local-ai.rules.yml`, group `local-ai-time`, metrics of
node_exporter's default `timex` collector): `LocalAIClockNotSynchronized`
(`node_timex_sync_status` 0 and `node_timex_maxerror_seconds` ≥ 16 for 15 min) and
`LocalAIClockOffsetHigh` (`|node_timex_offset_seconds|` > 0.1 s for 15 min). With chrony the
kernel offset stays near 0 (chrony disciplines the clock itself): rely on
`local-ai time status` for chrony's offset.

## Admin console: Settings → Date & time

* **Server clock**: local time, time zone (UTC offset, DST), UTC, NTP client, synchronization,
  offset, source/stratum, last synchronization, RTC mode and warnings; refreshed every 5 s.
* **Time zone**: type in *Search* to filter the list (grouped by region), pick a zone, the
  preview shows its current local time; *Change the time zone* asks for a confirmation.
* **NTP servers**: one per line (or the distribution's defaults). Hidden when ntpd/OpenNTPD is
  the active client (not managed).
* Each change is a job of the **Jobs** page (log lines of the root service) and is audited
  (`job.time-apply` submitted/succeeded/failed; `time.change` rejected for invalid input).
  The new values are also written to `config.yaml` (`time.timezone`, `time.ntp.servers`) so
  that a later `local-ai install` keeps them (a `config.yaml` edited by hand is left alone,
  with a warning in the job log).
* The top bar of every page shows the server time, the zone abbreviation and an `NTP OK` /
  `NTP not synchronized` badge; the chat shows the time and zone only.
* JSON API (same authentication as the rest of `/admin/api`):
  `GET /admin/api/time` (status), `POST /admin/api/time`
  `{"timezone": "Europe/Paris", "servers": ["ntp1.example.org"], "default": false, "confirm": true}`
  → `{"job": "<id>"}` (CSRF header for a session, or an admin bearer token).

Timestamps of both web UIs are rendered in the **display time zone**: `time.timezone`, else
the host's zone, else UTC (`display: browser` lets the browser convert to the viewer's zone).

## CLI

```bash
local-ai time status [--json]
local-ai time list-timezones [--filter TEXT] [--all]
local-ai time plan [--json]                      # what 'apply' would change (read-only)
sudo local-ai time apply                         # apply the time: section (installer step)
sudo local-ai time set-timezone Europe/Paris
sudo local-ai time set-ntp --server ntp1.example.org --server 192.0.2.10
sudo local-ai time set-ntp --default
sudo local-ai time sync-now                      # chrony: chronyc makestep (confirmation)
```

Changes need root (exit 12 otherwise; `--dry-run` previews). `set-timezone`/`set-ntp` also
record the value in `config.yaml`.

## Security of the console bridge

The console runs as the unprivileged `local-ai` user and cannot change the clock. It:

1. validates the input (zone from the `zoneinfo` allow-list, server syntax), writes
   `/var/lib/local-ai/web/time-requests/request.json` (0600) and starts
   `local-ai-time-apply.service` through the polkit rule that already allows it to start
   `local-ai-*` units (no rule change);
2. the root oneshot (`local-ai --json time apply-request`) opens the request with
   `O_NOFOLLOW` (regular file, ≤ 4 KiB), deletes it, **re-validates every field** (unknown
   keys, request id, age ≤ 15 min, zone allow-list — `../` and absolute paths are refused —,
   server syntax, mutually exclusive options), applies it in a Transaction **without
   installing packages**, and writes its log and result to `/var/lib/local-ai-time/`
   (root-owned, read by the console).

Hardening of the unit: `NoNewPrivileges`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`,
`ProtectKernel*`, `ProtectClock` (the time zone is set by systemd-timedated over D-Bus),
syscall filter, `CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH
CAP_FOWNER`. One documented difference with the certificate units: `ProtectSystem=true`
(`/usr`, `/boot` read-only) instead of `strict`, because the job edits the NTP client files
under `/etc`. Check with `systemd-analyze security local-ai-time-apply.service`.

## Firewall

NTP needs outbound UDP 123. Only `firewall.egress: restricted` (nftables/iptables) filters
outbound traffic, and it already allows UDP 123 (with DNS and DHCP). chrony's NTS (TCP 4460) is
not configured by local-ai and would be blocked by `restricted`.

## Troubleshooting

| Symptom | Check |
|---|---|
| "not synchronized" right after install | normal for a minute; `local-ai time status` later |
| never synchronizes | `chronyc -n sources` / `timedatectl timesync-status`; DNS of the servers; outbound UDP 123 (corporate firewall); servers reachable from this network |
| conflict (exit 13) at install | another client is active: keep it (`time.ntp.client: auto`) or `--force` to switch |
| "servers not applied to ntpd" | local-ai does not edit `ntp.conf`; configure it, or switch to chrony |
| offset warning | `sudo local-ai time sync-now` (chrony steps the clock only at start by default: `makestep 1 3`) |
| RTC in local time | `sudo timedatectl set-local-rtc 0` (unless the machine dual-boots Windows) |
| console change failed | job log on the Jobs page; `journalctl -u local-ai-time-apply -e`; `/var/lib/local-ai-time/request-*.json` |
| undo a change | `local-ai rollback <op-id>` (op-id in the job result / CLI output): replays `timedatectl` and the drop-ins; the `chrony.conf` include line and the `/etc/localtime` fallback link are in-process steps, listed for manual action with their backup path |
