import { withNativeFederation } from '@angular-architects/native-federation/config';
import { features, shared, sharedMappings, skip } from '../../federation.shared.mjs';

export default withNativeFederation({
  name: 'mf-carrito',
  exposes: { './routes': './apps/mf-carrito/src/app/routes.ts' },
  shared,
  sharedMappings,
  skip,
  features,
});
