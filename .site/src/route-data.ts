import { defineRouteMiddleware } from '@astrojs/starlight/route-data';

export const onRequest = defineRouteMiddleware(({ url, locals }) => {
  // GitHub Pages serves the error document at the missing URL, never at /404/.
  if (url.pathname.endsWith('/404/') || url.pathname.endsWith('/404.html')) {
    const route = locals.starlightRoute;
    route.head = route.head.filter(({ attrs }) =>
      attrs?.rel !== 'canonical' && attrs?.property !== 'og:url'
    );
    route.head.push({ tag: 'meta', attrs: { name: 'robots', content: 'noindex' } });
  }
});
