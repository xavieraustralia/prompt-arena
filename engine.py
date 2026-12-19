"""Prompt Arena match engine.

Runs one match between cats whose brains are Python code written by Qwen.
This script is meant to run INSIDE a Daytona sandbox, because it executes
code that came from strangers' prompts.

Usage:  python engine.py match_in.json match_out.json
        python engine.py --tryout cat.json        (checks one cat's code)

Bot API (what the generated code gets):
    def act(me, world) -> {"move": (dx, dy), "aim": (x, y), "shoot": bool}
    me:    id, x, y, vx, vy, hp, max_hp, cooldown, speed, weapon, reach, memory (dict you may keep things in)
    world: enemies [ {id, name, x, y, vx, vy, hp, max_hp, weapon} ], bullets [ {x, y, vx, vy, mine} ],
           treats [ {x, y} ], pillars [ {x, y, r} ], zone {x, y, r}, width, height, time (seconds)
    `math` and `random` are available. Imports, files and network are not.
"""
import json
import math
import random
import signal
import sys
import time

W, H = 900, 560
CX, CY = W / 2, H / 2
PILLARS = [dict(x=260, y=390, r=36), dict(x=640, y=170, r=36), dict(x=450, y=470, r=24), dict(x=450, y=90, r=24)]
BUILD = {
    "balanced": dict(hp=100, spd=2.2),
    "tank": dict(hp=120, spd=1.8),
    "sniper": dict(hp=90, spd=2.1),
    "speed": dict(hp=110, spd=3.2),
}
WEAPON = {
    "laser": dict(dmg=21, rate=46, bs=12, spread=.04, reach=460, life=60, n=1, r=3),
    "yarn": dict(dmg=11, rate=40, bs=5.5, spread=.12, reach=300, life=150, n=1, r=7, bounce=2),
    "claws": dict(dmg=20, rate=14, bs=9, spread=.3, reach=70, life=8, n=1, r=10, hpx=1.7, spdx=.6, steal=.4),
    "fish": dict(dmg=11, rate=26, bs=7.5, spread=.14, reach=300, life=110, n=1, r=5),
    "hairball": dict(dmg=9, rate=25, bs=6.5, spread=.2, reach=260, life=110, n=1, r=5),
    "water": dict(dmg=4.5, rate=20, bs=8, spread=.25, reach=220, life=40, n=3, r=3),
}
WEAPON_IDS = list(WEAPON)
TICKS_PER_SEC = 60
MAX_SEC = 80
CALL_LIMIT = 0.02  # seconds one act() call may take

SAFE_BUILTINS = {n: __builtins__[n] if isinstance(__builtins__, dict) else getattr(__builtins__, n) for n in (
    "abs min max len range sum sorted enumerate zip round float int bool list dict tuple set "
    "isinstance any all map filter reversed str pow divmod ValueError Exception KeyError IndexError ZeroDivisionError"
).split()}


class SlowBot(Exception):
    pass


def _alarm(signum, frame):
    raise SlowBot()


def load_brain(code):
    """Compile a cat's code into an act() function with no imports or file access."""
    ns = {"__builtins__": SAFE_BUILTINS, "math": math, "random": random}
    exec(compile(code, "<cat>", "exec"), ns)
    act = ns.get("act")
    if not callable(act):
        raise ValueError("the code has no act(me, world) function")
    return act


def call_brain(act, me, world):
    signal.setitimer(signal.ITIMER_REAL, CALL_LIMIT)
    try:
        out = act(me, world)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    return clean_action(out)


def _num(v, default=0.0):
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def clean_action(out):
    if not isinstance(out, dict):
        raise ValueError("act() must return a dict")
    mv = out.get("move") or (0, 0)
    aim = out.get("aim")
    mx, my = _num(mv[0]), _num(mv[1])
    d = math.hypot(mx, my)
    if d > 1:
        mx, my = mx / d, my / d
    if aim is not None:
        aim = (_num(aim[0], CX), _num(aim[1], CY))
    return (mx, my), aim, bool(out.get("shoot"))


def unit(x, y):
    d = math.hypot(x, y) or 1
    return x / d, y / d


