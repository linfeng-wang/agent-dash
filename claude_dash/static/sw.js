// Shows alerts, even when the page is closed.
self.addEventListener("push", (event) => {
  const { title, body, run, work } = event.data.json();
  // Background work that has ended looks different from an agent that needs you: its own icon,
  // its own mark in the phone's status bar, one buzz, and its own place in the list of alerts.
  event.waitUntil(self.registration.showNotification(title, work ? {
    body, tag: `work:${work}`, renotify: true, data: { run, work }, icon: "/static/icon-work-192.png",
    badge: "/static/badge-work-96.png", vibrate: [80],
  } : {
    body, tag: run || "claude-dash", renotify: true, data: { run }, icon: "/static/icon-192.png",
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { run, work } = event.notification.data;
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (!pages.length) return self.clients.openWindow(run ? `/#run=${run}` : "/");
    const page = await pages[0].focus();
    page.postMessage({ run, work });
  })());
});
