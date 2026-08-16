let firstBadSeenAt = null;
let sinceClearAt = Date.now();
let toastTimeout = null;

function parseDate(ts) {
  if (!ts) return null;
  if (typeof ts === 'number') return new Date(ts);
  let str = String(ts);
  // If string contains timezone (+00:00 or Z), parse directly; otherwise append Z
  if (!str.includes('Z') && !str.includes('+00:00') && !str.match(/[+-]\d{2}:\d{2}$/)) {
    str = str + 'Z';
  }
  const d = new Date(str);
  return isNaN(d.getTime()) ? null : d;
}

function timeAgo(ts) {
  const d = parseDate(ts);
  if (!d) return 'just now';
  
  const s = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
  if (s < 60) return s + 's ago';
  const m = Math.round(s / 60);
  if (m < 60) return m + 'm ago';
  return Math.round(m / 60) + 'h ago';
}

function showToast(message) {
  const toast = document.getElementById('toast');
  if (!toast) return;
  toast.textContent = message;
  toast.className = 'toast visible';
  if (toastTimeout) clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => {
    toast.className = 'toast hidden';
  }, 2500);
}

function setBanner(level, headline, sub, meta, sinceLabel) {
  const el = document.getElementById('banner');
  el.className = 'banner ' + level;
  document.getElementById('banner-headline').textContent = headline;
  document.getElementById('banner-sub').textContent = sub || '';
  document.getElementById('banner-meta').textContent = meta || '';
  document.getElementById('banner-since').textContent = sinceLabel || '';
}

