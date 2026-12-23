(() => {
  const get = (id) => document.getElementById(id);
  const base = '/api/productions/' + get('voiceWorkspace').dataset.productionId;
  const scenes = JSON.parse(get('voiceScenes').textContent);
  const status = get('voiceStatus');
  const selection = get('voiceScene');
  const direction = get('voiceDirection');
  const narrator = get('narratorVoice');
  const preview = get('voicePreview');
  const saved = get('savedAudio');
  const raw = get('rawAudio');
  const clean = get('cleanVoice');
  let take = null;
  let rawUrl = null;
  let previewUrl = null;
  let previewVersion = 0;
  let cuts = [];
  let recorder = null;
  let stream = null;
  let timer;
  let busy = false;

  function message(text, error = false) {
    status.textContent = text;
    status.className = 'alert ' + (error ? 'alert-danger' : 'alert-info');
    status.hidden = false;
  }
  const scene = () => scenes.find((row) => row.id === Number(selection.value));
  const sceneApi = (row) => base + '/scenes/' + row.id;

  function renderCuts() {
    get('voiceCuts').replaceChildren(...cuts.map(([from, to], index) => {
      const entry = FB.el('li', null, from.toFixed(2) + '–' + to.toFixed(2) + ' s ');
      const button = FB.el('button', { type: 'button', class: 'btn btn-small', 'aria-label': 'Remove cut ' + (index + 1) }, 'Remove');
      button.onclick = () => { cuts.splice(index, 1); renderCuts(); };
      entry.append(button);
      return entry;
    }));
  }
  function setTake(file) {
    if (!raw) return;
    if (rawUrl) URL.revokeObjectURL(rawUrl);
    take = file;
    cuts = [];
    renderCuts();
    rawUrl = file ? URL.createObjectURL(file) : null;
    if (rawUrl) raw.src = rawUrl;
    else raw.removeAttribute('src');
    raw.hidden = !file;
    clean.disabled = !file || busy;
    if (get('suggestFillers')) {
      get('suggestFillers').disabled = !file || busy;
      get('fillerResults').replaceChildren();
    }
  }
  function showScene() {
    const row = scene();
    get('sceneRead').textContent = row?.narration || 'This scene has no scripted narration.';
    get('savedTake').hidden = !row?.narration_audio_path;
    if (row?.narration_audio_path) {
      saved.src = sceneApi(row) + '/voice?v=' + Date.now();
      get('downloadTake').href = sceneApi(row) + '/voice';
    }
    else saved.removeAttribute('src');
    get('savedTakeLabel').textContent = row?.voice_source_path ? 'Cleaned recording' : 'Generated narration';
    get('reuseOriginal').hidden = !clean || !row?.voice_source_path;
    if (!get('previewDirection').hasAttribute('data-provider-disabled')) {
      get('previewDirection').disabled = !row?.narration?.trim();
    }
  }
  async function doAction(button, action) {
    button.disabled = true;
    try { await action(); }
    catch (error) { message(error.message, true); }
    finally { button.disabled = false; }
  }
  get('previewDirection').toggleAttribute('data-provider-disabled', get('previewDirection').disabled);
  function clearPreview() {
    previewVersion += 1;
    preview.pause();
    preview.removeAttribute('src');
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
    preview.hidden = true;
  }
  selection.onchange = () => {
    setTake(null);
    clearPreview();
    if (get('voiceFile')) get('voiceFile').value = '';
    showScene();
  };
  if (narrator) narrator.onchange = clearPreview;
  direction.oninput = clearPreview;
  get('voicePreset').onchange = (e) => { if (e.target.value) direction.value = e.target.value; clearPreview(); };
  const voiceSettings = () => ({ direction: direction.value, ...(narrator ? { voice: narrator.value } : {}) });
  get('saveDirection').onclick = () => doAction(get('saveDirection'), async () => {
    await FB.put(base + '/voice', voiceSettings());
    message('Narrator settings saved.');
  });
  get('previewDirection').onclick = () => doAction(get('previewDirection'), async () => {
    clearPreview();
    const version = previewVersion;
    message('Generating voice preview…');
    const blob = await FB.media(sceneApi(scene()) + '/voice-preview', voiceSettings());
    if (version !== previewVersion) return;
    previewUrl = URL.createObjectURL(blob);
    preview.src = previewUrl;
    preview.hidden = false;
    message('Voice preview ready.');
  });
  showScene();
  if (!clean) return;

  get('voiceFile').onchange = (event) => setTake(event.target.files[0] || null);
  get('reuseOriginal').onclick = () => doAction(get('reuseOriginal'), async () => {
    const response = await fetch(sceneApi(scene()) + '/voice?original=true');
    if (!response.ok) throw new Error('The original recording could not be loaded.');
    setTake(await response.blob());
    message('Original recording loaded.');
  });
  get('markStart').onclick = () => { if (take) get('cutStart').value = raw.currentTime.toFixed(2); };
  get('markEnd').onclick = () => { if (take) get('cutEnd').value = raw.currentTime.toFixed(2); };
  get('addVoiceCut').onclick = () => {
    const start = get('cutStart').value, end = get('cutEnd').value;
    if (!start || !end || Number(start) < 0 || Number(end) > 180 || Number(end) <= Number(start)) {
      message('Enter a valid start and end, up to 180 seconds.', true);
      return;
    }
    if (cuts.length === 30) { message('You can add up to 30 cuts per take.', true); return; }
    cuts.push([Number(start), Number(end)]);
    renderCuts();
    get('cutStart').value = get('cutEnd').value = '';
    status.hidden = true;
  };
  if (get('suggestFillers')) get('suggestFillers').onclick = () => doAction(get('suggestFillers'), async () => {
    const analyzed = take;
    const form = new FormData();
    form.append('file', take, take.name || 'recording');
    message('Checking for filler words…');
    const result = await FB.media(sceneApi(scene()) + '/filler-suggestions', form);
    if (take !== analyzed) return;
    const { suggestions } = JSON.parse(await result.text());
    const list = get('fillerResults');
    list.replaceChildren();
    for (const item of suggestions) {
      const review = FB.el('button', { class: 'btn btn-small', type: 'button' }, 'Listen at ' + item.start.toFixed(2) + ' s');
      review.onclick = () => { raw.currentTime = Math.max(0, item.start - .2); raw.play().catch(() => {}); };
      const accept = FB.el('button', { class: 'btn btn-small', type: 'button' }, 'Cut “' + item.word + '” at ' + item.start.toFixed(2) + ' s');
      accept.onclick = () => {
        if (cuts.length === 30) { message('You can add up to 30 cuts per take.', true); return; }
        cuts.push([item.start, item.end]);
        accept.disabled = true;
        renderCuts();
      };
      const actions = FB.el('div', { class: 'row-gap workspace-action' });
      actions.append(review, accept);
      list.append(actions);
    }
    message(suggestions.length ? 'Review each suggestion before adding its cut.' : 'No clear filler words found. You can still add a cut manually.');
  });

  const start = get('startRecording'), stop = get('stopRecording');
  start.onclick = async () => {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      message('Recording needs HTTPS or localhost and a supported browser. You can upload an audio file.', true);
      return;
    }
    start.disabled = true;
    selection.disabled = true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      setTake(null);
      recorder = new MediaRecorder(stream);
      const chunks = [];
      recorder.ondataavailable = ({ data }) => { if (data.size) chunks.push(data); };
      recorder.onstop = () => {
        stream.getTracks().forEach((track) => track.stop());
        clearTimeout(timer);
        setTake(new Blob(chunks, { type: recorder.mimeType || chunks[0]?.type || 'audio/webm' }));
        stop.disabled = true;
        start.disabled = selection.disabled = false;
        message('Recording ready. Listen and mark any cuts before saving.');
      };
      recorder.start();
      stop.disabled = false;
      timer = setTimeout(() => { if (recorder.state === 'recording') recorder.stop(); }, 165000);
      message('Recording…');
    } catch (error) {
      stream?.getTracks().forEach((track) => track.stop());
      start.disabled = selection.disabled = false;
      message('Microphone unavailable. Check your browser permission or upload a take.', true);
    }
  };
  stop.onclick = () => { if (recorder?.state === 'recording') recorder.stop(); };
  clean.onclick = async () => {
    const row = scene();
    busy = true;
    clean.disabled = selection.disabled = start.disabled = true;
    const form = new FormData();
    form.append('file', take, take.name || 'recording');
    form.append('trim', String(get('trimVoice').checked));
    form.append('denoise', String(get('denoiseVoice').checked));
    form.append('cuts', JSON.stringify(cuts));
    message('Cleaning your take…');
    try {
      await FB.media(sceneApi(row) + '/voice', form);
      row.narration_audio_path = row.voice_source_path = true;
      showScene();
      message('Cleaned take saved for this scene.');
    } catch (error) { message(error.message, true); }
    finally {
      busy = false;
      clean.disabled = !take;
      selection.disabled = start.disabled = false;
    }
  };
  window.addEventListener('pagehide', () => stream?.getTracks().forEach((track) => track.stop()));
})();
