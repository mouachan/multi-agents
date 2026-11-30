"""Montage plan -> overlays (PNG, rendered by Chromium), music, voice track and out/build/montage.sh (ffmpeg).

The video must be understood without sound (it loops on trade show screens): a full-screen card opens each
chapter, the chapter and the progress stay above the capture, and each clip has one short caption under it,
on screen long enough to be read while watching (footage too short for its caption is slowed down, then its
last frame held).

Reads out/rec/marks.json (see record.py, merge_marks.py). Each clip of PLAN: an id (its narration line has
the same id), the scene, start and end marks ("label+1.5" offsets), the speed, the caption (ten words at most)
and a badge. The captions describe what was filmed: check them against the footage after a new recording.
With VOICE_JSON (narration.py), each clip also lasts at least its spoken line and the music is ducked under
the voice.
"""
import html
import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import music  # noqa: E402

REC = os.environ.get("REC", "/work/out/rec")
BUILD = os.environ.get("BUILD", "/work/out/build")
os.makedirs(BUILD, exist_ok=True)
FPS = 30
XF, XF_CHAPTER = 0.4, 0.8                 # cross-fade between clips, fade through black around the cards
W, H = 1920, 1080

m = json.load(open(f"{REC}/marks.json"))
S = m["scenes"]
INFO = m.get("info", {})


def t(scene, expr):
    mt = re.fullmatch(r"([a-z_0-9]+)([+-][0-9.]+)?", expr)
    label, off = mt.group(1), float(mt.group(2) or 0)
    return S[scene]["marks"][label] + off


def has(scene, *labels):
    return scene in S and all(lab in S[scene]["marks"] for lab in labels)


# processing time per domain, as shown by the UI (record.py reads it); RUN_TIME='{"tenders": "52 s"}' overrides
RUN_TIME = {k[:-len("_run_time")]: v for k, v in INFO.items() if k.endswith("_run_time")}
RUN_TIME.update(json.loads(os.environ.get("RUN_TIME", "{}")))


def wait_minutes(scene):
    if scene in RUN_TIME:
        return RUN_TIME[scene]
    secs = t(scene, "decided") - t(scene, "processing_started")
    return f"{secs / 60:.0f} min" if secs >= 90 else f"{secs:.0f} s"


CHAPTERS = [   # key, short name (agenda), title, what the viewer is about to see, its scenes
    ("maas", "Models", "Models-as-a-Service",
     "The models the agents use, and who may call them", ("maas_models", "maas_subs")),
    ("hub", "AI hub", "Agents and tools in the AI hub",
     "Three business agents and their MCP servers, published in Red Hat AI", ("agents", "mcp")),
    ("work", "Agents at work", "The agents at work",
     "Real cases processed live: a claim, a tender, a parcel complaint", ("home", "claims", "tenders", "postal")),
    ("review", "Human review", "Human in the loop",
     "When the agent is not sure, a person questions it and decides", ("review",)),
    ("chat", "Chat", "Chat and live trace",
     "Ask in plain English, then follow each step of the agents", ("chat",)),
    ("mlflow", "MLflow", "Traces in MLflow",
     "Every agent run is recorded, step by step, on Red Hat AI", ("mlflow",)),
    ("gov", "Governance", "Governance on OpenShift",
     "Access profiles are OpenShift groups, and everything runs on OpenShift", ("admin", "console")),
    ("sandbox", "Sandbox", "OpenShell sandbox",
     "The code the agents write runs isolated, enforced by the kernel", ("sandbox",)),
]


def clip(cid, scene, a, z, speed, cap, badge=None):
    """badge: a text, or "ff" for the fast-forward factor (shown from ×1.5). Plain text: emojis render in colour."""
    return {"kind": "clip", "id": cid, "scene": scene, "a": a, "z": z, "speed": speed, "cap": cap, "badge": badge}


CLIPS = []
if has("maas_models", "ready", "end"):
    CLIPS.append(clip("maas-models", "maas_models", "ready", "end", 1.0,
                      "Two models served by the platform: Llama 4 Scout, GPT-OSS"))
if has("maas_subs", "ready", "detail", "end"):
    CLIPS.append(clip("maas-subs", "maas_subs", "ready", "detail-0.3", 1.2,
                      "Subscriptions: which OpenShift groups may call which models"))
    CLIPS.append(clip("maas-limits", "maas_subs", "detail-0.3", "end", 1.2,
                      "Each group: its models and 3 million tokens per hour"))
