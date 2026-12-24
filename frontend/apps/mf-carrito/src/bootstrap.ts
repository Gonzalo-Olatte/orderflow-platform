// Abre este remoto solo, sin el shell, para desarrollarlo por separado.
import { Component } from '@angular/core';
import { bootstrapApplication } from '@angular/platform-browser';
import { provideRouter, RouterOutlet, withComponentInputBinding } from '@angular/router';
import { routes } from './app/routes';

@Component({ selector: 'of-root', imports: [RouterOutlet], template: '<router-outlet />' })
class Root {}

bootstrapApplication(Root, {
  providers: [provideRouter(routes, withComponentInputBinding({ queryParams: false }))],
}).catch((error: unknown) => {
  console.error(error);
});
