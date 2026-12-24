import { initFederation } from '@angular-architects/native-federation';

// Solo se registra el propio shell: cada remoto se registra al entrar a su ruta, así que el
// arranque no espera a ninguno ni falla si uno no responde.
initFederation(
  {},
  { hostRemoteEntry: { url: './remoteEntry.json' }, strict: { strictRemoteEntry: true } },
)
  .then(async (federation) => (await import('./bootstrap')).bootstrap(federation))
  .catch((error: unknown) => {
    console.error(error);
    const message = document.querySelector('.boot');
    if (message) {
      message.textContent =
        'No pudimos abrir el panel. Recarga la página para intentarlo de nuevo.';
    }
  });