if has("agents", "ready", "detail", "end"):
    CLIPS.append(clip("agents", "agents", "ready", "detail-0.3", 1.3,
                      "Three business agents, published in the Red Hat AI hub"))
    CLIPS.append(clip("agent-page", "agents", "detail-0.3", "end", 1.3,
                      "Each agent has its page: role, A2A framework, README"))
if has("mcp", "ready", "detail", "detail_end", "end"):
    CLIPS.append(clip("mcp", "mcp", "ready", "detail-0.3", 1.3, "Their tools come from MCP servers"))
    CLIPS.append(clip("mcp-tools", "mcp", "detail-0.3", "detail_end", 1.0,
                      "An MCP server lists its tools, here read-only"))
    CLIPS.append(clip("mcp-deployed", "mcp", "detail_end", "end", 1.2,
                      "7 MCP servers deployed, behind the MCP Gateway"))
if has("home", "ready", "end"):
    CLIPS.append(clip("home", "home", "ready", "end", 1.4, "One platform, three business domains, one agent each"))
if has("claims", "ready", "processing_shown"):
    CLIPS.append(clip("claims-start", "claims", "ready", "processing_shown", 1.5,
                      "A new insurance claim: one click starts the agent"))
RESULTS = {   # caption when the agent decided, caption when it handed the case over to a person
    "claims": ("Decision, confidence and reasoning; payout computed in a sandbox",
               "Not sure enough: the agent hands the claim to a person"),
    "tenders": ("Tender analysed: recommendation, confidence and reasoning",
                "Not sure enough: the agent hands the tender to a person"),
    "postal": ("Parcel complaint decided, with confidence and reasoning",
               "Not sure enough: the complaint goes to a person"),
}
for d, caps in RESULTS.items():
    if has(d, "decided", "end") and (d in RUN_TIME or has(d, "processing_started")):
        review = bool(INFO.get(f"{d}_review"))
        CLIPS.append(clip(f"{d}-result" + ("-review" if review else ""), d, "decided-1", "end-2.6", 1.6,
                          caps[review], f"Agent run: {wait_minutes(d)}"))
if has("review", "brief", "case_open"):
    CLIPS.append(clip("review-brief", "review", "brief", "case_open", 1.2,
                      "Why the agent hands it over, and what to check"))
if has("review", "case_open", "answered", "answer_shown", "end"):
    ask = t("review", "answered") - t("review", "case_open")
    CLIPS.append(clip("review-ask", "review", "case_open", "answered", max(1.0, ask / 7.0),
                      "Before deciding, the reviewer questions the agent", "ff"))
    CLIPS.append(clip("review-answer", "review", "answered", "answer_shown+5", 1.0,
                      "The agent answers with read-only tools, names masked"))
    CLIPS.append(clip("review-decide", "review", "answer_shown+5", "end", 1.4,
                      "The human decides and writes down why"))
if has("chat", "ready", "sent", "done", "trace_top", "end"):
    CLIPS.append(clip("chat-ask", "chat", "ready", "sent+2.5", 1.2, "Ask in plain English: the right agent takes it"))
    live = t("chat", "done") - t("chat", "sent+2.5")
    CLIPS.append(clip("chat-live", "chat", "sent+2.5", "done", max(1.0, live / 8.0),
                      "Live trace: routing, A2A, guardrails, MCP tools, sandbox", "ff"))
    CLIPS.append(clip("chat-summary", "chat", "trace_top", "end", 1.8,
                      "Each turn: model, tokens, guardrails, link to MLflow"))
if has("mlflow", "traces", "trace_open", "end"):
    # from the traces list: before it, the page is blank while the workspace and the experiment load
    CLIPS.append(clip("mlflow-traces", "mlflow", "traces", "trace_open-0.5", 1.8, "Every agent run is a trace in MLflow"))
    CLIPS.append(clip("mlflow-trace", "mlflow", "trace_open-0.5", "end", 1.8,
                      "Each step: guardrails, tool calls, sandbox run, tokens"))
if has("admin", "profiles", "end"):
    CLIPS.append(clip("admin", "admin", "profiles-0.3", "end", 1.1,
                      "Access profiles are OpenShift groups, each with a quota"))
if has("console", "ready", "end"):
    CLIPS.append(clip("console", "console", "ready", "end", 1.1, "Agents, MCP servers, guardrails, data: all on OpenShift"))
