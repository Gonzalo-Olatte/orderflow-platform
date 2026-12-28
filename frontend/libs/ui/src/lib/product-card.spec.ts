import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { ProductCard } from '@orderflow/ui';

@Component({
  imports: [ProductCard],
  template: `
    <of-product-card
      name="Botas de trekking"
      sku="AND-BOT-014"
      price="$131.990"
      status="Con stock"
      tone="ok"
      availableNote="disponibles"
      [available]="29"
      [tags]="['Cuero', '42']"
      [photo]="photo"
      (opened)="opened()"
    >
      <button type="button" class="add">Agregar al carrito</button>
    </of-product-card>
  `,
})
class Host {
  photo: string | null = '/fotos/botas.webp';
  readonly opened = vi.fn();
}

function render(photo: string | null) {
  const fixture = TestBed.createComponent(Host);
  fixture.componentInstance.photo = photo;
  fixture.detectChanges();
  const element = fixture.nativeElement as HTMLElement;
  return { fixture, element, opened: fixture.componentInstance.opened };
}

describe('ProductCard', () => {
  it('muestra foto, precio, atributos, código y stock del producto', () => {
    const { element } = render('/fotos/botas.webp');

    const photo = element.querySelector('img');
    expect(photo?.getAttribute('src')).toBe('/fotos/botas.webp');
    expect(photo?.alt).toBe('Botas de trekking');
    expect(element.querySelector('h2')?.textContent.trim()).toBe('Botas de trekking');
    expect(element.querySelector('.price')?.textContent).toBe('$131.990');
    expect([...element.querySelectorAll('li')].map((tag) => tag.textContent)).toEqual([
      'Cuero',
      '42',
    ]);
    expect(element.querySelector('of-barcode')?.textContent.trim()).toBe('AND-BOT-014');
    expect(element.querySelector('of-badge')?.textContent.trim()).toBe('Con stock');
    expect(element.querySelector('.count')?.textContent.trim()).toMatch(/^29\s*disponibles$/);
  });

  it('si la foto no carga también muestra el ícono', () => {
    const { fixture, element } = render('/fotos/rota.webp');

    element.querySelector('img')?.dispatchEvent(new Event('error'));
    fixture.detectChanges();

    expect(element.querySelector('img')).toBeNull();
    expect(element.querySelector('of-product-photo of-icon')).not.toBeNull();
  });

  it('sin foto muestra un ícono, no una imagen rota', () => {
    const { element } = render(null);

    expect(element.querySelector('img')).toBeNull();
    expect(element.querySelector('of-product-photo of-icon')).not.toBeNull();
  });

  it('el nombre abre el producto; los botones de la vista hacen solo lo suyo', () => {
    const { element, opened } = render(null);

    element.querySelector<HTMLElement>('.add')?.click();
    expect(opened).not.toHaveBeenCalled();

    element.querySelector<HTMLElement>('h2 button')?.click();
    expect(opened).toHaveBeenCalledOnce();
  });
});
