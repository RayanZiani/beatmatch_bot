import argparse
import base64
import collections
import json
import logging
import random
import string
import time

import requests
import websocket


logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

# ── Server endpoints ────────────────────────────────────────────────────────
BASE_HTTP = "https://beatmatch-29fe0b0fb563.herokuapp.com"
BASE_WS   = "wss://beatmatch-29fe0b0fb563.herokuapp.com"
SOCKET_IO_PATH = "/socket.io/"
JOIN_PATH      = "/moodtracker/{dj_url}/join"   # format with dj_url
NAMESPACE      = "/moodtracker"

# ── Frontend origin (sent as Origin / Referer headers) ──────────────────────
ORIGIN = "https://www.beatmatch.fr"

# ── Default CLI values (override via --dj-url) ──────────────────────────────
# Set this to the DJ slug visible in the beatmatch.fr URL:
#   https://www.beatmatch.fr/dj/<DJ_URL>/moodtracker
DEFAULT_DJ_URL = "Le_Phoenix_By_XS"

# ── Request settings ────────────────────────────────────────────────────────
USER_AGENT     = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:151.0) Gecko/20100101 Firefox/151.0"
HTTP_TIMEOUT   = 20   # seconds
WS_TIMEOUT     = 20   # seconds for initial connection
PROBE_TIMEOUT  = 3.0  # seconds waiting for 3probe
NAMESPACE_TIMEOUT = 3.0  # seconds waiting for namespace ack
INIT_TIMEOUT   = 0.8  # seconds per packet while reading init state
ACK_TIMEOUT    = 1.2  # seconds per packet while reading vote ack
INIT_READ_TRIES = 6   # max packets to read looking for init
ACK_READ_TRIES  = 3   # max packets to read looking for vote ack


class BeatmatchJoinError(RuntimeError):
    def __init__(self, message: str, *, permanent_ban: bool = False):
        super().__init__(message)
        self.permanent_ban = permanent_ban


def _mask_bearer(token_value: str) -> str:
    if not token_value:
        return token_value

    if not token_value.startswith("Bearer "):
        return token_value

    raw = token_value[len("Bearer ") :]
    if len(raw) <= 12:
        return "Bearer ***"

    return f"Bearer {raw[:6]}...{raw[-6:]}"


def _mask_auth_header_line(header_line: str) -> str:
    prefix = "Authorization: "
    if not header_line.startswith(prefix):
        return header_line

    return f"{prefix}{_mask_bearer(header_line[len(prefix):])}"


def _log_http_request(method: str, url: str, headers: dict, body: dict | None = None) -> None:
    safe_headers = dict(headers)
    if "Authorization" in safe_headers:
        safe_headers["Authorization"] = _mask_bearer(safe_headers["Authorization"])

    logger.info("HTTP %s %s", method, url)
    logger.info("HTTP headers=%s", json.dumps(safe_headers, ensure_ascii=True))
    if body is not None:
        logger.info("HTTP body=%s", json.dumps(body, ensure_ascii=True))


def _log_http_response(response: requests.Response) -> None:
    logger.info("HTTP response status=%s", response.status_code)
    logger.info("HTTP response body=%s", response.text)


def _log_ws(direction: str, payload: str) -> None:
    preview = payload
    if len(preview) > 500:
        preview = f"{preview[:500]}...<truncated {len(payload) - 500} chars>"
    logger.info("WS %s %s", direction, preview)


def _decode_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        return {}

    payload = parts[1]
    padding = "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload + padding).decode("utf-8")
        return json.loads(decoded)
    except Exception:
        return {}


def _extract_event(packet: str) -> tuple[str, dict] | None:
    prefix = "42/moodtracker,"
    if not packet.startswith(prefix):
        return None

    raw = packet[len(prefix) :]
    try:
        payload = json.loads(raw)
    except Exception:
        return None

    if not isinstance(payload, list) or len(payload) < 2:
        return None
    if not isinstance(payload[0], str) or not isinstance(payload[1], dict):
        return None

    return payload[0], payload[1]


def _find_voter_count(payload: dict, element_id: str) -> int | None:
    def _scan(node):
        if isinstance(node, dict):
            if node.get("id") == element_id and isinstance(node.get("votersIdList"), list):
                return len(node["votersIdList"])
            for value in node.values():
                result = _scan(value)
                if result is not None:
                    return result
        elif isinstance(node, list):
            for value in node:
                result = _scan(value)
                if result is not None:
                    return result
        return None

    return _scan(payload)


def _recv_packet(ws: websocket.WebSocket, print_requests: bool, timeout: float = 2.0) -> str | None:
    ws.settimeout(timeout)
    try:
        packet = ws.recv()
    except Exception:
        return None

    if print_requests:
        _log_ws("RECV", packet)
    return packet


def _send_packet(ws: websocket.WebSocket, payload: str, print_requests: bool) -> None:
    if print_requests:
        _log_ws("SEND", payload)
    ws.send(payload)


def random_pseudo(prefix: str = "pseudo") -> str:
    suffix = "".join(random.choices(string.ascii_letters + string.digits, k=8))
    return f"{prefix}_{suffix}"


