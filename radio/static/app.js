/**
 * 全球电台探索 - 前端逻辑
 */

// ======== 全局状态 ========
const STATE = {
  currentView: 'home',
  regions: null,
  majorTags: null,
  currentRegion: '亚洲',
  currentCountry: null,
  currentGenre: null,
  currentPage: { regions: 0, genres: 0, search: 0 },
  playerStation: null,
  isPlaying: false,
  searchParams: { name: '', country: '', tag: '' },
};

// ======== API 辅助 ========
// 根据当前挂载路径计算 API 前缀（兼容独立运行与门户 /radio 子路径）
const PREFIX = location.pathname.split('/')[1] ? '/' + location.pathname.split('/')[1] : '';

const API = {
  async get(path) {
    const resp = await fetch(`${PREFIX}/api${path}`);
    if (!resp.ok) throw new Error(`API Error: ${resp.status}`);
    return resp.json();
  },
  async post(path) {
    // 静默上报，不阻塞
    try { await fetch(`${PREFIX}/api${path}`, { method: 'POST' }); } catch {}
  },
  countries: () => API.get('/countries'),
  tags: (limit) => API.get(`/tags?limit=${limit || 100}`),
  regions: () => API.get('/regions'),
  majorTags: () => API.get('/major-tags'),
  stats: () => API.get('/stats'),
  stationsByCountry: (country, limit, offset) =>
    API.get(`/stations/bycountry/${encodeURIComponent(country)}?limit=${limit || 50}&offset=${offset || 0}`),
  stationsByTag: (tag, limit, offset) =>
    API.get(`/stations/bytag/${encodeURIComponent(tag)}?limit=${limit || 50}&offset=${offset || 0}`),
  search: (params, limit, offset) => {
    const q = new URLSearchParams({ ...params, limit: limit || 50, offset: offset || 0 });
    return API.get(`/stations/search?${q}`);
  },
  topClick: (limit) => API.get(`/stations/topclick?limit=${limit || 30}`),
  languages: () => API.get('/languages'),
  click: (uuid) => API.post(`/click/${uuid}`),
};

// ======== DOM 引用 ========
const $ = (id) => document.getElementById(id);
const $$ = (sel) => document.querySelectorAll(sel);

// ======== 视图切换 ========
function switchView(view) {
  STATE.currentView = view;
  // 更新导航按钮
  $$('.nav-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.view === view);
  });
  // 切换视图
  $$('.view').forEach(v => v.classList.remove('active'));
  const target = $(`view-${view}`);
  if (target) target.classList.add('active');

  // 按需加载数据
  if (view === 'regions' && !STATE.regions) loadRegions();
  if (view === 'genres' && !STATE.majorTags) loadGenres();
  if (view === 'search') initSearchForm();
  if (view === 'home') loadTopStations();
}

// ======== 加载指示器 ========
function showLoading(show) {
  $('loadingOverlay').classList.toggle('hidden', !show);
}

// ======== 首页 ========
async function loadTopStations() {
  const container = $('topStationsContainer');
  try {
    const data = await API.topClick(20);
    if (!data || data.length === 0) {
      container.innerHTML = '';
      return;
    }
    // 过滤掉无效电台
    const valid = data.filter(s => s.url_resolved && s.lastcheckok !== 0);
    container.innerHTML = `
      <div class="view-header" style="margin-top: 8px;">
        <h3>🔥 全球热门电台</h3>
      </div>
      <div class="station-grid">${valid.slice(0, 12).map(renderStationCard).join('')}</div>
    `;
    attachStationEvents(container);
  } catch (e) {
    container.innerHTML = '';
  }
}

// ======== 地区浏览 ========
async function loadRegions() {
  try {
    STATE.regions = await API.regions();
    renderRegionTabs();
    renderCountries(STATE.currentRegion);
  } catch (e) {
    showError('regions', '加载地区数据失败，请刷新重试');
  }
}

function renderRegionTabs() {
  const container = $('regionTabs');
  const regionNames = Object.keys(STATE.regions.regions);
  container.innerHTML = regionNames.map(name => `
    <button class="tab-btn ${name === STATE.currentRegion ? 'active' : ''}"
            onclick="selectRegion('${name}')">
      ${name}
      <span class="tab-count">(${STATE.regions.regions[name].length})</span>
    </button>
  `).join('');
}

