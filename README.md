# SHELF

**S**coped **H**osted **E**xplorer for **L**inked **F**iles.

A student's own drive, in a browser. It sits over the same Postgres and object
store as [Academic Assistant](https://github.com/Kartikkatwe/Academic-Assistant)
— the WhatsApp study assistant students forward their files to — and answers
the retrieval questions that would otherwise be chat messages.

That is the whole business case. From 1 October 2026 Meta bills service
conversations per message, so a student who opens a folder instead of asking
"send me my DBMS notes" costs nothing. The product case is simpler: *"all my
notes"* is a bad question to answer in a chat window and an easy one to answer
on a page.

```bash
uv sync
cp .env.example .env          # point DATABASE_URL at the assistant's database
uv run uvicorn shelf.main:app --reload
uv run pytest                 # 481 tests
```

---

## What it is not

**It does not own the schema.** The assistant's repository holds the Alembic
chain and is the only place a migration is ever run. Two services racing
`alembic upgrade head` against one database is how a half-applied schema
happens. `shelf/models/` is a **read-only mirror**, `schema/` is a committed
dump of what the real chain produces, and `tests/test_schema_drift.py` fails
when a column this service reads has moved. See [Schema](#schema) below —
that drift is the one real cost of splitting this repo out, and it is worth
understanding before you touch the models.

**It cannot write anything a student can see.** No filing, renaming, deleting
or uploading. The product's promise is that talking to the assistant is
enough, and a second way to change the same rows would be a second set of
rules about what is allowed — with the gates, the tickets and the one-reply
invariant all living on the other side. SHELF shows; the chat decides.

**It cannot mint a credential.** Login links are created by the assistant, in
reply to a student asking for one. This service only ever *spends* them. That
split is deliberate: the process exposed to the open internet is not the one
that can create access. There is a test asserting `issue_link` does not exist
here, so nobody adds it back for convenience.

**It writes two things that are not its own sessions, and neither grants
access.** A `cancellations` row records a subscription that has been stopped; see
[Cancelling](#cancelling). A `signup_codes` row is a *claim* on a phone
number, which is evidence of nothing. The proof is a WhatsApp message arriving
from that number carrying the code, and only the assistant can observe one.
`users.paid_until` is still the credential and is still written only by the
payment webhook, so writing claims here does not make this service able to
hand out access. See [Signing up](#signing-up).

**It holds no Meta token and no LLM key.** Not because they are guarded, but
because they are absent — this service sends no messages and calls no model. A
process that cannot reach Meta cannot leak a Meta token. **It does hold
Razorpay's keys**, and uses them to start a subscription and to stop one. Razorpay's keys
are not limited to that, so they are the secret here most worth protecting.

---

## Signing up

A number is proved reachable **before** money is taken against it. The
assistant answers an unknown number with silence, so a payment captured
against a mistyped number is invisible from every direction — no bounce, no
error, nothing until the student gives up. Verifying first makes that state
unreachable rather than merely alertable.

1. The student enters their number here. We normalise it and write a
   `signup_codes` row: a six-character code, bound to that number, good for
   ten minutes.
2. They send that code to the assistant **from their own WhatsApp**. The
   message arriving from that number is the proof.
3. The assistant marks the row verified and confirms in the chat. This page
   is polling and moves them on.

**The direction is the security property.** A code travelling *to* a phone can
be read off a lock screen or talked out of someone on a call; a code
travelling *from* one cannot, because possession of the phone is the act
itself. It also costs nothing — the student speaks first, so the confirmation
is inside WhatsApp's service window and needs no approved template — and it
needs no SMS vendor.

Polling is keyed by the **code**, never by the number. Someone holding a code
was given it by this page, so asking about it tells them nothing new; keying
it by number would make it a way to ask whether a stranger is signing up.

`/checkout` is the gate: nothing unproved gets past it toward a payment
provider. Everything the webhook later sees is therefore proved by
construction, and the webhook stays permissive — a payment taken and not
recorded is the one state worse than an unverified signup.

Each step ends in a redirect, so refreshing shows the same page and the same
code. Once proved, a number stays proved for half an hour, long enough to find
a card. The assistant's reply names the Google account the number is about to
join, and STOP in the chat undoes it by deleting the row, which is why checkout
asks the database every time and never its own cookie.

The code alphabet and TTL are **this repository's** choice. The assistant does
not validate against them, deliberately: a validator there that disagreed with
the generator here would mean no code ever verifies, silently, with neither
repository's tests noticing. The database lookup is the validation.

---

## Signing in

**Google is the way in** (added 2026-10-31). There is still no password and no
login form of our own: Google says who somebody is, and `users.google_sub` —
Google's *permanent* account id, never the email, which a student can change —
is what a sign-in is matched against.

**Signing in is not being allowed in.** The callback ends in one of three places,
decided by the database and never by the token: an entitled `users` row with that
`google_sub` gets a session and `/files`; one whose plan is over gets `/renew`, which
says when it ended; anybody else gets the welcome page with Buy now. A real Google
account is not a subscription.

**Not from inside another app.** Google refuses to sign anybody in from Instagram's or
Facebook's own browser. `/auth/google` recognises those and says to open Chrome or Safari
first, with a link to go on anyway, because the list is a guess about somebody else's app
(`shelf/inapp.py`).

Three checks stand between a caller and a session, and they fail separately:

| | Refuses |
|---|---|
| `state` | a sign-in this browser did not start — without it a malicious page signs a student into the *attacker's* account, and every note they file afterwards lands in it |
| `nonce` | a token from some *other* sign-in, replayed |
| signature, `iss`, `aud`, `exp` | a forged token, one minted for a different application, or one that never expires |

`email_verified` is required too: Google will assert an address the account has
not proven. Verification uses `joserfc`, with the permitted algorithms named —
that is what refuses `alg: none` and a token HMAC-signed with Google's own
public key. `tests/test_auth.py` builds each of those attacks and asserts it is
refused; nine of the ten checks were confirmed by breaking them one at a time
and watching the matching test fail.

### The WhatsApp login link

Still here, still works, and is scheduled for removal once the switch-over
lands. The assistant mints a one-time `/f/<token>`; opening it rotates the row
so the id that travelled through the chat stops existing. Both doors produce an
identical session through one function, `sessions.sign_in`, because the device
cap is only a cap if every door counts against it.

A `users` row is a phone number and a paid-until date, so the only thing anyone
can demonstrate is possession of the phone.

1. The student says **"my files"** to the assistant, in the chat that already
   proves it. Deterministic shortcut — no LLM call.
2. The assistant replies with a one-time URL, `SITE_URL/f/<token>`. They spoke
   first, so this is inside WhatsApp's 24-hour service window: no template
   approval, no business-initiated charge.
3. Opening it **rotates** the link — the row the token named is deleted, a
   fresh secret is written in its place and moved into an HttpOnly cookie, and
   the browser is redirected so the token leaves the address bar.

Rotation is what makes the link single-use, which is why there is no table
recording spent tokens: the id that travelled through the chat stops existing.
A chat message is forever, so the link inside it must not be.

A link that no longer works, tapped in a browser that is already signed in, opens
the library: students scroll up and tap the one that worked last time. A `HEAD` of
the address answers without touching the token, because chat apps and scanners look
at a link before a person does.

Nothing here can be phished the way an emailed or SMS code can. There is no
code for a student to read out and no field anywhere asking for their number,
so *"send me the code you just got"* has nothing to ask for.

### Why rows and not a signed token

Because access has to be **withdrawable**. A JWT is valid until it expires; a
row is valid until it is deleted. Three things must take effect on the *next*
request, not eventually:

- a subscription that lapses — re-checked every request, grace included, so
  the site and the chat agree about who is being served;
- a device evicted by the cap;
- a DPDP erasure, which removes the session rows with everything else.

Two signed-in browsers per student. A third **evicts the least recently seen**
rather than refusing the new one: the person who hits that cap has usually
just replaced a phone, and "sign out on the old device" is not an instruction
they can follow. A browser counts once however many links it opens.

### When the subscription is over

A lapsed student with a live cookie is not signed out and not asked to sign in
again, which would not help them. They get a page of their own: when it ended, what
is kept and until when, and a **Renew** button to `/renew`. In grace, the account
page says the same in its overdue row. `RETENTION_DAYS_AFTER_LAPSE` is the "until
when", and it has to match the assistant's, whose sweep is what does the deleting.

---

## Buying

Google first, then the number, then the payment.

```
/buy            which WhatsApp number
/verify         the code to send, and a page that waits for it
/checkout       who it is for, ₹89 a month, when the first payment is, one empty box
/checkout/pay   Razorpay's own window, over our page
/done           "you're in", once that is true
/renew          the same checkout for somebody coming back
```

**Nothing here gives access.** Checkout creates the subscription and hands the student to
Razorpay. Razorpay tells the assistant's payment webhook, the only thing that writes
`users`, from Razorpay's own dates.

**The number step says the same thing for every number.** Whether one already has an
account comes out at checkout, once it is proved; saying it earlier would let anybody with
a Google account ask that about any phone in India. The limits are 8 tries in ten minutes
for an account and for a number, and 300 for an address, because a hostel shares one.

What `/checkout` decides (`shelf/checkout.py`), asked again when the button is pressed:

| The number, or this Google account | What happens |
|---|---|
| belongs to a different Google account | a masked hint (`a•••@gmail.com`) and a person to write to |
| this account already has SHELF on another number | told so, and nothing sold: it would be a shelf nobody could open |
| is paid up | nothing to buy |
| has lapsed, or was never a customer | starts today |
| cancelled, with days left | starts when those days end, so nobody pays twice for one week |

A row with no `google_sub` is a customer from before Google sign-in, not somebody else's.
Paying joins it to the account that proved the number.

**One box, and it starts empty:** 18 or older, the terms and privacy policy, ₹89 every
month, WhatsApp messages. When it was ticked and which policies were in force travel in the
subscription's notes, because nothing about a visitor is stored before they pay.

**Never twice.** Pressing the button again, or in another tab, pays for the same
subscription. Before a returning student is sold a new one, an old one Razorpay is still
retrying is ended; if that cannot be confirmed, nothing is sold.

**Never another price.** Checkout asks Razorpay what `RAZORPAY_PLAN_ID` charges and refuses
to sell when it is not `PRICE_PAISE` a month.

**`/done` waits.** The assistant answers a number it does not know with silence, so sending
somebody to WhatsApp before the webhook lands is sending them to nothing. It asks our own
database every two seconds, and after 45 says not to pay again and what to quote.

Only a number that **finished** verifying is remembered, for `VERIFIED_PHONE_DAYS`, and only
in the signed cookie — a half-typed number is not a fact about anybody, and somebody who
never pays leaves no row behind.

*Not proved:* the tests follow Razorpay's documentation and its own SDK, not its server.
Make one real payment in test mode before opening the doors.

## Cancelling

`/files/account/cancel`, from the account page. Opening it cancels nothing; it says
what will happen and until when, and one press does it. **It happens here and never in
chat**, because a misread message must not be able to end a subscription: "cancel my
subscription" sent to the assistant gets a one-time link that opens this page.

- **Whose subscription** is read off the signed-in student's own row. Nothing in the
  request names one.
- **It takes no access away.** Access is `users.paid_until`, which SHELF cannot write, so
  they keep what they paid for whatever Razorpay's status says meanwhile.
- **At the end of the cycle first.** Razorpay refuses that in the last month of a series
  and when no cycle is running, and advises cancelling outright; so that is what happens
  then, and it costs the student nothing for the reason above.
- **It never says "cancelled" unless Razorpay did.** A timeout, a server error or a refusal
  that cannot be explained shows an error and the support address, and logs
  `could not cancel a subscription`. Pressing again is always safe.
- **`cancellations` exists because Razorpay does not say it back.** A subscription cancelled
  at the end of its cycle still reads `active` until then. The row is keyed by the
  subscription, so subscribing again (a new id) needs nothing reset.

Without `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` a production site shows the support
address instead of the button, and says so in the log at start. It never runs the stand-in.

Three things before the first real customer:

1. **Deploy the assistant first.** Its migration creates `cancellations`, and the account
   page reads it.
2. **Use the same Razorpay account and mode as the checkout.** Keys from another one
   cannot see the subscription.
3. **Cancel one real test-mode subscription.** The tests follow Razorpay's documentation,
   not its server.

## The tree

```
/files                        my shelf: what is due, what just landed, a door to each part
  /files/t/<term>             the subjects in that term
  /files/t/<term>/admin       every Info & Admin shelf in it, gathered
  /files/s/<subject>          three shelves, always all three
  /files/s/<subject>/<shelf>  the files on one shelf
/files/misc                   files waiting for a subject
/files/search?q=              by name, by what it was called, by subject and by shelf
/files/deadlines              what is still due
/files/account                phone, paid-until date, and the way out
/files/account/cancel         what cancelling does, then the press that does it
/files/r/<resource>           one file, or a note rendered as a page
/f/<token>                    spend a login link (?to=cancel opens on that page, ?to=s12 on that subject)
```

**A folder is a `GROUP BY`, not a row.** No folders table, and there should not
be one: a derived tree cannot disagree with what is actually filed, while a
real one would need creating, renaming, moving and repairing that the student
never asked for.

**Three fixed shelves** (`shelf/categories.py`): Material, Question Bank,
Info & Admin. The shelf is inferred from what the student said — "dbms previous
year papers" → `qb` — but resolves to one of three rather than being stored
verbatim. Free-form types grow a folder per phrasing ("notes", "note", "lecture
notes"), and forty folders in a subject is worse than no drive at all.

The Question Bank shelf was called `pyq` until 2026-11-29. A row the assistant's
migration has not reached yet, or an old `/files/s/<id>/pyq` link, still reads as
`qb` (`categories.RENAMED`), so the rename never hides a file or breaks a link.

All three render in every subject even when empty. A tree whose shape depends
on what is already in it cannot be learned. `category IS NULL` is **not** a
fourth shelf — it means nobody named one, and it reads as the default.

The per-term **admin drawer** is a cross-section, not a folder. Nothing belongs
to a term alone — a resource hangs off a subject and a subject off a term — so
rather than add `resources.term_id` to make a folder render, it gathers that
term's Info & Admin shelves. Nothing moves, and a timetable filed under DBMS is
still on DBMS's shelf.

### Files are proxied, not presigned

`/files/r/<id>` opens the object and passes the bytes on. A signed R2 URL would be
cheaper in bandwidth and is the wrong trade: it is issued once and cannot be
withdrawn, so it would keep working after a lapse, after a device eviction, and
after an erasure had deleted every row that mentioned it. R2's egress to us is
free, so proxying costs this service's own bandwidth and buys the same check on
every request.

- **A chunk at a time** (`shelf/storage.py`), so a 100 MB file costs 256 KB of memory,
  and with the database connection already given back: a slow download is minutes and
  the pool is fifteen.
- **In parts when asked** (`Range`), which is how a phone reads a PDF and how a dropped
  download carries on. The `ETag` changes when a file is replaced, so one never ends as
  half of each.
- **Only JPEG, PNG, WebP, GIF, PDF and plain text open in the browser**
  (`shelf/download.py`). Everything else is saved. An SVG is a web page that says it is a
  picture, and opened here it would run its script as this site.
- **Named so that it opens** (`shelf/naming.py`): one line, no slashes or quotes, and the
  right ending even when the title has a dot in it.

---

## Schema

`shelf/models/` mirrors seven tables — `users`, `terms`, `subjects`,
`resources`, `deadlines`, `web_sessions`, `signup_codes`, `cancellations` — and owns none of
them. Besides its own sessions it writes only `signup_codes` (claims) and
`cancellations` (subscriptions Razorpay has agreed to stop).

Copies rot, and this one would rot *silently*: a migration lands in the
assistant, nobody thinks it concerns SHELF, and the first symptom is a 500 on
whichever page reads the column that moved, seen only by the students who open
it. Three things guard against that:

| | |
|---|---|
| `schema/academic-assistant.sql` | A committed dump of what the assistant's migration chain produces. Tests build the test database from **this**, never from `create_all()` on the models — otherwise the mirror would be tested against itself. |
| `tests/test_schema_drift.py` | Reflects the live database and fails when a column the mirror declares is missing, or has become nullable underneath it. |
| The diff | Refreshing the snapshot shows up in a pull request. That is what catches a column that was **added** and ought to be mirrored — the drift test cannot, because nothing here knows it was meant to exist. |

Refresh the snapshot with:

```bash
pg_dump --schema-only --no-owner --no-privileges <assistant db> \
  | python scripts/trim_dump.py > schema/academic-assistant.sql
```

Both services write `web_sessions`, with disjoint operations — the assistant
inserts unopened links, SHELF activates, touches and deletes. Same shape of
coupling as the payment site writing `users`, and for the same reason: the
table is the contract.

---

## Configuration

| Setting | What it does |
|---|---|
| `DATABASE_URL` | The assistant's database. A bare `postgresql://` from a managed host is rewritten to use psycopg, so paste it unedited. |
| `GRACE_DAYS` | **Must match the assistant's.** If it does not, a student in grace is answered in chat and locked out of their own files, which reads as broken. |
| `WEB_LINK_MINUTES` | How long an unopened link stays good. Default 15. |
| `WEB_SESSION_DAYS` | Idle timeout for a signed-in browser. Default 30. |
| `WEB_DEVICES` | Signed-in browsers per student. Default 2. |
| `RETENTION_DAYS_AFTER_LAPSE` | **Must match the assistant's.** How long everything is kept after a subscription ends, on every page that says so. Default 90. |
| `WHATSAPP_DISPLAY_NUMBER` | **Required.** The number students message, typed any way a phone shows it. |
| `WHATSAPP_CHAT_URL` | Leave empty: it is worked out from the number. |
| `LEGAL_*`, `SUPPORT_*`, `GRIEVANCE_*`, `JURISDICTION_CITY`, `POLICY_EFFECTIVE_DATE` | **Required.** Printed verbatim on the policy pages; see below. |
| `HOSTING_*`, `DATABASE_*`, `AI_*` | **Required.** The company and the country of each, as the privacy page prints them. |
| `FAIR_PLAY_CHECKED_ON` | **Required.** The day somebody last checked `/fair-play` is true. |
| `R2_*` | **Required, all four.** Object storage. On a laptop, empty means an in-memory store. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | **Required.** The OAuth client. |
| `SESSION_SECRET` | **Required, 32 characters or more.** Signs the visitor cookie. Treat it like a password: it is the whole pre-payment identity. Blank in development uses a stable placeholder printed in this repository, which production refuses. |
| `SITE_URL` | **Required, and `https://`.** This site's public origin. The Google redirect URI is built from it rather than from the request, so a forwarded `Host` header cannot redirect a sign-in. |
| `SENTRY_DSN` | Where errors are reported. Empty turns it off, and production says so at start. |
| `VERIFIED_PHONE_DAYS` | How long a verified number is offered back. Default 30. |

**Required** means a production site refuses to start without it, and says everything that is
missing at once (`shelf/preflight.py`, `shelf/legal.py`). So does any value that begins with
`#`: `KEY=   # what it is` in a `.env` sets KEY to the words after the hash.

The session cookie is `Secure` only when `APP_ENV=prod`; over plain HTTP on a
laptop a secure cookie is never set and nothing works.

---

## What every response carries

`shelf/headers.py` wraps the whole app, so no page can forget one: a content policy, no
framing, `nosniff`, and `private, no-store` on everything under `/files` and `/f`. **The
policy names every other company a page may load from**: Razorpay's Checkout, and Google
for the visitor's own picture and for sign-in. A new widget, font or script from anywhere
else is blocked by the browser until it is added there, and the browser's console says so.

## When something breaks

An error-level log line, or anything a page raises, goes to Sentry when `SENTRY_DSN` is set
(`shelf/observability.py`). What is sent is built from a short list of what may leave: the
kind of error, where in our code, and the ids our logs already hold. Not the request, the
cookie, the values in scope or the error's own words. `tests/test_observability.py` starts
the real SDK, breaks real pages and reads the bytes.

The web server's log keeps which page was opened and drops what came after it: a search is
the student's words and `/f/<token>` is a key.

---

## How it looks

The pages wear SHELF's brand kit. There are two looks and no third: **night with
one lamp on**, or **one flat colour with night text on it**. White text never
goes on blue, lamp, mint or coral.

| | |
|---|---|
| `templates/brand/_head.html` | The colours, the fonts and the shared buttons. Every page includes it, signed in or not, so the two halves cannot drift apart. |
| `data-ground="lamp"` | Put it on a section (`night`, `bone`, `sky`, `lamp`, `mint`, `coral`, `deep`) and the text, links, buttons and logo inside it take colours that can be read there. |
| `icon.i("deadline")` | One icon out of `static/brand/icons.svg`. `icon.file(resource, shelf)` draws the file-type one. |
| `asset("brand/x.svg")` | The address of a file in `shelf/static`, with a hash of its contents in it. A browser keeps the file for a year and still gets the new one the day it changes. |

The shelf colours mean something, everywhere: blue is Material, lamp yellow is
Question Bank, mint is Info & Admin. Coral is only for what is due soon or has
gone wrong.

**No page loads anything from another company**, but for a signed-in visitor's own
picture from Google and Razorpay's Checkout. The fonts are served from here
(five files, about 60 KB, licences beside them), because asking Google for a
font tells Google who is reading the privacy policy. `tests/test_brand.py` holds
that, and opens every picture, font and icon the pages ask for.

The desk on the front page is one 3D picture cut into pieces and moved by the
scroll. No 3D library, and with script off or motion turned down it is simply a
picture with the words beside it.

---

## The policy pages

`/terms`, `/privacy`, `/refunds`, `/cancel`, `/contact` and `/fair-play` are published here,
because this is the site a customer and a payment aggregator actually visit.
The assistant's repository redirects its old copies here (301) so there is one
authoritative text — two sets of live terms that can disagree is not a stale
page, it is a question of which one binds.

They render from one set of settings (`shelf/legal.py`), so the entity name and
the grievance officer cannot say one thing on the terms page and another on the
contact page. **`legal.check()` refuses to start a production process while any
required detail is blank**, and reports all of them at once. In development it
warns and carries on.

That refusal is the point. A policy page reading `[GRIEVANCE OFFICER NAME]` is
worse than no page: it renders, the site deploys, and the brackets sit there
for months. Removing the refusal fails a test; so does reporting only the first
blank, and so does rendering a blank as nothing rather than as a bracket.

**The privacy page has to stay true, and the code is what makes it so.** Change what is
stored, what the assistant shows its AI model, or which company runs any of it, and the page
changes in the same commit. The companies and their countries are settings, because they are
chosen by whoever deploys. If the assistant's triage step (`TRIAGE_MODE`) is ever switched on,
one more company reads students' messages and has to be added to the page first.

**`/fair-play` is a declaration, and a person makes it.** India's 2023 guidelines name
thirteen dark patterns, and from 1 January 2027 the e-commerce rules ask for a yearly check
against them and a certificate on the site. `shelf/fair_play.py` holds the thirteen answers.
Read them against the live site, then set `FAIR_PLAY_CHECKED_ON` to that day.

**These drafts are not legal advice and have not been reviewed by a lawyer.** One thing in
them is unresolved: **nothing checks whether a subscriber is under 18.** DPDP treats them as
children needing verifiable parental consent, and an Indian first-year is routinely 17. The
page says we take their word for it. See `docs/dpdp.md` in the assistant's repository.

## Deploying

`render.yaml` is this repository's own blueprint — one web service, scaled out
freely, which the assistant cannot be. It **does not declare the database**:
`shelf-db` belongs to the assistant's blueprint and is the only place
migrations run, so `DATABASE_URL` is pasted in rather than linked. A second
declaration of the same database is how you end up with two.

Four values must match the assistant's or a student sees inconsistent
behaviour: `GRACE_DAYS`, `WEB_LINK_MINUTES`, `RETENTION_DAYS_AFTER_LAPSE`, and the R2 bucket.

The image imports the site once before it starts the two workers. A refused start then says
why, once, and exits; without that, uvicorn replaced each refused worker for ever.

CI builds that image, starts it as production with the made-up settings in `.github/ci.env`,
and asks it for pages. It scans the packages in `uv.lock` that ship, and runs every Monday
whether or not anybody pushed. `tests/test_deploy.py` fails when a setting is missing from
`.env.example`, `render.yaml` or `.github/ci.env`.

## Known gaps

- **Nobody is told if a payment lands after a cancellation.** The refunds page promises
  that money back in full. The assistant's webhook could check `cancellations` when a
  charge arrives and alert a person; it does not yet.
- **A student more than `GRACE_DAYS` past their paid date cannot sign in to cancel.** Razorpay
  has normally stopped retrying by then, and the page they see gives the support address.
- **No "show more" on a long shelf.** Every file renders. Fine at a term's
  worth, not at a degree's.
- **Search matches words, not meaning.** Every word must be in the title, the note, the
  filename, or the name of the subject or shelf. It knows a subject by its initials ("os"),
  and not by the nicknames a student has taught the assistant (`subject_aliases`).
- **It shows the newest 60** and says how many there were. There is no second page.
- **A file with no subject has no term**, so it waits at the root rather than under the
  semester it arrived in. There is nothing in the schema tying it to one.
