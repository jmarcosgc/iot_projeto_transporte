"""
Nível 3 – Borda (2 Gateways Distribuídos: BORDA-NORTE e BORDA-SUL):
- Validação estrutural e autenticação por token do nó;
- Geofencing local nos pontos de embarque do setor;
- Filtragem orientada a eventos (suprime telemetria redundante para economizar banda);
- Banco SQLite embarcado (edge_norte.db / edge_sul.db) para Store-and-Forward
  quando o enlace Northbound (Borda -> Central) sofre interrupção.
"""

import json
import os
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .config import DATA_DIR, DEFAULT_VEHICLES, haversine_m
from .database import utc_now_iso

VALID_TOKENS = {v["id"]: v["token"] for v in DEFAULT_VEHICLES}


class EdgeGatewayNode:
    def __init__(self, gateway_id: str, stops: List[Dict[str, Any]], rules_provider: Callable[[], Dict[str, float]]):
        self.gateway_id = gateway_id
        self.stops = stops
        self.rules_provider = rules_provider
        self.online_northbound: bool = True  # Pode ser derrubado pelo gestor (Cenário 3)

        self.db_path = os.path.join(DATA_DIR, f"{gateway_id.lower().replace('-', '_')}.db")
        self._lock = threading.Lock()
        self._init_edge_db()

        # Estado local de filtragem e geofencing por veículo
        self.last_forwarded: Dict[str, Dict[str, Any]] = {}
        self.vehicle_in_stop: Dict[str, Optional[str]] = {}

        # Métricas de redução de tráfego na borda
        self.packets_received: int = 0
        self.packets_forwarded: int = 0
        self.packets_suppressed: int = 0
        self.packets_buffered_offline: int = 0
        self.packets_flushed_from_buffer: int = 0

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_edge_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pending_sync (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def update_stops(self, stops: List[Dict[str, Any]]) -> None:
        self.stops = stops

    def _buffer_locally(self, item: Dict[str, Any]) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO pending_sync (created_at, payload_json) VALUES (?, ?)",
                    (utc_now_iso(), json.dumps(item, ensure_ascii=False)),
                )
                conn.commit()
                self.packets_buffered_offline += 1
            finally:
                conn.close()

    def get_buffer_size(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                return int(conn.execute("SELECT COUNT(*) FROM pending_sync").fetchone()[0])
            finally:
                conn.close()

    def flush_buffer(self) -> List[Dict[str, Any]]:
        """Retira todos os registros pendentes em ordem cronológica para ressincronização."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, payload_json FROM pending_sync ORDER BY id ASC"
                ).fetchall()
                if not rows:
                    return []
                items = []
                ids = []
                for r in rows:
                    ids.append(r["id"])
                    obj = json.loads(r["payload_json"])
                    obj["ressincronizado"] = True
                    if "telemetry" in obj and isinstance(obj["telemetry"], dict):
                        obj["telemetry"]["ressincronizado"] = True
                    items.append(obj)
                conn.execute(
                    f"DELETE FROM pending_sync WHERE id IN ({','.join('?' for _ in ids)})",
                    ids,
                )
                conn.commit()
                self.packets_flushed_from_buffer += len(items)
                return items
            finally:
                conn.close()

    def process_incoming(self, packet: Dict[str, Any]) -> Dict[str, Any]:
        """
        Processa pacote recebido do Nível 2:
        1) Autentica token (segurança Nível 3);
        2) Avalia geofencing local;
        3) Aplica filtragem orientada a eventos;
        4) Encaminha ao núcleo central ou armazena em SQLite local se Northbound estiver offline.
        """
        vid = packet.get("id_veiculo", "")
        token = packet.get("token")
        if token != VALID_TOKENS.get(vid):
            return {"accepted": False, "reason": "AUTH_FAILED", "forward": [], "edge_events": []}

        self.packets_received += 1
        rules = self.rules_provider()
        min_dist = rules.get("filtro_borda_dist_m", 6.0)
        max_silence = rules.get("filtro_borda_max_silencio_seg", 10.0)

        lat = float(packet["lat"])
        lon = float(packet["lon"])
        vel = float(packet.get("velocidade_kmh", 0.0))
        status = packet.get("status_movimento", "EM_MOVIMENTO")
        is_critical = packet.get("qos", 0) == 1 or bool(packet.get("evento_direto"))
        now_epoch = time.time()

        # 1) Geofencing local nos pontos do campus
        edge_events: List[Dict[str, Any]] = []
        current_stop = None
        for st in self.stops:
            if haversine_m(lat, lon, st["lat"], st["lon"]) <= st.get("geofence_radius_m", 32):
                current_stop = st["id"]
                break

        prev_stop = self.vehicle_in_stop.get(vid)
        if current_stop != prev_stop:
            self.vehicle_in_stop[vid] = current_stop
            if current_stop is not None:
                stop_obj = next((s for s in self.stops if s["id"] == current_stop), None)
                stop_name = stop_obj["nome"] if stop_obj else current_stop
                edge_events.append(
                    {
                        "id_evento": f"GEO-IN-{vid}-{current_stop}-{int(now_epoch)}",
                        "timestamp_utc": packet.get("timestamp_utc", utc_now_iso()),
                        "id_veiculo": vid,
                        "tipo_evento": "CHEGADA_PONTO",
                        "criticidade": "INFORMATIVO",
                        "descricao": f"{vid} chegou ao ponto {stop_name} (geofencing {self.gateway_id}).",
                        "stop_id": current_stop,
                        "qos": 1,
                        "origin_epoch": packet.get("origin_epoch", now_epoch),
                    }
                )
            elif prev_stop is not None:
                edge_events.append(
                    {
                        "id_evento": f"GEO-OUT-{vid}-{prev_stop}-{int(now_epoch)}",
                        "timestamp_utc": packet.get("timestamp_utc", utc_now_iso()),
                        "id_veiculo": vid,
                        "tipo_evento": "SAIDA_PONTO",
                        "criticidade": "INFORMATIVO",
                        "descricao": f"{vid} deixou o ponto {prev_stop} ({self.gateway_id}).",
                        "stop_id": prev_stop,
                        "qos": 0,
                        "origin_epoch": packet.get("origin_epoch", now_epoch),
                    }
                )

        # 2) Filtragem orientada a eventos na borda (suprime redundância)
        should_forward = is_critical or bool(edge_events) or bool(packet.get("ressincronizado"))
        last = self.last_forwarded.get(vid)
        if not should_forward:
            if last is None:
                should_forward = True
            else:
                moved_m = haversine_m(lat, lon, last["lat"], last["lon"])
                elapsed = now_epoch - last["epoch"]
                status_changed = status != last["status"]
                if moved_m >= min_dist or elapsed >= max_silence or status_changed:
                    should_forward = True

        if not should_forward:
            self.packets_suppressed += 1
            return {"accepted": True, "suppressed": True, "forward": [], "edge_events": []}

        self.last_forwarded[vid] = {"lat": lat, "lon": lon, "status": status, "epoch": now_epoch}
        enriched = dict(packet)
        enriched["setor_borda"] = self.gateway_id
        enriched["ponto_atual"] = current_stop

        # 3) Store-and-Forward se link Northbound estiver offline
        if not self.online_northbound:
            self._buffer_locally({"telemetry": enriched, "edge_events": edge_events})
            return {"accepted": True, "buffered_offline": True, "forward": [], "edge_events": []}

        self.packets_forwarded += 1
        return {
            "accepted": True,
            "buffered_offline": False,
            "forward": [enriched],
            "edge_events": edge_events,
        }

    def get_status(self) -> Dict[str, Any]:
        reduction = 0.0
        if self.packets_received > 0:
            reduction = round((self.packets_suppressed / self.packets_received) * 100.0, 1)
        return {
            "gateway_id": self.gateway_id,
            "online_northbound": self.online_northbound,
            "buffer_sqlite_pendente": self.get_buffer_size(),
            "recebidos": self.packets_received,
            "encaminhados": self.packets_forwarded,
            "suprimidos_filtro": self.packets_suppressed,
            "reducao_trafego_percent": reduction,
            "total_ressincronizados": self.packets_flushed_from_buffer,
        }
