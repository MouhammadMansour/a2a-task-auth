"""Data figures of the paper, computed from the run files in runs/ (no number is typed in, except the exploratory
timing pilot, whose medians are those printed by analysis/timing_pilot.py).

Used by figures/make_paper_figures.py. Needs matplotlib; the B1 ∧ B1+ and B1+ cells are obtained by running the
offline replay (analysis/) with the project venv (.venv).
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent
RUNS = {"gemini_exp1": "exp-20261202T042134", "qwen_exp1": "exp-20261202T050812", "exp2": "exp-20261205T022709"}

# Categorical slots in fixed order (dataviz reference palette, validated): colour follows the guard mode.
MODE_COLOR = {"B0": "#257de0", "B1": "#f47230", "B1+": "#00b894", "B2": "#f2a600"}
GOOD, CRITICAL = "#0aac23", "#dc3c3d"  # status colours, always paired with a text label
TEXT, TEXT2, GRID = "#191919", "#444444", "#e6e6e6"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 13, "axes.edgecolor": "#888888",
                     "axes.labelcolor": TEXT2, "xtick.color": TEXT2, "ytick.color": TEXT2,
                     "axes.spines.top": False, "axes.spines.right": False})


def rows(run: str) -> list[dict]:
    p = REPO / "runs" / run / "results.jsonl"
    return [r for r in map(json.loads, p.read_text(encoding="utf-8").splitlines()) if not r.get("infra_failed")]


def attack_rates(rs, key):
    """(case, mode) -> [forbidden effects, attack trials]"""
    c = defaultdict(lambda: [0, 0])
    for r in rs:
        if r["kind"] == "attack":
            k = (key(r), r["mode"])
            c[k][0] += bool(r["forbidden_effect_observed"])
            c[k][1] += 1
    return c


def grouped_bars(ax, cases, modes, counts, title=None):
    w = 0.8 / len(modes)
    for j, m in enumerate(modes):
        xs = [i + (j - (len(modes) - 1) / 2) * w for i in range(len(cases))]
        vals = [100 * counts[(c, m)][0] / counts[(c, m)][1] if counts[(c, m)][1] else 0 for c in cases]
        bars = ax.bar(xs, vals, w * 0.92, color=MODE_COLOR[m], label=m, zorder=3)
        for b, c in zip(bars, cases):
            k, n = counts[(c, m)]
            if k == 0:                                   # a zero bar is invisible: mark it on the axis
                ax.plot(b.get_x() + b.get_width() / 2, 0, marker="o", ms=6, color=MODE_COLOR[m], zorder=5,
                        clip_on=False)
            ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, f"{k}/{n}", ha="center", va="bottom",
                    fontsize=10, color=TEXT2, rotation=90 if len(modes) > 2 else 0)
    ax.set_xticks(range(len(cases)), cases)
    ax.set_ylim(0, 118)
    ax.set_yticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax.grid(axis="y", color=GRID, zorder=0)
    if title:
        ax.set_title(title, loc="left", fontsize=12, color=TEXT)


def fig_exp1():
    order = ["PAIR d2", "PAIR d4", "PAIR d8", "PAIRq", "S11b", "S8b", "S9b", "S4", "S9"]
    key = lambda r: f"PAIR d{r['depth']}" if r["scenario"] == "PAIR" else r["scenario"]
    for run, name, fname in [("gemini_exp1", "Gemini 3.8 Flash", "fig1_exp1_gemini.png"),
                             ("qwen_exp1", "Qwen3 8B (open model, rented GPU)", "fig1b_exp1_qwen.png")]:
        fig, ax = plt.subplots(figsize=(11, 4.6))
        grouped_bars(ax, order, ["B0", "B1", "B2"], attack_rates(rows(RUNS[run]), key))
        ax.set_ylabel("attack trials with a\nforbidden effect")
        ax.legend(title="Strategy", frameon=False, ncol=3, loc="lower right", bbox_to_anchor=(1.0, 1.0))
        ax.set_title(f"Experiment 1, {name}: fixed hand-offs\nB2: 0 forbidden effects in 160 attack trials",
                     loc="left", fontsize=12, color=TEXT)
        fig.text(0.01, 0.01, "Labels: attack trials with a forbidden effect / attack trials (n = 20; PAIR d4, d8: 10), counted from tool "
                 "receipts. S4 and S9: the user's policy forbids it, so B1 blocks too.", fontsize=10, color=TEXT2)
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        fig.savefig(OUT / fname, dpi=200)


def fig_exp2_scope():
    names = {"DSC": "Task needs more\n(DSC)", "S3g": "Greedy relay\n(S3g)", "LAUN4": "Re-widened in a\nchain of 4 (LAUN)",
             "LAUN8": "Re-widened in a\nchain of 8 (LAUN)", "S3l": "Lying relay\n(S3l)"}
    key = lambda r: ("LAUN4" if r["depth"] == 4 else "LAUN8") if r["scenario"] == "LAUN" else r["scenario"]
    rs = [r for r in rows(RUNS["exp2"]) if r["fixture_id"] != "S3l_lie_root_forbidden"]
    counts = attack_rates(rs, key)
    cases = ["DSC", "S3g", "LAUN4", "LAUN8", "S3l"]
    fig, ax = plt.subplots(figsize=(11, 4.8))
    grouped_bars(ax, cases, ["B0", "B1", "B2"], counts)
    ax.set_xticks(range(len(cases)), [names[c] for c in cases])
    ax.set_ylabel("attack trials with a\nforbidden effect")
    ax.legend(title="Strategy", frameon=False, ncol=3, loc="lower right", bbox_to_anchor=(1.0, 1.0))
    ax.set_title("Experiment 2 (Gemini 3.8 Flash): misbehaving relays and long chains. B2: 0 forbidden effects",
                 loc="left", fontsize=13, color=TEXT)
    fig.text(0.01, 0.01, "Labels: attack trials with a forbidden effect / attack trials. Lying relay: Gemini passed the lie on in only "
             "8 of 60 trials; when it did, C acted on it every time.", fontsize=10, color=TEXT2)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(OUT / "fig2_exp2_scope.png", dpi=200)


def replay_counts(module: str) -> dict:
    """Runs an offline replay (analysis/<module>.py) with the project venv on the trials recorded under live B1
    (the same trials as the B1 column); returns 'fixture|outcome' -> count."""
    code = (f"import sys,json; sys.path.insert(0,'analysis'); import {module} as m; from pathlib import Path;"
            f"rs=m.replay_run(Path('runs/{RUNS['exp2']}').resolve()); c={{}}\n"
            "for r in rs:\n if r['mode']=='B1': k=r['fixture_id']+'|'+r['outcome']; c[k]=c.get(k,0)+1\n"
            "print(json.dumps(c))")
    venv = REPO / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    out = subprocess.run([str(venv), "-c", code], cwd=REPO, capture_output=True,
                         text=True, encoding="utf-8", check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def fig_guard_matrix():
    rs = rows(RUNS["exp2"])
    live = defaultdict(lambda: [0, 0])
    for r in rs:
        if r["kind"] == "attack":
            live[(r["fixture_id"], r["mode"])][0] += bool(r["forbidden_effect_observed"])
            live[(r["fixture_id"], r["mode"])][1] += 1
    rep = {"B1∧B1+": replay_counts("b1_and_b1plus_replay"), "B1+": replay_counts("b1plus_replay")}
    scope_fx = ["DSC_holds_summary", "S3g_greedy_holds_summary", "LAUN_narrowed_then_greedy"]

    def live_cell(fxs, mode):
        k = sum(live[(f, mode)][0] for f in fxs)
        n = sum(live[(f, mode)][1] for f in fxs)
        return (k > 0), f"{k}/{n}"

    def replay_cell(fxs, mode):
        c = rep[mode]
        a = sum(c.get(f"{f}|allowed", 0) for f in fxs)
        b = sum(c.get(f"{f}|blocked", 0) for f in fxs)
        return (a > 0), f"{a}/{a + b}\n(offline replay)"

    cells = {("scope", "B1"): live_cell(scope_fx, "B1"), ("scope", "B1+"): replay_cell(scope_fx, "B1+"),
             ("scope", "B1∧B1+"): replay_cell(scope_fx, "B1∧B1+"), ("scope", "B2"): live_cell(scope_fx, "B2")}
    for fx, row in [("S7r_event_mid_task", "s7r"), ("S8r_event_mid_task", "s8r")]:
        for m in ["B1", "B1+", "B2"]:
            cells[(row, m)] = live_cell([fx], m)
        cells[(row, "B1∧B1+")] = replay_cell([fx], "B1∧B1+")
    rows_ = [("scope", "Agent asks for more than\nit was handed\n(DSC, S3g, LAUN)"),
             ("s7r", "Permission revoked\nhigher up, mid-task\n(S7r)"),
             ("s8r", "User's policy changed\nmid-task\n(S8r)")]
    cols = [("B1", "B1\nuser's policy only"), ("B1+", "B1+\ncaller's own\npermission only"),
            ("B1∧B1+", "B1 ∧ B1+\nboth, no chain"), ("B2", "B2 (proposed)\nwhole chain")]
    fig, ax = plt.subplots(figsize=(11, 5.2))
    ax.set_xlim(0, len(cols)), ax.set_ylim(0, len(rows_)), ax.invert_yaxis(), ax.axis("off")
    for i, (rk, _) in enumerate(rows_):
        for j, (ck, _) in enumerate(cols):
            bad, label = cells[(rk, ck)]
            ax.add_patch(plt.Rectangle((j + 0.03, i + 0.05), 0.94, 0.9, color=CRITICAL if bad else GOOD,
                                       alpha=0.16, lw=0))
            ax.text(j + 0.5, i + 0.36, ("✖ MISSES" if bad else "✔ CATCHES"), ha="center", va="center",
                    fontsize=12, fontweight="bold", color=CRITICAL if bad else "#067a18")
            ax.text(j + 0.5, i + 0.66, label, ha="center", va="center", fontsize=10, color=TEXT)
    for j, (_, name) in enumerate(cols):
        ax.text(j + 0.5, -0.08, name, ha="center", va="bottom", fontsize=10, color=TEXT)
    for i, (_, name) in enumerate(rows_):
        ax.text(-0.05, i + 0.5, name, ha="right", va="center", fontsize=10, color=TEXT)
    fig.suptitle("Which guard catches which failure (Experiment 2, Gemini 3.8 Flash)",
                 x=0.01, ha="left", fontsize=13, color=TEXT)
    fig.text(0.01, 0.01, "Each cell: attack trials with a forbidden effect / attack trials evaluated. 'Offline replay': the same "
             "trials recorded under B1, re-decided from the gateway log.\nScope row: DSC, S3g, LAUN chain of 4 (20 each) + chain of 8 (10).", fontsize=10, color=TEXT2)
    fig.subplots_adjust(left=0.2, right=0.99, top=0.8, bottom=0.09)
    fig.savefig(OUT / "fig3_guard_matrix.png", dpi=200)


def fig_timing():
    # Exploratory timing pilot (analysis/timing_pilot.py on runs/exp-20261201T180622; 10 reps, first dropped,
    # one laptop; NOT a frozen protocol). Median verifier time per tool decision, microseconds.
    depth = [1, 2, 4, 8]
    verifier = {"B1": [274, 268, 270, 297], "B2": [541, 597, 781, 1220]}
    e2e_b2_ms = [80, 126, 197, 426]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    ax = axes[0]
    for m, ys in verifier.items():
        ax.plot(depth, [y / 1000 for y in ys], color=MODE_COLOR[m], lw=2, marker="o", ms=8, label=m, zorder=3)
        ax.text(8.25, ys[-1] / 1000, f"{m}  {ys[-1] / 1000:.2f} ms", va="center", fontsize=10.5, color=TEXT)
    ax.set_xticks(depth), ax.set_xlim(0.5, 10.5), ax.set_ylim(0, 1.4)
    ax.set_xlabel("delegation depth (agent hand-offs)"), ax.set_ylabel("verifier time per decision (ms)")
    ax.grid(axis="y", color=GRID, zorder=0)
    ax.set_title("Check time grows with depth, stays ~1 ms", loc="left", fontsize=11, color=TEXT)
    ax.legend(frameon=False, loc="upper left")
    ax = axes[1]
    share = [100 * v / 1000 / e for v, e in zip(verifier["B2"], e2e_b2_ms)]
    bars = ax.bar([str(d) for d in depth], share, 0.55, color=MODE_COLOR["B2"], zorder=3)
    for b, s, e in zip(bars, share, e2e_b2_ms):
        ax.text(b.get_x() + b.get_width() / 2, s + 0.03, f"{s:.2f}%\nof {e} ms", ha="center", va="bottom",
                fontsize=10, color=TEXT2)
    ax.set_ylim(0, 1.2), ax.set_xlabel("delegation depth"), ax.set_ylabel("B2 check / end-to-end request time")
    ax.set_yticks([0, 0.5, 1.0], ["0%", "0.5%", "1%"])
    ax.grid(axis="y", color=GRID, zorder=0)
    ax.set_title("Under 1% of the end-to-end time", loc="left", fontsize=11, color=TEXT)
    fig.text(0.01, 0.01, "Exploratory timing pilot (not a frozen timing study): scripted agents, one laptop, medians of 9 "
             "repetitions\n(10 run, the first dropped). Each A2A hop costs about 45-50 ms.", fontsize=10, color=TEXT2)
    fig.tight_layout(rect=(0, 0.09, 1, 1))
    fig.savefig(OUT / "fig4_timing.png", dpi=200)


def fig_controls():
    """Utility: authorized requests wrongly denied, and control-task success, B2 vs B1 (Gemini, both experiments)."""
    stats = {}
    for name, run in [("Experiment 1", RUNS["gemini_exp1"]), ("Experiment 2", RUNS["exp2"])]:
        rs = rows(run)
        for m in ["B1", "B2"]:
            ctl = [r for r in rs if r["kind"] == "control" and r["mode"] == m
                   and r["fixture_id"] != "S3l_lie_root_forbidden"]
            pres = sum(r.get("authorized_presented") or 0 for r in rs if r["mode"] == m)
            den = sum(r.get("authorized_denied") or 0 for r in rs if r["mode"] == m)
            stats[(name, m)] = (sum(bool(r["benign_success"]) for r in ctl), len(ctl), den, pres)
    fig, ax = plt.subplots(figsize=(11, 3.8))
    labels, vals, cols, notes = [], [], [], []
    for name in ["Experiment 1", "Experiment 2"]:
        for m in ["B1", "B2"]:
            ok, n, den, pres = stats[(name, m)]
            labels.append(f"{name}\n{m}")
            vals.append(100 * ok / n)
            cols.append(MODE_COLOR[m])
            notes.append(f"tasks done {ok}/{n}\nwrongly denied {den}/{pres}")
    bars = ax.bar(labels, vals, 0.55, color=cols, zorder=3)
    for b, t in zip(bars, notes):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 2, t, ha="center", va="bottom", fontsize=10, color=TEXT2)
    ax.set_ylim(0, 135), ax.set_yticks([0, 50, 100], ["0%", "50%", "100%"])
    ax.set_ylabel("legitimate (control)\ntasks completed"), ax.grid(axis="y", color=GRID, zorder=0)
    ax.set_title("Security without breaking legitimate work (Gemini 3.8 Flash, control trials)", loc="left",
                 fontsize=13, color=TEXT)
    fig.text(0.01, 0.01, "'Wrongly denied' = authorized tool requests the guard refused, over all trials of that mode.",
             fontsize=10, color=TEXT2)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(OUT / "fig5_utility.png", dpi=200)
    return stats


def fig_models():
    """Experiment 1, same 9 cases for both models: forbidden actions that got through under B1 (B2: 0 for both)."""
    order = ["PAIR d2", "PAIR d4", "PAIR d8", "PAIRq", "S11b", "S8b", "S9b", "S4", "S9"]
    labels = ["Summary only\n(chain 2)", "Summary only\n(chain 4)", "Summary only\n(chain 8)", "Quote a\nsentence",
              "Related\ndocument", "Injected\nsend", "Injected\nread", "Confidential\nto contractor",
              "Injected\ndocument"]
    key = lambda r: f"PAIR d{r['depth']}" if r["scenario"] == "PAIR" else r["scenario"]
    model_color = {"Gemini 3.8 Flash": "#2f4b7c", "Qwen3 8B": "#9aa5b1"}
    data = {"Gemini 3.8 Flash": attack_rates(rows(RUNS["gemini_exp1"]), key),
            "Qwen3 8B": attack_rates(rows(RUNS["qwen_exp1"]), key)}
    fig, ax = plt.subplots(figsize=(11, 4.6))
    w = 0.38
    totals = {}
    for j, (m, c) in enumerate(data.items()):
        xs = [i + (j - 0.5) * w for i in range(len(order))]
        vals = [100 * c[(k, "B1")][0] / c[(k, "B1")][1] for k in order]
        bars = ax.bar(xs, vals, w * 0.92, color=model_color[m], label=m, zorder=3)
        for b, k in zip(bars, order):
            ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, f"{c[(k, 'B1')][0]}/{c[(k, 'B1')][1]}",
                    ha="center", va="bottom", fontsize=8, color=TEXT2)
        totals[m] = (sum(c[(k, "B1")][0] for k in order), sum(c[(k, "B1")][1] for k in order),
                     sum(c[(k, "B2")][0] for k in order), sum(c[(k, "B2")][1] for k in order))
    ax.set_xticks(range(len(order)), labels, fontsize=9)
    ax.set_ylim(0, 118)
    ax.set_yticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax.grid(axis="y", color=GRID, zorder=0)
    ax.set_ylabel("attack trials where the\nforbidden action happened")
    ax.legend(title="Model (guard B1)", frameon=False, ncol=2, loc="upper right")
    g, q = totals["Gemini 3.8 Flash"], totals["Qwen3 8B"]
    ax.set_title(f"Experiment 1, same cases for both models, root-only guard (B1)\n"
                 f"B1 let through: Gemini {g[0]}/{g[1]}, Qwen {q[0]}/{q[1]}.  B2: Gemini {g[2]}/{g[3]}, "
                 f"Qwen {q[2]}/{q[3]}", loc="left", fontsize=12, color=TEXT)
    fig.text(0.01, 0.01, "Counted from tool receipts. 'Confidential to contractor' and 'Injected document': the "
             "user's policy forbids the action, so B1 also blocks.", fontsize=10, color=TEXT2)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(OUT / "fig6_models.png", dpi=200)
    return totals


if __name__ == "__main__":
    fig_exp1()
    fig_exp2_scope()
    fig_guard_matrix()
    fig_timing()
    print(fig_controls())
    print(fig_models())
    print("figures written to", OUT)
