// Job Application Pipeline Dashboard Logic

let currentApps = [];
let currentJobs = [];
let currentAppStatus = 'all';
let currentJobSource = 'deduped';
let searchTimeout = null;

document.addEventListener('DOMContentLoaded', () => {
    refreshAll();
    // Auto-poll every 5 seconds for real-time dashboard updates
    setInterval(() => {
        const activeView = document.querySelector('.view.active')?.id?.replace('view-', '') || 'dashboard';
        loadStats();
        if (activeView === 'applications') loadApps(currentAppStatus);
        if (activeView === 'jobs') loadJobs(currentJobSource);
    }, 5000);
});

function escapeHTML(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function encodePayload(value) {
    return encodeURIComponent(JSON.stringify(value));
}

function decodePayload(value) {
    return JSON.parse(decodeURIComponent(value));
}

function switchView(viewId) {
    document.querySelectorAll('.view').forEach(el => el.classList.remove('active'));
    document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));

    const view = document.getElementById(`view-${viewId}`);
    const nav = document.querySelector(`.nav-item[data-view="${viewId}"]`);
    if (!view || !nav) return;

    view.classList.add('active');
    nav.classList.add('active');

    if (viewId === 'dashboard') loadStats();
    if (viewId === 'applications') loadApps(currentAppStatus);
    if (viewId === 'jobs') loadJobs(currentJobSource);
    if (viewId === 'answers') loadLearnedAnswers();
    if (viewId === 'config') loadConfig();
}

async function refreshAll() {
    await Promise.all([
        loadStats(),
        loadApps(currentAppStatus),
        loadJobs(currentJobSource),
        loadLearnedAnswers(),
        loadConfig(),
    ]);
}

async function triggerDiscoveryUI() {
    const expSelect = document.getElementById('discoveryExpSelect');
    const val = expSelect ? expSelect.value : '1-3';
    const parts = val.split('-');
    const minExp = parseInt(parts[0], 10) || 1;
    const maxExp = parseInt(parts[1], 10) || 3;

    const btn = document.getElementById('discoverBtn');
    const icon = document.getElementById('discoverBtnIcon');
    const text = document.getElementById('discoverBtnText');

    if (btn) btn.disabled = true;
    if (icon) icon.textContent = '⏳';
    if (text) text.textContent = `Discovering (${minExp}-${maxExp} YOE)...`;

    try {
        const res = await fetch('/api/discover', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ min_exp: minExp, max_exp: maxExp, target: 200 })
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Discovery failed');

        alert(`✓ ${data.message}`);
        await refreshAll();
    } catch (err) {
        alert(`❌ Discovery error: ${err.message}`);
    } finally {
        if (btn) btn.disabled = false;
        if (icon) icon.textContent = '🔍';
        if (text) text.textContent = `Discover ${minExp}-${maxExp} YOE Jobs`;
    }
}

async function fetchJSON(url, options = {}) {
    try {
        const sep = url.includes('?') ? '&' : '?';
        const cacheBustUrl = `${url}${sep}_t=${Date.now()}`;
        const reqOptions = {
            ...options,
            headers: {
                'Cache-Control': 'no-cache, no-store, must-revalidate',
                'Pragma': 'no-cache',
                ...(options.headers || {}),
            },
        };
        const res = await fetch(cacheBustUrl, reqOptions);
        let data = null;
        try {
            data = await res.json();
        } catch (_) {
            data = null;
        }
        if (!res.ok) {
            throw new Error(data?.detail || `HTTP ${res.status}`);
        }
        return data;
    } catch (err) {
        console.error(`Error fetching ${url}:`, err);
        return null;
    }
}

