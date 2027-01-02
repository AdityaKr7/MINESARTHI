/**
 * KAVACH - Live Hardware Bridge (Raspberry Pi 5 + ESP32-CAM USB + ESP32 Wi-Fi Sensors)
 * Manages WebSocket/REST telemetry, live MJPEG video streams, Settings tab, and Rover control.
 */

import { setLiveCameraStreams } from './camera-fusion.js';
import { setLiveYoloStream } from './yolo-vision.js';
import { renderLstmChart } from './analytics-chart.js';

const STORAGE_URL_KEY = 'kavach_backend_url';
const STORAGE_MODE_KEY = 'kavach_live_mode';

let backendUrl = resolveInitialBackendUrl();
let liveMode = resolveInitialLiveMode();
let userForcedDemo = localStorage.getItem(STORAGE_MODE_KEY) === 'false';
let ws = null;
let wsReconnectTimer = null;
let pollTimer = null;
let lastState = null;

function resolveInitialLiveMode() {
  const saved = localStorage.getItem(STORAGE_MODE_KEY);
  if (saved !== null) return saved === 'true';
  const params = new URLSearchParams(window.location.search);
  return Boolean(params.get('backend') || params.get('pi'));
}

function resolveInitialBackendUrl() {
  const params = new URLSearchParams(window.location.search);
  const paramUrl = params.get('backend') || params.get('pi');
  if (paramUrl) {
    const cleaned = paramUrl.replace(/\/+$/, '');
    localStorage.setItem(STORAGE_URL_KEY, cleaned);
    return cleaned;
  }
  const saved = localStorage.getItem(STORAGE_URL_KEY);
  if (saved) return saved.replace(/\/+$/, '');
  const host = window.location.hostname || 'localhost';
  return `http://${host}:8000`;
}

export function getBackendUrl() {
  return backendUrl;
}

export function isLiveHardwareMode() {
  return liveMode;
}

export function getLatestLiveState() {
  return lastState;
}

export function initLiveBridge() {
  setupSettingsUi();
  setupTopLinkIndicator();
  applyModeVisuals();

  if (liveMode) {
    connectLiveStreams();
  } else {
    checkBackendHealthOnce();
  }
}

function setupTopLinkIndicator() {
  const indicator = document.getElementById('systemLinkIndicator');
  indicator?.addEventListener('click', () => {
    const settingsTab = document.querySelector('.nav-item[data-tab="settings"]');
    settingsTab?.click();
  });
}

function setupSettingsUi() {
  const urlInput = document.getElementById('backendUrlInput');
  const btnSaveUrl = document.getElementById('btnSaveBackendUrl');
  const btnModeSim = document.getElementById('btnModeSim');
  const btnModeLive = document.getElementById('btnModeLive');
  const btnApplyVision = document.getElementById('btnApplyVisionConfig');

  if (urlInput) urlInput.value = backendUrl;

  btnSaveUrl?.addEventListener('click', () => {
    const val = (urlInput?.value || '').trim().replace(/\/+$/, '');
    if (!val) return;
    backendUrl = val;
    localStorage.setItem(STORAGE_URL_KEY, backendUrl);
    userForcedDemo = false;
    checkBackendHealthOnce(true);
    if (liveMode) {
      reconnectWebSocket();
      setLiveCameraStreams(true, backendUrl);
      setLiveYoloStream(true, backendUrl);
    }
  });

  btnModeSim?.addEventListener('click', () => {
    userForcedDemo = true;
    setLiveMode(false);
  });
  btnModeLive?.addEventListener('click', () => {
    userForcedDemo = false;
    setLiveMode(true);
  });

  btnApplyVision?.addEventListener('click', async () => {
    const source = document.getElementById('visionSourceSelect')?.value;
    const enhance = document.getElementById('visionEnhanceSelect')?.value;
    try {
      const res = await fetch(`${backendUrl}/api/vision/config`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source, enhance }),
      });
      if (res.ok) {
        await pollLiveStateOnce();
      }
    } catch (err) {
      console.warn('Vision config update failed:', err);
    }
  });
}

export function setLiveMode(enabled) {
  liveMode = Boolean(enabled);
  localStorage.setItem(STORAGE_MODE_KEY, String(liveMode));
  applyModeVisuals();

  if (liveMode) {
    connectLiveStreams();
  } else {
    disconnectLiveStreams();
  }
}

function applyModeVisuals() {
  const btnModeSim = document.getElementById('btnModeSim');
  const btnModeLive = document.getElementById('btnModeLive');
  const linkText = document.getElementById('systemLinkText');
  const linkDot = document.getElementById('systemLinkDot');
  const simBadge = document.getElementById('simModeToggleBtn');

  btnModeSim?.classList.toggle('active', !liveMode);
  btnModeLive?.classList.toggle('active', liveMode);

  if (linkText) {
    linkText.textContent = liveMode ? 'Live Hardware' : 'Demo Mode';
  }
  if (linkDot) {
    linkDot.className = `live-pulse-dot ${liveMode ? 'green' : 'cyan'}`;
  }
  if (simBadge) {
    simBadge.textContent = liveMode ? '📡 LIVE HW (SWITCH TO DEMO)' : '🎮 DEMO SIM (SWITCH TO LIVE)';
  }

  setLiveCameraStreams(liveMode, backendUrl);
  setLiveYoloStream(liveMode, backendUrl);
}

