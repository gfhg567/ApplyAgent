/**
 * Windows packaging pipeline:
 * 1. Build renderer (Vite) + Electron main/preload (TypeScript)
 * 2. Freeze the Python backend with PyInstaller (one-dir executable)
 * 3. Package with electron-builder (NSIS installer by default, --dir for unpacked folder)
 *
 * Playwright Chromium is NOT bundled; the backend automatically uses installed Microsoft
 * Edge / Google Chrome when Playwright's own Chromium is absent (see backend/app/browser/channel.py).
 */

import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readdirSync, rmSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appDir = path.resolve(__dirname, '..');
const repoRoot = path.resolve(appDir, '..', '..');
const pythonExe =
  process.platform === 'win32'
    ? path.join(repoRoot, '.venv', 'Scripts', 'python.exe')
    : path.join(repoRoot, '.venv', 'bin', 'python');
const cliArgs = new Set(process.argv.slice(2));
const dirOnly = cliArgs.has('--dir');
const skipBackend = cliArgs.has('--skip-backend');

function copyTree(src, dest) {
  mkdirSync(dest, { recursive: true });
  for (const entry of readdirSync(src, { withFileTypes: true })) {
    const from = path.join(src, entry.name);
    const to = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      copyTree(from, to);
    } else if (entry.isFile()) {
      copyFileSync(from, to);
    }
  }
}

function run(command, args, options = {}) {
  console.log(`[build-win] $ ${command} ${args.join(' ')}`);
  const result = spawnSync(command, args, {
    stdio: 'inherit',
    ...options,
    shell: options.shell ?? (process.platform === 'win32' && !options.noShell),
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`命令失败（退出码 ${result.status}）：${command} ${args.join(' ')}`);
  }
}

// 1. Renderer + Electron TypeScript
run('npm', ['run', 'build'], { cwd: appDir });

// 2. Frozen Python backend
const extraRoot = path.join(appDir, 'build', 'extra-resources');
const backendTarget = path.join(extraRoot, 'backend');
const backendBinary = path.join(
  backendTarget,
  process.platform === 'win32' ? 'applyagent-backend.exe' : 'applyagent-backend',
);
if (!skipBackend) {
  if (!existsSync(pythonExe)) {
    throw new Error(`找不到 Python 虚拟环境：${pythonExe}`);
  }
  const pyinstallerCheck = spawnSync(pythonExe, ['-m', 'PyInstaller', '--version'], {
    stdio: 'ignore',
    shell: false,
  });
  if (pyinstallerCheck.status !== 0) {
    throw new Error(
      '尚未安装 PyInstaller，请先运行：.venv/Scripts/python.exe -m pip install pyinstaller',
    );
  }
  const workDir = path.join(repoRoot, 'build', 'pyinstaller');
  const distDir = path.join(repoRoot, 'dist', 'backend');
  rmSync(workDir, { recursive: true, force: true });
  rmSync(distDir, { recursive: true, force: true });
  run(
    pythonExe,
    [
      '-m',
      'PyInstaller',
      '--noconfirm',
      '--clean',
      '--distpath',
      distDir,
      '--workpath',
      workDir,
      path.join(repoRoot, 'packaging', 'applyagent-backend.spec'),
    ],
    { cwd: repoRoot, noShell: true },
  );
  const builtDir = path.join(distDir, 'applyagent-backend');
  if (!existsSync(builtDir)) {
    throw new Error(`PyInstaller 未生成后端目录：${builtDir}`);
  }
  rmSync(backendTarget, { recursive: true, force: true });
  mkdirSync(extraRoot, { recursive: true });
  copyTree(builtDir, backendTarget);
} else if (!existsSync(backendBinary)) {
  throw new Error('--skip-backend 需要已存在的 apps/desktop/build/extra-resources/backend');
}

// 3. electron-builder
const builderCli = path.join(appDir, 'node_modules', 'electron-builder', 'cli.js');
if (!existsSync(builderCli)) {
  throw new Error('尚未安装 electron-builder，请先在 apps/desktop 运行 npm install');
}
const builderCache = path.join(appDir, 'build', 'electron-builder-cache');
mkdirSync(builderCache, { recursive: true });
run(
  process.execPath,
  [builderCli, '--win', dirOnly ? '--dir' : 'nsis', '--x64'],
  {
    cwd: appDir,
    shell: false,
    env: { ...process.env, ELECTRON_BUILDER_CACHE: builderCache },
  },
);
console.log('[build-win] 完成，产物位于 apps/desktop/release/');
