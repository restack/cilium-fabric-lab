# Cilium Fabric Lab tutorial

The public [tutorial](https://restack.github.io/cilium-fabric-lab/) uses Astro and Starlight. Node 24 and npm are enough to build it. Run from this directory.

```bash
npm ci
npm test
npm run build
npm run preview
```

Open the project path printed by Astro, normally `http://localhost:4321/cilium-fabric-lab/`. Use `npm run dev` for live editing. Search uses the production Pagefind index, so test it in preview.

## Edit the right source

- Write lessons in `src/content/docs/{start,concepts,labs,operations}/`. Use site-relative Markdown links such as `/labs/gateway/`. Components use `withBase()`.
- Edit the reference guides and standalone architecture page in [docs/](../docs/). The sync step refreshes the ignored copies before each dev session and build. Run `npm run sync` to pick up upstream changes during development.
- The port explorer joins the plan, generated containerlab links and Cilium peers. Update [the plan](../lab/plan.yaml) and run `just lab gen` at the repository root when topology changes.
- `npm run build` checks rendered links, fragments, images, the search bundle and the standalone diagram. Publish only `dist/`. Keep raw runs, kubeconfigs and bootstrap credentials outside the public directory.

## Publish

[The Pages workflow](../.github/workflows/pages.yml) builds every pull request. Only pushes to `main` and manual runs on `main` can deploy. Select GitHub Actions as the Pages source. The workflow defaults to the repository's project URL. For another base URL, set the `SITE_URL` repository variable and rebuild. Use the same environment variable for local build and preview.

The site adapts the typography, theme and navigation of [RDMA Fabric Lab](https://github.com/ziwon/rdma-fabric-lab/tree/main/.site) under its [MIT license](public/rdma-fabric-lab-LICENSE.txt).
