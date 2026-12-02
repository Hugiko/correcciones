// JS mínimo: confirmaciones, "seleccionar todos", control de tamaño, pestañas de PDF y sondeo de estado.
(function () {
  "use strict";

  // Formularios con confirmación: <form data-confirm="¿Seguro?">
  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    var msg = form.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { ev.preventDefault(); return; }
    // Evita dobles envíos (p. ej. al subir un PDF grande)
    var btn = form.querySelector("button[type=submit]");
    if (btn && !ev.defaultPrevented) {
      setTimeout(function () { btn.disabled = true; btn.dataset.label = btn.textContent; btn.textContent = "Enviando…"; }, 0);
    }
  });

  // Casilla "seleccionar todos"
  document.querySelectorAll("[data-check-all]").forEach(function (master) {
    master.addEventListener("change", function () {
      var name = master.getAttribute("data-check-all");
      document.querySelectorAll('input[name="' + name + '"]').forEach(function (cb) { cb.checked = master.checked; });
    });
  });

  // Aviso inmediato si el archivo supera el máximo (el servidor lo valida igualmente)
  document.querySelectorAll("input[type=file][data-max-mb]").forEach(function (input) {
    input.addEventListener("change", function () {
      var max = parseInt(input.getAttribute("data-max-mb"), 10) * 1024 * 1024;
      var f = input.files && input.files[0];
      input.setCustomValidity("");
      if (f && f.size > max) {
        input.setCustomValidity("El archivo supera " + input.getAttribute("data-max-mb") + " MB.");
        input.reportValidity();
      } else if (f && input.accept.indexOf("pdf") !== -1 && !/\.pdf$/i.test(f.name)) {
        input.setCustomValidity("Solo se admiten archivos PDF.");
        input.reportValidity();
      }
    });
  });

  // Pestañas de visores PDF: <div data-tabs> <button class="tab" data-src="/url"> ... <iframe class="pdf-frame">
  document.querySelectorAll("[data-tabs]").forEach(function (box) {
    var frame = box.querySelector("iframe");
    var open = box.querySelector("[data-open]");
    var tabs = box.querySelectorAll(".tab");
    function select(tab) {
      tabs.forEach(function (t) { t.setAttribute("aria-selected", t === tab ? "true" : "false"); });
      if (frame.getAttribute("src") !== tab.dataset.src) frame.setAttribute("src", tab.dataset.src);
      if (open) open.setAttribute("href", tab.dataset.src);
    }
    tabs.forEach(function (t) { t.addEventListener("click", function () { select(t); }); });
    if (tabs.length) select(tabs[0]);
  });

  // Sondeo del estado mientras la IA corrige: <body data-poll="/admin/entregas/1/estado" data-status="corrigiendo">
  var poller = document.querySelector("[data-poll]");
  if (poller) {
    var url = poller.getAttribute("data-poll");
    var current = poller.getAttribute("data-status");
    var timer = setInterval(function () {
      fetch(url, { headers: { "Accept": "application/json" }, credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (data && data.status !== current) { clearInterval(timer); window.location.reload(); }
        })
        .catch(function () {});
    }, 5000);
  }
})();
