"""Monthly cost of reviewing sanctions-screening alerts: manual review vs ClearMatch.

Illustrative model. Change the assumptions below and re-run:  python scripts/cost_chart.py
Writes docs/cost_savings.png.
"""
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# ---------------------------------------------------------------- assumptions
LKR_PER_USD = 300                 # exchange rate used for the $ figures
ANALYST_LKR_PER_HOUR = 1_600      # fully loaded analyst cost (≈ LKR 200k salary + 30% overhead, 160 h/month)
MANUAL_MIN_PER_ALERT = 12         # analyst time to review one name-match alert by hand
HUMAN_SHARE = 2 / 12              # share of alerts ClearMatch still sends to a person (measured: 1 escalate + 1 freeze of 12)
HUMAN_MIN_PER_ALERT = 5           # officer time on those, with evidence already assembled
MODEL_USD_PER_ALERT = (10 * 0.001 + 2 * 0.017) / 12   # measured: Haiku ≈ $0.001, Sonnet ≈ $0.017 per alert
SCENARIO_ALERTS = 10_000          # alerts per month for the headline bars (mid-size bank)
VOLUMES = [2_000, 10_000, 50_000] # small, mid-size, large bank

# ---------------------------------------------------------------- model
manual_per_alert = MANUAL_MIN_PER_ALERT / 60 * ANALYST_LKR_PER_HOUR
cm_human_per_alert = HUMAN_SHARE * HUMAN_MIN_PER_ALERT / 60 * ANALYST_LKR_PER_HOUR
cm_model_per_alert = MODEL_USD_PER_ALERT * LKR_PER_USD
cm_per_alert = cm_human_per_alert + cm_model_per_alert


def manual(n):
    return n * manual_per_alert


def clearmatch(n):
    return n * cm_per_alert


m, c = manual(SCENARIO_ALERTS), clearmatch(SCENARIO_ALERTS)
saving = 1 - c / m
manual_hours = SCENARIO_ALERTS * MANUAL_MIN_PER_ALERT / 60
cm_hours = SCENARIO_ALERTS * HUMAN_SHARE * HUMAN_MIN_PER_ALERT / 60

# ---------------------------------------------------------------- style (reference palette, light surface)
SURFACE, INK, INK2, MUTED, GRID, AXIS = "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7"
MANUAL_C, CM_C = "#eb6834", "#2a78d6"   # validated pair: CVD ΔE 24.7, normal ΔE 33.6
plt.rcParams.update({"font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 11, "text.color": INK,
                     "axes.edgecolor": AXIS, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2})


def lkr(v):
    return f"LKR {v / 1e6:.2f}M" if v >= 1e6 else f"LKR {v / 1e3:,.0f}k"


def usd(v):
    return f"≈ ${v / LKR_PER_USD:,.0f}"


fig = plt.figure(figsize=(13, 7.8), facecolor=SURFACE)
fig.text(0.04, 0.95, f"ClearMatch cuts the monthly cost of reviewing sanctions alerts by about {saving:.0%}",
         fontsize=19, fontweight="bold", color=INK)
fig.text(0.04, 0.905, "Illustrative model for a Sri Lankan licensed bank. People cost money; Claude's tokens barely register.",
         fontsize=12, color=INK2)

# ---- panel A: one bank, one month
ax = fig.add_axes([0.06, 0.24, 0.36, 0.58], facecolor=SURFACE)
bars = ax.bar([0, 1], [m, c], width=0.56, color=[MANUAL_C, CM_C], edgecolor=SURFACE, linewidth=2, zorder=3)
for b in bars:
    b.set_capstyle("round")
ax.set_xticks([0, 1], ["Manual review today", "With ClearMatch"], fontsize=12, color=INK)
ax.set_ylim(0, m * 1.28)
ax.yaxis.set_major_locator(matplotlib.ticker.MultipleLocator(1e6))
ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v / 1e6:.0f}M" if v else "0"))
ax.set_ylabel("LKR per month", color=INK2)
ax.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
for s in ("top", "right", "left"):
    ax.spines[s].set_visible(False)
ax.tick_params(axis="y", length=0)
ax.set_title(f"A mid-size bank, {SCENARIO_ALERTS:,} alerts a month", loc="left", fontsize=13,
             fontweight="bold", color=INK, pad=14)
