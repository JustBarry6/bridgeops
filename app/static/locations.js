const locationForm = document.querySelector('[data-location-form]');
const testButton = locationForm.querySelector('[data-test]');
const testResult = locationForm.querySelector('[data-test-result]');
const typeChoices = locationForm.querySelectorAll('input[type="radio"][name="type"]');

function showTypeFields() {
  const chosen = locationForm.querySelector('input[name="type"]:checked');
  locationForm.querySelectorAll('[data-type]').forEach((group) => {
    const visible = group.dataset.type === chosen.value;
    group.hidden = !visible;
    group.disabled = !visible;
  });
}
if (typeChoices.length) {
  typeChoices.forEach((choice) => choice.addEventListener('change', showTypeFields));
  showTypeFields();
}

function showResult(ok, message) {
  testResult.textContent = message;
  testResult.classList.toggle('is-error', !ok);
  testResult.hidden = false;
}

// Un résultat ne vaut que pour les valeurs testées.
let testNumber = 0;
locationForm.addEventListener('input', () => {
  testNumber += 1;
  testResult.hidden = true;
});

testButton.addEventListener('click', async () => {
  if (!locationForm.reportValidity()) return;
  testNumber += 1;
  const currentTest = testNumber;
  testButton.disabled = true;
  testButton.textContent = 'Test en cours…';
  let outcome;
  try {
    outcome = await request('/dashboard/locations/test', {
      method: 'POST',
      body: new FormData(locationForm),
    });
  } catch (error) {
    outcome = { ok: false, message: error.message };
  }
  if (currentTest === testNumber) showResult(outcome.ok, outcome.message);
  testButton.disabled = false;
  testButton.textContent = 'Tester la connexion';
});
