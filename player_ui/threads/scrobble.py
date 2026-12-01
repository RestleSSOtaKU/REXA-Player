"""Last.fm scrobble worker for REXA player."""
import time
from PySide6.QtCore import QThread, Signal

from ._common import APP_VERSION, LFM_API_KEY, LFM_API_SECRET, _urlopen_resilient


class ScrobbleWorker(QThread):
    status_msg = Signal(str)

    def __init__(self, cfg, action, meta=None, parent=None):
        super().__init__(parent)
        self.cfg = dict(cfg or {})
        self.action = action
        self.meta = dict(meta or {})

    @staticmethod
    def _lfm_sig(params, secret):
        import hashlib
        raw = "".join(f"{k}{params[k]}" for k in sorted(params.keys())) + secret
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def _call_lfm(self, params, secret, post=True):
        import json, urllib.request, urllib.parse, urllib.error
        p = {k: str(v) for k, v in params.items() if v is not None}
        p["api_sig"] = self._lfm_sig(p, secret)
        p["format"] = "json"
        q = urllib.parse.urlencode(p)
        hdrs = {"User-Agent": f"REXA-Player/{APP_VERSION}", "Content-Type": "application/x-www-form-urlencoded"}
        api_base = "https://" + ".".join(("ws", "audioscrobbler", "com")) + "/2.0/"
        req = urllib.request.Request(api_base, data=q.encode("utf-8"), headers=hdrs) if post else urllib.request.Request(f"{api_base}?{q}", headers={"User-Agent": hdrs["User-Agent"]})
        try:
            with _urlopen_resilient(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
        except urllib.error.HTTPError as he:
            raw = he.read().decode("utf-8", errors="replace").strip()
        if not raw.startswith("{"):
            return {"error": -1, "message": f"HTTP non-JSON ({raw[:48]})"}
        return json.loads(raw)

    def run(self):
        import webbrowser, urllib.parse
        key = LFM_API_KEY.strip()
        sec = LFM_API_SECRET.strip()
        if self.action == "browser_auth":
            if not key or not sec:
                self.status_msg.emit("Enter Last.fm API Key & Secret first.")
                return
            try:
                tok_res = self._call_lfm({"method": "auth.getToken", "api_key": key}, sec, post=False)
                token = tok_res.get("token", "")
                if not token:
                    self.status_msg.emit(f"Last.fm error: {tok_res.get('message', 'No token')}")
                    return
                auth_url = urllib.parse.urlunparse(("https", "www.last.fm", "/api/auth/", "", f"api_key={key}&token={token}", ""))
                webbrowser.open(auth_url)
                self.status_msg.emit("Approve REXA in your browser...")
                for _ in range(48):
                    if self.isInterruptionRequested():
                        return
                    self.msleep(2500)
                    sess_res = self._call_lfm({"method": "auth.getSession", "api_key": key, "token": token}, sec, post=False)
                    sess = sess_res.get("session")
                    if sess and sess.get("key"):
                        self.status_msg.emit(f"LFM_OK:{sess.get('name', '')}:{sess['key']}")
                        return
                    if sess_res.get("error") not in (None, 14):
                        self.status_msg.emit(f"Last.fm error: {sess_res.get('message', 'Auth failed')}")
                        return
                self.status_msg.emit("Browser approval timed out — click Connect again.")
            except Exception as e:
                self.status_msg.emit(f"Last.fm error: {e}")
            return

        sk = (self.cfg.get("lfm_sk") or "").strip()
        artist = (self.meta.get("artist") or "").strip()
        title = (self.meta.get("title") or "").strip()
        if not (self.cfg.get("lfm_enabled") and key and sec and sk and artist and title) or artist == "Unknown Artist":
            return
        try:
            params = {"method": "track.updateNowPlaying" if self.action == "now_playing" else "track.scrobble", "api_key": key, "sk": sk, "artist": artist, "track": title}
            album = (self.meta.get("album") or "").strip()
            dur = int(self.meta.get("duration") or 0)
            if album: params["album"] = album
            if dur > 0: params["duration"] = str(dur)
            if self.action == "scrobble": params["timestamp"] = str(int(self.meta.get("timestamp") or time.time()))
            res = self._call_lfm(params, sec, post=True)
            if "error" in res:
                self.status_msg.emit(f"Last.fm error {res.get('error')}: {res.get('message', '')}")
            elif self.action == "scrobble":
                self.status_msg.emit(f"Scrobbled ✓ {artist} — {title}")
            elif self.action == "now_playing":
                self.status_msg.emit(f"Now Playing ♪ {artist} — {title}")
        except Exception as e:
            self.status_msg.emit(f"Scrobble error: {e}")
