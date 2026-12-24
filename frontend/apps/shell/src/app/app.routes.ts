import { inject } from '@angular/core';
import { Route, Routes } from '@angular/router';
import { NotFoundPage, ViewErrorPage } from './pages';
import { RemoteLoader, RemoteName } from './remote-loader';
import { onlyAfterFailure, VIEW_ERROR_PATH } from './view-failure';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'catalogo' },
  remote('catalogo', 'mf-catalogo', 'Catálogo y stock'),
  remote('carrito', 'mf-carrito', 'Carrito'),
  // Las rutas de auditoría van antes que /ordenes: así funcionan aunque mf-ordenes esté caído.
  remote('auditoria', 'mf-auditoria', 'Auditoría'),
  remote('ordenes/:id/auditoria', 'mf-auditoria', 'Auditoría'),
  remote('ordenes', 'mf-ordenes', 'Órdenes'),
  {
    path: VIEW_ERROR_PATH,
    component: ViewErrorPage,
    canActivate: [onlyAfterFailure],
    runGuardsAndResolvers: 'always',
    title: 'Vista no disponible · OrderFlow',
  },
  { path: '**', component: NotFoundPage, title: 'Página no encontrada · OrderFlow' },
];

function remote(path: string, name: RemoteName, title: string): Route {
  return {
    path,
    title: `${title} · OrderFlow`,
    loadChildren: () => inject(RemoteLoader).routes(name),
  };
}
