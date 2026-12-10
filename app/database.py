"""
Nível 4 – Armazenamento (Arquitetura Poliglota Adaptada):
1) Estado em Memória (papel do Redis: última posição, status, ETA e TTL).
2) Banco Relacional/Séries Temporais em SQLite (central.db), implementando
   a modelagem documentada com inserção idempotente e sem dados pessoais (LGPD).
"""

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .config import DATA_DIR, DEFAULT_RULES, DEFAULT_VEHICLES


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class CentralStorage:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.path.join(DATA_DIR, "central.db")
        self._lock = threading.Lock()

        # Camada em memória (substitui Redis no protótipo acadêmico)
        self.vehicle_state: Dict[str, Dict[str, Any]] = {}
        self.stop_etas: Dict[str, List[Dict[str, Any]]] = {}
        self.rules: Dict[str, float] = dict(DEFAULT_RULES)

        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS veiculo (
                        id_veiculo TEXT PRIMARY KEY,
                        nome TEXT NOT NULL,
                        tipo TEXT NOT NULL,
                        capacidade INTEGER NOT NULL,
                        status_ativo INTEGER NOT NULL DEFAULT 1
                    );

                    CREATE TABLE IF NOT EXISTS ponto_embarque (
                        id_ponto TEXT PRIMARY KEY,
                        nome TEXT NOT NULL,
                        latitude REAL NOT NULL,
                        longitude REAL NOT NULL,
                        setor_borda TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS telemetria_veiculo (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp_utc TEXT NOT NULL,
                        id_veiculo TEXT NOT NULL,
                        latitude REAL NOT NULL,
                        longitude REAL NOT NULL,
                        velocidade_kmh REAL NOT NULL,
                        status_movimento TEXT NOT NULL,
                        setor_borda TEXT NOT NULL,
                        canal TEXT NOT NULL,
                        rssi_dbm REAL,
                        id_origem_msg TEXT NOT NULL,
                        ressincronizado INTEGER NOT NULL DEFAULT 0,
                        UNIQUE(id_veiculo, timestamp_utc, id_origem_msg)
                    );

                    CREATE TABLE IF NOT EXISTS evento_operacional (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp_utc TEXT NOT NULL,
                        id_evento TEXT NOT NULL,
                        id_veiculo TEXT NOT NULL,
                        tipo_evento TEXT NOT NULL,
                        criticidade TEXT NOT NULL,
                        descricao TEXT NOT NULL,
                        estado_resolucao TEXT NOT NULL DEFAULT 'ABERTO',
                        latencia_ms REAL,
                        qos INTEGER DEFAULT 1,
                        UNIQUE(id_veiculo, id_evento)
                    );

                    CREATE TABLE IF NOT EXISTS parametro_regra (
                        chave TEXT PRIMARY KEY,
                        valor_limiar REAL NOT NULL,
                        atualizado_em TEXT NOT NULL
                    );
                    """
                )

                for v in DEFAULT_VEHICLES:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO veiculo (id_veiculo, nome, tipo, capacidade, status_ativo)
                        VALUES (?, ?, ?, ?, 1)
                        """,
                        (v["id"], v["nome"], v["tipo"], v["capacidade"]),
                    )

                now = utc_now_iso()
                for k, val in DEFAULT_RULES.items():
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO parametro_regra (chave, valor_limiar, atualizado_em)
                        VALUES (?, ?, ?)
                        """,
                        (k, val, now),
                    )
                conn.commit()

                # Carrega regras salvas
                rows = conn.execute("SELECT chave, valor_limiar FROM parametro_regra").fetchall()
                for r in rows:
                    self.rules[r["chave"]] = float(r["valor_limiar"])
            finally:
                conn.close()

    def sync_stops(self, stops: List[Dict[str, Any]]) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM ponto_embarque")
                for s in stops:
                    conn.execute(
                        """
                        INSERT INTO ponto_embarque (id_ponto, nome, latitude, longitude, setor_borda)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (s["id"], s["nome"], s["lat"], s["lon"], s["setor"]),
                    )
                conn.commit()
            finally:
                conn.close()

    def update_rules(self, new_rules: Dict[str, float]) -> Dict[str, float]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                for k, val in new_rules.items():
                    if k in self.rules:
                        fval = float(val)
                        self.rules[k] = fval
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO parametro_regra (chave, valor_limiar, atualizado_em)
                            VALUES (?, ?, ?)
                            """,
                            (k, fval, now),
                        )
                conn.commit()
            finally:
                conn.close()
        return dict(self.rules)

    def save_telemetry(self, record: Dict[str, Any]) -> bool:
        """Insere telemetria de forma idempotente; retorna True se inseriu registro novo."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO telemetria_veiculo (
                        timestamp_utc, id_veiculo, latitude, longitude, velocidade_kmh,
                        status_movimento, setor_borda, canal, rssi_dbm, id_origem_msg, ressincronizado
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["timestamp_utc"],
                        record["id_veiculo"],
                        record["lat"],
                        record["lon"],
                        record["velocidade_kmh"],
                        record["status_movimento"],
                        record.get("setor_borda", "BORDA-NORTE"),
                        record.get("canal", "LoRaWAN"),
                        record.get("rssi_dbm", -85.0),
                        record["id_origem_msg"],
                        1 if record.get("ressincronizado") else 0,
                    ),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def save_event(self, event: Dict[str, Any]) -> bool:
        """Persiste evento operacional de forma idempotente."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO evento_operacional (
                        timestamp_utc, id_evento, id_veiculo, tipo_evento,
                        criticidade, descricao, estado_resolucao, latencia_ms, qos
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event["timestamp_utc"],
                        event["id_evento"],
                        event["id_veiculo"],
                        event["tipo_evento"],
                        event["criticidade"],
                        event["descricao"],
                        event.get("estado_resolucao", "ABERTO"),
                        event.get("latencia_ms"),
                        event.get("qos", 1),
                    ),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def update_live_state(self, vehicle_id: str, state: Dict[str, Any]) -> None:
        with self._lock:
            state_copy = dict(state)
            state_copy["last_seen_epoch"] = time.time()
            self.vehicle_state[vehicle_id] = state_copy

    def get_live_states(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        timeout = self.rules.get("heartbeat_timeout_seg", 15.0)
        with self._lock:
            out: Dict[str, Dict[str, Any]] = {}
            for vid, st in self.vehicle_state.items():
                copy_st = dict(st)
                age = max(0.0, now - copy_st.get("last_seen_epoch", now))
                copy_st["idade_dados_seg"] = round(age, 1)
                copy_st["desatualizado"] = age > timeout
                out[vid] = copy_st
            return out

    def get_recent_events(self, limit: int = 40) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT timestamp_utc, id_evento, id_veiculo, tipo_evento,
                           criticidade, descricao, estado_resolucao, latencia_ms, qos
                    FROM evento_operacional
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def get_db_counts(self) -> Dict[str, int]:
        with self._lock:
            conn = self._connect()
            try:
                t_cnt = conn.execute("SELECT COUNT(*) FROM telemetria_veiculo").fetchone()[0]
                e_cnt = conn.execute("SELECT COUNT(*) FROM evento_operacional").fetchone()[0]
                r_cnt = conn.execute(
                    "SELECT COUNT(*) FROM telemetria_veiculo WHERE ressincronizado = 1"
                ).fetchone()[0]
                return {
                    "telemetrias_persistidas": t_cnt,
                    "eventos_persistidos": e_cnt,
                    "registros_ressincronizados": r_cnt,
                }
            finally:
                conn.close()
