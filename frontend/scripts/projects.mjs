// Corre `ng build`, `ng test` o `ng serve` en los proyectos de angular.json, varios a la vez.
//
//   node scripts/projects.mjs build                    todos los que tienen ese paso
//   node scripts/projects.mjs test shell ui            solo algunos
//
// `build` y `test` terminan con error si falla alguno. `serve` corre hasta Ctrl+C.
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const [step, ...only] = process.argv.slice(2);
const root = fileURLToPath(new URL('..', import.meta.url));
const { projects } = JSON.parse(readFileSync(new URL('../angular.json', import.meta.url), 'utf8'));
const unknown = only.filter((name) => !projects[name]?.architect[step]);
const names = only.length
  ? only
  : Object.keys(projects).filter((name) => projects[name].architect[step]);
if (names.length === 0 || unknown.length > 0) {
  console.error(
    `Nada que hacer: paso "${step ?? ''}", proyectos desconocidos: ${unknown.join(', ')}`,
  );
  process.exit(2);
}

const ng = fileURLToPath(new URL('../node_modules/@angular/cli/bin/ng.js', import.meta.url));

function run(name) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [ng, step, name], {
      cwd: root,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const lines = [];
    for (const stream of [child.stdout, child.stderr]) {
      createInterface({ input: stream }).on('line', (line) => {
        if (step === 'serve') console.log(`[${name}] ${line}`);
        else lines.push(line);
      });
    }
    child.on('close', (code) => {
      if (step !== 'serve') {
        console.log(`\n==> ${step} ${name}: ${code === 0 ? 'ok' : 'FALLA'}\n${lines.join('\n')}`);
      }
      resolve({ name, ok: code === 0 });
    });
  });
}

const pending = [...names];
const results = [];
async function worker() {
  for (let name = pending.shift(); name; name = pending.shift()) results.push(await run(name));
}
// Cada proceso usa cerca de 1 GB: cuatro a la vez caben en el runner de CI.
await Promise.all(Array.from({ length: step === 'serve' ? names.length : 4 }, worker));

const failed = results.filter((result) => !result.ok).map((result) => result.name);
console.log(`\n${step}: ${results.length - failed.length} de ${results.length} proyectos en verde`);
if (failed.length > 0) {
  console.error(`Fallaron: ${failed.join(', ')}`);
  process.exit(1);
}
