#!/usr/bin/env node
// Read-only offline gate. No database connection, credentials or migration execution.
// Migration directory is configurable: MIGRATION_DIR env (default "prisma/migrations").
// v2.0 implements the Prisma adapter only; see docs/MIGRATION_ADAPTERS.md.
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const hashPattern = /^[a-f0-9]{64}$/i;
const namePattern = /^[0-9][A-Za-z0-9_-]*$/;
const migrationDir = process.env.MIGRATION_DIR || 'prisma/migrations';

export function committedManifest(repo, commit, dir = migrationDir) {
  const git = (...args) => execFileSync('git', ['-C', repo, ...args], { maxBuffer: 32 * 1024 * 1024 });
  if (!/^[a-f0-9]{40}$/i.test(commit)) throw new Error('Supply a full 40-character commit SHA');
  const actual = git('rev-parse', '--verify', `${commit}^{commit}`).toString().trim();
  if (actual !== commit.toLowerCase()) throw new Error('Commit identity mismatch');
  const files = git('ls-tree', '-r', '-z', '--name-only', actual, '--', dir).toString('utf8').split('\0').filter(Boolean);
  const migrations = new Map();
  const escaped = dir.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(`^${escaped}\\/([^/]+)\\/migration\\.sql$`);
  for (const file of files) {
    const match = pattern.exec(file);
    if (!match) continue;
    if (!namePattern.test(match[1])) throw new Error(`Invalid migration name: ${match[1]}`);
    const bytes = git('show', `${actual}:${file}`);
    if (!bytes.length) throw new Error(`Empty migration: ${match[1]}`);
    migrations.set(match[1], sha256(bytes));
  }
  if (!migrations.size) throw new Error('No committed migrations found in ' + dir);
  return { commit: actual, migrations };
}

export function assess(manifest, history, expectedDatabase) {
  if (!history || history.database !== expectedDatabase || !Array.isArray(history.migrations)) throw new Error('History database identity or format mismatch');
  if (!history.captured_at || !Number.isFinite(Date.parse(history.captured_at))) throw new Error('Missing or invalid history capture timestamp');
  if (!history.migrations.length) throw new Error('Empty history: existing database baseline required');
  const applied = new Map();
  const blockers = [];
  for (const row of history.migrations) {
    if (!row || !namePattern.test(row.migration_name ?? '') || !hashPattern.test(row.checksum ?? '') || !Object.hasOwn(row, 'finished_at') || !Object.hasOwn(row, 'rolled_back_at')) throw new Error('Malformed migration history row');
    const name = row.migration_name;
    // Conservative policy: even a resolved rollback needs human reconciliation.
    if (row.rolled_back_at !== null) blockers.push(`Rolled-back migration requires review: ${name}`);
    if (row.finished_at === null) blockers.push(`Unfinished migration: ${name}`);
    else if (typeof row.finished_at !== 'string' || !Number.isFinite(Date.parse(row.finished_at))) throw new Error(`Invalid completion timestamp: ${name}`);
    if (applied.has(name)) blockers.push(`Duplicate history entry: ${name}`);
    applied.set(name, row.checksum.toLowerCase());
    if (!manifest.migrations.has(name)) blockers.push(`Database migration absent from release: ${name}`);
    else if (manifest.migrations.get(name) !== row.checksum.toLowerCase()) blockers.push(`Checksum mismatch: ${name}`);
  }
  const pending = [...manifest.migrations.keys()].filter(n => !applied.has(n)).sort();
  const lastApplied = [...applied.keys()].sort().at(-1);
  for (const name of pending) if (name < lastApplied) blockers.push(`Out-of-order pending migration: ${name}`);
  return {
    commit: manifest.commit, database: history.database, captured_at: history.captured_at,
    source_count: manifest.migrations.size, history_count: history.migrations.length,
    matched_count: [...applied].filter(([n, h]) => manifest.migrations.get(n) === h).length,
    pending, blockers,
    status: blockers.length ? 'BLOCKED' : pending.length ? 'MIGRATION_REVIEW_REQUIRED' : 'HISTORY_MATCH',
    exitCode: blockers.length ? 1 : pending.length ? 2 : 0,
  };
}

function main(args) {
  if (args.length !== 3) throw new Error('Usage: node migration-preflight.mjs <full-commit-sha> <history.json> <expected-database-name>');
  const [commit, file, expectedDatabase] = args;
  if (!expectedDatabase) throw new Error('Expected database name is required');
  const manifest = committedManifest(process.cwd(), commit);
  const history = JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
  const result = assess(manifest, history, expectedDatabase);
  console.log(JSON.stringify(result, null, 2));
  process.exitCode = result.exitCode;
}
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try { main(process.argv.slice(2)); }
  catch (error) { console.error(`PREFLIGHT BLOCKED: ${error.message}`); process.exitCode = 1; }
}
