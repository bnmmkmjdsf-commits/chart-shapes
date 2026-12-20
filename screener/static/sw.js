// 通知を受け取るための裏方（サービスワーカー）。Firebase Cloud Messaging が送った通知を、ページを閉じていても出す。
// 通知の見出し・本文・押したときに開くページは、送る側（screener/news.py の push）が決める。
// Firebase の設定は、ページが登録するときに URL の c=… で渡す（ページと同じ firebase.json の中身）
importScripts("https://www.gstatic.com/firebasejs/10.12.2/firebase-app-compat.js");
importScripts("https://www.gstatic.com/firebasejs/10.12.2/firebase-messaging-compat.js");
try {
  firebase.initializeApp(JSON.parse(new URL(self.location.href).searchParams.get("c") || "{}"));
  firebase.messaging();
} catch (e) {}
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
