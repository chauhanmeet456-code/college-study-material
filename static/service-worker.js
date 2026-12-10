'use strict';

const STATIC_CACHE = 'studyhub-static-v4';
const PRECACHE_URLS = [
  '/static/offline.html',
  '/static/css/cookie-consent.css',
  '/static/js/studyhub.js',
  '/static/js/pwa.js',
  '/static/js/push-notifications.js',
  '/static/favicons/favicon.svg',
  '/static/images/og-studyhub.png'
];

function isCacheableStatic(url) {
  return url.pathname.startsWith('/static/')
    && !url.pathname.includes('/uploads/')
    && /\.(css|js|png|svg|webp|woff2?)$/i.test(url.pathname);
}

function isPublicNavigation(url) {
  const path = url.pathname;
  return [
    '/',
    '/subjects',
    '/notes',
    '/assignments',
    '/books',
    '/practicals',
    '/question-papers',
    '/important-questions',
    '/syllabus',
    '/search',
    '/explore',
    '/about',
    '/contact',
    '/cookie-policy',
    '/privacy-policy',
    '/terms-of-service'
  ].includes(path)
    || /^\/subject\/\d+$/.test(path)
    || /^\/material\/\d+$/.test(path);
}

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(STATIC_CACHE);
    await cache.addAll(PRECACHE_URLS);
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const cacheNames = await caches.keys();
    await Promise.all(cacheNames
      .filter(name => name.startsWith('studyhub-') && name !== STATIC_CACHE)
      .map(name => caches.delete(name)));
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // 1. Static asset caching (CSS, JS, WebP, SVG, PNG)
  if (isCacheableStatic(url)) {
    event.respondWith((async () => {
      const cache = await caches.open(STATIC_CACHE);
      const version = url.searchParams.get('v');
      const cacheKey = url.origin + url.pathname
        + (version ? '?v=' + encodeURIComponent(version) : '');
      const cached = await cache.match(cacheKey);
      const isUnversionedScriptOrStyle = !version && /\.(css|js)$/i.test(url.pathname);
      const update = fetch(request).then(response => {
        const cacheControl = response.headers.get('Cache-Control') || '';
        if (
          response.ok
          && response.type === 'basic'
          && !/\b(private|no-store)\b/i.test(cacheControl)
        ) {
          cache.put(cacheKey, response.clone());
        } else if (response.status === 404) {
          cache.delete(cacheKey);
        }
        return response;
      }).catch(() => cached);

      if (isUnversionedScriptOrStyle) {
        return update;
      }
      return cached || update;
    })());
    return;
  }

  // 2. Navigation requests: Network-first with offline fallback
  // Covers public pages, student auth/portal, and admin portal.
  // Sensitive/authenticated HTML responses are NEVER cached in CacheStorage.
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(async () => {
      const offlinePage = await caches.match('/static/offline.html');
      return offlinePage || new Response('You are offline.', {
        status: 503,
        headers: {
          'Content-Type': 'text/plain; charset=utf-8',
          'Cache-Control': 'no-store'
        }
      });
    }));
  }
});

function sanitizeNotificationTargetUrl(rawUrl) {
  try {
    const base = self.location.origin;
    const candidate = typeof rawUrl === 'string' && rawUrl.trim() ? rawUrl.trim() : '/';
    if (candidate.startsWith('//')) {
      return base + '/';
    }
    const parsed = new URL(candidate, base);
    if (parsed.origin !== base) {
      return base + '/';
    }
    return parsed.href;
  } catch (_err) {
    return self.location.origin + '/';
  }
}

self.addEventListener('push', event => {
  event.waitUntil((async () => {
    let payload = {};
    if (event.data) {
      try {
        payload = event.data.json();
      } catch (_err) {
        try {
          payload = { body: event.data.text() };
        } catch (_ignored) {
          payload = {};
        }
      }
    }

    const title = (typeof payload.title === 'string' && payload.title.trim())
      ? payload.title.trim().slice(0, 120)
      : 'StudyHub Update';
    const body = (typeof payload.body === 'string' && payload.body.trim())
      ? payload.body.trim().slice(0, 240)
      : 'New academic resources are available on StudyHub.';
    const targetUrl = sanitizeNotificationTargetUrl(
      (payload.data && payload.data.url) || payload.url || '/'
    );
    const icon = sanitizeNotificationTargetUrl(payload.icon || '/static/images/og-studyhub.png');
    const badge = sanitizeNotificationTargetUrl(payload.badge || '/static/favicons/favicon.svg');

    const options = {
      body: body,
      icon: icon,
      badge: badge,
      data: { url: targetUrl }
    };
    if (typeof payload.tag === 'string' && payload.tag.trim()) {
      options.tag = payload.tag.trim().slice(0, 80);
    }

    await self.registration.showNotification(title, options);
  })());
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const rawUrl = event.notification && event.notification.data
    ? event.notification.data.url
    : '/';
  const targetUrl = sanitizeNotificationTargetUrl(rawUrl);

  event.waitUntil((async () => {
    const windowClients = await self.clients.matchAll({
      type: 'window',
      includeUncontrolled: true
    });
    for (const client of windowClients) {
      try {
        if (client.url === targetUrl && 'focus' in client) {
          return await client.focus();
        }
      } catch (_err) {}
    }
    for (const client of windowClients) {
      try {
        const parsedClient = new URL(client.url);
        if (parsedClient.origin === self.location.origin && 'focus' in client) {
          if (typeof client.navigate === 'function') {
            await client.navigate(targetUrl);
          }
          return await client.focus();
        }
      } catch (_err) {}
    }
    if (self.clients.openWindow) {
      return await self.clients.openWindow(targetUrl);
    }
    return null;
  })());
});

self.addEventListener('notificationclose', _event => {
  // Handled cleanly without blocking service worker lifecycle.
});
