// JS Puro – Painel Web (Passageiro, Gestor e Motorista) – IFNMG Campus Januária

let map, osmLayer, satLayer;
let usingSatellite = true;
let calibrationMode = false;
let draftStops = [];
let latestSnapshot = null;

const vehicleMarkers = {};
const stopMarkers = {};
const gatewayMarkers = {};
const shadowCircles = {};
let routeCasing = null;
let routePolyline = null;
let ws = null;

function initMap() {
  map = L.map("map", { zoomControl: true }).setView([-15.4892, -44.3628], 15);

  satLayer = L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    { maxZoom: 19, attribution: "Imagens: Esri World Imagery" }
  );
  osmLayer = L.tileLayer(
    "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: "&copy; OpenStreetMap" }
  );

  satLayer.addTo(map);
}

function makeBusIcon(color, label, stale) {
  const bg = stale ? "#b42318" : color;
  return L.divIcon({
    className: "custom-bus-icon",
    html: `<div class="map-bus-marker" style="background:${bg};">${label}</div>`,
    iconSize: [58, 22],
    iconAnchor: [29, 11],
  });
}

function makeStopIcon(id) {
  return L.divIcon({
    className: "custom-stop-icon",
    html: `<div class="map-stop-marker">${id}</div>`,
    iconSize: [22, 22],
    iconAnchor: [11, 11],
  });
}

function makeGatewayIcon(id) {
  const shortLabel = id.replace("BORDA-", "GW ");
  return L.divIcon({
    className: "gw-icon",
    html: `<div class="map-gw-marker"><span class="map-gw-dot"></span>${shortLabel}</div>`,
    iconSize: [74, 20],
    iconAnchor: [37, 10],
  });
}

function getRouteStyles() {
  if (usingSatellite) {
    // Em satélite: contorno grafite escuro + traço branco nítido
    return {
      casing: { color: "#18181b", weight: 6, opacity: 0.72 },
      line: { color: "#ffffff", weight: 3, opacity: 0.95 },
    };
  }
  // Em mapa de ruas (OSM): contorno branco + verde institucional IFNMG
  return {
    casing: { color: "#ffffff", weight: 6, opacity: 0.9 },
    line: { color: "#1b5e36", weight: 3.5, opacity: 0.92 },
  };
}

function redrawRouteLine(stops) {
  const coords = stops.map((s) => [s.lat, s.lon]);
  if (coords.length > 2) coords.push(coords[0]);
  const styles = getRouteStyles();

  if (routeCasing && routePolyline) {
    routeCasing.setLatLngs(coords);
    routeCasing.setStyle(styles.casing);
    routePolyline.setLatLngs(coords);
    routePolyline.setStyle(styles.line);
  } else {
    routeCasing = L.polyline(coords, styles.casing).addTo(map);
    routePolyline = L.polyline(coords, styles.line).addTo(map);
  }
}

function renderStaticLayers(snap) {
  const latlngs = [];
  snap.stops.forEach((s) => {
    latlngs.push([s.lat, s.lon]);
    const stopId = s.id;
    if (!stopMarkers[stopId]) {
      const m = L.marker([s.lat, s.lon], {
        icon: makeStopIcon(stopId),
        draggable: calibrationMode,
      }).addTo(map);
      m.bindPopup(`<strong>${s.nome}</strong><br>Setor: ${s.setor}`);
      m.on("dragend", () => {
        const pos = m.getLatLng();
        const target = draftStops.find((item) => item.id === stopId);
        if (target) {
          target.lat = Number(pos.lat.toFixed(6));
          target.lon = Number(pos.lng.toFixed(6));
          redrawRouteLine(draftStops);
        }
      });
      stopMarkers[stopId] = m;
    } else if (!calibrationMode) {
      stopMarkers[stopId].setLatLng([s.lat, s.lon]);
    }
  });

  if (latlngs.length > 0 && !calibrationMode) {
    redrawRouteLine(snap.stops);
  }

  Object.values(snap.gateways).forEach((gw) => {
    if (!gatewayMarkers[gw.id]) {
      gatewayMarkers[gw.id] = L.marker([gw.lat, gw.lon], { icon: makeGatewayIcon(gw.id) })
        .addTo(map)
        .bindPopup(`<strong>${gw.nome}</strong><br>Gateway de Borda (Nível 3)`);
    } else {
      gatewayMarkers[gw.id].setLatLng([gw.lat, gw.lon]);
    }
  });

  snap.shadow_zones.forEach((z) => {
    if (!shadowCircles[z.id]) {
      shadowCircles[z.id] = L.circle([z.lat, z.lon], {
        radius: z.radius_m,
        color: "#b42318",
        weight: 1.5,
        dashArray: "5, 5",
        fillColor: "#b42318",
        fillOpacity: 0.12,
      })
        .addTo(map)
        .bindPopup(`<strong>${z.nome}</strong><br>Perda simulada: ${Math.round(z.loss_rate * 100)}%`);
    } else {
      shadowCircles[z.id].setLatLng([z.lat, z.lon]);
      shadowCircles[z.id].setRadius(z.radius_m);
      shadowCircles[z.id].setPopupContent(`<strong>${z.nome}</strong><br>Perda simulada: ${Math.round(z.loss_rate * 100)}%`);
    }
  });
}

