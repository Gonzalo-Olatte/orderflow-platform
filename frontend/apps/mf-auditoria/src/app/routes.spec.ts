import { TestBed } from '@angular/core/testing';
import { provideRouter, withComponentInputBinding, withRouterConfig } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { routes } from './routes';

describe('rutas de mf-auditoria', () => {
  it.each([
    ['/auditoria', 'Auditoría'],
    ['/ordenes/7f3a/auditoria', 'Auditoría de la orden 7f3a'],
  ])('%s muestra "%s"', async (url, heading) => {
    TestBed.configureTestingModule({
      providers: [
        provideRouter(
          [
            { path: 'auditoria', children: routes },
            { path: 'ordenes/:id/auditoria', children: routes },
          ],
          withComponentInputBinding({ queryParams: false }),
          withRouterConfig({ paramsInheritanceStrategy: 'always' }),
        ),
      ],
    });
    const harness = await RouterTestingHarness.create(url);

    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe(heading);
  });
});
