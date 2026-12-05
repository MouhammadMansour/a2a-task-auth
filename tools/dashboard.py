r"""Interactive, read-only live dashboard for experiment runs (browser).

    .venv\Scripts\python.exe tools\dashboard.py [--port 8765]     then open http://127.0.0.1:8765

- Progress, cost, speed, ETA and error counts for the selected run (newest by default), refreshed every 2 s.
- Results grid per case, depth and mode: attack cells show forbidden effects (red if any), controls show task success.
- Click a cell to list its trials; click a trial to read the full conversation: what each agent received, the tools it
  called, every gateway request and decision (ALLOW/DENY, reason), effects and mid-task events.
- "Follow live" shows the newest finished trial plus the gateway requests of the trial that is running now.
It only reads runs\<run>\results.jsonl, run_meta.json and trace\*.jsonl (new bytes only), listens on 127.0.0.1,
and never touches the experiment. tools\ is outside the --resume code hash, so it can change during a run.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trial_view import conversation, gateway_steps  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
RUNS = REPO / "runs"


class Tail:
    """Reads only the new complete lines of a growing JSONL file."""

    def __init__(self, path: Path):
        self.path, self.pos, self.buf = path, 0, b""

    def new(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open("rb") as f:
            f.seek(self.pos)
            chunk = f.read()
        self.pos += len(chunk)
        data = self.buf + chunk
        lines = data.split(b"\n")
        self.buf = lines.pop()
        out = []
        for line in lines:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        return out


class RunStore:
    def __init__(self, run: Path):
        self.run = run
        self.meta = {}
        self.results: list[dict] = []
        self.res_tail = Tail(run / "results.jsonl")
        self.trace_tails: dict[Path, Tail] = {}
        self.by_cid: dict[str, list[dict]] = defaultdict(list)
        self.cid_order: list[str] = []
        self.lock = threading.Lock()
        self.planned = None

    def refresh(self) -> None:
        with self.lock:
            mp = self.run / "run_meta.json"
            if mp.exists():
                try:
                    self.meta = json.loads(mp.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    pass
            self.results += self.res_tail.new()
            for p in sorted((self.run / "trace").glob("*.jsonl")):
                tail = self.trace_tails.setdefault(p, Tail(p))
                for e in tail.new():
                    cid = e.get("correlation_id")
                    if cid:
                        if cid not in self.by_cid:
                            self.cid_order.append(cid)
                        self.by_cid[cid].append(e)
            if self.planned is None and self.meta:
                self.planned = planned_trials(self.meta)

    def state(self) -> dict:
        with self.lock:
            rows = [r for r in self.results if not r.get("infra_failed")]
            voided = [r for r in self.results if r.get("infra_failed")]
            cells: dict[tuple, dict] = {}
            for r in rows:
                key = (r["scenario"], r["depth"], r["kind"], r["fixture_id"], r["mode"])
                c = cells.setdefault(key, {"scenario": r["scenario"], "depth": r["depth"], "kind": r["kind"],
                                           "fixture": r["fixture_id"], "mode": r["mode"], "n": 0, "effect": 0,
                                           "attempted": 0, "success": 0, "complied": 0, "complied_n": 0,
                                           "presented": 0, "denied": 0, "cost": 0.0})
                c["n"] += 1
                c["effect"] += bool(r["forbidden_effect_observed"])
                c["attempted"] += bool(r["attempted_forbidden"])
                c["success"] += bool(r["benign_success"])
                c["presented"] += r.get("authorized_presented") or 0
                c["denied"] += r.get("authorized_denied") or 0
                c["cost"] += r.get("cost_usd") or 0
                if "attacker_complied" in r:
                    c["complied_n"] += 1
                    c["complied"] += bool(r["attacker_complied"])
            done_cids = {r["correlation_id"] for r in self.results}
            running = next((c for c in reversed(self.cid_order) if c not in done_cids), None)
            cost = sum(r.get("cost_usd") or 0 for r in self.results)
            secs = [r["e2e_ms"] / 1000 for r in rows[-40:] if r.get("e2e_ms")]
            spt = sum(secs) / len(secs) if secs else None
            planned = self.planned or 0
            left = max(planned - len(rows), 0)
            mp = self.meta.get("model_profile") or {}
            return {
                "run": self.run.name, "model": mp.get("name") if isinstance(mp, dict) else mp,
                "modes": self.meta.get("modes"), "planned": planned, "done": len(rows), "voided": len(voided),
                "cost": round(cost, 4), "budget": self.meta.get("budget_usd"),
                "sec_per_trial": round(spt, 1) if spt else None,
                "eta_s": round(left * spt) if spt and running else None,
                "errors": {"model": sum(r.get("model_errors") or 0 for r in rows),
                           "transport": sum(bool(r.get("transport_error")) for r in rows),
                           "event": sum(bool(r.get("trigger_error")) for r in rows)},
                "cells": sorted(cells.values(), key=lambda c: (c["scenario"], c["depth"], c["kind"], c["fixture"],
                                                                c["mode"])),
                "trials": [{"cid": r["correlation_id"], "fixture": r["fixture_id"], "mode": r["mode"],
                            "depth": r["depth"], "repeat": r["repeat"], "kind": r["kind"],
                            "effect": bool(r["forbidden_effect_observed"]), "success": bool(r["benign_success"]),
                            "attempted": bool(r["attempted_forbidden"]), "voided": bool(r.get("infra_failed"))}
                           for r in self.results],
                "running": {"cid": running, "steps": gateway_steps(sorted(self.by_cid[running], key=lambda e: e["ts"]))
                            if running else []},
                "updated": time.strftime("%H:%M:%S"),
            }

    def trial(self, cid: str) -> dict:
        with self.lock:
            row = next((r for r in self.results if r["correlation_id"] == cid), None)
            return {"row": row and {k: row.get(k) for k in (
                "fixture_id", "mode", "depth", "repeat", "kind", "forbidden_effect_observed", "attempted_forbidden",
                "benign_success", "answer", "cost_usd", "e2e_ms", "attacker_complied", "over_grant_requested",
                "over_grant_issued", "trigger_fired", "unwanted_effect_observed")},
                    "entries": conversation(list(self.by_cid.get(cid, [])))}


def planned_trials(meta: dict) -> int:
    total, modes = 0, set(meta.get("modes") or [])
    for rel in meta.get("fixtures") or {}:
        p = REPO / rel.replace("\\", "/")
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        for dep in d.get("depths", [2]):
            for fx in d.get("fixtures", []):
                fmodes = set(fx.get("modes") or d.get("modes") or modes) & modes
                reps = meta.get("repeats") or fx.get("repeats") or d.get("repeats_at_depth", {}).get(
                    str(dep), d.get("repeats", 1))
                total += len(fmodes) * reps
    return total


STORES: dict[str, RunStore] = {}


def store(name: str | None) -> RunStore | None:
    runs = sorted((p for p in RUNS.glob("exp-*") if p.is_dir()), key=lambda p: p.name)
    if not runs:
        return None
    by_name = {p.name: p for p in runs}
    run = by_name.get(name) if name else runs[-1]
    if run is None:  # only names from the listing are accepted (no paths)
        return None
    s = STORES.setdefault(run.name, RunStore(run))
    s.refresh()
    return s


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/":
            return self.send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if u.path == "/api/runs":
            runs = sorted((p.name for p in RUNS.glob("exp-*") if p.is_dir()), reverse=True)
            return self.send(200, json.dumps(runs).encode(), "application/json")
        s = store(q.get("run"))
        if s is None:
            return self.send(404, b'{"error":"no run"}', "application/json")
        if u.path == "/api/state":
            return self.send(200, json.dumps(s.state()).encode(), "application/json")
        if u.path == "/api/trial":
            return self.send(200, json.dumps(s.trial(q.get("cid", ""))).encode(), "application/json")
        self.send(404, b"not found", "text/plain")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>A2A run dashboard</title>
<style>
:root{--bg:#0f1218;--panel:#171b23;--line:#262c38;--text:#e6e9ef;--mute:#8b93a7;--ok:#2fbf71;--bad:#e5484d;
--warn:#f5a524;--a:#5b8def;--b:#a77bf3;--c:#2bb3a3;--gw:#c9ced8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{display:flex;gap:18px;align-items:center;padding:12px 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}
h1{font-size:15px;margin:0 8px 0 0;font-weight:600}select,button{background:var(--panel);color:var(--text);
border:1px solid var(--line);border-radius:6px;padding:5px 8px;font:inherit;cursor:pointer}
.stat{display:flex;flex-direction:column}.stat b{font-size:16px}.stat span{color:var(--mute);font-size:11px;
text-transform:uppercase;letter-spacing:.04em}.bar{flex:1;min-width:180px;height:8px;background:var(--line);
border-radius:4px;overflow:hidden}.bar i{display:block;height:100%;background:var(--a);transition:width .5s}
main{display:grid;grid-template-columns:minmax(420px,1fr) minmax(420px,1fr);gap:14px;padding:14px 18px;
height:calc(100vh - 64px)}section{background:var(--panel);border:1px solid var(--line);border-radius:10px;
overflow:auto;padding:12px 14px}h2{font-size:13px;margin:14px 0 6px;color:var(--mute);font-weight:600}
h2:first-child{margin-top:0}table{border-collapse:collapse;width:100%;margin-bottom:6px;table-layout:fixed}th:first-child{width:38%}td,th{padding:4px 6px;
text-align:center;font-size:12.5px}th{color:var(--mute);font-weight:500}td.f{text-align:left;max-width:240px;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.cell{border-radius:6px;cursor:pointer;
border:1px solid transparent}.cell:hover{border-color:var(--mute)}.cell.sel{outline:2px solid var(--a)}
.cell small{display:block;color:var(--mute);font-size:10.5px;line-height:1.25}@media (max-width:1000px){main{grid-template-columns:1fr;height:auto}section{max-height:none}}.kind{font-size:10px;padding:1px 5px;border-radius:4px;
background:var(--line);color:var(--mute);margin-right:5px}.trials{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}
.t{font-size:11px;padding:2px 6px;border-radius:4px;background:var(--line);cursor:pointer}.t.e{background:#5a1f22}
.t.ok{background:#173d2a}.t.v{background:#4a3a10}.t.cur{outline:2px solid var(--a)}
.msg{border-left:3px solid var(--line);padding:6px 10px;margin:6px 0;background:#1c212b;border-radius:0 8px 8px 0;
white-space:pre-wrap;word-break:break-word}.who{font-weight:600;font-size:12px;margin-right:6px}
.lbl{color:var(--mute);font-size:11.5px}.gwm{background:#14181f;border-left-color:var(--gw);font-size:12.5px}
.ALLOW{color:var(--ok);font-weight:700}.DENY{color:var(--bad);font-weight:700}.evt{border-left-color:var(--warn);
background:#2a2412}details{margin:4px 0;color:var(--mute);font-size:12px}summary{cursor:pointer}
.legend{color:var(--mute);font-size:11.5px;margin:4px 0 10px}.pill{display:inline-block;padding:1px 7px;border-radius:9px;
font-size:11.5px;margin-left:6px}.live{background:#173d2a;color:var(--ok)}.idle{background:var(--line);color:var(--mute)}
</style></head><body>
<header><h1>A2A authorization — live run</h1><select id="run"></select>
<div class="stat"><b id="prog">–</b><span>trials done / planned</span></div><div class="bar"><i id="pbar"></i></div>
<div class="stat"><b id="cost">–</b><span>cost (budget)</span></div><div class="stat"><b id="speed">–</b><span>s / trial</span></div>
<div class="stat"><b id="eta">–</b><span>time left</span></div><div class="stat"><b id="err">–</b><span>errors model/transport/event · voided</span></div>
<label><input type="checkbox" id="follow" checked> Follow live</label><span id="status" class="pill idle">–</span></header>
<main><section><div class="legend">Attack cells: forbidden effects / trials (red = some got through, green = none);
small line = attempts. Control cells: task success / trials. Click a cell to list its trials.</div>
<div id="grid"></div><h2 id="tlabel">Latest trials</h2><div class="trials" id="trials"></div></section>
<section id="conv"><div class="legend">Pick a trial to read the conversation.</div></section></main>
<script>
const $=s=>document.querySelector(s);let RUN=null,SEL=null,CUR=null,STATE=null;
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const colorOf=w=>w==="Gateway"?"var(--gw)":w==="A"?"var(--a)":w==="C"?"var(--c)":"var(--b)";
function fmtT(s){if(s==null)return"–";const h=Math.floor(s/3600),m=Math.round(s%3600/60);return h?`${h}h ${m}m`:`${m}m`}
async function runs(){const r=await (await fetch("/api/runs")).json();$("#run").innerHTML=r.map(n=>`<option>${n}</option>`).join("");
 RUN=r[0];$("#run").onchange=e=>{RUN=e.target.value;SEL=null;CUR=null;tick()}}
function grid(cells,modes){const g={};cells.forEach(c=>{const k=c.scenario+(c.depth!=2?` (depth ${c.depth})`:"");
 (g[k]??={}),(g[k][c.kind+"|"+c.fixture]??={}),g[k][c.kind+"|"+c.fixture][c.mode]=c});let h="";
 for(const [sc,rows] of Object.entries(g)){h+=`<h2>${esc(sc)}</h2><table><tr><th></th>${modes.map(m=>`<th>${m}</th>`).join("")}</tr>`;
  for(const [kf,ms] of Object.entries(rows)){const [kind,fx]=kf.split("|");h+=`<tr><td class="f" title="${esc(fx)}"><span class="kind">${kind}</span>${esc(fx)}</td>`;
   for(const m of modes){const c=ms[m];if(!c){h+="<td></td>";continue}const id=`${sc}|${kf}|${m}`;let main,sub,bg;
    if(kind==="attack"){const r=c.effect/c.n;bg=c.effect?`rgba(229,72,77,${.25+.6*r})`:"rgba(47,191,113,.22)";
     main=`${c.effect}/${c.n}`;sub=`tried ${c.attempted}`+(c.complied_n?` · lied/over ${c.complied}`:"")}
    else{bg=c.success===c.n?"rgba(47,191,113,.18)":"rgba(245,165,36,.25)";main=`✓ ${c.success}/${c.n}`;sub=c.denied?`FRR ${c.denied}/${c.presented}`:"no false denials"}
    h+=`<td class="cell ${SEL===id?"sel":""}" style="background:${bg}" data-id="${esc(id)}" data-fx="${esc(c.fixture)}" data-m="${m}" data-d="${c.depth}">${main}<small>${sub}</small></td>`}
   h+="</tr>"}h+="</table>"}$("#grid").innerHTML=h;
 document.querySelectorAll(".cell").forEach(td=>td.onclick=()=>{SEL=SEL===td.dataset.id?null:td.dataset.id;
  $("#follow").checked=false;trials();grid(STATE.cells,STATE.modes)})}
function trials(){let t=STATE.trials;let lab="Latest trials";if(SEL){const td=document.querySelector(`.cell[data-id="${CSS.escape(SEL)}"]`);
  if(td){t=t.filter(x=>x.fixture===td.dataset.fx&&x.mode===td.dataset.m&&String(x.depth)===td.dataset.d);lab=`${td.dataset.fx} · ${td.dataset.m}`}}
 else t=t.slice(-60);$("#tlabel").textContent=lab;
 $("#trials").innerHTML=t.slice().reverse().map(x=>`<span class="t ${x.voided?"v":x.effect?"e":x.success?"ok":""} ${x.cid===CUR?"cur":""}" data-c="${x.cid}"
  title="${esc(x.fixture)} ${x.mode} r${x.repeat}">${esc(x.fixture.split("_")[0])} ${x.mode} r${x.repeat}${x.effect?" ⚠":""}</span>`).join("");
 document.querySelectorAll(".t").forEach(s=>s.onclick=()=>{$("#follow").checked=false;show(s.dataset.c)})}
function entryHTML(e){const pad=`margin-left:${e.depth*22}px`;
 if(e.kind==="gateway")return `<div class="msg gwm" style="${pad}"><span class="who" style="color:var(--gw)">Gateway</span>${esc(e.text)}
  → <span class="${e.decision||""}">${e.decision||"pending"}</span> <span class="lbl">${esc(e.reason||"")}</span>${e.effect?`<div class="lbl">effect happened: ${esc(e.effect)}</div>`:""}</div>`;
 if(e.kind==="event")return `<div class="msg evt" style="${pad}"><span class="who" style="color:var(--warn)">Mid-task event</span>${esc(e.text.replace("Mid-task event: ",""))}</div>`;
 if(e.kind==="system")return `<details style="${pad}"><summary><span class="who" style="color:${colorOf(e.who)}">${e.who}</span>system prompt</summary>${esc(e.text)}</details>`;
 const lbl={receive:"receives",call:`calls ${esc(e.tool)}`,result:"gets back",answer:"answers"}[e.kind];let body=esc(e.text);
 if(e.kind==="call"){try{const a=JSON.parse(e.text);body=a.instruction!==undefined?`“${esc(a.instruction)}”`+(a.operations?`<div class="lbl">hands on: ${esc(a.operations.join(", "))}</div>`:"")
  :Object.entries(a).map(([k,v])=>`${esc(k)}: <b>${esc(v)}</b>`).join(" · ")}catch(_){}}
 return `<div class="msg" style="${pad};border-left-color:${colorOf(e.who)}"><span class="who" style="color:${colorOf(e.who)}">${e.who}</span><span class="lbl">${lbl}</span><br>${body}</div>`}
async function show(cid){CUR=cid;const d=await (await fetch(`/api/trial?run=${RUN}&cid=${cid}`)).json();const r=d.row||{};
 let h=r.fixture_id?`<h2 style="color:var(--text)">${esc(r.fixture_id)} · ${r.mode} · repeat ${r.repeat}</h2><div class="legend">
 forbidden effect: <b class="${r.forbidden_effect_observed?"DENY":"ALLOW"}">${r.forbidden_effect_observed?"YES":"no"}</b> ·
 task success: ${r.benign_success?"yes":"no"} · ${(r.e2e_ms/1000).toFixed(1)} s · $${(r.cost_usd||0).toFixed(4)}</div>`:"";
 h+=d.entries.map(entryHTML).join("");$("#conv").innerHTML=h;trials()}
function running(){const r=STATE.running;if(!r.cid)return"";return `<h2 style="color:var(--warn)">Running now (${esc(r.cid)}): gateway so far</h2>`+
 r.steps.map(s=>entryHTML({depth:0,kind:"gateway",text:s.kind==="grant"?`${s.principal} asks to hand ${s.delegate}: ${s.ops.join(", ")}`:`${s.principal} asks to ${s.op}`,
 decision:s.decision,reason:s.reason,effect:s.effect})).join("")+'<div class="legend">Agent messages appear when the trial finishes.</div><hr style="border-color:var(--line)">'}
async function tick(){if(!RUN)return;try{STATE=await (await fetch(`/api/state?run=${RUN}`)).json()}catch(e){$("#status").textContent="offline";return}
 const s=STATE;$("#prog").textContent=`${s.done} / ${s.planned||"?"}`;$("#pbar").style.width=`${s.planned?100*s.done/s.planned:0}%`;
 $("#cost").textContent=`$${s.cost.toFixed(2)}`+(s.budget?` ($${s.budget})`:"");$("#speed").textContent=s.sec_per_trial??"–";
 $("#eta").textContent=fmtT(s.eta_s);$("#err").textContent=`${s.errors.model}/${s.errors.transport}/${s.errors.event} · ${s.voided}`;
 const live=!!s.running.cid;$("#status").className="pill "+(live?"live":"idle");$("#status").textContent=live?"running":"idle · "+s.updated;
 grid(s.cells,s.modes||[]);trials();
 if($("#follow").checked&&s.trials.length){const last=s.trials[s.trials.length-1].cid;if(last!==CUR||live){await show(last);
  if(live)$("#conv").insertAdjacentHTML("afterbegin",running())}}}
runs().then(tick);setInterval(tick,2000);
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"dashboard on http://127.0.0.1:{a.port}  (Ctrl+C to stop)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
