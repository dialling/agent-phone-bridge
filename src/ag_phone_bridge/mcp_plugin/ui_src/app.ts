import {
  LiteMcpApp,
  applyDocumentTheme,
  applyHostStyleVariables,
} from './mcp_bridge';

type DeviceInfo = {
  serial: string;
  platform: string;
  state: string;
  model: string;
  os_version: string;
  connection?: string;
  hint: string;
};

type TaskFolder = {
  task_id: string;
  name: string;
  status: string;
  folder_path: string;
  rel_path: string;
  inbound_path: string;
  task_md_path: string;
  file_uri: string;
  requirement: string;
  imported_files: Array<Record<string, unknown>>;
};

type PhoneFile = {
  remote_path: string;
  name: string;
  size_bytes: number;
  modified_hint: string;
  source: string;
  bundle_id?: string | null;
  metadata?: {
    title?: string;
    owner_name?: string;
    bvid?: string;
    handle?: number;
    display_path?: string;
  };
};

type PhoneFilePreview = {
  remote_path: string;
  thumb_uri?: string;
  preview_uri?: string;
  friendly_time?: string;
  origin_label?: string;
  chat_group?: string;
  chat_note?: string;
  ocr_snippet?: string;
  width?: number;
  height?: number;
};

type PhoneApp = {
  package?: string;
  bundle_id?: string;
  name?: string;
  file_sharing?: string;
};

type PhoneFilterChip = {
  id: string;
  label: string;
  group: 'all' | 'app' | 'system' | 'installed_only';
  paths: string[];
  package_name?: string;
  bundle_id?: string;
  extensions?: string[];
  installed?: boolean;
  has_shared_folder?: boolean;
};

type HarnessClientInfo = {
  id: string;
  name: string;
  detected: boolean;
  mcp_installed: boolean;
  config_path: string;
};

type ServerConfigInfo = {
  mode: 'lan' | 'official_relay' | 'custom_server';
  mode_label?: string;
  active_base_url: string;
  lan_url: string;
  official_relay_url: string;
  custom_server_url: string;
  uses_our_server?: boolean;
  zero_external_server?: boolean;
};

type PairingInfo = {
  gateway_running: boolean;
  base_url: string;
  lan_ip: string;
  port: number;
  token: string;
  iphone_url: string;
  android_url: string;
  mobile_url: string;
  iphone_qr_svg: string;
  android_qr_svg: string;
  mobile_qr_svg: string;
  server_config?: ServerConfigInfo;
  harnesses?: HarnessClientInfo[];
};

type KeepAwakeInfo = {
  ok?: boolean;
  supported?: boolean;
  enabled?: boolean;
  caffeinate_running?: boolean;
  lid_close_awake?: boolean;
  deep_sleep_helper_installed?: boolean;
  standby_mode?: 'deep_sleep' | 'instant';
  wake_interval_seconds?: number;
  estimated_standby_ratio?: number;
  on_battery?: boolean;
  battery_percent?: number | null;
  energy_hogs?: Array<{ name?: string; duration?: string }>;
  low_power_mode?: boolean;
  self_eco_mode?: boolean;
  system_low_power_mode?: boolean;
  legacy_system_lpm_dirty?: boolean;
  eco_throttled?: boolean;
  gui_ready?: boolean;
  lid_closed?: boolean;
  display_asleep?: boolean;
  display_off?: boolean;
  screen_locked?: boolean;
  brightness?: number | null;
  dimmed_by_bridge?: boolean;
  recommended_poll_ms?: number;
  energy_strategies?: string[];
  power_phase?: 'working' | 'standby' | 'deep_sleep' | 'off';
  active_work_jobs?: number;
  mode?: 'lid_gui_ready' | 'lid_low_power' | 'lid_close' | 'screen_off' | 'off';
  label?: string;
  detail?: string;
  message?: string;
};

type DashboardState = {
  workspace_root?: string;
  sandbox_root?: string;
  devices?: DeviceInfo[];
  devices_stale?: boolean;
  task_folders?: TaskFolder[];
  pairing?: PairingInfo;
  keep_awake?: KeepAwakeInfo;
  bound_conversation_id?: string;
};

const app = new LiteMcpApp({ name: 'Antigravity Phone Bridge', version: '0.2.2' });

let state: DashboardState = {};
let pairing: PairingInfo | null = null;
let activeTab: 'phone' | 'landrop' | 'pair' | 'tasks' = 'phone';
let pairPlatform: 'iphone' | 'android' = 'iphone';
let selectedServerMode: 'lan' | 'official_relay' | 'custom_server' = 'lan';
let lanDropState: Record<string, unknown> | null = null;
let lanDropSendTarget = '';
let activeCategory = 'all';
let phoneFilters: PhoneFilterChip[] = [];
let phoneFiltersSerial = '';
let phoneFiltersLoading = false;
let showInstalledOnlyChips = false;
let mcpConnected = false;
let canSendMessage = false;
let receivedInitialResult = false;
let bgRefreshInFlight = false;
let phoneFiles: PhoneFile[] = [];
let phoneFilePreviews: Record<string, PhoneFilePreview> = {};
let lightboxFile: PhoneFile | null = null;
let phoneApps: PhoneApp[] = [];
let phoneContextText = '';
let phoneContextLabel = '';
let lastScreenCapturePath = '';
let phoneTelemetry: Record<string, unknown> | null = null;
let selectedPhoneFiles: PhoneFile[] = [];
let selectedLocalFiles: Array<{ local_path: string; name: string }> = [];
let attachTelemetry = false;
let attachContextText = false;
let aiCmdBusy = false;
let aiJobPollTimer: number | null = null;
let liveActive = false;
let livePollTimer: number | null = null;
let liveSessionInfo: Record<string, unknown> | null = null;
const paneId = 'pane_' + Math.random().toString(36).slice(2, 10);
let boundConvId = '';
let panePollTimer: number | null = null;
let panePollDelayMs = 700;
let panePollBusy = false;
let paneConvsLoaded = false;

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

function escapeHtml(s: string): string {
  return String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatBytes(n: number): string {
  if (!n) return '0 B';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function setFeedback(text: string, tone: 'neutral' | 'ok' | 'warn' | 'err' = 'neutral') {
  const el = $<HTMLSpanElement>('status-msg');
  el.textContent = text;
  el.title = text;
  el.dataset.tone = tone;
}

function switchTab(tab: 'phone' | 'landrop' | 'pair' | 'tasks') {
  activeTab = tab;
  document.querySelectorAll<HTMLButtonElement>('[data-tab]').forEach((btn) => {
    const selected = btn.dataset.tab === tab;
    btn.setAttribute('aria-selected', selected ? 'true' : 'false');
    btn.classList.toggle('active', selected);
  });
  document.querySelectorAll<HTMLElement>('[data-panel]').forEach((pane) => {
    pane.hidden = pane.dataset.panel !== tab;
  });
  const dock = document.getElementById('ai-cmd-dock') as HTMLElement | null;
  if (dock) dock.hidden = !(tab === 'phone' || tab === 'landrop');
  if (tab === 'pair') {
    if (pairing) {
      renderPairing();
    } else {
      void loadPairingInfo();
    }
  } else if (tab === 'landrop') {
    void loadLanDropState('status');
  }
}

function renderPairing() {
  const box = $<HTMLDivElement>('pair-content');
  if (!pairing) {
    box.innerHTML = '<div class="empty-state"><p class="empty-sub">正在准备配对二维码</p></div>';
    return;
  }

  const baseInput = $<HTMLInputElement>('pair-base-url');
  const srvCfg = pairing.server_config;
  if (srvCfg) {
    selectedServerMode = srvCfg.mode || 'lan';
    syncServerModeUI(srvCfg);
  } else if (!baseInput.value) {
    baseInput.value = pairing.base_url;
  }

  const gwPill = $<HTMLSpanElement>('gw-status');
  gwPill.textContent = pairing.gateway_running ? '远程服务运行中' : '远程服务未启动';
  gwPill.dataset.tone = pairing.gateway_running ? 'ok' : 'warn';
  const startGwBtn = document.getElementById('btn-start-gw') as HTMLButtonElement | null;
  if (startGwBtn) startGwBtn.hidden = pairing.gateway_running;

  document.querySelectorAll<HTMLButtonElement>('[data-os]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.os === pairPlatform);
  });

  if (pairPlatform === 'iphone') {
    box.innerHTML = `
      <div class="pair-grid">
        <div class="qr-frame" aria-label="手机网页控制台二维码">${pairing.mobile_qr_svg}</div>
        <div class="pair-info">
          <p class="pair-title">扫码直达手机网页控制台（顶部可切 iPhone 快捷指令）</p>
          <p class="pair-desc">用手机相机或微信扫码即开控制台；点页面顶部「iPhone」可一键安装 4 个 Apple 官方签名快捷指令（轻点背面截屏 OCR、Siri 语音、微信分享、查进度）。</p>
          <code class="pair-url">${escapeHtml(pairing.mobile_url)}</code>
          <div class="pair-actions">
            <button id="btn-export-iphone" class="btn-primary btn-sm">导出 .shortcut 并在访达打开（隔空投送）</button>
            <button id="btn-save-qr" class="btn-ghost btn-sm">保存二维码</button>
            <button id="btn-copy-qr" class="btn-ghost btn-sm">复制二维码</button>
            <button id="btn-copy-url" class="btn-ghost btn-sm">复制链接</button>
          </div>
          <div id="export-progress" class="export-progress" hidden>
            <div class="progress-head">
              <span id="export-progress-label">准备导出</span>
              <span id="export-progress-pct" class="progress-pct">0%</span>
            </div>
            <div class="progress-track"><div id="export-progress-fill" class="progress-fill"></div></div>
          </div>
        </div>
      </div>`;
    $<HTMLButtonElement>('btn-export-iphone').onclick = () => void exportClientBundle('iphone');
    $<HTMLButtonElement>('btn-save-qr').onclick = () => void handleQrAction('save', 'mobile');
    $<HTMLButtonElement>('btn-copy-qr').onclick = () => void handleQrAction('copy', 'mobile');
    $<HTMLButtonElement>('btn-copy-url').onclick = () => void copyText(pairing!.mobile_url);
  } else {
    box.innerHTML = `
      <div class="pair-grid">
        <div class="qr-frame" aria-label="手机网页控制台二维码">${pairing.mobile_qr_svg}</div>
        <div class="pair-info">
          <p class="pair-title">扫码直达手机网页控制台（顶部可切 Android 插件与命令行）</p>
          <p class="pair-desc">用安卓手机扫码直达控制台；点页面顶部「Android」可获取 HTTP Shortcuts 配置包、Termux 命令行脚本与免 App 桌面 PWA。</p>
          <code class="pair-url">${escapeHtml(pairing.mobile_url)}</code>
          <div class="pair-actions">
            <button id="btn-push-android" class="btn-primary btn-sm">经 Type-C 一键推送到已连安卓手机</button>
            <button id="btn-export-android" class="btn-ghost btn-sm">导出配置包并在访达打开</button>
            <button id="btn-save-qr" class="btn-ghost btn-sm">保存二维码</button>
            <button id="btn-copy-qr" class="btn-ghost btn-sm">复制二维码</button>
            <button id="btn-copy-url" class="btn-ghost btn-sm">复制链接</button>
          </div>
          <div id="export-progress" class="export-progress" hidden>
            <div class="progress-head">
              <span id="export-progress-label">准备导出</span>
              <span id="export-progress-pct" class="progress-pct">0%</span>
            </div>
            <div class="progress-track"><div id="export-progress-fill" class="progress-fill"></div></div>
          </div>
        </div>
      </div>`;
    $<HTMLButtonElement>('btn-push-android').onclick = () => void pushAndroidViaUSB();
    $<HTMLButtonElement>('btn-export-android').onclick = () => void exportClientBundle('android');
    $<HTMLButtonElement>('btn-save-qr').onclick = () => void handleQrAction('save', 'mobile');
    $<HTMLButtonElement>('btn-copy-qr').onclick = () => void handleQrAction('copy', 'mobile');
    $<HTMLButtonElement>('btn-copy-url').onclick = () => void copyText(pairing!.mobile_url);
  }

  const hStrip = document.getElementById('harness-strip');
  if (hStrip) {
    const hs = (pairing.harnesses || []).filter((h) => h.detected || h.mcp_installed);
    hStrip.innerHTML = hs.length
      ? hs
          .map(
            (h) =>
              `<span class="badge" data-tone="${h.mcp_installed ? 'ok' : 'warn'}" title="${escapeHtml(h.config_path)}">${escapeHtml(h.name)} · ${h.mcp_installed ? '已接入' : '待接入'}</span>`
          )
          .join('')
      : '<span class="muted">仅检测到 Antigravity</span>';
  }
}

function syncServerModeUI(cfg?: ServerConfigInfo | null, preserveInput = false) {
  const mode = selectedServerMode;
  document.querySelectorAll<HTMLButtonElement>('[data-srv-mode]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.srvMode === mode);
  });
  const badge = document.getElementById('srv-mode-badge');
  if (badge) {
    if (mode === 'lan') {
      badge.textContent = '局域网直连 · 零中转';
      badge.dataset.tone = 'ok';
    } else if (mode === 'official_relay') {
      badge.textContent = '托管服务器 · 零留存';
      badge.dataset.tone = 'neutral';
    } else {
      badge.textContent = '自有服务器 · 100% 自托管';
      badge.dataset.tone = 'ok';
    }
  }
  const urlRow = document.getElementById('srv-url-row');
  const baseInput = document.getElementById('pair-base-url') as HTMLInputElement | null;
  if (urlRow) urlRow.hidden = mode === 'lan';
  if (baseInput && !preserveInput) {
    if (mode === 'lan') {
      baseInput.value = cfg?.lan_url || pairing?.base_url || '';
    } else if (mode === 'official_relay') {
      baseInput.placeholder = '输入托管中继地址（例如 https://relay.example.com/ag-phone）';
      baseInput.value = cfg?.official_relay_url || '';
    } else {
      baseInput.placeholder = '输入你自己的服务器地址（HTTPS / Tailscale / Cloudflare）';
      baseInput.value = cfg?.custom_server_url || (cfg?.mode === 'custom_server' ? cfg.active_base_url : '');
    }
  }
}

