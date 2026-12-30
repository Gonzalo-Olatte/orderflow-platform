// Servidor estático mínimo para probar los builds: cada aplicación en su propio puerto, con las
// mismas cabeceras que exige el despliegue (docs/ui-spec.md §1.1).
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { extname, join, normalize } from 'node:path';

const TYPES = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
};
const HASHED = /[.-][\w-]{8,}\.(js|css)$/;

/** `overrides` reemplaza archivos por contenido propio, por ejemplo otro manifiesto. */
export function serve(folder, port, overrides = {}) {
  const server = createServer(async (request, response) => {
    const path = normalize(new URL(request.url, 'http://localhost').pathname).replaceAll('\\', '/');
    const isFile = extname(path) !== '';
    const name = isFile ? path : '/index.html';
    try {
      const body = overrides[name] ?? (await readFile(join(folder, name)));
      response.writeHead(200, {
        'Content-Type': TYPES[extname(name)] ?? 'application/octet-stream',
        'Cache-Control': HASHED.test(name) ? 'public, max-age=31536000, immutable' : 'no-cache',
        'Access-Control-Allow-Origin': '*',
      });
      response.end(body);
    } catch {
      response.writeHead(404, { 'Access-Control-Allow-Origin': '*' }).end();
    }
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => resolve(server));
  });
}
