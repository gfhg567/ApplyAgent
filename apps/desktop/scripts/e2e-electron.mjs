/**
 * Electron end-to-end verification (Gate B + Gate C, Windows dev environment).
 *
 * Launches the real desktop app in local-mock mode (real Python backend + local Mock ATS),
 * drives the complete GUI flow required by Sprint 04: upload PDF resume -> confirm profile
 * fields -> edit profile (including 409 stale revision) -> create task -> watch Agent ->
 * answer human request with remembered scope -> review sanitized manifest -> approve ->
 * verify success -> query application record -> manage memories (FTS search / edit / delete /
 * conflict resolve) -> create second task and verify memory reuse without re-asking -> cancel ->
 * duplicate guard -> screenshots -> shutdown & child process cleanup.
 */

import { _electron as electron } from 'playwright';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appDir = path.resolve(__dirname, '..');
const repoRoot = path.resolve(appDir, '..', '..');
const pythonExe = path.join(repoRoot, '.venv', 'Scripts', 'python.exe');
const require = createRequire(import.meta.url);
const electronPath = require('electron');

const CANARY_ID = 'CANARY-ID-9988776655';
const CANARY_PHONE = '13900001234';

const artifactsDir = path.join(appDir, 'artifacts', 'screenshots');
fs.mkdirSync(artifactsDir, { recursive: true });
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'applyagent-e2e-'));
const runtimeInfoFile = path.join(tmpDir, 'runtime-info.json');
const appDataDir = path.join(tmpDir, 'app-data');
const pdfPath = path.join(tmpDir, 'gate-c-resume.pdf');

const report = {
  startedAt: new Date().toISOString(),
  steps: [],
  screenshots: [],
  security: {},
  cleanup: {},
  pass: false,
};

function logStep(name, detail = '') {
  report.steps.push({ name, detail });
  console.log(`[e2e] ${name}${detail ? ` — ${detail}` : ''}`);
}

function assert(condition, message) {
  if (!condition) throw new Error(`ASSERTION FAILED: ${message}`);
}

