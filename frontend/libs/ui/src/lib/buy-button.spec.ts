import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component, signal, viewChild } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { ApiError, OrderOut, provideApi, PurchaseRequest } from '@orderflow/api';
import { BuyButton, Toasts } from '@orderflow/ui';

const ORDER = { order_id: 'o-1', status: 'PENDING_PAYMENT' } as OrderOut;
const CHECKOUT = 'https://orders.test/carts/c-1/checkout';
const ANSWER = 'Tu compra se está procesando, revisa tus órdenes';

@Component({ template: 'Detalle' })
class Detail {}

@Component({
  imports: [BuyButton],
  template: `
    @if (visible()) {
      <of-buy-button
        [purchase]="purchase()"
        [disabled]="disabled()"
        (created)="created($event)"
        (rejected)="rejected($event)"
      />
    }
  `,
})
class Screen {
  readonly button = viewChild(BuyButton);
  readonly visible = signal(true);
  readonly purchase = signal<PurchaseRequest>({ cart_id: 'c-1' });
  readonly disabled = signal(false);
  readonly created = vi.fn<(order: OrderOut) => void>();
  readonly rejected = vi.fn<(error: ApiError) => void>();
}

function setup() {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
      provideRouter([{ path: 'ordenes/:id', component: Detail }]),
    ],
  });
  const fixture = TestBed.createComponent(Screen);
  const host = fixture.nativeElement as HTMLElement;
  const http = TestBed.inject(HttpTestingController);
  const settle = async (ms = 0) => {
    await vi.advanceTimersByTimeAsync(ms);
    fixture.detectChanges();
  };
  fixture.detectChanges();
  return {
    screen: fixture.componentInstance,
    http,
    settle,
    button: () => host.querySelector('button'),
    label: () => host.querySelector('button')?.textContent.trim(),
    alert: () => host.querySelector('[role=alert]')?.textContent.trim(),
    status: () => host.querySelector('[role=status]')?.textContent.trim(),
    links: () => [...host.querySelectorAll('a')].map((link) => link.getAttribute('href')),
    toasts: () =>
      TestBed.inject(Toasts)
        .visible()
        .map(({ text }) => text),
    click: async () => {
      host.querySelector('button')?.click();
      await settle();
    },
    accept: async () => {
      http.expectOne(CHECKOUT).flush(ORDER, { status: 201, statusText: 'Created' });
      await settle();
    },
    fail: async (status: number, error: string, headers = {}) => {
      const body = { error, detail: 'Stock insuficiente para MUG-1' };
      http.expectOne(CHECKOUT).flush(body, { status, statusText: 'Error', headers });
      await settle();
    },
    /** Pierde todas las respuestas hasta que el panel deja de repetir. */
    exhaust: async () => {
      for (const pause of [1000, 2000, 4000, 0]) {
        http.expectOne(CHECKOUT).error(new ProgressEvent('error'));
        await settle(pause);
      }
    },
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
});

afterEach(() => {
  TestBed.inject(HttpTestingController).verify();
  vi.useRealTimers();
});

