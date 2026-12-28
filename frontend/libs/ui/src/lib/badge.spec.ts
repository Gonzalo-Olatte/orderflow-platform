import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Badge } from '@orderflow/ui';

@Component({
  imports: [Badge],
  template: `<of-badge tone="ok" icon="check">Con stock</of-badge><of-badge>Borrador</of-badge>`,
})
class Host {}

describe('Badge', () => {
  it('dice el estado con texto; el color y el ícono solo acompañan', () => {
    const fixture = TestBed.createComponent(Host);
    fixture.detectChanges();
    const [stock, draft] = (fixture.nativeElement as HTMLElement).querySelectorAll('of-badge');

    expect(stock?.textContent.trim()).toBe('Con stock');
    expect(stock?.className).toBe('ok');
    expect(stock?.querySelector('of-icon')?.getAttribute('aria-hidden')).toBe('true');
    expect(draft?.textContent.trim()).toBe('Borrador');
    expect(draft?.className).toBe('neutral');
    expect(draft?.querySelector('of-icon')).toBeNull();
  });
});
