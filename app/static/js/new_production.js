(function () {
  const autoForm = document.getElementById('autoProductionForm');
  const seriesId = Number(autoForm.dataset.seriesId) || null;
  const output = document.getElementById('autoOutput');
  const autoCharacters = document.getElementById('autoCharacters');
  const characterForm = document.getElementById('characterForm');
  const characterStatus = document.getElementById('characterStatus');
  const scriptField = document.getElementById('autoScript');
  const scriptCount = document.getElementById('autoScriptCount');
  const checkScript = document.getElementById('checkAutoScript');
  const scriptCheckResult = document.getElementById('autoScriptCheckResult');
  const maxScriptChars = Number(scriptField.dataset.maxChars);
  const durationField = document.getElementById('autoDuration');
  const customSeconds = document.getElementById('autoCustomSeconds');
  let characters = [];
  let motionReferencesReady = false;
  let lengthChosen = false;
  let checkingScript = false;

  function selectedCharacters(container) {
    return Array.from(container.querySelectorAll('input:checked'), (input) => Number(input.value));
  }

  function renderCharacterOptions(container) {
    const selected = selectedCharacters(container);
    container.replaceChildren();
    if (!characters.length) {
      container.appendChild(FB.el('p', { class: 'muted' }, seriesId
        ? 'Choose reusable portraits on the series page.' : 'Save a character portrait above to get started.'));
    }
    characters.forEach((character) => {
      const option = FB.el('label', { class: 'character-option' });
      const input = FB.el('input', { type: 'checkbox', value: character.id });
      input.checked = selected.includes(character.id);
      const portrait = FB.el('img', {
        src: '/api/characters/' + character.id + '/portrait', alt: '', loading: 'lazy',
      });
      option.append(input, portrait, FB.el('span', null, character.name));
      container.appendChild(option);
    });
  }

  function refreshCharacterOptions() {
    renderCharacterOptions(autoCharacters);
    document.querySelectorAll('.scene-characters').forEach(renderCharacterOptions);
  }

  async function loadCharacters() {
    try {
      const library = await FB.api('/api/characters' + (seriesId ? '?series_id=' + seriesId : ''));
      characters = library.characters;
      motionReferencesReady = library.motion_ready;
      refreshCharacterOptions();
      updateAutoMode();
    } catch (error) {
      characterStatus.textContent = 'Could not load saved portraits. ' + error.message;
      autoCharacters.replaceChildren(FB.el('p', null, 'Could not load saved portraits.'));
    }
  }

  characterForm.onsubmit = async (event) => {
    event.preventDefault();
    const save = characterForm.querySelector('button');
    const data = new FormData(characterForm);
    save.disabled = true;
    characterStatus.textContent = 'Saving portrait…';
    try {
      const response = await fetch('/api/characters', {
        method: 'POST', headers: { 'X-CSRF-Token': FB.TOKEN }, body: data,
      });
      const character = await response.json();
      if (!response.ok) {
        const detail = character.detail;
        throw new Error(typeof detail === 'string' ? detail : (detail?.[0]?.msg || 'Could not save portrait.'));
      }
      characterForm.reset();
      characterStatus.textContent = 'Saved ' + character.name + '. Use that name in a prompt or select the portrait below.';
      await loadCharacters();
      document.getElementById('autoCharacterSelector').open = true;
    } catch (error) {
      characterStatus.textContent = error.message;
    } finally {
      save.disabled = false;
    }
  };

  function validateCast(ids, mode) {
    if (ids.length > 5) throw new Error('Choose at most five characters for each shot or automatic production.');
    if (ids.length && mode === 'motion' && !motionReferencesReady) {
      throw new Error('Motion references require private R2 storage. Choose narrated still images to use these portraits.');
    }
  }

  function updateLength() {
    const hasScript = Boolean(scriptField.value.trim());
    durationField.querySelector('[value="fit"]').disabled = !hasScript;
    if (!lengthChosen || (durationField.value === 'fit' && !hasScript)) {
      durationField.value = hasScript ? 'fit' : '30';
    }
    const custom = output.value !== 'image' && durationField.value === 'custom';
    document.getElementById('autoCustomLength').hidden = !custom;
    customSeconds.disabled = !custom;
    customSeconds.required = custom;
    document.getElementById('autoLengthHelp').textContent = durationField.value === 'fit'
      ? 'Keeps the spoken lines in order and estimates the runtime. Use Check script length to preview the shot count.'
      : 'Studio plans toward this target. It may condense a script that needs more time.';
  }

  function updateScript() {
    const count = Array.from(scriptField.value.trim()).length;
    const excess = count - maxScriptChars;
    const message = excess > 0
      ? 'Remove ' + excess.toLocaleString() + ' characters or split the script into separate productions.'
      : '';
    scriptField.setCustomValidity(message);
    scriptField.setAttribute('aria-invalid', String(Boolean(message)));
    checkScript.disabled = checkingScript || count === 0 || excess > 0;
    scriptCount.textContent = message ||
      count.toLocaleString() + ' / ' + maxScriptChars.toLocaleString() + ' characters';
    updateLength();
  }

  function updateAutoMode() {
    const explainer = output.value === 'explainer';
    const video = output.value !== 'image';
    scriptField.disabled = !video;
    document.querySelectorAll('[data-video-only]').forEach((el) => { el.hidden = !video; });
    document.querySelectorAll('[data-image-only]').forEach((el) => { el.hidden = video; });
    document.querySelectorAll('[data-explainer-hide]').forEach((el) => {
      if (explainer) el.hidden = true;
      else if (!el.hasAttribute('data-video-only') && !el.hasAttribute('data-image-only')) el.hidden = false;
    });
    const ratioSelect = document.getElementById('autoRatio');
    if (ratioSelect && explainer) ratioSelect.value = '16:9';
    const button = document.getElementById('createFullVideo');
    const ready = video ? autoForm.dataset.googleReady === 'true' : autoForm.dataset.imageReady === 'true';
    button.disabled = !ready;
    button.textContent = explainer ? 'Create explainer' : (video ? 'Create video' : 'Create images');
    document.getElementById('autoReadiness').textContent = video ?
      (ready ? (explainer ? 'Gemini explainer ready' : 'Google planning ready') : 'Google AI key needed') :
      (ready ? 'Image generation ready' : 'Image provider needed');
    const descriptions = {
      image: 'Generates individual images directly from your prompt.',
      explainer: 'Gemini plans charts, timelines, stickman poses, and voiceover - rendered 100% locally at 30 fps with zero image API quota.',
      stills: 'Generates one still per scene and joins the images with narration.',
      motion: 'Generates a motion clip per scene and joins the clips with narration.',
    };
    document.getElementById('autoModeHelp').textContent = descriptions[output.value];
    document.getElementById('motionReferenceNote').hidden = output.value !== 'motion' || motionReferencesReady;
    const providerSelect = document.getElementById('autoMediaProvider');
    if (providerSelect) {
      const wantMedia = output.value === 'motion' ? 'video' : 'image';
      Array.from(providerSelect.options).forEach((opt) => {
        if (!opt.dataset.media) return;
        const allowed = opt.dataset.media === wantMedia;
        opt.hidden = !allowed;
        opt.disabled = !allowed;
      });
      const currentOpt = providerSelect.selectedOptions[0];
      if (currentOpt && currentOpt.disabled) providerSelect.value = 'auto';
    }
    updateScript();
  }
  scriptField.addEventListener('input', () => {
    scriptCheckResult.hidden = true;
    updateScript();
  });
  checkScript.onclick = async () => {
    const script = scriptField.value.trim();
    checkingScript = true;
    updateScript();
    scriptCheckResult.textContent = 'Checking script…';
    scriptCheckResult.hidden = false;
    try {
      const snappyEl = document.getElementById('autoSnappyPacing');
      const report = await FB.post('/api/productions/check-script', {
        script,
        snappy: Boolean(snappyEl && snappyEl.checked && output.value === 'stills'),
      });
      if (script !== scriptField.value.trim()) return;
      const summary = report.spoken_words.toLocaleString() + ' spoken words · ' +
        report.shot_count.toLocaleString() + ' planned shots · about ' + FB.fmtElapsed(report.estimated_seconds);
      scriptCheckResult.textContent = report.issue ? summary + '. ' + report.issue : summary + ' · ready to plan';
    } catch (error) {
      if (script === scriptField.value.trim()) scriptCheckResult.textContent = error.message;
    } finally {
      checkingScript = false;
      updateScript();
    }
  };
  durationField.addEventListener('change', () => { lengthChosen = true; updateLength(); });
  output.onchange = updateAutoMode;
  updateAutoMode();
  if (autoForm) autoForm.onsubmit = async (event) => {
    event.preventDefault();
    const errorBox = document.getElementById('autoProductionError');
    const button = document.getElementById('createFullVideo');
    const video = output.value !== 'image';
    errorBox.hidden = true; button.disabled = true; button.textContent = video ? 'Planning production…' : 'Generating image…';
    try {
      const cast = selectedCharacters(autoCharacters);
      const mediaProviderEl = document.getElementById('autoMediaProvider');
      const mediaProvider = mediaProviderEl ? mediaProviderEl.value : 'auto';
      const explainer = output.value === 'explainer';
      if (!explainer && !(output.value === 'motion' && mediaProvider === 'nvidia_video')) {
        validateCast(cast, output.value);
      }
      if (!video) {
        const batch = await FB.post('/api/images/auto', {
          prompt: document.getElementById('autoIdea').value.trim(),
          count: Number(document.getElementById('autoImageCount').value),
          aspect_ratio: document.getElementById('autoRatio').value,
          quality: document.getElementById('autoImageQuality').value,
          provider: mediaProvider,
          character_reference_ids: cast,
        });
        window.location.href = '/batches/' + batch.id;
        return;
      }
      const fitScript = durationField.value === 'fit';
      const voiceSelect = document.getElementById('autoVoice');
      const stylePresetEl = document.getElementById('autoStylePreset');
      const framingModeEl = document.getElementById('autoFramingMode');
      const snappyEl = document.getElementById('autoSnappyPacing');
      const captionsEl = document.getElementById('autoBurnCaptions');
      const sfxEl = document.getElementById('autoSfxEnabled');
      const multiVoiceEl = document.getElementById('autoMultiVoice');
      const captionStyleEl = document.getElementById('autoCaptionStyle');
      const musicStyleEl = document.getElementById('autoMusicStyle');
      const factCheckEl = document.getElementById('autoFactCheck');
      const created = await FB.post('/api/productions/auto', {
        idea: document.getElementById('autoIdea').value.trim(),
        visuals_mode: explainer ? 'stills' : output.value,
        render_engine: explainer ? 'explainer' : 'media',
        media_provider: mediaProvider,
        script: scriptField.value.trim() || null,
        visual_style: document.getElementById('autoVisualStyle').value.trim(),
        edit_style: document.getElementById('autoEditStyle').value,
        style_preset: stylePresetEl ? stylePresetEl.value : 'auto',
        framing_mode: framingModeEl ? framingModeEl.value : 'auto',
        snappy_pacing: Boolean(snappyEl ? snappyEl.checked : false),
        captions_enabled: Boolean(captionsEl ? captionsEl.checked : true),
        sfx_enabled: Boolean(sfxEl ? sfxEl.checked : true),
        multi_voice_enabled: Boolean(multiVoiceEl ? multiVoiceEl.checked : true),
        caption_style: captionStyleEl ? captionStyleEl.value : 'cinematic',
        music_style: musicStyleEl ? musicStyleEl.value : 'auto',
        auto_fact_check: Boolean(factCheckEl ? factCheckEl.checked : false),
        fit_script: fitScript,
        duration_seconds: fitScript ? 30 : Number(durationField.value === 'custom' ? customSeconds.value : durationField.value),
        aspect_ratio: explainer ? '16:9' : document.getElementById('autoRatio').value,
        resolution: document.getElementById('autoResolution').value,
        fps: explainer ? 30 : 24,
        language: document.getElementById('autoLanguage').value.trim() || 'en',
        voice: voiceSelect ? (voiceSelect.value || null) : null,
        auto_start: document.getElementById('autoStart').checked,
        character_reference_ids: explainer ? [] : cast,
        series_id: seriesId,
      });
      window.location.href = '/productions/' + created.id;
    } catch (error) {
      errorBox.textContent = error.message; errorBox.hidden = false;
      updateAutoMode();
    }
  };

  const list = document.getElementById('sceneList');
  const form = document.getElementById('productionForm');
  const errorBox = document.getElementById('formError');
  const durationSummary = document.getElementById('durationSummary');
  let sceneNumber = 0;

  function addScene(data) {
    sceneNumber += 1;
    const item = FB.el('article', { class: 'scene-editor', 'data-scene': sceneNumber });
    item.innerHTML = '<div class="scene-editor-head"><span class="scene-index">SCENE ' + String(sceneNumber).padStart(2, '0') + '</span><button type="button" class="btn btn-small btn-danger remove-scene">Remove</button></div>' +
      '<div class="field-grid three"><div><label>Scene title</label><input class="scene-title" maxlength="120" placeholder="Opening hook"></div><div><label>Duration</label><select class="scene-duration"><option value="4">4 seconds</option><option value="5" selected>5 seconds</option><option value="8">8 seconds</option><option value="10">10 seconds</option><option value="12">12 seconds</option></select></div>' +
      '<div><label for="scene-transition-' + sceneNumber + '">Scene transition</label><select id="scene-transition-' + sceneNumber + '" class="scene-transition"><option value="cut">Cut</option><option value="crossfade">Crossfade</option><option value="dip_to_black">Dip to black</option><option value="slide_left">Slide left</option><option value="slide_right">Slide right</option><option value="fade_in">Fade in from black</option><option value="fade_out">Fade out to black</option></select></div></div>' +
      '<label>Visual direction</label><textarea class="scene-visual" rows="3" required maxlength="5000" placeholder="Subject, action, environment, camera, lighting and mood."></textarea>' +
      '<label>Narration</label><textarea class="scene-narration" rows="2" maxlength="5000" placeholder="Words spoken during this scene."></textarea>' +
      '<details class="character-selector"><summary>Characters in this scene</summary><p class="muted">Saved names in the visual direction are matched automatically. Select any other characters who should appear.</p><div class="character-options scene-characters" role="group" aria-label="Scene cast"></div></details>' +
      '<details><summary>Negative prompt</summary><textarea class="scene-negative" rows="2" maxlength="2000" placeholder="Visual elements to avoid."></textarea></details>';
    const value = data || {};
    item.querySelector('.scene-title').value = value.title || '';
    item.querySelector('.scene-visual').value = value.visual_prompt || '';
    item.querySelector('.scene-narration').value = value.narration || '';
    item.querySelector('.remove-scene').onclick = () => { item.remove(); renumber(); updateDuration(); };
    item.querySelector('.scene-duration').onchange = updateDuration;
    renderCharacterOptions(item.querySelector('.scene-characters'));
    list.appendChild(item);
    updateDuration();
  }

  function renumber() {
    Array.from(list.children).forEach((item, index) => {
      item.querySelector('.scene-index').textContent = 'SCENE ' + String(index + 1).padStart(2, '0');
    });
  }

  function updateDuration() {
    const seconds = Array.from(document.querySelectorAll('.scene-duration')).reduce((sum, el) => sum + Number(el.value), 0);
    durationSummary.textContent = list.children.length + ' scenes · approximately ' + FB.fmtElapsed(seconds);
  }

  document.getElementById('addScene').onclick = () => addScene();
  addScene();

  form.onsubmit = async (event) => {
    event.preventDefault();
    errorBox.hidden = true;
    const scenes = Array.from(list.children).map((item) => ({
      title: item.querySelector('.scene-title').value.trim() || null,
      narration: item.querySelector('.scene-narration').value.trim() || null,
      visual_prompt: item.querySelector('.scene-visual').value.trim(),
      negative_prompt: item.querySelector('.scene-negative').value.trim() || null,
      duration_seconds: Number(item.querySelector('.scene-duration').value),
      transition: item.querySelector('.scene-transition').value,
      character_reference_ids: selectedCharacters(item.querySelector('.scene-characters')),
    }));
    if (!scenes.length) { errorBox.textContent = 'Add at least one scene.'; errorBox.hidden = false; return; }
    const button = document.getElementById('createProduction');
    button.disabled = true;
    try {
      const mode = document.getElementById('manualVisualsMode').value;
      scenes.forEach((scene) => validateCast(scene.character_reference_ids, mode));
      const created = await FB.post('/api/productions', {
        title: document.getElementById('title').value.trim(),
        brief: document.getElementById('brief').value.trim() || null,
        script: document.getElementById('script').value.trim(),
        aspect_ratio: document.getElementById('ratio').value,
        resolution: document.getElementById('resolution').value,
        visuals_mode: mode,
        series_id: seriesId,
        fps: Number(document.getElementById('fps').value),
        language: document.getElementById('language').value.trim(),
        voice: document.getElementById('voice').value.trim() || null,
        scenes: scenes,
      });
      window.location.href = '/productions/' + created.id;
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      button.disabled = false;
    }
  };
  loadCharacters();
})();
