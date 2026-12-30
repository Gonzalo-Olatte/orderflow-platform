import { Component, computed, DestroyRef, inject, input, output, signal } from '@angular/core';
import { OrderOut, OrdersClient, Permissions, Store } from '@orderflow/api';
import { Dialog, Toasts } from '@orderflow/ui';
import { firstValueFrom, Observable } from 'rxjs';
import { OrderData } from './order-data';
import { Action, ACTIONS, backInStock, shortNumber, statusView, unitsOf } from './order-view';

/** Lo que confirma este diálogo: todo menos el pago. */
export type Confirmation = Exclude<Action, 'pay'>;

const SUBMIT: Readonly<Record<Confirmation, string>> = {
  cancel: 'Cancelar la orden',
  dispatch: 'Despachar',
  deliver: 'Marcar entregada',
  fail: 'Registrar',
  lost: 'Registrar pérdida',
  receive: 'Recibir devolución',
  retract: 'Pedir el retracto',
};

/** Confirma una acción sobre la orden y pide los datos que le falten. */
@Component({
  selector: 'of-order-dialog',
  imports: [Dialog],
  template: `
    <of-dialog [heading]="heading()" (closed)="closed.emit()">
      <span class="muted small">Orden {{ number(order()) }}</span>
      <form (submit)="confirm($event)">
        @switch (action()) {
          @case ('cancel') {
            <p>
              {{
                units() === 1
                  ? 'Vuelve al stock 1 unidad.'
                  : 'Vuelven al stock ' + units() + ' unidades.'
              }}
              @if (order().payment_ref) {
                Se solicitará el reembolso del pago.
              }
            </p>
            @if (permissions.can('orders:cancel')) {
              <label class="field">
                ¿Quién cancela?
                <select name="reason">
                  <option value="CUSTOMER">Cliente</option>
                  <option value="STORE">Tienda</option>
                </select>
              </label>
            }
          }
          @case ('dispatch') {
            @if (couriers().length > 0) {
              <label class="field">
                Courier
                <select name="courier">
                  @for (courier of couriers(); track courier) {
                    <option>{{ courier }}</option>
                  }
                </select>
              </label>
            } @else {
              <label class="field">
                Courier
                <input name="courier" required maxlength="80" />
              </label>
            }
            <label class="field">
              Número de seguimiento
              <input name="tracking" required maxlength="80" autocomplete="off" />
            </label>
          }
          @case ('deliver') {
            <p>El plazo de retracto del cliente corre desde mañana.</p>
          }
          @case ('fail') {
            <p>Úsalo solo si el courier ya no hará más intentos.</p>
            <label class="field">
              Motivo
              <select name="reason" #cause (change)="lost.set(cause.value === 'LOST')">
                <option value="UNREACHABLE">No se encontró al cliente</option>
                <option value="REFUSED">El cliente lo rechazó</option>
                <option value="LOST">El courier perdió el paquete</option>
              </select>
            </label>
            <p role="status">
              {{
                lost()
                  ? 'Se solicitará el reembolso.'
                  : 'El reembolso se solicita cuando el paquete vuelva a la bodega.'
              }}
            </p>
          }
          @case ('lost') {
            <p>El paquete se perdió en el viaje de vuelta. Se solicitará el reembolso.</p>
          }
          @case ('receive') {
            <p>
              La orden se marcará como devuelta y sus unidades vuelven al stock.
              {{
                order().delivery_failure_reason === 'LOST'
                  ? 'El reembolso ya se solicitó.'
                  : 'Se solicitará el reembolso.'
              }}
            </p>
          }
          @case ('retract') {
            <p>
              Debes devolver el producto. El reembolso se solicita cuando la bodega lo reciba y lo
              revise.
            </p>
          }
        }
        <div role="alert">
          @if (problem(); as problem) {
            <p class="notice bad">{{ problem }}</p>
          }
        </div>
        <div class="row">
          <button type="submit" class="primary" [attr.aria-disabled]="data.busy()">
            {{ data.busy() ? 'Guardando…' : submit() }}
          </button>
          <button type="button" (click)="closed.emit()">Volver</button>
        </div>
      </form>
    </of-dialog>
  `,
  styles: `
    form {
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
  `,
})
export class OrderDialog {
  private readonly client = inject(OrdersClient);
  private readonly store = inject(Store);
  private readonly toasts = inject(Toasts);
  protected readonly permissions = inject(Permissions);
  protected readonly data = inject(OrderData);
  private open = true;

  readonly order = input.required<OrderOut>();
  readonly action = input.required<Confirmation>();
  readonly closed = output();

  protected readonly number = shortNumber;
  protected readonly heading = computed(() => ACTIONS[this.action()].label);
  protected readonly submit = computed(() => SUBMIT[this.action()]);
  protected readonly units = computed(() => unitsOf(this.order()));
  /** Los de la tienda; vacía, admite cualquiera. */
  protected readonly couriers = computed(() => this.store.tenant()?.policies.couriers ?? []);
  protected readonly lost = signal(false);
  protected readonly problem = signal<string | null>(null);

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.open = false;
    });
  }

  protected async confirm(event: Event): Promise<void> {
    event.preventDefault();
    if (this.data.busy()) return;
    this.problem.set(null);
    const request = this.request(new FormData(event.target as HTMLFormElement));
    const cancelled = this.action() === 'cancel';
    const problem = await this.data.run(async () => {
      const order = await firstValueFrom(request);
      this.data.show(order);
      return cancelled
        ? `Orden cancelada: ${backInStock(unitsOf(order))}`
        : `Listo: ${statusView(order).label}`;
    });
    if (!this.open) {
      // Se cerró sin esperar la respuesta: el resultado no se puede perder.
      if (problem) this.toasts.show(problem.text);
    } else if (problem) this.problem.set(problem.text);
    else this.closed.emit();
  }

  private request(form: FormData): Observable<OrderOut> {
    const { order_id } = this.order();
    const field = (name: string) => form.get(name) as string;
    switch (this.action()) {
      case 'cancel':
        // Quien solo puede cancelar lo suyo no elige el motivo.
        return this.client.cancelOrder({
          order_id,
          body: { reason: form.has('reason') ? field('reason') : 'CUSTOMER' },
        });
      case 'dispatch':
        return this.client.dispatchOrder({
          order_id,
          body: { courier: field('courier'), tracking_number: field('tracking') },
        });
      case 'deliver':
        return this.client.deliverOrder({ order_id });
      case 'fail':
        return this.client.failDelivery({ order_id, body: { reason: field('reason') } });
      case 'lost':
        return this.client.failDelivery({ order_id, body: { reason: 'LOST' } });
      case 'receive':
        return this.client.receiveReturn({ order_id });
      case 'retract':
        return this.client.retractOrder({ order_id });
    }
  }
}