function selectRegion(name) {
  STATE.currentRegion = name;
  STATE.currentCountry = null;
  STATE.currentPage.regions = 0;
  $$('#regionTabs .tab-btn').forEach(btn => btn.classList.toggle('active', btn.textContent.trim().startsWith(name)));
  renderCountries(name);
  $('regionStations').innerHTML = '';
}

function renderCountries(regionName) {
  const container = $('countryList');
  const countries = STATE.regions.regions[regionName] || [];
  if (countries.length === 0) {
    container.innerHTML = '<div class="empty-state"><p>暂无数据</p></div>';
    return;
  }
  container.innerHTML = countries.map(c => `
    <div class="country-item" onclick="selectCountry('${escapeStr(c.name)}', ${c.stationcount})">
      <span class="country-name">${c.name}</span>
      <span class="country-count">${c.stationcount.toLocaleString()} 个电台</span>
    </div>
  `).join('');
}

let countryLoadInProgress = false;

async function selectCountry(name, count) {
  if (countryLoadInProgress) return;
  STATE.currentCountry = name;
  STATE.currentPage.regions = 0;
  countryLoadInProgress = true;
  showLoading(true);
  try {
    const data = await API.stationsByCountry(name, 50, 0);
    const container = $('regionStations');
    if (!data || data.length === 0) {
      container.innerHTML = `<div class="empty-state"><p>${name} 暂无可用电台</p></div>`;
    } else {
      container.innerHTML = `
        <div class="view-header">
          <h3>📍 ${name} <span style="font-size:0.85rem;color:var(--text-dim);font-weight:400;">(${count.toLocaleString()} 个电台)</span></h3>
        </div>
        <div class="station-grid">${data.filter(s => s.url_resolved).map(renderStationCard).join('')}</div>
        ${data.length >= 50 ? `<div class="pagination">
          <button onclick="loadMoreCountries('prev')" disabled>上一页</button>
          <span>第 1 页</span>
          <button onclick="loadMoreCountries('next')">下一页 ›</button>
        </div>` : ''}
      `;
      attachStationEvents(container);
    }
  } catch (e) {
    $('regionStations').innerHTML = `<div class="empty-state"><p>加载失败</p></div>`;
  } finally {
    showLoading(false);
    countryLoadInProgress = false;
  }
}

async function loadMoreCountries(dir) {
  if (countryLoadInProgress || !STATE.currentCountry) return;
  const page = STATE.currentPage.regions;
  const newPage = dir === 'next' ? page + 1 : Math.max(0, page - 1);
  STATE.currentPage.regions = newPage;
  countryLoadInProgress = true;
  showLoading(true);
  try {
    const data = await API.stationsByCountry(STATE.currentCountry, 50, newPage * 50);
    const container = $('regionStations');
    const grid = container.querySelector('.station-grid');
    if (grid) {
      grid.innerHTML = data.filter(s => s.url_resolved).map(renderStationCard).join('');
      attachStationEvents(grid);
    }
    const pagination = container.querySelector('.pagination');
    if (pagination) {
      pagination.innerHTML = `
        <button onclick="loadMoreCountries('prev')" ${newPage === 0 ? 'disabled' : ''}>‹ 上一页</button>
        <span>第 ${newPage + 1} 页</span>
        <button onclick="loadMoreCountries('next')" ${data.length < 50 ? 'disabled' : ''}>下一页 ›</button>
      `;
    }
  } catch (e) {
    STATE.currentPage.regions = page; // 回滚
  } finally {
    showLoading(false);
    countryLoadInProgress = false;
  }
}

// ======== 类型浏览 ========
async function loadGenres() {
  try {
    STATE.majorTags = await API.majorTags();
    renderGenreChips();
  } catch (e) {
    showError('genres', '加载类型数据失败');
  }
}

function renderGenreChips() {
  const container = $('genreChips');
  const tags = STATE.majorTags.tags;
  container.innerHTML = Object.entries(tags).map(([cn, en]) => `
    <span class="genre-chip ${en === STATE.currentGenre ? 'active' : ''}"
          onclick="selectGenre('${en}', '${cn}')">${cn}</span>
  `).join('');
}

let genreLoadInProgress = false;

