# Doyensys Brand & Design Guide: Internal Applications

**Version 1.0 · 26 Nov 2026 · Owner: Data and Cloud Services**
Source of truth: the *Infra LOB — Margin & Growth Strategy 2027* page (Nov 2026). Applies to internal dashboards, tools
and web apps built by the team (Streamlit, React, APEX, HTML reports).

> **Contents.** 1 Principles · 2 Logo · 3 Colour · 4 Typography · 5 Layout · 6 Components · 7 Data visualisation ·
> 8 Motion · 9 Accessibility · 10 Voice · 11 Tokens (CSS / Streamlit / Plotly) · 12 Checklist

---

## 1. Design principles

| Principle | In practice |
|---|---|
| **Numbers first** | Lead with the figure that matters, then the explanation. Big numbers, short labels. |
| **Dark frame, light work surface** | Dark gradient hero/top bar for identity; white and soft-grey surfaces for data. |
| **Red is a signal** | Brand red marks identity, the primary action and things that need attention. Never decoration on every element. |
| **Every insight has a "so what"** | A chart or finding is followed by the action it implies. |
| **Calm, enterprise-grade** | Generous white space, thin hairlines, no heavy shadows, no gradients on data surfaces. |

---

## 2. Logo / wordmark

The digital wordmark is typographic (no image file needed):

```
DOYENSYS          ← 22px, weight 800, colour #F4051C, skewX(-8deg) on the box, letters counter-skewed (+8deg)
VALUE INNOVATION  ← 9px, weight 600, letter-spacing .28em, uppercase, white @ 85% opacity (on dark)
```

* Place it top-left on the dark top bar, followed by a 1px divider (`rgba(255,255,255,.2)`) and a **context chip**
  (e.g. `DATA AND CLOUD SERVICES · ACCOUNT INTELLIGENCE`: 11px, 700, uppercase, `.06em`, `#CFD2DA`).
* Minimum clear space = the height of the letter "D" on all sides. Minimum size: 18px wordmark.
* **Don't:** recolour the wordmark (except all-white on red backgrounds), add effects or shadows, set it in another typeface,
  or place it on busy imagery.

---

## 3. Colour

### 3.1 Core brand

| Token | Hex | Use |
|---|---|---|
| `--red` (Brand red) | `#F4051C` | Wordmark, eyebrow labels, accents, chart highlight series, large/bold text only |
| `--red-action` | `#E00419` | **Primary buttons & small red text** (AA: white on it = 5.0:1) |
| `--red-deep` (Magenta) | `#931A80` | Secondary accent, 2nd categorical series |
| `--navy` | `#10056C` | Tertiary accent, 3rd categorical series |
| `--blue` | `#1E6FD9` | Links-in-data, "in progress", 4th series |
| `--teal` | `#2D9A8C` | Positive / improving, trend lines |
| `--teal-deep` | `#00555A` | Positive text on white |
| `--orange` | `#E27A00` | Warning accents (fills only, never text on white) |

### 3.2 Neutrals

| Token | Hex | Use |
|---|---|---|
| `--ink` | `#1B1F27` | Headings, body text |
| `--muted` | `#51565F` | Secondary text, captions (7.4:1) |
| `--faint` | `#8A909C` | Table headers, meta, axis labels: **≥ 12px bold or ≥ 14px only** (3.2:1) |
| `--line` | `#E7E6E6` | Borders, hairlines |
| `--grid` | `#ECEDEF` | Chart gridlines |
| `--paper` | `#FFFFFF` | Main surface |
| `--paper-soft` | `#F6F7F9` | Alternate sections, filter bars, input fills |
| `--chip` | `#F0F1F3` | Neutral chips |
| Dark surface | `#060606` / `#070707` | Top bar, stat strip |

### 3.3 Tints (backgrounds for chips, callouts)

`--tint-red #FDE7E9` · `--tint-teal #E2F3F1` · `--tint-blue #E6EFFC` · `--tint-orange #FBE7CC` · `--tint-magenta #F4E6F1`

### 3.4 Status (semantic) pills

| State | Background | Text | Contrast |
|---|---|---|---|
| Done / Positive | `#D9F0EC` | `#146B5C` | 5.4:1 |
| In progress / Info | `#E6EFFC` | `#1550A3` | 6.7:1 |
| At risk / Negative | `#FDE7E9` | `#B0021A` | 6.2:1 |
| Waiting / Neutral | `#F0F1F3` | `#51565F` | 6.5:1 |
| Warning | `#FBE7CC` | `#8C4B00` | 5.6:1 |

### 3.5 Account-intelligence status scale (this app)

Ordered strongest → weakest. Red is **not** used for statuses: here a status means "evidence found", not "bad".

