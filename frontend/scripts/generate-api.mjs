// Genera el cliente TypeScript de orders-inventory y audit-catalog desde el OpenAPI de cada una.
//
//   npm run api:generate    escribe libs/api/src/lib/generated
//   npm run api:check       falla si lo generado no coincide con las APIs (lo corre el CI)
//
// El OpenAPI se le pide al código de cada servicio con uv: no hace falta levantarlos ni sus bases.
import { spawnSync } from 'node:child_process';
import { cpSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { compareTrees, prepareSpec } from './api-spec.mjs';

const APIS = [
  { folder: 'orders', client: 'Orders', service: 'orders-inventory', module: 'orders_inventory' },
  { folder: 'audit', client: 'Audit', service: 'audit-catalog', module: 'audit_catalog' },
];
const committed = fileURLToPath(new URL('../libs/api/src/lib/generated', import.meta.url));
const generator = fileURLToPath(
  new URL('../node_modules/ng-openapi-gen/lib/index.js', import.meta.url),
);

function run(command, args, options) {
  const { error, status, stdout } = spawnSync(command, args, {
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'inherit'],
    ...options,
  });
  if (error?.code === 'ENOENT') {
    throw new Error(`Falta ${command}. Instálalo: https://docs.astral.sh/uv/`);
  }
  if (error) throw error;
  if (status !== 0) throw new Error(`${command} terminó con el código ${status}\n${stdout}`);
  return stdout;
}

/** Los ajustes de .env.example alcanzan: armar la aplicación no abre conexiones. */
function openApi({ service, module }) {
  const code = `import json; from ${module}.infrastructure.api.app import create_app; print(json.dumps(create_app().openapi()))`;
  const args = ['run', '--locked', '--env-file', '../../.env.example', 'python', '-c', code];
  const cwd = fileURLToPath(new URL(`../../backend/${service}`, import.meta.url));
  return JSON.parse(run('uv', args, { cwd }));
}

function generate(api, work) {
  const spec = join(work, `${api.folder}.json`);
  writeFileSync(spec, JSON.stringify(prepareSpec(openApi(api), api.client)));
  const settings = {
    input: spec,
    output: join(work, 'generated', api.folder),
    services: true,
    promises: false,
    'service-suffix': 'Client',
    'base-service': `${api.client}BaseClient`,
    configuration: `${api.client}Configuration`,
    'api-service': false,
    'index-file': false,
    'end-of-line-style': 'lf',
    silent: true,
  };
  run(process.execPath, [
    generator,
    ...Object.entries(settings).flatMap(([name, value]) => [`--${name}`, String(value)]),
  ]);
}

/** Contenido de cada archivo por su ruta. Git puede entregar CRLF en Windows: no es una diferencia. */
function readTree(root) {
  const files = readdirSync(root, { recursive: true, withFileTypes: true }).filter((entry) =>
    entry.isFile(),
  );
  return new Map(
    files.map((entry) => {
      const path = join(entry.parentPath, entry.name);
      const name = path.slice(root.length + 1).replaceAll('\\', '/');
      return [name, readFileSync(path, 'utf8').replaceAll('\r\n', '\n')];
    }),
  );
}

const work = mkdtempSync(join(tmpdir(), 'orderflow-api-'));
try {
  for (const api of APIS) generate(api, work);
  const fresh = join(work, 'generated');
  if (process.argv.includes('--check')) {
    const differences = compareTrees(readTree(committed), readTree(fresh));
    if (differences.length > 0) {
      console.error(
        `El cliente de libs/api no coincide con las APIs:\n  ${differences.join('\n  ')}\n` +
          'Corre `npm run api:generate` en frontend/ e incluye los cambios.',
      );
      process.exitCode = 1;
    } else {
      console.log('El cliente de libs/api coincide con las dos APIs.');
    }
  } else {
    rmSync(committed, { recursive: true, force: true });
    cpSync(fresh, committed, { recursive: true });
    console.log(`Cliente generado: ${readTree(committed).size} archivos en libs/api.`);
  }
} finally {
  rmSync(work, { recursive: true, force: true });
}