async function selectGenre(tag, cn) {
  if (genreLoadInProgress) return;
  STATE.currentGenre = tag;
  STATE.currentPage.genres = 0;
  genreLoadInProgress = true;
  showLoading(true);
  // 高亮当前标签
  $$('.genre-chip').forEach(c => c.classList.toggle('active', c.dataset?.genre === tag));

  try {
    const data = await API.stationsByTag(tag, 50, 0);
    const container = $('genreStations');
    if (!data || data.length === 0) {
      container.innerHTML = `<div class="empty-state"><p>"${cn}" 类型暂无可用电台</p></div>`;
    } else {
      container.innerHTML = `
        <div class="view-header">
          <h3>🎵 ${cn} <span style="font-size:0.85rem;color:var(--text-dim);font-weight:400;">(找到 ${data.length}+ 个电台)</span></h3>
        </div>
        <div class="station-grid">${data.filter(s => s.url_resolved).map(renderStationCard).join('')}</div>
        ${data.length >= 50 ? `<div class="pagination">
          <button onclick="loadMoreGenres('prev')" disabled>‹ 上一页</button>
          <span>第 1 页</span>
          <button onclick="loadMoreGenres('next')">下一页 ›</button>
        </div>` : ''}
      `;
      attachStationEvents(container);
    }
  } catch (e) {
    $('genreStations').innerHTML = `<div class="empty-state"><p>加载失败</p></div>`;
  } finally {
    showLoading(false);
    genreLoadInProgress = false;
  }
}

async function loadMoreGenres(dir) {
  if (genreLoadInProgress || !STATE.currentGenre) return;
  const page = STATE.currentPage.genres;
  const newPage = dir === 'next' ? page + 1 : Math.max(0, page - 1);
  STATE.currentPage.genres = newPage;
  genreLoadInProgress = true;
  showLoading(true);
  try {
    const data = await API.stationsByTag(STATE.currentGenre, 50, newPage * 50);
    const container = $('genreStations');
    const grid = container.querySelector('.station-grid');
    if (grid) {
      grid.innerHTML = data.filter(s => s.url_resolved).map(renderStationCard).join('');
      attachStationEvents(grid);
    }
    const pagination = container.querySelector('.pagination');
    if (pagination) {
      pagination.innerHTML = `
        <button onclick="loadMoreGenres('prev')" ${newPage === 0 ? 'disabled' : ''}>‹ 上一页</button>
        <span>第 ${newPage + 1} 页</span>
        <button onclick="loadMoreGenres('next')" ${data.length < 50 ? 'disabled' : ''}>下一页 ›</button>
      `;
    }
  } catch (e) {
    STATE.currentPage.genres = page;
  } finally {
    showLoading(false);
    genreLoadInProgress = false;
  }
}

// ======== 搜索 ========
async function initSearchForm() {
  try {
    const [countries, tags] = await Promise.all([API.countries(), API.tags(50)]);
    const countrySelect = $('searchCountry');
    // 保留第一个空选项
    countrySelect.innerHTML = '<option value="">所有国家/地区</option>' +
      countries.filter(c => c.stationcount > 0).map(c =>
        `<option value="${escapeHtml(c.name)}">${escapeHtml(c.name)} (${c.stationcount})</option>`
      ).join('');

    const tagSelect = $('searchTag');
    tagSelect.innerHTML = '<option value="">所有类型</option>' +
      tags.filter(t => t.stationcount > 0).map(t =>
        `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)} (${t.stationcount})</option>`
      ).join('');
  } catch (e) {
    // 搜索表单加载失败不影响使用
  }
  // 回车搜索
  $('searchInput').addEventListener('keydown', e => { if (e.key === 'Enter') doSearch(); });
}

let searchInProgress = false;

async function doSearch(page) {
  if (searchInProgress) return;
  const name = $('searchInput').value.trim();
  const country = $('searchCountry').value;
  const tag = $('searchTag').value;

  if (!name && !country && !tag) {
    $('searchResults').innerHTML = '<div class="empty-state"><p>请输入搜索关键词或选择筛选条件</p></div>';
    return;
  }

  const targetPage = page || 0;
  STATE.currentPage.search = targetPage;
  STATE.searchParams = { name, country, tag };
  searchInProgress = true;
  showLoading(true);

  try {
    const params = {};
    if (name) params.name = name;
    if (country) params.country = country;
    if (tag) params.tag = tag;

    const data = await API.search(params, 50, targetPage * 50);
    const container = $('searchResults');
    if (!data || data.length === 0) {
      container.innerHTML = '<div class="empty-state"><div class="icon">📡</div><p>未找到匹配的电台，试试其他关键词</p></div>';
    } else {
      container.innerHTML = `
        <div class="view-header">
          <h3>搜索结果 <span style="font-size:0.85rem;color:var(--text-dim);font-weight:400;">(找到 ${data.length}+ 个电台)</span></h3>
        </div>
        <div class="station-grid">${data.filter(s => s.url_resolved).map(renderStationCard).join('')}</div>
        ${data.length >= 50 ? `<div class="pagination">
          <button onclick="doSearch(${targetPage - 1})" ${targetPage === 0 ? 'disabled' : ''}>‹ 上一页</button>
          <span>第 ${targetPage + 1} 页</span>
          <button onclick="doSearch(${targetPage + 1})" ${data.length < 50 ? 'disabled' : ''}>下一页 ›</button>
        </div>` : ''}
      `;
      attachStationEvents(container);
    }
  } catch (e) {
    $('searchResults').innerHTML = '<div class="empty-state"><p>搜索失败，请稍后重试</p></div>';
  } finally {
    showLoading(false);
    searchInProgress = false;
  }
}

