"""The voice-over: one line per item of montage.py's PLAN (cards and clips), by id, spoken by Kokoro.

Writes out/voice/line-<id>.wav (24 kHz mono) and out/voice/narration.json (id, text, duration per line).
The result clips have two lines, "-review" when the agent handed the case over to a person: the montage
picks the one that matches the recording. An item without a line stays silent (the music plays).
The lines spell the acronyms the way they must be pronounced ("M C P", "A to A", "M L flow").
usage: python narration.py [voice] [speed]     (default af_sarah 1.0)
"""
import json
import os
import sys

import numpy as np
import soundfile as sf
from kokoro import KPipeline

VOICE = sys.argv[1] if len(sys.argv) > 1 else "af_sarah"
SPEED = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0

LINES = [
    ("title", "This is a multi-agent platform, running on Red Hat AI."),
    ("chapter-maas", "Part one: Models as a Service."),
    ("maas-models", "The agents use two models served by the platform: Llama four Scout, and G P T O S S."),
    ("maas-subs", "Subscriptions decide which OpenShift groups may call which models,"),
    ("maas-limits", "with token limits, here three million tokens per hour, and the A P I keys of their members."),
    ("chapter-hub", "Part two: the agents and their tools, in the Red Hat AI hub."),
    ("agents", "The three business agents are published in the hub: claims, mail and parcels, and tenders."),
    ("agent-page", "Each agent has its own page: what it does, its A to A framework, its documentation."),
    ("mcp", "Their tools come from M C P servers: claims records, document O C R, knowledge search, parcel tracking, "
            "and a sandboxed code interpreter."),
    ("mcp-tools", "A server page lists its tools. These ones are read-only."),
    ("mcp-deployed", "All seven servers run in the multi-agents project, behind the M C P Gateway."),
    ("chapter-work", "Part three: the agents at work, on real cases."),
    ("home", "One platform, three business domains, each with its own agent."),
    ("claims-start", "A new insurance claim comes in. One click, and the agent reads the P D F and calls its tools."),
    ("claims-result", "Within seconds, it decides, with its confidence and its reasoning. The payout is computed in an "
                      "OpenShell sandbox, and Nemo Guardrails flags the personal data."),
    ("claims-result-review", "On this claim, the agent is not confident enough, so it hands it over to a human."),
    ("tenders-result", "On this tender, the agent gives its recommendation, with its confidence and its reasoning."),
    ("tenders-result-review", "On this tender, the agent is not confident enough, so it hands it over to a human."),
    ("postal-result", "This damaged parcel complaint is decided the same way, with its reasoning."),
    ("postal-result-review", "This damaged parcel complaint is escalated to a person."),
    ("chapter-review", "Part four: the human in the loop."),
    ("review-brief", "When it is not sure, the agent explains why, and lists what the reviewer should check."),
    ("review-ask", "Before deciding, the reviewer can question the agent,"),
    ("review-answer", "which answers with read-only tools, under the same guardrails. Names stay masked."),
    ("review-decide", "The reviewer decides, adds a justification, and confirms. The decision stays with the case."),
    ("chapter-chat", "Part five: the chat, and its live trace."),
    ("chat-ask", "Users can also just ask in plain English. The orchestrator routes the request to the right agent."),
    ("chat-live", "The execution trace shows it live: routing, the A to A call, guardrails, M C P tools, and the sandbox."),
    ("chat-summary", "Every turn is summed up: model, tokens, prompt version, guardrails, and a link to its M L flow trace."),
    ("chapter-mlflow", "Part six: traces in M L flow."),
    ("mlflow-traces", "On Red Hat AI, every agent run is a trace."),
    ("mlflow-trace", "Open one, and you see each step: the guardrails, every M C P tool call, the OpenShell payout run, "
                     "and the model's answer, with tokens and latency."),
    ("chapter-gov", "Part seven: governance, on OpenShift."),
    ("admin", "Access profiles are OpenShift groups, each with its agents, its M C P tools, and its token quota."),
    ("console", "And all of it runs on OpenShift: agents, M C P servers, gateways, guardrails, and data."),
    ("chapter-sandbox", "Last part: the OpenShell sandbox."),
    ("sandbox-policy", "The code the agents write runs in a sandbox, where the kernel enforces the policy: no network, "
                       "and a locked-down file system."),
    ("sandbox-run", "Let's prove it, live. The payout computation runs, but internet access, writing to the system, "
                    "and reading outside the policy, are all denied."),
    ("end", "Business agents on Red Hat AI: governed, observable, and safe."),
]

OUT = os.environ.get("VOICE_OUT", "/work/out/voice")
os.makedirs(OUT, exist_ok=True)
pipe = KPipeline(lang_code="a")
out = []
for cid, text in LINES:
    audio = np.concatenate([a for _, _, a in pipe(text, voice=VOICE, speed=SPEED)])
    path = f"{OUT}/line-{cid}.wav"
    sf.write(path, audio, 24000)
    out.append({"id": cid, "say": text, "seconds": round(len(audio) / 24000, 2), "wav": path})
    print(f"{cid:22s} {len(audio) / 24000:5.1f}s  {text[:60]}", flush=True)
json.dump({"voice": VOICE, "speed": SPEED, "lines": out}, open(f"{OUT}/narration.json", "w"), indent=2)
print("total speech:", round(sum(x["seconds"] for x in out), 1), "s")