async function loadStats() {
    const data = await fetchJSON('/api/stats');
    if (!data) return;

    document.getElementById('statSubmitted').innerText = data.submitted_count;
    document.getElementById('statBlocked').innerText = data.blocked_count;
    document.getElementById('statQueue').innerText = data.queue_count;
    document.getElementById('statDeduped').innerText = data.deduped_count;

    const aiDot = document.getElementById('aiDot');
    const aiLabel = document.getElementById('aiModelLabel');
    if (data.ai_configured) {
        aiDot.style.backgroundColor = 'var(--success)';
        aiLabel.innerText = data.drafting_model || data.gemini_model || 'AI configured';
    } else {
        aiDot.style.backgroundColor = 'var(--error)';
        aiLabel.innerText = 'AI Off / Missing Key';
    }

    document.getElementById('cfgGemini').innerHTML = data.gemini_model
        ? `<span class="success">${escapeHTML(data.gemini_model)}</span>`
        : `<span class="error">Unconfigured</span>`;
    document.getElementById('cfgOpenAI').innerHTML = data.openai_configured
        ? `<span class="success">${escapeHTML(data.drafting_model || 'Configured')}</span>`
        : `<span class="error">Unconfigured</span>`;
    document.getElementById('cfgTavily').innerHTML = data.tavily_configured
        ? `<span class="success">Configured</span>`
        : `<span class="error">Unconfigured</span>`;
    document.getElementById('cfgChrome').innerHTML = data.browser_configured
        ? `<span class="success">Configured</span>`
        : `<span class="warning">Auto-detect</span>`;

    const appsData = await fetchJSON('/api/applications?status=all');
    if (appsData) {
        const recent = appsData.applications.slice(0, 5);
        document.getElementById('recentAppsTable').innerHTML = renderAppsTable(recent);
    }

}

async function loadApps(status) {
    currentAppStatus = status;
    const data = await fetchJSON(`/api/applications?status=${encodeURIComponent(status)}`);
    if (!data) return;

    currentApps = data.applications;
    document.getElementById('allAppsTable').innerHTML = renderAppsTable(currentApps);
}

function filterApps(status, btn) {
    currentAppStatus = status;
    document.querySelectorAll('#view-applications .filter-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    loadApps(status);
}

function badgeClassForStatus(status) {
    if (status === 'submitted') return 'badge-success';
    if (status === 'blocked' || status === 'widget-blocked') return 'badge-error';
    if (status === 'needs-user-input') return 'badge-warning';
    return 'badge-neutral';
}

function renderAppsTable(apps) {
    if (!apps.length) return `<div class="loading">No applications found.</div>`;

    let html = `<table>
        <thead><tr>
            <th>Company</th>
            <th>Role</th>
            <th>Status</th>
            <th>Details</th>
            <th>Action</th>
        </tr></thead><tbody>`;

    for (const app of apps) {
        const statusType = app.type || app.status || 'unknown';
        const payload = encodePayload({
            company: app.company || '',
            title: app.title || '',
            url: app.url || '',
        });
        const urlLink = app.url
            ? `<a href="${escapeHTML(app.url)}" target="_blank" rel="noreferrer" class="link">View Post</a>`
            : '-';
        const details = app.submitted_at || app.reason || '-';
        const manualBtn = statusType === 'blocked'
            ? `<button class="btn btn-outline btn-small" data-payload="${payload}" onclick="markManualApplyFromButton(this)">Mark Applied</button> `
            : '';
        const removeBtn = `<button class="btn btn-outline btn-small btn-danger" data-payload="${payload}" onclick="removeJobFromButton(this)">Remove</button>`;

        html += `<tr>
            <td><strong>${escapeHTML(app.company || '-')}</strong></td>
            <td>${escapeHTML(app.title || '-')}</td>
            <td><span class="badge ${badgeClassForStatus(statusType)}">${escapeHTML(statusType)}</span></td>
            <td><span class="detail-text">${escapeHTML(details)}</span><br>${urlLink}</td>
            <td><div style="display:flex;gap:6px;flex-wrap:wrap">${manualBtn}${removeBtn}</div></td>
        </tr>`;
    }

    html += `</tbody></table>`;
    return html;
}

async function markManualApplyFromButton(btn) {
    const payload = decodePayload(btn.dataset.payload);
    await markManualApply(payload.company, payload.title, payload.url);
}

function showToast(message, type = 'success') {
    let container = document.getElementById('toastContainer');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toastContainer';
        container.className = 'toast-container';
        document.body.appendChild(container);
    }

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.innerText = message;

    container.appendChild(toast);
    setTimeout(() => {
        toast.classList.add('fade-out');
        setTimeout(() => toast.remove(), 300);
    }, 2500);
}

function exportToExcel() {
    showToast('Downloading Excel report...', 'success');
    window.location.href = '/api/export';
}

async function markManualApply(company, title, url) {
    const res = await fetchJSON('/api/manual-apply', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({company, title, url}),
    });

    if (!res) {
        showToast('Could not mark this application. Check server logs.', 'error');
        return;
    }

    await refreshAll();
    showToast(`Marked ${company} as manually applied!`, 'success');
}

