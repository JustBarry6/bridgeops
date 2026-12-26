const STATES = {
  planned: 'Prévu',
  after: 'À la suite',
  waiting: 'Attend son fichier',
  running: 'En cours',
  late: 'En retard',
  arrived: 'Arrivé',
  failed: 'Échoué',
  blocked: 'Bloqué',
  idle: 'Au repos',
  paused: 'En pause',
};

function rowMessage(row) {
  const { run } = row;
  switch (row.state) {
    case 'planned': return `Partira à ${formatTime(row.next_run_at)}.`;
    case 'after': return `Partira quand « ${row.previous_name} » sera arrivé.`;
    case 'blocked': return `Ne partira pas tant que « ${row.previous_name} » n'est pas arrivé.`;
    case 'late': return `Devait être arrivé avant ${formatTime(run.deadline_at)}. ${statusSentence(run)}`;
    case 'arrived': return run.verified_at
      ? `Arrivé à ${formatTime(run.verified_at)}, contenu vérifié.`
      : `Arrivé à ${formatTime(run.finished_at)}, contenu non vérifié.`;
    case 'waiting': case 'running': case 'failed': return statusSentence(run);
    case 'paused': return 'Ne partira pas tant que tu ne le reprends pas.';
    default:
      if (row.next_run_at) return `Prochain départ le ${formatDate(row.next_run_at)}.`;
      return row.previous_name ? `Part après « ${row.previous_name} ».` : 'Se lance à la main.';
  }
}

function boardRow(row, onChange) {
  const { run } = row;
  const item = element('li', `board-row${row.depth ? ' is-chained' : ''}`);
  item.style.setProperty('--depth', Math.min(row.depth, 4));

  const startsAt = run ? run.created_at : row.state === 'planned' && row.next_run_at;
  const time = element('div', 'board-time', startsAt ? formatTime(startsAt) : '');

  const card = element('div', 'board-card');
  const name = element('a', 'board-name', row.name);
  name.href = run ? `/dashboard/transfers/${run.id}` : `/dashboard/flows/${row.id}`;
  const actions = element('div', 'board-actions');
  if (row.state === 'failed') {
    actions.append(actionButton('Réessayer', `/dashboard/api/transfers/${run.id}/retry`, onChange));
  } else if (row.state === 'waiting') {
    if (row.accepts_quick_send) {
      const send = element('a', 'btn', 'Envoyer ce fichier');
      send.href = '/dashboard/send';
      actions.append(send);
    }
    actions.append(actionButton('Ne plus attendre', `/dashboard/api/transfers/${run.id}/cancel`, onChange));
  } else if (['planned', 'idle', 'arrived'].includes(row.state)) {
    actions.append(actionButton('Lancer maintenant', `/dashboard/flows/${row.id}/run`, onChange));
  }
  card.append(
    name,
    element('span', `state state-${row.state}`, STATES[row.state]),
    element('p', 'muted', `${row.source} → ${row.destination}`),
    element('p', 'board-message', rowMessage(row)),
    actions,
  );
  item.append(time, card);
  return item;
}

function summarize(rows) {
  const count = (...states) => rows.filter((row) => states.includes(row.state)).length;
  const parts = [
    [count('failed', 'late', 'blocked'), 'à regarder'],
    [count('running', 'waiting'), 'en cours'],
    [count('planned', 'after'), 'à venir'],
    [count('arrived'), 'arrivé', 'arrivés'],
  ].filter(([number]) => number);
  return parts.map(([number, one, many]) => `${number} ${number > 1 && many ? many : one}`).join(', ');
}

const board = document.querySelector('#board');

async function refreshBoard() {
  const { rows } = await request(`/dashboard/api/today?timezone=${encodeURIComponent(browserTimezone)}`);
  document.querySelector('#empty').hidden = rows.length > 0;
  document.querySelector('#hint').hidden = !rows.some((row) => row.state === 'waiting' && row.accepts_quick_send);
  const summary = document.querySelector('#summary');
  if (summary.textContent !== summarize(rows)) summary.textContent = summarize(rows);
  // Remplacer les lignes pendant qu'un bouton a le focus le ferait perdre au clavier.
  if (!board.contains(document.activeElement)) {
    board.replaceChildren(...rows.map((row) => boardRow(row, () => refreshNow())));
  }
  return rows.some((row) => ['running', 'late'].includes(row.state));
}

const refreshNow = poll(refreshBoard);