function computeBanner(data) {
  const disabled = data.workers.filter(w => w.status === 'DISABLED');
  const crashed = data.workers.filter(w => w.status === 'CRASHED');
  const failedJobs = data.counts.failed || 0;
  const pending = data.counts.pending || 0;
  const disagreements = (data.consistency || []).filter(c => c.status === 'DISAGREEMENT');
  const offlineDeps = (data.dependencies || []).filter(d => d.status === 'OFFLINE');
  const staleCache = (data.cached_facts || []).filter(c => c.is_stale === 1);

  // 1. Critical: Worker Disabled (Exhausted Budget R-04)
  if (disabled.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner(
      'crit',
      `CRITICAL: Worker '${disabled[0].id}' disabled — restart ceiling exhausted (${disabled[0].crash_count}/3 crashes)`,
      `Worker was taken out of service to prevent an infinite crash loop. Cause: Unhandled exception or flawed release ${data.active_version}. Action: Reset worker or Rollback release.`,
      `R-04 Ceiling Enforced · Active Release: ${data.active_version}`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  // 2. Critical: Secondary Store Consistency Disagreement (R-08)
  if (disagreements.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    const d = disagreements[0];
    setBanner(
      'crit',
      `CRITICAL: Data Drift Detected — Fact '${d.fact_name}' cache disagrees with primary DB`,
      `Cache value ('${d.cache_val}') does not match Primary DB ('${d.primary_val}'). Occurred after release ${data.active_version} or uncoordinated cache write.`,
      `R-08 Disagreement Found · Primary: ${d.primary_val} | Cache: ${d.cache_val}`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  // 3. Critical: Permanently Failed Jobs in DLQ (R-02)
  if (failedJobs > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner(
      'crit',
      `${failedJobs} job(s) in Dead-Letter Queue (FAILED)`,
      `Jobs exceeded attempt ceiling (3 attempts max). Payload contained unhandled poison error. Operator action required to review result summary.`,
      `R-02 Terminal FAILED Guarantee · DLQ Active`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  // 4. Warning: Dependency Offline / Honest Degradation (R-10)
  if (offlineDeps.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner(
      'warn',
      `WARNING: Dependency '${offlineDeps[0].name}' OFFLINE — Honest Stale Degradation Active`,
      `Platform is operating in degraded mode. Serving cached data clearly marked STALE (SOURCE UNAVAILABLE) instead of failing total outage.`,
      `R-10 Honest Degradation · Service: ${offlineDeps[0].name}`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  // 5. Warning: Worker Restarting (R-04)
  if (crashed.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner(
      'warn',
      `WARNING: Worker '${crashed[0].id}' restarting after crash (${crashed[0].crash_count}/3)`,
      `Reaper daemon detected missed heartbeat. Watching worker to see if it settles or exhausts restart budget.`,
      `R-04 Restart Budget Monitoring`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  // 6. Warning: Expired Cache TTL (R-09)
  if (staleCache.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner(
      'warn',
      `WARNING: Cached fact '${staleCache[0].key}' age exceeded max TTL (${staleCache[0].max_age_seconds}s)`,
      `Cache key marked STALE. Readers receive age metadata header.`,
      `R-09 Cache TTL Age Enforcement`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  // 7. Warning: Backlog Building Up (R-11)
  if (pending > 15) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    const rate = (data.config && data.config.drain_rate_limit) || '5';
    setBanner(
      'warn',
      `WARNING: Backlog building up: ${pending} items waiting in queue`,
      `Workers are draining queue at controlled backpressure limit of ${rate} jobs/sec to prevent downstream saturation.`,
      `R-11 Backpressure Recovery Speed Limit (${rate} jobs/s)`,
      'since ' + timeAgo(firstBadSeenAt)
    );
    return;
  }

  firstBadSeenAt = null;
  setBanner(
    'ok',
    'System Nominal · NEXUS Platform Healthy',
    `Active Release ${data.active_version} running smoothly. All workers online, zero data drift, queue backlog nominal.`,
    `R-01..R-15 Compliance Verified · SQLite WAL Active`,
    'clear ' + timeAgo(sinceClearAt)
  );
}

function renderWorkers(workers) {
  const area = document.getElementById('worker-area');
  if (!workers.length) {
    area.innerHTML = '<div class="panel empty"><b>No workers registered yet</b>Workers will appear as they start.</div>';
    return;
  }
  area.innerHTML = '<div class="worker-grid">' + workers.map(w => {
    const pct = w.max_crashes ? Math.min(100, (w.crash_count / w.max_crashes) * 100) : 0;
    const fillClass = pct >= 100 ? 'crit' : pct >= 60 ? 'warn' : '';
    return `
      <div class="panel worker-card">
        <div class="worker-top">
          <div>
            <div class="worker-id">${w.id}</div>
            <div class="worker-type">${w.type}</div>
          </div>
          <span class="pill pill-${w.status}">${w.status}</span>
        </div>
        <div class="worker-budget">
          <div class="budget-label"><span>Restart Budget</span><span>${w.crash_count} / ${w.max_crashes}</span></div>
          <div class="budget-track"><div class="budget-fill ${fillClass}" style="width:${pct}%"></div></div>
        </div>
        <div class="worker-seen">heartbeat ${timeAgo(w.last_seen)}</div>
        ${w.status === 'DISABLED' ? `<button class="btn btn-warn" style="margin-top:10px; width:100%; font-size:11px;" onclick="resetWorker('${w.id}')">Reset Budget</button>` : ''}
      </div>`;
  }).join('') + '</div>';
}

function renderCacheAndConsistency(facts, audits) {
  const cacheArea = document.getElementById('cache-area');
  const auditArea = document.getElementById('consistency-area');

  if (!facts || !facts.length) {
    cacheArea.innerHTML = '<div class="empty">No cached facts stored.</div>';
  } else {
    cacheArea.innerHTML = '<div class="audit-list">' + facts.map(f => {
      const d = parseDate(f.created_at);
      const ageSec = d ? Math.max(0, Math.round((Date.now() - d.getTime()) / 1000)) : 0;
      const statusClass = f.is_stale === 1 ? 'STALE' : 'FRESH';
      return `
        <div class="audit-item">
          <div>
            <div class="audit-key">${f.key}</div>
            <div class="audit-meta">Owner: ${f.owner_service} · Age: ${ageSec}s / TTL: ${f.max_age_seconds}s</div>
          </div>
          <div>
            <div class="audit-val">${f.value}</div>
            <span class="pill pill-${statusClass}">${statusClass}</span>
          </div>
        </div>`;
    }).join('') + '</div>';
  }

  if (!audits || !audits.length) {
    auditArea.innerHTML = '<div class="empty">No consistency audits recorded.</div>';
  } else {
    auditArea.innerHTML = '<div class="audit-list">' + audits.map(a => `
      <div class="audit-item">
        <div>
          <div class="audit-key">${a.fact_name}</div>
          <div class="audit-meta">Primary DB: <b>${a.primary_val}</b> | Cache: <b>${a.cache_val}</b></div>
        </div>
        <span class="pill pill-${a.status}">${a.status}</span>
      </div>`).join('') + '</div>';
  }
}

function renderDependencies(deps) {
  const area = document.getElementById('dependency-area');
  if (!deps || !deps.length) {
    area.innerHTML = '<div class="empty">No dependencies registered.</div>';
    return;
  }
  area.innerHTML = '<div class="audit-list">' + deps.map(d => `
    <div class="audit-item">
      <div>
        <div class="audit-key">${d.name}</div>
        <div class="audit-meta">Last checked: ${timeAgo(d.last_check)}</div>
      </div>
      <div style="display:flex; align-items:center; gap:10px;">
        <span class="pill pill-${d.status}">${d.status}</span>
        <button class="btn btn-warn" style="font-size:11px;" onclick="toggleDependency('${d.name}')">Toggle State</button>
      </div>
    </div>`).join('') + '</div>';
}

function renderJobs(jobs) {
  const area = document.getElementById('job-area');
  if (!jobs.length) {
    area.innerHTML = '<div class="empty"><b>No jobs in engine</b>Send work from Chaos Panel to watch execution.</div>';
    return;
  }
  area.innerHTML = `
    <table>
      <thead><tr><th>Job ID</th><th>Type</th><th>Status</th><th>Attempts</th><th>Result / Scheduled Delay</th></tr></thead>
      <tbody>
        ${jobs.map(j => `
          <tr>
            <td class="mono">${j.id}</td>
            <td>${j.type}</td>
            <td><span class="pill pill-${j.status}">${j.status}</span></td>
            <td class="mono">${j.attempts} / ${j.max_attempts}</td>
            <td class="muted">${j.result_summary || (j.scheduled_at ? `Scheduled in backoff delay` : 'Executing in queue')}</td>
          </tr>`).join('')}
      </tbody>
    </table>`;
}

function renderEvents(events) {
  const area = document.getElementById('event-area');
  if (!events.length) {
    area.innerHTML = '<div class="empty"><b>No timeline events</b>Platform events will appear here in causal order.</div>';
    return;
  }
  area.innerHTML = events.slice().map(e => {
    const d = parseDate(e.timestamp);
    const timeStr = d ? d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit', second:'2-digit'}) : e.timestamp;
    return `
      <div class="tl-row">
        <span class="tl-seq">#${e.id}</span>
        <div class="tl-time">${timeStr}</div>
        <div class="tl-type">${e.event_type}</div>
        <div style="flex:1;">
          <div class="tl-msg">${e.message}</div>
          ${e.rationale ? `<div class="tl-rationale">${e.rationale}</div>` : ''}
        </div>
      </div>`;
  }).join('');
}

function renderIntrospection(data) {
  const area = document.getElementById('introspection-area');
  const cfg = data.config || {};
  const activeVer = data.active_version || 'v1.0.0';
  area.innerHTML = `
    <div class="grid-2col">
      <div>
        <h4>Platform Beliefs (R-14)</h4>
        <ul style="font-size:13px; color:var(--muted); padding-left:18px; line-height:1.6;">
          <li>Active Release Version: <b style="color:var(--accent);">${activeVer}</b></li>
          <li>Worker Fleet Health: <b>${data.workers.every(w => w.status !== 'DISABLED') ? 'ALL HEALTHY' : 'DEGRADED (WORKER DISABLED)'}</b></li>
          <li>Cache &amp; Store Consistency: <b>${(data.consistency || []).every(c => c.status === 'AGREED') ? 'CONSISTENT' : 'DRIFT DETECTED'}</b></li>
        </ul>
      </div>
      <div>
        <h4>System Bounds &amp; Limits</h4>
        <ul style="font-size:13px; color:var(--muted); padding-left:18px; line-height:1.6;">
          <li>Max Worker Crashes: <b>3 restarts max</b></li>
          <li>Max Job Retry Ceiling: <b>3 attempts max</b></li>
          <li>Lease Duration / Heartbeat: <b>5s lease / 8s heartbeat</b></li>
          <li>Backpressure Drain Limit: <b>${cfg.drain_rate_limit || 5} jobs/sec</b></li>
        </ul>
      </div>
    </div>`;
}

async function fetchDashboard() {
  try {
    const res = await fetch('/api/dashboard');
    const data = await res.json();

    document.getElementById('val-total').textContent = data.counts.total;
    document.getElementById('val-pending').textContent = data.counts.pending;
    document.getElementById('val-processing').textContent = data.counts.processing;
    document.getElementById('val-completed').textContent = data.counts.completed;
    document.getElementById('val-failed').textContent = data.counts.failed;
    document.getElementById('val-release').textContent = data.active_version;
    document.getElementById('val-drain-rate').textContent = (data.config && data.config.drain_rate_limit) || '5';

    computeBanner(data);
    renderWorkers(data.workers);
    renderCacheAndConsistency(data.cached_facts, data.consistency);
    renderDependencies(data.dependencies);
    renderJobs(data.jobs);
    renderEvents(data.events);
    renderIntrospection(data);
  } catch (err) {
    setBanner('crit', 'Cannot Connect to Platform Engine', 'Dashboard server at /api/dashboard is unreachable. Check python app.py.', '', '');
    console.error('Dashboard error:', err);
  }
}

// Action Callbacks with Toast Notifications
async function sendJob(type) {
  const id = 'job-' + Math.floor(1000 + Math.random() * 9000);
  let payload = {};
  if (type === 'PROCESS_INVOICE') payload = { order_id: 'ORD-' + id, amount: 2500 };
  if (type === 'SEND_NOTIFICATION') payload = { user_id: 'U-902', channel: 'EMAIL' };
  if (type === 'GENERATE_REPORT') payload = { report_id: 'REP-' + id, delay: 2 };
  if (type === 'PURGE_LOGS') payload = { retention_days: 14 };

  showToast(`Sent Job '${id}' (${type}) to queue`);
  await fetch('/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, type, payload })
  });
  fetchDashboard();
}

async function floodQueue(count) {
  showToast(`Flooding queue with +${count} background jobs...`);
  await fetch('/jobs/flood', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ count })
  });
  fetchDashboard();
}

async function setRateLimit(rate) {
  showToast(`Configured queue drain rate limit to ${rate} jobs/sec`);
  await fetch('/rate-limit/configure', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rate })
  });
  fetchDashboard();
}

async function sendPoisonPill() {
  const id = 'job-poison-' + Math.floor(1000 + Math.random() * 9000);
  showToast(`Sent Poison Pill Job '${id}' to queue`);
  await fetch('/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, type: 'SYNC_INVENTORY', payload: { sku: 'ITEM-99', qty: -10 } })
  });
  fetchDashboard();
}

async function sendDuplicate() {
  showToast(`Sent Duplicate Job 'job-fixed-dedup' to test idempotency suppression`);
  await fetch('/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: 'job-fixed-dedup', type: 'SEND_NOTIFICATION', payload: { user_id: 'U-11', channel: 'SMS' } })
  });
  fetchDashboard();
}

async function triggerCrash(workerId) {
  showToast(`Triggered crash for '${workerId}'`);
  await fetch(`/workers/report-crash?worker_id=${workerId}`, { method: 'POST' });
  fetchDashboard();
}

async function triggerSelectedCrash() {
  const select = document.getElementById('crash-worker-select');
  const wId = select ? select.value : 'worker-invoice-1';
  triggerCrash(wId);
}

async function resetWorker(workerId) {
  showToast(`Reset restart budget for '${workerId}' -> RUNNING`);
  await fetch('/workers/reset', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ worker_id: workerId })
  });
  fetchDashboard();
}

async function deployBadRelease() {
  showToast(`Deployed Flawed Release v2.0.0-flawed`);
  await fetch('/releases/deploy', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ version: 'v2.0.0-flawed', description: 'Inventory cache-only uncoordinated release' })
  });
  fetchDashboard();
}

async function triggerRollback() {
  showToast(`Triggered 1-Action Rollback to previous release`);
  await fetch('/releases/rollback', { method: 'POST' });
  fetchDashboard();
}

async function injectCacheDrift() {
  showToast(`Injected +200 Cache Drift on 'inventory_stock_count'`);
  await fetch('/cache/drift', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ delta: 200 })
  });
  fetchDashboard();
}

async function toggleDependency() {
  showToast(`Toggled 'inventory_db' dependency health state`);
  await fetch('/dependencies/toggle', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: 'inventory_db' })
  });
  fetchDashboard();
}

setInterval(fetchDashboard, 1000);
fetchDashboard();