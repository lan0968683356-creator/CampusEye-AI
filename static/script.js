'use strict';
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

// ---------- 資安：本機存取權杖（只存在這次的視窗記憶體，並從網址列移除） ----------
const TOKEN = (() => {
  const url = new URL(location.href);
  const t = url.searchParams.get('t');
  if (t) {
    sessionStorage.setItem('ce_t', t);
    url.searchParams.delete('t');
    history.replaceState(null, '', url.pathname + url.hash);
  }
  return t || sessionStorage.getItem('ce_t') || '';
})();

async function api(url, options = {}, allowFail = false) {
  const headers = { 'X-CE-Token': TOKEN, ...(options.headers || {}) };
  if (options.body && !(options.body instanceof FormData)) headers['Content-Type'] = 'application/json';
  const res = await fetch(url, { ...options, headers, cache: 'no-store' });
  let data = {};
  try { data = await res.json(); } catch { /* 非 JSON 回應 */ }
  if (!res.ok || (data.ok === false && !allowFail)) throw new Error(data.message || `請求失敗（${res.status}）`);
  return data;
}
const post = (url, body, allowFail = false) => api(url, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }, allowFail);

function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
// 簡易 Markdown：標題、條列、粗體、引用（先跳脫，避免 AI 回答中夾帶 HTML）
function md(text) {
  const lines = esc(text).split(/\r?\n/);
  let html = '', inList = false;
  for (const raw of lines) {
    const line = raw.trim();
    const bold = (s) => s.replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
    if (/^[-*•]\s+/.test(line)) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += `<li>${bold(line.replace(/^[-*•]\s+/, ''))}</li>`;
      continue;
    }
    if (inList) { html += '</ul>'; inList = false; }
    if (/^#{1,6}\s+/.test(line)) html += `<h3>${bold(line.replace(/^#{1,6}\s+/, ''))}</h3>`;
    else if (/^&gt;\s?/.test(line)) html += `<blockquote>${bold(line.replace(/^&gt;\s?/, ''))}</blockquote>`;
    else if (line) html += `<p>${bold(line)}</p>`;
  }
  if (inList) html += '</ul>';
  return html;
}
function feedback(msg, error = false) {
  const el = $('#feedback');
  el.textContent = msg;
  el.classList.toggle('error', error);
}

$('#today').textContent = new Intl.DateTimeFormat('zh-TW', { month: 'long', day: 'numeric', weekday: 'long' }).format(new Date());

// ---------- 導覽列：捲動時標示目前區塊 ----------
const sections = [...$$('.nav')].map((a) => document.querySelector(a.getAttribute('href')));
const navObserver = new IntersectionObserver((entries) => {
  entries.forEach((e) => {
    if (!e.isIntersecting) return;
    $$('.nav').forEach((a) => a.classList.toggle('active', a.getAttribute('href') === '#' + e.target.id));
  });
}, { rootMargin: '-40% 0px -55% 0px' });
sections.forEach((s) => s && navObserver.observe(s));

// ---------- 監測狀態 ----------
let lastStatus = null;
function setVideo(active) {
  const img = $('#video');
  if (active) {
    if (img.hidden) img.src = `/api/video?t=${encodeURIComponent(TOKEN)}&n=${Date.now()}`;
    img.hidden = false; $('#cameraPlaceholder').hidden = true;
  } else {
    img.hidden = true; img.removeAttribute('src'); $('#cameraPlaceholder').hidden = false;
  }
}
function renderStatus(s) {
  lastStatus = s;
  const m = s.mode;
  const pill = $('#modePill');
  pill.className = 'pill ' + (['camera', 'video'].includes(m) ? 'real' : m === 'demo' ? 'demo' : '');
  pill.textContent = { camera: '● 攝影機分析中', video: '● 影片分析中', demo: '● 示範模式（模擬資料）' }[m] || '○ 系統已停止';
  const chip = $('#liveChip');
  chip.textContent = { camera: '即時', video: '影片', demo: '示範' }[m] || '未啟動';
  chip.className = 'chip' + (s.running ? ' live' : '');
  $('#detectorInfo').textContent = '偵測引擎：' + (s.detector || '未知');
  $('#currentCount').textContent = s.running ? s.count : '—';
  $('#limitCount').textContent = s.threshold;
  if (document.activeElement !== $('#threshold')) $('#threshold').value = s.threshold;
  $('#lastUpdate').textContent = '更新 ' + new Date().toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  setVideo(['camera', 'video'].includes(m) && s.running);
  $('#cameraPlaceholder strong').textContent = m === 'demo' && s.running ? '示範模式沒有影像' : '尚未啟動影像';
  $('#cameraPlaceholder p').textContent = m === 'demo' && s.running ? '示範模式只產生模擬人數，用來展示儀表板與預測' : '啟動攝影機或上傳影片後，畫面會顯示在這裡';
  let body;
  if (!s.running) body = (s.message || '').includes('完成') ? '影片分析完成，結果已加入今日統計。' : '啟動攝影機、上傳影片或示範模式開始監測。';
  else if (s.count >= s.threshold) body = `已達 ${s.threshold} 人的提醒門檻，建議查看現場動線。`;
  else body = `低於 ${s.threshold} 人的提醒門檻，狀態穩定。`;
  $('#insightBody').textContent = body;
  if (s.error) feedback(s.error, true);
}

