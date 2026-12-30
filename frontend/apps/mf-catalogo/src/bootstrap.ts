// Abre este remoto solo, sin el shell, para desarrollarlo por separado.
import { Component } from '@angular/core';
import { bootstrapApplication } from '@angular/platform-browser';
import { provideRouter, RouterOutlet, withComponentInputBinding } from '@angular/router';
import { provideApi } from '@orderflow/api';
import { provideLive } from '@orderflow/live';
import { routes } from './app/routes';

const AUDIT_URL = 'http://localhost:8001';

@Component({ selector: 'of-root', imports: [RouterOutlet], template: '<router-outlet />' })
class Root {}

bootstrapApplication(Root, {
  providers: [
    // Las APIs locales. Para que respondan, http://localhost:4201 debe estar en ALLOWED_ORIGINS.
    provideApi({ ordersUrl: 'http://localhost:8000', auditUrl: AUDIT_URL }),
    provideLive(AUDIT_URL),
    provideRouter(routes, withComponentInputBinding({ queryParams: false })),
  ],
}).catch((error: unknown) => {
  console.error(error);
});
