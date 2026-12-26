const triggerChoices = document.querySelectorAll('input[name="trigger"]');

function showTriggerFields() {
  const { value } = document.querySelector('input[name="trigger"]:checked');
  document.querySelectorAll('[data-trigger]').forEach((group) => {
    const visible = group.dataset.trigger.split(' ').includes(value);
    group.hidden = !visible;
    group.disabled = !visible;
  });
}
triggerChoices.forEach((choice) => choice.addEventListener('change', showTriggerFields));
showTriggerFields();

const flowHistory = document.querySelector('#history');
if (flowHistory) {
  let refreshNow;
  const refreshHistory = async () => {
    const { items } = await request(`/dashboard/api/transfers?flow_id=${flowHistory.dataset.flow}`);
    if (!flowHistory.contains(document.activeElement)) {
      flowHistory.replaceChildren(...items.map((item) => transferCard(item, () => refreshNow())));
      if (!items.length) flowHistory.append(element('p', 'muted', "Ce flux n'est pas encore parti."));
    }
    return items.some(isActive);
  };
  refreshNow = poll(refreshHistory);
}
