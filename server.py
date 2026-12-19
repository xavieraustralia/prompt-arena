"""Prompt Arena game server.

Run on your laptop:      python server.py            (matches run in a Daytona sandbox if DAYTONA_API_KEY is set)
Host it on Daytona:      python deploy_daytona.py     (the whole server runs inside a Daytona sandbox)

Then open http://localhost:8000 (or the Daytona preview link).
"""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import brain

load_dotenv()
HERE = Path(__file__).parent
ENGINE = HERE / "engine.py"
MAX_CATS = 10
CREW_TOKEN = os.getenv("CREW_TOKEN") or secrets.token_urlsafe(12)
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://localhost:8000").rstrip("/")
ALOOK_WEBHOOK_URL = os.getenv("ALOOK_WEBHOOK_URL", "").strip()


def _key(name):
    v = os.getenv(name, "").strip()
    return "" if not v or v.startswith("paste-") else v


# ---------------------------------------------------------------- where untrusted cat code runs

class LocalRunner:
    """Runs the engine as a separate, limited process. Used when this server is itself inside a Daytona sandbox."""
    label = "this Daytona sandbox" if os.getenv("HOSTED_ON_DAYTONA") else "a local process (not sandboxed)"

    def run(self, args, files, out_name=None, timeout=90):
        with tempfile.TemporaryDirectory() as d:
            for name, data in files.items():
                Path(d, name).write_bytes(data)
            Path(d, "engine.py").write_bytes(ENGINE.read_bytes())

            def limits():
                try:
                    import resource
                    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
                    resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout))
                except Exception:
                    pass

            p = subprocess.run([sys.executable, "-I", "engine.py", *args], cwd=d, capture_output=True, text=True,
                               timeout=timeout, preexec_fn=limits if os.name != "nt" else None,
                               env={"PATH": os.environ.get("PATH", "")})
            if p.returncode != 0:
                raise RuntimeError(p.stderr[-500:] or "engine failed")
            return Path(d, out_name).read_bytes() if out_name else p.stdout.encode()


class DaytonaRunner:
    """Runs every tryout and match inside one Daytona sandbox with its internet switched off."""
    label = "a Daytona sandbox"

    def __init__(self):
        self.sb = None
        self.lock = threading.Lock()

    def _sandbox(self):
        if self.sb is None:
            from daytona import Daytona, DaytonaConfig
            from daytona.v0 import CreateSandboxFromSnapshotParams
            self.daytona = Daytona(DaytonaConfig(api_key=_key("DAYTONA_API_KEY")))
            print("[daytona] creating the arena sandbox...")
            try:
                params = CreateSandboxFromSnapshotParams(language="python", auto_stop_interval=30, network_block_all=True)
                self.sb = self.daytona.v0.create(params)
            except Exception as e:
                print("[daytona] could not switch the network off, creating a normal sandbox:", e)
                self.sb = self.daytona.v0.create(CreateSandboxFromSnapshotParams(language="python", auto_stop_interval=30))
            self.sb.process.exec("mkdir -p /tmp/arena")
            print("[daytona] sandbox ready:", self.sb.id)
        self.sb.fs.upload_file(ENGINE.read_bytes(), "/tmp/arena/engine.py")
        return self.sb

    def run(self, args, files, out_name=None, timeout=90):
        with self.lock:
            sb = self._sandbox()
            for name, data in files.items():
                sb.fs.upload_file(data, f"/tmp/arena/{name}")
            r = sb.process.exec("python3 engine.py " + " ".join(args), cwd="/tmp/arena", timeout=timeout)
            if r.exit_code != 0:
                raise RuntimeError(r.result[-500:])
            return sb.fs.download_file(f"/tmp/arena/{out_name}") if out_name else r.result.encode()

    def close(self):
        if self.sb is not None:
            try:
                self.daytona.v0.delete(self.sb)
                print("[daytona] sandbox deleted")
            except Exception as e:
                print("[daytona] could not delete sandbox:", e)


USE_DAYTONA_RUNNER = bool(_key("DAYTONA_API_KEY")) and not os.getenv("HOSTED_ON_DAYTONA")
runner = DaytonaRunner() if USE_DAYTONA_RUNNER else LocalRunner()

# ---------------------------------------------------------------- game state (shared by everyone watching)

state = dict(cats=[], next_id=1, round=1, match=None, match_id=0, crew=[], crew_id=0, reports=[], busy=False)
lock = threading.Lock()


def tryout(cat):
    out = runner.run(["--tryout", "cat.json"], {"cat.json": json.dumps(cat).encode()}, timeout=40)
    return json.loads(out.decode().strip().splitlines()[-1])


def make_cat(name, prompt):
    source, error, cat = "keywords", None, None
    if brain.qwen_ready():
        try:
            cat = brain.qwen_cat(prompt)
            source = "qwen"
            check = tryout(cat)
            if not check["ok"]:
                error = check["error"]
                cat = brain.qwen_cat(prompt, fix_error=error, previous=cat)
                check = tryout(cat)
            if not check["ok"]:
                raise RuntimeError(check["error"])
        except Exception as e:
            print("[qwen] falling back to the built-in bot:", e)
            error, cat = str(e)[:200], None
    if cat is None:
        cat = brain.keyword_cat(prompt)
        source = "keywords"
        check = tryout(cat)
    return cat, source, check, error


