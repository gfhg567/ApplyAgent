/**
 * Gate B Electron end-to-end verification (Windows dev environment).
 *
 * Launches the real desktop app in local-mock mode (real Python backend + local Mock ATS),
 * drives the actual UI through the core task flow, captures screenshots, verifies the
 * main-process proxy bridge / token isolation / CSP / child-process cleanup, and exits
 * non-zero on any failed assertion.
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
const require = createRequire(import.meta.url);
const electronPath = require('electron');

const artifactsDir = path.join(appDir, 'artifacts', 'screenshots');
fs.mkdirSync(artifactsDir, { recursive: true });
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'applyagent-e2e-'));
const runtimeInfoFile = path.join(tmpDir, 'runtime-info.json');
const appDataDir = path.join(tmpDir, 'app-data');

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

const env = { ...process.env };
for (const key of ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']) {
  delete env[key];
}
env.APPLYAGENT_MOCK_ATS = '1';
env.APPLYAGENT_APP_DATA_DIR = appDataDir;
env.APPLYAGENT_RUNTIME_INFO_FILE = runtimeInfoFile;
env.APPLYAGENT_PYTHON = path.join(repoRoot, '.venv', 'Scripts', 'python.exe');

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
  let mainLogs = '';
  const mainProc = electronApp.process();
  mainProc?.stdout?.on('data', (chunk) => {
    mainLogs += chunk.toString();
  });
  mainProc?.stderr?.on('data', (chunk) => {
    mainLogs += chunk.toString();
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
  logStep('desktop boot', 'Electron window loaded, local backend healthy and worker running');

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

  // --- Create task through the real GUI ---
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const dialog = window.locator('.ant-modal-content');
  await dialog.waitFor({ timeout: 10000 });
  await dialog.getByRole('button', { name: '标准表单' }).click();
  const applyUrl = await dialog.locator('#apply_url').inputValue();
  assert(applyUrl.includes('/forms/standard'), `demo quick-fill did not populate apply_url: ${applyUrl}`);
  await dialog.getByRole('button', { name: '创建任务' }).click();

  await window.waitForFunction(() => /^#\/tasks\/task-/.test(window.location.hash), null, {
    timeout: 20000,
  });
  const taskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(taskId && taskId.startsWith('task-'), `invalid task id ${taskId}`);
  await window.getByRole('heading', { level: 1 }).waitFor({ timeout: 15000 });
  await window.waitForFunction(
    () => document.querySelectorAll('.ag-timeline-scroll .ag-event').length > 0,
    null,
    { timeout: 20000 },
  );
  logStep('task created via GUI', `taskId=${taskId}, SSE history rendered`);

  await capture(window, '03-task-detail-queued.png');

  // --- Start execution and watch SSE drive state to waiting_human ---
  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待人工', { exact: true }).first().waitFor({ timeout: 60000 });
  await window.waitForFunction(
    () => document.querySelectorAll('.ag-request-row').length > 0,
    null,
    { timeout: 20000 },
  );
  const eventCount = await window.locator('.ag-timeline-scroll .ag-event').count();
  assert(eventCount >= 3, `expected >= 3 timeline events, got ${eventCount}`);
  logStep('agent run observed in GUI', `state reached waiting_human, timeline events=${eventCount}`);

  await capture(window, '04-task-detail-waiting-human.png');

  // --- Bridge error envelope + validation checks from renderer ---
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

  // --- Tasks list + populated workbench screenshots ---
  await window.getByRole('button', { name: '返回列表' }).click();
  await window.waitForFunction(() => window.location.hash === '#/tasks', null, { timeout: 10000 });
  await window.waitForFunction(
    () => document.querySelectorAll('.ant-table-row').length >= 1,
    null,
    { timeout: 15000 },
  );
  await window.getByRole('heading', { name: '投递任务中心', level: 1 }).waitFor({ timeout: 10000 });
  await capture(window, '02-tasks.png');

  await window.locator('[data-nav="workbench"]').click();
  await window.waitForFunction(() => window.location.hash === '#/workbench' || window.location.hash === '#/', null, { timeout: 10000 });
  await window.getByRole('heading', { name: '求职工作台', level: 1 }).waitFor({ timeout: 10000 });
  await window.waitForFunction(
    () => document.querySelectorAll('.ag-list-row').length >= 1,
    null,
    { timeout: 15000 },
  );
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

  // --- Duplicate application guard through the real GUI ---
  const rowsBeforeDuplicate = await window.locator('.ag-list-row').count();
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const duplicateDialog = window.locator('.ant-modal-content');
  await duplicateDialog.waitFor({ timeout: 10000 });
  await duplicateDialog.getByRole('button', { name: '标准表单' }).click();
  await duplicateDialog.getByRole('button', { name: '创建任务' }).click();
  await window.getByText('检测到可能重复投递').waitFor({ timeout: 10000 });
  await duplicateDialog.getByRole('button', { name: '查看已有任务' }).click();
  await window.waitForFunction(
    (id) => window.location.hash === `#/tasks/${id}`,
    taskId,
    { timeout: 10000 },
  );
  logStep(
    'duplicate guard',
    `duplicate create warned and linked to existing task (workbench rows before=${rowsBeforeDuplicate})`,
  );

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
  const summaryPath = path.join(appDir, 'artifacts', 'gate-b-e2e-summary.json');
  fs.mkdirSync(path.dirname(summaryPath), { recursive: true });
  fs.writeFileSync(summaryPath, JSON.stringify(report, null, 2), 'utf-8');
  console.log(`[e2e] summary: ${summaryPath}`);
  // Ensure no orphan child processes survive a failed run.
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
