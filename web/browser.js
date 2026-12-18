// The directory browser owns its search, pagination and pending read. Only
// opening a dataset hands control to the review workspace.
(() => {
  const { escapeHtml, escapeAttr, pageOf, renderPager, latestRequest } = window.EmbodyUtils;
  const icons = {
    folder: '<path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M3 10h18"/>',
    dataset: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14a8 3 0 0 0 16 0V5M4 12a8 3 0 0 0 16 0"/>',
    file: '<path d="M5 3h9l5 5v13H5zM14 3v6h5M9 13h6M9 17h4"/>',
  };

  function createBrowser({ $, t, api, openDataset, convert, onPath, onError, reconnect }) {
    const search = $('#folderSearch');
    const type = $('#folderType');
    const input = $('#pathInput');
    const drive = $('#driveSelect');
    const list = $('#folderList');
    const pending = latestRequest();
    let directory;
    let page = 0;

    function briefText(brief) {
      if (!brief) return '';
      const parts = [];
      if (brief.totalEpisodes != null) parts.push(t('briefEpisodes', { n: brief.totalEpisodes }));
      if (brief.totalFrames != null) parts.push(t('briefFrames', { n: Number(brief.totalFrames).toLocaleString() }));
      if (brief.fps != null) parts.push(`${brief.fps} FPS`);
      if (brief.robotType) parts.push(brief.robotType);
      if (brief.labels) parts.push(t('briefLabels', { n: brief.labels.labelCount, m: brief.labels.labeledEpisodes }));
      return parts.join(' · ');
    }

    function row(entry) {
      const current = entry === directory;
      const open = entry.isDataset || entry.isDir === false;
      const path = escapeAttr(entry.path);
      const name = current ? t('openCurrentDataset') : entry.name;
      const kind = entry.isDataset ? 'dataset' : open ? 'file' : 'folder';
      const detail = [entry.formatLabel || t(open ? 'file' : 'directory'), briefText(entry.brief)].filter(Boolean).join(' · ');
      return `<div class="folder${entry.isDataset ? ' dataset' : ''}${current ? ' current' : ''}">
        <button class="folder-main" data-${open ? 'open' : 'browse'}="${path}" title="${path}">
          <span class="folder-icon"><svg viewBox="0 0 24 24" aria-hidden="true">${icons[kind]}</svg></span>
          <span><strong>${escapeHtml(name)}</strong><small title="${escapeAttr(detail)}">${escapeHtml(detail)}</small></span>
        </button>
        ${entry.isDataset ? `<div class="folder-actions">
          ${entry.isDir && !current ? `<button class="folder-inside" data-browse="${path}">${escapeHtml(t('folderInside'))}</button>` : ''}
          <button class="folder-convert" data-convert="${path}" data-format="${escapeAttr(entry.format)}">${escapeHtml(t('convertFormat'))}</button>
        </div>` : ''}
      </div>`;
    }

    function render() {
      if (!directory) return;
      const query = search.value.trim().toLowerCase();
      const filter = type.value;
      const entries = directory.isDataset ? [directory, ...directory.entries] : directory.entries;
      const matches = entries.filter(entry => {
        if (filter === 'datasets' && !entry.isDataset) return false;
        if (filter && filter !== 'datasets' && entry.format !== filter) return false;
        return !query || `${entry.name ?? entry.path} ${entry.brief?.robotType || ''}`.toLowerCase().includes(query);
      });
      const view = pageOf(matches, page, 80);
      page = view.page;
      $('#folderInfo').textContent = t('entriesCount', { n: matches.length });
      list.innerHTML = view.items.map(row).join('') ||
        `<div class="empty">${escapeHtml(t(entries.length ? 'folderNoMatch' : 'emptyFolder'))}</div>`;
      renderPager($('#folderPager'), view, t, { hideSingle: true });
      list.scrollTop = 0;
    }

    function localize() {
      const selected = type.value;
      const formats = new Map([['', t('folderAll')], ['datasets', t('folderDatasets')]]);
      if (directory) {
        for (const entry of [directory, ...directory.entries]) {
          if (entry.format) formats.set(entry.format, entry.formatLabel || entry.format);
        }
      }
      type.replaceChildren(...Array.from(formats, ([key, label]) => new Option(label, key)));
      if (formats.has(selected)) type.value = selected;
      render();
    }

    function setDrives(drives) {
      drive.replaceChildren(...drives.map(path => new Option(path.slice(0, 2), path)));
      drive.hidden = !drives.length;
      drive.parentElement.classList.toggle('with-drives', drives.length > 0);
      if (drives.length) input.placeholder = drives[0] + 'datasets';
    }

    function syncDrive() {
      if (!drive.hidden) drive.value = directory?.path.slice(0, 3).toUpperCase() || '';
    }

    async function browse(path) {
      const request = pending.start();
      list.setAttribute('aria-busy', 'true');
      list.inert = true;
      $('#folderInfo').textContent = t('readingRemote');
      try {
        const result = await api(`/api/list?path=${encodeURIComponent(path)}`, { signal: request.signal });
        if (!request.current()) return;
        if (result.path !== directory?.path) {
          search.value = '';
          type.value = '';
          page = 0;
        }
        directory = result;
        onPath(result.path);
        input.value = result.path;
        $('#goParent').disabled = !result.parent;
        localize();
      } catch (error) {
        if (!request.current()) return;
        onError(error);
        if (directory) {
          input.value = directory.path;
          render();
        } else {
          $('#folderInfo').textContent = '';
          list.innerHTML = `<div class="empty error">${escapeHtml(error.message)}</div>`;
        }
      } finally {
        if (request.current()) {
          syncDrive();
          list.removeAttribute('aria-busy');
          list.inert = false;
        }
      }
    }

    function bind() {
      localize();
      drive.addEventListener('change', () => browse(drive.value));
      $('#browsePath').addEventListener('click', () => browse(input.value.trim()));
      $('#openPath').addEventListener('click', () => openDataset(input.value.trim()));
      $('#goParent').addEventListener('click', () => directory?.parent && browse(directory.parent));
      input.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.isComposing) browse(input.value.trim());
      });
      const reset = () => { page = 0; render(); };
      search.addEventListener('input', reset);
      type.addEventListener('change', reset);
      $('#folderPager').addEventListener('click', event => {
        const button = event.target.closest('[data-page]');
        if (button) { page = Number(button.dataset.page); render(); }
      });
      list.addEventListener('click', event => {
        const data = event.target.closest('button')?.dataset;
        if (!data) return;
        if (data.retry) reconnect();
        else if (data.browse) browse(data.browse);
        else if (data.open) openDataset(data.open);
        else if (data.convert) convert(data.convert, data.format || null);
      });
    }
    return { bind, browse, localize, setDrives };
  }

  window.EmbodyBrowser = { createBrowser };
})();
