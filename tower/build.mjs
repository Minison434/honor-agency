// Сборка одного файла dist/honor-tower-3d.html: открывается двойным щелчком, без сервера и сети.
// Запуск: node build.mjs [путь к esbuild]. Путь можно задать и переменной ESBUILD, по умолчанию esbuild берётся из PATH.
import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(fileURLToPath(import.meta.url));
const esbuild = process.argv[2] || process.env.ESBUILD || 'esbuild';
const js = execFileSync(esbuild, [
  join(root, 'js3d/app.js'), '--bundle', '--minify', '--format=iife', '--target=es2020', '--loader:.json=json',
  `--alias:three=${join(root, 'vendor/three/build/three.module.js')}`,
  `--alias:three/examples/jsm=${join(root, 'vendor/three/examples/jsm')}`,
  '--legal-comments=inline', '--log-level=warning',
], { maxBuffer: 64 * 1024 * 1024 }).toString();

let css = readFileSync(join(root, 'css/fonts.css'), 'utf8') + readFileSync(join(root, 'css/tower3d.css'), 'utf8') + readFileSync(join(root, 'css/pult.css'), 'utf8');
css = css.replace(/url\("\.\.\/fonts\/([^"]+)"\)/g, (m, f) => `url(data:font/${f.slice(f.lastIndexOf('.') + 1)};base64,${readFileSync(join(root, 'fonts', f)).toString('base64')})`);

const lic = `<!-- three.js (MIT, см. vendor/three/LICENSE). Шрифты PT Serif и Golos Text (SIL OFL 1.1, см. fonts/). -->\n`;
let html = readFileSync(join(root, '3d.src.html'), 'utf8');
html = html.replace('/*CSS*/', () => css).replace('/*JS*/', () => js.replace(/<\/script/g, '<\\/script'));
html = html.replace('<!doctype html>', '<!doctype html>\n' + lic);
mkdirSync(join(root, 'dist'), { recursive: true });
writeFileSync(join(root, 'dist/honor-tower-3d.html'), html);
console.log(`dist/honor-tower-3d.html ${(html.length / 1048576).toFixed(2)} МБ`);

// Лёгкая версия для старых планшетов: один файл без three.js и шрифтов. Номера этажей берём из того же плана башни.
// Пульт в лёгкой версии: отдельный файл, подключает его только сервер пульта. Без минификации CSS внутри строки.
execFileSync(esbuild, [join(root, 'js3d/pult-lite.js'), '--bundle', '--minify', '--format=iife', '--target=es2017', '--loader:.css=text',
  '--charset=utf8', `--outfile=${join(root, 'dist/pult-lite.js')}`, '--log-level=warning']);

const tmp = mkdtempSync(join(tmpdir(), 'honor-tower-'));
execFileSync(esbuild, [join(root, 'js3d/plan.js'), '--bundle', '--format=esm', `--alias:three=${join(root, 'vendor/three/build/three.module.js')}`, `--outfile=${join(tmp, 'plan.mjs')}`, '--log-level=warning']);
const { makePlan } = await import(pathToFileURL(join(tmp, 'plan.mjs')).href);
rmSync(tmp, { recursive: true, force: true });
const demo = JSON.parse(readFileSync(join(root, 'demo/demo.json'), 'utf8'));
const { derive } = await import(pathToFileURL(join(root, 'js3d/model.js')).href);
const nums = Object.fromEntries(makePlan(derive(demo)).levels.filter((l) => l.id).map((l) => [l.id, l.n]));
const model = readFileSync(join(root, 'js3d/model.js'), 'utf8').replace(/^export /gm, '');
const live = readFileSync(join(root, 'js3d/live.js'), 'utf8').replace(/^export /gm, '');
const safe = (o) => JSON.stringify(o).replace(/</g, '\\u003c');
const lite = readFileSync(join(root, 'lite.src.html'), 'utf8').replace('/*DATA*/', () => safe(demo)).replace('/*NUM*/', () => safe(nums)).replace('/*MODEL*/', () => model).replace('/*LIVE*/', () => live);
writeFileSync(join(root, 'dist/lite.html'), lite);
console.log(`dist/lite.html ${(Buffer.byteLength(lite) / 1024).toFixed(1)} КБ`);
