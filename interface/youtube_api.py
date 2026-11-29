"""Desktop YouTube OAuth and a fixed-host YouTube Data API client."""
import base64
import ctypes
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import time
import urllib.error
import urllib.parse as url
import urllib.request as http
import webbrowser

GOOGLE = "https://www.googleapis.com"
API = GOOGLE + "/youtube/v3/"
UPLOAD = GOOGLE + "/upload/youtube/v3/"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube"
READ = SCOPE + ".readonly"
UPLOAD_SCOPE = SCOPE + ".upload"
SCHEDULE = SCOPE + ".force-ssl"
UPLOAD_GRANT = frozenset((READ, UPLOAD_SCOPE))
VALID_SCOPES = UPLOAD_GRANT | {SCHEDULE}
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}\Z")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
RETRY = {429, 500, 502, 503, 504}

class Hold(RuntimeError):
    pass

class Rejected(Hold):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)

class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def transport(endpoint, method="GET", data=None, headers=None, timeout=60):
    req = http.Request(endpoint, data, headers or {}, method=method)
    try:
        with http.build_opener(NoRedirect).open(req, timeout=timeout) as response:
            return response.status, response.headers, response.read(8 * 1024**2)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers, error.read(8192)
    except (TimeoutError, OSError) as error:
        raise Hold("YouTube connection interrupted. Keep the saved checkpoint.") from None

def query(endpoint, values):
    return endpoint + "?" + url.urlencode(values)

def encode(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

def checked(reply):
    status, _, body = reply
    if status in (200, 201):
        return json.loads(body)
    reason = ""
    try:
        reason = json.loads(body)["error"]["errors"][0]["reason"]
    except (KeyError, IndexError, ValueError, TypeError):
        pass
    reason = reason if isinstance(reason,str) and re.fullmatch(r"[A-Za-z0-9_]{1,60}", reason) else ""
    if reason in {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}:
        raise Rejected(status,f"YouTube stopped this queue ({reason}). Resume when the limit resets.")
    raise Rejected(status,f"YouTube request held (HTTP {status}{', '+reason if reason else ''}).")

class Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

def dpapi(data, decrypt=False):
    """Windows current-user protection. Raw tokens and session URLs never go to disk."""
    buffer = (ctypes.c_byte * len(data)).from_buffer_copy(data)
    incoming = Blob(len(data), buffer)
    outgoing = Blob()
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    if decrypt:
        ok = dll.CryptUnprotectData(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing))
    else:
        ok = dll.CryptProtectData(ctypes.byref(incoming), "VlogSync YouTube", None, None, None, 1, ctypes.byref(outgoing))
    if not ok:
        raise Hold("Windows cannot open the local YouTube grant for this account.")
    try:
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(ctypes.cast(outgoing.pbData, ctypes.c_void_p))

def client_file(path):
    """Read only the desktop credential fields and always use Google's fixed endpoints."""
    d = json.loads(Path(path).read_bytes()).get("installed", {})
    ident, secret = d.get("client_id"), d.get("client_secret")
    if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+\.apps\.googleusercontent\.com", ident) or not isinstance(secret, str) or not secret:
        raise ValueError("Choose the JSON for a Google OAuth Desktop app.")
    return {"client_id": ident, "client_secret": secret}

def exchange(fields):
    code, _, body = transport(TOKEN, "POST", url.urlencode(fields).encode(),
                              {"Content-Type": "application/x-www-form-urlencoded"}, timeout=25)
    if code != 200:
        raise Hold("Google authorization expired or was declined. Reconnect the same channel; keep upload checkpoints.")
    return json.loads(body)

def consent(client, scopes):
    if not scopes or not set(scopes) <= VALID_SCOPES:
        raise ValueError("Unexpected OAuth scope.")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = url.urlsplit(self.path)
            args = url.parse_qs(parts.query)
            if parts.path != "/callback" or not hmac.compare_digest(args.get("state", [""])[0], state):
                self.send_error(404)
                return
            result.update(args)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"You can close this tab and return to VlogSync.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        server.timeout = 1
        webbrowser.open(query(AUTH, dict(client_id=client["client_id"], redirect_uri=redirect,
            response_type="code", scope=" ".join(sorted(scopes)), access_type="offline", prompt="consent",
            state=state, code_challenge=challenge, code_challenge_method="S256")))
        until = time.monotonic() + 300
        while not result and time.monotonic() < until:
            server.handle_request()
    if "code" not in result:
        raise Hold("YouTube authorization was not completed.")
    result = exchange(client | dict(code=result["code"][0], redirect_uri=redirect,
                                   code_verifier=verifier, grant_type="authorization_code"))
    if set(result.get("scope", "").split()) != set(scopes) or not result.get("refresh_token"):
        raise Hold("Google did not grant the exact requested scopes and an offline token.")
    return result

