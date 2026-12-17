(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    status: null,
    logs: [],
    stats: null,
    lastActionAt: 0,
  };

  const els = {
    connStatus: $('connStatus'),
    datasetRoot: $('datasetRoot'),
    statusBadge: $('statusBadge'),
    lastUpdate: $('lastUpdate'),
    scanId: $('scanId'),
    btnStart: $('btnStart'),
    btnPause: $('btnPause'),
    btnResume: $('btnResume'),
    btnStop: $('btnStop'),
    freshScan: $('freshScan'),
    actionMsg: $('actionMsg'),
    statRecorded: $('statRecorded'),
    statDiscovered: $('statDiscovered'),
    statDirsDone: $('statDirsDone'),
    statDirsPending: $('statDirsPending'),
    statErrors: $('statErrors'),
    statBytes: $('statBytes'),
    statSpeed: $('statSpeed'),
    statCheckpoint: $('statCheckpoint'),
    progressPct: $('progressPct'),
    progressBar: $('progressBar'),
    progressIndeterminate: $('progressIndeterminate'),
    currentDir: $('currentDir'),
    lastPath: $('lastPath'),
    filesRatio: $('filesRatio'),
    dirsRatio: $('dirsRatio'),
    driveBadge: $('driveBadge'),
    driveWarning: $('driveWarning'),
    infoRoot: $('infoRoot'),
    infoScope: $('infoScope'),
    infoLang: $('infoLang'),
    infoOutput: $('infoOutput'),
    infoDb: $('infoDb'),
    infoCp: $('infoCp'),
    extTableBody: $('extTableBody'),
    courseTableBody: $('courseTableBody'),
    validationStatus: $('validationStatus'),
    validationSummary: $('validationSummary'),
    diskInfo: $('diskInfo'),
    recentActivity: $('recentActivity'),
    logsBox: $('logsBox'),
    autoScrollLogs: $('autoScrollLogs'),
    logLevelFilter: $('logLevelFilter'),
    logSearch: $('logSearch'),
    btnRefreshStats: $('btnRefreshStats'),
    btnExport: $('btnExport'),
    btnExportInventory: $('btnExportInventory'),
    btnExportQueue: $('btnExportQueue'),
    btnExportCourses: $('btnExportCourses'),
    btnExportErrors: $('btnExportErrors'),
    btnValidate: $('btnValidate'),
    btnReport: $('btnReport'),
    btnRefreshLogs: $('btnRefreshLogs'),
    btnDownloadLogs: $('btnDownloadLogs'),
  };

  function fmtNum(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return 'N/A';
    return Number(n).toLocaleString();
  }
  function fmtBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) return 'N/A';
    const units = ['B','KB','MB','GB','TB','PB'];
    let v = Number(bytes);
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return (i === 0 ? String(Math.round(v)) : v.toFixed(2)) + ' ' + units[i];
  }
  function fmtDuration(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return 'N/A';
    sec = Math.max(0, Math.floor(Number(sec)));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h) return `${h}h ${m}m ${s}s`;
    if (m) return `${m}m ${s}s`;
    return `${s}s`;
  }
  function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function setConn(ok, text) {
    els.connStatus.innerHTML = `<span class="dot ${ok ? 'dot-green':'dot-red'}"></span><span>${escapeHtml(text)}</span>`;
  }
  function badgeClass(status) {
    const s = (status || 'IDLE').toUpperCase();
    if (s === 'RUNNING') return 'badge-running';
    if (s === 'PAUSED' || s === 'PAUSING') return 'badge-paused';
    if (s === 'STOPPED' || s === 'FAILED' || s === 'STOPPING') return 'badge-stopped';
    if (s === 'COMPLETED') return 'badge-completed';
    return 'badge-idle';
  }
  function setActionMsg(msg, kind='muted') {
    els.actionMsg.className = 'action-msg ' + (kind === 'error' ? '' : 'muted');
    els.actionMsg.style.color = kind === 'error' ? '#ffb4b4' : (kind === 'ok' ? '#baf3dd' : '');
    els.actionMsg.textContent = msg;
  }

  async function api(path, opts={}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
    if (!res.ok) {
      const detail = data && data.detail;
      const msg = typeof detail === 'string' ? detail : (detail && detail.message) || (data && data.message) || JSON.stringify(detail || data || res.statusText);
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function updateButtons(status) {
    const s = (status || 'IDLE').toUpperCase();
    const running = s === 'RUNNING' || s === 'PAUSING' || s === 'STOPPING';
    const paused = s === 'PAUSED';
    const completed = s === 'COMPLETED';
    const idle = s === 'IDLE' || !status;
    const stopped = s === 'STOPPED' || s === 'FAILED';

    els.btnStart.disabled = running || paused; // paused uses Resume; completed requires fresh confirm
    els.btnPause.disabled = !(s === 'RUNNING');
    els.btnResume.disabled = !paused && !stopped;
    els.btnStop.disabled = !(s === 'RUNNING' || s === 'PAUSING');

    // Start label/context
    els.btnStart.textContent = completed ? 'START NEW SCAN' : 'START SCAN';
    if (completed) {
      els.btnStart.disabled = false;
    }
  }

  function renderStatus(d) {
    state.status = d;
    els.datasetRoot.textContent = d.dataset_root || '-';
    els.scanId.textContent = d.scan_id || '-';
    els.lastUpdate.textContent = d.last_update || d.updated_at || '-';
    els.statusBadge.textContent = d.status || 'IDLE';
    els.statusBadge.className = 'badge ' + badgeClass(d.status);

    els.statRecorded.textContent = fmtNum(d.files_recorded);
    els.statDiscovered.textContent = fmtNum(d.files_discovered);
    els.statDirsDone.textContent = fmtNum(d.directories_completed);
    els.statDirsPending.textContent = fmtNum(d.directories_pending);
    els.statErrors.textContent = fmtNum(d.errors);
    els.statBytes.textContent = fmtBytes(d.total_bytes);
    const speed = d.scan_speed_files_per_sec ?? d.scan_speed;
    els.statSpeed.textContent = (speed === null || speed === undefined) ? 'N/A' : `${Number(speed).toLocaleString()} /sec`;
    els.statCheckpoint.textContent = d.last_checkpoint || '-';

    const done = Number(d.directories_completed || 0);
    const pending = Number(d.directories_pending || 0);
    const known = done + pending;
    // Only show % when we have a meaningful known total and scan has started/completed context.
    // During active discovery pending may grow; we still show computed value but label it "of known dirs".
    if (known > 0 && (d.status !== 'IDLE')) {
      const pct = Math.max(0, Math.min(100, (done / known) * 100));
      els.progressPct.textContent = pct.toFixed(1) + '%';
      els.progressBar.style.width = pct.toFixed(2) + '%';
      els.progressBar.style.display = 'block';
      els.progressIndeterminate.style.display = 'none';
      // If running and pending unknown quality is low, keep honest note in tooltip/title
      els.progressPct.title = 'Based on known completed+pending directories from DB. Pending can change while scanning.';
    } else {
      els.progressPct.textContent = d.status === 'RUNNING' ? 'In progress' : 'N/A';
      els.progressBar.style.width = '0%';
      els.progressBar.style.display = 'none';
      els.progressIndeterminate.style.display = d.status === 'RUNNING' ? 'block' : 'none';
    }

    els.currentDir.textContent = d.current_directory || '-';
    els.lastPath.textContent = d.last_processed_path || '-';
    els.filesRatio.textContent = `${fmtNum(d.files_recorded)} / ${fmtNum(d.files_discovered)}`;
    els.dirsRatio.textContent = `${fmtNum(d.directories_completed)} / ${fmtNum(d.directories_pending)}`;

    els.infoRoot.textContent = d.dataset_root || '-';
    els.infoScope.textContent = d.dataset_scope || '-';
    els.infoLang.textContent = d.language || '-';
    els.infoOutput.textContent = d.output_format || 'jsonl';
    els.infoDb.textContent = d.database_path || '-';
    els.infoCp.textContent = d.checkpoint_path || '-';

    // Drive status
    const available = !!d.source_drive_available;
    els.driveBadge.textContent = available ? 'Source drive accessible' : 'Source drive unavailable';
    els.driveBadge.className = 'badge ' + (available ? 'badge-running' : 'badge-failed');
    if (!available) {
      els.driveWarning.classList.remove('hidden');
      els.driveWarning.textContent = `Warning: Dataset root is not accessible (${d.dataset_root}). Scanning cannot start until the drive/path is available.`;
    } else {
      els.driveWarning.classList.add('hidden');
      els.driveWarning.textContent = '';
    }

    updateButtons(d.status);
  }

  function renderDisk(d) {
    const parts = [];
    for (const [name, info] of Object.entries(d || {})) {
      if (!info || typeof info !== 'object') continue;
      const label = name === 'source_drive' ? 'Source' : 'Project';
      const free = info.free_bytes == null ? 'N/A' : fmtBytes(info.free_bytes);
      const total = info.total_bytes == null ? 'N/A' : fmtBytes(info.total_bytes);
      const used = info.used_bytes == null ? 'N/A' : fmtBytes(info.used_bytes);
      const status = info.exists ? 'OK' : 'MISSING';
      parts.push(`${label}: ${status}\n  path: ${info.path}\n  free: ${free} / ${total} (used ${used})`);
    }
    els.diskInfo.textContent = parts.join('\n\n') || 'No disk info.';
  }

  function clearNode(el){ while(el && el.firstChild) el.removeChild(el.firstChild); }
  const palette = ['#4ea1ff','#33c48d','#f2b24a','#f06a6a','#6ad7e6','#9b8cff','#d17db8','#8fb5da','#b7c47a'];

  function renderBarChart(canvasId, labels, values, color) {
    const c = $(canvasId);
    if (!c) return;
    const ctx = c.getContext('2d');
    const W = c.width = c.clientWidth || 600;
    const H = c.height = 260;
    ctx.clearRect(0,0,W,H);
    ctx.fillStyle = '#0f1620'; ctx.fillRect(0,0,W,H);
    const pad = {l:42,r:12,t:14,b:58};
    const iw = W-pad.l-pad.r, ih = H-pad.t-pad.b;
    const max = Math.max(1, ...values.map(v=>Number(v)||0));
    ctx.strokeStyle = '#243247'; ctx.lineWidth = 1;
    for(let i=0;i<=4;i++){ const y=pad.t+ih-(ih*i/4); ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(W-pad.r,y); ctx.stroke(); ctx.fillStyle='#8fa2b8'; ctx.font='11px IBM Plex Sans'; ctx.fillText(String(Math.round(max*i/4)), 4, y+4); }
    const n = Math.max(1, labels.length);
    const gap = 8;
    const bw = Math.max(8, (iw - gap*(n+1))/n);
    labels.forEach((lab,i)=>{
      const v = Number(values[i])||0;
      const h = (v/max)*ih;
      const x = pad.l + gap + i*(bw+gap);
      const y = pad.t + ih - h;
      ctx.fillStyle = color;
      ctx.fillRect(x,y,bw,h);
      ctx.save();
      ctx.fillStyle = '#9fb2c7';
      ctx.font='10px IBM Plex Sans';
      ctx.translate(x + bw/2, H-6);
      ctx.rotate(-Math.PI/5);
      const txt = String(lab||'');
      ctx.textAlign='right';
      ctx.fillText(txt.length>14?txt.slice(0,13)+'…':txt, 0, 0);
      ctx.restore();
    });
    if (!labels.length) { ctx.fillStyle='#93a4b8'; ctx.font='13px IBM Plex Sans'; ctx.fillText('No data', W/2-24, H/2); }
  }

  function renderDonutChart(canvasId, labels, values) {
    const c = $(canvasId);
    if (!c) return;
    const ctx = c.getContext('2d');
    const W = c.width = c.clientWidth || 600;
    const H = c.height = 260;
    ctx.clearRect(0,0,W,H);
    ctx.fillStyle = '#0f1620'; ctx.fillRect(0,0,W,H);
    const total = values.reduce((a,b)=>a+(Number(b)||0),0);
    const cx = Math.floor(W*0.34), cy = Math.floor(H*0.52), r = Math.min(W,H)*0.30, inner = r*0.58;
    let start = -Math.PI/2;
    if (total <= 0) {
      ctx.strokeStyle='#2a3a4d'; ctx.lineWidth=r-inner; ctx.beginPath(); ctx.arc(cx,cy,(r+inner)/2,0,Math.PI*2); ctx.stroke();
    } else {
      values.forEach((v,i)=>{
        const val = Number(v)||0;
        const ang = (val/total)*Math.PI*2;
        ctx.beginPath();
        ctx.strokeStyle = palette[i % palette.length];
        ctx.lineWidth = r-inner;
        ctx.arc(cx,cy,(r+inner)/2,start,start+ang);
        ctx.stroke();
        start += ang;
      });
    }
    ctx.fillStyle='#d6e2ee'; ctx.font='12px IBM Plex Sans'; ctx.textAlign='center';
    ctx.fillText('Total', cx, cy-2); ctx.fillText(fmtBytes(total), cx, cy+16);
    // legend
    ctx.textAlign='left'; ctx.font='11px IBM Plex Sans';
    let ly = 28;
    labels.forEach((lab,i)=>{
      if (ly > H-10) return;
      ctx.fillStyle = palette[i % palette.length];
      ctx.fillRect(W*0.62, ly-9, 10, 10);
      ctx.fillStyle = '#b9c9da';
      const val = Number(values[i])||0;
      const pct = total>0 ? ((val/total)*100).toFixed(1)+'%' : '0%';
      const name = String(lab||'');
      ctx.fillText(`${name.length>14?name.slice(0,13)+'…':name} (${pct})`, W*0.62 + 16, ly);
      ly += 20;
    });
  }

  function renderStats(s) {
    state.stats = s;
    const cats = (s.by_category || []).slice();
    const exts = (s.by_extension_top || []).slice();
    const storage = (s.storage_by_category || []).slice();
    const courses = (s.course_stats_top || []).slice(0, 10);

    renderBarChart('chartCategories', cats.map(x => x.category), cats.map(x => x.file_count), '#4ea1ff');
    renderBarChart('chartExtensions', exts.map(x => x.extension || '(none)'), exts.map(x => x.file_count), '#33c48d');
    renderDonutChart('chartStorage', storage.map(x => x.category), storage.map(x => x.total_bytes));
    renderBarChart('chartCourses', courses.map(x => (x.course_id_candidate || '(none)')), courses.map(x => x.file_count), '#f2b24a');

    // tables
    els.extTableBody.innerHTML = exts.length ? exts.map(r => `<tr>
      <td class="mono">${escapeHtml(r.extension || '(none)')}</td>
      <td>${escapeHtml(r.category || '')}</td>
      <td>${fmtNum(r.file_count)}</td>
      <td class="mono">${fmtBytes(r.total_bytes)}</td>
    </tr>`).join('') : '<tr><td colspan="4" class="muted">No data</td></tr>';

    els.courseTableBody.innerHTML = (s.course_stats_top || []).length ? (s.course_stats_top || []).slice(0,20).map(r => `<tr>
      <td class="mono">${escapeHtml(r.course_id_candidate || '(none)')}</td>
      <td>${escapeHtml(r.course_title_candidate || '')}</td>
      <td>${fmtNum(r.file_count)}</td>
      <td class="mono">${fmtBytes(r.total_bytes)}</td>
    </tr>`).join('') : '<tr><td colspan="4" class="muted">No data</td></tr>';
  }

  function renderValidation(report) {
    if (!report || report.error) {
      els.validationStatus.textContent = 'Not available';
      els.validationStatus.className = 'badge badge-idle';
      els.validationSummary.textContent = report && report.error ? report.error : 'No validation report found.';
      return;
    }
    const overall = report.overall_status || 'UNKNOWN';
    els.validationStatus.textContent = overall;
    els.validationStatus.className = 'badge ' + (overall === 'PASS' || overall === 'PASS_WITH_WARNINGS' ? 'badge-completed' : (overall === 'FAIL' ? 'badge-failed' : 'badge-idle'));
    const s = report.summary || {};
    const lines = [
      `Overall: ${overall}`,
      `PASS: ${s.pass ?? 0}  WARN: ${s.warning ?? 0}  FAIL: ${s.fail ?? 0}`,
      `Validated: ${report.validated_at || '-'}`,
      '',
      ...((report.checks || []).filter(c => c.status !== 'PASS').slice(0, 8).map(c => `- ${c.status}: ${c.name}`))
    ];
    if ((report.checks || []).filter(c => c.status !== 'PASS').length === 0) lines.push('No warnings/failures.');
    els.validationSummary.textContent = lines.join('\n');
  }

  function renderLogs(items) {
    state.logs = items || [];
    const q = (els.logSearch.value || '').trim().toLowerCase();
    const level = els.logLevelFilter.value;
    const filtered = state.logs.filter(it => {
      const lvl = (it.level || 'INFO').toUpperCase();
      if (level === 'INFO' && lvl !== 'INFO') return false;
      if (level === 'WARNING' && lvl !== 'WARNING') return false;
      if (level === 'ERROR' && !['ERROR','CRITICAL'].includes(lvl)) return false;
      if (!q) return true;
      return (it.message || '').toLowerCase().includes(q) || (it.level || '').toLowerCase().includes(q) || (it.source || '').toLowerCase().includes(q);
    });
    els.logsBox.innerHTML = filtered.map(it => {
      const lvl = (it.level || 'INFO').toUpperCase();
      const cls = lvl === 'ERROR' || lvl === 'CRITICAL' ? 'lvl-error' : (lvl === 'WARNING' ? 'lvl-warning' : (lvl === 'DEBUG' ? 'lvl-debug' : 'lvl-info'));
      return `<div class="log-line"><span class="log-time">${escapeHtml(it.timestamp || '-')}</span><span class="log-level ${cls}">${escapeHtml(lvl)}</span><span class="log-msg">${escapeHtml(it.message || '')}</span><span class="log-src">[${escapeHtml(it.source || '')}]</span></div>`;
    }).join('') || '<div class="muted">No log lines.</div>';
    if (els.autoScrollLogs.checked) els.logsBox.scrollTop = els.logsBox.scrollHeight;

    // recent activity from logs/status
    const activity = filtered.slice(-20).reverse().map(it => ({ ts: it.timestamp || '', msg: it.message || '' }));
    if (activity.length) {
      els.recentActivity.innerHTML = activity.map(a => `<li><span class="activity-time">${escapeHtml(a.ts || '-')}</span>${escapeHtml(a.msg)}</li>`).join('');
    }
  }

  async function refreshStatus() {
    try {
      const d = await api('/api/status');
      renderStatus(d);
      setConn(true, 'Connected (local)');
    } catch (e) {
      setConn(false, 'Backend unavailable');
      setActionMsg(`Status error: ${e.message}`, 'error');
    }
  }
  async function refreshStats() {
    try {
      const s = await api('/api/statistics?top_extensions=10&top_courses=20');
      renderStats(s);
    } catch (e) {
      // keep old charts
      console.warn(e);
    }
  }
  async function refreshLogs() {
    try {
      const d = await api('/api/logs?limit=200');
      renderLogs(d.items || []);
    } catch (e) {
      console.warn(e);
    }
  }
  async function refreshDisk() {
    try { renderDisk(await api('/api/disk')); } catch (e) { els.diskInfo.textContent = 'Disk info unavailable.'; }
  }
  async function refreshValidation() {
    try { renderValidation(await api('/api/reports/validation')); } catch (e) { /* ignore */ }
  }

  async function doAction(name, fn) {
    try {
      setActionMsg(`${name}…`);
      const res = await fn();
      setActionMsg(res.message || `${name} succeeded.`, 'ok');
      await refreshStatus();
      await refreshLogs();
      if (name.includes('Validate') || name.includes('Report') || name.includes('Export')) {
        await refreshStats();
        await refreshValidation();
        await refreshDisk();
      }
      return res;
    } catch (e) {
      setActionMsg(`${name} failed: ${e.message}`, 'error');
      await refreshStatus();
      return null;
    }
  }

  // Controls
  els.btnStart.addEventListener('click', async () => {
    const status = (state.status && state.status.status) || 'IDLE';
    const fresh = !!els.freshScan.checked;
    if (fresh) {
      const ok = window.confirm('Start a FRESH scan? This archives previous completed scan state files (DB/checkpoint/lock/control) before starting. Source dataset is not touched. Continue?');
      if (!ok) return;
    } else if (status === 'COMPLETED') {
      const ok = window.confirm('Previous scan is completed. Start a fresh scan? (This will archive old state files; source dataset is not touched.)');
      if (!ok) return;
      await doAction('Start fresh scan', () => api('/api/scan/start', { method:'POST', body: JSON.stringify({fresh:true, confirm_fresh:true}) }));
      return;
    }
    await doAction(fresh ? 'Start fresh scan' : 'Start scan', () => api('/api/scan/start', { method:'POST', body: JSON.stringify({fresh, confirm_fresh:fresh}) }));
  });
  els.btnPause.addEventListener('click', () => doAction('Pause', () => api('/api/scan/pause', { method:'POST', body: '{}' })));
  els.btnResume.addEventListener('click', () => doAction('Resume', () => api('/api/scan/resume', { method:'POST', body: '{}' })));
  els.btnStop.addEventListener('click', async () => {
    const ok = window.confirm('Request graceful STOP? The worker will finish the current safe step, save checkpoint, and exit.');
    if (!ok) return;
    await doAction('Stop', () => api('/api/scan/stop', { method:'POST', body: '{}' }));
  });

  els.btnRefreshStats.addEventListener('click', () => refreshStats());
  els.btnRefreshLogs.addEventListener('click', () => refreshLogs());
  els.btnExport.addEventListener('click', () => doAction('Export all', () => api('/api/export?kind=all', { method:'POST', body: '{}' })));
  els.btnExportInventory.addEventListener('click', () => doAction('Export inventory', () => api('/api/export?kind=inventory', { method:'POST', body: '{}' })));
  els.btnExportQueue.addEventListener('click', () => doAction('Export processing queue', () => api('/api/export?kind=processing_queue', { method:'POST', body: '{}' })));
  els.btnExportCourses.addEventListener('click', () => doAction('Export course metadata', () => api('/api/export?kind=courses', { method:'POST', body: '{}' })));
  els.btnExportErrors.addEventListener('click', () => doAction('Export errors', () => api('/api/export?kind=errors', { method:'POST', body: '{}' })));
  els.btnValidate.addEventListener('click', () => doAction('Validate', () => api('/api/validate', { method:'POST', body: '{}' })));
  els.btnReport.addEventListener('click', () => doAction('Generate reports', () => api('/api/reports/generate', { method:'POST', body: '{}' })));
  els.btnDownloadLogs.addEventListener('click', () => {
    const blob = new Blob([state.logs.map(l => `${l.timestamp || ''} ${l.level || ''} [${l.source||''}] ${l.message||''}`).join('\n')], {type:'text/plain'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'nptel-dashboard-logs.txt';
    a.click();
    URL.revokeObjectURL(a.href);
  });
  els.logSearch.addEventListener('input', () => renderLogs(state.logs));
  els.logLevelFilter.addEventListener('change', () => renderLogs(state.logs));

  async function boot() {
    await refreshStatus();
    await Promise.all([refreshStats(), refreshLogs(), refreshDisk(), refreshValidation()]);
    setInterval(refreshStatus, 2500);
    setInterval(refreshLogs, 3000);
    setInterval(refreshStats, 15000);
    setInterval(refreshDisk, 30000);
    setInterval(refreshValidation, 30000);
  }

  boot().catch(err => {
    setConn(false, 'Backend unavailable');
    setActionMsg('Dashboard failed to initialize: ' + err.message, 'error');
  });
})();
