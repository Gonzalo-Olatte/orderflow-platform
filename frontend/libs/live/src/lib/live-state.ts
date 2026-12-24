/** Estados de la conexión en vivo (docs/ui-spec.md §6). */
export type LiveState = 'connected' | 'reconnecting' | 'offline';

/** Texto del indicador para cada estado. */
export const LIVE_STATE_LABELS: Readonly<Record<LiveState, string>> = {
  connected: 'En vivo',
  reconnecting: 'Reconectando…',
  offline: 'Sin conexión',
};
