import { provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { provideApi } from '@orderflow/api';
import { Live } from '@orderflow/live';
import { NEVER } from 'rxjs';
import { routes } from './routes';

describe('rutas de mf-catalogo', () => {
  it('muestra la vista en su dirección base', async () => {
    TestBed.configureTestingModule({
      providers: [
        provideRouter(routes),
        provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
        provideHttpClientTesting(),
        { provide: Live, useValue: { stock: () => NEVER } },
      ],
    });
    const harness = await RouterTestingHarness.create('/');
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe('Catálogo y stock');
  });
});
