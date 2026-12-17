(() => {
  const section = document.querySelector('#monsoon');
  if (!section) return;
  const get = name => section.querySelector('#monsoon-' + name);
  const views = {
    'storm_response.png': ['Storm response', 'Rain, inlet flow, moat stage, interval-average outfall flow and tagged-water turnover.'],
    'ponding_and_losses.png': ['Ponding and losses', 'Peak and remaining water depth, time wet after the event, and losses to the atmosphere and ground.'],
    'storm_animation.gif': ['Play recession', 'Water depth and the separately tagged storm-end moat water, aligned to the end of each event.'],
  };
  const labels = {
    controlled: '60 mm · four matched rainfall and soil cases',
    historical: 'Historical replay · 2004, 2013 and 2020',
    'comparison.csv': 'Case comparison CSV',
    'summary.json': 'Water and tag budgets JSON',
    'rainfall_events.csv': 'Rainfall events CSV',
    'rolling_event_counts.csv': 'Rolling 7, 14 and 30 day event counts CSV',
    'seasonal_water_balance_timeseries.csv': 'Seasonal soil, rainfall and estimated inflow CSV',
    'candidate_upstream_basin.tif': 'Provisional contributing area GeoTIFF',
  };
  const resultURL = (suite, name) => '/monsoon-results/' + encodeURIComponent(suite) + '/' + encodeURIComponent(name);
  const link = (suite, name) => {
    const element = document.createElement('a');
    element.href = resultURL(suite, name);
    element.textContent = labels[name] || name.replace(/_/g, ' ');
    return element;
  };
  const image = get('figure');
  image.addEventListener('load', () => { get('image-status').hidden = true; });
  image.addEventListener('error', () => {
    get('image-status').textContent = 'The figure could not be loaded.';
    get('image-status').hidden = false;
  });
  const chooseView = (run, name) => {
    for (const button of get('views').children) {
      button.setAttribute('aria-pressed', String(button.dataset.file === name));
    }
    image.alt = views[name][1];
    image.src = resultURL(run.id, name);
    image.hidden = false;
    get('caption').textContent = views[name][1];
    get('full').href = image.src;
  };
  const chooseRun = run => {
    const names = Object.keys(views).filter(name => run.files.includes(name));
    get('views').replaceChildren(...names.map(name => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = views[name][0];
      button.dataset.file = name;
      button.setAttribute('aria-controls', 'monsoon-figure');
      button.addEventListener('click', () => chooseView(run, name));
      return button;
    }));
    if (names.length) chooseView(run, names[0]);
    get('downloads').replaceChildren(...run.files
      .filter(name => !Object.hasOwn(views, name))
      .map(name => link(run.id, name)));
  };
  fetch('/api/monsoon/status').then(response => {
    if (!response.ok) throw new Error('Status unavailable');
    return response.json();
  }).then(data => {
    const work = ['controlled', 'historical']
      .map(kind => data.working.find(run => run.kind === kind))
      .filter(Boolean);
    get('status').textContent = work.map(run => {
      const label = run.kind === 'controlled' ? '60 mm comparison' : 'Historical replay';
      const count = run.cases.filter(row => row.status === 'complete').length;
      const active = run.cases.filter(row => row.status === 'running').length;
      const queued = run.cases.every(row => row.status === 'queued');
      const suffix = active ? ' · ' + active + ' started'
        : queued && run.depends_on ? ' · awaiting controlled verification'
          : queued ? ' · queued' : '';
      return label + ' · ' + count + '/' + run.cases.length + ' cases computed'
        + suffix + (run.job ? ' · Slurm ' + run.job : ' · prepared');
    }).join(' | ') || (data.published.length ? 'Verified hydraulics on the 2 m moat grid. Field inputs are provisional.'
      : 'Monsoon results will appear here after verification.');
    if (data.forcing.length) {
      get('forcing-links').replaceChildren(...data.forcing.map(name => link('forcing', name)));
      get('forcing').hidden = false;
    }
    if (!data.published.length) return;
    const selector = get('suite');
    const runs = [...data.published].sort((a, b) => Number(a.kind !== 'controlled') - Number(b.kind !== 'controlled'));
    for (const run of runs) {
      const version = run.id.split('_')[1];
      selector.add(new Option(labels[run.kind] + ' · ' + version.slice(0, 8), run.id));
    }
    selector.addEventListener('change', () => chooseRun(runs.find(run => run.id === selector.value)));
    get('published').hidden = false;
    chooseRun(runs[0]);
  }).catch(() => {
    get('status').textContent = 'Run status could not be loaded. Refresh to try again.';
  });
})();
