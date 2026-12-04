// Builds an X search query from plain choices. The result stays editable.
(function () {
  const box = document.querySelector('[data-query-builder]');
  const target = document.getElementById('source_value');
  if (!box || !target) return;
  const topics = box.querySelector('[name=qb_topics]');
  const own = box.querySelector('[name=qb_own]');
  const region = box.querySelector('[name=qb_region]');
  const lang = box.querySelector('[name=qb_lang]');
  const count = document.getElementById('query-length');
  const OWN_WORK = ['"we built"', '"we\'re building"', '"just shipped"', '"just launched"', '"our startup"',
                    '"we\'re hiring"', '"I built"', '"my research"', '"our paper"', '"open sourced"'];

  function group(text) {
    const parts = text.split(/[,\n]+/).map(p => p.trim()).filter(Boolean)
      .map(p => (/\s/.test(p) && !/^".*"$/.test(p)) ? '"' + p.replace(/"/g, '') + '"' : p);
    if (!parts.length) return '';
    return parts.length === 1 ? parts[0] : '(' + parts.join(' OR ') + ')';
  }
  function build() {
    const pieces = [group(topics.value)];
    if (own.checked) pieces.push('(' + OWN_WORK.join(' OR ') + ')');
    if (region.value.trim()) pieces.push(group(region.value));
    pieces.push('-is:retweet -is:reply -is:quote');
    if (lang.value) pieces.push('lang:' + lang.value);
    target.value = pieces.filter(Boolean).join(' ');
    update();
  }
  function update() {
    if (count) count.textContent = target.value.length + ' / 512 characters';
  }
  box.querySelectorAll('[data-preset]').forEach(button => button.addEventListener('click', () => {
    topics.value = button.dataset.preset;
    build();
  }));
  [topics, own, region, lang].forEach(el => el.addEventListener('input', build));
  own.addEventListener('change', build);
  target.addEventListener('input', update);
  // Show the builder only for topic search.
  const radios = document.querySelectorAll('input[name=source_type]');
  function toggle() {
    const seeds = document.querySelector('input[name=source_type][value=seeds]:checked');
    box.hidden = !!seeds;
    const label = document.getElementById('source-label');
    if (label) label.textContent = seeds ? 'X handles (up to 3)' : 'Search query sent to X';
    target.placeholder = seeds ? '@alice @bob' : '(robotics OR "embodied AI") -is:retweet';
  }
  radios.forEach(r => r.addEventListener('change', toggle));
  toggle();
  update();
})();
