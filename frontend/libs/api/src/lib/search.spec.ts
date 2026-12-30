import { orderNumber } from '@orderflow/api';

it.each([
  ['7f3a1b2c-0000-4000-8000-000000000001', '7f3a1b2c-0000-4000-8000-000000000001'],
  [' 7F3A1B2C000040008000000000000001 ', '7f3a1b2c-0000-4000-8000-000000000001'],
  ['7f3a1b2c', null],
  ['', null],
])('en "%s" el número de orden es %s', (text, number) => {
  expect(orderNumber(text)).toBe(number);
});
