import { Routes, UrlSegment } from '@angular/router';

/**
 * Rutas hijas que el shell monta bajo la dirección de esta vista. La lista y el detalle son una sola ruta:
 * al elegir otra orden, la lista conserva su página y sus filtros.
 */
export const routes: Routes = [
  { path: 'nueva', loadComponent: () => import('./new-order-page').then((m) => m.NewOrderPage) },
  {
    matcher: listOrOrder,
    loadComponent: () => import('./orders-page').then((m) => m.OrdersPage),
  },
];

/** `''` o `:id`. */
function listOrOrder(segments: UrlSegment[]) {
  const [id, ...rest] = segments;
  if (rest.length > 0) return null;
  return { consumed: segments, posParams: id ? { id } : undefined };
}
