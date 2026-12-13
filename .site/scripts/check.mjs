import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { parse } from 'parse5';
import { base, root, route, site, withBase } from './site.mjs';

const dist = new URL('../dist/', import.meta.url);
const pages = new Map();
const links = [];
const problems = [];

function visit(element, page, ids) {
  const attr = Object.fromEntries((element.attrs || []).map(({ name, value }) => [name, value]));
  if (attr.id) ids.add(attr.id);
  if (element.tagName === 'img' && !('alt' in attr)) problems.push(page + ' missing alt: ' + attr.src);
  for (const url of [attr.href, attr.src]) {
    if (url) links.push([page, url]);
  }
  for (const child of element.childNodes || []) visit(child, page, ids);
}

for (const file of readdirSync(dist, { recursive: true }).filter((f) => f.endsWith('.html'))) {
  const page = withBase('/' + file.replace(/index\.html$/, ''));
  const ids = new Set();
  pages.set(page, ids);
  visit(parse(readFileSync(new URL(file, dist), 'utf8')), page, ids);
}

const views = new Set(['ns', 'ew', 'iso', 'ctl', 'logic']);
let internal = 0;
for (const [page, href] of links) {
  const url = new URL(href, new URL(page, site));
  if (url.origin !== site.origin) continue;
  internal++;
  const target = decodeURIComponent(url.pathname);
  const fragment = decodeURIComponent(url.hash.slice(1));
  const local = target.slice(base.length + 1);
  if (!target.startsWith(base + '/') ||
      (!pages.has(target) && (target.endsWith('/') || !existsSync(new URL(local, dist))))) {
    problems.push(page + ' → ' + href);
  } else if (fragment && pages.has(target) && !pages.get(target).has(fragment) &&
             !(local === 'architecture.html' && views.has(fragment))) {
    problems.push(page + ' → ' + href);
  }
}
for (const file of readdirSync(root + 'docs').filter((f) => f.endsWith('.md'))) {
  assert(pages.has(withBase(route(file))), 'Missing reference for ' + file);
}
for (const url of ['/', '/start/architecture/', '/start/plan/', '/labs/gateway/', '/labs/cluster-outage/']) {
  assert(pages.has(withBase(url)), 'Missing lesson ' + url);
}
assert(readFileSync(new URL('architecture.html', dist)).equals(readFileSync(root + 'docs/architecture.html')));
assert(existsSync(new URL('pagefind/pagefind.js', dist)), 'Search index missing');
assert.deepEqual([...new Set(problems)], [], 'Unresolved links or image descriptions');
console.log(`Verified ${pages.size} HTML files, ${internal} internal references, search and architecture.html`);
