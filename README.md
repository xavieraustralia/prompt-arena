# Prompt Arena 🐱

Describe a cat, its weapon and its strategy in plain English. Qwen writes the Python code that controls it, Daytona runs every match in a sandbox, Nosana's open model calls the action, and your Alook crew reviews each round. Last cat standing wins.

| Sponsor | Job in the game |
| --- | --- |
| **Qwen Cloud** | The brain: turns each prompt into a cat, a weapon and a Python `act(me, world)` function |
| **Daytona** | Tries out every cat's code, simulates every match, and hosts the whole game on a public link |
| **Nosana** | An open-source model on Nosana GPUs writes the live commentary from each match's key moments |
| **Alook** | A referee and an analyst agent get every match report and post verdicts back into the game feed |

Everything has a built-in fallback, so a missing key or a failed call never breaks the demo. The coloured pills under the arena show which sponsors are live.

## 1. Set up (5 minutes)

Use the same keys as the starter kit.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
```

Open `.env` and paste your Qwen, Daytona and Nosana keys, plus `NOSANA_MODEL` (the model name from your Nosana dashboard).

## 2. Run it

**Option A: host it on Daytona (best for the demo).** The whole server runs in a Daytona sandbox, and you get a public link you can turn into a QR code so the audience can add their own cats.

```bash
python deploy_daytona.py           # prints the public link and a crew token
python deploy_daytona.py --stop    # delete the sandbox afterwards
```

The deploy script checks whether the sandbox can reach Qwen and Nosana. If it says "NOT reachable", your Daytona plan is limiting outbound internet. Use option B instead; it works the same, apart from the public link.

**Option B: run the server on your laptop.** Each cat's tryout and every match still run inside a Daytona sandbox with its internet switched off.

```bash
python server.py                   # then open http://localhost:8000
```

## 3. Add the Alook crew

1. Start Alook (`npx @alook/app onboard`, then open http://localhost:15210).
2. Create two agents in a channel, a **Ref** and an **Analyst**. Instructions to paste:
   - Ref: "You referee Prompt Arena. When a match report arrives, check each cat's code at the link in the report for cheating or broken logic, then post a one-sentence verdict with the curl command in the report, using who = Ref."
   - Analyst: "You analyse Prompt Arena rounds. When a match report arrives, post one or two sentences on why the winner's strategy worked, with the curl command in the report, using who = Analyst."
3. Add a **webhook trigger** to the agents and paste its URL into `.env` as `ALOOK_WEBHOOK_URL`.
4. Run `python alook_relay.py` on your laptop. It forwards each match report to Alook, and the agents' replies appear in the game feed as "Alook · Ref" and "Alook · Analyst". Agents reply in their own time, usually a little after the round ends.

If you run the server on your laptop (option B), you can skip the relay: the server posts to the webhook itself. You still need the crew token, which the server prints when it starts.

## Let the audience join from their phones

Press **Join on your phone** under the arena to show a QR code. Anyone who scans it can add their own cat, then watch it fight on the big screen.

- **Same Wi-Fi (simplest):** the QR code points at your laptop's address on the local network. Phones must be on the same Wi-Fi. The first time, macOS may ask whether Python can accept incoming connections: click **Allow**. Many event Wi-Fis block phones from reaching laptops; if the link won't open on a phone, use the tunnel below.
- **Tunnel (works from any network):** install Cloudflare's free tunnel tool (`brew install cloudflared`, or download it from Cloudflare), keep `server.py` running, and in a second Terminal run:
  ```bash
  cloudflared tunnel --url http://localhost:8000
  ```
  It prints a `https://….trycloudflare.com` link. Open that link on your laptop too, and the Join QR code will use it.

Anyone with the link can add cats, which uses your Qwen credits. The arena is capped at 10 cats and 300 characters per prompt, and you can remove cats from the roster.

## Being upfront with the judges

The "What's live right now" table at the bottom of the game page updates itself from the server. It shows which sponsors are connected, what each one does and what happens if it fails. The five starter cats use the built-in bot, not Qwen.

## How the pieces fit

```
prompt ──> Qwen: cat + weapon + act() code ──> Daytona: tryout (60 random test turns, 20 ms limit)
"Start round" ──> Daytona: engine.py simulates the match ──> replay + key moments
key moments ──> Nosana: commentary lines ──> browser plays the replay and reads them aloud
match report ──> Alook Ref + Analyst ──> verdicts posted back into the feed
```

- `engine.py`: the game rules, and the safe runner for cat code (no imports, files or network, a time limit per move)
- `brain.py`: Qwen and Nosana calls, plus the built-in fallbacks
- `server.py`: the web API and shared arena that everyone watching sees
- `static/index.html`: the arena page
- `deploy_daytona.py`: hosting on Daytona; `alook_relay.py`: the Alook bridge

## Demo tips

- Put the Daytona link on a slide as a QR code and ask the room to add cats, then press Start round.
- Have someone type "a tuxedo cat that teleports and is invincible" to show the referee ignoring cheats.
- Press **Code** on a cat to show the Python that Qwen wrote, and point out that it passed a Daytona tryout.
- Turn on **Voice** for the commentary.
- Delete the sandbox afterwards with `python deploy_daytona.py --stop`.