def add_crew(who, text):
    with lock:
        state["crew_id"] += 1
        state["crew"].append(dict(id=state["crew_id"], who=who[:24], text=text[:600], at=time.time()))
        state["crew"] = state["crew"][-60:]


def report_text(match, cats):
    names = {c["id"]: c for c in cats}
    w = names.get(match["winner"], {})
    lines = [f"Prompt Arena round {match['round']} just finished. Winner: {w.get('name')} "
             f"({brain.CAT_NAMES.get(w.get('cat'), '?')}, {brain.WEAPON_NAMES.get(w.get('weapon'), '?')}).", "",
             "Cats in this round (the player's prompt, then a summary of the code Qwen wrote):"]
    stats = {c["id"]: c for c in match["result"]["cats"]}
    for c in cats:
        s = stats.get(c["id"], {})
        lines.append(f"- {c['name']}: \"{c['prompt']}\" -> {brain.CAT_NAMES[c['cat']]}, {brain.WEAPON_NAMES[c['weapon']]}, "
                     f"{c['build']} build; plan: {', '.join(c['tags'])}; kills {s.get('kills', 0)}; code errors {s.get('errors', 0)}"
                     + (f"; ignored cheats: {', '.join(c['ignored'])}" if c.get("ignored") else ""))
    lines += ["", "Key moments:"] + [f"- {l['text']}" for l in match["commentary"] if l["who"] == "hype"][:15]
    lines += ["", "Each cat's full code is at " + PUBLIC_URL + "/api/cats",
              "To post your verdict into the live game feed, run:",
              f"curl -X POST {PUBLIC_URL}/api/crew -H 'Content-Type: application/json' -H 'X-Crew-Token: {CREW_TOKEN}' "
              "-d '{\"who\": \"YOUR ROLE\", \"text\": \"YOUR MESSAGE\"}'"]
    return "\n".join(lines)


def send_to_alook(text, payload):
    if not ALOOK_WEBHOOK_URL:
        return
    try:
        body = json.dumps(dict(text=text, **payload)).encode()
        req = urllib.request.Request(ALOOK_WEBHOOK_URL, data=body, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
        print("[alook] match report sent")
    except Exception as e:
        print("[alook] could not reach the webhook (use alook_relay.py if Alook runs on another machine):", e)


# ---------------------------------------------------------------- web API

app = FastAPI(title="Prompt Arena")
app.add_middleware(GZipMiddleware, minimum_size=2000)


class NewCat(BaseModel):
    name: str
    prompt: str


class CrewMsg(BaseModel):
    who: str
    text: str


def public_cat(c):
    return {k: c[k] for k in ("id", "name", "prompt", "cat", "weapon", "build", "tags", "ignored", "code", "source",
                              "tryout", "color", "wins")}


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html")


def join_url():
    if not PUBLIC_URL.startswith("http://localhost"):
        return PUBLIC_URL, "public"
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("8.8.8.8", 80))
            ip = sk.getsockname()[0]
        return f"http://{ip}:{os.getenv('PORT', '8000')}", "wifi"
    except Exception:
        return PUBLIC_URL, "local"


@app.get("/qrcode.js")
def qr_js():
    return FileResponse(HERE / "static" / "qrcode.js", media_type="application/javascript")


@app.get("/api/status")
def status():
    url, kind = join_url()
    return dict(join=dict(url=url, kind=kind),
        
        qwen=dict(live=brain.qwen_ready(), model=brain.QWEN_MODEL),
        nosana=dict(live=brain.nosana_ready(), model=brain.NOSANA_MODEL),
        daytona=dict(live=bool(os.getenv("HOSTED_ON_DAYTONA")) or USE_DAYTONA_RUNNER, runs_in=runner.label,
                     hosted=bool(os.getenv("HOSTED_ON_DAYTONA"))),
        alook=dict(webhook=bool(ALOOK_WEBHOOK_URL), crew_messages=state["crew_id"]))


@app.get("/api/state")
def get_state(crew_after: int = 0):
    return dict(cats=[public_cat(c) for c in state["cats"]], round=state["round"], match_id=state["match_id"],
                busy=state["busy"], crew=[m for m in state["crew"] if m["id"] > crew_after])


@app.get("/api/cats")
def list_cats():
    return [public_cat(c) for c in state["cats"]]


COLORS = ["#ff5a36", "#1f8a8a", "#f2b705", "#3d5afe", "#e0457b", "#2e9e4f", "#8d5cf6", "#00a3c4", "#b5651d", "#4a4a4a"]


