import {
  Component,
  computed,
  DestroyRef,
  inject,
  input,
  linkedSignal,
  OnInit,
  output,
  signal,
} from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import {
  ApiError,
  OrderOut,
  PURCHASE_UNANSWERED,
  purchaseMessage,
  PurchaseRequest,
  PurchaseResult,
  Purchases,
} from '@orderflow/api';
import { Toasts } from './toasts';

/** El último botón que sigue cada envío: es el único que informa su resultado. */
const followers = new WeakMap<Promise<PurchaseResult>, BuyButton>();

/**
 * Compra un carrito o crea una orden, una sola vez aunque se pulse varias veces o falle la red, y abre su
 * detalle (docs/ui-spec.md §7.1). Muestra el mensaje de un rechazo; lo demás que cambie en la pantalla se
 * hace al recibir `rejected`. Cada compra lleva su propio botón: no se cambia `purchase` mientras se envía.
 */
@Component({
  selector: 'of-buy-button',
  imports: [RouterLink],
  template: `
    <div role="alert">
      @if (rejection(); as error) {
        <p class="notice bad">
          <span>{{ message(error) }}</span>
          @if (error.code === 'IdempotencyKeyReusedError') {
            <a routerLink="/ordenes">Ver mis órdenes</a>
          }
        </p>
      }
    </div>
    <div role="status">
      @if (order(); as order) {
        <p class="notice ok">
          <span>Tu orden está creada.</span>
          <a [routerLink]="['/ordenes', order.order_id]">Ver la orden</a>
        </p>
      } @else if (unanswered()) {
        <p class="notice info">
          <span>
            <b>{{ unansweredMessage }}.</b>
            Si no aparece, reinténtala: no se comprará dos veces.
          </span>
          <a routerLink="/ordenes">Ver mis órdenes</a>
        </p>
      }
    </div>
    @if (order() === null) {
      <button
        type="button"
        class="primary"
        [class.processing]="processing()"
        [attr.aria-disabled]="processing()"
        [disabled]="disabled() && open() === undefined"
        (click)="buy()"
      >
        {{ processing() ? 'Procesando compra…' : unanswered() ? 'Reintentar' : label() }}
      </button>
    }
  `,
  styles: `
    :host {
      display: block;
    }

    .notice {
      margin: 0 0 14px;
    }

    a {
      color: inherit;
      font-weight: 700;
    }

    button {
      width: 100%;
      min-height: 54px;
      font-size: 17px;
    }

    /* Bloqueado con aria-disabled y no con disabled: así no pierde el foco del teclado. */
    .processing {
      background: var(--soft);
      color: var(--muted);
      cursor: progress;
      filter: none;
    }
  `,
})
export class BuyButton implements OnInit {
  private readonly purchases = inject(Purchases);
  private readonly router = inject(Router);
  private readonly toasts = inject(Toasts);
  private alive = true;

  readonly purchase = input.required<PurchaseRequest>();
  readonly label = input('Comprar');
  /** Si todavía no se puede comprar. No impide reintentar una compra sin resultado. */
  readonly disabled = input(false);
  readonly created = output<OrderOut>();
  readonly rejected = output<ApiError>();

  /** La compra sin resultado, si la hay. Mientras tanto la pantalla no debe dejar editar los datos. */
  readonly open = computed(() => this.purchases.open(this.purchase()));
  protected readonly unanswered = computed(() => this.open()?.reply === null);
  protected readonly processing = computed(() => this.open() !== undefined && !this.unanswered());
  /** La orden creada: el botón no vuelve mientras se abre su detalle, o un clic más compraría otra. */
  protected readonly order = signal<OrderOut | null>(null);
  /** El último rechazo, hasta que se compre de nuevo, cambie `purchase` o se llame a `dismiss`. */
  protected readonly rejection = linkedSignal<PurchaseRequest, ApiError | null>({
    source: this.purchase,
    computation: () => null,
  });
  protected readonly message = purchaseMessage;
  protected readonly unansweredMessage = PURCHASE_UNANSWERED;

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.alive = false;
    });
  }

  ngOnInit(): void {
    const reply = this.open()?.reply;
    if (reply) void this.follow(reply);
  }

  /** Borra el rechazo. La pantalla lo llama si el cliente cambia el mismo carrito: ya puede no ser cierto. */
  dismiss(): void {
    this.rejection.set(null);
  }

  protected buy(): void {
    if (this.processing()) return;
    this.dismiss();
    void this.follow(this.purchases.send(this.purchase()));
  }

  /** Espera el resultado, también el de una compra enviada antes de salir y volver a la vista. */
  private async follow(reply: Promise<PurchaseResult>): Promise<void> {
    followers.set(reply, this);
    const result = await reply;
    if (followers.get(reply) !== this) return;
    if (!this.alive) {
      this.toasts.show(farewell(result));
    } else if (result.status === 'created') {
      this.order.set(result.order);
      this.created.emit(result.order);
      await this.router.navigate(['/ordenes', result.order.order_id]);
    } else if (result.status === 'rejected') {
      // El aviso de cada producto queda en el carrito: este mensaje solo invita a mirarlos.
      if (result.error.code === 'CartPriceChangedError') {
        this.toasts.show(purchaseMessage(result.error));
      } else {
        this.rejection.set(result.error);
      }
      this.rejected.emit(result.error);
    }
  }
}

/** Lo que se avisa si el cliente salió de la vista sin esperar el resultado. */
function farewell(result: PurchaseResult): string {
  switch (result.status) {
    case 'created':
      return 'Tu compra está lista: revisa tus órdenes';
    case 'rejected':
      return result.error.code === 'IdempotencyKeyReusedError'
        ? purchaseMessage(result.error)
        : `No se hizo la compra. ${purchaseMessage(result.error)}`;
    case 'unknown':
      return PURCHASE_UNANSWERED;
  }
}
