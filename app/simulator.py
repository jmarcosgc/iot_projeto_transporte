"""
Nível 1 – Sensor / Atuador (Agentes Virtuais BUS-02 e BUS-03):
Percorrem estritamente a rota circular P1 -> P2 -> ... -> P8 -> P1,
com velocidade coerente (~6.5 m/s ≈ 23 km/h) e parada exata nos pontos.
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
)
from .database import utc_now_iso


class SimulatedBusNode:
    def __init__(self, vehicle_id: str, stops: List[Dict[str, Any]], start_fraction: float = 0.0):
        self.vehicle_id = vehicle_id
        self.start_fraction = start_fraction
        v_info = next(v for v in DEFAULT_VEHICLES if v["id"] == vehicle_id)
        self.token = v_info["token"]

        self.stops = stops
        self.route: List[Tuple[float, float, Optional[str]]] = build_interpolated_route(stops, step_m=6.5)
        self.route_idx: int = int(len(self.route) * start_fraction) % max(1, len(self.route))

        self.base_speed_kmh: float = 23.4
        self.dwell_ticks_remaining: int = 0
        self.ring_buffer: Deque[Dict[str, Any]] = deque(maxlen=250)

        # Injeção de falhas controlada pelo Gestor
        self.fault_congestion: bool = False
        self.fault_breakdown: bool = False
        self.fault_forced_offline: bool = False
        self.local_filter_enabled: bool = True

        self.last_sent_pos: Tuple[float, float] = (0.0, 0.0)
        self.local_suppressed_count: int = 0

    def update_stops(self, stops: List[Dict[str, Any]]) -> None:
        """Reconstrói a rota em loop P1->P8->P1 e reposiciona o ônibus de forma limpa."""
        self.stops = stops
        self.route = build_interpolated_route(stops, step_m=6.5)
        self.route_idx = int(len(self.route) * self.start_fraction) % max(1, len(self.route))
        self.dwell_ticks_remaining = 0
        self.ring_buffer.clear()

    def step(self) -> Dict[str, Any]:
        """Avança 1 segundo de simulação estritamente para frente no loop P1 -> P8 -> P1."""
        if not self.route:
            return {}

        lat, lon, _ = self.route[self.route_idx]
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
                advance = 1 if random.random() < 0.30 else 0
            else:
                speed_kmh = random.uniform(20.0, 26.0)
                advance = 1

            self.route_idx = (self.route_idx + advance) % len(self.route)
            lat, lon, stop_tag = self.route[self.route_idx]
            status = "EM_MOVIMENTO"

            # Só aciona parada quando chega exatamente no vértice do ponto na ordem da rota
            if advance > 0 and stop_tag is not None:
                self.dwell_ticks_remaining = max(0, TEMPO_PARADA_PONTO_SEG - 1)
                status = "EM_PONTO"
                speed_kmh = 0.0

        # Ruído leve de GNSS (~1.2 m) sem tirar o ônibus da linha
        noisy_lat = lat + random.gauss(0.0, 0.000010)
        noisy_lon = lon + random.gauss(0.0, 0.000010)

        return {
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
