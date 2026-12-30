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

  it('la ilustración es un adorno: si no carga, desaparece, y otra se vuelve a intentar', () => {
    const fixture = TestBed.createComponent(StateMessage);
    fixture.componentRef.setInput('heading', 'Carrito');
    fixture.componentRef.setInput('message', 'Tu carrito está vacío');
    const element = fixture.nativeElement as HTMLElement;
    const show = (image: string) => {
      fixture.componentRef.setInput('image', image);
      fixture.detectChanges();
      return element.querySelector('img');
    };

    const image = show('/vacio.svg');
    expect(image?.getAttribute('src')).toBe('/vacio.svg');
    expect(image?.alt).toBe('');
    image?.dispatchEvent(new Event('error'));
    fixture.detectChanges();
    expect(element.querySelector('img')).toBeNull();

    expect(show('/otra.svg')?.getAttribute('src')).toBe('/otra.svg');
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
