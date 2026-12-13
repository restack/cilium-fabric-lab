import { inventory } from './inventory.mjs';
import { copyFileSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { reference, root, route } from './site.mjs';

const docs = root + 'docs/';
const out = 'src/content/docs';
const figures = 'public/figures';
for (const dir of [out + '/reference', figures]) {
  rmSync(dir, { recursive: true, force: true });
  mkdirSync(dir, { recursive: true });
}

// Keep the standalone page usable outside the tutorial. Never publish the checkout.
copyFileSync(docs + 'architecture.html', 'public/architecture.html');
for (const file of readdirSync(docs + 'images').filter((f) => f.endsWith('.svg'))) {
  copyFileSync(docs + 'images/' + file, figures + '/' + file);
}
copyFileSync(root + 'assets/readme/timeouts.svg', figures + '/timeouts.svg');
const files = ['README.md', ...readdirSync(docs).filter((f) => /^\d+-.*\.md$/.test(f)).sort()];
for (const [i, file] of files.entries()) {
  const output = file === 'README.md' ? '/reference/index' : route(file).slice(0, -1);
  writeFileSync(out + output + '.md', reference(file, readFileSync(docs + file, 'utf8'), i + 1));
}

mkdirSync('src/generated', { recursive: true });
writeFileSync('src/generated/inventory.json', JSON.stringify(inventory(), null, 2));
