"""
Nível 1 – Sensor / Atuador (Agentes Virtuais BUS-02 e BUS-03):
Emulam microcontroladores ESP32 + GNSS NEO-6M + IMU MPU-6050 percorrendo
a rota urbana de Januária – MG, com ruído leve de GPS, parada configurável
nos pontos (TEMPO_PARADA_PONTO_SEG), filtragem local e buffer circular.
"""

import random
import time
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple

from .config import (
    DEFAULT_VEHICLES,
    TEMPO_PARADA_PONTO_SEG,
    build_interpolated_route,
    haversine_m,
)
from .database import utc_now_iso


class SimulatedBusNode:
    def __init__(self, vehicle_id: str, stops: List[Dict[str, Any]], start_fraction: float = 0.0):
        self.vehicle_id = vehicle_id
        v_info = next(v for v in DEFAULT_VEHICLES if v["id"] == vehicle_id)
        self.token = v_info["token"]

        self.stops = stops
        self.route: List[Tuple[float, float]] = build_interpolated_route(stops, step_m=10.0)
        self.route_idx: int = int(len(self.route) * start_fraction) % max(1, len(self.route))

        self.base_speed_kmh: float = 24.0
        self.dwell_ticks_remaining: int = 0
        self.last_dwelled_stop_id: Optional[str] = None
        self.ring_buffer: Deque[Dict[str, Any]] = deque(maxlen=250)

        # Injeção de falhas controlada pelo Gestor
        self.fault_congestion: bool = False
        self.fault_breakdown: bool = False
        self.fault_forced_offline: bool = False
        self.local_filter_enabled: bool = True

        self.last_sent_pos: Tuple[float, float] = (0.0, 0.0)
        self.local_suppressed_count: int = 0

    def update_stops(self, stops: List[Dict[str, Any]]) -> None:
        self.stops = stops
        self.route = build_interpolated_route(stops, step_m=10.0)
        self.route_idx = self.route_idx % max(1, len(self.route))
        self.last_dwelled_stop_id = None

    def step(self) -> Dict[str, Any]:
        """Avança 1 segundo de simulação e retorna o pacote de telemetria gerado no Nível 1."""
        if not self.route:
            return {}

        lat, lon = self.route[self.route_idx]
        evento_direto = None

        if self.fault_breakdown:
            speed_kmh = 0.0
            status = "INDISPONIVEL"
        elif self.dwell_ticks_remaining > 0:
            self.dwell_ticks_remaining -= 1
            speed_kmh = 0.0
            status = "EM_PONTO"
        else:
            if self.fault_congestion:
                speed_kmh = random.uniform(3.0, 5.8)
                advance = 1 if random.random() < 0.35 else 0
            else:
                speed_kmh = random.uniform(18.0, 28.0)
                advance = 1
            self.route_idx = (self.route_idx + advance) % len(self.route)
            lat, lon = self.route[self.route_idx]
            status = "EM_MOVIMENTO"

            # Libera o bloqueio do ponto anterior assim que se afasta mais de 25 metros
            if self.last_dwelled_stop_id is not None:
                prev_stop = next((s for s in self.stops if s["id"] == self.last_dwelled_stop_id), None)
                if prev_stop is None or haversine_m(lat, lon, prev_stop["lat"], prev_stop["lon"]) > 25.0:
                    self.last_dwelled_stop_id = None

            # Verifica chegada em ponto para embarque/desembarque (TEMPO_PARADA_PONTO_SEG = 60s)
            for s in self.stops:
                if s["id"] != self.last_dwelled_stop_id and haversine_m(lat, lon, s["lat"], s["lon"]) <= 14.0:
                    # 1 tick atual + (TEMPO_PARADA_PONTO_SEG - 1) ticks seguintes = 60 segundos exatos
                    self.dwell_ticks_remaining = max(0, TEMPO_PARADA_PONTO_SEG - 1)
                    self.last_dwelled_stop_id = s["id"]
                    status = "EM_PONTO"
                    speed_kmh = 0.0
                    break

        # Ruído gaussiano realista de GNSS (~1.5 metros)
        noisy_lat = lat + random.gauss(0.0, 0.000012)
        noisy_lon = lon + random.gauss(0.0, 0.000012)

        packet = {
            "id_veiculo": self.vehicle_id,
            "token": self.token,
            "id_origem_msg": f"{self.vehicle_id}-{uuid.uuid4().hex[:8]}",
            "timestamp_utc": utc_now_iso(),
            "origin_epoch": time.time(),
            "lat": round(noisy_lat, 6),
            "lon": round(noisy_lon, 6),
            "velocidade_kmh": round(speed_kmh, 1),
            "status_movimento": status,
            "parada_restante_seg": self.dwell_ticks_remaining if status == "EM_PONTO" else 0,
            "qos": 1 if self.fault_breakdown else 0,
            "fonte": "SIMULADO",
            "evento_direto": evento_direto,
        }
        return packet
