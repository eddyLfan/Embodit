// A report, its detail requests and manual reviews share one scan generation.
window.createQcWorkspace = function createQcWorkspace({
  $, $$, t, api, state, showToast, statusLabel, stateLabel, applyWorkspaceMode,
  renderEpisodeList, renderEpisodeHeader, currentEpisode, selectEpisode,
  playAll, pauseAll, seekAll, openExportDialog,
}) {
  const { escapeHtml, escapeAttr, latestRequest } = window.EmbodyUtils;
  const qcOverview = latestRequest();
  const qcTable = latestRequest();
  const qcHistory = latestRequest();
  const qcStatus = latestRequest();

  function bind() {
    $('#closeAutoFilter')?.addEventListener('click', closeAutoFilterDialog);
    $('#closeAutoFilter2')?.addEventListener('click', closeAutoFilterDialog);
    $('#openAutoFilter')?.addEventListener('click', openAutoFilterDialog);
    $('#startQcScan')?.addEventListener('click', startQcScan);
    $('#refreshQcJobs')?.addEventListener('click', () => refreshQcJobs().catch(error => showToast(error.message, true)));
    $('#pauseQcScan')?.addEventListener('click', () => controlQcScan('pause'));
    $('#resumeQcScan')?.addEventListener('click', () => controlQcScan('resume'));
    $('#cancelQcScan')?.addEventListener('click', () => controlQcScan('cancel'));
    $('#qcHistory')?.addEventListener('change', () => {
      const id = $('#qcHistory').value;
      if (id) selectQcJob(id);
    });
    $('#applyQcFilters')?.addEventListener('click', () => queryQcEpisodes(0));
    $('#qcSearch')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') queryQcEpisodes(0);
    });
    $('#qcIssueFilters')?.addEventListener('change', () => queryQcEpisodes(0));
    $('#qcEpisodeTable')?.addEventListener('click', onQcEpisodeTableClick);
    $('#qcEpisodeDetail')?.addEventListener('click', onQcDetailClick);
    $('#qcEvidencePanel')?.addEventListener('click', onQcInlineClick);
    $('#qcTimelineOverlay')?.addEventListener('click', onQcInlineClick);
    $('#qcPagination')?.addEventListener('click', onQcPaginationClick);
    $('#exportQcSelection')?.addEventListener('click', exportQcSelection);
    $('#downloadQcEpisodes')?.addEventListener('click', () => downloadQcReport('episodes'));
    $('#downloadQcFindings')?.addEventListener('click', () => downloadQcReport('findings'));
  }

  function resetQcVisualization() {
    state.qcStartedJobId = null;
    $('#qcHistory').replaceChildren();
    state.qcJobs = [];
    switchQcScan(null);
  }

  function switchQcScan(scanId) {
    qcOverview.cancel();
    qcTable.cancel();
    qcHistory.cancel();
    qcStatus.cancel();
    $('#qcProgress').classList.add('hidden');
    $('#qcJobActions').classList.add('hidden');
    $('#qcReport').classList.add('hidden');
    $('#qcEpisodeDetail').replaceChildren();
    $('#qcEpisodeTable').replaceChildren();
    clearTimeout(state.autoFilterPollTimer);
    state.autoFilterPollTimer = null;
    state.autoFilterJobId = scanId;
    state.qcGeneration++;
    state.qcSummary = null;
    state.qcPage = null;
    state.qcSelectedEpisode = null;
    state.qcOverviewByEpisode = new Map();
    state.qcDetailByEpisode = new Map();
    state.qcActiveFindingId = null;
    state.qcShowRejected = false;
    state.qcPlaybackEnd = null;
    state.qcPlaybackToken += 1;
    state.qcCurrentJob = null;
    state.qcLoadedScanId = null;
    if (state.review && scanId) {
      renderEpisodeList();
      renderEpisodeHeader();
    }
    $('#qcTimelineOverlay') && ($('#qcTimelineOverlay').innerHTML = '');
    renderQcInlineEvidence();
  }

  async function loadLatestQcVisualization() {
    if (!state.dataset) return;
    const dataset = state.dataset;
    const result = await api(`/api/qc/scans?dataset=${encodeURIComponent(dataset.path)}`);
    if (state.dataset !== dataset || state.autoFilterJobId) return;
    state.qcJobs = result.jobs || [];
    const latest = state.qcJobs.find((job) => job.status === 'completed');
    if (!latest) {
      renderQcInlineEvidence();
      return;
    }
    await loadQcReport(latest.jobId, false);
  }

  async function loadQcEpisodeOverview(items) {
    const scanId = state.autoFilterJobId;
    if (!scanId || state.qcLoadedScanId !== scanId || !state.qcSummary) return;
    const wanted = new Set(items.map(item => item.episodeIndex));
    if (Number.isInteger(state.currentEpisode)) wanted.add(state.currentEpisode);
    const cache = state.qcOverviewByEpisode;
    const episodeIndices = [...wanted].filter(index => !cache.has(index));
    if (!episodeIndices.length) return;
    const request = qcOverview.start();
    try {
      const page = await api(`/api/qc/scans/${encodeURIComponent(scanId)}/episodes/query`, {
        method: 'POST', signal: request.signal,
        body: JSON.stringify({ filters: { episodeIndices, limit: episodeIndices.length } }),
      });
      if (!request.current() || state.autoFilterJobId !== scanId || state.qcOverviewByEpisode !== cache) return;
      // Missing episodes can occur after a dataset change. Cache the miss
      // so re-rendering never starts another request for the same page.
      for (const index of episodeIndices) cache.set(index, null);
      for (const episode of page.episodes || []) cache.set(episode.episodeIndex, episode);
      if (cache.size > 500) {
        for (const key of cache.keys()) if (!wanted.has(key)) cache.delete(key);
      }
      renderEpisodeList();
      renderEpisodeHeader();
    } catch (error) {
      if (request.current() && state.autoFilterJobId === scanId) showToast(error.message, true);
    }
  }

  function rememberDetail(cache, episodeIndex, detail) {
    cache.set(episodeIndex, detail);
    if (cache.size <= 40) return;
    for (const key of cache.keys()) {
      if (key !== state.currentEpisode && key !== state.qcSelectedEpisode) {
        cache.delete(key);
        break;
      }
    }
  }

  async function loadQcInlineEvidence(episodeIndex = state.currentEpisode, { force = false } = {}) {
    if (!state.autoFilterJobId || !state.qcSummary || !Number.isInteger(episodeIndex)) {
      renderQcInlineEvidence();
      return;
    }
    if (!force && state.qcDetailByEpisode.has(episodeIndex)) {
      if (state.currentEpisode === episodeIndex) renderQcInlineEvidence();
      return;
    }
    const scanId = state.autoFilterJobId;
    const cache = state.qcDetailByEpisode;
    if (state.currentEpisode === episodeIndex) renderQcInlineEvidence(null, true);
    try {
      const detail = await api(`/api/qc/scans/${encodeURIComponent(scanId)}/episodes/${episodeIndex}`);
      if (state.autoFilterJobId !== scanId || state.qcDetailByEpisode !== cache) return;
      rememberDetail(cache, episodeIndex, detail);
      if (state.currentEpisode === episodeIndex) renderQcInlineEvidence(detail);
    } catch (error) {
      if (cache === state.qcDetailByEpisode && state.currentEpisode === episodeIndex) renderQcInlineEvidence({ error: error.message });
    }
  }

  function qcFindingBounds(finding) {
    const start = finding?.adjustedStartS ?? finding?.startS;
    const end = finding?.adjustedEndS ?? finding?.endS ?? start;
    return {
      start: start == null ? null : Number(start),
      end: end == null ? null : Number(end),
    };
  }

  function qcFindingCode(finding) {
    return finding?.adjustedIssueCode || finding?.issueCode || 'QC';
  }

  function qcFindingSeverity(finding) {
    return finding?.adjustedSeverity || finding?.severity || 'warning';
  }

  function qcFindingReviewLabel(status) {
    if (status === 'confirmed') return t('qcReviewConfirmed');
    if (status === 'rejected') return t('qcReviewRejected');
    if (status === 'modified') return t('qcReviewModified');
    return t('qcUnreviewed');
  }

  function visibleQcFindings(findings = []) {
    return state.qcShowRejected
      ? findings
      : findings.filter((finding) => finding.reviewStatus !== 'rejected');
  }

  function qcRejectedToggle(findings = []) {
    const count = findings.filter((finding) => finding.reviewStatus === 'rejected').length;
    if (!count) return '';
    const label = state.qcShowRejected
      ? t('qcHideRejected')
      : t('qcShowRejected', { n: count });
    return `<button class="qc-show-rejected" data-qc-toggle-rejected aria-pressed="${state.qcShowRejected}">${escapeHtml(label)}</button>`;
  }

  function updateQcOverviewFromDetail(episodeIndex, detail) {
    const findings = (detail?.findings || []).filter(
      (finding) => finding.reviewStatus !== 'rejected',
    );
    const grouped = new Map();
    findings.forEach((finding) => {
      const issueCode = qcFindingCode(finding);
      const severity = qcFindingSeverity(finding);
      const key = `${issueCode}\u0000${severity}`;
      const current = grouped.get(key) || { issueCode, severity, count: 0 };
      current.count += 1;
      grouped.set(key, current);
    });
    const apply = (episode) => {
      if (!episode || Number(episode.episodeIndex) !== Number(episodeIndex)) return;
      episode.findingCount = findings.length;
      episode.issues = Array.from(grouped.values());
    };
    apply(state.qcOverviewByEpisode.get(Number(episodeIndex)));
    (state.qcPage?.episodes || []).forEach(apply);
    renderEpisodeList();
    renderEpisodeHeader();
    renderQcEpisodeTable();
  }

  async function saveQcFindingReview(findingId, reviewStatus) {
    if (!findingId || !['unreviewed', 'confirmed', 'rejected'].includes(reviewStatus)) return;
    const scanId = state.qcLoadedScanId;
    const cache = state.qcDetailByEpisode;
    if (!scanId || scanId !== state.autoFilterJobId) return;
    const changed = [];
    cache.forEach((detail, episodeIndex) => {
      const finding = detail?.findings?.find((item) => item.findingId === findingId);
      if (!finding) return;
      changed.push({ episodeIndex, detail, finding, previous: finding.reviewStatus || 'unreviewed' });
      finding.reviewStatus = reviewStatus;
      updateQcOverviewFromDetail(episodeIndex, detail);
    });
    if (!changed.length) return;
    if (reviewStatus === 'rejected' && !state.qcShowRejected) state.qcActiveFindingId = null;
    const rerender = () => {
      if (changed.some((item) => item.episodeIndex === state.currentEpisode)) renderQcInlineEvidence();
      const selected = changed.find((item) => item.episodeIndex === state.qcSelectedEpisode);
      if (selected) renderQcEpisodeDetail(selected.detail);
    };
    rerender();
    try {
      await api(`/api/qc/scans/${encodeURIComponent(scanId)}/findings/${encodeURIComponent(findingId)}/review`, {
        method: 'POST', body: JSON.stringify({ reviewStatus }),
      });
    } catch (error) {
      if (cache !== state.qcDetailByEpisode) return;
      changed.forEach(item => {
        if (item.finding.reviewStatus !== reviewStatus) return;
        item.finding.reviewStatus = item.previous;
        updateQcOverviewFromDetail(item.episodeIndex, item.detail);
      });
      rerender();
      showToast(error.message, true);
      return;
    }
    if (cache !== state.qcDetailByEpisode) return;
    showToast(t('qcReviewSaved', { status: qcFindingReviewLabel(reviewStatus) }));
    await refreshQcAfterEdit(scanId, cache);
  }

  async function refreshQcAfterEdit(scanId, cache) {
    try {
      const summary = await api(`/api/qc/scans/${encodeURIComponent(scanId)}/summary`);
      if (cache !== state.qcDetailByEpisode) return;
      state.qcSummary = summary;
      renderQcSummary();
      if (!$('#autoFilterDialog').classList.contains('hidden')) await queryQcEpisodes(state.qcOffset);
    } catch (error) {
      if (cache === state.qcDetailByEpisode) showToast(error.message, true);
    }
  }

  function qcFindingWhere(finding) {
    return [finding?.cameraKey, finding?.signalKey].filter(Boolean).join(' · ');
  }

  function renderQcTimeline(findings = []) {
    const host = $('#qcTimelineOverlay');
    const episode = currentEpisode();
    if (!host || !episode || !state.qcSummary) {
      if (host) host.innerHTML = '';
      return;
    }
    const duration = Math.max(0.001, Number(episode.duration || 0));
    host.innerHTML = visibleQcFindings(findings).map((finding) => {
      const { start, end } = qcFindingBounds(finding);
      if (start == null) return '';
      const safeStart = Math.max(0, Math.min(duration, start));
      const safeEnd = Math.max(safeStart, Math.min(duration, end ?? start));
      const left = safeStart / duration * 100;
      const width = Math.max(0.35, (safeEnd - safeStart) / duration * 100);
      const severity = qcFindingSeverity(finding);
      const rejected = finding.reviewStatus === 'rejected' ? ' rejected' : '';
      const active = state.qcActiveFindingId === finding.findingId ? ' active' : '';
      const label = `${qcFindingCode(finding)} · ${safeStart.toFixed(2)}s–${safeEnd.toFixed(2)}s`;
      return `<button class="qc-timeline-segment ${escapeAttr(severity)}${rejected}${active}" style="left:${left.toFixed(4)}%;width:max(7px,${width.toFixed(4)}%)" data-qc-inline-play data-finding="${escapeAttr(finding.findingId)}" data-start="${safeStart}" data-end="${safeEnd}" aria-label="${escapeAttr(label)}" data-tip="${escapeAttr(label)}"></button>`;
    }).join('');
  }

  function renderQcInlineEvidence(explicitDetail = null, loading = false) {
    const panel = $('#qcEvidencePanel');
    if (!panel) return;
    if (!state.qcSummary) {
      renderQcTimeline([]);
      const running = ['queued', 'running', 'paused'].includes(state.qcCurrentJob?.status);
      const message = running
        ? `${statusLabel(state.qcCurrentJob.status)} · ${Math.round(Number(state.qcCurrentJob.progress || 0) * 100)}%`
        : t('qcInlineEmpty');
      panel.innerHTML = `<div class="qc-evidence-empty"><div><strong>${escapeHtml(t('qcInlineTitle'))}</strong><span>${escapeHtml(message)}</span></div><button data-open-qc>${escapeHtml(t('qcInlineConfigure'))}</button></div>`;
      return;
    }
    if (loading) {
      renderQcTimeline([]);
      panel.innerHTML = `<div class="qc-evidence-empty"><div><strong>${escapeHtml(t('qcInlineTitle'))}</strong><span>${escapeHtml(t('qcInlineLoading'))}</span></div></div>`;
      return;
    }
    const detail = explicitDetail || state.qcDetailByEpisode.get(state.currentEpisode);
    if (!detail || detail.error) {
      renderQcTimeline([]);
      panel.innerHTML = `<div class="qc-evidence-empty"><div><strong>${escapeHtml(t('qcInlineTitle'))}</strong><span>${escapeHtml(detail?.error || t('qcInlineLoading'))}</span></div></div>`;
      return;
    }
    const episode = detail.episode || {};
    const allFindings = detail.findings || [];
    const findings = visibleQcFindings(allFindings);
    const intervals = findings.filter((finding) => qcFindingBounds(finding).start != null);
    const whole = findings.length - intervals.length;
    if (state.qcActiveFindingId && !findings.some((finding) => finding.findingId === state.qcActiveFindingId)) {
      state.qcActiveFindingId = null;
    }
    renderQcTimeline(intervals);
    const cards = findings.map((finding) => {
      const { start, end } = qcFindingBounds(finding);
      const range = start == null ? t('qcWholeEpisode') : `${start.toFixed(2)}s – ${(end ?? start).toFixed(2)}s`;
      const where = qcFindingWhere(finding);
      const severity = qcFindingSeverity(finding);
      const active = state.qcActiveFindingId === finding.findingId ? ' active' : '';
      const reviewed = finding.reviewStatus === 'confirmed' || finding.reviewStatus === 'rejected'
        ? ` ${finding.reviewStatus}` : '';
      return `<button class="qc-evidence-card ${escapeAttr(severity)}${active}${reviewed}" data-qc-select-finding="${escapeAttr(finding.findingId)}">
        <i class="qc-evidence-dot"></i><span><strong>${escapeHtml(qcFindingCode(finding))}</strong><small>${escapeHtml(range)}${where ? ` · ${escapeHtml(where)}` : ''}</small></span>
      </button>`;
    }).join('');
    const selected = findings.find((finding) => finding.findingId === state.qcActiveFindingId);
    let selectedHtml = '';
    if (selected) {
      const { start, end } = qcFindingBounds(selected);
      const confidence = Math.round(Number(selected.confidence || 0) * 100);
      const where = qcFindingWhere(selected);
      const reviewStatus = selected.reviewStatus || 'unreviewed';
      const reviewActions = reviewStatus === 'rejected'
        ? `<button class="qc-review-choice" data-qc-inline-review="unreviewed" data-finding="${escapeAttr(selected.findingId)}">${escapeHtml(t('qcRestoreRejected'))}</button>`
        : `<button class="qc-review-choice confirmed${reviewStatus === 'confirmed' ? ' active' : ''}" data-qc-inline-review="confirmed" data-finding="${escapeAttr(selected.findingId)}" aria-pressed="${reviewStatus === 'confirmed'}">${escapeHtml(t('qcConfirmIssue'))}</button>
          <button class="qc-review-choice rejected" data-qc-inline-review="rejected" data-finding="${escapeAttr(selected.findingId)}" aria-pressed="false">${escapeHtml(t('qcRejectIssue'))}</button>`;
      selectedHtml = `<div class="qc-evidence-detail">
        <div><p>${escapeHtml(selected.explanation || qcFindingCode(selected))}</p><div class="qc-evidence-detail-meta">${escapeHtml(t('qcInlineConfidence', { n: confidence }))}${where ? ` · ${escapeHtml(where)}` : ''} · ${escapeHtml(qcFindingSeverity(selected))}</div></div>
        <div class="qc-evidence-detail-actions">
          ${start == null ? '' : `<button class="primary" data-qc-inline-play data-finding="${escapeAttr(selected.findingId)}" data-start="${start}" data-end="${end ?? start}">▶ ${escapeHtml(t('qcInlinePlay'))}</button>`}
          ${reviewActions}
          <span class="qc-review-state review-${escapeAttr(reviewStatus)}">${escapeHtml(qcFindingReviewLabel(reviewStatus))}</span>
        </div>
        <details class="qc-evidence-raw"><summary>${escapeHtml(t('qcMetrics'))}</summary><pre>${escapeHtml(JSON.stringify({ metrics: selected.metrics, threshold: selected.threshold }, null, 2))}</pre></details>
      </div>`;
    }
    const countText = intervals.length ? t('qcInlineSegments', { n: intervals.length }) : t('qcInlineClean');
    const wholeText = whole ? ` · ${t('qcInlineWholeIssues', { n: whole })}` : '';
    panel.innerHTML = `<div class="qc-evidence-head"><div><div class="qc-evidence-title"><strong>${escapeHtml(t('qcInlineTitle'))}</strong><span>${escapeHtml(countText + wholeText)}</span><span class="qc-status ${escapeAttr(episode.integrityStatus || '')}">${escapeHtml(episode.integrityStatus === 'invalid' ? t('qcInvalid') : t('qcValid'))}</span>${qcRejectedToggle(allFindings)}</div><div class="qc-evidence-hint">${escapeHtml(t('qcInlineHint'))}</div></div><div class="qc-evidence-score"><span>${escapeHtml(t('qualityScore'))} <b>${Number(episode.qualityScore || 0).toFixed(1)}</b></span><span>${escapeHtml(t('qcAverageUsable'))} <b>${Number(episode.usableRatio || 0).toFixed(1)}%</b></span></div></div>${cards ? `<div class="qc-evidence-cards">${cards}</div>` : ''}${selectedHtml}`;
  }

  async function onQcInlineClick(event) {
    const toggleRejected = event.target.closest('[data-qc-toggle-rejected]');
    if (toggleRejected) {
      state.qcShowRejected = !state.qcShowRejected;
      if (!state.qcShowRejected) state.qcActiveFindingId = null;
      renderQcInlineEvidence();
      const selectedDetail = state.qcDetailByEpisode.get(state.qcSelectedEpisode);
      if (selectedDetail) renderQcEpisodeDetail(selectedDetail);
      return;
    }
    const open = event.target.closest('[data-open-qc]');
    if (open) return openAutoFilterDialog();
    const select = event.target.closest('[data-qc-select-finding]');
    if (select) {
      const findingId = select.dataset.qcSelectFinding;
      state.qcActiveFindingId = findingId;
      const finding = state.qcDetailByEpisode.get(state.currentEpisode)?.findings?.find(
        (item) => item.findingId === findingId,
      );
      const { start, end } = qcFindingBounds(finding);
      if (start != null) {
        playQcInterval(state.currentEpisode, start, end, findingId);
        return;
      }
      renderQcInlineEvidence();
      return;
    }
    const play = event.target.closest('[data-qc-inline-play]');
    if (play) {
      state.qcActiveFindingId = play.dataset.finding || null;
      playQcInterval(state.currentEpisode, Number(play.dataset.start), Number(play.dataset.end));
      return;
    }
    const review = event.target.closest('[data-qc-inline-review]');
    if (review) {
      await saveQcFindingReview(review.dataset.finding, review.dataset.qcInlineReview);
    }
  }

  function playQcInterval(episodeIndex, start, end, findingId = state.qcActiveFindingId) {
    if (!Number.isFinite(start)) return;
    if (state.currentEpisode !== episodeIndex) {
      selectEpisode(episodeIndex);
      state.pendingAutoPlay = false;
    }
    state.qcActiveFindingId = findingId || null;
    pauseAll();
    const episode = currentEpisode();
    const safeStart = Math.max(0, Math.min(Number(episode?.duration || 0), start));
    const safeEnd = Math.max(safeStart + 0.03, Math.min(Number(episode?.duration || end), Number.isFinite(end) ? end : start + 1));
    const token = ++state.qcPlaybackToken;
    state.qcPlaybackEnd = safeEnd;
    renderQcInlineEvidence();
    seekAll(safeStart);
    const tryPlay = (attempt = 0) => {
      if (token !== state.qcPlaybackToken || state.currentEpisode !== episodeIndex) return;
      if (state.episodeReady) {
        playAll();
        return;
      }
      if (attempt < 30) setTimeout(() => tryPlay(attempt + 1), 100);
    };
    setTimeout(() => tryPlay(), 80);
  }

  async function openAutoFilterDialog() {
    if (!state.dataset) return showToast(t('needConvertDataset'), true);
    $('#qcDatasetPath').textContent = state.dataset.path;
    $('#autoFilterDialog').classList.remove('hidden');
    try { await refreshQcJobs(); } catch (error) { showToast(error.message, true); }
  }

  function closeAutoFilterDialog() {
    $('#autoFilterDialog').classList.add('hidden');
  }

  async function refreshQcJobs() {
    if (!state.dataset) return;
    const dataset = state.dataset;
    const request = qcHistory.start();
    let result;
    try {
      result = await api(`/api/qc/scans?dataset=${encodeURIComponent(dataset.path)}`, { signal: request.signal });
    } catch (error) {
      if (request.current()) throw error;
      return;
    }
    if (!request.current() || dataset !== state.dataset) return;
    state.qcJobs = result.jobs || [];
    const history = $('#qcHistory');
    const previous = history.value || state.autoFilterJobId || '';
    history.innerHTML = state.qcJobs.length
      ? state.qcJobs.map((job) => {
        const stamp = job.createdAt ? new Date(job.createdAt).toLocaleString() : '';
        const label = `${String(job.jobId || '').slice(0, 8)} · ${statusLabel(job.status)}${stamp ? ` · ${stamp}` : ''}`;
        return `<option value="${escapeAttr(job.jobId)}">${escapeHtml(label)}</option>`;
      }).join('')
      : `<option value="">${escapeHtml(t('qcNoHistory'))}</option>`;
    const chosen = state.qcJobs.find((job) => job.jobId === previous)
      || state.qcJobs.find((job) => ['queued', 'running', 'paused'].includes(job.status))
      || state.qcJobs[0];
    if (chosen) {
      history.value = chosen.jobId;
      await selectQcJob(chosen.jobId);
    } else {
      switchQcScan(null);
      renderEpisodeList();
      renderEpisodeHeader();
      renderQcJob(null);
      $('#qcReport')?.classList.add('hidden');
    }
  }

  async function startQcScan() {
    if (!state.dataset) return showToast(t('needConvertDataset'), true);
    const button = $('#startQcScan');
    button.disabled = true;
    try {
      const config = {
        profile: $('#qcProfile').value,
        requirements: { state: $('#qcRequireState').checked },
      };
      const episodeWorkers = Number($('#qcEpisodeWorkers')?.value || 0);
      const cameraWorkers = Number($('#qcCameraWorkers')?.value || 0);
      if (episodeWorkers > 0 || cameraWorkers > 0) {
        config.runtime = {};
        if (episodeWorkers > 0) config.runtime.episodeWorkers = episodeWorkers;
        if (cameraWorkers > 0) config.runtime.cameraWorkers = cameraWorkers;
      }
      const dataset = state.dataset;
      const job = await api('/api/qc/scans', {
        method: 'POST',
        body: JSON.stringify({
          dataset: state.dataset.path,
          config,
          useCache: $('#qcUseCache').checked,
        }),
      });
      if (state.dataset !== dataset) return;
      switchQcScan(job.jobId);
      state.qcStartedJobId = job.jobId;
      state.qcCurrentJob = job;
      $('#qcHistory').replaceChildren();
      state.qcJobs = [job, ...state.qcJobs.filter((item) => item.jobId !== job.jobId)];
      renderQcJob(job);
      scheduleQcPoll();
      showToast(t('qcScanStarted', { id: String(job.jobId).slice(0, 8) }));
      await refreshQcJobs();
    } catch (error) {
      showToast(error.message, true);
    } finally {
      button.disabled = false;
    }
  }

  async function selectQcJob(jobId) {
    if (!jobId) return;
    if (state.autoFilterJobId !== jobId) switchQcScan(jobId);
    const generation = state.qcGeneration;
    const request = qcStatus.start();
    if ($('#qcHistory')) $('#qcHistory').value = jobId;
    if (state.autoFilterPollTimer) clearTimeout(state.autoFilterPollTimer);
    try {
      const job = await api(`/api/qc/scans/${encodeURIComponent(jobId)}/status`, { signal: request.signal });
      if (!request.current() || state.qcGeneration !== generation) return;
      renderQcJob(job);
      if (job.status === 'completed') {
        await loadQcReport(jobId);
        if (state.qcGeneration === generation && state.qcStartedJobId === jobId) {
          state.qcStartedJobId = null;
          closeAutoFilterDialog();
          applyWorkspaceMode('filter');
          showToast(t('qcInlineCompleted'));
        }
      } else if (['queued', 'running', 'paused'].includes(job.status)) {
        scheduleQcPoll(job.status === 'paused' ? 3000 : 1000);
      } else {
        $('#qcReport')?.classList.add('hidden');
      }
    } catch (error) {
      if (!request.current()) return;
      showToast(error.message, true);
      if (['queued', 'running', 'paused'].includes(state.qcCurrentJob?.status)) scheduleQcPoll(3000);
    }
  }

  function scheduleQcPoll(delay = 1200) {
    if (state.autoFilterPollTimer) clearTimeout(state.autoFilterPollTimer);
    state.autoFilterPollTimer = setTimeout(async () => {
      state.autoFilterPollTimer = null;
      if (!state.autoFilterJobId) return;
      await selectQcJob(state.autoFilterJobId);
    }, delay);
  }

  function renderQcJob(job) {
    const progress = $('#qcProgress');
    const actions = $('#qcJobActions');
    if (!job) {
      state.qcCurrentJob = null;
      progress?.classList.add('hidden');
      actions?.classList.add('hidden');
      renderQcInlineEvidence();
      return;
    }
    state.qcCurrentJob = job;
    const ratio = Math.max(0, Math.min(1, Number(job.progress) || 0));
    const pct = Math.round(ratio * 100);
    progress?.classList.remove('hidden');
    if (progress) {
      progress.querySelector('i').style.width = `${pct}%`;
      progress.querySelector('span').textContent = `${statusLabel(job.status)} · ${job.current || 0}/${job.total || 0} · ${pct}%${job.message ? ` · ${job.message}` : ''}`;
    }
    const active = ['queued', 'running', 'paused'].includes(job.status);
    actions?.classList.toggle('hidden', !active);
    $('#pauseQcScan').classList.toggle('hidden', job.status === 'paused');
    $('#resumeQcScan').classList.toggle('hidden', job.status !== 'paused');
    if (job.status === 'failed') showToast(job.error || job.message || t('qcScanFailed'), true);
    if (!state.qcSummary) renderQcInlineEvidence();
  }

  async function controlQcScan(action) {
    if (!state.autoFilterJobId) return;
    const generation = state.qcGeneration;
    clearTimeout(state.autoFilterPollTimer);
    qcStatus.cancel();
    try {
      const job = await api(`/api/qc/scans/${encodeURIComponent(state.autoFilterJobId)}/${action}`, {
        method: 'POST', body: '{}',
      });
      if (state.qcGeneration !== generation) return;
      renderQcJob(job);
      if (['queued', 'running', 'paused', 'completed'].includes(job.status)) scheduleQcPoll(500);
    } catch (error) {
      if (state.qcGeneration !== generation) return;
      showToast(error.message, true);
      scheduleQcPoll(1000);
    }
  }

  async function loadQcReport(scanId, showTable = true) {
    if (state.autoFilterJobId !== scanId) switchQcScan(scanId);
    const generation = state.qcGeneration;
    state.qcShowRejected = false;
    const summary = await api(`/api/qc/scans/${encodeURIComponent(scanId)}/summary`);
    if (state.qcGeneration !== generation) return;
    state.qcSummary = summary;
    state.qcLoadedScanId = scanId;
    state.qcOverviewByEpisode = new Map();
    state.qcSelectedEpisode = null;
    $('#qcEpisodeDetail').replaceChildren();
    state.qcDetailByEpisode = new Map();
    state.qcActiveFindingId = null;
    $('#qcReport').classList.remove('hidden');
    renderQcSummary();
    renderEpisodeList();
    await Promise.all([
      showTable ? queryQcEpisodes(0) : null,
      loadQcInlineEvidence(state.currentEpisode, { force: true }),
    ]);
  }

  function renderQcSummary() {
    const totals = state.qcSummary?.totals || {};
    const cards = [
      [t('qcEpisodes'), totals.episodes || 0, ''],
      [t('qcInvalid'), totals.invalid || 0, 'invalid'],
      [t('qcAverageQuality'), Number(totals.averageQuality || 0).toFixed(1), 'good'],
      [t('qcAverageUsable'), `${Number(totals.averageUsable || 0).toFixed(1)}%`, 'good'],
      [t('qcAverageCoverage'), `${Number(totals.averageCoverage || 0).toFixed(1)}%`, ''],
    ];
    $('#qcSummaryCards').innerHTML = cards.map(([label, value, css]) =>
      `<div class="qc-summary-card ${css}"><strong>${escapeHtml(value)}</strong><span>${escapeHtml(label)}</span></div>`).join('');
    const issues = state.qcSummary?.issues || [];
    const issueHtml = issues.length
      ? issues.map((item) => `<span class="qc-issue-chip ${escapeAttr(item.severity)}"><b>${escapeHtml(item.issueCode)}</b> ${item.count} · ${item.episodes} ep</span>`).join('')
      : `<span class="muted">${escapeHtml(t('qcNoFindings'))}</span>`;
    const detectorHtml = (state.qcSummary?.detectors || []).map((detector) => {
      const coverage = detector.coverage == null ? '—' : `${Number(detector.coverage).toFixed(0)}%`;
      const skipped = Number(detector.skippedCount) || 0;
      const failed = Number(detector.failedCount) || 0;
      const css = failed ? 'error' : skipped ? 'warning' : '';
      const details = `${coverage}${skipped ? ` · ${t('qcSkippedCount', { n: skipped })}` : ''}${failed ? ` · ${t('qcFailedCount', { n: failed })}` : ''}`;
      return `<span class="qc-issue-chip detector ${css}" data-tip="${escapeAttr(detector.skipReason || '')}"><b>${escapeHtml(detector.detectorId)}</b> ${escapeHtml(details)}</span>`;
    }).join('');
    $('#qcIssueSummary').innerHTML = `${issueHtml}${detectorHtml}`;
    const checked = new Set($$('#qcIssueFilters input:checked').map((input) => input.value));
    $('#qcIssueFilters').innerHTML = issues.map((item) => `<label>
      <input type="checkbox" value="${escapeAttr(item.issueCode)}"${checked.has(item.issueCode) ? ' checked' : ''}>
      <span>${escapeHtml(item.issueCode)} (${item.episodes})</span>
    </label>`).join('');
  }

  function qcFilters({ paginate = true } = {}) {
    const numberOrNull = (selector) => {
      const raw = $(selector)?.value;
      return raw === '' || raw == null ? null : Number(raw);
    };
    return {
      search: $('#qcSearch')?.value.trim() || '',
      integrityStatus: $('#qcIntegrityFilter')?.value || null,
      decision: $('#qcDecisionFilter')?.value || null,
      minimumQuality: numberOrNull('#qcMinQuality'),
      minimumUsable: numberOrNull('#qcMinUsable'),
      issueCodes: $$('#qcIssueFilters input:checked').map((input) => input.value),
      ...(paginate ? { limit: 100, offset: state.qcOffset } : {}),
    };
  }

  async function queryQcEpisodes(offset = 0) {
    if (!state.autoFilterJobId) return;
    const request = qcTable.start();
    const scanId = state.autoFilterJobId;
    state.qcOffset = Math.max(0, Number(offset) || 0);
    try {
      const page = await api(`/api/qc/scans/${encodeURIComponent(state.autoFilterJobId)}/episodes/query`, {
        method: 'POST', signal: request.signal, body: JSON.stringify({ filters: qcFilters() }),
      });
      if (!request.current() || scanId !== state.autoFilterJobId) return;
      state.qcPage = page;
      renderQcEpisodeTable();
      renderQcPagination();
      $('#qcSelectionCount').textContent = t('qcSelectionCount', { n: page.total || 0 });
    } catch (error) {
      if (request.current() && scanId === state.autoFilterJobId) showToast(error.message, true);
    }
  }

  function effectiveQcDecision(episode) {
    return episode.manualDecision || episode.autoDecision || 'review';
  }

  function renderQcEpisodeTable() {
    const rows = state.qcPage?.episodes || [];
    $('#qcEpisodeTable').innerHTML = rows.length ? rows.map((episode) => {
      const decision = effectiveQcDecision(episode);
      const issues = (episode.issues || []).map((item) => `<span class="severity-${escapeAttr(item.severity)}">${escapeHtml(item.issueCode)}${item.count > 1 ? ` ×${item.count}` : ''}</span>`).join('');
      return `<button class="qc-episode-row ${escapeAttr(episode.integrityStatus)}${state.qcSelectedEpisode === episode.episodeIndex ? ' selected' : ''}" data-qc-episode="${episode.episodeIndex}">
        <span><strong>Episode ${episode.episodeIndex}</strong><small>${escapeHtml(episode.taskText || t('noTask'))}</small></span>
        <span class="qc-score"><b>${Number(episode.qualityScore).toFixed(1)}</b><small>${escapeHtml(t('qualityScore'))}</small></span>
        <span class="qc-score"><b>${Number(episode.usableRatio).toFixed(1)}%</b><small>${escapeHtml(t('qcAverageUsable'))}</small></span>
        <span class="qc-status ${escapeAttr(episode.integrityStatus)}">${escapeHtml(episode.integrityStatus === 'invalid' ? t('qcInvalid') : t('qcValid'))}</span>
        <span class="qc-status ${escapeAttr(decision)}">${escapeHtml(stateLabel(decision))}</span>
        <span class="qc-row-issues">${issues || escapeHtml(t('qcNoFindings'))}</span>
      </button>`;
    }).join('') : `<div class="empty">${escapeHtml(t('noMatchingEpisode'))}</div>`;
  }

  function renderQcPagination() {
    const page = state.qcPage || { total: 0, limit: 100, offset: 0 };
    const current = Math.floor(page.offset / page.limit) + 1;
    const totalPages = Math.max(1, Math.ceil(page.total / page.limit));
    $('#qcPagination').innerHTML = `<button data-qc-page="${Math.max(0, page.offset - page.limit)}"${page.offset <= 0 ? ' disabled' : ''}>${escapeHtml(t('qcPrevious'))}</button>
      <span>${escapeHtml(t('qcPage', { current, total: totalPages }))}</span>
      <button data-qc-page="${page.offset + page.limit}"${page.offset + page.limit >= page.total ? ' disabled' : ''}>${escapeHtml(t('qcNext'))}</button>`;
  }

  function onQcEpisodeTableClick(event) {
    const row = event.target.closest('[data-qc-episode]');
    if (row) loadQcEpisodeDetail(Number(row.dataset.qcEpisode));
  }

  function onQcPaginationClick(event) {
    const button = event.target.closest('[data-qc-page]');
    if (button && !button.disabled) queryQcEpisodes(Number(button.dataset.qcPage));
  }

  async function loadQcEpisodeDetail(episodeIndex) {
    if (!state.autoFilterJobId || !Number.isInteger(episodeIndex)) return;
    const cache = state.qcDetailByEpisode;
    if (state.qcLoadedScanId !== state.autoFilterJobId) return;
    state.qcSelectedEpisode = episodeIndex;
    renderQcEpisodeTable();
    const panel = $('#qcEpisodeDetail');
    panel.innerHTML = `<div class="empty">${escapeHtml(t('busyDefault'))}</div>`;
    try {
      const detail = await api(`/api/qc/scans/${encodeURIComponent(state.autoFilterJobId)}/episodes/${episodeIndex}`);
      if (cache !== state.qcDetailByEpisode || state.qcSelectedEpisode !== episodeIndex) return;
      rememberDetail(cache, episodeIndex, detail);
      renderQcEpisodeDetail(detail);
      if (state.currentEpisode === episodeIndex) renderQcInlineEvidence(detail);
    } catch (error) {
      if (cache !== state.qcDetailByEpisode || state.qcSelectedEpisode !== episodeIndex) return;
      panel.innerHTML = `<div class="empty error">${escapeHtml(error.message)}</div>`;
    }
  }

  function renderQcEpisodeDetail(detail) {
    const episode = detail.episode;
    const decision = effectiveQcDecision(episode);
    const allFindings = detail.findings || [];
    const findings = visibleQcFindings(allFindings);
    const detectorSkips = (detail.detectors || []).filter((item) => item.status === 'skipped' || item.status === 'failed');
    const findingHtml = findings.length ? findings.map((finding) => {
      const start = finding.adjustedStartS ?? finding.startS;
      const end = finding.adjustedEndS ?? finding.endS;
      const code = finding.adjustedIssueCode || finding.issueCode;
      const severity = finding.adjustedSeverity || finding.severity;
      const where = [finding.cameraKey, finding.signalKey].filter(Boolean).join(' · ');
      const interval = start == null ? t('qcWholeEpisode') : `${Number(start).toFixed(2)}s – ${Number(end ?? start).toFixed(2)}s`;
      const reviewStatus = finding.reviewStatus || 'unreviewed';
      const reviewActions = reviewStatus === 'rejected'
        ? `<button class="qc-review-choice" data-qc-review="unreviewed" data-finding="${escapeAttr(finding.findingId)}">${escapeHtml(t('qcRestoreRejected'))}</button>`
        : `<button class="qc-review-choice confirmed${reviewStatus === 'confirmed' ? ' active' : ''}" data-qc-review="confirmed" data-finding="${escapeAttr(finding.findingId)}" aria-pressed="${reviewStatus === 'confirmed'}">${escapeHtml(t('qcConfirmIssue'))}</button>
          <button class="qc-review-choice rejected" data-qc-review="rejected" data-finding="${escapeAttr(finding.findingId)}" aria-pressed="false">${escapeHtml(t('qcRejectIssue'))}</button>`;
      return `<article class="qc-finding ${escapeAttr(severity)}">
        <header class="qc-finding-head"><strong>${escapeHtml(code)}</strong><span>${escapeHtml(severity)} · ${Math.round(Number(finding.confidence || 0) * 100)}%</span></header>
        <div class="qc-finding-meta">${escapeHtml(interval)}${where ? ` · ${escapeHtml(where)}` : ''}</div>
        <p>${escapeHtml(finding.explanation || '')}</p>
        <details><summary>${escapeHtml(t('qcMetrics'))}</summary><pre>${escapeHtml(JSON.stringify({ metrics: finding.metrics, threshold: finding.threshold }, null, 2))}</pre></details>
        <footer class="qc-finding-actions">
          ${start == null ? '' : `<button data-qc-seek="${Number(start)}" data-qc-seek-episode="${episode.episodeIndex}">${escapeHtml(t('qcViewEvidence'))}</button>`}
          ${reviewActions}
          <span class="qc-review-state review-${escapeAttr(reviewStatus)}">${escapeHtml(qcFindingReviewLabel(reviewStatus))}</span>
        </footer>
      </article>`;
    }).join('') : `<div class="empty">${escapeHtml(t('qcNoFindings'))}</div>`;
    const skipHtml = detectorSkips.length
      ? `<details class="qc-skips"><summary>${escapeHtml(t('qcSkippedDetectors', { n: detectorSkips.length }))}</summary>${detectorSkips.map((item) => `<p><b>${escapeHtml(item.detectorId)}</b>: ${escapeHtml(item.skipReason || item.status)}</p>`).join('')}</details>`
      : '';
    $('#qcEpisodeDetail').innerHTML = `<div class="qc-detail-head">
      <div><h3>Episode ${episode.episodeIndex}</h3><p>${escapeHtml(episode.taskText || t('noTask'))}</p></div>
      <span class="qc-status ${escapeAttr(episode.integrityStatus)}">${escapeHtml(episode.integrityStatus === 'invalid' ? t('qcInvalid') : t('qcValid'))}</span>
    </div>
    <div class="qc-detail-metrics"><div><strong>${Number(episode.qualityScore).toFixed(1)}</strong><span>${escapeHtml(t('qualityScore'))}</span></div><div><strong>${Number(episode.usableRatio).toFixed(1)}%</strong><span>${escapeHtml(t('qcAverageUsable'))}</span></div><div><strong>${Number(episode.coverage).toFixed(1)}%</strong><span>${escapeHtml(t('qcAverageCoverage'))}</span></div></div>
    <div class="qc-manual-decision"><span>${escapeHtml(t('qcManualDecision'))}: <b>${escapeHtml(stateLabel(decision))}</b></span>
      <button data-qc-decision="pass">${escapeHtml(t('filterPass'))}</button><button data-qc-decision="review">${escapeHtml(t('filterReview'))}</button><button data-qc-decision="quarantine">${escapeHtml(t('filterQuarantine'))}</button>
    </div>${skipHtml}<div class="qc-findings"><h4>${escapeHtml(t('qcFindings'))} (${findings.length}) ${qcRejectedToggle(allFindings)}</h4>${findingHtml}</div>`;
  }

  async function onQcDetailClick(event) {
    const scanId = state.qcLoadedScanId;
    const episode = state.qcSelectedEpisode;
    const cache = state.qcDetailByEpisode;
    if (!scanId || scanId !== state.autoFilterJobId || !cache.has(episode)) return;
    const toggleRejected = event.target.closest('[data-qc-toggle-rejected]');
    if (toggleRejected) {
      state.qcShowRejected = !state.qcShowRejected;
      if (!state.qcShowRejected) state.qcActiveFindingId = null;
      const detail = state.qcDetailByEpisode.get(state.qcSelectedEpisode);
      if (detail) renderQcEpisodeDetail(detail);
      renderQcInlineEvidence();
      return;
    }
    const seek = event.target.closest('[data-qc-seek]');
    if (seek) {
      const episodeIndex = Number(seek.dataset.qcSeekEpisode);
      const seconds = Number(seek.dataset.qcSeek);
      if (!state.episodeByIndex.has(episodeIndex)) return showToast(t('qcEpisodeUnavailable'), true);
      closeAutoFilterDialog();
      applyWorkspaceMode('filter');
      const finding = state.qcDetailByEpisode.get(episodeIndex)?.findings?.find((item) => {
        const start = item.adjustedStartS ?? item.startS;
        return Math.abs(Number(start) - seconds) < 0.001;
      });
      const end = finding ? (finding.adjustedEndS ?? finding.endS ?? seconds + 1) : seconds + 1;
      state.qcActiveFindingId = finding?.findingId || null;
      playQcInterval(episodeIndex, seconds, Number(end));
      return;
    }
    const review = event.target.closest('[data-qc-review]');
    if (review) {
      await saveQcFindingReview(review.dataset.finding, review.dataset.qcReview);
      return;
    }
    const decision = event.target.closest('[data-qc-decision]');
    if (decision) {
      try {
        await api(`/api/qc/scans/${encodeURIComponent(scanId)}/episodes/${episode}/review`, {
          method: 'POST', body: JSON.stringify({ decision: decision.dataset.qcDecision, note: '' }),
        });
        if (cache !== state.qcDetailByEpisode) return;
        cache.delete(episode);
        if (state.qcSelectedEpisode === episode) await loadQcEpisodeDetail(episode);
        await refreshQcAfterEdit(scanId, cache);
      } catch (error) { showToast(error.message, true); }
    }
  }

  async function exportQcSelection() {
    if (!state.autoFilterJobId || !state.dataset) return;
    try {
      const generation = state.qcGeneration;
      const selection = await api(`/api/qc/scans/${encodeURIComponent(state.autoFilterJobId)}/selection/preview`, {
        method: 'POST', body: JSON.stringify({ filters: qcFilters({ paginate: false }) }),
      });
      if (state.qcGeneration !== generation) return;
      if (selection.invalidEpisodes?.length) showToast(t('qcInvalidExcluded', { n: selection.invalidEpisodes.length }), true);
      if (!selection.episodes?.length) return showToast(t('qcNoExportable'), true);
      openExportDialog({
        fixedEpisodes: selection.episodes,
        invalidCount: selection.invalidEpisodes?.length || 0,
        suffix: '_qc_filtered',
        source: 'qc',
      });
    } catch (error) { showToast(error.message, true); }
  }

  function downloadQcReport(kind) {
    if (!state.autoFilterJobId) return;
    window.open(`/api/qc/scans/${encodeURIComponent(state.autoFilterJobId)}/export-report?kind=${encodeURIComponent(kind)}`, '_blank', 'noopener');
  }

  function localize() {
    if (!state.qcSummary) return;
    renderQcSummary();
    renderQcEpisodeTable();
    renderQcPagination();
    const detail = state.qcDetailByEpisode.get(state.qcSelectedEpisode);
    if (detail) renderQcEpisodeDetail(detail);
  }

  return {
    bind, localize, resetQcVisualization, loadLatestQcVisualization,
    loadQcEpisodeOverview, loadQcInlineEvidence, renderQcInlineEvidence, closeAutoFilterDialog,
  };
};
