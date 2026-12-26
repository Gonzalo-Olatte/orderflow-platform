import { Routes } from '@angular/router';

const loadComponent = () => import('./orders-page').then((m) => m.OrdersPage);

/** Rutas hijas que el shell monta bajo la dirección de esta vista. */
export const routes: Routes = [
  { path: '', loadComponent },
  { path: ':id', loadComponent },
];
