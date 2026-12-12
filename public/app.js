const $ = (selector) => document.querySelector(selector);

const modelEditor = $('#modelEditor');
const modelMessage = $('#modelMessage');
const adapterEditor = $('#adapterEditor');
const adapterMessage = $('#adapterMessage');

// Everything that comes from a report, a model or a server is untrusted text.
const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ESCAPES[char]);
const badge = (status) => `<span class="badge ${esc(String(status).toLowerCase())}">${esc(status)}</span>`;
const code = (value) => `<code>${esc(value)}</code>`;

function describeError(data) {
  if (!data || data.detail === undefined) return '';
  if (typeof data.detail === 'string') return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((item) => `${(item.loc || []).slice(1).join('.')}: ${item.msg}`).join('; ');
  }
  return JSON.stringify(data.detail);
}

async function api(path, { method = 'GET', body } = {}) {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : typeof body === 'string' ? body : JSON.stringify(body),
  });
  let data = null;
  try { data = await response.json(); } catch { /* the server answered with something that is not JSON */ }
  if (!response.ok) throw new Error(describeError(data) || `Request failed (HTTP ${response.status}).`);
  return data;
}

async function runWith(button, target, task) {
  button.disabled = true;
  target.innerHTML = '<p class="hint">Running…</p>';
  try {
    await task();
  } catch (error) {
    target.innerHTML = `<p class="error">${esc(error.message)}</p>`;
  } finally {
    button.disabled = false;
  }
}

const summaryText = (summary = {}) => Object.entries(summary).map(([name, count]) => `${count} ${name}`).join(' · ');
const table = (headers, rows) =>
  `<table><thead><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>`;
const row = (cells) => `<tr>${cells.map((cell) => `<td>${cell}</td>`).join('')}</tr>`;
const runLine = (report) =>
  report.run_id ? `<p class="hint">Run ${esc(report.run_id)} · saved as ${code(report.report_file)}</p>` : '';

// --- graph ------------------------------------------------------------------------------

let graph = null;

function drawGraph(model) {
  const invalid = model.states.length * model.actions.length - model.valid_transitions.length;
  $('#stateCount').textContent = model.states.length;
  $('#actionCount').textContent = model.actions.length;
  $('#edgeCount').textContent = model.valid_transitions.length;
  $('#invalidCount').textContent = invalid;
  if (!window.cytoscape) {
    $('#graph').textContent = 'The graph library could not be loaded.';
    return;
  }
  if (graph) graph.destroy();
  graph = cytoscape({
    container: $('#graph'),
    elements: [
      ...model.states.map((id) => ({ data: { id, label: id } })),
      ...model.valid_transitions.map((edge, index) => ({
        data: { id: `e${index}`, source: edge.from, target: edge.to, label: edge.action },
      })),
    ],
    style: [
      { selector: 'node', style: { label: 'data(label)', color: '#e8edf6', 'background-color': '#285d4c', 'text-valign': 'center', 'text-halign': 'center', width: 110, height: 42, shape: 'round-rectangle', 'font-size': 12 } },
      { selector: 'edge', style: { label: 'data(label)', color: '#c4d5ee', 'line-color': '#88edc1', 'target-arrow-color': '#88edc1', 'target-arrow-shape': 'triangle', 'curve-style': 'bezier', 'font-size': 10, 'text-background-color': '#0d1420', 'text-background-opacity': 1 } },
    ],
    layout: { name: 'breadthfirst', directed: true, padding: 22, spacingFactor: 1.3 },
  });
}

// --- model and adapter --------------------------------------------------------------------

async function loadModel() {
  const model = await api('/api/model');
  modelEditor.value = JSON.stringify(model, null, 2);
  drawGraph(model);
}

async function loadAdapter() {
  adapterEditor.value = JSON.stringify(await api('/api/http-adapter'), null, 2);
}

$('#saveModel').onclick = async () => {
  try {
    const { warnings = [], ...model } = await api('/api/model', { method: 'PUT', body: modelEditor.value });
    modelMessage.textContent = ['Model saved.', ...warnings].join(' ');
    drawGraph(model);
  } catch (error) {
    modelMessage.textContent = error.message;
  }
};

$('#saveAdapter').onclick = async () => {
  try {
    const data = await api('/api/http-adapter', { method: 'PUT', body: adapterEditor.value });
    adapterEditor.value = JSON.stringify(data, null, 2);
    adapterMessage.textContent = 'Connection settings saved.';
  } catch (error) {
    adapterMessage.textContent = error.message;
  }
};

// --- runs --------------------------------------------------------------------------------------