if has("sandbox", "ready", "run", "end"):
    CLIPS.append(clip("sandbox-policy", "sandbox", "ready", "run+1", 1.4,
                      "Agent code runs in a sandbox: no network, locked files"))
    CLIPS.append(clip("sandbox-run", "sandbox", "run+1", "end", 1.8,
                      "Live test: internet, system writes, outside reads denied"))


def chaptered(clips):
    """The title card, a card before the first clip of each chapter, the clips, the end card."""
    present = [c for c in CHAPTERS if any(k["scene"] in c[4] for k in clips)]
    of = {scene: n for n, c in enumerate(present, 1) for scene in c[4]}
    plan, cur = [{"kind": "card", "id": "title"}], None
    for k in clips:
        n = of[k["scene"]]
        if n != cur:
            plan.append({"kind": "chapter", "id": f"chapter-{present[n - 1][0]}", "n": n})
            cur = n
        plan.append({**k, "n": n})
    plan.append({"kind": "card", "id": "end"})
    return present, plan


CHAPTERS_ON, PLAN = chaptered(CLIPS)

CARD_SECS = {"title": 6.5, "chapter": 4.2, "end": 5.0}
MIN_SPEED = 0.8                           # slowest footage before its last frame is held


def read_secs(caption):
    """Time to read a caption while watching the demo: 2 s + 0.3 s per word, at least 4 s."""
    return max(4.0, 2.0 + 0.3 * len(caption.split()))


FONTS = ('<link rel="preconnect" href="https://fonts.gstatic.com">'
         '<link href="https://fonts.googleapis.com/css2?family=Red+Hat+Display:wght@500;700;900&'
         'family=Red+Hat+Text:wght@400;500;700&display=swap" rel="stylesheet">')
# layout: the chapter and the progress above, the capture at 83 % in the middle, the caption under it
VW, VH, VX, VY = 1600, 900, 160, 68
BG = "#111215"
HEAD_HTML = """<html><head>{fonts}<style>
html,body{{margin:0;background:transparent;width:1920px;height:1080px;}}
.head{{position:absolute;left:160px;right:160px;top:0;height:68px;display:flex;align-items:center;color:#fff}}
.k{{font:700 22px 'Red Hat Text',sans-serif;color:#ff5c5c;letter-spacing:2.5px;text-transform:uppercase;margin-right:20px}}
.ti{{font:700 30px 'Red Hat Display',sans-serif;flex:1}}
.bar i{{display:inline-block;width:52px;height:7px;border-radius:4px;margin-left:8px;background:rgba(255,255,255,.16)}}
.bar i.done{{background:rgba(255,255,255,.6)}}
.bar i.now{{background:#ee0000}}
</style></head><body><div class="head"><span class="k">Chapter {n} / {total}</span><span class="ti">{title}</span>
<span class="bar">{bar}</span></div></body></html>"""
CAPTION_HTML = """<html><head>{fonts}<style>
html,body{{margin:0;background:transparent;width:1920px;height:1080px;}}
.cap{{position:absolute;left:160px;right:160px;top:968px;height:112px;display:flex;align-items:center;gap:24px;color:#fff}}
.t{{flex:1;min-width:0;white-space:nowrap;overflow:hidden;border-left:6px solid #ee0000;padding-left:22px;
 font:700 46px/1.15 'Red Hat Display',sans-serif;letter-spacing:-.2px}}
.b{{font:500 26px 'Red Hat Text',sans-serif;color:#e8e8e8;border:1.5px solid rgba(255,255,255,.35);border-radius:30px;
 padding:6px 18px;white-space:nowrap}}
</style></head><body><div class="cap"><div class="t">{caption}</div>{badge}</div></body></html>"""
FIT_JS = """() => { const t = document.querySelector('.t'); let s = 46;
  while (t.scrollWidth > t.clientWidth && s > 34) t.style.fontSize = (--s) + 'px';
  return s; }"""
