"""
Nível 5 – Abstração (Motor Analítico, Filtro GNSS, Estimador ETA e Motor CEP):
- Descarta leituras de GPS fisicamente incompatíveis (ruído/salto);
- Calcula previsão de chegada (ETA) suavizada por Média Móvel Exponencial (EMA);
- Mede MAE (Erro Médio Absoluto em segundos) quando o veículo chega a um ponto;
- Avalia regras CEP em 3 níveis: INFORMATIVO, OPERACIONAL e EMERGENCIAL.
"""

import time
from typing import Any, Dict, List, Optional, Tuple

from .config import haversine_m
from .database import CentralStorage, utc_now_iso


class AnalyticsEngine:
    def __init__(self, storage: CentralStorage, stops: List[Dict[str, Any]]):
        self.storage = storage
        self.stops = stops

        self.ema_speed_kmh: Dict[str, float] = {}
        self.last_valid_pos: Dict[str, Dict[str, Any]] = {}
        self.latest_live_epoch: Dict[str, float] = {}
        self.gnss_reject_streak: Dict[str, int] = {}
        self.stopped_outside_since: Dict[str, Optional[float]] = {}
        self.last_alert_epoch: Dict[Tuple[str, str], float] = {}

        # Rastreamento de ETA previsto vs. real para cálculo de MAE
        self.pending_eta_predictions: Dict[Tuple[str, str], float] = {}  # (vid, stop_id) -> predicted_arrival_epoch
        self.mae_errors_sec: List[float] = []
        self.critical_latencies_ms: List[float] = []
        self.gnss_noise_filtered: int = 0
        self.recovery_expected: int = 0
        self.recovery_synced: int = 0

    def update_stops(self, stops: List[Dict[str, Any]]) -> None:
        self.stops = stops
        self.last_valid_pos.clear()
        self.latest_live_epoch.clear()
        self.gnss_reject_streak.clear()
        self.pending_eta_predictions.clear()
        self.stopped_outside_since.clear()

    def _can_emit_alert(self, vid: str, tipo: str, cooldown_seg: float = 18.0) -> bool:
        now = time.time()
        key = (vid, tipo)
        prev = self.last_alert_epoch.get(key, 0.0)
        if now - prev >= cooldown_seg:
            self.last_alert_epoch[key] = now
            return True
        return False

    def _find_nearest_stop_index(self, lat: float, lon: float) -> int:
        best_idx = 0
        best_d = float("inf")
        for idx, s in enumerate(self.stops):
            d = haversine_m(lat, lon, s["lat"], s["lon"])
            if d < best_d:
                best_d = d
                best_idx = idx
        return best_idx

    def _compute_etas(self, vid: str, lat: float, lon: float, speed_kmh: float) -> List[Dict[str, Any]]:
        """Calcula ETA para os próximos pontos da rota circular do IFNMG."""
        # Suavização EMA da velocidade (mínimo 8 km/h para estimativa realista quando momentaneamente parado)
        prev_ema = self.ema_speed_kmh.get(vid, 18.0)
        if speed_kmh >= 3.0:
            ema = 0.35 * speed_kmh + 0.65 * prev_ema
            self.ema_speed_kmh[vid] = ema
        else:
            ema = prev_ema

        eff_speed_mps = max(2.2, ema / 3.6)
        n = len(self.stops)
        if n == 0:
            return []

        nearest_idx = self._find_nearest_stop_index(lat, lon)
        etas: List[Dict[str, Any]] = []
        accum_dist = haversine_m(lat, lon, self.stops[nearest_idx]["lat"], self.stops[nearest_idx]["lon"])
        now = time.time()

        for offset in range(n):
            idx = (nearest_idx + offset) % n
            stop = self.stops[idx]
            if offset > 0:
                prev_s = self.stops[(nearest_idx + offset - 1) % n]
                accum_dist += haversine_m(prev_s["lat"], prev_s["lon"], stop["lat"], stop["lon"])

            eta_sec = int(round(accum_dist / eff_speed_mps))
            # Registra previsão para o próximo ponto (para calcular MAE na chegada)
            if offset in (0, 1) and eta_sec > 8:
                key = (vid, stop["id"])
                if key not in self.pending_eta_predictions:
                    self.pending_eta_predictions[key] = now + eta_sec

            etas.append(
                {
                    "id_ponto": stop["id"],
                    "nome_ponto": stop["nome"],
                    "distancia_m": round(accum_dist, 1),
                    "eta_seg": eta_sec,
                    "eta_texto": f"{eta_sec // 60}m {eta_sec % 60:02d}s" if eta_sec >= 60 else f"{eta_sec}s",
                }
            )
        return etas

    def process_record(
        self,
        telemetry: Dict[str, Any],
        edge_events: List[Dict[str, Any]],
        channel_latency_ms: float = 0.0,
    ) -> Dict[str, Any]:
        """Executa Nível 5 + persiste no Nível 4 e retorna novos eventos gerados."""
        vid = telemetry["id_veiculo"]
        lat = float(telemetry["lat"])
        lon = float(telemetry["lon"])
        vel = float(telemetry.get("velocidade_kmh", 0.0))
        status = telemetry.get("status_movimento", "EM_MOVIMENTO")
        ponto_atual = telemetry.get("ponto_atual")
        now = time.time()
        rules = self.storage.rules

        is_resync = bool(telemetry.get("ressincronizado"))
        pkt_epoch = float(telemetry.get("origin_epoch", now))

        # 1) Filtro de ruído / salto impossível de GNSS (RF5.5)
        prev = self.last_valid_pos.get(vid)
        bypass_gnss_filter = (
            is_resync
            or bool(telemetry.get("evento_direto"))
            or bool(telemetry.get("salto_manual"))
            or int(telemetry.get("qos", 0)) == 1
        )
        if prev is not None and not bypass_gnss_filter:
            dt = max(0.2, pkt_epoch - prev["epoch"])
            dist_jump = haversine_m(lat, lon, prev["lat"], prev["lon"])
            implied_kmh = (dist_jump / dt) * 3.6
            if implied_kmh > rules.get("vel_max_valida_kmh", 65.0) and dist_jump > 80.0:
                streak = self.gnss_reject_streak.get(vid, 0) + 1
                self.gnss_reject_streak[vid] = streak
                # Re-ancora se vierem 3 leituras seguidas na nova posição (ex.: mudança de rota)
                if streak < 3:
                    self.gnss_noise_filtered += 1
                    return {"filtered_gnss_noise": True, "new_events": []}

        self.gnss_reject_streak[vid] = 0
        if not is_resync:
            self.last_valid_pos[vid] = {"lat": lat, "lon": lon, "epoch": pkt_epoch}

        # 2) Persistência histórica idempotente (Nível 4)
        inserted = self.storage.save_telemetry(telemetry)
        if telemetry.get("ressincronizado") and inserted:
            self.recovery_synced += 1

        # 3) Eventos vindos da Borda (ex.: geofencing de chegada ao ponto)
        generated_events: List[Dict[str, Any]] = []
        for ev in edge_events:
            e2e_ms = round((now - ev.get("origin_epoch", now)) * 1000.0 + channel_latency_ms, 1)
            ev["latencia_ms"] = max(5.0, e2e_ms)
            if ev.get("tipo_evento") == "CHEGADA_PONTO":
                stop_id = ev.get("stop_id")
                pred_key = (vid, stop_id)
                if pred_key in self.pending_eta_predictions:
                    err = abs(now - self.pending_eta_predictions.pop(pred_key))
                    if err < 300:
                        self.mae_errors_sec.append(err)
                        if len(self.mae_errors_sec) > 50:
                            self.mae_errors_sec.pop(0)
            if self.storage.save_event(ev):
                generated_events.append(ev)

        # 4) Motor CEP – Regras de eventos operacionais e emergenciais (RF5.2, RF5.3)
        # 4a) Evento direto enviado pelo motorista / celular (ex: pane ou emergência QoS 1)
        direct_ev = telemetry.get("evento_direto")
        if direct_ev:
            e2e_ms = round((now - telemetry.get("origin_epoch", now)) * 1000.0 + channel_latency_ms, 1)
            e2e_ms = max(8.0, e2e_ms)
            self.critical_latencies_ms.append(e2e_ms)
            if len(self.critical_latencies_ms) > 40:
                self.critical_latencies_ms.pop(0)
            ev = {
                "id_evento": f"DIR-{vid}-{direct_ev['tipo']}-{int(now * 10)}",
                "timestamp_utc": telemetry.get("timestamp_utc", utc_now_iso()),
                "id_veiculo": vid,
                "tipo_evento": direct_ev["tipo"],
                "criticidade": direct_ev.get("criticidade", "EMERGENCIAL"),
                "descricao": direct_ev.get("descricao", f"Ocorrência sinalizada por {vid}."),
                "latencia_ms": e2e_ms,
                "qos": 1,
            }
            if self.storage.save_event(ev):
                generated_events.append(ev)

        # 4b) Congestionamento / velocidade baixa fora de ponto
        if status == "EM_MOVIMENTO" and ponto_atual is None and 0.5 < vel < rules.get("vel_congestionamento_kmh", 7.5):
            if self._can_emit_alert(vid, "CONGESTIONAMENTO", cooldown_seg=22.0):
                e2e_ms = round(max(12.0, channel_latency_ms + 18.0), 1)
                self.critical_latencies_ms.append(e2e_ms)
                ev = {
                    "id_evento": f"CONG-{vid}-{int(now)}",
                    "timestamp_utc": utc_now_iso(),
                    "id_veiculo": vid,
                    "tipo_evento": "CONGESTIONAMENTO",
                    "criticidade": "OPERACIONAL",
                    "descricao": f"{vid} com velocidade reduzida ({vel:.1f} km/h) fora de ponto – possível atraso/congestionamento.",
                    "latencia_ms": e2e_ms,
                    "qos": 1,
                }
                if self.storage.save_event(ev):
                    generated_events.append(ev)

        # 4c) Parada prolongada não programada fora de ponto de embarque
        if vel < 1.0 and ponto_atual is None and status != "EM_PONTO":
            if self.stopped_outside_since.get(vid) is None:
                self.stopped_outside_since[vid] = now
            else:
                stopped_dur = now - self.stopped_outside_since[vid]
                if stopped_dur >= rules.get("parada_anomala_seg", 18.0):
                    if self._can_emit_alert(vid, "PARADA_NAO_PROGRAMADA", cooldown_seg=30.0):
                        e2e_ms = round(max(12.0, channel_latency_ms + 15.0), 1)
                        self.critical_latencies_ms.append(e2e_ms)
                        ev = {
                            "id_evento": f"STOP-{vid}-{int(now)}",
                            "timestamp_utc": utc_now_iso(),
                            "id_veiculo": vid,
                            "tipo_evento": "PARADA_NAO_PROGRAMADA",
                            "criticidade": "EMERGENCIAL",
                            "descricao": f"{vid} parado fora de ponto há {int(stopped_dur)}s – verificar possível pane ou obstrução.",
                            "latencia_ms": e2e_ms,
                            "qos": 1,
                        }
                        if self.storage.save_event(ev):
                            generated_events.append(ev)
        else:
            self.stopped_outside_since[vid] = None

        # 5) Só atualiza posição AO VIVO no mapa se o pacote for mais recente que o atual
        # (evita que pacotes ressincronizados do buffer façam o ônibus andar para trás!)
        latest_ep = self.latest_live_epoch.get(vid, 0.0)
        if is_resync and pkt_epoch < latest_ep:
            return {"filtered_gnss_noise": False, "new_events": generated_events, "live_state": None}

        self.latest_live_epoch[vid] = max(latest_ep, pkt_epoch)
        etas = self._compute_etas(vid, lat, lon, vel)
        live_state = {
            "id": vid,
            "id_veiculo": vid,
            "parada_restante_seg": int(telemetry.get("parada_restante_seg", 0)),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "velocidade_kmh": round(vel, 1),
            "status_movimento": status,
            "setor_borda": telemetry.get("setor_borda", "BORDA-NORTE"),
            "canal": telemetry.get("canal", "LoRaWAN"),
            "rssi_dbm": telemetry.get("rssi_dbm", -80.0),
            "ponto_atual": ponto_atual,
            "proximo_ponto": etas[0] if etas else None,
            "etas": etas[:4],
            "timestamp_utc": telemetry.get("timestamp_utc", utc_now_iso()),
            "fonte": telemetry.get("fonte", "SIMULADO"),
        }
        self.storage.update_live_state(vid, live_state)

        return {"filtered_gnss_noise": False, "new_events": generated_events, "live_state": live_state}

    def check_heartbeats(self) -> List[Dict[str, Any]]:
        """Verifica perda prolongada de comunicação (heartbeat timeout)."""
        states = self.storage.get_live_states()
        alerts: List[Dict[str, Any]] = []
        now = time.time()
        for vid, st in states.items():
            if st.get("desatualizado"):
                if self._can_emit_alert(vid, "PERDA_COMUNICACAO", cooldown_seg=25.0):
                    ev = {
                        "id_evento": f"HB-{vid}-{int(now)}",
                        "timestamp_utc": utc_now_iso(),
                        "id_veiculo": vid,
                        "tipo_evento": "PERDA_COMUNICACAO",
                        "criticidade": "EMERGENCIAL",
                        "descricao": f"Perda de comunicação com {vid} há {st['idade_dados_seg']}s (possível zona de sombra ou falha).",
                        "latencia_ms": 15.0,
                        "qos": 1,
                    }
                    if self.storage.save_event(ev):
                        alerts.append(ev)
        return alerts

    def get_metrics(self) -> Dict[str, Any]:
        avg_lat = round(sum(self.critical_latencies_ms) / len(self.critical_latencies_ms), 1) if self.critical_latencies_ms else 0.0
        mae = round(sum(self.mae_errors_sec) / len(self.mae_errors_sec), 1) if self.mae_errors_sec else 0.0
        rec_rate = 100.0
        if self.recovery_expected > 0:
            rec_rate = round(min(100.0, (self.recovery_synced / self.recovery_expected) * 100.0), 1)
        return {
            "latencia_critica_media_ms": avg_lat,
            "mae_eta_seg": mae,
            "amostras_mae": len(self.mae_errors_sec),
            "ruidos_gnss_filtrados": self.gnss_noise_filtered,
            "taxa_integridade_recuperacao_percent": rec_rate,
        }
