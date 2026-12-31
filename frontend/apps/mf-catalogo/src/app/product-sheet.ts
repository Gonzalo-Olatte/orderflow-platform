import { Component, inject, input, output } from '@angular/core';
import { Permissions, Store } from '@orderflow/api';
import { Badge, Barcode, Dialog, ProductPhoto } from '@orderflow/ui';
import { CatalogItem, LEVELS } from './catalog-item';

/** Ficha de un producto: su foto grande, la descripción y todos sus atributos. */
@Component({
  selector: 'of-product-sheet',
  imports: [Badge, Barcode, Dialog, ProductPhoto],
  template: `
    @let product = item();
    <of-dialog [heading]="product.name" [wide]="true" (closed)="closed.emit()">
      <div class="sheet">
        <div class="photo">
          <of-product-photo [name]="product.name" [image]="product.image" />
        </div>
        <div class="text">
          <div class="between">
            <strong class="figure">{{ store.money(product.price, product.currency) }}</strong>
            @let level = levels[product.level];
            <of-badge [tone]="product.level" [icon]="level.icon">{{ level.status }}</of-badge>
          </div>
          <p>
            @if (hasDetails()) {
              {{ product.descripcion || 'Este producto todavía no tiene descripción.' }}
            } @else {
              Los atributos de este producto no están disponibles.
            }
          </p>
          <dl>
            @if (product.categoria) {
              <dt>Categoría</dt>
              <dd>{{ product.categoria }}</dd>
            }
            @if (product.marca) {
              <dt>Marca</dt>
              <dd>{{ product.marca }}</dd>
            }
            @for (attribute of product.attributes; track attribute.name) {
              <dt>{{ attribute.name }}</dt>
              <dd>{{ attribute.value }}</dd>
            }
            <dt>Disponibles</dt>
            <dd>{{ product.available }}</dd>
            @if (permissions.can('stock:read')) {
              <dt>Apartadas en órdenes</dt>
              <dd>{{ product.reserved }}</dd>
              <dt>En bodega</dt>
              <dd>{{ product.on_hand }}</dd>
            }
          </dl>
          <of-barcode [value]="product.sku" />
          <div class="row">
            @if (permissions.can('carts:use_own')) {
              <button
                type="button"
                class="primary"
                [disabled]="product.available === 0"
                (click)="add.emit()"
              >
                {{ product.available === 0 ? 'Sin stock' : 'Agregar al carrito' }}
              </button>
            }
            @if (permissions.can('stock:adjust')) {
              <button type="button" (click)="adjust.emit()">Ajustar stock</button>
            }
            <button type="button" (click)="closed.emit()">Volver</button>
          </div>
        </div>
      </div>
    </of-dialog>
  `,
  styleUrl: './product-sheet.css',
})
export class ProductSheet {
  protected readonly store = inject(Store);
  protected readonly permissions = inject(Permissions);
  protected readonly levels = LEVELS;

  readonly item = input.required<CatalogItem>();
  /** Si audit-catalog ya respondió. */
  readonly hasDetails = input.required<boolean>();
  readonly add = output();
  readonly adjust = output();
  readonly closed = output();
}
