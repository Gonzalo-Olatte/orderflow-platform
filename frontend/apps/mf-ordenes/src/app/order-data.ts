import { computed, inject, Injectable, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ApiError, generalMessage, OrderOut, OrdersClient, Store } from '@orderflow/api';
import { Live } from '@orderflow/live';
import { Toasts } from '@orderflow/ui';
import {
  catchError,
  EMPTY,
  filter,
  firstValueFrom,
  fromEvent,
  interval,
  Subject,
  switchMap,
  timer,
} from 'rxjs';
import { OrderList } from './order-list';
import { lastRetractDay, shortNumber, statusView } from './order-view';

/** Cada cuánto se relee una orden que está por cambiar sola: un pago en curso o un plazo cumplido. */
export const POLL_MS = 5_000;
/** Una orden recién creada tarda en llegar a audit-catalog: esperas antes de volver a seguirla. */
export const FOLLOW_AGAIN_MS = [1_000, 2_000, 4_000];

const EXPIRED = 'Se acabó el tiempo para pagar. No se te cobró nada';
const NOT_PAYABLE = 'La orden ya no se puede pagar. No se te cobró nada';

/** Rechazos que cierran el diálogo: la orden cambió y se vuelve a leer. */
const OUTDATED: Readonly<Record<string, string>> = {
  InvalidOrderTransitionError: 'La orden cambió mientras la veías',
  PaymentInProgressError: 'Estamos confirmando un pago de esta orden. Espera unos segundos',
  PaymentConflictError: 'Este pago no corresponde a la orden o ya fue registrado',
  PaymentNotCompletedError: 'No se completó el pago y no se cobró nada. Vuelve a pagar',
};

/** Por qué no se pudo completar una acción. El diálogo sigue abierto y lo muestra. */
export interface Problem {
  readonly text: string;
  /** `false` si repetirla no sirve. */
  readonly retry: boolean;
}

/** Una orden al día: la lee, sigue sus cambios en vivo y hace sus acciones. */
@Injectable()
export class OrderData {
  private readonly client = inject(OrdersClient);
  private readonly live = inject(Live);
  private readonly list = inject(OrderList);
  private readonly store = inject(Store);
  private readonly toasts = inject(Toasts);
  private readonly reads = new Subject<void>();
  private readonly follows = new Subject<number>();
  private id = '';
  private reading = false;
  /** Cuántas veces seguidas se volvió a pedir seguir la orden. */
  private followed = 0;

  /** La orden y el momento en que se leyó, con el reloj que no depende de la hora del equipo. */
  private readonly current = signal<{ order: OrderOut; at: number } | null>(null);
  private readonly now = signal(0);
  private readonly currentFailure = signal<string | null>(null);
  private readonly stoppedLive = signal(false);
  private readonly working = signal(false);

  readonly order = computed(() => this.current()?.order ?? null);
  /** Lo que queda para pagar, contado desde la última lectura; `null` si la orden no espera un pago. */
  readonly secondsLeft = computed(() => {
    const current = this.current();
    const left = current?.order.seconds_left ?? null;
    if (current === null || left === null) return null;
    return Math.max(0, left - Math.floor((this.now() - current.at) / 1_000));
  });
  readonly failure = this.currentFailure.asReadonly();
  /** Los cambios de la orden no llegan solos. */
  readonly liveStopped = this.stoppedLive.asReadonly();
  readonly busy = this.working.asReadonly();