def run_match(cats, seed=None):
    rnd = random.Random(seed)
    signal.signal(signal.SIGALRM, _alarm)
    bots, events = [], []
    n = len(cats)
    order = list(range(n))
    rnd.shuffle(order)
    for i, c in enumerate(cats):
        a = order[i] / n * math.tau - math.pi / 2
        st = dict(BUILD.get(c["build"], BUILD["balanced"]))
        st.update(WEAPON.get(c["weapon"], WEAPON["fish"]))
        if st.get("hpx"):
            st["hp"] = round(st["hp"] * st["hpx"])
            st["spd"] += st["spdx"]
        b = dict(id=c["id"], name=c["name"], weapon=c["weapon"] if c["weapon"] in WEAPON else "fish", st=st,
                 x=CX + math.cos(a) * 230, y=CY + math.sin(a) * 190, vx=0.0, vy=0.0, hp=float(st["hp"]),
                 max=float(st["hp"]), cd=30 + rnd.random() * 30, alive=True, kills=0, ang=0.0,
                 want=(0, 0), aim=None, shoot=False, memory={}, errors=0, act=None, hurt_said=False)
        try:
            b["act"] = load_brain(c["code"])
        except Exception as e:  # broken code: the cat just sits there
            b["errors"] += 1
            events.append(dict(t=0, type="bot_error", cat=b["name"], error=str(e)[:120]))
        bots.append(b)

    bullets, packs, frames = [], [], []
    t, zone_r, first, final2 = 0, 600.0, False, False

    def kill(v, k):
        nonlocal first, final2
        v["alive"] = False
        if k is None:
            events.append(dict(t=t, type="ring", v=v["name"]))
        else:
            k["kills"] += 1
            events.append(dict(t=t, type="first" if not first else "kill", k=k["name"], v=v["name"], w=k["weapon"],
                               low=k["hp"] / k["max"] < .25))
            first = True
        alive = [b for b in bots if b["alive"]]
        if len(alive) == 2 and not final2:
            final2 = True
            events.append(dict(t=t, type="final2", a=alive[0]["name"], b=alive[1]["name"]))

    while True:
        t += 1
        sec = t / TICKS_PER_SEC
        zone_r = 600 if sec < 22 else max(60, 600 - (sec - 22) * (540 / 40))
        if t == 22 * TICKS_PER_SEC:
            events.append(dict(t=t, type="ring_start"))
        if t % 420 == 0 and len(packs) < 2:
            for _ in range(20):
                a, r = rnd.random() * math.tau, rnd.random() * min(zone_r - 40, 220)
                x, y = CX + math.cos(a) * r, CY + math.sin(a) * r
                if all(math.hypot(x - p["x"], y - p["y"]) > p["r"] + 20 for p in PILLARS):
                    packs.append(dict(x=x, y=y))
                    break
        alive = [b for b in bots if b["alive"]]

        # brains decide 30 times a second
        if t % 2 == 1:
            for b in alive:
                if not b["act"]:
                    continue
                me = dict(id=b["id"], x=b["x"], y=b["y"], vx=b["vx"], vy=b["vy"], hp=b["hp"], max_hp=b["max"],
                          cooldown=b["cd"], speed=b["st"]["spd"], weapon=b["weapon"], reach=b["st"]["reach"],
                          memory=b["memory"])
                world = dict(
                    enemies=[dict(id=o["id"], name=o["name"], x=o["x"], y=o["y"], vx=o["vx"], vy=o["vy"], hp=o["hp"],
                                  max_hp=o["max"], weapon=o["weapon"]) for o in alive if o is not b],
                    bullets=[dict(x=s["x"], y=s["y"], vx=s["vx"], vy=s["vy"], mine=s["o"] is b) for s in bullets],
                    treats=[dict(p) for p in packs], pillars=[dict(p) for p in PILLARS],
                    zone=dict(x=CX, y=CY, r=zone_r), width=W, height=H, time=sec)
                try:
                    b["want"], b["aim"], b["shoot"] = call_brain(b["act"], me, world)
                except BaseException as e:  # slow or crashing code: lose this turn
                    if isinstance(e, (KeyboardInterrupt, SystemExit)):
                        raise
                    b["want"], b["shoot"] = (0, 0), False
                    b["errors"] += 1
                    if b["errors"] == 1:
                        events.append(dict(t=t, type="bot_error", cat=b["name"],
                                           error="too slow" if isinstance(e, SlowBot) else str(e)[:120]))
                    if b["errors"] > 300:
                        b["act"] = None
                if b["aim"]:
                    b["ang"] = math.atan2(b["aim"][1] - b["y"], b["aim"][0] - b["x"])

        for b in alive:
            b["cd"] -= 1
            if b["shoot"] and b["cd"] <= 0 and b["aim"]:
                st = b["st"]
                for _ in range(st["n"]):
                    a = b["ang"] + (rnd.random() - .5) * st["spread"] * 2
                    bullets.append(dict(x=b["x"] + math.cos(a) * 20, y=b["y"] + math.sin(a) * 20,
                                        vx=math.cos(a) * st["bs"], vy=math.sin(a) * st["bs"], o=b, dmg=st["dmg"],
                                        life=st["life"], w=b["weapon"], r=st["r"], bounce=st.get("bounce", 0)))
                b["cd"] = st["rate"]
            if b["hp"] / b["max"] < .3 and not b["hurt_said"]:
                b["hurt_said"] = True
                events.append(dict(t=t, type="hurt", cat=b["name"]))

        for b in alive:
            s = b["st"]["spd"]
            b["vx"] = b["vx"] * .82 + b["want"][0] * s * .18
            b["vy"] = b["vy"] * .82 + b["want"][1] * s * .18
            b["x"] += b["vx"]
            b["y"] += b["vy"]
            for p in PILLARS:
                dx, dy = b["x"] - p["x"], b["y"] - p["y"]
                m = p["r"] + 16
                if math.hypot(dx, dy) < m:
                    ux, uy = unit(dx, dy)
                    b["x"], b["y"] = p["x"] + ux * m, p["y"] + uy * m
            for o in alive:
                if o is b:
                    continue
                dx, dy = b["x"] - o["x"], b["y"] - o["y"]
                dd = math.hypot(dx, dy)
                if 0 < dd < 30:
                    ux, uy = unit(dx, dy)
                    b["x"] += ux * (30 - dd) / 2
                    b["y"] += uy * (30 - dd) / 2
            b["x"] = max(18, min(W - 18, b["x"]))
            b["y"] = max(18, min(H - 18, b["y"]))
            for k in packs[:]:
                if math.hypot(k["x"] - b["x"], k["y"] - b["y"]) < 22:
                    b["hp"] = min(b["max"], b["hp"] + 25)
                    packs.remove(k)
                    events.append(dict(t=t, type="treat", cat=b["name"]))

        for s in bullets[:]:
            s["x"] += s["vx"]
            s["y"] += s["vy"]
            s["life"] -= 1
            gone = s["life"] <= 0
            if s["x"] < 0 or s["x"] > W:
                if s["bounce"] > 0:
                    s["bounce"] -= 1
                    s["vx"] *= -1
                    s["x"] = max(0, min(W, s["x"]))
                else:
                    gone = True
            if s["y"] < 0 or s["y"] > H:
                if s["bounce"] > 0:
                    s["bounce"] -= 1
                    s["vy"] *= -1
                    s["y"] = max(0, min(H, s["y"]))
                else:
                    gone = True
            for p in PILLARS:
                dx, dy = s["x"] - p["x"], s["y"] - p["y"]
                if math.hypot(dx, dy) < p["r"]:
                    if s["bounce"] > 0:
                        s["bounce"] -= 1
                        nx, ny = unit(dx, dy)
                        dot = s["vx"] * nx + s["vy"] * ny
                        s["vx"] -= 2 * dot * nx
                        s["vy"] -= 2 * dot * ny
                        s["x"], s["y"] = p["x"] + nx * (p["r"] + 1), p["y"] + ny * (p["r"] + 1)
                    else:
                        gone = True
            if not gone:
                for b in alive:
                    if b is s["o"] or not b["alive"]:
                        continue
                    if math.hypot(s["x"] - b["x"], s["y"] - b["y"]) < 13 + s["r"]:
                        b["hp"] -= s["dmg"]
                        o = s["o"]
                        if s["w"] == "claws" and o["alive"]:
                            o["hp"] = min(o["max"], o["hp"] + s["dmg"] * o["st"].get("steal", 0))
                        gone = True
                        if b["hp"] <= 0:
                            kill(b, o)
                        break
            if gone:
                bullets.remove(s)

        for b in alive:
            if b["alive"] and math.hypot(b["x"] - CX, b["y"] - CY) > zone_r:
                b["hp"] -= .6
                if b["hp"] <= 0:
                    kill(b, None)

        if t % 2 == 0:
            frames.append(dict(
                c=[[round(b["x"]), round(b["y"]), max(0, round(b["hp"])), round(b["ang"] * 100)] if b["alive"] else None
                   for b in bots],
                b=[[round(s["x"]), round(s["y"]), WEAPON_IDS.index(s["w"]), round(math.atan2(s["vy"], s["vx"]) * 100),
                    s["life"]] for s in bullets],
                p=[[round(k["x"]), round(k["y"])] for k in packs],
                z=round(zone_r)))

        left = [b for b in bots if b["alive"]]
        if len(left) <= 1 or sec >= MAX_SEC:
            break

    winner = max(left or bots, key=lambda b: b["hp"])
    events.append(dict(t=t, type="win", k=winner["name"], w=winner["weapon"], kills=winner["kills"],
                       hp=max(1, round(winner["hp"]))))
    return dict(
        fps=TICKS_PER_SEC // 2, frames=frames, events=events, winner=winner["id"],
        cats=[dict(id=b["id"], max_hp=b["max"], kills=b["kills"], errors=b["errors"],
                   big=1.2 if b["st"]["hp"] >= 120 and b["weapon"] != "claws" else 1) for b in bots])


