# What to build

## The demo that must work
1. She taps the mic and says: "3 lime pickle for Nair aunty, she'll pick up on the 7th."
2. The app shows and reads back the order: items, full date, total. She taps "Correct".
3. The order shows in "Coming up", and she gets a reminder on her phone.
4. She taps "Ask or tell me" and says: "Who still has to pay me?"
5. She sees the total, the sum behind it, and the matching orders lit up.

## Screens (see `docs/design/`)
Built as plain pages served by the FastAPI app, not a separate React app. Same colours, type
and rules below; the Home page holds the Listening and Check-the-order states inline, since
voice is one continuous back-and-forth.

| # | Screen | Notes |
|---|---|---|
| 1 | Home | Big mic. Today's deliveries and pickups on top |
| 2 | Check the order | "Correct" saves. "Change it by speaking" starts again with the draft kept |
| 3 | Coming up | Orders and reminders together, grouped by day. "Done" can be undone |
| 4 | Reminder | Phone notification with "Done" and "Later" |
| 5 | All orders | Filters: All, Not paid, Paid. Tap an order to mark it paid |
| 6 | Monthly report | Only if there is time |
| 7 | Listening | Slides over the current page. Red only while the mic is on |
| 8 | Answer | Total, the sum, matching orders yellow, the rest grey |

Every main page except Home has the "Ask or tell me" bar in the same place. Home has the big mic.

### Look
- Font: Baloo Chettan 2 (Google Fonts). Check that it covers any new script you add.
- Page `#EEF5EC`, text `#12352B`, cards white, headers `#0E4B3B`
- Green `#14784A`: mic, Correct, Done
- Yellow `#F5C04A`: look here (not paid, due today, matches her question)
- Red `#B9281A`: the mic is on, or be careful
- Grey `#E1E7E3`: finished or not relevant
- Never use colour alone. Always add a word or icon.
- Text at least 16px. Buttons at least 48px tall.

## Data
Money is in whole rupees. Times are stored with a time zone.

- **customers**: id, name, aliases (text list), phone (optional), area (optional)
- **products**: id, name, aliases (text list), unit ("jar", "pack"), size, price, active
- **orders**: id, customer_id, ordered_at, due_date, due_time (optional), method ("pickup" or "delivery"), status ("open", "done", "cancelled"), paid_at (empty means not paid), said_text
- **order_items**: id, order_id, product_id, quantity, unit_price
- **reminders**: id, text, remind_at, order_id (optional), done_at, sent_at
- **price_changes**: id, product_id, old_price, new_price, changed_at
- **push_subscriptions**: id, details, created_at
- **drafts**: id, kind, fields (JSON), said_text, created_at, confirmed_at

An order's total is always worked out from its items. Do not store it.

## How one voice message is handled
1. Browser records audio and stops by itself at 25 seconds.
2. `POST /api/voice` sends the audio, the current page, and the draft ID if there is one.
3. Speech to text, with product and customer names passed in as key terms.
4. The language model picks **one** intent and fills in its fixed fields:
   - `add_order`: customer, items (product, quantity), due date, time, method
   - `add_reminder`: text, date, time
   - `ask`: question type and its fields (below)
   - `unclear`: one short question to ask her
5. Our code checks the fields, matches names, works out prices, and finds what is missing.
6. It returns one of: a draft to confirm, a question, or an answer.

Needed for an order: customer, at least one item with a quantity, and a due date. Ask for one missing thing at a time.

### Names
Match on name and aliases, ignoring case and small spelling differences.
One clear match: use it. Several close matches: ask. No match: offer to add a new customer. Never add a new product by voice.

### Dates
Give the model today's date. It returns YYYY-MM-DD. Our code checks it.
- "the 7th" means the next 7th that is today or later.
- Morning is 08:00, afternoon 14:00, evening 18:00. No time given: 08:00.
- A date in the past is a question back to her, not an order.

### Reminders made for an order
One at 18:00 the evening before, and one at 08:00 on the day. Skip any that are already past.

## Questions she can ask
Only these three for now:
| Type | Fields | Example |
|---|---|---|
| `unpaid` | customer (optional) | "Who still has to pay me?" |
| `customer_total` | customer, month (optional) | "How much did Suma buy this month?" |
| `product_total` | product, month (optional) | "How much lime pickle did I sell?" |

Anything else: say what she can ask. Leave out cancelled orders.

An answer looks like this:
```json
{
  "type": "unpaid",
  "total": 930,
  "parts": [
    {"order_id": 12, "label": "Nair aunty", "amount": 750},
    {"order_id": 14, "label": "Rajan", "amount": 180}
  ],
  "order_ids": [12, 14],
  "spoken": "930 rupees. Nair aunty owes 750 and Rajan owes 180."
}
```
The parts must add up to the total. Test this.

If many orders match, show the matching ones first and say "2 of 40 orders".

## API
- `POST /api/voice`
- `POST /api/drafts/{id}/confirm`: saves it. Doing it twice must not save two orders.
- `GET /api/orders?paid=all|yes|no`
- `PATCH /api/orders/{id}`: mark paid, done or cancelled
- `GET /api/upcoming`
- `PATCH /api/reminders/{id}`: done, or later (one hour)
- `POST /api/speak`: text to audio
- `POST /api/push/subscribe`
- `POST /api/tick`: sends reminders that are due. Protected by a secret. An outside cron calls it every minute, because free hosts go to sleep. A reminder must never be sent twice.

A simple passcode protects the app. The public demo uses only made-up data.

## Not now
Several users, sign-up, WhatsApp, batches and waste, profit, free-form questions, repeating reminders, Google Calendar.
