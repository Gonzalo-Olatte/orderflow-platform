import { Component, computed, DestroyRef, inject, input, output, signal } from '@angular/core';
import { ApiError, generalMessage, OrdersClient } from '@orderflow/api';
import { Dialog, Toasts } from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';
import { CatalogData } from './catalog-data';
import { CatalogItem } from './catalog-item';

const TOO_MANY =
  'No puedes retirar más unidades de las disponibles; el resto está apartado en órdenes';
const NOT_A_CHANGE = 'Escribe un número entero distinto de 0';
const UNKNOWN =
  'No sabemos si el ajuste se guardó. Revisa las unidades en bodega antes de repetirlo';

/** Diálogo para sumar o retirar unidades de la bodega. */
@Component({
  selector: 'of-adjust-stock',
  imports: [Dialog],
  template: `
    <of-dialog [heading]="'Ajustar stock de ' + item().name" (closed)="closed.emit()">
      <form (submit)="save($event, units)">
        <label class="field">
          Unidades que entran o salen de la bodega
          <input
            #units
            type="number"
            step="1"
            [readOnly]="saving()"
            placeholder="Por ejemplo 10 o -3"
            aria-describedby="adjust-preview adjust-error"
            [attr.aria-invalid]="problem() !== null"
            (input)="edit(units.valueAsNumber)"
          />
        </label>
        <p id="adjust-preview">
          @if (before(); as before) {
            Antes del ajuste había {{ before.on_hand }} en bodega.
          }
          @if (unchecked()) {
            {{
              data.failure() ? 'No pudimos comprobar cuántas hay ahora.' : 'Revisando la bodega…'
            }}
          } @else {
            @if (result(); as result) {
              En bodega pasará de {{ stock().on_hand }} a <b>{{ result.on_hand }}</b>.
            } @else {
              En bodega hay <b>{{ stock().on_hand }}</b>.
            }
            <span class="muted">Apartadas en órdenes: {{ stock().reserved }}.</span>
          }
        </p>
        <div id="adjust-error" role="alert">
          @if (problem(); as problem) {
            <p class="notice bad">{{ problem }}</p>
          }
        </div>
        <div class="row">
          <button
            type="submit"
            class="primary"
            [disabled]="change() === null || saving() || unchecked()"
          >
            {{ saving() ? 'Guardando…' : 'Guardar ajuste' }}
          </button>
          @if (unchecked() && data.failure()) {
            <button type="button" (click)="check(units)">Comprobar de nuevo</button>
          }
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
  protected readonly data = inject(CatalogData);
  private open = true;

  /** El producto con su stock al día, también si cambia con el diálogo abierto. */
  readonly item = input.required<CatalogItem>();
  readonly closed = output();

  /** `null` mientras no sea un entero distinto de cero. */
  protected readonly change = signal<number | null>(null);
  private readonly notAChange = signal(false);
  /** El último ajuste de este producto, si no se conoce su resultado. */
  private readonly adjustment = computed(() => this.data.adjustments().get(this.item().sku));
  protected readonly saving = computed(() => this.adjustment()?.saving === true);
  /** El producto al enviar. Mientras se guarda, un aviso en vivo puede traer ya el resultado. */
  protected readonly stock = computed(() => {
    const adjustment = this.adjustment();
    return adjustment?.saving ? adjustment.before : this.item();
  });
  /** El producto antes de un ajuste cuyo resultado no se conoce. */
  protected readonly before = computed(() =>
    this.saving() ? undefined : this.adjustment()?.before,
  );
  /** Falta leer la bodega después de ese ajuste: la cantidad que se tiene puede ser la anterior. */
  protected readonly unchecked = computed(() => this.before() !== undefined && !this.data.fresh());
  private readonly tooMany = computed(() => (this.change() ?? 0) < -this.stock().available);
  protected readonly result = computed(() => {
    const change = this.change();
    return change === null || this.tooMany() ? null : { on_hand: this.stock().on_hand + change };
  });
  private readonly rejection = signal<string | null>(null);
  protected readonly problem = computed(() => {
    if (this.notAChange()) return NOT_A_CHANGE;
    return this.rejection() ?? (this.tooMany() ? TOO_MANY : null);
  });

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.open = false;
      // Ya vio cuántas unidades quedaron: la próxima vez se empieza de cero.
      if (this.before() && this.data.fresh()) this.data.track(this.item().sku, null);
    });
  }

  protected edit(units: number): void {
    const valid = Number.isInteger(units) && units !== 0;
    this.change.set(valid ? units : null);
    // Un campo vacío, o con solo el signo, todavía no es un error.
    this.notAChange.set(!valid && !Number.isNaN(units));
    this.rejection.set(null);
  }

  protected async save(event: Event, units: HTMLInputElement): Promise<void> {
    event.preventDefault();
    const change = this.change();
    if (change === null || this.saving() || this.unchecked()) return;
    const item = this.item();
    const { sku, name } = item;
    this.data.track(sku, { before: item, saving: true });
    // El botón se deshabilita mientras guarda: el foco pasa al campo para no salir del diálogo.
    units.focus();
    this.rejection.set(null);
    try {
      await firstValueFrom(this.orders.adjustStock({ sku, body: { change } }));
      this.data.track(sku, null);
      this.toasts.show(`Stock ajustado: ${name}`);
      if (this.open) this.closed.emit();
    } catch (error) {
      const message = rejectionMessage(error as ApiError);
      const unknown = message === UNKNOWN;
      this.data.track(sku, unknown ? { before: item, saving: false } : null);
      if (unknown) {
        // El campo se vacía: otro Enter aplicaría el ajuste dos veces.
        units.value = '';
        this.change.set(null);
      }
      // Se cerró sin esperar la respuesta: el resultado no se puede perder.
      if (this.open) this.rejection.set(message);
      else this.toasts.show(`${name}: ${message}`);
    } finally {
      // Aceptado o no, el stock que se muestra puede ser antiguo.
      this.data.load();
    }
  }

  protected check(units: HTMLInputElement): void {
    // El botón desaparece mientras se lee.
    units.focus();
    this.data.load();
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
  return UNKNOWN;
}
