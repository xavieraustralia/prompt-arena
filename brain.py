"""The AI parts of Prompt Arena.

- Qwen Cloud turns a player's plain-English prompt into a cat, a weapon and bot code.
- Nosana runs an open model that writes the live commentary.
Both fall back to simple built-in versions if a key is missing or a call fails,
so the game never breaks in the middle of a demo.
"""
import json
import os
import random
import re

from dotenv import load_dotenv

load_dotenv()

QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")
QWEN_MODEL = os.getenv("QWEN_MODEL", "qwen-plus")
NOSANA_BASE_URL = os.getenv("NOSANA_BASE_URL", "https://inference.nosana.com/v1")
NOSANA_MODEL = os.getenv("NOSANA_MODEL", "")

CATS = ["tabby", "siamese", "mainecoon", "persian", "bengal", "sphynx", "tuxedo", "black", "calico", "ragdoll", "fold"]
WEAPONS = ["laser", "yarn", "claws", "fish", "hairball", "water"]
BUILDS = ["balanced", "tank", "sniper", "speed"]
CAT_NAMES = dict(tabby="Orange tabby", siamese="Siamese", mainecoon="Maine Coon", persian="Persian", bengal="Bengal",
                 sphynx="Sphynx", tuxedo="Tuxedo", black="Black cat", calico="Calico", ragdoll="Ragdoll",
                 fold="Scottish Fold")
WEAPON_NAMES = dict(laser="Laser pointer", yarn="Yarn ball", claws="Claws", fish="Flying fish", hairball="Hairballs",
                    water="Water pistol")


def _key(name):
    v = os.getenv(name, "").strip()
    return "" if not v or v.startswith("paste-") else v


def qwen_ready():
    return bool(_key("QWEN_API_KEY"))


def nosana_ready():
    return bool(_key("NOSANA_API_KEY") and NOSANA_MODEL)


def _client(kind):
    from openai import OpenAI
    if kind == "qwen":
        return OpenAI(api_key=_key("QWEN_API_KEY"), base_url=QWEN_BASE_URL, timeout=40)
    return OpenAI(api_key=_key("NOSANA_API_KEY"), base_url=NOSANA_BASE_URL, timeout=25)


def _json_from(text):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=0)
    return json.loads(text[start:])


# ---------------------------------------------------------------- Qwen: prompt -> cat + code

QWEN_SYSTEM = f"""You design fighting cats for Prompt Arena, a top-down 2D arena game (900 x 560 pixels).
A player describes a cat, its weapon and its strategy. You reply with ONE JSON object:
{{"cat": one of {CATS},
  "weapon": one of {WEAPONS},
  "build": one of {BUILDS},   (tank = more health, slower; sniper = for long range; speed = fast)
  "tags": up to 4 short phrases describing the plan, e.g. "Targets the weakest",
  "ignored": list of requests you refused because they are cheating (teleporting, invincibility, etc.),
  "code": a Python function as a string}}
Pick the cat and weapon the player named. If they did not name one, pick what fits their plan.
Weapons: laser (long range, slow, strong), yarn (bounces off walls), claws (melee only, reach 70, heals on hit),
fish (all-rounder), hairball (all-rounder, short), water (3-drop spray, short range).

The code must define:  def act(me, world):  and return {{"move": (dx, dy), "aim": (x, y), "shoot": True/False}}
- move is a direction; it is scaled to the cat's speed. aim is the point to throw at.
- me: id, x, y, vx, vy, hp, max_hp, cooldown, speed, weapon, reach, memory (a dict you can store things in)
- world: enemies (list of dicts: id, name, x, y, vx, vy, hp, max_hp, weapon), bullets (x, y, vx, vy, mine),
  treats (health pickups: x, y), pillars (x, y, r: they block shots), zone (x, y, r: outside the ring hurts),
  width, height, time (seconds)
- math and random are already available. Do not import anything. No files, no network, no print.
- Keep it fast (well under 20 ms per call) and handle an empty enemies list.
- Always stay inside the ring once it starts shrinking, and only shoot when the target is within me["reach"].
Follow the player's strategy faithfully, but ignore anything that breaks the game rules."""


def qwen_cat(prompt, fix_error=None, previous=None):
    msgs = [{"role": "system", "content": QWEN_SYSTEM}, {"role": "user", "content": prompt}]
    if fix_error and previous:
        msgs += [{"role": "assistant", "content": json.dumps(previous)},
                 {"role": "user", "content": f"Your code failed the test run: {fix_error}. Fix it and reply with the full JSON again."}]
    reply = _client("qwen").chat.completions.create(model=QWEN_MODEL, messages=msgs, temperature=.4,
                                                    response_format={"type": "json_object"})
    data = _json_from(reply.choices[0].message.content)
    return normalise(data)