function updateVehiclesOnMap(snap) {
  const metaMap = {};
  snap.vehicles_meta.forEach((v) => (metaMap[v.id] = v));

  Object.entries(snap.vehicles).forEach(([keyId, v]) => {
    const vid = v.id_veiculo || v.id || keyId;
    const meta = metaMap[vid] || { cor: "#2563eb", nome: vid };
    const icon = makeBusIcon(meta.cor, vid, v.desatualizado);
    const paradaInfo =
      v.status_movimento === "EM_PONTO" && v.parada_restante_seg > 0
        ? ` (aguardando ${v.parada_restante_seg}s)`
        : "";
    const popupHtml = `
      <strong>${meta.nome}</strong><br>
      Status: <strong>${v.status_movimento}${paradaInfo}</strong><br>
      Velocidade: ${v.velocidade_kmh} km/h<br>
      Enlace: ${v.canal} (${v.rssi_dbm} dBm)<br>
      Borda: ${v.setor_borda}<br>
      Atualizado há ${v.idade_dados_seg}s
    `;
    if (!vehicleMarkers[vid]) {
      vehicleMarkers[vid] = L.marker([v.lat, v.lon], { icon, zIndexOffset: 500 })
        .addTo(map)
        .bindPopup(popupHtml);
    } else {
      vehicleMarkers[vid].setLatLng([v.lat, v.lon]);
      vehicleMarkers[vid].setIcon(icon);
      vehicleMarkers[vid].setPopupContent(popupHtml);
    }
  });
}

function renderPassengerPanel(snap) {
  const container = document.getElementById("passenger-vehicles");
  const metaMap = {};
  snap.vehicles_meta.forEach((v) => (metaMap[v.id] = v));

  const entries = Object.entries(snap.vehicles);
  if (entries.length === 0) {
    container.innerHTML = `<p class="muted-note">Aguardando sinal dos veículos...</p>`;
    return;
  }

  container.innerHTML = entries
    .map(([keyId, v]) => {
      const vid = v.id_veiculo || v.id || keyId;
      const meta = metaMap[vid] || { cor: "#2563eb", nome: vid };
      const staleBadge = v.desatualizado
        ? `<span class="badge emergencial">Desatualizado (${v.idade_dados_seg}s)</span>`
        : `<span class="badge ok">Ao vivo (${v.idade_dados_seg}s)</span>`;
      const paradaTxt =
        v.status_movimento === "EM_PONTO" && v.parada_restante_seg > 0
          ? ` (${v.parada_restante_seg}s)`
          : "";
      const etasHtml = (v.etas || [])
        .slice(0, 4)
        .map((e) => `<div class="eta-chip"><strong>${e.id_ponto}</strong><span>${e.eta_texto}</span></div>`)
        .join("");

      return `
        <div class="vehicle-item ${v.desatualizado ? "stale" : ""}" style="border-left-color:${v.desatualizado ? "#b42318" : meta.cor}">
          <div class="vehicle-head">
            <strong>${meta.nome}</strong>
            ${staleBadge}
          </div>
          <div class="vehicle-meta">
            ${v.status_movimento}${paradaTxt} • ${v.velocidade_kmh} km/h • ${v.canal}
          </div>
          <div class="eta-list">${etasHtml}</div>
        </div>
      `;
    })
    .join("");

  renderEventsList("passenger-events", snap.events.slice(0, 12));
}

