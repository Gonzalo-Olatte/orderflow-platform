import { Component } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { ToastOutlet } from '@orderflow/ui';

@Component({
  selector: 'of-root',
  imports: [RouterLink, RouterLinkActive, RouterOutlet, ToastOutlet],
  templateUrl: './shell.html',
  styleUrl: './shell.css',
})
export class Shell {
  protected readonly links = [
    { path: '/catalogo', label: 'Catálogo y stock' },
    { path: '/carrito', label: 'Carrito' },
    { path: '/ordenes', label: 'Órdenes' },
    { path: '/auditoria', label: 'Auditoría' },
  ];
}
