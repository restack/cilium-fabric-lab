# Cilium Fabric Lab tutorial

The public [tutorial](https://cilium.restack.tech/) uses Astro and Starlight. Node 24 and npm are enough to build it. Run from this directory.

```bash
npm ci
npm test
npm run build
npm run preview
```

Open the URL printed by Astro, normally `http://localhost:4321/`. Use `npm run dev` for live editing. Search uses the production Pagefind index, so test it in preview.

## Edit the right source

- Write lessons in `src/content/docs/{start,concepts,labs,operations}/`. Use site-relative Markdown links such as `/labs/gateway/`. Components use `withBase()`.
- Keep the home replay tied to the Gateway excerpt and the measured runs in [Verification Results](../docs/05-verification.md). The HTTP body identifies a cluster. The route table lists possible entry points. The internal Service probes bypass the public Gateway.
- Edit the reference guides and standalone architecture page in [docs/](../docs/). The sync step refreshes the ignored copies before each dev session and build. Run `npm run sync` to pick up upstream changes during development.
- The port explorer joins the plan, generated containerlab links and Cilium peers. Update [the plan](../lab/plan.yaml) and run `just lab gen` at the repository root when topology changes.
- `npm run build` checks rendered links, fragments, images, the search bundle and the standalone diagram. Publish only `dist/`. Keep raw runs, kubeconfigs and bootstrap credentials outside the public directory.

## Publish

[The Pages workflow](../.github/workflows/pages.yml) builds every pull request. Only pushes to `main` and manual runs on `main` can deploy. Select GitHub Actions as the Pages source. GitHub Pages serves `cilium.restack.tech`. The `SITE_URL` repository variable and the local build both use `https://cilium.restack.tech/`. Without the variable, the workflow builds for the default GitHub project URL, which also supports forks. For another URL, update the Pages domain and DNS separately, then set `SITE_URL` and rebuild. Use the same environment variable for local build and preview.

The site adapts the typography, theme and navigation of [RDMA Fabric Lab](https://github.com/ziwon/rdma-fabric-lab/tree/main/.site) under its [MIT license](public/rdma-fabric-lab-LICENSE.txt).
