#!/usr/bin/env python3
"""Fail closed: only known presentation paths are FAST without an exact
reviewed path policy. All path lists come from config (see config.py);
the defaults below match the shipped ``config/config.example.json``.

``classify(old, new, pre, config=None)`` returns ``(mode, reason)`` where
mode is one of FAST / PROTECTED / BLOCKED:

- BLOCKED — migration history conflict, schema files changed with no
  pending migration, or a pending migration without an exact approval.
- PROTECTED — approved pending migrations, or any other app / operational
  change. Requires backup + rehearsal before deploy.
- FAST — presentation-only changes, or application-only code changes that
  exactly match the reviewed ``applicationReview`` list for that commit.
"""

import json
import sys

DEFAULT_CONFIG = {
    "schema_paths": ["prisma/", "prisma.config.ts"],
    "safe_paths": ["docs/"],
    "safe_files": ["README.md", "AGENTS.md"],
    "safe_asset_prefixes": ["public/", "app/", "components/"],
    "safe_extensions": [".css", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".woff", ".woff2"],
    "reviewable_paths": ["app/", "components/", "hooks/", "lib/", "domain/", "types/"],
    "excluded_paths": ["app/api/"],
    "review_path": "deploy/cd/application-review.json",
}


def _is_schema(path, cfg):
    return any(path == p or path.startswith(p) for p in cfg["schema_paths"])


def _is_safe(path, cfg):
    if path in cfg["safe_files"]:
        return True
    if any(path.startswith(p) for p in cfg["safe_paths"]):
        return True
    return (
        any(path.startswith(p) for p in cfg["safe_asset_prefixes"])
        and path.lower().endswith(tuple(cfg["safe_extensions"]))
    )


def _is_reviewable(path, cfg):
    return (
        any(path.startswith(p) for p in cfg["reviewable_paths"])
        and not any(path.startswith(p) for p in cfg["excluded_paths"])
    )


def classify(old, new, pre, config=None):
    cfg = dict(DEFAULT_CONFIG)
    if config:
        cfg.update({k: v for k, v in config.items() if k in cfg})
    if pre.get("blockers") or pre.get("exitCode") not in (0, 2):
        return "BLOCKED", "Migration history conflict"
    pending = pre.get("pending") or []
    hashes = dict(new.get("migrations") or [])
    if pending:
        for name in pending:
            approval = (new.get("approvals") or {}).get(name, {})
            if (
                approval.get("sha256") != hashes.get(name)
                or approval.get("classification") not in ("compatible", "restricted")
                or approval.get("reviewed") is not True
            ):
                return "BLOCKED", "Pending migration lacks exact compatible approval: " + name
        return "PROTECTED", "Approved pending migrations"
    if old is None:
        return "PROTECTED", "Initial release baseline unknown"
    if not isinstance(old.get("tree"), dict) or not isinstance(new.get("tree"), dict):
        return "BLOCKED", "Missing tree manifest"
    a, b = old["tree"], new["tree"]
    changed = {p for p in a.keys() | b.keys() if a.get(p) != b.get(p)}
    if any(_is_schema(p, cfg) for p in changed):
        return "BLOCKED", "Schema files changed without pending migrations; reconcile schema/history"
    review_path = cfg["review_path"]
    review = new.get("applicationReview", [])
    risky = {p for p in changed if not _is_safe(p, cfg) and p != review_path}
    if not risky and review_path not in changed:
        return "FAST", "Presentation-only or identical tree"
    if not risky:
        return "PROTECTED", "Review policy changed without application changes"
    eligible = all(_is_reviewable(p, cfg) for p in risky)
    expected = [{"path": p, "before": a.get(p), "after": b.get(p)} for p in sorted(risky)]
    if eligible and isinstance(review, list) and review == expected:
        return "FAST", "Exact reviewed application-only code changes"
    return "PROTECTED", "Application code or operational changes require backup by default"


if __name__ == "__main__":
    # Usage: classify.py <old-manifest.json|-> <new-manifest.json> <pre.json> [config.json]
    cfg = None
    if len(sys.argv) > 4:
        cfg = json.load(open(sys.argv[4]))
    old = None if sys.argv[1] == "-" else json.load(open(sys.argv[1]))
    new = json.load(open(sys.argv[2]))
    pre = json.load(open(sys.argv[3]))
    mode, reason = classify(old, new, pre, cfg)
    print(mode + "|" + reason)
