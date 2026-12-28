import { TestBed } from '@angular/core/testing';
import { Scheme, SchemeSwitch } from '@orderflow/ui';

function setup({ systemIsDark = false } = {}) {
  vi.stubGlobal('matchMedia', () => ({ matches: systemIsDark }));
  const scheme = TestBed.inject(Scheme);
  return {
    scheme,
    applied: () => {
      TestBed.tick();
      return document.documentElement.dataset['scheme'];
    },
  };
}

describe('modo claro u oscuro', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    delete document.documentElement.dataset['scheme'];
  });

  it.each([
    [false, 'light'],
    [true, 'dark'],
  ])('sin elección usa el del equipo (oscuro: %s)', (systemIsDark, expected) => {
    expect(setup({ systemIsDark }).applied()).toBe(expected);
  });

  it('el de la tienda manda sobre el del equipo', () => {
    const { scheme, applied } = setup({ systemIsDark: true });

    scheme.defaultTo('light');
    expect(applied()).toBe('light');
    scheme.defaultTo('dark');
    expect(applied()).toBe('dark');
  });

  it('lo que eligió la persona manda sobre todo y se recuerda', () => {
    const first = setup({ systemIsDark: true });
    first.scheme.use(false);
    first.scheme.defaultTo('dark');
    expect(first.applied()).toBe('light');

    TestBed.resetTestingModule();
    expect(setup({ systemIsDark: true }).applied()).toBe('light');
  });

  it('el selector marca la opción activa', () => {
    const { applied } = setup();
    const fixture = TestBed.createComponent(SchemeSwitch);
    const buttons = () => {
      fixture.detectChanges();
      return [...(fixture.nativeElement as HTMLElement).querySelectorAll('button')];
    };
    const active = () =>
      buttons()
        .filter((button) => button.getAttribute('aria-pressed') === 'true')
        .map((button) => button.textContent.trim());

    expect(active()).toEqual(['Claro']);
    buttons()[1]?.click();
    expect(active()).toEqual(['Oscuro']);
    expect(applied()).toBe('dark');
    buttons()[0]?.click();
    expect(active()).toEqual(['Claro']);
  });
});
