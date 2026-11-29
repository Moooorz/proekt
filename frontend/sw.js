const CACHE_NAME = 'faceaccess-v3';
const urlsToCache = [
    '/',
    '/index.html',
    '/login.html',
    '/camera.html',
    '/attendance.html',
    '/people.html',
    '/reports.html',
    '/analytics.html',
    '/settings.html',
    '/notifications.html',
    '/profile.html',
    '/404.html',
    '/css/style.css',
    '/css/dark-theme.css',
    '/css/animations.css',
    '/js/main.js',
    '/js/utils.js',
    '/js/charts.js',
    '/js/camera.js',
    '/js/notifications.js',
    '/js/theme.js'
];

self.addEventListener('install', event => {
    event.waitUntil(
        caches.open(CACHE_NAME).then(cache => cache.addAll(urlsToCache))
    );
});

self.addEventListener('fetch', event => {
    event.respondWith(
        caches.match(event.request).then(response => response || fetch(event.request))
    );
});

self.addEventListener('activate', event => {
    event.waitUntil(
        caches.keys().then(cacheNames => {
            return Promise.all(
                cacheNames.filter(cacheName => cacheName !== CACHE_NAME)
                    .map(cacheName => caches.delete(cacheName))
            );
        })
    );
});