// Ultra-lightweight SEP-1865 (MCP Apps 2026-01-26) postMessage bridge.
// Implements the exact wire protocol of @modelcontextprotocol/ext-apps without bundling 600KB of OAuth/Zod/SSE code.

export type HostContext = {
  theme?: 'light' | 'dark';
  styles?: { variables?: Record<string, string | undefined>; css?: { fonts?: string } };
  displayMode?: string;
  locale?: string;
  platform?: string;
  [key: string]: unknown;
};

export type ToolResultPayload = {
  content?: Array<{ type: string; text?: string }>;
  structuredContent?: Record<string, unknown>;
  isError?: boolean;
};

type PendingCall = {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
};

export function applyDocumentTheme(theme: string): void {
  const el = document.documentElement;
  el.setAttribute('data-theme', theme);
  el.style.colorScheme = theme;
}

export function applyHostStyleVariables(vars: Record<string, string | undefined>): void {
  const style = document.documentElement.style;
  for (const [k, v] of Object.entries(vars)) {
    if (v !== undefined) style.setProperty(k, v);
  }
}

export class LiteMcpApp {
  private readonly appInfo: { name: string; version: string };
  private readonly pending = new Map<number, PendingCall>();
  private nextId = 1;
  private hostCapabilities: Record<string, unknown> | undefined;
  private hostContext: HostContext | undefined;
  private connected = false;

  ontoolinput?: (params: { arguments?: Record<string, unknown> }) => void;
  ontoolresult?: (result: ToolResultPayload) => void;
  ontoolcancelled?: (params: { reason?: string }) => void;
  onhostcontextchanged?: (ctx: HostContext) => void;
  onteardown?: () => void | Promise<void>;

  constructor(appInfo: { name: string; version: string }) {
    this.appInfo = appInfo;
  }

  getHostCapabilities(): Record<string, unknown> | undefined {
    return this.hostCapabilities;
  }

  getHostContext(): HostContext | undefined {
    return this.hostContext;
  }

  private post(msg: Record<string, unknown>): void {
    window.parent.postMessage(msg, '*');
  }

  private handleMessage = (ev: MessageEvent): void => {
    if (ev.source && ev.source !== window.parent) return;
    const data = ev.data;
    if (!data || typeof data !== 'object' || data.jsonrpc !== '2.0') return;

    // Response to an outgoing request
    if (data.id !== undefined && data.method === undefined) {
      const id = Number(data.id);
      const slot = this.pending.get(id);
      if (!slot) return;
      this.pending.delete(id);
      clearTimeout(slot.timer);
      if (data.error) {
        const msg = typeof data.error.message === 'string' ? data.error.message : JSON.stringify(data.error);
        slot.reject(new Error(msg));
      } else {
        slot.resolve(data.result);
      }
      return;
    }

    // Incoming request from host (must reply)
    if (data.id !== undefined && typeof data.method === 'string') {
      if (data.method === 'ping') {
        this.post({ jsonrpc: '2.0', id: data.id, result: {} });
        return;
      }
      if (data.method === 'ui/resource-teardown') {
        Promise.resolve(this.onteardown?.()).finally(() => {
          this.post({ jsonrpc: '2.0', id: data.id, result: {} });
        });
        return;
      }
      this.post({
        jsonrpc: '2.0',
        id: data.id,
        error: { code: -32601, message: `Method not found: ${data.method}` },
      });
      return;
    }

    // Incoming notification from host
    if (typeof data.method === 'string') {
      const params = (data.params ?? {}) as Record<string, unknown>;
      switch (data.method) {
        case 'ui/notifications/tool-input':
          this.ontoolinput?.(params as { arguments?: Record<string, unknown> });
          break;
        case 'ui/notifications/tool-result':
          this.ontoolresult?.(params as ToolResultPayload);
          break;
        case 'ui/notifications/tool-cancelled':
          this.ontoolcancelled?.(params as { reason?: string });
          break;
        case 'ui/notifications/host-context-changed':
          this.hostContext = { ...(this.hostContext || {}), ...(params as HostContext) };
          this.onhostcontextchanged?.(params as HostContext);
          break;
      }
    }
  };

  request<T = Record<string, unknown>>(
    req: { method: string; params?: Record<string, unknown> },
    timeoutMs = 30000
  ): Promise<T> {
    const id = this.nextId++;
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Request timeout: ${req.method}`));
      }, timeoutMs);
      this.pending.set(id, { resolve: resolve as (v: unknown) => void, reject, timer });
      this.post({ jsonrpc: '2.0', id, method: req.method, params: req.params ?? {} });
    });
  }

  notify(method: string, params: Record<string, unknown> = {}): void {
    this.post({ jsonrpc: '2.0', method, params });
  }

  async connect(): Promise<void> {
    if (this.connected) return;
    this.connected = true;
    window.addEventListener('message', this.handleMessage);
    const res = await this.request<{
      hostCapabilities?: Record<string, unknown>;
      hostContext?: HostContext;
    }>({
      method: 'ui/initialize',
      params: {
        appCapabilities: {},
        appInfo: this.appInfo,
        protocolVersion: '2026-01-26',
      },
    });
    this.hostCapabilities = res?.hostCapabilities;
    this.hostContext = res?.hostContext;
    this.notify('ui/notifications/initialized', {});
    try {
      this.notify('ui/notifications/size-changed', {
        width: Math.ceil(window.innerWidth || 0),
        height: Math.ceil(document.documentElement.scrollHeight || 0),
      });
    } catch {}
  }

  callServerTool(params: { name: string; arguments?: Record<string, unknown> }): Promise<ToolResultPayload> {
    return this.request<ToolResultPayload>({ method: 'tools/call', params });
  }

  sendMessage(params: {
    role: 'user';
    content: Array<{ type: 'text'; text: string }>;
  }): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>({ method: 'ui/message', params });
  }
}