// ---------- 圖表：實際（青）＋預測（紫色虛線） ----------
let chart;
function makeChart() {
  if (!window.Chart) return;
  Chart.defaults.color = '#8A99BA';
  Chart.defaults.font.family = '"Microsoft JhengHei UI","Microsoft JhengHei",system-ui,sans-serif';
  chart = new Chart($('#trendChart'), {
    type: 'line',
    data: { labels: Array.from({ length: 24 }, (_, h) => `${String(h).padStart(2, '0')}:00`), datasets: [
      { label: '實際平均', data: [], borderColor: '#4CC9F0', backgroundColor: 'rgba(76,201,240,.08)', borderWidth: 2, pointRadius: 2, tension: .35, fill: true, spanGaps: false },
      { label: 'AI 預測', data: [], borderColor: '#A78BFA', borderDash: [6, 5], borderWidth: 2, pointRadius: 3, pointBackgroundColor: '#A78BFA', tension: .35, fill: false, spanGaps: true },
    ] },
    options: {
      maintainAspectRatio: false, animation: false,
      interaction: { mode: 'index', intersect: false },
      plugins: { legend: { display: false }, tooltip: { backgroundColor: '#17223F', borderColor: '#233152', borderWidth: 1, padding: 10 } },
      scales: {
        x: { grid: { color: 'rgba(35,49,82,.45)' }, ticks: { maxTicksLimit: 12 } },
        y: { beginAtZero: true, grid: { color: 'rgba(35,49,82,.45)' }, ticks: { precision: 0 } },
      },
    },
  });
}
let lastForecast = null;
function updateChart(hist) {
  if (!chart) return;
  if (hist) chart.data.datasets[0].data = hist.chart.map((c) => c.people);
  const pred = Array(24).fill(null);
  if (lastForecast?.ready) {
    const now = new Date().getHours();
    lastForecast.points.forEach((p) => {
      const h = parseInt(p.hour, 10);
      if (h > now && p.value !== null) pred[h] = p.value;   // 只畫今天剩下的時段
    });
    const actualNow = chart.data.datasets[0].data[now];
    if (actualNow !== null && actualNow !== undefined) pred[now] = actualNow;   // 讓預測線接在實際線後面
  }
  chart.data.datasets[1].data = pred;
  chart.update('none');
}

// ---------- 今日統計與提醒 ----------
async function updateHistory() {
  try {
    const d = await api('/api/history');
    $('#avgCount').textContent = d.avg_count_today;
    $('#peakCount').textContent = d.peak_count_today;
    updateChart(d);
    const list = $('#eventsList');
    list.replaceChildren();
    if (!d.alerts.length) { list.innerHTML = '<div class="empty">尚無提醒紀錄</div>'; return; }
    d.alerts.forEach((ev) => {
      const row = document.createElement('div');
      row.className = 'event';
      const src = { demo: '模擬', video: '影片', camera: '攝影機' }[ev.mode] || ev.mode;
      row.innerHTML = `<span>偵測 ${esc(ev.count)} 人，達到門檻（${esc(src)}）</span><time>${esc(ev.ts.replace('T', ' ').slice(5, 16))}</time>`;
      list.append(row);
    });
  } catch (e) { console.error(e); }
}

