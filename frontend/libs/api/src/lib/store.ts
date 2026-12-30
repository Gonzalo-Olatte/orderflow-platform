import { computed, DOCUMENT, inject, Injectable, signal } from '@angular/core';
import { catchError, firstValueFrom, of } from 'rxjs';
import type { BrandOut } from './generated/audit/models';
import { AuditClient } from './generated/audit/services';
import type { TenantOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';

/** Hasta la 4.11 el panel trabaja siempre con el tenant por defecto. */
export const DEFAULT_TENANT = 'default';

/** La tienda actual: su marca (audit-catalog), y su moneda y zona horaria (orders-inventory). */
@Injectable({ providedIn: 'root' })
export class Store {
  private readonly orders = inject(OrdersClient);
  private readonly audit = inject(AuditClient);
  private readonly document = inject(DOCUMENT);
  private readonly currentBrand = signal<BrandOut | null>(null);
  private readonly currentTenant = signal<TenantOut | null>(null);

  /** `null` hasta leerla, o si la API no respondió: el panel sigue con los colores de OrderFlow. */
  readonly brand = this.currentBrand.asReadonly();
  readonly tenant = this.currentTenant.asReadonly();

  /** Con cuántas unidades o menos un producto tiene "pocas unidades". */
  readonly lowStock = computed(() => this.tenant()?.policies.low_stock_threshold ?? 5);

  async load(): Promise<void> {
    const tenant_id = DEFAULT_TENANT;
    // Cada respuesta se aplica al llegar: una API lenta no retrasa lo que trajo la otra.
    await Promise.all([
      firstValueFrom(this.audit.readBrand({ tenant_id }).pipe(catchError(logged))).then((brand) => {
        this.apply(brand);
      }),
      firstValueFrom(this.orders.getTenant({ tenant_id }).pipe(catchError(logged))).then(
        (tenant) => {
          this.currentTenant.set(tenant);
        },
      ),
    ]);
  }

  private apply(brand: BrandOut | null): void {
    this.currentBrand.set(brand);
    if (brand === null) return;
    // La tienda aporta su color y su logo; lo demás es del tema (docs/ui-spec.md §3.2).
    const { style } = this.document.documentElement;
    style.setProperty('--brand', brand.colors.primary);
    style.setProperty('--on-brand', brand.colors.on_primary);
  }

  /** Monto con el formato de la tienda, por ejemplo $10.000. */
  money(amount: string, currency: string): string {
    return new Intl.NumberFormat(this.tenant()?.policies.locale ?? 'es-CL', {
      style: 'currency',
      currency,
    }).format(Number(amount));
  }

  /** Hora de un instante UTC en la zona de la tienda, por ejemplo 16:05. */
  time(instant: string): string {
    const policies = this.tenant()?.policies;
    return new Intl.DateTimeFormat(policies?.locale ?? 'es-CL', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      timeZone: policies?.timezone ?? 'America/Santiago',
    }).format(new Date(instant));
  }
}

function logged(error: unknown) {
  console.error(error);
  return of(null);
}
