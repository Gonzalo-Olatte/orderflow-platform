import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideApi, Store } from '@orderflow/api';

const BRAND = 'https://audit.test/tenants/default/brand';
const TENANT = 'https://orders.test/tenants/default';
const NOON_UTC = '2026-12-28T12:05:00Z';

function setup() {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  return { store: TestBed.inject(Store), http: TestBed.inject(HttpTestingController) };
}

describe('Store', () => {
  const { style } = document.documentElement;

  afterEach(() => {
    vi.restoreAllMocks();
    style.removeProperty('--brand');
    style.removeProperty('--on-brand');
  });

  it('aplica los colores de la tienda y usa su zona horaria', async () => {
    const { store, http } = setup();

    const loaded = store.load();
    http.expectOne(BRAND).flush({
      display_name: 'Tienda Puerto',
      colors: { primary: '#F2B705', on_primary: '#1A1A1A' },
    });
    http.expectOne(TENANT).flush({
      currency: 'EUR',
      policies: { locale: 'es-ES', timezone: 'Europe/Madrid', low_stock_threshold: 8 },
    });
    await loaded;

    expect(store.brand()?.display_name).toBe('Tienda Puerto');
    expect(store.tenant()?.currency).toBe('EUR');
    expect(style.getPropertyValue('--brand')).toBe('#F2B705');
    expect(style.getPropertyValue('--on-brand')).toBe('#1A1A1A');
    expect(store.time(NOON_UTC)).toBe('13:05');
    expect(store.money('10000.50', 'EUR')).toMatch(/^10\.000,50\s€$/);
    expect(store.lowStock()).toBe(8);
  });

  it.each([
    ['es-CL', '89.990', 89990],
    ['es-CL', ' $1.234.567,5 ', 1234567.5],
    ['es-ES', '12,50 €', 12.5],
    ['en-US', '1,000.50', 1000.5],
    ['es-CL', '', null],
    ['es-CL', '$', null],
    ['es-CL', '1,2,3', null],
    ['es-CL', 'caro', null],
    ['es-CL', '1e5', null],
    ['es-CL', '-5', null],
    ['es-CL', ',5', 0.5],
  ])('en %s, "%s" es el monto %s', async (locale, text, amount) => {
    const { store, http } = setup();
    const loaded = store.load();
    http.expectOne(BRAND).flush({ colors: {} });
    http.expectOne(TENANT).flush({ policies: { locale } });
    await loaded;

    expect(store.amount(text)).toBe(amount);
  });

  it('aplica la marca aunque orders-inventory todavía no responda', async () => {
    const { store, http } = setup();

    void store.load();
    http.expectOne(BRAND).flush({
      display_name: 'Tienda Puerto',
      colors: { primary: '#F2B705', on_primary: '#1A1A1A' },
    });

    await vi.waitFor(() => {
      expect(store.brand()?.display_name).toBe('Tienda Puerto');
    });
    expect(style.getPropertyValue('--brand')).toBe('#F2B705');
    expect(store.tenant()).toBeNull();
  });

  it('si las APIs no responden sigue con los colores de OrderFlow y lo registra', async () => {
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { store, http } = setup();

    const loaded = store.load();
    http.expectOne(BRAND).error(new ProgressEvent('error'));
    http.expectOne(TENANT).error(new ProgressEvent('error'));
    await loaded;

    expect(store.brand()).toBeNull();
    expect(store.tenant()).toBeNull();
    expect(style.getPropertyValue('--brand')).toBe('');
    expect(store.time(NOON_UTC)).toBe('09:05');
    expect(store.time('2026-12-28T03:05:00Z')).toBe('00:05');
    // En Chile todavía es el día anterior.
    expect(store.date('2026-12-28T02:59:00Z')).toBe('27-12-2026');
    expect(store.lastDay('2026-12-28T03:00:00Z')).toBe('27-12-2026');
    expect(store.exact('2026-12-28T02:59:07.250Z')).toBe('27-12-2026, 23:59:07');
    expect(store.money('10000.00', 'CLP')).toBe('$10.000');
    expect(store.lowStock()).toBe(5);
    expect(logged).toHaveBeenCalledTimes(2);
  });

  it('un plazo de hoy dice solo la hora, con la fecha de Chile y no la del equipo', () => {
    vi.useFakeTimers({ now: new Date('2026-12-31T01:00:00Z') });
    const { store } = setup();
    expect(store.deadline('2026-12-31T02:30:00Z')).toBe('de las 23:30');
    expect(store.deadline('2026-12-31T03:30:00Z')).toBe('del 31-12-2026, 00:30');
    vi.useRealTimers();
  });
});
