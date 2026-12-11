#!/usr/bin/env sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
# Install (or remove with --remove) a hardened systemd *user* timer that runs one explorer cycle,
# `ninshubur explore run`, every hour. --print shows both units and installs nothing. --check runs
# `ninshubur explore check` under the service's own limits and installs nothing; installing does that check first.
# Usage: deploy/linux/install-explorer.sh [--print | --check | --remove]   (run from the repo root with the venv created)
#
# The explorer is separate from the main daemon (deploy/linux/install.sh): its own service, its own limits, and it
# can write only its own folder ($NINSHUBUR_HOME/explorer). Two ways to stop it:
#   ninshubur explore stop --reason "..."      the STOP file; the unit won't even start while it exists
#   systemctl --user stop ninshubur-explorer.timer ninshubur-explorer.service
set -eu
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
HOME_DIR="${NINSHUBUR_HOME:-$HOME/.ninshubur}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${NINSHUBUR_PYTHON:-$ROOT/.venv/bin/python}"
LIMIT="${NINSHUBUR_EXPLORE_LIMIT:-10}"

service() {
  cat <<EOF
[Unit]
Description=Ninshubur explorer: one cycle (probe, fetch, parse in bwrap, trial ladder)
After=network-online.target
# The kill switch: no cycle starts while the STOP file exists.
ConditionPathExists=!$HOME_DIR/explorer/STOP

[Service]
Type=oneshot
WorkingDirectory=$ROOT
Environment=NINSHUBUR_HOME=$HOME_DIR
ExecStart=$PY -m ninshubur explore run --limit $LIMIT
TimeoutStartSec=30min
Nice=10
# Writes only its own folder; reads the code and the main config.
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$HOME_DIR/explorer
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ProtectKernelLogs=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
ProcSubset=pid
PrivateDevices=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
UMask=0077
# The parser sandbox (bwrap) needs user, mount, network and pid namespaces and netlink to bring up its loopback,
# so RestrictNamespaces= is left off, AF_NETLINK is allowed, and the syscall filter adds @mount.
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
SystemCallFilter=@system-service @mount
# Resource ceilings for the whole cycle, parser included (one parse is capped at 1 GB inside the sandbox).
MemoryMax=1536M
CPUQuota=50%
TasksMax=64
EOF
}

timer() {
  cat <<EOF
[Unit]
Description=Ninshubur explorer: one cycle an hour

[Timer]
OnCalendar=hourly
RandomizedDelaySec=10min
# A run missed while the machine slept fires once after it wakes (not once per missed hour). The cycle still asks its own
# online check before any request counts against a site, and the STOP file still keeps the unit from starting.
Persistent=true

[Install]
WantedBy=timers.target
EOF
}

# `explore check` as the timer will run it: a transient unit with every [Service] line above except the ones that
# say what to run. A sandbox that works in a login shell can still fail under the unit's syscall filter, address
# families or /proc settings, and then every hourly cycle would halt.
check_in_unit() {
  set --
  while IFS= read -r line; do
    set -- "$@" -p "$line"
  done <<LINES
$(service | sed -n '/^\[Service\]/,$p' | grep -E '^[A-Za-z]+=' | grep -vE '^(Type|ExecStart|TimeoutStartSec)=')
LINES
  systemd-run --user --wait --collect --quiet --pipe "$@" "$PY" -m ninshubur explore check
}

# Say why the check failed. Exit codes 200 to 245 are systemd's own (systemd.exec(5), "PROCESS EXIT CODES"): it could
# not set the process up under the limits, so the check never started and printed nothing.
explain() {
  if [ "$1" -ge 200 ] && [ "$1" -le 245 ]; then
    echo "systemd could not start a process under the service's limits (its exit code $1; 226 means it could not build" >&2
    echo "the unit's view of the file system: ProtectSystem=, ProtectHome=, PrivateTmp=, or a ReadWritePaths= folder" >&2
    echo "it can't see, such as one under /tmp). \`ninshubur explore check\` never ran, and the timer's cycles would" >&2
    echo "fail the same way. \`journalctl --user -n 20\` has systemd's line; \`man systemd.exec\` lists the codes." >&2
  else
    echo "\`ninshubur explore check\` failed under the service's limits (exit code $1; its own words are above)" >&2
  fi
}

case "${1:-}" in
  --print)
    echo "# $UNIT_DIR/ninshubur-explorer.service"; service
    echo; echo "# $UNIT_DIR/ninshubur-explorer.timer"; timer
    exit 0 ;;
  --remove)
    systemctl --user disable --now ninshubur-explorer.timer 2>/dev/null || true
    systemctl --user stop ninshubur-explorer.service 2>/dev/null || true
    rm -f "$UNIT_DIR/ninshubur-explorer.service" "$UNIT_DIR/ninshubur-explorer.timer"
    systemctl --user daemon-reload
    echo "removed the explorer's service and timer from $UNIT_DIR"
    exit 0 ;;
  --check | "") ;;
  *) echo "usage: $0 [--print | --check | --remove]" >&2; exit 2 ;;
esac

[ -x "$PY" ] || { echo "no venv at $ROOT/.venv; create it and pip install -e . first" >&2; exit 1; }
command -v bwrap >/dev/null || { echo "bwrap not found: install bubblewrap first (the explorer never parses without it)" >&2; exit 1; }
mkdir -p "$HOME_DIR/explorer" "$HOME_DIR/logs" "$HOME_DIR/feeds"  # the unit can write only explorer/
chmod 700 "$HOME_DIR" "$HOME_DIR/explorer"
rc=0
if [ "${1:-}" = "--check" ]; then
  check_in_unit || rc=$?
  [ "$rc" -eq 0 ] || { explain "$rc"; exit 1; }
  echo "the sandbox is fenced under the service's limits; nothing was installed"
  exit 0
fi
check_in_unit >/dev/null || rc=$?
[ "$rc" -eq 0 ] || {
  explain "$rc"
  echo "The timer's cycles would halt; not installing. $0 --check shows the check's own output." >&2; exit 1; }
mkdir -p "$UNIT_DIR"
service > "$UNIT_DIR/ninshubur-explorer.service"
timer > "$UNIT_DIR/ninshubur-explorer.timer"
systemctl --user daemon-reload
systemctl --user enable --now ninshubur-explorer.timer
echo "installed the explorer timer (hourly); next run: systemctl --user list-timers ninshubur-explorer.timer"
echo "logs: journalctl --user -u ninshubur-explorer; stop: ninshubur explore stop --reason \"...\""
