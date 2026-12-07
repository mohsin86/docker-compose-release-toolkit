import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { assess, committedManifest } from './migration-preflight.mjs';
const a = '20260101_first', b = '20260102_second';
const h = 'a'.repeat(64), j = 'b'.repeat(64);
const time = '2026-01-01T00:00:00Z';
const manifest = { commit: 'c'.repeat(40), migrations: new Map([[a, h], [b, j]]) };
const row = (migration_name, checksum, extra = {}) => ({ migration_name, checksum, finished_at: time, rolled_back_at: null, ...extra });
const history = (...migrations) => ({ database: 'myapp_staging', captured_at: time, migrations });
const check = (...rows) => assess(manifest, history(...rows), 'myapp_staging');
test('matching history passes', () => assert.equal(check(row(a, h), row(b, j)).exitCode, 0));
test('pending requires review', () => { const r = check(row(a, h)); assert.equal(r.exitCode, 2); assert.deepEqual(r.pending, [b]); });
test('checksum mismatch blocks', () => assert.equal(check(row(a, j)).exitCode, 1));
test('unknown database migration blocks', () => assert.equal(check(row(a, h), row('20260103_unknown', j)).exitCode, 1));
test('unfinished blocks', () => assert.equal(check(row(a, h, { finished_at: null })).exitCode, 1));
test('rolled back blocks', () => assert.equal(check(row(a, h, { rolled_back_at: time })).exitCode, 1));
test('duplicates block', () => assert.equal(check(row(a, h), row(a, h)).exitCode, 1));
test('out of order blocks', () => assert.equal(check(row(b, j)).exitCode, 1));
test('wrong database rejects', () => assert.throws(() => assess(manifest, history(row(a, h)), 'postgres')));
test('empty history rejects', () => assert.throws(() => check()));
test('malformed checksum rejects', () => assert.throws(() => check(row(a, 'bad'))));
test('committed bytes used despite working tree edits', () => {
  const dir = mkdtempSync(join(tmpdir(), 'toolkit-migration-test-'));
  try {
    const git = (...args) => execFileSync('git', ['-C', dir, ...args], { stdio: ['ignore', 'pipe', 'pipe'] }).toString().trim();
    git('init', '-q'); git('config', 'user.name', 'Test'); git('config', 'user.email', 'test@example.invalid'); git('config', 'core.autocrlf', 'false');
    const folder = join(dir, 'prisma', 'migrations', a); mkdirSync(folder, { recursive: true });
    const file = join(folder, 'migration.sql'); const sql = 'SELECT 1;\n'; writeFileSync(file, sql); git('add', '.'); git('commit', '-qm', 'test');
    const commit = git('rev-parse', 'HEAD'); writeFileSync(file, 'SELECT 2;\r\n');
    assert.equal(committedManifest(dir, commit).migrations.get(a), createHash('sha256').update(sql).digest('hex'));
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
test('custom migration dir is honoured', () => {
  const dir = mkdtempSync(join(tmpdir(), 'toolkit-migration-dir-'));
  try {
    const git = (...args) => execFileSync('git', ['-C', dir, ...args], { stdio: ['ignore', 'pipe', 'pipe'] }).toString().trim();
    git('init', '-q'); git('config', 'user.name', 'Test'); git('config', 'user.email', 'test@example.invalid');
    const folder = join(dir, 'db', 'migrations', a); mkdirSync(folder, { recursive: true });
    writeFileSync(join(folder, 'migration.sql'), 'SELECT 1;\n'); git('add', '.'); git('commit', '-qm', 'test');
    const commit = git('rev-parse', 'HEAD');
    assert.equal(committedManifest(dir, commit, 'db/migrations').migrations.get(a), createHash('sha256').update('SELECT 1;\n').digest('hex'));
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
