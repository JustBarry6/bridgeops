// Appels au serveur et formulaires, chargé sur toutes les pages.

const browserTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;

async function request(url, options) {
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error('BridgeOps ne répond pas. Vérifie ta connexion.');
  }
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({}));
  if (response.ok) return body;
  throw new Error(typeof body.detail === 'string' ? body.detail : 'Un champ est vide ou mal rempli.');
}

// Rafraîchit vite tant qu'il se passe quelque chose, lentement sinon. Renvoie une
// fonction qui rafraîchit tout de suite, à appeler après une action.
function poll(refresh) {
  let timer;
  const tick = async () => {
    clearTimeout(timer);
    const active = await refresh().catch(() => false);
    clearTimeout(timer);
    timer = setTimeout(tick, active ? 1000 : 6000);
  };
  tick();
  return () => {
    document.activeElement.blur();
    return tick();
  };
}

// <form data-ajax> : affiche l'erreur dans le formulaire ou dans la page, sinon
// va vers data-next, ou recharge.
document.querySelectorAll('form[data-ajax]').forEach((form) => {
  const zone = form.querySelector('[name="timezone"]');
  if (zone && !zone.value) zone.value = browserTimezone;

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = form.querySelector('[type="submit"], button:not([type])');
    const errorBox = form.querySelector('[data-error]') || document.querySelector('#page-error');
    errorBox.hidden = true;
    button.disabled = true;
    try {
      await request(form.action, { method: 'POST', body: new FormData(form) });
      if (form.dataset.next) window.location.assign(form.dataset.next);
      else window.location.reload();
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      errorBox.scrollIntoView({ block: 'nearest' });
      button.disabled = false;
    }
  });
});
