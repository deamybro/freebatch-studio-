(() => {
  const get = (id) => document.getElementById(id);
  const workspace = get('thumbnailWorkspace');
  const base = '/api/productions/' + workspace.dataset.productionId + '/thumbnail';
  const canvas = get('thumbnailCanvas');
  const ctx = canvas.getContext('2d');
  const status = get('thumbnailStatus');
  const save = get('saveThumbnail');
  let background = null;
  let loadingImage = 0;

  function report(text, error = false) {
    status.textContent = text;
    status.className = 'alert ' + (error ? 'alert-danger' : 'alert-info');
    status.hidden = false;
  }

  function wrap(text, maxWidth) {
    const lines = [];
    let line = '';
    for (const word of text.split(/\s+/)) {
      const joined = line ? line + ' ' + word : word;
      if (line && ctx.measureText(joined).width > maxWidth) {
        lines.push(line);
        line = word;
      } else line = joined;
    }
    return [...lines, line];
  }

  function draw() {
    const tall = get('thumbnailFormat').value === 'tall';
    canvas.width = tall ? 720 : 1280;
    canvas.height = tall ? 1280 : 720;
    const { width, height } = canvas;
    ctx.fillStyle = '#15202d';
    ctx.fillRect(0, 0, width, height);
    const headline = get('thumbnailTitle').value.trim();
    canvas.setAttribute('aria-label', headline ? 'Thumbnail preview. Headline: ' + headline : 'Image-only thumbnail preview');
    if (!background) {
      ctx.fillStyle = '#dce7e6';
      ctx.font = '600 32px system-ui';
      ctx.textAlign = 'center';
      ctx.fillText('Choose a thumbnail image', width / 2, height / 2);
      return;
    }
    const ratio = Math.max(width / background.naturalWidth, height / background.naturalHeight);
    const scaledWidth = background.naturalWidth * ratio, scaledHeight = background.naturalHeight * ratio;
    ctx.drawImage(background, (width - scaledWidth) * Number(get('thumbnailCrop').value) / 100,
      (height - scaledHeight) / 2, scaledWidth, scaledHeight);
    const layout = get('thumbnailLayout').value;
    if (!headline || layout === 'none') return;
    const bottom = layout === 'bottom' || tall;
    const shade = bottom ? ctx.createLinearGradient(0, height, 0, height * .42) : ctx.createLinearGradient(0, 0, width * .8, 0);
    shade.addColorStop(0, 'rgba(5,10,20,.96)');
    shade.addColorStop(1, 'rgba(5,10,20,0)');
    ctx.fillStyle = shade;
    ctx.fillRect(0, 0, width, height);
    const inset = Math.round(width * .07);
    const maxWidth = bottom ? width - 2 * inset : width * .56;
    let size = tall ? 91 : 110;
    let lines;
    do {
      ctx.font = '850 ' + size + 'px system-ui';
      lines = wrap(headline, maxWidth);
      if (lines.length <= 3 && lines.every((line) => ctx.measureText(line).width <= maxWidth)) break;
      size -= 3;
    } while (size > 30);
    const lineHeight = size * 1.05;
    const y = bottom ? height - inset - lineHeight * (lines.length - 1) : height * .52 - lineHeight * (lines.length - 1) / 2;
    ctx.fillStyle = get('thumbnailColor').value;
    ctx.textBaseline = 'alphabetic';
    ctx.shadowColor = 'rgba(0,0,0,.8)';
    ctx.shadowBlur = 13;
    lines.forEach((line, index) => ctx.fillText(line, inset, y + index * lineHeight, maxWidth));
  }

  function useImage(source, revoke = false) {
    const generation = ++loadingImage;
    const image = new Image();
    image.onload = () => {
      if (revoke) URL.revokeObjectURL(source);
      if (generation !== loadingImage) return;
      background = image;
      save.disabled = false;
      status.hidden = true;
      draw();
    };
    image.onerror = () => {
      if (revoke) URL.revokeObjectURL(source);
      if (generation === loadingImage) report('This image could not be opened.', true);
    };
    image.src = source;
  }
  ['thumbnailTitle', 'thumbnailFormat', 'thumbnailLayout', 'thumbnailColor', 'thumbnailCrop'].forEach((id) =>
    get(id).addEventListener('input', draw));
  get('thumbnailFile').onchange = (event) => {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 15 * 1024 * 1024) { report('Choose an artwork file under 15 MB.', true); return; }
    useImage(URL.createObjectURL(file), true);
  };
  get('thumbnailScene').onchange = ({ target }) => { if (target.value) useImage('/api/jobs/' + target.value + '/file'); };
  get('smallPreview').onclick = ({ currentTarget }) => {
    const small = canvas.classList.toggle('thumbnail-small');
    currentTarget.setAttribute('aria-pressed', String(small));
  };
  if (get('useFrame')) get('useFrame').onclick = async () => {
    const button = get('useFrame');
    button.disabled = true;
    try {
      const response = await fetch(base + '/frame?second=' + encodeURIComponent(get('thumbnailSecond').value || '0'));
      if (!response.ok) throw new Error('No frame available at that time.');
      useImage(URL.createObjectURL(await response.blob()), true);
    } catch (error) { report(error.message, true); }
    finally { button.disabled = false; }
  };
  get('generateArt').onclick = async () => {
    const prompt = get('artPrompt').value.trim();
    if (prompt.length < 3) { report('Describe the artwork you want.', true); return; }
    const button = get('generateArt');
    button.disabled = true;
    try {
      const batch = await FB.post('/api/images/auto', {
        prompt: prompt + '\nArtwork for a video thumbnail, one clear focal subject. No lettering or logos.',
        count: 1, aspect_ratio: get('thumbnailFormat').value === 'tall' ? '9:16' : '16:9',
        series_id: Number(workspace.dataset.seriesId) || null,
      });
      get('artBatch').href = '/batches/' + batch.id;
      get('artBatch').hidden = false;
      report('Artwork is queued…');
      for (let attempt = 0; attempt < 45; attempt++) {
        const result = await FB.api('/api/batches/' + batch.id + '/jobs');
        const job = result.jobs[0];
        if (job?.status === 'completed') { useImage('/api/jobs/' + job.id + '/file'); return; }
        if (['failed', 'cancelled'].includes(job?.status)) throw new Error(job.error_message || 'The image job did not finish.');
        await new Promise((resolve) => setTimeout(resolve, 3000));
      }
      report('Artwork is still processing. The image job shows its progress.');
    } catch (error) { report(error.message, true); }
    finally { button.disabled = false; }
  };
  save.onclick = async () => {
    save.disabled = true;
    try {
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', .92));
      if (!blob) throw new Error('The thumbnail could not be converted to JPEG.');
      const form = new FormData();
      form.append('file', blob, 'thumbnail.jpg');
      await FB.media(base, form);
      get('downloadThumbnail').hidden = false;
      const saved = document.querySelector('.saved-thumbnail');
      if (saved) saved.src = base + '?v=' + Date.now();
      report('Thumbnail saved to this production.');
    } catch (error) { report(error.message, true); }
    finally { save.disabled = false; }
  };
  draw();
})();
