import {
  Component,
  computed,
  DOCUMENT,
  effect,
  ElementRef,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { CartStore, Permission, Permissions, Store } from '@orderflow/api';
import { Live, LIVE_STATE_LABELS } from '@orderflow/live';
import { Icon, Scheme, SchemeSwitch, ToastOutlet } from '@orderflow/ui';
import { REVIEW, ReviewBar } from './review-bar';

const ORDER_ID = /^[0-9a-f]{8}-?([0-9a-f]{4}-?){3}[0-9a-f]{12}$/i;

@Component({
  selector: 'of-root',
  imports: [Icon, ReviewBar, RouterLink, RouterLinkActive, RouterOutlet, SchemeSwitch, ToastOutlet],
  templateUrl: './shell.html',
  styleUrl: './shell.css',
  host: { '(document:click)': 'closeMenu($event)', '(document:keydown.escape)': 'menu.set(false)' },
})
export class Shell {
  private readonly router = inject(Router);
  protected readonly store = inject(Store);
  protected readonly cart = inject(CartStore);
  protected readonly live = inject(Live);
  protected readonly permissions = inject(Permissions);
  protected readonly menu = signal(false);
  private readonly account = viewChild<ElementRef<HTMLElement>>('account');
  protected readonly review = inject(REVIEW);

  protected readonly loading = computed(() => this.router.currentNavigation() !== null);
  protected readonly liveLabel = computed(() => LIVE_STATE_LABELS[this.live.state()]);
  protected readonly lastEvent = computed(() => {
    const at = this.live.lastEventAt();
    return at === null ? 'sin cambios aún' : `último ${this.store.time(at)}`;
  });
  private readonly allLinks: readonly {
    path: string;
    label: () => string;
    any: readonly Permission[];
  }[] = [
    {
      path: '/catalogo',
      label: () => (this.permissions.can('stock:read') ? 'Catálogo y stock' : 'Catálogo'),
      any: ['catalog:read'],
    },
    {
      path: '/ordenes',
      label: () => (this.permissions.can('orders:read') ? 'Órdenes' : 'Mis órdenes'),
      any: ['orders:read', 'orders:read_own'],
    },
    { path: '/auditoria', label: () => 'Auditoría', any: ['orders:read_timeline'] },
  ];
  protected readonly links = computed(() =>
    this.allLinks.filter(({ any }) => any.some((permission) => this.permissions.can(permission))),
  );

  constructor() {
    // El modo guardado se aplica al abrir el panel, no al abrir la cuenta.
    inject(Scheme);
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

  protected closeMenu(event: Event): void {
    if (!this.account()?.nativeElement.contains(event.target as Node)) this.menu.set(false);
  }

  protected search(text: string): void {
    const query = text.trim();
    if (ORDER_ID.test(query)) void this.router.navigate(['/ordenes', query]);
    else void this.router.navigate(['/catalogo'], { queryParams: query ? { q: query } : {} });
  }
}
