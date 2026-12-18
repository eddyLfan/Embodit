const test = require('node:test');
const assert = require('node:assert/strict');
global.window = {};
require('./utils.js');
require('./review.js');
require('./qc.js');

const { pageOf, latestRequest } = window.EmbodyUtils;
const { createReview, indexLabels } = window.EmbodyReview;

test('navigation preserves source order across pages and disappearing decisions', () => {
  const episodes = [71, 0, 23, 9, 84].map(episodeIndex => ({
    episodeIndex, platformEpisodeId: 'Run-' + episodeIndex,
    tasks: [episodeIndex === 0 ? 'Move' : 'Pick'],
  }));
  const decisions = new Map([[0, 'pass']]);
  const review = createReview(episodes, id => decisions.get(id) || 'review', 2);
  assert.deepEqual(review.sortedTasks, [['Pick', 4], ['Move', 1]]);
  assert.deepEqual(review.counts, { pass: 1, review: 4, quarantine: 0 });
  review.filter('  PICK ', 'review');
  assert.equal(review.matches.length, 4);
  assert.equal(review.adjacent(23, 1), 9);
  review.reveal(9);
  assert.equal(review.view().page, 1);
  decisions.set(9, 'quarantine');
  review.decisionChanged('review', 'quarantine');
  review.refresh();
  assert.deepEqual(review.view().items, [episodes[4]]);
  assert.equal(review.adjacent(9, 1), 84);
  assert.equal(review.adjacent(9, -1), 23);
  assert.deepEqual(review.counts, { pass: 1, review: 3, quarantine: 1 });
  decisions.clear();
  review.refresh(true);
  assert.equal(review.counts.review, 5);
  review.filter('run-0', 'all');
  assert.deepEqual(review.matches, [episodes[1]]);
  review.filter('missing', 'all');
  assert.equal(review.adjacent(0, 1), undefined);
  assert.equal(review.adjacent(0, -1), undefined);
  assert.deepEqual(review.view(), { page: 0, pages: 0, start: 0, total: 0, items: [] });
});

test('pages clamp after filtering and do not truncate the original selection', () => {
  const rows = Array.from({ length: 10000 }, (_, n) => n);
  assert.equal(pageOf(rows, 0, 60).items.length, 60);
  assert.equal(pageOf(rows, -1, 60).page, 0);
  assert.equal(pageOf(rows, 999, 60).items.at(-1), 9999);
  assert.equal(rows.length, 10000);
});

test('label index keeps intervals, accepts episode zero and ranks tags', () => {
  const labels = [
    { episode_index: 0, tags: ['grasp'] },
    { episode_index: '0', tags: ['place', 'grasp'] },
    { episode_index: 7, tags: [] },
  ];
  const index = indexLabels(labels);
  assert.deepEqual(index.byEpisode.get(0), labels.slice(0, 2));
  assert.equal(index.total, 3);
  assert.equal(index.episodes, 2);
  assert.deepEqual(index.topTags, [['grasp', 2], ['place', 1]]);
});

test('superseded reads stay invalid after cancellation and subsequent reads', () => {
  const reads = latestRequest();
  const first = reads.start();
  const second = reads.start();
  assert.equal(first.signal.aborted, true);
  assert.equal(second.current(), true);
  reads.cancel();
  assert.equal(second.signal.aborted, true);
  reads.start();
  assert.equal(first.current(), false);
  assert.equal(second.current(), false);
});

function setupQc() {
  const state = {
    autoFilterJobId: 'a', qcLoadedScanId: 'a', qcSummary: {}, currentEpisode: 0,
    qcOverviewByEpisode: new Map(), qcDetailByEpisode: new Map(),
  };
  const requests = [];
  const qc = window.createQcWorkspace({
    state, renderEpisodeList() {}, renderEpisodeHeader() {}, showToast: assert.fail,
    api: (url, options = {}) => new Promise(resolve => requests.push({ url, ...options, resolve })),
  });
  return { qc, state, requests };
}

test('QC requests only the page and selection, ignores stale responses and caches misses', async () => {
  const { qc, state, requests } = setupQc();
  const first = qc.loadQcEpisodeOverview([{ episodeIndex: 3 }]);
  const rows = [{ episodeIndex: 42 }, { episodeIndex: 80 }];
  const second = qc.loadQcEpisodeOverview(rows);
  assert.equal(requests[0].signal.aborted, true);
  assert.deepEqual(JSON.parse(requests[1].body).filters, { episodeIndices: [42, 80, 0], limit: 3 });
  requests[1].resolve({ episodes: [rows[0]] });
  await second;
  requests[0].resolve({ episodes: [{ episodeIndex: 3 }] });
  await first;
  assert.deepEqual([...state.qcOverviewByEpisode.keys()], [42, 80, 0]);
  assert.equal(state.qcOverviewByEpisode.get(80), null);
  await qc.loadQcEpisodeOverview(rows);
  assert.equal(requests.length, 2);
});

test('reopening even the same QC scan rejects stale detail and overview responses', async () => {
  const { qc, state, requests } = setupQc();
  const overview = qc.loadQcEpisodeOverview([{ episodeIndex: 22 }]);
  const detail = qc.loadQcInlineEvidence(22);
  state.qcOverviewByEpisode = new Map();
  state.qcDetailByEpisode = new Map();
  requests[0].resolve({ episodes: [{ episodeIndex: 22 }] });
  requests[1].resolve({ findings: [] });
  await Promise.all([overview, detail]);
  assert.equal(state.qcOverviewByEpisode.size, 0);
  assert.equal(state.qcDetailByEpisode.size, 0);
});

test('server-side paths support Windows drive letters, slash input, Unicode and UNC shares', () => {
  const paths = window.EmbodyUtils.serverPaths('windows');
  assert.ok(paths.absolute('D:/Robot data'));
  assert.ok(paths.absolute('D:\\机器人数据'));
  assert.ok(paths.absolute('\\\\server\\share\\dataset'));
  for (const path of ['D:relative', '/data', '\\folder', 'relative', '\\\\server']) {
    assert.equal(paths.absolute(path), false);
  }
  assert.equal(paths.dirname('D:\\demo'), 'D:\\');
  assert.equal(paths.dirname('D:\\'), 'D:\\');
  assert.equal(paths.basename('D:/robot/demo.mcap'), 'demo.mcap');
  assert.equal(paths.join('D:\\', 'demo'), 'D:\\demo');
  assert.equal(paths.join(paths.dirname('\\\\server\\share\\demo'), 'out'), '\\\\server\\share\\out');
  assert.equal(paths.key('D:/Robot/Data/'), paths.key('d:\\robot\\data'));
});

test('POSIX server paths keep case and literal backslashes', () => {
  const paths = window.EmbodyUtils.serverPaths('posix');
  assert.ok(paths.absolute('/data/robot'));
  assert.equal(paths.absolute('D:\\robot'), false);
  assert.equal(paths.dirname('/demo'), '/');
  assert.equal(paths.join('/', 'demo'), '/demo');
  assert.equal(paths.key('/data/A\\B/'), '/data/A\\B');
});
