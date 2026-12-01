/* Intervyx — theme switch for the Admin panel and Organization portal.
   Load this in <head> (blocking) so the right theme is set before first paint.
   Uses the same key and attribute as the main site: localStorage "hv-theme" + <html data-theme="dark">. */
   (function () {
    var KEY = 'hv-theme';
    var root = document.documentElement;
    var META = { light: '#F5F6FA', dark: '#081226' };
  
    function stored() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
    function current() {
      var s = stored();
      if (s === 'dark' || s === 'light') return s;
      return (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
    }
    function apply(theme) {
      if (theme === 'dark') root.setAttribute('data-theme', 'dark'); else root.removeAttribute('data-theme');
      var m = document.querySelector('meta[name="theme-color"]');
      if (m) m.setAttribute('content', META[theme]);
      var label = theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme';
      var btns = document.querySelectorAll('.theme-toggle');
      for (var i = 0; i < btns.length; i++) { btns[i].setAttribute('aria-label', label); btns[i].setAttribute('title', label); }
    }
    function set(theme) {
      try { localStorage.setItem(KEY, theme); } catch (e) {}
      apply(theme);
    }
  
    apply(current());   // before first paint
  
    window.PortalTheme = {
      get: function () { return root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light'; },
      set: set,
      toggle: function () { set(window.PortalTheme.get() === 'dark' ? 'light' : 'dark'); }
    };
  
    document.addEventListener('DOMContentLoaded', function () { apply(window.PortalTheme.get()); });
    // keep other open tabs (and the main site) in step
    window.addEventListener('storage', function (e) { if (e.key === KEY) apply(current()); });
    // follow the OS only while the person hasn't picked a theme themselves
    if (window.matchMedia) {
      var mq = window.matchMedia('(prefers-color-scheme: dark)');
      var onChange = function () { if (!stored()) apply(current()); };
      if (mq.addEventListener) mq.addEventListener('change', onChange); else if (mq.addListener) mq.addListener(onChange);
    }
  })();