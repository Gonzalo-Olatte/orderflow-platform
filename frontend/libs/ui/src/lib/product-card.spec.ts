import { Component, signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ProductCard, ProductImage } from '@orderflow/ui';

const BOOTS = { url: '/fotos/botas.webp', alt: 'Botas de cuero sobre una roca' };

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
      [image]="image()"
      [changed]="changed()"
      [priceChanged]="priceChanged()"
      (opened)="opened()"
    >
      <button type="button" class="add">Agregar al carrito</button>
    </of-product-card>
  `,
})
class Host {
  readonly image = signal<ProductImage | null>(null);
  readonly changed = signal(false);
  readonly priceChanged = signal(false);
  readonly opened = vi.fn();
}

function render(image: ProductImage | null) {
  const fixture = TestBed.createComponent(Host);
  fixture.componentInstance.image.set(image);
  fixture.detectChanges();
  const element = fixture.nativeElement as HTMLElement;
  return { fixture, element, opened: fixture.componentInstance.opened };
}

function shownImage(element: HTMLElement) {
  const image = element.querySelector('img');
  return image && { url: image.getAttribute('src'), alt: image.alt };
}

function failImage(fixture: ComponentFixture<Host>) {
  (fixture.nativeElement as HTMLElement).querySelector('img')?.dispatchEvent(new Event('error'));
  fixture.detectChanges();
}

describe('ProductCard', () => {
  it('muestra foto, precio, atributos, código y stock del producto', () => {
    const { element } = render(BOOTS);

    expect(shownImage(element)).toEqual(BOOTS);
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

  it('sin foto, o si no carga, muestra la imagen genérica', () => {
    const generic = { url: '/assets/products/generic.webp', alt: 'Botas de trekking, sin foto' };
    expect(shownImage(render(null).element)).toEqual(generic);

    const { fixture, element } = render(BOOTS);
    failImage(fixture);
    expect(shownImage(element)).toEqual(generic);
  });

  it('si tampoco carga la genérica muestra un ícono, no una imagen rota', () => {
    const { fixture, element } = render(BOOTS);
    failImage(fixture);
    failImage(fixture);

    expect(shownImage(element)).toBeNull();
    expect(element.querySelector('of-product-photo of-icon')).not.toBeNull();
  });

  it('una foto nueva se muestra aunque la anterior no haya cargado', () => {
    const { fixture, element } = render(BOOTS);
    failImage(fixture);
    const other = { url: '/fotos/otras.webp', alt: 'Botas negras' };

    fixture.componentInstance.image.set(other);
    fixture.detectChanges();

    expect(shownImage(element)).toEqual(other);
  });

  it('la misma foto se vuelve a pedir solo cuando la vista entrega otro objeto', () => {
    const { fixture, element } = render(BOOTS);
    failImage(fixture);

    fixture.componentInstance.image.set(BOOTS);
    fixture.detectChanges();
    expect(shownImage(element)?.url).toBe('/assets/products/generic.webp');

    fixture.componentInstance.image.set({ ...BOOTS });
    fixture.detectChanges();
    expect(shownImage(element)).toEqual(BOOTS);
  });

  it('se resalta mientras la vista dice que acaba de cambiar', () => {
    const { fixture, element } = render(null);
    const card = element.querySelector('of-product-card');
    expect(card?.classList).not.toContain('changed');

    fixture.componentInstance.changed.set(true);
    fixture.detectChanges();

    expect(card?.classList).toContain('changed');
  });

  it('resalta el precio aparte de la cantidad', () => {
    const { fixture, element } = render(null);
    const price = element.querySelector('.price');
    expect(price?.classList).not.toContain('changed');

    fixture.componentInstance.priceChanged.set(true);
    fixture.detectChanges();

    expect(price?.classList).toContain('changed');
    expect(element.querySelector('of-product-card')?.classList).not.toContain('changed');
  });

  it('el nombre abre el producto; los botones de la vista hacen solo lo suyo', () => {
    const { element, opened } = render(null);

    element.querySelector<HTMLElement>('.add')?.click();
    expect(opened).not.toHaveBeenCalled();

    element.querySelector<HTMLElement>('h2 button')?.click();
    expect(opened).toHaveBeenCalledOnce();
  });
});