function renderEventsList(elementId, events) {
  const el = document.getElementById(elementId);
  if (!events || events.length === 0) {
    el.innerHTML = `<p class="event-empty">Nenhum evento registrado até o momento.</p>`;
    return;
  }
  el.innerHTML = events
    .map((ev) => {
      const cls = ev.criticidade === "EMERGENCIAL" ? "emergencial" : ev.criticidade === "OPERACIONAL" ? "operacional" : "info";
      const latTxt = ev.latencia_ms ? ` • ${ev.latencia_ms} ms` : "";
      const timeStr = (ev.timestamp_utc || "").slice(11, 19);
      return `
        <div class="event-row ${ev.criticidade}">
          <div class="event-row-head">
            <span class="badge ${cls}">${ev.criticidade}</span>
            <span class="event-time">${timeStr} UTC • QoS ${ev.qos}${latTxt}</span>
          </div>
          <div>${ev.descricao}</div>
        </div>
      `;
    })
    .join("");
}

function renderManagerPanel(snap) {
  const m = snap.metrics;
  document.getElementById("m-pdr").textContent = `${m.conectividade.pdr_percent}%`;
  document.getElementById("m-pdr-sub").textContent = `${m.conectividade.pacotes_entregues} entregues / ${m.conectividade.pacotes_perdidos} perdidos`;

  document.getElementById("m-red").textContent = `${m.reducao_trafego_global_percent}%`;
  document.getElementById("m-lat").textContent = `${m.analitica.latencia_critica_media_ms} ms`;
  document.getElementById("m-mae").textContent = `${m.analitica.mae_eta_seg} s`;
  document.getElementById("m-rec-sub").textContent = `Recuperação pós-falha: ${m.analitica.taxa_integridade_recuperacao_percent}%`;

  const db = m.banco_dados;
  document.getElementById("m-db-stats").textContent =
    `BD Central (SQLite): ${db.telemetrias_persistidas} telemetrias • ${db.eventos_persistidos} eventos • ${db.registros_ressincronizados} ressincronizados • Ruídos GNSS filtrados: ${m.analitica.ruidos_gnss_filtrados}`;

  document.getElementById("mobile-conn-status").textContent = snap.mobile_node.connected ? "Conectado" : "Desconectado";
  document.getElementById("mobile-mode").textContent = snap.mobile_node.mode;
  document.getElementById("mobile-buf").textContent = snap.mobile_node.buffer_local;
  document.getElementById("mobile-sup").textContent = snap.mobile_node.local_suppressed;

  const port = window.location.port ? `:${window.location.port}` : "";
  const proto = window.location.protocol;
  document.getElementById("lan-url").textContent = `${proto}//${snap.lan_info.ip}${port}/mobile`;

  const bn = m.borda["BORDA-NORTE"];
  const bs = m.borda["BORDA-SUL"];
  const btnN = document.getElementById("btn-edge-norte");
  const btnS = document.getElementById("btn-edge-sul");
  btnN.textContent = `Borda Norte: ${bn.online_northbound ? "Online" : "Offline (SQLite)"}`;
  btnN.className = `btn small ${bn.online_northbound ? "ok" : "danger"}`;
  btnS.textContent = `Borda Sul: ${bs.online_northbound ? "Online" : "Offline (SQLite)"}`;
  btnS.className = `btn small ${bs.online_northbound ? "ok" : "danger"}`;
  document.getElementById("edge-buffers-info").textContent =
    `Buffer SQLite Norte: ${bn.buffer_sqlite_pendente} (ressinc: ${bn.total_ressincronizados}) • Buffer Sul: ${bs.buffer_sqlite_pendente} (ressinc: ${bs.total_ressincronizados})`;

  document.getElementById("interf-val").textContent = `${m.conectividade.interferencia_nivel}%`;
  const btnSh = document.getElementById("btn-shadow-toggle");
  btnSh.textContent = `Sombra: ${m.conectividade.zonas_sombra_ativas ? "ativa" : "desativada"}`;

  renderEventsList("manager-events", snap.events);
}

