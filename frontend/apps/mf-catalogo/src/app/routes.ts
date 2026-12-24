import { Routes } from '@angular/router';

/** Rutas hijas que el shell monta bajo la dirección de esta vista. */
export const routes: Routes = [
  { path: '', loadComponent: () => import('./catalog-page').then((m) => m.CatalogPage) },
];
