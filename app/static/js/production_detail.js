(function () {
  const page = document.getElementById('productionPage');
  const id = page.dataset.productionId;
  const player = document.getElementById('finalPlayer');
  const playback = document.getElementById('finalPlayback');
  const failure = document.getElementById('productionFailure');
  const fallbackImages = document.getElementById('fallbackImages');
  const retryGeneration = document.getElementById('retryGeneration');
  const recoveryError = document.getElementById('recoveryError');
  let batchId = null;
  let visibleScenes = '';
  let recovering = false;
  const finalUrl = '/api/productions/' + id + '/final';
  document.getElementById('downloadFinalVideo').href = finalUrl + '?download=true';
  playback.onloadedmetadata = () => {
    const duration = document.getElementById('finalDuration');
    duration.textContent = 'Export duration: ' + FB.fmtElapsed(playback.duration);
    duration.hidden = false;
  };
  document.getElementById('finalVideo').onclick = () => {
    player.scrollIntoView({ block: 'start' });
    playback.play().catch(() => { /* The native player also offers a play control. */ });
  };
  const stages = [
    'draft', 'generating', 'ready_to_assemble', 'narrating',
    'assembling', 'quality_check', 'completed',
  ];

  async function refresh() {
    try {
      const p = await FB.api('/api/productions/' + id);
      batchId = p.generation_batch_id;
      const failedScenes = p.scenes.filter(scene => scene.status === 'failed');
      const generationStopped = p.status === 'needs_attention' && failedScenes.length > 0;
      const usedImageFallback = p.events.some(event => event.event_type === 'image_fallback_started');
      const hasMotion = p.scenes.some(scene => scene.generation_provider === 'agnes_video');
      const visuals = p.visuals_mode === 'stills' ? 'Still images' :
        (usedImageFallback ? (hasMotion ? 'Motion clips and still images' : 'Narrated still images') : 'Motion clips');
      document.getElementById('productionMeta').textContent = visuals + ' · ' + p.aspect_ratio + ' · ' + p.resolution + ' · ' + p.fps + ' fps · ' + FB.fmtElapsed(p.target_duration_seconds || 0);
      const status = document.getElementById('productionStatus'); status.innerHTML = ''; status.appendChild(FB.badge(p.status));
      renderStages(generationStopped ? 'generating' : p.status);
      const sceneSnapshot = JSON.stringify([p.scenes.map(({ updated_at, ...scene }) => scene), p.characters]);
      if (sceneSnapshot !== visibleScenes) {
        visibleScenes = sceneSnapshot;
        renderScenes(p.scenes, p.characters);
      }
      document.getElementById('productionScript').textContent = p.script ? p.script.content : '';
      document.getElementById('productionBrief').textContent = p.brief || '';
      const scriptStatus = document.getElementById('scriptStatus'); scriptStatus.innerHTML = ''; scriptStatus.appendChild(FB.badge(p.script ? p.script.status : 'draft'));
      document.getElementById('approveScript').hidden =
        p.auto_run || p.status !== 'draft' || (p.script && p.script.status === 'approved');
      document.getElementById('startProduction').hidden =
        p.auto_run || p.status !== 'draft' || !p.script || p.script.status !== 'approved';
      fallbackImages.hidden = !p.can_use_image_fallback;
      retryGeneration.hidden = !batchId || !generationStopped ||
        !p.scenes.every(scene => ['failed', 'completed', 'cancelled'].includes(scene.status));
      fallbackImages.disabled = retryGeneration.disabled = recovering;
      const assemble = document.getElementById('assembleProduction');
      const taskFailed = p.status === 'needs_attention' && p.tasks.some(task => task.status === 'failed');
      assemble.hidden = !taskFailed && (p.auto_run || p.status !== 'ready_to_assemble');
      assemble.disabled = assemble.hidden;
      assemble.textContent = taskFailed ? 'Retry assembly' : 'Assemble final';
      let failureText = p.error_message || '';
      if (generationStopped) {
        const unavailable = failedScenes.every(scene =>
          scene.generation_provider === 'agnes_video' && scene.generation_error_type === 'server'
        );
        const count = failedScenes.length + ' of ' + p.scenes.length + ' scenes failed. ';
        failureText = count + (unavailable ? 'Agnes Video returned a server error. ' : '') +
          (p.can_use_image_fallback
            ? 'Retry the motion provider or use still images for the failed scenes.'
            : 'See each failed scene for details.');
      } else if (p.status === 'needs_attention' && p.scenes.some(scene => scene.status === 'cancelled')) {
        failureText = 'Scene generation was cancelled before all visuals were ready.';
      }
      failure.textContent = failureText;
      failure.hidden = p.status !== 'needs_attention' || !failureText;
      const finalReady = p.status === 'completed' && Boolean(p.final_output_path);
      document.getElementById('finalVideo').hidden = !finalReady;
      player.hidden = !finalReady;
      if (finalReady && !playback.hasAttribute('src')) playback.src = finalUrl;
      renderCapabilities(p);
      renderMusic(p);
      renderFactCheck(p);
      if (p.generation_batch_id) {
        const notice = document.getElementById('productionNotice');
        notice.hidden = false;
        notice.innerHTML = (p.auto_run && ['generating', 'narrating', 'assembling', 'quality_check'].includes(p.status)
          ? '<strong>Full auto is active.</strong> ' : '') + 'Generation batch <a href="/batches/' +
          p.generation_batch_id + '">#' + p.generation_batch_id + '</a> is linked to this production.';
      }
    } catch (error) {
      const notice = document.getElementById('productionNotice'); notice.hidden = false; notice.textContent = error.message;
    }
  }

  function renderFactCheck(p) {
    const statusEl = document.getElementById('factCheckStatus');
    const summaryEl = document.getElementById('factCheckSummary');
    const claimsEl = document.getElementById('factCheckClaims');
    const sourcesEl = document.getElementById('factCheckSources');
    const dlEl = document.getElementById('downloadSources');
    if (!statusEl || !summaryEl || !claimsEl || !sourcesEl || !dlEl) return;
    const fc = p.fact_check;
    statusEl.innerHTML = '';
    claimsEl.innerHTML = '';
    sourcesEl.innerHTML = '';
    if (!fc) {
      statusEl.appendChild(FB.badge('draft'));
      summaryEl.textContent = 'Not checked yet. Run verification to audit numbers, dates, and sources.';
      dlEl.hidden = true;
      return;
    }
    const badgeState = fc.overall_status === 'verified' ? 'completed' : (fc.overall_status === 'needs_review' ? 'needs_attention' : 'draft');
    statusEl.appendChild(FB.badge(badgeState));
    const groundedTag = fc.grounded ? ' · Grounded web citations' : (fc.model === 'local-heuristic' ? ' · Offline heuristic check' : ' · Un-grounded audit');
    summaryEl.textContent = (fc.summary || '') + groundedTag;
    (fc.claims || []).forEach((item) => {
      const card = FB.el('div', { class: 'fact-claim' });
      const head = FB.el('div', { class: 'fact-claim-head' });
      head.appendChild(FB.el('span', { class: 'fact-verdict verdict-' + item.verdict }, item.verdict.replaceAll('_', ' ')));
      card.appendChild(head);
      card.appendChild(FB.el('p', { class: 'fact-claim-text' }, item.claim || ''));
      if (item.correction) card.appendChild(FB.el('p', { class: 'fact-claim-fix' }, 'Safer wording: ' + item.correction));
      if (item.evidence_note) card.appendChild(FB.el('p', { class: 'muted fact-claim-note' }, item.evidence_note));
      claimsEl.appendChild(card);
    });
    if ((fc.sources || []).length) {
      sourcesEl.appendChild(FB.el('div', { class: 'inspector-title' }, 'Referenced sources'));
      fc.sources.forEach((src) => {
        sourcesEl.appendChild(FB.el('a', {
          href: src.url, target: '_blank', rel: 'noopener noreferrer', class: 'fact-source-link',
        }, src.title || src.url));
      });
    }
    dlEl.href = '/api/productions/' + id + '/sources';
    dlEl.hidden = false;
  }

  const runFactCheckBtn = document.getElementById('runFactCheck');
  if (runFactCheckBtn) {
    runFactCheckBtn.onclick = async () => {
      runFactCheckBtn.disabled = true;
      runFactCheckBtn.textContent = 'Checking claims…';
      try {
        await FB.post('/api/productions/' + id + '/fact-check');
        await refresh();
      } catch (error) {
        recoveryError.textContent = error.message;
        recoveryError.hidden = false;
      } finally {
        runFactCheckBtn.disabled = false;
        runFactCheckBtn.textContent = 'Verify facts & sources';
      }
    };
  }

  function renderMusic(p) {
    const locked = ['narrating', 'assembling', 'completed'].includes(p.status);
    const status = document.getElementById('musicStatus');
    status.textContent = p.background_music_path ?
      'Track ready · ' + Math.round(Number(p.background_music_volume || 0.14) * 100) + '%' :
      'No track';
    document.getElementById('musicFile').disabled = locked;
    document.getElementById('musicVolume').disabled = locked;
    document.getElementById('uploadMusic').disabled = locked;
  }

  function renderCapabilities(p) {
    const ready = document.getElementById('mediaReadiness'); ready.innerHTML = '';
    ready.appendChild(FB.badge(p.capabilities.editing_ready ? 'completed' : 'needs_attention'));
    const tasks = document.getElementById('taskStatus'); tasks.innerHTML = '';
    const rows = [
      ['Editing engine', p.capabilities.editing_ready ? 'FFmpeg ready' : 'FFmpeg not configured'],
      ['Narration engine', p.capabilities.google_tts ? 'Google AI narration ready' : (p.capabilities.piper ? 'Local Piper ready' : 'Narration not configured')],
      ['Background tasks', (p.tasks || []).length ? p.tasks.map((t) => t.task_type + ': ' + t.status).join(' · ') : 'Not queued'],
    ];
    if (p.status === 'completed') rows.push(['Final export', 'Available']);
    rows.forEach((row) => { tasks.appendChild(FB.el('span', { class: 'k' }, row[0])); tasks.appendChild(FB.el('span', { class: 'v' }, row[1])); });
  }

  function renderStages(status) {
    const track = document.getElementById('stageTrack'); track.innerHTML = '';
    const activeIndex = stages.indexOf(status);
    stages.forEach((stage, index) => {
      const item = FB.el('div', { class: 'stage' + (index < activeIndex ? ' done' : '') + (index === activeIndex ? ' active' : '') });
      item.appendChild(FB.el('span', { class: 'stage-dot' }, index < activeIndex ? '✓' : String(index + 1)));
      item.appendChild(FB.el('span', null, stage.replaceAll('_', ' ')));
      track.appendChild(item);
    });
  }

  function renderScenes(scenes, characters) {
    const cast = new Map((characters || []).map((character) => [character.id, character]));
    const list = document.getElementById('productionScenes'); list.innerHTML = '';
    let completed = 0;
    scenes.forEach((scene) => {
      if (scene.status === 'completed') completed += 1;
      const item = FB.el('article', { class: 'scene-row' });
      item.appendChild(FB.el('div', { class: 'scene-number' }, String(scene.scene_index + 1).padStart(2, '0')));
      const body = FB.el('div', { class: 'scene-body' });
      const head = FB.el('div', { class: 'scene-row-head' });
      head.appendChild(FB.el('strong', null, scene.title || 'Untitled scene'));
      head.appendChild(FB.badge(scene.status));
      body.appendChild(head);
      body.appendChild(FB.el('p', null, scene.visual_prompt));
      if (scene.status === 'completed' && scene.generation_job_id) {
        const source = '/api/jobs/' + scene.generation_job_id + '/file';
        const visual = FB.el('details', { class: 'scene-preview' });
        visual.appendChild(FB.el('summary', null, 'Preview shot'));
        visual.addEventListener('toggle', () => {
          if (!visual.open || visual.children.length > 1) return;
          const motion = scene.generation_provider === 'agnes_video';
          visual.appendChild(FB.el(motion ? 'video' : 'img', motion
            ? { src: source, controls: '', playsinline: '', preload: 'none' }
            : { src: source, alt: scene.title || 'Generated still' }));
        });
        body.appendChild(visual);
      }
      if (scene.status === 'failed' && scene.error_message) {
        const provider = { agnes_video: 'Agnes Video', agnes_image: 'Agnes Image' }[scene.generation_provider];
        const details = [provider, scene.error_message,
          scene.generation_attempts ? scene.generation_attempts + ' attempts' : ''].filter(Boolean);
        body.appendChild(FB.el('p', { class: 'alert alert-danger' }, details.join(' · ')));
      }
      if (scene.character_reference_ids?.length) {
        const row = FB.el('div', { class: 'scene-cast', role: 'group', 'aria-label': 'Character references' });
        scene.character_reference_ids.forEach((id) => {
          const character = cast.get(id);
          if (!character) return;
          const chip = FB.el('span', { class: 'scene-character' });
          chip.append(FB.el('img', {
            src: '/api/characters/' + id + '/portrait', alt: '', loading: 'lazy',
          }), FB.el('span', null, character.name));
          row.appendChild(chip);
        });
        body.appendChild(row);
      }
      if (scene.narration) body.appendChild(FB.el('p', { class: 'scene-narration' }, '“' + scene.narration + '”'));
      body.appendChild(FB.el('div', { class: 'scene-meta' }, scene.duration_seconds + 's · ' + scene.transition.replaceAll('_', ' ')));
      item.appendChild(body); list.appendChild(item);
    });
    document.getElementById('sceneSummary').textContent = completed + '/' + scenes.length + ' generated';
  }

  document.getElementById('approveScript').onclick = async () => { await FB.post('/api/productions/' + id + '/approve-script'); refresh(); };
  document.getElementById('startProduction').onclick = async () => {
    const notice = document.getElementById('productionNotice');
    try {
      await FB.post('/api/productions/' + id + '/start');
      await refresh();
    } catch (error) {
      notice.textContent = error.message;
      notice.hidden = false;
    }
  };
  async function recoverGeneration(url) {
    if (recovering) return;
    recovering = fallbackImages.disabled = retryGeneration.disabled = true;
    recoveryError.hidden = true;
    try {
      await FB.post(url);
    } catch (error) {
      recoveryError.textContent = error.message;
      recoveryError.hidden = false;
    } finally {
      recovering = false;
      await refresh();
    }
  }
  fallbackImages.onclick = () => recoverGeneration('/api/productions/' + id + '/fallback-images');
  retryGeneration.onclick = () => recoverGeneration('/api/batches/' + batchId + '/retry-failed');
  document.getElementById('assembleProduction').onclick = async () => {
    const button = document.getElementById('assembleProduction');
    button.disabled = true;
    try {
      await FB.post('/api/productions/' + id + '/assemble');
      await refresh();
    } catch (error) {
      failure.textContent = error.message;
      failure.hidden = false;
      button.disabled = false;
    }
  };
  const musicVolume = document.getElementById('musicVolume');
  musicVolume.oninput = () => {
    document.getElementById('musicVolumeLabel').textContent = Math.round(Number(musicVolume.value) * 100) + '%';
  };
  document.getElementById('uploadMusic').onclick = async () => {
    const file = document.getElementById('musicFile').files[0];
    if (!file) { window.alert('Choose a licensed music file first.'); return; }
    const button = document.getElementById('uploadMusic');
    button.disabled = true;
    const form = new FormData();
    form.append('file', file);
    form.append('volume', musicVolume.value);
    try {
      const response = await fetch('/api/productions/' + id + '/background-music', {
        method: 'POST', headers: { 'X-CSRF-Token': FB.TOKEN }, body: form,
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || 'Music upload failed');
      await refresh();
    } catch (error) {
      window.alert(error.message);
      button.disabled = false;
    }
  };
  refresh(); setInterval(refresh, 5000);
})();
