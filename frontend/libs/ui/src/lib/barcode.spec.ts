import { TestBed } from '@angular/core/testing';
import { Barcode } from '@orderflow/ui';

function render(value: string) {
  const fixture = TestBed.createComponent(Barcode);
  fixture.componentRef.setInput('value', value);
  fixture.detectChanges();
  return fixture.nativeElement as HTMLElement;
}

/** Lee el dibujo como un lector: ancho de cada barra y del espacio que la sigue. */
function strokes(element: HTMLElement): string {
  const path = element.querySelector('path')?.getAttribute('d') ?? '';
  const bars = [...path.matchAll(/M(\d+) 0h(\d+)/g)].map(([, x, width]) => [
    Number(x),
    Number(width),
  ]);
  return bars
    .map(([x = 0, width = 0], index) => {
      const next = bars[index + 1]?.[0];
      return `${String(width)}${next === undefined ? '' : String(next - x - width)}`;
    })
    .join('');
}

describe('Barcode', () => {
  it('dibuja Code 39: el texto entre dos asteriscos, con el texto debajo', () => {
    const element = render('a');

    // Tabla del estándar: * es 1311313111 y A es 3111131131, con un espacio angosto entre ambos.
    expect(strokes(element)).toBe('1311313111' + '3111131131' + '131131311');
    expect(element.querySelector('svg')?.getAttribute('viewBox')).toBe('0 0 47 40');
    expect(element.textContent.trim()).toBe('a');
  });

  it('con un carácter que Code 39 no tiene muestra solo el texto', () => {
    const element = render('AÑO-1');

    expect(element.querySelector('svg')).toBeNull();
    expect(element.textContent.trim()).toBe('AÑO-1');
  });
});
