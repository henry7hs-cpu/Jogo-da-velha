#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jogo da Velha para 2 jogadores na rede local (sem dependencias externas)."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import random
import socket
import sys
import time
import uuid
from urllib.parse import urlparse

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8000"))

# Estado do jogo (memoria)
def roll_dice():
    # rola um dado (1-6) para cada jogador; maior valor comeca
    # em caso de empate, rola de novo
    while True:
        rx, ro = random.randint(1, 6), random.randint(1, 6)
        if rx != ro:
            starter = "X" if rx > ro else "O"
            return {"rolled": True, "X": rx, "O": ro, "starter": starter}


def pending_roll():
    return {"rolled": False, "X": None, "O": None, "starter": None}


def fresh_state():
    return {
        "board": [""] * 9,
        "turn": None,        # definido apos o sorteio do dado
        "winner": None,      # "X", "O", "draw" ou None
        "winningLine": [],
        "players": {},       # token -> "X"/"O"
        "last_seen": {},     # token -> ultimo contato (heartbeat via /join)
        "seats": {"X": None, "O": None},  # id anonimo da sessao sentada em cada vaga
        "names": {"X": "Jogador X", "O": "Jogador O"},
        "avatars": {"X": 0, "O": 1},  # avatar escolhido por cada jogador (indice 0-11)
        "roll": pending_roll(),
        "scores": {"X": 0, "O": 0},
        "target": 10,        # total de partidas do campeonato (3, 5 ou 10)
        "champion": None,    # "X"/"O" ao terminar o campeonato com mais vitorias
        "rounds": 0,         # partidas encerradas (vitorias + empates)
        "auto_roll_at": None,  # quando o dado sorteia sozinho a proxima partida
        "messages": [],      # chat entre os jogadores
        "next_msg_id": 1,
    }

STATE = fresh_state()
LOCK = __import__("threading").Lock()

# Se o celular fechar a pagina, perder a rede ou ficar sem responder por mais
# que isso, a vaga volta a ficar livre para quem abrir o link.
PLAYER_TIMEOUT = 12.0

# Depois de uma vitoria, o dado sorteia sozinho quem comeca a proxima partida.
AUTO_ROLL_DELAY = 3.0

# Quantidades de partidas que os jogadores podem escolher para o campeonato.
TARGET_OPTIONS = (3, 5, 10)
MAX_MESSAGES = 80
MAX_MESSAGE_LEN = 200

# O placar do campeonato fica salvo no disco: nao se perde se os celulares
# ficarem um tempo sem conexao nem se o servidor for reiniciado.
PLACAR_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "placar.json")

