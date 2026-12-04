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
  metricsWindow: '7d',
  metrics: null,
  attribution: null,
  goldenSet: null,
  goldenRun: null,
  // 左栏工作区
  files: [],
  filesRoot: 'demo-repo',
  indexAvailable: true,
  activeFile: null,
  // 三栏宽度（px，localStorage 记住）
  leftW: 300,
  rightW: 340,
  // 中栏下钻
  drilled: false,
  // 右栏对话：ask 问答 / create 新建任务（纯本地规则应答，不接模型）
  chat: [],
  chatMode: 'ask',
};

const dom = {
  conn: document.getElementById('conn-state'),
  projectLabel: document.getElementById('project-label'),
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
  layout: document.getElementById('layout'),
  paneLeft: document.getElementById('pane-left'),
  paneCenter: document.getElementById('pane-center'),
  paneRight: document.getElementById('pane-right'),
  splitterLeft: document.getElementById('splitter-left'),
  splitterRight: document.getElementById('splitter-right'),
  centerStage: document.getElementById('center-stage'),
  stageNode: document.getElementById('stage-node'),
  nodeBack: document.getElementById('node-back'),
  nodeCrumb: document.getElementById('node-crumb'),
  workspaceRoot: document.getElementById('workspace-root'),
  taskCount: document.getElementById('task-count'),
  fileCount: document.getElementById('file-count'),
  fileIndexNote: document.getElementById('file-index-note'),
  fileTree: document.getElementById('file-tree'),
  filePreview: document.getElementById('file-preview'),
  filePreviewPath: document.getElementById('file-preview-path'),
  filePreviewNote: document.getElementById('file-preview-note'),
  chatLog: document.getElementById('chat-log'),
  chatQuick: document.getElementById('chat-quick'),
  chatForm: document.getElementById('chat-form'),
  chatText: document.getElementById('chat-text'),
  chatModes: document.querySelectorAll('[data-mode]'),
  reasonDialog: document.getElementById('reason-dialog'),
  reasonNode: document.getElementById('reason-node'),
  reasonText: document.getElementById('reason-text'),
  toast: document.getElementById('toast'),
  openMetrics: document.getElementById('open-metrics'),
  metricsView: document.getElementById('metrics-view'),
  metricsMeta: document.getElementById('metrics-meta'),
  metricsWindow: document.getElementById('metrics-window'),
  metricsRefresh: document.getElementById('metrics-refresh'),
  metricsRecord: document.getElementById('metrics-record'),
  metricsClose: document.getElementById('metrics-close'),
  metricsCards: document.getElementById('metrics-cards'),
  metricsAnomalies: document.getElementById('metrics-anomalies'),
  metricsAnomalyNote: document.getElementById('metrics-anomaly-note'),
  metricsAttribution: document.getElementById('metrics-attribution'),
  metricsAttributionId: document.getElementById('metrics-attribution-id'),
  metricsAttributionConclusion: document.getElementById('metrics-attribution-conclusion'),
  metricsLayers: document.getElementById('metrics-layers'),
  metricsRootCauses: document.getElementById('metrics-root-causes'),
  metricsGoldenMeta: document.getElementById('metrics-golden-meta'),
  goldenRun: document.getElementById('golden-run'),
  goldenResults: document.getElementById('golden-results'),
  metricsRecordsMeta: document.getElementById('metrics-records-meta'),
  metricsRecordsBody: document.getElementById('metrics-records-body'),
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
  dom.taskCount.textContent = String(state.tasks.length);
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

/** 从对话创建任务：需求原文即 requirement，标题取首行。 */
async function createTaskFromChat(requirement) {
  const text = requirement.trim();
  if (!text) {
    pushChat('bot', '把需求写完整一点，例如「修复技能冷却负值导致的空引用」。');
    return;
  }
  if (!state.projectId) {
    pushChat('bot', '还没有 demo 项目：先在终端跑 python scripts/seed.py');
    return;
  }
  const title = text.split('\n')[0].slice(0, 80);
  try {
    const task = await api('/v1/tasks', {
      method: 'POST',
      headers: { 'Idempotency-Key': `chat-${Date.now()}-${text.length}` },
      body: JSON.stringify({ project_id: state.projectId, title, requirement: text }),
    });
    pushChat('system', `已创建 ${task.task_no || task.id}`);
    pushChat(
      'bot',
      `任务已建好：${task.title}\n级别 ${task.level} · TraceID ${task.trace_id}\n` +
        '下一步点「运行代码链路」，跑 N1 → N2 → N6。',
    );
    await loadTasks();
    await selectTask(task.id);
    setChatMode('ask'); // 建完就切回问答，避免把下一个问题当成需求
  } catch (error) {
    pushChat('bot', `创建失败：${error.message}`);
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
  setDrilled(false);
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
    cards.forEach((card, index) => {
      if (index > 0) row.append(el('span', 'node-link'));
      const step = el('div', 'node-step');
      step.append(renderNodeCard(card));
      row.append(step);
    });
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
  if (state.detailNode !== nodeId) state.detailTab = 'overview';
  state.detailNode = nodeId;
  setDrilled(true);
  syncUrl();
  renderTimeline();
  renderCrumb();
  await loadDetail(nodeId, { quiet: false });
}

/** 退出下钻，回到节点画布（保留滚动位置，返回时不会跳）。 */
function closeNode() {
  state.detailNode = null;
  state.detail = null;
  state.detailTab = 'overview';
  syncUrl();
  setDrilled(false);
  renderTimeline();
}

/** 中栏两层切换：画布淡出左移，节点层从右侧滑入（300ms，尊重 reduced-motion）。 */
function setDrilled(on) {
  state.drilled = on;
  dom.centerStage.classList.toggle('is-drilled', on);
  dom.stageNode.setAttribute('aria-hidden', on ? 'false' : 'true');
  if (on) dom.stageNode.scrollTop = 0;
}

function renderCrumb() {
  clear(dom.nodeCrumb);
  const card = state.cards.find((item) => item.node === state.detailNode);
  const parts = [
    state.task ? state.task.title : '任务',
    card ? card.phase : '',
    card ? `${card.node} ${card.title}` : state.detailNode || '',
  ].filter(Boolean);
  parts.forEach((part, index) => {
    if (index > 0) dom.nodeCrumb.append(el('i', null, '/'));
    dom.nodeCrumb.append(el('span', null, part));
  });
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

/* ---------- 指标与归因（第十步） ---------- */

const METRIC_STATUS_TEXT = {
  ok: '正常',
  anomaly: '异常',
  no_baseline: '无基线',
  no_sample: '样本不足',
};

const METRIC_LABELS = {
  'task.success_rate': '任务成功率',
  'capability.codegen.first_pass_rate': '首轮通过率',
  'latency.avg_task_ms': '平均耗时',
  'efficiency.avg_rounds': '平均轮次',
};

function formatMetricValue(value, unit) {
  if (value === null || value === undefined) return '—';
  if (unit === 'ratio') return `${(value * 100).toFixed(1)}%`;
  if (unit === 'ms') {
    return value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${Math.round(value)}ms`;
  }
  return Number(value).toFixed(2);
}

function formatMetricChange(change) {
  if (change === null || change === undefined) return '—';
  const sign = change >= 0 ? '+' : '';
  return `${sign}${(change * 100).toFixed(1)}%`;
}

function metricsParams(extra = {}) {
  const params = new URLSearchParams();
  params.set('window', state.metricsWindow);
  if (state.projectId) params.set('project_id', state.projectId);
  for (const [key, value] of Object.entries(extra)) {
    if (value !== undefined && value !== null) params.set(key, value);
  }
  return params;
}

async function openMetrics() {
  const layout = document.querySelector('.layout');
  if (layout) layout.hidden = true;
  dom.metricsView.hidden = false;
  const params = new URLSearchParams(location.search);
  params.set('panel', 'metrics');
  history.replaceState(null, '', `${location.pathname}?${params.toString()}`);
  dom.metricsWindow.value = state.metricsWindow;
  await loadMetrics();
  const metric = new URLSearchParams(location.search).get('metric');
  if (metric) await showAttribution(metric);
}

function closeMetrics() {
  dom.metricsView.hidden = true;
  const layout = document.querySelector('.layout');
  if (layout) layout.hidden = false;
  const params = new URLSearchParams(location.search);
  params.delete('panel');
  params.delete('metric');
  history.replaceState(null, '', `${location.pathname}?${params.toString()}`);
}

async function loadMetrics({ quiet = false } = {}) {
  if (!dom.metricsView.hidden) {
    dom.metricsMeta.textContent = '加载中…';
  }
  try {
    const snapshot = await api(`/v1/metrics?${metricsParams().toString()}`);
    state.metrics = snapshot;
    renderMetrics();
    await loadRecords();
    await loadGoldenSet();
  } catch (error) {
    if (!quiet) toast(error.message, true);
    dom.metricsMeta.textContent = error.message;
  }
}

function renderMetrics() {
  const snapshot = state.metrics;
  clear(dom.metricsCards);
  clear(dom.metricsAnomalies);
  if (!snapshot) {
    dom.metricsAnomalies.append(el('p', 'anomaly-empty', '还没有指标数据'));
    return;
  }

  dom.metricsMeta.textContent =
    `窗口 ${snapshot.window_label} · ${formatTime(snapshot.window_start)} → ` +
    `${formatTime(snapshot.window_end)} · 基线 ${snapshot.baseline_source} · ` +
    `${snapshot.task_count} 条任务`;

  for (const item of snapshot.values || []) {
    const anomaly = item.status === 'anomaly';
    const card = anomaly ? el('button', 'stat is-anomaly is-clickable') : el('div', 'stat');
    if (anomaly) {
      card.type = 'button';
      card.addEventListener('click', () => showAttribution(item.metric_id));
    }
    const head = el('div', 'stat-head');
    const badge = el('span', 'stat-badge', METRIC_STATUS_TEXT[item.status] || item.status);
    badge.dataset.status = item.status;
    head.append(el('span', 'stat-label', item.label), badge);
    const note =
      item.value === null
        ? `${item.definition}（样本不足）`
        : `上周 ${formatMetricValue(item.baseline, item.unit)} · ` +
          `${formatMetricChange(item.change)} · 样本 ${item.sample_size}`;
    card.append(
      head,
      el('div', 'stat-value', formatMetricValue(item.value, item.unit)),
      el('div', 'stat-note', note),
    );
    dom.metricsCards.append(card);
  }

  const anomalies = snapshot.anomalies || [];
  dom.metricsAnomalyNote.textContent = anomalies.length
    ? `${anomalies.length} 个指标较上周劣化超过 10%`
    : '四个指标都在基线 ±10% 内';
  if (!anomalies.length) {
    dom.metricsAnomalies.append(
      el('p', 'anomaly-empty', '没有异常。造一个异常：python scripts/seed_metrics.py'),
    );
    return;
  }
  for (const item of anomalies) {
    const card = el('button', 'anomaly-card');
    card.type = 'button';
    card.addEventListener('click', () => showAttribution(item.metric_id));
    card.append(
      el('strong', null, `${item.label} ${formatMetricValue(item.value, item.unit)}`),
      el('span', null, `上周 ${formatMetricValue(item.baseline, item.unit)}（${formatMetricChange(item.change)}）· 样本 ${item.sample_size}`),
      el('span', null, '点击看四层归因'),
    );
    dom.metricsAnomalies.append(card);
  }
}

async function showAttribution(metricId) {
  try {
    const params = metricsParams({ metric_id: metricId });
    const report = await api(`/v1/metrics/attribution?${params.toString()}`);
    state.attribution = report;
    renderAttribution();
    const url = new URLSearchParams(location.search);
    url.set('metric', metricId);
    history.replaceState(null, '', `${location.pathname}?${url.toString()}`);
    dom.metricsAttribution.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    toast(error.message, true);
  }
}

function renderAttribution() {
  const report = state.attribution;
  dom.metricsAttribution.hidden = !report;
  if (!report) return;

  dom.metricsAttributionId.textContent = `${report.anomaly_id} · ${METRIC_STATUS_TEXT[report.status] || report.status}`;
  dom.metricsAttributionConclusion.textContent = report.conclusion;
  clear(dom.metricsLayers);
  for (const layer of report.layers || []) {
    const box = el('div', 'layer');
    box.dataset.layer = layer.layer;
    const head = el('div', 'layer-head');
    head.append(
      el('span', 'layer-no', layer.layer),
      el('strong', null, layer.name),
      el('span', 'layer-question', layer.question),
      el('span', 'layer-confidence', `置信度 ${Number(layer.confidence).toFixed(2)}`),
    );
    box.append(head, el('p', 'layer-conclusion', layer.conclusion));
    if (layer.evidence && layer.evidence.length) {
      const evidence = el('div', 'layer-evidence');
      for (const item of layer.evidence.slice(0, 4)) evidence.append(el('span', null, item));
      box.append(evidence);
    }
    dom.metricsLayers.append(box);
  }

  clear(dom.metricsRootCauses);
  for (const candidate of report.root_causes || []) {
    const box = el('div', 'root-cause');
    box.append(
      el('strong', null, `${candidate.code} ${candidate.title}（${Number(candidate.confidence).toFixed(2)}）`),
      el('p', null, candidate.rationale),
    );
    const action = el('p');
    action.append(
      el('span', null, '动作 '),
      el('code', null, `${candidate.action.type} → ${candidate.action.target}`),
      el('span', null, `：${candidate.action.description}`),
    );
    box.append(action, el('p', 'muted', `验证：${candidate.action.verify}`));
    dom.metricsRootCauses.append(box);
  }
}

async function loadRecords() {
  const params = new URLSearchParams();
  if (state.projectId) params.set('project_id', state.projectId);
  params.set('limit', '8');
  try {
    const data = await api(`/v1/metrics/records?${params.toString()}`);
    renderRecords(data.items || [], data.total || 0);
  } catch (error) {
    dom.metricsRecordsMeta.textContent = error.message;
  }
}

function renderRecords(items, total) {
  clear(dom.metricsRecordsBody);
  dom.metricsRecordsMeta.textContent = total ? `共 ${total} 行，显示最近 ${items.length} 条` : '还没有记录';
  if (!items.length) {
    dom.metricsRecordsBody.append(
      el('p', 'anomaly-empty', '点「记录本周指标」把当前窗口写入 metric_records'),
    );
    return;
  }
  const head = el('div', 'record-row records-head');
  for (const label of ['指标', '窗口', '值', '样本', '来源']) head.append(el('span', null, label));
  dom.metricsRecordsBody.append(head);
  for (const item of items) {
    const row = el('div', 'record-row');
    row.append(
      el('span', null, METRIC_LABELS[item.metric_id] || item.metric_id),
      el('span', 'mono', formatTime(item.window_end)),
      el('span', null, formatMetricValue(item.value, item.unit)),
      el('span', null, String(item.sample_size)),
      el('span', null, item.source),
    );
    dom.metricsRecordsBody.append(row);
  }
}

async function recordMetricWindow() {
  if (!state.projectId) {
    toast('还没有 demo 项目：先执行 python scripts/seed.py', true);
    return;
  }
  dom.metricsRecord.disabled = true;
  try {
    const result = await api('/v1/metrics/windows', {
      method: 'POST',
      body: JSON.stringify({ project_id: state.projectId, window: state.metricsWindow }),
    });
    toast(`已写入 metric_records：${result.recorded} 行`);
    await loadMetrics({ quiet: true });
  } catch (error) {
    toast(error.message, true);
  } finally {
    dom.metricsRecord.disabled = false;
  }
}

async function loadGoldenSet() {
  if (state.goldenSet) {
    renderGoldenMeta();
    return;
  }
  try {
    state.goldenSet = await api('/v1/golden');
    renderGoldenMeta();
  } catch (error) {
    dom.metricsGoldenMeta.textContent = error.message;
  }
}

function renderGoldenMeta() {
  const set = state.goldenSet;
  if (!set) return;
  if (state.goldenRun) {
    const run = state.goldenRun;
    dom.metricsGoldenMeta.textContent =
      `${run.version} · ${run.passed}/${run.total} 通过 · ${run.duration_ms}ms`;
  } else {
    dom.metricsGoldenMeta.textContent = `${set.version} · ${set.cases.length} 个用例`;
  }
}

async function runGolden() {
  dom.goldenRun.disabled = true;
  try {
    const run = await api('/v1/golden/run', { method: 'POST' });
    state.goldenRun = run;
    renderGoldenMeta();
    renderGolden();
    toast(
      `Golden Set ${run.passed}/${run.total} 通过`,
      !run.all_passed,
    );
  } catch (error) {
    toast(error.message, true);
  } finally {
    dom.goldenRun.disabled = false;
  }
}

function renderGolden() {
  const run = state.goldenRun;
  clear(dom.goldenResults);
  if (!run) return;
  for (const result of run.results || []) {
    const row = el('div', `golden-case ${result.passed ? 'is-pass' : 'is-fail'}`);
    const actual = result.actual
      ? `${result.actual.verdict} · severe ${result.actual.severe} / warning ${result.actual.warning} · gate ${result.actual.gate}`
      : result.error || '未运行';
    row.append(
      el('span', 'golden-id', result.case_id),
      el('span', null, result.title),
      el('span', 'golden-actual', `${result.passed ? '通过' : '失败'} · ${actual}`),
    );
    if (result.failures && result.failures.length) {
      row.append(el('span', 'golden-failure', result.failures.join('；')));
    }
    dom.goldenResults.append(row);
  }
}

/* ---------- 事件绑定 ---------- */

/* ---------- 左栏：工作区文件 ---------- */

async function loadFiles({ quiet = false } = {}) {
  if (!state.projectId) return;
  try {
    const data = await api(`/v1/projects/${state.projectId}/files`);
    state.files = data.items || [];
    state.filesRoot = data.root || 'demo-repo';
    state.indexAvailable = data.index_available !== false;
    dom.workspaceRoot.textContent = state.filesRoot;
    dom.fileCount.textContent = String(state.files.length);
    const indexed = state.files.filter((item) => item.indexed).length;
    dom.fileIndexNote.textContent = state.indexAvailable
      ? `索引 ${indexed}/${state.files.length} 个文件有符号，绿色点=已索引`
      : '索引不可用：文件树仍可浏览，符号徽标缺失';
    renderFileTree();
  } catch (error) {
    dom.fileIndexNote.textContent = `文件树加载失败：${error.message}`;
    if (!quiet) toast(error.message, true);
  }
}

function fileTreeModel(files) {
  const root = { dirs: new Map(), files: [] };
  for (const file of files) {
    const parts = file.path.split('/');
    let node = root;
    for (const dir of parts.slice(0, -1)) {
      if (!node.dirs.has(dir)) node.dirs.set(dir, { dirs: new Map(), files: [] });
      node = node.dirs.get(dir);
    }
    node.files.push({ ...file, name: parts[parts.length - 1] });
  }
  return root;
}

function countTreeFiles(node) {
  let total = node.files.length;
  for (const child of node.dirs.values()) total += countTreeFiles(child);
  return total;
}

function renderFileTree() {
  clear(dom.fileTree);
  if (!state.files.length) {
    dom.fileTree.append(el('p', 'empty', '工作区还没有文件'));
    return;
  }
  dom.fileTree.append(renderTreeLevel(fileTreeModel(state.files), 0));
}

function renderTreeLevel(node, depth) {
  const wrap = el('div', 'dir-body');
  const dirs = [...node.dirs.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  for (const [name, child] of dirs) {
    const details = el('details', 'dir');
    details.open = depth < 2;
    const summary = el('summary');
    summary.append(
      el('span', 'dir-mark'),
      el('span', null, name),
      el('span', 'file-sym', String(countTreeFiles(child))),
    );
    details.append(summary, renderTreeLevel(child, depth + 1));
    wrap.append(details);
  }
  const files = [...node.files].sort((a, b) => a.path.localeCompare(b.path));
  for (const file of files) wrap.append(renderFileNode(file));
  return wrap;
}

function renderFileNode(file) {
  const button = el('button', 'file-node');
  button.type = 'button';
  button.dataset.path = file.path;
  button.title = file.path;
  if (file.indexed) button.classList.add('is-indexed');
  if (state.activeFile === file.path) button.classList.add('is-active');
  button.append(el('span', 'file-dot'), el('span', 'file-name', file.name));
  if (file.symbols) button.append(el('span', 'file-sym', `${file.symbols} 符号`));
  button.addEventListener('click', () => openFile(file.path));
  return button;
}

async function openFile(path) {
  state.activeFile = path;
  renderFileTree();
  dom.filePreviewPath.textContent = path;
  dom.filePreviewNote.textContent = '加载中…';
  dom.filePreview.textContent = '';
  try {
    const data = await api(
      `/v1/projects/${state.projectId}/files/content?path=${encodeURIComponent(path)}`,
    );
    dom.filePreview.textContent = data.text || '（空文件）';
    const notes = [data.lang || 'text', `${data.size_bytes} B`];
    if (data.truncated) notes.push('已截断');
    const file = state.files.find((item) => item.path === path);
    if (file && file.indexed) notes.push(`已索引 ${file.symbols} 个符号`);
    dom.filePreviewNote.textContent = notes.join(' · ');
  } catch (error) {
    dom.filePreview.textContent = `无法预览：${error.message}`;
    dom.filePreviewNote.textContent = '';
  }
}

/* ---------- 右栏：对话（本地规则应答，不调用模型） ---------- */

const CHAT_GREETING =
  '我是这个 Demo 的本地助手：只读事件流与节点数据回答，不调用模型。' +
  '上面切到「新建任务」，输入一句需求就建任务；「问答」里可以问「这个任务卡在哪」' +
  '「下一步该干什么」「解释一下门禁结果」，或者直接说节点号，例如「N2 做了什么」。';

const CHAT_QUICK = [
  { label: '新建任务', mode: 'create' },
  { label: '卡在哪', text: '这个任务卡在哪？' },
  { label: '下一步', text: '下一步该干什么？' },
  { label: '门禁', text: '解释一下门禁结果' },
  { label: 'N2 做了什么', text: 'N2 做了什么？' },
  { label: '运行代码链路', action: 'run' },
  { label: '评审与门禁', action: 'review' },
];

function setChatMode(mode) {
  state.chatMode = mode === 'create' ? 'create' : 'ask';
  for (const button of dom.chatModes) {
    button.classList.toggle('is-active', button.dataset.mode === state.chatMode);
  }
  dom.chatText.placeholder =
    state.chatMode === 'create'
      ? '输入一句需求，回车即建任务。例：修复技能冷却负值导致的空引用'
      : '问：这个任务卡在哪 / N2 做了什么 / 下一步该干什么';
  dom.chatText.focus();
}

function initChat() {
  if (!state.chat.length) state.chat.push({ role: 'bot', text: CHAT_GREETING, at: Date.now() });
  renderChatLog();
  renderChatQuick();
  setChatMode('ask');

  for (const button of dom.chatModes) {
    button.addEventListener('click', () => setChatMode(button.dataset.mode));
  }

  dom.chatForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const text = dom.chatText.value.trim();
    if (!text) return;
    dom.chatText.value = '';
    sendChat(text);
  });

  dom.chatText.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      dom.chatForm.requestSubmit();
    }
  });
}

function renderChatQuick() {
  clear(dom.chatQuick);
  for (const item of CHAT_QUICK) {
    const chip = el('button', 'chip', item.label);
    chip.type = 'button';
    chip.addEventListener('click', () => {
      if (item.mode) setChatMode(item.mode);
      else if (item.action) runChatAction(item.action);
      else sendChat(item.text);
    });
    dom.chatQuick.append(chip);
  }
}

function renderChatLog() {
  clear(dom.chatLog);
  for (const message of state.chat) {
    const bubble = el('div', `msg is-${message.role}`);
    bubble.append(document.createTextNode(message.text));
    if (message.role !== 'system') bubble.append(el('span', 'msg-time', formatClock(new Date(message.at).toISOString())));
    dom.chatLog.append(bubble);
  }
  dom.chatLog.scrollTop = dom.chatLog.scrollHeight;
}

function pushChat(role, text) {
  state.chat.push({ role, text, at: Date.now() });
  if (state.chat.length > 80) state.chat.splice(0, state.chat.length - 80);
  renderChatLog();
}

async function sendChat(text) {
  pushChat('user', text);
  if (state.chatMode === 'create') {
    await createTaskFromChat(text);
    return;
  }
  const answer = answerChat(text);
  // 稍等一拍，避免气泡瞬间出现显得像回显
  await new Promise((resolve) => setTimeout(resolve, 180));
  pushChat('bot', answer);
}

async function runChatAction(action) {
  if (!state.taskId) {
    pushChat('system', '先在左栏选一条任务');
    return;
  }
  pushChat('system', `已触发：${action === 'run' ? '运行代码链路' : '评审与门禁'}`);
  if (action === 'run') await runChain();
  else if (action === 'review') await runReview();
}

function nodeCard(nodeId) {
  return state.cards.find((card) => card.node === String(nodeId).toUpperCase()) || null;
}

function describeCard(card) {
  const status = STATUS_TEXT[card.status] || card.status;
  const lines = [`${card.node} ${card.title}：${status}`];
  if (card.summary) lines.push(card.summary);
  lines.push(
    `耗时 ${formatDuration(card.duration_ms)} · token ${formatTokens(card.tokens)} · 证据 ${card.evidence_count} 个`,
  );
  if (card.attempts > 1) lines.push(`执行了 ${card.attempts} 次`);
  return lines.join('\n');
}

function answerChat(raw) {
  const text = raw.trim();
  if (!text) return '说点什么？';
  if (!state.task) return '先在左栏选一条任务，我才能回答节点层面的问题。';

  const task = state.task;
  const cards = state.cards;
  const lower = text.toLowerCase();

  const nodeHit = text.match(/\b([NRGD]\d)\b/i);
  if (nodeHit) {
    const card = nodeCard(nodeHit[1]);
    return card ? describeCard(card) : `这条任务里没有 ${nodeHit[1].toUpperCase()} 这个节点（Demo 只跑 12 个节点）。`;
  }

  if (/卡在|卡住|失败|阻塞|blocked|failed/i.test(text)) {
    const bad = cards.find((card) => ['failed', 'blocked'].includes(card.status));
    if (!bad) {
      const running = cards.find((card) => card.status === 'running');
      if (running) return `没有失败节点；当前正在跑 ${running.node} ${running.title}。`;
      const pending = cards.find((card) => card.status === 'pending');
      if (pending) return `没有失败节点；下一个待执行的是 ${pending.node} ${pending.title}。`;
      return '没有失败或阻塞的节点，12 个节点都跑完了。';
    }
    const lines = [`卡在 ${bad.node} ${bad.title}（${STATUS_TEXT[bad.status] || bad.status}）。`];
    if (bad.summary) lines.push(bad.summary);
    lines.push('点开这个节点卡，在「日志」页签能看到失败事件与错误详情。');
    return lines.join('\n');
  }

  if (/下一步|接下来|该干什么|怎么做/.test(text)) {
    const gate = nodeCard('G2');
    const hasPatch = nodeCard('N6') && ['succeeded', 'warning', 'blocked'].includes(nodeCard('N6').status);
    const gateOk = gate && ['succeeded', 'warning'].includes(gate.status);
    if (!hasPatch) return '下一步：点「运行代码链路」，跑 N1 上下文装配 → N2 定向生成 → N6 交付封装。';
    if (!gate) return '补丁已经有了。下一步：点「评审与门禁」，跑 R1/R2/R6 与 G2 五项检查。';
    if (!gateOk) return '门禁没通过，先按评审报告修问题再重跑「评审与门禁」；阻断项在节点详情里。';
    if (task.state === 'DELIVERED') return `这条任务已经 DELIVERED（提交 ${task.branch || ''}）。可以打开「交付报告」看 PR.md。`;
    return '门禁已通过。下一步：点「提交与 PR」，生成分支、提交与九段式 PR 描述。';
  }

  if (/门禁|gate|检查/.test(lower)) {
    const gate = nodeCard('G2');
    if (!gate) return '还没跑过门禁。先运行代码链路出补丁，再点「评审与门禁」。';
    return [
      `G2 增量质量门禁：${STATUS_TEXT[gate.status] || gate.status}`,
      gate.summary || '',
      '门禁看五项：增量静态检查、评审 hash 是否与当前补丁一致、.meta 完整性、资源合法性、依赖完整性。',
      '过不了通常先看「评审与门禁」里的阻断项。',
    ].filter(Boolean).join('\n');
  }

  if (/trace/i.test(lower)) {
    return `TraceID：${task.trace_id}\n可以用它反查提交：git log --grep=${task.trace_id}`;
  }

  if (/指标|metric|异常/.test(text)) {
    return '指标在右上角「指标与归因」里：四个数（成功率/首轮通过率/平均耗时/平均轮次）+ 异常下钻四层归因。';
  }

  if (/上下文|检索|召回|N1/i.test(text)) {
    const card = nodeCard('N1');
    return card ? describeCard(card) + '\n装配清单与裁剪记录在节点详情的「输入」页签。' : 'N1 还没跑，先运行代码链路。';
  }

  if (/提交|commit|pr/i.test(text)) {
    const g6 = nodeCard('G6');
    if (!g6) return '还没提交。门禁通过后点「提交与 PR」。';
    return `${describeCard(g6)}\nPR.md 全文在「交付报告」页签。`;
  }

  const summary = `${task.title}（${TASK_STATE_TEXT[task.state] || task.state}，rev ${task.rev}）`;
  const done = cards.filter((card) => ['succeeded', 'warning'].includes(card.status)).length;
  return `${summary}：${done}/${cards.length} 个节点完成。\n可以问我「卡在哪」「下一步」「门禁」，或者直接说节点号。`;
}

/* ---------- 三栏拖拽调节 ---------- */

const MIN_LEFT = 220;
const MIN_CENTER = 420;
const MIN_RIGHT = 260;
const DEFAULT_LEFT = 300;
const DEFAULT_RIGHT = 340;
const SPLITTER_TOTAL = 16;

function clamp(value, min, max) {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

function applyWidths() {
  dom.layout.style.setProperty('--left-w', `${Math.round(state.leftW)}px`);
  dom.layout.style.setProperty('--right-w', `${Math.round(state.rightW)}px`);
}

function persistWidths() {
  try {
    localStorage.setItem(
      'gdc.layout',
      JSON.stringify({ left: Math.round(state.leftW), right: Math.round(state.rightW) }),
    );
  } catch {
    /* 隐私模式下 localStorage 会抛错，忽略即可 */
  }
}

function restoreWidths() {
  try {
    const saved = JSON.parse(localStorage.getItem('gdc.layout') || '{}');
    if (Number.isFinite(saved.left)) state.leftW = saved.left;
    if (Number.isFinite(saved.right)) state.rightW = saved.right;
  } catch {
    /* 存档损坏就按默认宽度 */
  }
  const total = dom.layout.clientWidth || window.innerWidth;
  state.leftW = clamp(state.leftW, MIN_LEFT, total - MIN_CENTER - MIN_RIGHT - SPLITTER_TOTAL);
  state.rightW = clamp(state.rightW, MIN_RIGHT, total - state.leftW - MIN_CENTER - SPLITTER_TOTAL);
  applyWidths();
}

function resetWidth(side) {
  if (side === 'left') state.leftW = DEFAULT_LEFT;
  else state.rightW = DEFAULT_RIGHT;
  restoreWidths();
  persistWidths();
}

function bindSplitter(handle, side) {
  handle.addEventListener('pointerdown', (event) => {
    event.preventDefault();
    handle.classList.add('is-dragging');
    document.body.classList.add('is-resizing');
    try {
      handle.setPointerCapture(event.pointerId);
    } catch {
      /* 某些浏览器不支持捕获，拖拽仍可继续 */
    }

    const startX = event.clientX;
    const startLeft = state.leftW;
    const startRight = state.rightW;
    const width = dom.layout.clientWidth;

    const onMove = (moveEvent) => {
      const dx = moveEvent.clientX - startX;
      if (side === 'left') {
        state.leftW = clamp(
          startLeft + dx,
          MIN_LEFT,
          width - state.rightW - MIN_CENTER - SPLITTER_TOTAL,
        );
      } else {
        state.rightW = clamp(
          startRight - dx,
          MIN_RIGHT,
          width - state.leftW - MIN_CENTER - SPLITTER_TOTAL,
        );
      }
      applyWidths();
    };

    const onUp = () => {
      handle.classList.remove('is-dragging');
      document.body.classList.remove('is-resizing');
      handle.removeEventListener('pointermove', onMove);
      handle.removeEventListener('pointerup', onUp);
      handle.removeEventListener('pointercancel', onUp);
      persistWidths();
    };

    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
    handle.addEventListener('pointercancel', onUp);
  });

  handle.addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
    event.preventDefault();
    if (event.key === 'Home') {
      resetWidth(side);
      return;
    }
    const delta = event.key === 'ArrowLeft' ? -16 : 16;
    const width = dom.layout.clientWidth;
    if (side === 'left') {
      state.leftW = clamp(state.leftW + delta, MIN_LEFT, width - state.rightW - MIN_CENTER - SPLITTER_TOTAL);
    } else {
      state.rightW = clamp(state.rightW - delta, MIN_RIGHT, width - state.leftW - MIN_CENTER - SPLITTER_TOTAL);
    }
    applyWidths();
    persistWidths();
  });

  handle.addEventListener('dblclick', () => resetWidth(side));
}

function initSplitters() {
  restoreWidths();
  bindSplitter(dom.splitterLeft, 'left');
  bindSplitter(dom.splitterRight, 'right');
  window.addEventListener('resize', () => {
    const width = dom.layout.clientWidth;
    const maxLeft = width - state.rightW - MIN_CENTER - SPLITTER_TOTAL;
    const maxRight = width - state.leftW - MIN_CENTER - SPLITTER_TOTAL;
    state.leftW = clamp(state.leftW, MIN_LEFT, maxLeft);
    state.rightW = clamp(state.rightW, MIN_RIGHT, maxRight);
    applyWidths();
  });
}

function initWorkspaceBlocks() {
  for (const head of document.querySelectorAll('.ws-block-head')) {
    head.addEventListener('click', () => {
      const block = head.closest('.ws-block');
      const collapsed = block.classList.toggle('is-collapsed');
      head.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    });
  }
}

/* ---------- 事件绑定 ---------- */

function bindEvents() {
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

  dom.nodeBack.addEventListener('click', closeNode);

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

  dom.openMetrics.addEventListener('click', openMetrics);
  dom.metricsClose.addEventListener('click', closeMetrics);
  dom.metricsRefresh.addEventListener('click', () => loadMetrics());
  dom.metricsRecord.addEventListener('click', recordMetricWindow);
  dom.metricsWindow.addEventListener('change', () => {
    state.metricsWindow = dom.metricsWindow.value;
    state.attribution = null;
    dom.metricsAttribution.hidden = true;
    loadMetrics();
  });
  dom.goldenRun.addEventListener('click', runGolden);
}

/* ---------- 启动 ---------- */

async function boot() {
  bindEvents();
  initSplitters();
  initWorkspaceBlocks();
  initChat();
  await loadProjects();
  await loadTasks();
  await loadFiles({ quiet: true });
  state.listTimer = setInterval(loadTasks, LIST_POLL_MS);

  const params = new URLSearchParams(location.search);
  const taskId = params.get('task');
  const nodeId = params.get('node');
  if (params.get('panel') === 'metrics') {
    await openMetrics();
    return;
  }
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