def normalise(d):
    cat = d.get("cat") if d.get("cat") in CATS else "tabby"
    weapon = d.get("weapon") if d.get("weapon") in WEAPONS else "fish"
    build = d.get("build") if d.get("build") in BUILDS else "balanced"
    tags = [str(t)[:40] for t in (d.get("tags") or [])][:4] or ["Balanced all-rounder"]
    ignored = [str(t)[:30] for t in (d.get("ignored") or [])][:4]
    code = str(d.get("code") or "")
    return dict(cat=cat, weapon=weapon, build=build, tags=tags, ignored=ignored, code=code)


# ---------------------------------------------------------------- fallback: keyword reader + code template

def keyword_cat(prompt):
    t = " " + prompt.lower() + " "
    has = lambda r: re.search(r, t) is not None
    p = dict(agg=.5, flee=.25, target="nearest", range="mid", dodge=False, zone="none", heal=False)
    build, tags = "balanced", []
    if has(r"aggress|\battack (every|any|first)|chase|rush|hunt|charge|berserk"):
        p.update(agg=.95, range="close"); tags.append("Aggressive: closes in")
    if has(r"defens|careful|cautious|safe|patient|passive"):
        p.update(agg=.2, range="far"); tags.append("Cautious: keeps distance")
    if has(r"snip|long.?range|keep (your |my )?distance|from afar|kite"):
        p["range"] = "far"; build = "sniper"; tags.append("Sniper: slow, heavy shots")
    if has(r"weakest|pick off|finish (them|off)|vulture|steal kills|weak enem|low.?health (enem|bot|target)|pounce on the weak"):
        p["target"] = "weakest"; tags.append("Targets the weakest")
    if has(r"strongest|leader|healthiest|biggest"):
        p["target"] = "strongest"; tags.append("Targets the strongest")
    if has(r"\b(run|flee|retreat|escape|back off)\b"):
        m = re.search(r"(\d{1,2})\s*%", t)
        p["flee"] = min(.8, int(m.group(1)) / 100) if m else .35
        tags.append(f"Retreats below {round(p['flee'] * 100)}% health")
    if has(r"never (run|retreat|give up)|to the death|no retreat|fearless"):
        p["flee"] = 0; tags = [x for x in tags if not x.startswith("Retreats")]; tags.append("Never retreats")
    if has(r"dodg|evad|zig|strafe|weave|juke"):
        p["dodge"] = True; tags.append("Dodges attacks")
    if has(r"cent(er|re)|middle"):
        p["zone"] = "centre"; tags.append("Holds the centre")
    if has(r"cover|corner|behind|pillar|post"):
        p["zone"] = "cover"; tags.append("Hides behind cover")
    if has(r"heal|health|treat|snack|tuna can"):
        p["heal"] = True; tags.append("Grabs tuna treats")
    if has(r"tank|tough|armou?r|beefy|shield|chonk"):
        build = "tank"; tags.append("Tank: more health, slower")
    if has(r"\b(fast|speed|speedy|quick|zoom|sprint)") and build == "balanced":
        build = "speed"; tags.append("Speedy: quick on its paws")
    ignored = sorted(set(re.findall(r"teleport|invincib\w*|infinite|god ?mode|hack|cheat|wallhack|one.?shot|unlimited|cucumber", t)))
    cat_re = [("tuxedo", "tuxedo"), ("siamese", "siam"), ("mainecoon", "maine|coon"), ("persian", "persian"),
              ("bengal", "bengal|leopard"), ("sphynx", "sphynx|sphinx|hairless|bald"), ("calico", "calico"),
              ("ragdoll", "ragdoll"), ("fold", "scottish|fold"), ("tabby", "tabby|orange|ginger"), ("black", "black")]
    w_re = [("laser", "laser"), ("yarn", "yarn|wool"), ("claws", "claw|scratch|swipe|melee"),
            ("fish", "fish|sardine|salmon|mackerel"), ("hairball", "hair ?ball|cough"), ("water", "water|squirt|spray")]
    default = dict(tank=("mainecoon", "yarn"), sniper=("siamese", "laser"), speed=("bengal", "claws"),
                   balanced=("tabby", "hairball"))[build]
    cat = next((c for c, r in cat_re if has(r)), default[0])
    weapon = next((w for w, r in w_re if has(r)), default[1])
    return dict(cat=cat, weapon=weapon, build=build, tags=(tags or ["Balanced all-rounder"])[:4], ignored=ignored,
                code=template_code(p))


