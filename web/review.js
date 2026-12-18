// Review operations use the full filtered set. Pagination only bounds DOM
// work and the number of QC summaries requested from SQLite.
(() => {
  const { pageOf } = window.EmbodyUtils;
  function createReview(episodes, decisionFor, pageSize = 60) {
    const byIndex = new Map();
    const tasks = new Map();
    const counts = { pass: 0, quarantine: 0, review: 0 };
    const searchText = episodes.map((episode, position) => {
      byIndex.set(episode.episodeIndex, position);
      counts[decisionFor(episode.episodeIndex)]++;
      const names = episode.tasks || [];
      for (const name of names) {
        const task = String(name || '').trim();
        if (task) tasks.set(task, (tasks.get(task) || 0) + 1);
      }
      return `${episode.episodeIndex} ${episode.platformEpisodeId ?? ''} ${names.join(' ')}`.toLowerCase();
    });
    const sortedTasks = [...tasks].sort((a, b) => b[1] - a[1]);
    let query = '';
    let decision = 'all';
    let filtered = episodes;
    let page = 0;

    // Keep original dataset ordering for non-contiguous IDs and for a
    // selection that has just left the active decision filter.
    function positionOf(index) {
      const target = byIndex.get(index);
      if (target == null) return 0;
      if (filtered === episodes) return target;
      let lo = 0, hi = filtered.length;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (byIndex.get(filtered[mid].episodeIndex) < target) lo = mid + 1;
        else hi = mid;
      }
      return lo;
    }

    function apply() {
      filtered = !query && decision === 'all' ? episodes : episodes.filter((ep, position) =>
        (!query || searchText[position].includes(query)) &&
        (decision === 'all' || decisionFor(ep.episodeIndex) === decision));
    }

    function view(requested = page) {
      const slice = pageOf(filtered, requested, pageSize);
      page = slice.page;
      return slice;
    }

    function adjacent(index, delta) {
      const at = positionOf(index);
      const offset = delta > 0 && filtered[at]?.episodeIndex !== index ? 0 : delta;
      return filtered[at + offset]?.episodeIndex;
    }

    return {
      counts, sortedTasks, view, adjacent,
      get matches() { return filtered; },
      filter(text, status) {
        query = text.trim().toLowerCase();
        decision = status;
        apply();
        page = 0;
      },
      reveal(index) {
        const at = positionOf(index);
        if (filtered[at]?.episodeIndex === index) page = Math.floor(at / pageSize);
      },
      decisionChanged(previous, next) {
        counts[previous]--;
        counts[next]++;
      },
      refresh(recount = false) {
        if (recount) {
          counts.pass = counts.quarantine = counts.review = 0;
          for (const { episodeIndex } of episodes) counts[decisionFor(episodeIndex)]++;
        }
        if (decision !== 'all') apply();
      },
    };
  }

  function indexLabels(labels) {
    const byEpisode = new Map();
    const counts = new Map();
    for (const label of labels) {
      const id = Number(label.episode_index);
      if (!Number.isInteger(id)) continue;
      if (!byEpisode.has(id)) byEpisode.set(id, []);
      byEpisode.get(id).push(label);
      for (const tag of label.tags || []) counts.set(tag, (counts.get(tag) || 0) + 1);
    }
    const topTags = [...counts].sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0]))).slice(0, 5);
    return { byEpisode, total: labels.length, episodes: byEpisode.size, topTags };
  }

  window.EmbodyReview = { createReview, indexLabels };
})();
