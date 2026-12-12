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
  ocr_done?: boolean;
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
let lanDropQrMode: 'auto' | 'remote' | 'lan' = 'auto';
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
let lastScreenPreviewUri = '';
let lastScreenNotice = '';
let lastScreenIsStale = false;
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
let scanSeq = 0;
let lastDevicesSig = '';
let lastFoldersSig = '';
let lastChipsSig = '';
let lastPairingSig = '';
let lastLanDropFetchTs = 0;
let phoneResultsDelegated = false;
let phoneChipsDelegated = false;
const filesCache = new Map<string, { files: PhoneFile[]; contextText: string; ts: number }>();
const MEDIA_EXTS = new Set(['.jpg', '.jpeg', '.png', '.webp', '.heic', '.gif', '.bmp', '.mp4', '.mov']);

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
    if (lanDropState) {
      renderLanDrop();
    }
    if (!lanDropState || Date.now() - lastLanDropFetchTs > 3000) {
      void loadLanDropState('status', {}, Boolean(lanDropState));
    }
    startLanDropPoll();
  }
  if (tab !== 'landrop') {
    stopLanDropPoll();
  }
}

let lanDropPollTimer: number | null = null;
function startLanDropPoll() {
  if (lanDropPollTimer !== null) return;
  lanDropPollTimer = window.setInterval(() => {
    if (activeTab === 'landrop' && mcpConnected) {
      void loadLanDropState('status', {}, true);
    }
  }, 3500);
}
function stopLanDropPoll() {
  if (lanDropPollTimer !== null) {
    window.clearInterval(lanDropPollTimer);
    lanDropPollTimer = null;
  }
}

