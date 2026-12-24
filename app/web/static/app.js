// Копирование текста/ссылок по кнопкам с data-copy-* атрибутами.
(function () {
  "use strict";

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (err) {
      ok = false;
    }
    document.body.removeChild(area);
    return ok;
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(
        function () { return true; },
        function () { return fallbackCopy(text); }
      );
    }
    return Promise.resolve(fallbackCopy(text));
  }

  function flashButton(btn, label) {
    var original = btn.getAttribute("data-original-label");
    if (!original) {
      original = btn.textContent;
      btn.setAttribute("data-original-label", original);
    }
    btn.textContent = label;
    window.setTimeout(function () { btn.textContent = original; }, 1600);
  }

  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-copy-text], [data-copy-target]");
    if (!btn) return;
    var text = "";
    if (btn.hasAttribute("data-copy-text")) {
      text = btn.getAttribute("data-copy-text") || "";
    } else {
      var target = document.getElementById(btn.getAttribute("data-copy-target"));
      if (target) text = target.innerText || target.textContent || "";
    }
    if (!text) return;
    copyText(text).then(function (ok) {
      flashButton(btn, ok ? "Скопировано" : "Не удалось");
    });
  });

  // При отклонении оплаты комментарий обязателен.
  document.addEventListener("click", function (event) {
    var rejectBtn = event.target.closest("button[data-action='reject']");
    if (!rejectBtn) return;
    var form = rejectBtn.closest("form");
    if (!form) return;
    var comment = form.querySelector("textarea[name='comment']");
    if (comment) {
      comment.required = true;
      if (!comment.value.trim()) {
        comment.focus();
        comment.setCustomValidity("Укажите причину отклонения — она уйдёт собственнику.");
        comment.reportValidity();
      }
    }
  });

  document.addEventListener("input", function (event) {
    var field = event.target;
    if (field && field.matches && field.matches("textarea[name='comment']")) {
      field.setCustomValidity("");
    }
  });

  // Подтверждение для опасных действий.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.matches || !form.matches("form[data-confirm]")) return;
    if (!window.confirm(form.getAttribute("data-confirm") || "Подтвердите действие")) {
      event.preventDefault();
    }
  });
})();
