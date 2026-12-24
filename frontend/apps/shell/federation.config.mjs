import { withNativeFederation } from '@angular-architects/native-federation/config';
import { features, shared, sharedMappings, skip } from '../../federation.shared.mjs';

export default withNativeFederation({
  name: 'shell',
  shared,
  sharedMappings,
  skip,
  // El shell publica todas las librerías, aunque él no las use. Así ningún remoto depende de una
  // copia servida por otro remoto, que podría caerse.
  features: { ...features, ignoreUnusedDeps: false },
});
