(() => {
  const status = document.getElementById('seriesStatus');
  function bind(id, action) {
    const form = document.getElementById(id);
    if (!form) return;
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const button = form.querySelector('button');
      button.disabled = true;
      status.hidden = true;
      try {
        await action(form);
      } catch (error) {
        status.textContent = error.message;
        status.className = 'alert alert-danger';
        status.hidden = false;
      } finally {
        button.disabled = false;
      }
    });
  }
  bind('createSeries', async () => {
    const series = await FB.post('/api/series', {
      name: document.getElementById('seriesName').value.trim(),
      description: document.getElementById('seriesDescription').value.trim(),
    });
    location.assign('/series/' + series.id);
  });
  bind('seriesCast', async (form) => {
    const characterIds = Array.from(form.querySelectorAll('input:checked'), (input) => Number(input.value));
    await FB.put('/api/series/' + form.dataset.seriesId + '/cast', { character_ids: characterIds });
    location.reload();
  });
  bind('assignSeries', async (form) => {
    const production = Number(document.getElementById('existingProduction').value);
    await FB.put('/api/productions/' + production + '/series', { series_id: Number(form.dataset.seriesId) });
    location.reload();
  });
})();
