function escapeHtml(str) {
  const div = document.createElement('div');
  div.textContent = str;
  return div.innerHTML;
}

const paginationState = {
  transfers: { page: 1, pageSize: 8, total: 0 },
  connections: { page: 1, pageSize: 6, total: 0 }
};

function getTotalPages(state) {
  return Math.max(1, Math.ceil(state.total / state.pageSize));
}

function renderPagination(kind) {
  const state = paginationState[kind];
  const totalPages = getTotalPages(state);
  const pageInfo = document.querySelector(`#${kind}-page-info`);
  const prevBtn = document.querySelector(`#${kind}-prev`);
  const nextBtn = document.querySelector(`#${kind}-next`);

  if (pageInfo) {
    pageInfo.textContent = `Page ${state.page} / ${totalPages}`;
  }
  if (prevBtn) {
    prevBtn.disabled = state.page <= 1;
  }
  if (nextBtn) {
    nextBtn.disabled = state.page >= totalPages;
  }
}

function clampPage(kind) {
  const state = paginationState[kind];
  const totalPages = getTotalPages(state);
  state.page = Math.min(Math.max(1, state.page), totalPages);
}

async function fetchTransfers() {
  const state = paginationState.transfers;
  const offset = (state.page - 1) * state.pageSize;
  const res = await fetch(`/dashboard/api/transfers?offset=${offset}&limit=${state.pageSize}`);
  if (!res.ok) return;
  const payload = await res.json();
  state.total = payload.total || 0;
  clampPage('transfers');
  renderTransfers(payload.items || []);
  renderPagination('transfers');
}

async function fetchConnections() {
  const state = paginationState.connections;
  const offset = (state.page - 1) * state.pageSize;
  const res = await fetch(`/dashboard/api/connections?offset=${offset}&limit=${state.pageSize}`);
  if (!res.ok) return;
  const payload = await res.json();
  state.total = payload.total || 0;
  clampPage('connections');
  renderConnections(payload.items || []);
  renderPagination('connections');
}

async function fetchStats() {
  const res = await fetch('/dashboard/api/stats');
  if (!res.ok) return;
  renderStats(await res.json());
}

function statusLabel(status) {
  return {
    scheduled: 'Programmé',
    queued: 'En file',
    running: 'En cours',
    completed: 'Terminé',
    failed: 'Échoué',
    cancelled: 'Annulé',
  }[status] || status;
}

function renderTransfers(transfers) {
  const tbody = document.querySelector('#transfers-table tbody');
  if (!tbody) return;
  tbody.innerHTML = '';

  if (!transfers.length) {
    const row = document.createElement('tr');
    row.innerHTML = '<td colspan="7" style="text-align:center;color:var(--text-muted);">Aucun transfert pour cette page.</td>';
    tbody.appendChild(row);
    return;
  }

  transfers.forEach((t) => {
    const row = document.createElement('tr');
    // Show only connection names when available, fallback to readable labels.
    const srcName = t.source_connection_name ? escapeHtml(t.source_connection_name) : 'Local';
    const dstName = t.destination_connection_name ? escapeHtml(t.destination_connection_name) : 'Azure (défaut)';
    const scheduledNote = (t.status === 'scheduled' && t.scheduled_at)
      ? `<div class="mono" style="font-size:11px;color:var(--text-muted);margin-top:2px;">Prévu ${new Date(t.scheduled_at).toLocaleString()}</div>`
      : '';
    const cancelButton = t.status === 'scheduled'
      ? `<form action="/dashboard/transfers/${t.id}/cancel" method="POST" style="display:inline;margin-left:6px;" onsubmit="return confirm('Annuler ce transfert programmé ?');"><button type="submit" class="btn btn-ghost" style="padding:2px 8px;font-size:12px;">Annuler</button></form>`
      : '';

    // Keep full paths available as tooltips for context
    const srcTooltip = escapeHtml(t.source || '');
    const dstTooltip = escapeHtml(t.destination || '');

    row.innerHTML = `
    <td>${t.name ? escapeHtml(t.name) : '<span class="mono" style="color:var(--text-muted)">—</span>'}</td>
    <td class="mono">${t.id.slice(0, 8)}</td>
    <td title="${srcTooltip}">${srcName} &rarr; <span title="${dstTooltip}">${dstName}</span></td>
    <td><span class="status-badge status-${t.status}"><span class="status-dot"></span>${statusLabel(t.status)}</span>${scheduledNote}</td>
    <td class="mono">${t.retry_count}</td>
    <td class="mono">${new Date(t.created_at).toLocaleTimeString()}</td>
    <td><a href="/dashboard/transfers/${t.id}">Détails</a>${cancelButton}</td>
  `;
    tbody.appendChild(row);
  });
}

