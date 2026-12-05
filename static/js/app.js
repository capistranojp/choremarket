// All of the site's own scripting lives in this one file (no inline scripts), so the Content-Security-Policy can forbid them.
// Page changes swap only the body, so listeners are attached to document and pages are set up on "htmx:load".
(function () {
  var root = document.documentElement;

  // A thin bar runs across the top while a page loads (the free host can take a minute to wake up).
  document.addEventListener("htmx:beforeRequest", function (e) {
    var el = e.detail.elt;
    // Self-refreshing lists (data-poll) skip a round when the tab is hidden or the person is typing inside them.
    if (el && el.hasAttribute && el.hasAttribute("data-poll") && (document.hidden || el.querySelector(":focus"))) { e.preventDefault(); return; }
    if (e.detail.requestConfig && e.detail.requestConfig.boosted) root.classList.add("cm-loading");
  });
  document.addEventListener("htmx:afterRequest", function () { root.classList.remove("cm-loading"); });

  // Dark mode: the head script theme.js sets the first value; this button flips it and remembers the choice on this device.
  function syncTheme() { var dark = root.getAttribute("data-bs-theme") === "dark"; document.querySelectorAll("[data-theme-toggle]").forEach(function (b) { b.setAttribute("aria-pressed", dark); }); }
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-theme-toggle]")) return;
    var next = root.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-bs-theme", next);
    try { localStorage.setItem("cm-theme", next); } catch (err) {}
    syncTheme();
  });
  document.addEventListener("htmx:load", syncTheme);

  // Bell, message counts and pop-ups for signed-in people. URLs come from #cm-config, which only exists when signed in.
  var timer = null;
  function cfg(name) { var c = document.getElementById("cm-config"); return c ? c.dataset[name] : ""; }
  function badge(name, n) { document.querySelectorAll('[data-badge="' + name + '"]').forEach(function (e) { e.textContent = n > 99 ? "99+" : n; e.hidden = !n; }); }
  function poll() {
    if (document.hidden || !cfg("live")) return;
    fetch(cfg("live"), { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) { if (d) { badge("notif", d.notifications); badge("chat", d.chat); } }).catch(function () {});
  }
  function load() { if (window.htmx && document.getElementById("notif-body") && cfg("panel")) htmx.ajax("GET", cfg("panel"), { target: "#notif-body", swap: "innerHTML" }); }
  function closePop() {
    var pop = document.getElementById("cm-notif");
    if (!pop || pop.hidden) return;
    pop.hidden = true; clearInterval(timer); badge("notif", 0); // optimistic: the server call below only records it
    var tok = document.querySelector('meta[name="csrf-token"]');
    fetch(cfg("read"), { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": tok ? tok.content : "" } }).then(function () { badge("notif", 0); });
    var b = document.querySelector("[data-pop]"); if (b) b.setAttribute("aria-expanded", "false");
  }
  function closeSide() { var s = document.getElementById("cm-side"); if (s) s.classList.remove("open"); }

  document.addEventListener("click", function (e) {
    var t = e.target.closest("[data-pop]");
    if (t) { var pop = document.getElementById("cm-notif"); if (pop.hidden) { pop.hidden = false; t.setAttribute("aria-expanded", "true"); load(); timer = setInterval(load, 6000); } else closePop(); return; }
    if (e.target.closest("[data-readall]")) { e.preventDefault(); closePop(); return; }
    if (!e.target.closest("#cm-notif")) closePop();
    if (e.target.closest("[data-open-side]")) document.getElementById("cm-side").classList.add("open");
    else if (e.target.closest("[data-close-side]") || e.target.closest("#cm-side a")) closeSide();
    var back = e.target.closest("[data-back]");
    if (back) { if (history.length > 1) history.back(); else location.href = back.dataset.home || "/"; }
    if (e.target.closest("[data-print]")) window.print();
    var loc = e.target.closest("#locate");
    if (loc && document.getElementById("locate-note")) locateForSearch(loc);
  });
  // Cookie notice: shown until dismissed once (remembered in this browser; if storage is blocked it just shows again).
  function cookieBar() { var bar = document.getElementById("cm-cookie"), seen = false; try { seen = localStorage.getItem("cm-cookie") === "1"; } catch (e) {} if (bar) bar.hidden = seen; }
  document.addEventListener("click", function (e) { if (e.target.closest("[data-cookie-ok]")) { try { localStorage.setItem("cm-cookie", "1"); } catch (x) {} document.getElementById("cm-cookie").hidden = true; } });
  document.addEventListener("htmx:load", cookieBar);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { closePop(); closeSide(); } });
  // Forms with data-confirm ask first (replaces inline onsubmit handlers).
  document.addEventListener("submit", function (e) { var q = e.target.dataset && e.target.dataset.confirm; if (q && !confirm(q)) e.preventDefault(); });
  setInterval(poll, 8000);
  document.addEventListener("visibilitychange", poll);

  // Search page: "use my location".
  function locateForSearch(btn) {
    var note = document.getElementById("locate-note");
    if (!navigator.geolocation) { note.textContent = "Your browser cannot share a location."; return; }
    navigator.geolocation.getCurrentPosition(function (p) {
      document.getElementById("lat").value = p.coords.latitude.toFixed(4);
      document.getElementById("lng").value = p.coords.longitude.toFixed(4);
      btn.title = "Location set. Update it"; btn.setAttribute("aria-label", btn.title);
      btn.className = "btn btn-primary w-100"; btn.firstElementChild.className = "bi bi-geo-alt-fill";
      htmx.trigger(btn.form, "change");
    }, function () { note.textContent = "We could not get your location. Check your browser permission."; });
  }

  // Profile and job-post forms: pick a rounded pin on the map.
  function initMap(el) {
    if (el.dataset.ready || !window.L) return;
    el.dataset.ready = "1";
    var lat = document.getElementById("id_latitude"), lng = document.getElementById("id_longitude");
    var has = lat.value !== "" && lng.value !== "";
    var map = L.map(el).setView(has ? [+lat.value, +lng.value] : [14.5995, 120.9842], has ? 13 : 10), pin = null;
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "&copy; OpenStreetMap contributors" }).addTo(map);
    function place(a, b) { lat.value = a.toFixed(2); lng.value = b.toFixed(2); if (pin) pin.setLatLng([a, b]); else pin = L.marker([a, b]).addTo(map); }
    if (has) place(+lat.value, +lng.value);
    map.on("click", function (e) { place(e.latlng.lat, e.latlng.lng); });
    var clear = document.getElementById("clear");
    if (clear) clear.onclick = function () { lat.value = lng.value = ""; if (pin) { map.removeLayer(pin); pin = null; } };
    document.getElementById("locate").onclick = function () {
      navigator.geolocation && navigator.geolocation.getCurrentPosition(function (p) { place(p.coords.latitude, p.coords.longitude); map.setView([p.coords.latitude, p.coords.longitude], 13); });
    };
  }

  // Chat thread: start at the newest message and stay there unless the person scrolled up to read.
  function initChat(box) {
    if (box.dataset.ready) return;
    box.dataset.ready = "1";
    box.scrollTop = box.scrollHeight;
    box.addEventListener("htmx:beforeSwap", function () { box.dataset.stick = (box.scrollHeight - box.scrollTop - box.clientHeight < 80) ? "1" : ""; });
    box.addEventListener("htmx:afterSwap", function () { if (box.dataset.stick) box.scrollTop = box.scrollHeight; });
  }

  document.addEventListener("htmx:load", function () {
    var map = document.getElementById("map"); if (map) initMap(map);
    var box = document.getElementById("messages"); if (box) initChat(box);
  });
  // Leaflet is loaded by the page with a <script src>; start the map once it has arrived.
  document.addEventListener("load", function (e) { if (e.target.tagName === "SCRIPT" && /leaflet/.test(e.target.src)) { var m = document.getElementById("map"); if (m) initMap(m); } }, true);
})();
