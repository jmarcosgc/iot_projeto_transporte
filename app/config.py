"""
Configurações do cenário urbano de Januária – MG, pontos de embarque (P1–P8),
tempo de parada nos pontos, zonas de sombra sem fio, gateways de borda e
regras parametrizáveis (CEP).
"""

import json
import math
import os
from typing import Any, Dict, List, Tuple

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)
ROUTE_FILE = os.path.join(DATA_DIR, "januaria_route.json")

# ==============================================================================
# TEMPO DE PARADA DOS VEÍCULOS SIMULADOS EM CADA PONTO (P1–P8)
# Altere este valor (em segundos) para mudar o tempo de parada:
#   60  = 1 minuto
#   30  = 30 segundos
#   120 = 2 minutos
# ==============================================================================
TEMPO_PARADA_PONTO_SEG: int = 15

# Centro urbano de Januária – MG
CAMPUS_CENTER = [-15.4892, -44.3628]

# 2 Gateways de Borda (Nível 3 – Setor Norte e Setor Sul de Januária)
EDGE_GATEWAYS = {
    "BORDA-NORTE": {
        "id": "BORDA-NORTE",
        "nome": "Gateway Borda – Setor Norte (Januária)",
        "lat": -15.4858,
        "lon": -44.3626,
        "coverage_radius_m": 1200,
    },
    "BORDA-SUL": {
        "id": "BORDA-SUL",
        "nome": "Gateway Borda – Setor Sul (Januária)",
        "lat": -15.4924,
        "lon": -44.3626,
        "coverage_radius_m": 1200,
    },
}

# 8 Pontos de embarque em rota circular dentro de Januária – MG
# (Podem ser arrastados e calibrados no mapa via "Gestor e Métricas -> Calibrar pontos")
DEFAULT_STOPS: List[Dict[str, Any]] = [
    {
        "id": "P1",
        "nome": "P1 – Praça Getúlio Vargas (Centro)",
        "lat": -15.4888,
        "lon": -44.3608,
        "setor": "BORDA-SUL",
        "geofence_radius_m": 38,
    },
    {
        "id": "P2",
        "nome": "P2 – Cais do Rio São Francisco",
        "lat": -15.4918,
        "lon": -44.3592,
        "setor": "BORDA-SUL",
        "geofence_radius_m": 38,
    },
    {
        "id": "P3",
        "nome": "P3 – Terminal Rodoviário",
        "lat": -15.4944,
        "lon": -44.3626,
        "setor": "BORDA-SUL",
        "geofence_radius_m": 40,
    },
    {
        "id": "P4",
        "nome": "P4 – Hospital Municipal",
        "lat": -15.4932,
        "lon": -44.3666,
        "setor": "BORDA-SUL",
        "geofence_radius_m": 38,
    },
    {
        "id": "P5",
        "nome": "P5 – Av. Cônego Ramiro Leite",
        "lat": -15.4895,
        "lon": -44.3680,
        "setor": "BORDA-NORTE",
        "geofence_radius_m": 38,
    },
    {
        "id": "P6",
        "nome": "P6 – Bairro São Vicente",
        "lat": -15.4854,
        "lon": -44.3665,
        "setor": "BORDA-NORTE",
        "geofence_radius_m": 38,
    },
    {
        "id": "P7",
        "nome": "P7 – Av. Marechal Deodoro (Norte)",
        "lat": -15.4838,
        "lon": -44.3624,
        "setor": "BORDA-NORTE",
        "geofence_radius_m": 38,
    },
    {
        "id": "P8",
        "nome": "P8 – Praça da Matriz / Comércio",
        "lat": -15.4860,
        "lon": -44.3598,
        "setor": "BORDA-NORTE",
        "geofence_radius_m": 38,
    },
]

# Zona de sombra sem fio (trecho urbano com maior obstrução entre P5 e P6)
SHADOW_ZONES: List[Dict[str, Any]] = [
    {
        "id": "ZONA-SOMBRA-1",
        "nome": "Zona de Sombra (Obstáculos Urbanos / Arborização)",
        "lat": -15.4874,
        "lon": -44.3672,
        "radius_m": 115,
        "loss_rate": 0.90,
    }
]

# Veículos da frota (1 nó híbrido real via celular + 2 agentes simulados)
# Edite o campo "nome" abaixo se quiser personalizar o rótulo de cada ônibus
DEFAULT_VEHICLES: List[Dict[str, Any]] = [
    {
        "id": "BUS-01",
        "nome": "Circular 01 – Centro (Celular Real)",
        "tipo": "MOBILE_REAL",
        "capacidade": 30,
        "token": "tok-bus-01-ifnmg",
        "cor": "#b45309",
    },
    {
        "id": "BUS-02",
        "nome": "Circular 02 – Rota Norte/Sul (Simulado)",
        "tipo": "SIMULADO",
        "capacidade": 30,
        "token": "tok-bus-02-ifnmg",
        "cor": "#2563eb",
    },
    {
        "id": "BUS-03",
        "nome": "Circular 03 – Expresso Urbano (Simulado)",
        "tipo": "SIMULADO",
        "capacidade": 30,
        "token": "tok-bus-03-ifnmg",
        "cor": "#1b5e36",
    },
]

