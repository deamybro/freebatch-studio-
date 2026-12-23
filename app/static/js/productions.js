(async function () {
  const list = document.getElementById('productionsList');
  const empty = document.getElementById('productionsEmpty');
  try {
    const data = await FB.api('/api/productions');
    empty.hidden = data.productions.length !== 0;
    data.productions.forEach((p) => {
      const card = FB.el('a', { class: 'production-card', href: '/productions/' + p.id });
      if (p.thumbnail_url) card.appendChild(FB.el('img', { class: 'production-cover', src: p.thumbnail_url, alt: '', loading: 'lazy' }));
      const head = FB.el('div', { class: 'production-card-head' });
      head.appendChild(FB.el('span', { class: 'production-id' }, p.series_id ? 'Episode' : 'Production'));
      head.appendChild(FB.badge(p.status));
      card.appendChild(head);
      card.appendChild(FB.el('h2', null, p.title));
      card.appendChild(FB.el('p', { class: 'muted clamp-two' }, p.brief || 'No creative brief supplied.'));
      const stats = FB.el('div', { class: 'production-card-stats' });
      stats.appendChild(FB.el('span', null, (p.scene_count || 0) + ' scenes'));
      stats.appendChild(FB.el('span', null, FB.fmtElapsed(p.planned_duration_seconds || 0)));
      stats.appendChild(FB.el('span', null, p.aspect_ratio + ' · ' + p.resolution));
      card.appendChild(stats);
      list.appendChild(card);
    });
  } catch (error) {
    list.appendChild(FB.el('div', { class: 'alert alert-danger' }, error.message));
  }
})();
