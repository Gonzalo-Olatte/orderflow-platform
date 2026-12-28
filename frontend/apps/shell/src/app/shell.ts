import { Component, computed, DOCUMENT, effect, inject, signal } from '@angular/core';
import { Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { Permission, Permissions, Store } from '@orderflow/api';
import { Live, LIVE_STATE_LABELS } from '@orderflow/live';
import { Icon, Scheme, SchemeSwitch, ToastOutlet } from '@orderflow/ui';

const LINKS: readonly { path: string; label: string; any: readonly Permission[] }[] = [
  { path: '/catalogo', label: 'Catálogo y stock', any: ['catalog:read'] },
  { path: '/ordenes', label: 'Órdenes', any: ['orders:read', 'orders:read_own'] },
  { path: '/auditoria', label: 'Auditoría', any: ['orders:read_timeline'] },
];

@Component({
  selector: 'of-root',
  imports: [Icon, RouterLink, RouterLinkActive, RouterOutlet, SchemeSwitch, ToastOutlet],
  templateUrl: './shell.html',
  styleUrl: './shell.css',
  host: { '(document:click)': 'closeMenu($event)', '(document:keydown.escape)': 'escape($event)' },
})
export class Shell {
  private readonly router = inject(Router);
  protected readonly store = inject(Store);
  protected readonly live = inject(Live);
  protected readonly permissions = inject(Permissions);

  protected readonly menu = signal(false);
  protected readonly loading = computed(() => this.router.currentNavigation() !== null);
  protected readonly links = computed(() =>
    LINKS.filter(({ any }) => any.some((permission) => this.permissions.can(permission))),
  );
  protected readonly liveLabel = computed(() => LIVE_STATE_LABELS[this.live.state()]);
  protected readonly lastEvent = computed(() => {
    const at = this.live.lastEventAt();
    return at === null ? 'sin cambios aún' : `último ${this.store.time(at)}`;
  });

  constructor() {
    const document = inject(DOCUMENT);
    const scheme = inject(Scheme);
    effect(() => {
      const brand = this.store.brand();
      if (brand === null) return;
      scheme.defaultTo(brand.scheme);
      document.querySelector('link[rel="icon"]')?.setAttribute('href', brand.icons.favicon);
    });
    this.live.start();
    void this.store.load();
  }

  /** Si el foco estaba en la cuenta, vuelve a su botón: el menú que lo tenía desaparece. */
  protected escape(event: Event): void {
    this.menu.set(false);
    const account = (event.target as Element).closest('.account');
    (account?.firstElementChild as HTMLElement | undefined)?.focus();
  }

  protected closeMenu(event: Event): void {
    if (!(event.target as Element).closest('.account')) this.menu.set(false);
  }
}
