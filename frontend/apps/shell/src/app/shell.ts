import { Component, computed, DOCUMENT, effect, inject } from '@angular/core';
import { Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { CartStore, Permission, Permissions, Store } from '@orderflow/api';
import { Live, LIVE_STATE_LABELS } from '@orderflow/live';
import { Icon, IconName, Scheme, ToastOutlet } from '@orderflow/ui';
import { REVIEW, ReviewBar } from './review-bar';

const ORDER_ID = /^[0-9a-f]{8}-?([0-9a-f]{4}-?){3}[0-9a-f]{12}$/i;

@Component({
  selector: 'of-root',
  imports: [Icon, ReviewBar, RouterLink, RouterLinkActive, RouterOutlet, ToastOutlet],
  templateUrl: './shell.html',
  styleUrl: './shell.css',
})
export class Shell {
  private readonly router = inject(Router);
  protected readonly store = inject(Store);
  protected readonly cart = inject(CartStore);
  protected readonly live = inject(Live);
  protected readonly permissions = inject(Permissions);
  protected readonly scheme = inject(Scheme);
  protected readonly review = inject(REVIEW);

  protected readonly loading = computed(() => this.router.currentNavigation() !== null);
  protected readonly liveLabel = computed(() => LIVE_STATE_LABELS[this.live.state()]);
  protected readonly lastEvent = computed(() => {
    const at = this.live.lastEventAt();
    return at === null ? 'sin cambios aún' : `último ${this.store.time(at)}`;
  });
  private readonly allLinks: readonly {
    path: string;
    label: string;
    icon: IconName;
    any: readonly Permission[];
  }[] = [
    { path: '/catalogo', label: 'Catálogo y stock', icon: 'catalog', any: ['catalog:read'] },
    { path: '/carrito', label: 'Carrito', icon: 'cart', any: ['carts:use_own'] },
    { path: '/ordenes', label: 'Órdenes', icon: 'orders', any: ['orders:read', 'orders:read_own'] },
    { path: '/auditoria', label: 'Auditoría', icon: 'clock', any: ['orders:read_timeline'] },
  ];
  protected readonly links = computed(() =>
    this.allLinks.filter(({ any }) => any.some((permission) => this.permissions.can(permission))),
  );

  constructor() {
    const icon = inject(DOCUMENT).querySelector<HTMLLinkElement>('link[rel="icon"]');
    effect(() => {
      const logo = this.store.brand()?.icons.logo;
      if (icon && logo) icon.href = logo;
    });
    this.live.start();
    void this.store.load(this.review ? ReviewBar.savedBrand() : undefined);
    this.cart.load().catch((error: unknown) => {
      console.error(error);
    });
  }

  protected search(text: string): void {
    const query = text.trim();
    if (ORDER_ID.test(query)) void this.router.navigate(['/ordenes', query]);
    else void this.router.navigate(['/catalogo'], { queryParams: query ? { q: query } : {} });
  }
}
