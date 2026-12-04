/* GDC 工作台（第九步）
 * 单页无构建：原生 DOM + fetch，2 秒轮询任务详情。
 * 所有状态文案与可用性都来自后端（/v1/tasks/{id}/nodes 与节点详情），
 * 前端只负责渲染，不重复实现状态机。
 */

'use strict';

const API = '';
const POLL_MS = 2000;
const LIST_POLL_MS = 10000;

const STATUS_TEXT = {
  pending: '待执行',
  queued: '排队中',
  running: '执行中',
  retrying: '重试中',
  succeeded: '已完成',
  warning: '完成有警告',
  blocked: '等待人工',
  failed: '已失败',
  skipped: '已跳过',
  rolled_back: '已回滚',
  cancelled: '已取消',
};

const TASK_STATE_TEXT = {
  PENDING: '待执行',
  PLANNED: '已规划',
  RUNNING: '执行中',
  BLOCKED: '等待人工',
  DELIVERED: '已交付',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  ESCALATED: '升级人工',
  ROLLED_BACK: '已回滚',
};

const LEVEL_TEXT = { L1: 'L1 轻量', L2: 'L2 标准', L3: 'L3 高风险' };

const PHASE_LABEL = {
  代码生成: 'chain.codegen',
  评审与门禁: 'chain.review + gate',
  '提交与 PR': 'chain.commit',
};

const state = {
  projectId: null,
  tasks: [],
  filter: '',
  search: '',
  taskId: null,
  task: null,
  cards: [],
  detail: null,
  detailNode: null,
  detailTab: 'overview',
  centerTab: 'timeline',
  delivery: null,
  busy: false,
  pollTimer: null,
  listTimer: null,
  toastTimer: null,
  skipNode: null,
};

const dom = {
  conn: document.getElementById('conn-state'),
  projectLabel: document.getElementById('project-label'),
  newTaskForm: document.getElementById('new-task'),
  requirement: document.getElementById('requirement'),
  title: document.getElementById('title'),
  search: document.getElementById('search'),
  filters: document.getElementById('filters'),
  taskList: document.getElementById('task-list'),
  taskListEmpty: document.getElementById('task-list-empty'),
  taskPlaceholder: document.getElementById('task-placeholder'),
  taskView: document.getElementById('task-view'),
  taskTitle: document.getElementById('task-title'),
  taskLevel: document.getElementById('task-level'),
  taskState: document.getElementById('task-state'),
  taskTrace: document.getElementById('task-trace'),
  taskRev: document.getElementById('task-rev'),
  copyTrace: document.getElementById('copy-trace'),
  taskActions: document.getElementById('task-actions'),
  timeline: document.getElementById('timeline-view'),
  deliveryView: document.getElementById('delivery-view'),
  deliveryStats: document.getElementById('delivery-stats'),
  deliveryReport: document.getElementById('delivery-report'),
  deliveryReportId: document.getElementById('delivery-report-id'),
  deliveryReportBody: document.getElementById('delivery-report-body'),
  deliveryMeta: document.getElementById('delivery-meta'),
  deliveryMarkdown: document.getElementById('delivery-markdown'),
  deliveryMdState: document.getElementById('delivery-md-state'),
  detailPlaceholder: document.getElementById('detail-placeholder'),
  detailView: document.getElementById('detail-view'),
  detailNode: document.getElementById('detail-node'),
  detailName: document.getElementById('detail-name'),
  detailStatus: document.getElementById('detail-status'),
  detailMetrics: document.getElementById('detail-metrics'),
  detailBody: document.getElementById('detail-body'),
  detailActions: document.getElementById('detail-actions'),
  reasonDialog: document.getElementById('reason-dialog'),
  reasonNode: document.getElementById('reason-node'),
  reasonText: document.getElementById('reason-text'),
  toast: document.getElementById('toast'),
};

/* ---------- 基础工具 ---------- */

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(container) {
  while (container.firstChild) container.removeChild(container.firstChild);
}

function mono(text, className) {
  return el('span', className ? `mono ${className}` : 'mono', text);
}

function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', { hour12: false });
}

function formatClock(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleTimeString('zh-CN', { hour12: false });
}

