/**
 * KAVACH - YOLOv8 AI Vision Controller
 * Manages demo bounding box fallback and live MJPEG stream switching from Raspberry Pi 5.
 */

let isLiveYolo = false;

export function initYoloVision() {
  const bbox = document.getElementById('minerBBox');
  const distanceEl = document.getElementById('minerDistance');
  const telemetryHud = document.getElementById('yoloTelemetryHud');

  let baseDistance = 42.6;

  setInterval(() => {
    if (isLiveYolo) return;
    const jitter = Math.random() * 0.2 - 0.1;
    const currentDist = (baseDistance + jitter).toFixed(1);
    if (distanceEl) {
      distanceEl.textContent = `${currentDist} m`;
    }
  }, 2500);

  if (bbox) {
    bbox.addEventListener('click', () => {
      bbox.style.transform = 'scale(1.02)';
      if (telemetryHud) {
        telemetryHud.style.borderColor = '#00ff9d';
        telemetryHud.style.boxShadow = '0 0 20px rgba(0, 255, 157, 0.4)';
      }
      setTimeout(() => {
        bbox.style.transform = '';
        if (telemetryHud) {
          telemetryHud.style.borderColor = 'var(--border-mid)';
          telemetryHud.style.boxShadow = '0 4px 14px rgba(0, 0, 0, 0.8)';
        }
      }, 1500);
    });
  }
}

export function setLiveYoloStream(enabled, baseUrl = '') {
  isLiveYolo = Boolean(enabled);
  const feedImg = document.getElementById('yoloFeedImg');
  const demoBbox = document.getElementById('minerBBox');

  if (isLiveYolo && baseUrl) {
    const url = `${baseUrl}/video/yolo.mjpg`;
    if (feedImg && feedImg.dataset.liveSrc !== url) {
      feedImg.dataset.liveSrc = url;
      feedImg.src = url;
    }
    if (demoBbox) demoBbox.style.display = 'none';
  } else {
    if (feedImg) {
      delete feedImg.dataset.liveSrc;
      feedImg.src = '/assets/trapped_miner.jpg';
    }
    if (demoBbox) demoBbox.style.display = 'block';
  }
}
