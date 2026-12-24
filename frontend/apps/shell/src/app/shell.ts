import { Component, computed, inject } from '@angular/core';
import { Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { ToastOutlet } from '@orderflow/ui';

@Component({
  selector: 'of-root',
  imports: [RouterLink, RouterLinkActive, RouterOutlet, ToastOutlet],
  templateUrl: './shell.html',
  styleUrl: './shell.css',
})
export class Shell {
  private readonly router = inject(Router);

  protected readonly loading = computed(() => this.router.currentNavigation() !== null);
  protected readonly links = [
    { path: '/catalogo', label: 'Catálogo y stock' },
    { path: '/carrito', label: 'Carrito' },
    { path: '/ordenes', label: 'Órdenes' },
    { path: '/auditoria', label: 'Auditoría' },
  ];
}
