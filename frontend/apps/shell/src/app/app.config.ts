import {
  ApplicationConfig,
  ErrorHandler,
  inject,
  provideBrowserGlobalErrorListeners,
} from '@angular/core';
import {
  provideRouter,
  withComponentInputBinding,
  withNavigationErrorHandler,
  withRouterConfig,
} from '@angular/router';
import { ApiConfig, provideApi } from '@orderflow/api';
import { provideLive } from '@orderflow/live';
import { routes } from './app.routes';
import { PanelErrorHandler } from './panel-error-handler';
import { Federation, FEDERATION } from './remote-loader';
import { REVIEW } from './review-bar';
import { ViewFailure } from './view-failure';

export function appConfig(federation: Federation, api: ApiConfig): ApplicationConfig {
  return {
    providers: [
      { provide: FEDERATION, useValue: federation },
      { provide: ErrorHandler, useClass: PanelErrorHandler },
      provideBrowserGlobalErrorListeners(),
      provideApi(api),
      provideLive(api.auditUrl),
      { provide: REVIEW, useValue: api.review === true },
      provideRouter(
        routes,
        // Solo los parámetros de la ruta: `?id=…` no debe pasar por un número de orden.
        withComponentInputBinding({ queryParams: false }),
        withRouterConfig({ paramsInheritanceStrategy: 'always' }),
        withNavigationErrorHandler((event) => inject(ViewFailure).handle(event)),
      ),
    ],
  };
}
