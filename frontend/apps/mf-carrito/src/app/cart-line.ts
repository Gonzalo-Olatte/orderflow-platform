import { Component, computed, inject, input, output } from '@angular/core';
import { ProductImageOut, Store } from '@orderflow/api';
import { ProductPhoto } from '@orderflow/ui';
import type { Line } from './cart-data';

/** Un producto del carrito: su cantidad y los avisos de precio y de stock. */
@Component({
  selector: 'of-cart-line',
  imports: [ProductPhoto],
  host: { class: 'card', role: 'listitem' },
  template: `
    @let item = line();
    <div class="photo"><of-product-photo [name]="item.name" [image]="image()" /></div>
    <div class="body">
      <div class="between">
        <div class="what">
          <h2>{{ item.name }}</h2>
          <span class="muted small">
            <span class="mono">{{ item.sku }}</span> · {{ seen() }} cada uno
          </span>
        </div>
        <b class="amount">{{ store.money(item.subtotal, item.currency) }}</b>
      </div>
      <!-- Los dos avisos están siempre: un lector de pantalla solo anuncia lo que cambia en una zona que ya conoce. -->
      <div class="alert" [class.notice]="item.price_change" [class]="tone()">
        <span role="status">
          @if (item.price_change === 'UP') {
            El precio de {{ item.name }} subió de {{ seen() }} a <b>{{ current() }}</b> desde que la
            agregaste. Acéptalo para continuar con la compra.
          } @else if (item.price_change) {
            ¡Buenas noticias! El precio de {{ item.name }} bajó de {{ seen() }} a
            <b>{{ current() }}</b>.
          }
        </span>
        @if (item.price_change) {
          <button
            type="button"
            class="strong"
            [attr.aria-disabled]="blocked() || held()"
            (click)="accepted.emit()"
          >
            {{ item.price_change === 'UP' ? 'Aceptar nuevo precio' : 'Aplicar precio nuevo' }}
          </button>
        }
      </div>
      <div class="alert bad" [class.notice]="item.short">
        <span role="status">{{ shortage() }}</span>
        @if (item.short && item.available; as available) {
          <button type="button" [attr.aria-disabled]="blocked()" (click)="quantity.emit(available)">
            Usar {{ available }}
          </button>
        }
      </div>
      <div class="row controls cut">
        <div class="quantity" role="group" [attr.aria-label]="'Cantidad de ' + item.name">
          <button
            type="button"
            aria-label="Quitar una unidad"
            [attr.aria-disabled]="blocked() || !canSubtract()"
            (click)="canSubtract() && quantity.emit(item.quantity - 1)"
          >
            −
          </button>
          <b aria-live="polite">{{ item.quantity }}</b>
          <button
            type="button"
            aria-label="Agregar una unidad"
            [attr.aria-disabled]="blocked() || !canAdd()"
            (click)="canAdd() && quantity.emit(item.quantity + 1)"
          >
            +
          </button>
        </div>
        <button
          type="button"
          class="quiet"
          [attr.aria-label]="'Quitar ' + item.name"
          [attr.aria-disabled]="blocked()"
          (click)="removed.emit()"
        >
          Quitar
        </button>
      </div>
    </div>
  `,
  styleUrl: './cart-line.css',
})
export class CartLine {
  protected readonly store = inject(Store);

  readonly line = input.required<Line>();
  readonly image = input.required<ProductImageOut | null>();
  /** El carrito no se puede editar por ahora. Los botones conservan el foco. */
  readonly blocked = input.required<boolean>();
  /** El precio del aviso acaba de cambiar: todavía no se puede aceptar. */
  readonly held = input.required<boolean>();
  readonly quantity = output<number>();
  readonly accepted = output();
  readonly removed = output();

  protected readonly seen = computed(() =>
    this.store.money(this.line().unit_price, this.line().currency),
  );
  protected readonly current = computed(() =>
    this.store.money(this.line().current_price, this.line().currency),
  );
  protected readonly tone = computed(() => (this.line().price_change === 'UP' ? 'warn' : 'ok'));
  protected readonly canSubtract = computed(() => this.line().quantity > 1);
  protected readonly canAdd = computed(() => {
    const { available, quantity } = this.line();
    return available === null || quantity < available;
  });
  protected readonly shortage = computed(() => {
    const { short, available, quantity } = this.line();
    if (!short) return '';
    if (available === 0) return `Sin stock: pediste ${String(quantity)} y no quedan unidades.`;
    const left =
      available === 1 ? 'Solo queda 1 unidad' : `Solo quedan ${String(available)} unidades`;
    return `${left}; pediste ${String(quantity)}.`;
  });
}