# Regras CEP parametrizáveis pelo gestor (RNF5.2)
DEFAULT_RULES: Dict[str, float] = {
    "vel_max_valida_kmh": 65.0,       # Filtro GNSS (descarta saltos impossíveis)
    "vel_congestionamento_kmh": 7.5,  # Abaixo disso em movimento fora do ponto -> alerta operacional
    "parada_anomala_seg": 18.0,       # Parado fora de ponto por X seg -> alerta emergencial
    "heartbeat_timeout_seg": 15.0,    # Sem sinal há X seg -> dado desatualizado / alerta
    "atraso_eta_limiar_seg": 90.0,    # Atraso acima do esperado no trecho
    "filtro_borda_dist_m": 6.0,       # Deslocamento mínimo para repassar telemetria rotineira
    "filtro_borda_max_silencio_seg": 10.0,
}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distância geodésica aproximada em metros (WGS 84)."""
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def load_stops() -> List[Dict[str, Any]]:
    if os.path.exists(ROUTE_FILE):
        try:
            with open(ROUTE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and len(data) >= 3:
                    return data
        except Exception:
            pass
    return [dict(s) for s in DEFAULT_STOPS]


def save_stops(stops: List[Dict[str, Any]]) -> None:
    with open(ROUTE_FILE, "w", encoding="utf-8") as f:
        json.dump(stops, f, ensure_ascii=False, indent=2)


def compute_dynamic_layout(
    stops: List[Dict[str, Any]],
) -> Tuple[List[float], Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Reposiciona automaticamente o centro do mapa, os 2 gateways de borda e a
    zona de sombra vermelha exatamente sobre a rota atual (trecho P5 -> P6).
    """
    if not stops:
        return CAMPUS_CENTER, EDGE_GATEWAYS, SHADOW_ZONES

    avg_lat = round(sum(s["lat"] for s in stops) / len(stops), 6)
    avg_lon = round(sum(s["lon"] for s in stops) / len(stops), 6)
    center = [avg_lat, avg_lon]

    # Gateways no centroide da metade norte e da metade sul dos pontos atuais
    sorted_by_lat = sorted(stops, key=lambda s: s["lat"])
    mid = max(1, len(sorted_by_lat) // 2)
    south_stops = sorted_by_lat[:mid]
    north_stops = sorted_by_lat[mid:]

    gateways = {
        "BORDA-NORTE": {
            **EDGE_GATEWAYS["BORDA-NORTE"],
            "lat": round(sum(s["lat"] for s in north_stops) / len(north_stops), 6),
            "lon": round(sum(s["lon"] for s in north_stops) / len(north_stops), 6),
        },
        "BORDA-SUL": {
            **EDGE_GATEWAYS["BORDA-SUL"],
            "lat": round(sum(s["lat"] for s in south_stops) / len(south_stops), 6),
            "lon": round(sum(s["lon"] for s in south_stops) / len(south_stops), 6),
        },
    }

    # Zona de sombra sempre no ponto médio entre P5 e P6 (índices 4 e 5)
    # Se quiser em outro trecho, basta mudar idx_a (ex.: 0 = P1->P2, 2 = P3->P4)
    idx_a = 4 if len(stops) > 5 else len(stops) // 2
    idx_b = (idx_a + 1) % len(stops)
    sa, sb = stops[idx_a], stops[idx_b]
    seg_dist = haversine_m(sa["lat"], sa["lon"], sb["lat"], sb["lon"])
    shadow_radius = int(max(45, min(115, seg_dist * 0.28)))

    shadow_zones = [
        {
            **SHADOW_ZONES[0],
            "nome": f"Zona de Sombra (Trecho {sa['id']} → {sb['id']})",
            "lat": round((sa["lat"] + sb["lat"]) / 2.0, 6),
            "lon": round((sa["lon"] + sb["lon"]) / 2.0, 6),
            "radius_m": shadow_radius,
        }
    ]
    return center, gateways, shadow_zones


def build_interpolated_route(stops: List[Dict[str, Any]], step_m: float = 6.5) -> List[Tuple[float, float, Any]]:
    """
    Gera uma polilinha fechada em loop estrito P1 -> P2 -> ... -> P8 -> P1.
    Cada vértice retorna (lat, lon, stop_id_ou_None), marcando exatamente o
    ponto de parada sem risco de confundir pontos próximos.
    """
    points: List[Tuple[float, float, Any]] = []
    n = len(stops)
    for i in range(n):
        a = stops[i]
        b = stops[(i + 1) % n]
        dist = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
        steps = max(2, int(round(dist / step_m)))
        for k in range(steps):
            t = k / steps
            lat = a["lat"] + (b["lat"] - a["lat"]) * t
            lon = a["lon"] + (b["lon"] - a["lon"]) * t
            stop_tag = a["id"] if k == 0 else None
            points.append((lat, lon, stop_tag))
    return points
