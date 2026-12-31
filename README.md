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
uv run pytest                 # 232 tests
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
Razorpay's keys**, and uses them only to stop a subscription. Razorpay's keys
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

`/checkout` is the gate: nothing unverified gets past it toward a payment
provider. Everything the webhook later sees is therefore verified by
construction, and the webhook stays permissive — a payment taken and not
recorded is the one state worse than an unverified signup.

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

**Signing in is not being allowed in.** The callback ends in exactly one of two
places, decided by the database and never by the token: an entitled `users` row
with that `google_sub` gets a session and `/files`; anything else — unknown
account, lapsed subscription, never bought — gets the welcome page with Buy
now. A real Google account is not a subscription.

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
they can follow.

---

## Buying

Google first, then the number, then the payment — and the number is proved
before anybody is charged. The assistant answers an unknown number with
silence, so a payment taken against a mistyped one is invisible from every
direction: no bounce, no error, nothing until the student gives up.

`/buy` and `/verify` are **behind sign-in**, which is not ceremony. The number
step answers "is this number already a customer", and leaving it open makes it
a way to ask that about any number in India. Requiring an account does not make
enumeration impossible; it makes it attributable and rate-limitable, and the
throttle now keys on the Google account as well as the address and the number.

Four things are re-checked at `/checkout`, none of them trusted from the page
that sent them:

1. somebody is signed in — the subscription belongs to an account, and that
   account is named in the Razorpay notes;
2. the code finished verifying;
3. **this browser is the one that claimed it.** The polling endpoint is public
   by design (keyed by the code), so a code can be watched by anyone who sees
   it; spending it has to stay with the browser that started the claim;
4. the number still does not belong to a different Google account — checked
   again because minutes have passed and the answer can have changed.

A number owned by **another** Google account shows a masked hint
(`a•••@gmail.com`) and a support address: enough for the right person to
recognise their own account, not enough for the wrong person to learn a new
one. A number owned by **the same** account is not a conflict — that is a
student signing in from a browser we have not seen.

**A row with `google_sub` NULL is not a conflict either.** Every customer
predating Google sign-in has one, and telling them their own number belongs to
a stranger would be both wrong and a dead end. They get the plain "you already
have this" message pointing at the assistant. *Open:* linking an existing row
to a Google account has no flow yet, so a pre-Google customer cannot sign in
to the website on their own.

Only a number that **finished** verifying is remembered, for
`VERIFIED_PHONE_DAYS`, and only in the signed cookie — a half-typed number is
not a fact about anybody, and somebody who never pays leaves no row behind.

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
/files                        terms, newest first, plus Miscellaneous
  /files/t/<term>             the subjects in that term
  /files/t/<term>/admin       every Info & Admin shelf in it, gathered
  /files/s/<subject>          three shelves, always all three
  /files/s/<subject>/<shelf>  the files on one shelf
/files/misc                   everything with no subject
/files/search?q=              the same matcher the assistant uses
/files/deadlines              what is still due
/files/account                phone, paid-until date, and the way out
/files/account/cancel         what cancelling does, then the press that does it
/files/r/<resource>           one file, or a note rendered as a page
/f/<token>                    spend a login link (?to=cancel opens on that page)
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

`/files/r/<id>` reads the object and returns the bytes. A signed R2 URL would be
cheaper in bandwidth and is the wrong trade: it is issued once and cannot be
withdrawn, so it would keep working after a lapse, after a device eviction, and
after an erasure had deleted every row that mentioned it. R2's egress to us is
free, so proxying costs this service's own bandwidth and buys the same check on
every byte handed over.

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
| `WHATSAPP_CHAT_URL` | Where the dead-end pages send someone whose link expired. |
| `LEGAL_*`, `SUPPORT_*`, `GRIEVANCE_*` | Printed verbatim on the policy pages. **The site refuses to start in production while any is blank** — see below. |
| `R2_*` | Object storage. Empty falls back to an in-memory store — fine on a laptop, and silently destructive in production. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | The OAuth client. **The site refuses to start in production without them** — see `shelf/preflight.py`. |
| `SESSION_SECRET` | Signs the visitor cookie. Treat it like a password: it is the whole pre-payment identity. Blank in production is refused; blank in development uses a stable placeholder printed in this repository. |
| `SITE_URL` | This site's public origin. The Google redirect URI is built from it rather than from the request, so a forwarded `Host` header cannot redirect a sign-in. |
| `VERIFIED_PHONE_DAYS` | How long a verified number is offered back. Default 30. |

The session cookie is `Secure` only when `APP_ENV=prod`; over plain HTTP on a
laptop a secure cookie is never set and nothing works.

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

**No page loads anything from another company.** The fonts are served from here
(five files, about 60 KB, licences beside them), because asking Google for a
font tells Google who is reading the privacy policy. `tests/test_brand.py` holds
that, and opens every picture, font and icon the pages ask for.

The desk on the front page is one 3D picture cut into pieces and moved by the
scroll. No 3D library, and with script off or motion turned down it is simply a
picture with the words beside it.

---

## The policy pages

`/terms`, `/privacy`, `/refunds`, `/cancel` and `/contact` are published here,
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

**These drafts are not legal advice and have not been reviewed by a lawyer.**
Two things in them are unresolved and marked on the page itself rather than
left to look finished:

- **The LLM provider is not chosen**, so the privacy policy cannot yet say who
  receives the text of a student's messages, or whether it leaves India. That
  is the single most significant disclosure on the page.
- **Nothing asks whether a subscriber is under 18.** DPDP treats them as
  children needing verifiable parental consent, and an Indian first-year is
  routinely 17. See `docs/dpdp.md` in the assistant's repository.

## Deploying

`render.yaml` is this repository's own blueprint — one web service, scaled out
freely, which the assistant cannot be. It **does not declare the database**:
`shelf-db` belongs to the assistant's blueprint and is the only place
migrations run, so `DATABASE_URL` is pasted in rather than linked. A second
declaration of the same database is how you end up with two.

Three values must match the assistant's or a student sees inconsistent
behaviour: `GRACE_DAYS`, `WEB_LINK_MINUTES`, and the R2 bucket.

## Known gaps

- **Nobody is told if a payment lands after a cancellation.** The refunds page promises
  that money back in full. The assistant's webhook could check `cancellations` when a
  charge arrives and alert a person; it does not yet.
- **A student more than `GRACE_DAYS` past their paid date cannot sign in to cancel.** Razorpay
  has normally stopped retrying by then, and the support address covers the rest.
- **No "show more" on a long shelf.** Every file renders. Fine at a term's
  worth, not at a degree's.
- **Search is the assistant's matcher**, so it has the assistant's limits:
  every word must appear in the title, body or filename.
- **A file with no subject has no term**, so it lands in Miscellaneous at the
  root rather than under the semester it arrived in. There is nothing in the
  schema tying it to one.