function formatDuration(ms) {
  if (ms === null || ms === undefined) return '—';
  if (ms < 1000) return `${ms}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

function formatTokens(tokens) {
  if (!tokens || typeof tokens !== 'object') return '—';
  if (typeof tokens.total === 'number') return String(tokens.total);
  if (typeof tokens.context === 'number') return String(tokens.context);
  const sum = (tokens.in || 0) + (tokens.out || 0);
  return sum ? String(sum) : '—';
}

function stateBadge(status, text) {
  const span = el('span', 'state', text || STATUS_TEXT[status] || status);
  span.dataset.status = status;
  return span;
}

function toast(message, isError) {
  dom.toast.textContent = message;
  dom.toast.classList.toggle('is-error', Boolean(isError));
  dom.toast.classList.add('is-visible');
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    dom.toast.classList.remove('is-visible');
  }, isError ? 5200 : 3200);
}

async function api(path, options = {}) {
  const init = { ...options, headers: { ...(options.headers || {}) } };
  if (init.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
  }
  let response;
  try {
    response = await fetch(API + path, init);
  } catch (error) {
    setConnection(false);
    throw new Error('无法连接 API：请确认服务已启动（python -m uvicorn api.main:app）');
  }
  const text = await response.text();
  let body = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }
  if (!response.ok) {
    const envelope = body && body.error ? body.error : null;
    const error = new Error(
      envelope ? envelope.message : `请求失败（HTTP ${response.status}）`,
    );
    error.code = envelope ? envelope.code : `HTTP_${response.status}`;
    error.details = envelope ? envelope.details : null;
    throw error;
  }
  setConnection(true);
  return body;
}

function setConnection(ok) {
  dom.conn.classList.toggle('is-ok', ok);
  dom.conn.classList.toggle('is-down', !ok);
  dom.conn.textContent = ok ? '已连接' : '连接失败';
}

function setButton(button, enabled, reason) {
  button.disabled = !enabled;
  if (!enabled && reason) {
    button.title = reason;
  } else {
    button.removeAttribute('title');
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制到剪贴板');
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    document.body.removeChild(area);
    toast('已复制到剪贴板');
  }
}

/* ---------- 项目与任务列表 ---------- */

async function loadProjects() {
  try {
    const data = await api('/v1/projects');
    const items = data.items || [];
    const demo = items.find((item) => item.key === 'demo') || items[0];
    state.projectId = demo ? demo.id : null;
    dom.projectLabel.textContent = demo
      ? `${demo.name} · ${demo.engine}`
      : '没有项目：先执行 python scripts/seed.py';
  } catch (error) {
    state.projectId = null;
    dom.projectLabel.textContent = error.message;
  }
}

async function loadTasks() {
  const params = new URLSearchParams();
  if (state.filter) params.set('state', state.filter);
  if (state.search) params.set('q', state.search);
  params.set('limit', '50');
  try {
    const data = await api(`/v1/tasks?${params.toString()}`);
    state.tasks = data.items || [];
    renderTaskList();
  } catch (error) {
    if (!state.taskId) toast(error.message, true);
  }
}

function renderTaskList() {
  clear(dom.taskList);
  dom.taskListEmpty.classList.toggle('hidden', state.tasks.length > 0);
  for (const task of state.tasks) {
    const li = el('li');
    const button = el('button', 'task-item');
    button.type = 'button';
    button.dataset.taskId = task.id;
    if (task.id === state.taskId) button.classList.add('is-active');
    button.addEventListener('click', () => selectTask(task.id));

    const top = el('div', 'task-item-title', task.title);
    const badges = el('div', 'task-item-badges');
    badges.append(
      el('span', 'badge level', task.level),
      stateBadge(task.state, TASK_STATE_TEXT[task.state] || task.state),
    );
    const meta = el('div', 'task-item-meta');
    meta.append(
      el('span', 'mono', task.task_no),
      el('span', null, formatClock(task.created_at)),
    );
    button.append(top, badges, meta);
    li.append(button);
    dom.taskList.append(li);
  }
}

async function createTask(event) {
  event.preventDefault();
  const requirement = dom.requirement.value.trim();
  if (!requirement) {
    toast('请先填写需求', true);
    dom.requirement.focus();
    return;
  }
  if (!state.projectId) {
    toast('还没有 demo 项目：先执行 python scripts/seed.py', true);
    return;
  }
  const rawTitle = dom.title.value.trim();
  const title = rawTitle || requirement.split('\n')[0].slice(0, 80);
  const submit = dom.newTaskForm.querySelector('button[type="submit"]');
  submit.disabled = true;
  try {
    const task = await api('/v1/tasks', {
      method: 'POST',
      body: JSON.stringify({
        project_id: state.projectId,
        title,
        requirement,
      }),
    });
    dom.requirement.value = '';
    dom.title.value = '';
    await loadTasks();
    toast('任务已创建，点「运行代码链路」开始');
    await selectTask(task.id);
  } catch (error) {
    toast(error.message, true);
  } finally {
    submit.disabled = false;
  }
}

/* ---------- 选中任务与轮询 ---------- */

function syncUrl() {
  const params = new URLSearchParams(location.search);
  if (state.taskId) params.set('task', state.taskId);
  else params.delete('task');
  if (state.detailNode) {
    params.set('node', state.detailNode);
    params.set('tab', state.detailTab);
  } else {
    params.delete('node');
    params.delete('tab');
  }
  params.set('view', state.centerTab);
  history.replaceState(null, '', `${location.pathname}?${params.toString()}`);
}

async function selectTask(taskId) {
  if (state.busy) return;
  state.taskId = taskId;
  state.task = null;
  state.cards = [];
  state.detail = null;
  state.detailNode = null;
  state.delivery = null;
  state.centerTab = 'timeline';
  state.detailTab = 'overview';
  renderTaskList();
  dom.taskPlaceholder.hidden = true;
  dom.taskView.hidden = false;
  dom.detailPlaceholder.hidden = false;
  dom.detailView.hidden = true;
  renderTabs();
  syncUrl();
  await refreshTask({ quiet: false });
  startPolling();
}

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(() => {
    if (!state.busy) refreshTask({ quiet: true });
  }, POLL_MS);
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function refreshTask({ quiet = false } = {}) {
  if (!state.taskId) return;
  const taskId = state.taskId;
  try {
    const [task, nodes] = await Promise.all([
      api(`/v1/tasks/${taskId}`),
      api(`/v1/tasks/${taskId}/nodes`),
    ]);
    if (state.taskId !== taskId) return;
    state.task = task;
    state.cards = nodes.items || [];
    renderTaskHead();
    renderTimeline();
    renderTaskActions();
    if (state.centerTab === 'delivery') await loadDelivery({ quiet: true });
    if (state.detailNode) await loadDetail(state.detailNode, { quiet: true });
  } catch (error) {
    if (!quiet) toast(error.message, true);
  }
}

/* ---------- 任务头 ---------- */

function renderTaskHead() {
  const task = state.task;
  if (!task) return;
  dom.taskTitle.textContent = task.title;
  dom.taskLevel.textContent = LEVEL_TEXT[task.level] || task.level;
  dom.taskState.textContent = TASK_STATE_TEXT[task.state] || task.state;
  dom.taskState.dataset.status = task.state;
  dom.taskTrace.textContent = task.trace_id;
  dom.taskTrace.title = `任务 ${task.id}`;
  const eventCount = task.event_count || 0;
  dom.taskRev.textContent = `rev ${task.rev} · ${eventCount} 条事件`;
}

function cardIndex() {
  const map = {};
  for (const card of state.cards) map[card.node] = card;
  return map;
}

function renderTaskActions() {
  const cards = cardIndex();
  const done = (node) =>
    ['succeeded', 'warning', 'blocked'].includes(cards[node] && cards[node].status);
  const hasPatch = done('N6');
  const gate = cards.G2 ? cards.G2.status : null;
  const gateOk = gate === 'succeeded' || gate === 'warning';

  const buttons = dom.taskActions.querySelectorAll('button[data-action]');
  for (const button of buttons) {
    const action = button.dataset.action;
    if (action === 'run') {
      setButton(button, !state.busy, '');
    } else if (action === 'review') {
      setButton(
        button,
        !state.busy && hasPatch,
        hasPatch ? '' : 'N6 还没有交付 patch.diff，先运行代码链路',
      );
    } else if (action === 'commit') {
      setButton(
        button,
        !state.busy && hasPatch && gateOk,
        !hasPatch
          ? '先运行代码链路产出补丁'
          : !gateOk
            ? '门禁尚未通过：先跑评审与门禁'
            : '',
      );
    } else {
      setButton(button, !state.busy, '');
    }
  }
}

/* ---------- 节点时间线 ---------- */

function renderTimeline() {
  clear(dom.timeline);
  if (!state.cards.length) {
    dom.timeline.append(el('p', 'empty', '还没有节点数据'));
    return;
  }
  const groups = new Map();
  for (const card of state.cards) {
    if (!groups.has(card.phase)) groups.set(card.phase, []);
    groups.get(card.phase).push(card);
  }
  for (const [phase, cards] of groups) {
    const section = el('section', 'chain');
    const head = el('div', 'chain-head');
    head.append(el('h3', null, phase), mono(PHASE_LABEL[phase] || ''));
    const row = el('div', 'node-row');
    for (const card of cards) row.append(renderNodeCard(card));
    section.append(head, row);
    dom.timeline.append(section);
  }
}

function renderNodeCard(card) {
  const button = el('button', 'node-card');
  button.type = 'button';
  button.dataset.status = card.status;
  button.dataset.node = card.node;
  if (state.detailNode === card.node) button.classList.add('is-active');
  button.addEventListener('click', () => selectNode(card.node));

  const top = el('div', 'node-top');
  top.append(
    mono(card.node, 'node-id'),
    stateBadge(card.status, STATUS_TEXT[card.status] || card.status),
  );

  const facts = el('div', 'node-facts');
  facts.append(el('span', null, `耗时 ${formatDuration(card.duration_ms)}`));
  facts.append(el('span', null, `token ${formatTokens(card.tokens)}`));
  facts.append(el('span', null, `证据 ${card.evidence_count}`));
  if (card.attempts > 1) {
    facts.append(el('span', 'retry', `第 ${card.attempts} 次执行`));
  }

  button.append(
    top,
    el('span', 'node-name', `${card.node} ${card.title}`),
    el('span', 'node-summary', card.summary || '尚未执行'),
    facts,
  );
  return button;
}

/* ---------- 交付页 ---------- */

async function loadDelivery({ quiet = false } = {}) {
  if (!state.taskId) return;
  try {
    state.delivery = await api(`/v1/tasks/${state.taskId}/delivery`);
    renderDelivery();
  } catch (error) {
    if (!quiet) toast(error.message, true);
  }
}

function renderDelivery() {
  const delivery = state.delivery;
  clear(dom.deliveryStats);
  clear(dom.deliveryMeta);
  if (!delivery) {
    dom.deliveryStats.append(el('p', 'empty', '加载中…'));
    return;
  }
  const efficiency = delivery.efficiency || {};
  const stats = [
    ['总耗时', formatDuration(efficiency.wall_ms), `节点执行合计 ${formatDuration(efficiency.node_ms)}`],
    ['模型 token', String(efficiency.tokens_total || 0), `上下文 ${efficiency.context_tokens || 0} tok`],
    [
      '评审问题',
      String(efficiency.review_issues || 0),
      efficiency.gate_verdict ? `门禁 ${efficiency.gate_verdict}` : '尚未评审',
    ],
  ];
  for (const [label, value, note] of stats) {
    const box = el('div', 'stat');
    box.append(
      el('div', 'stat-label', label),
      el('div', 'stat-value', value),
      el('div', 'stat-note', note),
    );
    dom.deliveryStats.append(box);
  }

  renderDeliveryReport(delivery.report);

  const meta = [
    ['状态', TASK_STATE_TEXT[delivery.state] || delivery.state],
    ['分支', delivery.branch || '—'],
    ['提交', delivery.commit ? delivery.commit.commit_sha : '—'],
    ['TraceID', delivery.trace_id],
    ['节点完成', `${efficiency.nodes_completed || 0} / 12`],
    ['重试节点', String(efficiency.retried_nodes || 0)],
  ];
  for (const [key, value] of meta) {
    const item = el('div', 'meta-item');
    item.append(el('div', 'k', key), el('div', 'v mono', value));
    dom.deliveryMeta.append(item);
  }

  if (delivery.markdown) {
    dom.deliveryMarkdown.textContent = delivery.markdown;
    dom.deliveryMdState.textContent = delivery.pr ? `PR ${delivery.pr.pr_id}` : '已生成';
  } else {
    dom.deliveryMarkdown.textContent =
      '尚未生成交付报告：先跑评审与门禁，再提交与 PR。';
    dom.deliveryMdState.textContent = '';
  }
}

function renderDeliveryReport(report) {
  clear(dom.deliveryReportBody);
  if (!report) {
    dom.deliveryReport.hidden = true;
    dom.deliveryReportId.textContent = '';
    return;
  }
  dom.deliveryReport.hidden = false;
  dom.deliveryReportId.textContent = `${report.report_id} · ${report.commit_sha.slice(0, 7)}`;

  dom.deliveryReportBody.append(el('p', null, report.summary || ''));

  const quality = report.quality || {};
  const review = quality.review || {};
  const gate = quality.gate || {};
  const hooks = quality.hooks || {};
  const facts = el('dl', 'facts');
  const rows = [
    ['评审', `${review.verdict || '—'}（severe ${review.severe || 0} / warning ${review.warning || 0}）`],
    ['门禁', `${gate.verdict || '—'}（阻断 ${gate.blocking || 0} 项）`],
    ['钩子', `pass ${hooks.passed || 0} / skipped ${hooks.skipped || 0} / failed ${hooks.failed || 0}`],
    ['改动', `${(report.changes || {}).count || 0} 个文件（+${(report.changes || {}).additions || 0}/-${(report.changes || {}).deletions || 0}）`],
    ['模块', ((report.changes || {}).modules || []).join('、') || '—'],
    ['回滚', (report.rollback || {}).command || '—'],
    ['TraceID', report.trace_id],
  ];
  for (const [key, value] of rows) {
    facts.append(el('dt', null, key), el('dd', null, value));
  }
  dom.deliveryReportBody.append(facts);
}

/* ---------- 节点详情 ---------- */

async function selectNode(nodeId) {
  state.detailNode = nodeId;
  state.detailTab = 'overview';
  syncUrl();
  renderTimeline();
  await loadDetail(nodeId, { quiet: false });
}

async function loadDetail(nodeId, { quiet = false } = {}) {
  if (!state.taskId) return;
  try {
    const detail = await api(`/v1/tasks/${state.taskId}/nodes/${nodeId}`);
    if (state.detailNode !== nodeId) return;
    state.detail = detail;
    renderDetail();
  } catch (error) {
    if (!quiet) toast(error.message, true);
  }
}

function renderDetail() {
  const detail = state.detail;
  if (!detail) {
    dom.detailPlaceholder.hidden = false;
    dom.detailView.hidden = true;
    return;
  }
  dom.detailPlaceholder.hidden = true;
  dom.detailView.hidden = false;

  dom.detailNode.textContent = detail.node;
  dom.detailName.textContent = detail.title;
  dom.detailStatus.textContent = STATUS_TEXT[detail.status] || detail.status;
  dom.detailStatus.dataset.status = detail.status;

  clear(dom.detailMetrics);
  const metrics = [
    ['耗时', formatDuration(detail.duration_ms)],
    ['token', formatTokens(detail.tokens)],
    ['证据', String(detail.evidence_count)],
    ['执行次数', String(detail.attempts)],
  ];
  for (const [key, value] of metrics) {
    const box = el('span', 'metric');
    box.append(el('span', null, `${key} `), el('b', null, value));
    dom.detailMetrics.append(box);
  }

  renderDetailTabs();
  renderDetailBody();
  renderDetailActions();
}

function renderDetailTabs() {
  for (const tab of dom.detailView.querySelectorAll('[data-dtab]')) {
    tab.classList.toggle('is-active', tab.dataset.dtab === state.detailTab);
  }
}

function renderDetailBody() {
  const detail = state.detail;
  clear(dom.detailBody);
  if (!detail) return;
  if (state.detailTab === 'overview') renderOverview(detail);
  else if (state.detailTab === 'input') renderInput(detail);
  else if (state.detailTab === 'output') renderOutput(detail);
  else renderLogs(detail);
}

function section(title, extra) {
  const wrapper = el('section', 'section');
  const head = el('div', 'section-head');
  head.append(el('span', null, title));
  if (extra) head.append(extra);
  wrapper.append(head);
  return wrapper;
}

function preBlock(text, className) {
  const pre = el('pre', className ? `pre ${className}` : 'pre');
  pre.textContent = text === null || text === undefined ? '' : String(text);
  return pre;
}

function renderOverview(detail) {
  const overview = detail.overview || {};
  const summary = section('结论摘要');
  const body = el('div', 'section-body');
  body.append(el('p', null, overview.summary || detail.summary || '尚未执行'));
  if (detail.attempts > 1) {
    body.append(el('p', 'muted', `已执行 ${detail.attempts} 次（重试会从历史 attempt 继续编号）`));
  }
  body.append(
    el(
      'p',
      'muted',
      `开始 ${formatTime(overview.started_at) || '—'} · 完成 ${formatTime(overview.completed_at) || '—'}`,
    ),
  );
  if (overview.error) {
    const box = el('div', 'error-box');
    box.append(
      el('strong', null, `${overview.error.error_class || '错误'}：`),
      el('span', null, overview.error.message || '节点失败'),
    );
    body.append(box);
  }
  summary.append(body);
  dom.detailBody.append(summary);

  const facts = section('决策依据（facts）');
  const factBody = el('div', 'section-body');
  factBody.append(renderFacts(overview.facts));
  facts.append(factBody);
  dom.detailBody.append(facts);

  if (overview.artifacts && overview.artifacts.length) {
    const artifacts = section('产物引用');
    const artBody = el('div', 'section-body');
    for (const ref of overview.artifacts) {
      const row = el('div', 'frag');
      const head = el('div', 'frag-head');
      head.append(mono(ref.ref || ''), el('span', null, ref.kind || ''));
      row.append(head);
      artBody.append(row);
    }
    artifacts.append(artBody);
    dom.detailBody.append(artifacts);
  }
}

function renderFacts(facts) {
  const entries = Object.entries(facts || {});
  if (!entries.length) return el('p', 'muted', '没有决策记录');
  const dl = el('dl', 'facts');
  for (const [key, value] of entries) {
    dl.append(el('dt', null, key));
    const dd = el('dd');
    if (value !== null && typeof value === 'object') {
      dd.append(preBlock(JSON.stringify(value, null, 2)));
    } else {
      dd.textContent = value === null || value === undefined ? '—' : String(value);
    }
    dl.append(dd);
  }
  return dl;
}

function renderInput(detail) {
  const input = detail.input || {};
  const fragments = input.fragments || [];
  const dropped = input.dropped || [];

  if (input.budget_tokens) {
    const budget = el('div', 'budget');
    budget.append(
      el('span', null, `预算 ${input.budget_tokens} tok`),
      el('span', null, `已用 ${input.used_tokens || 0} tok`),
      el('span', null, `片段 ${fragments.length} 段`),
      el('span', null, `裁剪 ${dropped.length} 段`),
    );
    dom.detailBody.append(budget);
  }

  const priorities = ['P0', 'P1', 'P2', 'P3'];
  for (const priority of priorities) {
    const items = fragments.filter((fragment) => fragment.priority === priority);
    if (!items.length) continue;
    const block = section(`${priority} 上下文`, el('span', 'muted', `${items.length} 段`));
    const body = el('div', 'section-body');
    for (const fragment of items) body.append(renderFragment(fragment));
    block.append(body);
    dom.detailBody.append(block);
  }

  if (dropped.length) {
    const block = section('裁剪记录', el('span', 'muted', `${dropped.length} 段`));
    const body = el('div', 'section-body');
    for (const item of dropped) {
      const row = el('div', 'frag');
      const head = el('div', 'frag-head');
      head.append(
        mono(item.frag_id || '', 'frag-id'),
        el('span', 'tag', item.reason || 'budget'),
      );
      row.append(
        head,
        el('div', 'frag-source', item.symbol || item.source || '未命名片段'),
        el(
          'div',
          'frag-meta',
          `${item.priority || '—'} · token ${item.tokens_est || 0} · 分数 ${item.score === undefined ? '—' : item.score}`,
        ),
      );
      body.append(row);
    }
    block.append(body);
    dom.detailBody.append(block);
  }

  if (!fragments.length && !dropped.length && !(input.artifacts || []).length) {
    dom.detailBody.append(el('p', 'empty', '还没有输入：该节点尚未执行'));
  }

  for (const artifact of input.artifacts || []) {
    const block = section(`输入产物 ${artifact.name}`, el('span', 'muted', artifact.kind || ''));
    const body = el('div', 'section-body');
    body.append(preBlock(artifact.content || '（空）'));
    if (artifact.truncated) body.append(el('p', 'muted', '内容过大，仅显示前 200000 字符'));
    block.append(body);
    dom.detailBody.append(block);
  }
}

function renderFragment(fragment) {
  const row = el('div', `frag ${(fragment.priority || 'p3').toLowerCase()}`);
  const head = el('div', 'frag-head');
  head.append(
    mono(fragment.frag_id || '', 'frag-id'),
    el('span', 'tag', fragment.priority || ''),
  );
  const sources = (fragment.sources || []).join(' + ') || 'task';
  const meta = el('div', 'frag-meta');
  meta.append(
    el('span', null, `来源 ${fragment.source || '—'}`),
    el('span', null, `通道 ${sources}`),
    el('span', null, `token ${fragment.tokens_est || 0}`),
    el('span', null, `分数 ${fragment.score === undefined ? '—' : fragment.score}`),
  );
  if (fragment.trimmed) meta.append(el('span', 'tag', '引用化'));
  row.append(
    head,
    el('div', 'frag-source', fragment.symbol || fragment.kind || ''),
    el('div', 'frag-content', fragment.content || ''),
    meta,
  );
  return row;
}

function renderOutput(detail) {
  const output = detail.output || {};
  const artifacts = output.artifacts || [];
  if (output.diff) {
    const block = section('补丁 patch.diff', el('span', 'muted', '统一 diff'));
    const body = el('div', 'section-body');
    body.append(preBlock(output.diff, 'diff-add'));
    block.append(body);
    dom.detailBody.append(block);
  }
  for (const artifact of artifacts) {
    if (artifact.name === 'patch.diff' && output.diff) continue;
    const block = section(`产物 ${artifact.name}`, el('span', 'muted', artifact.kind || ''));
    const body = el('div', 'section-body');
    body.append(preBlock(artifact.content || '（空）'));
    if (artifact.truncated) body.append(el('p', 'muted', '内容过大，仅显示前 200000 字符'));
    block.append(body);
    dom.detailBody.append(block);
  }
  if (!output.diff && !artifacts.length) {
    dom.detailBody.append(el('p', 'empty', '还没有输出：该节点尚未成功执行'));
  }
}

function renderLogs(detail) {
  const logs = detail.logs || [];
  if (!logs.length) {
    dom.detailBody.append(el('p', 'empty', '还没有该节点的事件'));
    return;
  }
  const block = section('节点事件', el('span', 'muted', `${logs.length} 条`));
  const body = el('div', 'section-body');
  for (const log of logs) {
    const item = el('div', 'log-item');
    const head = el('div', 'log-head');
    head.append(
      mono(log.rev, 'rev'),
      el('span', 'type', log.type),
      el('span', null, `attempt ${log.attempt || 1}`),
      el('span', 'muted', formatTime(log.created_at)),
    );
    item.append(head);
    const payload = log.payload || {};
    const summary = payload.summary || payload.message;
    if (summary) item.append(el('p', null, summary));
    const details = el('details');
    details.append(el('summary', null, 'payload'));
    details.append(preBlock(JSON.stringify(payload, null, 2), 'log-payload'));
    item.append(details);
    body.append(item);
  }
  block.append(body);
  dom.detailBody.append(block);
}

function renderDetailActions() {
  const detail = state.detail;
  clear(dom.detailActions);
  if (!detail) return;
  for (const action of detail.actions || []) {
    const button = el('button', 'btn', action.label);
    button.type = 'button';
    setButton(button, action.enabled && !state.busy, action.reason || '');
    button.addEventListener('click', () => runNodeAction(action));
    dom.detailActions.append(button);
  }
}

async function runNodeAction(action) {
  if (!action.enabled || state.busy || !state.taskId) return;
  if (action.id === 'retry') return retryNode();
  if (action.id === 'skip') return openSkipDialog();
  if (action.id === 'apply_patch') return applyPatch();
  if (action.id === 'copy_trace_id') {
    return copyText(state.task ? state.task.trace_id : '');
  }
  return undefined;
}

/* ---------- 链路操作 ---------- */

async function withBusy(label, fn) {
  if (state.busy) return;
  state.busy = true;
  renderTaskActions();
  renderDetailActions();
  toast(label);
  try {
    await fn();
  } catch (error) {
    toast(error.message, true);
  } finally {
    state.busy = false;
    renderTaskActions();
    renderDetailActions();
    await refreshTask({ quiet: true });
  }
}

async function runChain() {
  if (!state.taskId) return;
  await withBusy('正在执行代码链路…', async () => {
    const result = await api(`/v1/tasks/${state.taskId}/run`, { method: 'POST' });
    const finished = (result.nodes || []).length;
    if (result.skipped) {
      toast('代码链路已完成，无需重复执行');
    } else if (result.stopped_at) {
      toast(`链路停在 ${result.stopped_at}（已被跳过），下游未执行`, true);
    } else {
      toast(`代码链路完成：执行 ${finished} 个节点，状态 ${result.state}`);
    }
  });
}

async function runReview() {
  if (!state.taskId) return;
  await withBusy('正在评审与门禁检查…', async () => {
    const result = await api(`/v1/tasks/${state.taskId}/review`, { method: 'POST' });
    const report = result.report || {};
    const gate = result.gate || {};
    const stats = report.stats || {};
    const message = `评审 ${report.verdict || '—'}：severe ${stats.severe || 0} / warning ${stats.warning || 0}；门禁 ${gate.verdict || '—'}`;
    toast(message, gate.verdict === 'block');
  });
}

async function runCommit() {
  if (!state.taskId) return;
  await withBusy('正在提交并生成 PR…', async () => {
    const result = await api(`/v1/tasks/${state.taskId}/commit`, { method: 'POST' });
    const commit = result.commit || {};
    toast(
      `已交付：${(commit.commit_sha || '').slice(0, 7)}，状态 ${result.state}`,
    );
  });
}

async function retryNode() {
  const node = state.detailNode;
  if (!node) return;
  await withBusy(`正在重试 ${node}…`, async () => {
    const result = await api(`/v1/tasks/${state.taskId}/commands`, {
      method: 'POST',
      body: JSON.stringify({ command: 'RetryNode', payload: { node } }),
    });
    toast(result.summary || `已重试 ${node}`);
  });
}

function openSkipDialog() {
  const node = state.detailNode;
  if (!node) return;
  state.skipNode = node;
  dom.reasonNode.textContent = `节点 ${node} · ${state.detail ? state.detail.title : ''}`;
  dom.reasonText.value = '';
  dom.reasonDialog.showModal();
}

async function submitSkip() {
  const node = state.skipNode;
  const reason = dom.reasonText.value.trim();
  if (!node) return;
  if (!reason) {
    toast('跳过必须填写理由', true);
    dom.reasonText.focus();
    return;
  }
  await withBusy(`正在跳过 ${node}…`, async () => {
    const result = await api(`/v1/tasks/${state.taskId}/commands`, {
      method: 'POST',
      body: JSON.stringify({
        command: 'SkipNode',
        payload: { node, reason },
      }),
    });
    toast(result.summary || `已跳过 ${node}`);
  });
}

async function applyPatch() {
  await withBusy('正在应用补丁到 demo 仓库…', async () => {
    const result = await api(`/v1/tasks/${state.taskId}/patch/apply`, { method: 'POST' });
    if (result.already_applied) {
      toast('补丁此前已经应用过，工作区无需改动');
    } else {
      toast(`补丁已应用到 data/demo-repo：${(result.files || []).join('、')}`);
    }
  });
}

/* ---------- Tab 切换 ---------- */

function renderTabs() {
  for (const tab of document.querySelectorAll('[data-tab]')) {
    tab.classList.toggle('is-active', tab.dataset.tab === state.centerTab);
  }
  dom.timeline.hidden = state.centerTab !== 'timeline';
  dom.deliveryView.hidden = state.centerTab !== 'delivery';
  if (state.centerTab === 'delivery') loadDelivery({ quiet: false });
}

async function switchCenterTab(tab) {
  state.centerTab = tab;
  syncUrl();
  renderTabs();
}

function switchDetailTab(tab) {
  state.detailTab = tab;
  syncUrl();
  renderDetailTabs();
  renderDetailBody();
}

/* ---------- 事件绑定 ---------- */

function bindEvents() {
  dom.newTaskForm.addEventListener('submit', createTask);

  let searchTimer = null;
  dom.search.addEventListener('input', () => {
    state.search = dom.search.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadTasks, 250);
  });

  dom.filters.addEventListener('click', (event) => {
    const chip = event.target.closest('button[data-state]');
    if (!chip) return;
    state.filter = chip.dataset.state;
    for (const item of dom.filters.querySelectorAll('button[data-state]')) {
      item.classList.toggle('is-active', item === chip);
    }
    loadTasks();
  });

  dom.taskActions.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    const action = button.dataset.action;
    if (action === 'run') runChain();
    else if (action === 'review') runReview();
    else if (action === 'commit') runCommit();
    else if (action === 'refresh') refreshTask({ quiet: false });
  });

  dom.copyTrace.addEventListener('click', () => {
    if (state.task) copyText(state.task.trace_id);
  });

  for (const tab of document.querySelectorAll('[data-tab]')) {
    tab.addEventListener('click', () => switchCenterTab(tab.dataset.tab));
  }
  for (const tab of document.querySelectorAll('[data-dtab]')) {
    tab.addEventListener('click', () => switchDetailTab(tab.dataset.dtab));
  }

  dom.reasonDialog.addEventListener('submit', (event) => {
    const submitter = event.submitter;
    if (!submitter || submitter.value !== 'confirm') return;
    const reason = dom.reasonText.value.trim();
    if (!reason) {
      event.preventDefault();
      toast('跳过必须填写理由', true);
      dom.reasonText.focus();
      return;
    }
    submitSkip();
  });
}

/* ---------- 启动 ---------- */

async function boot() {
  bindEvents();
  await loadProjects();
  await loadTasks();
  state.listTimer = setInterval(loadTasks, LIST_POLL_MS);

  const params = new URLSearchParams(location.search);
  const taskId = params.get('task');
  const nodeId = params.get('node');
  if (taskId) {
    await selectTask(taskId);
    if (nodeId) {
      await selectNode(nodeId);
      const tab = params.get('tab');
      if (tab && ['overview', 'input', 'output', 'logs'].includes(tab)) {
        switchDetailTab(tab);
      }
    }
    if (params.get('view') === 'delivery') switchCenterTab('delivery');
  } else if (state.tasks.length) {
    await selectTask(state.tasks[0].id);
  }
}

boot();
