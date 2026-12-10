# Protótipo Híbrido IoT – Transporte Interno Universitário (IFNMG – Campus Januária)

Protótipo acadêmico funcional implementando os **6 níveis do Modelo de Referência Aberto para IoT (IoT-OSRM)** da Metodologia das 3 Fases (TPM / TpM-Pro), adaptado para execução em um único notebook + 1 smartphone real via Wi-Fi.

## Arquitetura Implementada (Bottom-Up)

- **Nível 1 – Sensor / Atuador:**
  - `BUS-01`: **Celular real** acessando `/mobile` via Wi-Fi (suporta GPS real ou Modo Sala de Aula + filtragem local de movimento + *ring buffer* em `localStorage` + atuação local por alerta visual/vibração/bipe).
  - `BUS-02` e `BUS-03`: agentes virtuais em Python (`app/simulator.py`) percorrendo a rota do IFNMG Januária.
- **Nível 2 – Conectividade (`app/channel_sim.py`):** emulador de canal sem fio híbrido (LoRaWAN AU915 + Wi-Fi 802.11) com atenuação por distância, zona de sombra no campus, interferência ajustável, QoS 0/QoS 1 e cálculo de PDR.
- **Nível 3 – Borda (`app/edge_gateway.py`):** dois nós de borda independentes (`BORDA-NORTE` e `BORDA-SUL`) com validação de token, *geofencing* de chegada/saída nos pontos, supressão de pacotes redundantes e banco **SQLite local** para *Store-and-Forward* offline.
- **Nível 4 – Armazenamento / BD (`app/database.py`):** estado operacional atual em memória (papel do Redis com TTL) + banco **SQLite central** (`data/central.db`) com tabelas normalizadas e inserção idempotente sem dados pessoais (LGPD).
- **Nível 5 – Abstração (`app/analytics.py`):** filtro de ruído GNSS, cálculo dinâmico de ETA (Média Móvel Exponencial) com medição de MAE e motor CEP em 3 níveis (`INFORMATIVO`, `OPERACIONAL`, `EMERGENCIAL`).
- **Nível 6 – Aplicação (`app/main.py` + `static/`):** API REST + WebSockets em FastAPI e frontend em **HTML5, CSS3 e JavaScript puro + Leaflet** (Satélite/OSM), com abas **Passageiro**, **Gestor & Métricas** e **Motorista**.

---

## Como Executar (Passo a Passo)

### 1. Criar ambiente e instalar dependências

Com `uv` (recomendado) ou `venv`:

```bash
# Usando venv padrão do Python 3.10+
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

*(Ou com `uv`: `uv venv && source .venv/bin/activate && uv pip install -r requirements.txt`)*

### 2. Iniciar o servidor (acessível na rede Wi-Fi local)

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 3. Abrir no Notebook e no Celular

1. **No notebook:** abra `http://localhost:8000`
2. **Conecte o celular na mesma rede Wi-Fi** (ou ative o roteador Wi-Fi do próprio celular e conecte o notebook nele — ideal para a sala de aula!).
3. Na aba **Gestor & Métricas**, copie o endereço exibido em **Conexão do Celular Real** (ex.: `http://192.168.x.x:8000/mobile`) e abra no navegador do celular.

---

## Calibrando os 8 Pontos no Mapa Real do IFNMG Januária

1. Abra a aba **Gestor & Métricas** no notebook.
2. Clique em **Calibrar Pontos** no topo do mapa (a imagem de satélite facilita identificar cada prédio do campus).
3. Arraste os marcadores `P1` a `P8` exatamente para a Portaria, Administrativo, Bloco de Informática (BSI), Biblioteca, RU, Ginásio, Zootecnia e Alojamento.
4. Clique em **Salvar Pontos** — as coordenadas ficam gravadas em `data/campus_route.json`.

---

## Como Usar GPS Real no Celular (HTTPS)

Os navegadores móveis (Chrome/Safari) só liberam o sensor de **GPS Real** em conexões **HTTPS**. Se quiser testar andando pelo campus com GPS real:

**Opção A – Certificado local autoassinado (sem internet):**
```bash
openssl req -x509 -newkey rsa:2048 -keyout key.pem -out cert.pem -days 30 -nodes -subj "/CN=ifnmg-iot.local"
uvicorn app.main:app --host 0.0.0.0 --port 8443 --ssl-keyfile key.pem --ssl-certfile cert.pem
```
Acesse `https://<IP-DO-NOTEBOOK>:8443/mobile` no celular e aceite o aviso de certificado local.

**Opção B – Túnel HTTPS instantâneo (se houver internet):**
```bash
cloudflared tunnel --url http://localhost:8000
```
*(Em sala de aula fechada, o **Modo Sala de Aula** funciona perfeitamente em HTTP normal via Wi-Fi real, sem precisar de sinal de satélite!)*

---

## Roteiro dos 4 Cenários de Teste para a Apresentação

1. **Cenário 1 – Operação Nominal:** deixe `BUS-02` e `BUS-03` circulando e inicie `BUS-01` pelo celular; mostre a atualização no mapa e a **Redução de Tráfego na Borda (%)**.
2. **Cenário 2 – Congestionamento / Atraso:** reduza a velocidade para 5 km/h no celular (ou clique em *BUS-02 Congestionamento*) e mostre o alerta `OPERACIONAL` e a atualização do ETA.
3. **Cenário 3 – Queda Sem Fio & Borda Offline:**
   - No celular, clique em **Simular Zona de Sombra (Offline)** -> o buffer local acumula pacotes e o Passageiro vê `DADO DESATUALIZADO` -> clique em **Reconectar e Ressincronizar** para ver o descarregamento sem perda.
   - No Gestor, clique em **Borda Norte: ONLINE** para derrubá-la -> acompanhe o **Buffer SQLite Norte** crescer -> religue e veja o evento `BORDA_RESSINCRONIZADA`.
4. **Cenário 4 – Parada Não Programada / Emergência (QoS 1):** acione **Emergência / Pane (QoS 1)** no celular e envie uma mensagem de resposta da Gestão para o celular (demonstrando o downlink + vibração/alerta local).
# iot_projeto_transporte
# iot_projeto_transporte
# iot_projeto_transporte