@app.post("/api/cats")
def new_cat(body: NewCat):
    name, prompt = body.name.strip()[:16] or "Cat", body.prompt.strip()[:300]
    if not prompt:
        raise HTTPException(400, "Describe your cat first.")
    if len(state["cats"]) >= MAX_CATS:
        raise HTTPException(400, f"The arena is full ({MAX_CATS} cats). Remove one first.")
    try:
        cat, source, check, error = make_cat(name, prompt)
    except Exception as e:
        raise HTTPException(500, f"Could not build that cat: {e}")
    with lock:
        if len(state["cats"]) >= MAX_CATS:
            raise HTTPException(400, "The arena filled up while your cat was being built.")
        used = {c["color"] for c in state["cats"]}
        c = dict(id=state["next_id"], name=name, prompt=prompt, source=source, tryout=check, qwen_error=error,
                 color=next((x for x in COLORS if x not in used), COLORS[0]), wins=0, **cat)
        state["next_id"] += 1
        state["cats"].append(c)
    return public_cat(c)


@app.delete("/api/cats/{cat_id}")
def remove_cat(cat_id: int):
    if state["busy"]:
        raise HTTPException(409, "Wait for the round to finish.")
    with lock:
        state["cats"] = [c for c in state["cats"] if c["id"] != cat_id]
    return dict(ok=True)


@app.post("/api/match")
def start_match():
    with lock:
        if state["busy"]:
            raise HTTPException(409, "A round is already being simulated.")
        if len(state["cats"]) < 2:
            raise HTTPException(400, "Add at least two cats.")
        state["busy"] = True
        cats = [dict(c) for c in state["cats"]]
    try:
        payload = dict(cats=[dict(id=c["id"], name=c["name"], cat=c["cat"], weapon=c["weapon"], build=c["build"],
                                  code=c["code"]) for c in cats])
        raw = runner.run(["match_in.json", "match_out.json"], {"match_in.json": json.dumps(payload).encode()},
                         out_name="match_out.json", timeout=120)
        result = json.loads(raw)
        lines = brain.commentary(result["events"], cats)
        with lock:
            for c in state["cats"]:
                if c["id"] == result["winner"]:
                    c["wins"] += 1
            match = dict(id=state["match_id"] + 1, round=state["round"], result=result, commentary=lines,
                         cats=[public_cat(c) for c in cats], winner=result["winner"], ran_in=runner.label)
            state["match"], state["match_id"] = match, match["id"]
            state["round"] += 1
            text = report_text(match, cats)
            state["reports"].append(dict(id=match["id"], text=text))
            state["reports"] = state["reports"][-20:]
        threading.Thread(target=send_to_alook, args=(text, dict(round=match["round"])), daemon=True).start()
        return match
    except Exception as e:
        raise HTTPException(500, f"The match could not run: {e}")
    finally:
        state["busy"] = False


@app.get("/api/match/latest")
def latest_match():
    if not state["match"]:
        raise HTTPException(404, "No match yet.")
    return state["match"]


@app.post("/api/crew")
def crew_post(body: CrewMsg, x_crew_token: str = Header("")):
    if not secrets.compare_digest(x_crew_token, CREW_TOKEN):
        raise HTTPException(403, "Wrong crew token.")
    add_crew(body.who.strip() or "Alook", body.text.strip())
    return dict(ok=True)


@app.get("/api/reports")
def reports(after: int = 0, x_crew_token: str = Header("")):
    if not secrets.compare_digest(x_crew_token, CREW_TOKEN):
        raise HTTPException(403, "Wrong crew token.")
    return [r for r in state["reports"] if r["id"] > after]


@app.on_event("shutdown")
def _bye():
    if isinstance(runner, DaytonaRunner):
        runner.close()


def seed_cats():
    """Five sample cats so the arena is never empty. They use the built-in bot (no API calls)."""
    samples = [("Mittens", "A speedy Bengal with claws. Dodge attacks and pounce on the weakest enemy."),
               ("Sir Lasers", "A Siamese sniper with a laser pointer. Keep your distance and target the weakest."),
               ("Shadow", "A black cat that zigzags to dodge, coughs hairballs, grabs treats and runs away below 40% health."),
               ("Big Fluff", "A chonky Maine Coon tank with yarn balls. Hide behind cover and attack the strongest."),
               ("Zoomies", "A fast Sphynx with a water pistol. Hold the centre and pick off weak enemies.")]
    for i, (n, p) in enumerate(samples):
        cat = brain.keyword_cat(p)
        state["cats"].append(dict(id=state["next_id"], name=n, prompt=p, source="sample", tryout=dict(ok=True),
                                  qwen_error=None, color=COLORS[i], wins=0, **cat))
        state["next_id"] += 1


if os.getenv("SEED_CATS", "1") == "1":
    seed_cats()

if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", "8000"))
    print(f"\nPrompt Arena on http://localhost:{port}")
    print(f"  Qwen Cloud: {'live (' + brain.QWEN_MODEL + ')' if brain.qwen_ready() else 'not set, using the built-in bot writer'}")
    print(f"  Nosana:     {'live (' + brain.NOSANA_MODEL + ')' if brain.nosana_ready() else 'not set, using built-in commentary'}")
    print(f"  Daytona:    cat code runs in {runner.label}")
    print(f"  Alook:      {'webhook set' if ALOOK_WEBHOOK_URL else 'no webhook (see README)'}; crew token: {CREW_TOKEN}\n")
    uvicorn.run(app, host="0.0.0.0", port=port)