MASK_HTML = """<html><head><style>
html,body{{margin:0;background:transparent;width:1920px;height:1080px;overflow:hidden}}
.hole{{position:absolute;left:{x}px;top:{y}px;width:{w}px;height:{h}px;border-radius:14px;
 box-shadow:0 0 0 3000px {bg};outline:1px solid rgba(255,255,255,.10);outline-offset:-1px}}
</style></head><body><div class="hole"></div></body></html>"""
CARD_HTML = """<html><head>{fonts}<style>
html,body{{margin:0;width:1920px;height:1080px;overflow:hidden;
 background:radial-gradient(1200px 700px at 78% 20%,rgba(238,0,0,.28),transparent 60%),linear-gradient(135deg,#0c0d10,#1b1d23);}}
.wrap{{position:absolute;left:140px;top:{top}px;right:140px;color:#fff}}
.kicker{{font:500 30px 'Red Hat Text',sans-serif;color:#ff5c5c;letter-spacing:3px;text-transform:uppercase}}
h1{{font:900 96px/1.05 'Red Hat Display',sans-serif;margin:22px 0 30px;letter-spacing:-1.5px}}
.bar{{width:120px;height:8px;background:#ee0000;border-radius:4px;margin-bottom:36px}}
.blurb{{font:400 42px/1.3 'Red Hat Text',sans-serif;color:#d6d8de;max-width:1500px;margin:0}}
.tech{{font:400 28px/1.4 'Red Hat Text',sans-serif;color:#b8bac1;margin:0}}
.chips span{{display:inline-block;font:500 27px 'Red Hat Text',sans-serif;color:#e8e8e8;border:1.5px solid rgba(255,255,255,.28);
 border-radius:40px;padding:10px 24px;margin:0 14px 14px 0}}
.agenda{{position:absolute;left:140px;right:140px;bottom:80px}}
.agenda span{{display:inline-block;font:500 25px 'Red Hat Text',sans-serif;border-radius:40px;padding:9px 20px;margin:0 10px 12px 0;
 color:rgba(255,255,255,.75);border:1.5px solid rgba(255,255,255,.3)}}
.agenda span b{{font-weight:700;margin-right:8px;color:#ff5c5c}}
.agenda span.done{{color:rgba(255,255,255,.78);border-color:rgba(255,255,255,.4)}}
.agenda span.done b{{color:rgba(255,255,255,.78)}}
.agenda span.now{{color:#fff;background:#ee0000;border-color:#ee0000;font-weight:700}}
.agenda span.now b{{color:#fff}}
.agenda span.todo{{color:rgba(255,255,255,.36);border-color:rgba(255,255,255,.12)}}
.agenda span.todo b{{color:rgba(255,255,255,.36)}}
</style></head><body><div class="wrap"><div class="kicker">{kicker}</div><h1>{title}</h1><div class="bar"></div>{body}</div>
<div class="agenda">{agenda}</div></body></html>"""
CARDS = {
    # no product version nor component that may be renamed in the titles: the video outlives them
    "title": ("Demo", "Agentic AI on<br>Red Hat AI",
              "A2A agents · MCP Gateway · NeMo Guardrails · OpenShell · MLflow · Models-as-a-Service"),
    "end": ("Multi-agent platform", "Business agents,<br>governed and traced",
            ["Claims", "Tenders", "Mail & Parcels", "Human review", "OpenShell sandbox", "OpenShift groups = access profiles",
             "MaaS quotas", "MLflow traces"]),
}


def agenda(now=None):
    """The chapters as numbered chips: done (ticked), current (red) and to come; all alike on the title card."""
    def cls(n):
        return "" if now is None else "done" if n < now else "now" if n == now else "todo"
    return "".join(f'<span class="{cls(n)}"><b>{"✓" if cls(n) == "done" else n}</b>{html.escape(c[1])}</span>'
                   for n, c in enumerate(CHAPTERS_ON, 1))


def card_html(item):
    if item["kind"] == "chapter":
        _, _, title, blurb, _ = CHAPTERS_ON[item["n"] - 1]
        return CARD_HTML.format(fonts=FONTS, top=250, kicker=f"Chapter {item['n']} / {len(CHAPTERS_ON)}",
                                title=html.escape(title), body=f'<p class="blurb">{html.escape(blurb)}</p>',
                                agenda=agenda(item["n"]))
    kicker, title, extra = CARDS[item["id"]]
    if item["id"] == "title":
        return CARD_HTML.format(fonts=FONTS, top=190, kicker=kicker, title=title,
                                body=f'<p class="tech">{html.escape(extra)}</p>', agenda=agenda())
    chips = "".join(f"<span>{html.escape(c)}</span>" for c in extra)
    return CARD_HTML.format(fonts=FONTS, top=300, kicker=kicker, title=title, body=f'<div class="chips">{chips}</div>',
                            agenda="")