// ---------- AI 擁擠預測 ----------
async function updateForecast() {
  try {
    const f = await api('/api/forecast');
    lastForecast = f;
    const ribbon = $('#fcRibbon');
    ribbon.replaceChildren();
    if (!f.ready) {
      ribbon.innerHTML = `<div class="empty-fc"><span>${esc(f.message)}</span><button class="btn" id="fcSim">產生 7 天模擬資料</button></div>`;
      $('#fcSim').addEventListener('click', makeSim);
      $('#fcSummary').textContent = '收集更多天的監測資料後，預測會越來越準。';
      $('#fcMeta').textContent = 'AI 擁擠預測';
      $('#maeValue').textContent = '—';
      updateChart();
      return;
    }
    const max = Math.max(1, (lastStatus?.threshold || 4) * 1.3, ...f.points.map((p) => p.value || 0));
    f.points.forEach((p) => {
      const slot = document.createElement('div');
      const isBest = f.best && p.hour === f.best.hour;
      slot.className = `slot ${p.level}${isBest ? ' best' : ''}`;
      slot.setAttribute('role', 'listitem');
      const pct = p.value === null ? 0 : Math.max(6, Math.round((p.value / max) * 100));
      slot.innerHTML = `<div class="bar" style="height:${pct}%"></div>${isBest ? '<span class="tag">最不擠</span>' : ''}
        <span class="v">${p.value === null ? '—' : esc(p.value)}</span><span class="h">${esc(p.hour)}</span>`;
      slot.title = p.value === null ? '這個時段沒有歷史資料' : `${p.hour} 預測約 ${p.value} 人`;
      ribbon.append(slot);
    });
    $('#fcMeta').textContent = `根據 ${f.days} 天資料`;
    const parts = [`今天<b>${esc(f.trend)}</b>`];
    if (f.best) parts.push(`最不擠的時段是 <b>${esc(f.best.hour)}</b>（約 ${esc(f.best.value)} 人）`);
    if (f.busiest && f.busiest.level !== 'low') parts.push(`<b>${esc(f.busiest.hour)}</b> 最擠`);
    $('#fcSummary').innerHTML = parts.join('，') + '。';
    $('#maeValue').textContent = f.mae === null ? '—' : `±${f.mae}`;
    $('#maeNote').textContent = f.mae === null ? '至少需要 3 天資料' : `人，用 ${f.eval_points} 個時段驗證`;
    updateChart();
  } catch (e) { console.error(e); }
}

