// JS Puro – Nó Móvel Real (BUS-01) rodando no Celular via Wi-Fi

const VEHICLE_ID = "BUS-01";
const AUTH_TOKEN = "tok-bus-01-ifnmg";
const BUFFER_KEY = "ifnmg_iot_bus01_ring_buffer";

let ws = null;
let stops = [];
let routePoints = [];
let routeIdx = 0;

let mode = "CLASSROOM"; // CLASSROOM | GPS_REAL
let runningClassroom = false;
let classroomTimer = null;
let gpsWatchId = null;

let simOffline = false;
let currentSpeed = 22;
let currentLat = -15.4888;
let currentLon = -44.3608;

let sentCount = 0;
let ackCount = 0;
let localSuppressed = 0;
let lastTransmitted = null;

function loadBuffer() {
  try {
    return JSON.parse(localStorage.getItem(BUFFER_KEY) || "[]");
  } catch {
    return [];
  }
}

function saveBuffer(arr) {
  const trimmed = arr.slice(-200); // Ring buffer máximo de 200 pacotes
  localStorage.setItem(BUFFER_KEY, JSON.stringify(trimmed));
  document.getElementById("mob-buf-count").textContent = trimmed.length;
}

function haversineM(lat1, lon1, lat2, lon2) {
  const R = 6371000;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function buildRoute(stopList) {
  const pts = [];
  for (let i = 0; i < stopList.length; i++) {
    const a = stopList[i];
    const b = stopList[(i + 1) % stopList.length];
    const d = haversineM(a.lat, a.lon, b.lat, b.lon);
    const steps = Math.max(3, Math.floor(d / 10));
    for (let k = 0; k < steps; k++) {
      const t = k / steps;
      pts.push({
        lat: a.lat + (b.lat - a.lat) * t,
        lon: a.lon + (b.lon - a.lon) * t,
      });
    }
  }
  return pts;
}

function playSoftBeep() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.frequency.value = 880;
    gain.gain.value = 0.12;
    osc.start();
    setTimeout(() => { osc.stop(); ctx.close(); }, 220);
  } catch {}
}

function showDownlinkAlert(criticidade, msg) {
  const el = document.getElementById("mob-downlink-alert");
  el.textContent = `ALERTA [${criticidade}]: ${msg}`;
  el.classList.remove("hidden");
  if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
  playSoftBeep();
  setTimeout(() => el.classList.add("hidden"), 9000);
}

function connectWS() {
  const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${wsProto}//${window.location.host}/ws/mobile/${VEHICLE_ID}`);

  ws.onopen = () => {
    document.getElementById("mob-dot").className = "dot online";
    document.getElementById("mob-ws-text").textContent = "Wi-Fi Conectado";
    if (!simOffline) flushLocalBuffer();
  };

  ws.onclose = () => {
    document.getElementById("mob-dot").className = "dot offline";
    document.getElementById("mob-ws-text").textContent = "Offline (Buffer Ativo)";
    setTimeout(connectWS, 2000);
  };

  ws.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    if (msg.type === "INIT_CONFIG" && Array.isArray(msg.stops)) {
      stops = msg.stops;
      routePoints = buildRoute(stops);
      if (routePoints.length > 0) {
        currentLat = routePoints[0].lat;
        currentLon = routePoints[0].lon;
      }
    } else if (msg.type === "ACK") {
      if (msg.delivered) {
        ackCount++;
        document.getElementById("mob-ack").textContent = ackCount;
        document.getElementById("mob-gw").textContent = msg.gateway || "—";
        document.getElementById("mob-rssi").textContent = `${msg.rssi_dbm} dBm`;
      }
    } else if (msg.type === "ACK_FLUSH") {
      saveBuffer([]);
    } else if (msg.type === "ALERTA_MOTORISTA") {
      showDownlinkAlert(msg.criticidade, msg.mensagem);
    }
  };
}

function flushLocalBuffer() {
  const buf = loadBuffer();
  if (buf.length === 0) return;
  if (ws && ws.readyState === WebSocket.OPEN && !simOffline) {
    ws.send(JSON.stringify({ type: "BATCH_FLUSH", packets: buf }));
  }
}

