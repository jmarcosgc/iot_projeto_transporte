"""
Nível 2 – Conectividade (Emulador de Canal Sem Fio Híbrido):
Modela LoRaWAN (AU915 MHz) e Wi-Fi (IEEE 802.11) com atenuação por distância
(Log-Distance), zonas de sombra, interferência injetável, diferenciação de
QoS (QoS 0 rotina vs. QoS 1 eventos críticos com retry) e cálculo de PDR.
"""

import math
import random
from typing import Any, Dict, Tuple

from .config import EDGE_GATEWAYS, SHADOW_ZONES, haversine_m


class WirelessChannelSimulator:
    def __init__(self, gateways=None, shadow_zones=None):
        self.gateways = gateways if gateways is not None else EDGE_GATEWAYS
        self.shadow_zones = shadow_zones if shadow_zones is not None else SHADOW_ZONES
        self.interference_level: float = 0.0  # 0.0 a 0.8 (controlável pelo gestor)
        self.shadow_zones_enabled: bool = True

        # Métricas de conectividade (PDR)
        self.total_tx_attempts: int = 0
        self.total_tx_delivered: int = 0
        self.total_tx_dropped: int = 0
        self.qos1_retries: int = 0

    def update_infrastructure(self, gateways, shadow_zones) -> None:
        self.gateways = gateways
        self.shadow_zones = shadow_zones

    def select_edge_gateway(self, lat: float, lon: float) -> Tuple[str, float]:
        best_id = "BORDA-NORTE"
        best_dist = float("inf")
        for gw_id, gw in self.gateways.items():
            d = haversine_m(lat, lon, gw["lat"], gw["lon"])
            if d < best_dist:
                best_dist = d
                best_id = gw_id
        return best_id, best_dist

    def _in_shadow_zone(self, lat: float, lon: float) -> Tuple[bool, float]:
        if not self.shadow_zones_enabled:
            return False, 0.0
        for z in self.shadow_zones:
            if haversine_m(lat, lon, z["lat"], z["lon"]) <= z["radius_m"]:
                return True, z["loss_rate"]
        return False, 0.0

    def transmit(
        self,
        lat: float,
        lon: float,
        qos: int = 0,
        preferred_link: str = "LoRaWAN",
        force_drop: bool = False,
    ) -> Dict[str, Any]:
        """
        Simula transmissão sem fio de um pacote (Nível 1 -> Nível 3).
        QoS 1 aplica até 3 tentativas com exponential backoff para eventos críticos.
        """
        gw_id, dist_m = self.select_edge_gateway(lat, lon)
        in_shadow, shadow_loss = self._in_shadow_zone(lat, lon)

        # Se estiver perto do gateway (< 160m) e não for forçado LoRa, usa Wi-Fi oportunístico
        canal = preferred_link
        if preferred_link == "AUTO":
            canal = "Wi-Fi (802.11)" if dist_m <= 220.0 else "LoRaWAN (AU915)"
        elif preferred_link == "WIFI_REAL":
            canal = "Wi-Fi Real (Celular)"

        # Modelo simplificado de atenuação Log-Distance para RSSI (dBm)
        d_eff = max(5.0, dist_m)
        path_loss = 22.0 * math.log10(d_eff)
        rssi_dbm = round(-42.0 - path_loss - (18.0 if in_shadow else 0.0) - self.interference_level * 15.0, 1)

        # Probabilidade de perda de pacote
        base_loss = 0.015 if "Wi-Fi" in canal else 0.025
        dist_penalty = min(0.20, max(0.0, (dist_m - 600.0) / 3000.0))
        loss_prob = min(0.98, base_loss + dist_penalty + self.interference_level + (shadow_loss if in_shadow else 0.0))
        if force_drop:
            loss_prob = 1.0

        # Latência simulada do enlace sem fio (ms)
        base_lat = 28.0 if "Wi-Fi" in canal else 145.0
        jitter = random.uniform(-8.0, 35.0)
        latency_ms = max(12.0, base_lat + jitter + (95.0 if in_shadow else 0.0))

        # Transmissão com suporte a QoS 0 e QoS 1
        max_attempts = 1 if qos == 0 else 3
        delivered = False
        attempts = 0
        total_latency = 0.0

        for attempt in range(max_attempts):
            attempts += 1
            self.total_tx_attempts += 1
            # Em QoS 1 sem force_drop, backoff reduz colisões na retransmissão
            eff_loss = loss_prob if attempt == 0 else max(0.05, loss_prob * (0.55 if not force_drop else 1.0))
            total_latency += latency_ms * (1.0 + 0.35 * attempt)

            if random.random() >= eff_loss:
                delivered = True
                self.total_tx_delivered += 1
                break
            else:
                self.total_tx_dropped += 1
                if qos == 1 and attempt < max_attempts - 1:
                    self.qos1_retries += 1

        return {
            "delivered": delivered,
            "gateway_id": gw_id,
            "distancia_gw_m": round(dist_m, 1),
            "canal": canal,
            "rssi_dbm": rssi_dbm,
            "latencia_enlace_ms": round(total_latency, 1),
            "tentativas": attempts,
            "em_zona_sombra": in_shadow,
            "qos": qos,
        }

    def get_metrics(self) -> Dict[str, Any]:
        pdr = 100.0
        if self.total_tx_attempts > 0:
            pdr = round((self.total_tx_delivered / self.total_tx_attempts) * 100.0, 1)
        return {
            "pdr_percent": pdr,
            "pacotes_tentados": self.total_tx_attempts,
            "pacotes_entregues": self.total_tx_delivered,
            "pacotes_perdidos": self.total_tx_dropped,
            "retransmissoes_qos1": self.qos1_retries,
            "interferencia_nivel": round(self.interference_level * 100),
            "zonas_sombra_ativas": self.shadow_zones_enabled,
        }