def render_overlays(plan):
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": W, "height": H})

        def load(markup):
            pg.set_content(markup)
            pg.evaluate("document.fonts.ready")
            pg.wait_for_timeout(400)

        load(MASK_HTML.format(x=VX, y=VY, w=VW, h=VH, bg=BG))
        pg.screenshot(path=f"{BUILD}/mask.png", omit_background=True)
        total = len(CHAPTERS_ON)
        for n, c in enumerate(CHAPTERS_ON, 1):
            bar = "".join(f'<i class="{"done" if k < n else "now" if k == n else ""}"></i>' for k in range(1, total + 1))
            load(HEAD_HTML.format(fonts=FONTS, n=n, total=total, title=html.escape(c[2]), bar=bar))
            pg.screenshot(path=f"{BUILD}/head{n}.png", omit_background=True)
        for i, item in enumerate(plan):
            if item["kind"] != "clip":
                load(card_html(item))
                pg.screenshot(path=f"{BUILD}/ov{i:02d}.png")
                continue
            badge = f'<div class="b">{html.escape(item["badge"])}</div>' if item["badge"] else ""
            load(CAPTION_HTML.format(fonts=FONTS, caption=html.escape(item["cap"]), badge=badge))
            size = pg.evaluate(FIT_JS)
            if size < 40:
                print(f"!! caption of {item['id']} shrunk to {size}px: shorten it", flush=True)
            pg.screenshot(path=f"{BUILD}/ov{i:02d}.png", omit_background=True)
        b.close()


def frames(sec):
    return round(sec * FPS) / FPS


VOICE_JSON = os.environ.get("VOICE_JSON")              # narration.json: the spoken lines, by clip id
VOICE_LEAD, VOICE_TAIL = 0.45, 0.45                      # silence before / after each line inside its clip


def voice_lines():
    if not VOICE_JSON:
        return {}
    lines = {x["id"]: x for x in json.load(open(VOICE_JSON))["lines"]}
    silent = [item["id"] for item in PLAN if item["id"] not in lines]
    if silent:
        print(f"!! no narration line for: {', '.join(silent)}", flush=True)
    return lines


def timing(item, voice):
    """Duration of the item; for a clip, its speed (lowered so the caption can be read) and its frozen tail."""
    need = voice[item["id"]]["seconds"] + VOICE_LEAD + VOICE_TAIL if item["id"] in voice else 0
    if item["kind"] != "clip":
        item["d"] = frames(max(CARD_SECS["chapter" if item["kind"] == "chapter" else item["id"]], need))
        return
    src = t(item["scene"], item["z"]) - t(item["scene"], item["a"])
    need = max(need, read_secs(item["cap"]))
    item["speed"] = max(MIN_SPEED, min(item["speed"], src / need))
    item["seen"] = frames(src / item["speed"])
    item["d"] = frames(max(item["seen"], need))
    if item["badge"] == "ff":
        item["badge"] = f"Fast-forward ×{item['speed']:.0f}" if item["speed"] >= 1.5 else None


