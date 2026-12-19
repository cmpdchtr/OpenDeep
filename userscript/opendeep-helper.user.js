// ==UserScript==
// @name         OpenDeep Token & Session Helper
// @namespace    https://github.com/cmpdchtr/OpenDeep
// @version      1.0.0
// @description  One-click DeepSeek userToken, .env, Python snippet, and chat session ID extractor for OpenDeep.
// @author       cmpdchtr
// @match        https://chat.deepseek.com/*
// @icon         https://chat.deepseek.com/favicon.svg
// @grant        GM_setClipboard
// @grant        GM_registerMenuCommand
// @grant        GM_getValue
// @grant        GM_setValue
// @downloadURL  https://raw.githubusercontent.com/cmpdchtr/OpenDeep/main/userscript/opendeep-helper.user.js
// @updateURL    https://raw.githubusercontent.com/cmpdchtr/OpenDeep/main/userscript/opendeep-helper.user.js
// @homepageURL  https://github.com/cmpdchtr/OpenDeep
// @supportURL   https://github.com/cmpdchtr/OpenDeep/issues
// @license      MIT
// @run-at       document-idle
// ==/UserScript==

(() => {
  'use strict';

  const STORAGE_KEY_HIDDEN = 'opendeep_widget_hidden';
  const HOST_ID = 'opendeep-helper-host';

  /**
   * Extract and unwrap DeepSeek's `userToken` from localStorage.
   * DeepSeek stores it as JSON: `{"value": "<token>", "__version": "0"}`.
   */
  function getDeepSeekToken() {
    try {
      const raw = window.localStorage.getItem('userToken');
      if (!raw) return null;
      const trimmed = raw.trim();
      if (!trimmed) return null;

      if (
        (trimmed.startsWith('{') && trimmed.endsWith('}')) ||
        (trimmed.startsWith('"') && trimmed.endsWith('"'))
      ) {
        try {
          const parsed = JSON.parse(trimmed);
          if (parsed && typeof parsed === 'object' && typeof parsed.value === 'string') {
            return parsed.value.trim() || null;
          }
          if (typeof parsed === 'string') {
            return parsed.trim() || null;
          }
        } catch {
          // Fall through to raw string
        }
      }
      return trimmed.replace(/^Bearer\s+/i, '').trim() || null;
    } catch {
      return null;
    }
  }

  /** Extract the active chat session UUID from the URL (`/a/chat/s/<uuid>`). */
  function getCurrentSessionId() {
    const match = window.location.pathname.match(/\/a\/chat\/s\/([0-9a-fA-F-]{8,})/);
    return match ? match[1] : null;
  }

  /** Detect whether DeepSeek is currently using its dark theme. */
  function isDarkTheme() {
    return (
      document.body?.classList.contains('dark') ||
      document.documentElement?.getAttribute('data-ds-dark-theme') === 'dark' ||
      document.body?.getAttribute('data-ds-dark-theme') === 'dark' ||
      window.matchMedia?.('(prefers-color-scheme: dark)').matches
    );
  }

  function maskToken(token) {
    if (!token) return 'Not logged in';
    if (token.length <= 14) return '•'.repeat(token.length);
    return `${token.slice(0, 6)}••••••••${token.slice(-6)}`;
  }

  async function copyText(text) {
    if (typeof GM_setClipboard === 'function') {
      GM_setClipboard(text, 'text');
      return true;
    }
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    return false;
  }

  function buildPythonSnippet(token, sessionId) {
    const lines = [
      'import opendeep',
      'from opendeep import GenerativeModel',
      '',
      `opendeep.configure(api_key=${JSON.stringify(token)})`,
      'model = GenerativeModel("deepseek-v4-pro")',
    ];
    if (sessionId) {
      lines.push(`chat = model.start_chat(session_id=${JSON.stringify(sessionId)})`);
      lines.push('response = chat.send_message("Hello!")');
    } else {
      lines.push('response = model.generate_content("Hello!")');
    }
    lines.push('print(response.text)');
    return lines.join('\n');
  }

  function buildEnvLine(token) {
    return `export DEEPSEEK_TOKEN=${JSON.stringify(token)}`;
  }

  // ── UI (isolated inside Shadow DOM so DeepSeek styles never collide) ────────

  let shadowRoot = null;
  let panelOpen = false;
  let tokenVisible = false;
  let toastTimer = null;

  function showToast(message, isError = false) {
    if (!shadowRoot) return;
    const toast = shadowRoot.getElementById('od-toast');
    if (!toast) return;
    toast.textContent = message;
    toast.dataset.error = isError ? '1' : '0';
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('show'), 2200);
  }

  async function handleCopyToken() {
    const token = getDeepSeekToken();
    if (!token) {
      showToast('No userToken found — please log in first', true);
      return;
    }
    await copyText(token);
    showToast('Copied DeepSeek token!');
  }

  async function handleCopyEnv() {
    const token = getDeepSeekToken();
    if (!token) {
      showToast('No userToken found — please log in first', true);
      return;
    }
    await copyText(buildEnvLine(token));
    showToast('Copied export DEEPSEEK_TOKEN!');
  }

  async function handleCopyPython() {
    const token = getDeepSeekToken();
    if (!token) {
      showToast('No userToken found — please log in first', true);
      return;
    }
    await copyText(buildPythonSnippet(token, getCurrentSessionId()));
    showToast('Copied OpenDeep Python snippet!');
  }

  async function handleCopySession() {
    const sid = getCurrentSessionId();
    if (!sid) {
      showToast('Open a chat to copy its session ID', true);
      return;
    }
    await copyText(sid);
    showToast('Copied chat session ID!');
  }

  function refreshUI() {
    if (!shadowRoot) return;
    const root = shadowRoot.getElementById('od-root');
    if (!root) return;

    const token = getDeepSeekToken();
    const sessionId = getCurrentSessionId();
    const dark = isDarkTheme();

    root.dataset.theme = dark ? 'dark' : 'light';
    root.dataset.open = panelOpen ? '1' : '0';

    const dot = shadowRoot.getElementById('od-dot');
    const statusText = shadowRoot.getElementById('od-status-text');
    const tokenBox = shadowRoot.getElementById('od-token-value');
    const revealBtn = shadowRoot.getElementById('od-reveal');
    const sessionRow = shadowRoot.getElementById('od-session-row');
    const sessionVal = shadowRoot.getElementById('od-session-value');

    if (dot) dot.dataset.ok = token ? '1' : '0';
    if (statusText) statusText.textContent = token ? 'Token ready' : 'Not signed in';
    if (tokenBox) tokenBox.textContent = tokenVisible && token ? token : maskToken(token);
    if (revealBtn) revealBtn.textContent = tokenVisible ? 'Hide' : 'Show';

    if (sessionRow && sessionVal) {
      if (sessionId) {
        sessionRow.style.display = 'flex';
        sessionVal.textContent = `${sessionId.slice(0, 8)}…${sessionId.slice(-6)}`;
        sessionVal.title = sessionId;
      } else {
        sessionRow.style.display = 'none';
      }
    }
  }

  function setWidgetVisible(visible) {
    const host = document.getElementById(HOST_ID);
    if (host) {
      host.style.display = visible ? 'block' : 'none';
    }
    if (typeof GM_setValue === 'function') {
      GM_setValue(STORAGE_KEY_HIDDEN, !visible);
    }
  }

  function mountWidget() {
    if (document.getElementById(HOST_ID)) return;

    const host = document.createElement('div');
    host.id = HOST_ID;
    host.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147483640;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;';

    const initiallyHidden =
      typeof GM_getValue === 'function' ? Boolean(GM_getValue(STORAGE_KEY_HIDDEN, false)) : false;
    if (initiallyHidden) {
      host.style.display = 'none';
    }

    shadowRoot = host.attachShadow({ mode: 'open' });
    shadowRoot.innerHTML = `
      <style>
        :host { all: initial; }
        #od-root {
          --bg: rgba(24, 24, 28, 0.92);
          --bg-hover: rgba(42, 42, 50, 0.96);
          --border: rgba(255, 255, 255, 0.12);
          --text: #f3f4f6;
          --muted: #9ca3af;
          --accent: #4f8cff;
          --accent-hover: #3b7bff;
          --ok: #22c55e;
          --warn: #f59e0b;
          --shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
          font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          color: var(--text);
          display: flex;
          flex-direction: column;
          align-items: flex-end;
          gap: 10px;
        }
        #od-root[data-theme="light"] {
          --bg: rgba(255, 255, 255, 0.94);
          --bg-hover: rgba(243, 244, 246, 0.98);
          --border: rgba(17, 24, 39, 0.12);
          --text: #111827;
          --muted: #6b7280;
          --shadow: 0 10px 30px rgba(15, 23, 42, 0.14);
        }
        #od-pill {
          display: inline-flex;
          align-items: center;
          gap: 8px;
          padding: 8px 13px;
          border-radius: 999px;
          border: 1px solid var(--border);
          background: var(--bg);
          color: var(--text);
          font-size: 12.5px;
          font-weight: 600;
          cursor: pointer;
          box-shadow: var(--shadow);
          backdrop-filter: blur(12px);
          transition: transform 0.14s ease, background 0.14s ease;
          user-select: none;
        }
        #od-pill:hover { background: var(--bg-hover); transform: translateY(-1px); }
        #od-dot {
          width: 8px;
          height: 8px;
          border-radius: 50%;
          background: var(--warn);
          flex-shrink: 0;
        }
        #od-dot[data-ok="1"] {
          background: var(--ok);
          box-shadow: 0 0 8px rgba(34, 197, 94, 0.6);
        }
        #od-panel {
          display: none;
          width: 288px;
          padding: 14px;
          border-radius: 14px;
          border: 1px solid var(--border);
          background: var(--bg);
          box-shadow: var(--shadow);
          backdrop-filter: blur(16px);
          box-sizing: border-box;
        }
        #od-root[data-open="1"] #od-panel { display: block; }
        .od-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          margin-bottom: 10px;
        }
        .od-title { font-size: 13.5px; font-weight: 700; letter-spacing: 0.01em; }
        .od-sub { font-size: 11px; color: var(--muted); }
        .od-icon-btn {
          background: transparent;
          border: none;
          color: var(--muted);
          cursor: pointer;
          font-size: 14px;
          padding: 2px 6px;
          border-radius: 6px;
        }
        .od-icon-btn:hover { color: var(--text); background: var(--bg-hover); }
        .od-token-box {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          padding: 8px 10px;
          border-radius: 8px;
          border: 1px solid var(--border);
          background: rgba(127, 127, 127, 0.08);
          margin-bottom: 10px;
        }
        #od-token-value {
          font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
          font-size: 11.5px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          flex: 1;
        }
        #od-reveal {
          border: none;
          background: transparent;
          color: var(--accent);
          font-size: 11px;
          font-weight: 600;
          cursor: pointer;
          padding: 2px 4px;
        }
        .od-actions {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 7px;
        }
        .od-btn {
          padding: 8px 10px;
          border-radius: 8px;
          border: 1px solid var(--border);
          background: rgba(127, 127, 127, 0.1);
          color: var(--text);
          font-size: 12px;
          font-weight: 600;
          cursor: pointer;
          transition: background 0.12s ease, border-color 0.12s ease;
        }
        .od-btn:hover { background: rgba(127, 127, 127, 0.2); }
        .od-btn.primary {
          grid-column: span 2;
          background: var(--accent);
          border-color: transparent;
          color: #ffffff;
        }
        .od-btn.primary:hover { background: var(--accent-hover); }
        #od-session-row {
          display: none;
          align-items: center;
          justify-content: space-between;
          margin-top: 10px;
          padding-top: 10px;
          border-top: 1px solid var(--border);
          font-size: 11.5px;
          color: var(--muted);
        }
        #od-session-value {
          font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
          color: var(--text);
        }
        .od-footer {
          display: flex;
          align-items: center;
          justify-content: space-between;
          margin-top: 10px;
          font-size: 10.5px;
          color: var(--muted);
        }
        .od-footer a { color: var(--accent); text-decoration: none; }
        .od-footer a:hover { text-decoration: underline; }
        #od-toast {
          position: fixed;
          right: 18px;
          bottom: 66px;
          padding: 8px 12px;
          border-radius: 8px;
          background: #111827;
          color: #f9fafb;
          font-size: 12px;
          font-weight: 500;
          border: 1px solid rgba(255, 255, 255, 0.14);
          box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
          opacity: 0;
          transform: translateY(6px);
          pointer-events: none;
          transition: opacity 0.16s ease, transform 0.16s ease;
        }
        #od-toast[data-error="1"] { background: #7f1d1d; }
        #od-toast.show { opacity: 1; transform: translateY(0); }
      </style>

      <div id="od-root" data-theme="dark" data-open="0">
        <div id="od-toast"></div>
        <div id="od-panel">
          <div class="od-header">
            <div>
              <div class="od-title">OpenDeep Helper</div>
              <div class="od-sub" id="od-status-text">Checking token…</div>
            </div>
            <button class="od-icon-btn" id="od-hide" title="Hide floating widget (re-open via Violentmonkey menu)">✕</button>
          </div>
          <div class="od-token-box">
            <span id="od-token-value">••••••••</span>
            <button id="od-reveal" type="button">Show</button>
          </div>
          <div class="od-actions">
            <button class="od-btn primary" id="od-copy-token" type="button">Copy Token</button>
            <button class="od-btn" id="od-copy-env" type="button">Copy .env</button>
            <button class="od-btn" id="od-copy-py" type="button">Copy Python</button>
          </div>
          <div id="od-session-row">
            <span>Session: <span id="od-session-value"></span></span>
            <button class="od-btn" id="od-copy-session" type="button" style="padding:4px 8px;font-size:11px;">Copy ID</button>
          </div>
          <div class="od-footer">
            <span>Shortcut: Alt+Shift+D</span>
            <a href="https://github.com/cmpdchtr/OpenDeep" target="_blank" rel="noopener">OpenDeep v1.0</a>
          </div>
        </div>
        <button id="od-pill" type="button" title="OpenDeep Token & Session Helper (Alt+Shift+D)">
          <span id="od-dot"></span>
          <span>OpenDeep</span>
        </button>
      </div>
    `;

    document.body.appendChild(host);

    shadowRoot.getElementById('od-pill').addEventListener('click', () => {
      panelOpen = !panelOpen;
      refreshUI();
    });
    shadowRoot.getElementById('od-reveal').addEventListener('click', () => {
      tokenVisible = !tokenVisible;
      refreshUI();
    });
    shadowRoot.getElementById('od-copy-token').addEventListener('click', handleCopyToken);
    shadowRoot.getElementById('od-copy-env').addEventListener('click', handleCopyEnv);
    shadowRoot.getElementById('od-copy-py').addEventListener('click', handleCopyPython);
    shadowRoot.getElementById('od-copy-session').addEventListener('click', handleCopySession);
    shadowRoot.getElementById('od-hide').addEventListener('click', () => {
      panelOpen = false;
      setWidgetVisible(false);
    });

    refreshUI();
  }

  // Register Violentmonkey / Tampermonkey menu commands
  if (typeof GM_registerMenuCommand === 'function') {
    GM_registerMenuCommand('Copy DeepSeek Token', handleCopyToken);
    GM_registerMenuCommand('Copy export DEEPSEEK_TOKEN', handleCopyEnv);
    GM_registerMenuCommand('Copy OpenDeep Python Snippet', handleCopyPython);
    GM_registerMenuCommand('Copy Current Chat Session ID', handleCopySession);
    GM_registerMenuCommand('Toggle OpenDeep Floating Widget', () => {
      const host = document.getElementById(HOST_ID);
      const isHidden = !host || host.style.display === 'none';
      setWidgetVisible(isHidden);
      if (isHidden) {
        panelOpen = true;
        refreshUI();
      }
    });
  }

  // Keyboard shortcut: Alt+Shift+D toggles the helper panel
  window.addEventListener('keydown', (event) => {
    if (event.altKey && event.shiftKey && event.key.toLowerCase() === 'd') {
      event.preventDefault();
      setWidgetVisible(true);
      panelOpen = !panelOpen;
      refreshUI();
    }
  });

  // Track SPA route changes and theme mutations
  let lastUrl = window.location.href;
  const observer = new MutationObserver(() => {
    if (window.location.href !== lastUrl) {
      lastUrl = window.location.href;
      refreshUI();
    }
  });

  function init() {
    mountWidget();
    observer.observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['class', 'data-ds-dark-theme'],
    });
    window.addEventListener('storage', (e) => {
      if (e.key === 'userToken') refreshUI();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