function connectLiveStreams() {
  reconnectWebSocket();
  if (!pollTimer) {
    pollTimer = setInterval(pollLiveStateOnce, 2000);
  }
  pollLiveStateOnce();
}

function disconnectLiveStreams() {
  if (wsReconnectTimer) {
    clearTimeout(wsReconnectTimer);
    wsReconnectTimer = null;
  }
  if (ws) {
    ws.close();
    ws = null;
  }
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  setWsStatus('Disconnected', 'yellow-text');
}

function reconnectWebSocket() {
  if (ws) {
    ws.close();
    ws = null;
  }
  if (!liveMode) return;

  const wsUrl = backendUrl.replace(/^http/i, 'ws') + '/ws/live';
  try {
    ws = new WebSocket(wsUrl);
    ws.onopen = () => {
      setWsStatus('Connected', 'green-text');
      setText('stBackendHealth', 'Online', 'green-text');
    };
    ws.onmessage = (evt) => {
      try {
        const data = JSON.parse(evt.data);
        handleIncomingState(data);
      } catch {
        // Ignore malformed packets
      }
    };
    ws.onclose = () => {
      setWsStatus('Reconnecting...', 'yellow-text');
      if (liveMode && !wsReconnectTimer) {
        wsReconnectTimer = setTimeout(() => {
          wsReconnectTimer = null;
          reconnectWebSocket();
        }, 2500);
      }
    };
    ws.onerror = () => {
      setWsStatus('Offline', 'red-text');
    };
  } catch {
    setWsStatus('Invalid URL', 'red-text');
  }
}

async function checkBackendHealthOnce(forceAutoLive = false) {
  try {
    const res = await fetch(`${backendUrl}/api/health`);
    if (res.ok) {
      const data = await res.json();
      setText('stBackendHealth', `Online (${data.backend || 'OK'})`, 'green-text');
      setText('stCamOnline', data.camera_connected ? 'Streaming' : 'Standby', data.camera_connected ? 'green-text' : 'yellow-text');
      setText('stEsp32Online', data.esp32_online ? 'Online' : 'Waiting', data.esp32_online ? 'green-text' : 'yellow-text');
      if ((data.camera_connected || data.esp32_online) && (forceAutoLive || !userForcedDemo) && !liveMode) {
        setLiveMode(true);
      }
    } else {
      setText('stBackendHealth', `HTTP ${res.status}`, 'red-text');
    }
  } catch {
    setText('stBackendHealth', 'Unreachable', 'red-text');
  }
}

async function pollLiveStateOnce() {
  try {
    const res = await fetch(`${backendUrl}/api/live-state`);
    if (!res.ok) return;
    setText('stBackendHealth', 'Online', 'green-text');
    const data = await res.json();
    handleIncomingState(data);
  } catch {
    setText('stBackendHealth', 'Unreachable', 'red-text');
  }
}

