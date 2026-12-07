import { readFileSync } from 'node:fs';
import { assess } from './migration-preflight.mjs';
try {
  const [manifestPath, historyPath, sha, db] = process.argv.slice(2);
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  if (!/^[a-f0-9]{40}$/.test(sha) || manifest.commit !== sha || !Array.isArray(manifest.migrations) || !manifest.migrations.length) throw Error('Invalid release manifest');
  const migrations = new Map(manifest.migrations);
  if (migrations.size !== manifest.migrations.length || [...migrations].some(([n, h]) => !(/^[0-9][A-Za-z0-9_-]*$/.test(n) && /^[a-f0-9]{64}$/.test(h)))) throw Error('Invalid manifest entry');
  const history = JSON.parse(readFileSync(historyPath, 'utf8'));
  const age = Date.now() - Date.parse(history.captured_at);
  if (!Number.isFinite(age) || age < -60000 || age > 300000) throw Error('History export is stale');
  const result = assess({ commit: sha, migrations }, history, db);
  console.log(JSON.stringify(result, null, 2));
  process.exitCode = result.exitCode;
} catch (e) { console.error(e.message); process.exitCode = 1; }
