(() => {
  const get = (id) => document.getElementById(id);
  const status = get('storageStatus');
  const dialog = get('storageDialog');
  const confirmation = get('storageConfirm');
  const submit = get('deleteStorage');
  const names = { cache: 'Render cache', production: 'Production', batch: 'Generation batch', editor: 'Video editor project' };
  const selected = new Set();
  let items = [];
  let reviewed = [];
  let deleting = false;

  function size(bytes) {
    let index = 0;
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    while (bytes >= 1024 && index < units.length - 1) { bytes /= 1024; index += 1; }
    return new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(bytes) + ' ' + units[index];
  }

  function message(text, error = false) {
    status.className = 'alert ' + (error ? 'alert-danger' : 'alert-info');
    status.textContent = text;
    status.hidden = !text;
  }

  const coveredCache = (item) => item.kind === 'cache' && selected.has('production:' + item.id);
  const available = (item) => !item.blocked && item.requires.every((key) => selected.has(key)) && !coveredCache(item);
  const selection = () => items.filter((item) => selected.has(item.key));
  const total = (rows) => size(rows.reduce((sum, item) => sum + item.bytes, 0));
  const searchTerm = () => get('storageSearch').value.trim().toLowerCase();
  const shown = () => items.filter((item) => (!get('storageFilter').value || item.kind === get('storageFilter').value)
    && item.title.toLowerCase().includes(searchTerm()));

  function render() {
    for (const item of items) if (!available(item)) selected.delete(item.key);
    const rows = selection();
    get('storageSelected').textContent = rows.length + ' selected · ' + total(rows);
    get('clearStorage').disabled = get('reviewStorage').disabled = !rows.length;
    const visible = shown();
    const selectAll = get('selectAllStorage');
    selectAll.disabled = !visible.some(available);
    selectAll.textContent = get('storageFilter').value || searchTerm() ? 'Select all shown' : 'Select all removable';
    get('storageItems').replaceChildren();
    for (const item of visible) {
      const input = FB.el('input', { type: 'checkbox', id: 'storage-' + item.key });
      input.checked = selected.has(item.key);
      input.disabled = !available(item);
      input.onchange = () => {
        if (input.checked) selected.add(item.key);
        else selected.delete(item.key);
        render();
        document.getElementById(input.id).focus();
      };
      const description = item.blocked || (coveredCache(item) ? 'Included with the selected production.'
        : !available(item) ? 'Used by a production. Select that production to include this batch.' : names[item.kind]);
      const label = FB.el('label', { for: input.id, class: 'storage-item-label' });
      label.append(FB.el('strong', null, item.title), FB.el('span', { class: 'muted' }, description));
      const row = FB.el('div', { class: 'storage-item' });
      row.append(input, label, FB.el('span', { class: 'storage-size' }, size(item.bytes)));
      get('storageItems').append(row);
    }
    if (!visible.length) get('storageItems').append(FB.el('p', { class: 'muted' }, 'No items match this view.'));
  }

  async function load(showLoading = true) {
    const refresh = get('refreshStorage');
    refresh.disabled = true;
    if (showLoading) message('Checking storage…');
    try {
      const data = await FB.api('/api/storage');
      items = data.items;
      const keys = new Set(items.map((item) => item.key));
      for (const key of selected) if (!keys.has(key)) selected.delete(key);
      get('storageUsed').textContent = size(data.tracked_bytes);
      get('storageFree').textContent = data.free_bytes.map(size).join(' / ') || 'Unavailable';
      get('pendingCleanup').hidden = !data.pending;
      render();
      if (showLoading) message('');
    } catch (error) { message(error.message, true); }
    finally { refresh.disabled = false; }
  }

  get('storageFilter').onchange = get('storageSearch').oninput = render;
  get('refreshStorage').onclick = () => load();
  get('clearStorage').onclick = () => { selected.clear(); render(); };
  get('selectAllStorage').onclick = () => {
    const visible = shown();
    for (const item of visible) if (available(item) && !item.requires.length) selected.add(item.key);
    for (const item of visible) if (available(item)) selected.add(item.key);
    render();
  };
  get('reviewStorage').onclick = () => {
    reviewed = selection();
    get('storageReviewSummary').textContent = reviewed.length + ' items · ' + total(reviewed) + ' of tracked files';
    get('storageReviewItems').replaceChildren(...reviewed.map((item) =>
      FB.el('li', null, names[item.kind] + ' · ' + item.title)));
    get('storageDeleteError').hidden = true;
    confirmation.value = '';
    submit.disabled = true;
    dialog.showModal();
  };
  get('cancelStorage').onclick = () => dialog.close();
  dialog.addEventListener('cancel', (event) => { if (deleting) event.preventDefault(); });
  confirmation.oninput = () => { submit.disabled = deleting || confirmation.value !== 'DELETE'; };
  get('storageConfirmForm').onsubmit = async (event) => {
    event.preventDefault();
    if (deleting || confirmation.value !== 'DELETE') return;
    deleting = submit.disabled = get('cancelStorage').disabled = true;
    get('storageDeleteError').hidden = true;
    try {
      const result = await FB.post('/api/storage/delete', {
        keys: reviewed.map((item) => item.key), confirmation: confirmation.value,
      });
      selected.clear();
      dialog.close();
      message(result.removed + ' selections removed. Freed ' + size(result.removed_bytes)
        + (result.pending ? '. Some files still need cleanup.' : '.'));
      await load(false);
    } catch (error) {
      get('storageDeleteError').textContent = error.message;
      get('storageDeleteError').hidden = false;
    } finally {
      deleting = get('cancelStorage').disabled = false;
      submit.disabled = confirmation.value !== 'DELETE';
    }
  };
  get('retryStorage').onclick = async () => {
    const button = get('retryStorage');
    button.disabled = true;
    try {
      const result = await FB.post('/api/storage/retry');
      message('Freed ' + size(result.removed_bytes) + (result.pending ? '. Some files are still in use.' : '.'));
      await load(false);
    } catch (error) { message(error.message, true); }
    finally { button.disabled = false; }
  };
  load();
})();
