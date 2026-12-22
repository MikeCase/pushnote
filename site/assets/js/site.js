/* Pushnote landing page — tiny progressive enhancement, no dependencies.
   Copy buttons are hidden unless JS is running (html.js .copy in site.css),
   so the page is fully usable without this file. */
(function () {
  "use strict";

  var live = document.getElementById("live");

  function announce(message) {
    if (!live) return;
    live.textContent = "";
    window.setTimeout(function () {
      live.textContent = message;
    }, 30);
  }

  function legacyCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "0";
    area.style.left = "0";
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
        function () {
          return true;
        },
        function () {
          return legacyCopy(text);
        }
      );
    }
    return Promise.resolve(legacyCopy(text));
  }

  function selectCode(code) {
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !document.createRange) return;
    var range = document.createRange();
    range.selectNodeContents(code);
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function wireCopyButtons() {
    var buttons = document.querySelectorAll("[data-copy]");
    Array.prototype.forEach.call(buttons, function (button) {
      var block = button.closest(".code");
      var code = block ? block.querySelector("code") : null;
      if (!code) return;

      var label = button.textContent;
      var timer = null;

      function flash(text, ok) {
        window.clearTimeout(timer);
        button.textContent = text;
        button.classList.toggle("is-copied", !!ok);
        timer = window.setTimeout(function () {
          button.textContent = label;
          button.classList.remove("is-copied");
        }, 1800);
      }

      button.addEventListener("click", function () {
        var text = code.textContent.replace(/\s+$/, "");
        copyText(text).then(function (ok) {
          if (ok) {
            flash("Copied", true);
            announce("Copied to clipboard.");
          } else {
            selectCode(code);
            flash("Press Ctrl+C", false);
            announce("Code selected. Press Control C to copy.");
          }
        });
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireCopyButtons);
  } else {
    wireCopyButtons();
  }
})();