describe('BuyButton', () => {
  it('un doble clic envía una sola petición y abre el detalle de la orden', async () => {
    const { screen, button, label, status, click, accept } = setup();
    expect(label()).toBe('Comprar');

    button()?.focus();
    button()?.click();
    button()?.click(); // antes de que la pantalla se vuelva a dibujar
    await click();

    expect(label()).toBe('Procesando compra…');
    expect(button()?.getAttribute('aria-disabled')).toBe('true');
    expect(document.activeElement).toBe(button());
    await accept();
    expect(screen.created).toHaveBeenCalledExactlyOnceWith(ORDER);
    expect(TestBed.inject(Router).url).toBe('/ordenes/o-1');
    // Mientras se abre el detalle no hay botón: otro clic compraría de nuevo.
    expect(button()).toBeNull();
    expect(status()).toContain('Tu orden está creada');
  });

  it('un 409 de compra en curso no se muestra: repite y llega al detalle', async () => {
    const { label, alert, status, toasts, click, fail, accept, settle } = setup();

    await click();
    await fail(409, 'IdempotencyKeyInProgressError', { 'Retry-After': '1' });

    expect([label(), alert(), status(), toasts()]).toEqual(['Procesando compra…', '', '', []]);
    await settle(1000);
    await accept();
    expect(alert()).toBe('');
    expect(TestBed.inject(Router).url).toBe('/ordenes/o-1');
  });

  it('un 409 de compra en curso y después un rechazo muestra ese rechazo', async () => {
    const { screen, label, alert, click, fail, settle } = setup();

    await click();
    await fail(409, 'IdempotencyKeyInProgressError', { 'Retry-After': '1' });
    await settle(1000);
    await fail(409, 'InsufficientStockError');

    expect(alert()).toBe('Stock insuficiente para MUG-1');
    expect(label()).toBe('Comprar');
    expect(screen.rejected).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ code: 'InsufficientStockError' }),
    );
  });

  it('el rechazo se borra al comprar de nuevo y al cambiar los datos', async () => {
    const { screen, alert, click, fail, settle } = setup();

    await click();
    await fail(409, 'InsufficientStockError');
    await click();
    expect(alert()).toBe('');
    await fail(409, 'InsufficientStockError');
    expect(alert()).not.toBe('');
    screen.purchase.set({ cart_id: 'c-2' });
    await settle();
    expect(alert()).toBe('');
  });

  it('la pantalla borra el rechazo si cambia el mismo carrito', async () => {
    const { screen, alert, click, fail, settle } = setup();

    await click();
    await fail(409, 'InsufficientStockError');
    screen.button()?.dismiss();
    await settle();

    expect(alert()).toBe('');
  });

  it('un cambio de precio se avisa y lo resuelve el carrito', async () => {
    const { screen, alert, toasts, click, fail } = setup();

    await click();
    await fail(409, 'CartPriceChangedError');

    expect(toasts()).toEqual(['Algunos precios cambiaron. Revísalos antes de comprar']);
    expect(alert()).toBe('');
    expect(screen.rejected).toHaveBeenCalledOnce();
  });

  it('si la orden ya existía, enlaza la lista de órdenes', async () => {
    const log = vi.spyOn(console, 'error').mockReturnValue();
    const { links, click, fail } = setup();

    await click();
    await fail(422, 'IdempotencyKeyReusedError');

    expect(links()).toEqual(['/ordenes']);
    log.mockRestore();
  });

  it('sin respuesta lo dice sin alarmar, y "Reintentar" repite la misma compra', async () => {
    const { screen, http, button, label, alert, status, links, click, exhaust } = setup();

    await click();
    await exhaust();

    expect(alert()).toBe('');
    expect(status()).toContain(ANSWER);
    expect(links()).toEqual(['/ordenes']);
    expect(label()).toBe('Reintentar');
    screen.disabled.set(true); // la pantalla no puede impedir que se conozca el resultado
    await click();
    expect(button()?.disabled).toBe(false);
    expect(status()).toBe('');
    http.expectOne(CHECKOUT).flush(ORDER);
  });

  it('la pantalla puede impedir la compra', async () => {
    const { screen, button, click, settle } = setup();

    screen.disabled.set(true);
    await settle();
    await click();

    expect(button()?.disabled).toBe(true);
  });

  describe('salir y volver mientras se procesa sigue la misma compra, sin repetir el aviso', () => {
    async function comeBack() {
      const view = setup();
      await view.click();
      view.screen.visible.set(false);
      await view.settle();
      view.screen.visible.set(true);
      await view.settle();
      expect(view.label()).toBe('Procesando compra…');
      await view.click();
      return view;
    }

    it('creada', async () => {
      const { toasts, accept } = await comeBack();
      await accept();
      expect(TestBed.inject(Router).url).toBe('/ordenes/o-1');
      expect(toasts()).toEqual([]);
    });

    it('rechazada', async () => {
      const { alert, toasts, fail } = await comeBack();
      await fail(409, 'InsufficientStockError');
      expect(alert()).toBe('Stock insuficiente para MUG-1');
      expect(toasts()).toEqual([]);
    });
  });

  describe('si el cliente salió de la vista, el resultado se avisa sin moverlo', () => {
    async function leave() {
      const view = setup();
      await view.click();
      view.screen.visible.set(false);
      await view.settle();
      return view;
    }

    afterEach(() => {
      expect(TestBed.inject(Router).url).toBe('/');
    });

    it('creada', async () => {
      const { toasts, accept } = await leave();
      await accept();
      expect(toasts()).toEqual(['Tu compra está lista: revisa tus órdenes']);
    });

    it('rechazada', async () => {
      const { toasts, fail } = await leave();
      await fail(409, 'InsufficientStockError');
      expect(toasts()).toEqual(['No se hizo la compra. Stock insuficiente para MUG-1']);
    });

    it('ya había una orden con esa clave', async () => {
      const log = vi.spyOn(console, 'error').mockReturnValue();
      const { toasts, fail } = await leave();
      await fail(422, 'IdempotencyKeyReusedError');
      expect(toasts()).toEqual([
        'Ya se creó una orden con este envío; revisa tus órdenes antes de crear otra',
      ]);
      log.mockRestore();
    });

    it('sin respuesta', async () => {
      const { toasts, exhaust } = await leave();
      await exhaust();
      expect(toasts()).toEqual([ANSWER]);
    });
  });
});
