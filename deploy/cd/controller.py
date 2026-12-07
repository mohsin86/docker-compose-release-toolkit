#!/usr/bin/env python3
"""Root-installed pull controller (toolkit v2, generic).

No execution of scripts from registry images. Default is observe-only;
enablement is a separate root-controlled acceptance decision on the VPS.

Everything project-specific comes from ``config.py`` — app slug, image
repo, health URL, database host, migration table, writers, mounts, and the
reviewed initial image. Nothing in this file names a specific project,
registry user, database host, or app. See ``docs/ADOPTING.md``.

v2.0 scope: Prisma + GHCR only (see ``docs/MIGRATION_ADAPTERS.md``).
"""
import base64
import configparser
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit, unquote, quote

from classify import classify
from config import load_config, validate

# Import-time config uses placeholders so tests can import this module
# without a VPS config. main() re-loads and validates strictly.
CFG = load_config()
STATE = CFG.state_dir
RECORDS = CFG.records
HERE = pathlib.Path(__file__).resolve().parent

RESTRICTED_SQL = re.compile(
    r"\b(DROP|TRUNCATE|DELETE|UPDATE|RENAME|ALTER\s+COLUMN|EXECUTE|DO|"
    r"CREATE\s+(OR\s+REPLACE\s+)?(FUNCTION|TRIGGER|PROCEDURE))\b",
    re.I,
)


class Block(Exception):
    pass


def need(ok, msg):
    if not ok:
        raise Block(msg)


def reload_config():
    """Re-read config (strict) and refresh module-level paths. Called by main()."""
    global CFG, STATE, RECORDS
    CFG = validate(load_config(), strict=True)
    STATE = CFG.state_dir
    RECORDS = CFG.records
    return CFG


def call(args, timeout=900):
    # Never expose command arguments, raw subprocess errors or resolved secrets.
    try:
        return subprocess.run([str(x) for x in args], capture_output=True, check=True, timeout=timeout).stdout
    except (subprocess.SubprocessError, OSError):
        raise Block(
            "Command failed: " + str(args[0]) + " " + str(args[1]) if len(args) > 1 else "Command failed"
        ) from None


def obj(args):
    return json.loads(call(args))


def docker(*args):
    return call(["docker", *args])


def inspect(ref):
    return obj(["docker", "inspect", ref])[0]


def image(ref):
    return obj(["docker", "image", "inspect", ref])[0]


def atomic(p, data):
    p = pathlib.Path(p)
    need(not p.is_symlink(), "Unsafe state path")
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        d = os.open(p.parent, os.O_DIRECTORY)
        os.fsync(d)
        os.close(d)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save(p, v):
    atomic(p, (json.dumps(v, indent=2) + "\n").encode())


