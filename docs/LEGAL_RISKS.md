# Legal and risk checklist for Extra Hand (Philippines)

This is a working list of things to check before real people use the site. It is **not legal advice**. Ask a lawyer, the National Privacy Commission (NPC), DTI or the BSP where marked.

## What is already in the app
- Terms of use, Privacy policy, Refund policy, Cookie policy, About / credits pages, linked from every page footer.
- Cookie notice. Only the session and CSRF cookies are used. No analytics, no ads. Fonts, icons, scripts are self-hosted.
- Consent: a required tick box at sign-up (the time is stored on the account), and a second tick before a provider uploads an ID photo.
- Age rules: clients 13+, providers 18+ (date of birth checked at sign-up; providers created before this rule have no date of birth).
- Reviews only from the two people on a completed job, one each. No fake reviews are seeded (the demo seed command no longer creates one).
- Download-my-data and delete-my-account page. ID photos are private and deleted after review.
- Accessibility: labelled form fields and buttons, alt text on images, skip link, visible focus ring, keyboard-friendly forms.

## Risks that need a human decision
| Risk | Why it matters | What to do |
|---|---|---|
| **Holding customer money (the wallet)** | Keeping users' money in a balance can count as e-money / payment services under BSP rules. | Use a licensed gateway with escrow (PayMongo, Xendit, Maya, GCash). Do not hold funds yourself in production. |
| **Data Privacy Act (RA 10173)** | You process IDs, phone numbers, addresses, locations, and data of minors (13 to 17). | Name a Data Protection Officer, register with the NPC if it applies to you, keep a breach plan (report within 72 hours), consider parent/guardian consent for 13 to 17 year olds. |
| **ID photos** | Sensitive personal information. | Keep storage private (done), restrict who can open them (staff with 2FA, done), delete after review (done). On Render the disk is temporary, so move uploads to private object storage. |
| **Business registration and tax** | An online marketplace charging a fee needs a registered business, BIR registration, receipts, and may owe VAT / percentage tax. | Register with DTI or SEC and BIR. Put the numbers in the BUSINESS_* settings so the About page shows them. |
| **Providers are independent contractors** | If you control hours, pay and methods too much they may count as employees. | Keep them free to set prices and schedules (the app does). Have a lawyer check the terms. |
| **Consumer protection (RA 7394) and the Internet Transactions Act (RA 11967)** | Refunds, clear prices, a way to complain, and seller details must be shown. | Refund policy and About page exist. Add a real support email (SUPPORT_EMAIL) and respond to complaints. |
| **Safety** | Home visits carry real risk. | Safety report button, emergency contact, 911 call button and admin follow-up exist. Think about ID checks beyond a photo and background checks for sensitive categories. |
| **Online harassment (Safe Spaces Act, RA 11313)** | Chat and profile posts can be abused. | Report buttons on profile posts and chat, admin removal, suspension. Keep audit logs (done). |
| **Copyright** | Users upload images. | Terms say you must own what you upload, takedown by email. Do not copy images from the internet into the site. All bundled libraries and fonts have licence files in `static/vendor` and `static/fonts`. |
| **Unsupported claims** | "Verified", "safe", "best" without proof can be misleading. | The verified tick means exactly: provider ID checked by staff, client phone confirmed. Do not add words like "guaranteed" or "insured" unless true. |
| **Demo data on the live demo** | The first demo database may still contain a seeded review ("Neat and on time.") and sample providers. | Delete them in the admin (Bookings > Reviews) before showing the site as real. |

## Security notes (what was checked)
Passwords hashed (PBKDF2). Django ORM only (no raw SQL). Auto-escaped templates plus a strict Content-Security-Policy. CSRF on all forms. Secure, HTTP-only cookies and HSTS in production. Rate limits on login, signup, chat, safety reports and job codes. Photo uploads re-encoded with Pillow and capped at 5 MB. Admin routes need staff login and 2FA. Secrets only in environment variables, `.env` ignored by Git. `pip-audit` runs in CI. Errors can be emailed to `DJANGO_ADMIN_EMAIL`. `/healthz` answers 200 when the database is up.
