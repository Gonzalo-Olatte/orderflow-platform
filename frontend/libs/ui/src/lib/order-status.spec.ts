import type { OrderOut } from '@orderflow/api';
import { backInStock, STATUSES, statusView } from '@orderflow/ui';

it('con un pago en curso el estado lo dice', () => {
  const order = { status: 'PENDING_PAYMENT' } as OrderOut;

  expect(statusView(order)).toBe(STATUSES.PENDING_PAYMENT);
  expect(statusView({ ...order, payment_in_progress: true }).label).toBe('Confirmando pago');
});

it('las unidades que vuelven al stock concuerdan en número', () => {
  expect(backInStock(1)).toBe('1 unidad volvió al stock');
  expect(backInStock(3)).toBe('3 unidades volvieron al stock');
});