// ======== 电台卡片渲染 ========
function renderStationCard(s) {
  const name = s.name || '未知电台';
  const tags = (s.tags || '').split(',').filter(Boolean).slice(0, 3);
  const codec = s.codec || '';
  const bitrate = s.bitrate ? `${s.bitrate} kbps` : '';
  const favicon = s.favicon || '';
  const country = s.country || '';
  const isPlaying = STATE.playerStation?.stationuuid === s.stationuuid && STATE.isPlaying;
  const urlResolved = s.url_resolved || s.url || '';

  return `
    <div class="station-card ${isPlaying ? 'playing' : ''}" data-uuid="${s.stationuuid}"
         data-url="${escapeAttr(urlResolved)}"
         data-name="${escapeAttr(name)}"
         data-favicon="${escapeAttr(favicon)}"
         data-codec="${escapeAttr(codec)}"
         data-bitrate="${bitrate}"
         data-tags="${escapeAttr(tags.join(', '))}"
         data-country="${escapeAttr(country)}"
         onclick="playStation(this)">
      <div class="station-icon">
        ${favicon ? `<img src="${escapeAttr(favicon)}" alt="" loading="lazy" onerror="this.parentElement.textContent='📻'" />` : '📻'}
      </div>
      <div class="station-body">
        <div class="station-name">${escapeHtml(name)}</div>
        <div class="station-meta">
          ${country ? `<span>${escapeHtml(country)}</span>` : ''}
          ${tags.map(t => `<span class="tag">${escapeHtml(t.trim())}</span>`).join('')}
          ${codec ? `<span class="codec">${codec}</span>` : ''}
          ${bitrate ? `<span class="bitrate">${bitrate}</span>` : ''}
        </div>
      </div>
      <div class="station-action">
        <button class="play-icon ${isPlaying ? 'playing' : ''}" onclick="event.stopPropagation();playStation(this.closest('.station-card'))">
          ${isPlaying ? '⏸' : '▶'}
        </button>
      </div>
    </div>
  `;
}

function attachStationEvents(container) {
  // 事件已通过 onclick 绑定，无需额外处理
}

// ======== 播放器 ========
const audio = $('audioPlayer');
const player = $('player');

let isTryingToPlay = false;

function playStation(el) {
  const uuid = el.dataset.uuid;
  const url = el.dataset.url;
  const name = el.dataset.name;
  const favicon = el.dataset.favicon;
  const codec = el.dataset.codec;
  const bitrate = el.dataset.bitrate;
  const tags = el.dataset.tags;

  if (!url) return;

  // 如果点击的是当前播放的电台，切换暂停/播放
  if (STATE.playerStation?.stationuuid === uuid && audio.src) {
    togglePlay();
    return;
  }

  // 更新状态
  STATE.playerStation = { stationuuid: uuid, name, url, favicon, codec, bitrate, tags };
  STATE.isPlaying = false;

  // 更新UI高亮
  $$('.station-card.playing').forEach(c => {
    c.classList.remove('playing');
    const btn = c.querySelector('.play-icon');
    if (btn) btn.textContent = '▶';
  });
  el.classList.add('playing');
  const btn = el.querySelector('.play-icon');
  if (btn) btn.textContent = '⏸';

  // 显示播放器
  showPlayer(name, favicon, tags);

  // 开始播放
  startPlayback(url, name);
}

function showPlayer(name, favicon, tags) {
  $('playerName').textContent = name || '未知电台';
  $('playerTag').textContent = tags || '';
  const img = $('playerFavicon');
  if (favicon) {
    img.src = favicon;
    img.style.display = 'block';
    img.onerror = function() { this.style.display = 'none'; };
  } else {
    img.style.display = 'none';
  }
  $('playerBitrate').textContent = STATE.playerStation?.bitrate || '';
  player.classList.remove('hidden');
}