  constructor() {
    this.reads
      .pipe(
        switchMap(() => {
          this.reading = true;
          this.currentFailure.set(null);
          return this.client.getOrder({ order_id: this.id }).pipe(
            catchError((error: ApiError) => {
              this.reading = false;
              this.currentFailure.set(readFailure(error));
              return EMPTY;
            }),
          );
        }),
        takeUntilDestroyed(),
      )
      .subscribe((order) => {
        this.reading = false;
        const before = this.order();
        this.show(order);
        const { label } = statusView(order);
        // Lo que hizo esta persona ya tiene su propio aviso.
        if (before && statusView(before).label !== label && !this.busy())
          this.toasts.show(`Orden ${shortNumber(order)}: ${label}`);
      });

    this.follows
      .pipe(
        switchMap((wait) => timer(wait)),
        switchMap(() => this.live.order(this.id)),
        takeUntilDestroyed(),
      )
      .subscribe((update) => {
        if (update.type !== 'unavailable') {
          this.followed = 0;
          this.stoppedLive.set(false);
          this.load();
          return;
        }
        const wait = FOLLOW_AGAIN_MS[this.followed++];
        if (wait === undefined) this.stoppedLive.set(true);
        else this.follows.next(wait);
      });

    interval(1_000)
      .pipe(takeUntilDestroyed())
      .subscribe(() => {
        this.now.set(performance.now());
      });
    interval(POLL_MS)
      .pipe(
        filter(() => !this.reading && !this.busy()),
        filter(() => this.secondsLeft() === 0 || this.order()?.payment_in_progress === true),
        takeUntilDestroyed(),
      )
      .subscribe(() => {
        this.load();
      });
    // Con el equipo suspendido el reloj se detiene: al volver a la pestaña se retoma el del servidor.
    fromEvent(document, 'visibilitychange')
      .pipe(
        filter(() => !document.hidden),
        takeUntilDestroyed(),
      )
      .subscribe(() => {
        this.load();
      });
  }

  /** `known` es la orden de la lista, que se muestra mientras llega la actual. */
  start(id: string, known: OrderOut | undefined): void {
    this.id = id;
    // Sin su cuenta regresiva: se calculó al leer la lista, hace un rato.
    if (known) this.current.set({ order: { ...known, seconds_left: null }, at: 0 });
    this.load();
    this.follows.next(0);
  }

  load(): void {
    this.reads.next();
  }

  /** Vuelve a pedir los cambios en vivo después de un rechazo. */
  follow(): void {
    this.followed = 0;
    this.stoppedLive.set(false);
    this.follows.next(0);
  }

  show(order: OrderOut): void {
    const at = performance.now();
    this.now.set(at);
    this.current.set({ order, at });
    this.list.update(order);
  }

  /**
   * Hace una acción y muestra el aviso que entrega, si lo hay. Devuelve `null` si terminó, también si la
   * orden ya había cambiado y no se pudo hacer; si no, el problema.
   */
  async run(step: () => Promise<string | null>): Promise<Problem | null> {
    this.working.set(true);
    try {
      const notice = await step();
      if (notice !== null) this.toasts.show(notice);
      return null;
    } catch (reason) {
      const error = reason as ApiError;
      const outdated = this.outdated(error);
      if (outdated === null) return problemOf(error);
      this.toasts.show(outdated);
      return null;
    } finally {
      this.working.set(false);
      this.load();
    }
  }

  /** Por qué no se cobró, después de un rechazo porque la orden ya no espera su pago. */
  async whyNotPayable(): Promise<string> {
    const order = await firstValueFrom(
      this.client.getOrder({ order_id: this.id }).pipe(catchError(() => [null])),
    );
    const expired =
      order?.status === 'PENDING_PAYMENT' || order?.cancel_reason === 'PAYMENT_EXPIRED';
    return expired ? EXPIRED : NOT_PAYABLE;
  }

  private outdated({ code }: ApiError): string | null {
    const order = this.order();
    if (code === 'RetractPeriodExpiredError' && order)
      return `El plazo de retracto venció el ${lastRetractDay(order, this.store)}`;
    return OUTDATED[code ?? ''] ?? null;
  }
}

/** Una dirección que no es un número de orden responde 422; una orden que no existe, 404. */
function readFailure(error: ApiError): string {
  return error.status === 404 || error.status === 422
    ? 'No encontramos la orden'
    : generalMessage(error);
}

function problemOf(error: ApiError): Problem {
  switch (error.code) {
    case 'PaymentMismatchError':
      return {
        text: 'No pudimos confirmar tu pago. Lo estamos revisando; no vuelvas a pagar',
        retry: false,
      };
    case 'PaymentGatewayUnavailableError':
      return {
        text: 'La pasarela no responde. Intenta de nuevo en unos segundos',
        retry: true,
      };
    case 'InvalidRequestError':
      return { text: generalMessage(error), retry: true };
  }
  const explained = error.status === 422 ? error.detail : null;
  return { text: explained ?? generalMessage(error), retry: true };
}
