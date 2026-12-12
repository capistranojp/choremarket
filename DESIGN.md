---
name: Extra Hand
description: A calm, flat blue marketplace for chores and errands, with one orange action per screen.
colors:
  trust-blue: "#1E40AF"
  trust-blue-pressed: "#1A3799"
  signal-blue: "#3B82F6"
  errand-orange: "#EA580C"
  errand-orange-pressed: "#C2410C"
  morning-sky: "#EFF6FF"
  paper-white: "#FFFFFF"
  pale-rule: "#BFDBFE"
  deep-ink: "#1E3A8A"
  fog: "#E9EEF6"
  slate-note: "#475569"
  field-edge: "#64748B"
  night-canvas: "#0B1220"
  night-surface: "#111A2E"
  night-rule: "#243352"
  night-text: "#E2E8F0"
  night-heading: "#DBEAFE"
  night-link: "#93C5FD"
  night-button: "#2563EB"
  night-orange: "#FB923C"
  alert-red: "#DC2626"
typography:
  headline:
    fontFamily: "Poppins, sans-serif"
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: 1.25
  title:
    fontFamily: "Poppins, sans-serif"
    fontSize: "1.15rem"
    fontWeight: 600
    lineHeight: 1.3
  body:
    fontFamily: "Open Sans, system-ui, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "Poppins, sans-serif"
    fontSize: "0.8rem"
    fontWeight: 600
    lineHeight: 1.2
rounded:
  sm: "8px"
  md: "12px"
  lg: "14px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "16px"
  lg: "24px"
components:
  button-primary:
    backgroundColor: "{colors.trust-blue}"
    textColor: "{colors.paper-white}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    height: "44px"
  button-primary-hover:
    backgroundColor: "{colors.trust-blue-pressed}"
  button-accent:
    backgroundColor: "{colors.errand-orange}"
    textColor: "#000000"
    rounded: "{rounded.sm}"
    height: "44px"
  button-accent-hover:
    backgroundColor: "{colors.errand-orange-pressed}"
  card:
    backgroundColor: "{colors.paper-white}"
    textColor: "{colors.deep-ink}"
    rounded: "{rounded.md}"
    padding: "16px"
  input:
    backgroundColor: "{colors.paper-white}"
    textColor: "{colors.deep-ink}"
    rounded: "{rounded.sm}"
    height: "44px"
---

# Design System: Extra Hand

## Overview

**Creative North Star: "The Trusted Neighbor"**

Extra Hand looks like a dependable person next door, not a gig-economy machine. A soft sky-blue canvas holds white, bordered surfaces; headings are set in a confident rounded sans; the only warm color on a screen is the one orange action that moves the person forward. Money, IDs and safety steps are stated in plain words, because trust is the product.

The system is calm and reassuring, built for one thumb on a phone: 44px minimum targets, generous spacing, short labels, an icon beside every button label. It is flat by design (borders, not shadows), and it ships a full dark theme in the same family (deep navy, the same blue, a lighter orange) rather than an inverted afterthought.

**Key Characteristics:**
- Flat and bordered: depth comes from 1px blue-tinted borders and tonal surfaces, never from card shadows.
- One orange call to action per screen; everything else is blue or neutral.
- Icons always travel with a text label or an accessible name.
- Calm motion: short rises and fades, fully switched off under reduced motion.
- Poppins for headings and buttons, Open Sans for reading.

## Colors

A blue-dominant palette with a single warm accent, tuned so every text pair clears WCAG AA in both themes.

