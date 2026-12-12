import esbuild from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const outHtml = path.resolve(__dirname, '..', 'panel.html');

const bundled = await esbuild.build({
  entryPoints: [path.join(__dirname, 'app.ts')],
  bundle: true,
  format: 'iife',
  platform: 'browser',
  minify: true,
  charset: 'utf8',
  treeShaking: true,
  drop: ['console', 'debugger'],
  write: false,
  target: ['es2022'],
});

const jsCode = bundled.outputFiles[0].text.replace(/<\/script>/gi, '<\\/script>');

const html = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>万物协同</title>
  <style>
    /* hallmark v2.0.0 | scope: app-panel | theme: obsidian-studio | anti-slop floor: 0 violations
     * critique: focused strictly on two core workflows (Type-C Phone Reader & Isolated Sandbox Tasks) with hairline flat rows, monochrome vectors, and full token binding.
     */
    :root {
      --surface-0: var(--color-background-primary, #131518);
      --surface-1: var(--color-background-secondary, #1a1d22);
      --surface-2: var(--color-background-tertiary, #22262e);
      --ink-1: var(--color-text-primary, #eceef2);
      --ink-2: var(--color-text-secondary, #8d94a0);
      --ink-3: var(--color-text-tertiary, #666d78);
      --ink-inv: var(--color-text-inverse, #111317);
      --line: var(--color-border-primary, #282d36);
      --line-strong: var(--color-border-secondary, #383f4c);
      --accent: var(--color-text-primary, #eceef2);
      --ok: var(--color-text-success, #4ac26b);
      --warn: var(--color-text-warning, #d9a036);
      --err: var(--color-text-danger, #f26d6d);
      --focus-ring: var(--color-ring-info, #58a6ff);
      --qr-bg: #ffffff;
      --font-body: var(--font-sans, -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif);
      --font-code: ui-monospace, SFMono-Regular, "SF Mono", Menlo, monospace;
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-pill: 999px;
      --space-1: 4px;
      --space-2: 8px;
      --space-3: 12px;
      --space-4: 16px;
    }

    *, *::before, *::after { box-sizing: border-box; }

    html, body {
      margin: 0;
      padding: 0;
      overflow-x: clip;
      background: var(--surface-0);
      color: var(--ink-1);
      font-family: var(--font-body);
      font-size: 14px;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }

    .shell {
      max-width: 720px;
      margin-inline: auto;
      padding: var(--space-4);
      display: flex;
      flex-direction: column;
      gap: var(--space-4);
    }

    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-3);
      min-width: 0;
    }

    .topbar h1 {
      margin: 0;
      font-size: 16px;
      font-weight: 600;
      color: var(--ink-1);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .topbar-right {
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: var(--space-2);
      flex: 1 1 auto;
      min-width: 0;
    }
    .topbar-right > button { flex-shrink: 0; }

    .status-text {
      font-size: 12px;
      color: var(--ink-2);
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .status-text[data-tone="ok"] { color: var(--ok); }
    .status-text[data-tone="warn"] { color: var(--warn); }
    .status-text[data-tone="err"] { color: var(--err); }

    .tabs {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: var(--space-1);
      padding: 3px;
      border-radius: var(--radius-md);
      background: var(--surface-1);
      border: 1px solid var(--line);
    }

    .tab-btn {
      appearance: none;
      border: 1px solid transparent;
      background: transparent;
      color: var(--ink-2);
      font-family: var(--font-body);
      font-size: 12px;
      font-weight: 500;
      padding: 7px 4px;
      border-radius: calc(var(--radius-md) - 3px);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      line-height: 1.2;
      white-space: nowrap;
      transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease;
    }
    .tab-btn:hover { color: var(--ink-1); }
    .tab-btn.active {
      background: var(--surface-2);
      color: var(--ink-1);
      border-color: var(--line-strong);
    }

    .tab-count { font-size: 11px; color: var(--ink-3); font-variant-numeric: tabular-nums; }
    .tab-count:empty { display: none; }

    .panel { display: flex; flex-direction: column; gap: var(--space-4); }
    .panel[hidden] { display: none; }

    .btn-primary, .btn-ghost, .icon-btn, .chip {
      appearance: none;
      font-family: var(--font-body);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      line-height: 1.25;
      transition: background-color 90ms ease, border-color 90ms ease, color 90ms ease, opacity 90ms ease, transform 70ms ease;
    }
    .btn-primary:active, .btn-ghost:active, .chip:active, .tab-btn:active {
      transform: scale(0.97);
    }

    .btn-primary {
      background: var(--accent);
      color: var(--ink-inv);
      border: 1px solid transparent;
      border-radius: var(--radius-sm);
      padding: 7px 13px;
      font-size: 13px;
      font-weight: 600;
    }
    .btn-primary:hover { opacity: 0.9; }

    .screen-actions { padding: 10px 0 8px; display: flex; gap: 8px; }

    .btn-ghost {
      background: transparent;
      color: var(--ink-2);
      border: 1px solid var(--line);
      border-radius: var(--radius-sm);
      padding: 6px 10px;
      font-size: 12px;
    }
    .btn-ghost:hover { color: var(--ink-1); border-color: var(--line-strong); background: var(--surface-1); }
    .btn-sm { padding: 4px 9px; font-size: 12px; }
    .btn-danger-text:hover { color: var(--err); border-color: var(--err); }

    .icon-btn {
      width: 28px;
      height: 28px;
      padding: 0;
      line-height: 0;
      background: transparent;
      color: var(--ink-2);
      border: 1px solid transparent;
      border-radius: var(--radius-sm);
    }
    .icon-btn:hover { color: var(--ink-1); background: var(--surface-1); }

    button:disabled { opacity: 0.4; cursor: not-allowed; }
    button:focus-visible, input:focus-visible {
      outline: 2px solid var(--focus-ring);
      outline-offset: 2px;
    }

    .ico {
      width: 15px;
      height: 15px;
      display: block;
      fill: none;
      stroke: currentColor;
      stroke-width: 1.7;
      stroke-linecap: round;
      stroke-linejoin: round;
      flex-shrink: 0;
    }

    .device-strip {
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
      padding: var(--space-3) 0;
    }
    .device-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 4px var(--space-2);
      align-items: center;
    }
    .device-main { display: flex; align-items: baseline; gap: var(--space-2); min-width: 0; }
    .device-name { font-weight: 600; color: var(--ink-1); }
    .device-os { font-size: 12px; color: var(--ink-2); }
    .device-hint { grid-column: 1 / -1; margin: 0; font-size: 12px; color: var(--ink-2); }

    .chip-bar { display: flex; gap: 6px; flex-wrap: wrap; }
    .chip {
      background: var(--surface-1);
      color: var(--ink-2);
      border: 1px solid var(--line);
      border-radius: var(--radius-pill);
      padding: 5px 11px;
      font-size: 12px;
    }
    .chip:hover { color: var(--ink-1); border-color: var(--line-strong); }
    .chip.active {
      background: var(--accent);
      color: var(--ink-inv);
      border-color: transparent;
      font-weight: 600;
    }

    .toolbar { display: flex; gap: var(--space-2); flex-wrap: wrap; align-items: center; }
    .search-input {
      flex: 1;
      min-width: 160px;
      background: var(--surface-1);
      color: var(--ink-1);
      border: 1px solid var(--line);
      border-radius: var(--radius-sm);
      padding: 7px 10px;
      font-family: var(--font-body);
      font-size: 13px;
    }
    .search-input::placeholder { color: var(--ink-3); }

    .flat-list {
      display: flex;
      flex-direction: column;
      border-top: 1px solid var(--line);
      position: relative;
      transition: opacity 90ms ease;
    }
    .flat-list.is-loading {
      opacity: 0.62;
    }
    .list-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-3);
      padding: 10px 4px;
      border-bottom: 1px solid var(--line);
      min-width: 0;
      content-visibility: auto;
      contain-intrinsic-size: 64px;
      contain: layout style;
      transition: background-color 90ms ease;
    }
    .list-row.is-selected {
      background: rgba(255, 255, 255, 0.04);
    }
    .list-main { display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1; }
    .row-head { display: flex; align-items: center; gap: var(--space-2); min-width: 0; }
    .row-title { font-size: 13px; font-weight: 500; color: var(--ink-1); overflow-wrap: break-word; }
    .row-sub { font-size: 12px; color: var(--ink-2); overflow-wrap: anywhere; }
    .row-meta { font-size: 11px; color: var(--ink-3); font-variant-numeric: tabular-nums; white-space: nowrap; }
    .row-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }

    .badge {
      font-size: 11px;
      padding: 2px 7px;
      border-radius: var(--radius-sm);
      background: var(--surface-2);
      color: var(--ink-2);
      white-space: nowrap;
    }
    .badge[data-tone="ok"] { color: var(--ok); }
    .badge[data-tone="warn"] { color: var(--warn); }

    .empty-state { padding: var(--space-4) 2px; }
    .empty-title { margin: 0 0 4px; font-size: 13px; font-weight: 500; color: var(--ink-1); }
    .empty-sub { margin: 0; font-size: 12px; color: var(--ink-2); }

    .context-pre {
      margin: 0;
      padding: var(--space-3);
      background: var(--surface-1);
      border: 1px solid var(--line);
      border-radius: var(--radius-sm);
      font-family: var(--font-code);
      font-size: 12px;
      line-height: 1.5;
      max-height: 280px;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
    }

    .sandbox-bar {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: var(--space-2);
      font-size: 12px;
      color: var(--ink-2);
    }
    .sandbox-bar code { font-family: var(--font-code); font-size: 11px; color: var(--ink-1); }

    /* Pairing & QR section */
    .pair-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-2);
      padding: var(--space-2) 0;
      border-bottom: 1px solid var(--line);
      flex-wrap: wrap;
    }
    .pair-grid {
      display: grid;
      grid-template-columns: 188px minmax(0, 1fr);
      gap: var(--space-4);
      align-items: start;
      padding: var(--space-3) 0;
    }
    @media (max-width: 480px) {
      .pair-grid { grid-template-columns: minmax(0, 1fr); }
    }
    .qr-frame {
      width: 188px;
      height: 188px;
      padding: 6px;
      border-radius: var(--radius-md);
      border: 1px solid var(--line);
      background: var(--qr-bg);
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
    }
    .qr-frame svg {
      width: 100%;
      height: 100%;
      display: block;
    }
    .qr-frame svg path.qrline {
      stroke-width: 1.04;
      shape-rendering: crispEdges;
    }
    .pair-info { display: flex; flex-direction: column; gap: var(--space-2); min-width: 0; }
    .pair-title { margin: 0; font-size: 14px; font-weight: 600; color: var(--ink-1); }
    .pair-desc { margin: 0; font-size: 12px; color: var(--ink-2); line-height: 1.55; }
    .pair-url {
      display: block;
      padding: 6px 8px;
      border-radius: var(--radius-sm);
      background: var(--surface-1);
      border: 1px solid var(--line);
      font-family: var(--font-code);
      font-size: 11px;
      color: var(--ink-2);
      word-break: break-all;
    }
    .pair-actions { display: flex; gap: var(--space-2); flex-wrap: wrap; margin-top: 4px; }
    .export-progress {
      display: flex;
      flex-direction: column;
      gap: 6px;
      margin-top: 6px;
    }
    .export-progress[hidden] { display: none; }
    .progress-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: var(--space-2);
      font-size: 12px;
      color: var(--ink-2);
    }
    .progress-pct { font-variant-numeric: tabular-nums; color: var(--ink-1); font-weight: 500; }
    .progress-track {
      height: 5px;
      width: 100%;
      border-radius: var(--radius-pill);
      background: var(--surface-2);
      overflow: hidden;
    }
    .progress-fill {
      height: 100%;
      width: 100%;
      border-radius: var(--radius-pill);
      background: var(--accent);
      transform-origin: left center;
      transform: scaleX(0);
      transition: transform 180ms ease, background-color 180ms ease;
    }
    .progress-fill[data-tone="ok"] { background: var(--ok); }
    .progress-fill[data-tone="err"] { background: var(--err); }

    .harness-box {
      border-top: 1px solid var(--line);
      padding-top: var(--space-3);
      display: flex;
      flex-direction: column;
      gap: var(--space-2);
    }
    .harness-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-2);
      font-size: 12px;
      color: var(--ink-2);
    }
    .harness-head > button { flex-shrink: 0; white-space: nowrap; }
    .harness-strip {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .server-card {
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: var(--radius-md);
      background: var(--surface-1);
    }
    .server-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      font-size: 12px;
      font-weight: 600;
      color: var(--ink-1);
    }
    .ld-card {
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: var(--radius-md);
      background: var(--surface-1);
    }
    .ld-sub { font-size: 11.5px; color: var(--ink-2); word-break: break-all; }
    .ld-guide {
      display: grid;
      grid-template-columns: 108px minmax(0, 1fr);
      gap: 10px;
      align-items: center;
      padding: 8px 10px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-0);
    }
    @media (max-width: 420px) {
      .ld-guide { grid-template-columns: minmax(0, 1fr); }
    }
    .ld-qr-box {
      width: 108px;
      height: 108px;
      padding: 5px;
      border-radius: 8px;
      background: #ffffff;
      border: 1px solid var(--line);
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
    }
    .ld-qr-box svg { width: 100%; height: 100%; display: block; }
    .ld-steps {
      display: flex;
      flex-direction: column;
      gap: 5px;
      font-size: 11.5px;
      color: var(--ink-2);
      line-height: 1.45;
    }
    .ld-steps-title { font-size: 12.5px; font-weight: 600; color: var(--ink-1); }
    .ld-steps b { color: var(--ink-1); font-weight: 600; }
    .ld-send-box {
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 9px 10px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line-strong);
      background: var(--surface-0);
    }
    .ld-send-box[hidden] { display: none; }
    .ld-sec-title { font-size: 11.5px; font-weight: 600; color: var(--ink-2); margin-top: 2px; }

    [hidden] { display: none !important; }
    .awake-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px 10px;
      padding: 8px 11px;
      border-radius: var(--radius-md);
      background: var(--surface-1);
      border: 1px solid var(--line);
      flex-wrap: wrap;
    }
    .awake-bar[data-active="true"] {
      border-color: var(--ok);
    }
    .awake-main {
      display: flex;
      align-items: center;
      gap: 7px;
      min-width: 0;
      flex: 1 1 auto;
    }
    .awake-title {
      font-size: 13px;
      font-weight: 600;
      color: var(--ink-1);
      white-space: nowrap;
      flex-shrink: 0;
    }
    .awake-actions {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-shrink: 0;
      flex-wrap: wrap;
    }
    .live-stage {
      border: 1px solid var(--line);
      border-radius: var(--radius-md);
      background: var(--surface-1);
      padding: 10px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .live-stage[hidden] { display: none; }
    .live-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
    }
    .live-meta {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      color: var(--ink-2);
      font-variant-numeric: tabular-nums;
    }
    .rec-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--err);
      animation: recBlink 1.1s ease-in-out infinite;
    }
    .rec-dot[data-live="false"] { background: var(--ok); animation: none; }
    @keyframes recBlink { 0%, 100% { opacity: 1; } 50% { opacity: 0.25; } }
    .live-viewport {
      display: flex;
      justify-content: center;
      align-items: center;
      background: #090b0e;
      border-radius: 8px;
      overflow: hidden;
      border: 1px solid var(--line);
      min-height: 160px;
      max-height: 360px;
      padding: 8px;
    }
    .live-viewport img {
      display: block;
      max-width: 100%;
      max-height: 344px;
      object-fit: contain;
    }
    .live-viewport img[hidden] { display: none; }
    .live-placeholder {
      width: 100%;
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 6px;
      font-size: 12px;
      color: var(--ink-2);
    }
    .live-placeholder[hidden] { display: none; }
    .live-cast-qr {
      width: 124px;
      height: 124px;
      flex-shrink: 0;
      padding: 5px;
      border-radius: 8px;
      background: #ffffff;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .live-cast-qr svg { width: 100%; height: 100%; display: block; }
    .live-cast-info {
      flex: 1;
      min-width: 0;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .live-cast-title { font-size: 13px; font-weight: 600; color: var(--ink-1); }
    .live-cast-desc { font-size: 11.5px; color: var(--ink-2); line-height: 1.45; }
    .live-cast-err { color: var(--err); font-size: 12px; line-height: 1.5; }
    .adb-wifi-box {
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 8px 10px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface-0);
    }
    .adb-wifi-box[hidden] { display: none; }
    .adb-wifi-row { display: flex; gap: 6px; flex-wrap: wrap; }
    .adb-wifi-row input {
      flex: 1;
      min-width: 115px;
      padding: 5px 8px;
      font-size: 11.5px;
      border-radius: 6px;
      border: 1px solid var(--line);
      background: var(--surface-1);
      color: var(--ink-1);
    }
    .live-tl {
      font-size: 11px;
      color: var(--ink-2);
      max-height: 96px;
      overflow-y: auto;
      border-top: 1px solid var(--line);
      padding-top: 6px;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .tel-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 8px;
      margin-bottom: 10px;
    }
    .tel-card {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface-1);
      padding: 8px 10px;
      display: flex;
      flex-direction: column;
      gap: 5px;
    }
    .tel-k { font-size: 11px; color: var(--ink-2); }
    .tel-v { font-size: 13px; font-weight: 600; color: var(--ink-1); font-variant-numeric: tabular-nums; }
    .tel-sub { font-size: 11px; color: var(--ink-2); }
    .tel-bar { height: 4px; border-radius: 99px; background: var(--surface-2); overflow: hidden; }
    .tel-bar > span { display: block; height: 100%; background: var(--accent); border-radius: 99px; }
    .pane-bind-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 6px 10px;
      border-radius: 8px;
      border: 1px solid var(--line);
      background: var(--surface-1);
      font-size: 12px;
      color: var(--ink-2);
    }
    .pane-bind-bar[hidden] { display: none; }
    .pane-bind-left { display: flex; align-items: center; gap: 6px; min-width: 0; white-space: nowrap; }
    .pane-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--ok); flex-shrink: 0; }
    .pane-bind-select {
      flex: 1;
      min-width: 0;
      max-width: 240px;
      background: var(--surface-0);
      color: var(--ink-1);
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 3px 6px;
      font-size: 11px;
    }

    /* Persistent AI Command Dock for phone data & LAN Drop files */
    .ai-dock {
      position: sticky;
      bottom: 0;
      z-index: 20;
      margin-top: 8px;
      padding: 10px 12px;
      border-radius: var(--radius-md);
      border: 1px solid var(--line-strong);
      background: var(--surface-1);
      box-shadow: 0 -2px 10px rgba(0, 0, 0, 0.16);
      transform: translateZ(0);
      contain: layout style;
      display: flex;
      flex-direction: column;
      gap: 7px;
    }
    .ai-dock[hidden] { display: none; }
    .ai-dock-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      font-size: 12px;
      font-weight: 600;
      color: var(--ink-1);
    }
    .ai-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
      align-items: center;
    }
    .ai-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      background: var(--surface-2);
      color: var(--ink-1);
      border: 1px solid var(--line);
      max-width: 220px;
    }
    .ai-pill span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .ai-pill button {
      border: none;
      background: transparent;
      color: var(--ink-2);
      cursor: pointer;
      padding: 0 2px;
      font-size: 12px;
      line-height: 1;
    }
    .ai-pill button:hover { color: var(--err); }
    .ai-quick-row {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
    }
    .ai-quick-btn {
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      border: 1px solid var(--line);
      background: var(--surface-0);
      color: var(--ink-2);
      cursor: pointer;
    }
    .ai-quick-btn:hover { color: var(--ink-1); border-color: var(--line-strong); }
    .ai-input-row {
      display: flex;
      gap: 7px;
      align-items: flex-end;
    }
    .ai-textarea {
      flex: 1;
      min-width: 0;
      resize: vertical;
      min-height: 44px;
      max-height: 120px;
      padding: 7px 9px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-0);
      color: var(--ink-1);
      font-family: inherit;
      font-size: 12.5px;
      line-height: 1.45;
    }
    .ai-textarea:focus { outline: none; border-color: var(--accent); }
    .ai-send-col {
      display: flex;
      flex-direction: column;
      gap: 5px;
      flex-shrink: 0;
    }
    .live-cmd-bar {
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 8px 10px;
      border-top: 1px solid var(--line);
      background: var(--surface-1);
    }
    .live-cmd-row {
      display: flex;
      gap: 6px;
      align-items: center;
    }
    .live-cmd-row input {
      flex: 1;
      min-width: 0;
      padding: 6px 9px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-0);
      color: var(--ink-1);
      font-size: 12.5px;
    }
    .live-cmd-row input:focus { outline: none; border-color: var(--accent); }
    .live-cmd-chips { gap: 4px; }
    .wl-panel { gap: 10px; }
    .wl-tabs {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 4px;
      padding: 3px;
      border-radius: var(--radius-sm);
      background: var(--surface-0);
      border: 1px solid var(--line);
    }
    .wl-tab {
      border: 1px solid transparent;
      background: transparent;
      color: var(--ink-2);
      border-radius: 6px;
      padding: 6px 8px;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
    }
    .wl-tab.is-active {
      background: var(--surface-2);
      color: var(--ink-1);
      border-color: var(--line-strong);
    }
    .wl-pane { display: flex; flex-direction: column; gap: 10px; }
    .wl-pane[hidden] { display: none; }
    .wl-subtabs { display: flex; gap: 6px; flex-wrap: wrap; }
    .wl-qr-stage {
      display: flex;
      gap: 12px;
      align-items: center;
      padding: 10px;
      border-radius: var(--radius-sm);
      background: var(--surface-0);
      border: 1px solid var(--line);
    }
    .wl-qr-big { width: 136px; height: 136px; flex-shrink: 0; }
    .wl-qr-big svg { width: 100%; height: 100%; display: block; }
    .wl-qr-info { display: flex; flex-direction: column; gap: 6px; min-width: 0; flex: 1; }
    .wl-status-pill {
      display: inline-flex;
      align-self: flex-start;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 600;
      background: var(--surface-2);
      color: var(--ink-1);
      border: 1px solid var(--line);
    }
    .wl-status-pill[data-tone="ok"] { color: var(--ok); border-color: rgba(74, 194, 107, 0.45); }
    .wl-status-pill[data-tone="warn"] { color: var(--warn); border-color: rgba(212, 167, 44, 0.45); }
    .wl-status-pill[data-tone="err"] { color: var(--err); border-color: rgba(248, 81, 73, 0.45); }
    .wl-wifi-hero, .wl-wifi-qr-card {
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding: 10px;
      border-radius: var(--radius-sm);
      background: var(--surface-0);
      border: 1px solid var(--line);
    }
    .wl-wifi-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
    .wl-wifi-result {
      padding: 9px 10px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-1);
      font-size: 12px;
      line-height: 1.5;
      color: var(--ink-1);
      display: flex;
      flex-direction: column;
      gap: 7px;
    }
    .wl-wifi-result[hidden] { display: none; }
    .wl-wifi-result[data-tone="ok"] { border-color: rgba(74, 194, 107, 0.45); background: rgba(74, 194, 107, 0.08); }
    .wl-wifi-result[data-tone="warn"] { border-color: rgba(212, 167, 44, 0.45); background: rgba(212, 167, 44, 0.08); }
    .wl-wifi-qr-top { display: flex; gap: 10px; align-items: center; }
    .wl-advanced { font-size: 12px; color: var(--ink-2); }
    .wl-advanced summary { cursor: pointer; user-select: none; padding: 2px 0; }
    .wl-adv-body { margin-top: 8px; display: flex; flex-direction: column; gap: 6px; }
    .ai-harness-sel {
      padding: 4px 6px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-0);
      color: var(--ink-1);
      font-size: 11px;
    }
    .ai-result-card {
      padding: 8px 10px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-0);
      display: flex;
      flex-direction: column;
      gap: 5px;
      font-size: 12px;
    }
    .ai-result-card[hidden] { display: none; }
    .ai-result-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }
    .ai-result-body {
      margin: 0;
      font-size: 11.5px;
      color: var(--ink-2);
      white-space: pre-wrap;
      word-break: break-word;
      max-height: 160px;
      overflow-y: auto;
      line-height: 1.5;
    }
    .file-chk {
      width: 15px;
      height: 15px;
      accent-color: var(--accent);
      cursor: pointer;
      flex-shrink: 0;
    }
    .file-thumb-btn {
      width: 48px;
      height: 48px;
      padding: 0;
      border: 1px solid var(--line);
      border-radius: 7px;
      overflow: hidden;
      background: var(--surface-2);
      flex-shrink: 0;
      cursor: zoom-in;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .file-thumb-btn img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
      animation: thumbIn 110ms ease-out;
    }
    @keyframes thumbIn { from { opacity: 0; } to { opacity: 1; } }
    .file-thumb-skel {
      font-size: 10px;
      color: var(--ink-3);
    }
    .row-ocr {
      font-size: 11px;
      color: var(--ink-2);
      background: var(--surface-1);
      border-left: 2px solid var(--accent);
      padding: 1px 6px;
      margin-top: 2px;
      border-radius: 2px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .row-group-tag {
      display: inline-block;
      font-size: 10.5px;
      padding: 1px 6px;
      border-radius: 999px;
      background: rgba(76, 141, 255, 0.14);
      color: #8ab4ff;
      margin-right: 4px;
    }
    .lightbox {
      position: fixed;
      inset: 0;
      z-index: 90;
      background: rgba(6, 8, 12, 0.84);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
    }
    .lightbox[hidden] { display: none; }
    .lightbox-card {
      width: min(460px, 100%);
      max-height: 92vh;
      overflow-y: auto;
      background: var(--surface-1);
      border: 1px solid var(--line-strong);
      border-radius: 12px;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .lightbox-card img {
      width: 100%;
      max-height: 58vh;
      object-fit: contain;
      border-radius: 8px;
      background: #080a0e;
    }
    .screen-preview-card {
      display: flex;
      gap: 10px;
      align-items: flex-start;
      padding: 8px 10px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--line);
      background: var(--surface-1);
      margin-bottom: 8px;
    }
    .screen-preview-card[data-stale="true"] { border-color: var(--warn); }
    .screen-preview-card img {
      width: 72px;
      max-height: 120px;
      object-fit: cover;
      border-radius: 6px;
      border: 1px solid var(--line);
      flex-shrink: 0;
    }
    .screen-preview-info {
      flex: 1;
      min-width: 0;
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 12px;
      color: var(--ink-2);
      line-height: 1.45;
    }

    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after { transition: none !important; animation: none !important; }
    }
  </style>