def load(p, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def private_dir(p):
    p.mkdir(mode=0o700, exist_ok=True)
    s = p.lstat()
    need(p.is_dir() and not p.is_symlink() and s.st_uid == 0 and s.st_mode & 0o777 == 0o700, "Unsafe private directory")


def private_file(p):
    s = p.lstat()
    need(p.is_file() and not p.is_symlink() and s.st_uid == 0 and s.st_mode & 0o777 == 0o600, "Unsafe private file")


def envmap(c):
    return dict(v.split("=", 1) for v in c["Config"]["Env"] if "=" in v)


def validkey(k):
    try:
        return len(base64.b64decode(k, validate=True)) == 32 and base64.b64encode(base64.b64decode(k)).decode() == k
    except Exception:
        return False


def marker():
    channel = CFG.image_repo + ":production-channel"
    docker("pull", channel)
    # Never start the marker container. Read only its data file from an immutable local ID.
    ident = image(channel)["Id"]
    cid = docker("create", "--network", "none", ident).decode().strip()
    try:
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            path = pathlib.Path(tmp) / "release.json"
            docker("cp", cid + ":/release.json", str(path))
            need(path.is_file() and not path.is_symlink() and path.stat().st_size < 4096, "Invalid release marker")
            m = load(path)
    finally:
        docker("rm", "-v", cid)
    need(set(m) == {"commit", "runner", "migrator", "sequence"}, "Invalid release fields")
    need(isinstance(m["sequence"], int) and not isinstance(m["sequence"], bool) and m["sequence"] > 0, "Invalid release sequence")
    need(re.fullmatch("[a-f0-9]{40}", m["commit"]), "Invalid release commit")
    for role in ("runner", "migrator"):
        need(re.fullmatch(CFG.image_repo_pattern, m[role]), "Invalid immutable image reference")
    return m


def history_sql():
    table = CFG.migration_table
    return (
        "SELECT json_build_object('database',current_database(),'captured_at',now(),"
        "'migrations',(SELECT json_agg(row_to_json(m) ORDER BY migration_name) FROM "
        f"(SELECT migration_name,checksum,finished_at,rolled_back_at FROM {table}) m));"
    )


def pg(sql):
    return call(
        [
            "docker", "run", "--rm",
            "--mount", f"type=bind,src={CFG.backup_service_file},dst=/run/pg_service.conf,readonly",
            "-e", "PGSERVICEFILE=/run/pg_service.conf",
            "-e", f"PGSERVICE={CFG.backup_service_name}",
            "-e", "PGOPTIONS=-c default_transaction_read_only=on",
            "-e", "PGCONNECT_TIMEOUT=10",
            "-e", "PGSSLROOTCERT=system",
            "--entrypoint", "psql", CFG.pg_image,
            "-X", "-qAt", "-w", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ],
        timeout=90,
    )


def check_history(m, record, name):
    path = record / (name + ".json")
    atomic(path, pg(history_sql()))
    args = [
        "docker", "run", "--rm", "--network", "none", "--user", "0:0",
        "--mount", f"type=bind,src={HERE},dst=/gate,readonly",
        "--mount", f"type=bind,src={record},dst=/evidence,readonly",
        "--entrypoint", "node", m["migrator"],
        "/gate/check-image-history.mjs", "/evidence/manifest.json",
        "/evidence/" + name + ".json", m["commit"], CFG.db_name,
    ]
    p = subprocess.run(args, capture_output=True, timeout=60)
    need(p.returncode in (0, 2), "Migration history gate rejected release")
    v = json.loads(p.stdout)
    need(v["exitCode"] == p.returncode and not v["blockers"], "Migration history conflict")
    save(record / (name + "-gate.json"), v)
    return v


def config(overlay=None):
    base = ["docker", "compose", "--project-directory", str(CFG.compose_base.parent), "-p", CFG.compose_project, "-f", str(CFG.compose_base)]
    return obj(base + (["-f", str(overlay)] if overlay else []) + ["config", "--format", "json"])


def overlay_args(p):
    base = ["docker", "compose", "--project-directory", str(CFG.compose_base.parent), "-p", CFG.compose_project, "-f", str(CFG.compose_base)]
    return base + (["-f", str(p)] if p else [])


def health(expected, seconds=180):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            c = inspect(CFG.container)
            deps = [inspect(name) for name in CFG.dependency_containers]
            h = obj(["curl", "-fsS", "--max-time", "8", "-H", "Cache-Control: no-cache", CFG.health_url])
            if (
                c["Image"] == expected
                and c["State"]["Health"]["Status"] == "healthy"
                and all(d["State"]["Health"]["Status"] == "healthy" for d in deps)
                and all(h.get(k) == "ok" for k in CFG.health_json_keys)
            ):
                return True
        except Exception:
            pass
        time.sleep(5)
    return False


def identity(current, overlay):
    private_file(pathlib.Path(CFG.backup_service_file))
    key_cfg = CFG.key_file
    if key_cfg:
        private_file(pathlib.Path(key_cfg["path"]))
    base = CFG.compose_base
    env_path = pathlib.Path(CFG.env_file)
    need(not base.is_symlink() and not env_path.is_symlink() and base.is_file() and env_path.is_file(), "Production base files missing")
    c = inspect(CFG.container)
    labels = c["Config"]["Labels"]
    need(
        labels.get("com.docker.compose.project") == CFG.compose_project
        and labels.get("com.docker.compose.service") == CFG.service,
        "Unexpected production container identity",
    )
    if current:
        need(c["Image"] == current["image_id"], "Running image differs from accepted state")
    else:
        need(c["Image"] == CFG.initial_image_id, "Initial production image differs from reviewed baseline")
    live = envmap(c)
    before = config(overlay)
    svc = before["services"][CFG.service]
    env = svc.get("environment", {})
    need(before.get("name") == CFG.compose_project and svc.get("container_name") == CFG.container, "Compose identity mismatch")
    need(all(live.get(k) == v for k, v in env.items()), "Running app and Compose environment differ")
    need(
        not svc.get("entrypoint")
        and not svc.get("command")
        and svc.get("healthcheck")
        and not svc["healthcheck"].get("disable"),
        "Unsupported app configuration",
    )
    need((svc.get("user") or "") in CFG.allowed_runtime_users, "Unexpected app runtime user")
    u = urlsplit(live.get("DATABASE_URL", ""))
    need(
        u.scheme in ("postgres", "postgresql")
        and u.hostname == CFG.db_host
        and u.port in (None, CFG.db_port)
        and u.path == "/" + CFG.db_name,
        "Production direct URL mismatch",
    )
    cfg = configparser.ConfigParser(interpolation=None, strict=True)
    cfg.read(CFG.backup_service_file)
    need(cfg.sections() == [CFG.backup_service_name] and not cfg.defaults(), "Invalid service config")
    s = dict(cfg[CFG.backup_service_name])
    need(
        s == {
            "host": CFG.db_host,
            "port": str(CFG.db_port),
            "dbname": CFG.db_name,
            "user": unquote(u.username or ""),
            "password": unquote(u.password or ""),
            "sslmode": CFG.db_sslmode,
        }
        and s["user"]
        and s["password"],
        "Backup credential mismatch",
    )
    for k in CFG.required_env_keys:
        need(k in live and live[k], "Required environment key missing")
    key = None
    if key_cfg:
        keytext = pathlib.Path(key_cfg["path"]).read_text()
        need(keytext.startswith(key_cfg["prefix"] + "=") and keytext.count("\n") == 1, "Invalid stored key file")
        key = keytext.split("=", 1)[1].strip()
        need(validkey(key), "Invalid stored key")
        for k in (live.get(key_cfg["env_key"], ""), env.get(key_cfg["env_key"], "")):
            need(not k or k == key, "Key mismatch")
    for mount in CFG.required_mounts:
        target = mount["target"]
        st = pathlib.Path(mount["source"]).lstat()
        need(
            pathlib.Path(mount["source"]).is_dir()
            and not pathlib.Path(mount["source"]).is_symlink()
            and st.st_uid == mount.get("owner_uid", 1000)
            and st.st_gid == mount.get("owner_gid", 1000)
            and st.st_mode & 0o777 == mount.get("mode", 0o750),
            "Storage ownership mismatch",
        )
        mounts = svc.get("volumes", [])
        match = [x for x in mounts if x.get("target") == target]
        need(
            len(match) == 1
            and match[0].get("source") == mount["source"]
            and match[0].get("type") == "bind"
            and not match[0].get("read_only"),
            "Storage mount mismatch",
        )
    return c, before, s, key


def candidate(m, record, current, before, key):
    old_overlay = STATE / "active.json" if current else None
    v = load(old_overlay) if old_overlay else load(pathlib.Path(CFG.reviewed_compose_candidate))
    need(isinstance(v, dict), "Reviewed initial Compose candidate missing")
    v["services"][CFG.service]["image"] = m["runner"]
    path = record / "target.json"
    save(path, v)
    after = config(path)
    b, a = before["services"][CFG.service], after["services"][CFG.service]
    be, ae = b.get("environment", {}), a.get("environment", {})
    allowed = set(CFG.allowed_env_changes) if not current else set()
    if CFG.key_file:
        allowed.add(CFG.key_file["env_key"])
    need({k: v for k, v in before.items() if k != "services"} == {k: v for k, v in after.items() if k != "services"}, "Non-service Compose change")
    need(
        {k: v for k, v in before["services"].items() if k != CFG.service}
        == {k: v for k, v in after["services"].items() if k != CFG.service},
        "Unrelated service change",
    )
    need(
        {k: v for k, v in b.items() if k not in ("image", "environment", "volumes", "env_file")}
        == {k: v for k, v in a.items() if k not in ("image", "environment", "volumes", "env_file")},
        "Unexpected app Compose change",
    )
    need({k: v for k, v in be.items() if k not in allowed} == {k: v for k, v in ae.items() if k not in allowed}, "Unrelated environment change")
    need(a["image"] == m["runner"], "Required image mismatch")
    if CFG.key_file and key is not None:
        need(ae.get(CFG.key_file["env_key"]) == key, "Required environment mismatch")
    for mount in CFG.required_mounts:
        target = mount["target"]
        match = [x for x in a.get("volumes", []) if x.get("target") == target]
        need(len(match) == 1 and match[0].get("source") == mount["source"], "Storage mount mismatch")
    need(
        [x for x in a.get("volumes", []) if x.get("target") not in {mm["target"] for mm in CFG.required_mounts}]
        == [x for x in b.get("volumes", []) if x.get("target") not in {mm["target"] for mm in CFG.required_mounts}],
        "Unrelated mounts changed",
    )
    return path


def backup():
    out = call(["bash", HERE / "backup-live-readonly.sh", CFG.backup_service_file, CFG.db_host, "APPROVE_READ_ONLY_PRODUCTION_BACKUP"]).decode()
    matches = re.findall(r"^Backup archive readable: (.+) — full isolated restore still required$", out, re.M)
    need(len(matches) == 1, "Backup result missing")
    p = pathlib.Path(matches[0])
    need(p.parent == RECORDS and p.name.startswith("live-backup-"), "Unexpected backup path")
    expected = (p / "SHA256SUMS").read_text().split()[0]
    need(digest(p / "database.dump") == expected, "Backup hash mismatch")
    return p


def rehearse(m, record, b, manifest, pre):
    ext = CFG.migration_extension
    restore = b / "restore.list"
    lines = (b / "toc.txt").read_text().splitlines(True)
    if ext:
        lines = [line for line in lines if f"EXTENSION - {ext}" not in line and f"COMMENT - EXTENSION {ext}" not in line]
    atomic(restore, "".join(lines).encode())
    out = call(
        ["bash", HERE / "rehearse-migrations.sh", m["commit"], m["migrator"], b / "database.dump", digest(b / "database.dump"), restore]
    ).decode()
    matches = re.findall(r"^Migration rehearsal accepted: (.+)$", out, re.M)
    need(len(matches) == 1, "Rehearsal result missing")
    r = pathlib.Path(matches[0])
    need(r.parent == RECORDS and r.name.startswith("rehearsal-"), "Unexpected rehearsal path")
    post = load(r / "postflight.json")
    before = load(r / "before.json")
    live = load(b / "history.json")
    rows = lambda x: sorted(x["migrations"], key=lambda v: v["migration_name"])
    need(rows(before) == rows(live) == rows(load(record / "pre.json")), "Live and restored migration history differs")
    need(
        post["commit"] == m["commit"]
        and post["matched_count"] == post["source_count"] == len(manifest["migrations"])
        and not post["pending"]
        and not post["blockers"]
        and (r / "integrity.txt").read_text().strip() == "0\n0",
        "Rehearsal postflight mismatch",
    )
    need(load(r / "preflight.json")["pending"] == pre["pending"], "Pending migrations changed")
    save(record / "backup-evidence.json", {"backup": str(b), "rehearsal": str(r), "sha256": digest(b / "database.dump")})
    return r


def approved_migrations(manifest, pre, record, current, oldid):
    # Approval is exact checksum-bound. Every migration release additionally
    # requires the operator to have confirmed the single-writer boundary
    # after reviewing every external writer listed in config.
    restricted = []
    hashes = dict(manifest["migrations"])
    previous = current["commit"] if current else oldid
    for n in pre["pending"]:
        approval = manifest["approvals"][n]
        need(
            approval.get("rollbackCompatible") is True and approval.get("rollbackFrom") == previous,
            "Rollback compatibility against running baseline not approved: " + n,
        )
        # Inspect actual SQL bytes; conservatively block operations needing
        # a separate human recovery plan.
        sql = docker(
            "run", "--rm", "--network", "none", "--entrypoint", "cat",
            record["migrator"], f"/app/{CFG.migration_dir}/{n}/migration.sql",
        )
        need(hashlib.sha256(sql).hexdigest() == dict(manifest["migrations"])[n], "Migrator SQL checksum mismatch")
        if approval.get("classification") == "restricted" or RESTRICTED_SQL.search(sql.decode("utf-8", "replace")):
            restricted.append([n, hashes[n]])
    if restricted:
        p = STATE / "restricted-approval.json"
        need(p.is_file(), "Restricted SQL needs separate approval")
        private_file(p)
        need(
            load(p) == {"commit": record["commit"], "previousImage": oldid, "restricted": restricted},
            "Restricted SQL approval does not match exact release",
        )
    # Every configured writer must be stoppable; if any writer has
    # stop=false, migrations stay BLOCKED (see docs/DATABASE_SAFETY.md).
    unstoppable = [w["service"] for w in CFG.writers if not w.get("stop", True)]
    need(not unstoppable, "Writer cannot be stopped, migrations stay BLOCKED: " + ", ".join(unstoppable))
    p = STATE / "single-writer-confirmed"
    need(p.is_file(), "Single-writer maintenance boundary not confirmed")
    private_file(p)
    need(p.read_text().strip() == CFG.single_writer_text, "Single-writer maintenance boundary not confirmed")


def migrate(m, record, s):
    url = (
        "postgresql://" + quote(s["user"], safe="") + ":" + quote(s["password"], safe="") + "@"
        + CFG.db_host + ":" + str(CFG.db_port) + "/" + CFG.db_name
        + "?schema=public&sslmode=" + CFG.db_sslmode
    )
    p = record / "migration.env"
    atomic(p, ("DATABASE_URL=" + url + "\nDIRECT_URL=" + url + "\n").encode())
    try:
        call(["docker", "run", "--rm", "--name", CFG.app_slug + "-live-migrate-" + record.name, "--env-file", p, m["migrator"], *shlex.split(CFG.migrator_command)])
    finally:
        p.unlink(missing_ok=True)


def stop_writers(old_overlay):
    for writer in CFG.writers:
        call(overlay_args(old_overlay) + ["stop", "-t", "30", writer["service"]])
        need(not inspect(writer["container"])["State"]["Running"], "Writer not stopped: " + writer["service"])


def controller():
    current = load(STATE / "accepted.json")
    need(not (STATE / "hold.json").exists(), "Deployment on hold; review private failure record")
    m = marker()
    observed = load(STATE / "observed.json")
    enabled = (STATE / "enabled").is_file()
    if enabled:
        private_file(STATE / "enabled")
        need((STATE / "enabled").read_text().strip() == "ENABLE_REVIEWED_CONTINUOUS_DEPLOYMENT", "Invalid deployment enablement")
    if observed and all(observed.get(k) == v for k, v in m.items()) and (not enabled or observed.get("mode") == "BLOCKED") and "--recheck" not in sys.argv:
        print("Previously classified channel; no new release")
        return
    if current:
        need(m["sequence"] >= current["sequence"], "Stale channel sequence")
        if m["sequence"] == current["sequence"]:
            need(m["commit"] == current["commit"] and m["runner"] == current["runner"] and m["migrator"] == current["migrator"], "Channel sequence conflict")
            print("Already deployed")
            return
        need(m["commit"] != current["commit"], "Rebuilt already deployed commit needs review")
    import shutil

    need(shutil.disk_usage("/").free >= CFG.min_free_gb * 1024**3, f"Less than {CFG.min_free_gb} GiB free on VPS")
    record = pathlib.Path(tempfile.mkdtemp(prefix="cd-" + m["commit"][:12] + "-", dir=RECORDS))
    save(record / "release.json", m)
    old_overlay = STATE / "active.json" if current else None
    need(not current or old_overlay.is_file(), "Accepted overlay missing")
    c, before, s, key = identity(current, old_overlay)
    oldid = c["Image"]
    need(health(oldid, 30), "Existing production health not accepted")
    for role in ("runner", "migrator"):
        docker("pull", m[role])
        i = image(m[role])
        need(i["Config"]["Labels"]["org.opencontainers.image.revision"] == m["commit"], "Image revision mismatch")
        need(i["Config"]["Labels"]["org.opencontainers.image.source"].lower() == CFG.repo_url.lower(), "Image source mismatch")
    raw = docker("run", "--rm", "--network", "none", "--entrypoint", "cat", m["migrator"], "/app/release-manifest.json")
    need(raw == docker("run", "--rm", "--network", "none", "--entrypoint", "cat", m["runner"], "/app/release-manifest.json"), "Image manifests differ")
    atomic(record / "manifest.json", raw)
    manifest = json.loads(raw)
    need(manifest["commit"] == m["commit"] and isinstance(manifest.get("tree"), dict), "Invalid release manifest")
    need(pg("SELECT current_database() || '|' || current_setting('transaction_read_only');").strip() == (CFG.db_name + "|on").encode(), "Read-only connection not verified")
    pre = check_history(m, record, "pre")
    old = load(STATE / "manifest.json") if current else None
    classify_cfg = {
        "schema_paths": CFG.schema_paths,
        "safe_paths": CFG.safe_paths,
        "safe_files": CFG.safe_files,
        "safe_asset_prefixes": CFG.safe_asset_prefixes,
        "safe_extensions": CFG.safe_extensions,
        "reviewable_paths": CFG.reviewable_paths,
        "excluded_paths": CFG.excluded_paths,
        "review_path": CFG.review_path,
    }
    mode, why = classify(old, manifest, pre, classify_cfg)
    save(record / "classification.json", {"mode": mode, "reason": why, "pending": pre["pending"]})
    print(mode + ": " + why, flush=True)
    target = candidate(m, record, current, before, key)
    if mode == "BLOCKED":
        save(STATE / "observed.json", m | {"mode": mode, "record": str(record)})
        return
    if not enabled:
        save(STATE / "observed.json", m | {"mode": mode, "record": str(record)})
        print("OBSERVE ONLY: no backup, migration or activation performed.")
        return
    if pre["pending"]:
        approved_migrations(manifest, pre, m, current, oldid)
    need(not (STATE / "in-progress.json").exists(), "Unresolved release journal")
    inputs = {str(p): digest(p) for p in (CFG.compose_base, pathlib.Path(CFG.env_file), pathlib.Path(CFG.backup_service_file), target)}
    if CFG.key_file:
        inputs[str(CFG.key_file["path"])] = digest(pathlib.Path(CFG.key_file["path"]))
    oldtag = CFG.container + ":rollback-" + record.name
    docker("image", "tag", oldid, oldtag)
    rollback = record / "rollback.json"
    ov = load(old_overlay) if old_overlay else {"services": {CFG.service: {}}}
    ov["services"][CFG.service]["image"] = oldtag
    save(rollback, ov)
    config(rollback)
    save(STATE / "in-progress.json", {"record": str(record), "old_image": oldid, "release": m})
    stopped = False
    attempted = False
    changed_db = False
    migrations_verified = False
    try:
        if pre["pending"]:
            # Quiesce every known writer BEFORE backup. External writers
            # must have been excluded by the single-writer policy.
            stopped = True
            stop_writers(old_overlay)
        if mode == "PROTECTED":
            b = backup()
            r = rehearse(m, record, b, manifest, pre)
        need(all(digest(pathlib.Path(p)) == h for p, h in inputs.items()), "Configuration changed during release")
        again = check_history(m, record, "before-cutover")
        need(again["pending"] == pre["pending"], "Live migration history changed")
        if pre["pending"]:
            changed_db = True
            migrate(m, record, s)
            need(check_history(m, record, "post")["exitCode"] == 0, "Live post-migration history mismatch")
            migrations_verified = True
        attempted = True
        call(overlay_args(target) + ["up", "-d", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", CFG.service])
        newid = image(m["runner"])["Id"]
        need(health(newid), "New application health failed")
        identity({"image_id": newid}, target)
        atomic(STATE / "active.json", target.read_bytes())
        atomic(STATE / "manifest.json", raw)
        save(STATE / "accepted.json", m | {"image_id": newid, "record": str(record)})
        save(record / "result.json", {"status": "SUCCESS"})
        (STATE / "in-progress.json").unlink()
        print("DEPLOYED " + m["commit"])
        try:
            retain_managed_rollback_tags()
        except Exception:
            print("WARNING: managed image retention incomplete; release remains accepted", file=sys.stderr)
    except BaseException:
        # Fail closed if migrations may have partially executed. No automatic DB restore.
        # Only auto-rollback FAST releases, pre-migration failures, or fully applied migrations
        # when the exact old baseline was explicitly reviewed for rollback including new data.
        status = "FAILED_NO_AUTOMATIC_ROLLBACK"
        if (not changed_db and (mode == "FAST" or (stopped and not attempted))) or migrations_verified:
            try:
                call(overlay_args(rollback) + ["up", "-d", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", CFG.service])
                need(health(oldid), "Rollback health failed")
                status = "ROLLBACK_VERIFIED"
            except Exception:
                status = "ROLLBACK_FAILED"
        save(record / "result.json", {"status": status})
        save(STATE / "hold.json", {"record": str(record), "status": status})
        raise


def retain_managed_rollback_tags():
    # Only controller-created tags whose deployment records are accepted; never remove old manual tags.
    records = []
    for r in RECORDS.glob("cd-*"):
        if r.is_dir() and not r.is_symlink():
            try:
                if load(r / "result.json", {}).get("status") == "SUCCESS":
                    records.append(r)
            except Exception:
                pass
    records.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for r in records[CFG.retention_rollback_tags:]:
        if time.time() - r.stat().st_mtime < CFG.retention_days * 86400:
            continue
        tag = CFG.container + ":rollback-" + r.name
        try:
            i = image(tag)
        except Block:
            continue
        ids = docker("ps", "-aq").decode().split()
        used = {inspect(x)["Image"] for x in ids}
        if i["Id"] in used:
            continue
        docker("image", "rm", tag)


def retain_scheduled():
    # Retain at least 7 verified scheduled archives and at least 30 days. Never delete release backups.
    import shutil

    entries = []
    for p in RECORDS.glob("live-backup-*"):
        if p.is_dir() and not p.is_symlink() and (p / "scheduled-only.txt").is_file() and not (p / "scheduled-only.txt").is_symlink():
            try:
                if (p / "scheduled-only.txt").read_text() == "SCHEDULED_BACKUP\n" and digest(p / "database.dump") == (p / "SHA256SUMS").read_text().split()[0]:
                    entries.append(p)
            except (OSError, IndexError):
                continue
    entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for p in entries[CFG.retention_backups:]:
        if time.time() - p.stat().st_mtime > CFG.retention_days * 86400:
            shutil.rmtree(p)


def main():
    os.umask(0o077)
    reload_config()
    need(os.geteuid() == 0, "Root required")
    private_dir(STATE)
    private_dir(RECORDS)
    with open(CFG.lock_file, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if sys.argv[1:] == ["backup"]:
                raise Block("Deployment lock busy; scheduled backup will retry")
            print("Another release or backup is running")
            return
        need(not (STATE / "in-progress.json").exists(), "Unresolved release journal; manual recovery required")
        if sys.argv[1:] == ["backup"]:
            p = STATE / "scheduled-backup-enabled"
            need(p.is_file(), "Scheduled backup not enabled")
            private_file(p)
            need(p.read_text().strip() == "ENABLE_SCHEDULED_READ_ONLY_BACKUPS", "Scheduled backup not enabled")
            current = load(STATE / "accepted.json")
            identity(current, STATE / "active.json" if current else None)
            p = backup()
            atomic(p / "scheduled-only.txt", b"SCHEDULED_BACKUP\n")
            retain_scheduled()
            print("Scheduled backup verified: " + p.name)
        elif sys.argv[1:] in ([], ["--recheck"]):
            controller()
        else:
            raise Block("Unknown command")


if __name__ == "__main__":
    try:
        main()
    except Block as e:
        print("BLOCKED: " + str(e), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("BLOCKED: unexpected failure; inspect private VPS records", file=sys.stderr)
        sys.exit(1)
