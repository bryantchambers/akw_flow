(() => {
  const panel = document.querySelector('#preliminary-run');
  const figure = panel.querySelector('#preliminary-figure');
  const caption = panel.querySelector('#preliminary-caption');
  const status = panel.querySelector('#preliminary-status');
  const full = panel.querySelector('#preliminary-full');
  const controls = panel.querySelectorAll('button[data-result]');
  const views = {
    response: ['storm_response.png', 'Moat storage, tagged water remaining in the domain, and tagged water arriving in the moat.'],
    animation: ['storm_pulse_and_ponding.gif', 'Blue shows water depth. Pink marks water from the inlet pulse. Select another view to stop playback.'],
    pools: ['persistent_pool_candidates.png', 'Shallow, slow water that persists across storms, with a separate map for ground that started dry.'],
    losses: ['retention_and_water_loss.png', 'Depth, ponding duration, tagged water exposure, evaporation and infiltration for the three storms.'],
    setup: ['model_setup.png', 'The inlet at A, provisional spill crest at B, and southwest and southeast model exits.'],
  };

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }

  figure.addEventListener('load', () => showStatus(''));
  figure.addEventListener('error', () => showStatus('This result is currently unavailable.'));
  if (figure.complete && figure.naturalWidth === 0) {
    showStatus('This result is currently unavailable.');
  }

  for (const control of controls) {
    control.addEventListener('click', () => {
      if (control.getAttribute('aria-pressed') === 'true') return;
      const [file, description] = views[control.dataset.result];
      for (const other of controls) other.setAttribute('aria-pressed', String(other === control));
      const url = '/preliminary-results/' + file;
      full.href = url;
      caption.textContent = description;
      showStatus(control.dataset.result === 'animation' ? 'Loading the 14 MB animation…' : 'Loading figure…');
      figure.alt = description;
      figure.src = url;
    });
  }
})();
