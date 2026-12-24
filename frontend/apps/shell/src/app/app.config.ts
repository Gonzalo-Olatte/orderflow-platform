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
import { routes } from './app.routes';
import { PanelErrorHandler } from './panel-error-handler';
import { Federation, FEDERATION } from './remote-loader';
import { ViewFailure } from './view-failure';

export function appConfig(federation: Federation, api: ApiConfig): ApplicationConfig {
  return {
    providers: [
      { provide: FEDERATION, useValue: federation },
      { provide: ErrorHandler, useClass: PanelErrorHandler },
      provideBrowserGlobalErrorListeners(),
      provideApi(api),
      provideRouter(
        routes,
        withComponentInputBinding(),
        withRouterConfig({ paramsInheritanceStrategy: 'always' }),
        withNavigationErrorHandler((event) => inject(ViewFailure).handle(event)),
      ),
    ],
  };
}
