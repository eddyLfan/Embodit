// Subset export, conversion and merge share the same background jobs dock.
window.createDataOperations = function createDataOperations({ $, $$, t, api, state, getState, showToast }) {
  const { escapeHtml, escapeAttr, latestRequest } = window.EmbodyUtils;

  function bind() {
    $('#closeExport')?.addEventListener('click', closeExportDialog);
    $('#cancelExport')?.addEventListener('click', closeExportDialog);
    $('#startExport')?.addEventListener('click', startExport);
    $('#exportTarget')?.addEventListener('change', () => {
      if (state.exportContext && !state.exportContext.outputTouched) {
        $('#exportOutput').value = suggestedExportPath($('#exportTarget').value);
      }
      renderExportDialog();
    });
    $('#exportMediaMode')?.addEventListener('change', renderExportDialog);
    $('#exportCopyLabels')?.addEventListener('change', renderExportDialog);
    $('#exportIncludeReview')?.addEventListener('change', renderExportDialog);
    $('#exportOutput')?.addEventListener('input', () => {
      if (state.exportContext) {
        state.exportContext.outputTouched = true;
        state.exportContext.chosenDirectory = null;
      }
      renderExportDialog();
    });
    $('#browseExportOutput')?.addEventListener('click', openExportPathBrowser);
    $('#exportBrowserParent')?.addEventListener('click', () => {
      const parent = state.exportContext?.browserParent;
      if (parent) browseExportDirectory(parent);
    });
    $('#useExportDirectory')?.addEventListener('click', useCurrentExportDirectory);
    $('#exportBrowserList')?.addEventListener('click', (event) => {
      const button = event.target.closest('[data-export-directory]');
      if (button) browseExportDirectory(button.dataset.exportDirectory);
    });
    $('#closeConvert')?.addEventListener('click', closeConvertDialog);
    $('#startConvert')?.addEventListener('click', startConvert);
    $('#convertTarget')?.addEventListener('change', renderConvertFidelity);
    $('#closeMerge')?.addEventListener('click', closeMergeDialog);
    $('#addMergeSource')?.addEventListener('click', addMergeSourceFromInput);
    $('#mergeSourceInput')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') addMergeSourceFromInput();
    });
    $('#browseMergeSource')?.addEventListener('click', openMergePathBrowser);
    $('#mergeBrowserParent')?.addEventListener('click', () => {
      const parent = state.mergeContext?.browserParent;
      if (parent) browseMergeDirectory(parent);
    });
    $('#mergeBrowserList')?.addEventListener('click', (event) => {
      const add = event.target.closest('[data-merge-add-path]');
      if (add) return addMergeSource(add.dataset.mergeAddPath);
      const browse = event.target.closest('[data-merge-browse-path]');
      if (browse) browseMergeDirectory(browse.dataset.mergeBrowsePath);
    });
    $('#mergeSourceList')?.addEventListener('click', onMergeSourceAction);
    $('#mergeOutput')?.addEventListener('input', () => {
      if (state.mergeContext) state.mergeContext.outputTouched = true;
      renderMergeDialog();
    });
    $('#startMerge')?.addEventListener('click', startMerge);
    $('#refreshConvertJobs')?.addEventListener('click', () => refreshConvertJobs().catch(() => {}));
    $('#toggleConvertJobs')?.addEventListener('click', () => {
      $('#convertJobDock')?.classList.toggle('collapsed');
    });
    $('#convertJobList')?.addEventListener('click', async (event) => {
      const button = event.target.closest('[data-cancel-job], [data-dismiss-job]');
      if (!button || button.disabled) return;
      const { cancelJob, dismissJob } = button.dataset;
      const jobId = cancelJob || dismissJob;
      if (!jobId) return;
      button.disabled = true;
      try {
        const action = cancelJob ? 'cancel' : 'dismiss';
        await api(`/api/convert/jobs/${encodeURIComponent(jobId)}/${action}`, { method: 'POST', body: '{}' });
        await refreshConvertJobs();
      } catch (error) {
        showToast(error.message, true);
      } finally {
        button.disabled = false;
      }
    });
  }

  let exportCapabilities = new Map();

  function exportDecisionCounts() {
    return state.review?.counts || { pass: 0, review: 0, quarantine: 0 };
  }

  function exportEpisodes() {
    const ctx = state.exportContext;
    if (!ctx) return [];
    if (Array.isArray(ctx.fixedEpisodes)) return [...ctx.fixedEpisodes];
    const includeReview = Boolean($('#exportIncludeReview')?.checked);
    return (state.dataset?.episodes || [])
      .filter((episode) => {
        const decision = getState(episode.episodeIndex);
        return decision === 'pass' || (includeReview && decision === 'review');
      })
      .map((episode) => episode.episodeIndex)
      .sort((a, b) => a - b);
  }

  function replaceExportSuffix(path, suffixes, nextSuffix) {
    const lower = path.toLowerCase();
    const matched = suffixes.find((suffix) => lower.endsWith(suffix));
    if (matched) return `${path.slice(0, -matched.length)}${nextSuffix}`;
    const slash = state.paths.clean(path).lastIndexOf(state.paths.separator);
    const dot = path.lastIndexOf('.');
    return dot > slash ? `${path.slice(0, dot)}${nextSuffix}` : `${path}${nextSuffix}`;
  }

  function resolvedExportPath(path, targetFormat) {
    const value = String(path || '').trim();
    if (!value) return '';
    if (targetFormat === 'hdf5') return replaceExportSuffix(value, ['.hdf5', '.h5'], '.hdf5');
    if (targetFormat === 'mcap') return replaceExportSuffix(value, ['.mcap'], '.mcap');
    return state.paths.clean(value);
  }

  function exportResultName(targetFormat) {
    const dataset = state.dataset;
    const suffix = state.exportContext?.suffix || '_filtered';
    let name = state.paths.clean(dataset?.name || 'dataset');
    if (dataset?.format === 'hdf5') name = name.replace(/\.(hdf5|h5)$/i, '');
    if (dataset?.format === 'mcap') name = name.replace(/\.mcap$/i, '');
    return resolvedExportPath(`${name}${suffix}`, targetFormat);
  }

  function suggestedExportPath(targetFormat) {
    const ctx = state.exportContext;
    if (ctx?.chosenDirectory) return state.paths.join(ctx.chosenDirectory, exportResultName(targetFormat));
    const source = state.paths.clean(state.dataset?.path);
    const suffix = ctx?.suffix || '_filtered';
    let base = source;
    if (state.dataset?.format === 'hdf5') base = base.replace(/\.(hdf5|h5)$/i, '');
    if (state.dataset?.format === 'mcap') base = base.replace(/\.mcap$/i, '');
    return resolvedExportPath(`${base}${suffix}`, targetFormat);
  }

  function formatCapabilityText(info) {
    if (!info?.fidelity) return '';
    const fidelityText = info.fidelity === 'full'
      ? t('fidelityFull')
      : info.fidelity === 'high' ? t('fidelityHigh') : t('fidelityPartial');
    const notes = (info.notes || []).map((note) => {
      const translated = t(`convertNote_${note}`);
      return translated === `convertNote_${note}` ? note : translated;
    }).join('；');
    return notes ? `${fidelityText} · ${notes}` : fidelityText;
  }

  async function loadExportCapabilities(sourceFormat) {
    exportCapabilities = new Map();
    try {
      const result = await api(`/api/convert/targets?sourceFormat=${encodeURIComponent(sourceFormat || '')}`);
      (result.formats || []).forEach((item) => exportCapabilities.set(item.id, item));
    } catch {}
    if (!exportCapabilities.has(sourceFormat)) {
      exportCapabilities.set(sourceFormat, {
        id: sourceFormat,
        label: state.dataset?.formatLabel || sourceFormat,
        fidelity: 'full',
        notes: ['sameFormatLossless'],
      });
    }
    const target = $('#exportTarget');
    if (!target) return;
    target.innerHTML = [...exportCapabilities.values()]
      .map((item) => `<option value="${escapeAttr(item.id)}">${escapeHtml(item.label || item.id)}</option>`)
      .join('');
    target.value = sourceFormat;
    if (!target.value && target.options.length) target.selectedIndex = 0;
    if (state.exportContext && !state.exportContext.outputTouched) {
      $('#exportOutput').value = suggestedExportPath(target.value);
    }
    renderExportDialog();
  }

  function openExportDialog(options = {}) {
    if (!state.dataset) return showToast(t('needConvertDataset'), true);
    state.exportContext = {
      fixedEpisodes: Array.isArray(options.fixedEpisodes)
        ? [...new Set(options.fixedEpisodes.map(Number).filter(Number.isInteger))].sort((a, b) => a - b)
        : null,
      invalidCount: Number(options.invalidCount) || 0,
      suffix: options.suffix || '_filtered',
      source: options.source || 'review',
      outputTouched: false,
      chosenDirectory: null,
      browserPath: null,
      browserParent: null,
    };
    const fixed = Array.isArray(state.exportContext.fixedEpisodes);
    $('#exportSource').textContent = state.dataset.path;
    $('#exportSourceFormat').textContent = state.dataset.formatLabel || state.dataset.format || '—';
    $('#exportIncludeReviewLabel').classList.toggle('hidden', fixed);
    $('#exportFixedSelectionHint').classList.toggle('hidden', !fixed);
    if (fixed) $('#exportFixedSelectionHint').textContent = t('exportFixedSelectionHint');
    $('#exportIncludeReview').checked = false;
    $('#exportMediaMode').value = 'hardlink';
    $('#exportCopyLabels').checked = true;
    $('#exportPathBrowser').classList.add('hidden');
    $('#exportOutput').value = suggestedExportPath(state.dataset.format);
    $('#startExport').disabled = false;
    $('#exportDialog').classList.remove('hidden');
    renderExportDialog();
    loadExportCapabilities(state.dataset.format).catch(() => {});
  }

  function closeExportDialog() {
    $('#exportDialog')?.classList.add('hidden');
    state.exportContext = null;
  }

  function renderExportDialog() {
    if (!state.exportContext || !state.dataset) return;
    const counts = exportDecisionCounts();
    const selected = exportEpisodes();
    const fixed = Array.isArray(state.exportContext.fixedEpisodes);
    const stats = fixed
      ? [
        [selected.length, t('exportStatSelected'), 'good'],
        [state.dataset.totalEpisodes || state.dataset.episodes.length, t('exportStatTotal'), ''],
        [Math.max(0, (state.dataset.totalEpisodes || 0) - selected.length), t('exportStatFilteredOut'), 'warn'],
        [state.exportContext.invalidCount, t('exportStatInvalid'), 'bad'],
      ]
      : [
        [selected.length, t('exportStatSelected'), 'good'],
        [counts.pass, t('filterPass'), 'good'],
        [counts.review, t('filterReview'), 'warn'],
        [counts.quarantine, t('filterQuarantine'), 'bad'],
      ];
    $('#exportScopeStats').innerHTML = stats.map(([value, label, cls]) =>
      `<div class="export-scope-stat ${cls}"><strong>${value}</strong><span>${escapeHtml(label)}</span></div>`
    ).join('');

    const targetFormat = $('#exportTarget')?.value || state.dataset.format;
    const capability = exportCapabilities.get(targetFormat);
    const fidelity = $('#exportFidelity');
    fidelity.textContent = formatCapabilityText(capability) || t('exportCapabilityLoading');
    fidelity.classList.toggle('partial', capability?.fidelity === 'partial');
    const output = $('#exportOutput')?.value.trim() || '';
    const resolved = resolvedExportPath(output, targetFormat);
    const absoluteOutput = state.paths.absolute(output);
    const mediaMode = $('#exportMediaMode')?.value || 'hardlink';
    const copyLabels = Boolean($('#exportCopyLabels')?.checked);
    $('#exportReviewCount').textContent = String(selected.length);
    $('#exportReviewFormat').textContent = capability?.label || $('#exportTarget')?.selectedOptions?.[0]?.textContent || targetFormat;
    $('#exportReviewMedia').textContent = t(mediaMode === 'copy' ? 'exportMediaCopyShort' : 'exportMediaHardlinkShort');
    $('#exportReviewLabels').textContent = t(copyLabels ? 'yes' : 'no');
    $('#exportResolvedOutput').textContent = resolved || t('exportPathMissing');
    $('#exportReviewNotice').textContent = !absoluteOutput
      ? t('exportAbsolutePathRequired')
      : targetFormat === state.dataset.format ? t('exportSameFormatNotice') : t('exportConvertNotice');
    $('#exportReviewNotice').classList.toggle('error', Boolean(output && !absoluteOutput));
    $('#startExport').disabled = !selected.length || !output || !absoluteOutput;
  }

  function openExportPathBrowser() {
    if (!state.exportContext) return;
    const browser = $('#exportPathBrowser');
    if (!browser.classList.contains('hidden')) {
      browser.classList.add('hidden');
      return;
    }
    browser.classList.remove('hidden');
    const start = state.exportContext.browserPath || state.paths.dirname($('#exportOutput').value) || state.browseRoot;
    browseExportDirectory(start);
  }

  async function browseExportDirectory(path) {
    if (!state.exportContext) return;
    const list = $('#exportBrowserList');
    list.innerHTML = `<div class="export-browser-empty">${escapeHtml(t('loading'))}</div>`;
    try {
      const result = await api(`/api/list?path=${encodeURIComponent(path)}`);
      if (!state.exportContext) return;
      state.exportContext.browserPath = result.path;
      state.exportContext.browserParent = result.parent;
      $('#exportBrowserPath').textContent = result.path;
      $('#exportBrowserParent').disabled = !result.parent;
      const directories = (result.entries || []).filter((entry) => entry.isDir !== false);
      list.innerHTML = directories.length
        ? directories.map((entry) => `<button type="button" class="export-browser-entry" data-export-directory="${escapeAttr(entry.path)}"><span>▰</span><span>${escapeHtml(entry.name)}</span></button>`).join('')
        : `<div class="export-browser-empty">${escapeHtml(t('exportNoSubdirectories'))}</div>`;
    } catch (error) {
      list.innerHTML = `<div class="export-browser-empty error">${escapeHtml(error.message)}</div>`;
    }
  }

  function useCurrentExportDirectory() {
    const directory = state.exportContext?.browserPath;
    if (!directory) return;
    state.exportContext.chosenDirectory = directory;
    state.exportContext.outputTouched = false;
    $('#exportOutput').value = suggestedExportPath($('#exportTarget').value);
    $('#exportPathBrowser').classList.add('hidden');
    renderExportDialog();
  }

  async function startExport() {
    if (!state.exportContext || !state.dataset) return;
    const episodes = exportEpisodes();
    const output = $('#exportOutput').value.trim();
    if (!episodes.length) return showToast(t('needPassEpisode'), true);
    if (!output) return showToast(t('needOutputPath'), true);
    if (!state.paths.absolute(output)) return showToast(t('exportAbsolutePathRequired'), true);
    const button = $('#startExport');
    button.disabled = true;
    try {
      const job = await api('/api/create', {
        method: 'POST',
        body: JSON.stringify({
          dataset: state.dataset.path,
          output,
          episodes,
          mediaMode: $('#exportMediaMode').value,
          targetFormat: $('#exportTarget').value || state.dataset.format,
          copyLabels: $('#exportCopyLabels').checked,
        }),
      });
      closeExportDialog();
      showToast(t('exportStarted', { n: episodes.length, id: String(job.jobId || '').slice(0, 8) }));
      trackConvertJob(job.jobId);
    } catch (error) {
      showToast(error.message, true);
      button.disabled = false;
    }
  }

  function openConvertDialog(pathOrEvent, formatHint) {
    // Allow: openConvertDialog(), openConvertDialog(path), openConvertDialog(path, format)
    let path = null;
    let format = null;
    if (typeof pathOrEvent === 'string') {
      path = pathOrEvent;
      format = formatHint || null;
    } else if (state.dataset) {
      path = state.dataset.path;
      format = state.dataset.format || null;
    } else if (state.currentFolder) {
      path = $('#pathInput')?.value || state.currentFolder;
    }
    if (!path) return showToast(t('needConvertDataset'), true);

    const dialog = $('#convertDialog');
    const sourceEl = $('#convertSource');
    const outputEl = $('#convertOutput');
    const targetEl = $('#convertTarget');
    if (!dialog || !sourceEl || !outputEl || !targetEl) {
      return showToast(t('convertUiBroken'), true);
    }

    state.convertContext = { path, format: format || state.convertContext?.format || null };
    const fmt = state.convertContext.format || 'lerobot_v3';
    const suggested = (fmt === 'hdf5' || fmt === 'mcap')
      ? `${path}.converted`
      : `${path}_converted`;
    sourceEl.textContent = path;
    outputEl.value = suggested;
    const preferred = fmt === 'lerobot_v3' ? 'lerobot_v21' : 'lerobot_v3';
    targetEl.value = preferred;
    // Prefer not converting to the same format when possible.
    if (targetEl.value === fmt) {
      const options = Array.from(targetEl.options).map((item) => item.value);
      const alt = options.find((item) => item !== fmt);
      if (alt) targetEl.value = alt;
    }
    $('#convertProgress')?.classList.add('hidden');
    dialog.classList.remove('hidden');
    loadConvertCapabilities(fmt).catch(() => {});
  }

  let convertCapabilities = new Map();

  async function loadConvertCapabilities(sourceFormat) {
    convertCapabilities = new Map();
    if (!sourceFormat) return renderConvertFidelity();
    try {
      const result = await api(`/api/convert/targets?sourceFormat=${encodeURIComponent(sourceFormat)}`);
      (result.formats || []).forEach((item) => convertCapabilities.set(item.id, item));
    } catch {}
    renderConvertFidelity();
  }

  function renderConvertFidelity() {
    const hint = $('#convertFidelity');
    if (!hint) return;
    const info = convertCapabilities.get($('#convertTarget')?.value);
    if (!info || !info.fidelity) {
      hint.classList.add('hidden');
      hint.textContent = '';
      return;
    }
    const fidelityText = info.fidelity === 'full'
      ? t('fidelityFull')
      : info.fidelity === 'high' ? t('fidelityHigh') : t('fidelityPartial');
    // Notes arrive as stable keys; fall back to the raw string for old servers.
    const notes = (info.notes || []).map((note) => {
      const translated = t(`convertNote_${note}`);
      return translated === `convertNote_${note}` ? note : translated;
    }).join('；');
    hint.textContent = notes ? `${fidelityText} · ${notes}` : fidelityText;
    hint.classList.remove('hidden');
  }

  function closeConvertDialog() {
    $('#convertDialog').classList.add('hidden');
  }

  async function startConvert() {
    const ctx = state.convertContext || (state.dataset ? { path: state.dataset.path, format: state.dataset.format } : null);
    if (!ctx?.path) return showToast(t('needConvertDataset'), true);
    const targetFormat = $('#convertTarget').value;
    const output = $('#convertOutput').value.trim();
    if (!output) return showToast(t('needOutputPath'), true);
    if (!state.paths.absolute(output)) return showToast(t('exportAbsolutePathRequired'), true);
    let mapping = {};
    const raw = $('#convertMapping').value.trim();
    if (raw) {
      try { mapping = JSON.parse(raw); }
      catch { return showToast(t('invalidMapping'), true); }
    }
    const progress = $('#convertProgress');
    progress.classList.remove('hidden');
    progress.querySelector('i').style.width = '8%';
    progress.querySelector('span').textContent = t('convertStarted');
    $('#startConvert').disabled = true;
    try {
      const job = await api('/api/convert/start', {
        method: 'POST',
        body: JSON.stringify({
          dataset: ctx.path,
          output,
          targetFormat,
          mapping,
        }),
      });
      showToast(t('convertBgStarted', { id: String(job.jobId || '').slice(0, 8) }));
      progress.querySelector('i').style.width = `${Math.round((Number(job.progress) || 0.05) * 100)}%`;
      progress.querySelector('span').textContent = job.message || t('convertBgStartedShort');
      closeConvertDialog();
      trackConvertJob(job.jobId);
    } catch (error) {
      showToast(error.message, true);
    } finally {
      $('#startConvert').disabled = false;
    }
  }

  function suggestedMergeOutput(path) {
    const source = state.paths.clean(path);
    if (!source) return '';
    const folder = state.paths.dirname(source);
    let name = state.paths.basename(source) || 'dataset';
    name = name.replace(/\.(hdf5|h5|mcap)$/i, '');
    return state.paths.join(folder || '/', `${name}_merged`);
  }

  function openMergeDialog(initialPath) {
    const first = typeof initialPath === 'string' ? initialPath : state.dataset?.path;
    if (!first) return showToast(t('needMergeDataset'), true);
    state.mergeContext = {
      sources: [first],
      preflight: null,
      checking: false,
      requestSequence: 0,
      browserPath: state.paths.dirname(first) || state.currentFolder || state.browseRoot || '/',
      browserParent: null,
      outputTouched: false,
    };
    $('#mergeSourceInput').value = '';
    $('#mergeOutput').value = suggestedMergeOutput(first);
    $('#mergeMediaMode').value = 'hardlink';
    $('#mergeCopyLabels').checked = true;
    $('#mergePathBrowser').classList.add('hidden');
    $('#mergeProgress').classList.add('hidden');
    $('#mergeDialog').classList.remove('hidden');
    renderMergeDialog();
  }

  function closeMergeDialog() {
    $('#mergeDialog')?.classList.add('hidden');
    state.mergeContext = null;
  }

  function addMergeSourceFromInput() {
    addMergeSource($('#mergeSourceInput')?.value || '');
  }

  function addMergeSource(rawPath) {
    const ctx = state.mergeContext;
    const path = state.paths.clean(String(rawPath || '').trim());
    if (!ctx || !path) return;
    if (!state.paths.absolute(path)) return showToast(t('mergeAbsoluteSource'), true);
    if (ctx.sources.some(existing => state.paths.key(existing) === state.paths.key(path))) return showToast(t('mergeDuplicateSource'), true);
    ctx.sources.push(path);
    ctx.preflight = null;
    if (!ctx.outputTouched && ctx.sources.length === 2) {
      $('#mergeOutput').value = suggestedMergeOutput(ctx.sources[0]);
    }
    $('#mergeSourceInput').value = '';
    renderMergeDialog();
    runMergePreflight();
  }

  function onMergeSourceAction(event) {
    const button = event.target.closest('[data-merge-action]');
    const ctx = state.mergeContext;
    if (!button || !ctx) return;
    const index = Number(button.dataset.mergeIndex);
    if (!Number.isInteger(index) || index < 0 || index >= ctx.sources.length) return;
    const action = button.dataset.mergeAction;
    ctx.requestSequence += 1;
    if (action === 'remove') ctx.sources.splice(index, 1);
    if (action === 'up' && index > 0) [ctx.sources[index - 1], ctx.sources[index]] = [ctx.sources[index], ctx.sources[index - 1]];
    if (action === 'down' && index < ctx.sources.length - 1) [ctx.sources[index + 1], ctx.sources[index]] = [ctx.sources[index], ctx.sources[index + 1]];
    if (!ctx.outputTouched && ctx.sources[0]) $('#mergeOutput').value = suggestedMergeOutput(ctx.sources[0]);
    ctx.preflight = null;
    renderMergeDialog();
    if (ctx.sources.length >= 2) runMergePreflight();
  }

  function renderMergeDialog() {
    const ctx = state.mergeContext;
    if (!ctx) return;
    const list = $('#mergeSourceList');
    list.innerHTML = ctx.sources.map((path, index) => `
      <div class="merge-source-row">
        <span class="merge-source-order">${index + 1}</span>
        <span class="merge-source-path" title="${escapeAttr(path)}">${escapeHtml(path)}</span>
        <span class="merge-source-actions">
          <button type="button" data-merge-action="up" data-merge-index="${index}" ${index === 0 ? 'disabled' : ''} aria-label="${escapeAttr(t('mergeMoveUp'))}">↑</button>
          <button type="button" data-merge-action="down" data-merge-index="${index}" ${index === ctx.sources.length - 1 ? 'disabled' : ''} aria-label="${escapeAttr(t('mergeMoveDown'))}">↓</button>
          <button type="button" data-merge-action="remove" data-merge-index="${index}" aria-label="${escapeAttr(t('delete'))}">×</button>
        </span>
      </div>`).join('');

    const checked = ctx.preflight;
    $('#mergeFormat').textContent = checked?.formatLabel || state.dataset?.formatLabel || '—';
    const preflight = $('#mergePreflight');
    preflight.classList.remove('ok', 'error');
    if (ctx.checking) {
      preflight.textContent = t('mergeChecking');
    } else if (ctx.sources.length < 2) {
      preflight.textContent = t('mergeNeedTwo');
    } else if (checked?.compatible) {
      preflight.textContent = t('mergeCompatible');
      preflight.classList.add('ok');
    } else if (checked) {
      const conflicts = checked.conflicts || [];
      preflight.innerHTML = `<strong>${escapeHtml(t('mergeIncompatible'))}</strong><ul>${conflicts.map((item) => `<li>${escapeHtml(item.message || String(item))}</li>`).join('')}</ul>`;
      preflight.classList.add('error');
    } else {
      preflight.textContent = t('mergeChecking');
    }

    const stats = $('#mergeStats');
    stats.innerHTML = checked ? [
      [checked.sources?.length || ctx.sources.length, t('mergeStatSources')],
      [checked.totalEpisodes || 0, t('mergeStatEpisodes')],
      [Number(checked.totalFrames || 0).toLocaleString(), t('mergeStatFrames')],
      [checked.totalLabels || 0, t('mergeStatLabels')],
    ].map(([value, label]) => `<div class="export-scope-stat"><strong>${escapeHtml(value)}</strong><span>${escapeHtml(label)}</span></div>`).join('') : '';
    const output = $('#mergeOutput')?.value.trim() || '';
    $('#startMerge').disabled = !checked?.compatible || !state.paths.absolute(output) || ctx.checking;
  }

  async function runMergePreflight() {
    const ctx = state.mergeContext;
    if (!ctx || ctx.sources.length < 2) return renderMergeDialog();
    const sequence = ++ctx.requestSequence;
    ctx.checking = true;
    renderMergeDialog();
    try {
      const result = await api('/api/merge/preflight', {
        method: 'POST',
        body: JSON.stringify({ sources: ctx.sources }),
      });
      if (!state.mergeContext || sequence !== state.mergeContext.requestSequence) return;
      ctx.preflight = result;
    } catch (error) {
      if (!state.mergeContext || sequence !== state.mergeContext.requestSequence) return;
      ctx.preflight = { compatible: false, conflicts: [{ message: error.message }], sources: [] };
    } finally {
      if (state.mergeContext && sequence === state.mergeContext.requestSequence) {
        ctx.checking = false;
        renderMergeDialog();
      }
    }
  }

  function openMergePathBrowser() {
    const ctx = state.mergeContext;
    if (!ctx) return;
    $('#mergePathBrowser').classList.toggle('hidden');
    if (!$('#mergePathBrowser').classList.contains('hidden')) {
      browseMergeDirectory(ctx.browserPath || state.currentFolder || state.browseRoot || '/');
    }
  }

  async function browseMergeDirectory(path) {
    const ctx = state.mergeContext;
    if (!ctx) return;
    const list = $('#mergeBrowserList');
    list.innerHTML = `<div class="export-browser-empty">${escapeHtml(t('loading'))}</div>`;
    try {
      const result = await api(`/api/list?path=${encodeURIComponent(path)}`);
      if (!state.mergeContext) return;
      ctx.browserPath = result.path;
      ctx.browserParent = result.parent;
      $('#mergeBrowserPath').textContent = result.path;
      $('#mergeBrowserParent').disabled = !result.parent;
      const rows = [];
      if (result.isDataset) {
        rows.push(`<button type="button" class="export-browser-entry" data-merge-add-path="${escapeAttr(result.path)}"><span>DS</span><span>${escapeHtml(t('mergeAddCurrentDataset'))}</span></button>`);
      }
      for (const entry of result.entries || []) {
        if (entry.isDataset) {
          rows.push(`<button type="button" class="export-browser-entry" data-merge-add-path="${escapeAttr(entry.path)}"><span>DS</span><span>${escapeHtml(entry.name)} · ${escapeHtml(entry.formatLabel || '')}</span></button>`);
        } else if (entry.isDir !== false) {
          rows.push(`<button type="button" class="export-browser-entry" data-merge-browse-path="${escapeAttr(entry.path)}"><span>▰</span><span>${escapeHtml(entry.name)}</span></button>`);
        }
      }
      list.innerHTML = rows.join('') || `<div class="export-browser-empty">${escapeHtml(t('exportNoSubdirectories'))}</div>`;
    } catch (error) {
      list.innerHTML = `<div class="export-browser-empty error">${escapeHtml(error.message)}</div>`;
    }
  }

  async function startMerge() {
    const ctx = state.mergeContext;
    const output = $('#mergeOutput')?.value.trim() || '';
    if (!ctx || !ctx.preflight?.compatible) return showToast(t('mergeMustPass'), true);
    if (!state.paths.absolute(output)) return showToast(t('exportAbsolutePathRequired'), true);
    const progress = $('#mergeProgress');
    progress.classList.remove('hidden');
    progress.querySelector('i').style.width = '5%';
    progress.querySelector('span').textContent = t('mergePreparing');
    $('#startMerge').disabled = true;
    try {
      const job = await api('/api/merge/start', {
        method: 'POST',
        body: JSON.stringify({
          sources: ctx.sources,
          output,
          mediaMode: $('#mergeMediaMode').value,
          copyLabels: $('#mergeCopyLabels').checked,
        }),
      });
      showToast(t('mergeStarted', { id: String(job.jobId || '').slice(0, 8) }));
      closeMergeDialog();
      trackConvertJob(job.jobId);
    } catch (error) {
      showToast(error.message, true);
      progress.classList.add('hidden');
      renderMergeDialog();
    }
  }

  // Shared job poller: re-entrancy guard + exponential backoff on errors.
  function createJobPoller({ refresh, isActive, interval = 1500, maxInterval = 10000 }) {
    let timer = null;
    let running = false;
    let delay = interval;
    const tracked = new Set();
    async function tick() {
      timer = null;
      if (running) return schedule();
      running = true;
      try {
        await refresh();
        delay = interval;
      } catch {
        delay = Math.min(maxInterval, delay * 2);
      } finally {
        running = false;
      }
      if (isActive() || tracked.size) schedule();
    }
    function schedule() {
      if (timer) return;
      timer = setTimeout(tick, delay);
    }
    return {
      tracked,
      track(jobId) {
        if (!jobId) return;
        tracked.add(jobId);
        schedule();
      },
      ensure: schedule,
    };
  }

  const jobReads = latestRequest();
  const convertPoller = createJobPoller({
    refresh: () => refreshConvertJobs(),
    isActive: () => (state.convertJobs || []).some((job) => job.status === 'queued' || job.status === 'running'),
  });

  function trackConvertJob(jobId) {
    // The job already exists. A failed list refresh should retry the read
    // without reporting a failed submission or starting a second worker.
    convertPoller.track(jobId);
    refreshConvertJobs().catch(() => {});
  }

  async function refreshConvertJobs() {
    const request = jobReads.start();
    let result;
    try {
      result = await api('/api/convert/jobs?limit=20', { signal: request.signal });
    } catch (error) {
      if (request.current()) throw error;
      return;
    }
    if (!request.current()) return;
    const previous = new Map((state.convertJobs || []).map(job => [job.jobId, job.status]));
    const jobs = result.jobs || [];
    state.convertJobs = jobs;
    convertPoller.tracked.clear();
    jobs.forEach((job) => {
      const prev = previous.get(job.jobId);
      if (job.status === 'queued' || job.status === 'running') convertPoller.tracked.add(job.jobId);
      if (prev && prev !== job.status) {
        if (job.status === 'completed') {
          if (job.kind === 'merge') {
            showToast(t('mergeDone', { output: job.result?.output || job.output || '' }));
          } else {
            const reportPath = job.result?.reportPath || '';
            showToast(t('convertDone', {
              output: job.result?.output || job.output || '',
              report: reportPath ? t('convertReport', { path: reportPath }) : '',
            }));
          }
        } else if (job.status === 'failed') {
          showToast(job.message || t('convertFailed'), true);
        }
      }
    });
    renderConvertJobDock();
    if (convertPoller.tracked.size) convertPoller.ensure();
  }

  function renderConvertJobDock() {
    const dock = $('#convertJobDock');
    const list = $('#convertJobList');
    if (!dock || !list) return;
    const jobs = state.convertJobs || [];
    if (!jobs.length) {
      dock.classList.add('hidden');
      list.innerHTML = '';
      return;
    }
    dock.classList.remove('hidden');
    list.innerHTML = jobs.map((job) => {
      const pct = Math.max(0, Math.min(100, Math.round((Number(job.progress) || 0) * 100)));
      const status = job.status || 'unknown';
      const shortId = String(job.jobId || '').slice(0, 8);
      const src = job.kind === 'merge'
        ? t('mergeJobSources', { n: job.sourceCount || job.sources?.length || 0 })
        : state.paths.basename(job.dataset) || job.dataset || '';
      const detail = job.total
        ? `${job.current || 0}/${job.total}`
        : '';
      const resultPath = job.result?.output || job.output || '';
      const report = job.result?.reportPath ? ` · ${escapeHtml(t('convertReport', { path: job.result.reportPath }))}` : '';
      const canDismiss = status === 'completed' || status === 'failed' || status === 'cancelled';
      const dismissBtn = canDismiss
        ? `<button type="button" class="convert-job-dismiss" data-dismiss-job="${escapeAttr(job.jobId)}">${escapeHtml(t('dismiss'))}</button>`
        : `<button type="button" class="convert-job-dismiss" data-cancel-job="${escapeAttr(job.jobId)}">${escapeHtml(t('cancel'))}</button>`;
      return `<div class="convert-job-item status-${escapeAttr(status)}">
        <div class="convert-job-top">
          <strong>${escapeHtml(shortId)}</strong>
          <span class="convert-job-status">${escapeHtml(statusLabel(status))}</span>
          ${dismissBtn}
        </div>
        <div class="convert-job-meta">${escapeHtml(src)} → ${escapeHtml(job.kind === 'merge' ? t('mergeJobOutput') : (job.targetFormat || ''))}${detail ? ` · ${escapeHtml(detail)}` : ''}</div>
        <div class="convert-job-bar"><i style="width:${pct}%"></i></div>
        <div class="convert-job-msg">${escapeHtml(job.message || '')}${status === 'completed' && resultPath ? `<br><span class="muted">${escapeHtml(resultPath)}${report}</span>` : ''}</div>
      </div>`;
    }).join('');
  }

  function statusLabel(status) {
    if (status === 'queued') return t('convertStatusQueued');
    if (status === 'running') return t('convertStatusRunning');
    if (status === 'paused') return t('qcPaused');
    if (status === 'completed') return t('convertStatusDone');
    if (status === 'failed') return t('convertStatusFailed');
    if (status === 'cancelled') return t('jobStatusCancelled');
    return status;
  }

  function localize() {
    renderConvertJobDock();
    if (!$('#convertDialog').classList.contains('hidden')) renderConvertFidelity();
    if (!$('#exportDialog').classList.contains('hidden')) renderExportDialog();
    if (!$('#mergeDialog').classList.contains('hidden')) renderMergeDialog();
  }

  return {
    bind, localize, statusLabel, exportDecisionCounts, refreshConvertJobs,
    openExportDialog, closeExportDialog, openConvertDialog, closeConvertDialog,
    openMergeDialog, closeMergeDialog,
  };
};
