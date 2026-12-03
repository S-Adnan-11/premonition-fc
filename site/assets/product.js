/* Progressive filtering of content that is already present in the document. */
'use strict';
for (const scope of document.querySelectorAll('[data-filter-scope]')) {
  const controls = scope.querySelector('[data-filters]');
  if (!controls) continue;
  const search = controls.querySelector('[data-search]');
  const status = controls.querySelector('[data-status]');
  const season = controls.querySelector('[data-season]');
  const items = [...scope.querySelectorAll('[data-filter-item]')];
  const count = controls.querySelector('[data-count]');
  const empty = scope.querySelector('[data-empty]');
  const reset = controls.querySelector('[data-reset]');
  function update() {
    const query = search.value.trim().toLocaleLowerCase('en-GB');
    let visible = 0;
    for (const item of items) {
      const matches = (!query || item.dataset.searchText.toLocaleLowerCase('en-GB').includes(query)) &&
        (!status || !status.value || item.dataset.status === status.value) &&
        (!season || !season.value || item.dataset.season === season.value);
      item.hidden = !matches;
      if (matches) visible++;
    }
    count.textContent = `${visible} of ${items.length} shown · record totals unchanged`;
    empty.hidden = visible !== 0;
    reset.hidden = !query && (!status || !status.value) && (!season || !season.value);
  }
  controls.hidden = false;
  search.addEventListener('input', update);
  status?.addEventListener('change', update);
  season?.addEventListener('change', update);
  reset.addEventListener('click', () => {
    search.value = '';
    if (status) status.value = '';
    if (season) season.value = '';
    update();
    search.focus();
  });
  update();
}
for (const img of document.querySelectorAll('.crest img')) {
  const unavailable = () => { img.hidden = true; img.parentElement.classList.add('crest-unavailable'); };
  img.addEventListener('error', unavailable);
  if (img.complete && img.naturalWidth === 0) unavailable();
}