| Status | Fill | Text | Meaning |
|---|---|---|---|
| Confirmed | `#146B5C` | `#FFFFFF` | Strong, specific evidence |
| Likely | `#D9F0EC` | `#146B5C` | Good evidence |
| In transition | `#FBE7CC` | `#8C4B00` | Migrating off / replacing |
| Possible | `#E6EFFC` | `#1550A3` | Weak or single source |
| Inferred | `#F4E6F1` | `#931A80` | Derived (licence metrics), not observed |
| No evidence | none | `#C3C7CF` "–" | Nothing found ≠ not used |

### 3.6 Signature gradients (dark identity surfaces only)

```css
/* Hero / top bar */
background: radial-gradient(1100px 650px at 84% 8%, rgba(244,5,28,.33), transparent 60%),
            linear-gradient(150deg, #020202 0%, #050505 55%, #350209 100%);
/* Section header band */
background: linear-gradient(115deg, #000 0%, #0C0000 45%, #4A0407 78%, #7A0710 100%);
```

Text on dark: headings `#FFFFFF`, lead `#C9CCD4`, labels `#A9ADB6`, eyebrow `#FFB4BD`.

### 3.7 Dark mode

Supported via tokens: `--ink #ECEEF2`, `--muted #B3B8C2`, `--paper #12151B`, `--paper-soft #181C23`, `--card #1A1E26`,
`--line #2A2F38`, `--chart-b #FF3347`, `--chart-line #4CC3B2`. Never hard-code colours in components; always use tokens.

---

## 4. Typography

**Family:** `"Segoe UI", "Segoe UI Variable", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif`
(system font: no web-font download, renders natively on corporate Windows laptops).

| Role | Size | Weight | Tracking | Notes |
|---|---|---|---|---|
| Display (hero H1) | clamp(1.9rem, 4vw, 3.15rem) | 800 | −.015em | Max ~15 characters per line; one idea |
| Section title (H2) | clamp(1.55rem, 3.1vw, 2.25rem) | 800 | −.01em | Max ~32ch |
| Card title (H4) | 0.98–1rem | 800 | | |
| Body | 14px / line-height 1.6 | 400 | | `--ink` |
| Secondary | 12.5–13.5px | 400 | | `--muted` |
| **Eyebrow** | 12px | 700 | .16em, UPPERCASE | `--red` + 16×2px bar before it |
| Table header | 10.5px | 700 | .07em, UPPERCASE | `--faint` |
| Stat number | clamp(1.45rem, 2.5vw, 2rem) | 800 | | Tabular numerals |
| Kicker (sub-section) | 11px | 800 | .14em, UPPERCASE | `--red`, followed by hairline |

Use `font-variant-numeric: tabular-nums` for every column of numbers.

---

## 5. Layout & spacing

* **Max content width:** 1160px (wide data apps may go full-width with 32px side padding).
* **Spacing scale (px):** 4 · 8 · 12 · 14 · 16 · 20 · 24 · 32 · 42 · 64 · 84. Sections: 84px vertical (64px on dense apps).
* **Radius:** cards 14px · small cards 12–13px · inputs/buttons 8px · pills & primary buttons 999px.
* **Borders over shadows:** 1px `--line`. Shadow only on hover/raised: `0 14px 32px rgba(15,20,30,.09)`.
* **Grid:** 12-column; common splits 1.35fr/.65fr (chart + facts) and 4-up cards; collapse to 1 column < 900px.

---

## 6. Components

| Component | Spec |
|---|---|
| **Top bar** | Dark gradient (3.6), wordmark + context chip left; global actions right (⚙ Settings as a ghost pill). Sticky. |
| **Hero** | Eyebrow → H1 (one-line promise) → lead (≤ 56ch) → **stat strip**: dark tiles `#070707`, 1px dividers `rgba(255,255,255,.12)`, number + 12.5px label. |
| **Primary button** | Pill, `--red-action` bg, white 700 14px, hover lift 2px + `0 14px 30px rgba(244,5,28,.4)`. One per view. |
| **Secondary / ghost** | Pill, transparent, 1px border (`--line` on light, `rgba(255,255,255,.35)` on dark). |
| **Card** | White, 1px `--line`, 14px radius, 24–28px padding, H4 title + optional caption (italic, `--faint`, 0.8rem). |
| **Pillar card** | Card with 4px top border in the pillar colour and a tinted tag pill. |
| **KPI tile** | Label (12px muted) over value (800, 1.5–2rem); optional delta in teal (up) / `#B0021A` (down). |
| **Status pill** | 999px, 4px 11px padding, 0.73rem 700; colours from 3.4 / 3.5. |
| **Table** | Header uppercase 10.5px faint; rows 0.85rem with 1px hairlines; no zebra; numbers right-aligned tabular. |
| **Tabs** | Text tabs, 700, active = ink text + 3px `--red` underline. |
| **Filter bar** | `--paper-soft` panel, 12px radius; label 11px uppercase faint; active filter count shown. |
| **Dialog (Settings)** | Large modal, grouped sections with kickers, Save (primary) + Cancel (ghost). Changes apply only on Save. |
| **Empty state** | Centered icon + one-line title + one-line hint + the action that fills it. Never an empty chart. |
| **"So what" note** | Left 3px red border, white card, bold title + muted body. |

