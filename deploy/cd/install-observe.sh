#!/usr/bin/env bash
# Install the CD controller in observe-only mode. Root only, fail-closed.
#
# Usage (on the VPS, as root, from a private directory — never /tmp):
#   APP_SLUG=my-app CD_STATE_DIR=/opt/my-app/intelligent-cd \
#     bash deploy/cd/install-observe.sh
#
# APP_SLUG is required. CD_STATE_DIR defaults to /opt/<slug>/intelligent-cd.
# CD_CONFIG_FILE may point at the VPS config JSON (mode 600, root); it is
# copied in alongside the controller if it exists next to this script as
# config.json, or set CD_CONFIG_FILE to its path.
#
# This installs the controller + gates (mode 700, root) and the systemd
# units (generated from the app-*.service/.timer templates, with the slug
# and state dir substituted). It deliberately does NOT enable or start any
# timer, and refuses to run if an enablement file or an in-progress journal
# already exists. If an installed file differs from this copy, it exits
# without changing anything — do not delete installed files by hand.
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]]
[[ -n "${APP_SLUG:-}" ]]
here=$(cd -- "$(dirname -- "$0")" && pwd)
root="${CD_STATE_DIR:-/opt/$APP_SLUG/intelligent-cd}"
for d in "$root" "$root/bin"; do
  [[ ! -L $d ]]
  if [[ ! -e $d ]]; then install -d -o root -g root -m 700 "$d"; fi
  [[ -d $d && $(stat -c %u:%a "$d") == 0:700 ]]
done
[[ ! -e $root/enabled && ! -e $root/scheduled-backup-enabled && ! -e $root/in-progress.json ]]
for f in controller.py classify.py config.py backup-live-readonly.sh rehearse-migrations.sh check-image-history.mjs migration-preflight.mjs create-release-manifest.mjs; do
  [[ -f $here/$f && ! -L $here/$f ]]
  dest=$root/bin/$f
  [[ ! -L $dest ]]
  if [[ -e $dest ]]; then cmp -s "$here/$f" "$dest"; else install -o root -g root -m 700 "$here/$f" "$dest"; fi
done
# Optional VPS config (mode 600). If present next to this script, install it;
# otherwise the controller falls back to environment variables.
if [[ -f $here/config.json ]]; then
  [[ ! -L $here/config.json && $(stat -c %a "$here/config.json") == 600 ]]
  dest=$root/bin/config.json
  [[ ! -L $dest ]]
  if [[ -e $dest ]]; then cmp -s "$here/config.json" "$dest"; else install -o root -g root -m 600 "$here/config.json" "$dest"; fi
fi
# Generate systemd units from templates, substituting slug and state dir.
for unit in cd backup; do
  for kind in service timer; do
    template=$here/app-$unit.$kind
    dest=/etc/systemd/system/$APP_SLUG-$unit.$kind
    [[ -f $template && ! -L $template && ! -L $dest ]]
    tmp=$(mktemp)
    sed -e "s|__APP_SLUG__|$APP_SLUG|g" -e "s|__CD_STATE_DIR__|$root|g" -e "s|__BACKUP_TIME__|${BACKUP_TIME:-03:00}|g" -e "s|__BACKUP_TIMEZONE__|${BACKUP_TIMEZONE:-Asia/Dhaka}|g" -e "s|__POLL_SECONDS__|${POLL_SECONDS:-60}|g" "$template" > "$tmp"
    if [[ -e $dest ]]; then cmp -s "$tmp" "$dest"; else install -o root -g root -m 644 "$tmp" "$dest"; fi
    rm -f "$tmp"
  done
done
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/$APP_SLUG-{cd,backup}.{service,timer}
# Deliberately no enable/start until the channel and safety controls are accepted.
printf 'INTELLIGENT CD INSTALLED — OBSERVE ONLY; timers not started; no live database or production changes.\n'