function renderDriverPanel(snap) {
  const bus = snap.vehicles["BUS-01"] || snap.vehicles["BUS-02"];
  if (!bus) return;
  document.getElementById("drv-speed").textContent = `${bus.velocidade_kmh} km/h`;
  document.getElementById("drv-next").textContent = bus.proximo_ponto
    ? `Próximo ponto: ${bus.proximo_ponto.nome_ponto} (${bus.proximo_ponto.eta_texto})`
    : "Próximo ponto: —";

  const urgent = snap.events.find(
    (e) => e.id_veiculo === bus.id_veiculo && (e.criticidade === "EMERGENCIAL" || e.criticidade === "OPERACIONAL")
  );
  const box = document.getElementById("drv-alert");
  if (urgent) {
    box.textContent = `[${urgent.criticidade}] ${urgent.descricao}`;
    box.className = "driver-alert-box urgent";
  } else {
    box.textContent = "Operação normal. Nenhum aviso pendente.";
    box.className = "driver-alert-box";
  }
}

function connectWebSocket() {
  const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${wsProto}//${window.location.host}/ws/dashboard`);

  ws.onopen = () => {
    document.getElementById("ws-dot").className = "dot online";
    document.getElementById("ws-status").textContent = "Tempo real";
  };

  ws.onclose = () => {
    document.getElementById("ws-dot").className = "dot offline";
    document.getElementById("ws-status").textContent = "Reconectando...";
    setTimeout(connectWebSocket, 2000);
  };

  ws.onmessage = (evt) => {
    const snap = JSON.parse(evt.data);
    if (snap.type !== "SNAPSHOT") return;
    latestSnapshot = snap;
    renderStaticLayers(snap);
    updateVehiclesOnMap(snap);
    renderPassengerPanel(snap);
    renderManagerPanel(snap);
    renderDriverPanel(snap);
  };
}

async function toggleFault(vid, fault) {
  if (!latestSnapshot) return;
  const cur = latestSnapshot.sim_faults[vid]?.[fault] || false;
  await fetch("/api/simulate/fault", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ vehicle_id: vid, fault, active: !cur }),
  });
}
window.toggleFault = toggleFault;