async function applyServerMode(mode: 'lan' | 'official_relay' | 'custom_server', explicitUrl?: string) {
  const btn = document.getElementById('btn-update-qr') as HTMLButtonElement | null;
  if (btn) btn.disabled = true;
  setFeedback('正在切换服务器并更新二维码…', 'warn');
  try {
    const args: Record<string, unknown> = {
      mode,
      ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
    };
    if (mode === 'custom_server') {
      args.custom_server_url = (explicitUrl ?? $<HTMLInputElement>('pair-base-url').value).trim();
    } else if (mode === 'official_relay') {
      const val = (explicitUrl ?? $<HTMLInputElement>('pair-base-url').value).trim();
      if (val) args.official_relay_url = val;
    }
    const res = await app.callServerTool({
      name: 'app_set_server_config',
      arguments: args,
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      setFeedback(String(sc.error || '切换服务器失败'), 'err');
      return;
    }
    pairing = sc as unknown as PairingInfo;
    renderPairing();
    setFeedback(`已切换：${pairing.server_config?.mode_label || mode}`, 'ok');
  } catch (err) {
    setFeedback(`切换服务器失败：${String(err)}`, 'err');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    setFeedback('已复制安装链接', 'ok');
  } catch {
    setFeedback('请手动选中上方链接复制', 'neutral');
  }
}

async function handleQrAction(action: 'save' | 'copy', target: 'mobile' | 'iphone' | 'android' = 'mobile') {
  const btn = document.getElementById(action === 'save' ? 'btn-save-qr' : 'btn-copy-qr') as HTMLButtonElement | null;
  if (btn) btn.disabled = true;
  setFeedback(action === 'save' ? '正在保存二维码 PNG' : '正在复制二维码图片', 'neutral');
  try {
    const base = $<HTMLInputElement>('pair-base-url').value.trim();
    const res = await app.callServerTool({
      name: 'app_qr_action',
      arguments: {
        action,
        target,
        custom_base_url: base,
        reveal_in_finder: action === 'save',
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      throw new Error(String(sc.error || '操作失败'));
    }
    if (action === 'save') {
      setFeedback(`已保存二维码至 ${String(sc.saved_path || '下载目录')}`, 'ok');
      return;
    }
    if (sc.copied_native) {
      setFeedback('已复制二维码图片，可直接 ⌘V 粘贴', 'ok');
      return;
    }
    // Browser ClipboardItem fallback for non-macOS hosts
    const b64 = String(sc.png_base64 || '');
    if (b64 && navigator.clipboard && typeof ClipboardItem !== 'undefined') {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: 'image/png' });
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
      setFeedback('已复制二维码图片', 'ok');
    } else {
      setFeedback('请点「保存二维码」获取图片文件', 'warn');
    }
  } catch (err) {
    setFeedback(`${action === 'save' ? '保存' : '复制'}二维码失败：${String(err)}`, 'err');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadPairingInfo(customBaseUrl = '') {
  setFeedback('更新二维码', 'neutral');
  try {
    const res = await app.callServerTool({
      name: 'app_get_pairing_info',
      arguments: {
        custom_base_url: customBaseUrl,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    if (res.structuredContent) {
      pairing = res.structuredContent as PairingInfo;
      renderPairing();
      setFeedback(pairing.gateway_running ? '配对就绪' : '请启动远程网关', pairing.gateway_running ? 'ok' : 'warn');
    }
  } catch (err) {
    setFeedback(`加载配对信息失败：${String(err)}`, 'err');
  }
}

function setExportProgress(visible: boolean, ratio = 0, label = '', tone: 'neutral' | 'ok' | 'err' = 'neutral') {
  const wrap = document.getElementById('export-progress');
  const lbl = document.getElementById('export-progress-label');
  const pct = document.getElementById('export-progress-pct');
  const fill = document.getElementById('export-progress-fill');
  if (!wrap || !lbl || !pct || !fill) return;
  wrap.hidden = !visible;
  const clamped = Math.max(0, Math.min(1, ratio));
  lbl.textContent = label;
  pct.textContent = `${Math.round(clamped * 100)}%`;
  fill.style.transform = `scaleX(${clamped})`;
  fill.dataset.tone = tone;
}

const SHORTCUT_LABELS: Record<string, string> = {
  open: '打开万物协同',
  screen: '截屏发给 Antigravity',
  voice: '语音指挥 Antigravity',
  share: '发送文件到 Antigravity',
  status: '查 Antigravity 进度',
};

async function exportClientBundle(target: 'iphone' | 'android') {
  const btn = document.getElementById(target === 'iphone' ? 'btn-export-iphone' : 'btn-export-android') as HTMLButtonElement | null;
  if (btn) btn.disabled = true;
  const base = $<HTMLInputElement>('pair-base-url').value.trim();
  const wsArg = state.workspace_root ? { workspace_root: state.workspace_root } : {};

  try {
    if (target === 'android') {
      setFeedback('正在导出安卓配置包', 'warn');
      setExportProgress(true, 0.35, '正在生成安卓快捷指令 JSON 与 Termux 脚本…', 'neutral');
      const res = await app.callServerTool({
        name: 'app_export_client_bundle',
        arguments: { target: 'android', custom_base_url: base, open_finder: true, ...wsArg },
      });
      const sc = (res.structuredContent || {}) as Record<string, unknown>;
      setExportProgress(true, 1, '已导出并打开访达目录', 'ok');
      setFeedback(`已导出至 ${String(sc.out_dir || '下载目录')}`, 'ok');
      return;
    }

    // iPhone: check local AEA1 signature cache first (instant <20ms when already signed!)
    setFeedback('检查本地签名缓存', 'neutral');
    setExportProgress(true, 0.12, '正在检查已签发的 Apple 快捷指令缓存…', 'neutral');
    const chk = await app.callServerTool({
      name: 'app_export_client_bundle',
      arguments: { target: 'iphone', custom_base_url: base, open_finder: true, step_key: 'check', ...wsArg },
    });
    const chkSc = (chk.structuredContent || {}) as Record<string, unknown>;
    const total = Number(chkSc.total || 5);
    let done = Number(chkSc.cached_count || 0);
    const missing = (chkSc.missing as string[]) || [];

    if (chkSc.complete || missing.length === 0) {
      setExportProgress(true, 1, `已从缓存导出 ${total}/${total} 个官方签名快捷指令，已打开访达`, 'ok');
      setFeedback(`已导出至 ${String(chkSc.out_dir || '下载目录')}`, 'ok');
      return;
    }

    // Sign uncached shortcuts one by one (serialized for macOS siriactionsd stability) with live progress
    setFeedback(`正在签发 ${missing.length} 个快捷指令`, 'warn');
    for (const key of missing) {
      const label = SHORTCUT_LABELS[key] || key;
      setExportProgress(true, Math.max(0.15, (done + 0.35) / total), `正在向 Apple 签发 (${done + 1}/${total})：${label}…`, 'neutral');
      const r = await app.callServerTool({
        name: 'app_export_client_bundle',
        arguments: { target: 'iphone', custom_base_url: base, open_finder: false, step_key: key, ...wsArg },
      });
      const rsc = (r.structuredContent || {}) as Record<string, unknown>;
      if (r.isError || rsc.signed === false) {
        throw new Error(`${label} 签名失败`);
      }
      done += 1;
      setExportProgress(true, done / total, `已签发 ${done}/${total}：${label}`, done >= total ? 'ok' : 'neutral');
    }

    await app.callServerTool({
      name: 'app_export_client_bundle',
      arguments: { target: 'iphone', custom_base_url: base, open_finder: true, step_key: 'open_only', ...wsArg },
    });
    setExportProgress(true, 1, `全部 ${total}/${total} 个快捷指令已签发并打开访达`, 'ok');
    setFeedback(`已导出至 ${String(chkSc.out_dir || '下载目录')}`, 'ok');
  } catch (err) {
    setExportProgress(true, 1, `导出失败：${String(err)}`, 'err');
    setFeedback(`导出失败：${String(err)}`, 'err');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function pushAndroidViaUSB() {
  setFeedback('正在通过 Type-C 推送安卓快捷包', 'warn');
  try {
    const base = $<HTMLInputElement>('pair-base-url').value.trim();
    const res = await app.callServerTool({
      name: 'phone_push_android_plugin',
      arguments: {
        base_url: base,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      setFeedback(String(sc.error || '推送失败'), 'err');
    } else {
      setFeedback(`已推送至手机 ${String(sc.remote_dir || '/sdcard/Download/Antigravity')}`, 'ok');
    }
  } catch (err) {
    setFeedback(`推送失败：${String(err)}`, 'err');
  }
}

function applyDashboardPayload(payload: DashboardState) {
  state = { ...state, ...payload };
  if (payload.pairing) {
    pairing = payload.pairing;
  }
  renderAll();
  if (activeTab === 'pair' && pairing) {
    renderPairing();
  }
  const readyDev = (state.devices || []).find((d) => d.state === 'ready');
  if (!readyDev) {
    phoneFilters = [];
    phoneFiltersSerial = '';
    renderPhoneChips();
  } else if (mcpConnected && (readyDev.serial !== phoneFiltersSerial || phoneFilters.length === 0)) {
    void loadPhoneFilters(readyDev.serial, false);
  }
}

function renderKeepAwake() {
  const bar = document.getElementById('awake-bar');
  const badge = document.getElementById('awake-badge');
  const btn = document.getElementById('btn-awake-toggle') as HTMLButtonElement | null;
  const lidBtn = document.getElementById('btn-awake-lid') as HTMLButtonElement | null;
  const guiBtn = document.getElementById('btn-awake-gui') as HTMLButtonElement | null;
  const ecoBtn = document.getElementById('btn-awake-eco') as HTMLButtonElement | null;
  const scrBtn = document.getElementById('btn-awake-screen-off') as HTMLButtonElement | null;
  const lpmFixBtn = document.getElementById('btn-awake-restore-lpm') as HTMLButtonElement | null;
  if (!bar || !badge || !btn) return;
  const ka = state.keep_awake || { enabled: false, mode: 'off', label: '未开启' };
  const active = Boolean(ka.enabled);
  const lidOn = Boolean(ka.lid_close_awake);
  const isDeep = (ka.standby_mode || 'deep_sleep') === 'deep_sleep';
  const ecoOn = Boolean(ka.self_eco_mode ?? ka.low_power_mode);
  const guiOn = Boolean(ka.gui_ready);
  const dimmed = Boolean(ka.dimmed_by_bridge);
  const dirtySysLpm = Boolean(ka.legacy_system_lpm_dirty);
  const pctTxt = typeof ka.estimated_standby_ratio === 'number' ? `~${Math.round(ka.estimated_standby_ratio * 100)}%原续航` : '~91%原续航';
  bar.dataset.active = active ? 'true' : 'false';
  badge.textContent =
    ka.label ||
    (active
      ? isDeep
        ? `深度休眠 · ${pctTxt}`
        : guiOn
        ? '合盖黑屏 · GUI'
        : '极速秒醒'
      : '未开启');
  badge.dataset.tone = ka.screen_locked && guiOn ? 'warn' : active ? 'ok' : 'neutral';
  const strats = Array.isArray(ka.energy_strategies) && ka.energy_strategies.length ? `\n生效策略：${ka.energy_strategies.join(' · ')}` : '';
  const hogs = Array.isArray(ka.energy_hogs) && ka.energy_hogs.length
    ? `\n检测到防休眠应用：${ka.energy_hogs.slice(0, 4).map((h) => `${h.name || ''}(${h.duration || ''})`).join('、')}（进入深度休眠时将一并硬件冻结）`
    : '';
  bar.title = (ka.detail || '空闲自动进 ~0.25W 真·硬件深度休眠（≥85%原续航），有手机任务自动全速唤醒') + strats + hogs;
  btn.textContent = active ? '关闭' : '开启';
  btn.className = active ? 'btn-ghost btn-sm' : 'btn-primary btn-sm';
  if (lpmFixBtn) {
    lpmFixBtn.hidden = !dirtySysLpm;
    lpmFixBtn.title = '关闭此前旧版开启的 macOS 系统低电量模式（恢复正常电池颜色）';
  }
  if (scrBtn) {
    scrBtn.hidden = !active;
    scrBtn.textContent = dimmed ? '恢复亮屏' : isDeep ? '立即休眠' : '立即息屏';
    scrBtn.title = dimmed
      ? '恢复屏幕亮度'
      : isDeep
      ? '立即进入 ~0.25W 真·硬件深度休眠（冻结后台耗电应用与 GPU，按周期静默唤醒查收任务）'
      : '立即熄灭/归零背光，后台工作不停';
  }
  if (ecoBtn) {
    ecoBtn.hidden = !active;
    ecoBtn.textContent = isDeep ? '切极速' : '切真休眠';
    ecoBtn.title = isDeep
      ? '当前为真·深度休眠待机（~91%原续航），点击切为 0 秒极速秒醒待机'
      : '当前为 0 秒极速秒醒待机，点击切为真·深度休眠待机（空闲 ~0.25W，≥85%原待机时长）';
  }
  if (guiBtn) {
    if (lidOn) {
      guiBtn.hidden = false;
      guiBtn.textContent = guiOn ? '切回锁屏' : '黑屏可用桌面';
      guiBtn.title = guiOn ? '当前 0% 背光黑屏且桌面解锁，点击切回锁屏模式' : '切换为 0% 背光黑屏但桌面解锁（支持 computer-use/截屏）';
    } else {
      guiBtn.hidden = true;
    }
  }
  if (lidBtn) {
    lidBtn.hidden = !(active && !lidOn);
    lidBtn.textContent = '授权合盖';
  }
}

async function runKeepAwakeAction(args: Record<string, unknown>, pendingMsg: string) {
  const btns = [
    'btn-awake-toggle',
    'btn-awake-lid',
    'btn-awake-gui',
    'btn-awake-eco',
    'btn-awake-screen-off',
    'btn-awake-restore-lpm',
  ].map((id) => document.getElementById(id) as HTMLButtonElement | null);
  btns.forEach((b) => {
    if (b) b.disabled = true;
  });
  setFeedback(pendingMsg, 'warn');
  try {
    const res = await app.callServerTool({
      name: 'app_set_keep_awake',
      arguments: {
        ...args,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as KeepAwakeInfo;
    state.keep_awake = sc;
    renderKeepAwake();
    const tone = sc.lid_close_awake || sc.self_eco_mode ? 'ok' : sc.enabled ? 'warn' : sc.ok === false ? 'err' : 'ok';
    setFeedback(String(sc.message || sc.label || '已更新电源状态'), tone);
  } catch (err) {
    setFeedback(`设置失败：${String(err)}`, 'err');
  } finally {
    btns.forEach((b) => {
      if (b) b.disabled = false;
    });
  }
}

async function toggleKeepAwake(enabled: boolean, lidClose = true, lowPowerMode = true, guiReady?: boolean) {
  const args: Record<string, unknown> = {
    enabled,
    lid_close: lidClose,
    low_power_mode: lowPowerMode,
  };
  if (typeof guiReady === 'boolean') args.gui_ready = guiReady;
  await runKeepAwakeAction(args, enabled ? '正在更新自研低能耗策略…' : '正在关闭息屏不关机');
}

function renderAll() {
  renderKeepAwake();
  const devCount = (state.devices || []).length;
  const folderCount = (state.task_folders || []).length;
  $<HTMLSpanElement>('tab-phone-count').textContent = devCount > 0 ? String(devCount) : '';
  $<HTMLSpanElement>('tab-tasks-count').textContent = folderCount > 0 ? String(folderCount) : '';

  const sbEl = $<HTMLSpanElement>('sandbox-path');
  if (sbEl && state.sandbox_root) sbEl.textContent = state.sandbox_root;

  // Type-C devices strip
  const devBox = $<HTMLDivElement>('devices-strip');
  const devs = state.devices || [];
  if (devs.length === 0) {
    devBox.innerHTML =
      '<div class="empty-state"><p class="empty-title">未检测到 Type-C 连接的手机</p><p class="empty-sub">用数据线连接手机并解锁（Android 开启 USB 调试，iPhone 点击信任此电脑），或切到「手机配对」扫码无线远程使用。</p></div>';
  } else {
    devBox.innerHTML = devs
      .map(
        (d) => `
      <div class="device-row">
        <div class="device-main">
          <span class="device-name">${escapeHtml(d.model || d.serial)}</span>
          <span class="device-os">${escapeHtml(d.os_version)}</span>
        </div>
        <span class="badge" data-tone="${d.state === 'ready' ? 'ok' : 'warn'}">${d.state === 'ready' ? (d.connection === 'usb_mtp' ? '即插即用(MTP)' : '已连接') : d.state === 'mtp_locked' ? '点手机「传输文件」' : d.state === 'usb_debug_off' ? '待开 USB 调试' : d.state === 'unauthorized' ? '待手机点允许' : escapeHtml(d.state)}</span>
        <p class="device-hint">${escapeHtml(d.hint)}</p>
      </div>`
      )
      .join('');
  }

  // Phone files / apps / context list
  const resBox = $<HTMLDivElement>('phone-results');
  if (phoneApps.length > 0) {
    resBox.innerHTML = phoneApps
      .map((a, idx) => {
        const id = a.bundle_id || a.package || '';
        const label = a.name || id;
        const canBrowse = !a.file_sharing || a.file_sharing === 'True';
        return `
      <div class="list-row">
        <div class="list-main">
          <span class="row-title">${escapeHtml(label)}</span>
          <span class="row-sub">${escapeHtml(id)}</span>
        </div>
        <div class="row-actions">
          ${
            canBrowse
              ? `<button class="btn-ghost btn-sm" data-app-idx="${idx}">浏览文件</button>`
              : '<span class="badge" data-tone="neutral">系统沙箱</span>'
          }
        </div>
      </div>`;
      })
      .join('');
    resBox.querySelectorAll<HTMLButtonElement>('button[data-app-idx]').forEach((btn) => {
      btn.onclick = () => {
        const item = phoneApps[Number(btn.dataset.appIdx)];
        if (!item) return;
        void scanPhoneFiles({ bundle_id: item.bundle_id, package_name: item.package, category: 'all' });
      };
    });
  } else if (phoneFiles.length > 0) {
    const imgExts = new Set(['.jpg', '.jpeg', '.png', '.webp', '.heic', '.gif', '.bmp', '.mp4', '.mov']);
    resBox.innerHTML = phoneFiles
      .map((f, i) => {
        const extra = f.metadata?.title ? `《${f.metadata.title}》` : '';
        const prev = phoneFilePreviews[f.remote_path];
        const dotIdx = f.name.lastIndexOf('.');
        const ext = dotIdx >= 0 ? f.name.slice(dotIdx).toLowerCase() : '';
        const isMedia = imgExts.has(ext);
        const timeStr = prev?.friendly_time || f.modified_hint || '';
        const originStr = prev?.origin_label || f.source || '';
        const metaParts = [originStr, timeStr, formatBytes(f.size_bytes)].filter(Boolean).join(' · ');
        const groupHtml = prev?.chat_group
          ? `<span class="row-group-tag">群聊：${escapeHtml(prev.chat_group)}</span>`
          : prev?.chat_note
          ? `<span class="row-sub" style="opacity:.78">${escapeHtml(prev.chat_note)}</span>`
          : '';
        const ocrHtml = prev?.ocr_snippet ? `<div class="row-ocr">画面文字：${escapeHtml(prev.ocr_snippet)}</div>` : '';
        const thumbHtml = isMedia
          ? `<button class="file-thumb-btn" type="button" data-zoom-idx="${i}" title="点击放大预览">
              ${
                prev?.thumb_uri
                  ? `<img src="${prev.thumb_uri}" alt="${escapeHtml(f.name)}" />`
                  : '<span class="file-thumb-skel">载图…</span>'
              }
            </button>`
          : '';
        const checked = selectedPhoneFiles.some((x) => x.remote_path === f.remote_path);
        return `
      <div class="list-row">
        <input class="file-chk" type="checkbox" data-chk-idx="${i}" ${checked ? 'checked' : ''} aria-label="选中 ${escapeHtml(f.name)}" />
        ${thumbHtml}
        <div class="list-main">
          <div class="row-head">
            <span class="row-title">${escapeHtml(extra ? `${extra} ${f.name}` : f.name)}</span>
          </div>
          <span class="row-sub">${escapeHtml(metaParts)}</span>
          ${groupHtml ? `<div>${groupHtml}</div>` : ''}
          ${ocrHtml}
        </div>
        <div class="row-actions">
          <button class="btn-ghost btn-sm" data-sel-idx="${i}">${checked ? '已选' : '选给 AI'}</button>
          <button class="btn-primary btn-sm" data-pull-idx="${i}">拉取并处理</button>
        </div>
      </div>`;
      })
      .join('');
    resBox.querySelectorAll<HTMLInputElement>('input[data-chk-idx]').forEach((chk) => {
      chk.onchange = () => {
        const file = phoneFiles[Number(chk.dataset.chkIdx)];
        if (!file) return;
        toggleSelectPhoneFile(file, chk.checked);
      };
    });
    resBox.querySelectorAll<HTMLButtonElement>('button[data-zoom-idx]').forEach((btn) => {
      btn.onclick = () => {
        const file = phoneFiles[Number(btn.dataset.zoomIdx)];
        if (file) openImageLightbox(file);
      };
    });
    resBox.querySelectorAll<HTMLButtonElement>('button[data-sel-idx]').forEach((btn) => {
      btn.onclick = () => {
        const file = phoneFiles[Number(btn.dataset.selIdx)];
        if (!file) return;
        toggleSelectPhoneFile(file, true);
        const inp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
        if (inp) {
          inp.focus();
          if (!inp.value.trim()) {
            inp.placeholder = `告诉 AI 如何处理「${file.name}」（如：识别图片文字 / 总结要点 / 翻译）…`;
          }
        }
        setFeedback(`已选中「${file.name}」，可在底部输入具体指令`, 'ok');
      };
    });
    resBox.querySelectorAll<HTMLButtonElement>('button[data-pull-idx]').forEach((btn) => {
      btn.onclick = () => {
        const file = phoneFiles[Number(btn.dataset.pullIdx)];
        if (!file) return;
        if (!selectedPhoneFiles.some((x) => x.remote_path === file.remote_path)) {
          selectedPhoneFiles = [file];
        }
        renderAiDock();
        const customText = (document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null)?.value.trim();
        void dispatchAiPhoneCommand(
          customText || `请读取我从手机拉取到沙盘的文件「${file.name}」，如果是图片请识别画面内容与文字，如果是文档请提炼核心要点并整理输出。`
        );
      };
    });
  } else if (phoneTelemetry) {
    const hw = (phoneTelemetry.hardware || {}) as Record<string, unknown>;
    const mem = (phoneTelemetry.memory || {}) as Record<string, unknown>;
    const sto = (phoneTelemetry.storage || {}) as Record<string, unknown>;
    const bat = (phoneTelemetry.battery || {}) as Record<string, unknown>;
    const procs = (phoneTelemetry.processes || []) as Array<Record<string, unknown>>;
    const crashes = (phoneTelemetry.crashes || []) as string[];
    const fg = (phoneTelemetry.foreground || {}) as Record<string, unknown>;

    const memPct = Number(mem.used_percent || 0);
    const memVal = mem.total_mb
      ? `${mem.used_mb} / ${mem.total_mb} MB (${memPct}%)`
      : `${Number(mem.running_process_count || procs.length || 0)} 个运行进程`;
    const stoPct = Number(sto.used_percent || 0);
    const stoVal = sto.total_gb ? `已用 ${sto.used_gb} / ${sto.total_gb} GB` : '未读取';
    const stoSub = sto.available_gb !== undefined ? `剩余可用 ${sto.available_gb} GB` : '';
    const batVal = bat.level_percent !== undefined && bat.level_percent !== null ? `${bat.level_percent}%${bat.charging ? ' · 充电中' : ''}` : '未知';
    const batParts = [
      bat.health_percent ? `健康度 ${bat.health_percent}%` : '',
      bat.cycle_count ? `循环 ${bat.cycle_count} 次` : '',
      bat.temperature_c !== undefined && bat.temperature_c !== null ? `${bat.temperature_c}°C` : '',
    ].filter(Boolean);

    const topRam = (mem.top_processes_by_ram || []) as Array<Record<string, unknown>>;
    const procRows = (topRam.length ? topRam : procs.slice(0, 12))
      .map((p) => {
        const pname = String(p.process || p.name || '');
        const right = p.pss_mb !== undefined ? `${p.pss_mb} MB` : p.cpu_percent !== undefined ? `CPU ${p.cpu_percent}% · MEM ${p.mem_percent}%` : `PID ${p.pid}`;
        return `<div class="list-row"><div class="list-main"><span class="row-title">${escapeHtml(pname)}</span><span class="row-sub">PID ${escapeHtml(String(p.pid || ''))}</span></div><span class="badge" data-tone="neutral">${escapeHtml(right)}</span></div>`;
      })
      .join('');

    const sendTelBtn = `<div class="screen-actions"><button id="btn-send-telemetry" class="btn-primary btn-sm">一键让 AI 分析手机内存与存储</button></div>`;
    resBox.innerHTML = `
      ${sendTelBtn}
      <div class="tel-grid">
        <div class="tel-card">
          <span class="tel-k">运行内存 (RAM) / 进程</span>
          <span class="tel-v">${escapeHtml(memVal)}</span>
          ${mem.total_mb ? `<div class="tel-bar"><span style="width:${Math.min(100, memPct)}%"></span></div>` : ''}
          <span class="tel-sub">${escapeHtml(String(fg.package || hw.product_type || hw.model || ''))}</span>
        </div>
        <div class="tel-card">
          <span class="tel-k">机身存储 (ROM)</span>
          <span class="tel-v">${escapeHtml(stoVal)}</span>
          ${sto.total_gb ? `<div class="tel-bar"><span style="width:${Math.min(100, stoPct)}%"></span></div>` : ''}
          <span class="tel-sub">${escapeHtml(stoSub)}</span>
        </div>
        <div class="tel-card">
          <span class="tel-k">电池与温度</span>
          <span class="tel-v">${escapeHtml(batVal)}</span>
          <span class="tel-sub">${escapeHtml(batParts.join(' · ') || '正常')}</span>
        </div>
      </div>
      ${procRows}
      ${crashes.length ? `<pre class="context-pre">最近崩溃日志 (${crashes.length}):\n${escapeHtml(crashes.slice(-6).join('\n'))}</pre>` : ''}`;
    const tbtn = document.getElementById('btn-send-telemetry') as HTMLButtonElement | null;
    if (tbtn) {
      tbtn.onclick = () => {
        attachTelemetry = true;
        renderAiDock();
        void dispatchAiPhoneCommand('请分析我通过 Type-C 采集的手机内存、存储、电池与运行状态数据，指出主要瓶颈并给出具体可执行的优化和清理建议。');
      };
    }
  } else if (phoneContextText) {
    const sendScreenBtn = `<div class="screen-actions"><button id="btn-send-screen" class="btn-primary btn-sm">一键让 AI 分析这些内容</button></div>`;
    resBox.innerHTML = `${sendScreenBtn}<pre class="context-pre">${escapeHtml(phoneContextText)}</pre>`;
    const sbtn = document.getElementById('btn-send-screen') as HTMLButtonElement | null;
    if (sbtn) {
      sbtn.onclick = () => {
        attachContextText = true;
        renderAiDock();
        void dispatchAiPhoneCommand(`请根据我采集的「${phoneContextLabel || '手机屏幕/通知'}」内容，提取关键信息并给出整理摘要或解答。`);
      };
    }
  } else {
    resBox.innerHTML =
      '<div class="empty-state"><p class="empty-sub">点击上方已装软件按钮查看对应文件，勾选任意文件或点「内存与系统数据 / 截屏+OCR / 通知」，即可在底部直接给 AI 下达指令。</p></div>';
  }
  renderAiDock();

  // Sandbox task folders list
  const folderBox = $<HTMLDivElement>('folders-list');
  const folders = state.task_folders || [];
  if (folders.length === 0) {
    folderBox.innerHTML =
      '<div class="empty-state"><p class="empty-title">暂无沙盘任务目录</p><p class="empty-sub">通过 iPhone 快捷指令或安卓插件远程下达任务后，会自动在独立沙盘中建立隔离目录。</p></div>';
  } else {
    folderBox.innerHTML = folders
      .map(
        (f, idx) => `
      <div class="list-row">
        <div class="list-main">
          <div class="row-head">
            <span class="row-title">${escapeHtml(f.name)}</span>
            <span class="badge" data-tone="${f.status === 'COMMITTED' ? 'ok' : 'warn'}">${f.status === 'COMMITTED' ? '已固化' : '进行中'}</span>
          </div>
          <span class="row-sub">${escapeHtml(f.requirement || f.folder_path)}</span>
        </div>
        <div class="row-actions">
          <button class="btn-ghost btn-sm" data-open-idx="${idx}">打开</button>
          ${f.status !== 'COMMITTED' ? `<button class="btn-ghost btn-sm" data-commit-idx="${idx}">固化</button>` : ''}
          <button class="btn-ghost btn-sm btn-danger-text" data-discard-idx="${idx}">清理</button>
        </div>
      </div>`
      )
      .join('');

    folderBox.querySelectorAll<HTMLButtonElement>('button[data-open-idx]').forEach((btn) => {
      btn.onclick = async () => {
        const f = folders[Number(btn.dataset.openIdx)];
        if (!f) return;
        try {
          await app.request({
            method: 'com.google.antigravity/toggle-aux-pane',
            params: { tabType: 'fileView', uri: f.file_uri },
          });
        } catch {
          setFeedback(`目录路径：${f.folder_path}`, 'neutral');
        }
      };
    });
    folderBox.querySelectorAll<HTMLButtonElement>('button[data-commit-idx]').forEach((btn) => {
      btn.onclick = async () => {
        const f = folders[Number(btn.dataset.commitIdx)];
        if (!f) return;
        await app.callServerTool({
          name: 'sandbox_finalize_task_folder',
          arguments: { task_dir: f.folder_path, action: 'commit', workspace_root: state.workspace_root },
        });
        setFeedback(`已固化 ${f.name}`, 'ok');
        await refreshDashboard(false);
      };
    });
    folderBox.querySelectorAll<HTMLButtonElement>('button[data-discard-idx]').forEach((btn) => {
      btn.onclick = async () => {
        const f = folders[Number(btn.dataset.discardIdx)];
        if (!f) return;
        await app.callServerTool({
          name: 'sandbox_finalize_task_folder',
          arguments: { task_dir: f.folder_path, action: 'discard', workspace_root: state.workspace_root },
        });
        setFeedback(`已清理 ${f.name}`, 'warn');
        await refreshDashboard(false);
      };
    });
  }
}

async function refreshDashboard(silent = false) {
  if (bgRefreshInFlight) return;
  bgRefreshInFlight = true;
  if (!silent) setFeedback('同步中', 'neutral');
  try {
    const res = await app.callServerTool({
      name: 'app_get_dashboard_state',
      arguments: {
        fresh: true,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    if (res.structuredContent) {
      applyDashboardPayload(res.structuredContent as DashboardState);
      if (!silent) setFeedback('已就绪', 'ok');
    }
    if (!silent && activeTab === 'pair') {
      const customBase = $<HTMLInputElement>('pair-base-url').value.trim();
      if (customBase && customBase !== pairing?.base_url) {
        await loadPairingInfo(customBase);
      }
    }
  } catch (err) {
    if (!silent) setFeedback(`刷新失败：${String(err)}`, 'err');
  } finally {
    bgRefreshInFlight = false;
  }
}

let lastCastUrl = '';
let lastCastQrSvg = '';
let lastUsbHint = '';

function renderLiveStage(data: Record<string, unknown>) {
  const stage = document.getElementById('live-stage') as HTMLDivElement | null;
  if (!stage) return;
  const sess = (data.session || null) as Record<string, unknown> | null;
  if (typeof data.cast_url === 'string' && data.cast_url) lastCastUrl = data.cast_url;
  if (typeof data.cast_qr_svg === 'string' && data.cast_qr_svg) lastCastQrSvg = data.cast_qr_svg;
  if (typeof data.usb_hint === 'string' && data.usb_hint) lastUsbHint = data.usb_hint;

  liveActive = Boolean(data.active);
  liveSessionInfo = sess;
  stage.hidden = !sess;
  const liveBtn = document.getElementById('btn-phone-live') as HTMLButtonElement | null;
  if (liveBtn) {
    const sp = liveBtn.querySelector('span');
    if (sp) sp.textContent = liveActive ? '实时视频进行中' : '实时演示视频';
  }
  if (!sess) return;
  const isError = String(sess.status || '') === 'error';
  const frameCount = Number(sess.frame_count || 0);
  const srcKind = String(sess.source || '');
  const dot = document.getElementById('live-rec-dot');
  if (dot) dot.setAttribute('data-live', liveActive ? 'true' : 'false');
  const meta = document.getElementById('live-meta-text');
  if (meta) {
    const stText = isError
      ? '录制失败'
      : liveActive
      ? srcKind === 'web_cast' && frameCount === 0
        ? '等待手机扫码推流'
        : '实时录制中'
      : '已结束录制';
    meta.textContent = `${stText} · ${Number(sess.elapsed_seconds || 0).toFixed(1)}s · ${frameCount} 帧 · ${Number(sess.keyframe_count || 0)} 画面变化`;
  }

  const img = document.getElementById('live-img') as HTMLImageElement | null;
  const ph = document.getElementById('live-placeholder') as HTMLDivElement | null;
  const wifiBox = document.getElementById('adb-wifi-box') as HTMLDivElement | null;
  const uri = String(data.preview_data_uri || '');
  const hasRealFrame = uri.startsWith('data:image/') && frameCount > 0;

  if (img) {
    if (hasRealFrame) {
      img.src = uri;
      img.hidden = false;
    } else {
      img.hidden = true;
      img.removeAttribute('src');
    }
  }
  if (ph) {
    if (hasRealFrame) {
      ph.hidden = true;
      if (wifiBox) wifiBox.hidden = true;
    } else if (isError) {
      ph.hidden = false;
      ph.innerHTML = `<div class="live-cast-info"><div class="live-cast-err">${escapeHtml(String(sess.error || '实时视频流采集失败'))}</div></div>`;
    } else if (srcKind === 'web_cast') {
      ph.hidden = false;
      const qrHtml = lastCastQrSvg ? `<div class="live-cast-qr">${lastCastQrSvg}</div>` : '';
      const usbNote = lastUsbHint
        ? `<div class="live-cast-desc">当前 USB 仅连上 MTP（未开 USB 调试），已自动启用免开发者模式无线推流。</div>`
        : `<div class="live-cast-desc">免开发者模式：手机扫码打开推流页，支持镜头演示、屏幕共享或一键导入手机系统录屏。</div>`;
      ph.innerHTML = `${qrHtml}
        <div class="live-cast-info">
          <div class="live-cast-title">手机扫码开始实时视频推流</div>
          ${usbNote}
          <div class="row-actions" style="flex-wrap:wrap">
            ${lastCastUrl ? `<button id="btn-copy-cast-url" class="btn-primary btn-sm" type="button">复制推流链接</button>` : ''}
            <button id="btn-toggle-adb-wifi" class="btn-ghost btn-sm" type="button">无线调试 / USB 60fps</button>
          </div>
        </div>`;
      const copyBtn = document.getElementById('btn-copy-cast-url');
      if (copyBtn) copyBtn.onclick = () => void copyText(lastCastUrl);
      const toggleWifi = document.getElementById('btn-toggle-adb-wifi');
      if (toggleWifi && wifiBox) {
        toggleWifi.onclick = () => {
          wifiBox.hidden = !wifiBox.hidden;
        };
      }
    } else {
      ph.hidden = false;
      ph.innerHTML = `<div class="live-cast-info"><div class="live-cast-desc">正在等待手机首帧画面…</div></div>`;
    }
  }

  const tlBox = document.getElementById('live-timeline');
  if (tlBox) {
    const tl = (sess.timeline || []) as Array<Record<string, unknown>>;
    if (isError) {
      tlBox.innerHTML = `<span class="live-cast-err">${escapeHtml(String(sess.error || '未能获取手机画面'))}</span>`;
    } else if (!tl.length) {
      tlBox.innerHTML =
        srcKind === 'web_cast' && frameCount === 0
          ? '<span>手机扫码开始推流或上传录屏后，这里会实时显示画面变化与 OCR 文字时间线…</span>'
          : '<span>正在持续监听画面变化与文字时间线…</span>';
    } else {
      tlBox.innerHTML = tl
        .slice(-5)
        .map((it) => {
          const newLns = ((it.new_lines as string[]) || []).slice(0, 2).join(' / ');
          return `<div>[${Number(it.offset_sec || 0).toFixed(1)}s] ${escapeHtml(newLns || `关键帧 #${it.index}`)}</div>`;
        })
        .join('');
    }
  }
}

function stopLivePollLoop() {
  if (livePollTimer !== null) {
    window.clearInterval(livePollTimer);
    livePollTimer = null;
  }
}

function startLivePollLoop() {
  stopLivePollLoop();
  let busy = false;
  livePollTimer = window.setInterval(async () => {
    if (busy || !liveActive) return;
    busy = true;
    try {
      const res = await app.callServerTool({
        name: 'app_phone_stream_action',
        arguments: {
          action: 'status',
          include_preview: true,
          ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
        },
      });
      const sc = (res.structuredContent || {}) as Record<string, unknown>;
      renderLiveStage(sc);
      if (!sc.active) stopLivePollLoop();
    } catch {
      // ignore transient poll hiccup
    } finally {
      busy = false;
    }
  }, 220);
}

async function startPhoneLiveStream(mode: 'auto' | 'usb' | 'web_cast' = 'auto') {
  lastCastUrl = '';
  lastCastQrSvg = '';
  lastUsbHint = '';
  setFeedback('正在启动实时演示视频…', 'warn');
  try {
    const res = await app.callServerTool({
      name: 'app_phone_stream_action',
      arguments: {
        action: 'start',
        mode,
        fps: 10,
        max_width: 640,
        include_preview: true,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      setFeedback(String(sc.error || '启动实时视频失败'), 'err');
      phoneTelemetry = null;
      phoneFiles = [];
      phoneApps = [];
      phoneContextText = String(sc.error || '未能启动实时视频流');
      renderAll();
      return;
    }
    renderLiveStage(sc);
    if (sc.active) startLivePollLoop();
    if (sc.fallback_to_web_cast) {
      setFeedback('USB 尚未开调试，已自动就绪「手机扫码无线推流」', 'warn');
    } else {
      setFeedback('已开启实时演示视频（后台同步录制连贯 MP4 与文字时间线）', 'ok');
    }
  } catch (err) {
    setFeedback(`启动实时视频失败：${String(err)}`, 'err');
  }
}

async function connectWirelessAdb() {
  const connectAddr = (document.getElementById('adb-connect-addr') as HTMLInputElement | null)?.value.trim() || '';
  const pairAddr = (document.getElementById('adb-pair-addr') as HTMLInputElement | null)?.value.trim() || '';
  const pairCode = (document.getElementById('adb-pair-code') as HTMLInputElement | null)?.value.trim() || '';
  if (!connectAddr && !pairAddr) {
    setFeedback('请先填写手机「无线调试」的 IP:端口', 'warn');
    return;
  }
  setFeedback('正在连接手机无线调试 (ADB)…', 'warn');
  try {
    const res = await app.callServerTool({
      name: 'app_phone_stream_action',
      arguments: {
        action: 'adb_wireless',
        connect_addr: connectAddr,
        pair_addr: pairAddr,
        pair_code: pairCode,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      setFeedback(String(sc.error || '无线调试连接失败'), 'err');
      return;
    }
    setFeedback('无线调试已连上！正在自动启动 60fps 实时视频…', 'ok');
    await refreshDashboard(true);
    await startPhoneLiveStream('usb');
  } catch (err) {
    setFeedback(`无线调试连接异常：${String(err)}`, 'err');
  }
}

async function stopPhoneLiveStream(sendToChat = false) {
  stopLivePollLoop();
  setFeedback('正在封存连贯 MP4 视频…', 'warn');
  try {
    const res = await app.callServerTool({
      name: 'app_phone_stream_action',
      arguments: {
        action: 'stop',
        include_preview: true,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    renderLiveStage(sc);
    const sess = (sc.session || liveSessionInfo || {}) as Record<string, unknown>;
    setFeedback('实时演示视频已保存', 'ok');
    if (sendToChat && sess.video_path && Number(sess.frame_count || 0) > 0) {
      selectedLocalFiles = [
        ...selectedLocalFiles.filter((x) => x.local_path !== String(sess.video_path)),
        { local_path: String(sess.video_path), name: '实时演示视频 live.mp4' },
      ];
      if (sess.timeline_md_path) {
        selectedLocalFiles = [
          ...selectedLocalFiles.filter((x) => x.local_path !== String(sess.timeline_md_path)),
          { local_path: String(sess.timeline_md_path), name: '文字时间线 TIMELINE.md' },
        ];
      }
      renderAiDock();
      void dispatchAiPhoneCommand('请直接观看我刚才录制的手机实时连贯演示视频（请用 read_file 观看 MP4 并结合文字时间线），分析完整操作过程与画面内容。');
    } else if (sendToChat && Number(sess.frame_count || 0) === 0) {
      setFeedback('尚未收到任何画面帧，请先在手机扫码推流或开启 USB 调试', 'warn');
    }
  } catch (err) {
    setFeedback(`停止失败：${String(err)}`, 'err');
  }
}

function renderPhoneChips() {
  const bar = document.getElementById('phone-chip-bar');
  if (!bar) return;
  const readyDev = (state.devices || []).find((d) => d.state === 'ready');
  if (!readyDev) {
    const anyDev = (state.devices || [])[0];
    bar.innerHTML = anyDev
      ? `<span class="empty-sub">检测到 ${escapeHtml(anyDev.model)}，请解锁并在手机弹窗点「传输文件」或「允许」后自动识别已装软件。</span>`
      : '<span class="empty-sub">连接并解锁手机后，将自动检测手机内已装软件并生成对应筛选按钮。</span>';
    return;
  }
  if (phoneFiltersLoading && phoneFilters.length === 0) {
    bar.innerHTML = `<span class="empty-sub">正在检测 ${escapeHtml(readyDev.model)} 中已安装的软件与目录…</span>`;
    return;
  }
  if (phoneFilters.length === 0) {
    bar.innerHTML = '<button class="chip active" data-dyn-id="all">全部</button>';
  } else {
    const primary = phoneFilters.filter((f) => f.group !== 'installed_only');
    const extra = phoneFilters.filter((f) => f.group === 'installed_only');
    const visible = showInstalledOnlyChips ? [...primary, ...extra] : primary;
    let html = visible
      .map((chip) => {
        const isAct = chip.id === activeCategory;
        const title = chip.paths.length ? `目录：${chip.paths.join('、')}` : chip.package_name || chip.label;
        return `<button class="chip${isAct ? ' active' : ''}" data-dyn-id="${escapeHtml(chip.id)}" title="${escapeHtml(title)}">${escapeHtml(chip.label)}</button>`;
      })
      .join('');
    if (extra.length > 0) {
      html += `<button class="chip" id="btn-toggle-more-apps" title="展开/收起检测到但暂未在公共目录导出文件的已装应用">${showInstalledOnlyChips ? '收起更多应用' : `+ 更多已装应用 (${extra.length})`}</button>`;
    }
    bar.innerHTML = html;
  }

  bar.querySelectorAll<HTMLButtonElement>('[data-dyn-id]').forEach((btn) => {
    btn.onclick = () => {
      const id = btn.dataset.dynId || 'all';
      activeCategory = id;
      renderPhoneChips();
      const chip = phoneFilters.find((f) => f.id === id);
      void scanPhoneFiles({
        category: id,
        paths: chip?.paths,
        extensions: chip?.extensions,
        package_name: chip?.package_name || undefined,
        bundle_id: chip?.bundle_id || undefined,
        label: chip?.label,
      });
    };
  });
  const moreBtn = document.getElementById('btn-toggle-more-apps');
  if (moreBtn) {
    moreBtn.onclick = () => {
      showInstalledOnlyChips = !showInstalledOnlyChips;
      renderPhoneChips();
    };
  }
}

async function loadPhoneFilters(serial: string, fresh = false) {
  if (phoneFiltersLoading) return;
  phoneFiltersLoading = true;
  renderPhoneChips();
  try {
    const res = await app.callServerTool({
      name: 'app_phone_detect_filters',
      arguments: { serial, fresh },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (!res.isError && sc.ok !== false && Array.isArray(sc.filters)) {
      phoneFilters = sc.filters as PhoneFilterChip[];
      phoneFiltersSerial = serial;
      if (!phoneFilters.some((f) => f.id === activeCategory)) {
        activeCategory = phoneFilters[0]?.id || 'all';
      }
    }
  } catch {
    // keep previous chips on transient hiccup
  } finally {
    phoneFiltersLoading = false;
    renderPhoneChips();
  }
}

async function scanPhoneFiles(
  opts: {
    category?: string;
    paths?: string[];
    extensions?: string[];
    bundle_id?: string;
    package_name?: string;
    label?: string;
  } = {}
) {
  const category = opts.category || activeCategory;
  const chip = phoneFilters.find((f) => f.id === category);
  const paths = opts.paths !== undefined ? opts.paths : chip?.paths;
  const extensions = opts.extensions !== undefined ? opts.extensions : chip?.extensions;
  const packageName = opts.package_name !== undefined ? opts.package_name : chip?.package_name;
  const bundleId = opts.bundle_id !== undefined ? opts.bundle_id : chip?.bundle_id;
  const label = opts.label || chip?.label || category;

  const query = $<HTMLInputElement>('phone-query').value.trim();
  setFeedback(`正在读取「${label}」…`, 'warn');
  phoneApps = [];
  phoneTelemetry = null;
  const args: Record<string, unknown> = { category, query, max_results: 30 };
  if (paths && paths.length) args.paths = paths;
  if (extensions && extensions.length) args.extensions = extensions;
  if (bundleId) args.bundle_id = bundleId;
  if (packageName && !(paths && paths.length)) args.package_name = packageName;

  const res = await app.callServerTool({ name: 'phone_list_files', arguments: args });
  const sc = (res.structuredContent || {}) as Record<string, unknown>;
  if (res.isError || sc.error) {
    phoneFiles = [];
    phoneContextText = String(sc.error || '读取失败');
    setFeedback('读取失败', 'err');
  } else {
    phoneFiles = (sc.files as PhoneFile[]) || [];
    if (phoneFiles.length) {
      phoneContextText = '';
    } else if (chip?.group === 'installed_only') {
      phoneContextText = `已检测到手机安装了「${label}」（${chip.package_name || ''}），但它在公共存储中暂无导出文件；Android 11+ 会限制免调试模式读取应用私有目录。`;
    } else {
      const checked = paths && paths.length ? `（已检查：${paths.join('、')}）` : '';
      phoneContextText = `「${label}」下暂无匹配文件${checked}。`;
    }
    setFeedback(`「${label}」共 ${phoneFiles.length} 个文件`, 'ok');
  }
  renderAll();
  if (phoneFiles.length > 0) {
    void loadPhoneFilePreviews(phoneFiles);
  }
}

function openImageLightbox(file: PhoneFile) {
  const lb = document.getElementById('img-lightbox') as HTMLDivElement | null;
  const img = document.getElementById('lb-img') as HTMLImageElement | null;
  const ttl = document.getElementById('lb-title');
  const meta = document.getElementById('lb-meta');
  if (!lb || !img) return;
  lightboxFile = file;
  const prev = phoneFilePreviews[file.remote_path];
  if (ttl) ttl.textContent = file.name;
  const src = prev?.preview_uri || prev?.thumb_uri || '';
  if (src) {
    img.src = src;
    img.hidden = false;
  } else {
    img.hidden = true;
  }
  if (meta) {
    const parts = [
      prev?.origin_label || file.source,
      prev?.friendly_time || file.modified_hint,
      formatBytes(file.size_bytes),
      prev?.chat_group ? `群聊：${prev.chat_group}` : prev?.chat_note || '',
      prev?.ocr_snippet ? `画面文字：${prev.ocr_snippet}` : '',
    ].filter(Boolean);
    meta.textContent = parts.join(' · ');
  }
  lb.hidden = false;
}

async function loadPhoneFilePreviews(files: PhoneFile[]) {
  const targets = files.slice(0, 20);
  if (!targets.length) return;
  try {
    const res = await app.callServerTool({
      name: 'app_phone_fetch_previews',
      arguments: {
        items: targets.map((f) => ({
          remote_path: f.remote_path,
          name: f.name,
          modified_hint: f.modified_hint,
          metadata: f.metadata || {},
        })),
        with_ocr: true,
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (!res.isError && sc.ok !== false && sc.previews && typeof sc.previews === 'object') {
      phoneFilePreviews = {
        ...phoneFilePreviews,
        ...(sc.previews as Record<string, PhoneFilePreview>),
      };
      renderAll();
    }
  } catch {
    // non-fatal thumbnail enhancement
  }
}

function renderLanDrop() {
  const st = lanDropState;
  const aliasEl = document.getElementById('ld-alias-label');
  const badge = document.getElementById('ld-status-badge');
  const metaEl = document.getElementById('ld-meta-line');
  const qsBtn = document.getElementById('btn-ld-quicksave') as HTMLButtonElement | null;
  const pendBox = document.getElementById('ld-pending-box');
  const peersBox = document.getElementById('ld-peers-list');
  const histBox = document.getElementById('ld-history-list');
  const tabCnt = document.getElementById('tab-landrop-count');
  if (!st || !peersBox || !histBox) return;

  const running = Boolean(st.running);
  const offline = Boolean(st.gateway_offline);
  const peers = (st.peers as Array<Record<string, unknown>>) || [];
  const pending = (st.pending_incoming as Array<Record<string, unknown>>) || [];
  const history = (st.history as Array<Record<string, unknown>>) || [];
  if (tabCnt) tabCnt.textContent = peers.length ? String(peers.length) : '';
  if (aliasEl) aliasEl.textContent = `局域网快传 · ${String(st.alias || '本机')}`;
  if (badge) {
    badge.textContent = offline ? '待启动服务' : running ? `在线 :${String(st.port || 53317)}` : '未监听';
    badge.dataset.tone = offline ? 'warn' : running ? 'ok' : 'neutral';
  }
  if (metaEl) {
    const webUrl = String(st.http_web_url || st.web_url || '');
    const fp = String(st.fingerprint_short || '');
    metaEl.textContent = offline
      ? '请先切到「手机配对」点「一键启动服务」，即可生成扫码快传二维码并自动发现附近设备。'
      : `本机地址 ${String(st.lan_ip || '')}:${String(st.port || 53317)} · 指纹 ${fp} · 网页快传 ${webUrl}`;
  }
  const qrBox = document.getElementById('ld-web-qr');
  if (qrBox) {
    const qrSvg = String(st.http_web_qr_svg || '');
    if (qrSvg && !offline) {
      qrBox.innerHTML = qrSvg;
    } else {
      qrBox.innerHTML = '<span class="ld-sub" style="color:#555;text-align:center">启动服务后生成扫码二维码</span>';
    }
  }
  const shareInfo = (st.share || {}) as Record<string, unknown>;
  const shareStopBtn = document.getElementById('btn-ld-share-stop') as HTMLButtonElement | null;
  const shareTitle = document.getElementById('ld-share-title');
  if (shareStopBtn) shareStopBtn.hidden = !Boolean(shareInfo.active);
  if (shareTitle) {
    const cnt = Array.isArray(shareInfo.files) ? shareInfo.files.length : 0;
    shareTitle.textContent = shareInfo.active
      ? `正在分享 ${cnt} 个文件（手机扫上方二维码即可直接下载）`
      : '把电脑文件分享到扫码网页（手机免装 App 直接下载）';
  }
  if (qsBtn) {
    const qs = Boolean(st.quick_save);
    qsBtn.textContent = qs ? '自动接收：开' : '自动接收：关';
  }

  if (pendBox) {
    pendBox.hidden = pending.length === 0;
    pendBox.innerHTML = pending
      .map((req) => {
        const sid = String(req.session_id || '');
        const files = (req.files as Array<Record<string, unknown>>) || [];
        const names = files.map((f) => String(f.fileName || '')).slice(0, 3).join('、');
        return `<div class="list-row">
          <div class="list-main">
            <span class="row-title">收到来自 ${escapeHtml(String(req.sender_alias || req.sender_ip || '附近设备'))} 的传输请求</span>
            <span class="row-sub">${escapeHtml(names || `${files.length} 个文件`)}</span>
          </div>
          <div class="row-actions">
            <button class="btn-primary btn-sm" data-ld-accept="${escapeHtml(sid)}">接受</button>
            <button class="btn-ghost btn-sm btn-danger-text" data-ld-decline="${escapeHtml(sid)}">拒绝</button>
          </div>
        </div>`;
      })
      .join('');
    pendBox.querySelectorAll<HTMLButtonElement>('[data-ld-accept]').forEach((b) => {
      b.onclick = () => void loadLanDropState('decide', { session_id: b.dataset.ldAccept, accept: true });
    });
    pendBox.querySelectorAll<HTMLButtonElement>('[data-ld-decline]').forEach((b) => {
      b.onclick = () => void loadLanDropState('decide', { session_id: b.dataset.ldDecline, accept: false });
    });
  }

  if (peers.length === 0) {
    peersBox.innerHTML =
      '<div class="empty-state"><p class="empty-sub">暂未发现附近设备。确认手机与电脑在同一 Wi-Fi 并打开万物协同或 LocalSend，再点「扫描附近设备」或输入对方 IP。</p></div>';
  } else {
    peersBox.innerHTML = peers
      .map((p, idx) => {
        const alias = String(p.alias || p.ip || '未知设备');
        const sub = `${String(p.ip || '')}:${String(p.port || 53317)} · ${String(p.device_model || p.device_type || 'device')}`;
        return `<div class="list-row">
          <div class="list-main">
            <span class="row-title">${escapeHtml(alias)}</span>
            <span class="row-sub">${escapeHtml(sub)}</span>
          </div>
          <div class="row-actions">
            <button class="btn-primary btn-sm" data-ld-send-idx="${idx}">发文件/文本</button>
          </div>
        </div>`;
      })
      .join('');
    peersBox.querySelectorAll<HTMLButtonElement>('[data-ld-send-idx]').forEach((b) => {
      b.onclick = () => {
        const peer = peers[Number(b.dataset.ldSendIdx)];
        if (!peer) return;
        lanDropSendTarget = String(peer.fingerprint || peer.ip || '');
        const box = document.getElementById('ld-send-box');
        const ttl = document.getElementById('ld-send-title');
        if (ttl) ttl.textContent = `发送给：${String(peer.alias || peer.ip)}`;
        if (box) box.hidden = false;
      };
    });
  }

  if (history.length === 0) {
    histBox.innerHTML = '<div class="empty-state"><p class="empty-sub">暂无局域网传输记录。手机端选择本机发送文件、照片或文本将自动保存在独立沙盘 局域网快传/ 中。</p></div>';
  } else {
    histBox.innerHTML = history
      .slice(0, 15)
      .map((h, idx) => {
        const dir = h.direction === 'send' ? '发出' : '收到';
        const tone = h.direction === 'send' ? 'neutral' : 'ok';
        const sub = `${dir} · ${String(h.peer_alias || h.peer_ip || '')} · ${formatBytes(Number(h.size_bytes || 0))}`;
        const hasPath = Boolean(h.local_path);
        const selLocal = hasPath && selectedLocalFiles.some((x) => x.local_path === String(h.local_path));
        return `<div class="list-row">
          <div class="list-main">
            <div class="row-head">
              <span class="row-title">${escapeHtml(String(h.file_name || '文件'))}</span>
              <span class="badge" data-tone="${tone}">${dir}</span>
            </div>
            <span class="row-sub">${escapeHtml(h.is_text && h.text_preview ? String(h.text_preview).slice(0, 80) : sub)}</span>
          </div>
          <div class="row-actions">
            ${hasPath ? `<button class="btn-ghost btn-sm" data-ld-ai-idx="${idx}">${selLocal ? '已选给 AI' : '选给 AI'}</button>` : ''}
          </div>
        </div>`;
      })
      .join('');
    histBox.querySelectorAll<HTMLButtonElement>('[data-ld-ai-idx]').forEach((b) => {
      b.onclick = () => {
        const item = history[Number(b.dataset.ldAiIdx)];
        if (!item || !item.local_path) return;
        const lp = String(item.local_path);
        const nm = String(item.file_name || '快传文件');
        if (!selectedLocalFiles.some((x) => x.local_path === lp)) {
          selectedLocalFiles.push({ local_path: lp, name: nm });
        }
        renderLanDrop();
        renderAiDock();
        const inp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
        if (inp) inp.focus();
        setFeedback(`已选中快传文件「${nm}」，在下方输入指令即可让 AI 处理`, 'ok');
      };
    });
  }
}

function toggleSelectPhoneFile(file: PhoneFile, selected: boolean) {
  const exists = selectedPhoneFiles.some((x) => x.remote_path === file.remote_path);
  if (selected && !exists) {
    selectedPhoneFiles.push(file);
  } else if (!selected && exists) {
    selectedPhoneFiles = selectedPhoneFiles.filter((x) => x.remote_path !== file.remote_path);
  }
  renderAll();
}

function renderAiDock() {
  const pillsBox = document.getElementById('ai-cmd-pills');
  const clearBtn = document.getElementById('btn-ai-clear') as HTMLButtonElement | null;
  if (!pillsBox) return;

  const pills: string[] = [];
  selectedPhoneFiles.forEach((f, idx) => {
    pills.push(
      `<span class="ai-pill" title="${escapeHtml(f.remote_path)}"><span>📄 ${escapeHtml(f.name)}</span><button type="button" data-rm-pfile="${idx}" aria-label="移除">×</button></span>`
    );
  });
  selectedLocalFiles.forEach((f, idx) => {
    pills.push(
      `<span class="ai-pill" title="${escapeHtml(f.local_path)}"><span>⚡ ${escapeHtml(f.name)}</span><button type="button" data-rm-lfile="${idx}" aria-label="移除">×</button></span>`
    );
  });
  if (attachTelemetry && phoneTelemetry) {
    pills.push(
      `<span class="ai-pill"><span>📊 内存与系统数据</span><button type="button" data-rm-snap="telemetry" aria-label="移除">×</button></span>`
    );
  }
  if (attachContextText && phoneContextText) {
    pills.push(
      `<span class="ai-pill"><span>📝 ${escapeHtml(phoneContextLabel || '屏幕/通知数据')}</span><button type="button" data-rm-snap="context" aria-label="移除">×</button></span>`
    );
  }
  if (clearBtn) clearBtn.hidden = pills.length === 0;

  if (pills.length === 0) {
    pillsBox.innerHTML =
      '<span class="ld-sub">先勾选上方任意手机文件，或点「内存与系统数据 / 截屏+OCR / 通知」，即可直接在这里给 AI 下达指令。</span>';
  } else {
    pillsBox.innerHTML = pills.join('');
    pillsBox.querySelectorAll<HTMLButtonElement>('[data-rm-pfile]').forEach((b) => {
      b.onclick = () => {
        selectedPhoneFiles.splice(Number(b.dataset.rmPfile), 1);
        renderAll();
      };
    });
    pillsBox.querySelectorAll<HTMLButtonElement>('[data-rm-lfile]').forEach((b) => {
      b.onclick = () => {
        selectedLocalFiles.splice(Number(b.dataset.rmLfile), 1);
        renderLanDrop();
        renderAiDock();
      };
    });
    pillsBox.querySelectorAll<HTMLButtonElement>('[data-rm-snap]').forEach((b) => {
      b.onclick = () => {
        if (b.dataset.rmSnap === 'telemetry') attachTelemetry = false;
        if (b.dataset.rmSnap === 'context') attachContextText = false;
        renderAiDock();
      };
    });
  }
}

function stopAiJobPoll() {
  if (aiJobPollTimer !== null) {
    window.clearInterval(aiJobPollTimer);
    aiJobPollTimer = null;
  }
}

function showAiResult(statusText: string, tone: 'ok' | 'warn' | 'err', bodyText: string) {
  const card = document.getElementById('ai-cmd-result') as HTMLDivElement | null;
  const badge = document.getElementById('ai-result-status');
  const body = document.getElementById('ai-result-body');
  if (!card || !badge || !body) return;
  card.hidden = false;
  badge.textContent = statusText;
  badge.dataset.tone = tone;
  body.textContent = bodyText;
}

async function dispatchAiPhoneCommand(explicitPrompt?: string) {
  if (aiCmdBusy) return;
  const inp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
  const sel = document.getElementById('ai-cmd-harness') as HTMLSelectElement | null;
  const sendBtn = document.getElementById('btn-ai-send') as HTMLButtonElement | null;
  const instruction = (explicitPrompt ?? inp?.value ?? '').trim();
  const harness = sel?.value || 'antigravity';

  const localPayload = [...selectedLocalFiles];
  if (attachContextText && lastScreenCapturePath && !localPayload.some((x) => x.local_path === lastScreenCapturePath)) {
    localPayload.push({ local_path: lastScreenCapturePath, name: '手机截屏.png' });
  }

  const hasData =
    selectedPhoneFiles.length > 0 ||
    localPayload.length > 0 ||
    (attachTelemetry && Boolean(phoneTelemetry)) ||
    (attachContextText && Boolean(phoneContextText));

  if (!instruction && !hasData) {
    setFeedback('请先输入指令或勾选要处理的手机数据', 'warn');
    if (inp) inp.focus();
    return;
  }

  aiCmdBusy = true;
  stopAiJobPoll();
  if (sendBtn) sendBtn.disabled = true;
  const prepareInChat = canSendMessage && harness === 'antigravity';
  setFeedback(selectedPhoneFiles.length ? `正在拉取 ${selectedPhoneFiles.length} 个手机文件并派发给 AI…` : '正在派发指令给 AI…', 'warn');
  showAiResult('正在处理…', 'warn', selectedPhoneFiles.length ? `正在通过 USB 拉取 ${selectedPhoneFiles.length} 个文件到独立沙盘并启动 ${harness}…` : `正在启动 ${harness} 执行指令…`);

  try {
    const res = await app.callServerTool({
      name: 'app_dispatch_phone_command',
      arguments: {
        instruction,
        phone_files: selectedPhoneFiles.map((f) => ({
          remote_path: f.remote_path,
          name: f.name,
          bundle_id: f.bundle_id || '',
          source: f.source || '',
        })),
        local_files: localPayload,
        telemetry: attachTelemetry && phoneTelemetry ? phoneTelemetry : undefined,
        context_text: attachContextText ? phoneContextText : '',
        context_label: phoneContextLabel,
        harness,
        prepare_only: prepareInChat,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      const errMsg = String(sc.error || '派发指令失败');
      setFeedback(errMsg, 'err');
      showAiResult('派发失败', 'err', errMsg);
      return;
    }

    if (inp && !explicitPrompt) inp.value = '';

    if (sc.mode === 'in_chat' && canSendMessage && sc.compiled_prompt) {
      await app.sendMessage({
        role: 'user',
        content: [{ type: 'text', text: String(sc.compiled_prompt) }],
      });
      const pulledCnt = Array.isArray(sc.pulled_files) ? sc.pulled_files.length : 0;
      setFeedback('已直接送入当前 AI 对话执行', 'ok');
      showAiResult('已送入当前对话', 'ok', `已自动拉取 ${pulledCnt} 个手机文件到沙盘：\n${String(sc.task_dir || '')}\n并发送指令至当前对话。`);
      return;
    }

    const job = (sc.job || {}) as Record<string, unknown>;
    const jobId = String(job.job_id || '');
    const pulledCnt = Array.isArray(sc.pulled_files) ? sc.pulled_files.length : 0;
    setFeedback(`已派发给 ${String(sc.harness || harness)} 执行`, 'ok');
    showAiResult(
      `${String(sc.harness || harness)} 执行中`,
      'warn',
      `已在左侧对话列表发起任务（${job.status || 'running'}）\n沙盘目录：${String(sc.task_dir || '')}` +
        (pulledCnt ? `\n已自动拉取 ${pulledCnt} 个手机文件` : '') +
        (job.reply_text ? `\n\n${String(job.reply_text)}` : '\n正在等待 AI 回复…')
    );

    if (jobId && String(job.status || '') !== 'done' && String(job.status || '') !== 'error') {
      let ticks = 0;
      aiJobPollTimer = window.setInterval(async () => {
        ticks += 1;
        if (ticks > 90) {
          stopAiJobPoll();
          return;
        }
        try {
          const pr = await app.callServerTool({
            name: 'app_poll_phone_command',
            arguments: { job_id: jobId, ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}) },
          });
          const psc = (pr.structuredContent || {}) as Record<string, unknown>;
          const pj = (psc.job || {}) as Record<string, unknown>;
          const st = String(pj.status || '');
          const rep = String(pj.reply_text || pj.summary || '');
          if (st === 'done' || st === 'completed') {
            stopAiJobPoll();
            setFeedback('AI 已完成手机数据处理', 'ok');
            showAiResult('执行完成', 'ok', rep || `已完成！结果保存在沙盘：${String(sc.task_dir || '')}`);
          } else if (st === 'error' || st === 'failed') {
            stopAiJobPoll();
            showAiResult('执行出错', 'err', String(pj.error || rep || '执行失败'));
          } else if (rep) {
            showAiResult(`${String(sc.harness || harness)} 执行中`, 'warn', rep);
          }
        } catch {
          // ignore transient poll hiccup
        }
      }, 2000);
    }
  } catch (err) {
    setFeedback(`派发异常：${String(err)}`, 'err');
    showAiResult('派发异常', 'err', String(err));
  } finally {
    aiCmdBusy = false;
    if (sendBtn) sendBtn.disabled = false;
  }
}

async function loadLanDropState(action: string, extra: Record<string, unknown> = {}) {
  setFeedback(action === 'scan' ? '正在扫描局域网设备…' : action === 'send' ? '正在局域网极速传输…' : '同步局域网快传…', 'neutral');
  try {
    const res = await app.callServerTool({
      name: 'app_landrop_action',
      arguments: {
        action,
        ...extra,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      setFeedback(String(sc.error || '局域网快传操作失败'), 'err');
      return;
    }
    if (action === 'send') {
      setFeedback(`已直传 ${String(sc.sent_count || 0)} 项到对方设备`, 'ok');
      const box = document.getElementById('ld-send-box');
      if (box) box.hidden = true;
      await loadLanDropState('status');
      return;
    }
    lanDropState = (sc.status as Record<string, unknown>) || sc;
    renderLanDrop();
    setFeedback(action === 'scan' ? `扫描完成 · 发现 ${((lanDropState.peers as unknown[]) || []).length} 台设备` : '局域网快传就绪', 'ok');
  } catch (err) {
    setFeedback(`局域网快传异常：${String(err)}`, 'err');
  }
}

function bindUI() {
  document.querySelectorAll<HTMLButtonElement>('[data-tab]').forEach((btn) => {
    btn.onclick = () => switchTab(btn.dataset.tab as 'phone' | 'landrop' | 'pair' | 'tasks');
  });

  const btnLdScan = document.getElementById('btn-ld-scan');
  if (btnLdScan) btnLdScan.onclick = () => void loadLanDropState('scan', { subnet_scan: false });
  const btnLdSub = document.getElementById('btn-ld-subnet');
  if (btnLdSub) btnLdSub.onclick = () => void loadLanDropState('scan', { subnet_scan: true });
  const btnLdQs = document.getElementById('btn-ld-quicksave');
  if (btnLdQs) {
    btnLdQs.onclick = () => {
      const next = !Boolean(lanDropState?.quick_save);
      void loadLanDropState('settings', { quick_save: next });
    };
  }
  const btnLdInbox = document.getElementById('btn-ld-inbox');
  if (btnLdInbox) btnLdInbox.onclick = () => void loadLanDropState('open_inbox');
  const btnLdCopyWeb = document.getElementById('btn-ld-copy-web');
  if (btnLdCopyWeb) {
    btnLdCopyWeb.onclick = () => {
      const url = String(lanDropState?.http_web_url || lanDropState?.web_url || '');
      if (url) void copyText(url);
    };
  }
  const btnLdShareToggle = document.getElementById('btn-ld-share-toggle');
  if (btnLdShareToggle) {
    btnLdShareToggle.onclick = () => {
      const box = document.getElementById('ld-share-box');
      if (box) box.hidden = !box.hidden;
    };
  }
  const btnLdShareClose = document.getElementById('btn-ld-share-close');
  if (btnLdShareClose) {
    btnLdShareClose.onclick = () => {
      const box = document.getElementById('ld-share-box');
      if (box) box.hidden = true;
    };
  }
  const btnLdShareGo = document.getElementById('btn-ld-share-go');
  if (btnLdShareGo) {
    btnLdShareGo.onclick = () => {
      const raw = (document.getElementById('ld-share-paths') as HTMLInputElement | null)?.value.trim() || '';
      const paths = raw ? raw.split(/[,，\n]+/).map((s) => s.trim()).filter(Boolean) : [];
      if (!paths.length) { setFeedback('请粘贴要分享给手机下载的文件路径', 'warn'); return; }
      void loadLanDropState('share_start', { file_paths: paths });
    };
  }
  const btnLdShareStop = document.getElementById('btn-ld-share-stop');
  if (btnLdShareStop) {
    btnLdShareStop.onclick = () => void loadLanDropState('share_stop');
  }
  const btnLdProbe = document.getElementById('btn-ld-probe');
  if (btnLdProbe) {
    btnLdProbe.onclick = () => {
      const ip = (document.getElementById('ld-probe-ip') as HTMLInputElement | null)?.value.trim() || '';
      if (!ip) { setFeedback('请输入对方局域网 IP', 'warn'); return; }
      void loadLanDropState('probe', { probe_ip: ip });
    };
  }
  const btnLdSendClose = document.getElementById('btn-ld-send-close');
  if (btnLdSendClose) {
    btnLdSendClose.onclick = () => {
      const box = document.getElementById('ld-send-box');
      if (box) box.hidden = true;
    };
  }
  const btnLdSendGo = document.getElementById('btn-ld-send-go');
  if (btnLdSendGo) {
    btnLdSendGo.onclick = () => {
      const rawPaths = (document.getElementById('ld-send-paths') as HTMLInputElement | null)?.value.trim() || '';
      const text = (document.getElementById('ld-send-text') as HTMLInputElement | null)?.value.trim() || '';
      const pin = (document.getElementById('ld-send-pin') as HTMLInputElement | null)?.value.trim() || '';
      const paths = rawPaths ? rawPaths.split(/[,，\n]+/).map((s) => s.trim()).filter(Boolean) : [];
      if (!paths.length && !text) { setFeedback('请填写要发送的文件路径或文本', 'warn'); return; }
      void loadLanDropState('send', { target: lanDropSendTarget, file_paths: paths, text, pin });
    };
  }

  document.querySelectorAll<HTMLButtonElement>('[data-os]').forEach((btn) => {
    btn.onclick = () => {
      pairPlatform = (btn.dataset.os as 'iphone' | 'android') || 'iphone';
      renderPairing();
    };
  });

  document.querySelectorAll<HTMLButtonElement>('[data-srv-mode]').forEach((btn) => {
    btn.onclick = () => {
      const nextMode = (btn.dataset.srvMode as 'lan' | 'official_relay' | 'custom_server') || 'lan';
      selectedServerMode = nextMode;
      syncServerModeUI(pairing?.server_config, false);
      if (nextMode === 'lan') {
        void applyServerMode('lan');
      } else if (nextMode === 'official_relay' && pairing?.server_config?.official_relay_url) {
        void applyServerMode('official_relay', pairing.server_config.official_relay_url);
      } else if (nextMode === 'custom_server' && pairing?.server_config?.custom_server_url) {
        void applyServerMode('custom_server', pairing.server_config.custom_server_url);
      }
    };
  });

  $<HTMLButtonElement>('btn-update-qr').onclick = () => {
    void applyServerMode(selectedServerMode, $<HTMLInputElement>('pair-base-url').value.trim());
  };

  const btnStartGw = document.getElementById('btn-start-gw') as HTMLButtonElement | null;
  if (btnStartGw) {
    btnStartGw.onclick = async () => {
      btnStartGw.disabled = true;
      setFeedback('正在启动本地远程网关…', 'warn');
      try {
        const res = await app.callServerTool({
          name: 'app_start_remote_gateway',
          arguments: { ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}) },
        });
        const sc = (res.structuredContent || {}) as Record<string, unknown>;
        if (res.isError || sc.ok === false) {
          setFeedback('启动失败，请查看日志或终端运行 ag-phone remote', 'err');
        } else {
          setFeedback('远程网关已启动，可立即扫码配对', 'ok');
          await loadPairingInfo($<HTMLInputElement>('pair-base-url').value.trim());
        }
      } catch (err) {
        setFeedback(`启动失败：${String(err)}`, 'err');
      } finally {
        btnStartGw.disabled = false;
      }
    };
  }

  const btnSyncH = document.getElementById('btn-sync-harnesses') as HTMLButtonElement | null;
  if (btnSyncH) {
    btnSyncH.onclick = async () => {
      btnSyncH.disabled = true;
      setFeedback('正在同步 MCP 到其他 AgentHarness', 'warn');
      try {
        const res = await app.callServerTool({
          name: 'app_install_all_harnesses',
          arguments: { target: 'all', ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}) },
        });
        const sc = (res.structuredContent || {}) as Record<string, unknown>;
        if (pairing && Array.isArray(sc.harnesses)) {
          pairing.harnesses = sc.harnesses as HarnessClientInfo[];
          renderPairing();
        }
        setFeedback('已同步注册到全部已检测 AgentHarness', 'ok');
      } catch (err) {
        setFeedback(`同步失败：${String(err)}`, 'err');
      } finally {
        btnSyncH.disabled = false;
      }
    };
  }

  $<HTMLInputElement>('phone-query').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') void scanPhoneFiles({ category: activeCategory });
  });

  $<HTMLButtonElement>('btn-refresh').onclick = async () => {
    await refreshDashboard(false);
    const readyDev = (state.devices || []).find((d) => d.state === 'ready');
    if (readyDev) void loadPhoneFilters(readyDev.serial, true);
  };
  const btnAwakeToggle = document.getElementById('btn-awake-toggle') as HTMLButtonElement | null;
  if (btnAwakeToggle) {
    btnAwakeToggle.onclick = () => {
      const curEnabled = Boolean(state.keep_awake?.enabled);
      void toggleKeepAwake(!curEnabled, true, true);
    };
  }
  const btnAwakeLid = document.getElementById('btn-awake-lid') as HTMLButtonElement | null;
  if (btnAwakeLid) {
    btnAwakeLid.onclick = () => void toggleKeepAwake(true, true, true);
  }
  const btnAwakeEco = document.getElementById('btn-awake-eco') as HTMLButtonElement | null;
  if (btnAwakeEco) {
    btnAwakeEco.onclick = () => {
      const curMode = state.keep_awake?.standby_mode || 'deep_sleep';
      const nextMode = curMode === 'deep_sleep' ? 'instant' : 'deep_sleep';
      void runKeepAwakeAction(
        { action: 'set_mode', standby_mode: nextMode },
        nextMode === 'deep_sleep' ? '正在切换为真·深度休眠待机…' : '正在切换为 0 秒极速秒醒模式…'
      );
    };
  }
  const btnAwakeScreenOff = document.getElementById('btn-awake-screen-off') as HTMLButtonElement | null;
  if (btnAwakeScreenOff) {
    btnAwakeScreenOff.onclick = () => {
      const dimmed = Boolean(state.keep_awake?.dimmed_by_bridge);
      const isDeep = (state.keep_awake?.standby_mode || 'deep_sleep') === 'deep_sleep';
      if (dimmed) {
        void runKeepAwakeAction({ action: 'wake_screen' }, '正在恢复屏幕亮度…');
      } else if (isDeep) {
        void runKeepAwakeAction({ action: 'deep_sleep_now' }, '正在进入 ~0.25W 真·硬件深度休眠…');
      } else {
        void runKeepAwakeAction({ action: 'screen_off' }, '正在立即熄屏（后台工作不停）…');
      }
    };
  }
  const btnAwakeRestoreLpm = document.getElementById('btn-awake-restore-lpm') as HTMLButtonElement | null;
  if (btnAwakeRestoreLpm) {
    btnAwakeRestoreLpm.onclick = () =>
      void runKeepAwakeAction({ action: 'restore_system_lpm' }, '正在恢复 macOS 原厂电量模式…');
  }
  const btnAwakeGui = document.getElementById('btn-awake-gui') as HTMLButtonElement | null;
  if (btnAwakeGui) {
    btnAwakeGui.onclick = () => {
      const nextGui = !Boolean(state.keep_awake?.gui_ready);
      const keepEco = Boolean(state.keep_awake?.self_eco_mode ?? state.keep_awake?.low_power_mode ?? true);
      void toggleKeepAwake(true, true, keepEco, nextGui);
    };
  }
  $<HTMLButtonElement>('btn-open-sandbox').onclick = async () => {
    try {
      const res = await app.callServerTool({
        name: 'app_open_sandbox_dir',
        arguments: state.workspace_root ? { workspace_root: state.workspace_root } : {},
      });
      const sc = (res.structuredContent || {}) as Record<string, unknown>;
      setFeedback(`已打开 ${String(sc.sandbox_root || '独立沙盘目录')}`, 'ok');
    } catch (err) {
      setFeedback(`打开失败：${String(err)}`, 'err');
    }
  };

  const btnLive = document.getElementById('btn-phone-live') as HTMLButtonElement | null;
  if (btnLive) {
    btnLive.onclick = () => {
      if (liveActive) {
        void stopPhoneLiveStream(false);
      } else {
        void startPhoneLiveStream();
      }
    };
  }
  const btnLiveStop = document.getElementById('btn-live-stop') as HTMLButtonElement | null;
  if (btnLiveStop) btnLiveStop.onclick = () => void stopPhoneLiveStream(false);
  const btnLiveSend = document.getElementById('btn-live-send') as HTMLButtonElement | null;
  if (btnLiveSend) btnLiveSend.onclick = () => void stopPhoneLiveStream(true);
  const btnAdbWifiGo = document.getElementById('btn-adb-wifi-go') as HTMLButtonElement | null;
  if (btnAdbWifiGo) btnAdbWifiGo.onclick = () => void connectWirelessAdb();

  const btnInspect = document.getElementById('btn-phone-inspect') as HTMLButtonElement | null;
  if (btnInspect) {
    btnInspect.onclick = async () => {
      setFeedback('正在读取手机内存、存储、进程与运行数据…', 'warn');
      phoneFiles = [];
      phoneApps = [];
      phoneContextText = '';
      phoneTelemetry = null;
      const res = await app.callServerTool({ name: 'app_phone_inspect_system', arguments: {} });
      const sc = (res.structuredContent || {}) as Record<string, unknown>;
      if (res.isError || sc.ok === false || sc.error) {
        phoneContextText = String(sc.error || '读取系统数据失败');
        phoneContextLabel = '系统数据';
        setFeedback('读取失败', 'err');
      } else {
        phoneTelemetry = sc;
        attachTelemetry = true;
        phoneContextLabel = '内存与系统数据';
        setFeedback('已读取手机实时内存与系统数据（已自动附带到底部 AI 指令台）', 'ok');
      }
      renderAll();
    };
  }

  $<HTMLButtonElement>('btn-phone-apps').onclick = async () => {
    setFeedback('读取应用列表', 'warn');
    phoneFiles = [];
    phoneTelemetry = null;
    phoneContextText = '';
    const query = $<HTMLInputElement>('phone-query').value.trim();
    const res = await app.callServerTool({ name: 'phone_list_apps', arguments: { query } });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      phoneContextText = String(sc.error || '读取失败');
      setFeedback('读取失败', 'err');
    } else {
      phoneApps = (sc.apps as PhoneApp[]) || [];
      setFeedback(`共 ${phoneApps.length} 个应用`, 'ok');
    }
    renderAll();
  };

  $<HTMLButtonElement>('btn-phone-screen').onclick = async () => {
    setFeedback('正在抓取手机屏幕并做中文 OCR', 'warn');
    phoneFiles = [];
    phoneApps = [];
    phoneTelemetry = null;
    lastScreenCapturePath = '';
    const res = await app.callServerTool({ name: 'phone_read_context', arguments: { mode: 'screen' } });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      phoneContextText = String(sc.error || '读取失败');
      setFeedback('未捕获到屏幕', 'err');
    } else {
      lastScreenCapturePath = String(sc.local_path || '');
      const lines = (sc.visible_texts as string[]) || [];
      phoneContextText = lines.length ? lines.join('\n') : (String(sc.ocr_text || '') || JSON.stringify(sc, null, 2));
      phoneContextLabel = '截屏+OCR';
      attachContextText = true;
      setFeedback(`已提取 ${lines.length} 行屏幕文字（已附带到底部 AI 指令台）`, 'ok');
    }
    renderAll();
  };

  $<HTMLButtonElement>('btn-phone-notif').onclick = async () => {
    setFeedback('读取手机通知', 'warn');
    phoneFiles = [];
    phoneApps = [];
    phoneTelemetry = null;
    const query = $<HTMLInputElement>('phone-query').value.trim();
    const res = await app.callServerTool({
      name: 'phone_read_context',
      arguments: { mode: 'notifications', app_filter: query },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      phoneContextText = String(sc.error || '读取失败');
      setFeedback('读取失败', 'err');
    } else {
      const notifs = (sc.notifications as Array<{ package: string; title: string; text: string }>) || [];
      phoneContextText = notifs.length
        ? notifs.map((n) => `[${n.package}] ${n.title}: ${n.text}`).join('\n')
        : JSON.stringify(sc, null, 2);
      phoneContextLabel = '手机通知';
      attachContextText = true;
      setFeedback(`已读取 ${notifs.length} 条通知（已附带到底部 AI 指令台）`, 'ok');
    }
    renderAll();
  };

  const btnAiSend = document.getElementById('btn-ai-send') as HTMLButtonElement | null;
  if (btnAiSend) btnAiSend.onclick = () => void dispatchAiPhoneCommand();
  const aiInp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
  if (aiInp) {
    aiInp.addEventListener('keydown', (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault();
        void dispatchAiPhoneCommand();
      }
    });
  }
  const btnAiClear = document.getElementById('btn-ai-clear') as HTMLButtonElement | null;
  if (btnAiClear) {
    btnAiClear.onclick = () => {
      selectedPhoneFiles = [];
      selectedLocalFiles = [];
      attachTelemetry = false;
      attachContextText = false;
      renderAll();
      renderLanDrop();
    };
  }
  const btnAiResClose = document.getElementById('btn-ai-result-close') as HTMLButtonElement | null;
  if (btnAiResClose) {
    btnAiResClose.onclick = () => {
      const card = document.getElementById('ai-cmd-result') as HTMLDivElement | null;
      if (card) card.hidden = true;
    };
  }
  const lb = document.getElementById('img-lightbox') as HTMLDivElement | null;
  const btnLbClose = document.getElementById('btn-lb-close') as HTMLButtonElement | null;
  const closeLb = () => {
    if (lb) lb.hidden = true;
    lightboxFile = null;
  };
  if (btnLbClose) btnLbClose.onclick = closeLb;
  if (lb) {
    lb.onclick = (e) => {
      if (e.target === lb) closeLb();
    };
  }
  const btnLbSel = document.getElementById('btn-lb-select') as HTMLButtonElement | null;
  if (btnLbSel) {
    btnLbSel.onclick = () => {
      if (!lightboxFile) return;
      toggleSelectPhoneFile(lightboxFile, true);
      closeLb();
      const inp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
      if (inp) inp.focus();
    };
  }
  const btnLbRun = document.getElementById('btn-lb-run') as HTMLButtonElement | null;
  if (btnLbRun) {
    btnLbRun.onclick = () => {
      if (!lightboxFile) return;
      const target = lightboxFile;
      closeLb();
      selectedPhoneFiles = [target];
      renderAiDock();
      void dispatchAiPhoneCommand(`请读取我从手机拉取的图片「${target.name}」，识别画面里的全部文字与重点内容并整理给我。`);
    };
  }
  document.querySelectorAll<HTMLButtonElement>('[data-quick-prompt]').forEach((btn) => {
    btn.onclick = () => {
      const prompt = btn.dataset.quickPrompt || '';
      if (aiInp) {
        aiInp.value = prompt;
        aiInp.focus();
      }
    };
  });
  renderAiDock();
}

function renderPaneBindOptions(convs: Array<{ id: string; title: string; folder_name?: string; running?: boolean }>) {
  const bar = document.getElementById('pane-bind-bar') as HTMLDivElement | null;
  const sel = document.getElementById('pane-conv-sel') as HTMLSelectElement | null;
  if (!bar || !sel || !canSendMessage) return;
  bar.hidden = false;
  if (convs.length) {
    sel.innerHTML = convs
      .map((c) => {
        const prefix = c.folder_name ? `[${c.folder_name}] ` : '';
        return `<option value="${escapeHtml(c.id)}">${escapeHtml(prefix + c.title)}</option>`;
      })
      .join('');
    if (boundConvId && convs.some((c) => c.id === boundConvId)) {
      sel.value = boundConvId;
    } else if (!boundConvId && convs[0]) {
      boundConvId = convs[0].id;
      sel.value = boundConvId;
    }
  }
}

async function pollInSessionReplies(loadConvs = false): Promise<boolean> {
  if (!canSendMessage || panePollBusy) return false;
  panePollBusy = true;
  let hadErr = false;
  try {
    const res = await app.callServerTool({
      name: 'app_pane_poll_replies',
      arguments: {
        pane_id: paneId,
        bound_conv_id: boundConvId,
        can_send: true,
        include_conversations: loadConvs || !paneConvsLoaded,
        wait_ms: loadConvs ? 0 : 8000,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (typeof sc.recommended_poll_ms === 'number' && sc.recommended_poll_ms >= 40) {
      panePollDelayMs = Math.min(2500, Math.max(40, sc.recommended_poll_ms));
    }
    if (sc.bound_conv_id && !boundConvId) {
      boundConvId = String(sc.bound_conv_id);
    }
    if (Array.isArray(sc.conversations)) {
      paneConvsLoaded = true;
      renderPaneBindOptions(sc.conversations as Array<{ id: string; title: string; folder_name?: string; running?: boolean }>);
    } else if (canSendMessage) {
      const bar = document.getElementById('pane-bind-bar') as HTMLDivElement | null;
      if (bar) bar.hidden = false;
    }
    const claimed = sc.claimed as { reply_id?: string; delivery_text?: string; user_text?: string } | null;
    if (claimed && claimed.reply_id && claimed.delivery_text) {
      try {
        await app.sendMessage({
          role: 'user',
          content: [{ type: 'text', text: claimed.delivery_text }],
        });
        await app.callServerTool({
          name: 'app_pane_ack_reply',
          arguments: {
            reply_id: claimed.reply_id,
            ok: true,
            ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
          },
        });
        setFeedback(`已将手机消息直接送入本会话`, 'ok');
        panePollDelayMs = 40;
      } catch (err) {
        await app.callServerTool({
          name: 'app_pane_ack_reply',
          arguments: {
            reply_id: claimed.reply_id,
            ok: false,
            error: String(err),
            ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
          },
        });
      }
    }
  } catch {
    hadErr = true;
  } finally {
    panePollBusy = false;
  }
  return hadErr;
}

function scheduleNextPanePoll(delayMs?: number) {
  if (!canSendMessage) return;
  if (panePollTimer !== null) {
    window.clearTimeout(panePollTimer);
  }
  // Long-poll returns immediately on new messages; short 80ms gap keeps near-zero latency while staying gentle on CPU
  const wait = typeof delayMs === 'number' ? delayMs : Math.min(200, Math.max(40, panePollDelayMs));
  panePollTimer = window.setTimeout(async () => {
    const hadErr = await pollInSessionReplies(false);
    scheduleNextPanePoll(hadErr ? 1200 : undefined);
  }, wait);
}

function startPaneReplyBridge() {
  if (!canSendMessage || panePollTimer !== null) return;
  const sel = document.getElementById('pane-conv-sel') as HTMLSelectElement | null;
  if (sel) {
    sel.onchange = () => {
      boundConvId = sel.value;
      void pollInSessionReplies(false);
    };
  }
  void pollInSessionReplies(true).finally(() => scheduleNextPanePoll(50));
}

// Register handlers BEFORE connect so zero notifications are missed
app.ontoolresult = (result) => {
  if (result.structuredContent) {
    receivedInitialResult = true;
    const payload = result.structuredContent as DashboardState;
    if (payload.bound_conversation_id) {
      boundConvId = payload.bound_conversation_id;
    }
    applyDashboardPayload(payload);
    setFeedback('已就绪', 'ok');
    if (payload.devices_stale) {
      void refreshDashboard(true);
    }
  }
};
app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

// Immediate synchronous UI wiring + Frame-0 SSR boot render BEFORE async handshake (0ms paint)
bindUI();
switchTab('phone');
const bootPayload = (window as unknown as { __BOOT?: DashboardState | null }).__BOOT;
if (bootPayload && typeof bootPayload === 'object') {
  receivedInitialResult = true;
  applyDashboardPayload(bootPayload);
  setFeedback('已就绪', 'ok');
}

async function init() {
  await app.connect();
  mcpConnected = true;
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  const caps = app.getHostCapabilities();
  canSendMessage = Boolean((caps as Record<string, unknown> | undefined)?.message);
  if (canSendMessage) {
    startPaneReplyBridge();
  }
  const readyDev = (state.devices || []).find((d) => d.state === 'ready');
  if (readyDev && readyDev.serial !== phoneFiltersSerial) {
    void loadPhoneFilters(readyDev.serial, false);
  } else {
    renderPhoneChips();
  }
  if (receivedInitialResult && phoneFiles.length > 0) {
    renderAll();
  }
  // Only fall back to an explicit dashboard fetch if neither SSR __BOOT nor host tool-result arrived
  if (!receivedInitialResult) {
    setTimeout(() => {
      if (!receivedInitialResult) {
        void refreshDashboard(true);
      }
    }, 120);
  }
}

void init();
