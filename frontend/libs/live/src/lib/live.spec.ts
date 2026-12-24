import { TestBed } from '@angular/core/testing';
import { CartUpdate, EventUpdate, Live, provideLive } from '@orderflow/live';
import { Observable, of, Subject, Subscription } from 'rxjs';

const ORDER = '5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10';
const RELOAD = { type: 'reload' };

type Sent = Record<string, unknown> & { type: string; id?: string };

/** El servidor visto desde el navegador: la prueba decide cuándo abre, responde y corta. */
class FakeSocket {
  static readonly OPEN = 1;
  static all: FakeSocket[] = [];
  static get last(): FakeSocket {
    const socket = FakeSocket.all.at(-1);
    if (!socket) throw new Error('Nadie abrió una conexión');
    return socket;
  }

  readyState = 0;
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((message: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  private readonly messages: Sent[] = [];

  constructor(readonly url: string) {
    FakeSocket.all.push(this);
  }

  send(text: string): void {
    this.messages.push(JSON.parse(text) as Sent);
  }

  close(): void {
    this.closed = true;
  }

  open(): this {
    this.readyState = FakeSocket.OPEN;
    this.onopen?.();
    return this;
  }

  /** Lo enviado desde la última vez, sin las señales de vida. */
  sent(): Sent[] {
    return this.messages.splice(0).filter(({ type }) => type !== 'ping' && type !== 'ack');
  }

  /** Lo enviado desde la última vez, solo los tipos. */
  sentTypes(): string[] {
    return this.messages.splice(0).map(({ type }) => type);
  }

  receive(message: object): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }

  /** Acepta todas las suscripciones enviadas. */
  accept(): Sent[] {
    const sent = this.sent();
    for (const { type, id } of sent)
      if (type === 'subscribe') this.receive({ type: 'subscribed', id });
    return sent;
  }

  cut(): void {
    this.onclose?.();
  }
}

const stockEvent = (event_id: string, occurred_at = '2026-12-24T12:00:00Z') => ({
  type: 'event',
  channel: 'stock',
  order_id: null,
  event: { event_id, event_type: 'StockAdjusted', aggregate_id: 'TSH-001', occurred_at },
});
const orderEvent = (event_id: string, order_id = ORDER) => ({
  type: 'event',
  channel: 'order',
  order_id,
  event: { event_id, event_type: 'OrderPaid', aggregate_id: order_id, occurred_at: 'x' },
});
const priceChanged = (event_id: string, sku: string) => ({
  type: 'price_changed',
  event_id,
  sku,
  occurred_at: '2026-12-24T12:30:00Z',
});
const stockChanged = (event_id: string, sku: string) => ({ type: 'stock_changed', event_id, sku });

let subscriptions: Subscription;

/** Sigue un canal como lo haría una vista y anota lo que recibe. */
function watch(updates: Observable<EventUpdate | CartUpdate>) {
  const received: unknown[] = [];
  const subscription = updates.subscribe((update) => received.push(update));
  subscriptions.add(subscription);
  return {
    /** Lo recibido desde la última vez. */
    received: () => received.splice(0),
    stop: () => {
      subscription.unsubscribe();
    },
  };
}

/** Conecta, sigue el stock y recibe el evento `e1`: hay desde dónde reanudar. */
function withCursor(live: Live) {
  const stock = watch(live.stock());
  FakeSocket.last.open().accept();
  FakeSocket.last.receive(stockEvent('e1'));
  stock.received();
  return stock;
}

/** Corta la conexión y abre la siguiente, sin variación en la espera. */
function reconnect(): FakeSocket {
  FakeSocket.last.cut();
  vi.advanceTimersByTime(1_000);
  return FakeSocket.last.open();
}

describe('Live', () => {
  let live: Live;
  let online: boolean;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeSocket);
    vi.spyOn(Math, 'random').mockReturnValue(0.5);
    online = true;
    vi.spyOn(navigator, 'onLine', 'get').mockImplementation(() => online);
    FakeSocket.all = [];
    subscriptions = new Subscription();
    TestBed.configureTestingModule({ providers: [provideLive('https://audit.test')] });
    live = TestBed.inject(Live);
  });

  afterEach(() => {
    subscriptions.unsubscribe();
    TestBed.resetTestingModule();
    expect(vi.getTimerCount()).toBe(0);
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  describe('suscripciones', () => {
    it('abre una sola conexión, con la primera suscripción', () => {
      expect(FakeSocket.all).toHaveLength(0);

      watch(live.stock());
      watch(live.order(ORDER));
      live.start();

      expect(FakeSocket.all).toHaveLength(1);
      expect(FakeSocket.last.url).toBe('wss://audit.test/ws');
      expect(FakeSocket.last.open().sent()).toEqual([
        { type: 'subscribe', id: '1', channel: 'stock' },
        { type: 'subscribe', id: '2', channel: 'order', order_id: ORDER },
      ]);
    });

    it('pide leer por REST cuando la suscripción queda activa y luego entrega los eventos', () => {
      const stock = watch(live.stock());
      const order = watch(live.order(ORDER));
      const socket = FakeSocket.last.open();
      expect(stock.received()).toEqual([]);

      socket.accept();
      socket.receive(stockEvent('e1'));
      socket.receive(orderEvent('e2'));
      socket.receive(orderEvent('e3', 'otra-orden'));

      expect(stock.received()).toEqual([RELOAD, stockEvent('e1')]);
      expect(order.received()).toEqual([RELOAD, orderEvent('e2')]);
    });

    it('dos vistas de lo mismo comparten la suscripción hasta que se va la última', () => {
      const first = watch(live.order(ORDER));
      const socket = FakeSocket.last.open();
      socket.accept();

      const second = watch(live.order(ORDER.replaceAll('-', '').toUpperCase()));
      expect(socket.sent()).toEqual([]);
      first.stop();
      expect(socket.sent()).toEqual([]);
      socket.receive(orderEvent('e1'));
      // La suscripción ya estaba activa: lo que la vista lea ahora por REST está al día.
      expect(second.received()).toEqual([orderEvent('e1')]);

      second.stop();
      expect(socket.sent()).toEqual([{ type: 'unsubscribe', channel: 'order', order_id: ORDER }]);
    });

    it('ignora la confirmación de algo que ya no se sigue', () => {
      const stock = watch(live.stock());
      const socket = FakeSocket.last.open();
      stock.stop();
      const [subscribe, unsubscribe] = socket.sent();
      expect(unsubscribe).toEqual({ type: 'unsubscribe', channel: 'stock' });

      const again = watch(live.stock());
      socket.receive({ type: 'subscribed', id: subscribe?.id });
      socket.receive({ type: 'unsubscribed', id: null });
      expect(again.received()).toEqual([]);

      socket.accept();
      expect(again.received()).toEqual([RELOAD]);
    });

    it('una confirmación repetida no vuelve a pedir la lectura', () => {
      const stock = watch(live.stock());
      const [subscribe] = FakeSocket.last.open().accept();
      FakeSocket.last.receive({ type: 'subscribed', id: subscribe?.id });
      expect(stock.received()).toEqual([RELOAD]);
    });

    it('una vista puede dejar de seguir al recibir un aviso', () => {
      const socket = (live.start(), FakeSocket.last.open());
      const received: string[] = [];
      const subscription = live.stock().subscribe(({ type }) => {
        received.push(type);
        if (type === 'event') subscription.unsubscribe();
      });
      socket.accept();
      socket.receive(stockEvent('e1'));
      socket.receive(stockEvent('e2'));

      expect(received).toEqual(['reload', 'event']);
    });
  });

  describe('carrito', () => {
    it('envía la lista completa cada vez que cambia y la quita al vaciarse', () => {
      const skus = new Subject<string[]>();
      const cart = watch(live.cart(skus));
      const socket = FakeSocket.last.open();
      expect(socket.sent()).toEqual([]);

      skus.next([' tsh-001', 'MUG-002']);
      expect(socket.accept()).toMatchObject([{ channel: 'cart', skus: ['MUG-002', 'TSH-001'] }]);
      expect(cart.received()).toEqual([RELOAD]);

      skus.next(['TSH-001', 'MUG-002']);
      expect(socket.sent()).toEqual([]);

      // Quitar un producto no deja nada por leer; agregarlo sí.
      skus.next(['TSH-001']);
      expect(socket.accept()).toMatchObject([{ type: 'subscribe', skus: ['TSH-001'] }]);
      expect(cart.received()).toEqual([]);
      skus.next(['TSH-001', 'CAP-003']);
      expect(socket.accept()).toMatchObject([{ skus: ['CAP-003', 'TSH-001'] }]);
      expect(cart.received()).toEqual([RELOAD]);

      skus.next([]);
      expect(socket.sent()).toEqual([{ type: 'unsubscribe', channel: 'cart' }]);
    });

    it('entrega a cada vista solo los avisos de sus productos', () => {
      const one = watch(
        live.cart(
          new Observable((s) => {
            s.next(['TSH-001']);
          }),
        ),
      );
      const two = watch(
        live.cart(
          new Observable((s) => {
            s.next(['MUG-002']);
          }),
        ),
      );
      const socket = FakeSocket.last.open();
      expect(socket.accept()).toMatchObject([{ skus: ['MUG-002', 'TSH-001'] }]);

      socket.receive(priceChanged('e1', 'TSH-001'));
      socket.receive(stockChanged('e2', 'MUG-002'));

      expect(one.received()).toEqual([RELOAD, priceChanged('e1', 'TSH-001')]);
      expect(two.received()).toEqual([RELOAD, stockChanged('e2', 'MUG-002')]);
    });

    it('si un producto sale y vuelve antes de la respuesta, se lee por REST', () => {
      const skus = new Subject<string[]>();
      const cart = watch(live.cart(skus));
      const other = watch(live.cart(of(['CAP-003'])));
      const socket = FakeSocket.last.open();
      skus.next(['TSH-001']);
      socket.accept();
      cart.received();
      other.received();

      skus.next([]);
      skus.next(['TSH-001']);
      expect(socket.accept()).toMatchObject([
        { skus: ['CAP-003'] },
        { skus: ['CAP-003', 'TSH-001'] },
      ]);
      expect(cart.received()).toEqual([RELOAD]);
      expect(other.received()).toEqual([]);
    });

    it('si se acepta un cambio y se rechaza el siguiente, vale el aceptado', () => {
      const skus = new Subject<string[]>();
      watch(live.cart(skus));
      const socket = FakeSocket.last.open();
      skus.next(['TSH-001']);
      socket.accept();

      skus.next(['MUG-002']);
      skus.next(['?']);
      const [accepted, rejected] = socket.sent();
      socket.receive({ type: 'subscribed', id: accepted?.id });
      socket.receive({ type: 'error', id: rejected?.id, code: 'invalid_message' });

      skus.next(['TSH-001']);
      expect(socket.sent()).toMatchObject([{ type: 'subscribe', skus: ['TSH-001'] }]);
    });

    it('el rechazo de una lista que ya se reemplazó no cambia nada', () => {
      const skus = new Subject<string[]>();
      const cart = watch(live.cart(skus));
      const socket = FakeSocket.last.open();
      skus.next(['?']);
      skus.next(['TSH-001']);
      const [rejected, accepted] = socket.sent();
      socket.receive({ type: 'error', id: rejected?.id, code: 'invalid_message' });
      expect(cart.received()).toEqual([]);
      socket.receive({ type: 'subscribed', id: accepted?.id });
      expect(cart.received()).toEqual([RELOAD]);
    });

    it('si se rechaza un cambio, siguen los avisos de la lista anterior', () => {
      const skus = new Subject<string[]>();
      const cart = watch(live.cart(skus));
      const socket = FakeSocket.last.open();
      skus.next(['TSH-001']);
      socket.accept();
      cart.received();

      skus.next(['TSH-001', '?']);
      socket.receive({ type: 'error', id: socket.sent()[0]?.id, code: 'invalid_message' });
      socket.receive(priceChanged('e1', 'TSH-001'));
      expect(cart.received()).toEqual([
        { type: 'unavailable', code: 'invalid_message' },
        priceChanged('e1', 'TSH-001'),
      ]);

      skus.next([]);
      expect(socket.sent()).toEqual([{ type: 'unsubscribe', channel: 'cart' }]);
    });
  });

  describe('suscripción rechazada', () => {
    const reject = (code: string) => {
      const socket = FakeSocket.last;
      const [subscribe] = socket.sent();
      expect(subscribe).toMatchObject({ type: 'subscribe', order_id: ORDER });
      socket.receive({ type: 'error', id: subscribe?.id, code });
    };

    it('reintenta una orden que la auditoría aún no conoce a los 1, 2 y 4 s', () => {
      const order = watch(live.order(ORDER));
      FakeSocket.last.open();
      for (const seconds of [1, 2, 4]) {
        reject('order_not_found');
        vi.advanceTimersByTime(seconds * 1_000 - 1);
        expect(FakeSocket.last.sent()).toEqual([]);
        vi.advanceTimersByTime(1);
      }
      expect(order.received()).toEqual([]);
      reject('order_not_found');
      expect(order.received()).toEqual([{ type: 'unavailable', code: 'order_not_found' }]);

      // "Reintentar": la vista se suscribe de nuevo.
      order.stop();
      const again = watch(live.order(ORDER));
      reject('order_not_found');
      vi.advanceTimersByTime(1_000);
      FakeSocket.last.accept();
      expect(again.received()).toEqual([RELOAD]);
    });

    it('con la auditoría caída no se rinde, y espera hasta 30 s', () => {
      const order = watch(live.order(ORDER));
      FakeSocket.last.open();
      for (const seconds of [1, 2, 4, 8, 16, 30, 30]) {
        reject('store_unavailable');
        // El servidor sigue vivo: responde los ping mientras tanto.
        for (let second = 0; second < seconds; second += 1) {
          expect(FakeSocket.last.sent()).toEqual([]);
          FakeSocket.last.receive({ type: 'pong' });
          vi.advanceTimersByTime(1_000);
        }
      }
      expect(FakeSocket.last.accept()).toHaveLength(1);
      expect(order.received()).toEqual([RELOAD]);
    });

    it('las fallas de la auditoría no gastan los reintentos de una orden que aún no llega', () => {
      const order = watch(live.order(ORDER));
      FakeSocket.last.open();
      for (const seconds of [1, 2, 4]) {
        reject('store_unavailable');
        vi.advanceTimersByTime(seconds * 1_000);
      }
      for (const seconds of [1, 2, 4]) {
        reject('order_not_found');
        vi.advanceTimersByTime(seconds * 1_000);
      }
      FakeSocket.last.accept();
      expect(order.received()).toEqual([RELOAD]);
    });

    it('si la vista se va, no reintenta', () => {
      const order = watch(live.order(ORDER));
      FakeSocket.last.open();
      reject('order_not_found');
      order.stop();
      vi.advanceTimersByTime(1_000);
      expect(FakeSocket.last.sent()).toEqual([]);
    });

    it('si la conexión se corta mientras espera, la orden va en el resume', () => {
      withCursor(live);
      watch(live.order(ORDER));
      reject('order_not_found');

      const socket = reconnect();
      expect(socket.sent()).toMatchObject([
        { type: 'resume', subscriptions: [{ channel: 'stock' }, { order_id: ORDER }] },
      ]);
      vi.advanceTimersByTime(1_000);
      expect(socket.sent()).toEqual([]);
    });

    it('un error que no responde a una suscripción no cambia nada', () => {
      const stock = withCursor(live);
      FakeSocket.last.receive({ type: 'error', id: null, code: 'invalid_message' });
      FakeSocket.last.receive(stockEvent('e2'));
      expect(stock.received()).toEqual([stockEvent('e2')]);
    });

    it('un pedido inválido no se repite ni al reconectar', () => {
      withCursor(live);
      const order = watch(live.order(ORDER));
      reject('invalid_message');
      expect(order.received()).toEqual([{ type: 'unavailable', code: 'invalid_message' }]);

      expect(reconnect().sent()).toMatchObject([
        { type: 'resume', subscriptions: [{ channel: 'stock' }] },
      ]);
    });
  });

  describe('reanudación', () => {
    it('reanuda con un solo resume desde el último evento, sin volver a leer por REST', () => {
      const stock = withCursor(live);
      const order = watch(live.order(ORDER));
      FakeSocket.last.accept();
      order.received();

      const socket = reconnect();
      const [resume, ...others] = socket.sent();
      expect(others).toEqual([]);
      expect(resume).toEqual({
        type: 'resume',
        id: resume?.id,
        event_id: 'e1',
        channel: 'stock',
        subscriptions: [{ channel: 'stock' }, { channel: 'order', order_id: ORDER }],
      });
      socket.receive({ type: 'resumed', id: resume?.id, complete: true, replayed: 1, failed: [] });
      socket.receive(orderEvent('e2'));

      expect(stock.received()).toEqual([]);
      expect(order.received()).toEqual([orderEvent('e2')]);
    });

    it.each([
      ['order', orderEvent('e2')],
      ['cart', priceChanged('e2', 'TSH-001')],
      ['cart', stockChanged('e2', 'TSH-001')],
    ])('dice por qué canal llegó el último evento: %s', (channel, message) => {
      withCursor(live);
      FakeSocket.last.receive(message);

      expect(reconnect().sent()).toMatchObject([{ type: 'resume', event_id: 'e2', channel }]);
    });

    it('si el servidor no puede ponerla al día, todas las vistas leen por REST', () => {
      const stock = withCursor(live);
      const socket = reconnect();
      socket.receive({ type: 'resumed', id: socket.sent()[0]?.id, complete: false, failed: [] });

      expect(stock.received()).toEqual([RELOAD]);
    });

    it('lo que se empezó a seguir durante el corte también se lee por REST', () => {
      const stock = withCursor(live);
      FakeSocket.last.cut();
      const order = watch(live.order(ORDER));
      vi.advanceTimersByTime(1_000);
      const socket = FakeSocket.last.open();
      socket.receive({ type: 'resumed', id: socket.sent()[0]?.id, complete: true, failed: [] });

      expect(stock.received()).toEqual([]);
      expect(order.received()).toEqual([RELOAD]);
    });

    it('reintenta con subscribe las órdenes que no se restauraron', () => {
      const stock = withCursor(live);
      const order = watch(live.order(ORDER));
      FakeSocket.last.accept();
      order.received();
      const socket = reconnect();
      const failed = [{ channel: 'order', order_id: ORDER, code: 'store_unavailable' }];
      socket.receive({ type: 'resumed', id: socket.sent()[0]?.id, complete: true, failed });

      expect(socket.sent()).toEqual([]);
      vi.advanceTimersByTime(1_000);
      expect(socket.accept()).toMatchObject([{ type: 'subscribe', order_id: ORDER }]);
      expect(order.received()).toEqual([RELOAD]);
      expect(stock.received()).toEqual([]);
    });

    it('una vista puede dejar otro canal mientras se atiende la reanudación', () => {
      withCursor(live);
      const order = watch(live.order(ORDER));
      watch(
        new Observable((subscriber) =>
          live.stock().subscribe((update) => {
            if (update.type === 'reload') order.stop();
            subscriber.next(update);
          }),
        ),
      );
      const socket = reconnect();
      const [resume] = socket.sent();
      socket.receive({ type: 'resumed', id: resume?.id, complete: false, failed: [] });
      expect(socket.sent()).toMatchObject([{ type: 'unsubscribe', order_id: ORDER }]);

      const again = watch(live.order(ORDER));
      expect(again.received()).toEqual([]);
      socket.accept();
      expect(again.received()).toEqual([RELOAD]);
    });

    it('si se rechaza el resume, se suscribe a todo de nuevo', () => {
      const stock = withCursor(live);
      const socket = reconnect();
      socket.receive({ type: 'error', id: socket.sent()[0]?.id, code: 'message_too_large' });

      expect(socket.accept()).toMatchObject([{ type: 'subscribe', channel: 'stock' }]);
      expect(stock.received()).toEqual([RELOAD]);
    });

    it('si se rechaza el resume, no olvida el carrito que cambió después de enviarlo', () => {
      withCursor(live);
      const skus = new Subject<string[]>();
      const cart = watch(live.cart(skus));
      skus.next(['?']);
      const socket = reconnect();
      skus.next(['MUG-002']);
      skus.next(['?', 'MUG-002']);
      const [resume, accepted, rejected] = socket.sent();
      socket.receive({ type: 'error', id: resume?.id, code: 'invalid_message' });
      expect(socket.sent()).toMatchObject([{ type: 'subscribe', channel: 'stock' }]);
      socket.receive({ type: 'subscribed', id: accepted?.id });
      socket.receive({ type: 'error', id: rejected?.id, code: 'invalid_message' });

      // El servidor quedó con la lista aceptada: hay que quitarla.
      cart.stop();
      expect(socket.sent()).toEqual([{ type: 'unsubscribe', channel: 'cart' }]);
    });

    it('sin un evento desde donde reanudar, se suscribe y lee por REST', () => {
      const stock = watch(live.stock());
      FakeSocket.last.open().accept();
      stock.received();

      expect(reconnect().accept()).toMatchObject([{ type: 'subscribe', channel: 'stock' }]);
      expect(stock.received()).toEqual([RELOAD]);
    });

    it('con más de 50 suscripciones no usa resume, que las rechazaría', () => {
      withCursor(live);
      for (let index = 0; index < 50; index += 1) watch(live.order(`orden-${String(index)}`));
      FakeSocket.last.accept();

      expect(
        new Set(
          reconnect()
            .sent()
            .map(({ type }) => type),
        ),
      ).toEqual(new Set(['subscribe']));
    });
  });

  describe('estado de la conexión', () => {
    it('está en vivo cuando el servidor responde, no al abrir el socket', () => {
      live.start();
      expect(live.state()).toBe('reconnecting');
      FakeSocket.last.open();
      expect(live.state()).toBe('reconnecting');
      FakeSocket.last.receive({ type: 'pong' });
      expect(live.state()).toBe('connected');
    });

    it('guarda la hora del último evento, de cualquier canal', () => {
      withCursor(live);
      expect(live.lastEventAt()).toBe('2026-12-24T12:00:00Z');
      FakeSocket.last.receive(priceChanged('e2', 'TSH-001'));
      expect(live.lastEventAt()).toBe('2026-12-24T12:30:00Z');
    });

    it('envía ping cada 15 s y confirma el último evento una sola vez', () => {
      withCursor(live);
      const socket = FakeSocket.last;
      expect(socket.sentTypes()).toEqual([]);
      vi.advanceTimersByTime(15_000);
      expect(socket.sentTypes()).toEqual(['ack', 'ping']);
      socket.receive({ type: 'pong' });
      vi.advanceTimersByTime(15_000);
      expect(socket.sentTypes()).toEqual(['ping']);
    });

    it('sin respuesta al ping en 10 s, reconecta', () => {
      withCursor(live);
      const socket = FakeSocket.last;
      vi.advanceTimersByTime(15_000 + 9_999);
      expect(live.state()).toBe('connected');
      vi.advanceTimersByTime(1);

      expect(live.state()).toBe('reconnecting');
      expect(socket.closed).toBe(true);
      vi.advanceTimersByTime(1_000);
      expect(FakeSocket.all).toHaveLength(2);
    });

    it('un intento que no termina de abrir en 10 s cuenta como fallido', () => {
      live.start();
      vi.advanceTimersByTime(10_000);
      expect(FakeSocket.last.closed).toBe(true);
      vi.advanceTimersByTime(1_000);
      expect(FakeSocket.all).toHaveLength(2);
    });

    it('reintenta a los 1, 2, 4, 8, 16 y 30 s; después queda sin conexión y sigue probando', () => {
      const stock = withCursor(live);
      for (const seconds of [1, 2, 4, 8, 16, 30]) {
        FakeSocket.last.cut();
        expect(live.state()).toBe('reconnecting');
        const attempts = FakeSocket.all.length;
        vi.advanceTimersByTime(seconds * 1_000 - 1);
        expect(FakeSocket.all).toHaveLength(attempts);
        vi.advanceTimersByTime(1);
        expect(FakeSocket.all).toHaveLength(attempts + 1);
      }
      FakeSocket.last.cut();
      expect(live.state()).toBe('offline');
      vi.advanceTimersByTime(30_000);

      // Al volver desde "Sin conexión" las vistas leen por REST aunque la reanudación sea completa.
      const socket = FakeSocket.last.open();
      expect(live.state()).toBe('offline');
      socket.receive({ type: 'resumed', id: socket.sent()[0]?.id, complete: true, failed: [] });
      expect(live.state()).toBe('connected');
      expect(stock.received()).toEqual([RELOAD]);

      vi.advanceTimersByTime(15_000);
      FakeSocket.last.cut();
      expect(live.state()).toBe('reconnecting');
    });

    it('si el servidor responde y corta enseguida, la espera crece hasta que una conexión dura', () => {
      live.start();
      for (const seconds of [1, 2, 4]) {
        FakeSocket.last.open().receive({ type: 'pong' });
        FakeSocket.last.cut();
        const attempts = FakeSocket.all.length;
        vi.advanceTimersByTime(seconds * 1_000 - 1);
        expect(FakeSocket.all).toHaveLength(attempts);
        vi.advanceTimersByTime(1);
        expect(FakeSocket.all).toHaveLength(attempts + 1);
      }

      FakeSocket.last.open().receive({ type: 'pong' });
      vi.advanceTimersByTime(15_000);
      reconnect();
      expect(FakeSocket.all).toHaveLength(5);
    });

    it.each([
      [0, 800],
      [1, 1_200],
    ])('la espera varía hasta un 20 %% (azar %d)', (random, delay) => {
      vi.mocked(Math.random).mockReturnValue(random);
      live.start();
      FakeSocket.last.cut();
      vi.advanceTimersByTime(delay - 1);
      expect(FakeSocket.all).toHaveLength(1);
      vi.advanceTimersByTime(1);
      expect(FakeSocket.all).toHaveLength(2);
    });

    it('"Reintentar ahora" no espera, y con un intento en curso no abre otro', () => {
      live.retryNow();
      expect(FakeSocket.all).toHaveLength(1);
      FakeSocket.last.cut();
      live.retryNow();
      live.retryNow();
      expect(FakeSocket.all).toHaveLength(2);
      vi.advanceTimersByTime(1_000);
      expect(FakeSocket.all).toHaveLength(2);
    });

    it('sigue la red del navegador', () => {
      withCursor(live);
      online = false;
      window.dispatchEvent(new Event('offline'));
      expect(live.state()).toBe('offline');

      online = true;
      window.dispatchEvent(new Event('online'));
      expect(FakeSocket.all).toHaveLength(2);
      FakeSocket.last.open().receive({ type: 'pong' });
      expect(live.state()).toBe('connected');
    });

    it('al volver a la pestaña comprueba que la conexión siga viva', () => {
      withCursor(live);
      const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
      document.dispatchEvent(new Event('visibilitychange'));
      expect(FakeSocket.last.sentTypes()).toEqual([]);

      hidden.mockReturnValue(false);
      document.dispatchEvent(new Event('visibilitychange'));
      expect(FakeSocket.last.sentTypes()).toEqual(['ack', 'ping']);
    });

    it('la red y la pestaña no abren una conexión que nadie pidió', () => {
      window.dispatchEvent(new Event('offline'));
      window.dispatchEvent(new Event('online'));
      expect(FakeSocket.all).toHaveLength(0);
    });
  });
});
