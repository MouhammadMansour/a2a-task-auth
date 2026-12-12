"""Figures for the paper. Everything is drawn with matplotlib (no AI image tool).

- fig_framework.png, fig_testbed.png: diagrams drawn here from boxes and arrows.
- fig_exp1_gemini.png, fig_exp1_qwen.png, fig_exp2_scope.png, fig_guard_matrix.png, fig_timing.png:
  computed from the run files by figures/data_figures.py, drawn without titles because the paper puts that text
  in the captions.

Run from the repo root (matplotlib needed; run data unzipped into runs/; the replay cells use .venv):
  python figures/make_paper_figures.py
Figures are written to figures/out/.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.axes import Axes  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

SRC = Path(__file__).resolve().parent
HERE = SRC / "out"
HERE.mkdir(exist_ok=True)
REPO = SRC.parent
INK, MUTED, ACCENT, TINT = "#1b2328", "#56636a", "#1f5f8b", "#eef4f8"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11})


# ---------------------------------------------------------------- diagrams
def box(ax, x, y, w, h, title, sub="", fill="white", edge=INK, tcolor=INK):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.12", fc=fill, ec=edge, lw=1.6))
    if sub:
        ax.text(x + w / 2, y + h * 0.62, title, ha="center", va="center", fontsize=11.5, fontweight="bold",
                color=tcolor)
        ax.text(x + w / 2, y + h * 0.30, sub, ha="center", va="center", fontsize=9.5, color=MUTED)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center", fontsize=11.5, fontweight="bold",
                color=tcolor)


def arrow(ax, pts, label=None, lpos=None, dashed=False, color=INK):
    xs, ys = zip(*pts)
    ax.plot(xs[:-1] + (xs[-1],), ys[:-1] + (ys[-1],), color=color, lw=1.5, ls=(0, (5, 4)) if dashed else "-",
            solid_capstyle="butt")
    ax.annotate("", xy=pts[-1], xytext=pts[-2], arrowprops=dict(arrowstyle="-|>", color=color, lw=1.5,
                                                                 shrinkA=0, shrinkB=0, mutation_scale=14))
    if label:
        ax.text(*lpos, label, fontsize=10, fontweight="bold", color=color, ha="center", va="center")


def fig_framework():
    """Conceptual framework: strategy -> invalid grants refused -> forbidden actions; H1-H6 (as in Fig. 1)."""
    fig, ax = plt.subplots(figsize=(11, 4.6))
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 5)
    ax.axis("off")
    box(ax, 0.1, 1.9, 2.7, 2.0, "Verification strategy", "B0 · B1 · B1+ · B2\n(B1 ∧ B1+ by offline replay)\n(independent variable)", fill=TINT,
        edge=ACCENT)
    box(ax, 3.2, 4.15, 2.9, 0.8, "Delegation depth", "1 to 8 hops (moderator)")
    box(ax, 5.9, 2.85, 2.7, 0.95, "Invalid grants refused", "share of invalid chains stopped")
    box(ax, 9.2, 2.85, 2.7, 0.95, "Forbidden actions", "attack success (UASR)")
    box(ax, 9.2, 1.6, 2.7, 0.95, "Legitimate work", "task success, false refusals")
    box(ax, 9.2, 0.3, 2.7, 0.95, "Verification time", "ms per decision")
    arrow(ax, [(2.8, 3.32), (5.9, 3.32)], "H1 (+)", (3.75, 3.0))
    arrow(ax, [(8.6, 3.32), (9.2, 3.32)], "H2 (−)", (8.9, 4.02))
    arrow(ax, [(2.8, 2.07), (9.2, 2.07)], "H3 (preserve)", (6.0, 2.3))
    arrow(ax, [(1.45, 1.9), (1.45, 0.78), (9.2, 0.78)], "H4 (cost)", (5.5, 1.0))
    arrow(ax, [(6.1, 4.55), (11.98, 4.55), (11.98, 0.62), (11.9, 0.62)], "H6 (+)", (8.9, 4.78))
    arrow(ax, [(4.6, 4.15), (4.6, 3.36)], None, dashed=True)
    ax.text(4.75, 3.75, "H5", fontsize=10, fontweight="bold", color=INK, va="center")
    fig.tight_layout()
    fig.savefig(HERE / "fig_framework.png", dpi=300)
    plt.close(fig)


def fig_testbed():
    """Testbed: three LLM agents over A2A/HTTPS, one trusted Tool Gateway, separate decision and effect stores."""
    fig, ax = plt.subplots(figsize=(11, 3.7))
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 4)
    ax.axis("off")
    box(ax, 0.1, 2.3, 1.5, 1.1, "User", "root policy")
    for i, n in enumerate("ABC"):
        box(ax, 2.1 + i * 1.95, 2.3, 1.6, 1.1, f"Agent {n}", "LLM + A2A server")
    box(ax, 8.0, 2.3, 2.0, 1.1, "Tool Gateway", "live: B0 / B1 / B1+ / B2", fill=TINT, edge=ACCENT, tcolor=ACCENT)
    box(ax, 10.4, 2.3, 1.5, 1.1, "Mock tools", "read · summarize\nsend")
    box(ax, 7.2, 0.3, 1.8, 1.0, "authz.db", "grants, decisions")
    box(ax, 9.3, 0.3, 1.8, 1.0, "effects.db", "tool receipts")
    for x0, x1 in [(1.6, 2.1), (3.7, 4.05), (5.65, 6.0)]:
        arrow(ax, [(x0, 2.85), (x1, 2.85)])
    arrow(ax, [(7.6, 2.85), (8.0, 2.85)])
    arrow(ax, [(10.0, 2.85), (10.4, 2.85)])
    arrow(ax, [(8.6, 2.3), (8.1, 1.3)])
    arrow(ax, [(11.15, 2.3), (10.2, 1.3)])
    ax.text(4.6, 3.75, "delegation over A2A (JSON-RPC over HTTPS); each agent authenticates with its own token",
            ha="center", fontsize=9.5, color=MUTED)
    ax.text(4.6, 1.85, "hand-off requests and tool requests from every agent go to the gateway", ha="center",
            fontsize=9.5, color=MUTED)
    fig.tight_layout()
    fig.savefig(HERE / "fig_testbed.png", dpi=300)
    plt.close(fig)


# ---------------------------------------------------------------- data figures (no slide titles)
def data_figures():
    spec = importlib.util.spec_from_file_location("mf", SRC / "data_figures.py")
    mf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mf)
    mf.OUT = HERE
    Axes.set_title = lambda self, *a, **k: None          # the caption carries the title in the paper
    Figure.suptitle = lambda self, *a, **k: None
    mf.fig_exp1()
    mf.fig_exp2_scope()
    mf.fig_guard_matrix()
    mf.fig_timing()
    names = {"fig1_exp1_gemini.png": "fig_exp1_gemini.png", "fig1b_exp1_qwen.png": "fig_exp1_qwen.png",
             "fig2_exp2_scope.png": "fig_exp2_scope.png", "fig3_guard_matrix.png": "fig_guard_matrix.png",
             "fig4_timing.png": "fig_timing.png"}
    for old, new in names.items():
        (HERE / old).replace(HERE / new)


if __name__ == "__main__":
    fig_framework()
    fig_testbed()
    data_figures()
    print("figures written to", HERE, file=sys.stderr)