// ---------- AI 空間助理 ----------
const chatHistory = [];
function addMsg(text, cls) {
  const el = document.createElement('div');
  el.className = `msg ${cls}`;
  el.textContent = text;
  $('#chatLog').append(el);
  $('#chatLog').scrollTop = $('#chatLog').scrollHeight;
  return el;
}
async function ask(question) {
  question = question.trim();
  if (!question) return;
  addMsg(question, 'user');
  const wait = addMsg('分析中…', 'bot wait');
  $('#chatInput').value = '';
  try {
    const d = await post('/api/ai/chat', { question, history: chatHistory });
    wait.className = 'msg bot';
    wait.innerHTML = md(d.answer);
    chatHistory.push({ role: 'user', text: question }, { role: 'bot', text: d.answer });
  } catch (e) {
    wait.className = 'msg bot err';
    wait.textContent = e.message;
  }
}
$('#chatForm').addEventListener('submit', (e) => { e.preventDefault(); ask($('#chatInput').value); });
$$('#quickAsk .chip-btn').forEach((b) => b.addEventListener('click', () => ask(b.textContent)));
$$('.tab').forEach((t) => t.addEventListener('click', () => {
  $$('.tab').forEach((x) => { x.classList.toggle('active', x === t); x.setAttribute('aria-selected', x === t); });
  $('#tab-chat').hidden = t.dataset.tab !== 'chat';
  $('#tab-report').hidden = t.dataset.tab !== 'report';
}));
$('#makeReport').addEventListener('click', async () => {
  const btn = $('#makeReport');
  btn.disabled = true; btn.textContent = '產生中…';
  try {
    const d = await post('/api/ai/report');
    $('#reportBody').innerHTML = (d.offline ? '<p class="muted">離線規則報告（未使用生成式 AI）</p>' : '') + md(d.report);
  } catch (e) { $('#reportBody').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
  finally { btn.disabled = false; btn.textContent = '重新產生報告'; }
});
$('.preview').addEventListener('toggle', async (e) => {
  if (!e.target.open) return;
  try {
    const d = await api('/api/ai/preview');
    $('#previewBox').textContent = JSON.stringify(d.context, null, 2);
  } catch (err) { $('#previewBox').textContent = err.message; }
});

// ---------- 資安防護中心 ----------
function setGuard(ok, title, text) {
  $('#guardBadge').className = 'guard ' + (ok ? 'ok' : 'bad');
  $('#guardTitle').textContent = title;
  $('#guardText').textContent = text;
}
function showVerify(r) {
  const b = $('#verifyBanner');
  b.hidden = false;
  b.className = 'verify-banner ' + (r.ok ? 'ok' : 'bad');
  b.textContent = (r.ok ? '✓ ' : '✕ ') + r.message;
  setGuard(r.ok, r.ok ? '紀錄完整' : '偵測到竄改', r.ok ? `${r.total} 筆紀錄通過驗證` : `第 ${r.broken_id} 筆紀錄異常`);
  $('#repairDemo').hidden = r.ok;
}
async function updateSecurity() {
  try {
    const s = await api('/api/security/status');
    const c = s.chain;
    const items = [
      [c.ok ? '' : 'bad', '防竄改稽核紀錄', c.ok ? `SHA-256 雜湊鏈，${c.total} 筆全部通過` : c.message],
      ['', '本機存取權杖', s.token],
      ['', '連線來源限制', s.host_lock],
      ['', '網頁安全政策', s.csp],
      [s.key_protection.startsWith('Windows') ? '' : 'warn', 'API 金鑰保護', s.has_key ? s.key_protection : `尚未設定金鑰；保護方式：${s.key_protection}`],
      ['', '影像處理政策', s.video_policy],
    ];
    $('#secChecks').innerHTML = items.map(([cls, t, d]) => `<li class="${cls}"><div><b>${esc(t)}</b><span>${esc(d)}</span></div></li>`).join('');
    setGuard(c.ok, c.ok ? '紀錄完整' : '偵測到竄改', c.ok ? `${c.total} 筆紀錄通過驗證` : `第 ${c.broken_id} 筆紀錄異常`);
    if (!c.ok) $('#repairDemo').hidden = false;
    const a = await api('/api/security/audit');
    $('#auditBody').innerHTML = a.rows.map((r) => `<tr class="${String(r.detail).includes('已被竄改') ? 'tampered' : ''}">
      <td>${esc(r.id)}</td><td>${esc(r.ts.replace('T', ' ').slice(5, 19))}</td><td>${esc(r.event)}</td>
      <td>${esc(r.detail)}</td><td class="hash">${esc(r.hash)}</td></tr>`).join('') || '<tr><td colspan="5" class="muted">尚無紀錄</td></tr>';
  } catch (e) { console.error(e); }
}
$('#verifyChain').addEventListener('click', async () => {
  try { showVerify(await post('/api/security/verify', undefined, true)); await updateSecurity(); } catch (e) { feedback(e.message, true); }
});
$('#tamperDemo').addEventListener('click', async () => {
  try {
    const d = await post('/api/security/tamper-demo');
    $('#verifyBanner').hidden = false;
    $('#verifyBanner').className = 'verify-banner bad';
    $('#verifyBanner').textContent = d.message;
    await updateSecurity();
  } catch (e) { feedback(e.message, true); }
});
$('#repairDemo').addEventListener('click', async () => {
  try { await post('/api/security/repair-demo'); showVerify(await post('/api/security/verify', undefined, true)); await updateSecurity(); } catch (e) { feedback(e.message, true); }
});

// ---------- 系統設定 ----------
let providers = {};
function fillProvider(key, saved) {
  const p = providers[key];
  $('#aiHelp').textContent = p.help;
  $('#aiModel').value = saved?.model ?? p.model;
  $('#aiBackup').value = saved?.backup ?? p.backup;
  $('#aiUrl').value = saved?.base_url ?? p.base_url;
  const none = key === 'none';
  ['#aiModel', '#aiBackup', '#aiUrl', '#aiKey'].forEach((s) => { $(s).disabled = none; });
  $('#aiKey').disabled = none || !p.need_key;
  $('#aiUrlWrap').hidden = !['ollama', 'openai', 'custom'].includes(key);
}
async function loadAiSettings() {
  try {
    const s = await api('/api/ai/settings');
    providers = s.providers;
    $('#aiProvider').innerHTML = Object.entries(providers).map(([k, v]) => `<option value="${esc(k)}">${esc(v.name)}</option>`).join('');
    $('#aiProvider').value = s.provider;
    fillProvider(s.provider, s);
    $('#aiKey').value = '';
    $('#aiKey').placeholder = s.has_key ? '已加密保存（留空表示不變）' : '貼上 API 金鑰';
    $('#aiKeyNote').textContent = `金鑰保護方式：${s.key_protection}。金鑰不會出現在畫面、紀錄或傳給 AI 的內容中。`;
    $('#aiStatus').textContent = s.provider === 'none' ? '尚未設定生成式 AI，可在系統設定選擇服務' : `使用 ${providers[s.provider].name}，只傳匿名統計數字`;
  } catch (e) { console.error(e); }
}
$('#aiProvider').addEventListener('change', (e) => fillProvider(e.target.value));
async function run(btn, action, after) {
  btn.disabled = true;
  try { const d = await action(); feedback(d.message || '完成'); if (after) await after(); }
  catch (e) { feedback(e.message, true); }
  finally { btn.disabled = false; }
}
$('#saveAi').addEventListener('click', (e) => run(e.target, () => post('/api/ai/settings', {
  provider: $('#aiProvider').value, model: $('#aiModel').value, backup: $('#aiBackup').value,
  base_url: $('#aiUrl').value, api_key: $('#aiKey').value,
}), async () => { await loadAiSettings(); await updateSecurity(); }));
$('#testAi').addEventListener('click', (e) => run(e.target, () => post('/api/ai/test')));
$('#clearKey').addEventListener('click', (e) => run(e.target, () => post('/api/ai/settings', {
  provider: $('#aiProvider').value, model: $('#aiModel').value, backup: $('#aiBackup').value, base_url: $('#aiUrl').value, clear_key: true,
}), async () => { await loadAiSettings(); await updateSecurity(); }));
$('#saveSettings').addEventListener('click', (e) => run(e.target, () => post('/api/settings', {
  threshold: Number($('#threshold').value), detector_choice: $('#detectorChoice').value,
  view_mode: $('#viewMode').value, camera_url: $('#cameraUrl').value.trim(),
}), async () => { await loadModels(); await refreshAll(); }));
async function loadModels() {
  try {
    const d = await api('/api/models');
    $('#detectorChoice').innerHTML = d.choices.map((c) => `<option value="${esc(c.key)}">${esc(c.label)}${c.available ? '' : '（尚未下載）'}</option>`).join('');
    $('#detectorChoice').value = d.current;
    const missing = d.choices.filter((c) => !c.available).map((c) => c.file);
    $('#modelHint').textContent = missing.length
      ? `尚未下載：${missing.join('、')}。執行資料夾裡的 Download_AI_Model.bat 就能下載。骨架模型可以顯示人的姿勢，也能搭配隱私骨架模式。`
      : '所有模型都已下載。骨架模型可以顯示人的姿勢，搭配隱私骨架模式就完全看不到真實影像。';
    if (lastStatus) { $('#viewMode').value = lastStatus.view_mode; $('#cameraUrl').value = lastStatus.camera_url || ''; }
  } catch (e) { console.error(e); }
}
async function makeSim() { try { const d = await post('/api/demo-history'); feedback(d.message); await refreshAll(); } catch (e) { feedback(e.message, true); } }
$('#makeSim').addEventListener('click', makeSim);
$('#clearSim').addEventListener('click', (e) => run(e.target, () => api('/api/demo-history', { method: 'DELETE' }), refreshAll));

// ---------- 監測控制 ----------
$('#startCamera').addEventListener('click', (e) => run(e.target, () => post('/api/start', { mode: 'camera', camera_index: Number($('#cameraIndex').value) }), refreshAll));
$('#startDemo').addEventListener('click', (e) => run(e.target, () => post('/api/start', { mode: 'demo' }), refreshAll));
$('#stop').addEventListener('click', (e) => run(e.target, () => post('/api/stop'), refreshAll));
$('#analyzeVideo').addEventListener('click', async () => {
  const f = $('#videoFile').files[0];
  if (!f) { feedback('請先選擇影片檔案。', true); return; }
  if (f.size > 150 * 1024 * 1024) { feedback('影片超過 150 MB，請選擇較短的影片。', true); return; }
  const btn = $('#analyzeVideo');
  btn.disabled = true; btn.textContent = '上傳中…';
  try {
    const form = new FormData(); form.append('file', f);
    const d = await api('/api/upload-video', { method: 'POST', body: form });
    feedback(d.message); await refreshAll();
  } catch (e) { feedback(e.message, true); }
  finally { btn.disabled = false; btn.textContent = '開始分析影片'; }
});

async function updateStatus() {
  try { renderStatus(await api('/api/status')); }
  catch (e) { feedback('無法連接本機後端：' + e.message, true); }
}
async function refreshAll() {
  await updateStatus();
  await Promise.all([updateHistory(), updateForecast(), updateSecurity()]);
}

makeChart();
refreshAll().then(loadModels);
loadAiSettings();
setInterval(updateStatus, 2000);
setInterval(updateHistory, 12000);
setInterval(updateForecast, 30000);
setInterval(updateSecurity, 15000);
