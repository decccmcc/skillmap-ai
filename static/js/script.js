/* Progressive enhancement for the analyze form: live character counts and a
   pending state on submit, since an analysis takes a few seconds to come back. */
(function () {
  'use strict';

  var LIMIT = 20000;

  document.querySelectorAll('[data-counter-for]').forEach(function (readout) {
    var field = document.getElementById(readout.getAttribute('data-counter-for'));
    if (!field) return;

    function update() {
      var used = field.value.length;
      readout.textContent = used.toLocaleString() + ' / ' + LIMIT.toLocaleString();
      readout.classList.toggle('is-over', used >= LIMIT);
    }

    field.addEventListener('input', update);
    update();
  });

  var form = document.querySelector('[data-analyze-form]');
  if (!form) return;

  var button = form.querySelector('[data-submit]');
  if (!button) return;
  var idleLabel = button.textContent;

  form.addEventListener('submit', function () {
    if (!form.checkValidity()) return;
    button.disabled = true;
    button.textContent = 'Analyzing';
  });

  // Coming back to a restored page should not leave the button stuck pending.
  window.addEventListener('pageshow', function () {
    button.disabled = false;
    button.textContent = idleLabel;
  });
})();
