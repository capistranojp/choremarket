# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
- **Clients** book chores and errands (cleaning, repairs, deliveries, custom "Other" jobs). Mostly on a phone browser.
- **Providers** are freelancers who accept bookings or nearby job posts between other work. Mostly on a phone, often mid-range Android.
- **Admins and staff** approve providers (ID check), settle disputes and safety reports, pay out requests and read reports. Desktop.
- **Capstone panel and instructors** evaluate the demo on a laptop. This is the audience that matters most right now.

## Product Purpose
Extra Hand is a chores and errands marketplace for the Philippines. Clients book approved providers or post a job; providers accept, do the work and get paid. Built first as a capstone (PELEC202, manuscript ITCS306, BSIT-3C) and deployed as a demo on Render with Neon Postgres. Success today: a panel can walk the full flow (post, accept, hold, complete, release, review, dispute) without confusion and see that safety and trust were designed in. A real pilot is possible later but not committed.

## Positioning
What a Facebook group, Grab or OnlineJobsPH does not give a small chore job together:
- Money is held in a wallet and released only when the client gives the provider a 6-digit code.
- Providers are ID-checked by an admin before they can take work.
- A client can post any custom job and the first nearby provider accepts it, not only fixed packages.

## Operating Context
- Job flow: request, provider accepts (payment held, client gets a code), work is done, provider types the code, payment is released minus the platform fee. Unfinished jobs block both people after 12 hours.
- Roles: Client, Provider, Admin, plus staff two-factor for admin pages.
- Philippine settings: pesos, Asia/Manila time, `09...` or `+63` phone numbers. English and Filipino (Tagalog) are both offered; Filipino covers the main navigation and key pages only.
- Server-rendered Django 6.1 with Bootstrap 5, HTMX (boosted navigation) and Leaflet. Strict CSP: no inline scripts or handlers.

## Capabilities and Constraints
- SMS and payments are mocked; email goes through Brevo, Gmail API or SMTP, or shows on screen in demo mode.
- Free Render plan: uploads do not persist across redeploys; the service sleeps when idle.
- Legal pages (terms, privacy, cookies) are drafts, not lawyer-reviewed.
- Light and dark themes exist; the choice is stored in the browser.
- Undecided: real payment provider, real SMS provider, real launch city and date.

## Brand Commitments
Name is "Extra Hand". The current look is a blue (#1E40AF) and orange (#EA580C) flat Bootstrap design with Bootstrap Icons. The user asked for icons with labels on buttons rather than text-only buttons; that preference is binding. No other brand assets (logo, voice guide) exist.

## Evidence on Hand
- A working app, 300+ automated tests, axe-clean accessibility checks, the manuscript Google Doc.
- No real customers, testimonials, ratings or case studies. The one seeded review in the demo data is a placeholder and must not be presented as real. Do not invent proof, press or user numbers.

## Product Principles
1. Trust before polish: every money, ID and safety moment is explained in plain words where it happens.
2. Phone first, one hand: the common client and provider tasks work comfortably on a small screen.
3. Say what will happen: buttons and states name their outcome; status chips and empty states never leave people guessing.
4. Honest demo: simulated parts (SMS, payments) are never presented as real.
5. Local by default: pesos, Manila time, Filipino and English.

## Accessibility & Inclusion
WCAG 2.2 AA is the working standard; axe is run in both themes at phone and desktop widths. Icons always carry a text label or accessible name. Honor reduced motion. Keyboard users get a skip link and visible focus.
