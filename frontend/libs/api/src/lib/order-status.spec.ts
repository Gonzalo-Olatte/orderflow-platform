import { ACTIVE_ORDERS, PAST_ORDERS } from '@orderflow/api';

it('cada uno de los ocho estados es de una orden activa o de una pasada, no de ambas', () => {
  expect(new Set([...ACTIVE_ORDERS, ...PAST_ORDERS]).size).toBe(8);
  expect([...ACTIVE_ORDERS, ...PAST_ORDERS]).toHaveLength(8);
});
