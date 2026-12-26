// Fonctions partagées par les pages qui affichent des envois.

async function request(url, options) {
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error('BridgeOps ne répond pas. Vérifie ta connexion.');
  }
  if (response.ok) return response.redirected ? null : response.json();
  const body = await response.json().catch(() => ({}));
  throw new Error(typeof body.detail === 'string' ? body.detail : 'La demande a échoué.');
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} octets`;
  const [value, unit] = bytes < 1024 * 1024 ? [bytes / 1024, 'Ko'] : [bytes / 1024 / 1024, 'Mo'];
  return `${value.toLocaleString('fr-FR', { maximumFractionDigits: 1 })} ${unit}`;
}

function formatDate(iso) {
  return new Date(iso).toLocaleString('fr-FR', { dateStyle: 'medium', timeStyle: 'short' });
}

function isActive(transfer) {
  return ['queued', 'running'].includes(transfer.status);
}

// Chaque étape est « done », « current », « failed » ou « todo ».
function transferSteps(transfer) {
  const { status } = transfer;
  const completed = status === 'completed';
  const sent = completed || Boolean(transfer.sent_at);
  const pending = { failed: 'failed', running: 'current', queued: 'current' }[status] || 'todo';
  return [
    ['Reçu', 'done'],
    ['Envoyé', sent ? 'done' : pending],
    completed && !transfer.verified_at
      ? ['Non vérifié', 'todo']
      : ['Vérifié', completed ? 'done' : sent ? pending : 'todo'],
  ];
}

function statusSentence(transfer) {
  const { status, recipient } = transfer;
  if (status === 'completed') {
    return transfer.verified_at
      ? `Bien arrivé sur « ${recipient} » : le fichier relu est identique à l'original.`
      : `Envoyé à « ${recipient} », sans contrôle à l'arrivée.`;
  }
  if (status === 'scheduled') return `Prévu le ${formatDate(transfer.scheduled_at)}.`;
  if (status === 'cancelled') return 'Annulé.';
  if (status === 'failed') return transfer.error_message || "L'envoi a échoué.";
  if (transfer.next_attempt_at) {
    const seconds = Math.ceil((new Date(transfer.next_attempt_at) - Date.now()) / 1000);
    const next = seconds > 0 ? `dans ${seconds} s` : 'dans un instant';
    return `${transfer.error_message} Nouvel essai automatique ${next}.`;
  }
  return transfer.sent_at ? "Vérification à l'arrivée…" : `Envoi vers « ${recipient} »…`;
}

function actionButton(label, url, onDone) {
  const button = element('button', 'btn btn-quiet', label);
  button.type = 'button';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await request(url, { method: 'POST' });
      onDone();
    } catch (error) {
      button.replaceWith(element('span', 'error-text', error.message));
    }
  });
  return button;
}

function transferCard(transfer, onChange) {
  const card = element('article', `transfer transfer-${transfer.status}`);
  const header = element('div', 'transfer-header');
  const title = element('a', 'transfer-name', transfer.name);
  title.href = `/dashboard/transfers/${transfer.id}`;
  const facts = [transfer.recipient, formatDate(transfer.created_at)];
  if (transfer.file_size !== null) facts.push(formatSize(transfer.file_size));
  header.append(title, element('span', 'muted', facts.join(', ')));

  const steps = element('ol', 'steps');
  const spoken = { done: 'fait', current: 'en cours', failed: 'échec', todo: 'pas encore' };
  transferSteps(transfer).forEach(([label, state]) => {
    const step = element('li', `step step-${state}`, label);
    step.append(element('span', 'visually-hidden', ` : ${spoken[state]}`));
    steps.append(step);
  });

  const footer = element('div', 'transfer-footer');
  footer.append(element('p', 'transfer-status', statusSentence(transfer)));
  if (transfer.status === 'failed') {
    footer.append(actionButton('Réessayer', `/dashboard/api/transfers/${transfer.id}/retry`, onChange));
  }
  if (transfer.status === 'scheduled') {
    footer.append(actionButton('Annuler', `/dashboard/transfers/${transfer.id}/cancel`, onChange));
  }
  card.append(header, steps, footer);
  return card;
}

// Rafraîchit vite tant qu'un envoi est en cours, lentement sinon.
function poll(refresh) {
  const tick = async () => {
    const active = await refresh().catch(() => false);
    setTimeout(tick, active ? 1000 : 8000);
  };
  tick();
}
