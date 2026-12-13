import { unified } from '@astrojs/markdown-remark';
import sitemap from '@astrojs/sitemap';
import starlight from '@astrojs/starlight';
import { defineConfig } from 'astro/config';
import imageZoom from 'starlight-image-zoom';
import sidebarTopics from 'starlight-sidebar-topics';
import { base, remarkLinks, repo, site } from './scripts/site.mjs';

const topics = [
  ['start', 'Start', 'rocket'],
  ['concepts', 'Concepts', 'open-book'],
  ['labs', 'Labs', 'laptop'],
  ['operations', 'Operations', 'seti:folder'],
  ['reference', 'Reference', 'document'],
].map(([directory, label, icon]) => ({
  label, icon, link: '/' + directory + '/', items: [{ autogenerate: { directory } }],
}));

export default defineConfig({
  site: site.origin,
  base: base || '/',
  trailingSlash: 'always',
  markdown: { processor: unified({ remarkPlugins: [remarkLinks] }) },
  integrations: [
    sitemap(),
    starlight({
      title: 'Cilium Fabric Lab',
      description: 'Build a three-cluster Kubernetes fabric on one Linux host and follow requests through Cilium, BGP and EVPN.',
      favicon: '/favicon.svg',
      customCss: ['./src/styles/site.css'],
      routeMiddleware: './src/route-data.ts',
      components: {
        Hero: './src/components/Hero.astro',
        SiteTitle: './src/components/SiteTitle.astro',
        ThemeProvider: './src/components/ThemeProvider.astro',
        ThemeSelect: './src/components/ThemeSelect.astro',
      },
      social: [{ icon: 'github', label: 'GitHub', href: repo }],
      plugins: [imageZoom(), sidebarTopics(topics, { exclude: ['/'] })],
    }),
  ],
});
