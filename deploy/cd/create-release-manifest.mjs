// Generate the release manifest that the Dockerfile copies into both the
// runner and the migrator images. Run in CI before the Docker build.
// Paths are configurable via env; defaults match this toolkit's layout.
//   MIGRATION_DIR  default "prisma/migrations"
//   CD_DIR         default "deploy/cd"
//   MANIFEST_OUT   default "deploy/cd/release-manifest.json"
import { committedManifest } from './migration-preflight.mjs';
import { execFileSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';

const cdDir = process.env.CD_DIR || 'deploy/cd';
const out = process.env.MANIFEST_OUT || `${cdDir}/release-manifest.json`;
const commit = execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
const { migrations } = committedManifest(process.cwd(), commit);
// Include committed file identities to compare against the last actually deployed release.
const entries = execFileSync('git', ['ls-tree', '-r', '-z', commit], { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 }).split('\0').filter(Boolean);
const tree = Object.fromEntries(entries.map(e => {
  const t = e.indexOf('\t');
  const [mode, type, hash] = e.slice(0, t).split(' ');
  if (type !== 'blob') throw Error('Unsupported tree entry');
  return [e.slice(t + 1), mode + ':' + hash];
}));
let approvals = {};
if (Object.hasOwn(tree, `${cdDir}/migration-approvals.json`)) approvals = JSON.parse(execFileSync('git', ['show', commit + `:${cdDir}/migration-approvals.json`], { encoding: 'utf8' }));
let applicationReview = [];
if (Object.hasOwn(tree, `${cdDir}/application-review.json`)) applicationReview = JSON.parse(execFileSync('git', ['show', commit + `:${cdDir}/application-review.json`], { encoding: 'utf8' }));
writeFileSync(out, JSON.stringify({ commit, migrations: [...migrations], tree, approvals, applicationReview }, null, 2) + '\n');
console.log(`manifest OK: ${commit} ${migrations.size} migrations -> ${out}`);
