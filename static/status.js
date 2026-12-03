/* Dashboard auto-refresh (replaces <meta http-equiv="refresh">, kept in <noscript>):
   reload every 60 s, but not while the "What's new" dialog is open. */
(function () {
  "use strict";
  setInterval(function () {
    if (!document.querySelector("#wn-dlg[open]")) location.reload();
  }, 60000);
})();