def polling_t_value() -> str:
    return f"{int(time.time() * 1000):x}{random.randint(0, 9999):04d}"


def _extract_error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip() or f"HTTP {response.status_code}"

    if isinstance(payload, dict):
        message = payload.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()

    return json.dumps(payload, ensure_ascii=True)


def join_moodtracker(session: requests.Session, dj_url: str, pseudo: str, print_requests: bool) -> str:
    url = f"{BASE_HTTP}{JOIN_PATH.format(dj_url=dj_url)}"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": ORIGIN,
        "Referer": f"{ORIGIN}/",
    }
    payload = {"userPseudo": pseudo, "djUrl": dj_url}

    if print_requests:
        _log_http_request("POST", url, headers, payload)

    response = session.post(url, headers=headers, json=payload, timeout=HTTP_TIMEOUT)
    if print_requests:
        _log_http_response(response)

    if response.status_code >= 400:
        detail = _extract_error_message(response)
        permanent_ban = response.status_code == 403 and "permanently banned" in detail.lower()
        raise BeatmatchJoinError(
            f"Join refuse par le serveur ({response.status_code}): {detail}",
            permanent_ban=permanent_ban,
        )

    data = response.json()

    token = data.get("accessToken")
    if not token:
        raise RuntimeError(f"accessToken absent de la reponse: {data}")

    return token


def create_engineio_sid(session: requests.Session, token: str, print_requests: bool) -> str:
    params = {
        "EIO": 4,
        "transport": "polling",
        "t": polling_t_value(),
    }
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Authorization": f"Bearer {token}",
        "Origin": ORIGIN,
        "Referer": f"{ORIGIN}/",
    }

    url = f"{BASE_HTTP}{SOCKET_IO_PATH}"
    if print_requests:
        _log_http_request("GET", f"{url}?EIO=4&transport=polling&t={params['t']}", headers)

    response = session.get(url, params=params, headers=headers, timeout=HTTP_TIMEOUT)
    if print_requests:
        _log_http_response(response)
    response.raise_for_status()

    payload = response.text
    if not payload.startswith("0"):
        raise RuntimeError(f"Handshake polling inattendu: {payload}")

    handshake = json.loads(payload[1:])
    sid = handshake.get("sid")
    if not sid:
        raise RuntimeError(f"sid absent du handshake: {handshake}")

    return sid


def connect_ws_and_vote(token: str, sid: str, element_id: str, user_id: str, print_requests: bool) -> None:
    ws_url = f"{BASE_WS}{SOCKET_IO_PATH}?EIO=4&transport=websocket&sid={sid}"
    headers = [
        f"User-Agent: {USER_AGENT}",
        f"Authorization: Bearer {token}",
        f"Origin: {ORIGIN}",
        f"Referer: {ORIGIN}/",
    ]

    if print_requests:
        logger.info("WS CONNECT %s", ws_url)
        logger.info("WS headers=%s", json.dumps([_mask_auth_header_line(h) for h in headers]))

    ws = websocket.create_connection(ws_url, header=headers, timeout=WS_TIMEOUT)
    try:
        # Engine.IO websocket upgrade sequence: 2probe -> 3probe -> 5
        _send_packet(ws, "2probe", print_requests)
        probe_response = _recv_packet(ws, print_requests, timeout=PROBE_TIMEOUT)
        if probe_response != "3probe":
            raise RuntimeError(f"Upgrade websocket echec, attendu 3probe, recu: {probe_response}")
        _send_packet(ws, "5", print_requests)

        # Connect to namespace and wait for ack
        _send_packet(ws, f"40{NAMESPACE},", print_requests)
        namespace_ack = _recv_packet(ws, print_requests, timeout=NAMESPACE_TIMEOUT)
        if namespace_ack is not None and not namespace_ack.startswith(f"40{NAMESPACE}"):
            logger.warning("Namespace ack inattendu: %s", namespace_ack)

        # Some servers ping quickly right after namespace connection.
        if namespace_ack == "2":
            _send_packet(ws, "3", print_requests)

        before_count = None
        for _ in range(INIT_READ_TRIES):
            packet = _recv_packet(ws, print_requests, timeout=INIT_TIMEOUT)
            if packet is None:
                break
            if packet == "2":
                _send_packet(ws, "3", print_requests)
                continue

            event = _extract_event(packet)
            if event is None:
                continue
            event_name, data = event
            maybe_count = _find_voter_count(data, element_id)
            if maybe_count is not None:
                before_count = maybe_count
                logger.info("Etat initial (%s): voters=%s", event_name, before_count)
                break

        vote_packet = f'42{NAMESPACE},["elementVoted",{{"elementId":"{element_id}"}}]'
        _send_packet(ws, vote_packet, print_requests)

        # Read a short window for ack/errors from server.
        after_count = None
        for _ in range(ACK_READ_TRIES):
            packet = _recv_packet(ws, print_requests, timeout=ACK_TIMEOUT)
            if packet is None:
                break
            if packet == "2":
                _send_packet(ws, "3", print_requests)

            event = _extract_event(packet)
            if event is None:
                continue
            event_name, data = event
            maybe_count = _find_voter_count(data, element_id)
            if maybe_count is not None:
                after_count = maybe_count
                logger.info("Etat apres vote (%s): voters=%s", event_name, after_count)

        logger.info("Diagnostic vote userId=%s before=%s after=%s", user_id or "?", before_count, after_count)
    finally:
        ws.close()