function renderPairing(force = false) {
  const box = $<HTMLDivElement>('pair-content');
  if (!pairing) {
    box.innerHTML = '<div class="empty-state"><p class="empty-sub">正在准备配对二维码</p></div>';
    lastPairingSig = '';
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
  gwPill.textContent = pairing.gateway_running ? '已启动' : '未启动';
  gwPill.dataset.tone = pairing.gateway_running ? 'ok' : 'warn';
  const startGwBtn = document.getElementById('btn-start-gw') as HTMLButtonElement | null;
  if (startGwBtn) startGwBtn.hidden = pairing.gateway_running;

  document.querySelectorAll<HTMLButtonElement>('[data-os]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.os === pairPlatform);
  });

  const pairSig = `${pairPlatform}|${pairing.mobile_url}|${(pairing.harnesses || []).map((h) => `${h.id}:${h.mcp_installed}`).join(',')}`;
  if (!force && pairSig === lastPairingSig) {
    return;
  }
  lastPairingSig = pairSig;

  if (pairPlatform === 'iphone') {
    box.innerHTML = `
      <div class="pair-grid">
        <div class="qr-frame" aria-label="扫码使用二维码">${pairing.mobile_qr_svg}</div>
        <div class="pair-info">
          <p class="pair-title">手机扫码远程使用</p>
          <p class="pair-desc">微信或相机扫码即用，支持添加到下拉控制中心一键打开。</p>
          <code class="pair-url">${escapeHtml(pairing.mobile_url)}</code>
          <div class="pair-actions">
            <button id="btn-export-iphone" class="btn-primary btn-sm">导出快捷指令</button>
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
        <div class="qr-frame" aria-label="扫码使用二维码">${pairing.mobile_qr_svg}</div>
        <div class="pair-info">
          <p class="pair-title">手机扫码远程使用</p>
          <p class="pair-desc">微信或浏览器扫码即用，也可添加到桌面像 App 一样打开。</p>
          <code class="pair-url">${escapeHtml(pairing.mobile_url)}</code>
          <div class="pair-actions">
            <button id="btn-push-android" class="btn-primary btn-sm">推送到手机</button>
            <button id="btn-export-android" class="btn-ghost btn-sm">导出安装包</button>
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
      badge.textContent = '局域网直连';
      badge.dataset.tone = 'ok';
    } else if (mode === 'official_relay') {
      badge.textContent = '托管服务器';
      badge.dataset.tone = 'neutral';
    } else {
      badge.textContent = '自有服务器';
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
  const prevReadySerial = (state.devices || []).find((d) => d.state === 'ready')?.serial || '';
  state = { ...state, ...payload };
  if (payload.pairing) {
    pairing = payload.pairing;
  }
  renderKeepAwake();
  renderHeaderCounts();
  renderDevices();
  renderFolders();
  if (activeTab === 'pair' && pairing) {
    renderPairing();
  }
  const readyDev = (state.devices || []).find((d) => d.state === 'ready');
  if (!readyDev) {
    if (prevReadySerial) filesCache.clear();
    phoneFilters = [];
    phoneFiltersSerial = '';
    renderPhoneChips();
  } else if (mcpConnected && (readyDev.serial !== phoneFiltersSerial || phoneFilters.length === 0)) {
    if (prevReadySerial && prevReadySerial !== readyDev.serial) filesCache.clear();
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
  badge.textContent = active
    ? isDeep
      ? '省电待机'
      : '随时秒醒'
    : '未开启';
  badge.dataset.tone = ka.screen_locked && guiOn ? 'warn' : active ? 'ok' : 'neutral';
  bar.title = active
    ? isDeep
      ? '空闲自动省电休眠，有手机任务时自动唤醒处理'
      : '保持随时在线，合盖也可继续后台运行'
    : '开启后合盖或息屏时仍可接收并处理手机发来的任务';
  btn.textContent = active ? '关闭' : '开启';
  btn.className = active ? 'btn-ghost btn-sm' : 'btn-primary btn-sm';
  if (lpmFixBtn) {
    lpmFixBtn.hidden = !dirtySysLpm;
    lpmFixBtn.title = '恢复系统正常电量模式';
  }
  if (scrBtn) {
    scrBtn.hidden = !active;
    scrBtn.textContent = dimmed ? '恢复亮屏' : isDeep ? '立即休眠' : '立即息屏';
    scrBtn.title = dimmed ? '恢复屏幕亮度' : isDeep ? '立即进入省电休眠' : '立即熄屏继续工作';
  }
  if (ecoBtn) {
    ecoBtn.hidden = !active;
    ecoBtn.textContent = isDeep ? '切秒醒' : '切省电';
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

function renderHeaderCounts() {
  const devCount = (state.devices || []).length;
  const folderCount = (state.task_folders || []).length;
  $<HTMLSpanElement>('tab-phone-count').textContent = devCount > 0 ? String(devCount) : '';
  $<HTMLSpanElement>('tab-tasks-count').textContent = folderCount > 0 ? String(folderCount) : '';
  const sbEl = $<HTMLSpanElement>('sandbox-path');
  if (sbEl && state.sandbox_root) sbEl.textContent = state.sandbox_root;
}

function renderDevices() {
  const devBox = $<HTMLDivElement>('devices-strip');
  const devs = state.devices || [];
  const sig = JSON.stringify(devs.map((d) => [d.serial, d.state, d.model, d.os_version, d.hint]));
  if (sig === lastDevicesSig) return;
  lastDevicesSig = sig;
  if (devs.length === 0) {
    devBox.innerHTML =
      '<div class="empty-state"><p class="empty-title">还没有连接手机</p><p class="empty-sub">用数据线连上手机，或点下方「无线连接」免插线读取</p></div>';
    return;
  }
  devBox.innerHTML = devs
    .map((d) => {
      const ready = d.state === 'ready';
      const statusLabel = ready
        ? '已连接'
        : d.state === 'mtp_locked'
        ? '待授权'
        : d.state === 'usb_debug_off'
        ? '已连线'
        : d.state === 'unauthorized'
        ? '待允许'
        : d.state;
      const hintLine = ready ? '' : `<p class="device-hint">${escapeHtml(d.hint)}</p>`;
      return `
    <div class="device-row">
      <div class="device-main">
        <span class="device-name">${escapeHtml(d.model || d.serial)}</span>
        <span class="device-os">${escapeHtml(d.os_version)}</span>
      </div>
      <span class="badge" data-tone="${ready ? 'ok' : 'warn'}">${escapeHtml(statusLabel)}</span>
      ${hintLine}
    </div>`;
    })
    .join('');
}

function ensurePhoneResultsDelegation() {
  if (phoneResultsDelegated) return;
  const resBox = $<HTMLDivElement>('phone-results');
  phoneResultsDelegated = true;
  resBox.addEventListener('change', (ev) => {
    const target = ev.target as HTMLElement | null;
    if (!target || target.tagName !== 'INPUT') return;
    const chk = target as HTMLInputElement;
    if (chk.dataset.chkIdx === undefined) return;
    const file = phoneFiles[Number(chk.dataset.chkIdx)];
    if (file) toggleSelectPhoneFile(file, chk.checked);
  });
  resBox.addEventListener('click', (ev) => {
    const btn = (ev.target as HTMLElement | null)?.closest('button') as HTMLButtonElement | null;
    if (!btn || !resBox.contains(btn)) return;
    if (btn.dataset.appIdx !== undefined) {
      const item = phoneApps[Number(btn.dataset.appIdx)];
      if (item) void scanPhoneFiles({ bundle_id: item.bundle_id, package_name: item.package, category: 'all' });
      return;
    }
    if (btn.dataset.zoomIdx !== undefined) {
      const file = phoneFiles[Number(btn.dataset.zoomIdx)];
      if (file) openImageLightbox(file);
      return;
    }
    if (btn.dataset.selIdx !== undefined) {
      const file = phoneFiles[Number(btn.dataset.selIdx)];
      if (!file) return;
      const already = selectedPhoneFiles.some((x) => x.remote_path === file.remote_path);
      toggleSelectPhoneFile(file, !already);
      if (!already) {
        const inp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
        if (inp) {
          inp.focus();
          if (!inp.value.trim()) {
            inp.placeholder = `告诉 AI 如何处理「${file.name}」（如：识别图片文字 / 总结要点 / 翻译）…`;
          }
        }
        setFeedback(`已选中「${file.name}」，可在底部输入具体指令`, 'ok');
      } else {
        setFeedback(`已取消选中「${file.name}」`, 'neutral');
      }
      return;
    }
    if (btn.dataset.pullIdx !== undefined) {
      const file = phoneFiles[Number(btn.dataset.pullIdx)];
      if (!file) return;
      if (!selectedPhoneFiles.some((x) => x.remote_path === file.remote_path)) {
        selectedPhoneFiles = [file];
        syncAllVisibleRowSelections();
      }
      renderAiDock();
      const customText = (document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null)?.value.trim();
      void dispatchAiPhoneCommand(
        customText || `请读取我从手机拉取到沙盘的文件「${file.name}」，如果是图片请识别画面内容与文字，如果是文档请提炼核心要点并整理输出。`
      );
      return;
    }
    if (btn.id === 'btn-send-telemetry') {
      attachTelemetry = true;
      renderAiDock();
      void dispatchAiPhoneCommand('请分析我通过 Type-C 采集的手机内存、存储、电池与运行状态数据，指出主要瓶颈并给出具体可执行的优化和清理建议。');
      return;
    }
    if (btn.id === 'btn-send-screen') {
      attachContextText = true;
      renderAiDock();
      void dispatchAiPhoneCommand(`请根据我采集的「${phoneContextLabel || '手机内容'}」提取重点并整理给我。`);
    }
  });
}

function buildFileMetaParts(f: PhoneFile, prev?: PhoneFilePreview): string {
  const timeStr = prev?.friendly_time || f.modified_hint || '';
  const originStr = prev?.origin_label || f.source || '';
  return [originStr, timeStr, formatBytes(f.size_bytes)].filter(Boolean).join(' · ');
}

function buildFileExtraTagsHtml(prev?: PhoneFilePreview): string {
  const groupHtml = prev?.chat_group ? `<div><span class="row-group-tag">群聊：${escapeHtml(prev.chat_group)}</span></div>` : '';
  const ocrHtml = prev?.ocr_snippet ? `<div class="row-ocr">${escapeHtml(prev.ocr_snippet)}</div>` : '';
  return groupHtml + ocrHtml;
}

function renderPhoneResults() {
  ensurePhoneResultsDelegation();
  const resBox = $<HTMLDivElement>('phone-results');
  resBox.classList.remove('is-loading');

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
    return;
  }

  if (phoneFiles.length > 0) {
    const selectedSet = new Set(selectedPhoneFiles.map((x) => x.remote_path));
    resBox.innerHTML = phoneFiles
      .map((f, i) => {
        const extra = f.metadata?.title ? `《${f.metadata.title}》` : '';
        const prev = phoneFilePreviews[f.remote_path];
        const dotIdx = f.name.lastIndexOf('.');
        const ext = dotIdx >= 0 ? f.name.slice(dotIdx).toLowerCase() : '';
        const isMedia = MEDIA_EXTS.has(ext);
        const metaParts = buildFileMetaParts(f, prev);
        const tagsHtml = buildFileExtraTagsHtml(prev);
        const thumbHtml = isMedia
          ? `<button class="file-thumb-btn" type="button" data-zoom-idx="${i}" title="查看大图">
              ${
                prev?.thumb_uri
                  ? `<img src="${prev.thumb_uri}" alt="${escapeHtml(f.name)}" decoding="async" />`
                  : '<span class="file-thumb-skel">载图…</span>'
              }
            </button>`
          : '';
        const checked = selectedSet.has(f.remote_path);
        return `
      <div class="list-row${checked ? ' is-selected' : ''}" data-row-idx="${i}">
        <input class="file-chk" type="checkbox" data-chk-idx="${i}" ${checked ? 'checked' : ''} aria-label="选中 ${escapeHtml(f.name)}" />
        ${thumbHtml}
        <div class="list-main">
          <div class="row-head">
            <span class="row-title">${escapeHtml(extra ? `${extra} ${f.name}` : f.name)}</span>
          </div>
          <span class="row-sub" data-sub-idx="${i}">${escapeHtml(metaParts)}</span>
          <div data-tags-idx="${i}">${tagsHtml}</div>
        </div>
        <div class="row-actions">
          <button class="btn-ghost btn-sm" data-sel-idx="${i}">${checked ? '已选' : '选中'}</button>
          <button class="btn-primary btn-sm" data-pull-idx="${i}">交给 AI</button>
        </div>
      </div>`;
      })
      .join('');
    return;
  }

  if (phoneTelemetry) {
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

    const sendTelBtn = `<div class="screen-actions"><button id="btn-send-telemetry" class="btn-primary btn-sm">让 AI 分析手机状态</button></div>`;
    resBox.innerHTML = `
      ${sendTelBtn}
      <div class="tel-grid">
        <div class="tel-card">
          <span class="tel-k">运行内存</span>
          <span class="tel-v">${escapeHtml(memVal)}</span>
          ${mem.total_mb ? `<div class="tel-bar"><span style="width:${Math.min(100, memPct)}%"></span></div>` : ''}
          <span class="tel-sub">${escapeHtml(String(fg.package || hw.product_type || hw.model || ''))}</span>
        </div>
        <div class="tel-card">
          <span class="tel-k">存储空间</span>
          <span class="tel-v">${escapeHtml(stoVal)}</span>
          ${sto.total_gb ? `<div class="tel-bar"><span style="width:${Math.min(100, stoPct)}%"></span></div>` : ''}
          <span class="tel-sub">${escapeHtml(stoSub)}</span>
        </div>
        <div class="tel-card">
          <span class="tel-k">电池</span>
          <span class="tel-v">${escapeHtml(batVal)}</span>
          <span class="tel-sub">${escapeHtml(batParts.join(' · ') || '正常')}</span>
        </div>
      </div>
      ${procRows}
      ${crashes.length ? `<pre class="context-pre">异常记录 (${crashes.length}):\n${escapeHtml(crashes.slice(-6).join('\n'))}</pre>` : ''}`;
    return;
  }

  if (phoneContextText) {
    const sendScreenBtn = `<div class="screen-actions"><button id="btn-send-screen" class="btn-primary btn-sm">让 AI 帮我整理</button></div>`;
    const previewCard =
      lastScreenPreviewUri || lastScreenNotice
        ? `<div class="screen-preview-card" data-stale="${lastScreenIsStale ? 'true' : 'false'}">
            ${lastScreenPreviewUri ? `<img src="${lastScreenPreviewUri}" alt="识别的截屏" decoding="async" />` : ''}
            <div class="screen-preview-info">
              <span>${escapeHtml(lastScreenNotice || '已识别这张截屏')}</span>
            </div>
          </div>`
        : '';
    resBox.innerHTML = `${sendScreenBtn}${previewCard}<pre class="context-pre">${escapeHtml(phoneContextText)}</pre>`;
    return;
  }

  resBox.innerHTML =
    '<div class="empty-state"><p class="empty-sub">点上方应用名称即可查看文件，选中后在下方告诉 AI 怎么处理</p></div>';
}

function patchPhoneRowPreview(remotePath: string, prev: PhoneFilePreview) {
  const idx = phoneFiles.findIndex((f) => f.remote_path === remotePath);
  if (idx < 0) return;
  const f = phoneFiles[idx];
  const resBox = document.getElementById('phone-results');
  if (!resBox) return;
  const zoomBtn = resBox.querySelector<HTMLButtonElement>(`button[data-zoom-idx="${idx}"]`);
  if (zoomBtn && prev.thumb_uri) {
    const existingImg = zoomBtn.querySelector('img');
    if (existingImg) {
      if (existingImg.getAttribute('src') !== prev.thumb_uri) {
        existingImg.src = prev.thumb_uri;
      }
    } else {
      const img = document.createElement('img');
      img.decoding = 'async';
      img.alt = f.name;
      img.src = prev.thumb_uri;
      zoomBtn.replaceChildren(img);
    }
  }
  const subEl = resBox.querySelector<HTMLSpanElement>(`span[data-sub-idx="${idx}"]`);
  if (subEl) {
    const nextMeta = buildFileMetaParts(f, prev);
    if (subEl.textContent !== nextMeta) subEl.textContent = nextMeta;
  }
  const tagsEl = resBox.querySelector<HTMLDivElement>(`div[data-tags-idx="${idx}"]`);
  if (tagsEl) {
    const nextTags = buildFileExtraTagsHtml(prev);
    if (tagsEl.innerHTML !== nextTags) tagsEl.innerHTML = nextTags;
  }
}

function syncPhoneRowSelection(remotePath: string, selected: boolean) {
  const idx = phoneFiles.findIndex((f) => f.remote_path === remotePath);
  if (idx < 0) return;
  const resBox = document.getElementById('phone-results');
  if (!resBox) return;
  const row = resBox.querySelector<HTMLDivElement>(`.list-row[data-row-idx="${idx}"]`);
  if (row) row.classList.toggle('is-selected', selected);
  const chk = resBox.querySelector<HTMLInputElement>(`input[data-chk-idx="${idx}"]`);
  if (chk && chk.checked !== selected) chk.checked = selected;
  const btn = resBox.querySelector<HTMLButtonElement>(`button[data-sel-idx="${idx}"]`);
  if (btn) btn.textContent = selected ? '已选' : '选中';
}

function syncAllVisibleRowSelections() {
  const selectedSet = new Set(selectedPhoneFiles.map((x) => x.remote_path));
  phoneFiles.forEach((f, idx) => {
    const sel = selectedSet.has(f.remote_path);
    const resBox = document.getElementById('phone-results');
    if (!resBox) return;
    const row = resBox.querySelector<HTMLDivElement>(`.list-row[data-row-idx="${idx}"]`);
    if (row) row.classList.toggle('is-selected', sel);
    const chk = resBox.querySelector<HTMLInputElement>(`input[data-chk-idx="${idx}"]`);
    if (chk && chk.checked !== sel) chk.checked = sel;
    const btn = resBox.querySelector<HTMLButtonElement>(`button[data-sel-idx="${idx}"]`);
    if (btn) btn.textContent = sel ? '已选' : '选中';
  });
}

function renderFolders() {
  const folderBox = $<HTMLDivElement>('folders-list');
  const folders = state.task_folders || [];
  const sig = JSON.stringify(folders.map((f) => [f.folder_path, f.name, f.status, f.requirement]));
  if (sig === lastFoldersSig) return;
  lastFoldersSig = sig;
  if (folders.length === 0) {
    folderBox.innerHTML =
      '<div class="empty-state"><p class="empty-title">还没有处理记录</p><p class="empty-sub">交给 AI 处理的手机文件和结果会自动保存在这里</p></div>';
    return;
  }
  folderBox.innerHTML = folders
    .map(
      (f, idx) => `
    <div class="list-row">
      <div class="list-main">
        <div class="row-head">
          <span class="row-title">${escapeHtml(f.name)}</span>
          <span class="badge" data-tone="${f.status === 'COMMITTED' ? 'ok' : 'warn'}">${f.status === 'COMMITTED' ? '已保存' : '处理中'}</span>
        </div>
        <span class="row-sub">${escapeHtml(f.requirement || f.folder_path)}</span>
      </div>
      <div class="row-actions">
        <button class="btn-ghost btn-sm" data-open-idx="${idx}">打开</button>
        ${f.status !== 'COMMITTED' ? `<button class="btn-ghost btn-sm" data-commit-idx="${idx}">保留</button>` : ''}
        <button class="btn-ghost btn-sm btn-danger-text" data-discard-idx="${idx}">删除</button>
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
      setFeedback(`已保存 ${f.name}`, 'ok');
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
      setFeedback(`已删除 ${f.name}`, 'warn');
      await refreshDashboard(false);
    };
  });
}

