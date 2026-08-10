import type {
  FaultsApiFaultsGetResponse,
  ProvidersApiProvidersGetResponse,
  TrafficApiTrafficGetResponse,
} from "./generated/types.gen";

type ProvidersResponse = ProvidersApiProvidersGetResponse;
type TrafficResponse = TrafficApiTrafficGetResponse;
type FaultsResponse = FaultsApiFaultsGetResponse;

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export type FaultCreate = {
  provider: string;
  operation: string;
  times: number;
  effect: { type: "http_error"; status: number };
  then: { type: "normal" };
};

export const api = {
  providers: () => request<ProvidersResponse>("/api/providers"),
  providerState: (provider: string) =>
    request<Record<string, unknown>>(`/api/providers/${provider}/state`),
  traffic: (provider?: string) =>
    request<TrafficResponse>(`/api/traffic${provider ? `?provider=${provider}` : ""}`),
  clearTraffic: (provider: string) =>
    request<void>(`/api/traffic?provider=${provider}`, { method: "DELETE" }),
  faults: (provider?: string) =>
    request<FaultsResponse>(`/api/faults${provider ? `?provider=${provider}` : ""}`),
  createFault: (payload: FaultCreate) =>
    request<Record<string, unknown>>("/api/faults", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
    }),
  deleteFault: (faultId: string) => request<void>(`/api/faults/${faultId}`, { method: "DELETE" }),
  resetProvider: (provider: string) =>
    request<{ status: string }>(`/api/providers/${provider}/reset`, { method: "POST" }),
  reset: () => request<{ status: string }>("/api/reset", { method: "POST" }),
};
