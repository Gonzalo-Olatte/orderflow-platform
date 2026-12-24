// Sirve los builds de `npm run build` como en producción: el shell en http://localhost:4200 y cada
// remoto en su puerto. En http://localhost:4210 queda otro shell cuyo manifiesto apunta mf-carrito
// a un puerto donde no hay nada, para ver el panel con un remoto caído.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { serve } from './static-server.mjs';

const { projects } = JSON.parse(readFileSync(new URL('../angular.json', import.meta.url), 'utf8'));
const dist = (name) => fileURLToPath(new URL(`../dist/${name}/browser`, import.meta.url));

for (const [name, { architect }] of Object.entries(projects)) {
  if (architect.build) await serve(dist(name), architect['serve-original'].options.port);
}

const manifest = JSON.parse(readFileSync(`${dist('shell')}/federation.manifest.json`, 'utf8'));
manifest['mf-carrito'] = 'http://localhost:4299/remoteEntry.json';
await serve(dist('shell'), 4210, { '/federation.manifest.json': JSON.stringify(manifest) });

console.log('Panel en http://localhost:4200 · con mf-carrito caído en http://localhost:4210');
