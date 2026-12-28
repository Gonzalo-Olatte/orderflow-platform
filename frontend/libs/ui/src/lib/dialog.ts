import { afterNextRender, Component, ElementRef, inject, input, output } from '@angular/core';

/** Diálogo modal. Se crea abierto; Escape y "Volver" emiten `closed`. */
@Component({
  selector: 'of-dialog',
  template: `
    <dialog
      [class.wide]="wide()"
      (cancel)="$event.preventDefault(); closed.emit()"
      [attr.aria-label]="heading()"
    >
      <h2>{{ heading() }}</h2>
      <ng-content />
    </dialog>
  `,
  styles: `
    dialog {
      width: min(440px, calc(100vw - 32px));
      padding: 24px;
      border: 2px solid var(--line);
      border-radius: var(--radius);
      background: var(--card);
      color: var(--text);
      box-shadow: 0 24px 60px rgb(0 0 0 / 30%);
    }

    .wide {
      width: min(940px, calc(100vw - 32px));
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
  readonly wide = input(false);
  readonly closed = output();
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);

  constructor() {
    afterNextRender(() => {
      const dialog = this.host.nativeElement.firstElementChild as HTMLDialogElement;
      dialog.showModal();
      // El foco va al primer botón; en el celular eso deja el título fuera de la vista.
      dialog.scrollTop = 0;
    });
  }
}
