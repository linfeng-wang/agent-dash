// Shows alerts, even when the page is closed.
self.addEventListener("push", (event) => {
  const { title, body, run } = event.data.json();
  event.waitUntil(self.registration.showNotification(title, {
    body, tag: run || "claude-dash", renotify: true, data: { run }, icon: "/static/icon-192.png",
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { run } = event.notification.data;
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (!pages.length) return self.clients.openWindow(run ? `/#run=${run}` : "/");
    const page = await pages[0].focus();
    page.postMessage({ run });
  })());
});