function renderConnections(connections) {
  const tbody = document.querySelector('#connections-table tbody');
  if (!tbody) return;
  tbody.innerHTML = '';

  if (!connections.length) {
    const row = document.createElement('tr');
    row.innerHTML = '<td colspan="3" style="text-align:center;color:var(--text-muted);">Aucune connexion enregistrée pour le moment.</td>';
    tbody.appendChild(row);
    return;
  }

  connections.forEach((connection) => {
    const row = document.createElement('tr');
    row.innerHTML = `
      <td><strong>${escapeHtml(connection.name)}</strong></td>
      <td>${escapeHtml(connection.type)}</td>
      <td style="text-align:right;">
        <a href="/dashboard/connections/${connection.id}/edit" class="btn btn-ghost" style="padding:5px 10px;font-size:12px;margin-right:6px;">Modifier</a>
        <form action="/dashboard/connections/${connection.id}/delete" method="POST" style="margin:0;display:inline;">
          <button type="submit" class="btn btn-danger">Supprimer</button>
        </form>
      </td>
    `;
    tbody.appendChild(row);
  });
}

function renderStats(stats) {
  document.querySelector('#stat-today').textContent = stats.transfers_today;
  document.querySelector('#stat-running').textContent = stats.running;
  document.querySelector('#stat-completed').textContent = stats.completed;
  document.querySelector('#stat-failed').textContent = stats.failed;
  document.querySelector('#stat-duration').textContent =
    stats.avg_duration_seconds !== null ? `${stats.avg_duration_seconds}s` : '—';
}

// --- LA PARTIE CORRIGÉE EST ICI ---
const transferForm = document.querySelector('#new-transfer-form');
if (transferForm) {
  let transferSubmissionPending = false;
  const demoButton = document.querySelector('#prefill-demo');
  if (demoButton) {
    demoButton.addEventListener('click', () => {
      transferForm.querySelector('#name').value = 'Demo recrutement';
      transferForm.querySelector('#source').value = 'sample-files/test.txt';
      transferForm.querySelector('#file_pattern').value = '*.txt';
      transferForm.querySelector('#destination').value = 'transfers';
      transferForm.querySelector('#source_connection_id').value = '';
      transferForm.querySelector('#destination_connection_id').value = '';
    });
  }

  transferForm.addEventListener('submit', async (event) => {
    event.preventDefault(); // Empêche la page de se recharger
    if (transferSubmissionPending) {
      return;
    }
    
    const form = event.target;
    const submitButton = form.querySelector('button[type="submit"]');
    // FormData récupère automatiquement la valeur de tes champs texte et tes menus déroulants
    const formData = new FormData(form); 
    const localScheduled = form.scheduled_at_local.value;
    if (localScheduled) {
      formData.set('scheduled_at', new Date(localScheduled).toISOString());
    }
    formData.delete('scheduled_at_local');

    transferSubmissionPending = true;
    if (submitButton) {
      submitButton.disabled = true;
    }

    try {
      // On envoie vers notre nouvelle route /dashboard/transfers (qui gère le POST Form natif)
      const res = await fetch('/dashboard/transfers', {
        method: 'POST',
        body: formData
      });

      // La route renvoie une redirection (RedirectResponse), ce qui signifie succès
      if (res.ok || res.redirected) {
        form.reset(); // On vide les champs texte
        paginationState.transfers.page = 1;
        fetchTransfers(); // On actualise le tableau
        fetchStats(); // On actualise les chiffres
      } else {
        alert('Erreur lors de la création du transfert.');
      }
    } finally {
      transferSubmissionPending = false;
      if (submitButton) {
        submitButton.disabled = false;
      }
    }
  });
}
// -----------------------------------

function bindPaginationControls() {
  const transferPrev = document.querySelector('#transfers-prev');
  const transferNext = document.querySelector('#transfers-next');
  const connectionPrev = document.querySelector('#connections-prev');
  const connectionNext = document.querySelector('#connections-next');

  if (transferPrev) {
    transferPrev.addEventListener('click', () => {
      if (paginationState.transfers.page > 1) {
        paginationState.transfers.page -= 1;
        fetchTransfers();
      }
    });
  }

  if (transferNext) {
    transferNext.addEventListener('click', () => {
      const totalPages = getTotalPages(paginationState.transfers);
      if (paginationState.transfers.page < totalPages) {
        paginationState.transfers.page += 1;
        fetchTransfers();
      }
    });
  }

  if (connectionPrev) {
    connectionPrev.addEventListener('click', () => {
      if (paginationState.connections.page > 1) {
        paginationState.connections.page -= 1;
        fetchConnections();
      }
    });
  }

  if (connectionNext) {
    connectionNext.addEventListener('click', () => {
      const totalPages = getTotalPages(paginationState.connections);
      if (paginationState.connections.page < totalPages) {
        paginationState.connections.page += 1;
        fetchConnections();
      }
    });
  }
}

bindPaginationControls();
fetchConnections();
fetchTransfers();
fetchStats();
setInterval(() => { fetchTransfers(); fetchStats(); }, 2500);