function sendTelemetry(lat, lon, speedKmh, statusMov, qos = 0, directEvent = null, manualJump = false) {
  const filterOn = document.getElementById("chk-local-filter").checked;
  const now = Date.now();

  // Inteligência Local (Nível 1 - RF1.3): suprime envio redundante se parado sem mudança de estado
  if (filterOn && qos === 0 && !directEvent && lastTransmitted) {
    const moved = haversineM(lat, lon, lastTransmitted.lat, lastTransmitted.lon);
    const dt = (now - lastTransmitted.time) / 1000;
    if (moved < 3.0 && speedKmh < 1.0 && statusMov === lastTransmitted.status && dt < 9.0) {
      localSuppressed++;
      document.getElementById("mob-sup-count").textContent = localSuppressed;
      return;
    }
  }

  const pkt = {
    type: "TELEMETRY",
    id_veiculo: VEHICLE_ID,
    token: AUTH_TOKEN,
    id_origem_msg: `MOB-${Date.now()}-${Math.floor(Math.random() * 999)}`,
    timestamp_utc: new Date().toISOString(),
    lat: Number(lat.toFixed(6)),
    lon: Number(lon.toFixed(6)),
    velocidade_kmh: Number(speedKmh.toFixed(1)),
    status_movimento: statusMov,
    qos,
    evento_direto: directEvent,
    salto_manual: manualJump,
    modo_operacao: mode === "GPS_REAL" ? "GPS Real (Celular)" : "Sala de Aula (Wi-Fi Real)",
    buffer_local: loadBuffer().length,
    local_suppressed: localSuppressed,
  };

  document.getElementById("mob-coord").textContent = `${pkt.lat}, ${pkt.lon}`;
  lastTransmitted = { lat, lon, status: statusMov, time: now };

  // Se estiver offline (ou simulando zona de sombra), grava no Ring Buffer localStorage!
  if (simOffline || !ws || ws.readyState !== WebSocket.OPEN) {
    const buf = loadBuffer();
    buf.push(pkt);
    saveBuffer(buf);
    return;
  }

  // Se há pacotes acumulados no buffer, descarrega primeiro
  if (loadBuffer().length > 0) flushLocalBuffer();

  ws.send(JSON.stringify(pkt));
  sentCount++;
  document.getElementById("mob-sent").textContent = sentCount;
}

function stepClassroom() {
  if (!runningClassroom || routePoints.length === 0) return;
  if (currentSpeed >= 1) {
    const stepAdvance = currentSpeed < 8 ? (Math.random() < 0.4 ? 1 : 0) : 1;
    routeIdx = (routeIdx + stepAdvance) % routePoints.length;
  }
  const pt = routePoints[routeIdx];
  currentLat = pt.lat;
  currentLon = pt.lon;
  const st = currentSpeed < 1 ? "PARADO" : "EM_MOVIMENTO";
  sendTelemetry(currentLat, currentLon, currentSpeed, st, 0, null);
}

