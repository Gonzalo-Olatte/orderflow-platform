import type { NativeFederationResult } from '@angular-architects/native-federation';
import { bootstrapApplication } from '@angular/platform-browser';
import type { ApiConfig } from '@orderflow/api';
import { appConfig } from './app/app.config';
import { Shell } from './app/shell';

export async function bootstrap(federation: NativeFederationResult): Promise<void> {
  const response = await fetch('config.json', {
    cache: 'no-cache',
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) {
    throw new Error(`config.json respondió ${String(response.status)}`);
  }
  const config = (await response.json()) as ApiConfig;
  await bootstrapApplication(Shell, appConfig(federation, config));
}
