import { describe, expect, it } from 'vitest';
import { SOURCE_CATALOG } from './connectors';

describe('Outlook setup', () => {
  const outlook = SOURCE_CATALOG.find((source) => source.connector_id === 'outlook');

  it('asks for IMAP credentials instead of an Azure app registration', () => {
    expect(outlook?.inputFields).toMatchObject([
      { name: 'email', placeholder: expect.stringMatching(/email/i), type: 'text' },
      { name: 'password', placeholder: expect.stringMatching(/app password/i), type: 'password' },
    ]);
    expect(outlook?.description).toMatch(/IMAP/i);
    expect(outlook?.description).not.toMatch(/calendar/i);
  });

  it('explains the OAuth limitation in the shared setup steps', () => {
    const steps = outlook?.steps?.map((step) => step.label).join(' ');
    expect(outlook?.steps?.[0].label).toMatch(/Outlook\.com and Exchange Online require OAuth.*cannot connect/i);
    expect(outlook?.steps?.some((step) => step.url?.includes('portal.azure.com'))).toBe(false);
    expect(steps).not.toMatch(/app registration|client secret/i);
  });
});
