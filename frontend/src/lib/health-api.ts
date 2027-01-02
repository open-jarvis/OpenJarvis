import { apiFetch } from './api';

// ---------------------------------------------------------------------------
// Health / connector documents API
// ---------------------------------------------------------------------------
//
// Reads what a connector has already ingested into the KnowledgeStore via
// GET /v1/connectors/{id}/documents. Used by the Health page to render Zepp
// workout and health metrics on the desktop. Like connectors-api.ts, every
// call goes through apiFetch() so the Bearer auth header is attached when a
// local API key is configured.

export interface HealthDocument {
  doc_id: string;
  source: string;
  doc_type: string;
  title: string;
  timestamp: string;
  url: string;
  /** Structured payload (object/array) for JSON documents, else a string. */
  content: unknown;
  metadata: Record<string, unknown>;
}

export interface ListDocumentsParams {
  docType?: string;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

/** Connector id whose ingested documents feed the Health page. */
export const ZEPP_HEALTH_CONNECTOR_ID = 'zepp_health';

export async function listConnectorDocuments(
  connectorId: string,
  params: ListDocumentsParams = {},
): Promise<HealthDocument[]> {
  const qs = new URLSearchParams();
  if (params.docType) qs.set('doc_type', params.docType);
  if (params.since) qs.set('since', params.since);
  if (params.until) qs.set('until', params.until);
  if (params.limit != null) qs.set('limit', String(params.limit));
  if (params.offset != null) qs.set('offset', String(params.offset));

  const query = qs.toString();
  const res = await apiFetch(
    `/v1/connectors/${encodeURIComponent(connectorId)}/documents${query ? `?${query}` : ''}`,
  );
  if (!res.ok) {
    throw new Error(`Failed to list documents for ${connectorId}: ${res.status}`);
  }
  const data = await res.json();
  return data.documents || [];
}

export async function listZeppDocuments(
  params: ListDocumentsParams = {},
): Promise<HealthDocument[]> {
  return listConnectorDocuments(ZEPP_HEALTH_CONNECTOR_ID, params);
}
