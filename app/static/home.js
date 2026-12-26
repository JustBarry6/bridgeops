const form = document.querySelector('#send-form');
const input = document.querySelector('#file');
const dropzone = document.querySelector('#dropzone');
const dropTitle = document.querySelector('#drop-title');
const dropHelp = document.querySelector('#drop-help');
const sendError = document.querySelector('#send-error');
const sendButton = document.querySelector('#send-button');
const initialTitle = dropTitle.textContent;
const initialHelp = dropHelp.textContent;

const PAGE_SIZE = 8;
let page = 0;
let selectedFile = null;

function selectFile(file) {
  selectedFile = file || null;
  dropzone.classList.toggle('has-file', Boolean(file));
  dropTitle.textContent = file ? file.name : initialTitle;
  dropHelp.textContent = file ? `${formatSize(file.size)}, clique pour en choisir un autre` : initialHelp;
  sendError.hidden = true;
}

function showError(message) {
  sendError.textContent = message;
  sendError.hidden = false;
}

input.addEventListener('change', () => selectFile(input.files[0]));
['dragenter', 'dragover'].forEach((name) => dropzone.addEventListener(name, (event) => {
  event.preventDefault();
  dropzone.classList.add('is-over');
}));
['dragleave', 'drop'].forEach((name) => dropzone.addEventListener(name, (event) => {
  event.preventDefault();
  dropzone.classList.remove('is-over');
}));
dropzone.addEventListener('drop', (event) => {
  const { files } = event.dataTransfer;
  if (files.length) selectFile(files[0]);
  if (files.length > 1) showError(`Un seul fichier à la fois : seul « ${files[0].name} » est retenu.`);
});
document.querySelector('#sample-file').addEventListener('click', () => {
  selectFile(new File(['Bonjour depuis BridgeOps !\n'], 'exemple.txt', { type: 'text/plain' }));
});

async function refreshTransfers() {
  const { items, total } = await request(
    `/dashboard/api/transfers?offset=${page * PAGE_SIZE}&limit=${PAGE_SIZE}`,
  );
  const list = document.querySelector('#transfers');
  // Remplacer la liste pendant qu'un bouton a le focus le ferait perdre au clavier.
  if (!list.contains(document.activeElement)) {
    list.replaceChildren(...items.map((item) => transferCard(item, refreshNow)));
    if (!total) list.append(element('p', 'muted', 'Ton premier envoi apparaîtra ici.'));
  }

  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  document.querySelector('#pagination').hidden = pages === 1;
  document.querySelector('#page-info').textContent = `Page ${page + 1} sur ${pages}`;
  document.querySelector('#previous').disabled = page === 0;
  document.querySelector('#next').disabled = page >= pages - 1;
  return items.some(isActive);
}

// Affiche tout de suite un changement, puis suit l'envoi jusqu'à sa fin.
async function refreshNow() {
  document.activeElement.blur();
  if (await refreshTransfers()) setTimeout(refreshNowQuietly, 1000);
}
async function refreshNowQuietly() {
  if (await refreshTransfers().catch(() => false)) setTimeout(refreshNowQuietly, 1000);
}

document.querySelector('#previous').addEventListener('click', () => { page -= 1; refreshTransfers(); });
document.querySelector('#next').addEventListener('click', () => { page += 1; refreshTransfers(); });

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!selectedFile) {
    showError("Choisis d'abord un fichier.");
    return;
  }
  const data = new FormData();
  data.set('file', selectedFile);
  data.set('connection_id', new FormData(form).get('connection_id'));
  sendButton.disabled = true;
  sendButton.textContent = 'Envoi…';
  try {
    await request('/dashboard/api/send', { method: 'POST', body: data });
    input.value = '';
    selectFile(null);
    page = 0;
    refreshNow();
  } catch (error) {
    showError(error.message);
  } finally {
    sendButton.disabled = false;
    sendButton.textContent = 'Envoyer';
  }
});

poll(refreshTransfers);
