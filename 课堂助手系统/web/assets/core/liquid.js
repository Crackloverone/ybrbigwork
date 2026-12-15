/* 液态玻璃 · 主题与氛围光
   主题必须在页面渲染出来之前应用（见各页 <head> 里的内联脚本），这里只负责切换与保存。 */
(function () {
  var KEY = "classroom.theme";

  function apply(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    var btn = document.getElementById("theme-toggle");
    if (btn) {
      btn.setAttribute("aria-label", theme === "dark" ? "切换到浅色主题" : "切换到深色主题");
      btn.textContent = theme === "dark" ? "☀" : "☾";
    }
  }

  function current() {
    return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  window.LiquidTheme = {
    apply: apply,
    toggle: function () {
      var next = current() === "dark" ? "light" : "dark";
      try { localStorage.setItem(KEY, next); } catch (e) {}
      apply(next);
    },
    init: function () { apply(current()); }
  };

  document.addEventListener("DOMContentLoaded", function () {
    LiquidTheme.init();

    var btn = document.getElementById("theme-toggle");
    if (btn) btn.addEventListener("click", LiquidTheme.toggle);

    // 第二团氛围光跟鼠标，带延迟像"光在追着手"；缩到最小化动效时不动
    var a2 = document.querySelector(".ambient .a2");
    if (a2 && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      var raf = 0, tx = 0, ty = 0, cx = 0, cy = 0;
      window.addEventListener("mousemove", function (e) {
        tx = e.clientX; ty = e.clientY;
        if (!raf) raf = requestAnimationFrame(step);
      });
      function step() {
        cx += (tx - cx) * 0.06;
        cy += (ty - cy) * 0.06;
        a2.style.transform = "translate3d(" + (cx * 0.16 - a2.offsetWidth * 0.5) + "px," +
          (cy * 0.16 - a2.offsetHeight * 0.5) + "px,0)";
        raf = Math.abs(tx - cx) > 0.5 || Math.abs(ty - cy) > 0.5 ? requestAnimationFrame(step) : 0;
      }
    }
  });
})();