function handleIncomingState(state) {
  lastState = state;
  const sensors = state.sensors || {};
  const vision = state.vision || {};
  const rover = state.rover || {};

  // Update Settings telemetry diagnostics
  const espLinkLabel = rover.esp32_online
    ? `Online (${String(rover.esp32_link || 'usb').toUpperCase()})`
    : 'Waiting for ESP32 USB';
  setText('stEsp32Online', espLinkLabel, rover.esp32_online ? 'green-text' : 'yellow-text');
  setText('stCamOnline', vision.camera_connected ? `Streaming (${vision.source})` : 'Standby', vision.camera_connected ? 'green-text' : 'yellow-text');
  setText('stYoloMeta', `${vision.fps ?? 0} FPS | ${vision.backend || 'PyTorch'} (${vision.enhance || 'clahe'})`, 'neon-cyan-text');
  const activePort = rover.usb_serial?.active_port || rover.rover_ip || '--';
  setText('stRoverIp', activePort, 'neon-cyan-text');
  setText('stMq4Val', `${(sensors.ch4_pct ?? 0).toFixed(2)} %`, 'neon-amber-text');
  setText('stMq7Val', `${(sensors.co_ppm ?? 0).toFixed(1)} ppm`, 'neon-amber-text');
  setText('stTempVal', `${(sensors.temperature ?? 0).toFixed(1)} °C`, 'neon-cyan-text');
  setText('stHumVal', `${(sensors.humidity ?? 0).toFixed(1)} %`, 'neon-cyan-text');

  const srcSel = document.getElementById('visionSourceSelect');
  if (srcSel && document.activeElement !== srcSel && vision.source) {
    srcSel.value = vision.source;
  }
  const enhSel = document.getElementById('visionEnhanceSelect');
  if (enhSel && document.activeElement !== enhSel && vision.enhance) {
    enhSel.value = vision.enhance;
  }

  if (!liveMode) return;

  // Header & Rover HUD sensors
  const ch4 = Number(sensors.ch4_pct ?? 0.45);
  const co = Number(sensors.co_ppm ?? 8.0);
  const o2 = Number(sensors.o2_pct ?? 20.6);
  const temp = Number(sensors.temperature ?? 27.5);
  const hum = Number(sensors.humidity ?? 58.0);
  const h2s = Number(sensors.h2s_ppm ?? 1.2);
  const co2 = Number(sensors.co2_pct ?? 0.4);
  const no2 = Number(sensors.no2_ppm ?? 0.5);

  const alertCh4 = document.getElementById('alertCh4Val');
  if (alertCh4) alertCh4.textContent = `${ch4.toFixed(2)}%`;

  const hudCh4 = document.getElementById('hudCh4Val');
  if (hudCh4) hudCh4.textContent = `${ch4.toFixed(2)}%`;
  const hudO2 = document.getElementById('hudO2Val');
  if (hudO2) {
    hudO2.textContent = `${o2.toFixed(1)}%`;
    hudO2.style.fill = o2 < 19.5 ? '#ffb800' : '#00ff9d';
  }
  const hudCo = document.getElementById('hudCoVal');
  if (hudCo) hudCo.textContent = `${Math.round(co)}p`;
  const hudTemp = document.getElementById('hudTempVal');
  if (hudTemp) hudTemp.textContent = `${Math.round(temp)}°C`;

  const sidebarDht = document.getElementById('sidebarDhtVal');
  if (sidebarDht) sidebarDht.textContent = `${temp.toFixed(1)}°C | ${Math.round(hum)}% RH`;

  // Analytics gauges
  updateGauge('anCh4Val', 'anCh4Bar', `${ch4.toFixed(2)} %`, (ch4 / 5.0) * 100);
  updateGauge('anO2Val', 'anO2Bar', `${o2.toFixed(1)} %`, (o2 / 21.0) * 100);
  updateGauge('anCoVal', 'anCoBar', `${Math.round(co)} ppm`, (co / 60.0) * 100);
  updateGauge('anH2sVal', 'anH2sBar', `${h2s.toFixed(1)} ppm`, (h2s / 10.0) * 100);
  updateGauge('anCo2Val', 'anCo2Bar', `${co2.toFixed(2)} %`, (co2 / 3.0) * 100);
  updateGauge('anNo2Val', 'anNo2Bar', `${no2.toFixed(1)} ppm`, (no2 / 5.0) * 100);

  // YOLOv8 Vision HUD
  const personCount = Number(vision.person_count ?? 0);
  const maxConf = Math.round((Number(vision.max_confidence ?? 0)) * 100);
  const detBadge = document.getElementById('detectionCountBadge');
  if (detBadge) detBadge.textContent = `DETECTION: ${personCount}`;

  const statusVal = document.getElementById('yoloStatusVal');
  const statusDot = document.getElementById('yoloStatusDot');
  const confVal = document.getElementById('yoloConfVal');
  const locVal = document.getElementById('yoloLocationVal');

  if (statusVal) {
    statusVal.textContent = personCount > 0 ? 'Human Detected' : 'Scanning';
    statusVal.className = `t-val font-bold ${personCount > 0 ? 'red-text' : 'green-text'}`;
  }
  if (statusDot) {
    statusDot.className = `dot-bullet ${personCount > 0 ? 'red' : 'green'}`;
  }
  if (confVal) {
    confVal.textContent = personCount > 0 ? `${maxConf}%` : '--';
  }
  if (locVal) {
    locVal.textContent = vision.camera_connected ? `${vision.source} (${vision.fps || 0} FPS)` : 'Waiting Cam';
  }

  // Incident Log sync
  if (Array.isArray(state.incidents) && state.incidents.length > 0) {
    const timeline = document.getElementById('incidentLogTimeline');
    if (timeline) {
      timeline.innerHTML = state.incidents
        .map(
          (item) => `
          <div class="log-entry">
            <span class="log-time">${item.time}</span>
            <span class="log-badge ${item.level}">${String(item.level).toUpperCase()}</span>
            <span class="log-desc">${item.desc}</span>
          </div>
        `
        )
        .join('');
    }
  }

  // Re-render Analytics chart if Analytics view is visible
  const analyticsView = document.getElementById('viewAnalytics');
  if (analyticsView && !analyticsView.classList.contains('hidden')) {
    renderLstmChart();
  }
}

function updateGauge(valId, barId, text, pct) {
  const valEl = document.getElementById(valId);
  const barEl = document.getElementById(barId);
  if (valEl) valEl.textContent = text;
  if (barEl) barEl.style.width = `${Math.max(4, Math.min(100, pct)).toFixed(0)}%`;
}

function setWsStatus(text, cls) {
  setText('stWsState', text, cls);
}

function setText(id, text, cls) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text;
  if (cls) el.className = cls;
}

export async function sendRoverControl(steering = 0, throttle = 0, action = 'drive') {
  try {
    await fetch(`${backendUrl}/api/rover/control`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ steering, throttle, action }),
    });
  } catch {
    // Ignore when backend is offline in Demo Simulation mode
  }
}
