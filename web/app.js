(() => {
  const params = new URLSearchParams(location.search);
  // Auth uses an HttpOnly cookie set by the server on first visit. The
  // legacy token (query / meta) is kept only as a fallback for old servers.
  const token = params.get('token') || document.querySelector('meta[name="lerobot-token"]')?.content || '';
  if (params.get('token')) {
    // Scrub the token from the address bar / browser history.
    params.delete('token');
    const query = params.toString();
    history.replaceState(null, '', `${location.pathname}${query ? `?${query}` : ''}`);
  }
  const state = {
    browseRoot: '', currentFolder: '', paths: window.EmbodyUtils.serverPaths('posix'),
    dataset: null, episodeByIndex: new Map(), states: {}, quarantineReasons: {}, quarantineReasonOptions: [], review: null, currentEpisode: null, lastEdit: null,
    playing: false, animationFrame: null, playbackId: 0, playbackStart: 0, progressPath: '',
    timelineDragging: false, resumeAfterSeek: false, seekSequence: 0,
    previewSeekTimer: null, pendingSeekSeconds: 0,
    autoFilterPollTimer: null, autoFilterJobId: null,
    qcJobs: [],
    qcSummary: null,
    qcPage: null,
    qcOffset: 0,
    qcSelectedEpisode: null,
    qcOverviewByEpisode: new Map(),
    qcDetailByEpisode: new Map(),
    qcActiveFindingId: null,
    qcShowRejected: false,
    qcPlaybackEnd: null,
    qcPlaybackToken: 0,
    qcStartedJobId: null,
    qcCurrentJob: null,
    qcLoadedScanId: null, qcGeneration: 0,
    episodeReady: false, requiredBufferSeconds: 2,
    pendingAutoPlay: false,
    trajectory: null, trajectoryEpisode: null,
    convertContext: null, // { path, format } for standalone convert
    convertJobs: [],
    mergeContext: null, // { sources, preflight, browserPath, outputTouched }
    breakpoints: [], // sorted seconds; consecutive pairs form draft intervals
    draftIntervalMeta: {}, // `${start}_${end}` -> { tags, note }
    trajVisible: null, // boolean[] aligned to action dims
    trajScaleMode: 'per', // shared | per
    workspaceMode: 'browse',
    primaryLayer: 'data',
    exportContext: null,
    deploymentSessionId: null,
    deploymentTimer: null,
    deploymentPreviewTimer: null,
    deploymentPollGeneration: 0, pollFailures: 0, startingLive: false,
    deploymentSnapshot: null,
    deploymentRobotConnected: false,
    deploymentConfigsReady: false, deploymentOptionsReady: false,
    deploymentConfigCache: { robot: new Map(), model: new Map() },
    deploymentTrajectoryGroup: 'left',
    deploymentLiveStateHistory: [],
    deploymentLiveStateNames: [],
    deploymentLiveStateUnits: [],
    deploymentLiveStateCapturedNs: null,
    deploymentLiveStateSessionId: null,
    deploymentLogRefreshTick: 0,
    deploymentLogLoading: false,
    deploymentLogRows: [],
    deploymentLogClearMarkers: {},
    deploymentSchedulerDirty: false,
    deploymentSchedulerApplying: false,
    deploymentOfflineDatasetMeta: null,
    deploymentOfflineLoadGeneration: 0,
    deploymentOfflineLoading: false,
    deploymentOfflineRunGeneration: 0,
    deploymentOfflineRunning: false,
    deploymentOfflineDrawFrame: null,
    deploymentOfflineReplay: null,
    deploymentOfflineReplayLoading: false,
    deploymentOfflineReplayPlaying: false,
    deploymentOfflineReplayAnimation: null,
    deploymentOfflineReplayResumeAfterSeek: false,
    deploymentOfflineReplayGroup: 'left',
    deploymentOfflineReplaySource: 'action',
    deploymentResizeFrame: null,
    deploymentOfflineResult: null,
    deploymentModelIoRenderKey: null,
    deploymentPreviewRenderKey: null,
  };

  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => Array.from(document.querySelectorAll(selector));

  // Shared DOM-free helpers live in utils.js (window.EmbodyUtils).
  const { escapeHtml, escapeAttr, formatTime, downsampleSeries, mediaIdentity, latestRequest } = window.EmbodyUtils;

  const t = (key, vars) => (window.EmbodyI18n ? window.EmbodyI18n.t(key, vars) : key);


  async function api(url, options = {}) {
    const response = await fetch(url, {
      ...options,
      headers: { 'Content-Type': 'application/json', 'X-LeRobot-Token': token, ...(options.headers || {}) }
    }).catch(error => {
      if (!options.signal?.aborted) serverStatus('serverUnavailable');
      throw error;
    });
    if (response.ok) serverStatus('serverConnected');
    else if (response.status === 401 || response.status >= 500) serverStatus('serverUnavailable');
    if (!response.ok) {
      let message = `${response.status} ${response.statusText}`;
      try { message = (await response.json()).detail || message; } catch {}
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return response.json();
  }

  // Custom tooltip for [data-tip] elements: instant, styled, multiline,
  // follows the pointer and stays inside the viewport (unlike native title).
  function initTooltips() {
    const tip = document.createElement('div');
    tip.className = 'app-tooltip hidden';
    document.body.appendChild(tip);
    let anchor = null;
    const hide = () => {
      anchor = null;
      tip.classList.add('hidden');
    };
    const position = (x, y) => {
      const pad = 14;
      const rect = tip.getBoundingClientRect();
      let left = x + pad;
      let top = y + pad;
      if (left + rect.width > window.innerWidth - 8) left = x - rect.width - pad;
      if (top + rect.height > window.innerHeight - 8) top = y - rect.height - pad;
      tip.style.left = `${Math.max(8, left)}px`;
      tip.style.top = `${Math.max(8, top)}px`;
    };
    document.addEventListener('mouseover', (event) => {
      const target = event.target.closest?.('[data-tip]');
      if (!target || target === anchor) return;
      const text = target.dataset.tip;
      if (!text) return;
      anchor = target;
      tip.textContent = text;
      tip.classList.remove('hidden');
      position(event.clientX, event.clientY);
    });
    document.addEventListener('mousemove', (event) => {
      if (anchor) position(event.clientX, event.clientY);
    });
    document.addEventListener('mouseout', (event) => {
      if (anchor && !anchor.contains(event.relatedTarget)) hide();
    });
    document.addEventListener('scroll', hide, true);
    document.addEventListener('click', hide, true);
  }

  const services = { $, $$, t, api, state, showToast };
  const operations = window.createDataOperations({ ...services, getState });
  const {
    statusLabel, exportDecisionCounts, refreshConvertJobs, openExportDialog, closeExportDialog,
    openConvertDialog, closeConvertDialog, openMergeDialog, closeMergeDialog,
  } = operations;
  const qcWorkspace = window.createQcWorkspace({
    ...services, statusLabel, stateLabel, applyWorkspaceMode, renderEpisodeList, renderEpisodeHeader,
    currentEpisode, selectEpisode, playAll, pauseAll, seekAll, openExportDialog,
  });
  const {
    resetQcVisualization, loadLatestQcVisualization, loadQcEpisodeOverview,
    loadQcInlineEvidence, renderQcInlineEvidence, closeAutoFilterDialog,
  } = qcWorkspace;

  const browser = window.EmbodyBrowser.createBrowser({
    $, t, api, openDataset, convert: openConvertDialog, reconnect: connectData,
    onPath: path => { state.currentFolder = path; },
    onError: error => showToast(error.message, true),
  });

  function serverStatus(key) {
    const status = $('#serverStatus');
    if (status.title === t(key)) return;
    status.classList.remove('pending');
    status.classList.toggle('offline', key === 'serverUnavailable');
    status.querySelector('span').dataset.i18n = key;
    status.querySelector('span').textContent = t(key);
    status.title = t(key);
  }

  let dataStarted = false;
  async function connectData() {
    dataStarted = true;
    try {
      const health = await api('/api/health');
      state.quarantineReasonOptions = normalizeQuarantineReasonOptions(health.review?.quarantineReasons);
      renderQuarantineReasonOptions();
      if (health.review?.configError) showToast(t('reviewConfigError', { msg: health.review.configError }), true);
      state.browseRoot = health.browseRoot;
      state.paths = window.EmbodyUtils.serverPaths(health.pathStyle);
      browser.setDrives(health.drives || []);
      $('#pathInput').value = health.browseRoot;
      await browser.browse(health.browseRoot);
    } catch (error) {
      $('#folderList').innerHTML = `<div class="empty error">${escapeHtml(t('cannotConnect', { msg: error.message }))}
        <button data-retry="true">${escapeHtml(t('folderRetry'))}</button></div>`;
    }
    refreshConvertJobs().catch(() => {});
  }

  function initialize() {
    browser.bind();
    operations.bind();
    qcWorkspace.bind();
    bindReview();
    bindDeployment();
    bindLanguage();
    initTooltips();
    let deploy = location.hash === '#deploy';
    try { deploy ||= localStorage.getItem('embodit-primary-layer') === 'deploy'; } catch {}
    if (deploy) openDeploymentWorkspace();
    else openDataWorkspace();
  }

  function bindDeployment() {
    $('#openDataWorkspace')?.addEventListener('click', openDataWorkspace);
    $('#openDeployment')?.addEventListener('click', openDeploymentWorkspace);
    for (const id of ['#deploymentRobotSelect', '#deploymentModelSelect']) {
      $(id).addEventListener('change', () => loadSelectedDeploymentConfigs()
        .catch(error => setDeploymentResult({ error: error.message }, t('deployFailed'), true)));
    }
    $('#deploymentTaskPrompt')?.addEventListener('input', onDeploymentPromptInput);
    $('#deploymentDoctor').addEventListener('click', checkDeploymentHosts);
    $('#checkDeploymentRobot')?.addEventListener('click', checkDeploymentRobotConnection);
    $('#prepareDeploymentModel')?.addEventListener('click', prepareDeploymentModel);
    $('#disconnectDeploymentRobot')?.addEventListener('click', disconnectDeploymentRobot);
    $('#closeDeploymentModel')?.addEventListener('click', closeDeploymentModel);
    $('#applyDeploymentPrompt')?.addEventListener('click', applyDeploymentPrompt);
    $('#applyDeploymentScheduler')?.addEventListener('click', applyDeploymentScheduler);
    ['#deploymentInferenceMode', '#deploymentActionSteps', '#deploymentRequestAfterSteps'].forEach((selector) => {
      $(selector)?.addEventListener('input', onDeploymentSchedulerInput);
    });
    $('#stopDeployment')?.addEventListener('click', stopDeploymentSession);
    $('#startLiveDeployment')?.addEventListener('click', startLiveDeployment);
    $('#stopLiveDeployment')?.addEventListener('click', stopLiveDeployment);
    $('#deploymentRecordLive')?.addEventListener('change', () => {
      setDeploymentRecordingStatus(t($('#deploymentRecordLive').checked ? 'deployRecordingEnabled' : 'deployRecordingIdle'));
    });
    $('#recordDeploymentPose')?.addEventListener('click', recordDeploymentPose);
    $('#moveDeploymentPose')?.addEventListener('click', moveDeploymentPose);
    $('#deleteDeploymentPose')?.addEventListener('click', deleteDeploymentPose);
    $('#deploymentPoseSelect')?.addEventListener('change', syncDeploymentPoseButtons);
    $('#deploymentLogSource')?.addEventListener('change', () => {
      state.logRenderKey = null;
      state.deploymentLogRows = [];
      refreshDeploymentExecutionLog(true);
    });
    $('#deploymentLogFilter')?.addEventListener('input', () => renderDeploymentLogRows(state.deploymentLogRows));
    $('#clearDeploymentLogView')?.addEventListener('click', () => {
      const source = $('#deploymentLogSource')?.value || 'orchestration';
      if (source === 'orchestration') {
        const events = state.deploymentSnapshot?.events || [];
        state.deploymentLogClearMarkers[source] = events.at(-1)?.timeNs || Date.now() * 1e6;
      } else {
        state.deploymentLogClearMarkers[source] = state.deploymentLogRows.at(-1)?.message || null;
      }
      state.logRenderKey = null;
      state.deploymentLogRows = [];
      const output = $('#deploymentExecutionLog');
      if (output) output.innerHTML = `<div class="deployment-log-empty">${escapeHtml(t('deployLogsCleared'))}</div>`;
    });
    $('#deploymentTrajectoryGroups')?.addEventListener('click', onDeploymentTrajectoryGroup);
    $('#deploymentTrajectoryScale')?.addEventListener('change', renderCurrentDeploymentTrajectory);
    $('#useCurrentOfflineDataset')?.addEventListener('click', useCurrentDeploymentOfflineDataset);
    $('#loadDeploymentOfflineDataset')?.addEventListener('click', () => loadDeploymentOfflineDataset());
    $('#deploymentOfflineDataset')?.addEventListener('input', () => {
      closeDeploymentOfflineReplay();
      if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
      state.deploymentOfflineLoadGeneration += 1;
      state.deploymentOfflineLoading = false;
      state.deploymentOfflineDatasetMeta = null;
      syncDeploymentOfflineControls();
    });
    $('#deploymentOfflineEpisode')?.addEventListener('change', () => {
      closeDeploymentOfflineReplay();
      if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
      syncDeploymentOfflineFrame();
    });
    $('#deploymentOfflineFrame')?.addEventListener('input', syncDeploymentOfflineControls);
    $('#runDeploymentOfflineEvaluation')?.addEventListener('click', runDeploymentOfflineEvaluation);
    $('#replayDeploymentOffline')?.addEventListener('click', startDeploymentOfflineReplay);
    $('#closeDeploymentOfflineResult')?.addEventListener('click', closeDeploymentOfflineResult);
    $('#closeDeploymentOfflineReplay')?.addEventListener('click', closeDeploymentOfflineReplay);
    $('#deploymentOfflineReplayPlay')?.addEventListener('click', toggleDeploymentOfflineReplay);
    $('#deploymentOfflineReplayRobot')?.addEventListener('click', startDeploymentHardwareReplay);
    $('#deploymentOfflineReplayRobotStop')?.addEventListener('click', stopDeploymentHardwareReplay);
    $('#deploymentOfflineReplayTimeline')?.addEventListener('pointerdown', beginDeploymentOfflineReplaySeek);
    $('#deploymentOfflineReplayTimeline')?.addEventListener('input', onDeploymentOfflineReplaySeek);
    $('#deploymentOfflineReplayTimeline')?.addEventListener('change', endDeploymentOfflineReplaySeek);
    $('#deploymentOfflineReplaySpeed')?.addEventListener('change', applyDeploymentOfflineReplaySpeed);
    $('#deploymentOfflineReplaySource')?.addEventListener('change', () => {
      state.deploymentOfflineReplaySource = $('#deploymentOfflineReplaySource')?.value || 'action';
      renderDeploymentOfflineReplayTrajectory();
    });
    $('#deploymentOfflineReplayGroups')?.addEventListener('click', onDeploymentOfflineReplayGroup);
    $('#refreshDeployment').addEventListener('click', openDeploymentWorkspace);
    $('#showOfflineEvaluation').addEventListener('click', () => {
      showDeploymentPanel('offline');
      $('#deploymentOfflineDataset').focus();
    });
    $$('.deployment-sidebar-head [data-panel]').forEach(button => {
      button.addEventListener('click', () => showDeploymentPanel(button.dataset.panel));
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        state.pendingAutoPlay = false;
        pauseAll();
        if (state.deploymentOfflineReplayPlaying) pauseDeploymentOfflineReplay();
      }
    });
    window.addEventListener('resize', scheduleDeploymentResize);
  }

  function showDeploymentPanel(panel) {
    $$('.deployment-sidebar-head [data-panel]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.panel === panel));
    });
    $$('.deployment-operation-step[data-group]').forEach(section => {
      section.classList.toggle('hidden', section.dataset.group !== panel);
    });
    $('.deployment-config-scroll').scrollTop = 0;
  }

  function scheduleDeploymentResize() {
    if (state.primaryLayer !== 'deploy') return;
    if (state.deploymentOfflineResult || state.deploymentOfflineReplay) cancelDeploymentOfflineChartDraw();
    if (state.deploymentResizeFrame !== null) return;
    state.deploymentResizeFrame = window.requestAnimationFrame(() => {
      state.deploymentResizeFrame = null;
      if (state.primaryLayer !== 'deploy') return;
      if (state.deploymentOfflineResult) {
        drawDeploymentOfflineCharts(state.deploymentOfflineResult);
        return;
      }
      if (state.deploymentOfflineReplay) {
        drawDeploymentOfflineReplayTrajectory();
        return;
      }
      const action = state.deploymentSnapshot?.modelIo?.output?.action || {};
      const chunk = Array.isArray(action.chunk) ? action.chunk.filter(Array.isArray) : [];
      renderDeploymentActionTrajectory(
        action,
        chunk,
        state.deploymentSnapshot?.trajectoryHistory,
        state.deploymentSnapshot?.runtimeTiming,
      );
    });
  }

  function activatePrimaryLayer(layer) {
    const next = layer === 'deploy' ? 'deploy' : 'data';
    if (next !== 'deploy' && state.deploymentOfflineReplayPlaying) pauseDeploymentOfflineReplay();
    state.primaryLayer = next;
    $('#dataWorkspace')?.classList.toggle('hidden', next !== 'data');
    $('#deploymentWorkspace')?.classList.toggle('hidden', next !== 'deploy');
    $$('.layer-tab[data-layer]').forEach((button) => {
      const active = button.dataset.layer === next;
      button.classList.toggle('active', active);
      if (active) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
    document.body.classList.toggle('layer-data', next === 'data');
    document.body.classList.toggle('layer-deploy', next === 'deploy');
    try { localStorage.setItem('embodit-primary-layer', next); } catch {}
    const hash = next === 'deploy' ? '#deploy' : '';
    if (location.hash !== hash) history.replaceState(null, '', `${location.pathname}${location.search}${hash}`);
  }

  function openDataWorkspace() {
    restoreSession.cancel();
    resetHostCheck();
    if (!state.deploymentSessionId) configReads.cancel();
    $('#refreshDeployment').disabled = false;
    stopDeploymentPolling();
    activatePrimaryLayer('data');
    if (!dataStarted) connectData();
    requestAnimationFrame(() => {
      try { drawTrajectory(state.trajectory, Number($('#timeline')?.value) || 0); } catch {}
    });
  }

  const restoreSession = latestRequest();
  const configReads = latestRequest();

  function sessionActive(snapshot) {
    return snapshot && (!['stopped', 'disconnected', 'fault'].includes(snapshot.state)
      || Object.values(snapshot.components || {}).some(component => component?.active));
  }

  function releaseSession() {
    stopDeploymentPolling();
    state.deploymentSessionId = null;
    state.deploymentSnapshot = null;
    state.pollFailures = 0;
    state.deploymentRobotConnected = false;
    resetDeploymentRuntimeViews();
    renderDeploymentPoses([]);
    syncDeploymentButtons(false);
    setDeploymentComponentStatus('#deploymentRobotStatus', 'idle', t('deployConnectionUnchecked'));
    setDeploymentComponentStatus('#deploymentModelStatus', 'idle', t('deployNotStarted'));
  }

  async function openDeploymentWorkspace() {
    pauseAll();
    activatePrimaryLayer('deploy');
    if (state.dataset?.path && !$('#deploymentOfflineDataset').value.trim()) {
      $('#deploymentOfflineDataset').value = state.dataset.path;
    }
    if (state.deploymentSessionId) {
      startDeploymentPolling(true);
      return;
    }
    resetHostCheck();
    const request = restoreSession.start();
    configReads.cancel();
    state.deploymentOptionsReady = false;
    state.deploymentConfigsReady = false;
    syncDeploymentButtons(false);
    setDeploymentState('disconnected');
    const refresh = $('#refreshDeployment');
    refresh.disabled = true;
    try {
      // Restore the authoritative robot/model selection before enabling
      // actions. A config load failure must not hide a running session.
      const listed = await api('/api/deploy/orchestrations?activeOnly=true', { signal: request.signal });
      if (!request.current() || state.deploymentSessionId) return;
      const active = (listed.orchestrations || []).find(sessionActive);
      try {
        await refreshDeploymentOptions(active, request);
      } catch (error) {
        if (request.current()) setDeploymentResult({ error: error.message }, t('deployLoadConfigsFailed'), true);
      }
      if (!request.current() || state.deploymentSessionId || !active) return;
      state.deploymentSessionId = active.orchestrationId;
      // The running task takes precedence over the profile defaults.
      state.deploymentPromptPending = false;
      const currentPrompt = active.modelIo?.input?.prompt;
      if (currentPrompt || ['running', 'dry_run'].includes(active.state)) {
        $('#deploymentTaskPrompt').value = currentPrompt || '';
      }
      renderDeploymentSnapshot(active);
      startDeploymentPolling();
    } catch (error) {
      if (request.current()) setDeploymentResult({ error: error.message }, t('deployFailed'), true);
    } finally {
      if (request.current()) refresh.disabled = false;
    }
  }

  function deploymentConfig(kind) {
    const selector = kind === 'robot' ? '#deploymentRobotConfig' : '#deploymentModelConfig';
    let config;
    try {
      config = JSON.parse($(selector).value);
    } catch (error) {
      throw new Error(t('deployConfigJsonInvalid', { kind: t(kind === 'robot' ? 'deployKindRobot' : 'deployKindModel'), msg: error.message }));
    }
    if (!config || typeof config !== 'object' || Array.isArray(config)) {
      throw new Error(t('deployProfileObject'));
    }
    if (config.kind !== kind || config.version !== 1) {
      throw new Error(t('deployConfigVersionInvalid', { kind: t(kind === 'robot' ? 'deployKindRobot' : 'deployKindModel'), value: kind }));
    }
    return config;
  }

  function writeDeploymentConfig(kind, config) {
    const selector = kind === 'robot' ? '#deploymentRobotConfig' : '#deploymentModelConfig';
    const text = JSON.stringify(config, null, 2);
    $(selector).value = text;
  }

  function syncDeploymentCompositionIdentity() {
    const robot = deploymentConfig('robot');
    const model = deploymentConfig('model');
    $('#deploymentId').value = `${robot.config_id}--${model.config_id}`;
    $('#deploymentName').value = `${robot.name} + ${model.name}`;
  }

  async function composeDeploymentRecipe(signal) {
    const robot = deploymentConfig('robot');
    const taskPrompt = $('#deploymentTaskPrompt')?.value.trim() || '';
    if (taskPrompt && robot.robot?.client) {
      robot.robot.client.config = { ...(robot.robot.client.config || {}), task_prompt: taskPrompt };
    }
    applySchedulerFormToRobot(robot);
    const model = deploymentConfig('model');
    const requestedId = $('#deploymentId').value.trim();
    const generatedId = `${robot.config_id}--${model.config_id}`;
    const result = await api('/api/deploy/compose', {
      method: 'POST', signal,
      body: JSON.stringify({
        robot,
        model,
        // Let the backend bound automatically composed IDs to its 64-character limit.
        deployment_id: requestedId === generatedId ? null : (requestedId || null),
        name: $('#deploymentName').value.trim() || null,
      }),
    });
    if (signal?.aborted) return;
    $('#deploymentId').value = result.recipe.deployment_id;
    $('#deploymentRecipe').value = JSON.stringify(result.recipe, null, 2);
    return result.recipe;
  }

  async function refreshDeploymentComposition(showResult = false, signal) {
    try {
      const recipe = await composeDeploymentRecipe(signal);
      if (showResult) setDeploymentResult(recipe, t('deployRecipeComposed'));
      return recipe;
    } catch (error) {
      if (signal?.aborted) return;
      $('#deploymentRecipe').value = '';
      if (showResult) setDeploymentResult({ error: error.message }, t('deployFailed'), true);
      throw error;
    }
  }

  async function refreshDeploymentOptions(active, request) {
    state.deploymentConfigCache = { robot: new Map(), model: new Map() };
    const [robotResult, modelResult] = await Promise.all([
      api('/api/deploy/configs/robot?source=project', { signal: request.signal }),
      api('/api/deploy/configs/model?source=project', { signal: request.signal }),
    ]);
    if (!request.current() || state.deploymentSessionId) return;
    const metadata = {
      robot: (robotResult.configs || []).filter((item) => item.valid && item.source === 'project'),
      model: (modelResult.configs || []).filter((item) => item.valid && item.source === 'project'),
    };
    for (const kind of ['robot', 'model']) {
      const select = $(kind === 'robot' ? '#deploymentRobotSelect' : '#deploymentModelSelect');
      const previous = active?.[`${kind}ConfigId`] || select.value;
      select.innerHTML = metadata[kind].length
        ? metadata[kind].map((item) =>
          `<option value="${escapeAttr(item.configId)}">${escapeHtml(item.name)} · ${escapeHtml(item.configId)}</option>`
        ).join('')
        : `<option value="">${escapeHtml(t('deployNoLocalConfig', { kind: t(kind === 'robot' ? 'deployKindRobot' : 'deployKindModel') }))}</option>`;
      const matched = metadata[kind].some(item => item.configId === previous);
      if (active?.[`${kind}ConfigId`] && !matched) {
        select.add(new Option(previous, ''));
        select.selectedIndex = select.options.length - 1;
      } else {
        select.value = matched ? previous : (metadata[kind][0]?.configId || '');
      }
    }
    state.deploymentOptionsReady = true;
    if (!$('#deploymentRobotSelect').value || !$('#deploymentModelSelect').value) {
      $('#deploymentRobotConfig').value = '';
      $('#deploymentModelConfig').value = '';
      $('#deploymentRecipe').value = '';
      $('#deploymentId').value = '';
      $('#deploymentName').value = '';
      setDeploymentComponentStatus('#deploymentRobotStatus', 'idle', metadata.robot.length ? t('deployConnectionUnchecked') : t('deployNotConfigured'));
      setDeploymentComponentStatus('#deploymentModelStatus', 'idle', metadata.model.length ? t('deployNotStarted') : t('deployNotConfigured'));
      showDeploymentTargets();
      $('#deploymentPromptHint').textContent = t('deployPromptCustom');
      syncDeploymentButtons(false);
      return;
    }
    await loadSelectedDeploymentConfigs();
  }

  async function selectedDeploymentConfig(kind, signal) {
    const select = $(kind === 'robot' ? '#deploymentRobotSelect' : '#deploymentModelSelect');
    const id = select.value;
    const cache = state.deploymentConfigCache[kind];
    if (cache.has(id)) return cache.get(id);
    const result = await api(`/api/deploy/configs/${kind}/${encodeURIComponent(id)}?source=project`, { signal });
    cache.set(id, result.config);
    return result.config;
  }

  function showDeploymentTargets() {
    const target = (kind) => {
      const select = $(kind === 'robot' ? '#deploymentRobotSelect' : '#deploymentModelSelect');
      const host = state.deploymentConfigCache[kind].get(select.value)?.host;
      if (!host) return '';
      return host.connection === 'local' ? t('deployLocalHost') : `SSH · ${host.address}:${host.port || 22}`;
    };
    $('#deploymentRobotDetail').textContent = state.deploymentConfigsReady ? target('robot') : t('deployLocalConfigHint');
    $('#deploymentModelDetail').textContent = state.deploymentConfigsReady ? target('model') : '';
  }

  async function loadSelectedDeploymentConfigs() {
    resetHostCheck();
    const request = configReads.start();
    const session = state.deploymentSessionId;
    const current = () => request.current() && session === state.deploymentSessionId;
    state.deploymentConfigsReady = false;
    syncDeploymentButtons(Boolean(session), state.deploymentSnapshot);
    if (!$('#deploymentRobotSelect').value || !$('#deploymentModelSelect').value) return;
    if (!session && state.deploymentOfflineReplay) closeDeploymentOfflineReplay();
    if (!session && state.deploymentOfflineResult) closeDeploymentOfflineResult();
    try {
      const [robot, model] = await Promise.all([
        selectedDeploymentConfig('robot', request.signal),
        selectedDeploymentConfig('model', request.signal),
      ]);
      if (!current()) return;
      writeDeploymentConfig('robot', robot);
      writeDeploymentConfig('model', model);
      configureDeploymentPrompts(robot, model);
      configureDeploymentScheduler(robot, model);
      syncDeploymentCompositionIdentity();
      await refreshDeploymentComposition(false, request.signal);
      if (!current()) return;
      setDeploymentResult({ modelConfigId: model.config_id }, t('deployReady'));
      state.deploymentConfigsReady = true;
      // Only an idle workspace should show the profile defaults.
      if (!session) {
        showDeploymentTargets();
        setDeploymentComponentStatus('#deploymentRobotStatus', 'idle', t('deployConnectionUnchecked'));
        setDeploymentComponentStatus('#deploymentModelStatus', 'idle', t('deployNotStarted'));
        state.deploymentRobotConnected = false;
      }
    } catch (error) {
      if (current()) throw error;
    } finally {
      if (current()) syncDeploymentButtons(Boolean(session), state.deploymentSnapshot);
    }
  }

  function configureDeploymentPrompts(robot, model = null) {
    const config = robot?.robot?.client?.config || {};
    const modelPrompt = model?.model?.load_kwargs?.default_prompt;
    const defaultPrompt = typeof modelPrompt === 'string' && modelPrompt.trim() ? modelPrompt.trim() : config.default_prompt;
    const prompts = Array.from(new Set([
      defaultPrompt,
      ...(Array.isArray(config.task_prompts) ? config.task_prompts : []),
      config.default_prompt,
    ].filter((value) => typeof value === 'string' && value.trim()).map((value) => value.trim())));
    const list = $('#deploymentTaskPromptOptions');
    if (list) list.innerHTML = prompts.map((prompt) => `<option value="${escapeAttr(prompt)}"></option>`).join('');
    const input = $('#deploymentTaskPrompt');
    if (input) {
      input.value = defaultPrompt || prompts[0] || '';
      state.deploymentPromptPending = true;
    }
    const hint = $('#deploymentPromptHint');
    if (hint) hint.textContent = prompts.length
      ? t('deployPromptCount', { n: prompts.length })
      : t('deployPromptCustom');
  }

  function configureDeploymentScheduler(robot, model = null) {
    const config = robot?.robot?.client?.config || {};
    const control = config.control || {};
    const robotHorizon = Number(config.action?.horizon) || 1;
    const horizon = Number(model?.model?.action_horizon) || robotHorizon;
    const mode = control.inference_mode || 'synchronous';
    const requestAfter = control.asynchronous?.request_after_steps ?? 'auto';
    const configuredActionSteps = Number(control.action_steps) || robotHorizon;
    const actionSteps = horizon !== robotHorizon && configuredActionSteps === robotHorizon
      ? horizon
      : Math.min(horizon, configuredActionSteps);
    $('#deploymentInferenceMode').value = mode;
    $('#deploymentActionSteps').value = String(actionSteps);
    $('#deploymentActionSteps').max = String(horizon);
    $('#deploymentRequestAfterSteps').value = String(requestAfter);
    state.deploymentSchedulerDirty = false;
    state.deploymentSchedulerApplying = false;
    syncDeploymentSchedulerControls();
    renderDeploymentSchedulerHint(t('deploySchedulerBase', { horizon, rate: Number(control.rate_hz || 10) }));
  }

  function deploymentOfflineDatasetPath() {
    return $('#deploymentOfflineDataset')?.value.trim() || '';
  }

  function deploymentOfflineMetadata() {
    const record = state.deploymentOfflineDatasetMeta;
    return record?.path === deploymentOfflineDatasetPath() ? record.metadata : null;
  }

  function deploymentOfflineEpisode(metadata = deploymentOfflineMetadata()) {
    const index = Number($('#deploymentOfflineEpisode')?.value);
    return (metadata?.episodes || []).find((episode) => Number(episode.episodeIndex) === index) || null;
  }

  function renderDeploymentOfflineEpisodeOptions(metadata) {
    const select = $('#deploymentOfflineEpisode');
    if (!select) return;
    const episodes = metadata?.episodes || [];
    const previous = select.value === '' ? null : Number(select.value);
    select.innerHTML = episodes.length ? episodes.map((episode) => {
      const task = (episode.tasks || [])[0];
      const label = t('deployOfflineEpisodeOption', {
        episode: Number(episode.episodeIndex),
        frames: Number(episode.length || 0),
        task: task ? ` · ${task}` : '',
      });
      return `<option value="${Number(episode.episodeIndex)}">${escapeHtml(label)}</option>`;
    }).join('') : `<option value="">${escapeHtml(t('deployOfflineNoEpisodes'))}</option>`;
    const preferred = episodes.some(episode => episode.episodeIndex === previous)
      ? previous : state.dataset?.path === deploymentOfflineDatasetPath() ? state.currentEpisode : null;
    if (episodes.some((episode) => Number(episode.episodeIndex) === preferred)) {
      select.value = String(preferred);
    }
  }

  function syncDeploymentOfflineControls() {
    const metadata = deploymentOfflineMetadata();
    const episode = deploymentOfflineEpisode(metadata);
    const frame = Number($('#deploymentOfflineFrame')?.value);
    const modelReady = Boolean(state.deploymentSessionId && state.deploymentSnapshot?.components?.model?.active
      && ['model_ready', 'robot_ready'].includes(state.deploymentSnapshot?.state));
    if ($('#loadDeploymentOfflineDataset')) {
      $('#loadDeploymentOfflineDataset').disabled = state.deploymentOfflineLoading || state.deploymentOfflineRunning
        || state.deploymentOfflineReplayLoading;
    }
    if ($('#useCurrentOfflineDataset')) {
      $('#useCurrentOfflineDataset').disabled = state.deploymentOfflineLoading || state.deploymentOfflineRunning
        || state.deploymentOfflineReplayLoading;
    }
    if ($('#deploymentOfflineEpisode')) $('#deploymentOfflineEpisode').disabled = !metadata;
    if ($('#deploymentOfflineFrame')) $('#deploymentOfflineFrame').disabled = !episode;
    const validFrame = Number.isInteger(frame) && frame >= 0 && (!episode?.length || frame < Number(episode.length));
    if ($('#runDeploymentOfflineEvaluation')) {
      $('#runDeploymentOfflineEvaluation').disabled = state.deploymentOfflineLoading || state.deploymentOfflineRunning
        || state.deploymentOfflineReplayLoading || !metadata || !episode || !validFrame || !modelReady;
    }
    if ($('#replayDeploymentOffline')) {
      $('#replayDeploymentOffline').disabled = state.deploymentOfflineLoading || state.deploymentOfflineRunning
        || state.deploymentOfflineReplayLoading || !metadata || !episode || !validFrame;
    }
  }

  function syncDeploymentOfflineFrame() {
    const episode = deploymentOfflineEpisode();
    const input = $('#deploymentOfflineFrame');
    if (!input || !episode) return syncDeploymentOfflineControls();
    const maximum = Math.max(0, Number(episode.length || 1) - 1);
    input.max = episode.length ? String(maximum) : '999999999';
    const current = Number(input.value);
    input.value = String(Number.isInteger(current) && current >= 0 && (!episode.length || current <= maximum) ? current : 0);
    $('#deploymentOfflineHint').textContent = episode.length
      ? t('deployOfflineSelectedRange', {
        episode: episode.episodeIndex,
        frames: episode.length,
        maximum,
      })
      : t('deployOfflineSelectedAny', { episode: episode.episodeIndex });
    syncDeploymentOfflineControls();
  }

  async function useCurrentDeploymentOfflineDataset() {
    if (!state.dataset?.path) {
      $('#deploymentOfflineHint').textContent = t('deployOfflineNoCurrentDataset');
      return;
    }
    $('#deploymentOfflineDataset').value = state.dataset.path;
    await loadDeploymentOfflineDataset();
  }

  async function loadDeploymentOfflineDataset(requestedPath = deploymentOfflineDatasetPath()) {
    const path = String(requestedPath || '').trim();
    if (!path) {
      $('#deploymentOfflineHint').textContent = t('deployOfflinePathRequired');
      return null;
    }
    const generation = ++state.deploymentOfflineLoadGeneration;
    closeDeploymentOfflineReplay();
    if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
    state.deploymentOfflineLoading = true;
    state.deploymentOfflineDatasetMeta = null;
    syncDeploymentOfflineControls();
    $('#deploymentOfflineHint').textContent = t('deployOfflineLoading');
    try {
      const metadata = await api('/api/inspect', { method: 'POST', body: JSON.stringify({ dataset: path }) });
      if (generation !== state.deploymentOfflineLoadGeneration || deploymentOfflineDatasetPath() !== path) return null;
      state.deploymentOfflineDatasetMeta = { path, metadata };
      const episodes = metadata.episodes || [];
      renderDeploymentOfflineEpisodeOptions(metadata);
      $('#deploymentOfflineFrame').value = '0';
      syncDeploymentOfflineFrame();
      $('#deploymentOfflineHint').textContent = t('deployOfflineDatasetLoaded', {
        name: metadata.name,
        format: metadata.formatLabel || metadata.format,
        count: episodes.length,
      });
      return metadata;
    } catch (error) {
      if (generation !== state.deploymentOfflineLoadGeneration || deploymentOfflineDatasetPath() !== path) return null;
      state.deploymentOfflineDatasetMeta = null;
      $('#deploymentOfflineHint').textContent = t('deployOfflineLoadFailed', { msg: error.message });
      return null;
    } finally {
      if (generation === state.deploymentOfflineLoadGeneration) {
        state.deploymentOfflineLoading = false;
        syncDeploymentOfflineControls();
      }
    }
  }

  async function runDeploymentOfflineEvaluation() {
    if (!state.deploymentSessionId || state.deploymentOfflineRunning) return;
    const sessionId = state.deploymentSessionId;
    const path = deploymentOfflineDatasetPath();
    const generation = ++state.deploymentOfflineRunGeneration;
    state.deploymentOfflineRunning = true;
    syncDeploymentOfflineControls();
    let busyShown = false;
    const requestIsCurrent = () => generation === state.deploymentOfflineRunGeneration
      && state.deploymentSessionId === sessionId
      && deploymentOfflineDatasetPath() === path;
    try {
      let metadata = deploymentOfflineMetadata();
      if (!metadata) metadata = await loadDeploymentOfflineDataset(path);
      if (!metadata || !requestIsCurrent()) return;
      const episode = deploymentOfflineEpisode(metadata);
      const frameIndex = Number($('#deploymentOfflineFrame')?.value);
      const validFrame = Number.isInteger(frameIndex) && frameIndex >= 0
        && (!episode?.length || frameIndex < Number(episode.length));
      const modelReady = state.deploymentSnapshot?.components?.model?.active
        && ['model_ready', 'robot_ready'].includes(state.deploymentSnapshot?.state);
      if (!episode || !validFrame || !modelReady) return;
      closeDeploymentOfflineReplay();
      busyShown = true;
      setBusy(true, t('deployOfflineBusyTitle'), t('deployOfflineBusyText'));
      const result = await api(`/api/deploy/orchestrations/${encodeURIComponent(sessionId)}/offline-evaluation`, {
        method: 'POST',
        body: JSON.stringify({
          dataset: path,
          episodeIndex: Number(episode.episodeIndex),
          frameIndex,
          taskPrompt: $('#deploymentTaskPrompt')?.value.trim() || null,
        }),
      });
      if (!requestIsCurrent()) return;
      renderDeploymentOfflineResult(result);
      $('#deploymentOfflineHint').textContent = t('deployOfflineCompared', {
        steps: result.action.comparedHorizon,
        dimensions: result.action.names.length,
      });
      setDeploymentResult({
        dataset: result.dataset,
        episodeIndex: result.episodeIndex,
        frameIndex: result.frameIndex,
        prompt: result.prompt,
        overallMae: result.action.overallMae,
        overallRmse: result.action.overallRmse,
        dimensions: result.action.dimensions,
      }, t('deployOfflineComplete', { mae: formatModelIoValue(result.action.overallMae) }));
    } catch (error) {
      if (!requestIsCurrent()) return;
      $('#deploymentOfflineHint').textContent = t('deployOfflineFailedHint', { msg: error.message });
      setDeploymentResult({ error: error.message }, t('deployOfflineFailed'), true);
    } finally {
      if (generation === state.deploymentOfflineRunGeneration) {
        state.deploymentOfflineRunning = false;
        if (busyShown) setBusy(false);
        syncDeploymentOfflineControls();
      }
    }
  }

  function closeDeploymentOfflineResult() {
    cancelDeploymentOfflineChartDraw();
    state.deploymentOfflineResult = null;
    $('#deploymentOfflineResult')?.classList.add('hidden');
    const resultMeta = $('#deploymentOfflineResultMeta');
    if (resultMeta) resultMeta.textContent = '';
    ['#deploymentOfflineSummary', '#deploymentOfflineCameraGrid', '#deploymentOfflineDimensionGrid'].forEach((selector) => {
      $(selector)?.replaceChildren();
    });
    renderDeploymentModelIo(
      state.deploymentSnapshot?.modelIo,
      state.deploymentSnapshot?.dryRunSafety,
      state.deploymentSnapshot?.trajectoryHistory,
      state.deploymentSnapshot?.runtimeTiming,
    );
  }


  function deploymentControlledDimensionNames(kind) {
    try {
      const config = deploymentConfig('robot')?.robot?.client?.config || {};
      const names = config.telemetry?.[kind]?.names;
      if (!Array.isArray(names) || !names.length) return [];
      const normalized = names.map((name) => String(name).trim());
      return normalized.every(Boolean) && new Set(normalized).size === normalized.length
        ? normalized
        : [];
    } catch {
      return [];
    }
  }

  function deploymentDimensionNameIsSynthetic(name) {
    return /^(action|actions|state|states|joint|command|merge_pose|dimension)[._-]?\d+$/i
      .test(String(name || '').trim());
  }

  function projectDeploymentReplaySeries(matrix, targetNames) {
    if (!matrix || !targetNames.length) return matrix;
    const width = matrix.rows[0]?.length || 0;
    const sourceNames = Array.isArray(matrix.names) ? matrix.names.map(String) : [];
    const lookup = new Map(sourceNames.map((name, index) => [name, index]));
    let indices;
    if (targetNames.every((name) => lookup.has(name))) {
      indices = targetNames.map((name) => lookup.get(name));
    } else if (
      width === targetNames.length
      && (sourceNames.length !== width || sourceNames.every(deploymentDimensionNameIsSynthetic))
    ) {
      indices = Array.from({ length: width }, (_, index) => index);
    } else {
      return null;
    }
    return {
      ...matrix,
      names: targetNames,
      rows: matrix.rows.map((row) => indices.map((index) => row[index])),
      sourceNames,
      sourceIndices: indices,
      sourceWidth: width,
      droppedDimensions: width - indices.length,
    };
  }
  function deploymentOfflineReplayMatrices(metadata, timeseries) {
    const series = timeseries?.series && typeof timeseries.series === 'object' ? timeseries.series : {};
    const keys = Object.keys(series);
    const collect = (preferred, token) => {
      const selected = keys.includes(preferred)
        ? [preferred]
        : keys.filter((key) => key.toLowerCase().includes(token));
      const parts = selected.map((key) => {
        const raw = Array.isArray(series[key]) ? series[key] : [];
        const rows = raw.map((row) => (Array.isArray(row) ? row.map(Number) : [Number(row)]));
        const width = rows[0]?.length || 0;
        if (!rows.length || !width) return null;
        const feature = metadata?.features?.[key] || {};
        const declared = flattenFeatureNames(feature.names);
        const shortKey = key.replace(/^observation\./, '').replace(/^actions?\.?/, '') || token;
        const names = Array.from({ length: width }, (_, index) => (
          declared[index] || (selected.length > 1 ? `${shortKey}.${index + 1}` : `${token}_${index + 1}`)
        ));
        return { key, rows, names };
      }).filter(Boolean);
      if (!parts.length) return null;
      const length = Math.min(...parts.map((part) => part.rows.length));
      return {
        key: parts.map((part) => part.key).join('+'),
        rows: Array.from({ length }, (_, index) => parts.flatMap((part) => part.rows[index])),
        names: parts.flatMap((part) => part.names),
      };
    };
    const action = collect('action', 'action');
    const robotState = collect('observation.state', 'state');
    return {
      action: projectDeploymentReplaySeries(action, deploymentControlledDimensionNames('action')),
      state: projectDeploymentReplaySeries(robotState, deploymentControlledDimensionNames('state')),
    };
  }

  function deploymentOfflineReplayVideoSource(path, episodeIndex, cameraKey, video) {
    if (video?.kind === 'topic' && video.topic) {
      return authedAssetUrl(`/api/mcap/video?dataset=${encodeURIComponent(path)}&episode=${episodeIndex}&topic=${encodeURIComponent(video.topic)}`);
    }
    if (video?.kind === 'frames') {
      return authedAssetUrl(`/api/hdf5/video?dataset=${encodeURIComponent(path)}&episode=${episodeIndex}&camera=${encodeURIComponent(cameraKey)}`);
    }
    return authedAssetUrl(`/api/video?dataset=${encodeURIComponent(path)}&relative=${encodeURIComponent(video?.path || '')}`);
  }

  async function startDeploymentOfflineReplay() {
    if (state.deploymentOfflineReplayLoading) return;
    const path = deploymentOfflineDatasetPath();
    let metadata = deploymentOfflineMetadata();
    if (!metadata) metadata = await loadDeploymentOfflineDataset(path);
    const episode = deploymentOfflineEpisode(metadata);
    if (!metadata || !episode) return;
    const loadGeneration = state.deploymentOfflineLoadGeneration;
    const episodeIndex = Number(episode.episodeIndex);
    state.deploymentOfflineReplayLoading = true;
    syncDeploymentOfflineControls();
    $('#deploymentOfflineHint').textContent = t('deployOfflineReplayLoading');
    try {
      const timeseries = await api(`/api/timeseries?dataset=${encodeURIComponent(path)}&episode=${episodeIndex}&maxPoints=3000`);
      if (loadGeneration !== state.deploymentOfflineLoadGeneration
        || path !== deploymentOfflineDatasetPath()
        || episodeIndex !== Number(deploymentOfflineEpisode()?.episodeIndex)) return;
      if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
      closeDeploymentOfflineReplay();
      const fps = Math.max(0.001, Number(metadata.fps) || 30);
      const series = deploymentOfflineReplayMatrices(metadata, timeseries);
      const seriesLength = Math.max(series.action?.rows?.length || 0, series.state?.rows?.length || 0);
      const totalFrames = Math.max(1, Number(episode.length) || seriesLength || 1);
      state.deploymentOfflineReplay = {
        path,
        metadata,
        episode,
        fps,
        totalFrames,
        duration: Number(episode.duration) > 0 ? Number(episode.duration) : totalFrames / fps,
        frame: Math.min(totalFrames - 1, Math.max(0, Number($('#deploymentOfflineFrame')?.value) || 0)),
        series,
        chartLayer: null,
        clockFrame: 0,
        clockStartedAt: 0,
      };
      state.deploymentOfflineReplaySource = series.action ? 'action' : 'state';
      renderDeploymentOfflineReplay();
      seekDeploymentOfflineReplay(state.deploymentOfflineReplay.frame);
      $('#deploymentOfflineHint').textContent = t('deployOfflineReplayReady', {
        episode: episodeIndex,
        frames: totalFrames,
        fps: formatModelIoValue(fps),
      });
    } catch (error) {
      $('#deploymentOfflineHint').textContent = t('deployOfflineReplayFailed', { msg: error.message });
      setDeploymentResult({ error: error.message }, t('deployOfflineReplayFailedTitle'), true);
    } finally {
      state.deploymentOfflineReplayLoading = false;
      syncDeploymentOfflineControls();
    }
  }

  function renderDeploymentOfflineReplay() {
    const replay = state.deploymentOfflineReplay;
    if (!replay) return;
    $('#deploymentModelIoPlaceholder')?.classList.add('hidden');
    $('#deploymentModelIo')?.classList.add('hidden');
    $('#deploymentOfflineResult')?.classList.add('hidden');
    $('#deploymentOfflineReplay')?.classList.remove('hidden');
    $('#deploymentOfflineReplayMeta').textContent = t('deployOfflineReplayMeta', {
      dataset: replay.metadata.name,
      episode: replay.episode.episodeIndex,
      frames: replay.totalFrames,
      fps: formatModelIoValue(replay.fps),
    });
    const organized = organizeCameras(replay.episode.videos || {});
    const organizedKeys = new Set(organized.map((entry) => entry.key));
    const entries = [
      ...organized,
      ...Object.entries(replay.episode.videos || {})
        .filter(([key]) => !organizedKeys.has(key))
        .map(([key, video]) => ({ key, video, label: key })),
    ];
    const cameraGrid = $('#deploymentOfflineReplayCameraGrid');
    cameraGrid.innerHTML = entries.length ? entries.map(({ key, video, label }) => {
      const source = deploymentOfflineReplayVideoSource(replay.path, replay.episode.episodeIndex, key, video);
      return `<figure class="deployment-camera-card deployment-replay-camera">
        <video muted playsinline preload="metadata" data-replay-camera="${escapeAttr(key)}" data-start="${Number(video.fromTimestamp) || 0}" data-end="${Number(video.toTimestamp) || ''}" src="${escapeAttr(source)}"></video>
        <figcaption><strong>${escapeHtml(label || key)}</strong><small>${escapeHtml(key)}</small></figcaption>
      </figure>`;
    }).join('') : `<div class="deployment-replay-empty">${escapeHtml(t('deployOfflineReplayNoCamera'))}</div>`;
    deploymentOfflineReplayVideos().forEach((video) => {
      video.playbackRate = deploymentOfflineReplaySpeed();
      video.addEventListener('loadedmetadata', () => seekDeploymentOfflineReplay(replay.frame, true));
      video.addEventListener('waiting', () => {
        if (state.deploymentOfflineReplayPlaying) pauseDeploymentOfflineReplay();
      });
    });
    const timeline = $('#deploymentOfflineReplayTimeline');
    timeline.min = '0';
    timeline.max = String(Math.max(0, replay.totalFrames - 1));
    timeline.step = '1';
    timeline.value = String(replay.frame);
    const source = $('#deploymentOfflineReplaySource');
    source.innerHTML = [
      replay.series.action ? `<option value="action">${escapeHtml(t('deployOfflineReplayAction'))}</option>` : '',
      replay.series.state ? `<option value="state">${escapeHtml(t('deployOfflineReplayState'))}</option>` : '',
    ].join('');
    source.value = state.deploymentOfflineReplaySource;
    source.disabled = !replay.series.action || !replay.series.state;
    renderDeploymentOfflineReplayTrajectory();
    updateDeploymentOfflineReplayReadout();
    syncDeploymentHardwareReplayControls();
  }

  function syncDeploymentHardwareReplayControls() {
    const replay = state.deploymentOfflineReplay;
    const hardware = state.deploymentSnapshot?.hardwareReplay || {};
    const running = state.deploymentSnapshot?.mode === 'replay'
      && ['starting', 'replaying', 'stopping'].includes(state.deploymentSnapshot?.state);
    const robotReady = ['robot_ready', 'dry_run'].includes(state.deploymentSnapshot?.state)
      && Boolean(state.deploymentSnapshot?.components?.client?.active);
    const start = $('#deploymentOfflineReplayRobot');
    const stop = $('#deploymentOfflineReplayRobotStop');
    const close = $('#closeDeploymentOfflineReplay');
    if (start) {
      start.disabled = state.pollFailures > 0 || !replay?.series?.action || !robotReady || running;
      start.classList.toggle('hidden', running);
    }
    if (stop) {
      stop.disabled = !running || state.deploymentSnapshot?.state === 'stopping';
      stop.classList.toggle('hidden', !running);
    }
    if (close) close.disabled = running;
    const status = $('#deploymentOfflineReplayRobotStatus');
    if (!status) return;
    if (running) {
      const commandsSent = Number(hardware.commandsSent || 0);
      const delivery = commandsSent
        ? ` · ${t('deployOfflineReplayDelivery', {
          sent: commandsSent,
          total: Number(hardware.totalFrames || 0),
        })}`
        : '';
      const applied = Number(hardware.framesApplied || 0);
      const total = Number(hardware.totalFrames || 0);
      status.textContent = t('deployOfflineReplayRobotRunning', {
        applied,
        total,
        fps: formatModelIoValue(hardware.fps),
      }) + delivery;
    } else if (hardware.status === 'fault') {
      status.textContent = t('deployOfflineReplayRobotFailed', {
        msg: hardware.error || t('deployFailed'),
      });
    } else if (hardware.status === 'finished' || hardware.status === 'stopped') {
      status.textContent = t(hardware.status === 'finished'
        ? 'deployOfflineReplayRobotFinished'
        : 'deployOfflineReplayRobotStopped');
      if (Number.isFinite(Number(hardware.effectiveCommandHz))
        && Number(hardware.effectiveCommandHz) > 0) {
        status.textContent += ` · ${t('deployOfflineReplayEffectiveRate', {
          hz: formatModelIoValue(hardware.effectiveCommandHz),
        })}`;
      }
    } else {
      status.textContent = t(robotReady
        ? 'deployOfflineReplayRobotReady'
        : 'deployOfflineReplayRobotIdle');
    }
  }

  async function startDeploymentHardwareReplay() {
    const replay = state.deploymentOfflineReplay;
    if (state.pollFailures || !replay || !state.deploymentSessionId || !replay.series.action) return;
    pauseDeploymentOfflineReplay();
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/hardware-replay`, {
        method: 'POST',
        body: JSON.stringify({
          dataset: replay.path,
          episodeIndex: Number(replay.episode.episodeIndex),
          startFrame: 0,
          moveToStartDurationS: 3,
        }),
      });
      renderDeploymentSnapshot(snapshot);
      startDeploymentPolling();
      syncDeploymentHardwareReplayControls();
      setDeploymentResult(snapshot, t('deployOfflineReplayRobotStarting'));
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployOfflineReplayRobotFailed', { msg: error.message }), true);
    }
  }

  async function stopDeploymentHardwareReplay() {
    if (!state.deploymentSessionId || state.deploymentSnapshot?.mode !== 'replay') return;
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/hardware-replay/stop`, {
        method: 'POST',
      });
      renderDeploymentSnapshot(snapshot);
      startDeploymentPolling();
      syncDeploymentHardwareReplayControls();
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployOfflineReplayRobotFailed', { msg: error.message }), true);
    }
  }


  function deploymentOfflineReplayVideos() {
    return $$('#deploymentOfflineReplayCameraGrid video[data-replay-camera]');
  }

  function deploymentOfflineReplaySpeed() {
    const value = Number($('#deploymentOfflineReplaySpeed')?.value);
    return [0.25, 0.5, 1, 1.5, 2].includes(value) ? value : 1;
  }

  function applyDeploymentOfflineReplaySpeed() {
    const speed = deploymentOfflineReplaySpeed();
    deploymentOfflineReplayVideos().forEach((video) => { video.playbackRate = speed; });
    if (state.deploymentOfflineReplayPlaying && state.deploymentOfflineReplay) {
      state.deploymentOfflineReplay.clockFrame = state.deploymentOfflineReplay.frame;
      state.deploymentOfflineReplay.clockStartedAt = performance.now();
    }
  }

  function deploymentOfflineReplayTarget(video, frame) {
    const replay = state.deploymentOfflineReplay;
    const start = Number(video.dataset.start) || 0;
    const end = Number(video.dataset.end);
    const mediaEnd = Number.isFinite(video.duration) ? video.duration : Infinity;
    const declaredEnd = Number.isFinite(end) && end > start ? end : Infinity;
    return Math.max(start, Math.min(start + frame / replay.fps, declaredEnd, mediaEnd));
  }

  function seekDeploymentOfflineReplay(frame, fast = false) {
    const replay = state.deploymentOfflineReplay;
    if (!replay) return;
    replay.frame = Math.max(0, Math.min(replay.totalFrames - 1, Math.round(Number(frame) || 0)));
    deploymentOfflineReplayVideos().forEach((video) => {
      const apply = () => {
        const target = deploymentOfflineReplayTarget(video, replay.frame);
        if (Math.abs(video.currentTime - target) <= 0.002) return;
        if (fast && typeof video.fastSeek === 'function') video.fastSeek(target);
        else video.currentTime = target;
      };
      if (video.readyState === 0) video.addEventListener('loadedmetadata', apply, { once: true });
      else apply();
    });
    replay.clockFrame = replay.frame;
    replay.clockStartedAt = performance.now();
    updateDeploymentOfflineReplayReadout();
    drawDeploymentOfflineReplayChart();
  }

  function beginDeploymentOfflineReplaySeek() {
    state.deploymentOfflineReplayResumeAfterSeek = state.deploymentOfflineReplayPlaying;
    if (state.deploymentOfflineReplayPlaying) pauseDeploymentOfflineReplay();
  }

  function onDeploymentOfflineReplaySeek(event) {
    seekDeploymentOfflineReplay(Number(event.target.value), true);
  }

  function endDeploymentOfflineReplaySeek() {
    if (!state.deploymentOfflineReplayResumeAfterSeek) return;
    state.deploymentOfflineReplayResumeAfterSeek = false;
    playDeploymentOfflineReplay();
  }

  async function playDeploymentOfflineReplay() {
    const replay = state.deploymentOfflineReplay;
    if (!replay || state.deploymentOfflineReplayPlaying) return;
    if (replay.frame >= replay.totalFrames - 1) seekDeploymentOfflineReplay(0);
    state.deploymentOfflineReplayPlaying = true;
    replay.clockFrame = replay.frame;
    $('#deploymentOfflineReplayPlay').textContent = t('deployOfflineReplayPause');
    const speed = deploymentOfflineReplaySpeed();
    const results = await Promise.allSettled(deploymentOfflineReplayVideos().map((video) => {
      video.playbackRate = speed;
      return video.play();
    }));
    if (!state.deploymentOfflineReplayPlaying) return;
    if (results.length && results.every((result) => result.status === 'rejected')) {
      pauseDeploymentOfflineReplay();
      $('#deploymentOfflineHint').textContent = t('deployOfflineReplayPlayFailed');
      return;
    }
    // Do not count browser/media startup latency as replay time.
    replay.clockStartedAt = performance.now();
    syncDeploymentOfflineReplay();
  }

  function pauseDeploymentOfflineReplay() {
    state.deploymentOfflineReplayPlaying = false;
    if (state.deploymentOfflineReplayAnimation !== null) {
      window.cancelAnimationFrame(state.deploymentOfflineReplayAnimation);
      state.deploymentOfflineReplayAnimation = null;
    }
    deploymentOfflineReplayVideos().forEach((video) => video.pause());
    const button = $('#deploymentOfflineReplayPlay');
    if (button) button.textContent = t('deployOfflineReplayPlay');
  }

  function toggleDeploymentOfflineReplay() {
    if (state.deploymentOfflineReplayPlaying) pauseDeploymentOfflineReplay();
    else playDeploymentOfflineReplay();
  }

  function syncDeploymentOfflineReplay() {
    if (!state.deploymentOfflineReplayPlaying || !state.deploymentOfflineReplay) return;
    const replay = state.deploymentOfflineReplay;
    const videos = deploymentOfflineReplayVideos();
    // The episode clock is authoritative. A camera may still be completing a
    // seek when playback resumes; using that camera as the clock would make
    // the whole replay jump to its stale media timestamp.
    const frame = Math.round(replay.clockFrame + (performance.now() - replay.clockStartedAt) / 1000
      * replay.fps * deploymentOfflineReplaySpeed());
    const nextFrame = Math.max(0, Math.min(replay.totalFrames - 1, frame));
    const frameChanged = nextFrame !== replay.frame;
    const speed = deploymentOfflineReplaySpeed();
    videos.forEach((video) => {
      if (video.readyState < 2 || video.seeking) return;
      const target = deploymentOfflineReplayTarget(video, nextFrame);
      if (Math.abs(target - video.currentTime) > 0.12) video.currentTime = target;
      video.playbackRate = speed;
    });
    if (frameChanged) {
      replay.frame = nextFrame;
      updateDeploymentOfflineReplayReadout();
      drawDeploymentOfflineReplayChart();
    }
    if (replay.frame >= replay.totalFrames - 1) {
      pauseDeploymentOfflineReplay();
      seekDeploymentOfflineReplay(replay.totalFrames - 1);
      return;
    }
    state.deploymentOfflineReplayAnimation = window.requestAnimationFrame(syncDeploymentOfflineReplay);
  }

  function closeDeploymentOfflineReplay() {
    if (state.deploymentSnapshot?.mode === 'replay') return;
    pauseDeploymentOfflineReplay();
    deploymentOfflineReplayVideos().forEach((video) => {
      video.removeAttribute('src');
      video.load();
    });
    state.deploymentOfflineReplay = null;
    state.deploymentOfflineReplayResumeAfterSeek = false;
    $('#deploymentOfflineReplay')?.classList.add('hidden');
    ['#deploymentOfflineReplayCameraGrid', '#deploymentOfflineReplayGroups', '#deploymentOfflineReplayLegend'].forEach((selector) => {
      $(selector)?.replaceChildren();
    });
    renderDeploymentModelIo(
      state.deploymentSnapshot?.modelIo,
      state.deploymentSnapshot?.dryRunSafety,
      state.deploymentSnapshot?.trajectoryHistory,
      state.deploymentSnapshot?.runtimeTiming,
    );
  }

  function updateDeploymentOfflineReplayReadout() {
    const replay = state.deploymentOfflineReplay;
    if (!replay) return;
    const frame = replay.frame;
    const seconds = frame / replay.fps;
    const timeline = $('#deploymentOfflineReplayTimeline');
    if (timeline) timeline.value = String(frame);
    const label = $('#deploymentOfflineReplayTime');
    if (label) label.textContent = t('deployOfflineReplayTime', {
      frame,
      total: Math.max(0, replay.totalFrames - 1),
      time: seconds.toFixed(2),
      duration: replay.duration.toFixed(2),
    });
  }

  function renderDeploymentOfflineReplayTrajectory() {
    const replay = state.deploymentOfflineReplay;
    if (!replay) return;
    const source = replay.series[state.deploymentOfflineReplaySource]
      || replay.series.action || replay.series.state;
    if (!source?.rows?.length) {
      $('#deploymentOfflineReplayGroups').innerHTML = '';
      $('#deploymentOfflineReplayLegend').innerHTML = `<span>${escapeHtml(t('deployOfflineReplayNoTrajectory'))}</span>`;
      drawDeploymentOfflineReplayChart();
      return;
    }
    const width = source.rows[0]?.length || 0;
    const { names, groups } = deploymentOfflineReplayGroups(source, width);
    if (!groups.some((group) => group.id === state.deploymentOfflineReplayGroup)) {
      state.deploymentOfflineReplayGroup = groups[0]?.id || 'all';
    }
    const selected = groups.find((group) => group.id === state.deploymentOfflineReplayGroup) || groups[0];
    $('#deploymentOfflineReplayGroups').innerHTML = groups.map((group) =>
      `<button type="button" data-offline-replay-group="${escapeAttr(group.id)}" class="${group.id === selected?.id ? 'active' : ''}">${escapeHtml(group.label)}</button>`
    ).join('');
    $('#deploymentOfflineReplayLegend').innerHTML = (selected?.indexes || []).map((index, colorIndex) =>
      `<span><i style="background:${deploymentTrajectoryColors[colorIndex % deploymentTrajectoryColors.length]}"></i>${escapeHtml(names[index])}</span>`
    ).join('');
    replay.chartLayer = null;
    drawDeploymentOfflineReplayChart();
  }

  function onDeploymentOfflineReplayGroup(event) {
    const button = event.target.closest('[data-offline-replay-group]');
    if (!button || !state.deploymentOfflineReplay) return;
    state.deploymentOfflineReplayGroup = button.dataset.offlineReplayGroup;
    renderDeploymentOfflineReplayTrajectory();
  }

  function deploymentOfflineReplayGroups(source, width) {
    const base = deploymentTrajectoryGroups({ names: source?.names || [] }, width);
    const semantic = base.groups.filter((group) => group.id !== 'all');
    if (width <= 8 || semantic.length) return base;
    const groups = [];
    for (let start = 0; start < width; start += 8) {
      const end = Math.min(width, start + 8);
      groups.push({
        id: `dims-${start}-${end}`,
        label: t('deployOfflineReplayDims', { start: start + 1, end }),
        indexes: Array.from({ length: end - start }, (_, index) => start + index),
      });
    }
    groups.push({ id: 'all', label: t('deployOfflineReplayAllDims'), indexes: Array.from({ length: width }, (_, index) => index) });
    return { names: base.names, groups };
  }

  function drawDeploymentOfflineReplayChart() {
    const replay = state.deploymentOfflineReplay;
    const canvas = $('#deploymentOfflineReplayChart');
    if (!replay || !canvas) return;
    const source = replay.series[state.deploymentOfflineReplaySource]
      || replay.series.action || replay.series.state;
    const rows = source?.rows || [];
    const width = rows[0]?.length || 0;
    const { names, groups } = deploymentOfflineReplayGroups(source, width);
    const selected = groups.find((group) => group.id === state.deploymentOfflineReplayGroup) || groups[0];
    const indexes = selected?.indexes || [];
    const rect = canvas.getBoundingClientRect();
    const cssWidth = Math.max(320, Math.floor(rect.width || 800));
    const cssHeight = Math.max(190, Math.floor(rect.height || 230));
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.floor(cssWidth * ratio) || canvas.height !== Math.floor(cssHeight * ratio)) {
      canvas.width = Math.floor(cssWidth * ratio);
      canvas.height = Math.floor(cssHeight * ratio);
    }
    const context = canvas.getContext('2d');
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, cssWidth, cssHeight);
    if (!rows.length || !indexes.length) {
      context.fillStyle = '#f8fafc'; context.fillRect(0, 0, cssWidth, cssHeight);
      context.fillStyle = '#94a3b8'; context.font = '12px sans-serif';
      context.fillText(t('deployOfflineReplayNoTrajectory'), 14, cssHeight / 2);
      return;
    }
    const sampled = downsampleSeries(rows, 700);
    const cacheKey = [state.deploymentOfflineReplaySource, state.deploymentOfflineReplayGroup,
      cssWidth, cssHeight, sampled.length, indexes.join(',')].join('|');
    if (replay.chartLayer?.key !== cacheKey) {
      const layer = document.createElement('canvas');
      layer.width = cssWidth;
      layer.height = cssHeight;
      const ctx = layer.getContext('2d');
      ctx.fillStyle = '#f8fafc'; ctx.fillRect(0, 0, cssWidth, cssHeight);
      const margin = { left: 48, right: 16, top: 14, bottom: 28 };
      const plotWidth = cssWidth - margin.left - margin.right;
      const plotHeight = cssHeight - margin.top - margin.bottom;
      const values = indexes.flatMap((index) => sampled.map((row) => Number(row[index])).filter(Number.isFinite));
      let minimum = Math.min(...values);
      let maximum = Math.max(...values);
      if (minimum === maximum) {
        const delta = Math.max(0.01, Math.abs(minimum) * 0.1);
        minimum -= delta; maximum += delta;
      } else {
        const padding = (maximum - minimum) * 0.1;
        minimum -= padding; maximum += padding;
      }
      const x = (index) => margin.left + (sampled.length <= 1 ? 0 : index / (sampled.length - 1)) * plotWidth;
      const y = (value) => margin.top + (maximum - value) / (maximum - minimum) * plotHeight;
      ctx.font = '9px ui-monospace, SFMono-Regular, Menlo, monospace';
      for (let tick = 0; tick <= 4; tick += 1) {
        const yy = margin.top + tick / 4 * plotHeight;
        ctx.strokeStyle = '#e2e8f0'; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(margin.left, yy); ctx.lineTo(cssWidth - margin.right, yy); ctx.stroke();
        ctx.fillStyle = '#64748b'; ctx.textAlign = 'right';
        ctx.fillText(formatModelIoValue(maximum - tick / 4 * (maximum - minimum)), margin.left - 6, yy + 3);
      }
      indexes.forEach((dimension, colorIndex) => {
        ctx.strokeStyle = deploymentTrajectoryColors[colorIndex % deploymentTrajectoryColors.length];
        ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.beginPath();
        const points = sampled
          .map((row, index) => ({
            x: x(index),
            y: y(Number(row[dimension])),
          }))
          .filter((point) => Number.isFinite(point.y));
        traceSmoothDeploymentPath(ctx, points);
        ctx.stroke();
      });
      ctx.fillStyle = '#64748b'; ctx.textAlign = 'left'; ctx.fillText('0.0s', margin.left, cssHeight - 8);
      ctx.textAlign = 'right'; ctx.fillText(`${replay.duration.toFixed(1)}s`, cssWidth - margin.right, cssHeight - 8);
      replay.chartLayer = { key: cacheKey, canvas: layer, margin, plotWidth, plotHeight, minimum, maximum, indexes, names };
    }
    const layer = replay.chartLayer;
    context.drawImage(layer.canvas, 0, 0);
    const fraction = replay.totalFrames <= 1 ? 0 : replay.frame / (replay.totalFrames - 1);
    const playX = layer.margin.left + fraction * layer.plotWidth;
    context.strokeStyle = '#0f172a'; context.lineWidth = 1; context.setLineDash([4, 3]);
    context.beginPath(); context.moveTo(playX, layer.margin.top); context.lineTo(playX, cssHeight - layer.margin.bottom); context.stroke();
    context.setLineDash([]);
    const sampleIndex = rows.length <= 1 ? 0 : Math.round(fraction * (rows.length - 1));
    const readout = [];
    layer.indexes.forEach((dimension, colorIndex) => {
      const value = Number(rows[sampleIndex]?.[dimension]);
      if (!Number.isFinite(value)) return;
      const y = layer.margin.top + (layer.maximum - value) / (layer.maximum - layer.minimum) * layer.plotHeight;
      const color = deploymentTrajectoryColors[colorIndex % deploymentTrajectoryColors.length];
      context.fillStyle = '#fff'; context.strokeStyle = color; context.lineWidth = 2;
      context.beginPath(); context.arc(playX, y, 3.2, 0, Math.PI * 2); context.fill(); context.stroke();
      readout.push(`<span style="color:${color}"><b>${escapeHtml(layer.names[dimension])}</b>=${escapeHtml(formatModelIoValue(value))}</span>`);
    });
    $('#deploymentOfflineReplayReadout').innerHTML = readout.join(' · ');
  }

  function syncDeploymentSchedulerControls() {
    const asynchronous = $('#deploymentInferenceMode')?.value === 'asynchronous';
    $('#deploymentPrefetchField')?.classList.toggle('hidden', !asynchronous);
    if ($('#deploymentRequestAfterSteps')) $('#deploymentRequestAfterSteps').disabled = !asynchronous;
  }

  function deploymentSchedulerForm() {
    const horizon = Number($('#deploymentActionSteps')?.max) || 1;
    const actionSteps = Number($('#deploymentActionSteps')?.value);
    const mode = $('#deploymentInferenceMode')?.value || 'synchronous';
    const raw = ($('#deploymentRequestAfterSteps')?.value || 'auto').trim().toLowerCase();
    const requestAfterSteps = raw === 'auto' ? 'auto' : Number(raw);
    let error = '';
    if (!Number.isInteger(actionSteps) || actionSteps < 1 || actionSteps > horizon) {
      error = t('deployActionStepsRange', { horizon });
    } else if (mode === 'asynchronous' && requestAfterSteps !== 'auto'
      && (!Number.isInteger(requestAfterSteps) || requestAfterSteps < 1 || requestAfterSteps >= actionSteps)) {
      error = t('deployPrefetchInvalid');
    }
    return { mode, horizon, actionSteps, requestAfterSteps, error };
  }

  function renderDeploymentSchedulerHint(prefix = '') {
    const form = deploymentSchedulerForm();
    const mode = t(form.mode === 'asynchronous' ? 'deployModeAsync' : 'deployModeSync');
    const prefetch = form.mode === 'asynchronous'
      ? ` · ${form.requestAfterSteps === 'auto' ? t('deployPrefetchAuto') : t('deployPrefetchAt', { step: form.requestAfterSteps })}`
      : '';
    const status = state.deploymentSchedulerDirty ? ` · ${t('deployPendingApply')}` : '';
    $('#deploymentSchedulerHint').textContent = form.error
      || `${prefix ? `${prefix} · ` : ''}${mode} · ${t('deployUseSteps', { used: form.actionSteps, total: form.horizon })}${prefetch}${status}`;
  }

  function onDeploymentSchedulerInput() {
    state.deploymentSchedulerDirty = true;
    syncDeploymentSchedulerControls();
    renderDeploymentSchedulerHint();
    syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
  }

  function applySchedulerFormToRobot(robot) {
    const client = robot?.robot?.client;
    if (!client) return;
    const config = client.config = { ...(client.config || {}) };
    const horizon = Number($('#deploymentActionSteps')?.max) || Number(config.action?.horizon) || 1;
    const actionSteps = Math.max(1, Math.min(horizon, Number($('#deploymentActionSteps')?.value) || horizon));
    const mode = $('#deploymentInferenceMode')?.value || 'synchronous';
    const raw = ($('#deploymentRequestAfterSteps')?.value || 'auto').trim().toLowerCase();
    const requestAfterSteps = raw === 'auto' ? 'auto' : Number(raw);
    config.action = { ...(config.action || {}), horizon };
    config.control = {
      ...(config.control || {}),
      inference_mode: mode,
      action_steps: actionSteps,
      asynchronous: {
        ...(config.control?.asynchronous || {}),
        request_after_steps: requestAfterSteps,
        latency_margin_ms: Number(config.control?.asynchronous?.latency_margin_ms ?? 30),
      },
    };
  }

  function onDeploymentPromptInput() {
    state.deploymentPromptPending = true;
    syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
  }

  function setDeploymentResult(payload, hint = '', error = false) {
    const alert = $('#deploymentError');
    alert.classList.toggle('hidden', !error);
    alert.textContent = error ? [hint, payload?.error || payload?.lastError].filter(Boolean).join(' · ') : '';
    const hintElement = $('#deploymentResultHint');
    if (hintElement) {
      hintElement.textContent = hint || (error ? t('deployFailed') : t('deployReady'));
      hintElement.classList.toggle('error', error);
    }
  }

  function setDeploymentState(value) {
    const element = $('#deploymentState');
    if (!element) return;
    element.textContent = value === 'disconnected' || !value ? t('deployDisconnected') : value;
    element.className = `deployment-state ${value || 'disconnected'}`;
  }

  function setDeploymentComponentStatus(selector, status, text) {
    const element = $(selector);
    if (!element) return;
    element.className = `deployment-component-status ${status}`;
    element.innerHTML = `<i></i>${escapeHtml(text)}`;
  }

  function resetDeploymentRuntimeViews() {
    state.deploymentModelIoRenderKey = null;
    state.deploymentPreviewRenderKey = null;
    state.deploymentLiveStateHistory = [];
    state.deploymentLiveStateNames = [];
    state.deploymentLiveStateUnits = [];
    state.deploymentLiveStateCapturedNs = null;
    state.deploymentLiveStateSessionId = null;
    renderDeploymentLivePreview(null, null);
    renderDeploymentModelIo(null);
    if ($('#deploymentRobotDetail')) $('#deploymentRobotDetail').textContent = t('deployObservationLinkMissing');
    if ($('#deploymentModelDetail')) $('#deploymentModelDetail').textContent = t('deployModelServiceStopped');
  }

  function selectedModelIsProbe() {
    const selected = state.deploymentConfigCache.model.get($('#deploymentModelSelect')?.value);
    return selected?.model?.entrypoint === '__main__:ConnectivityProbe';
  }

  function syncDeploymentButtons(active, snapshot = null) {
    const hasRobotConfig = Boolean($('#deploymentRobotSelect')?.value);
    const hasModelConfig = Boolean($('#deploymentModelSelect')?.value);
    const configsReady = state.deploymentConfigsReady;
    const probe = selectedModelIsProbe();
    if (active && hostReport) resetHostCheck();
    $('#deploymentDoctor').disabled = Boolean(active || !configsReady || hostReport?.pending);
    const selectedModelId = $('#deploymentModelSelect')?.value || null;
    const activeModelId = snapshot?.modelConfigId || null;
    const modelChanged = Boolean(state.deploymentSessionId && selectedModelId
      && (!activeModelId || selectedModelId !== activeModelId));
    const modelReady = ['model_ready', 'robot_ready'].includes(snapshot?.state)
      && snapshot?.components?.model?.active && !modelChanged;
    const paused = snapshot?.state === 'dry_run' && snapshot?.components?.model?.active;
    const running = snapshot?.state === 'running';
    const changing = ['starting', 'replaying', 'stopping'].includes(snapshot?.state);
    const robotLinked = Boolean(snapshot?.components?.tunnel?.active || snapshot?.components?.ros?.active || snapshot?.components?.client?.active);
    const modelActive = Boolean(snapshot?.components?.model?.active);
    const stale = state.pollFailures > 0;
    $('#prepareDeploymentModel').disabled = stale || changing || (modelActive && !modelChanged)
      || (probe && (active || hostReport?.pending))
      || !configsReady || !hasRobotConfig || !hasModelConfig;
    if ($('#prepareDeploymentModel')) {
      const modelHealthPassed = latestDeploymentStep(snapshot, 'model_health')?.status === 'passed';
      const progressKey = modelHealthPassed || modelReady || paused || running
        ? 'deployModelReadyShort'
        : ({
        precheck: 'deployCheckingEnvironment',
        model: 'deployStartingService',
        model_health: 'deployWaitingModelHealth',
      }[snapshot?.currentStep] || null);
      $('#prepareDeploymentModel').textContent = probe
        ? t('deployProbe')
        : t(modelChanged ? 'deploySwitchModel' : (progressKey || 'deployStartModel'));
    }
    $('#checkDeploymentRobot').disabled = stale || !configsReady || !hasRobotConfig || changing || robotLinked
      || Boolean(state.deploymentSessionId && snapshot?.state !== 'model_ready');
    $('#disconnectDeploymentRobot').disabled = changing || !robotLinked;
    $('#closeDeploymentModel').disabled = changing || !modelActive;
    $('#stopDeployment').disabled = !active;
    $('#stopDeployment').hidden = !active;
    $('#startLiveDeployment').disabled = probe || stale || (!modelReady && !paused) || changing || state.startingLive;
    $('#startLiveDeployment').classList.toggle('live-action', Boolean(paused));
    $('#startLiveDeployment').textContent = t(paused ? 'deployLiveLabel' : 'deployStartDryRun');
    $('#stopLiveDeployment').disabled = !active || !running;
    $('#deploymentRobotSelect').disabled = active || !state.deploymentOptionsReady || !hasRobotConfig;
    const canChooseModel = !active || ['model_ready', 'robot_ready', 'stopped', 'fault'].includes(snapshot?.state);
    $('#deploymentModelSelect').disabled = stale || changing || !canChooseModel || !state.deploymentOptionsReady || !hasModelConfig;
    $('#deploymentTaskPrompt').disabled = changing;
    $('#applyDeploymentPrompt').disabled = stale || !active || changing || !$('#deploymentTaskPrompt')?.value.trim();
    const scheduler = deploymentSchedulerForm();
    const schedulerContextReady = !state.deploymentSessionId || (active && modelActive);
    $('#applyDeploymentScheduler').disabled = stale || changing || state.deploymentSchedulerApplying
      || !schedulerContextReady || !state.deploymentSchedulerDirty || Boolean(scheduler.error);
    $('#applyDeploymentScheduler').textContent = t(state.deploymentSchedulerApplying ? 'deployApplying' : 'deployApply');
    syncDeploymentOfflineControls();
    syncDeploymentPoseButtons();
    syncDeploymentHardwareReplayControls();
  }

  const hostCheckLabels = {
    'probe.result': 'deployProbeResult',
    'recipe.schema': 'deployDoctorRecipe',
    'host.robot.connectivity': 'deployDoctorRobot',
    'host.model.connectivity': 'deployDoctorModel',
    'host.robot.systemd': 'deployDoctorRobotSystemd',
    'host.model.systemd': 'deployDoctorModelSystemd',
    'host.model.ssh': 'deployDoctorModelSsh',
    'tunnel.workbench': 'deployDoctorWorkbench',
    'tunnel.reachability': 'deployDoctorRoute',
    'model.environment': 'deployDoctorEnvironment',
  };
  const hostCheck = latestRequest();
  let hostReport = null;

  function resetHostCheck() {
    hostCheck.cancel();
    hostReport = null;
    renderHostCheck();
  }

  function renderHostCheck() {
    const result = $('#deploymentDoctorResult');
    const hint = $('#deploymentDoctorHint');
    hint.dataset.i18n = hostReport?.pending ? 'deployDoctorWait' : 'deployDoctorHint';
    hint.textContent = t(hint.dataset.i18n);
    $('#deploymentDoctor').disabled = Boolean(hostReport?.pending || state.deploymentSessionId || !state.deploymentConfigsReady);
    result.hidden = !hostReport?.checks;
    if (result.hidden) return;
    const { ok, checks } = hostReport;
    const warning = checks.some(check => check.status === 'warning');
    const summary = result.querySelector('summary');
    summary.dataset.status = !ok ? 'fail' : warning ? 'warning' : 'pass';
    summary.textContent = hostReport.probe
      ? t(ok ? 'deployProbePassed' : 'deployProbeFailed')
      : t(!ok ? 'deployDoctorFailed' : warning ? 'deployDoctorWarning' : 'deployDoctorPassed');
    const priority = { fail: 0, warning: 1, pass: 2 };
    const ordered = [...checks].sort((a, b) => priority[a.status] - priority[b.status]);
    result.querySelector('ul').replaceChildren(...ordered.map(check => {
      const row = document.createElement('li');
      row.dataset.status = check.status;
      const label = hostCheckLabels[check.code];
      const message = label ? t(label, check.details) : check.message;
      const mark = { pass: '✓', warning: '!', fail: '✗' }[check.status];
      row.textContent = [mark, message, check.details?.error].filter(Boolean).join(' ');
      return row;
    }));
  }

  async function checkDeploymentHosts({ probe = false } = {}) {
    if (hostReport?.pending || !state.deploymentConfigsReady || state.deploymentSessionId) return;
    const request = hostCheck.start();
    hostReport = { pending: true };
    syncDeploymentButtons(false);
    renderHostCheck();
    if (probe) setBusy(true, t('deployProbe'), t('deployProbeHint'));
    try {
      const recipe = JSON.parse($('#deploymentRecipe').value);
      const report = await api(probe ? '/api/deploy/probe' : '/api/deploy/doctor', {
        method: 'POST', signal: request.signal, body: JSON.stringify({ recipe }),
      });
      if (!request.current()) return;
      hostReport = probe
        ? { ok: true, checks: [{ status: 'pass', code: 'probe.result', details: report }] }
        : report;
    } catch (error) {
      if (!request.current()) return;
      hostReport = { ok: false, checks: [{ status: 'fail', message: error.message }] };
    } finally {
      if (probe) setBusy(false);
      syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
    }
    if (!hostReport?.checks) return;
    hostReport.probe = probe;
    $('#deploymentDoctorResult').open = probe || hostReport.checks.some(check => check.status !== 'pass');
    renderHostCheck();
  }

  async function checkDeploymentRobotConnection({ silent = false } = {}) {
    if (state.pollFailures || !state.deploymentConfigsReady) return false;
    const button = $('#checkDeploymentRobot');
    if (button) button.disabled = true;
    setDeploymentComponentStatus('#deploymentRobotStatus', 'pending', t('deployConnecting'));
    try {
      const createConnection = async () => api('/api/deploy/orchestrations/connect-robot', {
          method: 'POST', body: JSON.stringify({
            recipe: await composeDeploymentRecipe(),
            mode: 'dry_run',
            robotConfigId: $('#deploymentRobotSelect')?.value || null,
            modelConfigId: $('#deploymentModelSelect')?.value || null,
          })
        });
      const existing = state.deploymentSessionId;
      let result;
      if (existing) {
        try {
          result = await api(`/api/deploy/orchestrations/${encodeURIComponent(existing)}/connect-robot`, { method: 'POST' });
        } catch (error) {
          if (error.status !== 404) throw error;
          stopDeploymentPolling();
          state.deploymentSessionId = null;
          state.deploymentSnapshot = null;
          state.deploymentRobotConnected = false;
          result = await createConnection();
        }
      } else {
        result = await createConnection();
      }
      state.deploymentSessionId = result.orchestrationId;
      state.deploymentRobotConnected = Boolean(result.components?.client?.active);
      renderDeploymentSnapshot(result);
      startDeploymentPolling();
      if (!silent) setDeploymentResult(result, t('deployConnectingObservation'));
      return true;
    } catch (error) {
      // The connect request can finish on the server even when its HTTP
      // response is lost during an Embodit restart/tunnel transition. Reconcile
      // with the server before presenting a real robot connection failure.
      try {
        const listed = await api('/api/deploy/orchestrations');
        const deploymentId = $('#deploymentId')?.value || '';
        const recovered = [...(listed.orchestrations || [])].reverse().find((item) => {
          const robotLinked = Boolean(
            item.components?.tunnel?.active
            || item.components?.ros?.active
            || item.components?.client?.active
          );
          return robotLinked
            && !['stopped', 'fault'].includes(item.state)
            && (!deploymentId || item.deploymentId === deploymentId);
        });
        if (recovered) {
          console.warn('Recovered robot connection after a lost connect response', error);
          state.deploymentSessionId = recovered.orchestrationId;
          state.deploymentRobotConnected = true;
          renderDeploymentSnapshot(recovered);
          startDeploymentPolling();
          if (!silent) setDeploymentResult(recovered, t('deployConnectingObservation'));
          return true;
        }
      } catch (recoveryError) {
        console.warn('Robot connection reconciliation failed', recoveryError);
      }
      state.deploymentRobotConnected = false;
      setDeploymentComponentStatus('#deploymentRobotStatus', 'error', t('deployConnectionFailed'));
      if (!silent) setDeploymentResult({ error: error.message }, t('deployRobotConnectionFailed'), true);
      return false;
    } finally {
      syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
    }
  }

  async function prepareDeploymentModel() {
    if (state.pollFailures || !state.deploymentConfigsReady) return;
    if (selectedModelIsProbe()) return checkDeploymentHosts({ probe: true });
    setBusy(true, t('deployPreparingModel'), t('deployPreparingModelHint'));
    try {
      const createPreparation = async () => api('/api/deploy/orchestrations/prepare-model', {
        method: 'POST', body: JSON.stringify({
          recipe: await composeDeploymentRecipe(),
          mode: 'dry_run',
          robotConfigId: $('#deploymentRobotSelect')?.value || null,
          modelConfigId: $('#deploymentModelSelect')?.value || null,
        })
      });
      const existing = state.deploymentSessionId;
      let snapshot;
      if (existing) {
        try {
          const selectedModelId = $('#deploymentModelSelect')?.value || null;
          const activeModelId = state.deploymentSnapshot?.modelConfigId || null;
          if (selectedModelId && selectedModelId !== activeModelId) {
            snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(existing)}/switch-model`, {
              method: 'POST',
              body: JSON.stringify({
                recipe: await composeDeploymentRecipe(),
                mode: 'dry_run',
                robotConfigId: $('#deploymentRobotSelect')?.value || null,
                modelConfigId: selectedModelId,
              }),
            });
          } else {
            snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(existing)}/prepare-model`, { method: 'POST' });
          }
        } catch (error) {
          if (error.status !== 404) throw error;
          stopDeploymentPolling();
          state.deploymentSessionId = null;
          state.deploymentSnapshot = null;
          state.deploymentRobotConnected = false;
          snapshot = await createPreparation();
        }
      } else {
        snapshot = await createPreparation();
      }
      state.deploymentSessionId = snapshot.orchestrationId;
      renderDeploymentSnapshot(snapshot);
      setDeploymentResult(snapshot, t('deployCheckingRobotStartingModel'));
      startDeploymentPolling();
    } catch (error) {
      if (!state.deploymentSessionId) {
        state.deploymentSnapshot = null;
      }
      syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
      setDeploymentComponentStatus('#deploymentModelStatus', 'error', t('deployStartFailed'));
      setDeploymentResult({ error: error.message }, t('deployFailed'), true);
    } finally {
      setBusy(false);
    }
  }

  async function disconnectDeploymentRobot() {
    if (!state.deploymentSessionId) return;
    stopDeploymentPolling();
    $('#disconnectDeploymentRobot').disabled = true;
    $('#closeDeploymentModel').disabled = true;
    setDeploymentComponentStatus('#deploymentRobotStatus', 'pending', t('deployDisconnectingRobot'));
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/disconnect-robot`, { method: 'POST' });
      renderDeploymentSnapshot(snapshot);
      startDeploymentPolling();
      setDeploymentResult(snapshot, t('deployDisconnectingRobot'));
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployDisconnectFailed'), true);
      syncDeploymentButtons(true, state.deploymentSnapshot);
      startDeploymentPolling();
    }
  }

  async function closeDeploymentModel() {
    if (!state.deploymentSessionId) return;
    if (state.deploymentOfflineReplay) closeDeploymentOfflineReplay();
    if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
    stopDeploymentPolling();
    $('#disconnectDeploymentRobot').disabled = true;
    $('#closeDeploymentModel').disabled = true;
    setDeploymentComponentStatus('#deploymentModelStatus', 'pending', t('deployClosingModel'));
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/close-model`, { method: 'POST' });
      renderDeploymentSnapshot(snapshot);
      startDeploymentPolling();
      setDeploymentResult(snapshot, t('deployClosingModel'));
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployCloseModelFailed'), true);
      syncDeploymentButtons(true, state.deploymentSnapshot);
      startDeploymentPolling();
    }
  }

  function startDeploymentPolling(immediate = false) {
    stopDeploymentPolling();
    const sessionId = state.deploymentSessionId;
    if (!sessionId || state.primaryLayer !== 'deploy') return;
    const generation = state.deploymentPollGeneration;
    const poll = async () => {
      if (generation !== state.deploymentPollGeneration || state.deploymentSessionId !== sessionId) return;
      state.deploymentTimer = null;
      await refreshDeploymentSession(sessionId, generation);
      if (generation === state.deploymentPollGeneration && state.deploymentSessionId === sessionId) {
        const delay = Math.min(8000, 500 * 2 ** state.pollFailures);
        state.deploymentTimer = window.setTimeout(poll, delay);
      }
    };
    let nextPreviewAt = performance.now();
    const previewPoll = async () => {
      if (generation !== state.deploymentPollGeneration || state.deploymentSessionId !== sessionId) return;
      state.deploymentPreviewTimer = null;
      if (document.hidden || state.deploymentOfflineReplay || state.deploymentOfflineResult || state.pollFailures) {
        nextPreviewAt = performance.now() + 500;
        state.deploymentPreviewTimer = window.setTimeout(previewPoll, 500);
        return;
      }
      try {
        const response = await fetch(`/api/deploy/orchestrations/${encodeURIComponent(sessionId)}/live-preview`, {
          headers: { 'X-LeRobot-Token': token },
        });
        if (response.ok) {
          const payload = await response.json();
          if (generation === state.deploymentPollGeneration && state.deploymentSessionId === sessionId
              && !document.hidden && !state.deploymentOfflineReplay && !state.deploymentOfflineResult) {
            renderDeploymentLivePreview(payload.livePreview, state.deploymentSnapshot?.modelIo?.input);
          }
        }
      } catch {}
      if (generation === state.deploymentPollGeneration && state.deploymentSessionId === sessionId) {
        nextPreviewAt += 125;
        if (nextPreviewAt < performance.now()) nextPreviewAt = performance.now();
        state.deploymentPreviewTimer = window.setTimeout(previewPoll, Math.max(0, nextPreviewAt - performance.now()));
      }
    };
    if (immediate) poll();
    else state.deploymentTimer = window.setTimeout(poll, 500);
    state.deploymentPreviewTimer = window.setTimeout(previewPoll, 0);
  }

  function stopDeploymentPolling() {
    state.deploymentPollGeneration += 1;
    if (state.deploymentTimer !== null) window.clearTimeout(state.deploymentTimer);
    if (state.deploymentPreviewTimer !== null) window.clearTimeout(state.deploymentPreviewTimer);
    state.deploymentTimer = null;
    state.deploymentPreviewTimer = null;
  }

  async function refreshDeploymentSession(sessionId = state.deploymentSessionId, generation = state.deploymentPollGeneration) {
    if (!sessionId || generation !== state.deploymentPollGeneration || state.deploymentSessionId !== sessionId) return;
    const requestIsCurrent = () => generation === state.deploymentPollGeneration
      && state.deploymentSessionId === sessionId;
    try {
      const wasDisconnecting = state.deploymentSnapshot?.currentStep === 'robot_disconnect';
      const wasClosingModel = state.deploymentSnapshot?.currentStep === 'model_close';
      const wasPausingEvaluation = state.deploymentSnapshot?.state === 'stopping'
        && state.deploymentSnapshot?.currentStep?.startsWith('evaluation_');
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(sessionId)}?includePreview=false&includeModelImages=false&trajectoryPoints=360`, { signal: AbortSignal.timeout?.(8000) });
      if (!requestIsCurrent()) return;
      if (state.pollFailures) {
        state.pollFailures = 0;
        $('#deploymentError').classList.add('hidden');
      }
      renderDeploymentSnapshot(snapshot);
      if (wasDisconnecting && snapshot.state === 'model_ready') {
        state.deploymentRobotConnected = false;
        setDeploymentResult(snapshot, t('deployRobotDisconnected'));
      }
      if (wasClosingModel && !snapshot.components?.model?.active && snapshot.state === 'robot_ready') {
        setDeploymentResult(snapshot, t('deployModelClosed'));
      }
      if (wasPausingEvaluation && snapshot.state === 'dry_run') {
        setDeploymentResult(snapshot, t('deployEvaluationPaused'));
      }
      if (!sessionActive(snapshot)) {
        const faulted = snapshot.state === 'fault';
        setDeploymentResult(
          snapshot,
          wasClosingModel && snapshot.state === 'stopped'
            ? t('deployModelClosed')
            : (faulted ? t('deployFaultHint') : t('deployStateMessage', { state: snapshot.state })),
          faulted,
        );
        releaseSession();
      } else if (snapshot.state === 'fault') {
        setDeploymentResult(snapshot, t('deployFaultHint'), true);
      }
    } catch (error) {
      if (!requestIsCurrent()) return;
      if (error.status === 404) {
        releaseSession();
        setDeploymentState('disconnected');
        return;
      }
      // Retry reads only. A transport failure never proves the robot stopped.
      state.pollFailures = Math.min(state.pollFailures + 1, 4);
      syncDeploymentButtons(true, state.deploymentSnapshot);
      setDeploymentResult({ error: error.message }, t('deployRetrying'), true);
    }
  }

  async function stopDeploymentSession() {
    if (!state.deploymentSessionId) return;
    stopDeploymentPolling();
    $('#stopDeployment').disabled = true;
    if (state.deploymentOfflineReplay) closeDeploymentOfflineReplay();
    if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
    try {
      const result = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/stop`, { method: 'POST' });
      renderDeploymentSnapshot(result);
      if (sessionActive(result)) {
        startDeploymentPolling();
        return;
      }
      setDeploymentResult(result, t('deployStopped'));
      releaseSession();
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployFailed'), true);
      $('#stopDeployment').disabled = false;
      startDeploymentPolling();
    }
  }

  async function startLiveDeployment() {
    if (!state.deploymentSessionId || state.startingLive || state.pollFailures > 0) return;
    if (state.deploymentOfflineReplay) closeDeploymentOfflineReplay();
    if (state.deploymentOfflineResult) closeDeploymentOfflineResult();
    const taskPrompt = $('#deploymentTaskPrompt')?.value.trim() || '';
    if (!taskPrompt) {
      setDeploymentResult({ error: t('deployPromptChoose') }, t('deployPromptMissing'), true);
      showDeploymentPanel('connect');
      $('#deploymentTaskPrompt')?.focus();
      return;
    }
    const generation = state.deploymentPollGeneration;
    state.startingLive = true;
    const button = $('#startLiveDeployment');
    if (button) button.disabled = true;
    try {
      const base = `/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}`;
      if (['model_ready', 'robot_ready'].includes(state.deploymentSnapshot?.state)
        && state.deploymentSnapshot?.components?.model?.active) {
        const snapshot = await api(`${base}/start-dry-run`, {
          method: 'POST', body: JSON.stringify({ taskPrompt })
        });
        renderDeploymentSnapshot(snapshot);
        startDeploymentPolling();
        setDeploymentResult(snapshot, t('deployStartingDryRun'));
        return;
      }
      if (state.deploymentSnapshot?.state !== 'dry_run') {
        throw new Error(t('deployDryRunRequired'));
      }

      // Bind the confirmation to the Prompt currently visible in the UI.  The
      // prompt update restarts only the read-only client and invalidates any
      // older arm challenge before a fresh one is requested.
      let prepared = state.deploymentSnapshot;
      if (prepared?.modelIo?.input?.prompt !== taskPrompt) {
        prepared = await api(`${base}/prompt`, {
          method: 'POST', body: JSON.stringify({ taskPrompt })
        });
        if (generation !== state.deploymentPollGeneration) return;
        renderDeploymentSnapshot(prepared);
      }
      const ready = () => generation === state.deploymentPollGeneration && !state.pollFailures
        && state.deploymentSessionId === prepared.orchestrationId
        && state.deploymentSnapshot?.state === 'dry_run' && $('#deploymentTaskPrompt').value.trim() === taskPrompt;
      if (!ready()) return;
      const challenge = await api(`${base}/arm-challenge`, { method: 'POST' });
      if (!ready()) return;
      const snapshot = await api(`${base}/start-live`, {
        method: 'POST',
        body: JSON.stringify({
          confirmation: challenge.phrase,
          recordVideo: Boolean($('#deploymentRecordLive')?.checked),
        })
      });
      renderDeploymentSnapshot(snapshot);
      startDeploymentPolling();
      setDeploymentResult(snapshot, t('deployEvaluationRunning'));
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployFailed'), true);
    } finally {
      state.startingLive = false;
      syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
    }
  }

  async function stopLiveDeployment() {
    if (!state.deploymentSessionId || state.deploymentSnapshot?.state !== 'running') return;
    setBusy(true, t('deployPausingEvaluation'), t('deployPausingEvaluationHint'));
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/stop-evaluation`, {
        method: 'POST'
      });
      renderDeploymentSnapshot(snapshot);
      startDeploymentPolling();
      setDeploymentResult(snapshot, t('deployPausingEvaluation'));
    } catch (error) { setDeploymentResult({ error: error.message }, t('deployFailed'), true); }
    finally { setBusy(false); }
  }

  async function applyDeploymentPrompt() {
    if (state.pollFailures || !state.deploymentSessionId) return;
    const taskPrompt = $('#deploymentTaskPrompt')?.value.trim() || '';
    if (!taskPrompt) return;
    const button = $('#applyDeploymentPrompt');
    button.disabled = true;
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/prompt`, {
        method: 'POST', body: JSON.stringify({ taskPrompt })
      });
      renderDeploymentSnapshot(snapshot);
      setDeploymentResult(snapshot, t('deployPromptChanged', { prompt: taskPrompt }));
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deployPromptChangeFailed'), true);
    } finally {
      syncDeploymentButtons(true, state.deploymentSnapshot);
    }
  }

  async function applyDeploymentScheduler() {
    if (state.pollFailures) return;
    const form = deploymentSchedulerForm();
    if (form.error) {
      setDeploymentResult({ error: form.error }, t('deploySchedulerInvalid'), true);
      return;
    }
    state.deploymentSchedulerApplying = true;
    syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
    try {
      if (!state.deploymentSessionId) {
        await refreshDeploymentComposition(false);
        state.deploymentSchedulerDirty = false;
        renderDeploymentSchedulerHint();
        setDeploymentResult({ scheduler: form }, t('deploySchedulerDeferred'));
        return;
      }
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/scheduler`, {
        method: 'POST',
        body: JSON.stringify({
          mode: form.mode,
          actionSteps: form.actionSteps,
          requestAfterSteps: form.requestAfterSteps,
          latencyMarginMs: 30,
        }),
      });
      state.deploymentSchedulerDirty = false;
      renderDeploymentSnapshot(snapshot);
      setDeploymentResult(snapshot, t('deploySchedulerChanged', { mode: t(form.mode === 'asynchronous' ? 'deployModeAsync' : 'deployModeSync') }));
    } catch (error) {
      setDeploymentResult({ error: error.message }, t('deploySchedulerChangeFailed'), true);
    } finally {
      state.deploymentSchedulerApplying = false;
      syncDeploymentButtons(Boolean(state.deploymentSessionId), state.deploymentSnapshot);
    }
  }

  async function recordDeploymentPose() {
    if (state.pollFailures || !state.deploymentSessionId) return;
    const suggested = `${t('deployPose')} ${new Date().toLocaleTimeString(window.EmbodyI18n?.getLang?.() === 'en' ? 'en-US' : 'zh-CN', { hour12: false })}`;
    const name = $('#deploymentPoseName')?.value.trim() || suggested;
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/poses`, {
        method: 'POST', body: JSON.stringify({ name })
      });
      renderDeploymentSnapshot(snapshot);
      const poses = snapshot.recordedPoses || [];
      if (poses.length) $('#deploymentPoseSelect').value = poses[poses.length - 1].poseId;
      if ($('#deploymentPoseName')) $('#deploymentPoseName').value = '';
      syncDeploymentPoseButtons();
      setDeploymentResult(snapshot, t('deployPoseRecorded'));
    } catch (error) { setDeploymentResult({ error: error.message }, t('deployPoseRecordFailed'), true); }
  }

  async function moveDeploymentPose() {
    const poseId = $('#deploymentPoseSelect')?.value;
    if (state.pollFailures || !state.deploymentSessionId || !poseId) return;
    setBusy(true, t('deployMovingPose'), t('deployMovingPoseHint'));
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/poses/${encodeURIComponent(poseId)}/move`, {
        method: 'POST', body: JSON.stringify({ durationS: 3 })
      });
      renderDeploymentSnapshot(snapshot);
      setDeploymentResult(snapshot, t('deployPoseReached'));
    } catch (error) { setDeploymentResult({ error: error.message }, t('deployPoseMoveFailed'), true); }
    finally { setBusy(false); }
  }

  async function deleteDeploymentPose() {
    const poseId = $('#deploymentPoseSelect')?.value;
    if (state.pollFailures || !state.deploymentSessionId || !poseId) return;
    const name = $('#deploymentPoseSelect').selectedOptions[0]?.textContent || poseId;
    if (!confirm(t('deployPoseRemoveConfirm', { name }))) return;
    try {
      const snapshot = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/poses/${encodeURIComponent(poseId)}`, {
        method: 'DELETE'
      });
      renderDeploymentSnapshot(snapshot);
      setDeploymentResult(snapshot, t('deployPoseDeleted'));
    } catch (error) { setDeploymentResult({ error: error.message }, t('deployPoseDeleteFailed'), true); }
  }

  function latestDeploymentStep(snapshot, name) {
    const steps = Array.isArray(snapshot?.steps) ? snapshot.steps : [];
    for (let index = steps.length - 1; index >= 0; index -= 1) {
      if (steps[index]?.name === name) return steps[index];
    }
    return null;
  }

  function deploymentStepProgress(snapshot) {
    const step = latestDeploymentStep(snapshot, snapshot?.currentStep);
    const elapsed = step?.startedNs ? Math.max(0, (Date.now() * 1e6 - Number(step.startedNs)) / 1e9) : null;
    const labels = {
      precheck: t('deployCheckingEnvironment'),
      model: t('deployStartingService'),
      model_health: t('deployWaitingModelHealth'),
      model_switch_stop: t('deployStoppingPreviousModel'),
      model_switch_precheck: t('deployCheckingEnvironment'),
      model_switch_start: t('deployStartingService'),
      model_switch_health: t('deployWaitingModelHealth'),
      robot_precheck: t('deployCheckingRobot'),
      tunnel_credentials: t('deployPreparingTunnelCredentials'),
      tunnel: t('deployStartingTunnel'),
      tunnel_health: t('deployWaitingTunnel'),
      ros: t('deployStartingRos'),
      ros_readiness: t('deployWaitingRos'),
      client: t('deployStartingClient'),
      client_health: t('deployWaitingClient'),
      evaluation_hold: t('deployPausingEvaluation'),
      evaluation_client_stop: t('deployPausingEvaluation'),
      evaluation_recording_finalize: t('deployFinalizingRecording'),
      evaluation_dry_run_start: t('deployStartingClient'),
      evaluation_dry_run_health: t('deployWaitingClient'),
      hardware_replay_prepare: t('deployOfflineReplayRobotStarting'),
      hardware_replay_client_stop: t('deployOfflineReplayRobotStarting'),
      hardware_replay_client_start: t('deployOfflineReplayRobotStarting'),
      hardware_replay_stop: t('deployOfflineReplayRobotStop'),
      hardware_replay_restore: t('deployConnecting'),
      robot_disconnect: t('deployDisconnectingRobot'),
      model_close: t('deployClosingModel'),
    };
    const label = labels[snapshot?.currentStep] || snapshot?.currentStep || '';
    return { label, elapsed, text: label && elapsed !== null ? `${label} · ${elapsed.toFixed(1)} s` : label };
  }

  function renderDeploymentSnapshot(snapshot) {
    if (!snapshot) return;
    state.deploymentSnapshot = snapshot;
    setDeploymentState(snapshot.state);
    const observedPrompt = snapshot.modelIo?.input?.prompt;
    const promptInput = $('#deploymentTaskPrompt');
    const selectedModelId = $('#deploymentModelSelect')?.value;
    if (observedPrompt && promptInput && document.activeElement !== promptInput
        && selectedModelId === snapshot.modelConfigId
        && (!state.deploymentPromptPending || observedPrompt === promptInput.value.trim())) {
      promptInput.value = observedPrompt;
      state.deploymentPromptPending = false;
    }
    syncDeploymentButtons(sessionActive(snapshot), snapshot);
    const robotPrecheck = latestDeploymentStep(snapshot, 'robot_precheck');
    const robotLinked = Boolean(snapshot.components?.tunnel?.active || snapshot.components?.ros?.active || snapshot.components?.client?.active);
    const progress = deploymentStepProgress(snapshot);
    const robotStartingSteps = new Set(['robot_precheck', 'observation_client_stop', 'tunnel_credentials', 'tunnel', 'tunnel_health', 'ros', 'ros_readiness', 'client', 'client_health', 'evaluation_hold', 'evaluation_client_stop', 'evaluation_recording_finalize', 'evaluation_dry_run_start', 'evaluation_dry_run_health']);
    ['hardware_replay_prepare', 'hardware_replay_client_stop', 'hardware_replay_client_start',
      'hardware_replay_stop', 'hardware_replay_restore'].forEach((step) => robotStartingSteps.add(step));
    const robotDisconnecting = snapshot.currentStep === 'robot_disconnect';
    if (robotDisconnecting) {
      setDeploymentComponentStatus('#deploymentRobotStatus', 'pending', progress.text || t('deployDisconnectingRobot'));
    } else if (robotStartingSteps.has(snapshot.currentStep)) {
      setDeploymentComponentStatus('#deploymentRobotStatus', 'pending', progress.text || t('deployConnecting'));
    } else if (robotLinked) {
      state.deploymentRobotConnected = true;
      const actionMode = ['live', 'replay'].includes(snapshot.clientRuntime?.mode)
        || snapshot.mode === 'replay';
      const mode = t(actionMode ? 'deployActionExecution' : 'deployReadOnlyObservation');
      setDeploymentComponentStatus('#deploymentRobotStatus', 'ready', `${t('deployConnected')} · ${mode}`);
    } else if (robotPrecheck?.status === 'failed') {
      state.deploymentRobotConnected = false;
      setDeploymentComponentStatus('#deploymentRobotStatus', 'error', t('deployConnectionFailed'));
    } else if (state.deploymentRobotConnected) {
      setDeploymentComponentStatus('#deploymentRobotStatus', 'ready', t('deployConnectionVerified'));
    } else if (['dry_run', 'running'].includes(snapshot.state)) {
      setDeploymentComponentStatus('#deploymentRobotStatus', 'idle', t('deployDisconnected'));
    } else setDeploymentComponentStatus('#deploymentRobotStatus', 'idle', t('deployConnectionUnchecked'));
    const clientStatus = snapshot.components?.client?.status;
    const clientActive = Boolean(snapshot.components?.client?.active);
    const robotDetail = $('#deploymentRobotDetail');
    if (robotDetail) robotDetail.textContent = robotLinked
      ? `Client ${clientActive ? `${clientStatus?.activeState || 'active'}/${clientStatus?.subState || 'running'}` : 'off'} · ROS ${snapshot.components?.ros?.active ? 'active' : 'off'} · Tunnel ${snapshot.components?.tunnel?.active ? 'active' : 'off'}${(robotStartingSteps.has(snapshot.currentStep) || robotDisconnecting) && progress.text ? ` · ${progress.text}` : ''}${snapshot.clientRuntime?.actionShape ? ` · ${t('deployAction')} ${snapshot.clientRuntime.actionShape.join('×')}` : ''}`
      : ((robotStartingSteps.has(snapshot.currentStep) || robotDisconnecting) ? progress.text : t('deployObservationLinkMissing'));
    const modelHealth = latestDeploymentStep(snapshot, 'model_health');
    const modelClosing = snapshot.currentStep === 'model_close';
    const modelStarting = [
      'precheck', 'model', 'model_health',
      'model_switch_stop', 'model_switch_precheck', 'model_switch_start', 'model_switch_health',
    ].includes(snapshot.currentStep);
    const modelReady = Boolean(snapshot.components?.model?.active)
      && (modelHealth?.status === 'passed' || ['model_ready', 'robot_ready', 'dry_run', 'running'].includes(snapshot.state));
    if (modelClosing) setDeploymentComponentStatus('#deploymentModelStatus', 'pending', progress.text || t('deployClosingModel'));
    else if (modelStarting) setDeploymentComponentStatus('#deploymentModelStatus', 'pending', progress.text || t('deployStartingShort'));
    else if (modelReady) setDeploymentComponentStatus('#deploymentModelStatus', 'ready', t('deployModelStarted'));
    else if (snapshot.state === 'fault' && snapshot.modelIo) setDeploymentComponentStatus('#deploymentModelStatus', 'idle', t('deployModelStopped'));
    else if (snapshot.state === 'fault') setDeploymentComponentStatus('#deploymentModelStatus', 'error', t('deployStartFailed'));
    else setDeploymentComponentStatus('#deploymentModelStatus', 'idle', t('deployNotStarted'));
    const modelManaged = snapshot.components?.model?.status;
    const modelDetail = $('#deploymentModelDetail');
    if (modelDetail) modelDetail.textContent = snapshot.components?.model?.active
      ? `${modelManaged?.activeState || 'active'}/${modelManaged?.subState || 'running'}${modelManaged?.pid ? ` · PID ${modelManaged.pid}` : ''}${modelStarting && progress.text ? ` · ${progress.text}` : ''}${Number.isFinite(Number(snapshot.clientRuntime?.inferenceLatencyMs)) ? ` · ${t('deployInference')} ${Number(snapshot.clientRuntime.inferenceLatencyMs).toFixed(0)} ms` : ''}`
      : `${t('deployModelServiceStopped')}${modelManaged?.result ? ` · ${modelManaged.result}` : ''}`;
    if (snapshot.scheduler) {
      const scheduler = snapshot.scheduler;
      const fields = [$('#deploymentInferenceMode'), $('#deploymentActionSteps'), $('#deploymentRequestAfterSteps')];
      const editing = state.deploymentSchedulerDirty || fields.includes(document.activeElement);
      if (!editing) {
        $('#deploymentInferenceMode').value = scheduler.mode || 'synchronous';
        $('#deploymentActionSteps').value = String(scheduler.actionSteps || scheduler.outputSteps || 1);
        $('#deploymentActionSteps').max = String(scheduler.outputSteps || scheduler.actionSteps || 1);
        $('#deploymentRequestAfterSteps').value = String(scheduler.prefetchPolicy === 'auto' ? 'auto' : (scheduler.requestAfterSteps ?? 'auto'));
      }
      syncDeploymentSchedulerControls();
      if (editing) renderDeploymentSchedulerHint();
      else {
        const prefetch = scheduler.mode === 'asynchronous'
          ? ` · ${scheduler.prefetchPolicy === 'auto'
            ? (Number.isFinite(Number(scheduler.requestAfterSteps)) ? t('deployAutoPrefetchCurrent', { step: scheduler.requestAfterSteps }) : t('deployAutoPrefetchRuntime'))
            : t('deployPrefetchAt', { step: scheduler.requestAfterSteps })}`
          : '';
        $('#deploymentSchedulerHint').textContent = t('deploySchedulerEffective', { output: scheduler.outputSteps, used: scheduler.actionSteps, prefetch });
      }
      syncDeploymentButtons(sessionActive(snapshot), snapshot);
    }
    renderDeploymentPoses(snapshot.recordedPoses || []);
    renderDeploymentRecording(snapshot.recording, snapshot.state);
    if (snapshot.livePreview || state.deploymentPreviewRenderKey === null) {
      renderDeploymentLivePreview(snapshot.livePreview, snapshot.modelIo?.input);
    }
    renderDeploymentModelIo(snapshot.modelIo, snapshot.dryRunSafety, snapshot.trajectoryHistory, snapshot.runtimeTiming, snapshot.clientRuntime);
    refreshDeploymentExecutionLog(false);
    const hint = $('#deploymentResultHint');
    if (hint) {
      hint.textContent = [snapshot.name || snapshot.deploymentId, snapshot.state].filter(Boolean).join(' · ');
      hint.classList.toggle('error', snapshot.state === 'fault');
    }
  }

  function renderDeploymentPoses(poses) {
    const select = $('#deploymentPoseSelect');
    if (!select) return;
    const key = JSON.stringify([t('deployNoRecordedPose'), poses.map(pose => [pose.poseId, pose.name])]);
    if (key === state.poseRenderKey) return;
    state.poseRenderKey = key;
    const previous = select.value;
    select.innerHTML = poses.length
      ? poses.map((pose) => `<option value="${escapeAttr(pose.poseId)}">${escapeHtml(pose.name)}</option>`).join('')
      : `<option value="">${escapeHtml(t('deployNoRecordedPose'))}</option>`;
    if (poses.some((pose) => pose.poseId === previous)) select.value = previous;
    syncDeploymentPoseButtons();
  }

  function syncDeploymentPoseButtons() {
    const hasPose = Boolean($('#deploymentPoseSelect')?.value);
    const snapshot = state.deploymentSnapshot;
    const stateName = snapshot?.state;
    const clientActive = Boolean(!state.pollFailures && state.deploymentSessionId && snapshot?.components?.client?.active);
    const robotState = snapshot?.robotState;
    const hasState = clientActive && Array.isArray(robotState?.values);
    const canMove = hasPose && clientActive && ['robot_ready', 'dry_run', 'running'].includes(stateName);
    if ($('#recordDeploymentPose')) $('#recordDeploymentPose').disabled = !hasState;
    if ($('#moveDeploymentPose')) $('#moveDeploymentPose').disabled = !canMove;
    if ($('#deleteDeploymentPose')) $('#deleteDeploymentPose').disabled = state.pollFailures > 0 || !hasPose;
    const hint = $('#deploymentPoseHint');
    if (hint) hint.textContent = hasState
      ? t('deployPoseReady', { n: robotState.values.length })
      : t('deployPoseNotReady');
  }

  function orchestrationLogRows(snapshot) {
    const marker = Number(state.deploymentLogClearMarkers.orchestration || 0);
    const zh = (window.EmbodyI18n?.getLang?.() || 'zh').startsWith('zh');
    const eventLabels = zh ? {
      created: '会话创建', dry_run_requested: '准备测试', robot_connect_requested: '连接本体',
      robot_observation_ready: '本体就绪', robot_connect_cancelled: '连接取消', robot_connect_failed: '连接失败',
      model_prepare_requested: '启动模型', model_ready: '模型就绪', model_prepare_cancelled: '启动取消',
      model_prepare_failed: '模型失败', deployment_ready: '部署就绪', start_cancelled: '启动取消', fault: '运行故障',
      live_challenge_created: '评测准备', live_start_requested: '开始评测', live_started: '评测运行',
      live_stop_requested: '停止评测', live_stopped: '评测停止', prompt_switch_requested: '切换 Prompt',
      prompt_updated: 'Prompt 已更新', scheduler_update_requested: '更新调度', scheduler_updated: '调度已更新',
      pose_recorded: '位姿已记录', pose_deleted: '位姿已删除', pose_move_requested: '开始回位',
      pose_move_failed: '回位失败',
      pose_move_finished: '回位完成', robot_disconnect_requested: '断开本体', robot_disconnected: '本体已断开',
      model_close_requested: '关闭模型', model_closed: '模型已关闭', component_restart_requested: '重启组件',
      component_restarted: '组件已重启', component_unhealthy_observed: '组件异常', component_recovered: '组件恢复',
      stop_requested: '停止会话', emergency_stop_requested: '停止会话', rollback_finished: '清理完成',
      video_recording_started: '开始录像', video_recording_saved: '录像已保存', video_recording_failed: '录像失败',
      offline_inference: '离线推理', legacy_evaluation_downgraded: '评测模式兼容',
    } : {
      created: 'Session created', dry_run_requested: 'Prepare test', robot_connect_requested: 'Connect robot',
      robot_observation_ready: 'Robot ready', robot_connect_cancelled: 'Connection cancelled', robot_connect_failed: 'Connection failed',
      model_prepare_requested: 'Start model', model_ready: 'Model ready', model_prepare_cancelled: 'Start cancelled',
      model_prepare_failed: 'Model failed', deployment_ready: 'Deployment ready', start_cancelled: 'Start cancelled', fault: 'Runtime fault',
      live_challenge_created: 'Evaluation ready', live_start_requested: 'Start evaluation', live_started: 'Evaluation running',
      live_stop_requested: 'Stop evaluation', live_stopped: 'Evaluation stopped', prompt_switch_requested: 'Switch prompt',
      prompt_updated: 'Prompt updated', scheduler_update_requested: 'Update scheduler', scheduler_updated: 'Scheduler updated',
      pose_recorded: 'Pose recorded', pose_deleted: 'Pose deleted', pose_move_requested: 'Move to pose',
      pose_move_failed: 'Move to pose failed',
      pose_move_finished: 'Pose reached', robot_disconnect_requested: 'Disconnect robot', robot_disconnected: 'Robot disconnected',
      model_close_requested: 'Close model', model_closed: 'Model closed', component_restart_requested: 'Restart component',
      component_restarted: 'Component restarted', component_unhealthy_observed: 'Component unhealthy', component_recovered: 'Component recovered',
      stop_requested: 'Stop session', emergency_stop_requested: 'Stop session', rollback_finished: 'Cleanup complete',
      video_recording_started: 'Recording started', video_recording_saved: 'Recording saved', video_recording_failed: 'Recording failed',
      offline_inference: 'Offline inference', legacy_evaluation_downgraded: 'Evaluation compatibility',
    };
    const stepLabels = zh ? {
      precheck: '环境检查', robot_precheck: '本体检查', model: '模型服务', model_health: '模型健康检查',
      ros: 'ROS 服务', ros_readiness: 'ROS 就绪检查', power_on: '本体上电', initial_pose: '初始位姿',
      tunnel_credentials: '通信凭据', tunnel: '通信隧道', tunnel_health: '隧道检查',
      observation_client_stop: '切换本体客户端', client: '本体客户端', client_health: '本体链路检查',
    } : {
      precheck: 'Environment check', robot_precheck: 'Robot check', model: 'Model service', model_health: 'Model health',
      ros: 'ROS service', ros_readiness: 'ROS readiness', power_on: 'Robot power', initial_pose: 'Initial pose',
      tunnel_credentials: 'Credentials', tunnel: 'Tunnel', tunnel_health: 'Tunnel health',
      observation_client_stop: 'Switch robot client', client: 'Robot client', client_health: 'Robot link',
    };
    const visibleEvents = (snapshot?.events || [])
      .filter((event) => Number(event.timeNs || 0) > marker && event.event !== 'step_started')
      .slice(-120);
    const rows = visibleEvents.map((event) => {
      const time = event.timeNs ? new Date(event.timeNs / 1e6).toLocaleTimeString('zh-CN', { hour12: false }) : '--:--:--';
      const name = String(event.event || 'event');
      const level = /fault|failed|error|unhealthy/.test(name) ? 'error' : (/requested|starting/.test(name) ? 'pending' : 'info');
      if (name === 'step_passed' || name === 'step_failed') {
        const step = stepLabels[event.step] || String(event.step || 'step').replaceAll('_', ' ');
        return {
          time,
          level,
          tag: name === 'step_passed' ? (zh ? '完成' : 'Done') : (zh ? '失败' : 'Failed'),
          message: name === 'step_failed' && event.reason ? `${step} · ${event.reason}` : step,
        };
      }
      const detailKeys = ['reason', 'component', 'name', 'mode', 'prompt', 'path'];
      const detail = detailKeys
        .filter((key) => event[key] !== undefined && event[key] !== null && event[key] !== '')
        .map((key) => String(event[key]))
        .join(' · ');
      return {
        time,
        level,
        tag: eventLabels[name] || name.replaceAll('_', ' '),
        message: detail,
      };
    });
    if (snapshot?.lastError && !rows.some((row) => row.level === 'error' && row.message.includes(snapshot.lastError))) {
      rows.push({ time: '--:--:--', level: 'error', tag: 'ERROR', message: snapshot.lastError });
    }
    return rows;
  }

  function componentLogRows(lines, source) {
    let rows = (lines || []).map((line) => {
      const text = String(line);
      const timestamp = text.match(/^\S+\s+(\d\d:\d\d:\d\d)/)?.[1] || '--:--:--';
      const level = /error|exception|traceback|failed|fault/i.test(text) ? 'error' : (/warn/i.test(text) ? 'pending' : 'info');
      return { time: timestamp, level, tag: source, message: text };
    });
    const marker = state.deploymentLogClearMarkers[source];
    if (marker) {
      let markerIndex = -1;
      for (let index = rows.length - 1; index >= 0; index -= 1) {
        if (rows[index].message === marker) { markerIndex = index; break; }
      }
      rows = markerIndex >= 0 ? rows.slice(markerIndex + 1) : rows;
    }
    return rows;
  }

  function renderDeploymentLogRows(rows) {
    const output = $('#deploymentExecutionLog');
    if (!output) return;
    const filter = ($('#deploymentLogFilter')?.value || '').trim().toLowerCase();
    const key = JSON.stringify([filter, t('deployNoMatchingLogs'), rows]);
    if (key === state.logRenderKey) return;
    state.logRenderKey = key;
    const wasEmpty = state.deploymentLogRows.length === 0;
    const nearBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 28;
    state.deploymentLogRows = rows;
    const visible = filter ? rows.filter((row) => `${row.tag} ${row.message}`.toLowerCase().includes(filter)) : rows;
    output.innerHTML = visible.length ? visible.map((row) => `
      <div class="deployment-log-row ${escapeAttr(row.level)}">
        <time>${escapeHtml(row.time)}</time>
        <span>${escapeHtml(row.tag)}</span>
        <p>${escapeHtml(row.message)}</p>
      </div>`).join('') : `<div class="deployment-log-empty">${escapeHtml(t('deployNoMatchingLogs'))}</div>`;
    if (wasEmpty || nearBottom) output.scrollTop = output.scrollHeight;
  }

  async function refreshDeploymentExecutionLog(force = false) {
    const output = $('#deploymentExecutionLog');
    if (!output) return;
    const source = $('#deploymentLogSource')?.value || 'orchestration';
    if (source === 'orchestration') {
      renderDeploymentLogRows(orchestrationLogRows(state.deploymentSnapshot));
      return;
    }
    state.deploymentLogRefreshTick += 1;
    if (!force && state.deploymentLogRefreshTick % 4 !== 0) return;
    if (!state.deploymentSessionId || state.deploymentLogLoading) return;
    state.deploymentLogLoading = true;
    const sessionId = state.deploymentSessionId;
    const current = () => state.deploymentSessionId === sessionId && $('#deploymentLogSource').value === source;
    try {
      const result = await api(`/api/deploy/orchestrations/${encodeURIComponent(state.deploymentSessionId)}/logs`, {
        method: 'POST', body: JSON.stringify({ component: source, lines: 160 })
      });
      if (current()) renderDeploymentLogRows(componentLogRows(result.lines, source));
    } catch (error) {
      if (current()) renderDeploymentLogRows([{ time: '--:--:--', level: 'error', tag: source, message: t('deployLogReadFailed', { msg: error.message }) }]);
    } finally {
      state.deploymentLogLoading = false;
    }
  }

  function formatModelIoValue(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    const absolute = Math.abs(number);
    if (absolute >= 1000 || (absolute > 0 && absolute < 0.001)) return number.toExponential(3);
    return number.toFixed(4).replace(/\.?0+$/, '');
  }

  function safeModelImageUrl(value) {
    const url = typeof value === 'string' ? value : '';
    return /^data:image\/(?:jpeg|png|webp|bmp);base64,[A-Za-z0-9+/=]+$/.test(url) ? url : '';
  }

  function cancelDeploymentOfflineChartDraw() {
    if (state.deploymentOfflineDrawFrame === null) return;
    window.cancelAnimationFrame(state.deploymentOfflineDrawFrame);
    state.deploymentOfflineDrawFrame = null;
  }

  function scheduleDeploymentOfflineCharts() {
    if (!state.deploymentOfflineResult || state.deploymentOfflineDrawFrame !== null) return;
    state.deploymentOfflineDrawFrame = window.requestAnimationFrame(() => {
      state.deploymentOfflineDrawFrame = null;
      if (state.deploymentOfflineResult) drawDeploymentOfflineCharts(state.deploymentOfflineResult);
    });
  }

  function renderDeploymentOfflineResult(result) {
    state.deploymentOfflineResult = result;
    $('#deploymentModelIoPlaceholder')?.classList.add('hidden');
    $('#deploymentModelIo')?.classList.add('hidden');
    const container = $('#deploymentOfflineResult');
    container?.classList.remove('hidden');
    const action = result.action || {};
    $('#deploymentOfflineResultMeta').textContent = t('deployOfflineMeta', {
      dataset: result.datasetName,
      episode: result.episodeIndex,
      frame: result.frameIndex,
      prompt: result.prompt || t('deployOfflineNoPrompt'),
    });
    $('#deploymentOfflineSummary').innerHTML = [
      [formatModelIoValue(action.overallMae), t('deployOfflineOverallMae')],
      [formatModelIoValue(action.overallRmse), t('deployOfflineOverallRmse')],
      [`${action.comparedHorizon || 0}/${action.requestedHorizon || 0}`, t('deployOfflineComparedSteps')],
      [String(action.names?.length || 0), t('deployOfflineActionDimensions')],
    ].map(([value, label]) => `<div><strong>${escapeHtml(value)}</strong><span>${escapeHtml(label)}</span></div>`).join('');
    const images = Array.isArray(result.images) ? result.images : [];
    $('#deploymentOfflineCameraGrid').innerHTML = images.map((camera) => {
      const url = safeModelImageUrl(camera.dataUrl);
      return url ? `<figure class="deployment-camera-card"><img src="${escapeAttr(url)}" alt="${escapeAttr(camera.label || camera.key)}"><figcaption><strong>${escapeHtml(camera.label || camera.key)}</strong><small>${camera.width} × ${camera.height}</small></figcaption></figure>` : '';
    }).join('');
    const dimensions = Array.isArray(action.dimensions) ? action.dimensions : [];
    $('#deploymentOfflineDimensionGrid').innerHTML = dimensions.map((dimension) => `
      <section class="deployment-offline-dimension">
        <header><strong>${escapeHtml(dimension.name)}</strong><small>MAE ${escapeHtml(formatModelIoValue(dimension.mae))} · RMSE ${escapeHtml(formatModelIoValue(dimension.rmse))} · MAX ${escapeHtml(formatModelIoValue(dimension.maxAbsError))}</small></header>
        <canvas data-offline-dimension="${Number(dimension.index)}" width="480" height="145" aria-label="${escapeAttr(t('deployOfflineChartAria', { dimension: dimension.name }))}"></canvas>
      </section>`).join('');
    scheduleDeploymentOfflineCharts();
  }

  function drawDeploymentOfflineCharts(result) {
    const action = result?.action || {};
    const predicted = Array.isArray(action.predicted) ? action.predicted : [];
    const truth = Array.isArray(action.groundTruth) ? action.groundTruth : [];
    $$('#deploymentOfflineDimensionGrid canvas[data-offline-dimension]').forEach((canvas) => {
      const index = Number(canvas.dataset.offlineDimension);
      const predictedSeries = predicted.map((row) => Number(row?.[index]));
      const truthSeries = truth.map((row) => Number(row?.[index]));
      const values = [...predictedSeries, ...truthSeries].filter(Number.isFinite);
      if (!values.length) return;
      const rect = canvas.getBoundingClientRect();
      const width = Math.max(300, Math.floor(rect.width || 480));
      const height = Math.max(130, Math.floor(rect.height || 145));
      const ratio = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.floor(width * ratio);
      canvas.height = Math.floor(height * ratio);
      const context = canvas.getContext('2d');
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.clearRect(0, 0, width, height);
      const margin = { left: 48, right: 12, top: 8, bottom: 24 };
      const plotWidth = width - margin.left - margin.right;
      const plotHeight = height - margin.top - margin.bottom;
      let minimum = Math.min(...values);
      let maximum = Math.max(...values);
      if (minimum === maximum) {
        const delta = Math.max(0.01, Math.abs(minimum) * 0.1);
        minimum -= delta;
        maximum += delta;
      } else {
        const padding = (maximum - minimum) * 0.1;
        minimum -= padding;
        maximum += padding;
      }
      const steps = Math.max(predictedSeries.length, truthSeries.length);
      const x = (step) => margin.left + (steps <= 1 ? plotWidth / 2 : step / (steps - 1) * plotWidth);
      const y = (value) => margin.top + (maximum - value) / (maximum - minimum) * plotHeight;
      context.font = '9px ui-monospace, SFMono-Regular, Menlo, monospace';
      context.lineWidth = 1;
      for (let tick = 0; tick <= 3; tick += 1) {
        const yy = margin.top + tick / 3 * plotHeight;
        const value = maximum - tick / 3 * (maximum - minimum);
        context.strokeStyle = '#e2e8f0';
        context.beginPath(); context.moveTo(margin.left, yy); context.lineTo(width - margin.right, yy); context.stroke();
        context.fillStyle = '#64748b';
        context.textAlign = 'right';
        context.fillText(formatModelIoValue(value), margin.left - 6, yy + 3);
      }
      const draw = (series, color) => {
        context.strokeStyle = color;
        context.lineWidth = 2;
        context.lineJoin = 'round';
        context.beginPath();
        series.forEach((value, step) => {
          if (!Number.isFinite(value)) return;
          if (step === 0) context.moveTo(x(step), y(value));
          else context.lineTo(x(step), y(value));
        });
        context.stroke();
        series.forEach((value, step) => {
          if (!Number.isFinite(value)) return;
          context.fillStyle = color;
          context.beginPath(); context.arc(x(step), y(value), 2, 0, Math.PI * 2); context.fill();
        });
      };
      draw(truthSeries, '#f97316');
      draw(predictedSeries, '#2563eb');
      context.fillStyle = '#64748b';
      context.textAlign = 'left';
      context.fillText(t('deployOfflineFrameLabel', { frame: result.frameIndex }), margin.left, height - 7);
      context.textAlign = 'right';
      context.fillText(`+${Math.max(0, steps - 1)}`, width - margin.right, height - 7);
    });
  }

  function rememberDeploymentLiveState(inputState, capturedMonotonicNs) {
    const values = Array.isArray(inputState?.values) ? inputState.values.map(Number) : [];
    const captured = Number(capturedMonotonicNs);
    if (!values.length || !values.every(Number.isFinite) || !Number.isFinite(captured)) return false;

    const sessionId = state.deploymentSessionId || '';
    const names = Array.from(
      { length: values.length },
      (_, index) => inputState.names?.[index] || `state_${index + 1}`,
    );
    const units = Array.from(
      { length: values.length },
      (_, index) => inputState.units?.[index] || '',
    );
    const layoutChanged = state.deploymentLiveStateNames.length
      && JSON.stringify(names) !== JSON.stringify(state.deploymentLiveStateNames);
    const clockRestarted = Number.isFinite(state.deploymentLiveStateCapturedNs)
      && captured < state.deploymentLiveStateCapturedNs;
    if (state.deploymentLiveStateSessionId !== sessionId || layoutChanged || clockRestarted) {
      state.deploymentLiveStateHistory = [];
      state.deploymentLiveStateCapturedNs = null;
    }
    state.deploymentLiveStateSessionId = sessionId;
    state.deploymentLiveStateNames = names;
    state.deploymentLiveStateUnits = units;
    if (captured === state.deploymentLiveStateCapturedNs) return false;

    state.deploymentLiveStateCapturedNs = captured;
    state.deploymentLiveStateHistory.push({ tNs: captured, values });
    const cutoff = captured - 10 * 1e9;
    state.deploymentLiveStateHistory = state.deploymentLiveStateHistory
      .filter((point) => Number(point.tNs) >= cutoff)
      .slice(-512);
    return true;
  }
  function renderDeploymentModelIo(modelIo, dryRunSafety = null, trajectoryHistory = null, runtimeTiming = null, clientRuntime = null) {
    const placeholder = $('#deploymentModelIoPlaceholder');
    const container = $('#deploymentModelIo');
    const outputSection = $('#deploymentModelOutputSection');
    const inputHeading = $('#deploymentInputHeadingTitle');
    if (!placeholder || !container) return;
    if (state.deploymentOfflineResult || state.deploymentOfflineReplay) {
      placeholder.classList.add('hidden');
      container.classList.add('hidden');
      return;
    }
    if (!modelIo?.input || !modelIo?.output) {
      state.deploymentModelIoRenderKey = null;
      const robotState = state.deploymentSnapshot?.robotState;
      if (Array.isArray(robotState?.values)) {
        placeholder.classList.add('hidden');
        container.classList.remove('hidden');
        outputSection?.classList.remove('hidden');
        $('#deploymentOutputMeta').textContent = t('deployObservationWithoutModel');
        $('#deploymentActionShape').textContent = '—';
        renderDeploymentActionTrajectory({}, [], trajectoryHistory, runtimeTiming);
      } else {
        placeholder.classList.remove('hidden');
        container.classList.add('hidden');
      }
      return;
    }
    placeholder.classList.add('hidden');
    container.classList.remove('hidden');
    outputSection?.classList.remove('hidden');
    if (inputHeading) inputHeading.textContent = t('deployModelInput');

    const input = modelIo.input;
    const output = modelIo.output;
    const action = output.action || {};
    const chunk = Array.isArray(action.chunk) ? action.chunk.filter(Array.isArray) : [];
    const width = chunk[0]?.length || 0;
    const captured = modelIo.capturedMonotonicNs;
    const renderKey = captured === null || captured === undefined
      ? null
      : JSON.stringify([state.deploymentSessionId || '', captured]);
    if (!state.deploymentLiveStateHistory.length) rememberDeploymentLiveState(input.state, captured);
    const rebuildModelIoDom = renderKey === null || renderKey !== state.deploymentModelIoRenderKey;
    if (rebuildModelIoDom) {
      $('#deploymentActionShape').textContent = chunk.length && width ? `${chunk.length} × ${width}` : '—';
    }

    const latencyText = Number.isFinite(Number(output.inferenceLatencyMs))
      ? `${t('deployInference')} ${Number(output.inferenceLatencyMs).toFixed(1)} ms`
      : t('deployModelActionOutput');
    const pipeline = output.pipeline || {};
    const currentSafety = clientRuntime?.mode === 'live'
      ? {
          passed: clientRuntime.safetyPassed,
          error: clientRuntime.safetyError,
          stepCheckMode: clientRuntime.stepCheckMode,
          stepWarnings: clientRuntime.stepWarnings,
        }
      : dryRunSafety;
    const timingParts = [
      Number.isFinite(pipeline.serverInferenceMs) ? `${t('deployModelCompute')} ${pipeline.serverInferenceMs.toFixed(1)} ms` : '',
      Number.isFinite(pipeline.networkAndProtocolMs) ? `${t('deployTransport')} ${pipeline.networkAndProtocolMs.toFixed(1)} ms` : '',
      Number.isFinite(runtimeTiming?.inferenceWaitMs) ? `${t('deployActionWait')} ${runtimeTiming.inferenceWaitMs.toFixed(1)} ms` : '',
      Number.isFinite(Number(pipeline.observationMs)) ? `${t('deployObservation')} ${Number(pipeline.observationMs).toFixed(1)} ms` : '',
      Number.isFinite(Number(pipeline.requestSerializationMs)) ? `${t('deployEncoding')} ${Number(pipeline.requestSerializationMs).toFixed(1)} ms` : '',
      Number.isFinite(Number(runtimeTiming?.scheduleLagMeanMs)) ? `${t('deployScheduleJitter')} ${Number(runtimeTiming.scheduleLagMeanMs).toFixed(1)} ms` : '',
    ].filter(Boolean);
    if (currentSafety?.stepCheckMode === 'warn') {
      timingParts.push(t('deployStepCheckWarn'));
      if (currentSafety.stepWarnings?.length) timingParts.push(currentSafety.stepWarnings[0]);
    }
    const detailedLatency = `${latencyText}${timingParts.length ? ` · ${timingParts.join(' · ')}` : ''}`;
    $('#deploymentOutputMeta').textContent = currentSafety?.passed === false
      ? `${detailedLatency} · ${t('deployActionValidationFailed')}: ${currentSafety.error || ''}`
      : detailedLatency;
    $('#deploymentOutputMeta').classList.toggle('has-error', currentSafety?.passed === false);
    renderDeploymentActionTrajectory(action, chunk, trajectoryHistory, runtimeTiming);
    if (rebuildModelIoDom && $('#deploymentActionGrid')) {
      $('#deploymentActionGrid').innerHTML = width
        ? Array.from({ length: width }, (_, index) => {
          const series = chunk.map((row) => Number(row[index])).filter(Number.isFinite);
          const first = series[0];
          const minimum = Math.min(...series);
          const maximum = Math.max(...series);
          const unit = action.units?.[index] || '';
          const name = action.names?.[index] || `action_${index + 1}`;
          return `<div class="deployment-vector-item output"><strong title="${escapeAttr(name)}">${escapeHtml(name)}</strong><span>${escapeHtml(formatModelIoValue(first))}</span><small>${escapeHtml(`${formatModelIoValue(minimum)} ～ ${formatModelIoValue(maximum)}${unit ? ` ${unit}` : ''}`)}</small></div>`;
        }).join('')
        : `<div class="deployment-io-empty">${escapeHtml(t('deployNoActionOutput'))}</div>`;
      state.deploymentModelIoRenderKey = renderKey;
    }
    if (rebuildModelIoDom) state.deploymentModelIoRenderKey = renderKey;
  }

  function renderDeploymentLivePreview(livePreview, modelInput = null) {
    const grid = $('#deploymentCameraGrid');
    const meta = $('#deploymentLivePreviewMeta');
    if (!grid || !meta) return;
    if (state.deploymentOfflineReplay || state.deploymentOfflineResult) return;
    const liveState = livePreview?.state;
    const liveStateUpdated = rememberDeploymentLiveState(
      liveState,
      livePreview?.capturedMonotonicNs,
    );
    if (liveStateUpdated) renderCurrentDeploymentTrajectory();
    if (Array.isArray(liveState?.values)) {
      $('#deploymentModelIoPlaceholder')?.classList.add('hidden');
      $('#deploymentModelIo')?.classList.remove('hidden');
      $('#deploymentModelOutputSection')?.classList.remove('hidden');
      if (!state.deploymentSnapshot?.modelIo?.output) {
        $('#deploymentOutputMeta').textContent = t('deployObservationWithoutModel');
        $('#deploymentActionShape').textContent = '—';
      }
    }
    const liveCameras = Array.isArray(livePreview?.cameras) ? livePreview.cameras : [];
    const allowInferenceFallback = ['starting', 'dry_run', 'running'].includes(state.deploymentSnapshot?.state);
    const fallbackCameras = allowInferenceFallback && Array.isArray(modelInput?.cameras) ? modelInput.cameras : [];
    const cameras = liveCameras.length ? liveCameras : fallbackCameras;
    const captured = liveCameras.length ? livePreview?.capturedMonotonicNs : state.deploymentSnapshot?.modelIo?.capturedMonotonicNs;
    const renderKey = JSON.stringify([state.deploymentSessionId || '', captured || null, cameras.map((camera) => camera.key || camera.label || '')]);
    if (renderKey === state.deploymentPreviewRenderKey) return;
    state.deploymentPreviewRenderKey = renderKey;

    if (!cameras.length) {
      grid.innerHTML = `<div class="deployment-io-empty">${escapeHtml(t('deployWaitingLivePreview'))}</div>`;
      meta.textContent = livePreview?.error ? t('deployPreviewError', { error: livePreview.error }) : t('deployWaitingRobotObservation');
      return;
    }

    if (!state.deploymentSnapshot?.modelIo?.output) {
      $('#deploymentModelIoPlaceholder')?.classList.add('hidden');
      $('#deploymentModelIo')?.classList.remove('hidden');
      $('#deploymentModelOutputSection')?.classList.remove('hidden');
    }

    const signature = cameras.map((camera, index) => String(camera.key || camera.label || index));
    let cards = Array.from(grid.querySelectorAll('.deployment-camera-card'));
    const currentSignature = cards.map((card) => card.dataset.cameraKey || '');
    if (JSON.stringify(signature) !== JSON.stringify(currentSignature)) {
      grid.innerHTML = cameras.map((camera, index) => {
        const key = String(camera.key || camera.label || index);
        const label = camera.label || camera.key || t('deployImageInput');
        return `<figure class="deployment-camera-card" data-camera-key="${escapeAttr(key)}"><img alt="${escapeAttr(label)}"><figcaption><strong>${escapeHtml(label)}</strong><small></small></figcaption></figure>`;
      }).join('');
      cards = Array.from(grid.querySelectorAll('.deployment-camera-card'));
    }

    cameras.forEach((camera, index) => {
      const url = safeModelImageUrl(camera.dataUrl);
      if (!url) return;
      const card = cards[index];
      const imageElement = card?.querySelector('img');
      if (imageElement && imageElement.src !== url) imageElement.src = url;
      const size = camera.width && camera.height ? `${camera.width} × ${camera.height}` : 'JPEG';
      const sizeElement = card?.querySelector('small');
      if (sizeElement) sizeElement.textContent = size;
    });
    meta.textContent = liveCameras.length
      ? t('deployLivePreviewRate', { rate: Number(livePreview?.rateHz || 0).toFixed(1) })
      : t('deployInferenceFrameFallback');
  }

  function setDeploymentRecordingStatus(text, status = '') {
    const element = $('#deploymentRecordingStatus');
    if (!element) return;
    element.textContent = text;
    element.className = `deployment-record-status ${status}`.trim();
  }

  function renderDeploymentRecording(recording, snapshotState) {
    const checkbox = $('#deploymentRecordLive');
    if (checkbox) checkbox.disabled = snapshotState === 'running';
    if (!recording || ['idle', 'disabled'].includes(recording.status)) {
      setDeploymentRecordingStatus(t(checkbox?.checked ? 'deployRecordingEnabled' : 'deployRecordingIdle'));
      return;
    }
    if (recording.status === 'recording') {
      setDeploymentRecordingStatus(t('deployRecordingActive', { directory: recording.directory || '' }), 'active');
      return;
    }
    if (recording.status === 'finalizing') {
      setDeploymentRecordingStatus(t('deployRecordingFinalizing'), 'active');
      return;
    }
    if (recording.status === 'saved') {
      setDeploymentRecordingStatus(t('deployRecordingSaved', { path: recording.path || recording.directory || '' }));
      return;
    }
    setDeploymentRecordingStatus(t('deployRecordingFailed', { error: recording.error || 'unknown' }), 'error');
  }

  const deploymentTrajectoryColors = [
    '#2563eb', '#e11d48', '#059669', '#d97706', '#7c3aed', '#0891b2', '#db2777', '#4f46e5',
  ];

  function traceSmoothDeploymentPath(context, points) {
    if (!points.length) return;
    context.moveTo(points[0].x, points[0].y);
    if (points.length === 1) return;
    if (points.length === 2) {
      context.lineTo(points[1].x, points[1].y);
      return;
    }
    points.slice(0, -1).forEach((point, index) => {
      const previous = points[Math.max(0, index - 1)];
      const next = points[index + 1];
      const after = points[Math.min(points.length - 1, index + 2)];
      const minimumY = Math.min(point.y, next.y);
      const maximumY = Math.max(point.y, next.y);
      const clamp = (value, lower, upper) => Math.max(lower, Math.min(upper, value));
      const control1X = clamp(
        point.x + (next.x - previous.x) / 6,
        point.x,
        next.x,
      );
      const control2X = clamp(
        next.x - (after.x - point.x) / 6,
        point.x,
        next.x,
      );
      const control1Y = clamp(point.y + (next.y - previous.y) / 6, minimumY, maximumY);
      const control2Y = clamp(next.y - (after.y - point.y) / 6, minimumY, maximumY);
      context.bezierCurveTo(control1X, control1Y, control2X, control2Y, next.x, next.y);
    });
  }

  function deploymentTrajectoryGroups(action, width) {
    const names = Array.from({ length: width }, (_, index) => action.names?.[index] || `action_${index + 1}`);
    const indexes = (predicate) => names.map((name, index) => predicate(name.toLowerCase(), index) ? index : -1).filter((index) => index >= 0);
    const groups = [
      { id: 'left', label: t('deployLeftArm'), indexes: indexes((name) => name.includes('left') && !name.includes('gripper')) },
      { id: 'right', label: t('deployRightArm'), indexes: indexes((name) => name.includes('right') && !name.includes('gripper')) },
      { id: 'gripper', label: t('deployGripper'), indexes: indexes((name) => name.includes('gripper') || name.includes('effector')) },
      { id: 'all', label: t('filterAll'), indexes: Array.from({ length: width }, (_, index) => index) },
    ].filter((group) => group.indexes.length);
    return { names, groups };
  }

  function deploymentTrajectoryRate(history, runtimeTiming) {
    const configured = Number(
      runtimeTiming?.targetRateHz
      || state.deploymentSnapshot?.runtimeTiming?.targetRateHz,
    );
    if (Number.isFinite(configured) && configured > 0) return configured;
    const planned = Array.isArray(history?.planned) ? history.planned : [];
    const latestChunk = planned.reduce(
      (maximum, point) => Math.max(maximum, Number(point?.chunk) || 0),
      0,
    );
    const timestamps = planned
      .filter((point) => !latestChunk || Number(point?.chunk) === latestChunk)
      .map((point) => Number(point?.tNs))
      .filter(Number.isFinite)
      .sort((left, right) => left - right);
    const intervals = timestamps.slice(1)
      .map((value, index) => value - timestamps[index])
      .filter((value) => value > 0);
    if (intervals.length) {
      const period = intervals.sort((left, right) => left - right)[Math.floor(intervals.length / 2)];
      if (period > 0) return 1e9 / period;
    }
    return 30;
  }

  function deploymentMergedTrajectoryData(action, chunk, history, runtimeTiming) {
    const historyPoints = Array.isArray(history?.state) ? history.state : [];
    const pointsByTimestamp = new Map();
    historyPoints.concat(state.deploymentLiveStateHistory).forEach((point) => {
      const timestamp = Number(point?.tNs);
      if (Number.isFinite(timestamp) && Array.isArray(point?.values)) {
        pointsByTimestamp.set(timestamp, { tNs: timestamp, values: point.values.map(Number) });
      }
    });
    let actualPoints = Array.from(pointsByTimestamp.values())
      .sort((left, right) => left.tNs - right.tNs);
    const latest = actualPoints.length
      ? actualPoints[actualPoints.length - 1].tNs
      : Number(state.deploymentLiveStateCapturedNs);
    if (Number.isFinite(latest)) {
      const cutoff = latest - 10 * 1e9;
      actualPoints = actualPoints.filter((point) => point.tNs >= cutoff);
    }

    let actualRows = actualPoints.map((point) => point.values);
    let actualXValues = actualPoints.map((point) => (point.tNs - latest) / 1e9);
    const snapshotState = state.deploymentSnapshot?.robotState;
    if (!actualRows.length && Array.isArray(snapshotState?.values)) {
      actualRows = [snapshotState.values.map(Number)];
      actualXValues = [0];
    }

    const chunkWidth = chunk[0]?.length || 0;
    const stateWidth = actualRows[actualRows.length - 1]?.length || 0;
    const width = stateWidth || chunkWidth;
    const preferredNames = state.deploymentLiveStateNames.length
      ? state.deploymentLiveStateNames
      : (history?.stateNames || snapshotState?.names || action.names || []);
    const names = Array.from(
      { length: width },
      (_, index) => preferredNames[index] || action.names?.[index] || 'joint_' + (index + 1),
    );
    const units = Array.from(
      { length: width },
      (_, index) => state.deploymentLiveStateUnits[index]
        || history?.stateUnits?.[index]
        || snapshotState?.units?.[index]
        || action.units?.[index]
        || '',
    );

    const skipped = Math.min(
      chunk.length,
      Math.max(0, Number.parseInt(action?.skippedPrefixSteps, 10) || 0),
    );
    const configuredSteps = Number(state.deploymentSnapshot?.scheduler?.actionSteps);
    let futureChunk = chunk.slice(skipped);
    if (Number.isFinite(configuredSteps) && configuredSteps > 0) {
      futureChunk = futureChunk.slice(0, configuredSteps);
    }
    const actionNames = Array.isArray(action?.names) ? action.names : [];
    const actionIndexByName = new Map(actionNames.map((name, index) => [String(name), index]));
    const sameWidth = chunkWidth === width;
    const actionIndexes = names.map((name, index) => (
      actionIndexByName.has(String(name))
        ? actionIndexByName.get(String(name))
        : (sameWidth ? index : -1)
    ));
    const predictedRows = futureChunk.map((row) => actionIndexes.map((actionIndex) => (
      actionIndex >= 0 ? Number(row[actionIndex]) : Number.NaN
    )));
    const rateHz = deploymentTrajectoryRate(history, runtimeTiming);
    const predictedXValues = predictedRows.map((_, index) => (index + 1) / rateHz);

    return {
      actualRows,
      actualXValues,
      predictedRows,
      predictedXValues,
      names,
      units,
      width,
      rateHz,
      futureSeconds: predictedXValues.at(-1) || 0,
    };
  }

  function renderCurrentDeploymentTrajectory() {
    const action = state.deploymentSnapshot?.modelIo?.output?.action || {};
    const chunk = Array.isArray(action.chunk) ? action.chunk.filter(Array.isArray) : [];
    renderDeploymentActionTrajectory(
      action,
      chunk,
      state.deploymentSnapshot?.trajectoryHistory,
      state.deploymentSnapshot?.runtimeTiming,
    );
  }

  function renderDeploymentActionTrajectory(action, chunk, history = null, runtimeTiming = null) {
    const canvas = $('#deploymentActionTrajectory');
    const legend = $('#deploymentTrajectoryLegend');
    const groupContainer = $('#deploymentTrajectoryGroups');
    if (!canvas || !legend || !groupContainer) return;

    const rect = canvas.getBoundingClientRect();
    const cssWidth = Math.max(320, Math.floor(rect.width || 800));
    const cssHeight = Math.max(210, Math.floor(rect.height || 260));
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.floor(cssWidth * ratio) || canvas.height !== Math.floor(cssHeight * ratio)) {
      canvas.width = Math.floor(cssWidth * ratio);
      canvas.height = Math.floor(cssHeight * ratio);
    }
    const context = canvas.getContext('2d');
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, cssWidth, cssHeight);

    const data = deploymentMergedTrajectoryData(action, chunk, history, runtimeTiming);
    if (!data.width) {
      groupContainer.replaceChildren();
      legend.innerHTML = '<span>' + escapeHtml(t('deployWaitingJointState')) + '</span>';
      return;
    }

    const { names, groups } = deploymentTrajectoryGroups({ names: data.names }, data.width);
    if (!groups.some((group) => group.id === state.deploymentTrajectoryGroup)) {
      state.deploymentTrajectoryGroup = groups[0]?.id || 'all';
    }
    groupContainer.innerHTML = groups.map((group) =>
      '<button type="button" data-trajectory-group="' + escapeAttr(group.id)
      + '" class="' + (group.id === state.deploymentTrajectoryGroup ? 'active' : '')
      + '">' + escapeHtml(group.label) + '</button>'
    ).join('');
    const selected = groups.find((group) => group.id === state.deploymentTrajectoryGroup) || groups[0];
    const indexes = selected?.indexes || [];
    legend.innerHTML = indexes.map((index, colorIndex) =>
      '<span><i style="background:' + deploymentTrajectoryColors[colorIndex % deploymentTrajectoryColors.length]
      + '"></i>' + escapeHtml(names[index]) + '</span>'
    ).join('');

    const margin = { left: 48, right: 18, top: 22, bottom: 34 };
    const plotWidth = cssWidth - margin.left - margin.right;
    const plotHeight = cssHeight - margin.top - margin.bottom;
    const combinedRows = data.actualRows.concat(data.predictedRows);
    const perDimension = ($('#deploymentTrajectoryScale')?.value || 'shared') === 'per';
    const seriesStats = new Map(indexes.map((index) => {
      const values = combinedRows.map((row) => Number(row[index])).filter(Number.isFinite);
      return [index, {
        minimum: values.length ? Math.min(...values) : 0,
        maximum: values.length ? Math.max(...values) : 0,
      }];
    }));
    const sharedValues = indexes.flatMap((index) => (
      combinedRows.map((row) => Number(row[index])).filter(Number.isFinite)
    ));
    let minimum = perDimension ? 0 : Math.min(...sharedValues);
    let maximum = perDimension ? 1 : Math.max(...sharedValues);
    if (!Number.isFinite(minimum) || !Number.isFinite(maximum)) {
      minimum = perDimension ? 0 : -1;
      maximum = 1;
    }
    const selectedUnits = new Set(
      indexes.map((index) => String(data.units[index] || '').trim()).filter(Boolean),
    );
    const percentageScale = !perDimension
      && selectedUnits.size === 1
      && selectedUnits.has('%');
    const radianScale = !perDimension
      && selectedUnits.size === 1
      && selectedUnits.has('rad');
    if (percentageScale) {
      minimum = 0;
      maximum = 100;
    } else if (!perDimension && minimum === maximum) {
      const delta = radianScale ? 0.25 : Math.max(0.1, Math.abs(minimum) * 0.1);
      minimum -= delta;
      maximum += delta;
    } else if (!perDimension && radianScale && maximum - minimum < 0.5) {
      const center = (minimum + maximum) / 2;
      minimum = center - 0.25;
      maximum = center + 0.25;
    } else if (!perDimension) {
      const padding = (maximum - minimum) * 0.1;
      minimum -= padding;
      maximum += padding;
    }

    const xMinimum = -10;
    const xMaximum = Math.max(0.5, data.futureSeconds);
    const x = (seconds) => margin.left
      + (seconds - xMinimum) / (xMaximum - xMinimum) * plotWidth;
    const y = (value) => margin.top
      + (maximum - value) / (maximum - minimum) * plotHeight;
    const currentX = x(0);

    context.fillStyle = 'rgba(37, 99, 235, 0.035)';
    context.fillRect(currentX, margin.top, cssWidth - margin.right - currentX, plotHeight);
    context.font = '9px ui-monospace, SFMono-Regular, Menlo, monospace';
    context.lineWidth = 1;
    for (let tick = 0; tick <= 4; tick += 1) {
      const yy = margin.top + tick / 4 * plotHeight;
      const value = maximum - tick / 4 * (maximum - minimum);
      context.strokeStyle = '#e5eaf1';
      context.setLineDash([]);
      context.beginPath();
      context.moveTo(margin.left, yy);
      context.lineTo(cssWidth - margin.right, yy);
      context.stroke();
      context.fillStyle = '#64748b';
      context.textAlign = 'right';
      context.fillText(
        perDimension ? Math.round(value * 100) + '%' : formatModelIoValue(value),
        margin.left - 7,
        yy + 3,
      );
    }
    if (!perDimension && minimum < 0 && maximum > 0) {
      context.strokeStyle = '#cbd5e1';
      context.setLineDash([3, 4]);
      context.beginPath();
      context.moveTo(margin.left, y(0));
      context.lineTo(cssWidth - margin.right, y(0));
      context.stroke();
    }
    for (let tick = 0; tick <= 5; tick += 1) {
      const seconds = xMinimum + tick / 5 * (xMaximum - xMinimum);
      const xx = x(seconds);
      context.strokeStyle = '#eef2f7';
      context.setLineDash([]);
      context.beginPath();
      context.moveTo(xx, margin.top);
      context.lineTo(xx, margin.top + plotHeight);
      context.stroke();
      context.fillStyle = '#94a3b8';
      context.textAlign = 'center';
      const label = Math.abs(seconds) < 0.05
        ? t('deployNow')
        : (seconds > 0 ? '+' : '') + seconds.toFixed(1) + 's';
      context.fillText(label, xx, cssHeight - 13);
    }

    context.strokeStyle = '#64748b';
    context.lineWidth = 1.2;
    context.setLineDash([3, 4]);
    context.beginPath();
    context.moveTo(currentX, margin.top);
    context.lineTo(currentX, margin.top + plotHeight);
    context.stroke();
    context.setLineDash([]);
    context.fillStyle = '#475569';
    context.textAlign = 'center';
    context.fillText(t('deployNow'), currentX, 12);

    const drawSeries = (rows, xValues, index, color, dashed, anchorValue = null) => {
      const stats = seriesStats.get(index);
      const plotValue = (value) => {
        if (!perDimension) return value;
        if (!stats || stats.minimum === stats.maximum) return 0.5;
        return (value - stats.minimum) / (stats.maximum - stats.minimum);
      };
      const values = rows.map((row) => Number(row[index]));
      const drawValues = anchorValue === null ? values : [Number(anchorValue)].concat(values);
      const drawXValues = anchorValue === null ? xValues : [0].concat(xValues);
      context.strokeStyle = color;
      context.lineWidth = dashed ? 2 : 2.25;
      context.lineJoin = 'round';
      context.lineCap = 'round';
      context.setLineDash(dashed ? [7, 5] : []);
      context.globalAlpha = dashed ? 0.82 : 0.98;
      context.beginPath();
      let segment = [];
      const flush = () => {
        traceSmoothDeploymentPath(context, segment);
        segment = [];
      };
      drawValues.forEach((value, pointIndex) => {
        if (!Number.isFinite(value)) {
          flush();
          return;
        }
        segment.push({
          x: x(drawXValues[pointIndex]),
          y: y(plotValue(value)),
        });
      });
      flush();
      context.stroke();
      context.globalAlpha = 1;
      context.setLineDash([]);
    };

    indexes.forEach((index, colorIndex) => {
      const color = deploymentTrajectoryColors[colorIndex % deploymentTrajectoryColors.length];
      drawSeries(data.actualRows, data.actualXValues, index, color, false);
      const latestActual = Number(data.actualRows.at(-1)?.[index]);
      drawSeries(
        data.predictedRows,
        data.predictedXValues,
        index,
        color,
        true,
        Number.isFinite(latestActual) ? latestActual : null,
      );
    });

    context.fillStyle = '#64748b';
    context.textAlign = 'center';
    const horizon = data.futureSeconds > 0 ? data.futureSeconds.toFixed(2) : '0.00';
    context.fillText(
      t('deployTrajectoryTimeline', { horizon })
        + (perDimension ? ' · ' + t('deployPerDimensionScale') : ''),
      margin.left + plotWidth / 2,
      cssHeight - 2,
    );
  }

  function onDeploymentTrajectoryGroup(event) {
    const button = event.target.closest('[data-trajectory-group]');
    if (!button) return;
    state.deploymentTrajectoryGroup = button.dataset.trajectoryGroup;
    const modelIo = state.deploymentSnapshot?.modelIo;
    const action = modelIo?.output?.action || {};
    const chunk = Array.isArray(action.chunk) ? action.chunk.filter(Array.isArray) : [];
    renderDeploymentActionTrajectory(
      action,
      chunk,
      state.deploymentSnapshot?.trajectoryHistory,
      state.deploymentSnapshot?.runtimeTiming,
    );
  }

  function bindLanguage() {
    const select = $('#langSelect');
    if (!select || select.dataset.bound === '1') return;
    select.dataset.bound = '1';
    if (!window.EmbodyI18n) {
      console.error('[Embodit] i18n failed to load; language switch will not work');
    }
    select.value = window.EmbodyI18n?.getLang?.() || 'zh';
    select.addEventListener('change', () => {
      if (!window.EmbodyI18n) {
        showToast('Language pack failed to load. Please hard-refresh the page.', true);
        return;
      }
      window.EmbodyI18n.setLang(select.value);
    });
    window.addEventListener('embody:langchange', () => refreshLocalizedUi());
  }

  function refreshLocalizedUi() {
    browser.localize();
    serverStatus($('#serverStatus span').dataset.i18n);
    renderQuarantineReasonOptions();
    if (state.dataset) {
      renderSummary();
      renderEpisodeList();
      if (Number.isInteger(state.currentEpisode)) {
        renderEpisodeHeader();
        renderLabelPanel();
        renderQcInlineEvidence();
        drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
      }
      const toggle = $('#headerToggle');
      if (toggle) {
        const collapsed = document.body.classList.contains('header-collapsed');
        toggle.title = collapsed ? t('expandHeader') : t('collapseHeader');
        toggle.setAttribute('aria-label', toggle.title);
      }
    }
    operations.localize();
    qcWorkspace.localize();
    renderHostCheck();
    try {
      if (state.deploymentSnapshot) {
        state.deploymentModelIoRenderKey = null;
        renderDeploymentSnapshot(state.deploymentSnapshot);
      }
      else {
        showDeploymentTargets();
        setDeploymentComponentStatus('#deploymentRobotStatus', 'idle', t('deployConnectionUnchecked'));
        setDeploymentComponentStatus('#deploymentModelStatus', 'idle', t('deployNotStarted'));
      }
      const offlineMetadata = deploymentOfflineMetadata();
      if (offlineMetadata) {
        renderDeploymentOfflineEpisodeOptions(offlineMetadata);
        syncDeploymentOfflineFrame();
      }
      if (state.deploymentOfflineResult) {
        renderDeploymentOfflineResult(state.deploymentOfflineResult);
        const action = state.deploymentOfflineResult.action || {};
        $('#deploymentOfflineHint').textContent = t('deployOfflineCompared', {
          steps: action.comparedHorizon || 0,
          dimensions: action.names?.length || 0,
        });
      }
      if (state.deploymentOfflineReplay) {
        renderDeploymentOfflineReplay();
        pauseDeploymentOfflineReplay();
        $('#deploymentOfflineHint').textContent = t('deployOfflineReplayReady', {
          episode: state.deploymentOfflineReplay.episode.episodeIndex,
          frames: state.deploymentOfflineReplay.totalFrames,
          fps: formatModelIoValue(state.deploymentOfflineReplay.fps),
        });
      }
    } catch {}
  }

  function bindReview() {
    $('#changeDataset').addEventListener('click', () => {
      pauseAll();
      state.pendingAutoPlay = false;
      state.qcPlaybackToken++;
      signals.cancel();
      releaseVideos();
      $('#review').classList.add('hidden');
      $('#chooser').classList.remove('hidden');
      onLeaveReview();
    });
    $('#search').addEventListener('input', applyFilters);
    $('#stateFilter').addEventListener('change', applyFilters);
    $('#undoDecision').addEventListener('click', undoDecision);
    $('#episodePager').addEventListener('click', event => {
      const button = event.target.closest('[data-page]');
      if (button) {
        renderEpisodeList(Number(button.dataset.page));
        $('#episodeList').scrollTop = 0;
      }
    });
    $('#episodeList').addEventListener('click', (event) => {
      const button = event.target.closest('[data-episode]');
      if (button) selectEpisode(Number(button.dataset.episode));
    });
    $('#playPause').addEventListener('click', togglePlay);
    $('#timeline').addEventListener('pointerdown', beginTimelineSeek);
    $('#timeline').addEventListener('input', onTimelineInput);
    $('#timeline').addEventListener('change', endTimelineSeek);
    $('#timeline').addEventListener('pointerup', endTimelineSeek);
    $('#timeline').addEventListener('pointercancel', endTimelineSeek);
    $('#previousEpisode').addEventListener('click', () => moveEpisode(-1));
    $('#nextEpisode').addEventListener('click', () => moveEpisode(1));
    $('#quarantineReason')?.addEventListener('change', updateCurrentQuarantineReason);
    $('#saveProgress').addEventListener('click', saveProgress);
    $('#loadProgress').addEventListener('click', loadProgress);
    $('#createDataset').addEventListener('click', createDataset);
    $('#saveEpisodeLabel')?.addEventListener('click', saveEpisodeLabel);
    $('#intervalBreakpoint')?.addEventListener('click', addIntervalBreakpoint);
    $('#undoBreakpoint')?.addEventListener('click', undoIntervalBreakpoint);
    $('#clearBreakpoints')?.addEventListener('click', clearIntervalBreakpoints);
    $('#saveTaggedIntervals')?.addEventListener('click', saveTaggedIntervals);
    $('#draftIntervalList')?.addEventListener('input', (event) => {
      const row = event.target.closest('[data-draft-start]');
      if (!row) return;
      captureDraftMetaFromDom();
    });
    $('#breakpointChips')?.addEventListener('click', (event) => {
      const button = event.target.closest('[data-remove-bp]');
      if (!button) return;
      removeIntervalBreakpoint(Number(button.dataset.removeBp));
    });
    $('#intervalList')?.addEventListener('click', (event) => {
      const button = event.target.closest('[data-delete-interval]');
      if (!button) return;
      const start = Number(button.dataset.start);
      const end = Number(button.dataset.end);
      deleteIntervalLabel(start, end);
    });
    $('#trajSelectAll')?.addEventListener('click', () => setAllTrajDims(true));
    $('#trajSelectNone')?.addEventListener('click', () => setAllTrajDims(false));
    $('#trajSelectFirst')?.addEventListener('click', () => setFirstTrajDims(6));
    $$('input[name="trajScale"]').forEach((input) => {
      input.addEventListener('change', () => {
        if (!input.checked) return;
        state.trajScaleMode = input.value === 'per' ? 'per' : 'shared';
        drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
      });
    });
    $('#trajDimToggles')?.addEventListener('change', (event) => {
      const input = event.target.closest('input[data-traj-dim]');
      if (!input || !Array.isArray(state.trajVisible)) return;
      const index = Number(input.dataset.trajDim);
      if (!Number.isInteger(index)) return;
      state.trajVisible[index] = input.checked;
      input.closest('.traj-dim-toggle')?.classList.toggle('off', !input.checked);
      drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
    });
    $$('#workspaceTabs [data-mode]').forEach((button) => {
      button.addEventListener('click', () => setWorkspaceMode(button.dataset.mode));
    });
    // Keep the saved review mode intact until a dataset is actually opened.
    $$('[data-state]').forEach((button) => button.addEventListener('click', () => setDecision(button.dataset.state)));
    $$('[data-bulk]').forEach((button) => button.addEventListener('click', () => bulkSet(button.dataset.bulk)));
    document.addEventListener('keydown', onKeyDown);
  }

  function setWorkspaceMode(mode) {
    if (mode === 'convert' || mode === 'merge') {
      if (!state.dataset) return showToast(t(mode === 'convert' ? 'needConvertDataset' : 'needMergeDataset'), true);
      if (mode === 'convert') openConvertDialog(state.dataset.path, state.dataset.format || null);
      else openMergeDialog(state.dataset.path);
      return;
    }
    applyWorkspaceMode(['annotate', 'filter'].includes(mode) ? mode : 'browse');
  }

  function applyWorkspaceMode(next) {
    state.workspaceMode = next;
    document.body.classList.remove('mode-browse', 'mode-annotate', 'mode-filter', 'mode-convert');
    document.body.classList.add(`mode-${next}`);
    $$('#workspaceTabs [data-mode]').forEach((button) => {
      button.classList.toggle('active', button.dataset.mode === next);
    });
    if (next === 'annotate') {
      try { renderLabelPanel(); } catch {}
    }
    if (next === 'browse' || next === 'annotate' || next === 'filter') {
      // Canvas may have been 0-sized while hidden; redraw after mode switch.
      requestAnimationFrame(() => {
        drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
      });
    }
    if (next === 'filter') renderQcInlineEvidence();
    try { localStorage.setItem('embody-workspace-mode', next); } catch {}
  }

  const signals = latestRequest();
  const datasetRead = latestRequest();

  function updateLabels(doc) {
    state.labels = window.EmbodyReview.indexLabels(doc.labels || []);
    state.labelsPath = doc.path || null;
  }

  async function openDataset(path) {
    const request = datasetRead.start();
    setBusy(true, t('readingMeta'), path);
    try {
      const dataset = await api('/api/inspect', {
        method: 'POST', body: JSON.stringify({ dataset: path }), signal: request.signal,
      });
      if (!request.current()) return;
      if (!dataset.episodes?.length) throw new Error(t('emptyDataset'));
      let labels = {};
      try {
        labels = await api('/api/labels/load', {
          method: 'POST', body: JSON.stringify({ dataset: dataset.path }), signal: request.signal,
        });
      } catch (error) {
        if (!request.current()) return;
        showToast(t('labelLoadError', { msg: error.message }), true);
      }
      if (!request.current()) return;
      resetQcVisualization();
      state.dataset = dataset;
      state.episodeByIndex = new Map(dataset.episodes.map(episode => [episode.episodeIndex, episode]));
      state.currentEpisode = null;
      state.progressPath = '';
      state.states = normalizeStates(loadLocalStates(dataset.path));
      state.quarantineReasons = normalizeQuarantineReasons(loadLocalQuarantineReasons(dataset.path));
      state.review = window.EmbodyReview.createReview(dataset.episodes, getState);
      updateLabels(labels);
      $('#search').value = '';
      $('#stateFilter').value = 'all';
      $('#episodeList').scrollTop = 0;
      setLastEdit(null);
      $('#datasetName').textContent = `${dataset.name} · ${dataset.formatLabel || dataset.format || ''}`;
      $('#datasetPath').textContent = dataset.path;
      $('#chooser').classList.add('hidden');
      $('#review').classList.remove('hidden');
      onEnterReview();
      let mode;
      try { mode = localStorage.getItem('embody-workspace-mode'); } catch {}
      applyWorkspaceMode(['annotate', 'filter'].includes(mode) ? mode : 'browse');
      renderSummary();
      renderEpisodeList();
      selectEpisode(dataset.episodes[0].episodeIndex);
      loadLatestQcVisualization().catch(error => showToast(error.message, true));
    } catch (error) {
      if (request.current()) showToast(error.message, true);
    } finally {
      if (request.current()) setBusy(false);
    }
  }

  function formatTotalDuration(frames, fps) {
    if (!frames || !fps) return null;
    const seconds = frames / fps;
    if (seconds < 90) return `${Math.round(seconds)} s`;
    if (seconds < 5400) return `${(seconds / 60).toFixed(1)} min`;
    return `${(seconds / 3600).toFixed(1)} h`;
  }

  function renderSummary() {
    const { counts, sortedTasks } = state.review;
    const reviewed = counts.pass + counts.quarantine;
    const percent = state.dataset.totalEpisodes ? Math.round(reviewed / state.dataset.totalEpisodes * 100) : 0;
    const cameras = state.dataset.videoKeys || [];
    const stats = state.labels;
    const features = state.dataset.features || {};

    const shownTasks = sortedTasks.slice(0, 3);
    const tasksCell = shownTasks.length
      ? `<div class="summary-tags" data-tip="${escapeAttr(sortedTasks.slice(0, 20).map(([task, n]) => `${task} × ${n}`).join('\n'))}"><span>${escapeHtml(t('topTasksLabel'))}</span><div class="summary-tag-list">${shownTasks.map(([task, n]) => `<em class="summary-tag summary-task">${escapeHtml(task)}${sortedTasks.length > 1 ? ` × ${n}` : ''}</em>`).join('')}${sortedTasks.length > shownTasks.length ? `<em class="summary-tag muted">${escapeHtml(t('moreTasks', { n: sortedTasks.length }))}</em>` : ''}</div></div>`
      : '';

    // action / state dimensionality with joint names on hover.
    const dimOf = (key) => (Array.isArray(features[key]?.shape)
      ? features[key].shape.reduce((a, b) => a * b, 1)
      : null);
    const actionDim = dimOf('action');
    const stateDim = dimOf('observation.state');
    const dimNames = [
      ...flattenFeatureNames(features.action?.names).map((name) => `action.${name}`),
      ...flattenFeatureNames(features['observation.state']?.names).map((name) => `state.${name}`),
    ];
    const dimsCell = (actionDim != null || stateDim != null)
      ? `<div${dimNames.length ? ` data-tip="${escapeAttr(dimNames.join('\n'))}"` : ''}><strong>${actionDim ?? '-'} / ${stateDim ?? '-'}</strong><span>${escapeHtml(t('dimsLabel'))}</span></div>`
      : '';

    // First camera resolution from feature shape [H, W, C].
    const camShape = cameras.map((key) => features[key]?.shape).find((shape) => Array.isArray(shape) && shape.length === 3);
    const resolution = camShape ? ` · ${camShape[1]}×${camShape[0]}` : '';

    const totalDuration = formatTotalDuration(state.dataset.totalFrames, state.dataset.fps);
    const fpsAssumed = state.dataset.extras?.fpsAssumed
      ? ` <b class="warn">${escapeHtml(t('fpsAssumedBadge'))}</b>`
      : '';
    const labelCell = stats.total
      ? `<div><strong>${stats.total}</strong><span>${escapeHtml(t('labelsCellSuffix', { m: stats.episodes }))}</span></div>`
      : `<div><strong>0</strong><span>${escapeHtml(t('labelsTotalLabel'))}</span></div>`;
    const tagsCell = stats.topTags.length
      ? `<div class="summary-tags"><span>${escapeHtml(t('topTagsLabel'))}</span><div class="summary-tag-list">${stats.topTags.map(([tag, n]) => `<em class="summary-tag">${escapeHtml(tag)} × ${n}</em>`).join('')}</div></div>`
      : '';
    $('#summary').innerHTML = `
      <div><strong>${state.dataset.totalEpisodes}</strong><span>${escapeHtml(t('episodes'))}</span></div>
      <div><strong>${Number(state.dataset.totalFrames || 0).toLocaleString()}</strong><span>${escapeHtml(t('frames'))}${totalDuration ? ` · ≈ ${escapeHtml(totalDuration)}` : ''}</span></div>
      <div><strong>${state.dataset.fps || '-'}</strong><span>FPS · ${escapeHtml(state.dataset.formatLabel || '')}${fpsAssumed}</span></div>
      <div${state.dataset.robotType ? ` data-tip="${escapeAttr(String(state.dataset.robotType))}"` : ''}><strong>${escapeHtml(String(state.dataset.robotType || '-'))}</strong><span>${escapeHtml(t('robotTypeLabel'))}</span></div>
      <div${cameras.length ? ` data-tip="${escapeAttr(cameras.map((key) => `${key}${Array.isArray(features[key]?.shape) && features[key].shape.length === 3 ? ` (${features[key].shape[1]}×${features[key].shape[0]})` : ''}`).join('\n'))}"` : ''}><strong>${cameras.length}</strong><span>${escapeHtml(t('camerasLabel'))}${resolution}${cameras.length ? ` · ${escapeHtml(cameras.slice(0, 2).join(', '))}${cameras.length > 2 ? '…' : ''}` : ''}</span></div>
      ${dimsCell}
      <div class="good"><strong>${counts.pass}</strong><span>${escapeHtml(t('pass'))}</span></div>
      <div class="bad"><strong>${counts.quarantine}</strong><span>${escapeHtml(t('quarantine'))}</span></div>
      <div><strong>${counts.review}</strong><span>${escapeHtml(t('review'))}</span></div>
      <div class="review-progress"><span>${escapeHtml(t('reviewProgress'))} ${percent}%</span><div><i style="width:${percent}%"></i></div></div>
      ${labelCell}
      ${tagsCell}
      ${tasksCell}`;
  }

  function episodeLabelSummary(episodeIndex, labelsByEpisode) {
    const labels = labelsByEpisode.get(episodeIndex);
    if (!labels?.length) return null;
    const episodeLevel = labels.find((item) => item.target === 'episode');
    const intervals = labels.filter((item) => item.target === 'interval').length;
    const tags = [...new Set(labels.flatMap((item) => item.tags || []))];
    const parts = [t('episodeLabeledBadge')];
    if (episodeLevel?.quality_score != null) parts.push(`${t('qualityShort')} ${episodeLevel.quality_score}`);
    if (episodeLevel?.success === true) parts.push(t('successYes'));
    if (episodeLevel?.success === false) parts.push(t('successNo'));
    if (intervals) parts.push(t('intervalsBadge', { n: intervals }));
    return { text: parts.join(' · '), tags, success: episodeLevel?.success };
  }

  function syncNavigation() {
    $('#previousEpisode').disabled = state.review.adjacent(state.currentEpisode, -1) == null;
    $('#nextEpisode').disabled = state.review.adjacent(state.currentEpisode, 1) == null;
  }

  function renderEpisodeList(page) {
    const view = state.review.view(page);
    window.EmbodyUtils.renderPager($('#episodePager'), view, t);
    $('#bulkScope').textContent = t('bulkScope', { n: view.total });
    $$('[data-bulk]').forEach(button => { button.disabled = !view.total; });
    syncNavigation();
    const labelsByEpisode = state.labels.byEpisode;
    $('#episodeList').innerHTML = view.items.map(episode => {
      const decision = getState(episode.episodeIndex);
      const cssDecision = decision === 'pass' ? 'keep' : decision === 'quarantine' ? 'exclude' : 'pending';
      const selected = state.currentEpisode === episode.episodeIndex ? ' selected' : '';
      const task = episode.tasks?.join('\n') || t('noTask');
      const labelInfo = episodeLabelSummary(episode.episodeIndex, labelsByEpisode);
      const labelLine = labelInfo
        ? `<span class="episode-labels ${labelInfo.success === false ? 'bad' : ''}" data-tip="${escapeAttr([labelInfo.text, ...labelInfo.tags].join('\n'))}">${escapeHtml(labelInfo.text)}${labelInfo.tags.length ? ` · ${escapeHtml(labelInfo.tags.slice(0, 3).join(', '))}${labelInfo.tags.length > 3 ? '…' : ''}` : ''}</span>`
        : '';
      const qc = state.qcOverviewByEpisode.get(episode.episodeIndex);
      const qcLine = qc
        ? `<span class="episode-qc ${escapeAttr(qc.integrityStatus || '')}">${escapeHtml(t('qcInlineTitle'))} · ${Number(qc.usableRatio || 0).toFixed(0)}% · ${Number(qc.findingCount || 0)} ${escapeHtml(t('qcFindings'))}</span>`
        : '';
      const quarantineReason = decision === 'quarantine' ? getQuarantineReason(episode.episodeIndex) : '';
      const quarantineReasonLine = quarantineReason
        ? `<span class="episode-quarantine-reason">${escapeHtml(t('quarantineReasonPrefix', { reason: quarantineReasonLabel(quarantineReason) }))}</span>`
        : '';
      return `<button class="episode ${cssDecision}${selected}" data-episode="${episode.episodeIndex}">
        <span class="episode-row"><strong>Episode ${episode.episodeIndex}</strong><i class="state-dot"></i></span>
        <span class="episode-task" data-tip="${escapeAttr(task)}">${escapeHtml(task.replace(/\n/g, ', '))}</span>
        <span class="episode-meta">${episode.length} ${escapeHtml(t('framesUnit'))} · ${formatTime(episode.duration)}</span>
        ${labelLine}
        ${qcLine}
        ${quarantineReasonLine}
      </button>`;
    }).join('') || `<div class="empty">${escapeHtml(t('noMatchingEpisode'))}</div>`;
    loadQcEpisodeOverview(view.items);
  }

  function selectEpisode(index) {
    if (!state.episodeByIndex.has(index)) return;
    pauseAll();
    state.trajectory = null;
    state.trajectoryEpisode = null;
    trajLayer.key = '';
    state.timelineDragging = false;
    state.resumeAfterSeek = false;
    setEpisodeReady(false, t('bufferingEpisode'));
    const previousIndex = state.currentEpisode;
    state.currentEpisode = index;
    state.pendingAutoPlay = true;
    state.breakpoints = [];
    state.draftIntervalMeta = {};
    state.trajVisible = null;
    state.qcActiveFindingId = null;
    state.qcPlaybackEnd = null;
    state.qcPlaybackToken += 1;
    const episode = currentEpisode();
    updateEpisodeSelection(previousIndex, index);
    renderEpisodeHeader();
    renderVideosOptimized(episode);
    loadEpisodeSignals(episode);
    loadQcInlineEvidence(index).catch(() => {});
    try { renderLabelPanel(); } catch (error) { console.error(error); }
  }

  function updateEpisodeSelection(previousIndex, nextIndex) {
    if (Number.isInteger(previousIndex)) {
      $('#episodeList').querySelector(`[data-episode="${previousIndex}"]`)?.classList.remove('selected');
    }
    const previousPage = state.review.view().page;
    state.review.reveal(nextIndex);
    if (state.review.view().page !== previousPage) renderEpisodeList();
    syncNavigation();
    const nextButton = $('#episodeList').querySelector(`[data-episode="${nextIndex}"]`);
    nextButton?.classList.add('selected');
    if (nextButton && !isElementVisibleInList(nextButton, $('#episodeList'))) {
      const list = $('#episodeList');
      const item = nextButton.getBoundingClientRect();
      const box = list.getBoundingClientRect();
      list.scrollTop += item.top < box.top ? item.top - box.top : item.bottom - box.bottom;
    }
  }

  function isElementVisibleInList(element, container) {
    const item = element.getBoundingClientRect();
    const list = container.getBoundingClientRect();
    return item.top >= list.top && item.bottom <= list.bottom;
  }

  function episodePrompt(episode) {
    if (!episode) return '';
    return episode.extras?.prompt || episode.tasks?.filter(Boolean).join(' · ') || state.dataset?.extras?.prompt || '';
  }

  function renderEpisodeHeader() {
    const episode = currentEpisode();
    if (!episode) return;
    const decision = getState(episode.episodeIndex);
    const prompt = episodePrompt(episode) || t('noTask');
    const labelInfo = episodeLabelSummary(episode.episodeIndex, state.labels.byEpisode);
    const labelFacts = labelInfo
      ? `<span class="label-fact ${labelInfo.success === false ? 'warning' : ''}" data-tip="${escapeAttr([labelInfo.text, ...labelInfo.tags].join('\n'))}">${escapeHtml(labelInfo.text)}</span>${labelInfo.tags.slice(0, 4).map((tag) => `<span class="label-fact-tag">${escapeHtml(tag)}</span>`).join('')}${labelInfo.tags.length > 4 ? `<span class="label-fact-tag" data-tip="${escapeAttr(labelInfo.tags.slice(4).join('\n'))}">+${labelInfo.tags.length - 4}</span>` : ''}`
      : '';
    const qc = state.qcOverviewByEpisode.get(episode.episodeIndex);
    const qcFact = qc
      ? `<span class="label-fact ${qc.integrityStatus === 'invalid' ? 'warning' : ''}">${escapeHtml(t('qcInlineTitle'))} ${Number(qc.usableRatio || 0).toFixed(0)}% · ${Number(qc.findingCount || 0)} ${escapeHtml(t('qcFindings'))}</span>`
      : '';
    const quarantineReason = decision === 'quarantine' ? getQuarantineReason(episode.episodeIndex) : '';
    const quarantineReasonFact = quarantineReason
      ? `<span class="label-fact warning">${escapeHtml(t('quarantineReasonPrefix', { reason: quarantineReasonLabel(quarantineReason) }))}</span>`
      : '';
    $('#episodeHeader').innerHTML = `
      <div>
        <h3>Episode ${episode.episodeIndex}</h3>
        <p class="episode-prompt-line" data-tip="${escapeAttr(prompt)}"><span class="prompt-kicker">${escapeHtml(t('promptLabel'))}</span> ${escapeHtml(prompt)}</p>
      </div>
      <div class="episode-facts">
        <span>${episode.length} ${escapeHtml(t('framesUnit'))}</span><span>${formatTime(episode.duration)}</span>
        <span>${escapeHtml(t('platformId'))} ${escapeHtml(episode.platformEpisodeId || episode.extras?.mcapName || '-')}</span>
        ${labelFacts}
        ${qcFact}
        ${quarantineReasonFact}
        <span class="decision-tag ${decision === 'pass' ? 'keep' : decision === 'quarantine' ? 'exclude' : 'pending'}">${stateLabel(decision)}</span>
      </div>`;
    syncDecisionBar(decision);
  }

  async function loadEpisodeSignals(episode) {
    if (!episode || !state.dataset) return;
    const request = signals.start();
    const episodeIndex = episode.episodeIndex;
    $('#trajMeta').textContent = t('trajLoading');
    $('#trajDimToggles') && ($('#trajDimToggles').innerHTML = '');
    $('#trajReadout') && ($('#trajReadout').textContent = '');
    drawTrajectory(null, 0);
    try {
      const result = await api(`/api/timeseries?dataset=${encodeURIComponent(state.dataset.path)}&episode=${episodeIndex}&maxPoints=1200`, { signal: request.signal });
      if (!request.current()) return;
      const series = result.series || {};
      const eefKeys = Object.keys(series).filter((key) => key.startsWith('eef.'));
      let action = series.action || null;
      let sourceKey = action ? 'action' : null;
      if (!action) {
        const candidates = ['observation.state', ...Object.keys(series).filter((key) => !key.startsWith('eef.'))];
        for (const key of candidates) {
          const rows = series[key];
          if (Array.isArray(rows) && rows.length && Array.isArray(rows[0]) && rows[0].length >= 2) {
            action = rows;
            sourceKey = key;
            break;
          }
        }
      }
      const eefSeries = eefKeys.map((key) => ({ key, rows: series[key] })).filter((item) => item.rows?.length);
      state.trajectory = {
        action,
        sourceKey,
        eefKeys: eefSeries.map((item) => item.rows),
        eefNames: eefSeries.map((item) => item.key),
        raw: series,
      };
      state.trajectoryEpisode = episodeIndex;
      const primary = pickActionMatrix(state.trajectory);
      const dims = Array.isArray(primary?.[0]) ? primary[0].length : (primary ? 1 : 0);
      const steps = primary?.length || 0;
      state.trajectory.names = resolveTrajectoryDimNames(dims, state.trajectory);
      ensureTrajVisibility(dims);
      renderTrajDimToggles();
      $('#trajMeta').textContent = steps
        ? t('trajMeta', { steps, dims, visible: state.trajVisible.filter(Boolean).length })
        : t('trajEmpty');
      drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
    } catch (error) {
      if (!request.current()) return;
      state.trajectory = null;
      state.trajVisible = null;
      state.trajectoryEpisode = episodeIndex;
      $('#trajMeta').textContent = `${t('trajEmpty')} (${error.message || 'error'})`;
      $('#trajDimToggles') && ($('#trajDimToggles').innerHTML = '');
      drawTrajectory(null, 0);
    }
  }

  const TRAJ_DIM_COLORS = [
    '#2563eb', '#ea580c', '#16a34a', '#db2777', '#7c3aed', '#0891b2',
    '#ca8a04', '#dc2626', '#4f46e5', '#059669', '#c026d3', '#0d9488',
    '#9333ea', '#b45309', '#0284c7', '#be123c',
  ];

  function flattenFeatureNames(raw) {
    if (raw == null) return [];
    if (typeof raw === 'string') {
      return raw.split(/[,|]/).map((part) => part.trim()).filter(Boolean);
    }
    if (Array.isArray(raw)) {
      if (raw.length === 1 && typeof raw[0] === 'string' && /[,|]/.test(raw[0])) {
        return flattenFeatureNames(raw[0]);
      }
      if (raw.length === 1 && Array.isArray(raw[0])) {
        return flattenFeatureNames(raw[0]);
      }
      if (raw.every((item) => typeof item === 'string' || typeof item === 'number')) {
        return raw.map((item) => String(item));
      }
      return raw.flat(Infinity).map((item) => String(item));
    }
    if (typeof raw === 'object') {
      const preferred = raw.motors || raw.names || raw.joints || raw.action || raw.state;
      if (preferred) return flattenFeatureNames(preferred);
      const firstArray = Object.values(raw).find((value) => Array.isArray(value) || typeof value === 'string');
      if (firstArray) return flattenFeatureNames(firstArray);
    }
    return [];
  }

  function resolveTrajectoryDimNames(dims, trajectory) {
    const features = state.dataset?.features || {};
    const sourceKey = trajectory?.sourceKey;
    let names = [];
    if (sourceKey && features[sourceKey]?.names != null) {
      names = flattenFeatureNames(features[sourceKey].names);
    } else if (features.action?.names != null) {
      names = flattenFeatureNames(features.action.names);
    } else if (features['observation.state']?.names != null) {
      names = flattenFeatureNames(features['observation.state'].names);
    } else if (trajectory?.eefNames?.length && !trajectory?.action?.length) {
      // Build names from eef streams × pose dims.
      const sample = trajectory.eefKeys?.[0]?.[0];
      const per = Array.isArray(sample) ? sample.length : 1;
      const pose = ['x', 'y', 'z', 'qx', 'qy', 'qz', 'qw', 'grip'];
      trajectory.eefNames.forEach((key) => {
        const short = String(key).replace(/^eef\./, '');
        for (let i = 0; i < per; i++) names.push(`${short}.${pose[i] || i}`);
      });
    }
    while (names.length < dims) names.push(`d${names.length}`);
    return names.slice(0, dims);
  }

  function pickActionMatrix(trajectory) {
    if (!trajectory) return null;
    if (trajectory.action?.length) return trajectory.action;
    if (trajectory.eefKeys?.length) {
      const streams = trajectory.eefKeys.filter((rows) => rows?.length);
      if (!streams.length) return null;
      if (streams.length === 1) return streams[0];
      const len = Math.min(...streams.map((rows) => rows.length));
      const out = [];
      for (let i = 0; i < len; i++) {
        const row = [];
        streams.forEach((rows) => {
          const sample = rows[i];
          if (Array.isArray(sample)) row.push(...sample.map((v) => Number(v) || 0));
          else row.push(Number(sample) || 0);
        });
        out.push(row);
      }
      return out;
    }
    return null;
  }

  function ensureTrajVisibility(dims) {
    if (!Number.isInteger(dims) || dims <= 0) {
      state.trajVisible = [];
      return;
    }
    if (!Array.isArray(state.trajVisible) || state.trajVisible.length !== dims) {
      const keep = Math.min(dims, 6);
      state.trajVisible = Array.from({ length: dims }, (_, index) => index < keep);
    }
  }

  function setAllTrajDims(visible) {
    if (!Array.isArray(state.trajVisible)) return;
    state.trajVisible = state.trajVisible.map(() => Boolean(visible));
    renderTrajDimToggles();
    drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
  }

  function setFirstTrajDims(count) {
    if (!Array.isArray(state.trajVisible)) return;
    state.trajVisible = state.trajVisible.map((_, index) => index < count);
    renderTrajDimToggles();
    drawTrajectory(state.trajectory, Number($('#timeline').value) || 0);
  }

  function renderTrajDimToggles() {
    const host = $('#trajDimToggles');
    if (!host) return;
    const names = state.trajectory?.names || [];
    const dims = names.length || (Array.isArray(state.trajVisible) ? state.trajVisible.length : 0);
    if (!dims) {
      host.innerHTML = '';
      return;
    }
    ensureTrajVisibility(dims);
    host.innerHTML = Array.from({ length: dims }, (_, index) => {
      const checked = state.trajVisible[index] ? 'checked' : '';
      const off = state.trajVisible[index] ? '' : ' off';
      const color = TRAJ_DIM_COLORS[index % TRAJ_DIM_COLORS.length];
      const name = names[index] || `d${index}`;
      return `<label class="traj-dim-toggle${off}" title="${escapeAttr(name)}">
        <input type="checkbox" data-traj-dim="${index}" ${checked}>
        <i class="swatch" style="background:${color}"></i>
        <span class="dim-name">${escapeHtml(name)}</span>
      </label>`;
    }).join('');
    const visible = state.trajVisible.filter(Boolean).length;
    const steps = pickActionMatrix(state.trajectory)?.length || 0;
    if (steps) $('#trajMeta').textContent = t('trajMeta', { steps, dims, visible });
  }

  function sampleMatrixValue(rows, index, dim) {
    const sample = rows[index];
    if (Array.isArray(sample)) return Number(sample[dim]) || 0;
    return Number(sample) || 0;
  }

  // Layered trajectory rendering: the static layer (background, grid, curves,
  // axes) is cached on an offscreen canvas and only the playhead + markers are
  // redrawn per animation frame.
  const trajLayer = { key: '', canvas: null, meta: null };

  function trajLayerKey(trajectory, width, height, duration) {
    const visibleBits = (state.trajVisible || []).map((v) => (v ? 1 : 0)).join('');
    return [
      state.trajectoryEpisode,
      trajectory?.sourceKey || '',
      pickActionMatrix(trajectory)?.length || 0,
      visibleBits,
      state.trajScaleMode,
      width,
      height,
      duration.toFixed(3),
    ].join('|');
  }

  function buildTrajLayer(trajectory, width, height, duration) {
    const offscreen = document.createElement('canvas');
    offscreen.width = width;
    offscreen.height = height;
    const ctx = offscreen.getContext('2d');
    ctx.fillStyle = '#f8fafc';
    ctx.fillRect(0, 0, width, height);

    const matrix = pickActionMatrix(trajectory);
    const rows = downsampleSeries(matrix, 600);
    const dims = Array.isArray(rows[0]) ? rows[0].length : 1;
    const names = (trajectory?.names?.length === dims)
      ? trajectory.names
      : resolveTrajectoryDimNames(dims, trajectory);
    ensureTrajVisibility(dims);
    const visible = [];
    for (let d = 0; d < dims; d++) if (state.trajVisible[d]) visible.push(d);
    const n = rows.length;
    const padL = 48;
    const padR = 14;
    const padT = 14;
    const padB = 28;
    const plotW = Math.max(1, width - padL - padR);
    const plotH = Math.max(1, height - padT - padB);

    // Grid
    ctx.strokeStyle = '#e2e8f0';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = padT + (plotH / 4) * i;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
    }
    for (let i = 0; i <= 4; i++) {
      const x = padL + (plotW / 4) * i;
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, height - padB);
      ctx.stroke();
    }

    const meta = { rows, n, dims, names, visible, padL, padR, padT, padB, plotW, plotH, width, height };
    if (!visible.length) {
      ctx.fillStyle = '#94a3b8';
      ctx.font = '12px sans-serif';
      ctx.fillText(t('trajNoneSelected'), padL + 8, padT + 20);
      return { canvas: offscreen, meta };
    }

    const scaleMode = state.trajScaleMode === 'per' ? 'per' : 'shared';
    const stats = Array.from({ length: dims }, () => ({ min: Infinity, max: -Infinity }));
    visible.forEach((d) => {
      for (let i = 0; i < n; i++) {
        const value = sampleMatrixValue(rows, i, d);
        if (value < stats[d].min) stats[d].min = value;
        if (value > stats[d].max) stats[d].max = value;
      }
      if (!Number.isFinite(stats[d].min)) { stats[d].min = 0; stats[d].max = 1; }
      if (stats[d].max - stats[d].min < 1e-9) stats[d].max = stats[d].min + 1;
    });

    let sharedMin = Infinity;
    let sharedMax = -Infinity;
    if (scaleMode === 'shared') {
      visible.forEach((d) => {
        sharedMin = Math.min(sharedMin, stats[d].min);
        sharedMax = Math.max(sharedMax, stats[d].max);
      });
      if (!Number.isFinite(sharedMin)) { sharedMin = 0; sharedMax = 1; }
      if (sharedMax - sharedMin < 1e-9) sharedMax = sharedMin + 1;
    }
    meta.scaleMode = scaleMode;
    meta.stats = stats;
    meta.sharedMin = sharedMin;
    meta.sharedMax = sharedMax;

    const mapX = (t01) => padL + t01 * plotW;
    const mapYFor = (d, value) => {
      const min = scaleMode === 'shared' ? sharedMin : stats[d].min;
      const max = scaleMode === 'shared' ? sharedMax : stats[d].max;
      return padT + (1 - ((value - min) / (max - min))) * plotH;
    };

    // Curves
    visible.forEach((d) => {
      ctx.strokeStyle = TRAJ_DIM_COLORS[d % TRAJ_DIM_COLORS.length];
      ctx.lineWidth = visible.length <= 4 ? 2.4 : 1.8;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.beginPath();
      for (let i = 0; i < n; i++) {
        const value = sampleMatrixValue(rows, i, d);
        const t01 = n <= 1 ? 0 : i / (n - 1);
        const x = mapX(t01);
        const y = mapYFor(d, value);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    });

    // Axes
    ctx.fillStyle = '#64748b';
    ctx.font = '11px ui-sans-serif, system-ui, sans-serif';
    ctx.fillText('0s', padL, height - 8);
    ctx.fillText(`${duration.toFixed(1)}s`, width - padR - 34, height - 8);
    if (scaleMode === 'shared') {
      ctx.fillText(sharedMax.toFixed(2), 4, padT + 10);
      ctx.fillText(sharedMin.toFixed(2), 4, height - padB);
    } else {
      ctx.fillText(t('trajAxisNorm'), 4, padT + 10);
    }
    return { canvas: offscreen, meta };
  }

  function drawTrajectory(trajectory, relativeSeconds = 0) {
    const canvas = $('#trajCanvas');
    const readout = $('#trajReadout');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const width = canvas.clientWidth || canvas.width;
    const height = canvas.clientHeight || canvas.height;
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    ctx.clearRect(0, 0, width, height);

    const matrix = pickActionMatrix(trajectory);
    if (!matrix?.length) {
      ctx.fillStyle = '#f8fafc';
      ctx.fillRect(0, 0, width, height);
      ctx.fillStyle = '#94a3b8';
      ctx.font = '12px sans-serif';
      ctx.fillText(t('trajEmpty'), 12, height / 2);
      if (readout) readout.textContent = '';
      return;
    }

    const episode = currentEpisode();
    const duration = Math.max(1e-6, episode?.duration || 1);
    const key = trajLayerKey(trajectory, width, height, duration);
    if (trajLayer.key !== key || !trajLayer.canvas) {
      const built = buildTrajLayer(trajectory, width, height, duration);
      trajLayer.key = key;
      trajLayer.canvas = built.canvas;
      trajLayer.meta = built.meta;
    }
    ctx.drawImage(trajLayer.canvas, 0, 0);

    const meta = trajLayer.meta;
    if (!meta.visible.length) {
      if (readout) readout.textContent = t('trajNoneSelected');
      return;
    }

    const progress = Math.max(0, Math.min(1, relativeSeconds / duration));
    const { rows, n, names, padL, padT, padB, plotW, plotH } = meta;
    const mapX = (t01) => padL + t01 * plotW;
    const mapYFor = (d, value) => {
      const min = meta.scaleMode === 'shared' ? meta.sharedMin : meta.stats[d].min;
      const max = meta.scaleMode === 'shared' ? meta.sharedMax : meta.stats[d].max;
      return padT + (1 - ((value - min) / (max - min))) * plotH;
    };

    // Dynamic layer: playhead + value markers only.
    const playX = mapX(progress);
    const cursorIndex = Math.min(n - 1, Math.max(0, Math.round(progress * (n - 1))));
    ctx.strokeStyle = '#0f172a';
    ctx.lineWidth = 1.25;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(playX, padT);
    ctx.lineTo(playX, height - padB);
    ctx.stroke();
    ctx.setLineDash([]);

    const readoutParts = [];
    meta.visible.forEach((d) => {
      const value = sampleMatrixValue(rows, cursorIndex, d);
      const y = mapYFor(d, value);
      const color = TRAJ_DIM_COLORS[d % TRAJ_DIM_COLORS.length];
      ctx.fillStyle = '#fff';
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(playX, y, 3.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      const label = names[d] || `d${d}`;
      readoutParts.push(`<span style="color:${color}"><b>${escapeHtml(label)}</b>=${value.toFixed(3)}</span>`);
    });
    if (readout) {
      readout.innerHTML = `${escapeHtml(t('trajAtTime', { time: relativeSeconds.toFixed(2) }))} · ${readoutParts.join(' · ')}`;
    }
  }

  function syncDecisionBar(decision) {
    $$('.decision-bar .decision').forEach((button) => {
      button.classList.toggle('active', button.dataset.state === decision);
    });
    const reasonSelect = $('#quarantineReason');
    if (reasonSelect) {
      const reason = decision === 'quarantine' ? getQuarantineReason(state.currentEpisode) : '';
      reasonSelect.value = Array.from(reasonSelect.options).some((option) => option.value === reason) ? reason : '';
      reasonSelect.closest('.quarantine-reason-field')?.classList.toggle('active', decision === 'quarantine');
    }
  }

  function releaseVideos(root = $('#videoStrip')) {
    root.querySelectorAll('video').forEach(video => {
      video.dataset.disposed = '1';
      video.pause();
      video.removeAttribute('src');
      video.load();
    });
    root.replaceChildren();
  }

  function renderVideosOptimized(episode) {
    cancelPreviewSeek();
    const entries = organizeCameras(episode.videos || {});
    const strip = $('#videoStrip');
    strip.closest('.strip-wrap').classList.toggle('hidden', !entries.length);
    $('#splitStrip').classList.toggle('hidden', !entries.length);
    const existingCards = Array.from(strip.querySelectorAll('.video-card'));
    const layoutMatches = existingCards.length === entries.length && existingCards.every((card, index) => (
      card.querySelector('video')?.dataset.cameraKey === entries[index].key
    ));
    let reused = 0;
    let replaced = 0;

    if (!layoutMatches) {
      releaseVideos(strip);
      strip.replaceChildren(...entries.map((entry, index) => createVideoCardOptimized(entry, index, 'auto')));
      replaced = entries.length;
    } else {
      entries.forEach((entry, index) => {
        const currentCard = existingCards[index];
        const currentVideo = currentCard.querySelector('video');
        const key = mediaKey(entry.video, entry.key);
        const sameFile = entry.video?.kind !== 'topic' && entry.video?.kind !== 'frames' && currentVideo.dataset.videoPath === key;
        if (sameFile) {
          currentVideo.dataset.start = String(entry.video.fromTimestamp ?? 0);
          currentVideo.dataset.end = String(entry.video.toTimestamp ?? '');
          reused++;
        } else {
          releaseVideos(currentCard);
          currentCard.replaceWith(createVideoCardOptimized(entry, index, 'auto'));
          replaced++;
        }
      });
    }

    applyStripLayout(entries);
    resetTimeline(episode);
    seekAll(0);
    if (!entries.length) {
      setStatus(t('statusNoVideo'));
    } else if (reused === entries.length) {
      setStatus(t('reusedShards'));
    } else if (reused > 0) {
      setStatus(t('reusedPartial', { reused, replaced }));
    } else {
      setStatus(t('loadingTriple'));
    }
  }

  function mediaKey(video, cameraKey = '') {
    return mediaIdentity(state.dataset?.path, video, cameraKey);
  }

  function videoSource(video, episodeIndex = state.currentEpisode, cameraKey = '') {
    if (video?.kind === 'topic' && video.topic) {
      return authedAssetUrl(`/api/mcap/video?dataset=${encodeURIComponent(state.dataset.path)}&episode=${episodeIndex}&topic=${encodeURIComponent(video.topic)}`);
    }
    if (video?.kind === 'frames') {
      const camera = cameraKey || video.topic || '';
      return authedAssetUrl(`/api/hdf5/video?dataset=${encodeURIComponent(state.dataset.path)}&episode=${episodeIndex}&camera=${encodeURIComponent(camera)}`);
    }
    return authedAssetUrl(`/api/video?dataset=${encodeURIComponent(state.dataset.path)}&relative=${encodeURIComponent(video.path || '')}`);
  }

  function createVideoCardOptimized({key, video, role, label}, index, preloadMode = 'metadata') {
    const source = videoSource(video, state.currentEpisode, key);
    const start = video.fromTimestamp ?? 0;
    const end = video.toTimestamp ?? '';
    const card = document.createElement('figure');
    card.className = `video-card ${role}`;
    card.innerHTML = `<div class="video-label">${label}</div>
      <div class="video-state">${t('loading')}</div>
      <video id="video-${index}" preload="${preloadMode}" playsinline muted data-camera-key="${escapeAttr(key)}" data-video-path="${escapeAttr(mediaKey(video, key))}" data-media-kind="${escapeAttr(video.kind || 'video')}" data-topic="${escapeAttr(video.topic || '')}" data-start="${start}" data-end="${end}" src="${source}"></video>`;
    bindVideoEventsOptimized(card.querySelector('video'));
    return card;
  }

  function bindVideoEventsOptimized(video) {
    if (video.dataset.eventsBound === '1') return;
    video.dataset.eventsBound = '1';
    const card = video.closest('.video-card');
    const stateLabel = card.querySelector('.video-state');
    video.addEventListener('loadeddata', () => {
      card.classList.add('ready');
      stateLabel.textContent = '';
      updateEpisodeReadiness();
    });
    video.addEventListener('seeking', () => {
      setEpisodeReady(false, t('seekingBuffers'));
      card.classList.add('seeking');
      stateLabel.textContent = t('seeking');
    });
    video.addEventListener('seeked', () => {
      card.classList.remove('seeking');
      if (video.readyState >= 2) stateLabel.textContent = '';
      updateEpisodeReadiness();
    });
    video.addEventListener('waiting', () => {
      if (!video.seeking) {
        if (state.playing) pauseAll();
        setEpisodeReady(false, t('pauseWaitingBuffer'));
        card.classList.add('buffering');
        stateLabel.textContent = t('buffering');
      }
    });
    video.addEventListener('playing', () => {
      card.classList.remove('buffering');
      stateLabel.textContent = '';
    });
    video.addEventListener('progress', updateEpisodeReadiness);
    video.addEventListener('canplay', updateEpisodeReadiness);
    video.addEventListener('canplaythrough', updateEpisodeReadiness);
    video.addEventListener('click', togglePlay);
    video.addEventListener('error', () => {
      if (!video.isConnected) return;
      setEpisodeReady(false, t('videoLoadFailed'));
      card.classList.add('video-error');
      stateLabel.textContent = t('loadFailed');
      if (video.dataset.disposed !== '1') {
        setStatus(t('videoDecodeHint', { name: card.querySelector('.video-label').textContent }), true);
      }
    });
  }

  function resetTimeline(episode) {
    $('#timeline').max = String(episode.duration || 0);
    $('#timeline').value = '0';
    updateTimeLabel(0);
  }

  function applyFilters() {
    state.review.filter($('#search').value, $('#stateFilter').value);
    renderEpisodeList();
    $('#episodeList').scrollTop = 0;
  }

  function setLastEdit(edit) {
    state.lastEdit = edit;
    $('#undoDecision').disabled = !edit;
  }

  function finishEdit(recount = false) {
    state.review.refresh(recount);
    saveLocalStates();
    renderSummary();
    renderEpisodeHeader();
    renderEpisodeList();
  }

  function editDecisions(episodes, decision, reason) {
    const changes = [];
    for (const { episodeIndex: index } of episodes) {
      const previous = getState(index);
      const oldReason = getQuarantineReason(index);
      const nextReason = decision === 'quarantine' ? reason ?? oldReason : '';
      if (previous === decision && oldReason === nextReason) continue;
      changes.push({ index, previous: state.states[index], oldReason });
      state.review.decisionChanged(previous, decision);
      state.states[index] = decision;
      if (nextReason) state.quarantineReasons[index] = nextReason;
      else delete state.quarantineReasons[index];
    }
    if (changes.length) {
      setLastEdit(changes);
      finishEdit();
    }
  }

  function undoDecision() {
    if (!state.lastEdit || state.workspaceMode !== 'filter') return;
    for (const { index, previous, oldReason } of state.lastEdit) {
      if (previous == null) delete state.states[index];
      else state.states[index] = previous;
      if (oldReason) state.quarantineReasons[index] = oldReason;
      else delete state.quarantineReasons[index];
    }
    setLastEdit(null);
    finishEdit(true);
    showToast(t('bulkUndo'));
  }

  function setDecision(decision) {
    if (state.workspaceMode !== 'filter' || !currentEpisode()) return;
    const normalized = normalizeDecision(decision);
    editDecisions([currentEpisode()], normalized, normalizeQuarantineReason($('#quarantineReason').value));
    flashDecision(normalized);
  }

  function updateCurrentQuarantineReason() {
    if (state.workspaceMode !== 'filter' || !currentEpisode() || getState(state.currentEpisode) !== 'quarantine') return;
    editDecisions([currentEpisode()], 'quarantine', normalizeQuarantineReason($('#quarantineReason').value));
  }

  let stampTimer = null;
  function flashDecision(decision) {
    const stamp = $('#decisionStamp');
    if (!stamp) return;
    const normalized = normalizeDecision(decision);
    const stampClass = normalized === 'pass' ? 'keep' : normalized === 'quarantine' ? 'exclude' : 'pending';
    const glyph = normalized === 'pass' ? '✓' : normalized === 'quarantine' ? '×' : '?';
    stamp.innerHTML = `<b>${glyph}</b><span>${escapeHtml(stateLabel(normalized))}</span>`;
    stamp.className = `decision-stamp ${stampClass}`;
    // restart the CSS animation even on repeated identical decisions
    void stamp.offsetWidth;
    stamp.classList.add('show');
    const button = document.querySelector(`.decision-bar .decision[data-state="${normalized}"]`);
    if (button) {
      button.classList.remove('flash');
      void button.offsetWidth;
      button.classList.add('flash');
    }
    clearTimeout(stampTimer);
    stampTimer = setTimeout(() => stamp.classList.remove('show'), 720);
  }

  function bulkSet(decision) {
    if (state.workspaceMode !== 'filter') return;
    const normalized = normalizeDecision(decision);
    const matches = state.review.matches;
    if (!matches.length) return;
    editDecisions(matches, normalized);
    showToast(t('bulkMarked', { n: matches.length, label: stateLabel(normalized) }));
  }

  async function saveProgress() {
    const dataset = state.dataset;
    const suggested = state.progressPath || `${state.dataset.path}.review.json`;
    const target = prompt(t('saveProgressPrompt'), suggested);
    if (!target) return;
    try {
      const result = await api('/api/progress/save', {
        method: 'POST', body: JSON.stringify({
          path: target,
          dataset: state.dataset.path,
          states: state.states,
          quarantineReasons: state.quarantineReasons,
        })
      });
      if (state.dataset !== dataset) return;
      state.progressPath = result.path;
      showToast(t('progressSaved', { path: result.path }));
    } catch (error) { showToast(error.message, true); }
  }

  async function loadProgress() {
    const dataset = state.dataset;
    const target = prompt(t('loadProgressPrompt'), state.progressPath || `${state.dataset.path}.review.json`);
    if (!target) return;
    try {
      const result = await api('/api/progress/load', { method: 'POST', body: JSON.stringify({ path: target }) });
      if (state.dataset !== dataset) return;
      if (result.dataset && result.dataset !== state.dataset.path && !confirm(t('progressOtherDataset'))) return;
      state.states = normalizeStates(result.states || {});
      state.quarantineReasons = normalizeQuarantineReasons(result.quarantineReasons || {});
      state.progressPath = target;
      setLastEdit(null);
      finishEdit(true);
      showToast(t('progressLoaded', { user: result.updatedBy || t('otherUser') }));
    } catch (error) { showToast(error.message, true); }
  }

  function authedAssetUrl(url) {
    if (!url) return '';
    // Cookie-based auth: same-origin asset requests carry the HttpOnly
    // cookie automatically. Only fall back to a token query when the page
    // was served by an old server that still embeds one.
    if (!token) return url;
    const join = url.includes('?') ? '&' : '?';
    return `${url}${join}token=${encodeURIComponent(token)}`;
  }

  function renderLabelPanel() {
    if (!state.dataset || !Number.isInteger(state.currentEpisode)) return;
    if (!$('#labelPanel')) return;
    const episodeLabels = state.labels.byEpisode.get(state.currentEpisode) || [];
    const episodeLevel = episodeLabels.find((item) => item.target === 'episode') || {};
    const intervals = episodeLabels
      .filter((item) => item.target === 'interval')
      .slice()
      .sort((a, b) => Number(a.start_s) - Number(b.start_s) || Number(a.end_s) - Number(b.end_s));
    $('#qualityScore').value = episodeLevel.quality_score != null ? String(episodeLevel.quality_score) : '';
    $('#successFlag').value = episodeLevel.success === true ? 'true' : episodeLevel.success === false ? 'false' : '';
    $('#labelTags').value = (episodeLevel.tags || []).join(', ');
    $('#labelNote').value = episodeLevel.note || '';
    renderBreakpointUi();
    const intervalList = $('#intervalList');
    if (intervalList) {
      intervalList.innerHTML = intervals.map((item) => {
        const start = Number(item.start_s);
        const end = Number(item.end_s);
        const tags = (item.tags || []).map(escapeHtml).join(', ') || '—';
        const note = item.note ? ` · ${escapeHtml(item.note)}` : '';
        return `<div class="label-item interval-item">
          <div class="interval-item-main">
            <strong>${escapeHtml(start.toFixed(2))}–${escapeHtml(end.toFixed(2))}s</strong>
            <span>${tags}${note}</span>
          </div>
          <button type="button" class="interval-delete" data-delete-interval
            data-start="${escapeHtml(String(start))}" data-end="${escapeHtml(String(end))}"
            title="${escapeHtml(t('deleteInterval'))}">${escapeHtml(t('delete'))}</button>
        </div>`;
      }).join('') || `<div class="empty">${escapeHtml(t('noIntervals'))}</div>`;
    }
    const others = episodeLabels.filter((item) => item.target !== 'interval');
    $('#labelList').innerHTML = others.map((item) => {
      const span = item.target === 'frame'
        ? `frame ${item.frame_index ?? '-'}`
        : 'episode';
      return `<div class="label-item"><strong>${escapeHtml(item.target)}</strong> ${escapeHtml(String(span))} · ${(item.tags || []).map(escapeHtml).join(', ')} ${item.quality_score != null ? '· ' + escapeHtml(t('qualityScore')) + ' ' + item.quality_score : ''}</div>`;
    }).join('') || `<div class="empty">${escapeHtml(t('noLabels'))}</div>`;
  }

  function refreshLabelViews() {
    // Label edits also surface in the summary bar, episode list and header.
    try {
      renderSummary();
      renderEpisodeList();
      renderEpisodeHeader();
    } catch (error) {
      console.error(error);
    }
  }

  function currentTimelineSeconds() {
    return Number($('#timeline')?.value) || 0;
  }

  function roundTime(seconds) {
    return Math.round(Number(seconds) * 100) / 100;
  }

  function draftKey(start, end) {
    return `${roundTime(start).toFixed(2)}_${roundTime(end).toFixed(2)}`;
  }

  function episodeDurationSeconds() {
    return Math.max(0, roundTime(currentEpisode()?.duration || 0));
  }

  function isBoundaryBreakpoint(point, duration = episodeDurationSeconds()) {
    const value = roundTime(point);
    return Math.abs(value) < 0.005 || Math.abs(value - duration) < 0.005;
  }

  function allBreakpoints() {
    const duration = episodeDurationSeconds();
    const start = 0;
    const end = Math.max(start, duration);
    const mid = (state.breakpoints || [])
      .map((point) => roundTime(point))
      .filter((point) => point > start + 0.004 && point < end - 0.004);
    const unique = [];
    [start, ...mid.sort((a, b) => a - b), end].forEach((point) => {
      if (!unique.some((existing) => Math.abs(existing - point) < 0.005)) unique.push(point);
    });
    // If duration is 0, still keep a single point; intervals need end > start.
    if (unique.length === 1 && end <= start) unique.push(roundTime(start + 0.01));
    return unique;
  }

  function draftIntervalsFromBreakpoints() {
    const points = allBreakpoints();
    const intervals = [];
    for (let i = 0; i < points.length - 1; i++) {
      if (points[i + 1] > points[i]) intervals.push({ start: points[i], end: points[i + 1] });
    }
    return intervals;
  }

  function captureDraftMetaFromDom() {
    $$('#draftIntervalList [data-draft-start]').forEach((row) => {
      const start = Number(row.dataset.draftStart);
      const end = Number(row.dataset.draftEnd);
      const tags = row.querySelector('[data-draft-tags]')?.value || '';
      const note = row.querySelector('[data-draft-note]')?.value || '';
      state.draftIntervalMeta[draftKey(start, end)] = { tags, note };
    });
  }

  function renderBreakpointUi() {
    captureDraftMetaFromDom();
    const chips = $('#breakpointChips');
    const draftList = $('#draftIntervalList');
    const hint = $('#intervalMarkHint');
    const duration = episodeDurationSeconds();
    // Keep only user mid-points in state; boundaries are implicit.
    state.breakpoints = (state.breakpoints || [])
      .map((point) => roundTime(point))
      .filter((point) => !isBoundaryBreakpoint(point, duration))
      .filter((point) => point > 0.004 && point < duration - 0.004)
      .sort((a, b) => a - b);

    const points = allBreakpoints();
    if (chips) {
      chips.innerHTML = points.map((point, index) => {
        const boundary = isBoundaryBreakpoint(point, duration);
        const label = boundary
          ? (Math.abs(point) < 0.005 ? t('breakpointStart') : t('breakpointEnd'))
          : `#${index}`;
        const remove = boundary
          ? ''
          : `<button type="button" data-remove-bp="${escapeAttr(String(point))}" title="${escapeHtml(t('removeBreakpoint'))}">×</button>`;
        return `<span class="breakpoint-chip${boundary ? ' boundary' : ''}">
          ${escapeHtml(label)} ${escapeHtml(point.toFixed(2))}s
          ${remove}
        </span>`;
      }).join('');
    }

    const drafts = draftIntervalsFromBreakpoints();
    if (draftList) {
      if (!drafts.length) {
        draftList.innerHTML = `<div class="draft-interval-empty">${escapeHtml(t('intervalMarkIdle'))}</div>`;
      } else {
        draftList.innerHTML = drafts.map((item, index) => {
          const meta = state.draftIntervalMeta[draftKey(item.start, item.end)] || { tags: '', note: '' };
          return `<div class="draft-interval-item" data-draft-start="${escapeAttr(String(item.start))}" data-draft-end="${escapeAttr(String(item.end))}">
            <strong>${escapeHtml(t('draftIntervalTitle', { n: index + 1, start: item.start.toFixed(2), end: item.end.toFixed(2) }))}</strong>
            <label>${escapeHtml(t('intervalTagsLabel'))}
              <input data-draft-tags type="text" value="${escapeAttr(meta.tags)}" placeholder="adaptation_frame, collision">
            </label>
            <label>${escapeHtml(t('intervalNoteLabel'))}
              <input data-draft-note type="text" value="${escapeAttr(meta.note)}" placeholder="${escapeAttr(t('notePlaceholder'))}">
            </label>
          </div>`;
        }).join('');
      }
    }

    if (hint) {
      hint.textContent = t('intervalMarkReady', {
        n: drafts.length,
        points: points.length,
        mid: state.breakpoints.length,
      });
    }
  }

  function addIntervalBreakpoint() {
    if (state.workspaceMode !== 'annotate') return;
    if (!state.dataset || !Number.isInteger(state.currentEpisode)) return;
    const duration = episodeDurationSeconds();
    const now = roundTime(currentTimelineSeconds());
    if (isBoundaryBreakpoint(now, duration)) {
      showToast(t('breakpointBoundaryFixed', { time: now.toFixed(2) }), true);
      return;
    }
    if (now <= 0.004 || now >= duration - 0.004) {
      showToast(t('breakpointBoundaryFixed', { time: now.toFixed(2) }), true);
      return;
    }
    const all = allBreakpoints();
    if (all.some((point) => Math.abs(point - now) < 0.005)) {
      showToast(t('breakpointExists', { time: now.toFixed(2) }), true);
      return;
    }
    state.breakpoints.push(now);
    state.breakpoints.sort((a, b) => a - b);
    renderBreakpointUi();
    const total = allBreakpoints().length;
    setStatus(t('breakpointAdded', { time: now.toFixed(2), n: total }));
    showToast(t('breakpointAdded', { time: now.toFixed(2), n: total }));
  }

  function removeIntervalBreakpoint(value) {
    const target = roundTime(value);
    if (isBoundaryBreakpoint(target)) return;
    state.breakpoints = (state.breakpoints || []).filter((point) => Math.abs(point - target) >= 0.005);
    renderBreakpointUi();
  }

  function undoIntervalBreakpoint() {
    if (!state.breakpoints.length) return;
    state.breakpoints.pop();
    renderBreakpointUi();
  }

  function clearIntervalBreakpoints() {
    state.breakpoints = [];
    state.draftIntervalMeta = {};
    renderBreakpointUi();
  }

  async function editLabels(action, body, message, afterSave) {
    if (state.savingLabels) return;
    const { dataset, currentEpisode, labelsPath } = state;
    state.savingLabels = true;
    try {
      const result = await api(`/api/labels/${action}`, {
        method: 'POST',
        body: JSON.stringify({ dataset: dataset.path, path: labelsPath, ...body }),
      });
      if (state.dataset !== dataset) return;
      updateLabels(result);
      if (state.currentEpisode === currentEpisode) {
        afterSave?.();
        renderLabelPanel();
      }
      refreshLabelViews();
      showToast(message);
    } catch (error) {
      showToast(error.message, true);
    } finally {
      state.savingLabels = false;
    }
  }

  async function saveEpisodeLabel() {
    if (!state.dataset || !Number.isInteger(state.currentEpisode)) return;
    const tags = $('#labelTags').value.split(',').map((item) => item.trim()).filter(Boolean);
    const quality = $('#qualityScore').value;
    const successRaw = $('#successFlag').value;
    const label = {
      target: 'episode',
      episode_index: state.currentEpisode,
      tags,
      quality_score: quality ? Number(quality) : null,
      success: successRaw === '' ? null : successRaw === 'true',
      note: $('#labelNote').value.trim(),
    };
    await editLabels('upsert', { label }, t('episodeLabelSaved'));
  }

  async function saveTaggedIntervals() {
    if (!state.dataset || !Number.isInteger(state.currentEpisode)) return;
    captureDraftMetaFromDom();
    const drafts = draftIntervalsFromBreakpoints();
    const tagged = drafts.map((item) => {
      const meta = state.draftIntervalMeta[draftKey(item.start, item.end)] || { tags: '', note: '' };
      const tags = String(meta.tags || '').split(',').map((part) => part.trim()).filter(Boolean);
      return { ...item, tags, note: String(meta.note || '').trim() };
    }).filter((item) => item.tags.length);
    if (!tagged.length) return showToast(t('needTaggedIntervals'), true);

    const labels = tagged.map(item => ({
      target: 'interval', episode_index: state.currentEpisode,
      start_s: item.start, end_s: item.end, tags: item.tags, note: item.note,
    }));
    await editLabels('batch', { labels }, t('taggedIntervalsSaved', { n: labels.length }), () => {
      state.breakpoints = [];
      state.draftIntervalMeta = {};
    });
  }

  async function deleteIntervalLabel(start, end) {
    if (!state.dataset || !Number.isInteger(state.currentEpisode)) return;
    if (!Number.isFinite(start) || !Number.isFinite(end)) return;
    const label = {
      target: 'interval',
      episode_index: state.currentEpisode,
      start_s: start,
      end_s: end,
      tags: [],
    };
    await editLabels('delete', { label }, t('intervalDeleted'));
  }

  function createDataset() {
    const counts = exportDecisionCounts();
    if (!counts.pass) return showToast(t('needPassEpisode'), true);
    openExportDialog();
  }

  function setEpisodeReady(ready, message = '') {
    state.episodeReady = ready;
    const button = $('#playPause');
    if (button) {
      button.disabled = !ready;
      if (!state.playing) button.textContent = ready ? '▶' : '…';
    }
    if (message) setStatus(message, false);
  }

  function updateEpisodeReadiness() {
    const videos = getVideos();
    if (!videos.length) {
      // Trajectory-only / no camera: still allow transport & autoplay for timeline scrubbing.
      if (!state.episodeReady) {
        setEpisodeReady(true, t('statusNoVideo'));
        state.pendingAutoPlay = false;
      }
      return;
    }
    const ready = videos.every((video) => {
      if (video.error || video.seeking || video.readyState < 3) return false;
      const remaining = Math.max(0, Number(video.dataset.end || video.duration || 0) - video.currentTime);
      const required = Math.min(state.requiredBufferSeconds, remaining);
      return bufferedSecondsAhead(video) + 0.05 >= required;
    });
    if (ready && !state.episodeReady) {
      videos.forEach((video) => video.closest('.video-card')?.classList.remove('buffering'));
      setEpisodeReady(true, t('readyToPlay'));
      if (state.pendingAutoPlay) {
        state.pendingAutoPlay = false;
        playAll();
      }
    } else if (!ready && state.episodeReady) {
      setEpisodeReady(false, t('waitingBuffer'));
    }
  }

  function bufferedSecondsAhead(video) {
    const time = video.currentTime;
    for (let index = 0; index < video.buffered.length; index++) {
      if (video.buffered.start(index) <= time + 0.05 && video.buffered.end(index) >= time) {
        return Math.max(0, video.buffered.end(index) - time);
      }
    }
    return 0;
  }

  function togglePlay() {
    if (state.playing) {
      pauseAll();
      return;
    }
    state.qcPlaybackEnd = null;
    state.qcPlaybackToken += 1;
    playAll();
  }

  async function playAll() {
    const videos = getVideos();
    if (document.hidden || state.playing || !currentEpisode() || state.primaryLayer !== 'data' || $('#review').classList.contains('hidden')) return;
    if (!state.episodeReady) {
      setStatus(t('notReadyPlay'), true);
      return;
    }
    const episode = currentEpisode();
    if (Number($('#timeline').value) >= episode.duration - 0.02) seekAll(0);
    const playback = ++state.playbackId;
    state.playing = true;
    state.playbackStart = performance.now() - Number($('#timeline').value) * 1000;
    $('#playPause').textContent = 'Ⅱ';
    videos.forEach((video) => { video.playbackRate = 1; });
    const results = await Promise.allSettled(videos.map((video) => video.play()));
    if (state.playbackId !== playback) return;
    if (results.some((result) => result.status === 'rejected')) {
      pauseAll();
      return setStatus(t('partialPlayFail'), true);
    }
    syncLoop();
  }

  function pauseAll() {
    state.playbackId++;
    state.playing = false;
    if (state.animationFrame) cancelAnimationFrame(state.animationFrame);
    getVideos().forEach((video) => {
      video.pause();
      video.playbackRate = 1;
    });
    const button = $('#playPause');
    if (button) button.textContent = '▶';
  }

  function beginTimelineSeek() {
    if (state.timelineDragging) return;
    state.qcPlaybackEnd = null;
    state.qcPlaybackToken += 1;
    state.timelineDragging = true;
    state.resumeAfterSeek = state.playing;
    state.pendingSeekSeconds = Number($('#timeline').value);
    pauseAll();
  }

  function endTimelineSeek() {
    if (!state.timelineDragging) return;
    cancelPreviewSeek();
    state.timelineDragging = false;
    seekAll(Number($('#timeline').value));
    if (state.resumeAfterSeek) {
      state.resumeAfterSeek = false;
      if (getVideos().length) state.pendingAutoPlay = true;
      else { updateEpisodeReadiness(); playAll(); }
    }
  }

  function onTimelineInput(event) {
    const episode = currentEpisode();
    if (!episode) return;
    const value = Math.max(0, Math.min(Number(event.target.value) || 0, episode.duration));
    $('#timeline').value = String(value);
    updateTimeLabel(value);
    if (!state.timelineDragging) {
      seekAll(value);
      return;
    }
    state.pendingSeekSeconds = value;
    if (state.previewSeekTimer !== null) return;
    state.previewSeekTimer = setTimeout(() => {
      state.previewSeekTimer = null;
      seekAll(state.pendingSeekSeconds, true);
    }, 150);
  }

  function cancelPreviewSeek() {
    if (state.previewSeekTimer !== null) {
      clearTimeout(state.previewSeekTimer);
      state.previewSeekTimer = null;
    }
  }

  function seekAll(relativeSeconds, fast = false) {
    const episode = currentEpisode();
    if (!episode) return;
    setEpisodeReady(false, fast ? '' : t('seekingSync'));
    const safeRelative = Math.max(0, Math.min(Number(relativeSeconds) || 0, episode.duration));
    if (state.playing) state.playbackStart = performance.now() - safeRelative * 1000;
    const sequence = ++state.seekSequence;
    getVideos().forEach((video) => seekVideo(video, safeRelative, sequence, fast));
    $('#timeline').value = String(safeRelative);
    updateTimeLabel(safeRelative);
    drawTrajectory(state.trajectory, safeRelative);
    setTimeout(updateEpisodeReadiness, 0);
  }

  function seekVideo(video, relativeSeconds, sequence, fast = false) {
    const apply = () => {
      if (sequence !== state.seekSequence) return;
      const start = Number(video.dataset.start || 0);
      const declaredEnd = Number(video.dataset.end || video.duration || start);
      const mediaEnd = Number.isFinite(video.duration) ? video.duration : declaredEnd;
      const target = Math.max(0, Math.min(start + relativeSeconds, declaredEnd, mediaEnd));
      if (Math.abs(video.currentTime - target) > 0.002) {
        if (fast && typeof video.fastSeek === 'function') video.fastSeek(target);
        else video.currentTime = target;
      }
      video.playbackRate = 1;
    };
    if (video.readyState === 0) {
      video.addEventListener('loadedmetadata', apply, { once: true });
    } else {
      apply();
    }
  }

  function syncLoop() {
    if (!state.playing) return;
    const videos = getVideos();
    const master = videos.find((video) => video.readyState >= 2) || videos[0];
    const episode = currentEpisode();
    if (!episode) return pauseAll();
    const relative = master
      ? Math.max(0, master.currentTime - Number(master.dataset.start || 0))
      : (performance.now() - state.playbackStart) / 1000;
    if (Number.isFinite(state.qcPlaybackEnd) && relative >= state.qcPlaybackEnd - 0.015) {
      const stopAt = state.qcPlaybackEnd;
      state.qcPlaybackEnd = null;
      state.qcPlaybackToken += 1;
      seekAll(stopAt);
      pauseAll();
      return;
    }
    if (master?.ended || relative >= episode.duration) { seekAll(episode.duration); pauseAll(); return; }
    videos.forEach((video) => {
      if (video === master) return;
      const target = Number(video.dataset.start || 0) + relative;
      if (video.readyState < 2 || video.seeking) return;
      const drift = target - video.currentTime;
      if (Math.abs(drift) > 0.75) {
        video.currentTime = target;
        video.playbackRate = 1;
      } else if (Math.abs(drift) > 0.12) {
        video.playbackRate = drift > 0 ? 1.04 : 0.96;
      } else {
        video.playbackRate = 1;
      }
    });
    $('#timeline').value = String(relative);
    updateTimeLabel(relative);
    drawTrajectory(state.trajectory, relative);
    state.animationFrame = requestAnimationFrame(syncLoop);
  }

  function moveEpisode(delta) {
    const next = state.review.adjacent(state.currentEpisode, delta);
    if (next != null) selectEpisode(next);
  }

  function onKeyDown(event) {
    if (event.defaultPrevented || event.isComposing || state.primaryLayer !== 'data') return;
    const dialog = $('.modal:not(.hidden)');
    if (dialog) {
      if (event.key === 'Escape') {
        const close = { exportDialog: closeExportDialog, autoFilterDialog: closeAutoFilterDialog,
          convertDialog: closeConvertDialog, mergeDialog: closeMergeDialog };
        close[dialog.id]?.();
      }
      return;
    }
    if ($('#review').classList.contains('hidden') || !$('#busy').classList.contains('hidden')) return;
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName) || event.target.isContentEditable) return;
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === ' ' && event.target.closest('button')) return;
    const key = event.key.toLowerCase();
    const mode = state.workspaceMode;
    if (mode === 'filter' && key === 'k') setDecision('pass');
    else if (mode === 'filter' && key === 'x') setDecision('quarantine');
    else if (mode === 'filter' && key === 'u') setDecision('review');
    else if (key === 'arrowleft') moveEpisode(-1);
    else if (key === 'arrowright') moveEpisode(1);
    else if (key === ' ') { event.preventDefault(); togglePlay(); }
    else if (mode === 'annotate' && key === 'b') { event.preventDefault(); addIntervalBreakpoint(); }
  }

  function currentEpisode() { return state.episodeByIndex.get(state.currentEpisode); }
  function getVideos() { return $$('#videoStrip video'); }
  function normalizeDecision(decision) {
    const value = String(decision || '').toLowerCase();
    if (value === 'keep') return 'pass';
    if (value === 'exclude') return 'quarantine';
    if (value === 'pending') return 'review';
    if (value === 'pass' || value === 'review' || value === 'quarantine') return value;
    return 'review';
  }

  function normalizeStates(states) {
    const out = {};
    Object.entries(states || {}).forEach(([key, value]) => { out[key] = normalizeDecision(value); });
    return out;
  }

  function normalizeQuarantineReason(reason) {
    const value = String(reason || '').trim();
    return value.length <= 128 ? value : '';
  }

  function normalizeQuarantineReasonOptions(options) {
    const seen = new Set();
    return (Array.isArray(options) ? options : []).flatMap((option) => {
      const id = normalizeQuarantineReason(option?.id);
      const zh = String(option?.label?.zh || '').trim();
      const en = String(option?.label?.en || zh).trim();
      if (!id || !zh || seen.has(id)) return [];
      seen.add(id);
      return [{ id, label: { zh, en: en || zh }, enabled: option.enabled !== false }];
    });
  }

  function quarantineReasonOption(reason) {
    return state.quarantineReasonOptions.find((option) => option.id === reason);
  }

  function renderQuarantineReasonOptions() {
    const select = $('#quarantineReason');
    if (!select) return;
    const selected = select.value;
    const lang = window.EmbodyI18n?.getLang?.() || 'zh';
    select.replaceChildren();
    const placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.textContent = t('quarantineReasonNone');
    select.appendChild(placeholder);
    state.quarantineReasonOptions.forEach((reason) => {
      const option = document.createElement('option');
      option.value = reason.id;
      option.textContent = reason.label[lang] || reason.label.zh || reason.id;
      option.disabled = !reason.enabled;
      if (!reason.enabled) option.textContent += t('quarantineReasonDisabled');
      select.appendChild(option);
    });
    if (Array.from(select.options).some((option) => option.value === selected)) select.value = selected;
  }

  function normalizeQuarantineReasons(reasons) {
    const out = {};
    Object.entries(reasons || {}).forEach(([key, value]) => {
      const normalized = normalizeQuarantineReason(value);
      if (normalized) out[key] = normalized;
    });
    return out;
  }

  function quarantineReasonLabel(reason) {
    const option = quarantineReasonOption(reason);
    const lang = window.EmbodyI18n?.getLang?.() || 'zh';
    return option?.label?.[lang] || option?.label?.zh || reason;
  }

  function getState(index) { return normalizeDecision(state.states[index] || 'review'); }
  function getQuarantineReason(index) { return normalizeQuarantineReason(state.quarantineReasons[index]); }
  function saveLocalStates() {
    try {
      localStorage.setItem(`embody-review:${state.dataset.path}`, JSON.stringify(state.states));
      localStorage.setItem(`embody-quarantine-reasons:${state.dataset.path}`, JSON.stringify(state.quarantineReasons));
    } catch { showToast(t('saveCacheFailed'), true); }
  }
  function loadLocalStates(path) { try { return JSON.parse(localStorage.getItem(`embody-review:${path}`) || '{}'); } catch { return {}; } }
  function loadLocalQuarantineReasons(path) { try { return JSON.parse(localStorage.getItem(`embody-quarantine-reasons:${path}`) || '{}'); } catch { return {}; } }
  function updateTimeLabel(value) { $('#timeLabel').textContent = `${formatTime(value)} / ${formatTime(currentEpisode()?.duration || 0)}`; }
  function setStatus(message, error = false) { $('#status').textContent = message; $('#status').classList.toggle('error', error); }

  function setBusy(visible, title = '', text = '') {
    $('#busy').classList.toggle('hidden', !visible);
    if (visible) { $('#busyTitle').textContent = title; $('#busyText').textContent = text; }
  }

  let toastTimer;
  function showToast(message, error = false) {
    clearTimeout(toastTimer);
    const toast = $('#toast');
    if (!toast) return;
    toast.textContent = message || '';
    toast.classList.remove('hidden', 'error', 'success');
    toast.classList.add('toast', error ? 'error' : 'success');
    toastTimer = setTimeout(() => toast.classList.add('hidden'), 3200);
  }

  function organizeCameras(videos) {
    const remaining = Object.entries(videos || {}).map(([key, video]) => ({key, video}));
    const take = (predicate) => {
      const index = remaining.findIndex(({key}) => predicate(key.toLowerCase()));
      return index >= 0 ? remaining.splice(index, 1)[0] : undefined;
    };
    const left = take((key) => /(^|[._-])(left|robot0)([._-]|$)/.test(key));
    const right = take((key) => /(^|[._-])(right|robot1)([._-]|$)/.test(key));
    let main = take((key) => /(^|[._-])(head|base|main|front)([._-]|$)/.test(key));
    // Dual-arm only: keep left/right side-by-side, do not invent a head camera.
    if (!main && !(left && right)) main = remaining.shift();
    const leftoverLeft = left || remaining.shift();
    const leftoverRight = right || remaining.shift();
    // If exactly two unnamed leftovers somehow remain as head+one, remap to dual-arm.
    if (main && leftoverLeft && !leftoverRight && remaining.length === 0 && left && right) {
      // already dual
    }
    if (!main && leftoverLeft && leftoverRight) {
      return [
        {...leftoverLeft, role: 'camera-left', label: t('camLeft')},
        {...leftoverRight, role: 'camera-right', label: t('camRight')},
      ];
    }
    return [
      main && {...main, role: 'camera-head', label: t('camHead')},
      leftoverLeft && {...leftoverLeft, role: 'camera-left', label: t('camLeft')},
      leftoverRight && {...leftoverRight, role: 'camera-right', label: t('camRight')}
    ].filter(Boolean);
  }

  function applyStripLayout(entries) {
    const strip = $('#videoStrip');
    if (!strip) return;
    const roles = new Set(entries.map((entry) => entry.role));
    const hasHead = roles.has('camera-head');
    const dualArm = entries.length === 2 && !hasHead && roles.has('camera-left') && roles.has('camera-right');
    const single = entries.length === 1;
    strip.classList.toggle('dual-arm', dualArm);
    strip.classList.toggle('single-cam', single);
    const handle = $('#splitColumns');
    if (handle) handle.style.display = dualArm || single || !hasHead ? 'none' : '';
  }
  function stateLabel(value) { const n = normalizeDecision(value); return n === 'pass' ? t('pass') : n === 'quarantine' ? t('quarantine') : t('review'); }
  // ---------------------------------------------------------------------------
  // Layout: collapsible header + draggable splitters (sizes persisted locally)
  // ---------------------------------------------------------------------------
  const layout = (() => {
    try { return JSON.parse(localStorage.getItem('lerobot-layout') || '{}'); } catch { return {}; }
  })();
  let layoutSaveTimer = null;
  function saveLayout() {
    clearTimeout(layoutSaveTimer);
    layoutSaveTimer = setTimeout(() => {
      try { localStorage.setItem('lerobot-layout', JSON.stringify(layout)); } catch {}
    }, 200);
  }

  let headerCollapseTimer = null;
  function setHeaderCollapsed(collapsed) {
    document.body.classList.toggle('header-collapsed', collapsed);
    const toggle = $('#headerToggle');
    if (toggle) { toggle.title = collapsed ? t('expandHeader') : t('collapseHeader'); toggle.setAttribute('aria-label', toggle.title); }
  }
  function onEnterReview() {
    if (layout.headerMode === 'open') return;
    clearTimeout(headerCollapseTimer);
    setHeaderCollapsed(true);
  }
  function onLeaveReview() {
    clearTimeout(headerCollapseTimer);
    if (layout.headerMode !== 'collapsed') setHeaderCollapsed(false);
  }

  function clamp(value, low, high) { return Math.min(high, Math.max(low, value)); }

  function bindSplitter(element, options) {
    if (!element) return;
    const horizontal = options.axis === 'x';
    let startPointer = 0;
    let startValue = 0;
    element.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      startPointer = horizontal ? event.clientX : event.clientY;
      startValue = options.get();
      element.classList.add('dragging');
      document.body.classList.add('resizing', horizontal ? 'resizing-col' : 'resizing-row');
      element.setPointerCapture(event.pointerId);
    });
    element.addEventListener('pointermove', (event) => {
      if (!element.classList.contains('dragging')) return;
      const direction = options.invert ? -1 : 1;
      const delta = ((horizontal ? event.clientX : event.clientY) - startPointer) * direction;
      options.set(clamp(startValue + delta, options.min(), options.max()));
    });
    const stop = (event) => {
      if (!element.classList.contains('dragging')) return;
      element.classList.remove('dragging');
      document.body.classList.remove('resizing', 'resizing-col', 'resizing-row');
      if (event.pointerId !== undefined) {
        try { element.releasePointerCapture(event.pointerId); } catch {}
      }
      options.done?.();
    };
    element.addEventListener('pointerup', stop);
    element.addEventListener('pointercancel', stop);
    element.addEventListener('dblclick', () => { options.reset(); options.done?.(); });
    element.addEventListener('keydown', (event) => {
      const step = event.shiftKey ? 48 : 16;
      const keys = horizontal ? ['arrowleft', 'arrowright'] : ['arrowup', 'arrowdown'];
      const key = event.key.toLowerCase();
      if (!keys.includes(key)) return;
      event.preventDefault();
      const direction = key === keys[0] ? -1 : 1;
      options.set(clamp(options.get() + direction * step, options.min(), options.max()));
      options.done?.();
    });
  }

  function initLayout() {
    const workspace = document.querySelector('.review-workspace');
    const deploymentWorkspace = document.querySelector('.deployment-layout');
    const deploymentSidebar = document.querySelector('.deployment-config-pane');
    const deploymentLog = document.querySelector('.deployment-log-panel');
    const strip = $('#videoStrip');
    const stripWrap = document.querySelector('.strip-wrap');
    const columnHandle = $('#splitColumns');
    const viewer = document.querySelector('.viewer');

    // Header toggle -------------------------------------------------------
    $('#headerToggle')?.addEventListener('click', () => {
      clearTimeout(headerCollapseTimer);
      const collapsed = !document.body.classList.contains('header-collapsed');
      setHeaderCollapsed(collapsed);
      layout.headerMode = collapsed ? 'collapsed' : 'open';
      saveLayout();
    });
    if (layout.headerMode === 'collapsed') setHeaderCollapsed(true);

    // Sidebar width -------------------------------------------------------
    const sidebarWidth = () => document.querySelector('.episode-panel').getBoundingClientRect().width;
    if (layout.sidebarW) workspace.style.setProperty('--sidebar-w', `${layout.sidebarW}px`);
    bindSplitter($('#splitSidebar'), {
      axis: 'x',
      get: sidebarWidth,
      min: () => 180,
      max: () => Math.max(220, workspace.getBoundingClientRect().width - 480),
      set: (value) => workspace.style.setProperty('--sidebar-w', `${Math.round(value)}px`),
      reset: () => { workspace.style.removeProperty('--sidebar-w'); layout.sidebarW = null; },
      done: () => {
        const inline = workspace.style.getPropertyValue('--sidebar-w');
        layout.sidebarW = inline ? Math.round(sidebarWidth()) : null;
        saveLayout();
      }
    });

    // Deployment operation sidebar width --------------------------------
    const deploymentSidebarWidth = () => deploymentSidebar.getBoundingClientRect().width;
    if (layout.deploymentSidebarW) {
      deploymentWorkspace.style.setProperty('--deployment-sidebar-w', `${layout.deploymentSidebarW}px`);
    }
    bindSplitter($('#splitDeploymentSidebar'), {
      axis: 'x',
      get: deploymentSidebarWidth,
      min: () => 320,
      max: () => Math.max(380, deploymentWorkspace.getBoundingClientRect().width - 520),
      set: (value) => deploymentWorkspace.style.setProperty('--deployment-sidebar-w', `${Math.round(value)}px`),
      reset: () => {
        deploymentWorkspace.style.removeProperty('--deployment-sidebar-w');
        layout.deploymentSidebarW = null;
      },
      done: () => {
        const inline = deploymentWorkspace.style.getPropertyValue('--deployment-sidebar-w');
        layout.deploymentSidebarW = inline ? Math.round(deploymentSidebarWidth()) : null;
        saveLayout();
      }
    });

    // Deployment log height ----------------------------------------------
    const deploymentLogHeight = () => deploymentLog.getBoundingClientRect().height;
    if (layout.deploymentLogH) {
      deploymentSidebar.style.setProperty('--deployment-log-h', `${layout.deploymentLogH}px`);
    }
    bindSplitter($('#splitDeploymentLog'), {
      axis: 'y',
      invert: true,
      get: deploymentLogHeight,
      min: () => 120,
      max: () => Math.max(180, deploymentSidebar.getBoundingClientRect().height - 180),
      set: (value) => deploymentSidebar.style.setProperty('--deployment-log-h', `${Math.round(value)}px`),
      reset: () => {
        deploymentSidebar.style.removeProperty('--deployment-log-h');
        layout.deploymentLogH = null;
      },
      done: () => {
        const inline = deploymentSidebar.style.getPropertyValue('--deployment-log-h');
        layout.deploymentLogH = inline ? Math.round(deploymentLogHeight()) : null;
        saveLayout();
      }
    });

    // Video strip height --------------------------------------------------
    const stripHeight = () => strip.getBoundingClientRect().height;
    if (layout.stripH) strip.style.setProperty('--strip-h', `${layout.stripH}px`);
    bindSplitter($('#splitStrip'), {
      axis: 'y',
      get: stripHeight,
      min: () => 220,
      max: () => Math.max(260, viewer.getBoundingClientRect().height - 150),
      set: (value) => strip.style.setProperty('--strip-h', `${Math.round(value)}px`),
      reset: () => { strip.style.removeProperty('--strip-h'); layout.stripH = null; },
      done: () => {
        layout.stripH = strip.style.getPropertyValue('--strip-h') ? Math.round(stripHeight()) : null;
        saveLayout();
        syncColumnHandle();
      }
    });

    // Head camera column width (overlay handle; survives strip re-renders) -
    const headCard = () => strip.querySelector('.video-card.camera-head');
    const headWidth = () => headCard()?.getBoundingClientRect().width ?? 0;
    function syncColumnHandle() {
      const card = headCard();
      const dual = strip.classList.contains('dual-arm') || strip.classList.contains('single-cam');
      if (!card || dual) { columnHandle.style.display = 'none'; return; }
      columnHandle.style.display = '';
      const stripBox = strip.getBoundingClientRect();
      const cardBox = card.getBoundingClientRect();
      columnHandle.style.left = `${cardBox.right - stripBox.left + 2 - strip.scrollLeft}px`;
    }
    if (layout.headW) strip.style.setProperty('--head-w', `${layout.headW}px`);
    bindSplitter(columnHandle, {
      axis: 'x',
      get: headWidth,
      min: () => 340,
      max: () => Math.max(360, strip.getBoundingClientRect().width - 260),
      set: (value) => {
        strip.style.setProperty('--head-w', `${Math.round(value)}px`);
        syncColumnHandle();
      },
      reset: () => { strip.style.removeProperty('--head-w'); layout.headW = null; syncColumnHandle(); },
      done: () => {
        layout.headW = strip.style.getPropertyValue('--head-w') ? Math.round(headWidth()) : null;
        saveLayout();
        syncColumnHandle();
      }
    });
    new MutationObserver(() => syncColumnHandle()).observe(strip, { childList: true });
    if (typeof ResizeObserver !== 'undefined') {
      new ResizeObserver(() => syncColumnHandle()).observe(strip);
      new ResizeObserver(() => syncColumnHandle()).observe(stripWrap);
    }
    window.addEventListener('resize', syncColumnHandle);
    syncColumnHandle();
  }

  initLayout();
  initialize();
})();
