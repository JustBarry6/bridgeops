const recipientForm = document.querySelector('[data-recipient-form]');
const testButton = recipientForm.querySelector('[data-test]');
const testResult = recipientForm.querySelector('[data-test-result]');
const typeChoices = recipientForm.querySelectorAll('input[type="radio"][name="type"]');

function showTypeFields() {
  const chosen = recipientForm.querySelector('input[name="type"]:checked');
  recipientForm.querySelectorAll('[data-type]').forEach((group) => {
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
recipientForm.addEventListener('input', () => {
  testNumber += 1;
  testResult.hidden = true;
});

testButton.addEventListener('click', async () => {
  if (!recipientForm.reportValidity()) return;
  testNumber += 1;
  const currentTest = testNumber;
  testButton.disabled = true;
  testButton.textContent = 'Test en cours…';
  let outcome;
  try {
    outcome = await request('/dashboard/api/connections/test', {
      method: 'POST',
      body: new FormData(recipientForm),
    });
  } catch (error) {
    outcome = { ok: false, message: error.message };
  }
  if (currentTest === testNumber) showResult(outcome.ok, outcome.message);
  testButton.disabled = false;
  testButton.textContent = 'Tester la connexion';
});