$('#runFuzz').onclick = (event) =>
  runWith(event.currentTarget, $('#fuzzResult'), async () => {
    const report = await api('/api/plan/invalid-transitions', { method: 'POST' });
    const rows = report.cases.map((item) =>
      row([code(item.state), code(item.action), item.setup_actions ? esc(item.setup_actions.join(' → ') || '(none)') : '—', badge(item.status)]));
    $('#fuzzResult').innerHTML =
      `<p>${badge(report.status)} ${report.checked_invalid_transitions} forbidden transitions, ${report.unreachable} unreachable. Nothing was sent to any server.</p>` +
      table(['State', 'Forbidden action', 'Setup actions', 'Plan'], rows) + runLine(report);
  });

$('#runPath').onclick = (event) =>
  runWith(event.currentTarget, $('#pathResult'), async () => {
    const report = await api('/api/run/happy-path', { method: 'POST' });
    const mismatch = report.first_mismatch;
    const rows = (report.steps || []).map((step) =>
      row([step.step, code(step.action), code(step.expected), code(step.actual), badge(step.status)]));
    $('#pathResult').innerHTML =
      `<p>${badge(report.status)}` +
      (mismatch ? ` First mismatch at step ${esc(mismatch.step)}: expected ${code(mismatch.expected)}, got ${code(mismatch.actual)}.` : '') +
      (report.error ? ` ${esc(report.error)} (step ${esc(report.error_step)})` : '') +
      (report.cleanup_error ? ` Cleanup failed: ${esc(report.cleanup_error)}` : '') +
      '</p>' + table(['Step', 'Action', 'Expected', 'Actual', 'Result'], rows) + runLine(report);
  });

$('#runInvalid').onclick = (event) =>
  runWith(event.currentTarget, $('#pathResult'), async () => {
    const report = await api('/api/run/invalid-transitions', { method: 'POST' });
    const rows = report.cases.map((item) =>
      row([
        code(item.state), code(item.action), esc(item.http_status ?? ''),
        item.actual_after === undefined ? '' : code(item.actual_after),
        `${badge(item.status)} ${esc(item.detail || item.error || '')}` + (item.cleanup_error ? ` <em>cleanup: ${esc(item.cleanup_error)}</em>` : ''),
      ]));
    $('#pathResult').innerHTML =
      `<p>${badge(report.status)} ${esc(summaryText(report.summary))}</p>` +
      table(['State', 'Forbidden action', 'HTTP', 'State after attempt', 'Result'], rows) + runLine(report);
  });

$('#runSequences').onclick = (event) =>
  runWith(event.currentTarget, $('#sequenceResult'), async () => {
    const report = await api('/api/run/random-sequences', {
      method: 'POST',
      body: {
        sequence_count: Number($('#sequenceCount').value),
        sequence_length: Number($('#sequenceLength').value),
        seed: Number($('#sequenceSeed').value),
      },
    });
    const rows = report.sequences.map((item) => {
      const failure = item.first_failure;
      const detail = failure
        ? `Step ${esc(failure.step)}: ${code(failure.action)} — ${esc(failure.detail || failure.error || `expected ${failure.expected}, got ${failure.actual}`)}` +
          (item.minimal_reproducer ? `<br>Reproduce with: ${code(item.minimal_reproducer.join(' → '))}` : '')
        : '';
      return row([item.sequence, esc(item.actions.join(' → ')), badge(item.status), detail]);
    });
    $('#sequenceResult').innerHTML =
      `<p>${badge(report.status)} seed ${esc(report.seed)} · ${esc(summaryText(report.summary))}</p>` +
      table(['#', 'Actions', 'Result', 'First failure'], rows) + runLine(report);
  });

$('#analyzeApi').onclick = (event) => {
  const file = $('#openapiFile').files[0];
  const baseUrl = $('#baseUrl').value.trim();
  const message = $('#apiMessage');
  if (!file || !baseUrl) {
    message.textContent = 'Choose an OpenAPI file and enter the application base URL.';
    return Promise.resolve();
  }
  message.textContent = '';
  return runWith(event.currentTarget, $('#apiResults'), async () => {
    const report = await api('/api/openapi/analyze', {
      method: 'POST',
      body: { document: await file.text(), base_url: baseUrl },
    });
    message.textContent = `Found ${report.operation_count} operations (${summaryText(report.summary)}). Only GET requests were executed.`;
    const rows = report.results.map((item) =>
      row([code(item.method), code(item.path), esc(item.operationId || ''), badge(item.status), esc(item.http_status || item.detail || '')]));
    $('#apiResults').innerHTML = table(['Method', 'Path', 'Operation ID', 'Status', 'Details'], rows);
  });
};

loadModel().catch((error) => { modelMessage.textContent = error.message; });
loadAdapter().catch((error) => { adapterMessage.textContent = error.message; });