def run_once(dj_url: str, pseudo_prefix: str, element_id: str, attempt: int, print_requests: bool, proxy: str | None = None) -> str:
    pseudo = random_pseudo(pseudo_prefix)
    logger.info("[%s] pseudo=%s", attempt, pseudo)
    if proxy:
        logger.info("[%s] proxy=%s", attempt, proxy)

    proxies = {"http": proxy, "https": proxy} if proxy else None

    with requests.Session() as session:
        if proxies:
            session.proxies.update(proxies)
        token = join_moodtracker(session=session, dj_url=dj_url, pseudo=pseudo, print_requests=print_requests)
        claims = _decode_jwt_payload(token)
        user_id = claims.get("id", "") if isinstance(claims, dict) else ""
        logger.info("[%s] token userId=%s", attempt, user_id or "?")
        sid = create_engineio_sid(session=session, token=token, print_requests=print_requests)
        logger.info("[%s] nouveau sid=%s", attempt, sid)
        connect_ws_and_vote(token=token, sid=sid, element_id=element_id, user_id=user_id, print_requests=print_requests)
        logger.info("[%s] vote envoye pour elementId=%s", attempt, element_id)

    return sid


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Client Socket.IO Beatmatch: join + nouveau sid + websocket vote"
    )
    parser.add_argument("--dj-url", default=DEFAULT_DJ_URL, help="DJ slug visible dans l'URL beatmatch.fr/dj/<slug>/moodtracker")
    parser.add_argument("--element-id", required=True, help="UUID de l'element a voter")
    parser.add_argument("--pseudo-prefix", default="pseudo", help="Prefixe du pseudo aleatoire")
    parser.add_argument("--count", type=int, default=1, help="Nombre de sessions a lancer")
    parser.add_argument("--delay", type=float, default=0.5, help="Delai entre 2 sessions")
    parser.add_argument("--proxies-file", default=None, help="Fichier texte contenant un proxy par ligne (ex: http://host:port ou socks5://user:pass@host:port)")
    parser.add_argument("--proxies", default=None, help="Liste de proxies separes par des virgules (ex: http://1.2.3.4:8080,http://5.6.7.8:8080)")
    parser.add_argument("--rate-limit", type=int, default=3, help="Nombre max de joins par minute sur la meme IP (defaut: 3, desactive si proxies fournis)")
    parser.add_argument("--print-requests", action="store_true", default=True, help="Affiche les requetes HTTP/WS")
    parser.add_argument("--no-print-requests", action="store_false", dest="print_requests", help="Desactive l'affichage des requetes")
    return parser.parse_args()


def _load_proxies(args: argparse.Namespace) -> list[str]:
    proxies: list[str] = []
    if args.proxies_file:
        try:
            with open(args.proxies_file, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        proxies.append(line)
        except OSError as exc:
            logger.error("Impossible de lire le fichier de proxies: %s", exc)
            raise SystemExit(1) from None
    if args.proxies:
        for p in args.proxies.split(","):
            p = p.strip()
            if p:
                proxies.append(p)
    if proxies:
        logger.info("Proxies charges: %d", len(proxies))
    return proxies


def main() -> None:
    args = parse_args()
    proxy_list = _load_proxies(args)
    all_sids = []
    # Sliding-window timestamps used for IP-based rate limiting (no proxies)
    join_timestamps: collections.deque[float] = collections.deque(maxlen=args.rate_limit)

    try:
        for i in range(1, args.count + 1):
            proxy = proxy_list[(i - 1) % len(proxy_list)] if proxy_list else None

            if not proxy_list and args.rate_limit > 0:
                if len(join_timestamps) == args.rate_limit:
                    elapsed = time.time() - join_timestamps[0]
                    if elapsed < 60.0:
                        wait = 60.0 - elapsed + 0.5  # 0.5s safety margin
                        logger.info("Rate limit atteint (%d/min), attente %.1fs avant vote [%d]", args.rate_limit, wait, i)
                        time.sleep(wait)

            sid = run_once(
                dj_url=args.dj_url,
                pseudo_prefix=args.pseudo_prefix,
                element_id=args.element_id,
                attempt=i,
                print_requests=args.print_requests,
                proxy=proxy,
            )
            all_sids.append(sid)
            if not proxy_list:
                join_timestamps.append(time.time())

            if i < args.count and args.delay > 0:
                time.sleep(args.delay)
    except BeatmatchJoinError as exc:
        if exc.permanent_ban:
            logger.error("Execution stoppee: %s", exc)
        else:
            logger.error("Echec de join: %s", exc)
        raise SystemExit(1) from None

    logger.info("Sessions terminees. sids obtenus: %s", all_sids)


if __name__ == "__main__":
    main()