</head>
<body>
  <main class="shell">
    <header class="topbar">
      <h1>万物协同</h1>
      <div class="topbar-right">
        <span id="status-msg" class="status-text" data-tone="ok">已就绪</span>
        <button id="btn-refresh" class="icon-btn" title="刷新" aria-label="刷新">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.34-5.66L20 8.5"/><polyline points="20 4 20 8.5 15.5 8.5"/></svg>
        </button>
      </div>
    </header>

    <nav class="tabs" role="tablist" aria-label="功能切换">
      <button class="tab-btn active" role="tab" aria-selected="true" data-tab="phone">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="3" width="10" height="18" rx="2.2"/><line x1="11" y1="17.5" x2="13" y2="17.5"/></svg>
        <span>连接手机</span>
        <span id="tab-phone-count" class="tab-count"></span>
      </button>
      <button class="tab-btn" role="tab" aria-selected="false" data-tab="landrop">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.55a11 11 0 0 1 14.08 0"/><path d="M8.53 16.11a6 6 0 0 1 6.95 0"/><circle cx="12" cy="19.5" r="1" fill="currentColor" stroke="none"/></svg>
        <span>局域网快传</span>
        <span id="tab-landrop-count" class="tab-count"></span>
      </button>
      <button class="tab-btn" role="tab" aria-selected="false" data-tab="pair">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="3.5" width="6.5" height="6.5" rx="1"/><rect x="14" y="3.5" width="6.5" height="6.5" rx="1"/><rect x="3.5" y="14" width="6.5" height="6.5" rx="1"/><path d="M14 14h2M19 14h1.5M14 17.25h6.5M14 20.5h2M18.5 20.5h2"/></svg>
        <span>远程控制</span>
      </button>
      <button class="tab-btn" role="tab" aria-selected="false" data-tab="tasks">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>
        <span>文件空间</span>
        <span id="tab-tasks-count" class="tab-count"></span>
      </button>
    </nav>

    <div id="pane-bind-bar" class="pane-bind-bar" hidden>
      <div class="pane-bind-left">
        <span class="pane-dot" aria-hidden="true"></span>
        <span id="pane-bind-label">手机消息直达当前对话</span>
      </div>
      <select id="pane-conv-sel" class="pane-bind-select" aria-label="选择接收消息的对话"></select>
    </div>

    <div id="awake-bar" class="awake-bar" data-active="false">
      <div class="awake-main">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5v8.5"/><path d="M18.01 5.99a8.5 8.5 0 1 1-12.02 0"/></svg>
        <span class="awake-title">息屏不关机</span>
        <span id="awake-badge" class="badge" data-tone="neutral">未开启</span>
      </div>
      <div class="awake-actions">
        <button id="btn-awake-restore-lpm" class="btn-ghost btn-sm" hidden>恢复电量设置</button>
        <button id="btn-awake-screen-off" class="btn-ghost btn-sm" hidden>立即息屏</button>
        <button id="btn-awake-eco" class="btn-ghost btn-sm" hidden>省电模式</button>
        <button id="btn-awake-gui" class="btn-ghost btn-sm" hidden>保持解锁</button>
        <button id="btn-awake-lid" class="btn-ghost btn-sm" hidden>允许合盖</button>
        <button id="btn-awake-toggle" class="btn-primary btn-sm">开启</button>
      </div>
    </div>

    <!-- Tab 1: Connected Phone -->
    <section class="panel" data-panel="phone">
      <div id="devices-strip" class="device-strip">
        <div class="empty-state"><p class="empty-title">还没有连接手机</p><p class="empty-sub">用数据线连上手机，或点下方「无线连接」免插线读取</p></div>
      </div>

      <div class="toolbar">
        <button id="btn-phone-live" class="btn-primary">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><polygon points="7 4.5 19 12 7 19.5 7 4.5"/></svg>
          <span>看手机画面</span>
        </button>
        <button id="btn-phone-wireless" class="btn-ghost">无线连接</button>
        <button id="btn-phone-inspect" class="btn-ghost">手机状态</button>
        <button id="btn-phone-screen" class="btn-ghost">截屏识别</button>
        <button id="btn-phone-apps" class="btn-ghost">应用</button>
        <button id="btn-phone-notif" class="btn-ghost">通知</button>
      </div>

      <div id="wireless-box" class="ld-send-box wl-panel" hidden>
        <div class="server-head">
          <span>免数据线无线连接</span>
          <button id="btn-wl-close" class="btn-ghost btn-sm" type="button">收起</button>
        </div>

        <div class="wl-tabs" role="tablist">
          <button id="wl-tab-qr" class="wl-tab is-active" type="button" data-wl-tab="qr">① 扫码直接连</button>
          <button id="wl-tab-wifi" class="wl-tab" type="button" data-wl-tab="wifi">② 连 Wi-Fi 自动连</button>
        </div>

        <div id="wl-pane-qr" class="wl-pane">
          <div class="wl-subtabs">
            <button id="wl-qr-kind-adb" class="chip is-active" type="button">安卓扫码（全能力读文件/同屏）</button>
            <button id="wl-qr-kind-cam" class="chip" type="button">iPhone / 相机直接扫（免调试）</button>
          </div>
          <div class="wl-qr-stage">
            <div id="wl-qr-svg" class="ld-qr-box wl-qr-big" aria-label="无线直连二维码">
              <span class="ld-sub" style="color:#555;text-align:center">生成中…</span>
            </div>
            <div class="wl-qr-info">
              <div id="wl-qr-title" class="ld-steps-title">手机开「无线调试 → 二维码配对」扫左侧码</div>
              <div id="wl-qr-status" class="wl-status-pill" data-tone="neutral">等待手机扫码…</div>
              <div id="wl-qr-desc" class="ld-sub">扫一下自动完成配对并连上，无需输入配对码或 IP；以后连同一 Wi-Fi 会自动秒连。</div>
              <div class="row-actions" style="flex-wrap:wrap">
                <button id="btn-wl-qr-refresh" class="btn-ghost btn-sm" type="button">刷新二维码</button>
              </div>
            </div>
          </div>
        </div>

        <div id="wl-pane-wifi" class="wl-pane" hidden>
          <div class="wl-wifi-hero">
            <div class="wl-wifi-head">
              <span id="wl-wifi-badge" class="badge" data-tone="ok">同 Wi-Fi 自动守候中</span>
              <span id="wl-wifi-ip" class="ld-sub">正在检测当前 Wi-Fi…</span>
            </div>
            <div id="wl-wifi-hint" class="ld-sub">手机连上同一 Wi-Fi（或电脑共享 Wi-Fi / 手机个人热点）后，无需点击，2 秒内自动连好。</div>
            <div class="toolbar">
              <button id="btn-wl-wifi-now" class="btn-primary btn-sm" type="button">立即感应连接</button>
              <button id="btn-wl-open-sharing" class="btn-ghost btn-sm" type="button">开启电脑专属 Wi-Fi</button>
            </div>
            <div id="wl-wifi-result" class="wl-wifi-result" hidden></div>
          </div>

          <div class="wl-wifi-qr-card">
            <div class="wl-wifi-qr-top">
              <div id="wl-wifi-qr-svg" class="ld-qr-box" hidden></div>
              <div class="wl-qr-info">
                <div class="ld-steps-title">手机一扫直接连 Wi-Fi（可选）</div>
                <div class="ld-sub">填一次电脑共享 Wi-Fi 或家用 Wi-Fi 名称和密码（仅存本机），生成标准 Wi-Fi 二维码，手机相机扫一下直接连上 Wi-Fi 并自动连好电脑。</div>
                <div class="adb-wifi-row">
                  <input id="wl-wifi-ssid" type="text" placeholder="Wi-Fi 名称（SSID）" />
                  <input id="wl-wifi-pass" type="password" placeholder="Wi-Fi 密码（无密码留空）" />
                  <button id="btn-wl-wifi-save" class="btn-primary btn-sm" type="button">生成 Wi-Fi 码</button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <details class="wl-advanced">
          <summary>备用：手动配对码 / 插线转无线</summary>
          <div class="wl-adv-body">
            <div id="wl-discovered-list" class="chip-bar"></div>
            <div class="adb-wifi-row">
              <input id="wl-pair-code" type="text" placeholder="6 位配对码（可选）" />
              <input id="wl-pair-addr" type="text" placeholder="配对地址（留空自动发现）" />
              <input id="wl-connect-addr" type="text" placeholder="连接地址（如 192.168.1.25:38421）" />
              <button id="btn-wl-go" class="btn-primary btn-sm" type="button">连接</button>
              <button id="btn-wl-tcpip" class="btn-ghost btn-sm" type="button">插线转无线</button>
            </div>
          </div>
        </details>
      </div>

      <div id="live-stage" class="live-stage" hidden>
        <div class="live-head">
          <div class="live-meta">
            <span id="live-rec-dot" class="rec-dot" data-live="true"></span>
            <span id="live-meta-text">正在连接手机画面…</span>
          </div>
          <div class="row-actions">
            <button id="btn-live-snap" class="btn-primary btn-sm" type="button">抓当前帧</button>
            <button id="btn-live-send" class="btn-ghost btn-sm" type="button">停并发整段视频</button>
            <button id="btn-live-stop" class="btn-ghost btn-sm" type="button">停止</button>
          </div>
        </div>
        <div class="live-viewport">
          <img id="live-img" alt="手机画面" hidden />
          <div id="live-placeholder" class="live-placeholder"></div>
        </div>
        <div id="live-cmd-bar" class="live-cmd-bar">
          <div class="live-cmd-row">
            <input id="live-cmd-input" type="text" placeholder="对当前手机画面发指令，如：帮我看看画面里的报错 / 识别文字…" />
            <button id="btn-live-cmd-go" class="btn-primary btn-sm" type="button">发画面+指令</button>
          </div>
          <div class="chip-bar live-cmd-chips">
            <button class="chip" type="button" data-live-q="请看我当前手机画面里的内容，直接解释并给出建议。">解释画面</button>
            <button class="chip" type="button" data-live-q="请识别当前手机画面里的全部文字并整理成要点。">识别文字</button>
            <button class="chip" type="button" data-live-q="请排查我手机画面里出现的报错或问题，直接给出修复方案。">排查报错</button>
          </div>
        </div>
        <div id="adb-wifi-box" class="adb-wifi-box" hidden>
          <div class="live-cast-desc">需要更高清同屏时，可在手机开启「USB 调试」或填写「无线调试」地址：</div>
          <div class="adb-wifi-row">
            <input id="adb-connect-addr" type="text" placeholder="连接地址（如 192.168.1.25:38421）" />
            <input id="adb-pair-addr" type="text" placeholder="配对地址（首次填写）" />
            <input id="adb-pair-code" type="text" placeholder="配对码（可选）" />
            <button id="btn-adb-wifi-go" class="btn-primary btn-sm" type="button">连接</button>
          </div>
        </div>
        <div id="live-timeline" class="live-tl"></div>
      </div>

      <div id="phone-chip-bar" class="chip-bar" role="group" aria-label="手机应用筛选">
        <span class="empty-sub">连上手机后自动显示已装应用</span>
      </div>

      <div class="toolbar">
        <input id="phone-query" class="search-input" type="search" placeholder="搜索文件或照片…" />
      </div>

      <div id="phone-results" class="flat-list">
        <div class="empty-state"><p class="empty-sub">点上方应用名称即可查看文件，选中后在下方告诉 AI 怎么处理</p></div>
      </div>
    </section>

    <!-- Tab 2: LAN Drop -->
    <section class="panel" data-panel="landrop" hidden>
      <div class="ld-card">
        <div class="server-head">
          <span id="ld-alias-label">局域网快传</span>
          <span id="ld-status-badge" class="badge" data-tone="neutral">连接中</span>
        </div>
        <div class="ld-send-box" style="gap:7px">
          <div class="sandbox-bar">
            <div style="min-width:0;overflow:hidden;text-overflow:ellipsis">
              <span>默认保存位置</span>
              <code id="ld-recv-path">~/Antigravity-Phone-Sandbox/局域网快传</code>
            </div>
            <div class="row-actions">
              <button id="btn-ld-pick-dir" class="btn-ghost btn-sm" type="button">更改位置</button>
              <button id="btn-ld-inbox" class="btn-primary btn-sm" type="button">打开文件夹</button>
            </div>
          </div>
          <div class="chip-bar" id="ld-dest-presets" role="group" aria-label="快捷切换保存位置">
            <button class="chip" type="button" data-ld-preset="desktop">🖥️ 桌面</button>
            <button class="chip" type="button" data-ld-preset="downloads">📥 下载</button>
            <button class="chip" type="button" data-ld-preset="documents">📄 文稿</button>
            <button class="chip" type="button" data-ld-preset="inbox">📁 快传收件箱</button>
          </div>
        </div>
        <div class="ld-guide">
          <div id="ld-web-qr" class="ld-qr-box" aria-label="扫码互传二维码">
            <span class="ld-sub" style="color:#555;text-align:center">扫码互传</span>
          </div>
          <div class="ld-steps">
            <div class="ld-steps-title">同一 Wi-Fi 互传文件 · 两种用法</div>
            <div><b>1. 照片/文件直接给 AI</b>：手机扫码切「发给 AI 干活」，传完直达当前对话</div>
            <div><b>2. 电脑 ↔ 手机互传</b>：同 Wi-Fi/热点 50MB/s+ 秒传，手机可直接下载桌面/下载文件夹</div>
            <div><b>3. 访达一键找到</b>：收到后点下方「在访达显示」或直接「交给 AI」</div>
          </div>
        </div>
        <div id="ld-meta-line" class="ld-sub">同一 Wi-Fi / 热点 50MB/s+ 极速直传</div>
        <div class="toolbar">
          <button id="btn-ld-scan" class="btn-primary btn-sm">查找设备</button>
          <button id="btn-ld-share-pick" class="btn-primary btn-sm">选电脑文件发手机</button>
          <button id="btn-ld-share-toggle" class="btn-ghost btn-sm">手动填路径</button>
          <button id="btn-ld-quicksave" class="btn-ghost btn-sm">自动接收：开</button>
          <button id="btn-ld-subnet" class="btn-ghost btn-sm">全面扫描</button>
          <button id="btn-ld-qr-toggle" class="btn-ghost btn-sm" hidden>切局域网码</button>
          <button id="btn-ld-copy-web" class="btn-ghost btn-sm">复制链接</button>
        </div>
        <div id="ld-share-box" class="ld-send-box" hidden>
          <div class="server-head">
            <span id="ld-share-title">把电脑文件发给手机下载</span>
            <button id="btn-ld-share-close" class="btn-ghost btn-sm">收起</button>
          </div>
          <div class="ld-sub">提示：手机扫码进入「电脑 ↔ 手机互传」也可直接浏览下载桌面 / 下载 / 文稿，无需手动填路径。</div>
          <input id="ld-share-paths" class="search-input" type="text" placeholder="或粘贴电脑文件路径（多个用逗号隔开）" />
          <div class="row-actions">
            <button id="btn-ld-share-pick2" class="btn-primary btn-sm" type="button">📂 从访达选择文件</button>
            <button id="btn-ld-share-go" class="btn-ghost btn-sm">生成下载</button>
            <button id="btn-ld-share-stop" class="btn-ghost btn-sm" hidden>停止分享</button>
          </div>
        </div>
        <div class="toolbar">
          <input id="ld-probe-ip" class="search-input" type="text" placeholder="输入设备 IP（可选）" />
          <button id="btn-ld-probe" class="btn-ghost btn-sm">添加</button>
        </div>
      </div>

      <div id="ld-pending-box" class="flat-list" hidden></div>

      <div id="ld-send-box" class="ld-send-box" hidden>
        <div class="server-head">
          <span id="ld-send-title">发送给附近设备</span>
          <button id="btn-ld-send-close" class="btn-ghost btn-sm">取消</button>
        </div>
        <input id="ld-send-paths" class="search-input" type="text" placeholder="要发送的文件路径（留空则只发文字）" />
        <input id="ld-send-text" class="search-input" type="text" placeholder="要发送的文字内容（可选）" />
        <div class="toolbar">
          <input id="ld-send-pin" class="search-input" type="text" placeholder="口令（未设置留空）" />
          <button id="btn-ld-send-go" class="btn-primary btn-sm">发送</button>
        </div>
      </div>

      <div class="ld-sec-title">附近设备</div>
      <div id="ld-peers-list" class="flat-list">
        <div class="empty-state"><p class="empty-sub">点「查找设备」发现同一 Wi-Fi 下的手机或电脑</p></div>
      </div>

      <div class="ld-sec-title">传输记录</div>
      <div id="ld-history-list" class="flat-list"></div>
    </section>

    <!-- Tab 3: Remote Control & Pairing -->
    <section class="panel" data-panel="pair" hidden>
      <div class="pair-bar">
        <div class="chip-bar" role="group" aria-label="手机类型">
          <button class="chip active" data-os="iphone">iPhone</button>
          <button class="chip" data-os="android">Android</button>
        </div>
        <div class="topbar-right">
          <span id="gw-status" class="status-text" data-tone="neutral">检查中</span>
          <button id="btn-start-gw" class="btn-primary btn-sm" hidden>启动服务</button>
        </div>
      </div>

      <div id="pair-content"></div>

      <div class="server-card">
        <div class="server-head">
          <span>连接方式</span>
          <span id="srv-mode-badge" class="badge" data-tone="ok">局域网直连</span>
        </div>
        <div class="chip-bar" role="group" aria-label="连接方式选择">
          <button class="chip active" data-srv-mode="lan">局域网直连</button>
          <button class="chip" data-srv-mode="official_relay">使用托管服务器</button>
          <button class="chip" data-srv-mode="custom_server">使用我自己的服务器</button>
        </div>
        <div id="srv-url-row" class="toolbar">
          <input id="pair-base-url" class="search-input" type="url" placeholder="输入服务器地址" />
          <button id="btn-update-qr" class="btn-primary btn-sm">保存</button>
        </div>
      </div>

      <div class="harness-box">
        <div class="harness-head">
          <span>本机其他 AI 工具</span>
          <button id="btn-sync-harnesses" class="btn-ghost btn-sm">一键同步</button>
        </div>
        <div id="harness-strip" class="harness-strip"></div>
      </div>
    </section>

    <!-- Tab 4: File Space -->
    <section class="panel" data-panel="tasks" hidden>
      <div class="sandbox-bar">
        <div>
          <span>文件保存位置</span>
          <code id="sandbox-path">~/Antigravity-Phone-Sandbox</code>
        </div>
        <button id="btn-open-sandbox" class="btn-ghost btn-sm">打开文件夹</button>
      </div>
      <div id="folders-list" class="flat-list"></div>
    </section>

    <!-- Persistent AI Instruction Dock -->
    <section id="ai-cmd-dock" class="ai-dock">
      <div class="ai-dock-head">
        <span>告诉 AI 怎么处理</span>
        <button id="btn-ai-clear" class="btn-ghost btn-sm" type="button" hidden>清空</button>
      </div>
      <div id="ai-cmd-pills" class="ai-pills"></div>
      <div id="ai-quick-prompts" class="ai-quick-row">
        <button class="ai-quick-btn" type="button" data-quick-prompt="请读取并总结我选中的这些文件要点。">总结要点</button>
        <button class="ai-quick-btn" type="button" data-quick-prompt="请分析手机的存储和内存占用，给我清理和优化建议。">空间清理建议</button>
        <button class="ai-quick-btn" type="button" data-quick-prompt="请提取这些图片里的文字和关键信息并整理好。">提取图中文字</button>
        <button class="ai-quick-btn" type="button" data-quick-prompt="请帮我把这些文件按内容分类整理并重命名。">帮我分类整理</button>
      </div>
      <div class="ai-input-row">
        <textarea id="ai-cmd-input" class="ai-textarea" rows="2" placeholder="想让 AI 帮你做什么？（⌘↵ 发送）"></textarea>
        <div class="ai-send-col">
          <select id="ai-cmd-harness" class="ai-harness-sel" aria-label="选择 AI 助手">
            <option value="antigravity">Antigravity</option>
            <option value="deepseek-harness">DeepSeek</option>
            <option value="workbuddy">WorkBuddy</option>
            <option value="codex">Codex</option>
            <option value="claude-code">Claude Code</option>
          </select>
          <button id="btn-ai-send" class="btn-primary btn-sm" type="button">发送</button>
        </div>
      </div>
      <div id="ai-cmd-result" class="ai-result-card" hidden>
        <div class="ai-result-head">
          <span id="ai-result-status" class="badge" data-tone="warn">处理中…</span>
          <button id="btn-ai-result-close" class="btn-ghost btn-sm" type="button">收起</button>
        </div>
        <pre id="ai-result-body" class="ai-result-body"></pre>
      </div>
    </section>
  </main>

  <div id="img-lightbox" class="lightbox" hidden>
    <div class="lightbox-card">
      <div class="server-head">
        <span id="lb-title">图片预览</span>
        <button id="btn-lb-close" class="btn-ghost btn-sm" type="button">关闭</button>
      </div>
      <img id="lb-img" alt="图片预览" />
      <div id="lb-meta" class="ld-sub"></div>
      <div class="row-actions">
        <button id="btn-lb-select" class="btn-ghost btn-sm" type="button">选中</button>
        <button id="btn-lb-run" class="btn-primary btn-sm" type="button">交给 AI 处理</button>
      </div>
    </div>
  </div>

  <script>window.__BOOT=/*__BOOT__*/null;</script>
  <script>${jsCode}</script>
</body>
</html>
`;

// Minify CSS comments & redundant indentation outside <script> to keep panel.html ultra-small
const [headPart, ...scriptParts] = html.split('<script>window.__BOOT=');
const compactHead = headPart
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\n\s+/g, '\n')
  .replace(/\n{2,}/g, '\n');
const finalHtml = compactHead + '<script>window.__BOOT=' + scriptParts.join('<script>window.__BOOT=');

fs.writeFileSync(outHtml, finalHtml, 'utf8');
console.log(`Built ${outHtml} (${finalHtml.length} bytes)`);