def build_script(voice):
    lines = ["set -e", f"cd {BUILD}"]
    for i, item in enumerate(PLAN):
        timing(item, voice)
        out, d = f"clip{i:02d}.mp4", item["d"]
        if item["kind"] != "clip":
            fade = ",fade=t=in:st=0:d=0.5" if i == 0 else ""
            lines.append(f"ffmpeg -hide_banner -loglevel error -y -loop 1 -framerate {FPS} -t {d} -i ov{i:02d}.png "
                         f"-vf \"format=yuv420p{fade}\" -c:v libx264 -preset medium -crf 18 -r {FPS} {out}")
            continue
        start, end = t(item["scene"], item["a"]), t(item["scene"], item["z"])
        hold = f",tpad=stop_mode=clone:stop_duration={d - item['seen'] + 0.1:.2f}" if d > item["seen"] else ""
        src = f"{REC}/{S[item['scene']]['video']}"
        fo = max(0.0, d - 0.55)
        lines.append(
            f"ffmpeg -hide_banner -loglevel error -y -ss {start:.2f} -t {end - start:.2f} -i {src} "
            f"-loop 1 -i mask.png -loop 1 -i head{item['n']}.png -loop 1 -i ov{i:02d}.png "
            f"-filter_complex \"[0:v]setpts=(PTS-STARTPTS)/{item['speed']:.4f},fps={FPS}{hold},"
            f"scale={VW}:{VH}:flags=lanczos,pad={W}:{H}:{VX}:{VY}:color=0x111215,format=rgba[v];"
            f"[v][1:v]overlay=0:0:shortest=1[m];[m][2:v]overlay=0:0:shortest=1[h];"
            f"[3:v]format=rgba,fade=t=in:st=0.2:d=0.4:alpha=1,fade=t=out:st={fo:.2f}:d=0.4:alpha=1[c];"
            f"[h][c]overlay=0:0:shortest=1,format=yuv420p\" -t {d} -an -c:v libx264 -preset medium -crf 18 -r {FPS} {out}")
    # transitions: a short cross-fade inside a chapter, a fade through black around the cards
    inputs = " ".join(f"-i clip{i:02d}.mp4" for i in range(len(PLAN)))
    starts, chain, prev, acc = [0.0], [], "[0:v]", PLAN[0]["d"]
    for i in range(1, len(PLAN)):
        inside = PLAN[i - 1]["kind"] == PLAN[i]["kind"] == "clip"
        kind, x = ("fade", XF) if inside else ("fadeblack", XF_CHAPTER)
        starts.append(acc - x)
        chain.append(f"{prev}[{i}:v]xfade=transition={kind}:duration={x}:offset={acc - x:.3f}[x{i}]")
        prev, acc = f"[x{i}]", acc + PLAN[i]["d"] - x
    total = acc
    fade_out = total - 3.0
    music = (f"[{len(PLAN)}:a]atrim=0:{total:.2f},afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out:.2f}:d=3,"
             f"volume={0.55 if voice else 0.85}")
    if voice:
        build_voice_track(voice, starts, total)
        audio = (f"{music}[m0];[{len(PLAN) + 1}:a]aresample=44100,pan=stereo|c0=c0|c1=c0,asplit=2[vs][vm];"
                 f"[m0][vs]sidechaincompress=threshold=0.015:ratio=10:attack=25:release=450[md];"
                 f"[md][vm]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[a]")
        extra_in = "-i music.wav -i voice.wav"
    else:
        audio, extra_in = f"{music}[a]", "-i music.wav"
    lines.append(
        f"ffmpeg -hide_banner -loglevel error -y {inputs} {extra_in} -filter_complex "
        f"\"{';'.join(chain)};{prev}fade=t=out:st={total - 0.8:.2f}:d=0.8,format=yuv420p[v];{audio}\" "
        f"-map \"[v]\" -map \"[a]\" -c:v libx264 -preset slow -crf 19 -pix_fmt yuv420p -r {FPS} "
        f"-c:a aac -b:a 192k -movflags +faststart final.mp4")
    open(f"{BUILD}/montage.sh", "w").write("\n".join(lines) + "\n")
    return total, starts


def build_voice_track(voice, starts, total):
    """All the lines on one 24 kHz track, each at its clip start + VOICE_LEAD, normalised to -1 dBFS."""
    import wave
    import numpy as np
    rate = 24000
    track = np.zeros(int((total + 1) * rate), dtype=np.float32)
    for item, start in zip(PLAN, starts):
        if item["id"] not in voice:
            continue
        with wave.open(voice[item["id"]]["wav"]) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        i = int((start + VOICE_LEAD) * rate)
        track[i:i + len(pcm)] += pcm[:len(track) - i]
    track *= 0.89 / max(1e-6, np.max(np.abs(track)))
    with wave.open(f"{BUILD}/voice.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((track * 32767).astype(np.int16).tobytes())


if __name__ == "__main__":
    total, starts = build_script(voice_lines())
    for item in PLAN:
        if item["kind"] == "clip":
            held = item["d"] - item["seen"]
            print(f"{item['d']:6.2f}s  {item['id']:22s} ×{item['speed']:.2f}{f'  hold {held:.1f}s' if held > 0.05 else '':12s}"
                  f"  {item['cap']}{'   [' + item['badge'] + ']' if item['badge'] else ''}")
        else:
            print(f"{item['d']:6.2f}s  [{item['id']}]")
    print(f"TOTAL ≈ {total:.1f}s ({len(PLAN)} items, {len(CHAPTERS_ON)} chapters)")
    print("YouTube chapters")
    print("0:00 Introduction")
    for item, start in zip(PLAN, starts):
        if item["kind"] == "chapter":
            st = int(start)
            print(f"{st // 60}:{st % 60:02d} {CHAPTERS_ON[item['n'] - 1][2]}")
    if "--plan" in sys.argv:
        sys.exit(0)
    render_overlays(PLAN)
    music.main(total + 1.5, f"{BUILD}/music.wav")
