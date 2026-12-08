import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';
import { z } from 'zod';

type DeviceInfo = {
  serial: string;
  platform: string;
  state: string;
  model: string;
  os_version: string;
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
  };
};

type PhoneApp = {
  package?: string;
  bundle_id?: string;
  name?: string;
  file_sharing?: string;
};

type DashboardState = {
  workspace_root?: string;
  sandbox_root?: string;
  devices?: DeviceInfo[];
  task_folders?: TaskFolder[];
};

const app = new App({ name: 'Antigravity Phone Bridge', version: '0.1.0' }, {});

let state: DashboardState = {};
let activeTab: 'phone' | 'tasks' = 'phone';
let activeCategory = 'wechat';
let canSendMessage = false;
let phoneFiles: PhoneFile[] = [];
let phoneApps: PhoneApp[] = [];
let phoneContextText = '';
let lastScreenCapturePath = '';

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
  el.dataset.tone = tone;
}

function switchTab(tab: 'phone' | 'tasks') {
  activeTab = tab;
  document.querySelectorAll<HTMLButtonElement>('[data-tab]').forEach((btn) => {
    const selected = btn.dataset.tab === tab;
    btn.setAttribute('aria-selected', selected ? 'true' : 'false');
    btn.classList.toggle('active', selected);
  });
  document.querySelectorAll<HTMLElement>('[data-panel]').forEach((pane) => {
    pane.hidden = pane.dataset.panel !== tab;
  });
}

function renderAll() {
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
      '<div class="empty-state"><p class="empty-title">未检测到 Type-C 连接的手机</p><p class="empty-sub">用数据线连接手机并解锁（Android 开启 USB 调试，iPhone 点击信任此电脑），再点右上角刷新。</p></div>';
  } else {
    devBox.innerHTML = devs
      .map(
        (d) => `
      <div class="device-row">
        <div class="device-main">
          <span class="device-name">${escapeHtml(d.model || d.serial)}</span>
          <span class="device-os">${escapeHtml(d.os_version)}</span>
        </div>
        <span class="badge" data-tone="${d.state === 'ready' ? 'ok' : 'warn'}">${d.state === 'ready' ? '已连接' : escapeHtml(d.state)}</span>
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
    resBox.innerHTML = phoneFiles
      .map((f, i) => {
        const extra = f.metadata?.title ? `《${f.metadata.title}》` : '';
        const metaParts = [f.source, f.modified_hint, formatBytes(f.size_bytes)].filter(Boolean).join('  ');
        return `
      <div class="list-row">
        <div class="list-main">
          <div class="row-head">
            <span class="row-title">${escapeHtml(extra ? `${extra} ${f.name}` : f.name)}</span>
          </div>
          <span class="row-sub">${escapeHtml(metaParts)}</span>
        </div>
        <div class="row-actions">
          <button class="btn-ghost btn-sm" data-pull-idx="${i}" ${canSendMessage ? '' : 'disabled'}>拉取并处理</button>
        </div>
      </div>`;
      })
      .join('');
    resBox.querySelectorAll<HTMLButtonElement>('button[data-pull-idx]').forEach((btn) => {
      btn.onclick = () => {
        const file = phoneFiles[Number(btn.dataset.pullIdx)];
        if (!file || !canSendMessage) return;
        const prompt =
          `请从 Type-C 连接的手机拉取文件 \`${file.remote_path}\`` +
          (file.bundle_id ? `（bundle_id="${file.bundle_id}"）` : '') +
          `到独立沙盘任务目录中，并读取整理该文件内容。`;
        void app.sendMessage({ role: 'user', content: [{ type: 'text', text: prompt }] });
        setFeedback(`已发送拉取指令：${file.name}`, 'ok');
      };
    });
  } else if (phoneContextText) {
    const sendScreenBtn = canSendMessage
      ? `<div class="screen-actions"><button id="btn-send-screen" class="btn-primary btn-sm">让 Antigravity 分析此屏幕内容</button></div>`
      : '';
    resBox.innerHTML = `${sendScreenBtn}<pre class="context-pre">${escapeHtml(phoneContextText)}</pre>`;
    const sbtn = document.getElementById('btn-send-screen') as HTMLButtonElement | null;
    if (sbtn) {
      sbtn.onclick = () => {
        const imgLine = lastScreenCapturePath ? `\n\n> 手机截屏原图：\`${lastScreenCapturePath}\`（可用 read_file 查看原图）` : '';
        const prompt = `请根据我当前手机屏幕上的内容帮我整理并提取关键信息：\n\n${phoneContextText.slice(0, 2200)}${imgLine}`;
        void app.sendMessage({ role: 'user', content: [{ type: 'text', text: prompt }] });
        setFeedback('已将手机屏幕内容发给 Antigravity', 'ok');
      };
    }
  } else {
    resBox.innerHTML =
      '<div class="empty-state"><p class="empty-sub">点上方「看当前手机屏幕」可直接抓取正在查看的微信/小说/视频界面并做中文识别，或点击分类标签按最新时间浏览文件。</p></div>';
  }

  // Sandbox task folders list
  const folderBox = $<HTMLDivElement>('folders-list');
  const folders = state.task_folders || [];
  if (folders.length === 0) {
    folderBox.innerHTML =
      '<div class="empty-state"><p class="empty-title">暂无沙盘任务目录</p><p class="empty-sub">通过 iPhone 快捷指令或手机网页远程下达任务后，会自动在独立沙盘中建立隔离目录。</p></div>';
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
          await app.request(
            { method: 'com.google.antigravity/toggle-aux-pane', params: { tabType: 'fileView', uri: f.file_uri } },
            z.object({ isError: z.boolean().optional() }).passthrough()
          );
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
        await refreshDashboard();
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
        await refreshDashboard();
      };
    });
  }
}

