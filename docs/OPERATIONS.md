# Operations

## Timers and state

- `<slug>-cd.timer` — runs the controller every `POLL_SECONDS`
  (default 60s). Oneshot service, root, 45-minute timeout.
- `<slug>-backup.timer` — daily scheduled read-only backup at
  `BACKUP_TIME` / `BACKUP_TIMEZONE`.
- State dir `<CD_STATE_DIR>/` (default `/opt/<slug>/intelligent-cd/`):
  `bin/` (controller + gates, mode 700), `accepted.json` (last deployed
  release + image id), `active.json` (last deployed Compose overlay),
  `manifest.json` (last deployed release manifest), `observed.json`
  (last classified release), `enabled` / `scheduled-backup-enabled` /
  `single-writer-confirmed` / `restricted-approval.json` (mode 600
  enablement files), `hold.json` (present only when a deploy failed),
  `in-progress.json` (present only during a deploy).
- Records dir `<RECORDS_DIR>/`: one directory per release (`cd-<commit>-…`),
  plus `live-backup-…` and `rehearsal-…` directories. Each release record
  holds `release.json`, `manifest.json`, `classification.json`,
  `result.json`, and (for PROTECTED) `backup-evidence.json`.

## Reading a release

```bash
# Last classification and result
sudo cat /opt/<slug>/intelligent-cd/observed.json
sudo cat /opt/<slug>/release-records/cd-<commit>-*/result.json
sudo cat /opt/<slug>/release-records/cd-<commit>-*/classification.json
# Health
curl -fsS https://app.example.com/api/health
sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

## hold.json — a deploy failed

1. Do **not** clear `hold.json` first. Read the release record named in
   it, and `result.json` (`FAILED_NO_AUTOMATIC_ROLLBACK`,
   `ROLLBACK_VERIFIED`, or `ROLLBACK_FAILED`).
2. If the database may have partially migrated, do **not** restore from
   backup automatically. New data may have been written after the
   migration. Decide with the migration author what the correct recovery
   is, and record it.
3. Fix the cause (bad migration, wrong approval, changed config, unhealthy
   container), then remove `hold.json` and `in-progress.json` if present,
   and run the controller once with `--recheck` in observe mode before
   re-enabling.

## Emergency stop

```bash
sudo systemctl disable --now <slug>-cd.timer <slug>-backup.timer
sudo rm /opt/<slug>/intelligent-cd/enabled
```

This stops future deploys. It does not roll anything back. Use the manual
`release.sh` rollback procedure in the README if the running image itself
is bad, and only after checking the release record for compatibility.

## Retention

- Rollback tags: the last `RETENTION_ROLLBACK_TAGS` successful releases
  (older than `RETENTION_DAYS`) are kept; older controller-created tags
  are removed. Manual tags are never removed.
- Scheduled backups: at least `RETENTION_BACKUPS` verified archives and at
  least `RETENTION_DAYS` are kept. Release backups are never deleted by
  the scheduled retention pass.
- At least `MIN_FREE_GB` free disk is required before any deploy.

## Changing the controller

`install-observe.sh` is fail-closed: if an installed file differs from the
copy you are installing, it exits without changing anything. To update
the controller, first disable the timers, replace the installed files via
backup + `sudo install -m 700`, then run `install-observe.sh` again and
`--recheck` in observe mode before re-enabling. Never edit the installed
files in place and never delete state files by hand.
