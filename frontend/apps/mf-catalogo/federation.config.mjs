import { withNativeFederation } from '@angular-architects/native-federation/config';
import { features, shared, sharedMappings, skip } from '../../federation.shared.mjs';

export default withNativeFederation({
  name: 'mf-catalogo',
  exposes: { './routes': './apps/mf-catalogo/src/app/routes.ts' },
  shared,
  sharedMappings,
  skip,
  features,
});
