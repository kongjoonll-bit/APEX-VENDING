/* APEX PWA service worker */
const CACHE = 'apex-v2';
const PRECACHE = ['/store', '/static/manifest.webmanifest'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
  ).then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
      const copy = res.clone();
      caches.open(CACHE).then((c) => c.put(req, copy));
      return res;
    })));
    return;
  }
  e.respondWith(fetch(req).catch(() => caches.match(req)));
});

self.addEventListener('pushsubscriptionchange', function(event){
  event.waitUntil((async function(){
    try{
      var res = await fetch('/store/push/key', {credentials:'same-origin'});
      var kd = await res.json();
      if(!kd || !kd.key) return;
      var b = atob(kd.key.replace(/-/g,'+').replace(/_/g,'/'));
      var k = new Uint8Array(b.length);
      for (var i=0;i<b.length;i++) k[i] = b.charCodeAt(i);
      var sub = await self.registration.pushManager.subscribe({userVisibleOnly:true, applicationServerKey:k});
      await fetch('/store/push/subscribe', {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify(sub)});
    }catch(e){}
  })());
});

self.addEventListener('push', function(event){
  var d = {};
  try { d = event.data ? event.data.json() : {}; } catch(e) { d = {}; }
  var title = d.title || 'Apex로블쿠키';
  var body = d.body || '재입고 알림';
  event.waitUntil(self.registration.showNotification(title, {
    body: body,
    icon: '/app-icon.png?s=192',
    badge: '/app-icon.png?s=192',
    tag: d.tag || 'apex-' + Date.now(),
    data: { url: d.url || '/store/' },
    vibrate: [80, 40, 80],
    silent: false
  }));
});

self.addEventListener('notificationclick', function(event){
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || '/store/';
  event.waitUntil(clients.matchAll({type:'window', includeUncontrolled:true}).then(function(list){
    for (var i=0;i<list.length;i++){ if (list[i].url.indexOf('/store') >= 0){ list[i].focus(); return; } }
    return clients.openWindow(url);
  }));
});
