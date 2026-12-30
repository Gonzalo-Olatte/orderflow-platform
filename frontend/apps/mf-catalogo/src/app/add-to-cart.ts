import { Component, computed, DestroyRef, inject, input, output, signal } from '@angular/core';
import { AddResult, ApiError, cartMessage, CartStore, Store } from '@orderflow/api';
import { Dialog, Toasts } from '@orderflow/ui';
import { CatalogItem } from './catalog-item';

const LOCKED = 'Tu compra se está procesando. Espera el resultado para agregar más productos';
const UNKNOWN =
  'No sabemos si se agregó. Revisa las unidades de tu carrito antes de volver a intentarlo';

/** Pide la cantidad y agrega el producto al carrito (docs/ui-spec.md §5.1). */
@Component({
  selector: 'of-add-to-cart',
  imports: [Dialog],
  template: `
    @let product = item();
    <of-dialog [heading]="'Agregar ' + product.name + ' al carrito'" (closed)="closed.emit()">
      <form (submit)="send($event, units)">
        <label class="field">
          Cantidad
          <input
            #units
            type="number"
            min="1"
            step="1"
            value="1"
            [readOnly]="sending()"
            aria-describedby="add-note add-problem"
            [attr.aria-invalid]="problem() !== null"
            (input)="edit(units.valueAsNumber)"
          />
        </label>
        <p id="add-note">
          {{ store.money(product.price, product.currency) }} cada uno.
          <span class="muted">
            {{ stockNote() }}
          </span>
        </p>
        <div id="add-problem" role="alert">
          @if (problem(); as problem) {
            <p class="notice bad">{{ problem }}</p>
          }
        </div>
        <div class="row">
          <button type="submit" class="primary" [attr.aria-disabled]="sending() || !valid()">
            {{ sending() ? 'Agregando…' : 'Agregar al carrito' }}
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
export class AddToCart {
  private readonly cart = inject(CartStore);
  private readonly toasts = inject(Toasts);
  private readonly destroyRef = inject(DestroyRef);
  protected readonly store = inject(Store);

  /** El producto con su stock y su precio al día, también si cambian con el diálogo abierto. */
  readonly item = input.required<CatalogItem>();
  readonly closed = output();

  /** `NaN` si el campo está vacío o no es un número. */
  private readonly quantity = signal(1);
  protected readonly sending = signal(false);
  private readonly rejection = signal<string | null>(null);
  protected readonly inCart = computed(() => this.cart.quantityOf(this.item().sku));
  /** El carrito no aparta stock: lo que ya tiene cuenta para lo que se puede comprar. */
  private readonly most = computed(() => this.item().available - this.inCart());
  protected readonly valid = computed(
    () =>
      Number.isInteger(this.quantity()) && this.quantity() > 0 && this.quantity() <= this.most(),
  );
  protected readonly problem = computed(() => {
    // Al enviarse, las unidades pueden estar ya en el carrito: no son un exceso.
    if (this.sending() || this.valid()) return this.rejection();
    if (this.most() <= 0) return 'No quedan más unidades para agregar';
    if (this.quantity() > this.most()) {
      return `Puedes agregar hasta ${String(this.most())}`;
    }
    // Un campo vacío todavía no es un error.
    return Number.isNaN(this.quantity()) ? null : 'Escribe un número entero desde 1';
  });

  protected readonly stockNote = computed(() => {
    const { available } = this.item();
    const left = available === 1 ? 'Queda 1 disponible' : `Quedan ${String(available)} disponibles`;
    return this.inCart() === 0
      ? `${left}.`
      : `${left}, y ya tienes ${String(this.inCart())} en el carrito.`;
  });

  protected edit(quantity: number): void {
    this.quantity.set(quantity);
    this.rejection.set(null);
  }

  protected async send(event: Event, units: HTMLInputElement): Promise<void> {
    event.preventDefault();
    if (this.sending() || !this.valid()) return;
    units.focus();
    this.sending.set(true);
    this.rejection.set(null);
    const { sku, name } = this.item();
    const quantity = this.quantity();
    let problem: string | null = null;
    try {
      const result = await this.cart.add(sku, quantity);
      if (result === 'locked') problem = LOCKED;
      else this.toasts.show(added(result, quantity, name));
    } catch (reason) {
      // Si tampoco se pudo releer el carrito, el producto puede estar ya agregado.
      problem = this.cart.failure() === null ? cartMessage(reason as ApiError) : UNKNOWN;
    }
    this.sending.set(false);
    if (this.destroyRef.destroyed) {
      if (problem !== null) this.toasts.show(`${name}: ${problem}`);
    } else if (problem === null) this.closed.emit();
    else this.rejection.set(problem);
  }
}

function added(result: AddResult, quantity: number, name: string): string {
  const what = `Agregaste ${String(quantity)} × ${name}`;
  return result === 'added'
    ? `${what} al carrito`
    : `Tu carrito había vencido: lo armamos de nuevo con los precios de hoy. ${what}`;
}
