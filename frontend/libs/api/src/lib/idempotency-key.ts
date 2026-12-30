/**
 * Una `Idempotency-Key` nueva: una por operación, la misma al repetirla.
 *
 * No usa `crypto.randomUUID`, que el navegador solo ofrece con HTTPS o en localhost.
 */
export function newIdempotencyKey(): string {
  return crypto.getRandomValues(new Uint32Array(4)).join('-');
}