### Primary
- **Trust Blue** (#1E40AF): primary buttons, links, active navigation, selected states, the brand mark. Pressed state Deeper Trust Blue (#1A3799).
- **Signal Blue** (#3B82F6): the 3px focus ring and secondary highlights. Never used for body text on white.

### Secondary
- **Errand Orange** (#EA580C): the one primary call to action per screen (book, accept, post). Text on it is black, not white, for contrast. Pressed #C2410C.

### Neutral
- **Morning Sky** (#EFF6FF): the page background.
- **Paper White** (#FFFFFF): cards, sidebar, bars, pop-ups.
- **Pale Rule** (#BFDBFE): every border and divider.
- **Deep Ink** (#1E3A8A): body text and headings.
- **Fog** (#E9EEF6): search field, circle buttons, hover fills.
- **Slate Note** (#475569): secondary text (muted copy).
- **Field Edge** (#64748B): input borders, which must stay visible against white.

### Status chips (light)
Pending #FEF3C7 on #92400E; confirmed #DBEAFE on #1E40AF; in progress #EDE9FE on #5B21B6; completed #DCFCE7 on #166534; disputed #FFEDD5 on #9A3412; declined, cancelled and expired #FEE2E2 on #991B1B. Alert dots use Alert Red (#DC2626).

### Dark theme
Night Canvas (#0B1220) page, Night Surface (#111A2E) cards and bars, Night Rule (#243352) borders, Night Text (#E2E8F0), Night Heading (#DBEAFE), Night Link (#93C5FD), buttons Night Button (#2563EB) with white text, accent Night Orange (#FB923C). Status chips become dark tints with light text (for example completed #052E16 on #86EFAC).

### Named Rules
**The One Orange Rule.** Orange appears once per screen, on the single action the person is most likely to take next. A second orange element means one of them is wrong.
**The Contrast Floor Rule.** Every text and control pair is checked with axe in both themes; a color that fails is changed, not excused.

## Typography

**Display / Headline Font:** Poppins (500, 600, 700), fallback sans-serif
**Body Font:** Open Sans (400, 600), fallback system-ui, sans-serif

**Character:** Poppins gives headings and buttons a friendly, rounded confidence; Open Sans keeps long reading calm. Both are self-hosted woff2 files (no external font requests).

### Hierarchy
- **Headline** (600, 1.5rem, 1.25): page titles.
- **Title** (600, 1.15rem, 1.3): card and section headings, the brand wordmark.
- **Body** (400, 1rem, 1.5): all reading text; lines stay under about 75ch.
- **Label** (600, 0.8rem, 1.2): chips, tab labels under 0.7rem icons in the phone bar, button text.

### Named Rules
**The Plain Words Rule.** Button and status labels name the outcome ("Release payment", not "Submit"); no jargon, no all-caps shouting.

**One Noun Per Thing.** A person who does chores is a *provider*; what they offer is a *service*; a client's request without a named service is a *job post*. Do not mix "listing" or "service provider" into screens (legal pages excepted).

## Layout

Phone first. On phones: sticky top bar, content (max 1180px wide, 16px gutters), and a fixed bottom bar with up to five tabs; "More" slides the sidebar in over a dimmed backdrop. From 768px up: a persistent left sidebar (icons plus names) beside the top bar and page. Spacing runs on a 4px base (4, 8, 12, 16, 24). The bottom bar and cookie notice reserve safe-area space; content leaves 88px at the bottom on phones.

## Elevation & Depth

Flat by default: cards and bars are white (or Night Surface) with a 1px Pale Rule border and no shadow. The only shadow in the system is on floating layers that cover the page, such as the notification pop-up (0 12px 32px rgba(15,23,42,.18) in light, a heavier black version in dark). Hover feedback on linked cards is a small lift (translateY -3px) and a stronger blue border, not a shadow.

### Named Rules
**The Flat-By-Default Rule.** Surfaces never carry a shadow at rest. If something needs to feel above the page, it must actually float over it.

## Shapes

Rounded but not bubbly: 8px for buttons and inputs, 12px for cards and menus, 14px for pop-ups, 10px for navigation rows, and full pills (999px) for chips, the search field and avatars. Borders are 1px (inputs 1.5px, outline buttons 2px).

## Components

### Buttons
- **Shape:** 8px radius, 44px minimum height, icon plus label.
- **Primary:** Trust Blue fill, white text; hover Deeper Trust Blue and a 1px lift; press scales to 97%.
- **Accent:** Errand Orange fill, black text; reserved for the one main action.
- **Outline:** 2px Trust Blue border and text; fills blue on hover.
- **Focus:** a 3px Signal Blue outline with 2px offset on every focusable element.

### Chips (status)
Pill-shaped, 0.8rem semibold, the tinted pairs listed in Colors; always paired with text, never color alone.

### Cards / Containers
12px radius, white fill, 1px Pale Rule border, no shadow, 16px padding; linked cards lift on hover.

### Inputs / Fields
44px high, 8px radius, 1.5px Field Edge border; the focus ring is the global 3px Signal Blue outline.

### Navigation
Sidebar rows are 48px high with a 1.35rem icon, 10px radius, semibold; the active row is a light-blue fill with Trust Blue text. The phone bottom bar shows an icon over a 0.68rem label, the active tab in Trust Blue, with a red count dot for unread items.

### Charts
Admin charts are server-drawn bars: Trust Blue for counts, Errand Orange for platform fees, labels in Slate Note above and below each bar, with a numbers table behind a "See the numbers" disclosure.

## Do's and Don'ts

### Do:
- **Do** keep one Errand Orange action per screen and make it the next step the person most likely wants.
- **Do** give every icon a visible text label or an accessible name.
- **Do** use borders and tonal fills for structure; use shadows only on floating layers.
- **Do** check new colors with axe in both light and dark themes.
- **Do** keep touch targets at 44px or more.

### Don't:
- **Don't** put shadows on cards or buttons at rest.
- **Don't** use gradients, glass blur or decorative illustrations; the style is flat.
- **Don't** use orange for anything decorative or for more than one control on a screen.
- **Don't** show simulated features (SMS, payments) as real, or invent ratings, reviews or proof.
- **Don't** rely on color alone for status; pair the chip color with its word.
