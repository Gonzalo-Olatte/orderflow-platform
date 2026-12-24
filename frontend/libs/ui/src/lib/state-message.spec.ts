import { TestBed } from '@angular/core/testing';
import { StateMessage } from '@orderflow/ui';

function render(actionLabel?: string) {
  const fixture = TestBed.createComponent(StateMessage);
  fixture.componentRef.setInput('heading', 'Carrito');
  fixture.componentRef.setInput('message', 'Tu carrito está vacío');
  fixture.componentRef.setInput('actionLabel', actionLabel);
  fixture.detectChanges();
  return { component: fixture.componentInstance, element: fixture.nativeElement as HTMLElement };
}

describe('StateMessage', () => {
  it('muestra el título y el mensaje, sin botón si no hay acción', () => {
    const { element } = render();

    expect(element.querySelector('h1')?.textContent).toBe('Carrito');
    expect(element.querySelector('p')?.textContent).toBe('Tu carrito está vacío');
    expect(element.querySelector('button')).toBeNull();
  });

  it('avisa cuando se pulsa la acción', () => {
    const { component, element } = render('Reintentar');
    const pressed = vi.fn();
    component.action.subscribe(pressed);

    const button = element.querySelector('button');
    expect(button?.textContent).toBe('Reintentar');
    button?.click();

    expect(pressed).toHaveBeenCalledOnce();
  });
});
