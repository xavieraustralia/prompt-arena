"""Host Prompt Arena on Daytona: the whole game server runs inside a Daytona sandbox
and you get a public link anyone can open (show it as a QR code so the audience can add cats).

Run:   python deploy_daytona.py            start it and print the link
       python deploy_daytona.py --stop     delete the sandbox when you are done (saves credits)
"""
import json
import secrets
import sys
import time
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).parent
STATE = HERE / ".arena_deploy.json"
FILES = ["engine.py", "brain.py", "server.py", "static/index.html", "static/qrcode.js"]
PASS_THROUGH = ["QWEN_API_KEY", "QWEN_MODEL", "QWEN_BASE_URL", "NOSANA_API_KEY", "NOSANA_BASE_URL", "NOSANA_MODEL", "ALOOK_WEBHOOK_URL"]
CHECK_HOSTS = {"Qwen Cloud": "QWEN_BASE_URL", "Nosana": "NOSANA_BASE_URL"}


def client():
    from daytona import Daytona, DaytonaConfig
    env = dotenv_values(HERE / ".env")
    key = (env.get("DAYTONA_API_KEY") or "").strip()
    if not key or key.startswith("paste-"):
        sys.exit("[missing] Put DAYTONA_API_KEY in .env first.")
    return Daytona(DaytonaConfig(api_key=key)), env


def stop():
    if not STATE.exists():
        sys.exit("Nothing to stop: no .arena_deploy.json here.")
    info = json.loads(STATE.read_text())
    d, _ = client()
    try:
        d.v0.delete(d.v0.get(info["sandbox_id"]))
        print("Sandbox deleted:", info["sandbox_id"])
    except Exception as e:
        print("Could not delete it (maybe already gone):", e)
    STATE.unlink()


def deploy():
    from daytona.v0 import CreateSandboxFromSnapshotParams, SessionExecuteRequest
    d, env = client()
    token = secrets.token_urlsafe(12)
    env_vars = {k: env[k] for k in PASS_THROUGH if env.get(k) and not env[k].startswith("paste-")}
    env_vars.update(HOSTED_ON_DAYTONA="1", CREW_TOKEN=token, PYTHONUNBUFFERED="1")

    print("[1/5] Creating a public Daytona sandbox...")
    sb = d.v0.create(CreateSandboxFromSnapshotParams(language="python", public=True, env_vars=env_vars,
                                                     auto_stop_interval=120, labels={"app": "prompt-arena"}),
                     timeout=120)
    home = sb.process.exec("echo $HOME").result.strip() or "/home/daytona"
    app = f"{home}/prompt-arena"

    print("[2/5] Uploading the game...")
    sb.process.exec(f"mkdir -p {app}/static")
    for f in FILES:
        sb.fs.upload_file((HERE / f).read_bytes(), f"{app}/{f}")

    print("[3/5] Installing Python packages in the sandbox...")
    r = sb.process.exec("python3 -m pip install -q fastapi uvicorn openai python-dotenv", timeout=300)
    if r.exit_code != 0:
        print(r.result[-800:])
        sys.exit("pip install failed inside the sandbox. Check your Daytona network settings.")

    print("[4/5] Checking the sandbox can reach the AI services...")
    for name, var in CHECK_HOSTS.items():
        url = env_vars.get(var) or {"QWEN_BASE_URL": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                                    "NOSANA_BASE_URL": "https://inference.nosana.com/v1"}[var]
        probe = ("import urllib.request,sys\ntry:\n urllib.request.urlopen(%r, timeout=8)\nexcept urllib.error.HTTPError: pass\n"
                 "except Exception as e: print('BLOCKED', e); sys.exit(1)\nprint('ok')" % (url.rstrip('/') + '/models'))
        out = sb.process.code_run(probe).result.strip()
        print(f"      {name}: {'reachable' if out.endswith('ok') else 'NOT reachable from Daytona: ' + out}")

    link = sb.get_preview_link(8000)
    url = link.url.rstrip("/")
    print("[5/5] Starting the server...")
    sb.process.create_session("arena")
    sb.process.execute_session_command("arena", SessionExecuteRequest(
        command=f"cd {app} && PUBLIC_URL={url} python3 server.py > {app}/server.log 2>&1", run_async=True))

    for _ in range(40):
        try:
            urllib.request.urlopen(url + "/api/status", timeout=5).read()
            break
        except Exception:
            time.sleep(2)
    else:
        print("The server did not answer yet. Log so far:")
        print(sb.process.exec(f"tail -30 {app}/server.log").result)

    STATE.write_text(json.dumps(dict(sandbox_id=sb.id, url=url, crew_token=token), indent=2))
    print(f"\nPrompt Arena is live on Daytona:\n\n    {url}\n")
    print(f"Crew token for Alook: {token}   (saved in .arena_deploy.json)")
    print("Server log:  run  sb.process.exec('tail -50 ~/prompt-arena/server.log')  or redeploy")
    print("When you are done:  python deploy_daytona.py --stop")


if __name__ == "__main__":
    stop() if "--stop" in sys.argv else deploy()
