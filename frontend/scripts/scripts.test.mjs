import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { PERMISSIONS } from '../libs/api/src/lib/permission-names.ts';
import { compareTrees, prepareSpec } from './api-spec.mjs';

const operation = (operationId) => ({ operationId, tags: ['carrito'], summary: 'Checkout' });

test('cada operación queda con el nombre de su función y un solo tag', () => {
  const spec = {
    info: { title: 'orders' },
    paths: {
      '/carts/{cart_id}/checkout': {
        parameters: [],
        post: operation('checkout_carts__cart_id__checkout_post'),
      },
      '/health': { get: operation('estado') },
    },
  };

  assert.deepEqual(prepareSpec(spec, 'Orders'), {
    info: { title: 'orders' },
    paths: {
      '/carts/{cart_id}/checkout': {
        parameters: [],
        post: { operationId: 'checkout', tags: ['Orders'], summary: 'Checkout' },
      },
      '/health': { get: { operationId: 'estado', tags: ['Orders'], summary: 'Checkout' } },
    },
  });
});

test('dos rutas con el mismo nombre detienen la generación', () => {
  const paths = {
    '/a': { get: operation('leer_a_get') },
    '/b': { get: operation('leer_b_get') },
  };
  assert.throws(() => prepareSpec({ paths }, 'Orders'), /GET \/a y GET \/b/);
});

test('la comparación avisa de archivos cambiados, de más y de menos', () => {
  const committed = new Map([
    ['igual.ts', 'a'],
    ['cambiado.ts', 'a'],
    ['viejo.ts', 'a'],
  ]);
  const fresh = new Map([
    ['igual.ts', 'a'],
    ['cambiado.ts', 'b'],
    ['nuevo.ts', 'a'],
  ]);
  assert.deepEqual(compareTrees(committed, fresh), [
    'cambió cambiado.ts',
    'falta nuevo.ts',
    'sobra viejo.ts',
  ]);
});

test('los permisos del panel son los de docs/roles-and-permissions.md', () => {
  const doc = readFileSync(new URL('../../docs/roles-and-permissions.md', import.meta.url), 'utf8');
  const matrix = doc.slice(doc.indexOf('## Matriz'), doc.indexOf('## Acciones que mueven dinero'));
  const documented = [...matrix.matchAll(/^\| `([a-z]+:[a-z_]+)`/gm)].map((row) => row[1]);
  assert.deepEqual([...PERMISSIONS], documented);
});