class Authorized:
    def __init__(self, grant, initial=None):
        self.grant = grant
        self.access = initial or {}
        self.expiry = time.monotonic() + self.access.get("expires_in", 0)

    def headers(self):
        if time.monotonic() + 120 >= self.expiry:
            self.access = exchange(self.grant["client"] | dict(grant_type="refresh_token",
                                                               refresh_token=self.grant["refresh_token"]))
            self.expiry = time.monotonic() + self.access["expires_in"]
        return {"Authorization": "Bearer " + self.access["access_token"]}

    def call(self, endpoint, method="GET", data=None, headers=None, timeout=60):
        return transport(endpoint, method, data, self.headers() | (headers or {}), timeout)

def session_endpoint(value):
    p = url.urlsplit(value or "")
    if (p.scheme != "https" or p.netloc != "www.googleapis.com" or p.fragment
            or p.path != "/upload/youtube/v3/videos" or not url.parse_qs(p.query).get("upload_id")):
        raise Hold("Unexpected YouTube resumable session URL.")
    return value

class YouTube:
    def __init__(self, call):
        self.call = call

    def read(self, kind, **params):
        return checked(self.call(query(API + kind, params)))

    def channel(self, expected=None):
        data = self.read("channels", part="id,snippet,contentDetails", mine="true")
        if len(data.get("items", [])) != 1 or data.get("nextPageToken"):
            raise Hold("The OAuth grant did not identify exactly one YouTube channel.")
        c = data["items"][0]
        if not CHANNEL_ID.fullmatch(c.get("id", "")) or (expected and c["id"] != expected):
            raise Hold("Connected YouTube channel differs from the channel pinned by the operator.")
        return {"id": c["id"], "title": c["snippet"]["title"],
                "uploads": c["contentDetails"]["relatedPlaylists"]["uploads"]}

    def videos(self, ids, owned):
        answer = self.read("videos", part="id,snippet,status,processingDetails",
                           id=",".join(ids)).get("items", [])
        if {x["id"] for x in answer} != set(ids):
            raise Hold("YouTube returned an incomplete channel inventory. Review in Studio.")
        if any(x["snippet"]["channelId"] != owned for x in answer):
            raise Hold("A video does not belong to the verified channel.")
        return answer

    def inventory(self, channel):
        result = []
        page, tokens, ids_seen = "", set(), set()
        while True:
            params = dict(part="contentDetails", playlistId=channel["uploads"], maxResults=50)
            data = self.read("playlistItems", **(params | {"pageToken": page} if page else params))
            ids = [x["contentDetails"]["videoId"] for x in data.get("items", [])]
            if len(set(ids)) != len(ids) or ids_seen.intersection(ids):
                raise Hold("YouTube inventory changed while browsing it. Refresh the review.")
            ids_seen.update(ids)
            if ids:
                result.extend(self.videos(ids, channel["id"]))
            page = data.get("nextPageToken")
            if not page:
                return result
            if page in tokens or len(tokens) >= 1000:
                raise Hold("Unable to establish a complete channel inventory.")
            tokens.add(page)

    def begin(self, metadata, size):
        assert metadata["status"]["privacyStatus"] == "private" and "publishAt" not in metadata["status"]
        status, headers, _ = response = self.call(query(UPLOAD + "videos",
            {"part": "snippet,status", "uploadType": "resumable", "notifySubscribers": "false"}), "POST",
            encode(metadata), {"Content-Type": "application/json", "X-Upload-Content-Type": "video/mp4",
                               "X-Upload-Content-Length": str(size)})
        if status not in (200, 201):
            checked(response)
        return session_endpoint(headers.get("Location"))

    def upload_chunk(self, session, size, data=b"", offset=None):
        span = f"bytes */{size}" if offset is None else f"bytes {offset}-{offset+len(data)-1}/{size}"
        return self.call(session_endpoint(session), "PUT", data,
                         {"Content-Type": "video/mp4", "Content-Range": span}, timeout=120)

    def thumbnail(self, id_, data, mime):
        return checked(self.call(query(UPLOAD+"thumbnails/set", {"videoId": id_, "uploadType": "media"}),
                                 "POST", data, {"Content-Type": mime}))

    def schedule(self, id_, old, future):
        return self._private_status(id_, old, future)

    def clear_schedule(self, id_, old):
        if old.get("privacyStatus") != "private" or not old.get("publishAt"):
            raise Hold("Only a verified private scheduled video can be unscheduled.")
        return self._private_status(id_, old, None)

    def _private_status(self, id_, old, future):
        mutable = ("license", "embeddable", "publicStatsViewable", "selfDeclaredMadeForKids", "containsSyntheticMedia")
        status = {k: old[k] for k in mutable if k in old}
        status["privacyStatus"] = "private"
        if future is not None:
            status["publishAt"] = future
        # No automatic retry. If the response is lost, independently reconcile the same ID.
        return checked(self.call(query(API+"videos", {"part": "status"}), "PUT",
                                 encode(dict(id=id_, status=status)), {"Content-Type": "application/json"}, timeout=20))
