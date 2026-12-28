# Homebook

A voice account book for people who run a business from home, starting with home cooks.
She taps one button, says an order in her own language, checks it, and it is saved.
Built for the Sarvam Year-End Hackathon. Everything must be finished by 9 PM IST on 29 Dec 2026.

Read before coding:
- `docs/SPEC.md`: what to build, data tables, API, rules
- `docs/PLAN.md`: what to build on which day, and what to cut
- `docs/SARVAM.md`: Sarvam models and calls
- `docs/design/`: pictures of all 8 screens, plus their HTML for exact sizes and colours

## The user
The first user is a home cook who is not confident with tech. She speaks Malayalam mixed with English.
The app must work for other Indian languages too, so never hard-code Malayalam.

## Stack
- `api/`: Python, FastAPI. One app, serving both the JSON API and the pages.
  Pages are plain server-rendered HTML with small inline scripts -- no React, no build step.
- `api/migrations/`: SQL files, run in order. psycopg with plain SQL. No ORM.
- Postgres (hosted).
- Sarvam for speech to text, understanding, and speech.

## Rules that must never be broken
1. **Nothing is saved until she taps "Correct".** Voice only ever creates a draft.
2. **The AI never does maths and never writes SQL.** It only fills in fixed fields. Our code runs the queries and adds up the numbers.
3. **Every answer returns the IDs of the orders it used.** The screen highlights exactly those orders and no others.
4. **Save the price on each order item.** Changing a product's price must not change old orders.
5. **If unsure, ask.** If a customer or product does not clearly match, or a detail is missing, ask one short question. Never guess.
6. **Dates use Asia/Kolkata.** Always read the full date back, such as "Thursday, 7 January".
7. **The repo is public.** No API keys, no real customer names, no phone numbers, no real voice notes. Use the made-up names in `docs/test-phrases.md`.

## How to work with me
- Build in small steps that each run. Say what you will do first, in a few lines.
- Ask me when a decision changes the product. For small things, pick the simple option and tell me.
- Write tests for: date handling, order totals, matching names, and the three question types. Skip tests for looks.
- Check Sarvam's docs before writing a Sarvam call. Do not rely on memory; the models changed recently.
- Do not add features that are not in `docs/SPEC.md`.
- Commit after each working step with a short, clear message. Never commit `.env`.
- Use simple, plain words when you explain things.
