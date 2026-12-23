(function () {
  const form = document.getElementById('editorUploadForm');
  const fileInput = document.getElementById('editorFile');
  const dropZone = document.getElementById('editorDropZone');
  const fileLabel = document.getElementById('editorFileLabel');
  const errorBox = document.getElementById('editorUploadError');
  const projectsEl = document.getElementById('editorProjects');
  const workspace = document.getElementById('editorWorkspace');
  const planEl = document.getElementById('editPlan');
  const messageEl = document.getElementById('workspaceMessage');
  let current = null;

  dropZone.onclick = () => fileInput.click();
  dropZone.ondragover = (event) => { event.preventDefault(); dropZone.classList.add('dragover'); };
  dropZone.ondragleave = () => dropZone.classList.remove('dragover');
  dropZone.ondrop = (event) => {
    event.preventDefault(); dropZone.classList.remove('dragover');
    if (event.dataTransfer.files[0]) {
      const transfer = new DataTransfer(); transfer.items.add(event.dataTransfer.files[0]);
      fileInput.files = transfer.files; showFile();
    }
  };
  fileInput.onchange = showFile;
  function showFile() {
    const file = fileInput.files[0];
    fileLabel.textContent = file ? file.name + ' · ' + Math.round(file.size / 1048576) + 'MB' : 'Drop an MP4, MOV or WebM here';
  }

  form.onsubmit = async (event) => {
    event.preventDefault(); errorBox.hidden = true;
    const file = fileInput.files[0];
    if (!file) { errorBox.textContent = 'Choose a video first.'; errorBox.hidden = false; return; }
    const button = document.getElementById('editorUploadButton');
    button.disabled = true; button.textContent = 'Uploading…';
    const body = new FormData();
    body.append('file', file); body.append('title', document.getElementById('editTitle').value);
    body.append('instructions', document.getElementById('editInstructions').value);
    try {
      const response = await fetch('/api/editor/projects', { method: 'POST', headers: { 'X-CSRF-Token': FB.TOKEN }, body });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || 'Upload failed');
      form.reset(); showFile(); await loadProjects(); openProject(data);
    } catch (error) {
      errorBox.textContent = error.message; errorBox.hidden = false;
    } finally {
      button.disabled = false; button.textContent = 'Create editing workspace';
    }
  };

  async function loadProjects() {
    const data = await FB.api('/api/editor/projects?limit=30');
    projectsEl.innerHTML = '';
    if (!data.projects.length) {
      projectsEl.appendChild(FB.el('div', { class: 'empty-state editor-empty' }, 'No uploaded edits yet.'));
      return;
    }
    data.projects.forEach((project) => {
      const button = FB.el('button', { class: 'editor-project-card', type: 'button' });
      const copy = FB.el('span', { class: 'editor-project-copy' });
      copy.appendChild(FB.el('strong', {}, project.title));
      copy.appendChild(FB.el('small', {}, project.source_name + ' · ' + FB.fmtTime(project.updated_at)));
      button.appendChild(copy); button.appendChild(FB.badge(project.status));
      button.onclick = () => openProject(project);
      projectsEl.appendChild(button);
    });
  }

  function openProject(project) {
    current = project; workspace.hidden = false;
    document.getElementById('workspaceTitle').textContent = project.title;
    const status = document.getElementById('workspaceStatus');
    const freshStatus = FB.badge(project.status);
    freshStatus.id = 'workspaceStatus';
    status.replaceWith(freshStatus);
    document.getElementById('workspaceInstructions').textContent = project.instructions || 'No instructions yet. Generate a general review plan or edit the plan manually.';
    document.getElementById('editorPreview').src = project.source_url;
    const metadata = project.metadata || {};
    const parts = [];
    if (metadata.duration_seconds) parts.push(FB.fmtElapsed(metadata.duration_seconds));
    if (metadata.width && metadata.height) parts.push(metadata.width + '×' + metadata.height);
    if (metadata.video_codec) parts.push(metadata.video_codec.toUpperCase());
    parts.push(metadata.has_audio ? 'audio present' : 'no audio detected');
    document.getElementById('editorMetadata').textContent = parts.join(' · ') || 'Metadata inspection becomes available with FFprobe.';
    const summary = document.getElementById('analysisSummary');
    if (project.analysis && project.analysis.summary) { summary.textContent = project.analysis.summary; summary.hidden = false; }
    else { summary.hidden = true; }
    planEl.value = project.plan ? JSON.stringify(project.plan, null, 2) : '';
    messageEl.textContent = project.status === 'approved' ? 'Plan approved. Rendering will unlock when the local editor is configured.' : '';
    workspace.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  document.getElementById('suggestEdits').onclick = async () => {
    if (!current) return;
    messageEl.textContent = 'Building a safe starter plan…';
    try { current = await FB.post('/api/editor/projects/' + current.id + '/suggest'); openProject(current); await loadProjects(); }
    catch (error) { messageEl.textContent = error.message; }
  };

  document.getElementById('saveEditPlan').onclick = async () => {
    if (!current) return;
    try {
      const plan = JSON.parse(planEl.value);
      current = await FB.put('/api/editor/projects/' + current.id + '/plan', { plan });
      messageEl.textContent = 'Plan saved.'; await loadProjects();
    } catch (error) { messageEl.textContent = 'Could not save: ' + error.message; }
  };

  document.getElementById('approveEditPlan').onclick = async () => {
    if (!current) return;
    try {
      const plan = JSON.parse(planEl.value); await FB.put('/api/editor/projects/' + current.id + '/plan', { plan });
      current = await FB.post('/api/editor/projects/' + current.id + '/approve');
      openProject(current); await loadProjects();
    } catch (error) { messageEl.textContent = 'Could not approve: ' + error.message; }
  };

  loadProjects().catch((error) => { projectsEl.textContent = error.message; });
})();
