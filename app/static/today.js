const STATES = {
  planned: 'Prévu',
  after: 'À suivre',
  waiting: 'Fichier attendu',
  running: 'En cours',
  late: 'En retard',
  arrived: 'Arrivé',
  failed: 'Échoué',
  blocked: 'Bloqué',
  idle: "Pas aujourd'hui",
  paused: 'En pause',
};

// Envois pour lesquels un fichier d'exemple vient d'être déposé.
const deposited = new Set();

function rowMessage(row) {
  const { run } = row;
  switch (row.state) {
    case 'planned': return `Partira à ${formatTime(row.next_run_at)}.`;
    case 'after': return `Partira dès que « ${row.previous_name} » sera arrivé.`;
    case 'blocked': return `Ne partira pas tant que « ${row.previous_name} » n'est pas arrivé.`;
    case 'late': return `Devait être arrivé avant ${formatTime(run.deadline_at)}. ${statusSentence(run)}`;
    case 'arrived': return run.verified_at
      ? `${fileLabel(run)} : bien ${run.file_names?.length > 1 ? 'arrivés' : 'arrivé'} à ${formatTime(run.verified_at)}.`
      : `${fileLabel(run)} : parti à ${formatTime(run.finished_at)}, arrivée non vérifiée.`;
    case 'waiting': return deposited.has(run.id)
      ? "Fichier déposé. BridgeOps va le trouver tout seul d'ici quelques secondes."
      : statusSentence(run);
    case 'running': case 'failed': return statusSentence(run);
    case 'paused': return 'Ne partira pas tant que tu ne le reprends pas.';
    default:
      if (row.next_run_at) return `Prochain départ le ${formatDate(row.next_run_at)}.`;
      return row.previous_name ? `Partira après « ${row.previous_name} ».` : 'Partira quand tu le décideras.';
  }
}

function depositButton(row, onChange) {
  const button = element('button', 'btn', "Déposer un fichier d'exemple");
  button.type = 'button';
  button.addEventListener('click', async () => {
    button.disabled = true;
    const name = row.run.file_pattern.replaceAll('*', '-exemple').replaceAll('?', '1').replace(/^-/, '');
    const data = new FormData();
    data.set('file', new File(['numero,montant\nF-001,120.50\n'], name));
    data.set('connection_id', row.source_id);
    try {
      await request('/dashboard/api/send', { method: 'POST', body: data });
      deposited.add(row.run.id);
      onChange();
    } catch (error) {
      button.replaceWith(element('span', 'error-text', error.message));
    }
  });
  return button;
}

function rowActions(row, onChange) {
  const { run } = row;
  const actions = element('div', 'board-actions');
  if (row.state === 'failed') {
    actions.append(actionButton('Réessayer', `/dashboard/api/transfers/${run.id}/retry`, onChange));
  } else if (row.state === 'waiting' && row.accepts_example && !deposited.has(run.id)) {
    actions.append(depositButton(row, onChange));
  } else if (['planned', 'idle'].includes(row.state)) {
    actions.append(actionButton('Envoyer maintenant', `/dashboard/flows/${row.id}/run`, onChange));
  }
  actions.append(detailLink(run ? `/dashboard/transfers/${run.id}` : `/dashboard/flows/${row.id}`));
  return actions;
}

function boardRow(row, onChange) {
  const { run } = row;
  const item = element('li', `board-row${row.depth ? ' is-chained' : ''}`);
  item.style.setProperty('--depth', Math.min(row.depth, 4));

  const startsAt = run ? run.created_at : row.state === 'planned' && row.next_run_at;
  const time = element('div', 'board-time', startsAt ? formatTime(startsAt) : '');

  const card = element('div', 'board-card');
  card.append(
    element('strong', 'board-name', row.name),
    element('span', `state state-${row.state}`, STATES[row.state]),
    element('p', 'muted board-route', `De « ${row.source} » vers « ${row.destination} »`),
    element('p', 'board-message', rowMessage(row)),
    rowActions(row, onChange),
  );
  item.append(time, card);
  return item;
}

function summarize(rows) {
  const count = (...states) => rows.filter((row) => states.includes(row.state)).length;
  const parts = [
    [count('failed'), 'en échec'],
    [count('late'), 'en retard'],
    [count('blocked'), 'bloqué', 'bloqués'],
    [count('waiting'), 'en attente de son fichier', 'en attente de leur fichier'],
    [count('running'), 'en cours'],
    [count('planned', 'after'), 'à venir'],
    [count('arrived'), 'bien arrivé', 'bien arrivés'],
  ].filter(([number]) => number);
  if (!parts.length) return '';
  const details = parts.map(([number, one, many]) => `${number} ${number > 1 && many ? many : one}`).join(', ');
  return `${rows.length} ${rows.length > 1 ? 'envois' : 'envoi'} : ${details}.`;
}

const board = document.querySelector('#board');

async function refreshBoard() {
  const { rows } = await request(`/dashboard/api/today?timezone=${encodeURIComponent(browserTimezone)}`);
  document.querySelector('#empty').hidden = rows.length > 0;
  document.querySelector('#hint').hidden = !rows.some((row) => row.state === 'waiting' && row.accepts_example);
  const summary = document.querySelector('#summary');
  if (summary.textContent !== summarize(rows)) summary.textContent = summarize(rows);
  // Remplacer les lignes pendant qu'un bouton a le focus le ferait perdre au clavier.
  if (!board.contains(document.activeElement)) {
    board.replaceChildren(...rows.map((row) => boardRow(row, () => refreshNow())));
  }
  return rows.some((row) => ['running', 'late'].includes(row.state));
}

const refreshNow = poll(refreshBoard);
