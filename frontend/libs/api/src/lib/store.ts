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

  private readonly locale = computed(() => this.tenant()?.policies.locale ?? 'es-CL');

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
    return new Intl.NumberFormat(this.locale(), {
      style: 'currency',
      currency,
    }).format(Number(amount));
  }

  /**
   * El monto que alguien escribió con el formato de la tienda: en es-CL, 89.990 es ochenta y nueve
   * mil. `null` si está vacío o no es un número.
   */
  amount(text: string): number | null {
    const decimal = new Intl.NumberFormat(this.locale()).format(0.5).replace(/\d/g, '');
    const plain = text.replace(/[\s\p{Sc}.,'’]/gu, (mark) => (mark === decimal ? '.' : ''));
    return /^(\d+\.?\d*|\.\d+)$/.test(plain) ? Number(plain) : null;
  }

  /** Hora de un instante UTC en la zona de la tienda, por ejemplo 16:05. */
  time(instant: string): string {
    return this.format(instant, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  }

  /** Fecha y hora con segundos en la zona de la tienda, por ejemplo 16-12-2026, 16:05:09. */
  exact(instant: string): string {
    const time = this.format(instant, {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    });
    return `${this.date(instant)}, ${time}`;
  }

  /** Fecha de un instante UTC en la zona de la tienda, por ejemplo 16-12-2026. */
  date(instant: string): string {
    return this.format(instant, { day: '2-digit', month: '2-digit', year: 'numeric' });
  }

  /** Hasta cuándo se puede hacer algo: "de las 18:40", o "del 16-12-2026, 00:10" si no es hoy. */
  deadline(instant: string): string {
    const [day, time] = [this.date(instant), this.time(instant)];
    return day === this.date(new Date().toISOString()) ? `de las ${time}` : `del ${day}, ${time}`;
  }

  /**
   * El último día completo de un plazo: termina en la medianoche que lo cierra, así que se muestra ese día
   * y no el siguiente.
   */
  lastDay(until: string): string {
    return this.date(new Date(Date.parse(until) - 1).toISOString());
  }

  private format(instant: string, options: Intl.DateTimeFormatOptions): string {
    const timeZone = this.tenant()?.policies.timezone ?? 'America/Santiago';
    return new Intl.DateTimeFormat(this.locale(), { ...options, timeZone }).format(
      new Date(instant),
    );
  }
}

function logged(error: unknown) {
  console.error(error);
  return of(null);
}
