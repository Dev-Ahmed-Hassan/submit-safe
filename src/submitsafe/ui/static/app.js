/* SubmitSafe — Minimal Utilitarian Frontend Controller */

let currentThreadId = null;
let selectedRubricUpload = null;

// Directory / PDF Picker state
let pickerMode = 'folder';
let pickerData = null;
let pickerSelectedPdf = null;

const FOLDER_SVG = `<svg class="ico" viewBox="0 0 16 16"><path d="M1.75 3.5h4.1l1.4 1.5h7v7.5H1.75z"/></svg>`;
const FILE_SVG = `<svg class="ico" viewBox="0 0 16 16"><path d="M3.5 2h6l3 3v9h-9z"/><path d="M9.5 2v3h3"/></svg>`;

function esc(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function baseName(p) {
  return String(p || '').split(/[\\/]/).filter(Boolean).pop() || p;
}

/* Theme & View Switching */
function initTheme() {
  const saved = localStorage.getItem('submitsafe_theme') || 'light';
  document.documentElement.setAttribute('data-theme', saved);
  document.getElementById('theme-btn').textContent = saved === 'dark' ? 'Light' : 'Dark';
}

function toggleTheme() {
  const curr = document.documentElement.getAttribute('data-theme') || 'light';
  const next = curr === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  localStorage.setItem('submitsafe_theme', next);
  document.getElementById('theme-btn').textContent = next === 'dark' ? 'Light' : 'Dark';
}

function showView(view) {
  document.getElementById('view-select').classList.toggle('hidden', view !== 'select');
  document.getElementById('view-running').classList.toggle('hidden', view !== 'running');
  document.getElementById('view-review').classList.toggle('hidden', view !== 'review');
  document.getElementById('view-done').classList.toggle('hidden', view !== 'done');

  const idx = view === 'select' || view === 'running' ? 1 : view === 'review' ? 2 : 3;
  for (let i = 1; i <= 3; i++) {
    const el = document.getElementById(`nav-${i}`);
    el.classList.remove('active', 'done');
    if (i < idx) el.classList.add('done');
    else if (i === idx) el.classList.add('active');
  }
  window.scrollTo({ top: 0 });
}

/* ------------------------------------------------------------------ */
/* Scrollable + Searchable Local Directory & PDF Picker               */
/* ------------------------------------------------------------------ */
async function openPicker(mode) {
  pickerMode = mode;
  pickerSelectedPdf = null;
  document.getElementById('picker-filter').value = '';
  document.getElementById('picker-title').textContent =
    mode === 'folder' ? 'Select project directory' : 'Select rubric PDF';
  document.getElementById('picker-confirm-btn').textContent =
    mode === 'folder' ? 'Select folder' : 'Select PDF';
  document.getElementById('picker-backdrop').classList.remove('hidden');

  const seed =
    mode === 'folder'
      ? document.getElementById('project-path').value.trim()
      : document.getElementById('rubric-path').value.trim() ||
        document.getElementById('project-path').value.trim();
  await browsePath(seed);
}

function closePicker() {
  document.getElementById('picker-backdrop').classList.add('hidden');
}

async function pickerGoUp() {
  if (pickerData && pickerData.parent_path) {
    await browsePath(pickerData.parent_path);
  }
}

async function browsePath(targetPath) {
  const includePdfs = pickerMode === 'pdf';
  const res = await fetch(
    `/api/fs/browse?path=${encodeURIComponent(targetPath || '')}&include_pdfs=${includePdfs}`
  );
  if (!res.ok) return;
  pickerData = await res.json();
  pickerSelectedPdf = null;

  document.getElementById('picker-path-input').value = pickerData.current_path;
  document.getElementById('picker-up-btn').disabled = !pickerData.parent_path;
  document.getElementById('picker-filter').value = '';

  document.getElementById('picker-places').innerHTML = pickerData.shortcuts
    .map((s) => {
      const arg = JSON.stringify(s.path).replace(/"/g, '&quot;');
      return `<button type="button" class="place-btn" onclick="browsePath(${arg})">${esc(s.label)}</button>`;
    })
    .join('');

  renderPickerEntries();
}

function renderPickerEntries() {
  if (!pickerData) return;
  const q = document.getElementById('picker-filter').value.trim().toLowerCase();
  const listEl = document.getElementById('picker-list');

  const dirs = pickerData.directories.filter((d) => !q || d.name.toLowerCase().includes(q));
  const files =
    pickerMode === 'pdf'
      ? pickerData.files.filter((f) => !q || f.name.toLowerCase().includes(q))
      : [];

  let html = '';
  for (const d of dirs) {
    const arg = JSON.stringify(d.path).replace(/"/g, '&quot;');
    html += `
      <button type="button" class="entry-btn" onclick="browsePath(${arg})">
        <span class="entry-name">${FOLDER_SVG}<span>${esc(d.name)}</span></span>
        <span class="entry-kind">Folder</span>
      </button>
    `;
  }
  for (const f of files) {
    const arg = JSON.stringify(f.path).replace(/"/g, '&quot;');
    const isSel = pickerSelectedPdf === f.path ? 'selected' : '';
    html += `
      <button type="button" class="entry-btn pdf-row ${isSel}" onclick="selectPdfRow(${arg})" ondblclick="selectPdfRow(${arg}); confirmPicker()">
        <span class="entry-name">${FILE_SVG}<span>${esc(f.name)}</span></span>
        <span class="entry-kind">PDF</span>
      </button>
    `;
  }

  if (!html) {
    html = `<div class="muted" style="padding:24px 12px; text-align:center">
      ${q ? 'No matching items.' : pickerMode === 'pdf' ? 'No folders or PDF files here.' : 'No subfolders inside this directory.'}
    </div>`;
  }

  listEl.innerHTML = html;
  updatePickerFooter();
}

function selectPdfRow(fullPath) {
  pickerSelectedPdf = fullPath;
  renderPickerEntries();
}

function updatePickerFooter() {
  const label = document.getElementById('picker-selected-label');
  const btn = document.getElementById('picker-confirm-btn');
  if (pickerMode === 'folder') {
    label.textContent = pickerData ? pickerData.current_path : '';
    btn.disabled = !(pickerData && pickerData.current_path);
  } else {
    label.textContent = pickerSelectedPdf || 'Select a PDF file';
    btn.disabled = !pickerSelectedPdf;
  }
}

function confirmPicker() {
  if (pickerMode === 'folder' && pickerData?.current_path) {
    document.getElementById('project-path').value = pickerData.current_path;
    const note = document.getElementById('auto-rubric-note');
    if (
      pickerData.detected_rubric &&
      !document.getElementById('rubric-path').value.trim() &&
      !selectedRubricUpload
    ) {
      document.getElementById('rubric-path').value = pickerData.detected_rubric;
      note.textContent = `Auto-selected ${baseName(pickerData.detected_rubric)} from folder.`;
      note.classList.remove('hidden');
    } else {
      note.classList.add('hidden');
    }
  } else if (pickerMode === 'pdf' && pickerSelectedPdf) {
    document.getElementById('rubric-path').value = pickerSelectedPdf;
    selectedRubricUpload = null;
    document.getElementById('dropzone-label').textContent = 'Or drop a PDF file here to upload';
  }
  closePicker();
}

/* Dropzone */
function initDropzone() {
  const dz = document.getElementById('pdf-dropzone');
  const input = document.getElementById('rubric-file');
  const label = document.getElementById('dropzone-label');

  const setFile = (f) => {
    selectedRubricUpload = f;
    if (f) {
      label.textContent = `Uploaded: ${f.name}`;
      document.getElementById('rubric-path').value = '';
    } else {
      label.textContent = 'Or drop a PDF file here to upload';
    }
  };

  dz.addEventListener('click', () => input.click());
  input.addEventListener('change', () => setFile(input.files[0] || null));
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('dragover'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
  dz.addEventListener('drop', (e) => {
    e.preventDefault();
    dz.classList.remove('dragover');
    if (e.dataTransfer.files.length > 0) setFile(e.dataTransfer.files[0]);
  });
}

/* ------------------------------------------------------------------ */
/* Doctor & Settings                                                  */
/* ------------------------------------------------------------------ */
async function refreshDoctor() {
  const res = await fetch('/api/doctor');
  const doc = await res.json();
  const okCount = doc.checks.filter((c) => c.status === 'ok').length;
  const hasErr = doc.checks.some((c) => c.status === 'error');
  const hasWarn = doc.checks.some((c) => c.status === 'warning');

  document.getElementById('health-dot').className =
    'status-dot ' + (hasErr ? 'error' : hasWarn ? 'warning' : 'ok');
  document.getElementById('health-label').textContent = hasErr
    ? `Setup (${okCount}/${doc.checks.length})`
    : `Ready (${okCount}/${doc.checks.length})`;

  const missing = doc.checks.filter((c) => c.status === 'error');
  const notice = document.getElementById('setup-notice');
  if (notice) {
    if (missing.length > 0) {
      document.getElementById('setup-notice-text').textContent =
        `Setup required: ${missing.map((m) => m.name).join(', ')} not ready.`;
      notice.classList.remove('hidden');
    } else {
      notice.classList.add('hidden');
    }
  }

  const list = document.getElementById('doctor-list');
  if (list) {
    list.innerHTML = doc.checks
      .map(
        (c) => `
      <li class="divided-row" style="padding:8px 12px">
        <div style="display:flex; justify-content:space-between; align-items:center">
          <span style="font-weight:500">${esc(c.name)}</span>
          <span class="badge ${c.status === 'ok' ? 'ok' : c.status === 'warning' ? 'warn' : 'err'}">${esc(c.status)}</span>
        </div>
        <div class="muted">${esc(c.detail)}</div>
        ${c.fix_hint ? `<div class="muted" style="margin-top:3px">Fix: <code>${esc(c.fix_hint)}</code></div>` : ''}
      </li>`
      )
      .join('');
  }
}

async function openSettings() {
  document.getElementById('settings-backdrop').classList.remove('hidden');
  const [cfgRes, memRes] = await Promise.all([fetch('/api/config'), fetch('/api/memory')]);
  const cfg = await cfgRes.json();
  const mem = await memRes.json();

  document.getElementById('cfg-name').value = cfg.student_name || '';
  document.getElementById('cfg-id').value = cfg.student_id || '';
  document.getElementById('cfg-provider').value = cfg.llm_provider || 'gemini';
  document.getElementById('cfg-model').value = cfg.llm_model || '';
  document.getElementById('memory-stats').textContent =
    `${mem.cached_rubrics} cached rubrics · ${mem.recorded_mistakes} tracked mistakes`;
  refreshDoctor();
}

function closeSettings() {
  document.getElementById('settings-backdrop').classList.add('hidden');
}

async function saveSettings() {
  const payload = {
    student_name: document.getElementById('cfg-name').value,
    student_id: document.getElementById('cfg-id').value,
    llm_provider: document.getElementById('cfg-provider').value,
    llm_model: document.getElementById('cfg-model').value,
    api_key: document.getElementById('cfg-key').value || null,
  };
  const res = await fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    document.getElementById('cfg-key').value = '';
    document.getElementById('cfg-msg').textContent = 'Saved';
    refreshDoctor();
  }
}

async function clearMemory() {
  if (!confirm('Clear local SubmitSafe memory?')) return;
  await fetch('/api/memory', { method: 'DELETE' });
  document.getElementById('cfg-msg').textContent = 'Cleared';
  openSettings();
}

/* ------------------------------------------------------------------ */
/* Live Async Execution & Review Rendering                            */
/* ------------------------------------------------------------------ */
async function startRun() {
  const errBox = document.getElementById('run-error');
  errBox.classList.add('hidden');

  const projectPath = document.getElementById('project-path').value.trim();
  const rubricPath = document.getElementById('rubric-path').value.trim();
  if (!projectPath) {
    errBox.textContent = 'Project directory is required.';
    errBox.classList.remove('hidden');
    showView('select');
    return;
  }
  if (!rubricPath && !selectedRubricUpload) {
    errBox.textContent = 'Rubric PDF is required.';
    errBox.classList.remove('hidden');
    showView('select');
    return;
  }

  const fd = new FormData();
  fd.append('project_path', projectPath);
  fd.append('rubric_path', rubricPath);
  fd.append('skip_sandbox', document.getElementById('skip-sandbox').checked);
  if (selectedRubricUpload) fd.append('rubric_file', selectedRubricUpload);

  showView('running');
  const logEl = document.getElementById('live-log');
  const elapsedEl = document.getElementById('running-elapsed');
  logEl.textContent = 'Starting pipeline...\n';
  const t0 = performance.now();

  try {
    const startRes = await fetch('/api/runs/start_async', { method: 'POST', body: fd });
    const startData = await startRes.json();
    if (!startRes.ok) {
      showView('select');
      errBox.textContent = startData.detail || 'Failed to start check.';
      errBox.classList.remove('hidden');
      return;
    }

    const jobId = startData.job_id;
    while (true) {
      await new Promise((r) => setTimeout(r, 350));
      elapsedEl.textContent = `${((performance.now() - t0) / 1000).toFixed(1)}s`;
      const pollRes = await fetch(`/api/runs/jobs/${jobId}`);
      const job = await pollRes.json();

      if (job.events && job.events.length) {
        logEl.textContent = job.events.join('\n');
        logEl.scrollTop = logEl.scrollHeight;
      }

      if (job.status === 'error') {
        showView('select');
        errBox.textContent = job.error || 'Verification failed.';
        errBox.classList.remove('hidden');
        return;
      }
      if (job.status === 'ready' && job.result) {
        currentThreadId = job.result.thread_id;
        renderReview(
          job.result,
          projectPath,
          selectedRubricUpload ? selectedRubricUpload.name : rubricPath
        );
        showView('review');
        return;
      }
    }
  } catch (e) {
    showView('select');
    errBox.textContent = String(e);
    errBox.classList.remove('hidden');
  }
}

function switchTab(name) {
  for (const t of ['action', 'sandbox', 'rubric', 'passed']) {
    document.getElementById(`tab-${t}`).classList.toggle('hidden', t !== name);
    document.getElementById(`tabbtn-${t}`).classList.toggle('active', t === name);
  }
}

function renderReview(data, projectPath, rubricLabel) {
  const v = data.verdict;
  const r = data.rubric;

  document.getElementById('context-summary').textContent =
    `${baseName(projectPath)}  /  ${baseName(rubricLabel)}`;

  const sbLast = (data.sandbox_results || []).slice(-1)[0]?.status || 'n/a';
  document.getElementById('tabbtn-action').textContent =
    v.status === 'BLOCKED'
      ? `Action plan (${v.must_fix_manually.length})`
      : 'Action plan';
  document.getElementById('tabbtn-sandbox').textContent = `Sandbox (${sbLast})`;
  document.getElementById('tabbtn-rubric').textContent = `Rubric rules (${r.grounded_rules.length})`;
  document.getElementById('tabbtn-passed').textContent = `Passed (${v.passed_checks.length})`;

  // Minimal Verdict Header (clean typographic hierarchy, no giant pastel banner)
  const vh = document.getElementById('verdict-header');
  if (v.status === 'BLOCKED') {
    vh.innerHTML = `
      <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px">
        <span class="badge err">Blocked</span>
        <span style="font-size:15px; font-weight:600">${v.must_fix_manually.length} blocking issue(s) require manual fix</span>
      </div>
      <p class="view-desc">Resolve the items below in your project directory, then click <strong>Re-run check</strong>.${
        v.auto_fixable_edits.length
          ? ` (${v.auto_fixable_edits.length} staged cleanup edit(s) will apply once unblocked.)`
          : ''
      }</p>
    `;
  } else if (v.status === 'NEEDS_APPROVAL') {
    vh.innerHTML = `
      <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px">
        <span class="badge ok">Ready for approval</span>
        <span style="font-size:15px; font-weight:600">Review ${v.auto_fixable_edits.length} staged edit(s)</span>
      </div>
      <p class="view-desc">Selected edits are applied only to a clean staging copy before building the archive.</p>
    `;
  } else {
    vh.innerHTML = `
      <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px">
        <span class="badge ok">Ready</span>
        <span style="font-size:15px; font-weight:600">All automated compliance checks passed</span>
      </div>
      <p class="view-desc">Confirm below to build your submission archive in the staging directory.</p>
    `;
  }

  // TAB 1: ACTION PLAN
  const actionEl = document.getElementById('tab-action');
  if (v.status === 'BLOCKED') {
    const rows = v.must_fix_manually
      .map(
        (f, idx) => `
      <li class="divided-row">
        <div style="display:flex; align-items:baseline; justify-content:space-between; gap:8px; flex-wrap:wrap">
          <span style="font-weight:500">${idx + 1}. ${esc(f.message)}</span>
          <div class="row" style="gap:4px">
            <span class="badge">${esc(f.category)}</span>
            ${f.file_path ? `<span class="path-tag">${esc(f.file_path)}</span>` : ''}
          </div>
        </div>
        ${f.suggestion ? `<div class="muted" style="margin-top:4px">Fix: ${esc(f.suggestion)}</div>` : ''}
      </li>`
      )
      .join('');

    const stagedBlock = v.auto_fixable_edits.length
      ? `
      <details style="margin-top:14px">
        <summary class="muted" style="cursor:pointer; font-weight:500">
          Staged cleanup edits queued (${v.auto_fixable_edits.length})
        </summary>
        <div class="panel" style="margin-top:8px">
          <ul class="divided-list">
            ${v.auto_fixable_edits
              .map(
                (e) => `
              <li class="divided-row" style="padding:8px 14px">
                <input type="checkbox" class="edit-cb" value="${esc(e.edit_id)}" checked hidden />
                <span class="path-tag">${esc(e.action)}: ${esc(e.relative_path)}</span>
                <span class="muted" style="margin-left:6px">${esc(e.reason)}</span>
              </li>`
              )
              .join('')}
          </ul>
        </div>
      </details>`
      : '';

    actionEl.innerHTML = `
      <div class="panel">
        <div class="panel-head">
          <span class="panel-head-title">Manual fixes required</span>
          <button type="button" class="btn btn-primary" style="height:26px; font-size:12px" onclick="startRun()">Re-run check</button>
        </div>
        <ul class="divided-list">${rows}</ul>
      </div>
      ${stagedBlock}
      <div style="margin-top:14px; display:flex; justify-content:space-between; align-items:center">
        <span class="muted">Compliant archive packaging is disabled while blocking issues remain.</span>
        <button type="button" class="text-link" onclick="submitApproval(true, true)">Export incomplete draft anyway</button>
      </div>
    `;
  } else {
    let html = '';

    if (v.auto_fixable_edits.length) {
      html += `
        <div class="panel" style="margin-bottom:14px">
          <div class="panel-head">
            <span class="panel-head-title">Staged edits (applied to copy only)</span>
          </div>
          <ul class="divided-list">
            ${v.auto_fixable_edits
              .map(
                (e, i) => `
              <li class="divided-row">
                <label style="display:flex; align-items:flex-start; gap:8px; cursor:pointer; margin:0">
                  <input type="checkbox" class="edit-cb" value="${esc(e.edit_id)}" checked style="margin-top:2px" />
                  <div style="flex:1; min-width:0">
                    <div style="display:flex; justify-content:space-between; gap:8px">
                      <span><span class="path-tag">${esc(e.action)}</span> <span class="mono">${esc(e.relative_path)}</span></span>
                      ${
                        e.content
                          ? `<button type="button" class="text-link" onclick="event.preventDefault(); document.getElementById('ed-prev-${i}').classList.toggle('hidden')">Preview</button>`
                          : ''
                      }
                    </div>
                    <div class="muted" style="margin-top:2px">${esc(e.reason)}</div>
                    ${e.content ? `<pre class="code-box hidden" id="ed-prev-${i}">${esc(e.content)}</pre>` : ''}
                  </div>
                </label>
              </li>`
              )
              .join('')}
          </ul>
        </div>
      `;
    }

    const manualItems = [
      ...v.advisory_warnings.map((w) => ({ kind: 'warn', text: w.message, meta: w.category })),
      ...v.manual_rubric_checklist.map((m) => ({
        kind: 'check',
        text: m.description,
        meta: `p.${m.page}`,
      })),
    ];

    if (manualItems.length) {
      html += `
        <div class="panel" style="margin-bottom:14px">
          <div class="panel-head">
            <span class="panel-head-title">Notes &amp; manual checklist</span>
          </div>
          <ul class="divided-list">
            ${manualItems
              .map((it) =>
                it.kind === 'warn'
                  ? `<li class="divided-row"><span class="badge warn" style="margin-right:6px">${esc(it.meta)}</span>${esc(it.text)}</li>`
                  : `<li class="divided-row">
                      <label style="display:flex; align-items:flex-start; gap:8px; cursor:pointer">
                        <input type="checkbox" style="margin-top:2px" />
                        <span style="flex:1">${esc(it.text)}</span>
                        <span class="muted">${esc(it.meta)}</span>
                      </label>
                    </li>`
              )
              .join('')}
          </ul>
        </div>
      `;
    }

    html += `
      <div class="row">
        <button type="button" class="btn btn-primary" onclick="submitApproval(true, false)">Build archive</button>
        <button type="button" class="btn btn-default" onclick="showView('select')">Cancel</button>
      </div>
    `;
    actionEl.innerHTML = html;
  }

  // TAB 2: SANDBOX
  const sbs = data.sandbox_results || [];
  document.getElementById('tab-sandbox').innerHTML = `
    <div class="panel">
      <div class="panel-head"><span class="panel-head-title">Docker clean-room execution</span></div>
      <ul class="divided-list">
        ${
          sbs.length
            ? sbs
                .map(
                  (s) => `
            <li class="divided-row">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:8px">
                <span style="font-weight:500">${esc(s.phase)} run</span>
                <div class="row" style="gap:6px">
                  <span class="muted">${s.duration_sec}s</span>
                  <span class="badge ${s.status === 'passed' ? 'ok' : s.status === 'skipped' ? 'warn' : 'err'}">${esc(s.status)}</span>
                </div>
              </div>
              ${s.command_executed ? `<div class="muted" style="margin-top:3px">Command: <code class="mono">${esc(s.command_executed)}</code></div>` : ''}
              ${s.diagnosis ? `<div class="muted" style="margin-top:3px">${esc(s.diagnosis)}</div>` : ''}
              ${
                s.run_log || s.install_log
                  ? `<details style="margin-top:6px"><summary class="text-link">Logs</summary><pre class="code-box">${esc(
                      (s.install_log ? s.install_log + '\n' : '') + (s.run_log || '')
                    )}</pre></details>`
                  : ''
              }
            </li>`
                )
                .join('')
            : '<li class="divided-row muted">Not executed.</li>'
        }
      </ul>
    </div>
  `;

  // TAB 3: RUBRIC RULES
  document.getElementById('tab-rubric').innerHTML = `
    <div class="panel">
      <div class="panel-head">
        <span class="panel-head-title">${esc(r.assignment_title)} (${esc(r.primary_language)})</span>
      </div>
      <ul class="divided-list">
        ${
          r.grounded_rules.length
            ? r.grounded_rules
                .map(
                  (rule) => `
              <li class="divided-row">
                <div style="display:flex; justify-content:space-between; gap:8px">
                  <span>${esc(rule.description)}</span>
                  <span class="badge">p.${rule.page} · ${esc(rule.verification_type)}</span>
                </div>
                <div class="muted" style="margin-top:3px">"${esc(rule.source_quote)}"</div>
              </li>`
                )
                .join('')
            : '<li class="divided-row muted">No rules extracted.</li>'
        }
      </ul>
    </div>
  `;

  // TAB 4: PASSED
  document.getElementById('tab-passed').innerHTML = `
    <div class="panel">
      <div class="panel-head"><span class="panel-head-title">Passed checks (${v.passed_checks.length})</span></div>
      <ul class="divided-list">
        ${
          v.passed_checks.length
            ? v.passed_checks
                .map(
                  (p) => `
              <li class="divided-row" style="display:flex; justify-content:space-between; gap:8px">
                <span>${esc(p.message)}</span>
                ${p.file_path ? `<span class="path-tag">${esc(p.file_path)}</span>` : ''}
              </li>`
                )
                .join('')
            : '<li class="divided-row muted">None.</li>'
        }
      </ul>
    </div>
  `;

  switchTab('action');
}

/* ------------------------------------------------------------------ */
/* View 3: Export                                                     */
/* ------------------------------------------------------------------ */
async function submitApproval(release, forceDraft) {
  const boxes = Array.from(document.querySelectorAll('.edit-cb'));
  const approved = boxes.filter((b) => b.checked).map((b) => b.value);
  const rejected = boxes.filter((b) => !b.checked).map((b) => b.value);

  const res = await fetch(`/api/runs/${currentThreadId}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      approved_edit_ids: approved,
      rejected_edit_ids: rejected,
      release_approved: release,
      force_draft_export: forceDraft,
    }),
  });
  const data = await res.json();
  const doneEl = document.getElementById('view-done');

  if (data.package_output) {
    const pkg = data.package_output;
    const zipName = baseName(pkg.zip_path);
    const isDraft = zipName.startsWith('DRAFT_INCOMPLETE_');
    const kb = (pkg.zip_size_bytes / 1024).toFixed(1);

    doneEl.innerHTML = `
      <div class="view-header">
        <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px">
          <span class="badge ${isDraft ? 'warn' : 'ok'}">${isDraft ? 'Draft' : 'Ready'}</span>
          <h2 class="view-title" style="margin:0">${isDraft ? 'Incomplete draft exported' : 'Archive built'}</h2>
        </div>
        <p class="view-desc">Staged cleanly outside your source directory.</p>
      </div>

      <div class="panel" style="margin-bottom:14px">
        <div class="panel-section" style="display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap">
          <div>
            <div class="mono" style="font-weight:600">${esc(zipName)}</div>
            <div class="muted">${kb} KB · ${pkg.included_files.length} included · ${pkg.excluded_files.length} excluded</div>
            <div class="muted mono" style="margin-top:2px">${esc(pkg.zip_path)}</div>
          </div>
          <a class="btn btn-primary" href="/api/runs/${currentThreadId}/download">Download .zip</a>
        </div>
      </div>

      <details style="margin-bottom:16px">
        <summary class="text-link">View Readiness Report (Markdown)</summary>
        <pre class="code-box" style="max-height:340px">${esc(data.report_markdown || '')}</pre>
      </details>

      <div class="row">
        <button type="button" class="btn btn-default" onclick="showView('review')">Back to review</button>
        <button type="button" class="btn btn-quiet" onclick="showView('select')">New check</button>
      </div>
    `;
  } else {
    doneEl.innerHTML = `
      <div class="view-header">
        <h2 class="view-title">No archive built</h2>
        <p class="view-desc">Packaging was cancelled or blocked by unapproved required files.</p>
      </div>
      <button type="button" class="btn btn-default" onclick="showView('review')">Back to review</button>
    `;
  }

  showView('done');
}

initTheme();
initDropzone();
refreshDoctor();