async function waitUntil(predicate, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Timed out waiting for ${label}`);
}

function isProcessAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err && err.code === 'EPERM';
  }
}

function isPortOpen(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ host: '127.0.0.1', port });
    const done = (open) => {
      socket.destroy();
      resolve(open);
    };
    socket.setTimeout(500);
    socket.once('connect', () => done(true));
    socket.once('timeout', () => done(false));
    socket.once('error', () => done(false));
  });
}

async function capture(window, name) {
  const filePath = path.join(artifactsDir, name);
  await window.screenshot({ path: filePath });
  report.screenshots.push(path.basename(filePath));
  console.log(`[e2e] screenshot saved: ${filePath}`);
}

async function assertNoCanary(window, label) {
  const text = await window.evaluate(() => document.body.innerText);
  assert(!text.includes(CANARY_ID), `canary ID leaked in DOM at ${label}`);
  assert(!text.includes(CANARY_PHONE), `canary phone leaked in DOM at ${label}`);
}

async function waitHeading(window, name, timeout = 15000) {
  await window.getByRole('heading', { name, level: 1 }).waitFor({ timeout });
}

async function navTo(window, key, heading) {
  await window.locator(`[data-nav="${key}"]`).click();
  await waitHeading(window, heading);
}

async function pickResumeInDialog(window, dialog) {
  await dialog.locator('#resume_version_id').click();
  const option = window
    .locator('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')
    .filter({ hasText: 'gate-c-resume.pdf' })
    .first();
  await option.waitFor({ timeout: 10000 });
  await option.click();
}

async function fillMultistepDemo(window, dialog, applyUrl) {
  await dialog.getByRole('button', { name: '多步草稿表单' }).click();
  await dialog.locator('#apply_url').fill(applyUrl);
  await pickResumeInDialog(window, dialog);
}

// Generate the synthetic Chinese resume PDF used by the eval suites (pure fictional data).
const gen = spawnSync(
  pythonExe,
  [
    '-c',
    'import sys; from pathlib import Path; from eval.suites.sprint02 import make_synthetic_chinese_resume_pdf; Path(sys.argv[1]).write_bytes(make_synthetic_chinese_resume_pdf())',
    pdfPath,
  ],
  { cwd: repoRoot, encoding: 'utf8' },
);
if (gen.status !== 0) {
  console.error('[e2e] failed to generate synthetic resume PDF:', gen.stderr || gen.error);
  process.exit(1);
}

const env = { ...process.env };
for (const key of ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']) {
  delete env[key];
}
env.APPLYAGENT_MOCK_ATS = '1';
env.APPLYAGENT_APP_DATA_DIR = appDataDir;
env.APPLYAGENT_RUNTIME_INFO_FILE = runtimeInfoFile;
env.APPLYAGENT_PYTHON = pythonExe;

let electronApp = null;
let exitCode = 0;

try {
  if (!fs.existsSync(electronPath)) {
    throw new Error(`Electron binary missing at ${electronPath}; run npm install first.`);
  }

  electronApp = await electron.launch({
    executablePath: electronPath,
    args: ['.'],
    cwd: appDir,
    env,
    timeout: 60000,
  });
  const mainProc = electronApp.process();
  mainProc?.stdout?.on('data', (chunk) => {
    // Main logs are intentionally not echoed here to keep output concise.
    void chunk;
  });

  const window = await electronApp.firstWindow({ timeout: 45000 });
  const consoleErrors = [];
  window.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });
  window.on('pageerror', (err) => consoleErrors.push(String(err)));

  await window.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="runtime-status"]');
      return Boolean(el && el.textContent && el.textContent.includes('Worker 运行中'));
    },
    null,
    { timeout: 45000 },
  );
  logStep('desktop boot', 'Electron window loaded, local backend healthy, worker running');

  const appEnv = await window.evaluate(() => window.applyAgent.getEnvironment());
  assert(appEnv.mode === 'local-mock' && appEnv.mockAtsBaseUrl, 'expected local-mock environment');
  const mockBase = appEnv.mockAtsBaseUrl;
  report.environment = { mode: appEnv.mode, appVersion: appEnv.appVersion };

  // --- Security assertions in renderer ---
  const security = await window.evaluate(async () => {
    const bridge = window.applyAgent;
    const bridgeKeys = bridge ? Object.keys(bridge).sort() : [];
    const forbiddenBridgeKeys = ['request', 'fetch', 'invoke', 'send', 'post', 'get', 'httpRequest'];
    let fetchBlocked = false;
    try {
      await fetch('http://127.0.0.1:9/');
    } catch {
      fetchBlocked = true;
    }
    return {
      href: window.location.href,
      hasBridge: typeof bridge === 'object' && bridge !== null,
      bridgeKeys,
      genericBridgeKeysPresent: forbiddenBridgeKeys.filter((k) => bridgeKeys.includes(k)),
      typeofRequire: typeof window.require,
      typeofProcess: typeof window.process,
      csp: document
        .querySelector('meta[http-equiv="Content-Security-Policy"]')
        ?.getAttribute('content'),
      fetchBlockedByCsp: fetchBlocked,
      bearerInDom: document.documentElement.innerHTML.includes('Bearer '),
    };
  });
  report.security = security;
  assert(security.href.startsWith('app://applyagent/'), `unexpected renderer origin ${security.href}`);
  assert(security.hasBridge, 'window.applyAgent bridge missing');
  assert(security.genericBridgeKeysPresent.length === 0, 'generic proxy method exposed on bridge');
  assert(security.typeofRequire === 'undefined', 'Node require leaked into renderer');
  assert(security.typeofProcess === 'undefined', 'Node process leaked into renderer');
  assert(security.fetchBlockedByCsp, 'renderer network fetch must be blocked by CSP connect-src none');
  assert(!security.bearerInDom, 'authorization header must not appear in renderer DOM');
  assert(
    security.bridgeKeys.length >= 20 && security.bridgeKeys.includes('startTaskEvents'),
    'business whitelist bridge methods missing',
  );
  logStep('security checks', `bridge methods=${security.bridgeKeys.length}, CSP fetch blocked, no Node globals`);

  // --- 1) Resume upload + confirm all pending fields through the GUI ---
  await navTo(window, 'resumes', '我的简历');
  await window.locator('[data-testid="resume-file-input"]').setInputFiles(pdfPath);
  await window.getByText('解析结果与待确认字段').waitFor({ timeout: 25000 });
  const confirmAllBtn = window.getByRole('button', { name: /全部确认/ });
  await confirmAllBtn.waitFor({ timeout: 20000 });
  await assertNoCanary(window, 'resume upload page');
  await capture(window, 'gate-c-01-resume-pending.png');
  await confirmAllBtn.click();
  await window.getByText('解析字段已全部确认').waitFor({ timeout: 30000 });
  await assertNoCanary(window, 'resume confirmed page');
  logStep('resume uploaded and fields confirmed via GUI', 'synthetic PDF parsed; pending fields confirmed');

  // --- 2) Profile page: masked values, stale-revision 409, normal edit ---
  await navTo(window, 'profile', '个人档案');
  await window.locator('.ant-table-row').filter({ hasText: 'preferred_city' }).waitFor({ timeout: 15000 });
  const profileText = await window.locator('.ag-center-scroll').innerText();
  assert(profileText.includes('[SENSITIVE_MASKED]'), 'private/secret profile fields must be masked');
  await assertNoCanary(window, 'profile page');

  const prefRow = window.locator('.ant-table-row').filter({ hasText: 'preferred_city' }).first();
  await prefRow.getByRole('button', { name: /修订/ }).click();
  const editModal = window.locator('.ant-modal-content');
  await editModal.waitFor({ timeout: 10000 });
  const externalPatch = await window.evaluate(async () => {
    const fields = await window.applyAgent.listProfileFields();
    if (!fields.ok) return { ok: false };
    const field = fields.data.items.find((item) => item.field_key === 'preferred_city');
    if (!field) return { ok: false };
    const res = await window.applyAgent.patchProfileField(field.field_id, {
      value: '上海',
      expected_revision: field.version,
      sensitivity: 'public',
    });
    return res.ok ? { ok: true, version: res.data.version } : { ok: false };
  });
  assert(externalPatch.ok, `external profile update failed: ${JSON.stringify(externalPatch)}`);

  await editModal.locator('#profile-edit-value').fill('杭州');
  await editModal.getByRole('button', { name: '保存修订' }).click();
  await editModal.locator('.ant-alert-message', { hasText: '版本冲突' }).waitFor({ timeout: 10000 });
  await editModal.getByRole('button', { name: /取\s*消/ }).click();
  await window.waitForFunction(
    () => {
      const rows = [...document.querySelectorAll('.ant-table-row')];
      const target = rows.find((r) => r.textContent && r.textContent.includes('preferred_city'));
      return Boolean(target && target.textContent.includes('上海'));
    },
    null,
    { timeout: 10000 },
  );
  logStep('stale revision edit rejected with 409', 'concurrent value kept, UI showed VERSION_CONFLICT');

  await window.locator('.ant-table-row').filter({ hasText: 'preferred_city' }).getByRole('button', { name: /修订/ }).click();
  const editModal2 = window.locator('.ant-modal-content');
  await editModal2.waitFor({ timeout: 10000 });
  await editModal2.locator('#profile-edit-value').fill('深圳');
  await editModal2.getByRole('button', { name: '保存修订' }).click();
  await window.waitForFunction(
    () => {
      const rows = [...document.querySelectorAll('.ant-table-row')];
      const target = rows.find((r) => r.textContent && r.textContent.includes('preferred_city'));
      return Boolean(target && target.textContent.includes('深圳'));
    },
    null,
    { timeout: 10000 },
  );
  await assertNoCanary(window, 'profile page after edit');
  await capture(window, 'gate-c-02-profile.png');
  logStep('profile edit succeeded', 'preferred_city updated with optimistic lock');

  // --- 3) First multistep task via GUI ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const dialog = window.locator('.ant-modal-content');
  await dialog.waitFor({ timeout: 10000 });
  const firstTaskUrl = `${mockBase}/forms/multistep?step=1&draft_id=gate-c-flow-1&require_available_date=1`;
  await fillMultistepDemo(window, dialog, firstTaskUrl);
  await dialog.getByRole('button', { name: '创建任务' }).click();
  await window.waitForFunction(() => /^#\/tasks\/task-/.test(window.location.hash), null, {
    timeout: 20000,
  });
  const taskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(taskId && taskId.startsWith('task-'), `invalid task id ${taskId}`);
  await waitHeading(window, '算法工程师（校招）');
  await window.waitForFunction(
    () => document.querySelectorAll('.ag-timeline-scroll .ag-event').length > 0,
    null,
    { timeout: 20000 },
  );
  await capture(window, '03-task-detail-queued.png');

  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待人工', { exact: true }).first().waitFor({ timeout: 60000 });
  await window.waitForFunction(() => document.querySelectorAll('.ag-request-row').length > 0, null, {
    timeout: 20000,
  });
  const eventCount = await window.locator('.ag-timeline-scroll .ag-event').count();
  assert(eventCount >= 3, `expected >= 3 timeline events, got ${eventCount}`);
  await assertNoCanary(window, 'task waiting_human page');
  await capture(window, '04-task-detail-waiting-human.png');
  logStep('agent run observed in GUI', `state reached waiting_human, timeline events=${eventCount}`);

  // --- 4) Bridge envelope + validation checks from renderer ---
  const bridgeChecks = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (!task.ok) return { conflict: task, invalidId: null };
    const conflict = await window.applyAgent.startTask(id, {
      expected_revision: task.data.revision + 1000,
    });
    const invalidId = await window.applyAgent.getTask('../secrets');
    return { conflict, invalidId };
  }, taskId);
  report.bridgeChecks = {
    conflictOk: bridgeChecks.conflict?.ok,
    conflictCode: bridgeChecks.conflict?.error?.code ?? null,
    conflictStatus: bridgeChecks.conflict?.status ?? null,
    invalidIdCode: bridgeChecks.invalidId?.error?.code ?? null,
  };
  assert(bridgeChecks.conflict && bridgeChecks.conflict.ok === false, 'stale control call must fail');
  assert(
    ['VERSION_CONFLICT', 'STATE_CONFLICT'].includes(bridgeChecks.conflict.error.code),
    `unexpected conflict code ${bridgeChecks.conflict.error.code}`,
  );
  assert(
    bridgeChecks.invalidId && bridgeChecks.invalidId.error.code === 'INVALID_INPUT',
    `path-like id must be rejected by bridge validation, got ${JSON.stringify(bridgeChecks.invalidId)}`,
  );
  logStep('bridge envelope checks', `stale revision -> ${bridgeChecks.conflict.error.code}; traversal id rejected`);

  // --- 5) Human answer page: answer with remembered scope + auto-resume ---
  await navTo(window, 'human', '人工介入与投递审核');
  await window.getByText('补充缺失信息').waitFor({ timeout: 20000 });
  await window.waitForFunction(() => document.querySelectorAll('.ag-answer-card').length >= 1, null, {
    timeout: 20000,
  });
  const answerCard = window.locator('.ag-answer-card').first();
  const cardText = await answerCard.innerText();
  assert(
    cardText.includes('available_date') || cardText.includes('可到岗时间'),
    `unexpected pending request: ${cardText.slice(0, 120)}`,
  );
  await answerCard.locator('textarea').fill('2027-03-01');
  await answerCard.getByText('长期保存', { exact: true }).click();
  await assertNoCanary(window, 'human answer page');
  await capture(window, 'gate-c-03-human-answer.png');
  await answerCard.getByRole('button', { name: '提交回答并继续' }).click();
  await window.getByText('审核清单（脱敏）').waitFor({ timeout: 60000 });
  await window.waitForFunction(
    () => {
      const text = document.body.innerText;
      return text.includes('表单字段（') && text.includes('确认授权提交');
    },
    null,
    { timeout: 20000 },
  );
  await assertNoCanary(window, 'review page');
  await capture(window, 'gate-c-04-review.png');
  logStep('human answer auto-resumed to review', 'remember_scope=profile saved; sanitized review manifest shown');

  // --- 6) Approve review -> submission verified succeeded ---
  const reviewText = await window.locator('.ag-center-scroll').innerText();
  assert(reviewText.includes('审核清单（脱敏）'), 'review panel missing');
  await window.getByText('我已核对以上申请信息').click();
  await window.getByRole('button', { name: '确认授权提交' }).click();
  await window.getByText('提交结果已核验成功', { exact: true }).waitFor({ timeout: 60000 });
  await assertNoCanary(window, 'submitted task page');
  await capture(window, 'gate-c-05-approved-result.png');
  logStep('review approved and submission verified', 'authorization accepted -> task succeeded');

  // Verify first task final state via bridge.
  const firstFinal = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (!task.ok) return null;
    return { state: task.data.state, revision: task.data.revision, latest_review_status: task.data.latest_review_status };
  }, taskId);
  report.firstTaskFinal = firstFinal;
  assert(firstFinal && firstFinal.state === 'succeeded', `first task not succeeded: ${JSON.stringify(firstFinal)}`);

  // --- 7) Applications page ---
  await navTo(window, 'applications', '投递记录');
  await window.locator('.ant-tag', { hasText: '已核验成功' }).first().waitFor({ timeout: 20000 });
  await window.getByText('算法工程师（校招）').first().waitFor({ timeout: 10000 });
  await assertNoCanary(window, 'applications page');
  await capture(window, 'gate-c-06-applications.png');
  logStep('application record visible', 'verified_success record with receipt shown');

  // --- 8) Memories page: saved answer, FTS search, CRUD, conflict resolution ---
  await navTo(window, 'memories', 'AI 记忆');
  await window.getByText('available_date').first().waitFor({ timeout: 15000 });
  const memText = await window.locator('.ag-center-scroll').innerText();
  assert(memText.includes('2027-03-01'), 'remembered human answer not visible in memories');
  await assertNoCanary(window, 'memories page');
  await capture(window, 'gate-c-07-memories.png');

  const searchInput = window.locator('.ag-center-scroll input[placeholder*="FTS5"]');
  await searchInput.fill('2027-03-01');
  await searchInput.press('Enter');
  await window.getByText(/搜索「2027-03-01」命中/).first().waitFor({ timeout: 10000 });
  await window.locator('.ant-table-row').filter({ hasText: 'available_date' }).waitFor({ timeout: 10000 });
  await searchInput.fill('');
  await window.waitForFunction(() => document.body.innerText.includes('第 1 页'), null, {
    timeout: 10000,
  });
  logStep('FTS5 memory search worked', 'available_date memory found by value');

  // Create memory
  await window.getByRole('button', { name: '新建记忆' }).click();
  const newMemModal = window.locator('.ant-modal-content');
  await newMemModal.waitFor({ timeout: 10000 });
  await newMemModal.locator('#memory-new-key').fill('self_intro');
  await newMemModal.locator('#memory-new-value').fill('熟悉分布式系统与高并发后端');
  await newMemModal.getByRole('button', { name: '保存记忆' }).click();
  await newMemModal.waitFor({ state: 'detached', timeout: 10000 });
  const selfIntroRow = window.locator('.ant-table-row').filter({ hasText: 'self_intro' });
  await selfIntroRow.waitFor({ timeout: 10000 });

  // Search (FTS) then clear
  await searchInput.fill('分布式');
  await searchInput.press('Enter');
  await window.getByText(/搜索「分布式」命中/).first().waitFor({ timeout: 10000 });
  await window.locator('.ant-table-row').filter({ hasText: 'self_intro' }).waitFor({ timeout: 10000 });
  await searchInput.fill('');
  await window.waitForFunction(() => document.body.innerText.includes('第 1 页'), null, {
    timeout: 10000,
  });

  // Edit memory
  await window.locator('.ant-table-row').filter({ hasText: 'self_intro' }).getByRole('button', { name: /编\s*辑/ }).click();
  const editMemModal = window.locator('.ant-modal-content');
  await editMemModal.waitFor({ timeout: 10000 });
  await editMemModal.locator('#memory-edit-value').fill('熟悉分布式系统与云原生后端');
  await editMemModal.getByRole('button', { name: '保存修改' }).click();
  await editMemModal.waitFor({ state: 'detached', timeout: 10000 });
  await window
    .locator('.ant-table-row')
    .filter({ hasText: 'self_intro' })
    .filter({ hasText: '云原生后端' })
    .waitFor({ timeout: 10000 });

  // Delete memory
  await window.locator('.ant-table-row').filter({ hasText: 'self_intro' }).getByRole('button', { name: /删\s*除/ }).click();
  await window.getByRole('button', { name: '确认删除' }).click();
  await window.waitForFunction(() => !document.body.innerText.includes('self_intro'), null, {
    timeout: 10000,
  });
  logStep('memory CRUD worked via GUI', 'created, FTS-searched, edited and deleted');

  // Conflict creation + keep-old resolution
  await window.getByRole('button', { name: '新建记忆' }).click();
  const conflictModal1 = window.locator('.ant-modal-content');
  await conflictModal1.waitFor({ timeout: 10000 });
  await conflictModal1.locator('#memory-new-key').fill('preferred_city');
  await conflictModal1.locator('#memory-new-value').fill('上海');
  await conflictModal1.getByRole('button', { name: '保存记忆' }).click();
  await conflictModal1.waitFor({ state: 'detached', timeout: 10000 });
  await window.locator('.ant-table-row').filter({ hasText: 'preferred_city' }).first().waitFor({ timeout: 10000 });

  await window.getByRole('button', { name: '新建记忆' }).click();
  const conflictModal2 = window.locator('.ant-modal-content');
  await conflictModal2.waitFor({ timeout: 10000 });
  await conflictModal2.locator('#memory-new-key').fill('preferred_city');
  await conflictModal2.locator('#memory-new-value').fill('北京');
  await conflictModal2.getByRole('button', { name: '保存记忆' }).click();
  await conflictModal2.waitFor({ state: 'detached', timeout: 10000 });
  const conflictRow = window.locator('.ant-table-row').filter({ hasText: '冲突待确认' }).first();
  await conflictRow.waitFor({ timeout: 10000 });
  await conflictRow.getByRole('button', { name: '保留旧值' }).click();
  await window.waitForFunction(
    () => {
      const rows = [...document.querySelectorAll('.ant-table-row')];
      return !rows.some((r) => r.textContent && r.textContent.includes('冲突待确认'));
    },
    null,
    { timeout: 10000 },
  );
  logStep('memory conflict resolved', 'same-key conflicting write prompted explicit keep-old choice');

  // --- 9) Second task: memory reuse without human re-ask ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const dialog2 = window.locator('.ant-modal-content');
  await dialog2.waitFor({ timeout: 10000 });
  await fillMultistepDemo(
    window,
    dialog2,
    `${mockBase}/forms/multistep?step=1&draft_id=gate-c-flow-2&require_available_date=1`,
  );
  await dialog2.getByRole('button', { name: '创建任务' }).click();
  await window.waitForFunction(
    (prev) =>
      (/^#\/tasks\/task-/.test(window.location.hash) && window.location.hash !== `#/tasks/${prev}`) ||
      document.body.innerText.includes('检测到可能重复投递'),
    taskId,
    { timeout: 15000 },
  );
  if (
    await window
      .getByText('检测到可能重复投递')
      .first()
      .isVisible()
      .catch(() => false)
  ) {
    await window.getByRole('button', { name: '仍然创建新任务' }).click();
    await window.waitForFunction(
      (prev) => /^#\/tasks\/task-/.test(window.location.hash) && window.location.hash !== `#/tasks/${prev}`,
      taskId,
      { timeout: 15000 },
    );
  }
  const secondTaskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(secondTaskId && secondTaskId !== taskId, 'second task id invalid');
  await waitHeading(window, '算法工程师（校招）');
  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待审核', { exact: true }).first().waitFor({ timeout: 60000 });
  const reuseCheck = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (!task.ok) return { ok: false };
    const requests = await window.applyAgent.listTaskRequests(id, 'all');
    return {
      ok: true,
      state: task.data.state,
      pending: task.data.pending_request_count,
      requestCount: requests.ok ? requests.data.items.length : -1,
    };
  }, secondTaskId);
  report.memoryReuse = reuseCheck;
  assert(
    reuseCheck.ok &&
      reuseCheck.state === 'review' &&
      reuseCheck.pending === 0 &&
      reuseCheck.requestCount === 0,
    `memory was not reused in second task: ${JSON.stringify(reuseCheck)}`,
  );
  await capture(window, 'gate-c-08-memory-reuse.png');
  logStep('memory reused in follow-up task', 'second task reached review with 0 human requests');

  // --- 9b) Stale review snapshot handling (memory mutation invalidates pending snapshot) ---
  await navTo(window, 'human', '人工介入与投递审核');
  await window.getByText('审核清单（脱敏）').waitFor({ timeout: 20000 });
  await window.getByRole('button', { name: '确认授权提交' }).waitFor({ timeout: 10000 });
  const probeCreated = await window.evaluate(async () => {
    const res = await window.applyAgent.createMemory({
      mem_key: 'gate_c_invalidation_probe',
      kind: 'preference',
      value: 'review invalidation probe',
      scope_type: 'profile',
      scope_id: 'global',
      sensitivity: 'public',
    });
    return res.ok;
  });
  assert(probeCreated, 'failed to create invalidation probe memory');
  await window.getByRole('button', { name: '刷新' }).click();
  await window.getByText('审核快照已失效', { exact: true }).first().waitFor({ timeout: 15000 });
  const approveBtnCount = await window.getByRole('button', { name: '确认授权提交' }).count();
  assert(approveBtnCount === 0, 'approve button must disappear when review snapshot is invalid');
  await capture(window, 'gate-c-10-stale-review.png');
  logStep('stale review snapshot handled', 'memory mutation invalidated snapshot; approve hidden and warning shown');

  // Open second task detail from selected task bar and cancel it (review -> cancelled).
  await window.locator('.ag-selected-task-bar').getByRole('button').click();
  await window.waitForFunction((id) => window.location.hash === `#/tasks/${id}`, secondTaskId, {
    timeout: 10000,
  });
  await window.getByRole('button', { name: '取消任务' }).click();
  await window.getByRole('button', { name: '确认取消' }).click();
  await window.getByText('已取消', { exact: true }).first().waitFor({ timeout: 15000 });
  logStep('task control cancel worked', 'second task cancelled from review state');

  // --- 10) Companies & jobs pages ---
  await navTo(window, 'companies', '企业岗位');
  await window.getByText('本地模拟企业').first().waitFor({ timeout: 15000 });
  await capture(window, 'gate-c-09-companies.png');
  await window.getByRole('tab', { name: '岗位列表' }).click();
  await window.getByText('算法工程师（校招）').first().waitFor({ timeout: 10000 });
  logStep('companies and jobs visible', 'imported company and job present in registry UI');

  // --- 11) Duplicate application guard through GUI ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const duplicateDialog = window.locator('.ant-modal-content');
  await duplicateDialog.waitFor({ timeout: 10000 });
  await fillMultistepDemo(window, duplicateDialog, firstTaskUrl);
  await duplicateDialog.getByRole('button', { name: '创建任务' }).click();
  await window.getByText('检测到可能重复投递').waitFor({ timeout: 10000 });
  await duplicateDialog.getByRole('button', { name: '查看已有任务' }).click();
  await window.waitForFunction((id) => window.location.hash === `#/tasks/${id}`, taskId, {
    timeout: 10000,
  });
  logStep('duplicate guard', 'duplicate create warned and linked to existing task');

  // --- 12) Final list + workbench screenshots, layout & console checks ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.waitForFunction(() => document.querySelectorAll('.ant-table-row').length >= 1, null, {
    timeout: 15000,
  });
  await capture(window, '02-tasks.png');

  await navTo(window, 'workbench', '求职工作台');
  await window.waitForFunction(() => document.querySelectorAll('.ag-list-row').length >= 1, null, {
    timeout: 15000,
  });
  const workbenchText = await window.locator('.ag-center-scroll').innerText();
  assert(workbenchText.includes('待处理事项'), 'workbench pending section missing');
  await capture(window, '01-workbench.png');
  logStep('screenshots captured', report.screenshots.join(', '));

  const layout = await window.evaluate(() => {
    const doc = document.documentElement;
    const center = document.querySelector('.ag-center-scroll');
    const right = document.querySelector('.ag-right');
    const sidebar = document.querySelector('.ag-sidebar');
    return {
      viewport: { w: window.innerWidth, h: window.innerHeight },
      bodyOverflowX: doc.scrollWidth > window.innerWidth + 1,
      centerOverflowX: center ? center.scrollWidth > center.clientWidth + 1 : null,
      sidebarWidth: sidebar ? Math.round(sidebar.getBoundingClientRect().width) : 0,
      rightWidth: right ? Math.round(right.getBoundingClientRect().width) : 0,
    };
  });
  report.layout = layout;
  assert(!layout.bodyOverflowX, 'page has horizontal overflow at default window size');
  assert(layout.centerOverflowX === false, 'center workspace overflows horizontally');
  assert(layout.sidebarWidth >= 200, `sidebar width too small: ${layout.sidebarWidth}`);
  assert(layout.rightWidth >= 320, `right collaboration panel width too small: ${layout.rightWidth}`);

  const unexpectedConsoleErrors = consoleErrors.filter((text) => !text.includes('127.0.0.1:9'));
  report.rendererConsoleErrors = unexpectedConsoleErrors;
  assert(
    unexpectedConsoleErrors.length === 0,
    `renderer console errors: ${unexpectedConsoleErrors.join(' | ')}`,
  );

  // --- Shutdown and child-process cleanup verification ---
  const runtimeInfo = JSON.parse(fs.readFileSync(runtimeInfoFile, 'utf-8'));
  report.runtimeInfo = runtimeInfo;
  assert(isProcessAlive(runtimeInfo.backend_pid), 'backend process should be alive before close');
  assert(isPortOpen(runtimeInfo.backend_port), 'backend port should be open before close');

  await electronApp.close();
  electronApp = null;

  await waitUntil(() => !isProcessAlive(runtimeInfo.backend_pid), 8000, 'backend process exit');
  if (runtimeInfo.mock_ats_pid) {
    await waitUntil(() => !isProcessAlive(runtimeInfo.mock_ats_pid), 8000, 'mock ATS process exit');
  }
  await waitUntil(async () => !(await isPortOpen(runtimeInfo.backend_port)), 5000, 'backend port release');
  report.cleanup = {
    backendPid: runtimeInfo.backend_pid,
    backendExited: !isProcessAlive(runtimeInfo.backend_pid),
    mockAtsPid: runtimeInfo.mock_ats_pid,
    mockAtsExited: runtimeInfo.mock_ats_pid ? !isProcessAlive(runtimeInfo.mock_ats_pid) : true,
    backendPortReleased: !(await isPortOpen(runtimeInfo.backend_port)),
  };
  logStep('shutdown cleanup', JSON.stringify(report.cleanup));

  report.pass = true;
  report.finishedAt = new Date().toISOString();
} catch (err) {
  exitCode = 1;
  report.error = err instanceof Error ? `${err.message}\n${err.stack ?? ''}` : String(err);
  console.error('[e2e] FAILED:', report.error);
  try {
    if (electronApp) await electronApp.close();
  } catch {
    // ignore close failure during error teardown
  }
} finally {
  const summaryPath = path.join(appDir, 'artifacts', 'gate-c-e2e-summary.json');
  fs.mkdirSync(path.dirname(summaryPath), { recursive: true });
  fs.writeFileSync(summaryPath, JSON.stringify(report, null, 2), 'utf-8');
  console.log(`[e2e] summary: ${summaryPath}`);
  try {
    const info = JSON.parse(fs.readFileSync(runtimeInfoFile, 'utf-8'));
    for (const pid of [info.backend_pid, info.mock_ats_pid]) {
      if (pid && isProcessAlive(pid)) {
        spawnSync('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      }
    }
  } catch {
    // runtime info may not exist
  }
  fs.rmSync(tmpDir, { recursive: true, force: true });
}

process.exit(exitCode);
