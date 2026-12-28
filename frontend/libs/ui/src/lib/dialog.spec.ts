import { TestBed } from '@angular/core/testing';
import { Dialog } from '@orderflow/ui';

describe('Dialog', () => {
  it('se abre como modal desde arriba y Escape avisa, sin cerrarse solo', async () => {
    // jsdom no implementa showModal.
    const showModal = vi.fn();
    HTMLDialogElement.prototype.showModal = showModal;
    const fixture = TestBed.createComponent(Dialog);
    fixture.componentRef.setInput('heading', 'Cancelar la orden');
    const closed = vi.fn();
    fixture.componentInstance.closed.subscribe(closed);
    await fixture.whenStable();
    const dialog = (fixture.nativeElement as HTMLElement).querySelector('dialog');

    expect(showModal).toHaveBeenCalledOnce();
    expect(dialog?.scrollTop).toBe(0);
    expect(dialog?.getAttribute('aria-label')).toBe('Cancelar la orden');

    const escape = new Event('cancel', { cancelable: true });
    dialog?.dispatchEvent(escape);

    expect(closed).toHaveBeenCalledOnce();
    expect(escape.defaultPrevented).toBe(true);
  });
});