async function refreshDashboard() {
  setFeedback('同步中', 'neutral');
  try {
    const res = await app.callServerTool({
      name: 'app_get_dashboard_state',
      arguments: state.workspace_root ? { workspace_root: state.workspace_root } : {},
    });
    if (res.structuredContent) {
      state = { ...state, ...(res.structuredContent as DashboardState) };
      renderAll();
      setFeedback('已就绪', 'ok');
    }
  } catch (err) {
    setFeedback(`刷新失败：${String(err)}`, 'err');
  }
}

async function scanPhoneFiles(opts: { category?: string; bundle_id?: string; package_name?: string } = {}) {
  const category = opts.category || activeCategory;
  const query = $<HTMLInputElement>('phone-query').value.trim();
  setFeedback('扫描中', 'warn');
  phoneApps = [];
  const args: Record<string, unknown> = { category, query, max_results: 30 };
  if (opts.bundle_id) args.bundle_id = opts.bundle_id;
  if (opts.package_name) args.package_name = opts.package_name;

  const res = await app.callServerTool({ name: 'phone_list_files', arguments: args });
  const sc = (res.structuredContent || {}) as Record<string, unknown>;
  if (res.isError || sc.error) {
    phoneFiles = [];
    phoneContextText = String(sc.error || '读取失败');
    setFeedback('读取失败', 'err');
  } else {
    phoneFiles = (sc.files as PhoneFile[]) || [];
    phoneContextText = phoneFiles.length ? '' : '该分类下未匹配到文件。';
    setFeedback(`已列出 ${phoneFiles.length} 个文件`, 'ok');
  }
  renderAll();
}

app.ontoolinput = () => setFeedback('加载中', 'neutral');
app.ontoolresult = (result) => {
  if (result.structuredContent) {
    state = { ...state, ...(result.structuredContent as DashboardState) };
    renderAll();
    setFeedback('已就绪', 'ok');
  }
};
app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function init() {
  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  const caps = app.getHostCapabilities();
  canSendMessage = Boolean((caps as Record<string, unknown> | undefined)?.message);

  document.querySelectorAll<HTMLButtonElement>('[data-tab]').forEach((btn) => {
    btn.onclick = () => switchTab(btn.dataset.tab as 'phone' | 'tasks');
  });

  document.querySelectorAll<HTMLButtonElement>('[data-cat]').forEach((chip) => {
    chip.onclick = () => {
      activeCategory = chip.dataset.cat || 'all';
      document.querySelectorAll<HTMLButtonElement>('[data-cat]').forEach((c) => {
        c.classList.toggle('active', c === chip);
      });
      void scanPhoneFiles({ category: activeCategory });
    };
  });

  $<HTMLInputElement>('phone-query').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') void scanPhoneFiles({ category: activeCategory });
  });

  $<HTMLButtonElement>('btn-refresh').onclick = () => void refreshDashboard();

  $<HTMLButtonElement>('btn-phone-apps').onclick = async () => {
    setFeedback('读取应用列表', 'warn');
    phoneFiles = [];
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
      setFeedback(`已提取 ${lines.length} 行屏幕文字`, 'ok');
    }
    renderAll();
  };

  $<HTMLButtonElement>('btn-phone-notif').onclick = async () => {
    setFeedback('读取手机通知', 'warn');
    phoneFiles = [];
    phoneApps = [];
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
      setFeedback(`已读取 ${notifs.length} 条通知`, 'ok');
    }
    renderAll();
  };

  switchTab('phone');
  renderAll();
  await refreshDashboard();
}

void init();