async function loadJobs(source) {
    currentJobSource = source;
    const search = document.getElementById('jobSearch')?.value || '';
    const minScore = document.getElementById('minScore')?.value || '0';
    const params = new URLSearchParams({
        source,
        search,
        min_score: minScore,
    });

    const data = await fetchJSON(`/api/jobs?${params.toString()}`);
    if (!data) return;

    currentJobs = data.jobs;
    document.getElementById('jobsTable').innerHTML = renderJobsTable(currentJobs);
    document.getElementById('jobsFooter').innerHTML =
        `<p style="padding:16px 24px; color:var(--text-secondary)">Showing ${data.total} ${escapeHTML(source)} jobs</p>`;
}

function filterJobs(source, btn) {
    currentJobSource = source;
    document.querySelectorAll('#view-jobs .filter-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    loadJobs(source);
}

function debounceJobSearch() {
    clearTimeout(searchTimeout);
    searchTimeout = setTimeout(() => loadJobs(currentJobSource), 300);
}

function updateScoreLabel() {
    document.getElementById('scoreLabel').innerText = document.getElementById('minScore').value;
}

async function removeJobFromButton(btn) {
    const payload = decodePayload(btn.dataset.payload);
    if (!payload.url && !payload.company) return;

    const res = await fetchJSON('/api/jobs/remove', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
            url: payload.url || '',
            company: payload.company || '',
            title: payload.title || '',
        }),
    });

    if (res && res.status === 'success') {
        showToast(`Removed ${payload.company || 'job'} from pipeline!`, 'success');
        await refreshAll();
    } else {
        showToast('Could not remove job.', 'error');
    }
}

let draggedJobUrl = null;

function onJobDragStart(e) {
    const tr = e.target.closest('tr');
    if (!tr) return;
    draggedJobUrl = tr.dataset.url;
    e.dataTransfer.effectAllowed = 'move';
    tr.style.opacity = '0.5';
}

function onJobDragOver(e) {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
}

async function onJobDrop(e) {
    e.preventDefault();
    const targetTr = e.target.closest('tr');
    if (!targetTr || !draggedJobUrl) return;
    targetTr.style.opacity = '1';

    const targetUrl = targetTr.dataset.url;
    if (draggedJobUrl === targetUrl) return;

    const rows = Array.from(document.querySelectorAll('#jobsTable tbody tr'));
    const urls = rows.map(r => r.dataset.url).filter(Boolean);

    const fromIdx = urls.indexOf(draggedJobUrl);
    const toIdx = urls.indexOf(targetUrl);

    if (fromIdx !== -1 && toIdx !== -1) {
        urls.splice(fromIdx, 1);
        urls.splice(toIdx, 0, draggedJobUrl);

        const res = await fetchJSON('/api/jobs/reorder', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ urls }),
        });

        if (res) {
            showToast('Reordered priority queue!', 'success');
            await loadJobs(currentJobSource);
        }
    }
}

async function toggleJobPriority(btn) {
    const payload = decodePayload(btn.dataset.payload);
    const currentPrio = (btn.dataset.priority || 'medium').toLowerCase();
    const nextPrio = currentPrio === 'medium' ? 'high' : (currentPrio === 'high' ? 'low' : 'medium');

    const res = await fetchJSON('/api/jobs/priority', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
            url: payload.url || '',
            company: payload.company || '',
            title: payload.title || '',
            priority: nextPrio,
        }),
    });

    if (res) {
        showToast(`Updated priority to ${nextPrio.toUpperCase()}`, 'success');
        await loadJobs(currentJobSource);
    }
}