# APK do app Android gerado pelo Gradle (baixado pelo celular em /app.apk)
APK_FILE = os.environ.get("APK_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "jogo-da-velha.apk"))

# Icones e manifest para "Adicionar a Tela de Inicio" no iPhone/iPad e Android
ICONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
PWA_MANIFEST = {
    "name": "Jogo da Velha",
    "short_name": "Jogo da Velha",
    "description": "Jogo da velha para 2 jogadores na rede local",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "portrait",
    "background_color": "#f6f7ff",
    "theme_color": "#f6f7ff",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


def save_placar():
    data = {
        "scores": STATE.get("scores", {"X": 0, "O": 0}),
        "rounds": STATE.get("rounds", 0),
        "champion": STATE.get("champion"),
        "names": STATE.get("names", {"X": "Jogador X", "O": "Jogador O"}),
        "avatars": STATE.get("avatars", {"X": 0, "O": 1}),
        "target": STATE.get("target", 10),
    }
    try:
        tmp = PLACAR_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, PLACAR_FILE)
    except Exception:
        pass


def load_placar():
    try:
        with open(PLACAR_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return
    scores = data.get("scores") or {}
    try:
        STATE["scores"] = {"X": int(scores.get("X", 0) or 0), "O": int(scores.get("O", 0) or 0)}
        STATE["rounds"] = int(data.get("rounds", 0) or 0)
    except Exception:
        STATE["scores"] = {"X": 0, "O": 0}
        STATE["rounds"] = 0
    try:
        loaded_target = int(data.get("target", 10) or 10)
    except Exception:
        loaded_target = 10
    STATE["target"] = loaded_target if loaded_target in TARGET_OPTIONS else 10
    champion = data.get("champion")
    STATE["champion"] = champion if champion in ("X", "O") else None
    if STATE["rounds"] >= STATE["target"] and STATE["champion"] is None:
        # campeonato ja encerrado: campeao e quem tem mais vitorias (ou empate)
        sx, so = STATE["scores"].get("X", 0), STATE["scores"].get("O", 0)
        if sx > so:
            STATE["champion"] = "X"
        elif so > sx:
            STATE["champion"] = "O"
    names = data.get("names") or {}
    STATE["names"] = {
        "X": str(names.get("X") or "Jogador X"),
        "O": str(names.get("O") or "Jogador O"),
    }
    avatars = data.get("avatars") or {}
    loaded_avatars = {}
    for sym in ("X", "O"):
        default_idx = 1 if sym == "O" else 0
        try:
            idx = int(avatars.get(sym, default_idx))
        except Exception:
            idx = default_idx
        loaded_avatars[sym] = idx if 0 <= idx <= 11 else default_idx
    STATE["avatars"] = loaded_avatars


def is_over():
    """O campeonato terminou (atingiu a quantidade de partidas escolhida)."""
    return STATE.get("rounds", 0) >= STATE.get("target", 10)


def fresh_championship():
    """Nada do campeonato comecou ainda (dado ainda nao rolado)."""
    roll = STATE.get("roll") or {}
    return (
        STATE.get("rounds", 0) == 0
        and not any(STATE.get("board") or [])
        and STATE.get("turn") is None
        and not STATE.get("winner")
        and not roll.get("rolled")
        and STATE.get("auto_roll_at") is None
    )


def can_change_target():
    # Pode escolher a quantidade antes de comecar ou quando o campeonato acabou
    # (nesse caso trocar a quantidade ja inicia um novo campeonato).
    return is_over() or fresh_championship()


def clear_messages():
    STATE["messages"] = []
    STATE["next_msg_id"] = 1


def _finish_or_schedule(winner):
    """Depois de encerrar uma partida decide se ha campeao ou se sorteia sozinho."""
    if is_over():
        scores = STATE.get("scores", {"X": 0, "O": 0})
        sx, so = scores.get("X", 0), scores.get("O", 0)
        if sx > so:
            STATE["champion"] = "X"
        elif so > sx:
            STATE["champion"] = "O"
        else:
            STATE["champion"] = None  # campeonato terminou empatado
        STATE["auto_roll_at"] = None
    elif winner in ("X", "O"):
        # o dado sorteia sozinho quem comeca a proxima partida
        STATE["auto_roll_at"] = time.time() + AUTO_ROLL_DELAY
    else:
        STATE["auto_roll_at"] = None


def clear_round():
    """Limpa so a rodada (tabuleiro e dado); placar e campeonato continuam."""
    STATE["board"] = [""] * 9
    STATE["turn"] = None
    STATE["winner"] = None
    STATE["winningLine"] = []
    STATE["roll"] = pending_roll()
    STATE["auto_roll_at"] = None


def _reset_round_and_scores():
    clear_round()
    STATE["scores"] = {"X": 0, "O": 0}
    STATE["champion"] = None
    STATE["rounds"] = 0
    clear_messages()
    save_placar()


def cleanup_players(now=None):
    """Libera vagas de quem saiu ou parou de enviar heartbeat."""
    now = time.time() if now is None else now
    last_seen = STATE.setdefault("last_seen", {})
    expired = [t for t, ts in list(last_seen.items()) if now - ts > PLAYER_TIMEOUT]
    for t in expired:
        last_seen.pop(t, None)
        sym = STATE["players"].pop(t, None)
        if sym and not any(v == sym for v in STATE["players"].values()):
            # A vaga fica livre; nome e placar continuam ate "Zerar placar".
            STATE.setdefault("seats", {})[sym] = None
    if not STATE["players"]:
        # Sala vazia: limpa apenas a rodada em andamento. O placar do
        # campeonato e o contador de partidas ficam guardados.
        dirty = (
            (STATE.get("roll") or {}).get("rolled")
            or bool(STATE.get("winner"))
            or any(STATE.get("board", []))
            or STATE.get("turn") is not None
            or STATE.get("auto_roll_at") is not None
        )
        if dirty:
            clear_round()


def advance_auto(now=None):
    """Depois de uma vitoria, o dado sorteia sozinho a proxima partida."""
    now = time.time() if now is None else now
    at = STATE.get("auto_roll_at")
    if at is None or now < at:
        return
    if is_over():
        STATE["auto_roll_at"] = None
        return
    connected_x = any(v == "X" for v in STATE["players"].values())
    connected_o = any(v == "O" for v in STATE["players"].values())
    if not (connected_x and connected_o):
        return  # espera os dois jogadores estarem online para sortear
    roll = roll_dice()
    STATE["board"] = [""] * 9
    STATE["winner"] = None
    STATE["winningLine"] = []
    STATE["roll"] = roll
    STATE["turn"] = roll["starter"]
    STATE["auto_roll_at"] = None


load_placar()


def touch_player(token):
    if token in STATE["players"]:
        STATE.setdefault("last_seen", {})[token] = time.time()

WIN_LINES = [
    (0, 1, 2), (3, 4, 5), (6, 7, 8),  # linhas
    (0, 3, 6), (1, 4, 7), (2, 5, 8),  # colunas
    (0, 4, 8), (2, 4, 6),             # diagonais
]


def compute_winner(board):
    for a, b, c in WIN_LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a], [a, b, c]
    if all(board):
        return "draw", []
    return None, []


def public_state():
    cleanup_players()
    advance_auto()
    now = time.time()
    at = STATE.get("auto_roll_at")
    return {
        "board": STATE["board"],
        "turn": STATE["turn"],
        "winner": STATE["winner"],
        "winningLine": STATE["winningLine"],
        "names": STATE["names"],
        "avatars": STATE.get("avatars", {"X": 0, "O": 1}),
        "playersConnected": {
            "X": any(v == "X" for v in STATE["players"].values()),
            "O": any(v == "O" for v in STATE["players"].values()),
        },
        "seats": STATE.get("seats", {"X": None, "O": None}),
        "roll": STATE.get("roll"),
        "scores": STATE.get("scores", {"X": 0, "O": 0}),
        "target": STATE.get("target", 10),
        "targetOptions": list(TARGET_OPTIONS),
        "champion": STATE.get("champion"),
        "rounds": STATE.get("rounds", 0),
        "over": is_over(),
        "tied": is_over() and STATE.get("champion") is None,
        "canChangeTarget": can_change_target(),
        "nextRollIn": max(0.0, at - now) if at is not None else None,
        "messages": list(STATE.get("messages", [])),
    }


def read_json(handler):
    length = int(handler.headers.get("Content-Length", 0))
    raw = handler.rfile.read(length) if length else b"{}"
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def send_json(handler, status, payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def send_html(handler):
    data = INDEX_HTML.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def send_apk(handler):
    try:
        with open(APK_FILE, "rb") as f:
            data = f.read()
    except Exception:
        return handler.send_error(404, "APK nao encontrado. Gere com gradlew assembleDebug.")
    handler.send_response(200)
    handler.send_header("Content-Type", "application/vnd.android.package-archive")
    handler.send_header("Content-Disposition", 'attachment; filename="jogo-da-velha-1.2.apk"')
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # log enxuto
        sys.stdout.write("%s - %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/" or path == "/index.html":
            return send_html(self)
        if path == "/state":
            with LOCK:
                cleanup_players()
                return send_json(self, 200, {"ok": True, "state": public_state()})
        if path == "/health":
            return send_json(self, 200, {"ok": True})
        if path in ("/apk", "/app.apk"):
            return send_apk(self)
        if path == "/manifest.webmanifest":
            data = json.dumps(PWA_MANIFEST, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/icon-192.png", "/icon-512.png"):
            fname = "apple-touch-icon.png" if path.startswith("/apple") else path.lstrip("/")
            fpath = os.path.join(ICONS_DIR, fname)
            try:
                with open(fpath, "rb") as f:
                    data = f.read()
            except Exception:
                return self.send_error(404, "Icon not found")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404, "Not Found")

    def do_POST(self):
        path = urlparse(self.path).path
        body = read_json(self)

        if path == "/join":
            name = str(body.get("name", "")).strip()[:20]
            token = str(body.get("token", "")).strip()
            raw_avatar = body.get("avatar")
            with LOCK:
                cleanup_players()
                # Reaproveita token existente (e renova o heartbeat)
                if token and token in STATE["players"]:
                    symbol = STATE["players"][token]
                    STATE["last_seen"][token] = time.time()
                    if name and STATE["names"].get(symbol) != name:
                        STATE["names"][symbol] = name
                        save_placar()
                    return send_json(self, 200, {
                        "ok": True, "token": token, "symbol": symbol, "state": public_state()
                    })

                # Atribui simbolo livre: o PRIMEIRO a entrar fica com X,
                # o SEGUNDO com O.
                taken = set(STATE["players"].values())
                symbol = None
                for s in ("X", "O"):
                    if s not in taken:
                        symbol = s
                        break

                if symbol is None:
                    # Sala cheia: espectador (o cliente tenta de novo a cada segundo)
                    return send_json(self, 200, {
                        "ok": True, "token": None, "symbol": None,
                        "state": public_state(),
                        "message": "A sala esta cheia. Aguardando uma vaga..."
                    })

                token = uuid.uuid4().hex
                STATE["players"][token] = symbol
                STATE["last_seen"][token] = time.time()
                STATE["seats"][symbol] = uuid.uuid4().hex[:12]
                # Vaga nova: nao herda nome nem avatar de sessoes antigas.
                if name:
                    STATE["names"][symbol] = name
                else:
                    STATE["names"][symbol] = f"Jogador {symbol}"
                try:
                    wanted_avatar = int(raw_avatar)
                except Exception:
                    wanted_avatar = -1
                if wanted_avatar < 0 or wanted_avatar > 11:
                    wanted_avatar = 1 if symbol == "O" else 0
                STATE.setdefault("avatars", {"X": 0, "O": 1})[symbol] = wanted_avatar
                save_placar()
                return send_json(self, 200, {
                    "ok": True, "token": token, "symbol": symbol, "state": public_state()
                })

        if path == "/move":
            token = str(body.get("token", "")).strip()
            idx = body.get("index")
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Voce nao esta na partida. Recarregue a pagina."})
                touch_player(token)
                symbol = STATE["players"][token]
                if is_over():
                    return send_json(self, 400, {"ok": False, "error": "O campeonato ja terminou. Clique em Zerar placar para comecar outro."})
                roll = STATE.get("roll") or {}
                if not roll.get("rolled"):
                    return send_json(self, 400, {"ok": False, "error": "Clique no dado para sortear quem comeca."})
                if STATE["winner"]:
                    return send_json(self, 400, {"ok": False, "error": "A partida ja terminou. Reinicie para jogar de novo."})
                if symbol != STATE["turn"]:
                    return send_json(self, 400, {"ok": False, "error": "Nao e a sua vez."})
                if not isinstance(idx, int) or idx < 0 or idx > 8:
                    return send_json(self, 400, {"ok": False, "error": "Jogada invalida."})
                if STATE["board"][idx]:
                    return send_json(self, 400, {"ok": False, "error": "Essa casa ja esta ocupada."})

                STATE["board"][idx] = symbol
                winner, line = compute_winner(STATE["board"])
                STATE["winner"] = winner
                STATE["winningLine"] = line
                if winner in ("X", "O"):
                    STATE["scores"][winner] = STATE["scores"].get(winner, 0) + 1
                    STATE["rounds"] = STATE.get("rounds", 0) + 1
                    _finish_or_schedule(winner)
                    save_placar()
                elif winner == "draw":
                    STATE["rounds"] = STATE.get("rounds", 0) + 1
                    _finish_or_schedule("draw")
                    save_placar()
                if not winner:
                    STATE["turn"] = "O" if STATE["turn"] == "X" else "X"
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/reset":
            token = str(body.get("token", "")).strip()
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Apenas jogadores podem reiniciar."})
                touch_player(token)
                if is_over():
                    return send_json(self, 400, {"ok": False, "error": "O campeonato ja terminou. Clique em Zerar placar para comecar outro."})
                # mantem jogadores, nomes e placar; limpa o tabuleiro e volta para o sorteio
                clear_round()
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/reset_score":
            token = str(body.get("token", "")).strip()
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Apenas jogadores podem zerar o placar."})
                touch_player(token)
                _reset_round_and_scores()
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/roll":
            token = str(body.get("token", "")).strip()
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Apenas jogadores podem rolar o dado."})
                touch_player(token)
                if is_over():
                    return send_json(self, 400, {"ok": False, "error": "O campeonato ja terminou. Clique em Zerar placar para comecar outro."})
                roll = STATE.get("roll") or {}
                if roll.get("rolled"):
                    if STATE.get("winner") == "draw":
                        return send_json(self, 400, {"ok": False, "error": "Deu velha! Clique em Nova partida para jogar novamente."})
                    if STATE.get("winner") in ("X", "O"):
                        # Depois de uma vitoria, o proximo dado ja inicia a nova rodada
                        STATE["board"] = [""] * 9
                        STATE["winner"] = None
                        STATE["winningLine"] = []
                        STATE["turn"] = None
                        STATE["auto_roll_at"] = None
                        STATE["roll"] = pending_roll()
                        roll = STATE["roll"]
                    else:
                        return send_json(self, 400, {"ok": False, "error": "O dado ja foi sorteado nesta rodada."})
                connected_x = any(v == "X" for v in STATE["players"].values())
                connected_o = any(v == "O" for v in STATE["players"].values())
                if not (connected_x and connected_o):
                    return send_json(self, 400, {"ok": False, "error": "Aguarde os dois jogadores entrarem para sortear."})
                roll = roll_dice()
                STATE["roll"] = roll
                STATE["turn"] = roll["starter"]
                STATE["auto_roll_at"] = None
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/target":
            token = str(body.get("token", "")).strip()
            raw = body.get("target")
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Apenas jogadores podem escolher a quantidade de partidas."})
                touch_player(token)
                try:
                    new_target = int(raw)
                except Exception:
                    new_target = -1
                if new_target not in TARGET_OPTIONS:
                    return send_json(self, 400, {"ok": False, "error": "Escolha entre 3, 5 ou 10 partidas."})
                if not can_change_target():
                    return send_json(self, 400, {"ok": False, "error": "O campeonato ja comecou. Clique em Zerar placar para mudar a quantidade de partidas."})
                changed = new_target != STATE.get("target", 10)
                if changed and is_over():
                    # trocar a quantidade depois de terminar ja inicia outro campeonato
                    clear_round()
                    STATE["scores"] = {"X": 0, "O": 0}
                    STATE["champion"] = None
                    STATE["rounds"] = 0
                    clear_messages()
                STATE["target"] = new_target
                if changed:
                    save_placar()
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/chat":
            token = str(body.get("token", "")).strip()
            text = " ".join(str(body.get("text", "")).split())[:MAX_MESSAGE_LEN]
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Apenas jogadores podem enviar mensagens."})
                touch_player(token)
                if not text:
                    return send_json(self, 400, {"ok": False, "error": "Escreva uma mensagem."})
                symbol = STATE["players"][token]
                msg = {
                    "id": STATE.get("next_msg_id", 1),
                    "symbol": symbol,
                    "name": STATE["names"].get(symbol, f"Jogador {symbol}"),
                    "text": text,
                    "ts": int(time.time()),
                }
                STATE["next_msg_id"] = msg["id"] + 1
                STATE.setdefault("messages", []).append(msg)
                if len(STATE["messages"]) > MAX_MESSAGES:
                    STATE["messages"] = STATE["messages"][-MAX_MESSAGES:]
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/avatar":
            token = str(body.get("token", "")).strip()
            raw = body.get("avatar")
            with LOCK:
                cleanup_players()
                if token not in STATE["players"]:
                    return send_json(self, 403, {"ok": False, "error": "Apenas jogadores podem escolher um avatar."})
                touch_player(token)
                try:
                    idx = int(raw)
                except Exception:
                    idx = -1
                if idx < 0 or idx > 11:
                    return send_json(self, 400, {"ok": False, "error": "Avatar invalido."})
                symbol = STATE["players"][token]
                STATE.setdefault("avatars", {"X": 0, "O": 0})[symbol] = idx
                save_placar()
                return send_json(self, 200, {"ok": True, "state": public_state()})

        if path == "/leave":
            token = str(body.get("token", "")).strip()
            with LOCK:
                cleanup_players()
                if token in STATE["players"]:
                    sym = STATE["players"].pop(token)
                    STATE.setdefault("last_seen", {}).pop(token, None)
                    if not any(v == sym for v in STATE["players"].values()):
                        # Libera a vaga; nome e placar ficam guardados.
                        STATE.setdefault("seats", {})[sym] = None
                return send_json(self, 200, {"ok": True, "state": public_state()})

        self.send_error(404, "Not Found")


def get_lan_ip():
    # Descobre o IP da LAN sem depender de configuracao externa
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"
INDEX_HTML = r"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="color-scheme" content="light only" />
  <meta name="theme-color" content="#f6f7ff" />
  <meta name="mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="default" />
  <meta name="apple-mobile-web-app-title" content="Jogo da Velha" />
  <title>Jogo da Velha - Rede Local</title>
  <link rel="icon" href="data:," />
  <link rel="apple-touch-icon" href="/apple-touch-icon.png" />
  <link rel="manifest" href="/manifest.webmanifest" />
  <style>
    :root {
      color-scheme: only light;
      --bg: #f6f7ff;
      --ink: #0f172a;
      --ink2: #334155;
      --muted: #64748b;
      --soft: #94a3b8;
      --paper: rgba(255,255,255,.86);
      --line: #dbe3f0;
      --x: #0d9488;
      --x2: #2dd4bf;
      --o: #ea580c;
      --o2: #fbbf24;
      --win: #f59e0b;
      --indigo: #6366f1;
      --violet: #8b5cf6;
      --pink: #ec4899;
      --primary: linear-gradient(135deg, #6366f1 0%, #8b5cf6 55%, #ec4899 100%);
      --font: "Segoe UI Variable Display","Segoe UI",system-ui,-apple-system,Roboto,"Helvetica Neue",Arial,sans-serif;
      --emoji: "Segoe UI Emoji","Apple Color Emoji","Noto Color Emoji",sans-serif;
      --shadow-card: 0 18px 40px -26px rgba(30,27,75,.45), 0 4px 12px -6px rgba(15,23,42,.08);
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    html, body { height: 100%; margin: 0; overflow: hidden; }
    body {
      height: 100vh;
      height: 100dvh;
      font-family: var(--font);
      color: var(--ink);
      background:
        radial-gradient(900px 520px at 6% -8%, #dbeafe 0%, transparent 60%),
        radial-gradient(820px 520px at 100% 0%, #fae8ff 0%, transparent 58%),
        radial-gradient(900px 620px at 50% 110%, #ccfbf1 0%, transparent 62%),
        linear-gradient(180deg, #f6f7ff 0%, #fbf8ff 48%, #fff8fb 100%);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 6px;
      -webkit-text-size-adjust: 100%;
      text-size-adjust: 100%;
    }
    .orb {
      position: fixed;
      border-radius: 50%;
      filter: blur(70px);
      opacity: .5;
      pointer-events: none;
      z-index: 0;
      animation: orbFloat 16s ease-in-out infinite alternate;
    }
    .orb-1 { width: 380px; height: 380px; left: -140px; top: -120px; background: radial-gradient(circle, #c7d2fe, #ddd6fe 60%, transparent 72%); }
    .orb-2 { width: 340px; height: 340px; right: -130px; top: 40px; background: radial-gradient(circle, #fbcfe8, #fde68a 55%, transparent 72%); animation-delay: -5s; }
    .orb-3 { width: 420px; height: 420px; left: 30%; bottom: -230px; background: radial-gradient(circle, #99f6e4, #bae6fd 55%, transparent 72%); animation-delay: -9s; }
    @keyframes orbFloat { from { transform: translate3d(0,0,0) scale(1); } to { transform: translate3d(26px,20px,0) scale(1.07); } }

    .app {
      position: relative;
      z-index: 1;
      width: min(460px, 100%);
      height: 100%;
      max-height: 920px;
      display: flex;
      flex-direction: column;
      gap: 6px;
      background: var(--paper);
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 24px;
      padding: 11px;
      box-shadow: var(--shadow-card), 0 24px 60px -34px rgba(79,70,229,.35), inset 0 1px 0 #fff;
      -webkit-backdrop-filter: blur(14px);
      backdrop-filter: blur(14px);
      overflow: hidden;
      animation: appIn .5s cubic-bezier(.22,.9,.3,1) both;
    }
    @keyframes appIn { from { opacity: 0; transform: translateY(14px) scale(.985); } to { opacity: 1; transform: none; } }

    .topbar {
      flex: 0 0 auto;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      min-height: 30px;
    }
    .brand { display: flex; align-items: center; gap: 7px; min-width: 0; }
    .logo {
      width: 27px; height: 27px; flex: none;
      border-radius: 9px;
      background: var(--primary);
      color: #fff;
      display: grid; place-items: center;
      font-weight: 900; font-size: 10px; letter-spacing: -.4px;
      box-shadow: 0 8px 16px -8px rgba(99,102,241,.9), inset 0 1px 0 rgba(255,255,255,.35);
    }
    .topbar h1 {
      margin: 0; min-width: 0;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      font-size: clamp(16px, 4.2vw, 20px);
      line-height: 1.05; font-weight: 850; letter-spacing: -.3px;
      background: var(--primary);
      -webkit-background-clip: text; background-clip: text;
      -webkit-text-fill-color: transparent; color: transparent;
    }
    .top-actions { display: flex; align-items: center; gap: 5px; flex: 0 0 auto; }
    .icon-btn {
      position: relative;
      display: inline-flex; align-items: center; justify-content: center;
      height: 28px; min-width: 28px; padding: 0 8px;
      border-radius: 999px;
      border: 1px solid rgba(148,163,184,.25);
      background: rgba(255,255,255,.9);
      color: var(--ink2);
      font-family: inherit; font-size: 11px; font-weight: 800;
      cursor: pointer;
      box-shadow: 0 8px 16px -12px rgba(15,23,42,.4), inset 0 1px 0 #fff;
      transition: transform .18s cubic-bezier(.34,1.56,.64,1), box-shadow .2s;
    }
    .icon-btn:hover { transform: translateY(-1px) scale(1.04); }
    .icon-btn:active { transform: scale(.96); }
    .chat-badge {
      position: absolute; top: -4px; right: -4px;
      min-width: 15px; height: 15px; padding: 0 3px;
      border-radius: 999px; border: 2px solid #fff;
      background: linear-gradient(135deg, #fb7185, #ec4899);
      color: #fff; font-size: 8px; font-weight: 900;
      display: grid; place-items: center; line-height: 1;
      box-shadow: 0 4px 8px -4px rgba(236,72,153,.8);
    }
    .chat-badge[hidden] { display: none; }
    .link-btn {
      font-family: inherit;
      font-size: 10.5px; font-weight: 800;
      color: var(--ink2);
      background: rgba(255,255,255,.9);
      border: 1px solid rgba(148,163,184,.3);
      border-radius: 999px;
      padding: 6px 11px;
      cursor: pointer;
      white-space: nowrap;
    }
    .link-btn:active { transform: scale(.97); }

    .players { flex: 0 0 auto; display: flex; gap: 6px; }
    .player-chip {
      flex: 1 1 0; min-width: 0; height: 34px;
      display: flex; align-items: center; gap: 6px;
      background: rgba(255,255,255,.85);
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 14px;
      padding: 3px 7px;
      font-size: 11px;
      box-shadow: var(--shadow-card);
      cursor: pointer;
      transition: transform .18s cubic-bezier(.34,1.56,.64,1), box-shadow .2s;
    }
    .player-chip:hover { transform: translateY(-1px); }
    .player-chip:active { transform: scale(.98); }
    .player-chip.waiting .pname { color: #9ca3af; font-weight: 600; }
    .player-chip.waiting .ava { filter: grayscale(.7); opacity: .75; }
    .player-chip.champion { box-shadow: 0 0 0 2px #fbbf24, 0 10px 20px -12px rgba(245,158,11,.7); }
    .pname {
      flex: 1 1 auto; min-width: 0;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      font-weight: 800; color: var(--ink); font-size: 11px;
    }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: #d1d5db; flex: 0 0 auto; }
    .dot.on { background: #22c55e; box-shadow: 0 0 0 3px rgba(34,197,94,.18); }

    .ava {
      --sz: 26px; --a1: #e0e7ff; --a2: #f5d0fe;
      position: relative; width: var(--sz); height: var(--sz); flex: none;
      border-radius: 50%; display: inline-grid; place-items: center; line-height: 1;
    }
    .ava .face {
      width: 100%; height: 100%; border-radius: 50%;
      display: grid; place-items: center;
      font-size: calc(var(--sz) * .55); line-height: 1;
      background: linear-gradient(140deg, var(--a1), var(--a2));
      box-shadow: inset 0 0 0 2px rgba(255,255,255,.7), 0 5px 10px -6px rgba(15,23,42,.35);
      font-family: var(--emoji);
    }
    .ava.s20 { --sz: 21px; }
    .ava.s24 { --sz: 24px; }
    .ava.s34 { --sz: 34px; }
    .ava.s64 { --sz: 64px; }
    .ava.x { box-shadow: 0 0 0 2px #fff, 0 0 0 4px #5eead4; }
    .ava.o { box-shadow: 0 0 0 2px #fff, 0 0 0 4px #fdba74; }
    .ava .sym-badge {
      position: absolute; right: -4px; bottom: -4px;
      width: 15px; height: 15px; border-radius: 50%;
      display: grid; place-items: center;
      font-size: 7.5px; font-weight: 900; color: #fff;
      border: 2px solid #fff; line-height: 1; font-family: var(--font);
    }
    .sym-badge.x { background: linear-gradient(135deg, #0d9488, #14b8a6); }
    .sym-badge.o { background: linear-gradient(135deg, #ea580c, #fb923c); }

    .status {
      flex: 0 0 auto; min-height: 30px;
      padding: 5px 9px;
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 14px;
      background: rgba(255,255,255,.82);
      box-shadow: var(--shadow-card);
      display: block; text-align: center;
      font-size: 12px; line-height: 1.25; color: var(--ink2);
      transition: background .25s ease, box-shadow .25s ease;
    }
    .status strong { font-weight: 850; color: var(--ink); }
    .status.ready {
      background: linear-gradient(135deg, rgba(20,184,166,.16), rgba(45,212,191,.08));
      border-color: rgba(45,212,191,.45);
      color: #0f5f57;
      box-shadow: inset 0 0 0 1px rgba(45,212,191,.25);
    }

    .trophy-banner {
      position: relative;
      flex: 0 0 auto;
      padding: 13px 10px 8px;
      border: 1px solid rgba(245,158,11,.5);
      border-radius: 18px;
      background: linear-gradient(135deg, #fef9c3 0%, #fde68a 55%, #fcd34d 100%);
      text-align: center;
      color: #713f12;
      box-shadow: 0 8px 22px -12px rgba(234,179,8,.6), inset 0 1px 0 rgba(255,255,255,.7);
      animation: trophyPop .45s cubic-bezier(.22,.9,.3,1);
      overflow: hidden;
    }
    .trophy-banner::before {
      content: ""; position: absolute; inset: 0;
      background: radial-gradient(200px 60px at 50% -10%, rgba(255,255,255,.75), transparent 70%);
      pointer-events: none;
    }
    .trophy-line { position: relative; display: flex; align-items: center; justify-content: center; gap: 6px; }
    .trophy-ava.gold {
      box-shadow: 0 0 0 2px #fff, 0 0 0 4px #f59e0b, 0 8px 16px -8px rgba(245,158,11,.8);
    }
    .trophy-icon { font-size: 24px; line-height: 1; }
    .trophy-title { font-size: 14.5px; font-weight: 850; letter-spacing: -.2px; }
    .trophy-sub { position: relative; font-size: 10px; color: #854d0e; margin-top: 3px; line-height: 1.25; }
    .crown {
      position: absolute; top: 0; left: 50%;
      transform: translateX(-50%);
      font-size: 17px; line-height: 1;
      filter: drop-shadow(0 3px 4px rgba(180,83,9,.35));
      animation: crownFloat 2.2s ease-in-out infinite alternate;
      z-index: 2;
    }
    @keyframes crownFloat { from { transform: translate(-50%,0) rotate(-6deg); } to { transform: translate(-50%,-3px) rotate(6deg); } }
    @keyframes trophyPop { 0% { transform: scale(.92); opacity: 0; } 100% { transform: scale(1); opacity: 1; } }

    .roll-panel {
      flex: 0 0 auto;
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 18px;
      background: rgba(255,255,255,.82);
      padding: 8px;
      display: flex; flex-direction: column; gap: 6px;
      box-shadow: var(--shadow-card);
    }
    .roll-row { display: flex; align-items: stretch; gap: 7px; }
    .roll-main { flex: 1 1 auto; min-width: 0; display: flex; align-items: center; gap: 8px; }
    .dice-btn {
      width: 46px; height: 46px; flex: 0 0 46px;
      font-size: 25px; line-height: 1;
      border-radius: 14px;
      border: 1px solid rgba(99,102,241,.22);
      background: linear-gradient(160deg, #ffffff, #eef2ff);
      cursor: pointer;
      transition: transform .12s ease, box-shadow .15s ease;
      box-shadow: 0 10px 18px -10px rgba(79,70,229,.45), inset 0 1px 0 #fff;
      padding: 0;
      animation: diceFloat 2.6s ease-in-out infinite alternate;
    }
    .dice-btn:not(:disabled) {
      border-color: rgba(99,102,241,.5);
      box-shadow: 0 0 0 4px rgba(99,102,241,.14), 0 10px 18px -10px rgba(79,70,229,.55), inset 0 1px 0 #fff;
    }
    .dice-btn:hover, .dice-btn:focus-visible { animation-play-state: paused; }
    .dice-btn:hover:not(:disabled) { transform: translateY(-2px) scale(1.03); }
    .dice-btn:active:not(:disabled) { transform: scale(.97); }
    .dice-btn:disabled { cursor: default; opacity: .9; animation: none; }
    .dice-btn.rolling { animation: wobble .5s ease-in-out infinite; }
    @keyframes diceFloat { from { transform: translateY(0) rotate(-3deg); } to { transform: translateY(-3px) rotate(3deg); } }
    @keyframes wobble {
      0% { transform: rotate(0deg) scale(1); }
      25% { transform: rotate(-12deg) scale(1.04); }
      50% { transform: rotate(0deg) scale(1); }
      75% { transform: rotate(12deg) scale(1.04); }
      100% { transform: rotate(0deg) scale(1); }
    }
    .roll-info { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; justify-content: center; gap: 1px; }
    .roll-title { font-size: 8px; color: var(--soft); font-weight: 900; letter-spacing: .8px; text-transform: uppercase; }
    .roll-hint { font-size: 11px; color: var(--ink); line-height: 1.2; font-weight: 800; }
    .roll-result { font-size: 9.5px; color: var(--muted); line-height: 1.18; }
    .roll-actions { flex: 0 0 88px; display: flex; flex-direction: column; justify-content: center; gap: 4px; }
    .btn {
      width: 100%; height: 26px; padding: 0 4px;
      border-radius: 9px; border: 0;
      background: var(--primary);
      color: #fff;
      font-family: inherit; font-size: 10px; font-weight: 800;
      cursor: pointer; white-space: nowrap; line-height: 1;
      box-shadow: 0 8px 14px -8px rgba(124,58,237,.7);
      transition: transform .18s cubic-bezier(.34,1.56,.64,1), box-shadow .2s, filter .2s;
    }
    .btn:hover:not(:disabled) { transform: translateY(-1px); }
    .btn:active:not(:disabled) { transform: scale(.97); }
    .btn.secondary { background: rgba(255,255,255,.92); color: var(--ink2); box-shadow: inset 0 0 0 1px rgba(148,163,184,.3); }
    .btn:disabled { opacity: .45; cursor: default; box-shadow: none; }
    .roll-panel.over .roll-main { display: none; }
    .roll-panel.over .roll-actions { flex: 1 1 auto; flex-direction: row; }
    .roll-panel.over .btn { flex: 1 1 0; width: auto; height: 30px; font-size: 11px; }

    .target-row {
      display: flex; align-items: center; gap: 5px;
      padding-top: 6px;
      border-top: 1px dashed rgba(148,163,184,.3);
      min-height: 22px;
    }
    .target-label { font-size: 8px; font-weight: 900; letter-spacing: .6px; text-transform: uppercase; color: var(--soft); white-space: nowrap; }
    .target-chip {
      min-width: 28px; height: 21px; padding: 0 8px;
      border-radius: 999px; border: 0;
      background: rgba(255,255,255,.92); color: var(--ink2);
      font-family: inherit; font-size: 9.5px; font-weight: 800; line-height: 1;
      cursor: pointer;
      box-shadow: inset 0 0 0 1px rgba(148,163,184,.3);
      transition: all .2s cubic-bezier(.34,1.56,.64,1);
    }
    .target-chip:hover:not(:disabled) { transform: translateY(-1px); }
    .target-chip.active { background: var(--primary); color: #fff; box-shadow: 0 8px 14px -8px rgba(124,58,237,.8); }
    .target-chip:disabled { cursor: default; opacity: .5; }
    .target-chip.active:disabled { opacity: .8; filter: saturate(.75); }
    .target-chip:active:not(:disabled) { transform: scale(.96); }
    .target-note {
      margin-left: auto; font-size: 7.5px; font-weight: 800; color: #b45309;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }

    .board-wrap {
      flex: 1 1 auto; min-height: 0; width: 100%;
      display: flex; align-items: center; justify-content: center;
      overflow: hidden;
    }
    .board {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      grid-template-rows: repeat(3, 1fr);
      gap: 7px;
      width: 280px; height: 280px;
    }
    .cell {
      width: 100%; height: 100%;
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 16px;
      background: rgba(255,255,255,.86);
      box-shadow: var(--shadow-card), inset 0 1px 0 #fff;
      font-size: calc(var(--cell-size, 88px) * 0.54);
      font-weight: 800;
      font-family: var(--font);
      color: var(--ink);
      cursor: pointer;
      transition: transform .16s cubic-bezier(.34,1.56,.64,1), background .15s ease, border-color .15s ease, box-shadow .15s ease;
      display: flex; align-items: center; justify-content: center;
      user-select: none; padding: 0; line-height: 1;
    }
    .cell:hover:not(:disabled) { transform: translateY(-2px); background: #fff; box-shadow: 0 16px 30px -20px rgba(79,70,229,.5), inset 0 1px 0 #fff; }
    .cell:active:not(:disabled) { transform: scale(.97); }
    .cell:disabled { cursor: default; }
    .cell.x { color: var(--x); text-shadow: 0 2px 8px rgba(13,148,136,.25); }
    .cell.o { color: var(--o); text-shadow: 0 2px 8px rgba(234,88,12,.25); }
    .cell.win {
      background: linear-gradient(135deg, #fef3c7, #fbbf24);
      border-color: #f59e0b;
      box-shadow: 0 0 0 2px rgba(245,158,11,.35), 0 12px 24px -14px rgba(245,158,11,.8);
      animation: winPulse 1.1s ease-in-out infinite alternate;
    }
    .cell.win.x { color: #0f766e; text-shadow: none; }
    .cell.win.o { color: #c2410c; text-shadow: none; }
    @keyframes winPulse { from { transform: scale(1); } to { transform: scale(1.035); } }

    .scoreboard {
      flex: 0 0 auto;
      display: grid;
      grid-template-columns: 1fr auto 1fr;
      align-items: center;
      gap: 6px;
      padding: 6px 8px;
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 18px;
      background: rgba(255,255,255,.82);
      box-shadow: var(--shadow-card);
    }
    .score-box { min-width: 0; text-align: center; border-radius: 12px; padding: 3px 4px; transition: background .2s ease, box-shadow .2s ease; }
    .score-box.leader { background: linear-gradient(135deg, rgba(245,158,11,.2), rgba(251,191,36,.1)); box-shadow: inset 0 0 0 1px rgba(245,158,11,.35); }
    .score-label {
      display: flex; align-items: center; justify-content: center; gap: 4px;
      font-size: 10px; color: var(--ink2); font-weight: 800;
      white-space: nowrap;
    }
    #scoreNameX, #scoreNameO { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
    .score-value {
      font-size: 22px; font-weight: 900; line-height: 1.05;
      background: var(--primary);
      -webkit-background-clip: text; background-clip: text;
      -webkit-text-fill-color: transparent; color: transparent;
    }
    .score-vs { text-align: center; font-size: 8px; letter-spacing: .7px; color: var(--soft); font-weight: 900; line-height: 1.25; }
    .score-vs .match-progress {
      display: block; width: max-content; margin: 2px auto 0;
      font-size: 9.5px; letter-spacing: 0; font-weight: 900; white-space: nowrap;
      color: #92400e;
      background: linear-gradient(135deg, #fef3c7, #fde68a);
      padding: 2px 7px; border-radius: 999px;
      box-shadow: inset 0 0 0 1px rgba(245,158,11,.25);
    }

    .footer { flex: 0 0 auto; display: flex; gap: 6px; align-items: center; }
    .footer input {
      flex: 1 1 auto; min-width: 0;
      height: 32px; padding: 4px 12px;
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 999px;
      font-size: 12px; font-family: inherit;
      background: rgba(255,255,255,.9);
      color: var(--ink);
      box-shadow: inset 0 0 0 1px rgba(148,163,184,.25);
      outline: none;
      transition: box-shadow .2s;
    }
    .footer input:focus { box-shadow: inset 0 0 0 2px rgba(139,92,246,.45); }
    .footer button {
      flex: 0 0 auto; height: 32px; padding: 0 14px;
      border-radius: 999px; border: 0;
      background: var(--primary);
      cursor: pointer;
      font-family: inherit; font-size: 11px; font-weight: 800;
      color: #fff; white-space: nowrap;
      box-shadow: 0 8px 14px -8px rgba(124,58,237,.7);
      transition: transform .18s cubic-bezier(.34,1.56,.64,1), box-shadow .2s;
    }
    .footer button:active { transform: scale(.97); }

    .error {
      position: fixed;
      left: 50%;
      bottom: calc(10px + env(safe-area-inset-bottom, 0px));
      transform: translateX(-50%);
      max-width: 90vw;
      background: #b91c1c;
      color: #fff;
      font-size: 11px; font-weight: 700;
      padding: 7px 13px;
      border-radius: 12px;
      box-shadow: 0 10px 24px -10px rgba(0,0,0,.4);
      z-index: 90;
      display: none;
      text-align: center;
      line-height: 1.25;
    }
    .error.ok { background: linear-gradient(135deg, #0f766e, #14b8a6); }

    .join-alert {
      position: fixed;
      top: calc(8px + env(safe-area-inset-top, 0px));
      left: 50%;
      transform: translate(-50%, -160%);
      max-width: 92vw;
      width: max-content;
      background: var(--primary);
      color: #fff;
      padding: 10px 16px;
      border-radius: 999px;
      box-shadow: 0 12px 28px -12px rgba(79,70,229,.7);
      font-size: 12.5px; font-weight: 800;
      text-align: center;
      line-height: 1.25;
      z-index: 95;
      opacity: 0;
      pointer-events: none;
      transition: transform .3s cubic-bezier(.22,.9,.3,1), opacity .3s ease;
    }
    .join-alert.show { transform: translate(-50%, 0); opacity: 1; }

    .chat-overlay {
      position: fixed; inset: 0; z-index: 80;
      display: none; align-items: flex-end; justify-content: center;
      padding: 8px 8px calc(8px + env(safe-area-inset-bottom, 0px));
      background: rgba(15,23,42,.42);
      -webkit-backdrop-filter: blur(3px); backdrop-filter: blur(3px);
    }
    .chat-overlay.show { display: flex; }
    .chat-panel {
      width: min(460px, 100%);
      height: min(72dvh, 470px);
      max-height: calc(100dvh - 24px);
      display: flex; flex-direction: column; gap: 8px;
      background: rgba(255,255,255,.94);
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 24px 24px 18px 18px;
      padding: 12px;
      box-shadow: 0 30px 60px -24px rgba(15,23,42,.55);
      overflow: hidden;
      animation: sheetUp .34s cubic-bezier(.22,.9,.3,1);
    }
    @keyframes sheetUp { from { transform: translateY(26px); opacity: .4; } to { transform: none; opacity: 1; } }
    .chat-head { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .chat-head-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
    .chat-ico {
      width: 34px; height: 34px; flex: none; border-radius: 12px;
      display: grid; place-items: center; font-size: 17px;
      background: var(--primary); color: #fff;
      box-shadow: 0 8px 16px -8px rgba(99,102,241,.8);
    }
    .chat-head-title strong { display: block; font-size: 13px; font-weight: 850; color: var(--ink); letter-spacing: -.2px; }
    .chat-head-title p { margin: 1px 0 0; font-size: 9.5px; color: var(--muted); font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .chat-msgs {
      flex: 1 1 auto; min-height: 0;
      overflow-y: auto;
      display: flex; flex-direction: column; gap: 7px;
      padding: 10px 8px;
      background: rgba(248,250,255,.9);
      border: 1px solid rgba(148,163,184,.18);
      border-radius: 16px;
      -webkit-overflow-scrolling: touch;
    }
    .chat-empty { margin: auto; text-align: center; font-size: 11px; color: var(--muted); line-height: 1.4; padding: 8px; }
    .chat-msg { display: flex; align-items: flex-end; gap: 6px; max-width: 90%; align-self: flex-start; }
    .chat-msg.me { flex-direction: row-reverse; align-self: flex-end; }
    .chat-ava { --sz: 26px; }
    .chat-bubble {
      min-width: 0;
      background: #fff;
      border: 1px solid rgba(148,163,184,.18);
      border-radius: 14px 14px 14px 4px;
      padding: 5px 9px;
      box-shadow: 0 8px 16px -14px rgba(15,23,42,.35);
    }
    .chat-msg.me .chat-bubble {
      background: linear-gradient(135deg, rgba(99,102,241,.14), rgba(236,72,153,.12));
      border-color: rgba(139,92,246,.25);
      border-radius: 14px 14px 4px 14px;
    }
    .chat-who { font-size: 9px; font-weight: 850; color: var(--muted); margin-bottom: 1px; }
    .chat-who.x { color: var(--x); }
    .chat-who.o { color: var(--o); }
    .chat-text { font-size: 12px; color: var(--ink); word-break: break-word; white-space: pre-wrap; line-height: 1.3; }
    .chat-form { flex: 0 0 auto; display: flex; gap: 6px; align-items: center; }
    .chat-form input {
      flex: 1 1 auto; min-width: 0;
      height: 38px; padding: 4px 14px;
      border: 1px solid rgba(148,163,184,.28);
      border-radius: 999px;
      background: #fff; color: var(--ink);
      font-family: inherit; font-size: 13px;
      outline: none;
      transition: box-shadow .2s;
    }
    .chat-form input:focus { box-shadow: 0 0 0 3px rgba(139,92,246,.2); }
    .chat-form .btn { flex: 0 0 44px; width: 44px; height: 38px; border-radius: 999px; font-size: 15px; padding: 0; }

    .avatar-overlay {
      position: fixed; inset: 0; z-index: 85;
      display: none; align-items: flex-end; justify-content: center;
      padding: 8px 8px calc(8px + env(safe-area-inset-bottom, 0px));
      background: rgba(15,23,42,.42);
      -webkit-backdrop-filter: blur(3px); backdrop-filter: blur(3px);
    }
    .avatar-overlay.show { display: flex; }
    .avatar-panel {
      width: min(460px, 100%);
      max-height: calc(100dvh - 24px);
      display: flex; flex-direction: column; gap: 10px;
      background: rgba(255,255,255,.96);
      border: 1px solid rgba(255,255,255,.95);
      border-radius: 24px 24px 18px 18px;
      padding: 14px;
      box-shadow: 0 30px 60px -24px rgba(15,23,42,.55);
      overflow: hidden;
      animation: sheetUp .34s cubic-bezier(.22,.9,.3,1);
    }
    .avatar-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .avatar-head h3 { margin: 0; font-size: 14.5px; font-weight: 850; letter-spacing: -.2px; color: var(--ink); }
    .avatar-head p { margin: 2px 0 0; font-size: 10px; color: var(--muted); font-weight: 600; }
    .avatar-preview { display: flex; align-items: center; justify-content: center; gap: 12px; }
    .avatar-preview .ava.s64 {
      box-shadow: 0 0 0 3px #fff, 0 0 0 6px rgba(139,92,246,.55), 0 14px 26px -14px rgba(99,102,241,.75);
    }
    .avatar-preview-name { font-size: 13px; font-weight: 850; color: var(--ink2); }
    .avatar-grid {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 8px;
      overflow-y: auto;
      padding: 2px;
      min-height: 0;
    }
    .ava-pick {
      position: relative;
      aspect-ratio: 1;
      min-height: 0;
      border: 0;
      border-radius: 16px;
      background: rgba(248,250,255,.9);
      box-shadow: inset 0 0 0 1px rgba(148,163,184,.22);
      cursor: pointer;
      display: grid; place-items: center;
      padding: 0;
      transition: transform .18s cubic-bezier(.34,1.56,.64,1), box-shadow .2s;
    }
    .ava-pick .face {
      width: 70%; height: 70%;
      border-radius: 50%;
      display: grid; place-items: center;
      font-size: min(7.5vw, 26px);
      background: linear-gradient(140deg, var(--a1), var(--a2));
      box-shadow: inset 0 0 0 2px rgba(255,255,255,.7), 0 5px 10px -6px rgba(15,23,42,.35);
      font-family: var(--emoji);
      line-height: 1;
    }
    .ava-pick:hover { transform: translateY(-2px); }
    .ava-pick:active { transform: scale(.95); }
    .ava-pick.selected {
      background: #fff;
      box-shadow: 0 0 0 2px #8b5cf6, 0 10px 20px -12px rgba(124,58,237,.7);
      transform: translateY(-2px) scale(1.03);
    }
    .ava-pick.selected::after {
      content: "✓";
      position: absolute; top: 3px; right: 4px;
      width: 15px; height: 15px; border-radius: 50%;
      background: linear-gradient(135deg, #6366f1, #ec4899);
      color: #fff; font-size: 8px; font-weight: 900;
      display: grid; place-items: center; line-height: 1;
      font-family: var(--font);
      box-shadow: 0 3px 6px -2px rgba(99,102,241,.8);
    }
    .avatar-confirm { height: 36px; border-radius: 12px; font-size: 12px; flex: none; }

    .confetti { position: fixed; inset: 0; pointer-events: none; z-index: 45; overflow: hidden; }
    .confetti i {
      position: absolute; top: -14px; opacity: 0;
      animation: confettiFall linear infinite;
    }
    @keyframes confettiFall {
      0% { transform: translate3d(0, -8vh, 0) rotate(0deg); opacity: 0; }
      10% { opacity: 1; }
      100% { transform: translate3d(var(--drift, 0px), 110vh, 0) rotate(540deg); opacity: 0; }
    }

    @media (max-height: 620px) {
      .app { padding: 8px; gap: 5px; border-radius: 20px; }
      .player-chip { height: 30px; }
      .ava.s24 { --sz: 22px; }
      .dice-btn { width: 40px; height: 40px; flex: 0 0 40px; font-size: 22px; border-radius: 12px; }
      .roll-panel { padding: 6px; gap: 4px; }
      .btn { height: 24px; font-size: 9.5px; }
      .score-value { font-size: 19px; }
      .cell { border-radius: 13px; }
    }
    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after { animation-duration: .001s !important; animation-iteration-count: 1 !important; transition-duration: .001s !important; }
      .orb { display: none; }
      .confetti { display: none; }
    }
  </style>
</head>
<body>
  <div class="orb orb-1" aria-hidden="true"></div>
  <div class="orb orb-2" aria-hidden="true"></div>
  <div class="orb orb-3" aria-hidden="true"></div>

  <div class="app">
    <div class="topbar">
      <div class="brand">
        <span class="logo" aria-hidden="true">XO</span>
        <h1>Jogo da Velha</h1>
      </div>
      <div class="top-actions">
        <button class="icon-btn" id="chatBtn" type="button" aria-label="Abrir chat">💬<span class="chat-badge" id="chatBadge" hidden>0</span></button>
        <button class="icon-btn" id="copyLink" type="button" aria-label="Copiar link da partida">🔗</button>
        <a class="icon-btn" href="/app.apk" download title="Baixar app Android (APK)" aria-label="Baixar app Android (APK)" style="text-decoration:none">📲</a>
      </div>
    </div>

    <div class="players">
      <div class="player-chip waiting" id="chipX" role="button" tabindex="0" title="Toque para escolher seu avatar">
        <span class="ava s24 x" id="avaX"><span class="face">🦊</span><span class="sym-badge x">X</span></span>
        <span class="pname" id="nameX">Aguardando...</span>
        <span class="dot" id="dotX"></span>
      </div>
      <div class="player-chip waiting" id="chipO" role="button" tabindex="0" title="Toque para escolher seu avatar">
        <span class="ava s24 o" id="avaO"><span class="face">🐼</span><span class="sym-badge o">O</span></span>
        <span class="pname" id="nameO">Aguardando...</span>
        <span class="dot" id="dotO"></span>
      </div>
    </div>

    <div class="status" id="status">Conectando...</div>

    <div class="trophy-banner" id="trophyBanner" style="display:none">
      <span class="crown" id="trophyCrown" aria-hidden="true">👑</span>
      <div class="trophy-line">
        <span class="ava s34 trophy-ava gold" id="trophyAva"><span class="face">🦊</span></span>
        <span class="trophy-icon" id="trophyIcon">🏆</span>
        <span class="trophy-title" id="trophyTitle">Campeão!</span>
      </div>
      <div class="trophy-sub" id="trophySub">Toque em “Zerar placar” para começar outro campeonato.</div>
    </div>

    <div class="roll-panel" id="rollArea">
      <div class="roll-row">
        <div class="roll-main" id="rollMain">
          <button class="dice-btn" id="rollBtn" type="button" aria-label="Rolar dado">🎲</button>
          <div class="roll-info">
            <div class="roll-title">Quem começa?</div>
            <div class="roll-hint" id="rollHint">Aguardando o outro jogador...</div>
            <div class="roll-result" id="rollResult"></div>
          </div>
        </div>
        <div class="roll-actions">
          <button class="btn" id="resetBtn" type="button">Nova partida</button>
          <button class="btn secondary" id="resetScoreBtn" type="button">Zerar placar</button>
        </div>
      </div>
      <div class="target-row" id="targetRow">
        <span class="target-label">Partidas:</span>
        <button class="target-chip" type="button" data-target="3" aria-label="3 partidas">3</button>
        <button class="target-chip" type="button" data-target="5" aria-label="5 partidas">5</button>
        <button class="target-chip active" type="button" data-target="10" aria-label="10 partidas">10</button>
        <span class="target-note" id="targetNote"></span>
      </div>
    </div>

    <div class="board-wrap" id="boardWrap">
      <div class="board" id="board" aria-label="Tabuleiro do jogo da velha">
        <button class="cell" type="button" data-i="0" aria-label="Casa 1"></button>
        <button class="cell" type="button" data-i="1" aria-label="Casa 2"></button>
        <button class="cell" type="button" data-i="2" aria-label="Casa 3"></button>
        <button class="cell" type="button" data-i="3" aria-label="Casa 4"></button>
        <button class="cell" type="button" data-i="4" aria-label="Casa 5"></button>
        <button class="cell" type="button" data-i="5" aria-label="Casa 6"></button>
        <button class="cell" type="button" data-i="6" aria-label="Casa 7"></button>
        <button class="cell" type="button" data-i="7" aria-label="Casa 8"></button>
        <button class="cell" type="button" data-i="8" aria-label="Casa 9"></button>
      </div>
    </div>

    <div class="scoreboard" aria-label="Placar">
      <div class="score-box" id="scoreBoxX">
        <div class="score-label"><span class="ava s20 x" id="scoreAvaX"><span class="face">🦊</span></span><span id="scoreNameX">Jogador X</span></div>
        <div class="score-value" id="scoreX">0</div>
      </div>
      <div class="score-vs">PLACAR<span class="match-progress" id="matchCount">1 de 10</span></div>
      <div class="score-box" id="scoreBoxO">
        <div class="score-label"><span id="scoreNameO">Jogador O</span><span class="ava s20 o" id="scoreAvaO"><span class="face">🐼</span></span></div>
        <div class="score-value" id="scoreO">0</div>
      </div>
    </div>

    <div class="footer">
      <input id="nameInput" type="text" maxlength="20" placeholder="Seu nome" autocomplete="off" />
      <button id="saveName" type="button">Salvar</button>
    </div>
  </div>

  <div class="avatar-overlay" id="avatarOverlay" aria-hidden="true">
    <div class="avatar-panel" role="dialog" aria-label="Escolha seu avatar">
      <div class="avatar-head">
        <div>
          <h3>Escolha seu avatar</h3>
          <p id="avatarWho">Jogador</p>
        </div>
        <button class="link-btn" id="avatarClose" type="button">Fechar</button>
      </div>
      <div class="avatar-preview">
        <span class="ava s64" id="avatarPreview"><span class="face">🦊</span></span>
        <span class="avatar-preview-name" id="avatarPreviewName">Raposa</span>
      </div>
      <div class="avatar-grid" id="avatarGrid" role="radiogroup" aria-label="Avatares disponíveis"></div>
      <button class="btn avatar-confirm" id="avatarConfirm" type="button">Confirmar avatar</button>
    </div>
  </div>

  <div class="chat-overlay" id="chatOverlay" aria-hidden="true">
    <div class="chat-panel" role="dialog" aria-label="Chat da partida">
      <div class="chat-head">
        <div class="chat-head-title">
          <span class="chat-ico" aria-hidden="true">💬</span>
          <div><strong>Chat da partida</strong><p id="chatSub">Converse com o outro jogador</p></div>
        </div>
        <button class="link-btn" id="chatClose" type="button">Fechar</button>
      </div>
      <div class="chat-msgs" id="chatMsgs"></div>
      <div class="chat-form">
        <input id="chatInput" type="text" maxlength="200" placeholder="Escreva uma mensagem..." autocomplete="off" />
        <button class="btn" id="chatSend" type="button" aria-label="Enviar mensagem">➤</button>
      </div>
    </div>
  </div>

  <div class="confetti" id="confetti" aria-hidden="true"></div>
  <div class="join-alert" id="joinAlert" role="status" aria-live="assertive"></div>
  <div class="error" id="error" role="alert"></div>

  <script>
    const state = {
      token: localStorage.getItem('ttt_token') || '',
      symbol: localStorage.getItem('ttt_symbol') || '',
      name: localStorage.getItem('ttt_name') || '',
      server: null
    };
    let rolling = false;
    let rollingTimer = null;
    let prevSeats = null;
    let prevWinner = null;
    let prevChampion = null;
    let championKnown = false;
    let joinAlertTimer = null;
    let joinAlertOther = null;
    let audioCtx = null;
    let chatOpen = false;
    let chatInitialized = false;
    let lastChatId = 0;
    let unreadChat = 0;
    let chatRenderedKey = '';
    let avatarSheetOpen = false;
    let pendingAvatar = 0;
    let confettiChampion = null;

    const statusEl = document.getElementById('status');
    const errorEl = document.getElementById('error');
    const boardEl = document.getElementById('board');
    const boardWrap = document.getElementById('boardWrap');
    const cells = Array.from(document.querySelectorAll('.cell'));
    const nameInput = document.getElementById('nameInput');
    nameInput.value = state.name;

    // ---------- avatares ----------
    const AVATARS = [
      { e: '🦊', c1: '#fef3c7', c2: '#fdba74', n: 'Raposa' },
      { e: '🐼', c1: '#e2e8f0', c2: '#cbd5e1', n: 'Panda' },
      { e: '🐸', c1: '#dcfce7', c2: '#86efac', n: 'Sapo' },
      { e: '🐙', c1: '#fce7f3', c2: '#f9a8d4', n: 'Polvo' },
      { e: '🦄', c1: '#ede9fe', c2: '#c4b5fd', n: 'Unicórnio' },
      { e: '🐯', c1: '#ffedd5', c2: '#fdba74', n: 'Tigre' },
      { e: '🐨', c1: '#e0f2fe', c2: '#7dd3fc', n: 'Coala' },
      { e: '🦁', c1: '#fef9c3', c2: '#fde047', n: 'Leão' },
      { e: '🐧', c1: '#e0e7ff', c2: '#a5b4fc', n: 'Pinguim' },
      { e: '🐵', c1: '#fce7f3', c2: '#f0abfc', n: 'Macaco' },
      { e: '🐻', c1: '#fef3c7', c2: '#fbbf24', n: 'Urso' },
      { e: '🐰', c1: '#fae8ff', c2: '#e879f9', n: 'Coelho' }
    ];
    const avatarOverlay = document.getElementById('avatarOverlay');
    const avatarGridEl = document.getElementById('avatarGrid');
    const avatarPreviewEl = document.getElementById('avatarPreview');
    const avatarPreviewNameEl = document.getElementById('avatarPreviewName');

    function avatarIndex(i) {
      i = Number(i);
      if (!isFinite(i) || i < 0 || i >= AVATARS.length) return 0;
      return Math.floor(i);
    }

    function paintAvatar(el, idx) {
      if (!el) return;
      const a = AVATARS[avatarIndex(idx)];
      el.style.setProperty('--a1', a.c1);
      el.style.setProperty('--a2', a.c2);
      const face = el.querySelector('.face');
      if (face) face.textContent = a.e;
    }

    function getAvatars() {
      const raw = (state.server && state.server.avatars) || {};
      return { X: avatarIndex(raw.X), O: avatarIndex(raw.O) };
    }

    function setPreviewAvatar(idx) {
      pendingAvatar = avatarIndex(idx);
      const a = AVATARS[pendingAvatar];
      paintAvatar(avatarPreviewEl, pendingAvatar);
      if (avatarPreviewNameEl) avatarPreviewNameEl.textContent = a.n;
      avatarGridEl.querySelectorAll('.ava-pick').forEach((b, i) => {
        const sel = i === pendingAvatar;
        b.classList.toggle('selected', sel);
        b.setAttribute('aria-checked', sel ? 'true' : 'false');
      });
    }

    function openAvatarSheet() {
      if (!state.symbol) { showError('Entre como jogador para escolher um avatar.'); return; }
      const av = getAvatars();
      const who = document.getElementById('avatarWho');
      const myName = (state.server && state.server.names && state.server.names[state.symbol]) || ('Jogador ' + state.symbol);
      if (who) who.textContent = myName + ' · jogador ' + state.symbol;
      setPreviewAvatar(av[state.symbol]);
      avatarSheetOpen = true;
      avatarOverlay.classList.add('show');
      avatarOverlay.setAttribute('aria-hidden', 'false');
    }

    function closeAvatarSheet() {
      avatarSheetOpen = false;
      avatarOverlay.classList.remove('show');
      avatarOverlay.setAttribute('aria-hidden', 'true');
    }

    async function confirmAvatar() {
      if (!state.symbol) { closeAvatarSheet(); return; }
      try {
        const data = await api('/avatar', { token: state.token, avatar: pendingAvatar });
        if (!data.ok) { showError(data.error || 'Não foi possível salvar o avatar.'); return; }
        localStorage.setItem('ttt_avatar', String(pendingAvatar));
        closeAvatarSheet();
        showError('Avatar salvo!', true);
        render(data.state);
      } catch (e) {
        showError('Falha ao salvar o avatar.');
      }
    }

    AVATARS.forEach((a, i) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'ava-pick';
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-label', a.n);
      b.title = a.n;
      b.style.setProperty('--a1', a.c1);
      b.style.setProperty('--a2', a.c2);
      const face = document.createElement('span');
      face.className = 'face';
      face.textContent = a.e;
      b.appendChild(face);
      b.addEventListener('click', () => setPreviewAvatar(i));
      avatarGridEl.appendChild(b);
    });
    document.getElementById('avatarConfirm').addEventListener('click', confirmAvatar);
    document.getElementById('avatarClose').addEventListener('click', closeAvatarSheet);
    avatarOverlay.addEventListener('click', e => { if (e.target === avatarOverlay) closeAvatarSheet(); });
    ['chipX', 'chipO'].forEach(id => {
      const chip = document.getElementById(id);
      const open = () => {
        const sym = id === 'chipX' ? 'X' : 'O';
        if (state.symbol === sym) openAvatarSheet();
      };
      chip.addEventListener('click', open);
      chip.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); }
      });
    });

    function spawnConfetti() {
      const box = document.getElementById('confetti');
      if (!box) return;
      box.innerHTML = '';
      const colors = ['#818cf8', '#f472b6', '#fbbf24', '#2dd4bf', '#c084fc', '#fb923c'];
      for (let i = 0; i < 26; i++) {
        const p = document.createElement('i');
        p.style.left = (Math.random() * 100) + '%';
        p.style.background = colors[i % colors.length];
        p.style.animationDuration = (2.6 + Math.random() * 2.4) + 's';
        p.style.animationDelay = (Math.random() * 2.2) + 's';
        p.style.setProperty('--drift', ((Math.random() * 2 - 1) * 70).toFixed(0) + 'px');
        if (i % 3 === 0) { p.style.width = '6px'; p.style.height = '6px'; p.style.borderRadius = '50%'; }
        else { p.style.width = '9px'; p.style.height = '5px'; p.style.borderRadius = '2px'; }
        box.appendChild(p);
      }
    }

    function clearConfetti() {
      const box = document.getElementById('confetti');
      if (box) box.innerHTML = '';
    }

    function fitBoard() {
      const w = boardWrap.clientWidth;
      const h = boardWrap.clientHeight;
      const size = Math.max(120, Math.floor(Math.min(w, h)));
      boardEl.style.width = size + 'px';
      boardEl.style.height = size + 'px';
      boardEl.style.setProperty('--cell-size', (size / 3) + 'px');
    }
    window.addEventListener('resize', fitBoard);
    window.addEventListener('orientationchange', () => setTimeout(fitBoard, 250));
    if (window.ResizeObserver) new ResizeObserver(fitBoard).observe(boardWrap);

    function showError(msg, ok = false) {
      errorEl.textContent = msg || '';
      errorEl.className = 'error' + (ok ? ' ok' : '');
      errorEl.style.display = msg ? 'block' : 'none';
      if (msg) setTimeout(() => {
        if (errorEl.textContent === msg) {
          errorEl.textContent = '';
          errorEl.style.display = 'none';
        }
      }, 3500);
    }

    function unlockAudio() {
      try {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return;
        if (!audioCtx) audioCtx = new Ctx();
        if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
      } catch (e) {}
    }
    ['pointerdown', 'touchstart', 'keydown'].forEach(ev =>
      window.addEventListener(ev, unlockAudio, { passive: true })
    );

    function beep() {
      unlockAudio();
      if (!audioCtx) return;
      try {
        const start = audioCtx.currentTime + 0.03;
        [0, 0.19].forEach((offset, i) => {
          const osc = audioCtx.createOscillator();
          const gain = audioCtx.createGain();
          osc.type = 'sine';
          osc.frequency.setValueAtTime(i === 0 ? 880 : 1174.66, start + offset);
          gain.gain.setValueAtTime(0.0001, start + offset);
          gain.gain.exponentialRampToValueAtTime(0.28, start + offset + 0.02);
          gain.gain.exponentialRampToValueAtTime(0.0001, start + offset + 0.18);
          osc.connect(gain);
          gain.connect(audioCtx.destination);
          osc.start(start + offset);
          osc.stop(start + offset + 0.22);
        });
      } catch (e) {}
    }

    // Fanfarra de campeão (melodia própria, sintetizada no próprio navegador)
    function playChampionMusic() {
      window.__championMusicPlays = (window.__championMusicPlays || 0) + 1;
      unlockAudio();
      if (!audioCtx) return;
      const ctx = audioCtx;
      const run = () => {
        try {
          const beat = 0.21;
          const t0 = ctx.currentTime + 0.06;
          const master = ctx.createGain();
          master.gain.value = 0.8;
          master.connect(ctx.destination);

          const F = {
            C3: 130.81, E3: 164.81, F3: 174.61, G3: 196.0, A3: 220.0, B3: 246.94,
            C4: 261.63, D4: 293.66, E4: 329.63, F4: 349.23, G4: 392.0, A4: 440.0, B4: 493.88,
            C5: 523.25, D5: 587.33, E5: 659.25, F5: 698.46, G5: 783.99, A5: 880.0, B5: 987.77,
            C6: 1046.5, D6: 1174.66, E6: 1318.51, G6: 1567.98
          };

          const note = (freq, startBeat, durBeats, type, vol, detune) => {
            const t = t0 + startBeat * beat;
            const dur = Math.max(0.08, durBeats * beat);
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = type;
            osc.frequency.setValueAtTime(freq, t);
            if (detune) osc.detune.setValueAtTime(detune, t);
            gain.gain.setValueAtTime(0.0001, t);
            gain.gain.exponentialRampToValueAtTime(vol, t + 0.025);
            gain.gain.setValueAtTime(vol, t + Math.max(0.03, dur * 0.7));
            gain.gain.exponentialRampToValueAtTime(0.0001, t + dur);
            osc.connect(gain);
            gain.connect(master);
            osc.start(t);
            osc.stop(t + dur + 0.05);
          };

          // [nota, início em tempos, duração em tempos]
          const melody = [
            ['G4', 0, 0.5], ['C5', 0.5, 0.5], ['E5', 1, 0.5], ['G5', 1.5, 1.5],
            ['E5', 3, 0.5], ['G5', 3.5, 0.5], ['C6', 4, 2],
            ['A4', 6.5, 0.5], ['C5', 7, 0.5], ['F5', 7.5, 0.5], ['A5', 8, 1.5],
            ['F5', 9.5, 0.5], ['A5', 10, 0.5], ['C6', 10.5, 1],
            ['B4', 12, 0.5], ['D5', 12.5, 0.5], ['G5', 13, 0.5], ['B5', 13.5, 1.5],
            ['G5', 15, 0.5], ['B5', 15.5, 0.5], ['D6', 16, 1],
            ['C6', 17.5, 3.6]
          ];
          const bass = [
            ['C3', 0, 4], ['E3', 4, 2.5],
            ['F3', 6.5, 4], ['A3', 10.5, 1.5],
            ['G3', 12, 4], ['B3', 16, 1.5],
            ['C3', 17.5, 3.6], ['G3', 17.5, 3.6]
          ];
          const finalChord = [['E4', 17.5, 3.6], ['G4', 17.5, 3.6], ['C5', 17.5, 3.6]];

          melody.forEach(([n, s, d]) => {
            note(F[n], s, d, 'triangle', 0.24);
            note(F[n], s, d, 'square', 0.045, 6);
            note(F[n] * 2, s, d, 'sine', 0.05);
          });
          bass.forEach(([n, s, d]) => note(F[n], s, d, 'triangle', 0.2));
          finalChord.forEach(([n, s, d]) => note(F[n], s, d, 'sawtooth', 0.04));

          // prato/ruído nas viradas
          const noiseLen = Math.floor(ctx.sampleRate * 0.35);
          const noiseBuf = ctx.createBuffer(1, noiseLen, ctx.sampleRate);
          const nd = noiseBuf.getChannelData(0);
          for (let i = 0; i < noiseLen; i++) nd[i] = (Math.random() * 2 - 1) * (1 - i / noiseLen);
          [0, 6.5, 12, 17.5].forEach(s => {
            const src = ctx.createBufferSource();
            src.buffer = noiseBuf;
            const hp = ctx.createBiquadFilter();
            hp.type = 'highpass';
            hp.frequency.value = 4500;
            const g = ctx.createGain();
            const ts = t0 + s * beat;
            g.gain.setValueAtTime(0.16, ts);
            g.gain.exponentialRampToValueAtTime(0.0001, ts + 0.33);
            src.connect(hp); hp.connect(g); g.connect(master);
            src.start(ts);
          });
        } catch (e) {}
      };
      if (ctx.state === 'suspended') {
        ctx.resume().then(run).catch(() => {});
      } else {
        run();
      }
    }

    function hideJoinAlert() {
      const alertEl = document.getElementById('joinAlert');
      alertEl.classList.remove('show');
      joinAlertOther = null;
      clearTimeout(joinAlertTimer);
    }

    function joinAlertText(other, s) {
      const otherName = (s.names && s.names[other]) || '';
      const hasCustomName = otherName && otherName !== ('Jogador ' + other);
      return hasCustomName
        ? '🔔 ' + otherName + ' entrou! Toque no dado para começar.'
        : '🔔 O outro jogador entrou! Toque no dado para começar.';
    }

    function notifyOtherJoined(s) {
      const other = state.symbol === 'X' ? 'O' : 'X';
      joinAlertOther = other;
      const alertEl = document.getElementById('joinAlert');
      alertEl.textContent = joinAlertText(other, s);
      alertEl.classList.add('show');
      clearTimeout(joinAlertTimer);
      joinAlertTimer = setTimeout(hideJoinAlert, 8000);
      beep();
      try { if (navigator.vibrate) navigator.vibrate([180, 80, 180]); } catch (e) {}
    }

    async function api(path, body) {
      const res = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {})
      });
      return res.json();
    }

    async function join(silent = false) {
      try {
        const joinBody = { token: state.token, name: state.name };
        const savedAvatar = localStorage.getItem('ttt_avatar');
        if (savedAvatar !== null && savedAvatar !== '') joinBody.avatar = Number(savedAvatar);
        const data = await api('/join', joinBody);
        if (data.token) {
          state.token = data.token;
          state.symbol = data.symbol;
          localStorage.setItem('ttt_token', state.token);
          localStorage.setItem('ttt_symbol', state.symbol);
        } else {
          state.token = '';
          state.symbol = null;
          localStorage.removeItem('ttt_token');
          localStorage.removeItem('ttt_symbol');
        }
        if (data.message && !silent) showError(data.message);
        if (data.state) render(data.state);
      } catch (e) {
        statusEl.textContent = 'Sem conexão com o servidor.';
        statusEl.className = 'status';
      }
    }

    function render(s) {
      state.server = s;

      const scores = s.scores || { X: 0, O: 0 };
      const champion = s.champion || null;
      const target = s.target || 10;
      const rounds = s.rounds || 0;
      const over = !!s.over || rounds >= target;
      const canChangeTarget = !!s.canChangeTarget;
      const messages = s.messages || [];
      const roll = s.roll || { rolled: false };
      const nameX = s.names.X || 'Jogador X';
      const nameO = s.names.O || 'Jogador O';
      const xConn = !!s.playersConnected.X;
      const oConn = !!s.playersConnected.O;
      const bothConnected = xConn && oConn;
      const avatars = s.avatars || { X: 0, O: 0 };

      // música de campeão: toca quando alguém conquista o campeonato
      const newChampion = championKnown && !!champion && !prevChampion;
      championKnown = true;
      prevChampion = champion;
      if (newChampion) playChampionMusic();

      // depois de uma vitória, o servidor sorteia sozinho a próxima partida:
      // quando o novo sorteio chega, mostra o dado girando antes do resultado
      const prevWin = prevWinner;
      prevWinner = s.winner || null;
      const autoRoundStarted = (prevWin === 'X' || prevWin === 'O') && !over && roll.rolled && !s.winner;
      let autoAnim = false;
      if (autoRoundStarted && !rolling) {
        rolling = true;
        autoAnim = true;
      }

      // avisa quem já estava na sala quando o outro jogador entra (ou assume uma vaga)
      const seats = s.seats || { X: null, O: null };
      const prev = prevSeats;
      if (prev && state.symbol && !over) {
        const me = state.symbol;
        const other = me === 'X' ? 'O' : 'X';
        const mySeat = seats[me] || null;
        const otherSeat = seats[other] || null;
        const prevMySeat = prev[me] || null;
        const prevOtherSeat = prev[other] || null;
        if (mySeat && prevMySeat === mySeat && otherSeat && otherSeat !== prevOtherSeat) {
          notifyOtherJoined(s);
        }
      }
      prevSeats = { X: seats.X || null, O: seats.O || null };
      // o nome do recém-chegado pode chegar no poll seguinte: atualiza o aviso
      if (joinAlertOther) {
        const alertEl = document.getElementById('joinAlert');
        if (alertEl.classList.contains('show')) {
          alertEl.textContent = joinAlertText(joinAlertOther, s);
        }
      }

      // jogadores
      document.getElementById('nameX').textContent = xConn ? nameX + (state.symbol === 'X' ? ' (você)' : '') : 'Aguardando...';
      document.getElementById('nameO').textContent = oConn ? nameO + (state.symbol === 'O' ? ' (você)' : '') : 'Aguardando...';
      document.getElementById('chipX').className = 'player-chip' + (xConn ? '' : ' waiting') + (champion === 'X' ? ' champion' : '');
      document.getElementById('chipO').className = 'player-chip' + (oConn ? '' : ' waiting') + (champion === 'O' ? ' champion' : '');
      document.getElementById('dotX').className = 'dot' + (xConn ? ' on' : '');
      document.getElementById('dotO').className = 'dot' + (oConn ? ' on' : '');
      paintAvatar(document.getElementById('avaX'), avatars.X);
      paintAvatar(document.getElementById('avaO'), avatars.O);
      paintAvatar(document.getElementById('scoreAvaX'), avatars.X);
      paintAvatar(document.getElementById('scoreAvaO'), avatars.O);
      const chatSubEl = document.getElementById('chatSub');
      if (chatSubEl) {
        chatSubEl.textContent = (xConn && oConn)
          ? (nameX + ' e ' + nameO + ' estão online')
          : 'Converse com o outro jogador';
      }

      // placar / troféu
      document.getElementById('scoreNameX').textContent = (champion === 'X' ? '🏆 ' : '') + nameX;
      document.getElementById('scoreNameO').textContent = (champion === 'O' ? '🏆 ' : '') + nameO;
      document.getElementById('scoreX').textContent = scores.X || 0;
      document.getElementById('scoreO').textContent = scores.O || 0;
      const leader = (scores.X || 0) > (scores.O || 0) ? 'X' : ((scores.O || 0) > (scores.X || 0) ? 'O' : '');
      document.getElementById('scoreBoxX').className = 'score-box' + ((champion === 'X' || leader === 'X') ? ' leader' : '');
      document.getElementById('scoreBoxO').className = 'score-box' + ((champion === 'O' || leader === 'O') ? ' leader' : '');
      // contador único e progressivo: 1 de 10, 2 de 10... até acabar
      document.getElementById('matchCount').textContent = Math.min(rounds + 1, target) + ' de ' + target;

      // seletor de quantidade de partidas do campeonato (3, 5 ou 10)
      document.querySelectorAll('.target-chip').forEach(btn => {
        const val = Number(btn.dataset.target);
        btn.classList.toggle('active', val === target);
        btn.disabled = !canChangeTarget || !state.symbol;
      });
      document.getElementById('targetNote').textContent = !state.symbol
        ? 'Só jogadores escolhem'
        : (!canChangeTarget ? 'Zerar placar p/ mudar' : '');

      const trophyBanner = document.getElementById('trophyBanner');
      const rollArea = document.getElementById('rollArea');
      const resetBtn = document.getElementById('resetBtn');
      if (over) {
        const trophyIcon = document.getElementById('trophyIcon');
        const trophyTitle = document.getElementById('trophyTitle');
        const trophySub = document.getElementById('trophySub');
        const trophyAva = document.getElementById('trophyAva');
        const trophyCrown = document.getElementById('trophyCrown');
        if (champion) {
          const cName = champion === 'X' ? nameX : nameO;
          trophyIcon.textContent = '🏆';
          trophyTitle.textContent = cName + ' é o campeão!';
          trophySub.textContent = target + ' partidas! Toque em “Zerar placar” para começar outro campeonato.';
          if (trophyAva) { trophyAva.style.display = 'inline-grid'; paintAvatar(trophyAva, avatars[champion]); }
          if (trophyCrown) trophyCrown.style.display = 'block';
          if (confettiChampion !== champion) { spawnConfetti(); confettiChampion = champion; }
        } else {
          trophyIcon.textContent = '🤝';
          trophyTitle.textContent = 'Empate no campeonato!';
          trophySub.textContent = 'Placar empatado em ' + (scores.X || 0) + ' a ' + (scores.O || 0) +
            '. Toque em “Zerar placar” para começar outro.';
          if (trophyAva) trophyAva.style.display = 'none';
          if (trophyCrown) trophyCrown.style.display = 'none';
        }
        trophyBanner.style.display = 'block';
        rollArea.classList.add('over');
        resetBtn.disabled = true;
      } else {
        trophyBanner.style.display = 'none';
        rollArea.classList.remove('over');
        resetBtn.disabled = false;
      }
      if (!over || !champion) {
        if (confettiChampion !== null) { clearConfetti(); confettiChampion = null; }
      }

      // tabuleiro
      const winSet = new Set(s.winningLine || []);
      cells.forEach((cell, i) => {
        const v = (s.board && s.board[i]) || '';
        cell.textContent = v;
        cell.className = 'cell' + (v ? ' ' + v.toLowerCase() : '') + (winSet.has(i) ? ' win' : '');
        const myTurn = !!state.symbol && s.turn === state.symbol && !s.winner && !over && !rolling;
        cell.disabled = !!v || !!s.winner || over || !myTurn;
      });

      // dado / sorteio
      const rollBtn = document.getElementById('rollBtn');
      const rollHint = document.getElementById('rollHint');
      const rollResult = document.getElementById('rollResult');
      const nextIn = (s.nextRollIn === null || s.nextRollIn === undefined) ? null : Number(s.nextRollIn);

      if (roll.rolled && !rolling) {
        const starterName = s.names[roll.starter] || ('Jogador ' + roll.starter);
        rollResult.innerHTML = 'X tirou <strong>' + roll.X + '</strong> · O tirou <strong>' + roll.O + '</strong><br>Começa: <strong>' +
          escapeHtml(starterName) + '</strong> (' + roll.starter + ')';
      } else {
        rollResult.innerHTML = '';
      }

      if (over) {
        rolling = false;
        clearTimeout(rollingTimer);
        rollBtn.textContent = '🎲';
        rollBtn.classList.remove('rolling');
        rollBtn.disabled = true;
      } else if (rolling) {
        rollBtn.classList.add('rolling');
        rollBtn.disabled = true;
        rollHint.textContent = 'Rolando...';
        if (autoAnim) {
          clearTimeout(rollingTimer);
          rollingTimer = setTimeout(() => {
            rolling = false;
            if (state.server) render(state.server);
          }, 950);
        }
      } else if (roll.rolled && s.winner === 'draw') {
        rolling = false;
        rollBtn.textContent = '🎲';
        rollBtn.classList.remove('rolling');
        rollBtn.disabled = true;
        rollHint.textContent = 'Deu velha! Toque em Nova partida.';
      } else if (roll.rolled && (s.winner === 'X' || s.winner === 'O')) {
        // Houve vencedor: o dado sorteia sozinho quem começa a próxima partida
        rolling = false;
        rollBtn.textContent = '🎲';
        rollBtn.classList.remove('rolling');
        rollBtn.disabled = true;
        if (nextIn !== null && nextIn > 0) {
          rollHint.textContent = 'Próxima partida em ' + Math.ceil(nextIn) + 's...';
        } else if (!bothConnected) {
          rollHint.textContent = state.symbol ? 'Aguardando o outro jogador...' : 'Aguardando os jogadores...';
        } else {
          rollHint.textContent = 'Sorteando quem começa...';
        }
      } else if (roll.rolled) {
        rolling = false;
        rollBtn.textContent = '🎲';
        rollBtn.classList.remove('rolling');
        rollBtn.disabled = true;
        rollHint.textContent = 'Sorteio feito!';
      } else {
        rollBtn.textContent = '🎲';
        rollBtn.classList.remove('rolling');
        if (!bothConnected) {
          rollBtn.disabled = true;
          rollHint.textContent = state.symbol ? 'Aguardando o outro jogador...' : 'Aguardando uma vaga...';
        } else if (!state.symbol) {
          rollBtn.disabled = true;
          rollHint.textContent = 'Aguardando um jogador rolar o dado...';
        } else {
          rollBtn.disabled = false;
          rollHint.textContent = 'Toque no dado para começar';
        }
      }

      // status
      let msg = '';
      if (rolling) {
        msg = 'Sorteando quem começa...';
      } else if (over) {
        if (champion) {
          const cName = champion === 'X' ? nameX : nameO;
          msg = '🏆 <strong>' + escapeHtml(cName) + '</strong> é o campeão! Toque em “Zerar placar” para começar outro.';
        } else {
          msg = '🤝 Empate no campeonato! Toque em <strong>Zerar placar</strong> para começar outro.';
        }
      } else if (!roll.rolled) {
        if (!bothConnected) {
          msg = state.symbol ? 'Aguardando o outro jogador entrar...' : 'Aguardando uma vaga...';
        } else if (state.symbol) {
          msg = 'Pronto! Toque no dado para começar.';
        } else {
          msg = 'Sala cheia: você está assistindo. Aguarde uma vaga.';
        }
      } else if (s.winner === 'draw') {
        msg = 'Deu velha! Toque em <strong>Nova partida</strong> para jogar de novo.';
      } else if (s.winner === 'X' || s.winner === 'O') {
        const winnerName = s.winner === 'X' ? nameX : nameO;
        const iWon = state.symbol === s.winner;
        const who = iWon ? 'Você venceu!' : '<strong>' + escapeHtml(winnerName) + '</strong> (' + s.winner + ') venceu!';
        if (nextIn !== null && nextIn > 0) {
          msg = who + ' Nova partida em ' + Math.ceil(nextIn) + 's...';
        } else if (!bothConnected) {
          msg = who + (state.symbol ? ' Aguardando o outro jogador...' : '');
        } else if (state.symbol) {
          msg = who + ' Sorteando quem começa a próxima partida...';
        } else {
          msg = who;
        }
      } else {
        const turnName = s.turn === 'X' ? nameX : nameO;
        if (!state.symbol) {
          msg = 'Você está assistindo. Vez de <strong>' + escapeHtml(turnName) + '</strong> (' + s.turn + ').';
        } else if (s.turn === state.symbol) {
          msg = 'Sua vez, <strong>' + escapeHtml(turnName) + '</strong>!';
        } else {
          msg = 'Vez de <strong>' + escapeHtml(turnName) + '</strong> (' + s.turn + ')...';
        }
      }
      statusEl.innerHTML = msg;
      statusEl.className = 'status' + ((!over && !rolling && bothConnected && !roll.rolled && !!state.symbol) ? ' ready' : '');
      updateChat(s, messages);
      requestAnimationFrame(fitBoard);
    }

    // ---------- chat entre os jogadores ----------
    const chatOverlay = document.getElementById('chatOverlay');
    const chatMsgsEl = document.getElementById('chatMsgs');
    const chatInputEl = document.getElementById('chatInput');
    const chatBadgeEl = document.getElementById('chatBadge');
    const chatSendEl = document.getElementById('chatSend');

    function updateChatButton() {
      chatBadgeEl.hidden = unreadChat <= 0;
      chatBadgeEl.textContent = unreadChat > 99 ? '99+' : String(unreadChat);
    }

    function renderChatMessages(messages) {
      const lastId = messages.length ? messages[messages.length - 1].id : 0;
      const avNow = getAvatars();
      const key = messages.length + ':' + lastId + ':' + (state.symbol || '') + ':' + avNow.X + '-' + avNow.O;
      if (key === chatRenderedKey) return;
      chatRenderedKey = key;
      chatMsgsEl.innerHTML = '';
      if (!messages.length) {
        const empty = document.createElement('div');
        empty.className = 'chat-empty';
        empty.textContent = 'Nenhuma mensagem ainda. Combinem quantas partidas vão jogar!';
        chatMsgsEl.appendChild(empty);
        return;
      }
      messages.forEach(m => {
        const row = document.createElement('div');
        row.className = 'chat-msg' + (state.symbol && m.symbol === state.symbol ? ' me' : '');
        const avaEl = document.createElement('span');
        avaEl.className = 'ava s24 chat-ava ' + (m.symbol === 'X' ? 'x' : 'o');
        const face = document.createElement('span');
        face.className = 'face';
        avaEl.appendChild(face);
        paintAvatar(avaEl, avNow[m.symbol === 'X' ? 'X' : 'O']);
        const bubble = document.createElement('div');
        bubble.className = 'chat-bubble';
        const who = document.createElement('div');
        who.className = 'chat-who ' + (m.symbol === 'X' ? 'x' : 'o');
        who.textContent = (m.name || ('Jogador ' + m.symbol)) + ' (' + m.symbol + ')';
        const body = document.createElement('div');
        body.className = 'chat-text';
        body.textContent = m.text;
        bubble.appendChild(who);
        bubble.appendChild(body);
        row.appendChild(avaEl);
        row.appendChild(bubble);
        chatMsgsEl.appendChild(row);
      });
      chatMsgsEl.scrollTop = chatMsgsEl.scrollHeight;
    }

    function updateChat(s, messages) {
      const maxId = messages.reduce((mx, m) => Math.max(mx, Number(m.id) || 0), 0);
      if (!chatInitialized) {
        chatInitialized = true;
        lastChatId = maxId;
      } else if (maxId < lastChatId) {
        // chat foi limpo (novo campeonato)
        lastChatId = maxId;
        unreadChat = 0;
      } else {
        let lastOther = null;
        messages.forEach(m => {
          const id = Number(m.id) || 0;
          if (id > lastChatId && m.symbol !== state.symbol) {
            if (!chatOpen) unreadChat++;
            lastOther = m;
          }
        });
        lastChatId = maxId;
        if (lastOther && !chatOpen) {
          showError('💬 ' + (lastOther.name || 'Jogador') + ': ' + lastOther.text, true);
        }
      }
      updateChatButton();
      renderChatMessages(messages);
      const canSend = !!state.symbol;
      chatInputEl.disabled = !canSend;
      chatSendEl.disabled = !canSend;
      chatInputEl.placeholder = canSend ? 'Escreva uma mensagem...' : 'Só jogadores podem enviar mensagens';
    }

    function openChat() {
      chatOpen = true;
      chatOverlay.classList.add('show');
      chatOverlay.setAttribute('aria-hidden', 'false');
      unreadChat = 0;
      updateChatButton();
      if (state.server) renderChatMessages(state.server.messages || []);
      requestAnimationFrame(() => { chatMsgsEl.scrollTop = chatMsgsEl.scrollHeight; });
      if (state.symbol) setTimeout(() => { try { chatInputEl.focus(); } catch (e) {} }, 80);
    }

    function closeChat() {
      chatOpen = false;
      chatOverlay.classList.remove('show');
      chatOverlay.setAttribute('aria-hidden', 'true');
      if (document.activeElement === chatInputEl) chatInputEl.blur();
    }

    async function sendChat() {
      if (!state.symbol) { showError('Apenas jogadores podem enviar mensagens.'); return; }
      const text = chatInputEl.value.trim();
      if (!text) return;
      try {
        const data = await api('/chat', { token: state.token, text });
        if (!data.ok) { showError(data.error || 'Não foi possível enviar a mensagem.'); return; }
        chatInputEl.value = '';
        showError('');
        render(data.state);
        chatMsgsEl.scrollTop = chatMsgsEl.scrollHeight;
      } catch (e) {
        showError('Falha ao enviar a mensagem.');
      }
    }

    function escapeHtml(str) {
      return String(str).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    cells.forEach(cell => {
      cell.addEventListener('click', async () => {
        const idx = Number(cell.dataset.i);
        if (!state.symbol) { showError('Você está assistindo (a sala está cheia).'); return; }
        try {
          const data = await api('/move', { token: state.token, index: idx });
          if (!data.ok) { showError(data.error || 'Jogada inválida.'); return; }
          showError('');
          render(data.state);
        } catch (e) {
          showError('Falha ao enviar jogada.');
        }
      });
    });

    document.getElementById('resetBtn').addEventListener('click', async () => {
      if (!state.symbol) { showError('Apenas jogadores podem iniciar uma nova partida.'); return; }
      const data = await api('/reset', { token: state.token });
      if (data.ok) { showError(''); render(data.state); }
      else showError(data.error || 'Não foi possível iniciar uma nova partida.');
    });

    document.getElementById('resetScoreBtn').addEventListener('click', async () => {
      if (!state.symbol) { showError('Apenas jogadores podem zerar o placar.'); return; }
      const data = await api('/reset_score', { token: state.token });
      if (data.ok) { showError(''); render(data.state); }
      else showError(data.error || 'Não foi possível zerar o placar.');
    });

    // seletor de quantidade de partidas
    document.querySelectorAll('.target-chip').forEach(btn => {
      btn.addEventListener('click', async () => {
        if (!state.symbol) { showError('Apenas jogadores podem escolher a quantidade de partidas.'); return; }
        if (btn.disabled) return;
        const newTarget = Number(btn.dataset.target);
        try {
          const data = await api('/target', { token: state.token, target: newTarget });
          if (data.ok) { showError(''); render(data.state); }
          else showError(data.error || 'Não foi possível mudar a quantidade de partidas.');
        } catch (e) {
          showError('Falha ao mudar a quantidade de partidas.');
        }
      });
    });

    // chat
    document.getElementById('chatBtn').addEventListener('click', openChat);
    document.getElementById('chatClose').addEventListener('click', closeChat);
    chatSendEl.addEventListener('click', sendChat);
    chatInputEl.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); sendChat(); }
    });
    chatOverlay.addEventListener('click', e => {
      if (e.target === chatOverlay) closeChat();
    });
    window.addEventListener('keydown', e => {
      if (e.key === 'Escape' && chatOpen) closeChat();
      if (e.key === 'Escape' && avatarSheetOpen) closeAvatarSheet();
    });

    document.getElementById('copyLink').addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(window.location.href);
        showError('Link copiado!', true);
      } catch (e) {
        prompt('Copie o link:', window.location.href);
      }
    });

    document.getElementById('saveName').addEventListener('click', async () => {
      state.name = nameInput.value.trim().slice(0, 20);
      localStorage.setItem('ttt_name', state.name);
      await join(true);
      showError('Nome salvo.', true);
    });

    document.getElementById('rollBtn').addEventListener('click', async () => {
      if (!state.symbol) { showError('Apenas jogadores podem rolar o dado.'); return; }
      if (rolling) return;
      hideJoinAlert();
      unlockAudio();
      rolling = true;
      const btn = document.getElementById('rollBtn');
      btn.classList.add('rolling');
      btn.disabled = true;
      document.getElementById('rollHint').textContent = 'Rolando...';
      statusEl.textContent = 'Sorteando quem começa...';
      await new Promise(r => setTimeout(r, 900));
      try {
        const data = await api('/roll', { token: state.token });
        rolling = false;
        if (!data.ok) {
          showError(data.error || 'Não foi possível rolar o dado.');
          await join(true);
          return;
        }
        showError('');
        render(data.state);
      } catch (e) {
        rolling = false;
        showError('Falha ao rolar o dado.');
        const btn2 = document.getElementById('rollBtn');
        btn2.classList.remove('rolling');
        await join(true);
      }
    });

    // Ao fechar/recarregar a página, avisa o servidor para liberar a vaga na hora.
    function leaveOnExit() {
      if (!state.token || !state.symbol) return;
      try {
        const payload = JSON.stringify({ token: state.token });
        if (navigator.sendBeacon) {
          navigator.sendBeacon('/leave', payload);
        } else {
          fetch('/leave', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: payload,
            keepalive: true
          });
        }
      } catch (e) {}
    }
    window.addEventListener('pagehide', leaveOnExit);

    // Aba em segundo plano não segura vaga: ao sair da tela libera o lugar,
    // ao voltar entra de novo (primeiro que estiver com o jogo aberto = X).
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        leaveOnExit();
      } else {
        join();
      }
    });

    join();
    setInterval(() => { if (!document.hidden) join(true); }, 1000);
    requestAnimationFrame(fitBoard);
  </script>
</body>
</html>
"""

if __name__ == "__main__":
    lan_ip = get_lan_ip()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("=" * 56)
    print("  JOGO DA VELHA - REDE LOCAL")
    print("=" * 56)
    print(f"  No seu computador:  http://localhost:{PORT}")
    print(f"  Na rede local:      http://{lan_ip}:{PORT}")
    print()
    print("  Compartilhe o link da rede local com a outra pessoa.")
    print("  Os dois precisam estar na mesma rede (Wi-Fi/LAN).")
    print("  Para parar: Ctrl+C")
    print("=" * 56)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")
