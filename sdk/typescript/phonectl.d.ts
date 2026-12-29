import type { PhoneCtlError } from "./phonectl.mjs";

export class PhoneCtlError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown);
}

export type Json = Record<string, any>;

export class PhoneCtlClient {
  constructor(baseUrl?: string, token?: string, opts?: { timeoutMs?: number });
  readonly baseUrl: string;
  readonly token: string;
  headers(extra?: Record<string, string>): Record<string, string>;
  streamUrl(deviceId: string): string;
  request(method: string, path: string, opts?: { json?: unknown; params?: Record<string, unknown>; raw?: boolean; timeoutMs?: number }): Promise<any>;
  health(): Promise<Json>;
  devices(): Promise<Json[]>;
  device(id: string): Promise<Json>;
  observe(id: string): Promise<Json>;
  screenshot(id: string): Promise<Uint8Array>;
  tap(id: string, x: number, y: number, norm?: boolean): Promise<Json>;
  swipe(id: string, x1: number, y1: number, x2: number, y2: number, durationMs?: number, norm?: boolean): Promise<Json>;
  tapText(id: string, target: string, by?: string): Promise<Json>;
  typeText(id: string, text: string): Promise<Json>;
  runFlow(name: string, deviceId?: string, vars?: Json): Promise<Json>;
  runStatus(runId: string): Promise<Json>;
  runReport(runId: string): Promise<string>;
  waitRun(runId: string, timeoutMs?: number, intervalMs?: number): Promise<Json>;
  targets(): Promise<Json>;
  setAlias(id: string, alias: string): Promise<Json>;
  saveGroup(name: string, deviceIds: string[], append?: boolean): Promise<Json>;
  deleteGroup(name: string): Promise<Json>;
  groupAction(group: string, deviceIds: string[], action: string, params?: Json, jitterMs?: number): Promise<Json>;
  groupScript(group: string, opts?: { source?: string; scriptId?: string; params?: unknown; deviceIds?: string[]; waitS?: number; encrypt?: boolean; maxWorkers?: number }): Promise<Json>;
  agents(): Promise<Json>;
  callAgent(agentId: string, method: string, params?: Json, timeout?: number): Promise<any>;
  runScript(agentId: string, source?: string, opts?: { scriptId?: string; params?: unknown; waitS?: number; encrypt?: boolean }): Promise<Json>;
  uiTemplates(): Promise<Json[]>;
  saveUiTemplate(t: Json): Promise<Json>;
  deleteUiTemplate(id: string): Promise<Json>;
  chat(goal: string | null, opts?: { template?: string; deviceId?: string; devices?: unknown; dryRun?: boolean; maxSteps?: number; maxDevices?: number; maxTokens?: number; timeoutMs?: number }): AsyncGenerator<Json>;
  chatRun(goal: string | null, opts?: Json): Promise<{ events: Json[]; done: Json }>;
}