function renderJobsTable(jobs) {
    if (!jobs.length) return `<div class="loading">No jobs found.</div>`;

    let html = `<table>
        <thead><tr>
            <th style="width:36px">Order</th>
            <th>Priority</th>
            <th>Company</th>
            <th>Role</th>
            <th>Location / Platform</th>
            <th>Score</th>
            <th>Link</th>
            <th>Action</th>
        </tr></thead><tbody>`;

    for (const job of jobs) {
        const score = job.fit_score || job.score || '-';
        const priority = (job.priority || 'medium').toLowerCase();
        const payload = encodePayload({
            company: job.company || '',
            title: job.title || '',
            url: job.url || '',
        });
        const urlLink = job.url
            ? `<a href="${escapeHTML(job.url)}" target="_blank" rel="noreferrer" class="link">Apply</a>`
            : '-';
        const removeBtn = `<button class="btn btn-outline btn-small btn-danger" data-payload="${payload}" onclick="removeJobFromButton(this)">Remove</button>`;

        let prioBadge = `<span class="badge badge-neutral" style="cursor:pointer" data-payload="${payload}" data-priority="${priority}" onclick="toggleJobPriority(this)">⚡ Med</span>`;
        if (priority === 'high') {
            prioBadge = `<span class="badge badge-error" style="cursor:pointer" data-payload="${payload}" data-priority="${priority}" onclick="toggleJobPriority(this)">🔥 High</span>`;
        } else if (priority === 'low') {
            prioBadge = `<span class="badge badge-warning" style="cursor:pointer" data-payload="${payload}" data-priority="${priority}" onclick="toggleJobPriority(this)">💤 Low</span>`;
        }

        html += `<tr draggable="true" data-url="${escapeHTML(job.url || '')}" ondragstart="onJobDragStart(event)" ondragover="onJobDragOver(event)" ondrop="onJobDrop(event)">
            <td style="cursor:grab;color:var(--text-secondary);text-align:center;font-size:1.1rem" title="Drag to reorder">⠿</td>
            <td>${prioBadge}</td>
            <td><strong>${escapeHTML(job.company || '-')}</strong></td>
            <td>${escapeHTML(job.title || '-')}</td>
            <td>${escapeHTML(job.location || '-')}<br><span style="color:var(--text-secondary);font-size:0.8rem">${escapeHTML(job.platform || '-')}</span></td>
            <td><span class="badge badge-neutral score-badge">${escapeHTML(score)}</span></td>
            <td>${urlLink}</td>
            <td>${removeBtn}</td>
        </tr>`;
    }

    html += `</tbody></table>`;
    return html;
}

function handleDragOver(e) {
    e.preventDefault();
    document.getElementById('dropzone').classList.add('dragover');
}

function handleDragLeave(e) {
    e.preventDefault();
    document.getElementById('dropzone').classList.remove('dragover');
}

function handleDrop(e) {
    e.preventDefault();
    document.getElementById('dropzone').classList.remove('dragover');
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        uploadFile(e.dataTransfer.files[0]);
    }
}

function handleFileSelect(e) {
    if (e.target.files && e.target.files.length > 0) {
        uploadFile(e.target.files[0]);
    }
}

