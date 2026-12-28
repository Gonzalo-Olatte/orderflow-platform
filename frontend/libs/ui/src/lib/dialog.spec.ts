import { TestBed } from '@angular/core/testing';
import { Dialog } from '@orderflow/ui';

describe('Dialog', () => {
  const original = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'showModal');

  afterEach(() => {
    if (original) Object.defineProperty(HTMLDialogElement.prototype, 'showModal', original);
    else Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  });

  it('se abre como modal y Escape avisa, sin cerrarse solo', async () => {
    // jsdom no implementa showModal.
    const showModal = vi.fn();
    HTMLDialogElement.prototype.showModal = showModal;
    const opener = document.body.appendChild(document.createElement('button'));
    opener.focus();
    const fixture = TestBed.createComponent(Dialog);
    fixture.componentRef.setInput('heading', 'Cancelar la orden');
    const closed = vi.fn();
    fixture.componentInstance.closed.subscribe(closed);
    await fixture.whenStable();
    const dialog = (fixture.nativeElement as HTMLElement).querySelector('dialog');

    expect(showModal).toHaveBeenCalledOnce();
    expect(dialog?.getAttribute('aria-label')).toBe('Cancelar la orden');

    const escape = new Event('cancel', { cancelable: true });
    dialog?.dispatchEvent(escape);

    expect(closed).toHaveBeenCalledOnce();
    expect(escape.defaultPrevented).toBe(true);

    // Tras varios Escape seguidos el navegador lo cierra igual: la vista también se entera.
    dialog?.dispatchEvent(new Event('cancel'));
    dialog?.dispatchEvent(new Event('close'));
    expect(closed).toHaveBeenCalledTimes(2);

    opener.blur();
    fixture.destroy();
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });
});
