// Embodit shared DOM-free utilities (loaded before app.js).
(() => {
  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>'"]/g, (char) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
    })[char]);
  }

  function escapeAttr(value) {
    return escapeHtml(value);
  }

  function formatTime(seconds) {
    const safe = Math.max(0, Number(seconds) || 0);
    const m = Math.floor(safe / 60);
    const s = Math.floor(safe % 60);
    const ms = Math.floor((safe % 1) * 1000);
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${String(ms).padStart(3, '0')}`;
  }

  function downsampleSeries(rows, maxPoints = 400) {
    if (!rows || !rows.length) return [];
    const requested = Math.floor(Number(maxPoints));
    // A sampled trajectory is only useful when both endpoints survive. Treat
    // invalid/smaller limits as two points rather than silently dropping one.
    const limit = Number.isFinite(requested) ? Math.max(2, requested) : 400;
    if (rows.length <= limit) return rows;
    const step = (rows.length - 1) / (limit - 1);
    const out = [];
    for (let i = 0; i < limit; i += 1) out.push(rows[Math.round(i * step)]);
    out[0] = rows[0];
    out[out.length - 1] = rows[rows.length - 1];
    return out;
  }

  function mediaIdentity(datasetPath, video, cameraKey = '') {
    let source;
    if (video && video.kind === 'topic' && video.topic) source = `topic:${video.topic}`;
    else if (video && video.kind === 'frames') source = `frames:${cameraKey || video.topic || ''}`;
    else source = `path:${video && video.path || ''}`;
    return JSON.stringify([String(datasetPath || ''), source]);
  }

  // Supersede reads, never mutations. An aborted response may already be
  // parsed, so callers also check current() before committing the result.
  function latestRequest() {
    let active;
    function cancel() {
      active?.abort();
      active = null;
    }
    return {
      cancel,
      start() {
        cancel();
        const request = new AbortController();
        active = request;
        return { signal: request.signal, current: () => active === request };
      },
    };
  }

  // Paths refer to the machine running the service, which may use a
  // different OS than the browser. Preserve drive and UNC share roots.
  function serverPaths(style) {
    const windows = style === 'windows';
    const separator = windows ? '\\' : '/';
    const native = path => windows ? String(path || '').replaceAll('/', '\\') : String(path || '');
    const root = path => windows
      ? native(path).match(/^(?:[a-z]:\\|\\\\[^\\]+\\[^\\]+\\?)/i)?.[0] || ''
      : (path.startsWith('/') ? '/' : '');

    function clean(path) {
      const value = native(path);
      const base = root(value);
      const end = windows ? /\\+$/ : /\/+$/;
      return base + value.slice(base.length).replace(end, '');
    }

    function dirname(path) {
      const value = clean(path);
      const base = root(value);
      const end = value.lastIndexOf(separator);
      return end < base.length ? base : value.slice(0, end);
    }

    function join(directory, name) {
      const dir = clean(directory);
      return dir && !dir.endsWith(separator) ? dir + separator + name : dir + name;
    }

    function key(path) {
      const value = clean(path);
      return windows ? value.toLowerCase() : value;
    }

    return {
      clean, dirname, join, key, separator,
      absolute: path => Boolean(root(path)),
      basename: path => clean(path).split(separator).pop(),
    };
  }

  function pageOf(rows, requested, limit) {
    const total = rows.length;
    const pages = Math.ceil(total / limit);
    const page = Math.max(0, Math.min(requested, pages - 1));
    const start = page * limit;
    return { page, pages, start, total, items: rows.slice(start, start + limit) };
  }

  function renderPager(container, view, t, { hideSingle = false } = {}) {
    const { page, pages, start, total, items } = view;
    container.classList.toggle('hidden', hideSingle && pages <= 1);
    const button = (delta, key, icon) => `<button type="button" data-page="${page + delta}"
      aria-label="${escapeAttr(t(key))}" title="${escapeAttr(t(key))}"
      ${page + delta < 0 || page + delta >= pages ? 'disabled' : ''}>${icon}</button>`;
    const label = pages <= 1 ? t('entriesCount', { n: total })
      : t('listRange', { start: start + 1, end: start + items.length, n: total });
    container.innerHTML = `<span role="status">${escapeHtml(label)}</span>${pages > 1
      ? button(-1, 'listBack', '‹') + button(1, 'listForward', '›') : ''}`;
  }

  window.EmbodyUtils = {
    escapeHtml, escapeAttr, formatTime, downsampleSeries, mediaIdentity, latestRequest, pageOf, renderPager, serverPaths,
  };
})();
