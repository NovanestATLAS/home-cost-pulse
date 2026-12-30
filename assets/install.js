// "Install app" button in the header ([data-install], hidden until it can work).
// Chrome, Edge and Samsung Internet (Android, Windows, macOS, ChromeOS): the browser's own install prompt.
// iPhone and iPad: a short panel with the Share > Add to Home Screen steps, since iOS has no prompt.
// Hidden when the site is already opened as the installed app.
(function () {
  'use strict';
  var btn = document.querySelector('[data-install]');
  if ('serviceWorker' in navigator && btn) {
    navigator.serviceWorker.register(btn.getAttribute('data-sw'), { updateViaCache: 'none' }).catch(function () {});
  }
  var installed = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  if (!btn || installed) return;
  var ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var ask = null, box = null;
  window.addEventListener('beforeinstallprompt', function (e) { e.preventDefault(); ask = e; btn.hidden = false; });
  window.addEventListener('appinstalled', function () { ask = null; btn.hidden = true; });
  if (ios) btn.hidden = false;
  btn.addEventListener('click', function () {
    if (ask) {
      var a = ask; ask = null;
      a.prompt();
      a.userChoice.then(function (c) { if (c.outcome === 'accepted') btn.hidden = true; });
      return;
    }
    if (!ios) return;
    if (!box) {
      box = document.createElement('dialog');
      box.className = 'install-steps';
      box.setAttribute('aria-labelledby', 'install-steps-title');
      box.innerHTML = '<h2 id="install-steps-title">Add Home Cost Pulse to your Home Screen</h2><ol>' +
        '<li>Tap the <b>Share</b> button (the square with an arrow) in Safari\u2019s toolbar.</li>' +
        '<li>Scroll down and tap <b>Add to Home Screen</b>.</li>' +
        '<li>Tap <b>Add</b>. Home Cost Pulse then opens from its own icon, like an app.</li></ol>' +
        '<button type="button" >Close</button>';
      box.addEventListener('click', function (e) { if (e.target === box || e.target.closest('button')) box.close(); });
      box.addEventListener('close', function () { btn.focus(); });
      document.body.appendChild(box);
    }
    box.showModal();
  });
})();