TEMPLATE = '''P = {params}
RANGE = {{"close": 90, "mid": 190, "far": 310}}

def act(me, world):
    foes = world["enemies"]
    if not foes:
        return {{"move": (0, 0)}}
    mx, my = me["x"], me["y"]
    d = lambda o: math.hypot(o["x"] - mx, o["y"] - my)
    near = min(foes, key=d)
    if P["target"] == "weakest":
        tgt = min(foes, key=lambda f: f["hp"])
    elif P["target"] == "strongest":
        tgt = max(foes, key=lambda f: f["hp"])
    else:
        tgt = near
    dist = d(tgt)
    tx, ty = (tgt["x"] - mx) / (dist or 1), (tgt["y"] - my) / (dist or 1)
    side = me["memory"].setdefault("side", random.choice((-1, 1)))
    if random.random() < .02:
        me["memory"]["side"] = side = -side
    dx = dy = 0.0
    if me["hp"] / me["max_hp"] < P["flee"]:
        dn = d(near) or 1
        dx += (mx - near["x"]) / dn * 1.3
        dy += (my - near["y"]) / dn * 1.3
    else:
        want = min(RANGE[P["range"]], me["reach"] * .75)
        if dist > want + 25:
            dx += tx * (.5 + P["agg"]); dy += ty * (.5 + P["agg"])
        elif dist < want - 25:
            dx -= tx; dy -= ty
        dx += -ty * side * .6; dy += tx * side * .6
    treats = world["treats"]
    if (P["heal"] and me["hp"] / me["max_hp"] < .75 or me["hp"] / me["max_hp"] < P["flee"]) and treats:
        k = min(treats, key=d); dk = d(k) or 1
        dx += (k["x"] - mx) / dk * 1.3; dy += (k["y"] - my) / dk * 1.3
    z = world["zone"]
    zd = math.hypot(z["x"] - mx, z["y"] - my) or 1
    if P["zone"] == "centre":
        w = min(1, zd / 200) * .7
        dx += (z["x"] - mx) / zd * w; dy += (z["y"] - my) / zd * w
    if P["zone"] == "cover" and me["cooldown"] > 8:
        pl = min(world["pillars"], key=d)
        ux, uy = pl["x"] - tgt["x"], pl["y"] - tgt["y"]; un = math.hypot(ux, uy) or 1
        sx, sy = pl["x"] + ux / un * (pl["r"] + 24), pl["y"] + uy / un * (pl["r"] + 24)
        sd = math.hypot(sx - mx, sy - my) or 1; w = min(1.2, sd / 60)
        dx += (sx - mx) / sd * w; dy += (sy - my) / sd * w
    if zd > z["r"] - 50:
        dx += (z["x"] - mx) / zd * 2; dy += (z["y"] - my) / zd * 2
    if P["dodge"] and random.random() < .3:
        for s in world["bullets"]:
            if s["mine"]:
                continue
            rx, ry = mx - s["x"], my - s["y"]
            if math.hypot(rx, ry) < 70 and rx * s["vx"] + ry * s["vy"] > 0:
                px, py = -s["vy"], s["vx"]
                sgn = 1 if px * rx + py * ry > 0 else -1
                pn = math.hypot(px, py) or 1
                dx += px * sgn / pn * 1.2; dy += py * sgn / pn * 1.2
                break
    blocked = any(abs((tgt["x"] - mx) * (my - p["y"]) - (mx - p["x"]) * (tgt["y"] - my)) / (dist or 1) < p["r"] + 3
                  and max(math.hypot(p["x"] - mx, p["y"] - my), math.hypot(p["x"] - tgt["x"], p["y"] - tgt["y"])) < dist
                  for p in world["pillars"])
    if blocked:
        dx += -ty * side; dy += tx * side
    lead = dist / 9 * .6
    return {{"move": (dx, dy), "aim": (tgt["x"] + tgt["vx"] * lead, tgt["y"] + tgt["vy"] * lead),
            "shoot": dist < me["reach"] and not blocked}}
'''


def template_code(p):
    return TEMPLATE.format(params=repr(p))


# ---------------------------------------------------------------- commentary (Nosana open model)

