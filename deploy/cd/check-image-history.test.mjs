import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
const sha = 'a'.repeat(40), hash = 'b'.repeat(64);
function run({ pending = false, stale = false, wrong = false, changed = false } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'toolkit-image-'));
  try {
    const manifest = { commit: sha, migrations: [['20260101_initial', hash], ...(pending ? [['20260102_next', hash]] : [])] };
    const history = { database: 'postgres', captured_at: new Date(Date.now() - (stale ? 600000 : 0)).toISOString(), migrations: [{ migration_name: '20260101_initial', checksum: changed ? 'c'.repeat(64) : hash, finished_at: new Date().toISOString(), rolled_back_at: null }] };
    writeFileSync(join(dir, 'm.json'), JSON.stringify(manifest));
    writeFileSync(join(dir, 'h.json'), JSON.stringify(history));
    return spawnSync(process.execPath, [new URL('./check-image-history.mjs', import.meta.url), join(dir, 'm.json'), join(dir, 'h.json'), wrong ? 'd'.repeat(40) : sha, 'postgres'].map(x => x instanceof URL ? decodeURIComponent(x.pathname).replace(/^\/(?=[A-Za-z]:)/, '') : x), { encoding: 'utf8' }).status;
  } finally { rmSync(dir, { recursive: true, force: true }); }
}
test('exact manifest passes', () => assert.equal(run(), 0));
test('pending migrations require approval', () => assert.equal(run({ pending: true }), 2));
test('stale history blocks', () => assert.equal(run({ stale: true }), 1));
test('wrong revision blocks', () => assert.equal(run({ wrong: true }), 1));
test('changed checksum blocks', () => assert.equal(run({ changed: true }), 1));