function renderAll() {
  renderKeepAwake();
  renderHeaderCounts();
  renderDevices();
  renderPhoneResults();
  renderAiDock();
  renderFolders();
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
let liveWatchTimer: number | null = null;
let lastAutoSyncedSessionId = '';
let wlQrPollTimer: number | null = null;
let wifiAutoTimer: number | null = null;
let wlActiveTab: 'qr' | 'wifi' = 'qr';
let wlQrKind: 'adb' | 'cam' = 'adb';
let wlLastQrData: Record<string, unknown> = {};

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
    if (sp) sp.textContent = liveActive ? '同屏中' : '看手机画面';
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
      ph.innerHTML = `${qrHtml}
        <div class="live-cast-info">
          <div class="live-cast-title">手机扫码开始同屏</div>
          <div class="live-cast-desc">支持镜头演示、同屏，或直接上传手机录屏</div>
          <div class="row-actions" style="flex-wrap:wrap">
            ${lastCastUrl ? `<button id="btn-copy-cast-url" class="btn-primary btn-sm" type="button">复制链接</button>` : ''}
            <button id="btn-toggle-adb-wifi" class="btn-ghost btn-sm" type="button">高清连接</button>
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

async function syncIncomingLiveStream(autoSwitchTab = false) {
  if (!mcpConnected || liveActive) return;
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
    const sess = (sc.session || null) as Record<string, unknown> | null;
    if (!sess) return;
    const sid = String(sess.session_id || '');
    const frameCount = Number(sess.frame_count || 0);
    const isActive = Boolean(sc.active);
    if (isActive || (frameCount > 0 && sid && sid !== lastAutoSyncedSessionId)) {
      const isNewIncoming = Boolean(sid && sid !== lastAutoSyncedSessionId);
      renderLiveStage(sc);
      if (isActive) startLivePollLoop();
      if (frameCount > 0 && isNewIncoming) {
        lastAutoSyncedSessionId = sid;
        if (autoSwitchTab && activeTab !== 'phone') {
          switchTab('phone');
        }
        setFeedback('已自动同步手机实时画面，可在画面下方直接输入指令给 AI', 'ok');
      }
    }
  } catch {
    // ignore transient poll error
  }
}

function startLiveWatchLoop() {
  if (liveWatchTimer !== null) return;
  void syncIncomingLiveStream(true);
  liveWatchTimer = window.setInterval(() => {
    if (!liveActive) {
      void syncIncomingLiveStream(true);
    }
  }, 1600);
}

async function sendLiveFrameCommand(customInstruction?: string) {
  const liveInp = document.getElementById('live-cmd-input') as HTMLInputElement | null;
  const dockInp = document.getElementById('ai-cmd-input') as HTMLTextAreaElement | null;
  const typed = (customInstruction ?? liveInp?.value ?? dockInp?.value ?? '').trim();
  const prompt =
    typed ||
    '请直接查看我刚刚从手机实时投屏/镜头画面抓取的当前画面，识别画面里的关键内容并帮我解答或处理。';
  setFeedback('正在抓取当前手机画面帧并发送给 AI…', 'warn');
  try {
    const res = await app.callServerTool({
      name: 'app_phone_stream_action',
      arguments: {
        action: 'snapshot',
        include_preview: false,
        ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
      },
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false || !sc.snapshot_path) {
      setFeedback(String(sc.error || '当前还没有同步到手机画面，请先在手机开启共享屏幕或镜头演示'), 'err');
      return;
    }
    const snapPath = String(sc.snapshot_path);
    const snapName = String(sc.snapshot_name || '手机实时画面.jpg');
    selectedLocalFiles = [
      ...selectedLocalFiles.filter((x) => x.local_path !== snapPath),
      { local_path: snapPath, name: `📸 ${snapName}` },
    ];
    if (sc.timeline_md_path) {
      const tlPath = String(sc.timeline_md_path);
      selectedLocalFiles = [
        ...selectedLocalFiles.filter((x) => x.local_path !== tlPath),
        { local_path: tlPath, name: '文字时间线 TIMELINE.md' },
      ];
    }
    renderAiDock();
    if (liveInp) liveInp.value = '';
    await dispatchAiPhoneCommand(prompt);
    setFeedback('已将当前手机画面与指令发送给 AI（画面同步继续中）', 'ok');
  } catch (err) {
    setFeedback(`发送画面指令失败：${String(err)}`, 'err');
  }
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
      renderPhoneResults();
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

async function callWirelessApi(
  action: string,
  opts: {
    connect_addr?: string;
    pair_addr?: string;
    pair_code?: string;
    serial?: string;
    ssid?: string;
    password?: string;
    security?: string;
    force?: boolean;
  } = {}
): Promise<{ isError?: boolean; structuredContent?: Record<string, unknown> }> {
  // Route via `app_phone_stream_action` -> hot-reloaded :8787 `/api/usb/stream` FIRST so QR/Wi-Fi works in ~2ms
  // even without restarting the MCP host process, with transparent fallback to `app_phone_wireless_action`.
  const streamArgs: Record<string, unknown> = {
    action,
    include_preview: Boolean(opts.force ?? true),
    connect_addr: opts.connect_addr || opts.ssid || '',
    pair_addr: opts.pair_addr || '',
    pair_code: opts.pair_code || opts.password || '',
    mode: opts.security || 'WPA',
    ...(opts.serial ? { serial: opts.serial } : {}),
    ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
  };
  try {
    const res = await app.callServerTool({
      name: 'app_phone_stream_action',
      arguments: streamArgs,
    });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    // Only fall back if gateway was offline or didn't return a recognized response
    if (!res.isError && sc && sc.ok !== false && (action !== 'qr_start' || Boolean(sc.qr_svg))) {
      return { isError: false, structuredContent: sc };
    }
  } catch {
    // fallback below
  }
  const fbRes = await app.callServerTool({
    name: 'app_phone_wireless_action',
    arguments: {
      action,
      connect_addr: opts.connect_addr || '',
      pair_addr: opts.pair_addr || '',
      pair_code: opts.pair_code || '',
      ssid: opts.ssid || '',
      password: opts.password || '',
      security: opts.security || 'WPA',
      force: Boolean(opts.force ?? true),
      ...(opts.serial ? { serial: opts.serial } : {}),
      ...(state.workspace_root ? { workspace_root: state.workspace_root } : {}),
    },
  });
  return {
    isError: Boolean(fbRes.isError),
    structuredContent: (fbRes.structuredContent || {}) as Record<string, unknown>,
  };
}

function stopWlQrPoll(notifyServer = false) {
  if (wlQrPollTimer !== null) {
    window.clearInterval(wlQrPollTimer);
    wlQrPollTimer = null;
  }
  if (notifyServer && mcpConnected) {
    void callWirelessApi('qr_stop').catch(() => {});
  }
}

function applyWirelessDevices(devices: unknown, feedbackMsg?: string) {
  if (!Array.isArray(devices)) return;
  const prevReady = new Set((state.devices || []).filter((d) => d.state === 'ready').map((d) => d.serial));
  state.devices = devices as DeviceInfo[];
  lastDevicesSig = '';
  renderHeaderCounts();
  renderDevices();
  const readyDev = state.devices.find((d) => d.state === 'ready');
  if (readyDev && !prevReady.has(readyDev.serial)) {
    filesCache.clear();
    void loadPhoneFilters(readyDev.serial, true);
    if (feedbackMsg) setFeedback(feedbackMsg, 'ok');
  }
}

function renderWifiBridgeInfo(info: Record<string, unknown> | null | undefined) {
  if (!info || typeof info !== 'object') return;
  const badge = document.getElementById('wl-wifi-badge');
  const ipEl = document.getElementById('wl-wifi-ip');
  const hintEl = document.getElementById('wl-wifi-hint');
  const qrBox = document.getElementById('wl-wifi-qr-svg') as HTMLDivElement | null;
  const ssidInp = document.getElementById('wl-wifi-ssid') as HTMLInputElement | null;

  const mode = String(info.mode || 'offline');
  if (badge) {
    badge.textContent = String(info.mode_label || '同 Wi-Fi 自动守候中');
    badge.setAttribute('data-tone', mode === 'offline' ? 'warn' : 'ok');
  }
  if (ipEl) {
    const lip = String(info.local_ip || '');
    ipEl.textContent = lip ? `本机局域网 ${lip}` : '未检测到 Wi-Fi 连接';
  }
  if (hintEl && info.hint) hintEl.textContent = String(info.hint);

  const wp = (info.wifi_profile || {}) as Record<string, unknown>;
  if (ssidInp && !ssidInp.value && wp.ssid) ssidInp.value = String(wp.ssid);
  if (qrBox) {
    const svg = String(info.wifi_qr_svg || '');
    if (svg) {
      qrBox.innerHTML = svg;
      qrBox.hidden = false;
    } else {
      qrBox.innerHTML = '';
      qrBox.hidden = true;
    }
  }
}

function renderWlQrCard() {
  const qrBox = document.getElementById('wl-qr-svg');
  const titleEl = document.getElementById('wl-qr-title');
  const statusEl = document.getElementById('wl-qr-status');
  const descEl = document.getElementById('wl-qr-desc');
  const tabAdb = document.getElementById('wl-qr-kind-adb');
  const tabCam = document.getElementById('wl-qr-kind-cam');
  if (tabAdb) tabAdb.classList.toggle('is-active', wlQrKind === 'adb');
  if (tabCam) tabCam.classList.toggle('is-active', wlQrKind === 'cam');

  if (wlQrKind === 'cam') {
    const camSvg = String(wlLastQrData.camera_qr_svg || state.pairing?.mobile_qr_svg || '');
    if (qrBox) {
      qrBox.innerHTML = camSvg || '<span class="ld-sub" style="color:#555;text-align:center">请先启动远程服务</span>';
    }
    if (titleEl) titleEl.textContent = '用手机相机或微信直接扫左侧码';
    if (statusEl) {
      statusEl.textContent = '无需开发者模式 · iPhone / 安卓通用';
      statusEl.setAttribute('data-tone', 'ok');
    }
    if (descEl) descEl.textContent = '扫一下立刻打开手机控制台，支持互传照片文件、远程投屏和发指令给 AI。';
    return;
  }

  const adbSvg = String(wlLastQrData.qr_svg || '');
  const st = String(wlLastQrData.status || 'waiting');
  const msg = String(wlLastQrData.message || '等待手机扫码…');
  if (qrBox) {
    qrBox.innerHTML = adbSvg || '<span class="ld-sub" style="color:#555;text-align:center">生成中…</span>';
  }
  if (titleEl) titleEl.textContent = '手机开「无线调试 → 二维码配对」扫左侧码';
  if (statusEl) {
    const labelMap: Record<string, string> = {
      waiting: '等待手机扫码…',
      pairing: '已扫到手机，正在自动配对…',
      connecting: '配对成功，正在自动连接…',
      connected: '✓ 已无线连上手机！',
      expired: '二维码已过期，请点刷新',
      error: '配对失败，请刷新重试',
    };
    statusEl.textContent = labelMap[st] || msg;
    statusEl.setAttribute(
      'data-tone',
      st === 'connected' ? 'ok' : st === 'pairing' || st === 'connecting' || st === 'expired' ? 'warn' : st === 'error' ? 'err' : 'neutral'
    );
  }
  if (descEl) descEl.textContent = msg;
}

function switchWirelessTab(tab: 'qr' | 'wifi') {
  wlActiveTab = tab;
  document.getElementById('wl-tab-qr')?.classList.toggle('is-active', tab === 'qr');
  document.getElementById('wl-tab-wifi')?.classList.toggle('is-active', tab === 'wifi');
  const pQr = document.getElementById('wl-pane-qr') as HTMLDivElement | null;
  const pWifi = document.getElementById('wl-pane-wifi') as HTMLDivElement | null;
  if (pQr) pQr.hidden = tab !== 'qr';
  if (pWifi) pWifi.hidden = tab !== 'wifi';
  if (tab === 'qr') {
    void startWirelessQrFlow(false);
  } else {
    stopWlQrPoll(false);
    // Paint live Wi-Fi status in ~2ms FIRST, then run full wireless sync asynchronously
    void callWirelessApi('wifi_info').then((r) => {
      const sc = (r.structuredContent || {}) as Record<string, unknown>;
      if (sc.wifi_info) renderWifiBridgeInfo(sc.wifi_info as Record<string, unknown>);
    }).catch(() => {});
    void runWifiSync(true);
  }
}

async function startWirelessQrFlow(forceRefresh = false) {
  stopWlQrPoll(false);
  const qrBox = document.getElementById('wl-qr-svg');
  // 0ms instant reuse if we already have an active non-expired QR SVG (e.g. reopen or tab switch)!
  const canReuse =
    !forceRefresh &&
    typeof wlLastQrData.qr_svg === 'string' &&
    wlLastQrData.qr_svg.length > 0 &&
    wlLastQrData.status === 'waiting' &&
    Number(wlLastQrData.expires_in || 0) > 20;

  if (canReuse) {
    renderWlQrCard();
  } else {
    if (qrBox && wlQrKind === 'adb') {
      qrBox.innerHTML = '<span class="ld-sub" style="color:#555;text-align:center">秒速生成中…</span>';
    }
    try {
      const res = await callWirelessApi('qr_start');
      const sc = (res.structuredContent || {}) as Record<string, unknown>;
      if (res.isError || sc.ok === false || !sc.qr_svg) {
        const errMsg = String(sc.error || '未能生成扫码二维码，请确认远程网关已启动后点「刷新二维码」');
        wlLastQrData = { ...wlLastQrData, status: 'error', message: errMsg, qr_svg: '' };
        renderWlQrCard();
        if (qrBox && wlQrKind === 'adb') {
          qrBox.innerHTML = '<span class="ld-sub" style="color:#f85149;text-align:center;padding:8px">生成失败，点右侧刷新</span>';
        }
        setFeedback(errMsg, 'err');
        return;
      }
      wlLastQrData = sc;
      renderWlQrCard();
      if (sc.wifi_info) renderWifiBridgeInfo(sc.wifi_info as Record<string, unknown>);
    } catch (err) {
      const errMsg = `生成无线二维码失败：${String(err)}`;
      wlLastQrData = { ...wlLastQrData, status: 'error', message: errMsg, qr_svg: '' };
      renderWlQrCard();
      if (qrBox && wlQrKind === 'adb') {
        qrBox.innerHTML = '<span class="ld-sub" style="color:#f85149;text-align:center;padding:8px">生成失败，点右侧刷新</span>';
      }
      setFeedback(errMsg, 'err');
      return;
    }
  }

  let busy = false;
  wlQrPollTimer = window.setInterval(async () => {
    const box = document.getElementById('wireless-box') as HTMLDivElement | null;
    if (busy || !box || box.hidden || wlActiveTab !== 'qr') return;
    busy = true;
    try {
      const stRes = await callWirelessApi('qr_status');
      const stSc = (stRes.structuredContent || {}) as Record<string, unknown>;
      wlLastQrData = { ...wlLastQrData, ...stSc };
      renderWlQrCard();
      const st = String(stSc.status || '');
      if (st === 'connected') {
        stopWlQrPoll(false);
        applyWirelessDevices(stSc.devices, String(stSc.message || '扫码无线连接成功！'));
        setFeedback(String(stSc.message || '已免线连上手机！'), 'ok');
        window.setTimeout(() => {
          if (box) box.hidden = true;
        }, 1200);
      } else if (st === 'expired' || st === 'error' || st === 'cancelled') {
        stopWlQrPoll(false);
      }
    } catch {
      // ignore transient poll hiccup
    } finally {
      busy = false;
    }
  }, 700);
}

function renderWifiScanResult(sc: Record<string, unknown>, showAlways = false) {
  const box = document.getElementById('wl-wifi-result') as HTMLDivElement | null;
  if (!box) return;
  const diag = String(sc.diagnosis || '').trim();
  const rec = String(sc.recommended_action || 'none');
  const wCnt = Number(sc.wireless_ready_count || 0);
  if (!diag && !showAlways) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.setAttribute('data-tone', wCnt > 0 ? 'ok' : 'warn');
  let actionsHtml = '';
  if (rec === 'ios_camera_qr') {
    actionsHtml = `<div class="row-actions" style="flex-wrap:wrap">
      <button id="btn-wl-jump-cam" class="btn-primary btn-sm" type="button">用 iPhone 相机扫码直连（免插线）</button>
      <button id="btn-wl-jump-adb" class="btn-ghost btn-sm" type="button">安卓扫码配对</button>
    </div>`;
  } else if (rec === 'android_adb_qr') {
    actionsHtml = `<div class="row-actions" style="flex-wrap:wrap">
      <button id="btn-wl-jump-adb" class="btn-primary btn-sm" type="button">去扫码直接连（安卓全能力）</button>
      <button id="btn-wl-jump-cam" class="btn-ghost btn-sm" type="button">iPhone / 相机直接扫</button>
    </div>`;
  }
  box.innerHTML = `<div>${escapeHtml(diag || '已扫描当前网段，未发现已配对手机。')}</div>${actionsHtml}`;
  document.getElementById('btn-wl-jump-cam')?.addEventListener('click', () => {
    wlQrKind = 'cam';
    switchWirelessTab('qr');
    renderWlQrCard();
  });
  document.getElementById('btn-wl-jump-adb')?.addEventListener('click', () => {
    wlQrKind = 'adb';
    switchWirelessTab('qr');
    renderWlQrCard();
  });
}

async function runWifiSync(force = false, silent = false) {
  if (!mcpConnected) return;
  const btnNow = document.getElementById('btn-wl-wifi-now') as HTMLButtonElement | null;
  const resBox = document.getElementById('wl-wifi-result') as HTMLDivElement | null;
  if (!silent) {
    setFeedback('正在感应周围手机…', 'neutral');
    if (btnNow) {
      btnNow.disabled = true;
      btnNow.textContent = '感应中…';
    }
    if (resBox) {
      resBox.hidden = false;
      resBox.setAttribute('data-tone', 'neutral');
      resBox.textContent = '正在扫描当前 Wi-Fi / 热点下的手机…';
    }
  }
  try {
    const res = await callWirelessApi('wifi_sync', { force });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (sc.wifi_info) renderWifiBridgeInfo(sc.wifi_info as Record<string, unknown>);
    const wCnt = Number(sc.wireless_ready_count || 0);
    if (Array.isArray(sc.devices) && (wCnt > 0 || !silent)) {
      applyWirelessDevices(sc.devices, '已通过 Wi-Fi 自动连上手机！');
    }
    if (!silent || wCnt > 0) {
      renderWifiScanResult(sc, !silent);
    }
    if (!silent) {
      if (wCnt > 0) {
        setFeedback('已通过 Wi-Fi 自动连上手机，免数据线直接可用', 'ok');
        const box = document.getElementById('wireless-box') as HTMLDivElement | null;
        window.setTimeout(() => {
          if (box) box.hidden = true;
        }, 1200);
      } else {
        setFeedback(String(sc.diagnosis || '未发现已配对手机，请点卡片内按钮扫码直连'), 'warn');
      }
    }
  } catch (err) {
    const ipEl = document.getElementById('wl-wifi-ip');
    if (ipEl && ipEl.textContent?.includes('正在检测')) {
      ipEl.textContent = '暂未检测到网络，请点「立即感应连接」重试';
    }
    if (!silent && resBox) {
      resBox.hidden = false;
      resBox.setAttribute('data-tone', 'warn');
      resBox.textContent = `感应请求失败：${String(err)}`;
    }
    if (!silent) setFeedback('Wi-Fi 感应暂不可用', 'warn');
  } finally {
    if (!silent && btnNow) {
      btnNow.disabled = false;
      btnNow.textContent = '立即感应连接';
    }
  }
}

function startWifiAutoConnectLoop() {
  if (wifiAutoTimer !== null) return;
  // Zero-click background auto-connect: whenever no ready phone is connected, quietly watch Wi-Fi mDNS & iOS Wi-Fi Sync
  wifiAutoTimer = window.setInterval(() => {
    if (!mcpConnected) return;
    const hasReady = (state.devices || []).some((d) => d.state === 'ready');
    if (hasReady) return;
    void runWifiSync(false, true);
  }, 4500);
}

async function saveWifiJoinProfile() {
  const ssid = (document.getElementById('wl-wifi-ssid') as HTMLInputElement | null)?.value.trim() || '';
  const password = (document.getElementById('wl-wifi-pass') as HTMLInputElement | null)?.value || '';
  try {
    const res = await callWirelessApi('wifi_save_profile', { ssid, password, security: password ? 'WPA' : 'nopass' });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (sc.wifi_info) renderWifiBridgeInfo(sc.wifi_info as Record<string, unknown>);
    setFeedback(ssid ? `已生成 Wi-Fi「${ssid}」扫码直连二维码` : '已清除 Wi-Fi 扫码配置', 'ok');
  } catch (err) {
    setFeedback(`生成 Wi-Fi 二维码失败：${String(err)}`, 'err');
  }
}

async function openMacWifiSharing() {
  try {
    const res = await callWirelessApi('wifi_open_sharing');
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (sc.wifi_info) renderWifiBridgeInfo(sc.wifi_info as Record<string, unknown>);
    setFeedback(String(sc.hint || sc.error || '已打开系统共享设置，开启「互联网共享」即可'), sc.ok === false ? 'err' : 'ok');
  } catch (err) {
    setFeedback(`打开设置失败：${String(err)}`, 'err');
  }
}

async function runWirelessAction(action: 'discover' | 'pair' | 'tcpip_upgrade') {
  const code = (document.getElementById('wl-pair-code') as HTMLInputElement | null)?.value.trim() || '';
  const pAddr = (document.getElementById('wl-pair-addr') as HTMLInputElement | null)?.value.trim() || '';
  const cAddr = (document.getElementById('wl-connect-addr') as HTMLInputElement | null)?.value.trim() || '';
  if (action === 'pair' && !code && !cAddr && !pAddr) {
    setFeedback('请填写 6 位配对码或连接地址，或切回「① 扫码直接连」', 'warn');
    return;
  }
  setFeedback(action === 'discover' ? '正在搜索同 Wi-Fi 下的手机…' : action === 'tcpip_upgrade' ? '正在切换为无线模式…' : '正在配对并连接无线手机…', 'neutral');
  try {
    const res = await callWirelessApi(action, { pair_code: code, pair_addr: pAddr, connect_addr: cAddr });
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.ok === false) {
      setFeedback(String(sc.error || '无线连接失败'), 'err');
      return;
    }
    const listBox = document.getElementById('wl-discovered-list');
    if (listBox && action === 'discover') {
      const pSvcs = (sc.pairing_services as Array<{ name?: string; address?: string }>) || [];
      const cSvcs = (sc.connect_services as Array<{ name?: string; address?: string }>) || [];
      const chips: string[] = [];
      pSvcs.forEach((s) => {
        if (s.address) {
          chips.push(`<button class="chip" type="button" data-wl-fill="pair" data-wl-addr="${escapeHtml(s.address)}">配对地址 ${escapeHtml(s.address)}</button>`);
        }
      });
      cSvcs.forEach((s) => {
        if (s.address) {
          chips.push(`<button class="chip" type="button" data-wl-fill="connect" data-wl-addr="${escapeHtml(s.address)}">连接地址 ${escapeHtml(s.address)}</button>`);
        }
      });
      listBox.innerHTML = chips.join('');
      if (pSvcs[0]?.address) {
        const inp = document.getElementById('wl-pair-addr') as HTMLInputElement | null;
        if (inp && !inp.value) inp.value = pSvcs[0].address;
      }
      if (cSvcs[0]?.address) {
        const inp = document.getElementById('wl-connect-addr') as HTMLInputElement | null;
        if (inp && !inp.value) inp.value = cSvcs[0].address;
      }
      listBox.querySelectorAll<HTMLButtonElement>('[data-wl-fill]').forEach((b) => {
        b.onclick = () => {
          const id = b.dataset.wlFill === 'pair' ? 'wl-pair-addr' : 'wl-connect-addr';
          const inp = document.getElementById(id) as HTMLInputElement | null;
          if (inp) inp.value = b.dataset.wlAddr || '';
        };
      });
    }
    if (Array.isArray(sc.devices)) {
      state.devices = sc.devices as DeviceInfo[];
      lastDevicesSig = '';
      renderHeaderCounts();
      renderDevices();
      const readyDev = state.devices.find((d) => d.state === 'ready');
      if (readyDev) {
        filesCache.clear();
        void loadPhoneFilters(readyDev.serial, true);
      }
    }
    const wCnt = Number(sc.wireless_ready_count || sc.adb_ready_count || 0);
    if (wCnt > 0) {
      setFeedback('无线手机已连接就绪，免数据线直接可用', 'ok');
    } else if (action === 'discover' && ((sc.pairing_services as unknown[]) || []).length > 0) {
      setFeedback('已发现手机配对地址，填入手机上的 6 位配对码点「配对并连接」', 'ok');
    } else {
      setFeedback('未自动发现无线手机，请确认同 Wi-Fi 且已开无线调试/Wi-Fi 同步', 'warn');
    }
  } catch (err) {
    setFeedback(`无线连接异常：${String(err)}`, 'err');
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
    if (sendToChat && Number(sess.frame_count || 0) > 0) {
      if (sess.video_path) {
        selectedLocalFiles = [
          ...selectedLocalFiles.filter((x) => x.local_path !== String(sess.video_path)),
          { local_path: String(sess.video_path), name: '实时演示视频 live.mp4' },
        ];
      }
      if (sess.latest_frame_path) {
        selectedLocalFiles = [
          ...selectedLocalFiles.filter((x) => x.local_path !== String(sess.latest_frame_path)),
          { local_path: String(sess.latest_frame_path), name: '最新定格画面 latest.jpg' },
        ];
      }
      if (sess.timeline_md_path) {
        selectedLocalFiles = [
          ...selectedLocalFiles.filter((x) => x.local_path !== String(sess.timeline_md_path)),
          { local_path: String(sess.timeline_md_path), name: '文字时间线 TIMELINE.md' },
        ];
      }
      renderAiDock();
      const liveInp = document.getElementById('live-cmd-input') as HTMLInputElement | null;
      const customCmd = (liveInp?.value || '').trim();
      if (liveInp) liveInp.value = '';
      void dispatchAiPhoneCommand(
        customCmd ||
          '请直接观看我刚才录制的手机实时连贯演示视频（请用 read_file 观看 MP4 或定格画面并结合文字时间线），分析完整操作过程与画面内容。'
      );
    } else if (sendToChat && Number(sess.frame_count || 0) === 0) {
      setFeedback('尚未收到任何画面帧，请先在手机扫码推流或开启无线/USB 调试', 'warn');
    }
  } catch (err) {
    setFeedback(`停止失败：${String(err)}`, 'err');
  }
}

function ensurePhoneChipsDelegation() {
  if (phoneChipsDelegated) return;
  const bar = document.getElementById('phone-chip-bar');
  if (!bar) return;
  phoneChipsDelegated = true;
  bar.addEventListener('click', (ev) => {
    const btn = (ev.target as HTMLElement | null)?.closest('button') as HTMLButtonElement | null;
    if (!btn || !bar.contains(btn)) return;
    if (btn.id === 'btn-toggle-more-apps') {
      showInstalledOnlyChips = !showInstalledOnlyChips;
      lastChipsSig = '';
      renderPhoneChips();
      return;
    }
    const id = btn.dataset.dynId;
    if (!id) return;
    activeCategory = id;
    setActiveChipUI(id);
    const chip = phoneFilters.find((f) => f.id === id);
    void scanPhoneFiles({
      category: id,
      paths: chip?.paths,
      extensions: chip?.extensions,
      package_name: chip?.package_name || undefined,
      bundle_id: chip?.bundle_id || undefined,
      label: chip?.label,
    });
  });
}

function setActiveChipUI(activeId: string) {
  const bar = document.getElementById('phone-chip-bar');
  if (!bar) return;
  bar.querySelectorAll<HTMLButtonElement>('button[data-dyn-id]').forEach((b) => {
    const on = b.dataset.dynId === activeId;
    if (b.classList.contains('active') !== on) {
      b.classList.toggle('active', on);
    }
  });
}

function renderPhoneChips() {
  ensurePhoneChipsDelegation();
  const bar = document.getElementById('phone-chip-bar');
  if (!bar) return;
  const readyDev = (state.devices || []).find((d) => d.state === 'ready');
  if (!readyDev) {
    const anyDev = (state.devices || [])[0];
    const sig = anyDev ? 'locked' : 'none';
    if (sig === lastChipsSig) return;
    lastChipsSig = sig;
    bar.innerHTML = anyDev
      ? `<span class="empty-sub">请在手机上解锁并点「传输文件」或「信任」</span>`
      : '<span class="empty-sub">连上手机后自动显示已装应用</span>';
    return;
  }
  if (phoneFiltersLoading && phoneFilters.length === 0) {
    if (lastChipsSig === 'loading') return;
    lastChipsSig = 'loading';
    bar.innerHTML = `<span class="empty-sub">正在读取手机应用…</span>`;
    return;
  }
  if (phoneFilters.length === 0) {
    if (lastChipsSig === 'fallback') return;
    lastChipsSig = 'fallback';
    bar.innerHTML = '<button class="chip active" data-dyn-id="all">全部</button>';
    return;
  }
  const primary = phoneFilters.filter((f) => f.group !== 'installed_only');
  const extra = phoneFilters.filter((f) => f.group === 'installed_only');
  const visible = showInstalledOnlyChips ? [...primary, ...extra] : primary;
  const sig = `${showInstalledOnlyChips ? '1' : '0'}|${visible.map((c) => `${c.id}:${c.label}`).join(',')}|${extra.length}`;
  if (sig === lastChipsSig) {
    setActiveChipUI(activeCategory);
    return;
  }
  lastChipsSig = sig;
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
    fresh?: boolean;
  } = {}
) {
  const seq = ++scanSeq;
  const category = opts.category || activeCategory;
  const chip = phoneFilters.find((f) => f.id === category);
  const paths = opts.paths !== undefined ? opts.paths : chip?.paths;
  const extensions = opts.extensions !== undefined ? opts.extensions : chip?.extensions;
  const packageName = opts.package_name !== undefined ? opts.package_name : chip?.package_name;
  const bundleId = opts.bundle_id !== undefined ? opts.bundle_id : chip?.bundle_id;
  const label = opts.label || chip?.label || category;

  const query = $<HTMLInputElement>('phone-query').value.trim();
  const serial = (state.devices || []).find((d) => d.state === 'ready')?.serial || '';
  const cacheKey = `${serial}|${category}|${query}|${(paths || []).join(',')}|${(extensions || []).join(',')}|${bundleId || ''}|${packageName || ''}`;

  phoneApps = [];
  phoneTelemetry = null;
  lastScreenCapturePath = '';
  lastScreenPreviewUri = '';
  lastScreenNotice = '';
  lastScreenIsStale = false;

  // Frame-0 0ms SWR hit: paint cached files + thumbnails immediately!
  const cached = !opts.fresh ? filesCache.get(cacheKey) : undefined;
  const nowMs = Date.now();
  if (cached) {
    phoneFiles = cached.files;
    phoneContextText = cached.contextText;
    renderPhoneResults();
    setFeedback(`${label} · ${phoneFiles.length} 项`, 'ok');
    if (phoneFiles.length > 0) {
      void loadPhoneFilePreviews(phoneFiles, seq, category, label);
    }
    // Skip redundant USB re-fetch when cache is fresh (<20s)
    if (nowMs - cached.ts < 20_000) {
      return;
    }
  } else {
    setFeedback(`正在打开「${label}」…`, 'neutral');
    const resBox = document.getElementById('phone-results');
    if (resBox) resBox.classList.add('is-loading');
  }

  const args: Record<string, unknown> = { category, query, max_results: 30 };
  if (opts.fresh) args.fresh = true;
  if (paths && paths.length) args.paths = paths;
  if (extensions && extensions.length) args.extensions = extensions;
  if (bundleId) args.bundle_id = bundleId;
  if (packageName && !(paths && paths.length)) args.package_name = packageName;

  try {
    const res = await app.callServerTool({ name: 'phone_list_files', arguments: args });
    if (seq !== scanSeq) return; // User clicked another category; drop obsolete response cleanly!
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      if (!cached) {
        phoneFiles = [];
        phoneContextText = String(sc.error || '读取失败');
        renderPhoneResults();
        setFeedback('读取失败', 'err');
      }
      return;
    }
    const nextFiles = (sc.files as PhoneFile[]) || [];
    const nextCtx = nextFiles.length
      ? ''
      : chip?.group === 'installed_only'
      ? `「${label}」暂无可读取的文件`
      : `「${label}」里暂时没有文件`;
    filesCache.set(cacheKey, { files: nextFiles, contextText: nextCtx, ts: Date.now() });

    const prevSig = phoneFiles.map((f) => `${f.remote_path}:${f.size_bytes}`).join('|');
    const nextSig = nextFiles.map((f) => `${f.remote_path}:${f.size_bytes}`).join('|');
    const changed = !cached || prevSig !== nextSig || phoneContextText !== nextCtx;
    phoneFiles = nextFiles;
    phoneContextText = nextCtx;
    setFeedback(`${label} · ${phoneFiles.length} 项`, 'ok');
    if (changed) {
      renderPhoneResults();
    } else {
      document.getElementById('phone-results')?.classList.remove('is-loading');
    }
    if (phoneFiles.length > 0) {
      void loadPhoneFilePreviews(phoneFiles, seq, category, label);
    }
  } catch (err) {
    if (seq !== scanSeq) return;
    document.getElementById('phone-results')?.classList.remove('is-loading');
    if (!cached) {
      setFeedback(`读取失败：${String(err)}`, 'err');
    }
  }
}

function updateLightboxMeta(file: PhoneFile) {
  const meta = document.getElementById('lb-meta');
  if (!meta) return;
  const prev = phoneFilePreviews[file.remote_path];
  const parts = [
    prev?.origin_label || file.source,
    prev?.friendly_time || file.modified_hint,
    formatBytes(file.size_bytes),
    prev?.chat_group ? `群聊：${prev.chat_group}` : prev?.chat_note || '',
    prev?.ocr_snippet ? `画面文字：${prev.ocr_snippet}` : '',
  ].filter(Boolean);
  meta.textContent = parts.join(' · ');
}

function openImageLightbox(file: PhoneFile) {
  const lb = document.getElementById('img-lightbox') as HTMLDivElement | null;
  const img = document.getElementById('lb-img') as HTMLImageElement | null;
  const ttl = document.getElementById('lb-title');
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
  updateLightboxMeta(file);
  lb.hidden = false;

  // On-demand single-image OCR when opening lightbox (runs from server RAM cache with zero USB I/O!)
  if (!prev?.ocr_done) {
    void (async () => {
      try {
        const res = await app.callServerTool({
          name: 'app_phone_fetch_previews',
          arguments: {
            items: [
              {
                remote_path: file.remote_path,
                name: file.name,
                modified_hint: file.modified_hint,
                metadata: file.metadata || {},
              },
            ],
            with_ocr: true,
          },
        });
        const sc = (res.structuredContent || {}) as Record<string, unknown>;
        const map = (sc.previews || {}) as Record<string, PhoneFilePreview>;
        const got = map[file.remote_path];
        if (got) {
          phoneFilePreviews[file.remote_path] = got;
          patchPhoneRowPreview(file.remote_path, got);
          if (lightboxFile?.remote_path === file.remote_path) {
            if (got.preview_uri || got.thumb_uri) {
              img.src = got.preview_uri || got.thumb_uri || '';
              img.hidden = false;
            }
            updateLightboxMeta(file);
          }
        }
      } catch {
        // non-fatal
      }
    })();
  }
}

async function fetchPreviewChunk(items: PhoneFile[], seq: number, withOcr: boolean): Promise<boolean> {
  if (!items.length || seq !== scanSeq) return false;
  try {
    const res = await app.callServerTool({
      name: 'app_phone_fetch_previews',
      arguments: {
        items: items.map((f) => ({
          remote_path: f.remote_path,
          name: f.name,
          modified_hint: f.modified_hint,
          metadata: f.metadata || {},
        })),
        with_ocr: withOcr,
      },
    });
    if (seq !== scanSeq) return false;
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (!res.isError && sc.ok !== false && sc.previews && typeof sc.previews === 'object') {
      const incoming = sc.previews as Record<string, PhoneFilePreview>;
      Object.entries(incoming).forEach(([rp, prev]) => {
        phoneFilePreviews[rp] = prev;
        patchPhoneRowPreview(rp, prev);
      });
      return true;
    }
  } catch {
    // non-fatal thumbnail enhancement
  }
  return false;
}

async function loadPhoneFilePreviews(files: PhoneFile[], seq: number, category = '', label = '') {
  const candidates = files.slice(0, 20);
  if (!candidates.length) return;
  const uncached = candidates.filter((f) => {
    const prev = phoneFilePreviews[f.remote_path];
    if (!prev) return true;
    const dot = f.name.lastIndexOf('.');
    const ext = dot >= 0 ? f.name.slice(dot).toLowerCase() : '';
    return MEDIA_EXTS.has(ext) && !prev.thumb_uri;
  });

  // Chunk 1: first 8 visible items (~150-220ms, NO OCR blocking!)
  if (uncached.length > 0) {
    await fetchPreviewChunk(uncached.slice(0, 8), seq, false);
    if (seq !== scanSeq) return;
    // Chunk 2: remaining items 9..20 silently in background
    if (uncached.length > 8) {
      await fetchPreviewChunk(uncached.slice(8, 20), seq, false);
      if (seq !== scanSeq) return;
    }
  }

  // Lazy non-blocking RAM-only OCR for top 3 WeChat/Screenshot images so chat-group tags appear
  // automatically WITHOUT delaying thumbnails or holding the USB lock!
  const isChatLike =
    /weixin|wechat|微信|qq|screenshot|截屏/i.test(category) || /微信|QQ|截屏/i.test(label);
  if (isChatLike && seq === scanSeq) {
    const needOcr = candidates
      .filter((f) => {
        const dot = f.name.lastIndexOf('.');
        const ext = dot >= 0 ? f.name.slice(dot).toLowerCase() : '';
        if (!MEDIA_EXTS.has(ext) || ext === '.mp4' || ext === '.mov') return false;
        const p = phoneFilePreviews[f.remote_path];
        return Boolean(p?.thumb_uri) && !p?.ocr_done;
      })
      .slice(0, 3);
    if (needOcr.length > 0) {
      await fetchPreviewChunk(needOcr, seq, true);
    }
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
  if (aliasEl) aliasEl.textContent = String(st.alias || '局域网快传').replace(/^万物协同\s*·\s*/, '');
  if (badge) {
    badge.textContent = offline ? '未启动' : running ? '在线' : '未就绪';
    badge.dataset.tone = offline ? 'warn' : running ? 'ok' : 'neutral';
  }
  const recvPathEl = document.getElementById('ld-recv-path');
  if (recvPathEl) {
    const dp = String(st.receive_root_display || st.receive_root || '~/Antigravity-Phone-Sandbox/局域网快传');
    recvPathEl.textContent = dp;
    recvPathEl.title = String(st.receive_root || dp);
  }
  const destList = (st.save_destinations as Array<Record<string, unknown>>) || [];
  const activeDefId = String((destList.find((d) => Boolean(d.is_default)) || {}).id || '');
  document.querySelectorAll<HTMLButtonElement>('#ld-dest-presets [data-ld-preset]').forEach((b) => {
    b.classList.toggle('active', b.dataset.ldPreset === activeDefId);
  });
  const remoteUrl = String(st.remote_web_url || '');
  const remoteQr = String(st.remote_web_qr_svg || '');
  const lanUrl = String(st.lan_auth_url || st.lan_web_url || st.http_web_url || st.web_url || '');
  const lanQr = String(st.lan_auth_qr_svg || st.lan_web_qr_svg || st.http_web_qr_svg || '');
  const hotspotDirect = Boolean(st.hotspot_direct);
  const autoPreferLan = hotspotDirect && Boolean(lanUrl && lanQr);
  const useRemote =
    Boolean(remoteUrl && remoteQr) &&
    (lanDropQrMode === 'remote' || (lanDropQrMode === 'auto' && !autoPreferLan));
  const activeUrl = useRemote ? remoteUrl : lanUrl;
  const activeQr = useRemote ? remoteQr : lanQr;

  const qrToggleBtn = document.getElementById('btn-ld-qr-toggle') as HTMLButtonElement | null;
  if (qrToggleBtn) {
    qrToggleBtn.hidden = !(remoteUrl && lanUrl);
    qrToggleBtn.textContent = useRemote ? '切局域网提速码(100×)' : '切跨网通用码';
    qrToggleBtn.title = useRemote
      ? '当前为云端通用码（5G/校园网可用），同热点/Wi-Fi 点此切局域网直连码（50MB/s+，提速 100 倍）'
      : '当前为局域网极速直连码（50MB/s+），不在同一 Wi-Fi 时点此切云端通用码';
  }

  if (metaEl) {
    const cleanUrl = activeUrl.replace(/\?token=[^&]+/, '');
    metaEl.textContent = offline
      ? '请先在「远程控制」点「启动服务」'
      : useRemote
      ? `云端通用码（5G/校园网可用；传 AI 自动压缩秒发）：${cleanUrl}`
      : `⚡ 局域网极速直连（50MB/s+ · 提速 100 倍）：${cleanUrl}`;
  }
  const qrBox = document.getElementById('ld-web-qr');
  if (qrBox) {
    if (activeQr && !offline) {
      qrBox.innerHTML = activeQr;
    } else {
      qrBox.innerHTML = '<span class="ld-sub" style="color:#555;text-align:center">启动后显示二维码</span>';
    }
  }
  const shareInfo = (st.share || {}) as Record<string, unknown>;
  const shareStopBtn = document.getElementById('btn-ld-share-stop') as HTMLButtonElement | null;
  const shareTitle = document.getElementById('ld-share-title');
  if (shareStopBtn) shareStopBtn.hidden = !Boolean(shareInfo.active);
  if (shareTitle) {
    const cnt = Array.isArray(shareInfo.files) ? shareInfo.files.length : 0;
    shareTitle.textContent = shareInfo.active
      ? `正在分享 ${cnt} 个文件，手机扫码即可下载`
      : '把电脑文件发给手机下载';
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
      '<div class="empty-state"><p class="empty-sub">暂未发现附近设备，请确保在同一 Wi-Fi 下再点「查找设备」</p></div>';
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
    histBox.innerHTML = '<div class="empty-state"><p class="empty-sub">还没有传输记录，手机扫码传照片后会自动出现在这里</p></div>';
  } else {
    histBox.innerHTML = history
      .slice(0, 15)
      .map((h, idx) => {
        const dir = h.direction === 'send' ? '发出' : '收到';
        const tone = h.direction === 'send' ? 'neutral' : 'ok';
        const lpStr = String(h.local_path || '');
        const sub = `${dir} · ${String(h.peer_alias || h.peer_ip || '')} · ${formatBytes(Number(h.size_bytes || 0))}`;
        const hasPath = Boolean(lpStr);
        const selLocal = hasPath && selectedLocalFiles.some((x) => x.local_path === lpStr);
        return `<div class="list-row" title="${escapeHtml(lpStr)}">
          <div class="list-main">
            <div class="row-head">
              <span class="row-title">${escapeHtml(String(h.file_name || '文件'))}</span>
              <span class="badge" data-tone="${tone}">${dir}</span>
            </div>
            <span class="row-sub">${escapeHtml(h.is_text && h.text_preview ? String(h.text_preview).slice(0, 80) : sub)}</span>
          </div>
          <div class="row-actions">
            ${hasPath ? `<button class="btn-ghost btn-sm" data-ld-reveal-idx="${idx}" title="在 macOS 访达中定位该文件">在访达显示</button>` : ''}
            ${hasPath ? `<button class="btn-primary btn-sm" data-ld-ai-idx="${idx}">${selLocal ? '已选给 AI' : '交给 AI'}</button>` : ''}
          </div>
        </div>`;
      })
      .join('');
    histBox.querySelectorAll<HTMLButtonElement>('[data-ld-reveal-idx]').forEach((b) => {
      b.onclick = () => {
        const item = history[Number(b.dataset.ldRevealIdx)];
        if (!item || !item.local_path) return;
        void loadLanDropState('share_start', { file_paths: [String(item.local_path)], text: '__reveal__' }, false);
      };
    });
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
  syncPhoneRowSelection(file.remote_path, selected);
  renderAiDock();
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
      '<span class="ld-sub">选中上方文件或查看手机状态后，直接输入你的要求</span>';
  } else {
    pillsBox.innerHTML = pills.join('');
    pillsBox.querySelectorAll<HTMLButtonElement>('[data-rm-pfile]').forEach((b) => {
      b.onclick = () => {
        const removed = selectedPhoneFiles.splice(Number(b.dataset.rmPfile), 1)[0];
        if (removed) syncPhoneRowSelection(removed.remote_path, false);
        renderAiDock();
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

async function loadLanDropState(action: string, extra: Record<string, unknown> = {}, silent = false) {
  if (!silent) {
    setFeedback(action === 'scan' ? '正在查找附近设备…' : action === 'send' ? '正在发送…' : '正在刷新快传状态…', 'neutral');
  }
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
      if (!silent) setFeedback(String(sc.error || '快传操作失败'), 'err');
      return;
    }
    if (action === 'send') {
      setFeedback(`已发送 ${String(sc.sent_count || 0)} 项`, 'ok');
      const box = document.getElementById('ld-send-box');
      if (box) box.hidden = true;
      await loadLanDropState('status', {}, true);
      return;
    }
    const mergedStatus =
      sc.status && typeof sc.status === 'object'
        ? { ...(lanDropState || {}), ...sc, ...(sc.status as Record<string, unknown>) }
        : { ...(lanDropState || {}), ...sc };
    lanDropState = mergedStatus;
    lastLanDropFetchTs = Date.now();
    renderLanDrop();
    if (!silent) {
      if (extra.text === '__reveal__') {
        setFeedback('已在访达中定位该文件', 'ok');
      } else if (extra.text === '__pick_recv_dir__') {
        setFeedback(sc.cancelled ? '已取消更改保存位置' : `默认保存位置已更新为 ${String(lanDropState.receive_root_display || '')}`, sc.cancelled ? 'neutral' : 'ok');
      } else if (typeof extra.text === 'string' && extra.text.startsWith('__set_recv_preset__:')) {
        setFeedback(`默认保存位置已切换为 ${String(lanDropState.receive_root_display || '')}`, 'ok');
      } else if (extra.text === '__pick_share__') {
        const cnt = Number(sc.picked_count || 0);
        setFeedback(cnt > 0 ? `已选 ${cnt} 个电脑文件，手机扫码即可极速下载` : '已取消选择', cnt > 0 ? 'ok' : 'neutral');
      } else if (action === 'open_inbox') {
        setFeedback('已在访达中打开快传接收文件夹', 'ok');
      } else {
        setFeedback(action === 'scan' ? `发现 ${((lanDropState.peers as unknown[]) || []).length} 台设备` : '已就绪', 'ok');
      }
    }
  } catch (err) {
    if (!silent) setFeedback(`快传异常：${String(err)}`, 'err');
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
  if (btnLdInbox) {
    btnLdInbox.onclick = () => void loadLanDropState('share_start', { file_paths: [], text: '__reveal__' }, false);
  }
  const btnLdPickDir = document.getElementById('btn-ld-pick-dir');
  if (btnLdPickDir) {
    btnLdPickDir.onclick = () => {
      setFeedback('请在弹出的访达窗口选择默认保存文件夹…', 'neutral');
      void loadLanDropState('share_start', { text: '__pick_recv_dir__' }, false);
    };
  }
  document.querySelectorAll<HTMLButtonElement>('#ld-dest-presets [data-ld-preset]').forEach((btn) => {
    btn.onclick = () => {
      const preset = btn.dataset.ldPreset || '';
      if (!preset) return;
      void loadLanDropState('share_start', { text: `__set_recv_preset__:${preset}` }, false);
    };
  });
  const btnLdQrToggle = document.getElementById('btn-ld-qr-toggle');
  if (btnLdQrToggle) {
    btnLdQrToggle.onclick = () => {
      const hasRemote = Boolean(lanDropState?.remote_web_url);
      if (!hasRemote) return;
      const hotspotDirect = Boolean(lanDropState?.hotspot_direct);
      const curRemote =
        lanDropQrMode === 'remote' || (lanDropQrMode === 'auto' && !hotspotDirect);
      lanDropQrMode = curRemote ? 'lan' : 'remote';
      renderLanDrop();
      setFeedback(
        lanDropQrMode === 'remote'
          ? '已切换为云端通用二维码（5G/校园网可用）'
          : '已切换为局域网极速二维码（50MB/s+ · 提速 100 倍）',
        'ok'
      );
    };
  }
  const btnLdCopyWeb = document.getElementById('btn-ld-copy-web');
  if (btnLdCopyWeb) {
    btnLdCopyWeb.onclick = () => {
      const hasRemote = Boolean(lanDropState?.remote_web_url);
      const hotspotDirect = Boolean(lanDropState?.hotspot_direct);
      const useRemote = hasRemote && (lanDropQrMode === 'remote' || (lanDropQrMode === 'auto' && !hotspotDirect));
      const url = String(
        useRemote
          ? lanDropState?.remote_web_url || ''
          : lanDropState?.lan_auth_url || lanDropState?.lan_web_url || lanDropState?.http_web_url || lanDropState?.web_url || ''
      );
      if (url) void copyText(url);
    };
  }
  const triggerPickShare = () => {
    setFeedback('请在弹出的访达窗口选择要发给手机的文件…', 'neutral');
    void loadLanDropState('share_start', { text: '__pick_share__' }, false);
  };
  document.getElementById('btn-ld-share-pick')?.addEventListener('click', triggerPickShare);
  document.getElementById('btn-ld-share-pick2')?.addEventListener('click', triggerPickShare);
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
    filesCache.clear();
    lastChipsSig = '';
    lastDevicesSig = '';
    lastFoldersSig = '';
    await refreshDashboard(false);
    const readyDev = (state.devices || []).find((d) => d.state === 'ready');
    if (readyDev) {
      await loadPhoneFilters(readyDev.serial, true);
      if (phoneFiles.length > 0) {
        void scanPhoneFiles({ category: activeCategory, fresh: true });
      }
    }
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
  const btnLiveSnap = document.getElementById('btn-live-snap') as HTMLButtonElement | null;
  if (btnLiveSnap) btnLiveSnap.onclick = () => void sendLiveFrameCommand();
  const btnLiveCmdGo = document.getElementById('btn-live-cmd-go') as HTMLButtonElement | null;
  if (btnLiveCmdGo) btnLiveCmdGo.onclick = () => void sendLiveFrameCommand();
  const liveCmdInp = document.getElementById('live-cmd-input') as HTMLInputElement | null;
  if (liveCmdInp) {
    liveCmdInp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        void sendLiveFrameCommand();
      }
    });
  }
  document.querySelectorAll<HTMLButtonElement>('[data-live-q]').forEach((b) => {
    b.onclick = () => {
      const q = b.dataset.liveQ || '';
      if (liveCmdInp) {
        liveCmdInp.value = q;
        liveCmdInp.focus();
      }
      void sendLiveFrameCommand(q);
    };
  });
  const btnAdbWifiGo = document.getElementById('btn-adb-wifi-go') as HTMLButtonElement | null;
  if (btnAdbWifiGo) btnAdbWifiGo.onclick = () => void connectWirelessAdb();

  const btnWireless = document.getElementById('btn-phone-wireless') as HTMLButtonElement | null;
  const wlBox = document.getElementById('wireless-box') as HTMLDivElement | null;
  if (btnWireless && wlBox) {
    btnWireless.onclick = () => {
      wlBox.hidden = !wlBox.hidden;
      if (!wlBox.hidden) {
        switchWirelessTab(wlActiveTab);
      } else {
        stopWlQrPoll(false);
      }
    };
  }
  const btnWlClose = document.getElementById('btn-wl-close') as HTMLButtonElement | null;
  if (btnWlClose && wlBox) {
    btnWlClose.onclick = () => {
      wlBox.hidden = true;
      stopWlQrPoll(false);
    };
  }
  document.getElementById('wl-tab-qr')?.addEventListener('click', () => switchWirelessTab('qr'));
  document.getElementById('wl-tab-wifi')?.addEventListener('click', () => switchWirelessTab('wifi'));
  document.getElementById('wl-qr-kind-adb')?.addEventListener('click', () => {
    wlQrKind = 'adb';
    renderWlQrCard();
  });
  document.getElementById('wl-qr-kind-cam')?.addEventListener('click', () => {
    wlQrKind = 'cam';
    renderWlQrCard();
  });
  document.getElementById('btn-wl-qr-refresh')?.addEventListener('click', () => void startWirelessQrFlow(true));
  document.getElementById('btn-wl-wifi-now')?.addEventListener('click', () => void runWifiSync(true, false));
  document.getElementById('btn-wl-open-sharing')?.addEventListener('click', () => void openMacWifiSharing());
  document.getElementById('btn-wl-wifi-save')?.addEventListener('click', () => void saveWifiJoinProfile());
  const btnWlTcp = document.getElementById('btn-wl-tcpip') as HTMLButtonElement | null;
  if (btnWlTcp) btnWlTcp.onclick = () => void runWirelessAction('tcpip_upgrade');
  const btnWlGo = document.getElementById('btn-wl-go') as HTMLButtonElement | null;
  if (btnWlGo) btnWlGo.onclick = () => void runWirelessAction('pair');

  const btnInspect = document.getElementById('btn-phone-inspect') as HTMLButtonElement | null;
  if (btnInspect) {
    btnInspect.onclick = async () => {
      const seq = ++scanSeq;
      setFeedback('正在读取手机状态…', 'neutral');
      phoneFiles = [];
      phoneApps = [];
      phoneContextText = '';
      phoneTelemetry = null;
      document.getElementById('phone-results')?.classList.add('is-loading');
      const res = await app.callServerTool({ name: 'app_phone_inspect_system', arguments: {} });
      if (seq !== scanSeq) return;
      const sc = (res.structuredContent || {}) as Record<string, unknown>;
      if (res.isError || sc.ok === false || sc.error) {
        phoneContextText = String(sc.error || '读取状态失败');
        phoneContextLabel = '手机状态';
        setFeedback('读取失败', 'err');
      } else {
        phoneTelemetry = sc;
        attachTelemetry = true;
        phoneContextLabel = '手机状态';
        setFeedback('已读取手机状态', 'ok');
      }
      renderPhoneResults();
      renderAiDock();
    };
  }

  $<HTMLButtonElement>('btn-phone-apps').onclick = async () => {
    const seq = ++scanSeq;
    setFeedback('正在读取应用…', 'neutral');
    phoneFiles = [];
    phoneTelemetry = null;
    phoneContextText = '';
    document.getElementById('phone-results')?.classList.add('is-loading');
    const query = $<HTMLInputElement>('phone-query').value.trim();
    const res = await app.callServerTool({ name: 'phone_list_apps', arguments: { query } });
    if (seq !== scanSeq) return;
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      phoneContextText = String(sc.error || '读取失败');
      setFeedback('读取失败', 'err');
    } else {
      phoneApps = (sc.apps as PhoneApp[]) || [];
      setFeedback(`共 ${phoneApps.length} 个应用`, 'ok');
    }
    renderPhoneResults();
  };

  $<HTMLButtonElement>('btn-phone-screen').onclick = async () => {
    const seq = ++scanSeq;
    setFeedback('正在识别手机画面…', 'neutral');
    phoneFiles = [];
    phoneApps = [];
    phoneTelemetry = null;
    lastScreenCapturePath = '';
    lastScreenPreviewUri = '';
    lastScreenNotice = '';
    lastScreenIsStale = false;
    document.getElementById('phone-results')?.classList.add('is-loading');
    const res = await app.callServerTool({ name: 'phone_read_context', arguments: { mode: 'screen' } });
    if (seq !== scanSeq) return;
    const sc = (res.structuredContent || {}) as Record<string, unknown>;
    if (res.isError || sc.error) {
      phoneContextText = String(sc.error || '读取失败');
      setFeedback('未获取到截屏', 'err');
    } else {
      lastScreenCapturePath = String(sc.local_path || '');
      lastScreenPreviewUri = String(sc.preview_uri || '');
      lastScreenNotice = String(sc.notice || '');
      lastScreenIsStale = Boolean(sc.is_stale);
      const lines = (sc.visible_texts as string[]) || [];
      phoneContextText = lines.length ? lines.join('\n') : (String(sc.ocr_text || '') || JSON.stringify(sc, null, 2));
      phoneContextLabel = lastScreenIsStale ? '最近旧截屏' : '截屏识别';
      attachContextText = true;
      setFeedback(lastScreenIsStale ? '已识别相册里最近一张截屏（见上方提示）' : `已识别 ${lines.length} 行文字`, lastScreenIsStale ? 'warn' : 'ok');
    }
    renderPhoneResults();
    renderAiDock();
  };

  $<HTMLButtonElement>('btn-phone-notif').onclick = async () => {
    const seq = ++scanSeq;
    setFeedback('正在读取手机通知…', 'neutral');
    phoneFiles = [];
    phoneApps = [];
    phoneTelemetry = null;
    lastScreenCapturePath = '';
    lastScreenPreviewUri = '';
    lastScreenNotice = '';
    lastScreenIsStale = false;
    document.getElementById('phone-results')?.classList.add('is-loading');
    const query = $<HTMLInputElement>('phone-query').value.trim();
    const res = await app.callServerTool({
      name: 'phone_read_context',
      arguments: { mode: 'notifications', app_filter: query },
    });
    if (seq !== scanSeq) return;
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
      setFeedback(`已读取 ${notifs.length} 条通知`, 'ok');
    }
    renderPhoneResults();
    renderAiDock();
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
      syncAllVisibleRowSelections();
      renderAiDock();
      if (lanDropState) renderLanDrop();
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
      syncAllVisibleRowSelections();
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
  startLiveWatchLoop();
  startWifiAutoConnectLoop();
  const readyDev = (state.devices || []).find((d) => d.state === 'ready');
  if (readyDev && readyDev.serial !== phoneFiltersSerial) {
    void loadPhoneFilters(readyDev.serial, false);
  } else {
    renderPhoneChips();
  }
  if (receivedInitialResult && phoneFiles.length > 0) {
    renderPhoneResults();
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
