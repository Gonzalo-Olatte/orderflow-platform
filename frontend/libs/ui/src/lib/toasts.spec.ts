import { TestBed } from '@angular/core/testing';
import { TOAST_DURATION_MS, ToastOutlet, Toasts } from '@orderflow/ui';

describe('avisos', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function setup() {
    const fixture = TestBed.createComponent(ToastOutlet);
    const element = fixture.nativeElement as HTMLElement;
    const texts = () => {
      fixture.detectChanges();
      return [...element.querySelectorAll('p')].map((item) => item.textContent);
    };
    return { toasts: TestBed.inject(Toasts), element, texts };
  }

  it('se anuncian a los lectores de pantalla sin interrumpir', () => {
    expect(setup().element.getAttribute('aria-live')).toBe('polite');
  });

  it('cada uno desaparece al cumplir su tiempo, sin llevarse a los demás', () => {
    const { toasts, texts } = setup();

    toasts.show('Stock ajustado');
    vi.advanceTimersByTime(TOAST_DURATION_MS - 1);
    toasts.show('Orden creada');
    expect(texts()).toEqual(['Stock ajustado', 'Orden creada']);

    vi.advanceTimersByTime(1);
    expect(texts()).toEqual(['Orden creada']);
  });

  it('no repite un aviso que sigue visible', () => {
    const { toasts, texts } = setup();

    toasts.show('Stock ajustado');
    toasts.show('Stock ajustado');
    expect(texts()).toEqual(['Stock ajustado']);

    vi.advanceTimersByTime(TOAST_DURATION_MS);
    toasts.show('Stock ajustado');
    expect(texts()).toEqual(['Stock ajustado']);
  });
});
