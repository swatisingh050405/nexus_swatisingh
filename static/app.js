let firstBadSeenAt = null;
let sinceClearAt = Date.now();

// Fix: Converts ISO strings cleanly so it doesn't show NaNh
function timeAgo(ts) {
  if (!ts) return 'never';
  const parsed = typeof ts === 'number' ? ts : Date.parse(ts.endsWith('Z') ? ts : ts + 'Z');
  if (isNaN(parsed)) return 'just now';
  
  const s = Math.max(0, Math.round((Date.now() - parsed) / 1000));
  if (s < 60) return s + 's ago';
  const m = Math.round(s / 60);
  if (m < 60) return m + 'm ago';
  return Math.round(m / 60) + 'h ago';
}

function setBanner(level, headline, sub, sinceLabel) {
  const el = document.getElementById('banner');
  el.className = 'banner ' + level;
  document.getElementById('banner-headline').textContent = headline;
  document.getElementById('banner-sub').textContent = sub || '';
  document.getElementById('banner-since').textContent = sinceLabel || '';
}

function computeBanner(data) {
  const disabled = data.workers.filter(w => w.status === 'DISABLED');
  const crashed = data.workers.filter(w => w.status === 'CRASHED');
  const failedJobs = data.counts.failed || 0;
  const pending = data.counts.pending || 0;

  if (disabled.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner('crit',
      disabled.length + ' worker' + (disabled.length > 1 ? 's are' : ' is') + ' out of service',
      disabled.map(w => w.id).join(', ') + ' exhausted their restart budget — likely a permanent fault. Re-enable manually once fixed.',
      'since ' + timeAgo(firstBadSeenAt));
    return;
  }
  if (failedJobs > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner('crit',
      failedJobs + ' job' + (failedJobs > 1 ? 's have' : ' has') + ' failed permanently',
      'Hit retry limit and moved to the dead-letter queue. Needs a decision: retry or discard.',
      'since ' + timeAgo(firstBadSeenAt));
    return;
  }
  if (crashed.length > 0) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner('warn',
      crashed.length + ' worker' + (crashed.length > 1 ? 's are' : ' is') + ' restarting after a crash',
      crashed.map(w => w.id).join(', ') + ' — watching to see if it settles or keeps looping.',
      'since ' + timeAgo(firstBadSeenAt));
    return;
  }
  if (pending > 25) {
    if (!firstBadSeenAt) firstBadSeenAt = Date.now();
    setBanner('warn',
      'Backlog is building up: ' + pending + ' items waiting',
      'Workers are keeping up with new work but not draining the queue fast enough.',
      'since ' + timeAgo(firstBadSeenAt));
    return;
  }
  firstBadSeenAt = null;
  setBanner('ok', 'Nothing flagged', 'All workers running, no failed jobs, backlog is small.', 'clear ' + timeAgo(sinceClearAt));
}

function renderWorkers(workers) {
  const area = document.getElementById('worker-area');
  if (!workers.length) {
    area.innerHTML = '<div class="panel empty"><b>No workers registered yet</b>They’ll appear here once the platform starts them.</div>';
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
          <div class="budget-label"><span>Restart budget</span><span>${w.crash_count} / ${w.max_crashes}</span></div>
          <div class="budget-track"><div class="budget-fill ${fillClass}" style="width:${pct}%"></div></div>
        </div>
        <div class="worker-seen">last heartbeat ${timeAgo(w.last_seen)}</div>
      </div>`;
  }).join('') + '</div>';
}

function renderJobs(jobs) {
  const area = document.getElementById('job-area');
  if (!jobs.length) {
    area.innerHTML = '<div class="empty"><b>No jobs yet</b>Send one from “Break it on purpose” below to see it move through the queue.</div>';
    return;
  }
  area.innerHTML = `
    <table>
      <thead><tr><th>Job</th><th>Type</th><th>Status</th><th>Attempts</th><th>Result</th></tr></thead>
      <tbody>
        ${jobs.map(j => `
          <tr>
            <td class="mono">${j.id}</td>
            <td>${j.type}</td>
            <td><span class="pill pill-${j.status}">${j.status}</span></td>
            <td class="mono">${j.attempts} / ${j.max_attempts}</td>
            <td class="muted">${j.result_summary || 'in queue / executing'}</td>
          </tr>`).join('')}
      </tbody>
    </table>`;
}

function renderEvents(events) {
  const area = document.getElementById('event-area');
  if (!events.length) {
    area.innerHTML = '<div class="empty"><b>No events yet</b>Every action the platform takes will show up here, in order.</div>';
    return;
  }
  area.innerHTML = events.slice().reverse().map(e => `
    <div class="tl-row">
      <div class="tl-time">${new Date(e.timestamp.endsWith('Z') ? e.timestamp : e.timestamp + 'Z').toLocaleTimeString([], {hour:'2-digit', minute:'2-digit', second:'2-digit'})}</div>
      <div class="tl-type">${e.event_type}</div>
      <div class="tl-msg">${e.message}</div>
    </div>`).join('');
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

    computeBanner(data);
    renderWorkers(data.workers);
    renderJobs(data.jobs);
    renderEvents(data.events);
  } catch (err) {
    setBanner('crit', 'Can’t reach the platform', 'The dashboard cannot load /api/dashboard. Check the server is running.', '');
    console.error('Dashboard error:', err);
  }
}

async function sendJob(type) {
  const id = 'job-' + Math.floor(1000 + Math.random() * 9000);
  let payload = {};
  if (type === 'PROCESS_INVOICE') payload = { order_id: 'ORD-' + id, amount: 2500 };
  if (type === 'SEND_NOTIFICATION') payload = { user_id: 'U-902', channel: 'EMAIL' };
  if (type === 'GENERATE_REPORT') payload = { report_id: 'REP-' + id, delay: 2 };
  if (type === 'PURGE_LOGS') payload = { retention_days: 14 };

  await fetch('/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, type, payload })
  });
  fetchDashboard();
}

async function sendPoisonPill() {
  const id = 'job-poison-' + Math.floor(1000 + Math.random() * 9000);
  await fetch('/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, type: 'SYNC_INVENTORY', payload: { sku: 'ITEM-99', qty: -10 } })
  });
  fetchDashboard();
}

async function sendDuplicate() {
  await fetch('/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: 'job-fixed-dedup', type: 'SEND_NOTIFICATION', payload: { user_id: 'U-11', channel: 'SMS' } })
  });
  fetchDashboard();
}

async function triggerCrash(workerId) {
  await fetch(`/workers/report-crash?worker_id=${workerId}`, { method: 'POST' });
  fetchDashboard();
}

async function deployBadRelease() {
  await fetch('/releases/deploy', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ version: 'v2.0.0-flawed', description: 'Unchecked inventory latency bug' })
  });
  fetchDashboard();
}

async function triggerRollback() {
  await fetch('/releases/rollback', { method: 'POST' });
  fetchDashboard();
}

setInterval(fetchDashboard, 1000);
fetchDashboard();