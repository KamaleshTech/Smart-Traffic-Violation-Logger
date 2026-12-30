/* Smart Traffic Violation Logger — Progressive Frontend Enhancements */

(function () {
  "use strict";

  function showToast(message, iconClass) {
    var stack = document.getElementById("toastStack");
    if (!stack) return;

    var toast = document.createElement("div");
    toast.className = "app-toast";
    var icon = document.createElement("i");
    icon.className = "bi " + (iconClass || "bi-check-circle-fill");
    var text = document.createElement("span");
    text.textContent = message;

    toast.appendChild(icon);
    toast.appendChild(text);
    stack.appendChild(toast);

    requestAnimationFrame(function () {
      toast.classList.add("show");
    });

    setTimeout(function () {
      toast.classList.remove("show");
      setTimeout(function () {
        toast.remove();
      }, 220);
    }, 2600);
  }

  function formatPlate(value) {
    var clean = (value || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    if (clean.length >= 8 && /^[A-Z]{2}[0-9]{2}/.test(clean)) {
      var rest = clean.slice(4);
      var match = rest.match(/^([A-Z]+)([0-9]+)$/);
      if (match) {
        return clean.slice(0, 2) + " " + clean.slice(2, 4) + " " + match[1] + " " + match[2];
      }
    }
    return clean;
  }

  document.addEventListener("DOMContentLoaded", function () {
    // 1. Mobile navbar toggle
    var navToggle = document.querySelector("[data-nav-toggle]");
    var primaryNav = document.getElementById("primaryNav");
    if (navToggle && primaryNav) {
      navToggle.addEventListener("click", function () {
        var isOpen = primaryNav.classList.toggle("is-open");
        navToggle.setAttribute("aria-expanded", String(isOpen));
        var icon = navToggle.querySelector("i");
        if (icon) {
          icon.className = isOpen ? "bi bi-x-lg" : "bi bi-list";
        }
      });
    }

    // 2. Dismissible banners & flash alerts (auto-fade success flashes after 5s)
    document.querySelectorAll("[data-dismiss-parent]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = btn.closest("[data-flash], .runtime-banner");
        if (!target) return;
        target.classList.add("is-leaving");
        setTimeout(function () {
          target.remove();
        }, 200);
      });
    });

    document.querySelectorAll(".flash-success[data-flash]").forEach(function (el) {
      setTimeout(function () {
        if (!el.isConnected) return;
        el.classList.add("is-leaving");
        setTimeout(function () {
          el.remove();
        }, 200);
      }, 5000);
    });

    // 3. Keyboard "/" shortcut focuses search inputs (when not already typing)
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
      var tag = (document.activeElement && document.activeElement.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      var searchInput = document.querySelector("[data-shortcut-search]");
      if (searchInput) {
        event.preventDefault();
        searchInput.focus();
        searchInput.select();
      }
    });

    // 4. Live vehicle plate normalization + HSRP preview
    document.querySelectorAll("[data-plate-input]").forEach(function (input) {
      var previewSelector = input.getAttribute("data-plate-preview-target");
      var previewEl = previewSelector ? document.querySelector(previewSelector) : null;

      function syncPlate() {
        var raw = input.value.toUpperCase().replace(/[^A-Z0-9-]/g, "");
        if (input.value !== raw) {
          input.value = raw;
        }
        if (previewEl) {
          var formatted = formatPlate(raw);
          previewEl.textContent = formatted || "TN 28 AB 1234";
        }
      }

      input.addEventListener("input", syncPlate);
    });

    // 5. Violation type quick-select chips & statutory fine auto-fill
    var violationSelect = document.querySelector("[data-violation-select]");
    var fineInput = document.getElementById("fine_amount");
    var chips = document.querySelectorAll("[data-select-violation]");

    function highlightChip(name) {
      chips.forEach(function (chip) {
        chip.classList.toggle("active", chip.getAttribute("data-select-violation") === name);
      });
    }

    if (violationSelect) {
      violationSelect.addEventListener("change", function () {
        var selectedOption = violationSelect.options[violationSelect.selectedIndex];
        var fineVal = selectedOption ? selectedOption.getAttribute("data-fine") : "";
        highlightChip(violationSelect.value);
        if (fineInput && fineVal) {
          fineInput.value = fineVal;
        }
      });
    }

    chips.forEach(function (chip) {
      chip.addEventListener("click", function () {
        var name = chip.getAttribute("data-select-violation");
        var fine = chip.getAttribute("data-default-fine");
        if (violationSelect) {
          violationSelect.value = name;
        }
        if (fineInput && fine) {
          fineInput.value = fine;
        }
        highlightChip(name);
      });
    });

    // 6. Password visibility toggle
    document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var fieldId = btn.getAttribute("data-toggle-password");
        var input = document.getElementById(fieldId);
        if (!input) return;
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
        var icon = btn.querySelector("i");
        if (icon) {
          icon.className = show ? "bi bi-eye-slash" : "bi bi-eye";
        }
      });
    });

    // 7. Copy verification link button
    document.querySelectorAll("[data-copy-text]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var text = btn.getAttribute("data-copy-text");
        if (!text) return;

        function onCopied() {
          showToast("Verification link copied to clipboard", "bi-link-45deg");
        }

        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(onCopied).catch(function () {
            fallbackCopy(text, onCopied);
          });
        } else {
          fallbackCopy(text, onCopied);
        }
      });
    });

    function fallbackCopy(text, done) {
      var temp = document.createElement("textarea");
      temp.value = text;
      temp.setAttribute("readonly", "");
      temp.style.position = "absolute";
      temp.style.left = "-9999px";
      document.body.appendChild(temp);
      temp.select();
      try {
        document.execCommand("copy");
        done();
      } catch (e) {
        showToast("Could not copy link automatically", "bi-exclamation-circle");
      }
      document.body.removeChild(temp);
    }

    // 8. Custom delete confirmation modal
    var deleteModalEl = document.getElementById("confirmDeleteModal");
    var deleteForm = document.getElementById("confirmDeleteForm");
    var deleteMessage = document.querySelector("[data-delete-message]");
    var bsDeleteModal =
      deleteModalEl && window.bootstrap ? new bootstrap.Modal(deleteModalEl) : null;

    document.querySelectorAll("[data-delete-trigger]").forEach(function (trigger) {
      trigger.addEventListener("click", function () {
        var url = trigger.getAttribute("data-delete-url");
        var label = trigger.getAttribute("data-delete-label");
        if (deleteForm && url) {
          deleteForm.setAttribute("action", url);
        }
        if (deleteMessage && label) {
          deleteMessage.textContent = label;
        }
        if (bsDeleteModal) {
          bsDeleteModal.show();
        }
      });
    });
  });
})();