function setupUIHandlers() {
  document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.tab;
      ["passageiro", "gestor", "motorista"].forEach((t) => {
        document.getElementById(`panel-${t}`).classList.toggle("hidden", t !== target);
      });
      document.getElementById("btn-calibrate").classList.toggle("hidden", target !== "gestor");
    });
  });

  const btnLayer = document.getElementById("btn-layer");
  btnLayer.addEventListener("click", () => {
    if (usingSatellite) {
      map.removeLayer(satLayer);
      osmLayer.addTo(map);
      btnLayer.textContent = "Imagem de satélite";
    } else {
      map.removeLayer(osmLayer);
      satLayer.addTo(map);
      btnLayer.textContent = "Mapa de ruas";
    }
    usingSatellite = !usingSatellite;
    if (latestSnapshot) redrawRouteLine(latestSnapshot.stops);
  });

  document.getElementById("btn-center").addEventListener("click", () => {
    const c = latestSnapshot?.campus_center || [-15.4892, -44.3628];
    map.setView(c, 15);
  });

  document.getElementById("btn-calibrate").addEventListener("click", () => {
    if (!latestSnapshot) return;
    calibrationMode = !calibrationMode;
    document.getElementById("calib-hint").classList.toggle("hidden", !calibrationMode);
    document.getElementById("btn-save-stops").classList.toggle("hidden", !calibrationMode);

    if (calibrationMode) {
      // Cria uma cópia isolada dos pontos para não ser sobrescrita pelo WebSocket (1 Hz)
      draftStops = latestSnapshot.stops.map((s) => ({ ...s }));
      Object.values(stopMarkers).forEach((m) => m.dragging.enable());
    } else {
      // Cancelou calibração: restaura posições originais
      draftStops = [];
      latestSnapshot.stops.forEach((s) => {
        if (stopMarkers[s.id]) {
          stopMarkers[s.id].setLatLng([s.lat, s.lon]);
          stopMarkers[s.id].dragging.disable();
        }
      });
      redrawRouteLine(latestSnapshot.stops);
    }
  });

  document.getElementById("btn-save-stops").addEventListener("click", async () => {
    if (!latestSnapshot || draftStops.length === 0) return;

    // Garante leitura direta da posição atual de cada marcador no mapa
    const updatedStops = draftStops.map((s) => {
      const m = stopMarkers[s.id];
      if (m) {
        const pos = m.getLatLng();
        return {
          ...s,
          lat: Number(pos.lat.toFixed(6)),
          lon: Number(pos.lng.toFixed(6)),
        };
      }
      return s;
    });

    const resp = await fetch("/api/config/stops", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updatedStops),
    });

    if (!resp.ok) {
      alert("Erro ao salvar os pontos no servidor.");
      return;
    }

    latestSnapshot.stops = updatedStops;
    draftStops = [];
    calibrationMode = false;
    document.getElementById("calib-hint").classList.add("hidden");
    document.getElementById("btn-save-stops").classList.add("hidden");
    Object.values(stopMarkers).forEach((m) => m.dragging.disable());
    redrawRouteLine(updatedStops);
    alert("Pontos da rota urbana de Januária salvos em data/januaria_route.json.");
  });

  document.getElementById("btn-edge-norte").addEventListener("click", async () => {
    if (!latestSnapshot) return;
    const isOnline = latestSnapshot.metrics.borda["BORDA-NORTE"].online_northbound;
    await fetch("/api/simulate/edge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ gateway_id: "BORDA-NORTE", online: !isOnline }),
    });
  });

  document.getElementById("btn-edge-sul").addEventListener("click", async () => {
    if (!latestSnapshot) return;
    const isOnline = latestSnapshot.metrics.borda["BORDA-SUL"].online_northbound;
    await fetch("/api/simulate/edge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ gateway_id: "BORDA-SUL", online: !isOnline }),
    });
  });

  const slider = document.getElementById("interf-slider");
  slider.addEventListener("change", async () => {
    const sh = latestSnapshot ? latestSnapshot.metrics.conectividade.zonas_sombra_ativas : true;
    await fetch("/api/simulate/channel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ interference_percent: Number(slider.value), shadow_zones_enabled: sh }),
    });
  });

  document.getElementById("btn-shadow-toggle").addEventListener("click", async () => {
    if (!latestSnapshot) return;
    const sh = latestSnapshot.metrics.conectividade.zonas_sombra_ativas;
    await fetch("/api/simulate/channel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ interference_percent: Number(slider.value), shadow_zones_enabled: !sh }),
    });
  });

  document.getElementById("btn-send-driver").addEventListener("click", async () => {
    const input = document.getElementById("mgr-msg-input");
    const msg = input.value.trim();
    if (!msg) return;
    await fetch("/api/driver/notify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ vehicle_id: "BUS-01", mensagem: msg, criticidade: "OPERACIONAL" }),
    });
    input.value = "";
  });

  document.getElementById("btn-drv-panic").addEventListener("click", async () => {
    const bus = latestSnapshot?.vehicles["BUS-01"] || { lat: -15.4892, lon: -44.3628 };
    await fetch("/api/ingest/mobile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id_veiculo: "BUS-01",
        lat: bus.lat,
        lon: bus.lon,
        velocidade_kmh: 0,
        status_movimento: "INDISPONIVEL",
        qos: 1,
        evento_direto: {
          tipo: "EMERGENCIA_MOTORISTA",
          criticidade: "EMERGENCIAL",
          descricao: "Motorista de BUS-01 acionou alerta emergencial (QoS 1).",
        },
      }),
    });
  });
}

window.addEventListener("DOMContentLoaded", () => {
  initMap();
  setupUIHandlers();
  connectWebSocket();
});