---

## 7. Data visualisation

* **Categorical order:** `#F4051C` red · `#10056C` navy · `#2D9A8C` teal · `#931A80` magenta · `#1E6FD9` blue · `#E27A00` orange · `#8A909C` grey.
* **Comparison pairs:** baseline/previous = `#C9CDD5` grey; current/focus = `#F4051C` red; trend line = `#2D9A8C` teal.
* Gridlines `#ECEDEF`, no chart borders, axis text 11px `--muted`, no 3-D, no pie charts with more than 4 slices (prefer bars).
* Title states the insight ("Most accounts still run on-prem ERP"), caption states source and date.
* Direct-label values where possible; legends above the plot, left-aligned.
* Interactive charts: hover tooltips with full labels; click a bar to filter the page, and show the active selection as a chip with a clear (✕) action.

---

## 8. Motion

Easing `cubic-bezier(.16,.84,.44,1)`; 200–350ms for hover/drawer. Respect `prefers-reduced-motion` (disable transitions).
No auto-playing animation on data.

---

## 9. Accessibility (WCAG 2.2 AA)

| Pair | Ratio | Rule |
|---|---|---|
| Brand red `#F4051C` on white | 4.30 | **Large/bold text & accents only** |
| White on `#F4051C` | 4.30 | Avoid for 14px button text → use `#E00419` (5.0) |
| `#B0021A` on white | 7.32 | Small red text, negative deltas |
| Teal `#2D9A8C` on white | 3.44 | Graphics/large only; text uses `#146B5C` (6.4) or `#00555A` (8.6) |
| Orange `#E27A00` on white | 2.99 | **Never text**; use `#8C4B00` (6.7) |
| Faint `#8A909C` on white | 3.21 | Meta text ≥ 12px bold only |

Also: visible focus ring `2px solid --red, offset 3px`; never rely on colour alone (status = colour **and** label);
keyboard-reachable dialogs; charts have text alternatives (titles/aria-labels, data table export).

---

## 10. Voice & tone

* **Plain and direct.** "A smaller book that earns more." Not "Leveraging synergies to optimise outcomes."
* **Numbers with context.** "$70K booked but not invoiced (no better than August)."
* **Honest about uncertainty.** Label estimates, inferred values and "not verified".
* **Action-oriented.** Every finding ends with *So what*.
* **Audience-aware.** Leadership view may show client financials; team view hides them. Never put client-confidential
  data in shared screenshots or this guide.

---

## 11. Tokens

### 11.1 CSS

```css
:root{
  --red:#F4051C; --red-action:#E00419; --red-deep:#931A80; --navy:#10056C; --blue:#1E6FD9;
  --teal:#2D9A8C; --teal-deep:#00555A; --orange:#E27A00;
  --ink:#1B1F27; --muted:#51565F; --faint:#8A909C; --line:#E7E6E6; --grid:#ECEDEF;
  --paper:#FFFFFF; --paper-soft:#F6F7F9; --card:#FFFFFF; --chip:#F0F1F3;
  --tint-red:#FDE7E9; --tint-teal:#E2F3F1; --tint-blue:#E6EFFC; --tint-orange:#FBE7CC; --tint-magenta:#F4E6F1;
  --font:"Segoe UI","Segoe UI Variable",-apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;
  --radius:14px; --ease:cubic-bezier(.16,.84,.44,1); --maxw:1160px;
}
```

### 11.2 Streamlit (`.streamlit/config.toml`)

```toml
[theme]
base = "light"
primaryColor = "#E00419"
backgroundColor = "#FFFFFF"
secondaryBackgroundColor = "#F6F7F9"
textColor = "#1B1F27"
font = "sans serif"
```

### 11.3 Plotly template (Python)

```python
BRAND_COLORWAY = ["#F4051C", "#10056C", "#2D9A8C", "#931A80", "#1E6FD9", "#E27A00", "#8A909C"]
layout = dict(font=dict(family='"Segoe UI", Arial, sans-serif', size=12, color="#1B1F27"),
              colorway=BRAND_COLORWAY, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
              xaxis=dict(gridcolor="#ECEDEF", zeroline=False), yaxis=dict(gridcolor="#ECEDEF", zeroline=False),
              hoverlabel=dict(bgcolor="#1B1F27", font_color="#FFFFFF"), margin=dict(l=8, r=8, t=36, b=8))
```

---

## 12. Release checklist

- [ ] Top bar with wordmark + context chip; one primary action per view
- [ ] Only tokens used (no hard-coded hex in components)
- [ ] Red used for identity, primary action and attention, not for status "found"
- [ ] All text pairs pass AA (section 9); focus ring visible
- [ ] Every chart has an insight title, source/date caption and an export path
- [ ] Empty, loading and error states designed
- [ ] Estimates / inferred values labelled; client-confidential data gated