function setupMobileControls() {
  saveBuffer(loadBuffer());

  document.getElementById("op-mode").addEventListener("change", (e) => {
    mode = e.target.value;
    document.getElementById("classroom-controls").classList.toggle("hidden", mode !== "CLASSROOM");
    document.getElementById("gps-controls").classList.toggle("hidden", mode !== "GPS_REAL");
    if (mode !== "CLASSROOM" && runningClassroom) {
      runningClassroom = false;
      clearInterval(classroomTimer);
      document.getElementById("btn-start-stop").textContent = "Iniciar Percurso";
    }
  });

  const speedSlider = document.getElementById("speed-slider");
  speedSlider.addEventListener("input", () => {
    currentSpeed = Number(speedSlider.value);
    document.getElementById("speed-lbl").textContent = `${currentSpeed} km/h`;
  });

  document.getElementById("btn-start-stop").addEventListener("click", () => {
    runningClassroom = !runningClassroom;
    const btn = document.getElementById("btn-start-stop");
    if (runningClassroom) {
      btn.textContent = "Pausar Percurso";
      btn.className = "btn warn";
      stepClassroom();
      classroomTimer = setInterval(stepClassroom, 1200);
    } else {
      btn.textContent = "Iniciar Percurso";
      btn.className = "btn primary";
      clearInterval(classroomTimer);
    }
  });

  document.getElementById("btn-next-stop").addEventListener("click", () => {
    if (stops.length === 0 || routePoints.length === 0) return;
    const jump = Math.max(1, Math.floor(routePoints.length / stops.length));
    routeIdx = (routeIdx + jump) % routePoints.length;
    const pt = routePoints[routeIdx];
    currentLat = pt.lat;
    currentLon = pt.lon;
    sendTelemetry(currentLat, currentLon, currentSpeed, "EM_MOVIMENTO", 0, null, true);
  });

  document.getElementById("btn-sim-jam").addEventListener("click", () => {
    currentSpeed = 5;
    speedSlider.value = 5;
    document.getElementById("speed-lbl").textContent = "5 km/h";
  });

  document.getElementById("btn-sim-stop").addEventListener("click", () => {
    currentSpeed = 0;
    speedSlider.value = 0;
    document.getElementById("speed-lbl").textContent = "0 km/h";
    sendTelemetry(currentLat, currentLon, 0, "PARADO", 0, null);
  });

  // GPS Real do Celular
  document.getElementById("btn-gps-toggle").addEventListener("click", () => {
    const statusEl = document.getElementById("gps-status");
    if (gpsWatchId !== null) {
      navigator.geolocation.clearWatch(gpsWatchId);
      gpsWatchId = null;
      statusEl.textContent = "GPS parado.";
      document.getElementById("btn-gps-toggle").textContent = "Ativar Rastreamento GPS Real";
      return;
    }
    if (!navigator.geolocation) {
      statusEl.textContent = "Navegador não suporta Geolocalização.";
      return;
    }
    if (!window.isSecureContext) {
      statusEl.textContent = "Atenção: navegadores móveis bloqueiam GPS real em HTTP. Use HTTPS (veja o README) ou o Modo Sala de Aula.";
    }
    gpsWatchId = navigator.geolocation.watchPosition(
      (pos) => {
        currentLat = pos.coords.latitude;
        currentLon = pos.coords.longitude;
        const speedKmh = pos.coords.speed ? pos.coords.speed * 3.6 : 0;
        statusEl.textContent = `GPS ativo (precisão ~${Math.round(pos.coords.accuracy)} m).`;
        sendTelemetry(currentLat, currentLon, speedKmh, speedKmh > 1 ? "EM_MOVIMENTO" : "PARADO", 0, null);
      },
      (err) => {
        statusEl.textContent = `Erro GPS (${err.message}). Para testes internos, use o Modo Sala de Aula.`;
      },
      { enableHighAccuracy: true, maximumAge: 1000, timeout: 8000 }
    );
    document.getElementById("btn-gps-toggle").textContent = "Parar GPS Real";
  });

  // Zona de Sombra / Offline no Celular
  document.getElementById("btn-offline-sim").addEventListener("click", () => {
    simOffline = !simOffline;
    const btn = document.getElementById("btn-offline-sim");
    if (simOffline) {
      btn.textContent = "Reconectar e Ressincronizar";
      btn.className = "btn ok";
      document.getElementById("mob-ws-text").textContent = "Sombra Simulada (Buffer)";
      document.getElementById("mob-dot").className = "dot offline";
    } else {
      btn.textContent = "Simular Zona de Sombra (Offline)";
      btn.className = "btn warn";
      document.getElementById("mob-ws-text").textContent = "Wi-Fi Conectado";
      document.getElementById("mob-dot").className = "dot online";
      flushLocalBuffer();
    }
  });

  // Botão de Emergência QoS 1 direto no celular
  document.getElementById("btn-panic-mobile").addEventListener("click", () => {
    currentSpeed = 0;
    speedSlider.value = 0;
    document.getElementById("speed-lbl").textContent = "0 km/h";
    sendTelemetry(currentLat, currentLon, 0, "INDISPONIVEL", 1, {
      tipo: "EMERGENCIA_CELULAR_REAL",
      criticidade: "EMERGENCIAL",
      descricao: "Celular Real (BUS-01) disparou evento emergencial de pane/ocorrência (QoS 1).",
    });
  });
}

window.addEventListener("DOMContentLoaded", () => {
  setupMobileControls();
  connectWS();
});
