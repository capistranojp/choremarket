// Runs in <head> before the page paints, so a dark-mode visitor never sees a white flash.
// Saved choice wins; otherwise follow the device setting. Storage can be blocked, so every access is guarded.
(function () {
  var t = null;
  try { t = localStorage.getItem("cm-theme"); } catch (e) {}
  if (t !== "light" && t !== "dark") t = window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.setAttribute("data-bs-theme", t);
})();
