import { existsSync, statSync } from 'node:fs';
import { posix } from 'node:path';
import { fileURLToPath } from 'node:url';

export const root = fileURLToPath(new URL('../../', import.meta.url));
export const repo = 'https://github.com/restack/cilium-fabric-lab';
const publicSite = 'https://cilium.restack.tech/';
export const site = new URL(process.env.SITE_URL || publicSite);
export const base = site.pathname.replace(/\/+$/, '');

export function withBase(url, prefix = base) {
  if (!url.startsWith('/') || url.startsWith('//') || url.startsWith(prefix + '/')) return url;
  return prefix + url;
}

// Starlight handles its own navigation. Markdown links in lessons are site-relative.
export function remarkLinks() {
  function walk(node) {
    if (['link', 'definition', 'image'].includes(node.type)) node.url = withBase(node.url);
    node.children?.forEach(walk);
  }
  return walk;
}

export function route(file) {
  return file === 'README.md' ? '/reference/' : '/reference/' + file.replace(/^\d+-|\.md$/g, '') + '/';
}

export function docLink(url) {
  if (url.startsWith(publicSite)) return url.slice(publicSite.length - 1);
  if (/^(?:#|https?:)/.test(url)) return url;
  const [path, fragment] = url.split('#');
  const hash = fragment ? '#' + fragment : '';
  const file = posix.normalize('docs/' + path);
  if (file.startsWith('../') || !existsSync(root + file)) throw Error('Unknown source link ' + url);
  if (file === 'README.md') return fragment === 'quick-start' ? '/start/quick-start/' : '/';
  if (file === 'docs/architecture.html') return '/architecture.html' + hash;
  if (file.startsWith('docs/') && file.endsWith('.md')) return route(file.slice(5)) + hash;
  if (file.startsWith('docs/images/') && file.endsWith('.svg')) return '/figures/' + posix.basename(file);
  return repo + (statSync(root + file).isDirectory() ? '/tree/main/' : '/blob/main/') + file + hash;
}

export function reference(file, text, order) {
  const [heading, ...lines] = text.trimEnd().split('\n');
  if (!heading.startsWith('# ')) throw Error('Missing title in ' + file);
  let inCode = false;
  const body = lines.map((line) => {
    if (line.trimStart().startsWith('```')) inCode = !inCode;
    if (inCode) return line;
    return line.replace(/\]\(([^)]+)\)/g, (_, url) => '](' + docLink(url) + ')');
  }).join('\n');
  return [
    '---', 'title: ' + JSON.stringify(heading.slice(2)), 'sidebar:', '  order: ' + order,
    '---', '', '[View source on GitHub](' + repo + '/blob/main/docs/' + file + ')', body, '',
  ].join('\n');
}
