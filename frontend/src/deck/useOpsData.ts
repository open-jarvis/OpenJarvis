import { useCallback, useEffect, useState } from 'react';
import {
  checkHealth,
  fetchAvailableTools,
  fetchManagedAgents,
  fetchModels,
  fetchServerInfo,
  fetchTemplates,
} from '../lib/api';
import type { AgentTemplate, ManagedAgent, ToolInfo } from '../lib/api';
import { listConnectors } from '../lib/connectors-api';
import type { ConnectorInfo } from '../types/connectors';
import type { ModelInfo, ServerInfo } from '../types';

export interface OpsData {
  health: boolean | null;
  info: ServerInfo | null;
  agents: ManagedAgent[];
  models: ModelInfo[];
  templates: AgentTemplate[];
  connectors: ConnectorInfo[];
  tools: ToolInfo[];
  loading: boolean;
  error: string | null;
}

const EMPTY: OpsData = {
  health: null,
  info: null,
  agents: [],
  models: [],
  templates: [],
  connectors: [],
  tools: [],
  loading: true,
  error: null,
};

/**
 * Single read path for every backend surface the deck touches. Every request
 * goes through apiFetch inside lib/api, so auth headers and the configured API
 * base URL behave exactly like the rest of the app. Individual failures are
 * tolerated: one unavailable subsystem never blanks the whole console.
 */
export function useOpsData(autoRefreshMs = 15000) {
  const [data, setData] = useState<OpsData>(EMPTY);

  const refresh = useCallback(async () => {
    const [health, info, agents, models, templates, connectors, tools] = await Promise.allSettled([
      checkHealth(),
      fetchServerInfo(),
      fetchManagedAgents(),
      fetchModels(),
      fetchTemplates(),
      listConnectors(),
      fetchAvailableTools(),
    ]);
    const failed = [agents, models, templates, connectors, tools].filter((r) => r.status === 'rejected').length;
    setData({
      health: health.status === 'fulfilled' ? health.value : false,
      info: info.status === 'fulfilled' ? info.value : null,
      agents: agents.status === 'fulfilled' ? agents.value : [],
      models: models.status === 'fulfilled' ? models.value : [],
      templates: templates.status === 'fulfilled' ? templates.value : [],
      connectors: connectors.status === 'fulfilled' ? connectors.value : [],
      tools: tools.status === 'fulfilled' ? tools.value : [],
      loading: false,
      error: failed ? `${failed} subsystem${failed === 1 ? '' : 's'} unreachable` : null,
    });
  }, []);

  useEffect(() => {
    void refresh();
    if (!autoRefreshMs) return;
    const timer = setInterval(() => void refresh(), autoRefreshMs);
    return () => clearInterval(timer);
  }, [refresh, autoRefreshMs]);

  return { ...data, refresh };
}
