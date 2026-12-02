const el = (id) => document.getElementById(id);
let selected, returnFocus;

export function closeArtifact() {
  const pane = el('artifact-workspace');
  if (!pane) return;
  pane.hidden = true;
  document.body.classList.remove('artifact-open');
  if (selected?.isConnected) {
    selected.hidden = true;
    el('artifact-vault')?.append(selected);
  }
  selected = null;
  if (returnFocus?.isConnected) returnFocus.focus({preventScroll: true});
}

export function openArtifact(id, trigger) {
  const section = el(id), pane = el('artifact-workspace');
  if (!section || !pane || !section.classList.contains('workspace-document')) return false;
  closeArtifact();
  returnFocus = trigger || document.activeElement;
  selected = section;
  el('artifact-title').textContent = (document.body.dataset.demo === 'yes' ? 'Synthetic Demo · ' : '')
    + (section.querySelector('h3')?.textContent || '研究成果');
  el('artifact-body').replaceChildren(section);
  section.hidden = false;
  pane.hidden = false;
  document.body.classList.add('artifact-open');
  el('artifact-close').focus({preventScroll: true});
  el('artifact-body').scrollTop = 0;
  return true;
}

export function mountArtifacts(root, sections) {
  closeArtifact();
  let pane = el('artifact-workspace');
  if (!pane) {
    pane = document.createElement('aside'); pane.id = 'artifact-workspace'; pane.hidden = true;
    pane.setAttribute('aria-label', '研究成果工作空间');
    const header = document.createElement('header');
    const title = document.createElement('h2'); title.id = 'artifact-title';
    const close = document.createElement('button'); close.id = 'artifact-close'; close.type = 'button';
    close.textContent = '收起'; close.setAttribute('aria-label', '收起研究成果');
    close.addEventListener('click', closeArtifact);
    const body = document.createElement('div'); body.id = 'artifact-body';
    header.append(title, close); pane.append(header, body); document.body.append(pane);
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !pane.hidden && !document.querySelector('dialog[open]')) closeArtifact();
    });
  }
  let vault = el('artifact-vault');
  if (vault) vault.remove();
  vault = document.createElement('div'); vault.id = 'artifact-vault'; root.append(vault);
  const grid = document.createElement('div'); grid.className = 'artifact-cards';
  grid.setAttribute('aria-label', '研究成果');
  for (const [index, section] of sections.entries()) {
    const title = section.querySelector('h3')?.textContent || '研究文档';
    const card = document.createElement('button'); card.type = 'button'; card.className = 'artifact-card';
    card.dataset.artifactId = section.id; card.setAttribute('aria-label', '打开' + title);
    const icon = document.createElement('span'); icon.className = 'artifact-card-icon'; icon.textContent = '▤'; icon.setAttribute('aria-hidden', 'true');
    const name = document.createElement('strong'); name.textContent = title;
    const summary = document.createElement('small');
    const summaryText = section.querySelector('p, h4')?.textContent || '查看内容、步骤与关联依据';
    summary.textContent = summaryText.length > 62 ? summaryText.slice(0, 62) + '…' : summaryText;
    card.append(icon, name, summary);
    card.addEventListener('click', () => openArtifact(section.id, card));
    grid.append(card); section.classList.add('workspace-document');
    if (section.id !== 'answer-findings') { section.hidden = true; vault.append(section); }
  }
  root.append(grid);
}

export function setupWorkspace() {
  const search = el('history-search');
  search?.addEventListener('input', () => {
    const query = search.value.trim().toLocaleLowerCase();
    for (const row of document.querySelectorAll('#recent-runs .history-item'))
      row.hidden = !row.textContent.toLocaleLowerCase().includes(query);
  });
  el('sidebar-new')?.addEventListener('click', () => el('home-new').click());
  for (const chip of document.querySelectorAll('[data-suggestion]')) chip.addEventListener('click', () => {
    el('collection-seed').value = chip.dataset.suggestion; el('collection-seed').focus();
  });
}