ax.text(0, m + m * 0.03, f"{lkr(m)}\n{usd(m)} a month", ha="center", va="bottom", fontsize=12, fontweight="bold")
ax.text(1, c + m * 0.03, f"{lkr(c)}\n{usd(c)} a month", ha="center", va="bottom", fontsize=12, fontweight="bold")
ax.text(0, m * 0.5, f"{manual_hours:,.0f} analyst\nhours\n≈ {manual_hours / 160:.1f} people", ha="center",
        va="center", fontsize=11, color="#ffffff", fontweight="bold")
ax.annotate(f"−{saving:.0%}\nsaves {lkr(m - c)}\n({usd(m - c)}) a month", xy=(1, c + m * 0.22), xytext=(0.5, m * 0.62),
            ha="center", va="center", fontsize=12, fontweight="bold", color=INK,
            arrowprops=dict(arrowstyle="-|>", color=INK2, lw=1.4, connectionstyle="arc3,rad=-0.25"))
ax.text(1, -m * 0.13, f"{cm_hours:,.0f} officer hours on escalations\n+ {lkr(SCENARIO_ALERTS * cm_model_per_alert)} "
        f"({usd(SCENARIO_ALERTS * cm_model_per_alert)}) of Claude tokens",
        ha="center", va="top", fontsize=9.5, color=INK2, transform=ax.transData, clip_on=False)

# ---- panel B: scaling with volume
bx = fig.add_axes([0.55, 0.24, 0.4, 0.58], facecolor=SURFACE)
xs = [0] + VOLUMES
bx.plot(xs, [manual(x) for x in xs], color=MANUAL_C, linewidth=2.2, zorder=3, label="Manual review today")
bx.plot(xs, [clearmatch(x) for x in xs], color=CM_C, linewidth=2.2, zorder=3, label="With ClearMatch")
for x in VOLUMES:
    bx.scatter([x, x], [manual(x), clearmatch(x)], s=46, color=[MANUAL_C, CM_C], edgecolor=SURFACE,
               linewidth=2, zorder=4)
bx.set_xlim(0, VOLUMES[-1] * 1.32)
bx.set_ylim(0, manual(VOLUMES[-1]) * 1.12)
bx.set_xticks(VOLUMES, [f"{v // 1000}k\n{name}" for v, name in zip(VOLUMES, ["small", "mid-size", "large"])])
bx.set_xlabel("Name-match alerts per month", color=INK2)
bx.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v / 1e6:.0f}M" if v else "0"))
bx.set_ylabel("LKR per month", color=INK2)
bx.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
for s in ("top", "right", "left"):
    bx.spines[s].set_visible(False)
bx.tick_params(axis="y", length=0)
bx.set_title("The gap grows with volume", loc="left", fontsize=13, fontweight="bold", color=INK, pad=14)
end = VOLUMES[-1]
bx.text(end * 1.03, manual(end), f"{lkr(manual(end))}\n{usd(manual(end))}", va="center", fontsize=10.5,
        fontweight="bold", color=INK)
bx.text(end * 1.03, clearmatch(end), f"{lkr(clearmatch(end))}\n{usd(clearmatch(end))}", va="center",
        fontsize=10.5, fontweight="bold", color=INK)
leg = bx.legend(loc="upper left", frameon=False, fontsize=11)
for t in leg.get_texts():
    t.set_color(INK)

# ---- assumptions
fig.text(0.04, 0.035,
         f"Assumptions: manual review {MANUAL_MIN_PER_ALERT} min per alert at LKR {ANALYST_LKR_PER_HOUR:,} per analyst hour "
         f"(LKR {manual_per_alert:,.0f} per alert).\nClearMatch: Claude tokens ≈ ${MODEL_USD_PER_ALERT:.4f} per alert "
         f"(measured in live runs), plus {HUMAN_SHARE:.0%} of alerts still reviewed by an officer for {HUMAN_MIN_PER_ALERT} min "
         f"(LKR {cm_per_alert:,.0f} per alert in total).\nName matching itself is code and costs nothing. "
         f"LKR {LKR_PER_USD} = $1. Change these in scripts/cost_chart.py.",
         fontsize=9, color=MUTED, va="bottom", linespacing=1.5)

out = Path(__file__).resolve().parent.parent / "docs" / "cost_savings.png"
out.parent.mkdir(exist_ok=True)
fig.savefig(out, dpi=160, facecolor=SURFACE)
print(f"saved {out}")
print(f"per alert: manual LKR {manual_per_alert:,.0f}, ClearMatch LKR {cm_per_alert:,.1f} "
      f"(model LKR {cm_model_per_alert:.2f}); saving {saving:.1%}")
