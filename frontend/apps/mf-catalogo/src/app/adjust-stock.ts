import { Component, computed, DestroyRef, inject, input, output, signal } from '@angular/core';
import { ApiError, generalMessage, OrdersClient } from '@orderflow/api';
import { Dialog, Toasts } from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';
import { CatalogData } from './catalog-data';
import { CatalogItem } from './catalog-item';

const TOO_MANY =
  'No puedes retirar más unidades de las disponibles; el resto está apartado en órdenes';

/** Diálogo para sumar o retirar unidades de la bodega. */
@Component({
  selector: 'of-adjust-stock',
  imports: [Dialog],
  template: `
    <of-dialog [heading]="'Ajustar stock de ' + item().name" (closed)="closed.emit()">
      <form (submit)="save($event)">
        <label class="field">
          Unidades que entran o salen de la bodega
          <input
            #units
            type="number"
            step="1"
            placeholder="Por ejemplo 10 o -3"
            aria-describedby="adjust-preview adjust-error"
            [attr.aria-invalid]="problem() !== null"
            (input)="edit(units.valueAsNumber)"
          />
        </label>
        <p id="adjust-preview">
          @if (change(); as change) {
            En bodega pasará de {{ item().on_hand }} a <b>{{ item().on_hand + change }}</b>.
          } @else {
            En bodega hay <b>{{ item().on_hand }}</b>.
          }
          <span class="muted">Apartadas en órdenes: {{ item().reserved }}.</span>
        </p>
        <div id="adjust-error" role="alert">
          @if (problem(); as problem) {
            <p class="notice bad">{{ problem }}</p>
          }
        </div>
        <div class="row">
          <button type="submit" class="primary" [disabled]="change() === null || saving()">
            {{ saving() ? 'Guardando…' : 'Guardar ajuste' }}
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
export class AdjustStock {
  private readonly orders = inject(OrdersClient);
  private readonly toasts = inject(Toasts);
  private readonly data = inject(CatalogData);
  private open = true;

  /** El producto con su stock al día, también si cambia con el diálogo abierto. */
  readonly item = input.required<CatalogItem>();
  readonly closed = output();

  /** `null` mientras no sea un entero distinto de cero. */
  protected readonly change = signal<number | null>(null);
  protected readonly saving = signal(false);
  private readonly rejection = signal<string | null>(null);
  protected readonly problem = computed(
    () => this.rejection() ?? ((this.change() ?? 0) < -this.item().available ? TOO_MANY : null),
  );

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.open = false;
    });
  }

  protected edit(units: number): void {
    this.change.set(Number.isInteger(units) && units !== 0 ? units : null);
    this.rejection.set(null);
  }

  protected async save(event: Event): Promise<void> {
    event.preventDefault();
    const change = this.change();
    if (change === null || this.saving()) return;
    this.saving.set(true);
    this.rejection.set(null);
    const { sku, name } = this.item();
    try {
      await firstValueFrom(this.orders.adjustStock({ sku, body: { change } }));
      this.toasts.show(`Stock ajustado: ${name}`);
      if (this.open) this.closed.emit();
    } catch (error) {
      const message = rejectionMessage(error as ApiError);
      // Se cerró sin esperar la respuesta: el resultado no se puede perder.
      if (this.open) this.rejection.set(message);
      else this.toasts.show(`${name}: ${message}`);
    } finally {
      this.saving.set(false);
      // Aceptado o no, el stock que se muestra puede ser antiguo.
      this.data.load();
    }
  }
}

/** Los mensajes de docs/ui-spec.md §8 para el ajuste de stock. */
function rejectionMessage(error: ApiError): string {
  switch (error.code) {
    case 'InsufficientStockError':
      return TOO_MANY;
    case 'InvalidStockOperationError':
      return 'No se pudo aplicar el ajuste';
    case 'ProductNotFoundError':
      return 'No encontramos el producto';
    case 'InvalidRequestError':
    case 'ServiceUnavailable':
      return generalMessage(error);
  }
  if (error.status === 422 && error.detail !== null) return error.detail;
  // Sin respuesta o con una falla del servidor, el ajuste pudo guardarse: repetirlo lo aplicaría dos veces.
  return 'No sabemos si el ajuste se guardó. Revisa las unidades en bodega antes de repetirlo';
}
