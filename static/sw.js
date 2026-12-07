self.addEventListener("push", (event) => {
  event.waitUntil((async () => {
    let data = {};
    try {
      data = event.data ? event.data.json() : {};
    } catch (_) { /* show fallback below */ }
    const title = typeof data.title === "string" ? data.title : "torr.do";
    const body = typeof data.body === "string" ? data.body : "";
    const tag = typeof data.tag === "string" ? data.tag : undefined;
    await self.registration.showNotification(title, { body, tag, icon: "icon.png" });
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of all) {
      if ("focus" in client) {
        await client.focus();
        return;
      }
    }
    if (self.clients.openWindow) await self.clients.openWindow(self.registration.scope);
  })());
});