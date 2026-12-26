import { computed, DOCUMENT, inject, Injectable, signal } from '@angular/core';
import { catchError, firstValueFrom, of } from 'rxjs';
import type { BrandOut } from './generated/audit/models';
import { AuditClient } from './generated/audit/services';
import type { TenantOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';

/** Hasta la 4.11 el panel trabaja siempre con el tenant por defecto. */
export const DEFAULT_TENANT = 'default';

const CARD_RADIUS = { none: '0', small: '10px', medium: '16px', large: '22px' };
const CONTROL_RADIUS = { none: '0', small: '4px', medium: '8px', large: '12px' };

/** La tienda actual: su marca (audit-catalog), y su moneda, zona horaria y formatos (orders-inventory). */
@Injectable({ providedIn: 'root' })
export class Store {
  private readonly orders = inject(OrdersClient);
  private readonly audit = inject(AuditClient);
  private readonly document = inject(DOCUMENT);

  readonly brand = signal<BrandOut | null>(null);
  readonly tenant = signal<TenantOut | null>(null);
  readonly lowStock = computed(() => this.tenant()?.policies.low_stock_threshold ?? 5);

  private readonly locale = computed(() => this.tenant()?.policies.locale ?? 'es-CL');
  private readonly timeZone = computed(
    () => this.tenant()?.policies.timezone ?? 'America/Santiago',
  );

  async load(brandOf = DEFAULT_TENANT): Promise<void> {
    const [brand, tenant] = await Promise.all([
      firstValueFrom(this.audit.readBrand({ tenant_id: brandOf }).pipe(catchError(() => of(null)))),
      firstValueFrom(
        this.orders.getTenant({ tenant_id: DEFAULT_TENANT }).pipe(catchError(() => of(null))),
      ),
    ]);
    if (tenant) this.tenant.set(tenant);
    if (brand) this.apply(brand);
  }

  money(amount: string | number): string {
    return new Intl.NumberFormat(this.locale(), {
      style: 'currency',
      currency: this.tenant()?.currency ?? 'CLP',
    }).format(Number(amount));
  }

  time(instant: string): string {
    return this.format(instant, { hour: '2-digit', minute: '2-digit' });
  }

  date(instant: string): string {
    return this.format(instant, { day: '2-digit', month: '2-digit', year: 'numeric' });
  }

  exact(instant: string): string {
    return this.format(instant, {
      day: '2-digit',
      month: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  }

  private format(instant: string, options: Intl.DateTimeFormatOptions): string {
    return new Intl.DateTimeFormat(this.locale(), {
      ...options,
      hour12: false,
      timeZone: this.timeZone(),
    }).format(new Date(instant));
  }

  private apply(brand: BrandOut): void {
    this.brand.set(brand);
    const { colors } = brand;
    const variables = {
      '--brand': colors.primary,
      '--on-brand': colors.on_primary,
      '--accent': colors.accent,
      '--bg': colors.background,
      '--card': colors.surface,
      '--text': colors.text,
      '--muted': colors.text_muted,
      '--line': colors.border,
      '--font': brand.typography.font_family,
      '--radius': CARD_RADIUS[brand.radius],
      '--radius-control': CONTROL_RADIUS[brand.radius],
    };
    for (const [name, value] of Object.entries(variables)) {
      this.document.documentElement.style.setProperty(name, value);
    }
  }
}
