import { LIVE_STATE_LABELS } from '@orderflow/live';

describe('LIVE_STATE_LABELS', () => {
  it('tiene el texto de cada estado de la conexión', () => {
    expect(LIVE_STATE_LABELS).toEqual({
      connected: 'En vivo',
      reconnecting: 'Reconectando…',
      offline: 'Sin conexión',
    });
  });
});