function startPlayback(url, name) {
  isTryingToPlay = true;
  setPlayerStatus('loading', '连接中...');

  // 上报点击
  if (STATE.playerStation) {
    API.click(STATE.playerStation.stationuuid);
  }

  // 直接加载原流URL，CSP已允许所有来源
  // HTTPS流可直接播放，HTTP流在Chrome中首次需点击地址栏盾牌→允许不安全内容
  audio.src = url;
  audio.volume = parseFloat($('volumeSlider').value) || 0.8;

  audio.play().then(() => {
    STATE.isPlaying = true;
    isTryingToPlay = false;
    setPlayerStatus('playing', '播放中');
    $('playBtn').textContent = '⏸';
    $('playBtn').classList.add('playing');
  }).catch(err => {
    isTryingToPlay = false;
    STATE.isPlaying = false;
    setPlayerStatus('error', '无法播放');
    $('playBtn').textContent = '▶';
    $('playBtn').classList.remove('playing');
    console.warn('播放失败:', name, err.message);
  });
}

function togglePlay() {
  if (audio.paused && audio.src) {
    audio.play().then(() => {
      STATE.isPlaying = true;
      setPlayerStatus('playing', '播放中');
      $('playBtn').textContent = '⏸';
      $('playBtn').classList.add('playing');
      updateCardsPlaying(true);
    }).catch(() => {});
  } else if (!audio.paused && audio.src) {
    audio.pause();
    STATE.isPlaying = false;
    setPlayerStatus('idle', '已暂停');
    $('playBtn').textContent = '▶';
    $('playBtn').classList.remove('playing');
    updateCardsPlaying(false);
  }
}

function updateCardsPlaying(playing) {
  $$('.station-card.playing').forEach(c => {
    const btn = c.querySelector('.play-icon');
    if (btn) btn.textContent = playing ? '⏸' : '▶';
  });
}

function setPlayerStatus(type, text) {
  const el = $('playerStatus');
  el.textContent = text;
  el.className = `status-${type}`;
}

function setVolume(val) {
  audio.volume = parseFloat(val);
}

function closePlayer() {
  audio.pause();
  audio.src = '';
  STATE.isPlaying = false;
  STATE.playerStation = null;
  player.classList.add('hidden');
  $$('.station-card.playing').forEach(c => {
    c.classList.remove('playing');
    const btn = c.querySelector('.play-icon');
    if (btn) btn.textContent = '▶';
  });
}

// 音频事件监听
audio.addEventListener('error', () => {
  if (isTryingToPlay) return; // 首次尝试尚未结束
  STATE.isPlaying = false;
  setPlayerStatus('error', '播放出错');
  $('playBtn').textContent = '▶';
  $('playBtn').classList.remove('playing');
  updateCardsPlaying(false);
});

audio.addEventListener('ended', () => {
  STATE.isPlaying = false;
  setPlayerStatus('idle', '已停止');
  $('playBtn').textContent = '▶';
  $('playBtn').classList.remove('playing');
  updateCardsPlaying(false);
});

audio.addEventListener('waiting', () => {
  if (STATE.isPlaying) setPlayerStatus('loading', '缓冲中...');
});

audio.addEventListener('canplay', () => {
  if (STATE.isPlaying) setPlayerStatus('playing', '播放中');
});

// ======== 工具函数 ========
function escapeHtml(str) {
  if (!str) return '';
  return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function escapeAttr(str) {
  if (!str) return '';
  return String(str).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function escapeStr(str) {
  if (!str) return '';
  return String(str).replace(/'/g, "\\'");
}

function showError(viewId, msg) {
  const container = $(viewId);
  if (container) container.innerHTML = `<div class="empty-state"><div class="icon">⚠️</div><p>${escapeHtml(msg)}</p></div>`;
}

// ======== 初始化 ========
async function init() {
  showLoading(true);
  try {
    const stats = await API.stats();
    const stationCount = (stats.stations || 0).toLocaleString();
    $('statsDisplay').textContent = `📡 ${stationCount} 个电台`;
  } catch (e) {
    $('statsDisplay').textContent = '📡 全球电台';
  } finally {
    showLoading(false);
  }
  loadTopStations();
}

window.addEventListener('DOMContentLoaded', init);