def tryout(cat, rounds=60, seed=1):
    """Check one cat's code: it must compile, return valid actions and be quick."""
    rnd = random.Random(seed)
    signal.signal(signal.SIGALRM, _alarm)
    try:
        act = load_brain(cat["code"])
    except Exception as e:
        return dict(ok=False, error=f"does not load: {e}"[:200])
    slow, worst = 0, 0.0
    memory = {}
    for i in range(rounds):
        me = dict(id=1, x=rnd.uniform(20, W - 20), y=rnd.uniform(20, H - 20), vx=0, vy=0, hp=rnd.uniform(5, 100),
                  max_hp=100, cooldown=rnd.randint(0, 30), speed=2.2, weapon=cat.get("weapon", "fish"), reach=300,
                  memory=memory)
        foes = [dict(id=j + 2, name=f"Cat{j}", x=rnd.uniform(20, W - 20), y=rnd.uniform(20, H - 20),
                     vx=rnd.uniform(-2, 2), vy=rnd.uniform(-2, 2), hp=rnd.uniform(5, 120), max_hp=120,
                     weapon=rnd.choice(WEAPON_IDS)) for j in range(rnd.randint(1, 6))]
        world = dict(enemies=foes, bullets=[dict(x=rnd.uniform(0, W), y=rnd.uniform(0, H), vx=rnd.uniform(-8, 8),
                                                 vy=rnd.uniform(-8, 8), mine=False) for _ in range(rnd.randint(0, 8))],
                     treats=[dict(x=rnd.uniform(0, W), y=rnd.uniform(0, H)) for _ in range(rnd.randint(0, 2))],
                     pillars=[dict(p) for p in PILLARS], zone=dict(x=CX, y=CY, r=rnd.uniform(60, 600)), width=W,
                     height=H, time=rnd.uniform(0, 80))
        start = time.perf_counter()
        try:
            call_brain(act, me, world)
        except SlowBot:
            slow += 1
        except Exception as e:
            return dict(ok=False, error=f"crashed on test {i + 1}: {type(e).__name__}: {e}"[:200])
        worst = max(worst, time.perf_counter() - start)
    if slow > rounds // 10:
        return dict(ok=False, error=f"too slow: {slow} of {rounds} test turns went over {int(CALL_LIMIT * 1000)} ms")
    return dict(ok=True, tests=rounds, worst_ms=round(worst * 1000, 2))


if __name__ == "__main__":
    if sys.argv[1] == "--tryout":
        with open(sys.argv[2]) as f:
            print(json.dumps(tryout(json.load(f))))
    else:
        with open(sys.argv[1]) as f:
            data = json.load(f)
        result = run_match(data["cats"], data.get("seed"))
        with open(sys.argv[2], "w") as f:
            json.dump(result, f, separators=(",", ":"))
        print(json.dumps(dict(ok=True, frames=len(result["frames"]))))