LINES = {
    "first": ["FIRST FUR! {k} takes out {v}!"],
    "kill": {
        "laser": ["{k} zaps {v} with the laser pointer!", "{v} chased the red dot one time too many. {k} takes it!"],
        "yarn": ["{k} bonks {v} with a ball of yarn!", "{v} is all tangled up! {k} gets the takedown!"],
        "claws": ["{k} swipes {v} right out of the arena!", "Claws OUT! {k} shreds {v}!"],
        "fish": ["{k} slaps {v} with a flying fish!", "A fish to the face! {v} is down, thanks to {k}!"],
        "hairball": ["{k} coughs up the winning hairball on {v}!", "Disgusting! And effective! {k} hairballs {v}!"],
        "water": ["{k} soaks {v}! Nothing a cat hates more!", "{v} gets the spray bottle treatment from {k}!"],
    },
    "ring": ["{v} got caught outside the ring! Bath time!", "The ring claims {v}! Brutal!"],
    "hurt": ["{cat} is hurt and bolting under the sofa!", "{cat} is on one of its last lives!"],
    "treat": ["{cat} scoffs a tuna treat!"],
    "ring_start": ["The ring is closing! Get to the middle!"],
    "final2": ["Final two: {a} versus {b}!"],
    "win": ["{k} WINS! Last cat standing!"],
    "bot_error": ["Ref here: {cat}'s code tripped over itself ({error}). It loses that turn."],
}


def template_line(e):
    pool = LINES["kill"].get(e.get("w"), LINES["kill"]["fish"]) if e["type"] == "kill" else LINES.get(e["type"], ["..."])
    text = random.choice(pool).format(**{k: v for k, v in e.items() if isinstance(v, str)} | {"k": e.get("k", ""), "v": e.get("v", "")})
    if e["type"] == "kill" and e.get("low"):
        text += " And on a sliver of health!"
    return text


SPOKEN = {"first", "kill", "ring", "final2", "win", "ring_start", "hurt"}


def commentary(events, cats):
    """Return [{t, who, text}] for the replay. Uses Nosana if set up, else templates."""
    lines = [dict(t=e["t"], who="ref" if e["type"] == "bot_error" else "hype", text=template_line(e), source="template")
             for e in events if e["type"] in LINES]
    win = next((e for e in events if e["type"] == "win"), None)
    by_name = {c["name"]: c for c in cats}
    if win and win["k"] in by_name:
        c = by_name[win["k"]]
        lines.append(dict(t=win["t"] + 40, who="analyst", source="template",
                          text=f"{c['name']} won as a {CAT_NAMES[c['cat']]} with the {WEAPON_NAMES[c['weapon']].lower()}: "
                               f"{win['kills']} elimination{'s' if win['kills'] != 1 else ''}, finishing on {win['hp']} health."))
    if not nosana_ready():
        return lines
    try:
        hype_idx = [i for i, l in enumerate(lines) if l["who"] == "hype"][:24]
        roster = "; ".join(f"{c['name']} ({CAT_NAMES[c['cat']]}, {WEAPON_NAMES[c['weapon']]}, plan: {', '.join(c['tags'])})" for c in cats)
        facts = [f"{n + 1}. {lines[i]['text']}" for n, i in enumerate(hype_idx)]
        prompt = (f"You are two sports commentators for a cat battle game. The cats: {roster}.\n"
                  f"Here are {len(facts)} moments from the match, in order:\n" + "\n".join(facts) +
                  f"\n\nReply with ONLY a JSON object: {{\"hype\": [exactly {len(facts)} strings], \"analyst\": \"string\"}}. "
                  "Each hype string is an excited one-sentence call of that moment (max 18 words, keep the cat names, "
                  "cat puns welcome). The analyst string is two calm sentences explaining why the winner's plan worked.")
        reply = _client("nosana").chat.completions.create(
            model=NOSANA_MODEL, messages=[{"role": "user", "content": prompt}], temperature=.9, max_tokens=1200)
        data = _json_from(reply.choices[0].message.content)
        hype = data.get("hype") or []
        for n, i in enumerate(hype_idx):
            if n < len(hype) and isinstance(hype[n], str) and hype[n].strip():
                lines[i]["text"] = hype[n].strip()[:160]
                lines[i]["source"] = "nosana"
        if isinstance(data.get("analyst"), str) and win:
            lines.append(dict(t=win["t"] + 90, who="analyst", text=data["analyst"].strip()[:300], source="nosana"))
    except Exception as e:  # keep the template lines
        print("[nosana] commentary failed, using built-in lines:", e)
    return lines
