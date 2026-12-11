"""
Nível 6 – Aplicação / Exibição e Orquestração do Protótipo Híbrido:
- Serve o Painel Web (Passageiro, Gestor/Métricas e Motorista) em /
- Serve a Interface do Celular Real (Nó BUS-01 via Wi-Fi) em /mobile
- Integra os 6 níveis IoT-OSRM em tempo real via FastAPI + WebSockets.
"""

import asyncio
import json
import os
import socket
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .analytics import AnalyticsEngine
from .channel_sim import WirelessChannelSimulator
from .config import (
    CAMPUS_CENTER,
    DEFAULT_VEHICLES,
    EDGE_GATEWAYS,
    SHADOW_ZONES,
    compute_dynamic_layout,
    load_stops,
    save_stops,
)
from .database import CentralStorage, utc_now_iso
from .edge_gateway import EdgeGatewayNode
from .simulator import SimulatedBusNode

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


# ==============================================================================
# ORQUESTRADOR CENTRAL DOS 6 NÍVEIS IoT-OSRM
# ==============================================================================
class IoTOrchestrator:
    def __init__(self):
        self.stops = load_stops()
        self.campus_center, self.gateways, self.shadow_zones = compute_dynamic_layout(self.stops)
        self.storage = CentralStorage()
        self.storage.sync_stops(self.stops)

        self.channel = WirelessChannelSimulator(self.gateways, self.shadow_zones)
        self.edges: Dict[str, EdgeGatewayNode] = {
            gw_id: EdgeGatewayNode(gw_id, self.stops, lambda: self.storage.rules)
            for gw_id in EDGE_GATEWAYS
        }
        self.analytics = AnalyticsEngine(self.storage, self.stops)

        # 2 ônibus simulados (BUS-01 fica reservado para o celular real!)
        self.sim_nodes: Dict[str, SimulatedBusNode] = {
            "BUS-02": SimulatedBusNode("BUS-02", self.stops, start_fraction=0.12),
            "BUS-03": SimulatedBusNode("BUS-03", self.stops, start_fraction=0.58),
        }

        self.dashboard_clients: Set[WebSocket] = set()
        self.mobile_clients: Dict[str, WebSocket] = {}
        self.mobile_node_info: Dict[str, Any] = {
            "connected": False,
            "mode": "Aguardando conexão do celular...",
            "buffer_local": 0,
            "local_suppressed": 0,
        }

    async def broadcast_dashboard(self, payload: Dict[str, Any]) -> None:
        if not self.dashboard_clients:
            return
        msg = json.dumps(payload, ensure_ascii=False)
        dead = []
        for ws in list(self.dashboard_clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.dashboard_clients.discard(ws)

    async def send_to_mobile(self, vehicle_id: str, payload: Dict[str, Any]) -> bool:
        ws = self.mobile_clients.get(vehicle_id)
        if not ws:
            return False
        try:
            await ws.send_text(json.dumps(payload, ensure_ascii=False))
            return True
        except Exception:
            self.mobile_clients.pop(vehicle_id, None)
            return False

    async def ingest_packet(
        self,
        packet: Dict[str, Any],
        preferred_link: str = "AUTO",
        force_drop: bool = False,
    ) -> Dict[str, Any]:
        """Executa o fluxo Bottom-Up completo: Nível 1 -> Nível 2 -> Nível 3 -> Nível 4/5 -> Nível 6."""
        qos = int(packet.get("qos", 0))
        tx = self.channel.transmit(
            lat=float(packet["lat"]),
            lon=float(packet["lon"]),
            qos=qos,
            preferred_link=preferred_link,
            force_drop=force_drop,
        )
        if not tx["delivered"]:
            return {"delivered": False, "tx": tx}

        gw_id = tx["gateway_id"]
        packet["canal"] = tx["canal"]
        packet["rssi_dbm"] = tx["rssi_dbm"]
        edge_res = self.edges[gw_id].process_incoming(packet)

        if not edge_res.get("accepted"):
            return {"delivered": False, "reason": edge_res.get("reason")}

        if edge_res.get("buffered_offline"):
            self.analytics.recovery_expected += 1
            return {"delivered": True, "buffered_at_edge": gw_id}

        if edge_res.get("suppressed"):
            return {"delivered": True, "suppressed_at_edge": gw_id}

        new_events = []
        for fwd in edge_res["forward"]:
            res = self.analytics.process_record(
                fwd,
                edge_res["edge_events"],
                channel_latency_ms=tx["latencia_enlace_ms"],
            )
            new_events.extend(res.get("new_events", []))

        # Se evento crítico envolve o celular real, dispara atuação downlink no celular (RF1.4)
        for ev in new_events:
            if ev["id_veiculo"] == "BUS-01" and ev["criticidade"] in ("OPERACIONAL", "EMERGENCIAL"):
                await self.send_to_mobile(
                    "BUS-01",
                    {
                        "type": "ALERTA_MOTORISTA",
                        "criticidade": ev["criticidade"],
                        "mensagem": ev["descricao"],
                    },
                )

        return {"delivered": True, "events": new_events, "tx": tx}

    async def toggle_edge_link(self, gateway_id: str, online: bool) -> Dict[str, Any]:
        edge = self.edges[gateway_id]
        edge.online_northbound = online
        synced_count = 0

        if online:
            buffered = edge.flush_buffer()
            for item in buffered:
                res = self.analytics.process_record(item["telemetry"], item.get("edge_events", []), 10.0)
                synced_count += 1
            ev = {
                "id_evento": f"EDGE-UP-{gateway_id}-{int(time.time())}",
                "timestamp_utc": utc_now_iso(),
                "id_veiculo": gateway_id,
                "tipo_evento": "BORDA_RESSINCRONIZADA",
                "criticidade": "INFORMATIVO",
                "descricao": f"Enlace de {gateway_id} restabelecido. {synced_count} registros ressincronizados do SQLite local sem perdas.",
                "latencia_ms": 12.0,
                "qos": 1,
            }
            self.storage.save_event(ev)
        else:
            ev = {
                "id_evento": f"EDGE-DOWN-{gateway_id}-{int(time.time())}",
                "timestamp_utc": utc_now_iso(),
                "id_veiculo": gateway_id,
                "tipo_evento": "BORDA_OFFLINE",
                "criticidade": "OPERACIONAL",
                "descricao": f"Enlace externo de {gateway_id} interrompido – modo Store-and-Forward (SQLite local) ativado.",
                "latencia_ms": 10.0,
                "qos": 1,
            }
            self.storage.save_event(ev)

        await self.push_full_snapshot()
        return {"gateway_id": gateway_id, "online": online, "synced_count": synced_count}

    def get_full_snapshot(self) -> Dict[str, Any]:
        edge_stats = {gw_id: gw.get_status() for gw_id, gw in self.edges.items()}
        total_rec = sum(e["recebidos"] for e in edge_stats.values())
        total_sup = sum(e["suprimidos_filtro"] for e in edge_stats.values())
        global_reduction = round((total_sup / total_rec) * 100.0, 1) if total_rec > 0 else 0.0

        sim_faults = {
            vid: {
                "congestion": n.fault_congestion,
                "breakdown": n.fault_breakdown,
                "forced_offline": n.fault_forced_offline,
                "buffer_local": len(n.ring_buffer),
            }
            for vid, n in self.sim_nodes.items()
        }

        return {
            "type": "SNAPSHOT",
            "timestamp_utc": utc_now_iso(),
            "campus_center": self.campus_center,
            "stops": self.stops,
            "gateways": self.gateways,
            "shadow_zones": self.shadow_zones,
            "vehicles_meta": DEFAULT_VEHICLES,
            "vehicles": self.storage.get_live_states(),
            "events": self.storage.get_recent_events(35),
            "rules": self.storage.rules,
            "mobile_node": self.mobile_node_info,
            "sim_faults": sim_faults,
            "metrics": {
                "conectividade": self.channel.get_metrics(),
                "borda": edge_stats,
                "reducao_trafego_global_percent": global_reduction,
                "analitica": self.analytics.get_metrics(),
                "banco_dados": self.storage.get_db_counts(),
            },
            "lan_info": {
                "ip": get_local_ip(),
                "mobile_path": "/mobile",
            },
        }

    async def push_full_snapshot(self) -> None:
        await self.broadcast_dashboard(self.get_full_snapshot())

    async def simulation_loop(self) -> None:
        """Loop contínuo (1 Hz) para os agentes virtuais BUS-02 e BUS-03 + verificação de heartbeats."""
        while True:
            try:
                for vid, node in self.sim_nodes.items():
                    pkt = node.step()
                    if not pkt:
                        continue

                    # Se nó estiver em modo offline forçado, retém no buffer circular (Nível 1)
                    if node.fault_forced_offline:
                        node.ring_buffer.append(pkt)
                        self.analytics.recovery_expected += 1
                        continue

                    # Se tinha dados no buffer circular do nó, descarrega primeiro em ordem cronológica
                    while node.ring_buffer:
                        old_pkt = node.ring_buffer.popleft()
                        old_pkt["ressincronizado"] = True
                        res = await self.ingest_packet(old_pkt, preferred_link="AUTO")
                        if not res.get("delivered"):
                            node.ring_buffer.appendleft(old_pkt)
                            break

                    res = await self.ingest_packet(pkt, preferred_link="AUTO")
                    if not res.get("delivered"):
                        # Falha de enlace sem fio -> retém no buffer circular do nó (RF1.5)
                        node.ring_buffer.append(pkt)
                        self.analytics.recovery_expected += 1

                self.analytics.check_heartbeats()
                await self.push_full_snapshot()
            except Exception as exc:
                print(f"[SIM-LOOP ERROR] {exc}")
            await asyncio.sleep(1.0)


orch = IoTOrchestrator()


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(orch.simulation_loop())
    yield
    task.cancel()


app = FastAPI(
    title="Protótipo IoT – Transporte Interno Universitário (IFNMG Januária)",
    version="1.0.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ==============================================================================
# ROTAS HTML (Nível 6)
# ==============================================================================
@app.get("/")
async def index_page():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/mobile")
async def mobile_page():
    return FileResponse(os.path.join(STATIC_DIR, "mobile_node.html"))


# ==============================================================================
# API REST (Estado, Injeção de Falhas, Regras e Calibração do Mapa IFNMG)
# ==============================================================================
@app.get("/api/state")
async def get_state():
    return JSONResponse(orch.get_full_snapshot())


class FaultPayload(BaseModel):
    vehicle_id: str
    fault: str  # congestion | breakdown | forced_offline
    active: bool


@app.post("/api/simulate/fault")
async def set_vehicle_fault(payload: FaultPayload):
    node = orch.sim_nodes.get(payload.vehicle_id)
    if not node:
        return JSONResponse({"error": "Veículo simulado não encontrado"}, status_code=404)

    if payload.fault == "congestion":
        node.fault_congestion = payload.active
    elif payload.fault == "breakdown":
        node.fault_breakdown = payload.active
        if payload.active:
            pkt = node.step()
            pkt["qos"] = 1
            pkt["evento_direto"] = {
                "tipo": "INDISPONIBILIDADE_VEICULO",
                "criticidade": "EMERGENCIAL",
                "descricao": f"Pane/indisponibilidade simulada em {payload.vehicle_id} (prioridade QoS 1).",
            }
            await orch.ingest_packet(pkt, preferred_link="AUTO")
    elif payload.fault == "forced_offline":
        node.fault_forced_offline = payload.active

    await orch.push_full_snapshot()
    return {"ok": True}


class EdgeTogglePayload(BaseModel):
    gateway_id: str
    online: bool


@app.post("/api/simulate/edge")
async def toggle_edge(payload: EdgeTogglePayload):
    if payload.gateway_id not in orch.edges:
        return JSONResponse({"error": "Gateway inválido"}, status_code=404)
    return await orch.toggle_edge_link(payload.gateway_id, payload.online)


class ChannelConfigPayload(BaseModel):
    interference_percent: float
    shadow_zones_enabled: bool


@app.post("/api/simulate/channel")
async def config_channel(payload: ChannelConfigPayload):
    orch.channel.interference_level = max(0.0, min(0.8, payload.interference_percent / 100.0))
    orch.channel.shadow_zones_enabled = payload.shadow_zones_enabled
    await orch.push_full_snapshot()
    return {"ok": True}


class DriverAlertPayload(BaseModel):
    vehicle_id: str
    mensagem: str
    criticidade: str = "OPERACIONAL"


@app.post("/api/driver/notify")
async def notify_driver(payload: DriverAlertPayload):
    sent = await orch.send_to_mobile(
        payload.vehicle_id,
        {
            "type": "ALERTA_MOTORISTA",
            "criticidade": payload.criticidade,
            "mensagem": payload.mensagem,
        },
    )
    ev = {
        "id_evento": f"MGR-MSG-{payload.vehicle_id}-{int(time.time())}",
        "timestamp_utc": utc_now_iso(),
        "id_veiculo": payload.vehicle_id,
        "tipo_evento": "AVISO_GESTAO",
        "criticidade": payload.criticidade,
        "descricao": f"Gestão enviou aviso para {payload.vehicle_id}: {payload.mensagem}",
        "latencia_ms": 20.0,
        "qos": 1,
    }
    orch.storage.save_event(ev)
    await orch.push_full_snapshot()
    return {"ok": True, "delivered_to_mobile": sent}


@app.post("/api/config/rules")
async def update_rules(rules: Dict[str, float]):
    updated = orch.storage.update_rules(rules)
    await orch.push_full_snapshot()
    return {"ok": True, "rules": updated}


@app.post("/api/config/stops")
async def update_stops(stops: List[Dict[str, Any]]):
    if len(stops) < 3:
        return JSONResponse({"error": "Mínimo de 3 pontos necessários"}, status_code=400)
    save_stops(stops)
    orch.stops = stops
    orch.campus_center, orch.gateways, orch.shadow_zones = compute_dynamic_layout(stops)
    orch.channel.update_infrastructure(orch.gateways, orch.shadow_zones)
    orch.storage.sync_stops(stops)
    orch.analytics.update_stops(stops)
    for e in orch.edges.values():
        e.update_stops(stops)
    for n in orch.sim_nodes.values():
        n.update_stops(stops)
    for vid in list(orch.mobile_clients.keys()):
        await orch.send_to_mobile(
            vid,
            {
                "type": "INIT_CONFIG",
                "vehicle_id": vid,
                "stops": stops,
                "campus_center": orch.campus_center,
            },
        )
    await orch.push_full_snapshot()
    return {"ok": True, "stops": stops}


@app.post("/api/ingest/mobile")
async def ingest_mobile_http(payload: Dict[str, Any]):
    """Fallback HTTP para envio unitário ou em lote (flush de buffer do celular)."""
    packets = payload.get("batch") if isinstance(payload.get("batch"), list) else [payload]
    results = []
    for pkt in packets:
        pkt.setdefault("id_veiculo", "BUS-01")
        pkt.setdefault("token", "tok-bus-01-ifnmg")
        pkt.setdefault("id_origem_msg", f"MOB-{uuid.uuid4().hex[:8]}")
        pkt.setdefault("timestamp_utc", utc_now_iso())
        pkt.setdefault("origin_epoch", time.time())
        pkt["fonte"] = "CELULAR_REAL"
        if pkt.get("ressincronizado"):
            orch.analytics.recovery_expected += 1
        res = await orch.ingest_packet(pkt, preferred_link="WIFI_REAL")
        results.append(res)
    await orch.push_full_snapshot()
    return {"ok": True, "processed": len(results)}


# ==============================================================================
# WEBSOCKETS (Nível 6 Dashboard & Nível 1/2 Celular Real)
# ==============================================================================
@app.websocket("/ws/dashboard")
async def ws_dashboard(websocket: WebSocket):
    await websocket.accept()
    orch.dashboard_clients.add(websocket)
    try:
        await websocket.send_text(json.dumps(orch.get_full_snapshot(), ensure_ascii=False))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        orch.dashboard_clients.discard(websocket)
    except Exception:
        orch.dashboard_clients.discard(websocket)


@app.websocket("/ws/mobile/{vehicle_id}")
async def ws_mobile_node(websocket: WebSocket, vehicle_id: str):
    await websocket.accept()
    orch.mobile_clients[vehicle_id] = websocket
    orch.mobile_node_info["connected"] = True
    orch.mobile_node_info["mode"] = "Conectado via Wi-Fi"

    # Envia configuração inicial (rota do IFNMG) ao celular
    await websocket.send_text(
        json.dumps(
            {
                "type": "INIT_CONFIG",
                "vehicle_id": vehicle_id,
                "stops": orch.stops,
                "campus_center": orch.campus_center,
            },
            ensure_ascii=False,
        )
    )
    await orch.push_full_snapshot()

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            msg_type = data.get("type", "TELEMETRY")

            if msg_type == "STATUS_META":
                orch.mobile_node_info.update(
                    {
                        "connected": True,
                        "mode": data.get("mode", "Wi-Fi"),
                        "buffer_local": data.get("buffer_local", 0),
                        "local_suppressed": data.get("local_suppressed", 0),
                    }
                )
                continue

            if msg_type == "BATCH_FLUSH":
                batch = data.get("packets", [])
                for pkt in batch:
                    pkt["ressincronizado"] = True
                    pkt["fonte"] = "CELULAR_REAL"
                    orch.analytics.recovery_expected += 1
                    await orch.ingest_packet(pkt, preferred_link="WIFI_REAL")
                await websocket.send_text(
                    json.dumps({"type": "ACK_FLUSH", "count": len(batch)}, ensure_ascii=False)
                )
                await orch.push_full_snapshot()
                continue

            # Telemetria ou evento unitário vindo do celular real
            data.setdefault("id_veiculo", vehicle_id)
            data.setdefault("token", "tok-bus-01-ifnmg")
            data.setdefault("id_origem_msg", f"MOB-{uuid.uuid4().hex[:8]}")
            data.setdefault("timestamp_utc", utc_now_iso())
            data["origin_epoch"] = time.time()
            data["fonte"] = "CELULAR_REAL"

            orch.mobile_node_info["mode"] = data.get("modo_operacao", "Wi-Fi Real")
            orch.mobile_node_info["buffer_local"] = data.get("buffer_local", 0)
            orch.mobile_node_info["local_suppressed"] = data.get("local_suppressed", 0)

            res = await orch.ingest_packet(data, preferred_link="WIFI_REAL")
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "ACK",
                        "id_origem_msg": data["id_origem_msg"],
                        "delivered": res.get("delivered", False),
                        "gateway": res.get("tx", {}).get("gateway_id", ""),
                        "rssi_dbm": res.get("tx", {}).get("rssi_dbm", 0),
                        "suppressed": res.get("suppressed_at_edge") is not None,
                    },
                    ensure_ascii=False,
                )
            )
            await orch.push_full_snapshot()
    except WebSocketDisconnect:
        orch.mobile_clients.pop(vehicle_id, None)
        orch.mobile_node_info["connected"] = False
        orch.mobile_node_info["mode"] = "Desconectado"
        await orch.push_full_snapshot()
    except Exception:
        orch.mobile_clients.pop(vehicle_id, None)
        orch.mobile_node_info["connected"] = False
        await orch.push_full_snapshot()
