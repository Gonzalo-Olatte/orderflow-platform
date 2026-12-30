import { Component, DestroyRef, inject, input, OnInit, output, signal } from '@angular/core';
import {
  AnswerIn,
  ApiError,
  OrderOut,
  OrdersClient,
  PaymentTransactionOut,
  Store,
} from '@orderflow/api';
import { Dialog, Toasts } from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';
import { OrderData, Problem } from './order-data';
import { shortNumber } from './order-view';

/**
 * La pasarela simulada: crea la transacción, envía la elección del cliente y la confirma. "Reintentar" usa
 * la misma transacción y la misma elección, así que nunca cobra dos veces.
 */
@Component({
  selector: 'of-payment-dialog',
  imports: [Dialog],
  template: `
    <of-dialog heading="Pasarela de pago de prueba" (closed)="closed.emit()">
      <span class="muted small">Orden {{ number(order()) }}</span>
      @if (transaction(); as transaction) {
        <p>
          Monto a pagar
          <strong class="figure">{{
            store.money(transaction.amount, transaction.currency)
          }}</strong>
        </p>
      }
      <p role="status">
        @if (data.busy()) {
          {{ transaction() ? 'Confirmando el pago…' : 'Conectando con la pasarela…' }}
        }
      </p>
      <div role="alert">
        @if (problem(); as problem) {
          <p class="notice bad">{{ problem.text }}</p>
        }
      </div>
      <div class="row">
        @if (problem(); as problem) {
          @if (problem.retry) {
            <button type="button" class="primary" (click)="retry()">Reintentar</button>
          }
        } @else if (transaction(); as transaction) {
          <button
            type="button"
            class="primary"
            [attr.aria-disabled]="data.busy()"
            (click)="choose(transaction.token, true)"
          >
            Aprobar pago
          </button>
          <button
            type="button"
            [attr.aria-disabled]="data.busy()"
            (click)="choose(transaction.token, false)"
          >
            Rechazar pago
          </button>
        }
        <button type="button" (click)="closed.emit()">Volver</button>
      </div>
    </of-dialog>
  `,
  styles: `
    strong {
      display: block;
      font-size: 46px;
    }
  `,
})
export class PaymentDialog implements OnInit {
  private readonly client = inject(OrdersClient);
  private readonly toasts = inject(Toasts);
  protected readonly store = inject(Store);
  protected readonly data = inject(OrderData);
  protected readonly number = shortNumber;
  private open = true;

  readonly order = input.required<OrderOut>();
  readonly closed = output();

  protected readonly transaction = signal<PaymentTransactionOut | null>(null);
  /** Lo que eligió el cliente. Una vez enviado no se cambia: "Reintentar" repite lo mismo. */
  private readonly answer = signal<AnswerIn | null>(null);
  protected readonly problem = signal<Problem | null>(null);

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.open = false;
    });
  }

  ngOnInit(): void {
    void this.begin();
  }

  protected choose(token: string, approve: boolean): void {
    if (this.data.busy()) return;
    const answer = { token, approve };
    this.answer.set(answer);
    void this.pay(answer);
  }

  protected retry(): void {
    const answer = this.answer();
    void (answer === null ? this.begin() : this.pay(answer));
  }

  private begin(): Promise<void> {
    const { order_id } = this.order();
    return this.attempt(async () => {
      this.transaction.set(await firstValueFrom(this.client.startPayment({ order_id })));
      return null;
    });
  }

  private pay(body: AnswerIn): Promise<void> {
    const { order_id } = this.order();
    return this.attempt(async () => {
      await firstValueFrom(this.client.answerPayment({ body }));
      const { order, result } = await firstValueFrom(
        this.client.confirmPayment({ order_id, body: { token: body.token } }),
      );
      this.data.show(order);
      return result === 'ACCEPTED' ? 'Pago aprobado' : 'Pago rechazado: la orden se canceló';
    });
  }

  private async attempt(step: () => Promise<string | null>): Promise<void> {
    this.problem.set(null);
    const problem = await this.data.run(async () => {
      try {
        return await step();
      } catch (error) {
        if ((error as ApiError).code !== 'InvalidOrderTransitionError') throw error;
        return this.data.whyNotPayable();
      }
    });
    if (!this.open) {
      // Se cerró sin esperar la respuesta: si ya había elegido, el resultado no se puede perder.
      if (problem && this.answer() !== null) this.toasts.show(problem.text);
    } else if (problem) this.problem.set(problem);
    else if (this.answer() !== null || this.transaction() === null) this.closed.emit();
  }
}
