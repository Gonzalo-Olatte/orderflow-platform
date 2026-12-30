import {
  Component,
  computed,
  DestroyRef,
  inject,
  input,
  OnInit,
  output,
  signal,
} from '@angular/core';
import { Dialog, Toasts } from '@orderflow/ui';
import { CatalogData } from './catalog-data';
import { CatalogItem } from './catalog-item';
import { StockAdjustments, TOO_MANY, UNKNOWN } from './stock-adjustments';

const NOT_A_CHANGE = 'Escribe un número entero distinto de 0';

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
            [value]="initial"
            [readOnly]="adjustment() !== undefined"
            placeholder="Por ejemplo 10 o -3"
            aria-describedby="adjust-preview adjust-error"
            [attr.aria-invalid]="problem() !== null && adjustment() === undefined"
            (input)="edit(units.valueAsNumber)"
          />
        </label>
        <p id="adjust-preview">
          @if (result(); as result) {
            En bodega pasará de {{ stock().on_hand }} a <b>{{ result.on_hand }}</b>.
          } @else {
            En bodega hay <b>{{ stock().on_hand }}</b>.
          }
          <span class="muted">Apartadas en órdenes: {{ stock().reserved }}.</span>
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
export class AdjustStock implements OnInit {
  private readonly toasts = inject(Toasts);
  private readonly data = inject(CatalogData);
  private readonly adjustments = inject(StockAdjustments);
  private open = true;

  /** El producto con su stock al día, también si cambia con el diálogo abierto. */
  readonly item = input.required<CatalogItem>();
  readonly closed = output();

  /** La cantidad con que se abre: la del ajuste sin resultado, si lo hay. */
  protected initial = '';
  /** `null` mientras no sea un entero distinto de cero. */
  protected readonly change = signal<number | null>(null);
  private readonly notAChange = signal(false);
  /** El último ajuste de este producto, si no se conoce su resultado. Mientras tanto no se edita. */
  protected readonly adjustment = computed(() => this.adjustments.open().get(this.item().sku));
  protected readonly saving = computed(() => (this.adjustment()?.reply ?? null) !== null);
  /** El producto al enviar. Mientras se guarda, un aviso en vivo puede traer ya el resultado. */
  protected readonly stock = computed(() => this.adjustment()?.before ?? this.item());
  /** Si se puede calcular cómo queda la bodega: un ajuste sin resultado puede estar ya sumado. */
  private readonly foreseeable = computed(() => this.adjustment()?.before !== null);
  private readonly tooMany = computed(
    () => this.foreseeable() && (this.change() ?? 0) < -this.stock().available,
  );
  protected readonly result = computed(() => {
    const change = this.change();
    return change === null || !this.foreseeable() || this.tooMany()
      ? null
      : { on_hand: this.stock().on_hand + change };
  });
  private readonly rejection = signal<string | null>(null);
  protected readonly problem = computed(() => {
    if (this.adjustment()?.reply === null) return UNKNOWN;
    if (this.notAChange()) return NOT_A_CHANGE;
    return this.rejection() ?? (this.tooMany() ? TOO_MANY : null);
  });

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      this.open = false;
    });
  }

  ngOnInit(): void {
    const adjustment = this.adjustment();
    if (adjustment === undefined) return;
    this.initial = String(adjustment.change);
    this.change.set(adjustment.change);
    if (adjustment.reply) void this.follow(adjustment.reply);
  }

  protected edit(units: number): void {
    const valid = Number.isInteger(units) && units !== 0;
    this.change.set(valid ? units : null);
    // Un campo vacío, o con solo el signo, todavía no es un error.
    this.notAChange.set(!valid && !Number.isNaN(units));
    this.rejection.set(null);
  }

  protected save(event: Event, units: HTMLInputElement): void {
    event.preventDefault();
    const change = this.change();
    if (change === null || this.saving()) return;
    // El botón se deshabilita mientras guarda: el foco pasa al campo para no salir del diálogo.
    units.focus();
    this.rejection.set(null);
    void this.follow(this.adjustments.send(this.item(), change));
  }

  /** Espera el resultado, también el de un envío hecho antes de cerrar y volver a abrir. */
  private async follow(reply: Promise<string | null>): Promise<void> {
    const { name } = this.item();
    const message = await reply;
    // Aceptado o no, el stock que se muestra puede ser antiguo.
    this.data.load();
    if (this.open) {
      if (message === null) this.closed.emit();
      else this.rejection.set(message);
    } else if (message !== null) {
      // Se cerró sin esperar la respuesta: el resultado no se puede perder.
      this.toasts.show(`${name}: ${message}`);
    }
  }
}
