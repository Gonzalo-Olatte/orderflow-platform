import { afterNextRender, Component, ElementRef, input, output, viewChild } from '@angular/core';

/** Diálogo modal. Se crea abierto; Escape y "Volver" emiten `closed`. */
@Component({
  selector: 'of-dialog',
  template: `
    <dialog #dialog (cancel)="$event.preventDefault(); closed.emit()" [attr.aria-label]="heading()">
      <h2>{{ heading() }}</h2>
      <ng-content />
    </dialog>
  `,
  styles: `
    dialog {
      width: min(440px, calc(100vw - 32px));
      padding: 24px;
      border: 0;
      border-radius: var(--radius);
      background: var(--card);
      color: var(--text);
      box-shadow: 0 24px 60px rgb(0 0 0 / 30%);
    }

    dialog[open] {
      display: flex;
      flex-direction: column;
      gap: 16px;
    }

    dialog::backdrop {
      background: rgb(15 15 20 / 50%);
    }
  `,
})
export class Dialog {
  readonly heading = input.required<string>();
  readonly closed = output();
  private readonly dialog = viewChild.required<ElementRef<HTMLDialogElement>>('dialog');

  constructor() {
    afterNextRender(() => {
      this.dialog().nativeElement.showModal();
    });
  }
}
