// Affichage d'un envoi, partagé par plusieurs pages.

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

function formatTime(iso) {
  return new Date(iso).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
}

function isActive(transfer) {
  return ['queued', 'running'].includes(transfer.status);
}

function isFileFound(transfer) {
  return transfer.is_upload || transfer.status === 'completed' || transfer.file_size !== null;
}

// Chaque étape est « done », « current », « failed » ou « todo ».
function transferSteps(transfer) {
  const { status } = transfer;
  const completed = status === 'completed';
  const sent = completed || Boolean(transfer.sent_at);
  const pending = { failed: 'failed', running: 'current', queued: 'current', waiting: 'current' }[status] || 'todo';
  // Un envoi programmé doit d'abord trouver son fichier.
  const failed = status === 'failed';
  if (!isFileFound(transfer)) return [[failed ? 'Fichier non récupéré' : 'Recherche du fichier', pending], ['Envoyé', 'todo'], ['Vérifié', 'todo']];
  return [
    [transfer.is_upload ? 'Reçu' : 'Fichier trouvé', 'done'],
    [failed && !sent ? 'Non envoyé' : 'Envoyé', sent ? 'done' : pending],
    completed && !transfer.verified_at
      ? ['Non vérifié', 'todo']
      : [failed && sent ? 'Non vérifié' : 'Vérifié', completed ? 'done' : sent ? pending : 'todo'],
  ];
}

// Les vrais noms une fois les fichiers trouvés, sinon ce qui est cherché.
function fileLabel({ file_names: names, file_pattern: pattern }) {
  if (names?.length) return names.length > 3 ? `${names.length} fichiers` : names.join(', ');
  return !pattern || pattern === '*' ? 'Tous les fichiers du dossier' : pattern;
}

function missingFile({ file_pattern: pattern, source }) {
  const what = !pattern || pattern === '*' ? 'Aucun fichier' : `Pas de fichier « ${pattern} »`;
  return `${what} dans « ${source} » pour l'instant.`;
}

function statusSentence(transfer) {
  const { status, recipient } = transfer;
  if (status === 'completed') {
    return transfer.verified_at
      ? `Bien arrivé dans « ${recipient} ». BridgeOps l'a relu : il est identique à l'original.`
      : `Envoyé vers « ${recipient} », mais ce lieu ne permet pas de vérifier l'arrivée.`;
  }
  if (status === 'waiting') return `${missingFile(transfer)} BridgeOps le cherche jusqu'à ${formatTime(transfer.deadline_at)}.`;
  if (status === 'cancelled') return 'Annulé.';
  if (status === 'failed') return transfer.error_message || "L'envoi a échoué.";
  if (transfer.next_attempt_at) {
    const seconds = Math.ceil((new Date(transfer.next_attempt_at) - Date.now()) / 1000);
    const next = seconds > 0 ? `dans ${seconds} s` : 'dans un instant';
    return `${transfer.error_message} Nouvel essai automatique ${next}.`;
  }
  if (transfer.error_message) return `${transfer.error_message} Nouvel essai en cours…`;
  if (!isFileFound(transfer)) return `Recherche du fichier dans « ${transfer.source} »…`;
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

function transferFacts(transfer) {
  const list = element('dl', 'facts');
  const add = (label, value) => list.append(element('dt', '', label), element('dd', '', value));
  add('Fichier', transfer.is_upload ? transfer.name : fileLabel(transfer));
  if (transfer.file_size !== null) add('Taille', formatSize(transfer.file_size));
  add('De', transfer.is_upload ? 'Ton ordinateur' : transfer.source);
  add('Vers', transfer.recipient);
  add('Lancé', formatDate(transfer.created_at));
  if (transfer.status === 'completed') add('Arrivé', formatDate(transfer.finished_at));
  return list;
}

function detailLink(url) {
  const link = element('a', 'btn btn-quiet', 'Voir le détail');
  link.href = url;
  return link;
}

// `detailed` : la page d'un seul envoi, qui a déjà son titre.
function transferCard(transfer, onChange, detailed = false) {
  const card = element('article', `transfer transfer-${transfer.status}`);
  const header = element('div', 'transfer-header');
  const title = element('strong', 'transfer-name', transfer.name);
  const facts = [`Vers « ${transfer.recipient} »`, formatDate(transfer.created_at)];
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
  if (transfer.status === 'waiting') {
    footer.append(actionButton("Ne plus attendre", `/dashboard/api/transfers/${transfer.id}/cancel`, onChange));
  }
  if (detailed) {
    card.append(steps, footer, transferFacts(transfer));
  } else {
    footer.append(detailLink(`/dashboard/transfers/${transfer.id}`));
    card.append(header, steps, footer);
  }
  return card;
}
