// Runs only inside the Android app (Capacitor): asks for permission to show alerts and gives Firebase's token for this phone to the server.
// It sits in <body>, so it runs again after every boosted page change; the checks below make it register once per sign-in.
(function () {
  var cap = window.Capacitor, csrf = document.querySelector('meta[name=csrf-token]');
  if (!cap || !cap.isNativePlatform || !cap.isNativePlatform() || !csrf || window.__pushFor === csrf.content) return;
  var push = cap.Plugins && cap.Plugins.PushNotifications;
  if (!push) return;
  window.__pushFor = csrf.content;  // the CSRF token changes at every sign-in
  if (!window.__pushBound) {
    window.__pushBound = true;
    push.addListener('registration', function (t) {
      var current = document.querySelector('meta[name=csrf-token]');
      if (current) fetch('/notifications/device/', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': current.content }, body: JSON.stringify({ token: t.value }) });
    });
    push.addListener('pushNotificationActionPerformed', function (e) {
      var url = e.notification && e.notification.data && e.notification.data.url;
      if (url && url.charAt(0) === '/') location.href = url;  // only paths on this site
    });
  }
  push.requestPermissions().then(function (r) { if (r.receive === 'granted') push.register(); });
})();