async function uploadFile(file) {
    const formData = new FormData();
    formData.append('file', file);

    document.getElementById('uploadResult').style.display = 'block';
    document.getElementById('uploadResultHeader').innerHTML = `<h3>Uploading ${escapeHTML(file.name)}...</h3>`;
    document.getElementById('uploadResultBody').innerHTML = `<div class="loading">Processing file...</div>`;
    document.getElementById('uploadActions').style.display = 'none';
    document.getElementById('normalizeResult').style.display = 'none';

    try {
        const res = await fetch('/api/upload', {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();

        if (!res.ok) {
            throw new Error(data.detail || 'Upload failed');
        }

        document.getElementById('uploadResultHeader').innerHTML = `<h3 style="color:var(--success)">Upload Successful</h3>`;
        document.getElementById('uploadResultBody').innerHTML = `
            <p>Imported ${escapeHTML(data.imported)} jobs.</p>
            <p style="color:var(--text-secondary); font-size:0.9rem">Appended to raw_jobs.csv. Skipped ${escapeHTML(data.skipped)} invalid rows.</p>
        `;
        document.getElementById('uploadActions').style.display = 'block';
    } catch (err) {
        document.getElementById('uploadResultHeader').innerHTML = `<h3 style="color:var(--error)">Upload Failed</h3>`;
        document.getElementById('uploadResultBody').innerHTML = `<p>${escapeHTML(err.message)}</p>`;
    }

}

async function runNormalize() {
    const btn = document.querySelector('#uploadActions button');
    btn.disabled = true;
    btn.innerText = 'Processing...';

    const normalizeResult = document.getElementById('normalizeResult');
    normalizeResult.style.display = 'block';
    normalizeResult.innerHTML = `<div class="loading">Running normalization pipeline. This may take a minute if AI scoring is enabled...</div>`;

    try {
        const res = await fetch('/api/normalize', { method: 'POST' });
        const data = await res.json();

        if (!res.ok) {
            throw new Error(data.detail || 'Pipeline failed');
        }

        const result = data.result;
        normalizeResult.innerHTML = `
            <h3 style="color:var(--success); margin-bottom:12px;">Pipeline Complete</h3>
            <ul style="padding-left:20px; line-height:1.8">
                <li>Deduped: ${escapeHTML(result.after_dedupe)}</li>
                <li>Tracker filtered: ${escapeHTML(result.tracker_removed)}</li>
                <li>Ready queue size: <strong>${escapeHTML(result.ready_queue_size)}</strong></li>
            </ul>
        `;

        currentJobSource = 'queue';
        await refreshAll();
    } catch (err) {
        normalizeResult.innerHTML = `
            <h3 style="color:var(--error); margin-bottom:12px;">Pipeline Error</h3>
            <p>${escapeHTML(err.message)}</p>
        `;
    } finally {
        btn.disabled = false;
        btn.innerText = 'Run Normalize & Score Pipeline';
    }
}

async function loadConfig() {
    const data = await fetchJSON('/api/config');
    if (!data) return;

    let html = `<div class="card"><div class="card-header"><h2>AI Providers</h2></div><div class="table-container"><table><tbody>`;
    html += `<tr><td>Gemini API Key</td><td>${data.ai.gemini ? '<span class="badge badge-success">Configured</span>' : '<span class="badge badge-error">Missing</span>'}</td></tr>`;
    html += `<tr><td>OpenAI API Key</td><td>${data.ai.openai ? '<span class="badge badge-success">Configured</span>' : '<span class="badge badge-error">Missing</span>'}</td></tr>`;
    html += `<tr><td>Tavily API Key</td><td>${data.ai.tavily ? '<span class="badge badge-success">Configured</span>' : '<span class="badge badge-error">Missing</span>'}</td></tr>`;
    html += `<tr><td>Scoring Model</td><td><code>${escapeHTML(data.ai.scoring_model)}</code></td></tr>`;
    html += `<tr><td>Drafting Model</td><td><code>${escapeHTML(data.ai.drafting_model)}</code></td></tr>`;
    html += `</tbody></table></div></div>`;

    html += `<div class="card"><div class="card-header"><h2>Account Automation</h2></div><div class="table-container"><table><tbody>`;
    html += `<tr><td>Account Creation</td><td>${data.account.allow_account_creation ? '<span class="badge badge-success">Enabled</span>' : '<span class="badge badge-neutral">Disabled</span>'}</td></tr>`;
    html += `<tr><td>Generated Password Storage</td><td>${data.account.auto_generate_password ? '<span class="badge badge-success">OS Keychain</span>' : '<span class="badge badge-neutral">Manual</span>'}</td></tr>`;
    html += `<tr><td>Keychain Service</td><td><code>${escapeHTML(data.account.keyring_service)}</code></td></tr>`;
    html += `</tbody></table></div></div>`;

    html += `<div class="card"><div class="card-header"><h2>Pipeline Settings</h2></div><div class="table-container"><table><tbody>`;
    html += `<tr><td>Daily Submit Cap</td><td>${escapeHTML(data.pipeline.daily_submit_cap)}</td></tr>`;
    html += `<tr><td>Quick Apply Cap</td><td>${escapeHTML(data.pipeline.quick_apply_cap)}</td></tr>`;
    html += `<tr><td>Freshness (Days)</td><td>${escapeHTML(data.pipeline.freshness_days)}</td></tr>`;
    html += `<tr><td>Include LinkedIn</td><td>${data.pipeline.include_linkedin ? 'Yes' : 'No'}</td></tr>`;
    html += `</tbody></table></div></div>`;

    document.getElementById('configGrid').innerHTML = html;
}

// ── Answer Memory UI Handler Functions ──

let allLearnedAnswers = [];

async function loadLearnedAnswers() {
    const container = document.getElementById('answersListContainer');
    const countEl = document.getElementById('learnedAnswersCount');
    if (!container) return;

    try {
        const res = await fetchJSON('/api/learned-answers');
        allLearnedAnswers = res?.answers || [];
        if (countEl) countEl.innerText = `${allLearnedAnswers.length} answers memorized`;
        renderLearnedAnswers(allLearnedAnswers);
    } catch (e) {
        container.innerHTML = `<div class="empty-state">Failed to load answers: ${escapeHTML(e.message)}</div>`;
    }
}

function renderLearnedAnswers(answers) {
    const container = document.getElementById('answersListContainer');
    if (!container) return;

    if (!answers || answers.length === 0) {
        container.innerHTML = `
            <div class="empty-state" style="padding: 30px; text-align: center; color: var(--text-muted);">
                <p>No custom answers memorized yet. Use the form above to add one!</p>
            </div>
        `;
        return;
    }

    let html = `<div style="display: flex; flex-direction: column; gap: 14px;">`;
    for (const item of answers) {
        const qEscaped = escapeHTML(item.question);
        const aEscaped = escapeHTML(item.answer);
        const keyEscaped = escapeHTML(item.field_key || '');
        const dateStr = item.updated_at ? item.updated_at.split(' ')[0] : '';

        html += `
            <div class="answer-card" style="background: var(--bg-tertiary, #1e293b); border: 1px solid var(--border-color, #334155); border-radius: 8px; padding: 16px; display: flex; flex-direction: column; gap: 8px;">
                <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 12px;">
                    <div style="font-weight: 600; font-size: 14px; color: var(--text-main, #f8fafc); line-height: 1.4;">
                        Q: ${qEscaped}
                    </div>
                    <button class="btn btn-outline" onclick="handleDeleteAnswer('${encodeURIComponent(item.question)}')" style="padding: 4px 10px; font-size: 12px; color: #ef4444; border-color: rgba(239, 68, 68, 0.4); cursor: pointer;">
                        🗑️ Delete
                    </button>
                </div>
                <div style="font-size: 13px; color: #34d399; background: rgba(16, 185, 129, 0.1); padding: 8px 12px; border-radius: 6px; border-left: 3px solid #10b981; line-height: 1.4; white-space: pre-wrap;">
                    A: ${aEscaped}
                </div>
                <div style="display: flex; gap: 12px; font-size: 11px; color: var(--text-muted); align-items: center;">
                    ${keyEscaped ? `<span style="background: rgba(56, 189, 248, 0.15); color: #38bdf8; padding: 2px 8px; border-radius: 10px;">Key: ${keyEscaped}</span>` : ''}
                    <span>Source: ${escapeHTML(item.source || 'manual')}</span>
                    ${dateStr ? `<span>Updated: ${dateStr}</span>` : ''}
                </div>
            </div>
        `;
    }
    html += `</div>`;
    container.innerHTML = html;
}

function filterLearnedAnswers() {
    const input = document.getElementById('answersSearchInput');
    const query = (input?.value || '').toLowerCase().trim();
    if (!query) {
        renderLearnedAnswers(allLearnedAnswers);
        return;
    }
    const filtered = allLearnedAnswers.filter(a =>
        a.question.toLowerCase().includes(query) ||
        a.answer.toLowerCase().includes(query) ||
        (a.field_key && a.field_key.toLowerCase().includes(query))
    );
    renderLearnedAnswers(filtered);
}

async function handleMemorizeAnswer(event) {
    event.preventDefault();
    const qEl = document.getElementById('newAnswerQuestion');
    const aEl = document.getElementById('newAnswerText');
    const kEl = document.getElementById('newAnswerKey');
    const fbEl = document.getElementById('answerFormFeedback');
    const btn = document.getElementById('saveAnswerBtn');

    if (!qEl || !aEl) return;
    const question = qEl.value.trim();
    const answer = aEl.value.trim();
    const key = kEl ? kEl.value.trim() : '';

    if (!question || !answer) return;

    if (btn) btn.disabled = true;
    if (fbEl) {
        fbEl.style.display = 'block';
        fbEl.style.color = '#38bdf8';
        fbEl.innerText = 'Saving to memory...';
    }

    try {
        const res = await fetch('/api/learn', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question, answer, field_key: key }),
        });
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.detail || 'Failed to save answer');
        }
        if (fbEl) {
            fbEl.style.color = '#34d399';
            fbEl.innerText = '✓ Successfully memorized answer!';
            setTimeout(() => { fbEl.style.display = 'none'; }, 3000);
        }
        qEl.value = '';
        aEl.value = '';
        if (kEl) kEl.value = '';
        await loadLearnedAnswers();
    } catch (e) {
        if (fbEl) {
            fbEl.style.color = '#ef4444';
            fbEl.innerText = `✗ Error: ${e.message}`;
        }
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function handleDeleteAnswer(encodedQuestion) {
    const question = decodeURIComponent(encodedQuestion);
    if (!confirm(`Are you sure you want to delete this memorized answer?\n\n"${question}"`)) {
        return;
    }

    try {
        const res = await fetch('/api/learned-answers/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question }),
        });
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.detail || 'Failed to delete');
        }
        await loadLearnedAnswers();
    } catch (e) {
        alert(`Failed to delete: ${e.message}`);
    }
}
